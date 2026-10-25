"""Подбор по диапазону суммы и срока «от — до» (docs/features/offer-card/spec.md, REQ-FUN-002)."""

import re
from decimal import Decimal

import pytest
from feed import expand
from test_web import finished_path
from world import World

from app.application.offers import need_bounds
from app.catalog.products import load_products
from app.domain.base import InvariantError
from app.domain.credit import NeedRequest, Product, RiskScore, Suitable, Unsuitable
from app.domain.money import Money, TermMonths
from app.logic.offers import annual_rate, evaluate_offers, monthly_payment
from app.logic.range_offers import evaluate_range, ladder
from app.web.forms import NeedQuery, parse_need_tolerant

SCORE = RiskScore(points=100, reasons=())
RICH = Decimal(2_000_000)
POOR = Decimal(100_000)


def need(
    amount: int, term: int, *, amount_min: int | None = None, term_min: int | None = None
) -> NeedRequest:
    return NeedRequest(
        amount=Money(amount=Decimal(amount)),
        term=TermMonths(value=term),
        amount_min=None if amount_min is None else Money(amount=Decimal(amount_min)),
        term_min=None if term_min is None else TermMonths(value=term_min),
    )


def product(code: str) -> Product:
    return next(p for p in load_products() if p.code == code)


def plain(html: str) -> str:
    return re.sub(r"[  ]", " ", html)


def test_lower_bound_cannot_exceed_the_upper_one() -> None:
    with pytest.raises(InvariantError):
        need(100_000, 24, amount_min=200_000)
    with pytest.raises(InvariantError):
        need(100_000, 24, term_min=36)


def test_a_request_without_lower_bounds_is_exact() -> None:
    assert not need(1_000_000, 24).is_range
    assert need(1_000_000, 24, amount_min=500_000).is_range
    assert need(1_000_000, 24, term_min=12).is_range


def test_exact_request_gives_the_same_verdicts_as_before() -> None:
    products = load_products()
    exact = need(1_000_000, 24)
    assert evaluate_range(products, exact, SCORE, RICH) == evaluate_offers(
        products, exact, SCORE, RICH
    )


def test_range_gives_several_separate_offers_for_one_product() -> None:
    working = product("working-capital")
    ask = need(30_000_000, 60, amount_min=100_000, term_min=12)
    offers = evaluate_range((working,), ask, SCORE, RICH)
    assert len(offers) == 3
    assert all(isinstance(offer, Suitable) for offer in offers)
    amounts = [offer.amount.amount for offer in offers if isinstance(offer, Suitable)]
    assert amounts == sorted(set(amounts))
    assert amounts[0] == 100_000
    assert amounts[-1] == working.max_amount.amount
    assert len({offer.key for offer in offers}) == 3
    for offer in offers:
        assert isinstance(offer, Suitable)
        assert offer.term.value == working.max_term.value
        assert offer.monthly_payment == monthly_payment(
            offer.amount, offer.term, annual_rate(working, SCORE)
        )


def test_ladder_picks_the_lowest_a_round_middle_and_the_highest_amount() -> None:
    assert ladder(Decimal(1_000_000), Decimal(6_500_000)) == (
        Decimal(1_000_000),
        Decimal(3_750_000),
        Decimal(6_500_000),
    )
    assert ladder(Decimal(500_000), Decimal(500_000)) == (Decimal(500_000),)
    assert ladder(Decimal(100_000), Decimal(130_000)) == (
        Decimal(100_000),
        Decimal(130_000),
    )


def test_unsuitable_product_gives_one_card_not_three() -> None:
    working = product("working-capital")
    ask = need(10_000_000, 36, amount_min=8_000_000)
    offers = evaluate_range((working,), ask, SCORE, RICH)
    assert len(offers) == 1
    assert isinstance(offers[0], Unsuitable)


def test_amount_is_cut_to_what_the_payment_allows_but_not_below_the_lower_bound() -> None:
    working = product("working-capital")
    ask = need(5_000_000, 36, amount_min=100_000, term_min=12)
    offers = evaluate_range((working,), ask, SCORE, POOR)
    assert offers
    for verdict in offers:
        assert isinstance(verdict, Suitable)
        assert 100_000 <= verdict.amount.amount < 5_000_000
        assert verdict.monthly_payment.amount <= POOR * Decimal("0.4")
    high_floor = need(5_000_000, 36, amount_min=4_000_000, term_min=12)
    (refused,) = evaluate_range((working,), high_floor, SCORE, POOR)
    assert isinstance(refused, Unsuitable)


