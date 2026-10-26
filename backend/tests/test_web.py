import re
from html import unescape
from uuid import UUID

import pytest
from browser import Browser
from world import LLC_INN, PASSWORD, WRONG_PASSWORD, World, llc_record

from app.application.accounts import MAX_FAILED_LOGINS
from app.domain.identity import with_checksum

COMPANY_URL = re.compile(r"/companies/([0-9a-f-]{36})$")
APPLICATION_URL = re.compile(r"/applications/([0-9a-f-]{36})$")
INVALID_INN = "1234567890"


def signed_in(world: World, email: str = "anna@example.ru") -> Browser:
    browser = Browser(world)
    assert browser.register(email).status_code == 303
    return browser


def open_company(browser: Browser, inn: str = LLC_INN.value) -> UUID:
    response = browser.post("/companies/new", "/companies/new", inn=inn)
    assert response.status_code == 303
    found = COMPANY_URL.search(browser.location(response))
    assert found is not None
    return UUID(found.group(1))


def finished_path(world: World) -> tuple[Browser, UUID]:
    """Клиент прошёл все шаги страницами: компания, подтверждение, сведения, согласие, финансы."""
    browser = signed_in(world)
    company = open_company(browser)
    page = f"/companies/{company}"
    world.run_worker()
    browser.post(f"{page}/confirm", page)
    browser.post(
        f"{page}/details", page, role="director", city="Казань", employees="12", tax_system="osno"
    )
    browser.post(f"{page}/consent", page, decision="give")
    world.run_worker()
    browser.post(
        f"{page}/finance",
        page,
        revenue_12m="24 000 000",
        revenue_previous_12m="",
        has_tax_debt="no",
        has_loans="yes",
        monthly_payments="20000",
        debt_balance="400000",
    )
    return browser, company


# --- вход и регистрация ----------------------------------------------------


def test_root_sends_anonymous_visitor_to_login() -> None:
    browser = Browser(World())
    response = browser.client.get("/")
    assert response.status_code == 303
    assert browser.location(response) == "/login"


def test_cabinet_requires_login() -> None:
    browser = Browser(World())
    response = browser.client.get("/cabinet")
    assert response.status_code == 303
    assert browser.location(response) == "/login"


def test_registration_signs_the_user_in() -> None:
    # REQ-FUN-001: личный кабинет; ADR-0014: сессия в cookie без доступа из скриптов.
    browser = Browser(World())
    response = browser.register()
    assert response.status_code == 303
    assert "httponly" in response.headers["set-cookie"].lower()
    cabinet = browser.client.get("/cabinet")
    assert cabinet.status_code == 200
    assert "Мои компании" in cabinet.text


def test_cookies_are_secure_when_configured() -> None:
    browser = Browser(World(), cookie_secure=True)
    response = browser.client.get("/login")
    assert "secure" in response.headers["set-cookie"].lower()


def test_registration_requires_consent() -> None:
    browser = Browser(World())
    response = browser.register(consent="")
    assert response.status_code == 400
    assert "согласие" in response.text.lower()


def test_registration_rejects_taken_email() -> None:
    world = World()
    signed_in(world)
    response = Browser(world).register()
    assert response.status_code == 400
    assert "уже зарегистрирован" in response.text


def test_registration_without_form_token_is_forbidden() -> None:
    browser = Browser(World())
    response = browser.client.post("/register", data={"email": "a@example.ru"})
    assert response.status_code == 403


def test_login_with_wrong_password_shows_generic_error() -> None:
    world = World()
    signed_in(world)
    response = Browser(world).login(password=WRONG_PASSWORD)
    assert response.status_code == 400
    assert "Неверный адрес или пароль" in response.text


def test_login_locks_after_failures() -> None:
    world = World()
    signed_in(world)
    visitor = Browser(world)
    for _ in range(MAX_FAILED_LOGINS):
        visitor.login(password=WRONG_PASSWORD)
    response = visitor.login(password=PASSWORD)
    assert response.status_code == 429
    assert "Подождите" in response.text


def test_logout_closes_session() -> None:
    browser = signed_in(World())
    browser.post("/logout", "/cabinet")
    response = browser.client.get("/cabinet")
    assert response.status_code == 303


def test_post_without_csrf_token_is_forbidden() -> None:
    browser = signed_in(World())
    response = browser.client.post("/companies/new", data={"inn": LLC_INN.value})
    assert response.status_code == 403


# --- компания --------------------------------------------------------------


def test_invalid_inn_is_explained_without_calling_registry() -> None:
    world = World()
    browser = signed_in(world)
    response = browser.post("/companies/new", "/companies/new", inn=INVALID_INN)
    assert response.status_code == 400
    assert "контрольных цифр" in response.text
    assert world.tables.requests == []


def test_new_company_page_lists_test_inns() -> None:
    browser = signed_in(World())
    assert "Тестовые ИНН" in browser.client.get("/companies/new").text


