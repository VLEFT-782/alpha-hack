"""Диапазон на карточке, фильтры «решение сразу», банк и ставка, кнопка «Наверх».

docs/features/offer-card/spec.md, REQ-FUN-002, REQ-FUN-015.
"""

import re
from decimal import Decimal

import pytest
from feed import expand
from test_web import finished_path
from world import World

from app.domain.credit import NeedRequest, RiskScore, Suitable
from app.domain.money import Money, TermMonths
from app.logic.market import basket_view
from app.logic.offers import OfferFilter, OfferSort, evaluate_offers, filter_verdicts
from app.logic.range_offers import evaluate_range
from app.web import offer_routes

SCORE = RiskScore(points=100, reasons=())
RICH = Decimal(2_000_000)
HX = {"HX-Request": "true"}
SENTINEL_URL = re.compile(r'class="feed-more" hx-get="([^"]+)"')
PORTION = 3


@pytest.fixture
def small_portions(monkeypatch: pytest.MonkeyPatch) -> int:
    """Порция ленты меньше каталога, чтобы подгрузка проверялась на любом размере каталога."""
    monkeypatch.setattr(offer_routes, "FEED_PAGE", PORTION)
    return PORTION


def need(amount: int, term: int, amount_min: int | None = None) -> NeedRequest:
    return NeedRequest(
        amount=Money(amount=Decimal(amount)),
        term=TermMonths(value=term),
        amount_min=None if amount_min is None else Money(amount=Decimal(amount_min)),
    )


def plain(html: str) -> str:
    return re.sub(r"[  ]", " ", html)


def feed(world: World, query: str) -> str:
    browser, company = finished_path(world)
    first = browser.client.get(f"/companies/{company}/offers/list?{query}", headers=HX).text
    return plain(expand(browser.client, first))


def test_range_has_separate_offers_including_those_that_start_from_the_lower_bound() -> None:
    world = World(with_market=True)
    verdicts = evaluate_range(world.rt.products, need(6_500_000, 24, 50_000), SCORE, RICH)
    suitable = [v for v in verdicts if isinstance(v, Suitable)]
    assert any(v.amount.amount == 300_000 for v in suitable)
    assert len({v.key for v in suitable}) == len(suitable)
    by_product: dict[str, int] = {}
    for verdict in suitable:
        by_product[verdict.product.code] = by_product.get(verdict.product.code, 0) + 1
    assert max(by_product.values()) <= 3
    assert max(by_product.values()) > 1


def test_exact_request_still_gives_one_offer_per_product() -> None:
    world = World(with_market=True)
    verdicts = evaluate_offers(world.rt.products, need(1_000_000, 24), SCORE, RICH)
    assert len(verdicts) == len(world.rt.products)


def test_page_shows_lower_bound_offers_as_their_own_cards() -> None:
    html = feed(World(with_market=True), "amount_from=50000&amount=6500000&term=24")
    assert "<strong>300 000 ₽</strong>на 24 мес." in html
    assert "–" not in "".join(re.findall(r"<strong>[^<]*₽</strong>на \d+ мес", html))


def test_instant_filter_keeps_only_loans_with_an_immediate_decision() -> None:
    html = feed(World(with_market=True), "amount=1000000&term=24&instant=1")
    cards = re.split(r'class="card offer-card[^"]*"', html)[1:]
    assert cards
    for card in cards:
        assert "Решение сразу" in card.split("</section>", 1)[0]
    everything = feed(World(with_market=True), "amount=1000000&term=24")
    assert everything.count("offer-card") >= html.count("offer-card")


def test_bank_filter_keeps_one_bank() -> None:
    html = feed(World(with_market=True), "amount=1000000&term=24&bank=Альфа-Банк")
    banks = re.findall(r"Предоставляет: <strong>([^<]+)</strong>", html)
    assert banks
    assert set(banks) == {"Альфа-Банк"}


def test_unknown_bank_is_ignored() -> None:
    html = feed(World(with_market=True), "amount=1000000&term=24&bank=Выдуманный")
    assert len(set(re.findall(r"Предоставляет: <strong>([^<]+)</strong>", html))) > 1


def test_max_rate_filter_hides_expensive_loans() -> None:
    html = feed(World(with_market=True), "amount=1000000&term=24&max_rate=15")
    rates = [
        Decimal(r.replace(",", "."))
        for r in re.findall(r"<strong>(\d+(?:,\d+)?)%</strong>годовых", html)
    ]
    assert rates
    assert max(rates) <= 15


def test_numeric_filters_hide_unsuitable_loans_but_the_bank_filter_does_not() -> None:
    browser, company = finished_path(World(with_market=True))
    base = f"/companies/{company}/offers/list?amount=30000000&term=60"

    def get(extra: str) -> str:
        first = browser.client.get(base + extra, headers=HX).text
        return plain(expand(browser.client, first))

    assert "is-unsuitable" in get("")
    assert "is-unsuitable" not in get("&max_rate=15")
    assert "is-unsuitable" not in get("&instant=1")
    assert "is-unsuitable" in get("&bank=Гамма кредитование")


def test_filter_logic_combines_conditions() -> None:
    world = World(with_market=True)
    verdicts = evaluate_offers(world.rt.products, need(1_000_000, 24), SCORE, RICH)
    narrowed = filter_verdicts(verdicts, OfferFilter(bank="Альфа-Банк", max_rate=Decimal(13)))
    assert narrowed
    assert all(v.product.bank == "Альфа-Банк" for v in narrowed)
    assert all(isinstance(v, Suitable) and v.annual_rate <= 13 for v in narrowed)
    assert OfferFilter(instant_only=True).is_active


