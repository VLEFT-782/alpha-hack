from uuid import UUID

from app.application.common import append_facts, enqueue_request, find_active_membership
from app.application.forms import CompanyDetails, FinanceData
from app.application.results import NoAccess, NotReady, Saved
from app.application.runtime import Runtime
from app.domain.base import value_object
from app.domain.dossier import (
    Company,
    Consent,
    ConsentKind,
    Membership,
    MembershipRole,
    MembershipStatus,
    ParticipantRole,
    User,
)
from app.domain.facts import FactCode, FactDraft, FactValue, SourceKind, Trust
from app.domain.identity import Inn, InnKind
from app.logic.snapshot import build_snapshot
from app.ports.repositories import DuplicateError, Repositories

BUREAU_CONSENT_VERSION = "2026-10-21"


@value_object
class CompanyOpened:
    company: Company


@value_object
class CompanyTaken:
    """Компания с таким ИНН уже зарегистрирована другим пользователем."""


type StartResult = CompanyOpened | CompanyTaken


def start_company(rt: Runtime, user: User, inn: Inn) -> StartResult:
    now = rt.clock.now()
    try:
        with rt.storage.transaction() as repos:
            existing = repos.companies.find_by_inn(inn)
            if existing is not None:
                membership = find_active_membership(repos, user.id, existing.id)
                return CompanyOpened(company=existing) if membership else CompanyTaken()
            company = Company(id=rt.ids.new_id(), inn=inn, created_at=now)
            repos.companies.add(company)
            repos.companies.save_membership(
                Membership(
                    user_id=user.id,
                    company_id=company.id,
                    role=MembershipRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                    created_at=now,
                )
            )
            enqueue_request(repos, rt.ids, company.id, SourceKind.REGISTRY, now)
    except DuplicateError:
        return CompanyTaken()
    return CompanyOpened(company=company)


def _client_draft(code: FactCode, value: FactValue, user: User, trust: Trust) -> FactDraft:
    return FactDraft(
        code=code,
        value=value,
        source=SourceKind.CLIENT,
        trust=trust,
        author_user_id=user.id,
    )


def _is_confirmed(repos: Repositories, company_id: UUID, rt: Runtime) -> bool:
    facts = repos.facts.list_for_company(company_id)
    snapshot = build_snapshot(facts, rt.clock.now())
    return snapshot.find_bool(FactCode.COMPANY_CONFIRMED) is True


def confirm_company(rt: Runtime, user: User, company_id: UUID) -> Saved | NoAccess | NotReady:
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        if find_active_membership(repos, user.id, company_id) is None:
            return NoAccess()
        snapshot = build_snapshot(repos.facts.list_for_company(company_id), now)
        if snapshot.find(FactCode.REGISTRY_STATUS) is None:
            return NotReady(reason="Данные компании ещё не получены из реестра")
        draft = _client_draft(FactCode.COMPANY_CONFIRMED, True, user, Trust.CONFIRMED)  # noqa: FBT003 — значение факта, не флаг
        append_facts(repos, rt.ids, company_id, (draft,), now)
    return Saved()


def save_company_details(
    rt: Runtime, user: User, company_id: UUID, details: CompanyDetails
) -> Saved | NoAccess:
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        company = repos.companies.find_by_id(company_id)
        if company is None or find_active_membership(repos, user.id, company_id) is None:
            return NoAccess()
        is_entrepreneur = company.inn.kind is InnKind.ENTREPRENEUR
        role = ParticipantRole.DIRECTOR if is_entrepreneur else details.role
        drafts = (
            _client_draft(FactCode.CLIENT_ROLE, role.value, user, Trust.DECLARED),
            _client_draft(FactCode.OPERATING_CITY, details.city, user, Trust.DECLARED),
            _client_draft(FactCode.EMPLOYEES_COUNT, details.employees, user, Trust.DECLARED),
            _client_draft(FactCode.TAX_SYSTEM, details.tax_system.value, user, Trust.DECLARED),
        )
        append_facts(repos, rt.ids, company_id, drafts, now)
    return Saved()


