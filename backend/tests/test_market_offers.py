"""Кредиты других банков: условия реальные, оформление смоделировано.

docs/features/offer-card/spec.md, REQ-FUN-002, REQ-FUN-023.
"""

import re
from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest
from feed import expand
from test_web import finished_path
from world import World

from app.application.applications import (
    ApplicationCreated,
    SubmissionRefused,
    SubmissionRequest,
    submit_application,
)
from app.catalog.market import (
    load_all_products,
    load_market,
    market_products,
    parse_market,
    to_product,
)
from app.domain.base import InvariantError
from app.domain.credit import (
    ApplicationStatus,
    NeedRequest,
    OfferVerdict,
    Product,
    RiskScore,
    Suitable,
)
from app.domain.money import Money, TermMonths
from app.logic.market import basket_view
from app.logic.offers import OfferSort, evaluate_offers
from app.web.views import OfferGuideView, PlanItem, shared_plan, split_step

NEED = NeedRequest(amount=Money(amount=Decimal(1_000_000)), term=TermMonths(value=24))
TEXT = """
[[offers]]
bank = "Тестовый банк"
title = "Программа"
min_amount = "100000"
max_amount = "5000000"
min_term_months = 1
max_term_months = 36
rate_from = "18.0"
source_url = "https://example.org/x"
checked_on = "2026-08-25"
"""


def plain(html: str) -> str:
    return re.sub(r"[  ]", " ", html)


def test_market_catalog_has_many_real_programs_of_many_banks() -> None:
    offers = load_market()
    assert len(offers) >= 12
    assert len({o.bank for o in offers}) >= 6
    assert {"Сбербанк", "Т-Банк"} <= {o.bank for o in offers}
    for offer in offers:
        assert offer.source_url.startswith("https://")
        assert isinstance(offer.checked_on, date)
        assert offer.rate_from > 0


def test_market_offer_needs_a_source_and_a_date() -> None:
    for line in ('source_url = "https://example.org/x"\n', 'checked_on = "2026-08-25"\n'):
        with pytest.raises(InvariantError):
            parse_market(TEXT.replace(line, ""))


def test_program_becomes_a_partner_product_with_real_terms() -> None:
    (offer,) = parse_market(TEXT)
    product = to_product(offer)
    assert product is not None
    assert product.partner
    assert product.bank == "Тестовый банк"
    assert product.base_rate == Decimal("18.0")
    assert (product.min_term.value, product.max_term.value) == (1, 36)
    assert product.source_url == "https://example.org/x"
    assert product.display_title == "Тестовый банк: Программа"
    assert product.weight >= 1
    assert product.auto_approve_limit.amount <= product.max_amount.amount


def test_partner_amounts_are_kept_inside_the_system_bounds() -> None:
    huge = parse_market(TEXT.replace('"5000000"', '"900000000"').replace('"100000"', '"1"'))
    product = to_product(huge[0])
    assert product is not None
    assert product.min_amount.amount == 50_000
    assert product.max_amount.amount == 30_000_000


def test_program_that_does_not_fit_the_system_is_dropped() -> None:
    tiny = parse_market(TEXT.replace('"5000000"', '"20000"').replace('"100000"', '"1000"'))
    assert to_product(tiny[0]) is None


def test_all_product_codes_are_unique_and_fit_the_database_column() -> None:
    products = load_all_products()
    codes = [p.code for p in products]
    assert len(codes) == len(set(codes))
    assert all(len(code) <= 64 for code in codes)
    assert any(p.partner for p in products)
    assert any(not p.partner for p in products)


def partner_verdicts(
    products: tuple[Product, ...], need: NeedRequest = NEED
) -> tuple[OfferVerdict, ...]:
    return evaluate_offers(products, need, RiskScore(points=100, reasons=()), Decimal(2_000_000))


def cheap_and_dear() -> tuple[Product, ...]:
    cheap = TEXT.replace("Тестовый банк", "Дешёвый банк").replace("18.0", "9.0")
    dear = TEXT.replace("Тестовый банк", "Дорогой банк").replace("18.0", "25.0")
    narrow = TEXT.replace("Тестовый банк", "Узкий банк").replace("5000000", "500000")
    return market_products(parse_market(dear + cheap + narrow))


