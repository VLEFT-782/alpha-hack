"""Сквозной сценарий против запущенного сервера (REQ-QLT-001).

Запускается, только если задан SMOKE_BASE_URL, например http://127.0.0.1:8000.
Сервер должен работать с моками источников и демо-пользователем (SEED_DEMO=1).
Сервер по умолчанию в расширенном режиме процесса: сценарии до выдачи и коллекция запросов идут
в нём. Если сервер запущен с PROCESS_EXTENDED=0, тестам сообщают об этом переменной SMOKE_MANUAL=1:
тогда выполняется только сценарий режима из спецификации.
"""

import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.application.demo import DEMO_EMAIL, DEMO_PASSWORD
from app.mocks.scenarios import SCENARIOS

BASE_URL_VARIABLE = "SMOKE_BASE_URL"
MANUAL_VARIABLE = "SMOKE_MANUAL"
TIMEOUT_SECONDS = 40
POLL_SECONDS = 1.0
CSRF = re.compile(r'name="csrf" value="([^"]+)"')
FORM_TOKEN = re.compile(r'name="form_token" value="([^"]+)"')
COMPANY = re.compile(r"/companies/([0-9a-f-]{36})$")
SEE_OTHER = 303


def scenario_inn(prefix: str) -> str:
    return next(s.inn for s in SCENARIOS if s.description.startswith(prefix))


def server_is_manual() -> bool:
    return os.environ.get(MANUAL_VARIABLE) == "1"


def require_extended() -> None:
    if server_is_manual():
        pytest.skip(f"{MANUAL_VARIABLE}=1: сервер без расширенного режима процесса")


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


def submit_application(client: httpx.Client) -> str:
    page = open_company(client, scenario_inn("Обычное ООО"))
    wait_for(client, page, "Основной ОКВЭД")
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
    application = created.headers["location"]
    assert "В обработке" in client.get(application).text
    return application


def test_default_mode_sends_the_application_to_a_specialist(client: httpx.Client) -> None:
    if not server_is_manual():
        pytest.skip(f"{MANUAL_VARIABLE}=1 не задана: сервер в расширенном режиме")
    application = submit_application(client)
    page = wait_for(client, application, "Ожидайте решения")
    assert "Перейти к оформлению" not in page
    assert "вероятность" not in page


def test_extended_path_ends_with_disbursement(client: httpx.Client) -> None:
    require_extended()
    application = submit_application(client)
    wait_for(client, application, "Перейти к оформлению")
    contract = f"{application}/contract"
    signed = post(client, f"{application}/sign", contract, agree="on")
    assert signed.status_code == SEE_OTHER
    wait_for(client, application, "Кредит выдан")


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


COLLECTION = Path(__file__).resolve().parents[2] / "docs/architecture/postman_collection.json"
VARIABLE = re.compile(r"\{\{([$\w]+)\}\}")
WAIT_MS = re.compile(r"setTimeout\(function \(\) \{\}, (\d+)\)")
EXPECT_CODE = re.compile(r"to\.have\.status\((\d+)\)")
EXPECT_STATUS = re.compile(r'json\(\)\.status\)\.to\.eql\("(\w+)"\)')
SAVE = re.compile(r'collectionVariables\.set\("(\w+)", pm\.response\.json\(\)\.(\w+)\)')
type Item = dict[str, object]


def _fill(text: str, values: dict[str, str]) -> str:
    return VARIABLE.sub(
        lambda m: uuid4().hex if m.group(1) == "$guid" else values[m.group(1)], text
    )


def _scripts(item: Item, listen: str) -> str:
    events = item.get("event", [])
    assert isinstance(events, list)
    return "\n".join(
        "\n".join(event["script"]["exec"]) for event in events if event["listen"] == listen
    )


def _run(session: httpx.Client, item: Item, values: dict[str, str]) -> None:
    request = item["request"]
    assert isinstance(request, dict)
    for found in WAIT_MS.finditer(_scripts(item, "prerequest")):
        time.sleep(int(found.group(1)) / 1000)
    headers = {h["key"]: _fill(h["value"], values) for h in request["header"]}
    body = request.get("body")
    content = _fill(body["raw"], values) if isinstance(body, dict) else None
    url = _fill(request["url"]["raw"], values)
    response = session.request(request["method"], url, headers=headers, content=content)
    tests = _scripts(item, "test")
    name = item["name"]
    for code in EXPECT_CODE.findall(tests):
        assert response.status_code == int(code), f"{name}: {response.status_code} {response.text}"
    for expected in EXPECT_STATUS.findall(tests):
        assert response.json()["status"] == expected, f"{name}: {response.text}"
    for variable, field in SAVE.findall(tests):
        values[variable] = str(response.json()[field])


def _walk(items: list[Item]) -> list[Item]:
    flat: list[Item] = []
    for item in items:
        children = item.get("item")
        flat.extend(_walk(children) if isinstance(children, list) else [item])
    return flat


def test_request_collection_passes_against_server() -> None:
    # REQ-DOC-004: коллекция проходит целиком на запущенном сервере.
    require_extended()
    base = os.environ.get(BASE_URL_VARIABLE)
    if not base:
        pytest.skip(f"{BASE_URL_VARIABLE} не задана: проверка запущенного сервера пропущена")
    collection = json.loads(COLLECTION.read_text())
    values = {v["key"]: v["value"] for v in collection["variable"]}
    values["baseUrl"] = base.rstrip("/")
    with httpx.Client(timeout=15) as session:
        for item in _walk(collection["item"]):
            _run(session, item, values)
