"""Правки по аудиту интерфейса: вход, кэш страниц, поддержка, кабинет (QA-REPORT.md)."""

import re
from datetime import timedelta
from html import unescape
from uuid import UUID

import pytest
from browser import Browser, Edge
from test_web import COMPANY_URL, finished_path, open_company, signed_in
from world import LLC_INN, PASSWORD, WRONG_PASSWORD, World, bad_bureau, llc_record

from app.application.accounts import (
    LOCKOUT_WINDOW,
    MAX_FAILED_LOGINS,
    MAX_FAILED_LOGINS_ANY_SOURCE,
    LoggedIn,
    LoginLocked,
    login,
)
from app.domain.base import InvariantError
from app.domain.identity import Inn, parse_email, parse_inn, with_checksum

ANNA = parse_email("anna@example.ru")
OWNER_SOURCE = "203.0.113.7"
ATTACKER_SOURCE = "198.51.100.9"


def fail(world: World, source: str, times: int) -> None:
    for _ in range(times):
        login(world.rt, ANNA, "wrong-password-1", source)


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


# --- вход: чужие попытки не запирают владельца ------------------------------------------------


def test_stranger_guessing_does_not_lock_the_owner_out() -> None:
    world = World()
    world.register()
    fail(world, ATTACKER_SOURCE, MAX_FAILED_LOGINS)
    assert isinstance(login(world.rt, ANNA, PASSWORD, OWNER_SOURCE), LoggedIn)


def test_the_guessing_source_stays_locked_even_with_the_right_password() -> None:
    world = World()
    world.register()
    fail(world, ATTACKER_SOURCE, MAX_FAILED_LOGINS)
    result = login(world.rt, ANNA, PASSWORD, ATTACKER_SOURCE)
    assert isinstance(result, LoginLocked)
    assert result.retry_after == LOCKOUT_WINDOW


def test_lock_reports_the_time_left() -> None:
    world = World()
    world.register()
    fail(world, ATTACKER_SOURCE, MAX_FAILED_LOGINS)
    world.clock.advance(timedelta(minutes=10))
    result = login(world.rt, ANNA, PASSWORD, ATTACKER_SOURCE)
    assert isinstance(result, LoginLocked)
    assert result.retry_after == LOCKOUT_WINDOW - timedelta(minutes=10)


def test_guessing_from_many_sources_hits_the_ceiling_for_the_mailbox() -> None:
    world = World()
    world.register()
    for number in range(MAX_FAILED_LOGINS_ANY_SOURCE):
        fail(world, f"192.0.2.{number}", 1)
    assert isinstance(login(world.rt, ANNA, PASSWORD, OWNER_SOURCE), LoginLocked)


def test_web_lock_answers_429_with_retry_after_and_minutes() -> None:
    world = World()
    signed_in(world)
    visitor = Browser(world)
    for _ in range(MAX_FAILED_LOGINS):
        visitor.login(password=WRONG_PASSWORD)
    response = visitor.login(password=PASSWORD)
    assert response.status_code == 429
    assert response.headers["Retry-After"] == str(int(LOCKOUT_WINDOW.total_seconds()))
    assert "Подождите 15 минут" in text_of(response.text)


@pytest.mark.parametrize(("minutes", "word"), [(1, "1 минуту"), (2, "2 минуты"), (11, "11 минут")])
def login_from(visitor: Browser, forwarded: str, password: str) -> int:
    """Код ответа на вход anna@example.ru с заданным `X-Forwarded-For` (ADR-0033)."""
    data = {
        "form_token": visitor.form_token("/login"),
        "email": "anna@example.ru",
        "password": password,
    }
    response = visitor.client.post("/login", data=data, headers={"X-Forwarded-For": forwarded})
    status: int = response.status_code
    return status


