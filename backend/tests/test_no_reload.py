"""Работа без перезагрузки страницы и фильтры подбора (ADR-0022, правки после показа)."""

import re
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from browser import Browser
from test_bank_web import manual_case, open_ticket_with_file, staff_browser
from test_web import finished_path, signed_in
from world import World

from app.catalog.products import load_products
from app.domain.credit import NeedRequest, RiskScore, Suitable, Unsuitable
from app.domain.dossier import UserRole
from app.domain.money import Money, TermMonths
from app.logic.offers import OfferFilter, OfferSort, evaluate_offers, filter_verdicts

TICKET_URL = re.compile(r"/support/([0-9a-f-]{36})$")
HTMX = {"HX-Request": "true"}
TEMPLATES = Path(__file__).parents[1] / "src/app/web/templates"


def open_chat(browser: Browser) -> str:
    response = browser.client.post(
        "/support",
        data={"csrf": browser.csrf("/support"), "subject": "Вопрос", "text": "Здравствуйте"},
    )
    assert response.status_code == 303
    found = TICKET_URL.search(browser.location(response))
    assert found is not None
    return f"/support/{UUID(found.group(1))}"


def test_message_sent_by_htmx_returns_only_the_chat() -> None:
    browser = signed_in(World())
    page = open_chat(browser)
    response = browser.client.post(
        f"{page}/messages",
        data={"csrf": browser.csrf(page), "text": "Когда ответ?"},
        headers=HTMX,
    )
    assert response.status_code == 200
    assert 'id="chat"' in response.text
    assert "Когда ответ?" in response.text
    assert "<html" not in response.text


def test_message_sent_without_htmx_still_redirects() -> None:
    browser = signed_in(World())
    page = open_chat(browser)
    response = browser.client.post(
        f"{page}/messages", data={"csrf": browser.csrf(page), "text": "Ещё вопрос"}
    )
    assert response.status_code == 303
    assert browser.location(response) == page


def test_empty_message_by_htmx_puts_error_above_the_field() -> None:
    browser = signed_in(World())
    page = open_chat(browser)
    response = browser.client.post(
        f"{page}/messages", data={"csrf": browser.csrf(page), "text": "   "}, headers=HTMX
    )
    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == "#composer-error"
    assert 'role="alert"' in response.text
    assert "<html" not in response.text


def test_chat_page_has_a_place_for_errors_and_scrolls_inside() -> None:
    browser = signed_in(World())
    page = open_chat(browser)
    text = browser.client.get(page).text
    assert 'id="composer-error"' in text
    assert 'hx-post="' + page + '/messages"' in text
    css = (Path(__file__).parents[1] / "src/app/web/static/app.css").read_text()
    thread = css.split(".chat-thread {", 1)[1].split("}", 1)[0]
    assert "overflow-y: auto" in thread
    assert "max-height" in thread


def test_pages_swap_inside_one_container_and_files_are_downloaded_normally() -> None:
    browser = signed_in(World())
    page = open_chat(browser)
    text = browser.client.get(page).text
    assert 'hx-boost="true"' in text
    assert 'id="page"' in text
    assert (
        text.index('id="page"')
        < text.index("<main>")
        < text.index("</main>")
        < text.rindex("</div>")
    )
    assert 'class="backdrop"' in text.split('id="page"', 1)[0]
    chat = (TEMPLATES / "_chat.html").read_text()
    assert 'href="/attachments/{{ line.attachment.id }}" hx-boost="false"' in chat


# Формулировки, закреплённые спецификациями «что если» и «анкета из выписки» вместе с тире.
SPEC_DASH_PHRASES = ("Решение сразу — до", "{{ statement.excluded_amount|money }} — свои переводы")


def test_templates_have_no_long_dashes() -> None:
    for template in TEMPLATES.glob("*.html"):
        text = template.read_text()
        for phrase in SPEC_DASH_PHRASES:
            text = text.replace(phrase, "")
        assert "—" not in text, template.name


