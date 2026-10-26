"""Что если и решение сразу (docs/features/what-if/spec.md): расчёт теми же функциями, что и
настоящее решение, поэтому подсказка не расходится с ответом банка."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import UUID

from app.application.applications import (
    ApplicationCreated,
    ApplicationExists,
    SubmissionRefused,
    SubmissionRequest,
    submit_application,
)
from app.application.dossier import Dossier, load_dossier
from app.application.lifecycle import withdraw_application
from app.application.policy import active_policy
from app.application.queries import get_application
from app.application.results import NoAccess, Refused
from app.application.runtime import Runtime
from app.domain.base import value_object
from app.domain.credit import (
    Application,
    ApplicationStatus,
    NeedRequest,
    Product,
    RiskScore,
    Suitable,
)
from app.domain.dossier import User
from app.domain.facts import HISTORY_PRESENT, Fact, FactCode, SourceKind, Trust
from app.domain.money import Money, TermMonths
from app.domain.policy import PolicyParams
from app.logic.capacity import CapacityUse, credit_capacity
from app.logic.decision import approval_probability, instant_amount, terms_for
from app.logic.formatting import format_money
from app.logic.guidance import largest_fitting_amount
from app.logic.offers import evaluate_offers
from app.logic.scoring import find_monthly_revenue, find_risk, monthly_obligations
from app.logic.snapshot import Snapshot

HYPOTHETICAL_ID = UUID(int=0)


@value_object
class WhatIf:
    """Значения, которые клиент меняет в «что если»."""

    revenue_12m: Money
    monthly_payments: Money
    tax_debt: bool


@value_object
class Outlook:
    """Что видно клиенту при одних данных. Вероятность и решение сразу есть только в
    расширенном режиме процесса: в режиме спецификации автоматических решений нет."""

    suitable: int
    largest_fitting: Money | None
    instant: Money | None
    probability: int | None


@value_object
class WhatIfView:
    now: Outlook
    then: Outlook
    gone: tuple[str, ...]
    added: tuple[str, ...]


def current_what_if(dossier: Dossier) -> WhatIf:
    snapshot = dossier.snapshot
    revenue = snapshot.find_money(FactCode.REVENUE_12M) or Money(amount=Decimal(0))
    return WhatIf(
        revenue_12m=revenue,
        monthly_payments=Money(amount=monthly_obligations(snapshot)),
        tax_debt=bool(snapshot.find_bool(FactCode.HAS_TAX_DEBT)),
    )


def _with_value(snapshot: Snapshot, code: FactCode, *, value: str | bool) -> tuple[Fact, ...]:
    facts = tuple(f for f in snapshot.facts if f.code is not code)
    known = snapshot.find(code)
    if known is not None:
        return (*facts, replace(known, value=value))
    return (
        *facts,
        Fact(
            id=HYPOTHETICAL_ID,
            company_id=HYPOTHETICAL_ID,
            code=code,
            value=value,
            source=SourceKind.CLIENT,
            trust=Trust.DECLARED,
            obtained_at=snapshot.built_at,
        ),
    )


def _set(snapshot: Snapshot, code: FactCode, value: str | bool) -> Snapshot:  # noqa: FBT001 — значение факта
    return replace(snapshot, facts=_with_value(snapshot, code, value=value))


def hypothetical(snapshot: Snapshot, change: WhatIf) -> Snapshot:
    """Снимок с изменёнными значениями; платежи меняются и в данных бюро, если они есть: по ним
    банк считает нагрузку."""
    payments = str(change.monthly_payments.amount)
    view = _set(snapshot, FactCode.REVENUE_12M, str(change.revenue_12m.amount))
    view = _set(view, FactCode.DECLARED_MONTHLY_PAYMENTS, payments)
    if view.find(FactCode.BUREAU_MONTHLY_PAYMENTS) is not None:
        view = _set(view, FactCode.BUREAU_MONTHLY_PAYMENTS, payments)
    return _set(view, FactCode.HAS_TAX_DEBT, change.tax_debt)


def _fits_term(product: Product, term: TermMonths, score: RiskScore) -> bool:
    within = product.min_term.value <= term.value <= product.max_term.value
    return within and score.points >= product.min_score


@value_object
class InstantData:
    snapshot: Snapshot
    score: RiskScore
    monthly: Decimal
    policy: PolicyParams


def _instant(product: Product, term: TermMonths, data: InstantData) -> Money | None:
    return instant_amount(
        product,
        term,
        data.score.points,
        data.monthly,
        has_history=data.snapshot.find_text(FactCode.BUREAU_HISTORY) == HISTORY_PRESENT,
        delinquencies=data.snapshot.find_int(FactCode.BUREAU_DELINQUENCIES_12M) or 0,
        policy=data.policy,
    )


def _rate(product: Product, score: RiskScore, need: NeedRequest) -> Decimal:
    return terms_for(product, score.points, need.amount, need.term).annual_rate


def _largest(amounts: list[Money | None]) -> Money | None:
    known = [amount for amount in amounts if amount is not None]
    return max(known, key=lambda money: money.amount) if known else None


@value_object
class Standing:
    """Что не зависит от гипотезы: дата, занятый лимит и действующая политика."""

    today: date
    used: int
    policy: PolicyParams


def _outlook(
    rt: Runtime, snapshot: Snapshot, need: NeedRequest, standing: Standing
) -> tuple[Outlook, RiskScore] | None:
    today, used, policy = standing.today, standing.used, standing.policy
    score = find_risk(snapshot, today)
    monthly = find_monthly_revenue(snapshot)
    if score is None or monthly is None:
        return None
    products = tuple(p for p in rt.products if _fits_term(p, need.term, score))
    capacity = CapacityUse(capacity=credit_capacity(score.points), used=used)
    verdicts = evaluate_offers(rt.products, need, score, monthly, capacity)
    fitting = [
        largest_fitting_amount(p, _rate(p, score, need), need.term, monthly) for p in products
    ]
    extended = rt.extended_process
    data = InstantData(snapshot=snapshot, score=score, monthly=monthly, policy=policy)
    instant = _largest([_instant(p, need.term, data) for p in products]) if extended else None
    outlook = Outlook(
        suitable=sum(isinstance(v, Suitable) for v in verdicts),
        largest_fitting=_largest(fitting),
        instant=instant,
        probability=approval_probability(score.points) if extended else None,
    )
    return outlook, score


def what_if(rt: Runtime, dossier: Dossier, need: NeedRequest, change: WhatIf) -> WhatIfView | None:
    """Сравнение «сейчас → если»; ничего не сохраняет."""
    if not dossier.readiness.offers_available:
        return None
    today = rt.clock.now().date()
    used = dossier.used_capacity
    with rt.storage.transaction() as repos:
        policy = active_policy(repos).params
    standing = Standing(today=today, used=used, policy=policy)
    now = _outlook(rt, dossier.snapshot, need, standing)
    then = _outlook(rt, hypothetical(dossier.snapshot, change), need, standing)
    if now is None or then is None:
        return None
    before, after = set(now[1].reasons), set(then[1].reasons)
    return WhatIfView(
        now=now[0],
        then=then[0],
        gone=tuple(r for r in now[1].reasons if r not in after),
        added=tuple(r for r in then[1].reasons if r not in before),
    )


def instant_amounts(
    rt: Runtime, dossier: Dossier, term: TermMonths
) -> tuple[tuple[str, Money], ...]:
    """Сумма решения сразу по продуктам, подходящим на этом сроке; пусто в режиме спецификации."""
    if not rt.extended_process or not dossier.readiness.offers_available:
        return ()
    snapshot = dossier.snapshot
    score = find_risk(snapshot, rt.clock.now().date())
    monthly = find_monthly_revenue(snapshot)
    if score is None or monthly is None:
        return ()
    with rt.storage.transaction() as repos:
        policy = active_policy(repos).params
    data = InstantData(snapshot=snapshot, score=score, monthly=monthly, policy=policy)
    pairs = ((p.code, _instant(p, term, data)) for p in rt.products if _fits_term(p, term, score))
    return tuple((code, amount) for code, amount in pairs if amount is not None)


NOT_WAITING = "Заявка уже не ждёт специалиста: решение сразу для неё не нужно"
NO_INSTANT = "Решение сразу сейчас недоступно: условия по вашим данным изменились"

type SwitchResult = ApplicationCreated | ApplicationExists | SubmissionRefused | Refused | NoAccess


def instant_for(rt: Runtime, dossier: Dossier, application: Application) -> Money | None:
    """Сумма решения сразу вместо заявки, которая ждёт специалиста; только если она меньше."""
    if application.status is not ApplicationStatus.MANUAL_REVIEW or not dossier.is_owner:
        return None
    found = dict(instant_amounts(rt, dossier, application.term))
    amount = found.get(application.product_code)
    if amount is None or amount.amount >= application.amount.amount:
        return None
    return amount


def _refusal(rt: Runtime, dossier: Dossier, application: Application) -> Refused | None:
    if application.status is not ApplicationStatus.MANUAL_REVIEW:
        return Refused(reason=NOT_WAITING)
    if instant_for(rt, dossier, application) is None:
        return Refused(reason=NO_INSTANT)
    return None


def _owned_waiting(
    rt: Runtime, user: User, application_id: UUID
) -> tuple[Application, Dossier] | NoAccess:
    card = get_application(rt, user, application_id)
    if isinstance(card, NoAccess) or not card.is_owner:
        return NoAccess()
    dossier = load_dossier(rt, user, card.application.company_id)
    if isinstance(dossier, NoAccess):
        return dossier
    return card.application, dossier


def switch_to_instant(
    rt: Runtime, user: User, application_id: UUID, request_key: str
) -> SwitchResult:
    """Отзывает заявку, которая ждёт специалиста, и подаёт новую на сумму решения сразу.

    Сумма пересчитывается по текущему досье до отзыва; повтор с тем же ключом возвращает уже
    поданную заявку."""
    found = _owned_waiting(rt, user, application_id)
    if isinstance(found, NoAccess):
        return found
    application, dossier = found
    with rt.storage.transaction() as repos:
        existing = repos.applications.find_by_key(application.company_id, request_key)
    if existing is not None:
        return ApplicationExists(application=existing)
    amount = instant_for(rt, dossier, application)
    refusal = _refusal(rt, dossier, application)
    if refusal is not None or amount is None:
        return refusal or Refused(reason=NO_INSTANT)
    return _replace(rt, user, application, amount, request_key)


def _replace(
    rt: Runtime, user: User, application: Application, amount: Money, request_key: str
) -> SwitchResult:
    summary = f"Клиент отозвал заявку, чтобы получить решение сразу на {format_money(amount)}"
    withdrawn = withdraw_application(rt, user, application.id, summary=summary)
    if isinstance(withdrawn, Refused | NoAccess):
        return withdrawn
    submission = SubmissionRequest(
        company_id=application.company_id,
        product_code=application.product_code,
        need=NeedRequest(amount=amount, term=application.term),
        request_key=request_key,
    )
    return submit_application(rt, user, submission)
