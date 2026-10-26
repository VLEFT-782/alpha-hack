"""Версии кредитной политики и проверка по неизменяемым снимкам заявок."""

from dataclasses import replace
from uuid import UUID

from app.application.audit import AuditDraft, actor_of, write_audit
from app.application.results import Forbidden, Refused
from app.application.runtime import Runtime
from app.domain.audit import AuditAction
from app.domain.base import require, value_object
from app.domain.credit import Application, ApplicationStatus
from app.domain.dossier import User, UserRole
from app.domain.facts import FactCode
from app.domain.money import Money
from app.domain.policy import (
    BUILTIN_LABEL,
    BUILTIN_POLICY,
    PolicyParams,
    PolicyStatus,
    PolicyVersion,
    label_number,
)
from app.logic.decision import AutoOutcome, decide, decision_input
from app.ports.repositories import DuplicateError, Repositories

MAX_NOTE = 500
BACKTEST_LIMIT = 300
EXAMPLE_LIMIT = 10
BACKTEST_STATUSES = tuple(
    state
    for state in ApplicationStatus
    if state not in (ApplicationStatus.IN_PROCESSING, ApplicationStatus.WITHDRAWN)
)
CHANGED = "Политика уже изменена другим специалистом. Обновите страницу"


@value_object
class EffectivePolicy:
    params: PolicyParams
    label: str


@value_object
class PolicyDraft:
    params: PolicyParams
    note: str

    def __post_init__(self) -> None:
        require(bool(self.note.strip()), "Укажите обоснование")
        require(len(self.note) <= MAX_NOTE, "Обоснование не длиннее 500 знаков")


def active_policy(repos: Repositories) -> EffectivePolicy:
    version = repos.policies.active()
    return EffectivePolicy(
        params=version.params if version else BUILTIN_POLICY,
        label=version.label if version else BUILTIN_LABEL,
    )


def resolve_recorded_policy(repos: Repositories, label: str) -> EffectivePolicy | None:
    if label == BUILTIN_LABEL:
        return EffectivePolicy(params=BUILTIN_POLICY, label=BUILTIN_LABEL)
    number = label_number(label)
    version = repos.policies.find_by_number(number) if number is not None else None
    return EffectivePolicy(params=version.params, label=version.label) if version else None


def _access(rt: Runtime, officer: User, *, change: bool = False) -> Forbidden | Refused | None:
    """Смотрят политику кредитный специалист и риск-менеджер, меняет только риск-менеджер."""
    allowed = (
        (UserRole.RISK_MANAGER,) if change else (UserRole.CREDIT_OFFICER, UserRole.RISK_MANAGER)
    )
    if officer.role not in allowed:
        return Forbidden()
    return None if rt.extended_process else Refused(reason="Политика доступна в расширенном режиме")


def _params_text(params: PolicyParams) -> str:
    return (
        f"одобрение от {params.auto_approve_from}, отказ ниже {params.auto_reject_below}, "
        f"просрочки от {params.reject_delinquencies}, "
        f"платёж до {params.auto_payment_share * 100}%"
    )


def _create(
    rt: Runtime, repos: Repositories, officer: User, draft: PolicyDraft
) -> PolicyVersion | Refused:
    if repos.policies.draft() is not None:
        return Refused(reason="Черновик политики уже есть")
    if draft.params == active_policy(repos).params:
        return Refused(reason="Параметры совпадают с действующей версией")
    version = PolicyVersion(
        id=rt.ids.new_id(),
        number=repos.policies.next_number(),
        params=draft.params,
        status=PolicyStatus.DRAFT,
        note=draft.note.strip(),
        created_by=officer.id,
        created_at=rt.clock.now(),
    )
    repos.policies.add(version)
    write_audit(
        repos,
        rt.ids,
        rt.clock.now(),
        actor_of(officer),
        AuditDraft(
            action=AuditAction.POLICY_DRAFTED,
            summary=f"Создан черновик политики {version.label}: {_params_text(version.params)}",
            reason=version.note,
            rules_version=version.label,
        ),
    )
    return version


