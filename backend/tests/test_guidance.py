"""План действий и смысл условий: docs/features/guided-experience/spec.md, разделы 1 и 10."""

from decimal import Decimal

import pytest

from app.catalog.products import load_products
from app.domain.credit import (
    NeedRequest,
    OfferVerdict,
    Product,
    RiskScore,
    Suitable,
    Terms,
    Unsuitable,
)
from app.domain.money import Money, TermMonths
from app.logic.decision import DecisionInput, terms_for
from app.logic.formatting import format_money
from app.logic.guidance import (
    CONCLUSIONS,
    DELAY_ADVICE,
    OVER_LIMIT_CONCLUSION,
    BusinessMeaning,
    business_meaning,
    largest_fitting_amount,
    offers_plan,
    payment_budget,
    rejection_plan,
    shortest_fitting_term,
)
from app.logic.offers import annual_rate, evaluate_offers, monthly_payment
from app.logic.scoring import REASON_HEAVY_DEBT, REASON_TAX_DEBT

REVENUE = Decimal(500_000)
GOOD = RiskScore(points=80, reasons=())


def product(code: str) -> Product:
    return next(p for p in load_products() if p.code == code)


def need(amount: int, term: int) -> NeedRequest:
    return NeedRequest(amount=Money(amount=Decimal(amount)), term=TermMonths(value=term))


def unsuitable_for(
    code: str, wanted: NeedRequest, revenue: Decimal, score: RiskScore = GOOD
) -> tuple[Unsuitable, tuple[OfferVerdict, ...]]:
    verdicts = evaluate_offers(load_products(), wanted, score, revenue)
    found = next(v for v in verdicts if v.product.code == code)
    assert isinstance(found, Unsuitable)
    return found, verdicts


def test_largest_amount_fits_the_payment_limit_and_one_step_more_does_not() -> None:
    wc = product("working-capital")
    rate = annual_rate(wc, GOOD)
    amount = largest_fitting_amount(wc, rate, TermMonths(value=24), REVENUE)
    assert amount is not None
    budget = payment_budget(REVENUE)
    assert monthly_payment(amount, TermMonths(value=24), rate).amount <= budget
    more = Money(amount=amount.amount + Decimal(10_000))
    assert monthly_payment(more, TermMonths(value=24), rate).amount > budget


def test_no_fitting_amount_when_even_the_minimum_does_not_fit() -> None:
    inv = product("investment")
    assert (
        largest_fitting_amount(inv, annual_rate(inv, GOOD), TermMonths(value=12), Decimal(100_000))
        is None
    )


def test_longer_term_is_found_when_amount_cannot_be_reduced() -> None:
    inv = product("investment")
    wanted = need(500_000, 12)
    term = shortest_fitting_term(inv, annual_rate(inv, GOOD), wanted, Decimal(100_000))
    assert term is not None
    assert term.value > 12


def test_payment_too_large_gives_amount_step_with_link_target() -> None:
    wanted = need(5_000_000, 24)
    verdict, verdicts = unsuitable_for("working-capital", wanted, REVENUE)
    steps = offers_plan(verdict, verdicts, wanted, GOOD, REVENUE)
    amount_steps = [s for s in steps if s.text.startswith("Снизьте сумму до")]
    assert len(amount_steps) == 1
    target = amount_steps[0].target
    assert target is not None
    assert target.term == wanted.term
    assert target.amount.amount < wanted.amount.amount
    assert "40%" in amount_steps[0].text


def test_only_longer_term_fits_gives_term_step() -> None:
    low_revenue = Decimal(100_000)
    wanted = need(500_000, 12)
    verdict, verdicts = unsuitable_for("investment", wanted, low_revenue)
    steps = offers_plan(verdict, verdicts, wanted, GOOD, low_revenue)
    assert [s.text.startswith("Увеличьте срок до") for s in steps] == [True]
    assert steps[0].target is not None
    assert steps[0].target.amount == wanted.amount


def test_low_score_names_a_suitable_product() -> None:
    weak = RiskScore(points=45, reasons=())
    wanted = need(300_000, 12)
    verdict, verdicts = unsuitable_for("investment", wanted, REVENUE, weak)
    steps = offers_plan(verdict, verdicts, wanted, weak, REVENUE)
    named = [s for s in steps if s.text.startswith("Подходящий вариант")]
    assert len(named) == 1
    assert any(isinstance(v, Suitable) and v.product.title in named[0].text for v in verdicts)


def test_amount_out_of_product_limits_offers_the_nearest_allowed_values() -> None:
    wanted = need(100_000, 6)
    verdict, verdicts = unsuitable_for("investment", wanted, REVENUE)
    steps = offers_plan(verdict, verdicts, wanted, GOOD, REVENUE)
    assert steps[0].target is not None
    assert steps[0].target.amount == product("investment").min_amount
    assert steps[0].target.term == product("investment").min_term


