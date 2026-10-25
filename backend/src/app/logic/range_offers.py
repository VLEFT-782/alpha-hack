"""Подбор по диапазону суммы и срока «от — до» (docs/features/offer-card/spec.md).

Для каждого продукта берётся самый длинный срок из диапазона и по нему несколько отдельных
предложений на разные суммы внутри диапазона: от наименьшей до наибольшей, при которой платёж не
больше 40% выручки. Каждое предложение это отдельная карточка со своим платежом. Нет ни одной
подходящей точки: продукт не подходит, одна карточка с причиной.
"""

from decimal import ROUND_HALF_UP, Decimal

from app.domain.credit import NeedRequest, OfferVerdict, Product, RiskScore, Suitable, Unsuitable
from app.domain.money import Money, TermMonths
from app.logic.capacity import CapacityUse
from app.logic.guidance import largest_fitting_amount
from app.logic.offers import annual_rate, evaluate_offer, evaluate_offers

NO_POINT = "В выбранном диапазоне суммы и срока нет подходящих условий"
LADDER_POINTS = 3
SMALL_SPAN = Decimal(2_000_000)
MEDIUM_SPAN = Decimal(10_000_000)
STEPS = (Decimal(50_000), Decimal(250_000), Decimal(1_000_000))


def _step(span: Decimal) -> Decimal:
    if span < SMALL_SPAN:
        return STEPS[0]
    return STEPS[1] if span < MEDIUM_SPAN else STEPS[2]


def ladder(low: Decimal, high: Decimal) -> tuple[Decimal, ...]:
    """Суммы отдельных предложений: наименьшая, круглая середина и наибольшая."""
    if low >= high:
        return (high,)
    step = _step(high - low)
    middle = ((low + high) / 2 / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step
    points = [low, middle, high][:LADDER_POINTS]
    return tuple(sorted({point for point in points if low <= point <= high}))


def _bounds(
    product: Product, need: NeedRequest, score: RiskScore, monthly_revenue: Decimal
) -> tuple[Decimal, Decimal, TermMonths] | None:
    """Наименьшая и наибольшая подходящие суммы и срок продукта внутри диапазона клиента."""
    term_hi = min(need.term.value, product.max_term.value)
    term_lo = max((need.term_min or need.term).value, product.min_term.value)
    amount_hi = min(need.amount.amount, product.max_amount.amount)
    amount_lo = max((need.amount_min or need.amount).amount, product.min_amount.amount)
    if term_lo > term_hi or amount_lo > amount_hi:
        return None
    term = TermMonths(value=term_hi)
    fit = largest_fitting_amount(product, annual_rate(product, score), term, monthly_revenue)
    if fit is None:
        return None
    highest = min(amount_hi, fit.amount)
    return (amount_lo, highest, term) if highest >= amount_lo else None


def _offers(
    product: Product,
    need: NeedRequest,
    score: RiskScore,
    monthly_revenue: Decimal,
    capacity: CapacityUse | None,
) -> tuple[OfferVerdict, ...]:
    found = _bounds(product, need, score, monthly_revenue)
    if found is None:
        upper = NeedRequest(amount=need.amount, term=need.term)
        verdict = evaluate_offer(product, upper, score, monthly_revenue, capacity)
        if isinstance(verdict, Suitable):
            return (Unsuitable(product=product, reasons=(NO_POINT,)),)
        return (verdict,)
    low, high, term = found
    best = evaluate_offer(
        product, NeedRequest(amount=Money(amount=high), term=term), score, monthly_revenue, capacity
    )
    if not isinstance(best, Suitable):
        return (best,)
    return tuple(
        evaluate_offer(
            product,
            NeedRequest(amount=Money(amount=amount), term=term),
            score,
            monthly_revenue,
            capacity,
        )
        for amount in ladder(low, high)
    )


def evaluate_range(
    products: tuple[Product, ...],
    need: NeedRequest,
    score: RiskScore,
    monthly_revenue: Decimal,
    capacity: CapacityUse | None = None,
) -> tuple[OfferVerdict, ...]:
    """Без нижних границ это обычный подбор: одно предложение на продукт по точным значениям."""
    if not need.is_range:
        return evaluate_offers(products, need, score, monthly_revenue, capacity)
    return tuple(
        verdict
        for product in products
        for verdict in _offers(product, need, score, monthly_revenue, capacity)
    )