def create_policy_draft(
    rt: Runtime, officer: User, draft: PolicyDraft
) -> PolicyVersion | Refused | Forbidden:
    problem = _access(rt, officer, change=True)
    if problem is not None:
        return problem
    try:
        with rt.storage.transaction() as repos:
            return _create(rt, repos, officer, draft)
    except DuplicateError:
        return Refused(reason=CHANGED)


def _activate(
    rt: Runtime, repos: Repositories, officer: User, version: PolicyVersion
) -> PolicyVersion | Refused:
    if version.created_by == officer.id:
        return Refused(reason="Включить может другой специалист: правило двух ключей")
    previous = repos.policies.active()
    previous_label = previous.label if previous else BUILTIN_LABEL
    now = rt.clock.now()
    if previous is not None and not repos.policies.set_status(
        previous.id, PolicyStatus.RETIRED, expected_status=PolicyStatus.ACTIVE
    ):
        raise DuplicateError(CHANGED)
    if not repos.policies.set_status(
        version.id,
        PolicyStatus.ACTIVE,
        expected_status=PolicyStatus.DRAFT,
        activated_by=officer.id,
        activated_at=now,
    ):
        raise DuplicateError(CHANGED)
    write_audit(
        repos,
        rt.ids,
        now,
        actor_of(officer),
        AuditDraft(
            action=AuditAction.POLICY_ACTIVATED,
            summary=f"Включена политика {version.label} (вместо {previous_label})",
            rules_version=version.label,
        ),
    )
    return replace(version, status=PolicyStatus.ACTIVE, activated_by=officer.id, activated_at=now)


def _discard(
    rt: Runtime, repos: Repositories, officer: User, version: PolicyVersion
) -> PolicyVersion:
    if not repos.policies.set_status(
        version.id, PolicyStatus.DISCARDED, expected_status=PolicyStatus.DRAFT
    ):
        raise DuplicateError(CHANGED)
    write_audit(
        repos,
        rt.ids,
        rt.clock.now(),
        actor_of(officer),
        AuditDraft(
            action=AuditAction.POLICY_DISCARDED,
            summary=f"Отклонён черновик политики {version.label}",
            rules_version=version.label,
        ),
    )
    return replace(version, status=PolicyStatus.DISCARDED)


def _change(
    rt: Runtime, officer: User, version_id: UUID, target: PolicyStatus
) -> PolicyVersion | Refused | Forbidden:
    problem = _access(rt, officer, change=True)
    if problem is not None:
        return problem
    try:
        with rt.storage.transaction() as repos:
            version = repos.policies.find_by_id(version_id)
            if version is None or version.status is not PolicyStatus.DRAFT:
                return Refused(reason="Черновик уже обработан или не найден")
            return (
                _activate(rt, repos, officer, version)
                if target is PolicyStatus.ACTIVE
                else _discard(rt, repos, officer, version)
            )
    except DuplicateError:
        return Refused(reason=CHANGED)


def activate_policy(
    rt: Runtime, officer: User, version_id: UUID
) -> PolicyVersion | Refused | Forbidden:
    return _change(rt, officer, version_id, PolicyStatus.ACTIVE)


def discard_policy(
    rt: Runtime, officer: User, version_id: UUID
) -> PolicyVersion | Refused | Forbidden:
    return _change(rt, officer, version_id, PolicyStatus.DISCARDED)


def restore_policy(rt: Runtime, officer: User, label: str) -> PolicyVersion | Refused | Forbidden:
    problem = _access(rt, officer, change=True)
    if problem is not None:
        return problem
    try:
        with rt.storage.transaction() as repos:
            number = label_number(label)
            version = repos.policies.find_by_number(number) if number is not None else None
            if label != BUILTIN_LABEL and (
                version is None or version.status is not PolicyStatus.RETIRED
            ):
                return Refused(reason="Вернуть можно только выключенную или встроенную версию")
            params = version.params if version else BUILTIN_POLICY
            return _create(
                rt, repos, officer, PolicyDraft(params=params, note=f"Возврат к {label}")
            )
    except DuplicateError:
        return Refused(reason=CHANGED)


@value_object
class PolicyTransition:
    before: AutoOutcome
    after: AutoOutcome
    count: int


