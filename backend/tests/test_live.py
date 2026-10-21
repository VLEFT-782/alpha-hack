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
    assert "В обработке" in client.get(created.headers["location"]).text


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
