"""Правила кредитного решения: docs/architecture/scoring.md, «Решение по заявке» (REQ-FUN-014)."""

from decimal import Decimal

import pytest

from app.application.review import RawDecision, parse_officer_decision
from app.catalog.products import load_products
from app.domain.base import InvariantError
from app.domain.credit import Product
from app.domain.money import Money, TermMonths
from app.logic.decision import (
    AUTO_PAYMENT_SHARE,
    AutoOutcome,
    DecisionInput,
    approval_probability,
    decide,
    suggest_amount,
    terms_for,
)

MONTHLY_REVENUE = Decimal(2_000_000)


@pytest.fixture
def product() -> Product:
    return next(p for p in load_products() if p.code == "working-capital")


def data(product: Product, **changes: int | bool) -> DecisionInput:
    points = int(changes.get("points", 90))
    amount = int(changes.get("amount", 1_000_000))
    terms = terms_for(product, points, Money(amount=Decimal(amount)), TermMonths(value=24))
    return DecisionInput(
        product=product,
        terms=terms,
        risk_points=points,
        monthly_revenue=MONTHLY_REVENUE,
        has_history=bool(changes.get("history", True)),
        delinquencies=int(changes.get("delinquencies", 0)),
    )


def test_clear_case_is_approved(product: Product) -> None:
    assert decide(data(product)).outcome is AutoOutcome.APPROVE


def test_many_delinquencies_reject_even_with_high_score(product: Product) -> None:
    assert decide(data(product, delinquencies=3)).outcome is AutoOutcome.REJECT


def test_low_score_is_rejected(product: Product) -> None:
    assert decide(data(product, points=30)).outcome is AutoOutcome.REJECT


def test_no_history_goes_to_specialist(product: Product) -> None:
    decision = decide(data(product, history=False))
    assert decision.outcome is AutoOutcome.MANUAL
    assert decision.bank_reasons == ("Нет кредитной истории",)


def test_amount_above_auto_limit_goes_to_specialist(product: Product) -> None:
    decision = decide(data(product, amount=4_000_000))
    assert decision.outcome is AutoOutcome.MANUAL
    assert "Сумма выше лимита автоматического одобрения продукта" in decision.bank_reasons


def test_medium_score_goes_to_specialist(product: Product) -> None:
    assert decide(data(product, points=55)).outcome is AutoOutcome.MANUAL


def test_same_score_differs_by_product() -> None:
    # REQ-FUN-014: одна оценка риска, разные исходы для разных продуктов.
    products = {p.code: p for p in load_products()}
    big = 4_000_000
    working = decide(data(products["working-capital"], amount=big)).outcome
    investment = decide(data(products["investment"], amount=big)).outcome
    assert (working, investment) == (AutoOutcome.MANUAL, AutoOutcome.APPROVE)


def test_probability_grows_with_score_and_stays_in_bounds() -> None:
    values = [approval_probability(points) for points in range(0, 101, 5)]
    assert values == sorted(values)
    assert min(values) >= 5
    assert max(values) <= 95


def test_suggested_amount_keeps_payment_within_share(product: Product) -> None:
    requested = terms_for(product, 55, Money(amount=Decimal(5_000_000)), TermMonths(value=12))
    small_revenue = Decimal(600_000)
    suggestion = suggest_amount(product, requested, small_revenue)
    assert suggestion is not None
    suggested = terms_for(product, 55, suggestion, TermMonths(value=12))
    assert suggestion.amount < requested.amount.amount
    assert suggested.monthly_payment.amount <= small_revenue * AUTO_PAYMENT_SHARE


def test_no_suggestion_when_even_minimal_amount_does_not_fit(product: Product) -> None:
    requested = terms_for(product, 55, Money(amount=Decimal(5_000_000)), TermMonths(value=12))
    assert suggest_amount(product, requested, Decimal(1_000)) is None


@pytest.mark.parametrize(
    ("amount", "term"),
    [("100000.555", "12"), ("5e5", "12"), ("abc", "12"), ("500000", "x"), ("1 000 000,50", "1.5")],
)
def test_officer_amount_and_term_are_parsed_strictly(amount: str, term: str) -> None:
    raw = RawDecision(outcome="counter", note="Условия", amount=amount, term=term)
    with pytest.raises(InvariantError):
        parse_officer_decision(raw)


def test_officer_amount_accepts_spaces_and_comma() -> None:
    raw = RawDecision(outcome="counter", note="Условия", amount="500 000,50", term="24")
    decision = parse_officer_decision(raw)
    assert decision.amount == Money(amount=Decimal("500000.50"))