@value_object
class PolicyExample:
    application_id: UUID
    title: str
    amount: Money
    risk_points: int
    before: AutoOutcome
    after: AutoOutcome


@value_object
class PolicyBacktest:
    checked: int
    transitions: tuple[PolicyTransition, ...]
    approved_delta: int
    rejected_delta: int
    examples: tuple[PolicyExample, ...]
    unavailable: int = 0


def _example(
    rt: Runtime, application: Application, current: PolicyParams, proposed: PolicyParams
) -> PolicyExample | None:
    product = next((p for p in rt.products if p.code == application.product_code), None)
    if product is None:
        return None
    before = decide(decision_input(application, product, current)).outcome
    after = decide(decision_input(application, product, proposed)).outcome
    title = next(
        (str(e.value) for e in application.snapshot if e.code is FactCode.LEGAL_NAME), "Компания"
    )
    return PolicyExample(
        application_id=application.id,
        title=title,
        amount=(application.decision_terms or application.terms).amount,
        risk_points=application.risk_points,
        before=before,
        after=after,
    )


def _lost_original_terms(repos: Repositories, application: Application) -> bool:
    """Встречное предложение принято до сохранения исходных условий: честно сравнить нечем."""
    return application.decision_terms is None and any(
        event.action is AuditAction.COUNTER_ACCEPTED
        for event in repos.audit.list_for_application(application.id)
    )


def _backtest(rt: Runtime, repos: Repositories, params: PolicyParams) -> PolicyBacktest:
    current = active_policy(repos).params
    recent = repos.applications.list_recent(BACKTEST_STATUSES, BACKTEST_LIMIT)
    applications = tuple(a for a in recent if not _lost_original_terms(repos, a))
    rows = tuple(row for a in applications if (row := _example(rt, a, current, params)) is not None)
    transitions = tuple(
        PolicyTransition(
            before=before,
            after=after,
            count=sum(row.before is before and row.after is after for row in rows),
        )
        for before in AutoOutcome
        for after in AutoOutcome
    )
    return PolicyBacktest(
        checked=len(rows),
        transitions=transitions,
        approved_delta=sum(
            (r.after is AutoOutcome.APPROVE) - (r.before is AutoOutcome.APPROVE) for r in rows
        ),
        rejected_delta=sum(
            (r.after is AutoOutcome.REJECT) - (r.before is AutoOutcome.REJECT) for r in rows
        ),
        examples=tuple(row for row in rows if row.before is not row.after)[:EXAMPLE_LIMIT],
        unavailable=len(recent) - len(applications),
    )


def backtest_policy(
    rt: Runtime, officer: User, params: PolicyParams
) -> PolicyBacktest | Forbidden | Refused:
    problem = _access(rt, officer)
    if problem is not None:
        return problem
    with rt.storage.transaction() as repos:
        return _backtest(rt, repos, params)


@value_object
class PolicyItem:
    version: PolicyVersion
    creator: str
    activator: str | None


@value_object
class PolicyPage:
    current: EffectivePolicy
    active: PolicyItem | None
    draft: PolicyItem | None
    history: tuple[PolicyItem, ...]
    backtest: PolicyBacktest | None


def _item(repos: Repositories, version: PolicyVersion) -> PolicyItem:
    creator = repos.users.find_by_id(version.created_by)
    activator = repos.users.find_by_id(version.activated_by) if version.activated_by else None
    return PolicyItem(
        version=version,
        creator=creator.name.full if creator else "Специалист",
        activator=activator.name.full if activator else None,
    )


def policy_page(rt: Runtime, officer: User) -> PolicyPage | Forbidden | Refused:
    problem = _access(rt, officer)
    if problem is not None:
        return problem
    with rt.storage.transaction() as repos:
        active = repos.policies.active()
        draft = repos.policies.draft()
        return PolicyPage(
            current=active_policy(repos),
            active=_item(repos, active) if active else None,
            draft=_item(repos, draft) if draft else None,
            history=tuple(_item(repos, v) for v in repos.policies.list_all()),
            backtest=_backtest(rt, repos, draft.params) if draft else None,
        )
