"""График платежей и переплата по подходящему предложению (guided-experience)."""

from decimal import Decimal

from app.catalog.products import load_products
from app.domain.credit import Suitable
from app.domain.money import KOPECK, Money, TermMonths
from app.logic.offers import monthly_payment
from app.logic.repayment import repayment_plan


def suitable(amount: int, months: int, rate: str) -> Suitable:
    product = load_products()[0]
    annual = Decimal(rate)
    money = Money(amount=Decimal(amount))
    term = TermMonths(value=months)
    return Suitable(
        product=product,
        amount=money,
        term=term,
        annual_rate=annual,
        monthly_payment=monthly_payment(money, term, annual),
    )


def test_plan_has_a_row_for_every_month_and_closes_the_debt() -> None:
    plan = repayment_plan(suitable(1_000_000, 24, "18"))
    assert [row.number for row in plan.months] == list(range(1, 25))
    assert plan.months[-1].balance == Decimal(0)


def test_principal_adds_up_to_the_amount_and_overpayment_is_the_interest() -> None:
    offer = suitable(1_000_000, 24, "18")
    plan = repayment_plan(offer)
    assert sum(row.principal for row in plan.months) == Decimal(1_000_000)
    assert sum(row.interest for row in plan.months) == plan.overpayment.amount
    assert plan.total.amount == offer.amount.amount + plan.overpayment.amount
    assert plan.total.amount == sum(row.payment for row in plan.months)


def test_first_month_interest_is_a_twelfth_of_the_rate_and_interest_shrinks() -> None:
    plan = repayment_plan(suitable(1_200_000, 12, "24"))
    assert plan.months[0].interest == Decimal(24_000).quantize(KOPECK)
    interests = [row.interest for row in plan.months]
    assert interests == sorted(interests, reverse=True)


def test_payment_stays_the_announced_one_except_for_the_last_month() -> None:
    offer = suitable(500_000, 18, "21.5")
    plan = repayment_plan(offer)
    assert {row.payment for row in plan.months[:-1]} == {offer.monthly_payment.amount}
    assert abs(plan.months[-1].payment - offer.monthly_payment.amount) < Decimal(18)


def test_zero_rate_means_no_overpayment() -> None:
    plan = repayment_plan(suitable(120_000, 12, "0"))
    assert plan.overpayment.amount == Decimal(0)
    assert plan.total.amount == Decimal(120_000)
    assert plan.months[-1].balance == Decimal(0)


def test_longer_term_costs_more_in_interest() -> None:
    short = repayment_plan(suitable(1_000_000, 12, "18"))
    long = repayment_plan(suitable(1_000_000, 36, "18"))
    assert long.overpayment.amount > short.overpayment.amount
