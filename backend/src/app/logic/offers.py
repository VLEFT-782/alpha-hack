from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from app.domain.base import value_object
from app.domain.credit import (
    NeedRequest,
    OfferVerdict,
    Product,
    RiskGrade,
    RiskScore,
    Suitable,
    Unsuitable,
)
from app.domain.money import KOPECK, Money, TermMonths
from app.logic.capacity import CapacityUse, capacity_reason
from app.logic.formatting import format_money

MONTHS_IN_YEAR = Decimal(12)
PERCENT = Decimal(100)
MAX_PAYMENT_SHARE = Decimal("0.4")
RATE_PREMIUM = {
    RiskGrade.LOW: Decimal(0),
    RiskGrade.MEDIUM: Decimal(2),
    RiskGrade.HIGH: Decimal(4),
}


def annual_rate(product: Product, score: RiskScore) -> Decimal:
    """Ставка продукта плюс надбавка за уровень риска заявителя."""
    return product.base_rate + RATE_PREMIUM[score.grade]


def monthly_payment(amount: Money, term: TermMonths, rate: Decimal) -> Money:
    """Аннуитетный платёж в месяц."""
    monthly_rate = rate / PERCENT / MONTHS_IN_YEAR
    if monthly_rate == 0:
        raw = amount.amount / term.value
    else:
        factor = (1 + monthly_rate) ** -term.value
        raw = amount.amount * monthly_rate / (1 - factor)
    return Money(amount=raw.quantize(KOPECK, rounding=ROUND_HALF_UP))


def _amount_reason(product: Product, amount: Money) -> str | None:
    if amount.amount < product.min_amount.amount:
        return f"Сумма меньше минимальной для продукта ({format_money(product.min_amount)})"
    if amount.amount > product.max_amount.amount:
        return f"Сумма больше максимальной для продукта ({format_money(product.max_amount)})"
    return None


def _term_reason(product: Product, term: TermMonths) -> str | None:
    if term.value < product.min_term.value:
        return f"Срок меньше минимального для продукта ({product.min_term.value} мес.)"
    if term.value > product.max_term.value:
        return f"Срок больше максимального для продукта ({product.max_term.value} мес.)"
    return None


def _score_reason(product: Product, score: RiskScore) -> str | None:
    if score.points < product.min_score:
        return "Оценка риска ниже требуемой для этого продукта"
    return None


def _payment_reason(payment: Money, monthly_revenue: Decimal) -> str | None:
    if payment.amount > monthly_revenue * MAX_PAYMENT_SHARE:
        return f"Платёж {format_money(payment)} в месяц больше 40% среднемесячной выручки"
    return None


def evaluate_offer(
    product: Product,
    need: NeedRequest,
    score: RiskScore,
    monthly_revenue: Decimal,
    capacity: CapacityUse | None = None,
) -> OfferVerdict:
    """Подходит ли продукт под запрос: исход «подходит» или «не подходит» с причинами."""
    rate = annual_rate(product, score)
    payment = monthly_payment(need.amount, need.term, rate)
    checks = (
        _amount_reason(product, need.amount),
        _term_reason(product, need.term),
        _score_reason(product, score),
        _payment_reason(payment, monthly_revenue),
        capacity_reason(product, capacity) if capacity is not None else None,
    )
    reasons = tuple(reason for reason in checks if reason is not None)
    if reasons:
        return Unsuitable(product=product, reasons=reasons)
    return Suitable(
        product=product,
        amount=need.amount,
        term=need.term,
        annual_rate=rate,
        monthly_payment=payment,
    )


def evaluate_offers(
    products: tuple[Product, ...],
    need: NeedRequest,
    score: RiskScore,
    monthly_revenue: Decimal,
    capacity: CapacityUse | None = None,
) -> tuple[OfferVerdict, ...]:
    return tuple(
        evaluate_offer(product, need, score, monthly_revenue, capacity) for product in products
    )


class OfferSort(StrEnum):
    """Порядок карточек на экране подбора: как в каталоге или сначала самые выгодные."""

    CATALOG = "catalog"
    RATE = "rate"
    PAYMENT = "payment"


@value_object
class OfferFilter:
    """Что показать из уже посчитанных вердиктов. Оценку и ставки фильтр не меняет."""

    suitable_only: bool = False
    product_code: str = ""
    max_payment: Decimal | None = None
    sort: OfferSort = OfferSort.CATALOG

    @property
    def is_active(self) -> bool:
        return self != OfferFilter()


def _passes(verdict: OfferVerdict, offer_filter: OfferFilter) -> bool:
    if offer_filter.product_code and verdict.product.code != offer_filter.product_code:
        return False
    if isinstance(verdict, Suitable):
        cap = offer_filter.max_payment
        return cap is None or verdict.monthly_payment.amount <= cap
    # Отказ нельзя сравнить по платежу и он не «подходящий»: при таких фильтрах его не показываем.
    return not offer_filter.suitable_only and offer_filter.max_payment is None


def _sort_key(verdict: OfferVerdict, sort: OfferSort) -> tuple[int, Decimal]:
    if not isinstance(verdict, Suitable):
        return (1, Decimal(0))
    if sort is OfferSort.RATE:
        return (0, verdict.annual_rate)
    return (0, verdict.monthly_payment.amount)


def filter_verdicts(
    verdicts: tuple[OfferVerdict, ...], offer_filter: OfferFilter
) -> tuple[OfferVerdict, ...]:
    kept = tuple(verdict for verdict in verdicts if _passes(verdict, offer_filter))
    if offer_filter.sort is OfferSort.CATALOG:
        return kept
    return tuple(sorted(kept, key=lambda verdict: _sort_key(verdict, offer_filter.sort)))
