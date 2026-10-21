"""Сквозной сценарий против запущенного сервера (REQ-QLT-001).

Запускается, только если задан SMOKE_BASE_URL, например http://127.0.0.1:8000.
Сервер должен работать с моками источников и демо-пользователем (SEED_DEMO=1).
"""

import os
import re
import time
from collections.abc import Iterator
from uuid import uuid4

import httpx
import pytest

from app.application.demo import DEMO_EMAIL, DEMO_PASSWORD
from app.mocks.scenarios import SCENARIOS

BASE_URL_VARIABLE = "SMOKE_BASE_URL"
TIMEOUT_SECONDS = 40
POLL_SECONDS = 1.0
CSRF = re.compile(r'name="csrf" value="([^"]+)"')
FORM_TOKEN = re.compile(r'name="form_token" value="([^"]+)"')
COMPANY = re.compile(r"/companies/([0-9a-f-]{36})$")
SEE_OTHER = 303


def scenario_inn(prefix: str) -> str:
    return next(s.inn for s in SCENARIOS if s.description.startswith(prefix))


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    base = os.environ.get(BASE_URL_VARIABLE)
    if not base:
        pytest.skip(f"{BASE_URL_VARIABLE} не задана: проверка запущенного сервера пропущена")
    with httpx.Client(base_url=base, follow_redirects=False, timeout=15) as session:
        token = FORM_TOKEN.search(session.get("/login").text)
        assert token is not None
        data = {"form_token": token.group(1), "email": DEMO_EMAIL, "password": DEMO_PASSWORD}
        assert session.post("/login", data=data).status_code == SEE_OTHER
        yield session


def csrf_of(client: httpx.Client, path: str) -> str:
    found = CSRF.search(client.get(path).text)
    assert found is not None
    return found.group(1)


def post(client: httpx.Client, path: str, page: str, **data: str) -> httpx.Response:
    return client.post(path, data={"csrf": csrf_of(client, page), **data})


def wait_for(client: httpx.Client, path: str, text: str) -> str:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    body = ""
    while time.monotonic() < deadline:
        body = client.get(path).text
        if text in body:
            return body
        time.sleep(POLL_SECONDS)
    raise AssertionError(
        f"На странице {path} за {TIMEOUT_SECONDS} с не появилось: {text}\n{body[:500]}"
    )


def open_company(client: httpx.Client, inn: str) -> str:
    response = post(client, "/companies/new", "/companies/new", inn=inn)
    found = COMPANY.search(response.headers["location"])
    assert found is not None
    return f"/companies/{found.group(1)}"


def _approve_application(client: httpx.Client, application_page: str) -> None:
    staff_page = f"/staff/credit/{application_page.rsplit('/', maxsplit=1)[-1]}"
    with httpx.Client(base_url=client.base_url, follow_redirects=False) as officer:
        token = FORM_TOKEN.search(officer.get("/login").text)
        assert token is not None
        response = officer.post(
            "/login",
            data={
                "form_token": token.group(1),
                "email": "credit@example.ru",
                "password": DEMO_PASSWORD,
            },
        )
        assert response.status_code == SEE_OTHER
        assert staff_page in officer.get("/staff/credit").text
        csrf = csrf_of(officer, staff_page)
        taken = officer.post(f"{staff_page}/assignment", data={"csrf": csrf, "action": "take"})
        assert taken.status_code == SEE_OTHER
        csrf = csrf_of(officer, staff_page)
        decision = officer.post(
            f"{staff_page}/decision",
            data={"csrf": csrf, "outcome": "approved", "reason": "Проверка пройдена"},
        )
        assert decision.status_code == SEE_OTHER
        history = officer.get(staff_page).text
        assert "Аудит действий" in history
        assert "approved" in history


def _register_customer(client: httpx.Client, email: str) -> None:
    token = FORM_TOKEN.search(client.get("/register").text)
    assert token is not None
    registered = client.post(
        "/register",
        data={
            "form_token": token.group(1),
            "email": email,
            "password": DEMO_PASSWORD,
            "last_name": "Тестов",
            "first_name": "Клиент",
            "patronymic": "",
            "phone": "+79001112233",
            "consent": "on",
        },
    )
    assert registered.status_code == SEE_OTHER


