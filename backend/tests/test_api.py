"""JSON API: сквозной путь эксперта по токену (REQ-DOC-002, REQ-DOC-004, REQ-QLT-008, 009, 011)."""

import json
from pathlib import Path

import pytest
from browser import make_client
from fastapi.testclient import TestClient
from world import LLC_INN, PASSWORD, World, llc_record, no_history

from app.domain.dossier import UserRole
from app.domain.identity import parse_inn, with_checksum

NEW_INN = parse_inn(with_checksum("770812346"))
DOCS = Path(__file__).resolve().parents[2] / "docs/architecture"
COLLECTION = DOCS / "postman_collection.json"


def token(client: TestClient, email: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def register(client: TestClient, email: str = "anna@example.ru") -> dict[str, str]:
    body = {
        "email": email,
        "password": PASSWORD,
        "last_name": "Иванова",
        "first_name": "Анна",
        "patronymic": "Сергеевна",
        "phone": "+7 900 000-00-00",
        "personal_data_consent": True,
    }
    response = client.post("/api/v1/auth/register", json=body)
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def onboard(world: World, client: TestClient, auth: dict[str, str], inn: str) -> str:
    created = client.post("/api/v1/companies", json={"inn": inn}, headers=auth)
    assert created.status_code == 201, created.text
    company = created.json()["id"]
    world.run_worker()
    base = f"/api/v1/companies/{company}"
    assert client.post(f"{base}/confirm", headers=auth).status_code == 200
    details = {"role": "director", "city": "Казань", "employees": 12, "tax_system": "osno"}
    assert client.put(f"{base}/details", json=details, headers=auth).status_code == 200
    consent = client.post(f"{base}/bureau-consent", json={"decision": "give"}, headers=auth)
    assert consent.status_code == 200
    world.run_worker()
    finance = {"revenue_12m": "24000000", "monthly_payments": "20000", "debt_balance": "400000"}
    dossier = client.put(f"{base}/finance", json=finance, headers=auth)
    assert dossier.status_code == 200
    assert dossier.json()["readiness"]["can_submit"] is True
    return str(company)


def submit(
    client: TestClient, auth: dict[str, str], company: str, key: str = "key-00000001"
) -> str:
    body = {"product_code": "working-capital", "amount": "1000000", "term_months": 24}
    headers = {**auth, "Idempotency-Key": key}
    response = client.post(f"/api/v1/companies/{company}/applications", json=body, headers=headers)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


@pytest.fixture
def world() -> World:
    w = World()
    w.registry.replies[NEW_INN.value] = llc_record()
    w.bureau.replies[NEW_INN.value] = no_history()
    return w


def test_requests_without_token_are_rejected(world: World) -> None:
    client = make_client(world)
    response = client.get("/api/v1/companies")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert "токен" in response.json()["detail"]


def test_full_path_through_api(world: World) -> None:
    client = make_client(world)
    auth = register(client)
    company = onboard(world, client, auth, LLC_INN.value)
    offers = client.get(
        f"/api/v1/companies/{company}/offers",
        params={"amount": "1000000", "term_months": 24},
        headers=auth,
    ).json()
    assert offers["provisional"] is False
    assert any(offer["suitable"] for offer in offers["offers"])
    application = submit(client, auth, company)
    status = client.get(f"/api/v1/applications/{application}", headers=auth).json()
    assert status["status"] == "in_processing"
    assert status["probability"] is None
    world.decide_in_background()
    approved = client.get(f"/api/v1/applications/{application}", headers=auth).json()
    assert approved["status"] == "approved"
    assert approved["probability"] is None
    unconfirmed = client.post(
        f"/api/v1/applications/{application}/sign", json={"agree": False}, headers=auth
    )
    assert unconfirmed.status_code == 409
    signed = client.post(
        f"/api/v1/applications/{application}/sign", json={"agree": True}, headers=auth
    )
    assert signed.json()["status"] == "signed"
    world.decide_in_background()
    final = client.get(f"/api/v1/applications/{application}", headers=auth).json()
    assert final["status"] == "disbursed"
    assert final["status_title"] == "Кредит выдан"


def test_repeated_submission_returns_same_application(world: World) -> None:
    client = make_client(world)
    auth = register(client)
    company = onboard(world, client, auth, LLC_INN.value)
    first = submit(client, auth, company, "same-key-123")
    body = {"product_code": "working-capital", "amount": "1000000", "term_months": 24}
    headers = {**auth, "Idempotency-Key": "same-key-123"}
    again = client.post(f"/api/v1/companies/{company}/applications", json=body, headers=headers)
    assert again.status_code == 200
    assert again.json()["id"] == first


def test_refusal_lists_reasons(world: World) -> None:
    client = make_client(world)
    auth = register(client)
    created = client.post("/api/v1/companies", json={"inn": LLC_INN.value}, headers=auth)
    company = created.json()["id"]
    body = {"product_code": "working-capital", "amount": "1000000", "term_months": 24}
    headers = {**auth, "Idempotency-Key": "key-00000001"}
    refused = client.post(f"/api/v1/companies/{company}/applications", json=body, headers=headers)
    assert refused.status_code == 409
    assert refused.json()["reasons"]


def test_invalid_inn_is_422(world: World) -> None:
    client = make_client(world)
    auth = register(client)
    response = client.post("/api/v1/companies", json={"inn": "1234567890"}, headers=auth)
    assert response.status_code == 422
    assert "ИНН" in response.json()["detail"]


def test_officer_counter_offer_and_client_sees_same_status(world: World) -> None:
    client = make_client(world)
    auth = register(client)
    company = onboard(world, client, auth, NEW_INN.value)
    application = submit(client, auth, company)
    world.decide_in_background()
    world.staff(UserRole.CREDIT_OFFICER, "officer@example.ru")
    officer = token(client, "officer@example.ru")
    queue = client.get("/api/v1/bank/applications", headers=officer).json()
    assert [item["application"]["id"] for item in queue] == [application]
    assert "Нет кредитной истории" in queue[0]["decision_reasons"]
    base = f"/api/v1/bank/applications/{application}"
    assert client.post(f"{base}/take", headers=officer).status_code == 200
    decision = {
        "outcome": "counter",
        "note": "Предлагаем меньшую сумму",
        "amount": "600000",
        "term_months": 24,
    }
    card = client.post(f"{base}/decision", json=decision, headers=officer).json()
    assert card["application"]["status"] == "counter_offer"
    seen = client.get(f"/api/v1/applications/{application}", headers=auth).json()
    assert seen["status"] == card["application"]["status"]
    assert seen["offer"]["amount"] == "600000.00"
    accepted = client.post(f"/api/v1/applications/{application}/offer/accept", headers=auth)
    assert accepted.json()["status"] == "approved"
    history = client.get(base, headers=officer).json()["history"]
    assert [h["action"] for h in history][-1] == "Клиент принял условия"


def test_roles_are_enforced(world: World) -> None:
    client = make_client(world)
    auth = register(client)
    world.staff(UserRole.SUPPORT, "support@example.ru")
    support = token(client, "support@example.ru")
    assert client.get("/api/v1/bank/applications", headers=support).status_code == 403
    assert client.get("/api/v1/bank/applications", headers=auth).status_code == 403
    assert client.get("/api/v1/companies", headers=support).status_code == 403
    assert client.get("/api/v1/bank/audit", headers=auth).status_code == 403


def test_support_ticket_through_api(world: World) -> None:
    client = make_client(world)
    auth = register(client)
    opened = client.post(
        "/api/v1/support/tickets",
        json={"topic": "question", "subject": "Когда решение?", "text": "Подскажите сроки"},
        headers=auth,
    )
    assert opened.status_code == 201, opened.text
    ticket = opened.json()["id"]
    world.staff(UserRole.SUPPORT, "support@example.ru")
    support = token(client, "support@example.ru")
    assert [t["id"] for t in client.get("/api/v1/support/tickets", headers=support).json()] == [
        ticket
    ]
    base = f"/api/v1/support/tickets/{ticket}"
    assert client.post(f"{base}/take", headers=support).status_code == 200
    reply = client.post(
        f"{base}/messages", json={"text": "Обычно несколько минут"}, headers=support
    )
    assert reply.status_code == 200
    messages = client.get(base, headers=auth).json()["messages"]
    assert [m["author_kind"] for m in messages] == ["client", "support"]
    no_file = client.post(
        f"{base}/name-correction",
        json={"last_name": "Петрова", "first_name": "Анна", "reason": "Свидетельство"},
        headers=support,
    )
    assert no_file.status_code == 409


def test_logout_revokes_token(world: World) -> None:
    client = make_client(world)
    auth = register(client)
    assert client.post("/api/v1/auth/logout", headers=auth).status_code == 204
    assert client.get("/api/v1/me", headers=auth).status_code == 401


def _collection_requests(items: list[dict[str, object]]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for item in items:
        children = item.get("item")
        if isinstance(children, list):
            found.extend(_collection_requests(children))
            continue
        request = item["request"]
        assert isinstance(request, dict)
        url = request["url"]
        assert isinstance(url, dict)
        path = "/" + "/".join(str(part) for part in url["path"])
        found.append((str(request["method"]).lower(), path))
    return found


def _matches(template: str, path: str) -> bool:
    left, right = template.strip("/").split("/"), path.strip("/").split("/")
    return len(left) == len(right) and all(
        a == b or a.startswith("{") or b.startswith("{{") for a, b in zip(left, right, strict=True)
    )


def test_request_collection_matches_contract() -> None:
    # REQ-DOC-004 и REQ-QLT-008: каждый запрос коллекции есть в контракте OpenAPI.
    contract = json.loads((DOCS / "openapi.json").read_text())
    collection = json.loads(COLLECTION.read_text())
    operations = [
        (method, path) for path, methods in contract["paths"].items() for method in methods
    ]
    requests = _collection_requests(collection["item"])
    assert len(requests) >= 20
    for method, path in requests:
        assert any(m == method and _matches(p, path) for m, p in operations), (method, path)