def test_instant_filter_is_not_offered_in_specification_mode() -> None:
    browser, company = finished_path(World(extended_process=False))
    html = browser.client.get(f"/companies/{company}/offers?amount=1000000&term=24").text
    assert 'name="instant"' not in html
    spec = plain(
        browser.client.get(
            f"/companies/{company}/offers/list?amount=1000000&term=24&instant=1", headers=HX
        ).text
    )
    assert "Выбрать и подать заявку" in spec


def test_page_has_the_new_filters_and_the_to_top_button_after_them() -> None:
    browser, company = finished_path(World(with_market=True))
    html = browser.client.get(f"/companies/{company}/offers").text
    for marker in ('name="instant"', 'name="bank"', 'name="max_rate"'):
        assert marker in html
    assert html.index('name="max_rate"') < html.index("data-to-top")
    assert "Наверх" in html
    script = (
        browser.client.get(re.search(r"/static/app\.js\?v=\d+", html).group(0)).text  # type: ignore[union-attr]
    )
    assert "data-to-top" in script


def amounts(html: str) -> list[int]:
    found = re.findall(r"<strong>([\d ]+) ₽</strong>на \d+ мес\.", html)
    return [int(value.replace(" ", "")) for value in found]


def test_sort_by_amount_from_the_largest_and_from_the_smallest() -> None:
    browser, company = finished_path(World(with_market=True))
    base = f"/companies/{company}/offers/list?amount_from=100000&amount=6500000&term=24"

    def get(sort: str) -> list[int]:
        first = browser.client.get(f"{base}&sort={sort}", headers=HX).text
        return amounts(plain(expand(browser.client, first)))

    largest_first = get("amount_desc")
    smallest_first = get("amount_asc")
    assert len(largest_first) > 5
    assert largest_first == sorted(largest_first, reverse=True)
    assert smallest_first == sorted(smallest_first)
    assert sorted(largest_first) == sorted(smallest_first)


def test_amount_sort_keeps_unsuitable_loans_at_the_end() -> None:
    world = World(with_market=True)
    verdicts = evaluate_range(world.rt.products, need(30_000_000, 60, 100_000), SCORE, RICH)
    feed_items = basket_view(verdicts, OfferSort.AMOUNT_DESC).feed
    kinds = [isinstance(v, Suitable) for v in feed_items]
    assert kinds == sorted(kinds, reverse=True)
    filtered = filter_verdicts(verdicts, OfferFilter(sort=OfferSort.AMOUNT_ASC))
    kinds = [isinstance(v, Suitable) for v in filtered]
    assert kinds == sorted(kinds, reverse=True)


def chunk_cards(html: str) -> int:
    return len(re.findall(r'class="card offer-card', html))


def test_feed_comes_in_portions_and_continues_on_scroll(small_portions: int) -> None:
    browser, company = finished_path(World(with_market=True))
    url = f"/companies/{company}/offers/list?amount=1000000&term=24"
    first = browser.client.get(url, headers=HX).text
    assert chunk_cards(first) == small_portions
    assert "Вы запрашиваете" in first
    assert 'class="feed-more" hx-get="' in first
    assert 'hx-trigger="revealed"' in first
    more = SENTINEL_URL.search(first)
    assert more
    second = browser.client.get(more.group(1).replace("&amp;", "&"), headers=HX).text
    assert chunk_cards(second) == small_portions
    assert "Вы запрашиваете" not in second
    assert "Что можно сделать" not in second
    assert second != first


def test_whole_feed_equals_the_sum_of_its_portions() -> None:
    browser, company = finished_path(World(with_market=True))
    url = f"/companies/{company}/offers/list?amount_from=100000&amount=6500000&term=24"
    first = browser.client.get(url, headers=HX).text
    full = expand(browser.client, first)
    assert chunk_cards(full) > 12
    pattern = (
        r'name="product_code" value="([^"]+)"[^>]*>\s*'
        r'<input type="hidden" name="amount" value="(\d+)"'
    )
    keys = re.findall(pattern, full)
    assert len(keys) == len(set(keys)), "карточки не должны повторяться между порциями"


def test_next_portion_keeps_filters_and_order(small_portions: int) -> None:
    browser, company = finished_path(World(with_market=True))
    url = f"/companies/{company}/offers/list?amount=1000000&term=24&sort=amount_desc&max_rate=30"
    first = browser.client.get(url, headers=HX).text
    found = SENTINEL_URL.search(first)
    assert found
    link = found.group(1)
    assert "sort=amount_desc" in link
    assert "max_rate=30" in link
    assert f"offset={small_portions}" in link


def test_offset_is_validated_and_the_last_portion_has_no_sentinel() -> None:
    browser, company = finished_path(World(with_market=True))
    base = f"/companies/{company}/offers/list?amount=1000000&term=24"
    assert browser.client.get(base + "&offset=-1", headers=HX).status_code == 422
    assert browser.client.get(base + "&offset=999999", headers=HX).status_code == 422
    assert browser.client.get(base + "&offset=abc", headers=HX).status_code == 422
    beyond = browser.client.get(base + "&offset=900", headers=HX)
    assert beyond.status_code == 200
    assert chunk_cards(beyond.text) == 0
    assert "feed-more" not in beyond.text
    assert "feed-more" not in expand(browser.client, beyond.text)


def test_page_itself_starts_the_feed(small_portions: int) -> None:
    browser, company = finished_path(World(with_market=True))
    page = browser.client.get(f"/companies/{company}/offers").text
    assert chunk_cards(page) == small_portions
    link = SENTINEL_URL.search(page)
    assert link
    assert "/offers/list?" in link.group(1)