def _reply_from_support(client: httpx.Client, email: str) -> None:
    with httpx.Client(base_url=client.base_url, follow_redirects=False) as agent:
        token = FORM_TOKEN.search(agent.get("/login").text)
        assert token is not None
        response = agent.post(
            "/login",
            data={
                "form_token": token.group(1),
                "email": "support@example.ru",
                "password": DEMO_PASSWORD,
            },
        )
        assert response.status_code == SEE_OTHER
        queue = agent.get("/staff/support").text
        assert email in queue
        found = re.search(r'href="(/staff/support/[0-9a-f-]{36})"', queue)
        assert found is not None
        page = found.group(1)
        token = CSRF.search(agent.get(page).text)
        assert token is not None
        taken = agent.post(f"{page}/action", data={"csrf": token.group(1), "action": "take"})
        assert taken.status_code == SEE_OTHER
        token = CSRF.search(agent.get(page).text)
        assert token is not None
        replied = agent.post(
            f"{page}/message", data={"csrf": token.group(1), "body": "Уже помогаю"}
        )
        assert replied.status_code == SEE_OTHER
        history = agent.get(page).text
        assert "История обращения" in history
        assert "assigned" in history


def test_static_files_are_served(client: httpx.Client) -> None:
    assert client.get("/static/htmx.min.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200


def test_happy_path_ends_with_an_application(client: httpx.Client) -> None:
    page = open_company(client, scenario_inn("Обычное ООО"))
    wait_for(client, page, "Да, это моя компания")
    post(client, f"{page}/confirm", page)
    details = {"role": "director", "city": "Казань", "employees": "12", "tax_system": "osno"}
    post(client, f"{page}/details", page, **details)
    post(client, f"{page}/consent", page, decision="give")
    wait_for(client, page, "рейтинг 780")
    finance = {
        "revenue_12m": "24000000",
        "has_tax_debt": "no",
        "has_loans": "yes",
        "monthly_payments": "20000",
        "debt_balance": "400000",
    }
    post(client, f"{page}/finance", page, **finance)
    offers = wait_for(client, f"{page}/offers", "Оборотный кредит")
    assert "disabled" not in offers
    created = client.post(
        f"{page}/applications",
        data={
            "csrf": csrf_of(client, f"{page}/offers"),
            "product_code": "working-capital",
            "amount": "1000000",
            "term": "24",
            "request_key": uuid4().hex,
        },
    )
    assert created.status_code == SEE_OTHER
    application_page = created.headers["location"]
    assert "В обработке" in client.get(application_page).text
    _approve_application(client, application_page)
    assert "Одобрена" in client.get(application_page).text


def test_support_chat_round_trip_between_customer_and_agent(client: httpx.Client) -> None:
    email = f"support-{uuid4().hex}@example.ru"
    with httpx.Client(base_url=client.base_url, follow_redirects=False) as customer:
        _register_customer(customer, email)
        support_page = customer.get("/support").text
        csrf = CSRF.search(support_page)
        assert csrf is not None
        sent = customer.post(
            "/support/messages",
            data={"csrf": csrf.group(1), "body": "Нужна помощь"},
            files={"attachment": ("synthetic.pdf", b"%PDF-synthetic-document", "application/pdf")},
        )
        assert sent.status_code == SEE_OTHER
        _reply_from_support(customer, email)
        conversation = customer.get("/support").text
        assert "Уже помогаю" in conversation
        assert "/support/attachments/" in conversation


def test_liquidated_company_stops_the_path(client: httpx.Client) -> None:
    page = open_company(client, scenario_inn("Ликвидированная"))
    wait_for(client, page, "ликвидирована")


def test_registry_outage_is_explained(client: httpx.Client) -> None:
    page = open_company(client, scenario_inn("Реестр недоступен"))
    wait_for(client, page, "Реестр временно недоступен")


def test_unknown_company_is_not_found(client: httpx.Client) -> None:
    from app.domain.identity import with_checksum  # noqa: PLC0415 — нужен только в этом тесте

    page = open_company(client, with_checksum("123456780"))
    wait_for(client, page, "не найдена в реестре")