def test_lock_behind_a_trusted_proxy_covers_only_the_forwarded_source() -> None:
    world = World()
    world.register()
    visitor = Browser(world, edge=Edge(trusted_proxies="*"))
    for _ in range(MAX_FAILED_LOGINS):
        login_from(visitor, ATTACKER_SOURCE, WRONG_PASSWORD)
    assert login_from(visitor, ATTACKER_SOURCE, PASSWORD) == 429
    assert login_from(visitor, OWNER_SOURCE, PASSWORD) == 303


def test_forwarded_header_is_ignored_without_trusted_proxies() -> None:
    world = World()
    world.register()
    visitor = Browser(world)
    for _ in range(MAX_FAILED_LOGINS):
        login_from(visitor, ATTACKER_SOURCE, WRONG_PASSWORD)
    # Подмена заголовка не даёт другого источника: считается адрес соединения.
    assert login_from(visitor, OWNER_SOURCE, PASSWORD) == 429


@pytest.mark.parametrize(("minutes", "word"), [(1, "1 минуту"), (2, "2 минуты"), (11, "11 минут")])
def test_wait_is_spelled_in_russian(minutes: int, word: str) -> None:
    from app.web.auth_routes import wait_text  # noqa: PLC0415 — вспомогательная функция страницы

    assert wait_text(timedelta(minutes=minutes)) == word


# --- страницы с данными не кешируются ---------------------------------------------------------


def test_pages_with_client_data_are_not_cached_but_static_files_are() -> None:
    browser = signed_in(World())
    assert browser.client.get("/cabinet").headers["Cache-Control"] == "no-store"
    assert browser.client.get("/login").headers["Cache-Control"] == "no-store"
    assert "no-store" not in browser.client.get("/static/app.css").headers["Cache-Control"]


# --- поддержка --------------------------------------------------------------------------------


def test_unknown_support_topic_gets_a_russian_message() -> None:
    browser = signed_in(World())
    response = browser.post("/support", "/support", topic="other", text="Здравствуйте")
    assert response.status_code == 400
    page = text_of(response.text)
    assert "Такой темы обращения нет" in page
    assert "ValueError" not in page
    assert "TicketTopic" not in page


def test_support_entry_from_a_company_names_the_company() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    world.run_worker()
    page = browser.client.get(f"/support?company={company}").text
    assert f"ИНН {LLC_INN.value}" in text_of(page)


def test_support_entry_ignores_a_company_the_client_has_no_access_to() -> None:
    world = World()
    owner = signed_in(world)
    company = open_company(owner)
    stranger = signed_in(World(), "other@example.ru")
    page = stranger.client.get(f"/support?company={company}").text
    assert LLC_INN.value not in page


def test_existing_chat_gets_the_company_in_its_prefill() -> None:
    world = World()
    browser = signed_in(world)
    company = open_company(browser)
    world.run_worker()
    browser.post("/support", "/support", subject="Вопрос", text="Здравствуйте")
    response = browser.client.get(f"/support?company={company}")
    assert response.status_code == 303
    assert "text=" in response.headers["location"]
    assert LLC_INN.value in unescape(response.headers["location"].replace("%20", " "))


# --- ИНН --------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["0000000000", with_checksum("001234567")])
def test_inn_with_region_code_zero_is_rejected(value: str) -> None:
    with pytest.raises(InvariantError, match="код региона"):
        parse_inn(value)


def test_stored_inn_with_region_code_zero_is_still_readable() -> None:
    # Ввод таких ИНН закрыт, но уже сохранённые записи не должны ломать кабинет.
    assert Inn(value="0000000000").value == "0000000000"


# --- кабинет и карточка компании --------------------------------------------------------------


def register_with_other_name(browser: Browser, email: str = "petrov@example.ru") -> None:
    token = browser._form_token("/register")  # noqa: SLF001 — тест воспроизводит форму регистрации
    response = browser.client.post(
        "/register",
        data={
            "form_token": token,
            "email": email,
            "password": PASSWORD,
            "last_name": "Петров",
            "first_name": "Борис",
            "patronymic": "",
            "phone": "+7 900 000-00-01",
            "consent": "on",
        },
    )
    assert response.status_code == 303