def _optional_facts(data: FinanceData) -> list[tuple[FactCode, FactValue]]:
    """Необязательные сведения: пустое поле факта не создаёт, нулём пропуск не заменяется."""
    money = (
        (FactCode.MONTHLY_EXPENSES, data.monthly_expenses),
        (FactCode.CASH_RESERVE, data.cash_reserve),
    )
    numbers = (
        (FactCode.ACTIVE_LOANS_COUNT, data.active_loans),
        (FactCode.LARGEST_CUSTOMER_SHARE, data.customer_share),
        (FactCode.LARGEST_SUPPLIER_SHARE, data.supplier_share),
        (FactCode.IMPORT_COST_SHARE, data.import_share),
    )
    found: list[tuple[FactCode, FactValue]] = [
        (code, value.text()) for code, value in money if value is not None
    ]
    found.extend((code, number) for code, number in numbers if number is not None)
    return found


def save_finance(rt: Runtime, user: User, company_id: UUID, data: FinanceData) -> Saved | NoAccess:
    now = rt.clock.now()
    declared: list[tuple[FactCode, FactValue]] = [
        (FactCode.REVENUE_12M, data.revenue_12m.text()),
        (FactCode.HAS_TAX_DEBT, data.has_tax_debt),
        (FactCode.DECLARED_MONTHLY_PAYMENTS, data.monthly_payments.text()),
        (FactCode.DECLARED_DEBT_BALANCE, data.debt_balance.text()),
    ]
    if data.revenue_previous_12m is not None:
        declared.append((FactCode.REVENUE_PREVIOUS_12M, data.revenue_previous_12m.text()))
    declared.extend(_optional_facts(data))
    drafts = tuple(_client_draft(code, value, user, Trust.DECLARED) for code, value in declared)
    with rt.storage.transaction() as repos:
        if find_active_membership(repos, user.id, company_id) is None:
            return NoAccess()
        append_facts(repos, rt.ids, company_id, drafts, now)
    return Saved()


def _consent(rt: Runtime, user: User, company_id: UUID, *, given: bool) -> Consent:
    return Consent(
        id=rt.ids.new_id(),
        user_id=user.id,
        company_id=company_id,
        kind=ConsentKind.CREDIT_BUREAU,
        text_version=BUREAU_CONSENT_VERSION,
        given=given,
        decided_at=rt.clock.now(),
    )


def _find_owner(repos: Repositories, user: User, company_id: UUID) -> Membership | None:
    membership = find_active_membership(repos, user.id, company_id)
    return membership if membership and membership.role is MembershipRole.OWNER else None


def give_bureau_consent(rt: Runtime, user: User, company_id: UUID) -> Saved | NoAccess | NotReady:
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        membership = find_active_membership(repos, user.id, company_id)
        if membership is None:
            return NoAccess()
        if membership.role is not MembershipRole.OWNER:
            return NotReady(reason=OWNER_ONLY)
        if not _is_confirmed(repos, company_id, rt):
            return NotReady(reason="Сначала подтвердите компанию")
        repos.consents.add(_consent(rt, user, company_id, given=True))
        enqueue_request(repos, rt.ids, company_id, SourceKind.BUREAU, now)
    return Saved()


OWNER_ONLY = "Согласие на запрос в БКИ даёт владелец компании"


def _owner_problem(repos: Repositories, user: User, company_id: UUID) -> NoAccess | NotReady | None:
    if find_active_membership(repos, user.id, company_id) is None:
        return NoAccess()
    if _find_owner(repos, user, company_id) is None:
        return NotReady(reason=OWNER_ONLY)
    return None


def decline_bureau_consent(
    rt: Runtime, user: User, company_id: UUID
) -> Saved | NoAccess | NotReady:
    with rt.storage.transaction() as repos:
        problem = _owner_problem(repos, user, company_id)
        if problem is not None:
            return problem
        repos.consents.add(_consent(rt, user, company_id, given=False))
    return Saved()


def revoke_bureau_consent(rt: Runtime, user: User, company_id: UUID) -> Saved | NoAccess | NotReady:
    now = rt.clock.now()
    with rt.storage.transaction() as repos:
        problem = _owner_problem(repos, user, company_id)
        if problem is not None:
            return problem
        active = [
            consent
            for consent in repos.consents.list_for(user.id, company_id, ConsentKind.CREDIT_BUREAU)
            if consent.is_active
        ]
        for consent in active:
            repos.consents.revoke(consent.id, now)
    return Saved()
