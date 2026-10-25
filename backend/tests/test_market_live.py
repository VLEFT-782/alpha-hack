"""Живой сбор программ других банков (docs/features/offer-card/spec.md, ADR-0026).

Сеть в тестах не используется: страницы подменены.
"""

from datetime import date
from decimal import Decimal

import httpx
import pytest

from app.adapters.market_live import LiveMarket, MyfinSource, parse_program, program_title
from app.catalog.market import load_market
from app.domain.base import InvariantError
from app.settings import parse_market_source

PAGE = """<html><head><title>Кредит для бизнеса Оборотный (с доставкой карты) от СберБанка - взять
кредит для бизнеса, ставки от 18%</title></head><body>Сумма кредита: 1 ₽ - 10 млн ₽
Срок: 1 - 36 месяцев Дата обновления: 25.08.2026 Требуется залог</body></html>"""
LISTING = '<a href="/bank/sberbank/kredity-dlya-biznesa/oborot">x</a>'
PAGES = {
    "/bank/sberbank/kredity-dlya-biznesa": LISTING,
    "/bank/sberbank/kredity-dlya-biznesa/oborot": PAGE,
}


def source(pages: dict[str, str]) -> MyfinSource:
    def handler(request: httpx.Request) -> httpx.Response:
        body = pages.get(request.url.path)
        return httpx.Response(200, text=body) if body is not None else httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return MyfinSource(client, pause=lambda _: None, banks={"sberbank": "Сбербанк"})


def test_source_can_be_created_with_the_default_client() -> None:
    assert MyfinSource() is not None


def test_program_is_parsed_with_correct_units_and_clean_title() -> None:
    offer = parse_program(PAGE, "/bank/sberbank/kredity-dlya-biznesa/oborot", "Сбербанк")
    assert offer is not None
    assert offer.title == "Оборотный"
    assert offer.min_amount.amount == 1
    assert offer.max_amount.amount == 10_000_000
    assert (offer.min_term.value, offer.max_term.value) == (1, 36)
    assert offer.rate_from == Decimal("18.0")
    assert offer.checked_on == date(2026, 8, 25)
    assert offer.note == "Нужен залог."


def test_years_become_months_and_the_minimum_keeps_its_own_unit() -> None:
    page = PAGE.replace("Срок: 1 - 36 месяцев", "Срок: 1 - 3 лет").replace(
        "1 ₽ - 10 млн ₽", "100 тыс ₽ - 5 млн ₽"
    )
    offer = parse_program(page, "/x", "Банк")
    assert offer is not None
    assert offer.min_amount.amount == 100_000
    assert offer.max_term.value == 36


def test_guarantees_zero_rates_and_empty_pages_are_skipped() -> None:
    assert parse_program(PAGE.replace("Оборотный", "Банковские гарантии"), "/x", "Банк") is None
    assert parse_program(PAGE.replace("ставки от 18%", "ставки от 0%"), "/x", "Банк") is None
    assert parse_program("<html>ничего</html>", "/x", "Банк") is None


def test_title_loses_the_bank_suffix_and_promo_brackets() -> None:
    title = "Кредит для бизнеса Овердрафт от Ак Барс Банка - ставки от 10%"
    assert program_title(title) == "Овердрафт"
    assert program_title("Кредит для бизнеса На проект (с картой) от СберБанка - x") == "На проект"


def test_source_collects_programs_of_a_bank() -> None:
    offers = source(PAGES).fetch_all()
    assert [o.bank for o in offers] == ["Сбербанк"]
    assert offers[0].source_url.endswith("/bank/sberbank/kredity-dlya-biznesa/oborot")


def test_source_skips_unreachable_pages_and_banks() -> None:
    assert source({}).fetch_all() == ()
    assert source({"/bank/sberbank/kredity-dlya-biznesa": LISTING}).fetch_all() == ()


def test_live_market_starts_with_the_snapshot_and_updates_from_live_data() -> None:
    market = LiveMarket(source(PAGES), load_market())
    before = {p.code for p in market.products()}
    assert before
    assert market.info().updated_at is None
    assert market.refresh()
    after = market.products()
    assert {p.code for p in after} >= before
    assert any(p.title == "Оборотный" and p.bank == "Сбербанк" for p in after)
    assert market.info().live
    assert market.info().updated_at is not None


def test_failed_refresh_keeps_the_last_known_catalog() -> None:
    market = LiveMarket(source({}), load_market())
    before = market.products()
    assert not market.refresh()
    assert market.products() == before
    assert market.info().updated_at is None


def test_snapshot_only_mode_never_goes_to_the_network() -> None:
    market = LiveMarket(None, load_market())
    assert not market.refresh()
    market.start()
    assert not market.info().live


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, "snapshot"), ("", "snapshot"), ("live", "live"), (" Snapshot ", "snapshot")],
)
def test_market_source_setting(raw: str | None, expected: str) -> None:
    assert parse_market_source(raw) == expected


def test_unknown_market_source_is_rejected() -> None:
    with pytest.raises(InvariantError, match="MARKET_SOURCE"):
        parse_market_source("web")


def test_redirects_are_not_followed_so_the_source_cannot_send_us_to_internal_hosts() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url.host))
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    found = MyfinSource(client, pause=lambda _: None, banks={"sberbank": "Сбербанк"}).fetch_all()
    assert found == ()
    assert set(requested) == {"ru.myfin.by"}


def test_default_client_does_not_follow_redirects() -> None:
    assert MyfinSource()._client.follow_redirects is False  # noqa: SLF001


def test_oversized_pages_and_endless_titles_are_ignored() -> None:
    huge = PAGE + "x" * (3 * 1024 * 1024)
    assert source({"/bank/sberbank/kredity-dlya-biznesa": huge}).fetch_all() == ()
    long_title = PAGE.replace("Оборотный", "Д" * 500)
    assert parse_program(long_title, "/x", "Банк") is None
