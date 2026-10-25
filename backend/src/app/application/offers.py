from datetime import date
from decimal import Decimal

from app.application.dossier import Dossier
from app.domain.base import value_object
from app.domain.credit import NeedRequest, OfferVerdict, Product, RiskScore
from app.domain.money import Money, TermMonths
from app.logic.capacity import CapacityUse, credit_capacity
from app.logic.range_offers import evaluate_range
from app.logic.scoring import find_monthly_revenue, find_risk

DEFAULT_AMOUNT = Decimal(1_000_000)
DEFAULT_TERM_MONTHS = 24
AMOUNT_STEP = Decimal(50_000)


@value_object
class NeedBounds:
    """Границы ползунков: от самого узкого минимума до самого широкого максимума каталога."""

    min_amount: Money
    max_amount: Money
    min_term: TermMonths
    max_term: TermMonths
    amount_step: Money


@value_object
class OffersView:
    dossier: Dossier
    score: RiskScore
    need: NeedRequest
    verdicts: tuple[OfferVerdict, ...]
    capacity: CapacityUse | None = None


@value_object
class OffersUnavailable:
    """Предложения показать нельзя: нет выручки или компания не может получать кредит."""

    dossier: Dossier


def need_bounds(products: tuple[Product, ...]) -> NeedBounds:
    return NeedBounds(
        min_amount=min((product.min_amount for product in products), key=lambda m: m.amount),
        max_amount=max((product.max_amount for product in products), key=lambda m: m.amount),
        min_term=min((product.min_term for product in products), key=lambda t: t.value),
        max_term=max((product.max_term for product in products), key=lambda t: t.value),
        amount_step=Money(amount=AMOUNT_STEP),
    )


def default_need(bounds: NeedBounds) -> NeedRequest:
    amount = min(max(DEFAULT_AMOUNT, bounds.min_amount.amount), bounds.max_amount.amount)
    term = min(max(DEFAULT_TERM_MONTHS, bounds.min_term.value), bounds.max_term.value)
    return NeedRequest(amount=Money(amount=amount), term=TermMonths(value=term))


def calculate_offers(
    products: tuple[Product, ...],
    dossier: Dossier,
    need: NeedRequest,
    today: date,
) -> OffersView | OffersUnavailable:
    """Список продуктов с вердиктом для запроса клиента на текущем снимке фактов."""
    score = find_risk(dossier.snapshot, today)
    monthly_revenue = find_monthly_revenue(dossier.snapshot)
    if score is None or monthly_revenue is None or not dossier.readiness.offers_available:
        return OffersUnavailable(dossier=dossier)
    capacity = CapacityUse(capacity=credit_capacity(score.points), used=dossier.used_capacity)
    verdicts = evaluate_range(products, need, score, monthly_revenue, capacity)
    return OffersView(dossier=dossier, score=score, need=need, verdicts=verdicts, capacity=capacity)
