"""Рабочее место кредитного специалиста: очередь ручного рассмотрения и решение (REQ-FUN-017)."""

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

from app.application.audit import AuditDraft, actor_of
from app.application.lifecycle import (
    CHANGED_ELSEWHERE,
    EXTENDED_ONLY,
    Change,
    Moved,
    advance,
    commit,
    terms_text,
)
from app.application.policy import active_policy, resolve_recorded_policy
from app.application.results import Forbidden, NoAccess, Refused
from app.application.runtime import Runtime
from app.domain.audit import (
    AuditAction,
    AuditEvent,
    AuditScope,
    Decider,
    decided_by,
    last_decision,
)
from app.domain.base import InvariantError, require, value_object
from app.domain.credit import Application, ApplicationStatus, Product, Terms
from app.domain.dossier import Company, User, UserRole
from app.domain.facts import FactCode
from app.domain.money import Money, TermMonths, parse_money
from app.domain.policy import BUILTIN_POLICY
from app.logic.decision import (
    AutoDecision,
    AutoOutcome,
    RuleCheck,
    decide,
    decision_input,
    explain,
    suggest_amount,
    terms_for,
)
from app.logic.opinion import DECIDED_STATUSES, Advice, Opinion, second_opinion
from app.logic.risk_model import Assessment, assess
from app.ports.repositories import Repositories

QUEUE_LIMIT = 200
MAX_NOTE_LENGTH = 1000
ALL_STATUSES = tuple(ApplicationStatus)
SYSTEM_LABEL = "Система"