def verdicts() -> tuple[Suitable | Unsuitable, ...]:
    need = NeedRequest(amount=Money(amount=Decimal(1_000_000)), term=TermMonths(value=24))
    score = RiskScore(points=60, reasons=())
    return evaluate_offers(load_products(), need, score, Decimal(2_000_000))


def test_filter_without_choices_keeps_everything_in_catalog_order() -> None:
    everything = verdicts()
    assert filter_verdicts(everything, OfferFilter()) == everything
    assert not OfferFilter().is_active


def test_filter_by_product_and_suitable_only() -> None:
    everything = verdicts()
    codes = {verdict.product.code for verdict in everything}
    one = sorted(codes)[0]
    only = filter_verdicts(everything, OfferFilter(product_code=one))
    assert {verdict.product.code for verdict in only} == {one}
    suitable = filter_verdicts(everything, OfferFilter(suitable_only=True))
    assert suitable
    assert all(isinstance(verdict, Suitable) for verdict in suitable)


def test_payment_cap_hides_costlier_and_refused_offers() -> None:
    everything = verdicts()
    payments = sorted(v.monthly_payment.amount for v in everything if isinstance(v, Suitable))
    assert len(payments) >= 2
    cap = payments[0]
    shown = filter_verdicts(everything, OfferFilter(max_payment=cap))
    assert shown
    assert all(isinstance(v, Suitable) and v.monthly_payment.amount <= cap for v in shown)


def test_sort_puts_cheapest_first_and_refusals_last() -> None:
    everything = verdicts()
    by_rate = filter_verdicts(everything, OfferFilter(sort=OfferSort.RATE))
    rates = [v.annual_rate for v in by_rate if isinstance(v, Suitable)]
    assert rates == sorted(rates)
    by_payment = filter_verdicts(everything, OfferFilter(sort=OfferSort.PAYMENT))
    payments = [v.monthly_payment.amount for v in by_payment if isinstance(v, Suitable)]
    assert payments == sorted(payments)
    kinds = [isinstance(v, Suitable) for v in by_payment]
    assert kinds == sorted(kinds, reverse=True)


def test_offers_list_applies_filters_from_the_query() -> None:
    browser, company = finished_path(World())
    path = f"/companies/{company}/offers/list"
    base = {"amount": "1000000", "term": "24"}
    plain = browser.client.get(path, params=base).text
    assert plain.count('class="card offer-card"') >= 2
    one = browser.client.get(path, params={**base, "product": "overdraft"}).text
    assert one.count('class="card offer-card"') == 1
    assert "Овердрафт" in one
    nothing = browser.client.get(path, params={**base, "max_payment": "1"}).text
    assert "data-filtered-empty" in nothing
    assert 'class="card offer-card"' not in nothing


def test_offers_list_ignores_garbage_filters() -> None:
    browser, company = finished_path(World())
    path = f"/companies/{company}/offers/list"
    garbage = {
        "amount": "1000000",
        "term": "24",
        "product": "x",
        "max_payment": "abc",
        "sort": "zzz",
        "fit": "q",
    }
    plain = browser.client.get(path, params={"amount": "1000000", "term": "24"}).text
    # Одноразовый ключ заявки у каждого ответа свой: сравниваем всё остальное.
    key = re.compile(r'name="request_key" value="[^"]*"')
    assert key.sub("", browser.client.get(path, params=garbage).text) == key.sub("", plain)


def test_offers_page_shows_filter_controls_with_the_chosen_values() -> None:
    browser, company = finished_path(World())
    page = browser.client.get(
        f"/companies/{company}/offers", params={"fit": "suitable", "sort": "rate"}
    ).text
    assert 'name="max_payment"' in page
    assert 'name="sort"' in page
    assert re.search(r'name="fit" value="suitable" checked', page)
    assert re.search(r'value="rate" selected', page)


