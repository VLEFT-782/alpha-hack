from decimal import ROUND_HALF_UP, Decimal

from app.domain.base import value_object
from app.domain.credit import Suitable
from app.domain.money import KOPECK, Money

MONTHS_IN_YEAR = Decimal(12)
PERCENT = Decimal(100)


@value_object
class RepaymentMonth:
    """Один платёж графика: проценты, основной долг и остаток долга после платежа."""

    number: int
    payment: Decimal
    interest: Decimal
    principal: Decimal
    balance: Decimal


@value_object
class Repayment:
    """График аннуитетных платежей и итог: всего выплачено и переплата."""

    months: tuple[RepaymentMonth, ...]
    total: Money
    overpayment: Money


def repayment_plan(offer: Suitable) -> Repayment:
    """Помесячный график по условиям предложения; последний платёж закрывает остаток."""
    monthly_rate = offer.annual_rate / PERCENT / MONTHS_IN_YEAR
    payment = offer.monthly_payment.amount
    balance = offer.amount.amount
    months: list[RepaymentMonth] = []
    for number in range(1, offer.term.value + 1):
        interest = (balance * monthly_rate).quantize(KOPECK, rounding=ROUND_HALF_UP)
        last = number == offer.term.value
        principal = balance if last else min(payment - interest, balance)
        balance -= principal
        months.append(
            RepaymentMonth(
                number=number,
                payment=principal + interest,
                interest=interest,
                principal=principal,
                balance=balance,
            )
        )
    total = sum((month.payment for month in months), Decimal(0))
    return Repayment(
        months=tuple(months),
        total=Money(amount=total),
        overpayment=Money(amount=total - offer.amount.amount),
    )