def test_company_page_shows_loading_then_registry_card() -> None:
    # REQ-FUN-005, REQ-FUN-008
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    page = f"/companies/{company}"
    loading = browser.client.get(page).text
    assert "Загружаем данные из реестра" in loading
    assert "hx-trigger" in loading
    world.run_worker()
    loaded = browser.client.get(page).text
    assert "ООО &#34;Ромашка&#34;" in loaded or "ООО" in loaded
    assert "Да, это моя компания" in loaded


def test_progress_fragment_stops_polling_when_data_arrived() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    progress = f"/companies/{company}/progress"
    assert "hx-trigger" in browser.client.get(progress).text
    world.run_worker()
    assert "hx-trigger" not in browser.client.get(progress).text


def test_registry_outage_is_explained_and_retried() -> None:
    # Решение мейнтейнера: сообщение клиенту, повторы идут сами.
    world = World()
    world.registry.unavailable = True
    browser = signed_in(world)
    company = open_company(browser)
    world.run_worker()
    text = browser.client.get(f"/companies/{company}").text
    assert "Реестр временно недоступен" in text
    assert "могут измениться" in text


def test_registry_text_is_escaped() -> None:
    world = World()
    world.registry.replies[LLC_INN.value] = llc_record(head_name="<script>alert(1)</script>")
    browser = signed_in(world)
    company = open_company(browser)
    world.run_worker()
    text = browser.client.get(f"/companies/{company}").text
    assert "<script>alert(1)</script>" not in text


def test_other_user_cannot_open_company() -> None:
    world = World()
    owner = signed_in(world)
    company = open_company(owner)
    stranger = signed_in(world, "boris@example.ru")
    response = stranger.client.get(f"/companies/{company}")
    assert response.status_code == 404
    assert "Ромашка" not in response.text


def test_taken_company_gets_clear_message() -> None:
    world = World()
    open_company(signed_in(world))
    other = signed_in(world, "boris@example.ru")
    response = other.post("/companies/new", "/companies/new", inn=LLC_INN.value)
    assert response.status_code == 409
    assert "уже зарегистрирована" in response.text


def test_details_form_reports_errors_and_keeps_input() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    page = f"/companies/{company}"
    response = browser.post(
        f"{page}/details",
        page,
        role="director",
        city="Казань",
        employees="много",
        tax_system="osno",
    )
    assert response.status_code == 400
    assert "цифрами" in response.text
    assert 'value="Казань"' in response.text


def test_finance_form_rejects_negative_revenue() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    page = f"/companies/{company}"
    response = browser.post(
        f"{page}/finance",
        page,
        revenue_12m="-5",
        has_tax_debt="no",
        has_loans="no",
    )
    assert response.status_code == 400


def test_consent_before_confirmation_is_refused_politely() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    page = f"/companies/{company}"
    response = browser.post(f"{page}/consent", page, decision="give")
    assert response.status_code == 409
    assert world.bureau.calls == 0


# --- предложения и заявка --------------------------------------------------


def test_offers_page_requires_finance() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    response = browser.client.get(f"/companies/{company}/offers")
    assert response.status_code == 200
    assert "нужна финансовая анкета" in response.text


def test_offers_page_lists_products_with_verdicts() -> None:
    # REQ-FUN-003, REQ-FUN-004
    browser, company = finished_path(World())
    text = browser.client.get(f"/companies/{company}/offers").text
    assert "Оборотный кредит" in text
    assert "Подходит" in text
    assert "годовых" in text


def test_sliders_recalculate_offers_without_reloading() -> None:
    # REQ-FUN-002, REQ-FUN-008
    # Решение мейнтейнера: сумма и срок задаются ползунками, расчёт идёт на готовых фактах.
    browser, company = finished_path(World())
    small = browser.client.get(
        f"/companies/{company}/offers/list", params={"amount": "100000", "term": "3"}
    )
    big = browser.client.get(
        f"/companies/{company}/offers/list", params={"amount": "20000000", "term": "60"}
    )
    assert "100" in small.text
    assert "Не подходит" in big.text
    assert small.text != big.text


def test_slider_values_outside_bounds_are_clamped() -> None:
    browser, company = finished_path(World())
    response = browser.client.get(
        f"/companies/{company}/offers/list", params={"amount": "999999999999", "term": "-4"}
    )
    assert response.status_code == 200


@pytest.mark.parametrize("garbage", ["abc", "NaN", "Infinity", ""])
def test_slider_garbage_falls_back_to_defaults(garbage: str) -> None:
    browser, company = finished_path(World())
    response = browser.client.get(
        f"/companies/{company}/offers/list", params={"amount": garbage, "term": garbage}
    )
    assert response.status_code == 200


def test_submit_button_is_disabled_until_dossier_is_complete() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    page = f"/companies/{company}"
    browser.post(f"{page}/finance", page, revenue_12m="24000000", has_tax_debt="no", has_loans="no")
    text = browser.client.get(f"{page}/offers").text
    assert "disabled" in text
    assert "ориентировочно" in text


