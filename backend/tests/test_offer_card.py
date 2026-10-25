"""Карточка кредита с банком и суммой, ввод суммы и срока (docs/features/offer-card/spec.md,
REQ-FUN-002, REQ-FUN-021)."""

import re

from feed import expand
from test_web import finished_path
from world import World

from app.catalog.products import load_products, parse_catalog
from app.web.views import OfferGuideView, PlanItem, shared_plan

HTMX = {"HX-Request": "true"}
BANK = "Гамма кредитование"
CATALOG = """
[[products]]
code = "x"
title = "X"
description = "d"
min_amount = "1000"
max_amount = "2000"
min_term_months = 1
max_term_months = 2
base_rate = "10"
min_score = 1
auto_approve_limit = "1000"
weight = 1
"""


def plain(html: str) -> str:
    return re.sub(r"[\u00a0\u202f]", " ", html)


def offers(world: World, **query: str) -> str:
    browser, company = finished_path(world)
    params = "&".join(f"{key}={value}" for key, value in query.items())
    first = browser.client.get(f"/companies/{company}/offers?{params}").text
    return plain(expand(browser.client, first))


def card(html: str, title: str) -> str:
    parts = re.split(r'class="card offer-card[^"]*"', html)[1:]
    return next(part.split("</section>", 1)[0] for part in parts if f"<h2>{title}</h2>" in part)


def input_tag(html: str, element_id: str) -> str:
    found = re.search(rf'<input[^>]*id="{element_id}"[^>]*>', html)
    assert found is not None, element_id
    return found.group(0)


def test_amount_and_term_have_number_fields_and_unnamed_sliders() -> None:
    html = offers(World())
    for name in ("amount", "term"):
        field = input_tag(html, name)
        assert f'name="{name}"' in field
        assert 'type="number"' in field
        assert "min=" in field
        assert "max=" in field
        assert "value=" in field
        slider = input_tag(html, f"{name}-range")
        assert 'type="range"' in slider
        assert "name=" not in slider


def test_every_card_names_its_own_bank() -> None:
    html = offers(World())
    for product in load_products():
        assert f"Предоставляет: <strong>{product.bank}</strong>" in card(html, product.title)


def test_suitable_card_shows_amount_term_rate_and_payment() -> None:
    html = offers(World(), amount="1000000", term="24")
    text = card(html, "Оборотный кредит")
    assert "1 000 000" in text
    assert "24 мес." in text
    assert "годовых" in text
    assert "в месяц" in text


def test_unsuitable_product_stays_in_the_feed_with_its_reasons_and_terms() -> None:
    html = offers(World(), amount="1000000", term="36")
    text = card(html, "Овердрафт")
    assert "Не подходит" in text
    assert "Срок больше максимального для продукта (30 мес.)" in text
    assert "Условия продукта" in text
    assert "Запрошено" in text


def test_market_reference_is_shown_on_the_card() -> None:
    html = offers(World())
    reference = next(p.reference for p in load_products() if p.code == "working-capital")
    assert reference
    assert reference.split(",")[0] in html


def test_catalog_without_bank_falls_back_to_gamma_bank() -> None:
    (product,) = parse_catalog(CATALOG)
    assert product.bank == BANK
    assert product.reference == ""


REAL_BANKS = ("Сбер", "Альфа", "Т-Банк", "Тинькофф", "ВТБ", "Газпром", "Райффайзен", "Открытие")


def test_banks_differ_between_products_and_are_not_real() -> None:
    banks = {p.bank for p in load_products()}
    assert len(banks) >= 2
    assert not any(real.lower() in bank.lower() for bank in banks for real in REAL_BANKS)


def test_card_keeps_numbers_and_button_in_one_row_and_folds_the_details() -> None:
    html = offers(World(), amount="1000000", term="24")
    text = card(html, "Оборотный кредит")
    foot = text.split('class="offer-foot"', 1)[1]
    assert foot.index('class="numbers"') < foot.index("Выбрать и подать заявку")
    assert "<details" in text
    details = text.split('class="offer-about', 1)[1]
    assert "Ориентир рынка" in details
    assert "Ориентир рынка" not in text.split('class="offer-about', 1)[0]


def test_amount_and_term_out_of_bounds_are_replaced_with_the_nearest_allowed() -> None:
    world = World()
    browser, company = finished_path(world)
    response = browser.client.get(
        f"/companies/{company}/offers/list?amount=999999999999&term=9999", headers=HTMX
    )
    assert response.status_code == 200
    assert "30 000 000" in plain(response.text)
    low = browser.client.get(f"/companies/{company}/offers/list?amount=1&term=0", headers=HTMX)
    assert low.status_code == 200
    assert "50 000" in plain(low.text)


def test_shared_plan_merges_identical_steps_and_lists_their_products() -> None:
    step = PlanItem(text="Снизьте сумму до 690 000 ₽", href="/x")
    other = PlanItem(text="Увеличьте срок до 38 мес.", href=None)
    guides = {
        "a": OfferGuideView(steps=(step, other), meaning=None),
        "b": OfferGuideView(steps=(step,), meaning=None),
        "c": OfferGuideView(steps=(), meaning=None),
    }
    titles = {"a": "Первый", "b": "Второй", "c": "Третий"}

    plan = shared_plan(guides, titles, ("a", "b", "c"))

    assert [s.text for s in plan] == [step.text, other.text]
    assert plan[0].products == ("Первый", "Второй")
    assert plan[0].for_all
    assert plan[1].products == ("Первый",)
    assert not plan[1].for_all


def test_shared_plan_ignores_products_that_are_not_shown() -> None:
    step = PlanItem(text="Снизьте сумму", href=None)
    guides = {"a": OfferGuideView(steps=(step,), meaning=None)}
    assert shared_plan(guides, {"a": "Первый"}, ("b",)) == ()


def test_steps_are_shown_once_above_the_cards_not_on_every_card() -> None:
    world = World()
    browser, company = finished_path(world)
    html = plain(browser.client.get(f"/companies/{company}/offers?amount=30000000&term=60").text)
    assert html.count("Что можно сделать") <= 1
    first_card = html.index('class="card offer-card')
    if "Что можно сделать" in html:
        assert html.index("Что можно сделать") < first_card
    assert "Шаги это ориентир" not in html.split('class="card offer-card', 1)[1]