def test_fitting_partner_programs_come_cheapest_payment_first_and_others_are_separate() -> None:
    view = basket_view(partner_verdicts(cheap_and_dear()))
    assert [v.product.bank for v in view.fitting] == ["Дешёвый банк", "Дорогой банк"]
    assert [v.product.bank for v in view.others] == ["Узкий банк"]


def test_sort_by_rate() -> None:
    view = basket_view(partner_verdicts(cheap_and_dear()), OfferSort.RATE)
    rates = [v.annual_rate for v in view.fitting]
    assert rates == sorted(rates)


def test_feed_lists_fitting_loans_first_and_then_the_unsuitable_ones() -> None:
    view = basket_view(partner_verdicts(cheap_and_dear()))
    assert [v.product.bank for v in view.feed] == ["Дешёвый банк", "Дорогой банк", "Узкий банк"]


def page(world: World, **query: str) -> str:
    browser, company = finished_path(world)
    params = "&".join(f"{key}={value}" for key, value in query.items())
    first = browser.client.get(f"/companies/{company}/offers?{params}").text
    return plain(expand(browser.client, first))


def test_all_banks_are_in_one_basket_without_a_separate_section() -> None:
    html = page(World(with_market=True), amount="1000000", term="24")
    assert "Предложения других банков" not in html
    assert "Предоставляет: <strong>Сбербанк</strong>" in html
    assert "Предоставляет: <strong>Гамма Банк</strong>" in html
    assert "Условия кредитов банков реальные" in html
    assert "смоделированы" in html


def test_basket_cards_have_numbers_source_and_an_apply_button() -> None:
    html = page(World(with_market=True), amount="1000000", term="24")
    cards = re.split(r'class="card offer-card[^"]*"', html)[1:]
    assert cards
    cards = [part for part in cards if "Подходит" in part.split("</section>", 1)[0]]
    assert cards
    for part in cards:
        card = part.split("</section>", 1)[0]
        assert "Выбрать и подать заявку" in card
        assert "в месяц" in card
        assert "годовых" in card
    assert "myfin.by" in html


def test_basket_is_ordered_by_payment_cheapest_first() -> None:
    html = page(World(with_market=True), amount="1000000", term="24")
    found = re.findall(r"<strong>([\d ]+,\d\d) ₽</strong>в месяц", html)
    payments = [Decimal(value.replace(" ", "").replace(",", ".")) for value in found]
    assert len(payments) > 3
    assert payments == sorted(payments)


def test_filters_keep_the_basket_consistent() -> None:
    world = World(with_market=True)
    browser, company = finished_path(world)
    hx = {"HX-Request": "true"}
    path = f"/companies/{company}/offers/list"
    own = plain(browser.client.get(f"{path}?product=working-capital", headers=hx).text)
    assert own.count('class="card offer-card') == 1
    suitable = f"{path}?amount=30000000&term=60&fit=suitable"
    only = plain(expand(browser.client, browser.client.get(suitable, headers=hx).text))
    assert "is-unsuitable" not in only
    wide_first = browser.client.get(f"{path}?amount=30000000&term=60", headers=hx).text
    wide = plain(expand(browser.client, wide_first))
    assert "is-unsuitable" in wide


def partner_code(world: World) -> str:
    fitting = partner_verdicts(world.rt.products)
    return next(v.product.code for v in fitting if v.product.partner and isinstance(v, Suitable))


def test_application_to_another_bank_goes_through_the_same_simulated_pipeline() -> None:
    world = World(with_market=True)
    user = world.register()
    company = world.onboard(user)
    code = partner_code(world)
    request = SubmissionRequest(
        company_id=company, product_code=code, need=NEED, request_key=world.ids.new_token()
    )
    result = submit_application(world.rt, user, request)
    assert not isinstance(result, SubmissionRefused), result
    assert isinstance(result, ApplicationCreated)
    assert result.application.product_code == code
    world.decide_in_background()
    assert world.application(result.application.id).status in {
        ApplicationStatus.APPROVED,
        ApplicationStatus.MANUAL_REVIEW,
    }