class OfficerOutcome(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    COUNTER = "counter"


@value_object
class OfficerDecision:
    outcome: OfficerOutcome
    note: str
    amount: Money | None = None
    term: TermMonths | None = None

    def __post_init__(self) -> None:
        require(len(self.note) <= MAX_NOTE_LENGTH, "Комментарий не длиннее 1000 знаков")
        require(bool(self.note.strip()), "Укажите основание решения: клиент увидит его")
        require(
            self.outcome is not OfficerOutcome.COUNTER
            or (self.amount is not None and self.term is not None),
            "Для других условий укажите сумму и срок",
        )


@value_object
class QueueItem:
    application: Application
    title: str
    inn: str
    assignee_name: str | None
    waiting_for: timedelta | None = None
    overdue: bool = False


@value_object
class ReviewQueue:
    waiting: tuple[QueueItem, ...]
    mine: tuple[QueueItem, ...]
    recent: tuple[QueueItem, ...]
    review_sla: timedelta = timedelta(minutes=30)

    @property
    def overdue_count(self) -> int:
        return sum(item.overdue for item in (*self.waiting, *self.mine))


@value_object
class HistoryLine:
    event: AuditEvent
    actor_label: str


@value_object
class BankCard:
    application: Application
    company: Company
    title: str
    client: User | None
    product: Product | None
    assignee_name: str | None
    history: tuple[HistoryLine, ...]
    decision: AutoDecision | None
    monthly_revenue: Decimal
    suggestion: Money | None
    extended: bool = False
    rules: tuple[RuleCheck, ...] = ()
    rules_version: str | None = None
    opinion: Opinion | None = None
    opinion_titles: tuple[tuple[UUID, str], ...] = ()
    assessment: Assessment | None = None
    auto_payment_share: Decimal = BUILTIN_POLICY.auto_payment_share

    @property
    def decided_label(self) -> str | None:
        """«Решено системой» или «Решено: ФИО» по последней записи решения в истории."""
        found = last_decision(tuple(line.event for line in self.history))
        if found is None:
            return None
        if decided_by(found) is Decider.SYSTEM:
            return "Решено системой"
        label = next(line.actor_label for line in self.history if line.event is found)
        return f"Решено: {label}"

    @property
    def auto_event(self) -> AuditEvent | None:
        return next(
            (
                line.event
                for line in reversed(self.history)
                if line.event.action is AuditAction.AUTO_DECISION
            ),
            None,
        )

    @property
    def payment_share(self) -> Decimal | None:
        """Доля платежа в среднемесячной выручке, в процентах."""
        if self.monthly_revenue <= 0:
            return None
        share = self.application.monthly_payment.amount / self.monthly_revenue * 100
        return share.quantize(Decimal("0.1"))

    @property
    def show_suggestion(self) -> bool:
        return (
            self.suggestion is not None and self.suggestion.amount < self.application.amount.amount
        )

    @property
    def can_decide(self) -> bool:
        return self.application.status is ApplicationStatus.MANUAL_REVIEW


def _is_officer(user: User) -> bool:
    return user.role is UserRole.CREDIT_OFFICER


def company_title(application: Application, company: Company | None) -> str:
    name = next((e.value for e in application.snapshot if e.code is FactCode.LEGAL_NAME), None)
    if name is not None:
        return str(name)
    return f"Компания, ИНН {company.inn.value}" if company else "Компания"


def _user_label(repos: Repositories, user_id: UUID | None) -> str | None:
    if user_id is None:
        return None
    user = repos.users.find_by_id(user_id)
    return user.name.full if user else None


@value_object
class QueueClock:
    """Сейчас и норма рассмотрения: по ним считается, сколько заявка ждёт и не просрочена ли."""

    now: datetime
    sla: timedelta


def _item(repos: Repositories, application: Application, clock: QueueClock) -> QueueItem:
    company = repos.companies.find_by_id(application.company_id)
    waiting = application.status is ApplicationStatus.MANUAL_REVIEW
    age = clock.now - application.created_at if waiting else None
    return QueueItem(
        application=application,
        title=company_title(application, company),
        inn=company.inn.value if company else "",
        assignee_name=_user_label(repos, application.assignee_id),
        waiting_for=age,
        overdue=age is not None and age > clock.sla,
    )


def review_queue(rt: Runtime, officer: User) -> ReviewQueue | Forbidden:
    """Очередь: заявки на ручном рассмотрении от старых к новым; мои; последние по всем статусам."""
    if not _is_officer(officer):
        return Forbidden()
    clock = QueueClock(now=rt.clock.now(), sla=rt.ops.review_sla)
    with rt.storage.transaction() as repos:
        manual = repos.applications.list_by_status((ApplicationStatus.MANUAL_REVIEW,), QUEUE_LIMIT)
        waiting = tuple(_item(repos, a, clock) for a in manual if a.assignee_id is None)
        mine = tuple(_item(repos, a, clock) for a in manual if a.assignee_id == officer.id)
        recent = tuple(
            _item(repos, a, clock)
            for a in repos.applications.list_recent(ALL_STATUSES, QUEUE_LIMIT)
        )
    return ReviewQueue(waiting=waiting, mine=mine, recent=recent, review_sla=clock.sla)


def _history(repos: Repositories, events: tuple[AuditEvent, ...]) -> tuple[HistoryLine, ...]:
    return tuple(
        HistoryLine(event=event, actor_label=_user_label(repos, event.actor_id) or SYSTEM_LABEL)
        for event in events
    )


def _assessment(rt: Runtime, application: Application) -> Assessment | None:
    """Справка модели по снимку заявки; сбой модели не мешает открыть карточку."""
    if rt.risk_model is None:
        return None
    facts = {entry.code: entry.value for entry in application.snapshot}
    amount = application.amount.amount
    try:
        return assess(rt.risk_model, facts, amount, application.created_at.date())
    except (ArithmeticError, IndexError, KeyError, TypeError, ValueError):
        return None


def _card(rt: Runtime, repos: Repositories, application: Application) -> BankCard | NoAccess:
    company = repos.companies.find_by_id(application.company_id)
    if company is None:
        return NoAccess()
    product = next((p for p in rt.products if p.code == application.product_code), None)
    policy = active_policy(repos)
    data = decision_input(application, product, policy.params) if product else None
    revenue = data.monthly_revenue if data else Decimal(0)
    # Правила автоматического решения и подсказка суммы нужны только расширенному режиму.
    manual = application.status is ApplicationStatus.MANUAL_REVIEW
    decision = decide(data) if data and rt.extended_process and manual else None
    opinion = _opinion(repos, application) if manual else None
    suggestion = (
        suggest_amount(product, application.terms, revenue, policy.params)
        if product and revenue > 0 and rt.extended_process
        else None
    )
    return BankCard(
        application=application,
        company=company,
        title=company_title(application, company),
        client=repos.users.find_by_id(application.created_by),
        product=product,
        assignee_name=_user_label(repos, application.assignee_id),
        history=_history(repos, repos.audit.list_for_application(application.id)),
        decision=decision,
        monthly_revenue=revenue,
        suggestion=suggestion,
        extended=rt.extended_process,
        rules=explain(data) if data and rt.extended_process else (),
        rules_version=policy.label if rt.extended_process else None,
        opinion=opinion,
        opinion_titles=_titles(repos, opinion),
        assessment=_assessment(rt, application),
        auto_payment_share=policy.params.auto_payment_share,
    )


DECIDED_LIMIT = 500
ADVICE_TEXT = MappingProxyType(
    {
        Advice.APPROVE: "одобрить",
        Advice.REJECT: "отказать",
        Advice.COUNTER: "предложить другие условия",
    }
)
OUTCOME_ADVICE = MappingProxyType(
    {
        OfficerOutcome.APPROVE: Advice.APPROVE,
        OfficerOutcome.REJECT: Advice.REJECT,
        OfficerOutcome.COUNTER: Advice.COUNTER,
    }
)


def _opinion(repos: Repositories, application: Application) -> Opinion:
    """Второе мнение по решённым заявкам банка (docs/features/second-opinion/spec.md)."""
    decided = repos.applications.list_recent(DECIDED_STATUSES, DECIDED_LIMIT)
    return second_opinion(application, decided)


def _titles(repos: Repositories, opinion: Opinion | None) -> tuple[tuple[UUID, str], ...]:
    if opinion is None:
        return ()
    return tuple(
        (
            n.application.id,
            company_title(n.application, repos.companies.find_by_id(n.application.company_id)),
        )
        for n in opinion.nearest
    )


def _with_opinion(
    change: Change | Refused, advice: Advice | None, outcome: OfficerOutcome
) -> Change | Refused:
    """К записи о решении добавляется, совпало ли оно с советом второго мнения."""
    if isinstance(change, Refused) or advice is None or advice not in ADVICE_TEXT:
        return change
    verdict = "совпало" if OUTCOME_ADVICE[outcome] is advice else "не совпало"
    summary = f"{change.audit.summary} · второе мнение: {ADVICE_TEXT[advice]}, {verdict}"
    return replace(change, audit=replace(change.audit, summary=summary))


def get_bank_card(
    rt: Runtime, officer: User, application_id: UUID
) -> BankCard | NoAccess | Forbidden:
    if not _is_officer(officer):
        return Forbidden()
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        if application is None:
            return NoAccess()
        return _card(rt, repos, application)


type ReviewResult = Moved | Refused | NoAccess | Forbidden
type ChangeBuilder = Callable[[Application], Change | Refused]


def _apply(rt: Runtime, officer: User, application_id: UUID, build: ChangeBuilder) -> ReviewResult:
    """Общий порядок действий специалиста: роль, заявка, проверка, сохранение с версией."""
    if not _is_officer(officer):
        return Forbidden()
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        change = build(application) if application else NoAccess()
        if isinstance(change, Change) and not commit(repos, rt.ids, actor_of(officer), change):
            change = Refused(reason=CHANGED_ELSEWHERE)
    return Moved(application=change.after) if isinstance(change, Change) else change


class Assignment(StrEnum):
    TAKE = "take"
    RELEASE = "release"


def _assignment(rt: Runtime, officer: User, assignment: Assignment) -> ChangeBuilder:
    take = assignment is Assignment.TAKE

    def build(application: Application) -> Change | Refused:
        if application.status is not ApplicationStatus.MANUAL_REVIEW:
            return Refused(reason="Заявка уже не на ручном рассмотрении")
        if application.assignee_id != (None if take else officer.id):
            busy = "Заявку уже взял другой специалист" if take else "Заявка закреплена не за вами"
            return Refused(reason=busy)
        after = replace(
            advance(application, rt.clock.now()), assignee_id=officer.id if take else None
        )
        action = AuditAction.REVIEW_TAKEN if take else AuditAction.REVIEW_RELEASED
        summary = "Специалист взял заявку" if take else "Специалист вернул заявку в очередь"
        audit = AuditDraft(action=action, summary=summary)
        return Change(before=application, after=after, audit=audit)

    return build


def take_application(rt: Runtime, officer: User, application_id: UUID) -> ReviewResult:
    return _apply(rt, officer, application_id, _assignment(rt, officer, Assignment.TAKE))


def release_application(rt: Runtime, officer: User, application_id: UUID) -> ReviewResult:
    return _apply(rt, officer, application_id, _assignment(rt, officer, Assignment.RELEASE))


def _decided(rt: Runtime, application: Application, decision: OfficerDecision) -> Change | Refused:
    note = decision.note.strip()
    reason = note or None
    base = advance(application, rt.clock.now())
    if decision.outcome is OfficerOutcome.APPROVE:
        after = replace(base, status=ApplicationStatus.APPROVED, client_note=note)
        audit = AuditDraft(
            action=AuditAction.APPROVED, summary="Специалист одобрил заявку", reason=reason
        )
        return Change(before=application, after=after, audit=audit)
    if decision.outcome is OfficerOutcome.REJECT:
        after = replace(base, status=ApplicationStatus.REJECTED, client_note=note)
        audit = AuditDraft(action=AuditAction.REJECTED, summary="Специалист отказал", reason=reason)
        return Change(before=application, after=after, audit=audit)
    return _counter(rt, application, decision, base)


def _counter_terms(
    rt: Runtime, application: Application, decision: OfficerDecision
) -> Terms | Refused:
    """Условия «других условий» для заявки; отказ, если режим выключен или условия неверны."""
    product = next((p for p in rt.products if p.code == application.product_code), None)
    problem = None
    if not rt.extended_process:
        problem = EXTENDED_ONLY
    elif product is None or decision.amount is None or decision.term is None:
        problem = "Для других условий нужен продукт из каталога, сумма и срок"
    elif not product.fits(decision.amount, decision.term):
        problem = "Сумма или срок вне пределов продукта"
    elif decision.amount.amount > application.amount.amount:
        problem = "Другие условия не могут предполагать сумму больше запрошенной"
    if problem is not None or product is None or decision.amount is None or decision.term is None:
        return Refused(reason=problem or "Для других условий нужны сумма и срок")
    offer = terms_for(product, application.risk_points, decision.amount, decision.term)
    if offer.amount == application.amount and offer.term == application.term:
        return Refused(reason="Другие условия должны отличаться от запрошенных")
    return offer


def _counter(
    rt: Runtime, application: Application, decision: OfficerDecision, base: Application
) -> Change | Refused:
    offer = _counter_terms(rt, application, decision)
    if isinstance(offer, Refused):
        return offer
    after = replace(
        base, status=ApplicationStatus.COUNTER_OFFER, offer=offer, client_note=decision.note.strip()
    )
    audit = AuditDraft(
        action=AuditAction.COUNTER_OFFERED,
        summary=f"Специалист предложил другие условия: {terms_text(offer)}",
        reason=decision.note.strip(),
    )
    return Change(before=application, after=after, audit=audit)


def decide_application(
    rt: Runtime, officer: User, application_id: UUID, decision: OfficerDecision
) -> ReviewResult:
    """Ручное решение: одобрить, отказать или предложить другие условия. Повтор не дублирует."""

    with rt.storage.transaction() as repos:
        current = repos.applications.find_by_id(application_id)
        advice = _opinion(repos, current).advice if current is not None else None

    def build(application: Application) -> Change | Refused:
        if application.status is not ApplicationStatus.MANUAL_REVIEW:
            return Refused(reason="Решение по заявке уже принято")
        if application.assignee_id != officer.id:
            return Refused(reason="Сначала возьмите заявку в работу")
        return _with_opinion(_decided(rt, application, decision), advice, decision.outcome)

    return _apply(rt, officer, application_id, build)


def _scope_of(staff: User) -> AuditScope:
    return AuditScope.APPLICATIONS if staff.role is UserRole.CREDIT_OFFICER else AuditScope.SUPPORT


def recent_audit(rt: Runtime, staff: User, limit: int) -> tuple[HistoryLine, ...] | Forbidden:
    """Последние записи журнала аудита, которые разрешено видеть роли сотрудника."""
    if not staff.is_staff:
        return Forbidden()
    with rt.storage.transaction() as repos:
        return _history(repos, repos.audit.list_recent(_scope_of(staff), limit))


def list_recent_applications(
    rt: Runtime, officer: User, status: ApplicationStatus
) -> tuple[QueueItem, ...] | Forbidden:
    """Заявки в одном состоянии, сначала недавно изменённые (не больше QUEUE_LIMIT)."""
    if not _is_officer(officer):
        return Forbidden()
    clock = QueueClock(now=rt.clock.now(), sla=rt.ops.review_sla)
    with rt.storage.transaction() as repos:
        return tuple(
            _item(repos, a, clock) for a in repos.applications.list_recent((status,), QUEUE_LIMIT)
        )


@value_object
class RawDecision:
    """Решение специалиста как пришло из формы или API: строки без проверки."""

    outcome: str
    note: str
    amount: str
    term: str


AMOUNT_PATTERN = re.compile(r"\d{1,12}([.,]\d{1,2})?")


def _amount_text(raw: str) -> str:
    text = raw.replace(" ", "").replace("\u00a0", "")
    if AMOUNT_PATTERN.fullmatch(text) is None:
        raise InvariantError("Сумма в рублях цифрами, не больше двух знаков после запятой")
    return text


def _whole_months(raw: str) -> int:
    try:
        return int(raw)
    except ValueError as error:
        raise InvariantError("Срок: целое число месяцев") from error


def parse_officer_decision(raw: RawDecision) -> OfficerDecision:
    """Единственный разбор решения специалиста; сумма и срок нужны только для других условий."""
    try:
        outcome = OfficerOutcome(raw.outcome)
    except ValueError as error:
        raise InvariantError("Выберите исход: одобрить, другие условия или отказать") from error
    if outcome is not OfficerOutcome.COUNTER:
        return OfficerDecision(outcome=outcome, note=raw.note)
    amount = parse_money(_amount_text(raw.amount))
    term = TermMonths(value=_whole_months(raw.term))
    return OfficerDecision(outcome=outcome, note=raw.note, amount=amount, term=term)


STATUS_OF_OUTCOME = MappingProxyType(
    {
        AutoOutcome.APPROVE: ApplicationStatus.APPROVED.value,
        AutoOutcome.REJECT: ApplicationStatus.REJECTED.value,
        AutoOutcome.MANUAL: ApplicationStatus.MANUAL_REVIEW.value,
    }
)


@value_object
class Replay:
    """Пересчёт автоматического решения по сохранённому снимку и сравнение с записанным."""

    recorded_status: str | None
    recomputed_status: str
    recorded_version: str | None
    current_version: str

    @property
    def matches(self) -> bool:
        return self.recorded_status == self.recomputed_status

    @property
    def version_changed(self) -> bool:
        return self.recorded_version is not None and self.recorded_version != self.current_version


def _recompute(
    rt: Runtime, repos: Repositories, application: Application, events: tuple[AuditEvent, ...]
) -> Replay | Refused:
    product = next((p for p in rt.products if p.code == application.product_code), None)
    recorded = next((e for e in reversed(events) if e.action is AuditAction.AUTO_DECISION), None)
    if product is None or recorded is None:
        return Refused(reason="По этой заявке нет автоматического решения: пересчитывать нечего")
    if application.decision_terms is None and any(
        event.action is AuditAction.COUNTER_ACCEPTED for event in events
    ):
        return Refused(reason="Исходные условия автоматического решения не сохранены")
    policy = resolve_recorded_policy(repos, recorded.rules_version or "")
    if policy is None:
        return Refused(reason=f"Версия правил {recorded.rules_version or 'не указана'} не найдена")
    outcome = decide(decision_input(application, product, policy.params)).outcome
    return Replay(
        recorded_status=recorded.to_status,
        recomputed_status=STATUS_OF_OUTCOME[outcome],
        recorded_version=recorded.rules_version,
        current_version=active_policy(repos).label,
    )


def replay_decision(
    rt: Runtime, officer: User, application_id: UUID
) -> Replay | NoAccess | Forbidden | Refused:
    """Только расширенный режим: в режиме спецификации автоматических решений нет."""
    if not _is_officer(officer):
        return Forbidden()
    if not rt.extended_process:
        return Refused(reason=EXTENDED_ONLY)
    with rt.storage.transaction() as repos:
        application = repos.applications.find_by_id(application_id)
        events = repos.audit.list_for_application(application_id) if application else ()
        if application is None:
            return NoAccess()
        return _recompute(rt, repos, application, events)