def mismatched_company(world: World) -> tuple[Browser, UUID]:
    """Все шаги пройдены, не сходится только ФИО с руководителем в реестре."""
    browser = Browser(world)
    register_with_other_name(browser)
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


def test_cabinet_card_waiting_for_support_says_so() -> None:
    browser, _company = mismatched_company(World())
    page = text_of(browser.client.get("/cabinet").text)
    assert "Ждёт исправления ФИО в поддержке" in page
    assert "Нужно шагов" not in page


def test_company_page_offers_support_with_the_company_attached() -> None:
    browser, company = mismatched_company(World())
    page = browser.client.get(f"/companies/{company}").text
    assert f"/support?topic=name_correction&amp;company={company}" in page or (
        f"/support?topic=name_correction&company={company}" in page
    )
    assert "Если руководитель другой человек" in text_of(page)


def test_company_page_points_to_the_chat_once_the_request_is_sent() -> None:
    browser, company = mismatched_company(World())
    sent = browser.post("/support", "/support", subject="ФИО", text="Прикладываю документ")
    assert sent.status_code == 303
    page = browser.client.get(f"/companies/{company}").text
    assert "Открыть чат поддержки" in page
    assert "Обращение уже отправлено" in text_of(page)
    assert "Написать в поддержку" not in text_of(page)


def test_mismatch_message_no_longer_promises_a_chat_that_exists() -> None:
    browser, company = mismatched_company(World())
    assert "появится позже" not in browser.client.get(f"/companies/{company}").text


def test_invitation_shows_a_confirmation() -> None:
    world = World()
    browser, company = finished_path(world)
    page = f"/companies/{company}"
    response = browser.post(f"{page}/invite", page, email="colleague@example.ru")
    assert response.status_code == 303
    assert "Приглашение отправлено" in text_of(browser.client.get(page).text)


def test_company_page_ids_are_company_urls() -> None:
    # Страховка для помощников выше: адрес страницы компании по-прежнему «/companies/<uuid>».
    assert COMPANY_URL.search(f"/companies/{UUID(int=1)}")


# --- подбор: тупик с честным итогом, шкала, ранее предупреждение об ФИО -------------------------

BAD_INN = parse_inn(with_checksum("770812347"))


def weak_company(world: World, revenue: str) -> tuple[Browser, UUID]:
    """Компания с просрочками в бюро и заданной выручкой; ФИО клиента совпадает с реестром."""
    world.registry.replies[BAD_INN.value] = llc_record()
    world.bureau.replies[BAD_INN.value] = bad_bureau()
    browser = signed_in(world)
    company = open_company(browser, BAD_INN.value)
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
        revenue_12m=revenue,
        revenue_previous_12m="",
        has_tax_debt="yes",
        has_loans="yes",
        monthly_payments="150000",
        debt_balance="2400000",
    )
    return browser, company


def test_offers_page_says_plainly_when_no_product_fits() -> None:
    browser, company = weak_company(World(), "300000")
    page = browser.client.get(f"/companies/{company}/offers?amount=500000&term=12").text
    assert "Сейчас ни один продукт не подходит" in page
    assert "data-no-suitable" in page
    assert f"/support?topic=question&amp;company={company}" in page


def test_offers_page_has_no_dead_end_card_when_a_product_fits() -> None:
    world = World()
    browser, company = finished_path(world)
    page = browser.client.get(f"/companies/{company}/offers?amount=1000000&term=24").text
    assert "data-no-suitable" not in page


def test_risk_scale_is_explained() -> None:
    world = World()
    browser, company = finished_path(world)
    page = text_of(browser.client.get(f"/companies/{company}/offers?amount=1000000&term=24").text)
    assert "Чем больше баллов, тем ниже риск для банка" in page


def test_name_difference_is_flagged_before_the_questionnaire() -> None:
    world = World()
    browser = Browser(world)
    register_with_other_name(browser, "early@example.ru")
    company = open_company(browser)
    world.run_worker()
    page = text_of(browser.client.get(f"/companies/{company}").text)
    assert "а в вашей учётной записи другое ФИО" in page