def test_application_to_another_bank_shows_the_bank_in_the_application_and_the_contract() -> None:
    world = World(with_market=True)
    browser, company = finished_path(world)
    code = next(p.code for p in world.rt.products if p.partner and p.bank == "Сбербанк")
    offers = f"/companies/{company}/offers"
    response = browser.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": browser.csrf(offers),
            "product_code": code,
            "amount": "1000000",
            "term": "24",
            "request_key": world.ids.new_token(),
        },
    )
    assert response.status_code == 303, response.text
    application = UUID(browser.location(response).rsplit("/", 1)[1])
    world.decide_in_background()
    html = plain(browser.client.get(f"/applications/{application}").text)
    assert "Сбербанк:" in html


def test_default_world_keeps_only_the_banks_own_products() -> None:
    assert not any(p.partner for p in World().rt.products)


def test_page_says_where_the_bank_data_comes_from() -> None:
    assert "снимок из репозитория" in page(World(with_market=True))


def test_everything_is_one_feed_without_folded_blocks() -> None:
    html = page(World(with_market=True), amount="8000000", term="48")
    assert "Ещё подходящих" not in html
    assert "Не подходят под ваш запрос" not in html
    assert 'class="card market-more"' not in html


def test_unsuitable_loans_follow_the_suitable_ones_with_reasons_and_terms() -> None:
    html = page(World(with_market=True), amount="8000000", term="48")
    first_unsuitable = html.index("is-unsuitable")
    assert html.rindex("Выбрать и подать заявку") < first_unsuitable
    tail = html[first_unsuitable:]
    assert "Не подходит" in tail
    assert "Сумма больше максимальной для продукта" in tail
    assert "сумма от 100 000 ₽ до 5 000 000 ₽, срок 1–36 мес., ставка от 18%" in tail


def test_steps_are_collected_in_one_tiles_block_above_the_cards() -> None:
    html = page(World(), amount="8000000", term="48")
    first_card = html.index('class="card offer-card')
    assert html.count("Что можно сделать") == 1
    assert html.index("Что можно сделать") < first_card
    block = html.split("plan-tiles", 1)[1].split("</section>", 1)[0]
    assert 'class="plan-tile"' in block
    assert "Применить" in block
    assert block.count('class="plan-tile"') <= 4


def test_step_text_is_split_into_headline_and_detail() -> None:
    text = "Снизьте сумму до 690 000 ₽: платёж войдёт в 40% среднемесячной выручки."
    assert split_step(text) == (
        "Снизьте сумму до 690 000 ₽",
        "платёж войдёт в 40% среднемесячной выручки",
    )
    headline, detail = split_step(
        "В границах продукта: сумма от 100 000 ₽ до 5 000 000 ₽, срок от 1 до 36 мес. "
        "Ориентир: 5 000 000 ₽ на 36 мес."
    )
    assert headline == "Попробуйте 5 000 000 ₽ на 36 мес"
    assert detail.startswith("У продукта сумма от 100 000")
    assert split_step("Подождите три месяца") == ("Подождите три месяца", "")


def test_the_most_widely_useful_steps_come_first_and_only_four_are_kept() -> None:
    guides = {
        f"p{n}": OfferGuideView(
            steps=tuple(PlanItem(text=f"Шаг {k}", href=None) for k in range(n + 1)), meaning=None
        )
        for n in range(8)
    }
    plan = shared_plan(guides, {code: code for code in guides}, tuple(guides))
    assert len(plan) == 4
    assert plan[0].text == "Шаг 0"
    assert len(plan[0].products) >= len(plan[-1].products)


def test_title_that_starts_in_lower_case_becomes_a_loan_name() -> None:
    (offer,) = parse_market(TEXT.replace('title = "Программа"', 'title = "для ИП"'))
    product = to_product(offer)
    assert product is not None
    assert product.title == "Кредит для ИП"
    (capital,) = parse_market(TEXT)
    assert to_product(capital).title == "Программа"  # type: ignore[union-attr]
