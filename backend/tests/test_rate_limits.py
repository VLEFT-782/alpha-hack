"""Ограничение частоты запросов везде (docs/features/rate-limits/spec.md, REQ-QLT-014, 015)."""

from datetime import timedelta
from uuid import uuid4

import pytest
from browser import Browser
from fastapi.testclient import TestClient
from world import World

from app.domain.base import InvariantError
from app.domain.system import OpsConfig
from app.settings import load_ops_config
from app.web.limits import LIMIT_TEXT, Rule, rule_for

TIGHT = OpsConfig(
    demo_tools=True,
    requests_per_minute=50,
    login_per_minute=3,
    register_per_minute=2,
    lookup_per_minute=2,
)


def browser(ops: OpsConfig = TIGHT) -> Browser:
    return Browser(World(ops=ops))


def burst(  # noqa: PLR0913 — параметры запроса перечислены явно
    client: TestClient,
    method: str,
    path: str,
    count: int,
    *,
    data: dict[str, str] | None = None,
    json: dict[str, str] | None = None,
) -> list[int]:
    return [client.request(method, path, data=data, json=json).status_code for _ in range(count)]


def test_register_page_is_limited_per_address() -> None:
    codes = burst(browser().client, "POST", "/register", 4, data={})
    assert 429 not in codes[:2]
    assert codes[2:] == [429, 429]


def test_register_api_is_limited_and_answers_json() -> None:
    client = browser().client
    codes = burst(client, "POST", "/api/v1/auth/register", 2, json={})
    assert 429 not in codes
    response = client.post("/api/v1/auth/register", json={})
    assert response.status_code == 429
    assert response.json() == {"detail": LIMIT_TEXT}
    assert int(response.headers["Retry-After"]) >= 1


def test_login_page_and_api_share_one_limit() -> None:
    client = browser().client
    burst(client, "POST", "/login", 2, data={})
    api = client.post("/api/v1/auth/login", json={"email": "a@b.ru", "password": "x"})
    assert api.status_code != 429
    assert client.post("/login", data={}).status_code == 429


def test_inn_lookup_statement_upload_and_sample_are_limited() -> None:
    client = browser().client
    company = uuid4()
    assert 429 not in burst(client, "POST", "/companies/new", 2, data={})
    assert client.post("/companies/new", data={}).status_code == 429
    assert 429 not in burst(client, "POST", f"/companies/{company}/statement", 2, data={})
    assert client.post(f"/companies/{company}/statement", data={}).status_code == 429
    assert client.get(f"/companies/{company}/statement/sample").status_code == 429


def test_general_ceiling_applies_to_any_path() -> None:
    client = browser(OpsConfig(demo_tools=True, requests_per_minute=5)).client
    codes = burst(client, "GET", "/login", 7)
    assert codes[:5] == [200] * 5
    assert codes[5:] == [429, 429]


def test_static_and_probes_are_never_limited() -> None:
    client = browser(OpsConfig(demo_tools=True, requests_per_minute=2)).client
    burst(client, "GET", "/login", 5)
    assert client.get("/static/app.css").status_code == 200
    assert client.get("/health").status_code == 200


def test_limit_is_released_after_a_minute() -> None:
    web = browser()
    assert burst(web.client, "POST", "/register", 3, data={})[-1] == 429
    web.world.clock.advance(timedelta(seconds=61))
    assert web.client.post("/register", data={}).status_code != 429


def test_page_refusal_is_html_with_retry_after() -> None:
    client = browser().client
    burst(client, "POST", "/register", 2, data={})
    response = client.post("/register", data={})
    assert response.status_code == 429
    assert "text/html" in response.headers["content-type"]
    assert LIMIT_TEXT in response.text
    assert "Retry-After" in response.headers


def test_rules_pick_the_strictest_matching_bucket() -> None:
    ops = TIGHT
    assert rule_for("POST", "/register", ops) == Rule(key="register", limit=2)
    assert rule_for("POST", "/api/v1/auth/login", ops) == Rule(key="login", limit=3)
    assert rule_for("POST", "/companies/new", ops) == Rule(key="lookup", limit=2)
    assert rule_for("POST", "/api/v1/companies", ops) == Rule(key="lookup", limit=2)
    assert rule_for("GET", "/register", ops) is None
    assert rule_for("GET", "/cabinet", ops) is None


@pytest.mark.parametrize("name", ["RATE_REQUESTS_PER_MINUTE", "RATE_LOGIN_PER_MINUTE"])
def test_settings_read_limits_from_environment(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(name, "7")
    ops = load_ops_config()
    assert 7 in (ops.requests_per_minute, ops.login_per_minute)


def test_non_positive_limit_is_rejected() -> None:
    for field in (
        "requests_per_minute",
        "login_per_minute",
        "register_per_minute",
        "lookup_per_minute",
    ):
        with pytest.raises(InvariantError):
            OpsConfig(**{field: 0})  # type: ignore[arg-type]