def test_client_header_always_has_the_bell() -> None:
    browser = signed_in(World())
    page = browser.client.get("/cabinet").text
    assert 'id="updates"' in page
    assert 'class="bell"' in page
    assert "bell-badge" not in page


def test_static_files_are_linked_with_a_version() -> None:
    page = signed_in(World()).client.get("/cabinet").text
    assert re.search(r'/static/app\.css\?v=\d+"', page)
    assert re.search(r'/static/app\.js\?v=\d+"', page)


def test_static_files_are_cached_and_versioned_ones_are_immutable() -> None:
    client = signed_in(World()).client
    plain = client.get("/static/favicon.svg")
    assert plain.headers["cache-control"] == "public, max-age=86400"
    versioned = client.get("/static/app.css?v=1")
    assert "immutable" in versioned.headers["cache-control"]
    assert "cache-control" not in client.get("/static/no-such-file.js").headers


def test_staff_queue_counts_are_pills_not_text_in_brackets() -> None:
    world = World()
    officer = staff_browser(world, UserRole.SUPPORT, "queue@example.ru")
    page = officer.client.get("/bank/support").text
    assert 'class="count"' in page
    assert "Мои (" not in page


def test_offer_parameters_card_does_not_stick_over_the_what_if_card() -> None:
    """Параметры и «Что если» стоят в одной колонке: липкая карточка заезжала на соседнюю."""
    css = (Path(__file__).parents[1] / "src/app/web/static/app.css").read_text()
    rules = re.findall(r"\.offer-parameters\s*\{([^}]*)\}", css)
    assert rules
    assert not any("sticky" in rule or "fixed" in rule for rule in rules)


def test_status_badge_wraps_inside_its_background() -> None:
    """Длинный статус («Банк предлагает другие условия») не должен вылезать за цветную плашку."""
    css = (Path(__file__).parents[1] / "src/app/web/static/app.css").read_text()
    rule = re.search(r"\n\.badge \{([^}]*)\}", css)
    assert rule is not None
    assert "nowrap" not in rule.group(1)
    assert "max-width: 100%" in rule.group(1)


def test_whole_queue_row_opens_the_item_not_only_its_text() -> None:
    """Заявку и обращение открывает вся строка: ссылка растянута на строку, а не только на текст."""
    world = World()
    client, application = manual_case(world)
    open_ticket_with_file(client)
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "rows-credit@example.ru")
    support = staff_browser(world, UserRole.SUPPORT, "rows-support@example.ru")
    applications = officer.client.get("/bank/applications").text
    tickets = support.client.get("/bank/support").text
    assert f'<a class="row-link" href="/bank/applications/{application}">' in applications
    assert re.search(r'<a class="row-link" href="/bank/support/[0-9a-f-]{36}">', tickets)
    css = (Path(__file__).parents[1] / "src/app/web/static/app.css").read_text()
    stretched = re.search(r"table\.queue td a\.row-link::after \{([^}]*)\}", css)
    assert stretched is not None
    assert "position: absolute" in stretched.group(1)
    assert "inset: 0" in stretched.group(1)
    assert re.search(r"table\.queue tbody tr \{[^}]*position: relative", css)


def test_staff_menus_hold_only_their_own_items() -> None:
    """У кредитного специалиста нет «Системы», у поддержки нет «Политики» и «Заявок»."""
    world = World()
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "menu-credit@example.ru")
    support = staff_browser(world, UserRole.SUPPORT, "menu-support@example.ru")

    def items(browser: Browser, path: str) -> list[str]:
        nav = re.search(r'<nav class="bottom-nav".*?</nav>', browser.client.get(path).text, re.S)
        assert nav is not None
        return re.findall(r"</svg>([^<]+)</a>", nav.group(0))

    assert items(officer, "/bank/applications") == ["Политика", "Заявки", "Журнал"]
    assert items(support, "/bank/support") == ["Обращения", "Журнал", "Поиск запроса", "Система"]
    assert officer.client.get("/bank/system").status_code == 200