def decision_data(delinquencies: int = 0, points: int = 30) -> DecisionInput:
    wc = product("working-capital")
    terms = terms_for(wc, points, Money(amount=Decimal(1_500_000)), TermMonths(value=24))
    return DecisionInput(
        product=wc,
        terms=terms,
        risk_points=points,
        monthly_revenue=REVENUE,
        has_history=True,
        delinquencies=delinquencies,
    )


def test_rejection_for_risk_gives_amount_step_and_factor_advice() -> None:
    steps = rejection_plan(decision_data(), (REASON_TAX_DEBT, REASON_HEAVY_DEBT, "Прочее"))
    with_target = [s for s in steps if s.target is not None]
    assert len(with_target) == 1
    assert "40%" in with_target[0].text
    assert sum(s.target is None for s in steps) == 2


def test_rejection_for_delinquencies_only_advises_to_wait() -> None:
    steps = rejection_plan(decision_data(delinquencies=3), (REASON_TAX_DEBT,))
    assert [s.text for s in steps] == [DELAY_ADVICE]
    assert steps[0].target is None


def test_plan_does_not_reveal_hidden_bank_thresholds() -> None:
    wc = product("working-capital")
    steps = rejection_plan(decision_data(), ())
    texts = " ".join(s.text for s in steps)
    assert "30%" not in texts
    assert "лимит" not in texts.lower()
    assert str(int(wc.auto_approve_limit.amount)) not in texts.replace(" ", "")


def meaning_for_share(share: Decimal, obligations: Decimal = Decimal(0)) -> BusinessMeaning | None:
    wc = product("working-capital")
    terms = Terms(
        amount=Money(amount=Decimal(1_000_000)),
        term=TermMonths(value=24),
        annual_rate=Decimal(16),
        monthly_payment=Money(amount=REVENUE * share),
    )
    return business_meaning(terms, wc, REVENUE, obligations)


@pytest.mark.parametrize(
    ("share", "index"),
    [(Decimal("0.15"), 0), (Decimal("0.3"), 1), (Decimal("0.38"), 2)],
)
def test_conclusion_comes_from_the_closed_list_by_share_band(share: Decimal, index: int) -> None:
    result = meaning_for_share(share)
    assert result is not None
    assert result.conclusion == CONCLUSIONS[index][1].format(remaining=_money(result.remaining))


def test_payment_over_forty_percent_has_its_own_conclusion() -> None:
    result = meaning_for_share(Decimal("0.5"))
    assert result is not None
    assert result.conclusion == OVER_LIMIT_CONCLUSION


def test_no_revenue_means_no_block() -> None:
    wc = product("working-capital")
    terms = terms_for(wc, 80, Money(amount=Decimal(1_000_000)), TermMonths(value=24))
    assert business_meaning(terms, wc, Decimal(0), Decimal(0)) is None


def test_remaining_overpayment_and_longer_term_are_counted() -> None:
    wc = product("working-capital")
    terms = terms_for(wc, 80, Money(amount=Decimal(1_000_000)), TermMonths(value=24))
    result = business_meaning(terms, wc, REVENUE, Decimal(20_000))
    assert result is not None
    assert result.remaining.amount == REVENUE - terms.monthly_payment.amount - Decimal(20_000)
    assert result.total.amount == (terms.monthly_payment.amount * 24).quantize(Decimal("0.01"))
    assert result.overpayment.amount == result.total.amount - Decimal(1_000_000)
    assert result.longer is not None
    assert result.longer.term.value == 36
    assert result.longer.payment_decrease.amount > 0
    assert result.longer.overpayment_increase.amount > 0


def test_no_longer_term_when_product_maximum_is_reached() -> None:
    wc = product("working-capital")
    terms = terms_for(wc, 80, Money(amount=Decimal(1_000_000)), TermMonths(value=30))
    result = business_meaning(terms, wc, REVENUE, Decimal(0))
    assert result is not None
    assert result.longer is None


def _money(value: Money) -> str:
    return format_money(value)


def test_conclusion_does_not_change_at_the_hidden_automation_share() -> None:
    below = meaning_for_share(Decimal("0.29"))
    above = meaning_for_share(Decimal("0.31"))
    assert below is not None
    assert above is not None
    assert below.conclusion.split(":")[0] == above.conclusion.split(":")[0]


def test_rejection_step_never_offers_more_than_was_requested() -> None:
    steps = rejection_plan(decision_data(), ())
    target = steps[0].target
    assert target is not None
    assert target.amount.amount <= Decimal(1_500_000)
    assert "оценкой риска" in steps[0].text


def test_rejection_step_lowers_the_amount_when_the_payment_does_not_fit() -> None:
    wc = product("working-capital")
    terms = terms_for(wc, 30, Money(amount=Decimal(5_000_000)), TermMonths(value=6))
    data = DecisionInput(
        product=wc,
        terms=terms,
        risk_points=30,
        monthly_revenue=REVENUE,
        has_history=True,
        delinquencies=0,
    )
    step = rejection_plan(data, ())[0]
    assert step.text.startswith("Снизьте сумму до")
    assert step.target is not None
    assert step.target.amount.amount < Decimal(5_000_000)