def test_product_outside_the_range_is_unsuitable_with_a_reason() -> None:
    working = product("working-capital")
    (verdict,) = evaluate_range((working,), need(10_000_000, 36, amount_min=8_000_000), SCORE, RICH)
    assert isinstance(verdict, Unsuitable)
    assert any("Сумма больше максимальной" in reason for reason in verdict.reasons)


def test_every_product_that_overlaps_the_range_is_offered() -> None:
    products = load_products()
    ask = need(1_000_000, 36, amount_min=100_000, term_min=6)
    verdicts = evaluate_range(products, ask, SCORE, RICH)
    for item in verdicts:
        p = item.product
        overlaps = p.min_amount.amount <= 1_000_000 and p.max_amount.amount >= 100_000
        overlaps = overlaps and p.min_term.value <= 36 and p.max_term.value >= 6
        assert isinstance(item, Suitable) == overlaps, p.code


BOUNDS = World().rt  # границы ползунков берутся из каталога


def test_lower_value_above_the_upper_one_collapses_to_exact_and_values_are_clamped() -> None:
    bounds = need_bounds(BOUNDS.products)
    swapped = parse_need_tolerant(
        NeedQuery(amount="500000", term="12", amount_from="900000", term_from="30"), bounds
    )
    assert swapped.amount_min is None
    assert swapped.term_min is None
    exact = parse_need_tolerant(NeedQuery(amount="500000", term="12", amount_from="500000"), bounds)
    assert exact.amount_min is None
    wild = parse_need_tolerant(
        NeedQuery(amount="999999999999", term="9999", amount_from="1"), bounds
    )
    assert wild.amount.amount == bounds.max_amount.amount
    assert wild.amount_min is not None
    assert wild.amount_min.amount == bounds.min_amount.amount


def test_without_lower_values_the_query_stays_exact() -> None:
    parsed = parse_need_tolerant(
        NeedQuery(amount="500000", term="12"), need_bounds(BOUNDS.products)
    )
    assert not parsed.is_range


def page(world: World, **query: str) -> str:
    browser, company = finished_path(world)
    params = "&".join(f"{key}={value}" for key, value in query.items())
    first = browser.client.get(f"/companies/{company}/offers?{params}").text
    return plain(expand(browser.client, first))


def test_page_has_from_and_to_fields_for_amount_and_term() -> None:
    html = page(World())
    for name in ("amount_from", "amount", "term_from", "term"):
        field = re.search(rf'<input[^>]*id="{name}"[^>]*>', html)
        assert field is not None, name
        assert f'name="{name}"' in field.group(0)
        assert 'type="number"' in field.group(0)
    for name in ("amount_from-range", "amount-range", "term_from-range", "term-range"):
        slider = re.search(rf'<input[^>]*id="{name}"[^>]*>', html)
        assert slider is not None, name
        assert 'type="range"' in slider.group(0)
        assert "name=" not in slider.group(0)


def test_exact_request_keeps_the_old_wording_and_a_range_gets_its_own() -> None:
    exact = page(World(), amount="1000000", term="24")
    assert "Вы запрашиваете 1 000 000 ₽ на 24 мес." in exact
    wide = page(World(), amount_from="100000", amount="5000000", term_from="12", term="36")
    assert "Вы ищете" in wide
    assert "от 100 000 ₽ до 5 000 000 ₽" in wide
    assert "от 12 до 36 мес." in wide


def test_range_page_has_separate_cards_for_different_amounts_of_one_loan() -> None:
    html = page(World(), amount_from="100000", amount="30000000", term_from="12", term="60")
    cards = re.split(r'class="card offer-card[^"]*"', html)[1:]
    working = [c.split("</section>", 1)[0] for c in cards if "<h2>Оборотный кредит</h2>" in c]
    assert len(working) == 3
    amounts = [re.search(r"<strong>([\d ]+) ₽</strong>на 36 мес\.", c) for c in working]
    assert all(amounts)
    values = [int(m.group(1).replace(" ", "")) for m in amounts if m]
    assert values == sorted(values)
    assert values[0] == 100_000
    assert values[-1] == 5_000_000
    assert all("Выбрать и подать заявку" in c for c in working)
    assert "–" not in "".join(re.findall(r"<strong>[^<]*</strong>на 36 мес", html))
