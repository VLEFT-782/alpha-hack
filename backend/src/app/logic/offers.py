from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from app.domain.base import require, value_object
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
    AMOUNT_DESC = "amount_desc"
    AMOUNT_ASC = "amount_asc"


@value_object
class OfferFilter:
    """Что показать из уже посчитанных вердиктов. Оценку и ставки фильтр не меняет."""

    suitable_only: bool = False
    product_code: str = ""
    max_payment: Decimal | None = None
    sort: OfferSort = OfferSort.CATALOG
    bank: str = ""
    max_rate: Decimal | None = None
    instant_only: bool = False

    def __post_init__(self) -> None:
        require(
            self.max_payment is None or (self.max_payment.is_finite() and self.max_payment > 0),
            "Ограничение платежа должно быть конечным положительным числом",
        )

    @property
    def narrows_to_suitable(self) -> bool:
        """Эти фильтры сравнивают числа, поэтому не подходящие кредиты при них не показываются."""
        return (
            self.suitable_only
            or self.max_payment is not None
            or self.max_rate is not None
            or self.instant_only
        )

    @property
    def is_active(self) -> bool:
        return self != OfferFilter()


def _is_instant(verdict: Suitable, instant: Mapping[str, Money] | None) -> bool:
    fast = instant.get(verdict.product.code) if instant else None
    return fast is not None and verdict.amount.amount <= fast.amount


def _suitable_passes(
    verdict: Suitable, offer_filter: OfferFilter, instant: Mapping[str, Money] | None
) -> bool:
    cap, rate_cap = offer_filter.max_payment, offer_filter.max_rate
    if cap is not None and verdict.monthly_payment.amount > cap:
        return False
    if rate_cap is not None and verdict.annual_rate > rate_cap:
        return False
    return not offer_filter.instant_only or _is_instant(verdict, instant)


def _passes(
    verdict: OfferVerdict, offer_filter: OfferFilter, instant: Mapping[str, Money] | None
) -> bool:
    if offer_filter.product_code and verdict.product.code != offer_filter.product_code:
        return False
    if offer_filter.bank and verdict.product.bank != offer_filter.bank:
        return False
    if isinstance(verdict, Suitable):
        return _suitable_passes(verdict, offer_filter, instant)
    # Отказ нельзя сравнить по числам и он не «подходящий»: при таких фильтрах его не показываем.
    return not offer_filter.narrows_to_suitable


def suitable_key(verdict: Suitable, sort: OfferSort) -> tuple[Decimal, Decimal]:
    """Порядок подходящих: по ставке, сумме или платежу; при равенстве решает платёж."""
    payment = verdict.monthly_payment.amount
    keys = {
        OfferSort.RATE: verdict.annual_rate,
        OfferSort.AMOUNT_DESC: -verdict.amount.amount,
        OfferSort.AMOUNT_ASC: verdict.amount.amount,
    }
    return (keys.get(sort, payment), payment)


def _sort_key(verdict: OfferVerdict, sort: OfferSort) -> tuple[int, Decimal, Decimal]:
    """Не подходящие всегда в конце."""
    if not isinstance(verdict, Suitable):
        return (1, Decimal(0), Decimal(0))
    return (0, *suitable_key(verdict, sort))


def filter_verdicts(
    verdicts: tuple[OfferVerdict, ...],
    offer_filter: OfferFilter,
    instant: Mapping[str, Money] | None = None,
) -> tuple[OfferVerdict, ...]:
    kept = tuple(verdict for verdict in verdicts if _passes(verdict, offer_filter, instant))
    if offer_filter.sort is OfferSort.CATALOG:
        return kept
    return tuple(sorted(kept, key=lambda verdict: _sort_key(verdict, offer_filter.sort)))