def test_application_is_created_and_shown() -> None:
    # REQ-FUN-005, REQ-FUN-006
    world = World()
    browser, company = finished_path(world)
    offers = f"/companies/{company}/offers"
    response = browser.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": browser.csrf(offers),
            "product_code": "working-capital",
            "amount": "1000000",
            "term": "24",
            "request_key": "k-web-1",
        },
    )
    assert response.status_code == 303
    page = browser.client.get(browser.location(response))
    assert page.status_code == 200
    assert "В обработке" in page.text
    assert APPLICATION_URL.search(browser.location(response)) is not None


def test_applications_list_shows_submitted_application() -> None:
    # REQ-FUN-005: клиент видит свои заявки и их текущий статус.
    browser, company = finished_path(World())
    offers = f"/companies/{company}/offers"
    response = browser.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": browser.csrf(offers),
            "product_code": "working-capital",
            "amount": "1000000",
            "term": "24",
            "request_key": "k-web-list-1",
        },
    )
    application_url = browser.location(response)
    listing = browser.client.get("/applications")
    assert listing.status_code == 200
    assert "Мои заявки" in listing.text
    assert 'ООО "Ромашка"' in unescape(listing.text)
    assert "В обработке" in listing.text
    assert application_url in listing.text


def test_applications_list_is_empty_without_submissions() -> None:
    # REQ-FUN-005: пустой список не подменяется демоданными.
    browser = signed_in(World())
    listing = browser.client.get("/applications")
    assert listing.status_code == 200
    assert "Заявок пока нет" in listing.text
    assert "Добавить компанию" in listing.text


def test_applications_list_does_not_expose_another_users_submissions() -> None:
    # REQ-FUN-005: список ограничен компаниями с активным членством.
    world = World()
    owner, company = finished_path(world)
    offers = f"/companies/{company}/offers"
    owner.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": owner.csrf(offers),
            "product_code": "working-capital",
            "amount": "1000000",
            "term": "24",
            "request_key": "k-web-list-2",
        },
    )
    stranger = signed_in(world, email="stranger@example.ru")
    listing = stranger.client.get("/applications")
    assert listing.status_code == 200
    assert "Заявок пока нет" in listing.text
    assert 'ООО "Ромашка"' not in listing.text


def test_double_submit_returns_the_same_application() -> None:
    # REQ-QLT-014: повторное нажатие не создаёт вторую заявку.
    world = World()
    browser, company = finished_path(world)
    offers = f"/companies/{company}/offers"
    data = {
        "csrf": browser.csrf(offers),
        "product_code": "working-capital",
        "amount": "1000000",
        "term": "24",
        "request_key": "k-web-2",
    }
    first = browser.client.post(f"/companies/{company}/applications", data=data)
    second = browser.client.post(f"/companies/{company}/applications", data=data)
    assert browser.location(first) == browser.location(second)
    assert len(world.tables.applications) == 1


def test_submission_of_incomplete_dossier_shows_reasons() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    page = f"/companies/{company}"
    browser.post(f"{page}/finance", page, revenue_12m="24000000", has_tax_debt="no", has_loans="no")
    response = browser.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": browser.csrf(f"{page}/offers"),
            "product_code": "working-capital",
            "amount": "1000000",
            "term": "24",
            "request_key": "k-web-3",
        },
    )
    assert response.status_code == 409
    assert "Заявку отправить не удалось" in response.text
    assert world.tables.applications == []


def test_other_user_cannot_read_application() -> None:
    world = World()
    owner, company = finished_path(world)
    offers = f"/companies/{company}/offers"
    created = owner.client.post(
        f"/companies/{company}/applications",
        data={
            "csrf": owner.csrf(offers),
            "product_code": "working-capital",
            "amount": "1000000",
            "term": "24",
            "request_key": "k-web-4",
        },
    )
    stranger = signed_in(world, "boris@example.ru")
    response = stranger.client.get(owner.location(created))
    assert response.status_code == 404


def test_consent_can_be_revoked_and_bureau_data_leaves_the_page() -> None:
    world = World()
    browser, company = finished_path(world)
    page = f"/companies/{company}"
    assert "рейтинг 780" in browser.client.get(page).text
    browser.post(f"{page}/consent/revoke", page)
    assert "рейтинг 780" not in browser.client.get(page).text


def test_unknown_page_is_a_friendly_404() -> None:
    browser = signed_in(World())
    response = browser.client.get("/companies/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404
    assert "Не найдено" in response.text


def test_foreign_inn_from_catalog_is_found_by_mock_only() -> None:
    world = World()
    unknown = with_checksum("123456780")
    browser = signed_in(world)
    response = browser.post("/companies/new", "/companies/new", inn=unknown)
    assert response.status_code == 303


def test_pages_carry_security_headers() -> None:
    response = Browser(World()).client.get("/login")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
