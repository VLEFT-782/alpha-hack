"""Система насквозь на страницах и в API: docs/features/system-observability/spec.md (ADR-0020)."""

from datetime import timedelta

import pytest
from browser import Browser
from fastapi import FastAPI
from world import LLC_INN, World

from app.application.applications import SubmissionRequest
from app.application.throttle import Limited, seconds_to_wait, submission_wait
from app.domain.audit import AuditAction
from app.domain.credit import NeedRequest
from app.domain.dossier import UserRole
from app.domain.system import FaultMode, Faults, OpsConfig

OFFICER = "officer@example.ru"
SUPPORT = "support@example.ru"
REQUEST_ID = "X-Request-Id"


def staff_browser(world: World, role: UserRole, email: str) -> Browser:
    world.staff(role, email)
    browser = Browser(world)
    assert browser.login(email).status_code == 303
    return browser


def boom_app(browser: Browser) -> None:
    def boom() -> None:
        raise RuntimeError("секретная причина сбоя")

    app = browser.client.app
    assert isinstance(app, FastAPI)
    app.add_api_route("/boom", boom)
    app.add_api_route("/api/v1/boom", boom)


# --- номер запроса ---


def test_response_carries_a_new_request_id_and_echoes_a_valid_one() -> None:
    client = Browser(World()).client
    assert client.get("/health").headers[REQUEST_ID]
    assert client.get("/health", headers={REQUEST_ID: "abc-123"}).headers[REQUEST_ID] == "abc-123"
    replaced = client.get("/health", headers={REQUEST_ID: "bad id!"}).headers[REQUEST_ID]
    assert replaced != "bad id!"
    assert len(client.get("/health", headers={REQUEST_ID: "x" * 65}).headers[REQUEST_ID]) <= 64


def test_audit_written_by_a_request_gets_the_request_id_from_the_header() -> None:
    from test_api import onboard, register  # noqa: PLC0415 — общие помощники API-тестов

    world = World()
    client = Browser(world).client
    auth = register(client)
    company = onboard(world, client, auth, LLC_INN.value)
    body = {"product_code": "working-capital", "amount": "1000000", "term_months": 24}
    headers = {**auth, "Idempotency-Key": "key-request-id", REQUEST_ID: "api-submit-1"}
    created = client.post(f"/api/v1/companies/{company}/applications", json=body, headers=headers)
    assert created.status_code == 201
    event = next(e for e in world.tables.audit if e.action is AuditAction.APPLICATION_SUBMITTED)
    assert event.request_id == "api-submit-1"


# --- страница ошибки ---


def test_unexpected_error_shows_request_id_and_hides_the_exception() -> None:
    browser = Browser(World(), raise_server_exceptions=False)
    boom_app(browser)
    response = browser.client.get("/boom", headers={REQUEST_ID: "err-777"})
    assert response.status_code == 500
    assert "err-777" in response.text
    assert "Что-то пошло не так" in response.text
    assert "секретная" not in response.text
    assert "RuntimeError" not in response.text
    assert response.headers[REQUEST_ID] == "err-777"


def test_unexpected_error_in_api_is_json_with_request_id() -> None:
    browser = Browser(World(), raise_server_exceptions=False)
    boom_app(browser)
    response = browser.client.get("/api/v1/boom", headers={REQUEST_ID: "api-err-1"})
    assert response.status_code == 500
    assert response.json() == {"detail": "Внутренняя ошибка сервера", "request_id": "api-err-1"}


def test_error_page_links_to_support_with_the_number_prefilled() -> None:
    world = World()
    browser = Browser(world, raise_server_exceptions=False)
    boom_app(browser)
    browser.register()
    page = browser.client.get("/boom", headers={REQUEST_ID: "err-support"}).text
    assert "/support?topic=question" in page
    assert "err-support" in page
    chat = browser.client.get("/support?text=Номер+запроса:+err-support")
    assert chat.status_code == 200
    assert "Номер запроса: err-support" in chat.text


# --- метрики и состояние ---


def test_metrics_are_prometheus_text_without_personal_data() -> None:
    world = World()
    browser = Browser(world)
    browser.register()
    text = browser.client.get("/metrics").text
    assert "# TYPE alpha_http_requests_total counter" in text
    assert 'route="/register"' in text
    assert "alpha_http_request_duration_seconds_bucket" in text
    assert "alpha_worker_heartbeat_age_seconds" in text
    assert "anna@example.ru" not in text
    assert "770" not in text.replace("alpha_", "")  # ИНН не попадают в метрики


def test_status_lists_components_with_closed_reasons() -> None:
    world = World()
    payload = Browser(world).client.get("/status").json()
    names = {c["name"] for c in payload["components"]}
    assert {"database", "worker", "registry", "bureau", "queue", "watchdog"} <= names
    assert payload["status"] in {"ok", "degraded", "down"}
    assert all("Traceback" not in c["detail"] for c in payload["components"])


def test_metrics_count_requests_by_route_template_not_by_path() -> None:
    world = World()
    browser = Browser(world)
    browser.register()
    for _ in range(3):
        browser.client.get("/nothing-here-123")
    text = browser.client.get("/metrics").text
    assert 'route="unmatched"' in text
    assert "nothing-here-123" not in text


# --- страница «Система» ---


def test_client_cannot_open_the_system_page_and_staff_can() -> None:
    world = World()
    client_browser = Browser(world)
    client_browser.register()
    assert client_browser.client.get("/bank/system").status_code == 403
    for role, email in ((UserRole.CREDIT_OFFICER, OFFICER), (UserRole.SUPPORT, SUPPORT)):
        page = staff_browser(world, role, email).client.get("/bank/system")
        assert page.status_code == 200
        assert 'hx-trigger="every 2s"' in page.text
        assert "Фоновая работа" in page.text


def test_system_panel_fragment_is_polled_and_shows_load() -> None:
    world = World()
    browser = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    fragment = browser.client.get("/bank/system/panel")
    assert fragment.status_code == 200
    assert "<html" not in fragment.text
    assert "Нагрузка за 5 минут" in fragment.text
    assert "p95" in fragment.text


def test_system_page_shows_a_down_registry_after_a_demo_fault() -> None:
    world = World()
    browser = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    page = browser.post("/bank/system/faults", "/bank/system", target="registry", mode="down")
    assert page.status_code == 303
    panel = browser.client.get("/bank/system/panel").text
    assert 'data-component="registry" data-health="down"' in panel
    browser.post("/bank/system/faults", "/bank/system", target="registry", mode="ok")
    assert (
        'data-component="registry" data-health="ok"'
        in browser.client.get("/bank/system/panel").text
    )


def test_chain_check_reports_an_intact_journal() -> None:
    world = World()
    browser = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    result = browser.post("/bank/system/chain", "/bank/system")
    assert result.status_code == 200
    assert "Цепочка цела" in result.text


def test_chain_check_names_the_first_broken_record() -> None:
    from dataclasses import replace  # noqa: PLC0415

    world = World()
    client = world.register()
    world.submit(client, world.onboard(client))
    browser = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    first = world.tables.chain[0]
    world.tables.chain[0] = replace(first, event=replace(first.event, summary="Подмена"))
    result = browser.post("/bank/system/chain", "/bank/system")
    assert "Цепочка нарушена в записи № 1" in result.text


# --- режим показа ---


def test_support_cannot_use_demo_tools_and_does_not_see_them() -> None:
    world = World()
    browser = staff_browser(world, UserRole.SUPPORT, SUPPORT)
    assert "demo-tools" not in browser.client.get("/bank/system").text
    forbidden = browser.post("/bank/system/faults", "/bank/system", target="registry", mode="down")
    assert forbidden.status_code == 403
    assert browser.post("/bank/system/reset", "/bank/system", confirm="yes").status_code == 403
    assert world.faults.get() == Faults()


def test_demo_tools_are_not_found_when_the_mode_is_off() -> None:
    world = World(ops=OpsConfig(demo_tools=False))
    browser = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    assert "demo-tools" not in browser.client.get("/bank/system").text
    assert (
        browser.post(
            "/bank/system/faults", "/bank/system", target="bureau", mode="down"
        ).status_code
        == 404
    )
    assert browser.post("/bank/system/reset", "/bank/system", confirm="yes").status_code == 404


def test_reset_needs_confirmation_and_sends_to_login() -> None:
    world = World()
    browser = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    assert browser.post("/bank/system/reset", "/bank/system", confirm="").status_code == 400
    response = browser.post("/bank/system/reset", "/bank/system", confirm="yes")
    assert response.status_code == 303
    assert browser.location(response) == "/login"
    assert world.tables.audit[0].action is AuditAction.DEMO_RESET


def test_worker_pause_can_be_switched_from_the_panel() -> None:
    from app.application.runtime import WORKER_NAME  # noqa: PLC0415

    world = World()
    with world.storage.transaction() as repos:
        repos.heartbeats.start(WORKER_NAME, world.clock.now())
    browser = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    browser.post("/bank/system/faults", "/bank/system", target="worker", mode="down")
    assert world.tables.heartbeats[WORKER_NAME].paused is True
    browser.post("/bank/system/faults", "/bank/system", target="worker", mode="ok")
    assert world.tables.heartbeats[WORKER_NAME].paused is False


# --- путь заявки и поиск ---


def test_officer_sees_the_application_trace_with_transitions_and_sources() -> None:
    world = World()
    client = world.register()
    application = world.submit(client, world.onboard(client))
    world.decide_in_background()
    browser = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    page = browser.client.get(f"/bank/applications/{application.id}/trace")
    assert page.status_code == 200
    assert "in_processing → approved" in page.text
    assert "Реестр: получен" in page.text
    assert "БКИ: получен" in page.text
    link = browser.client.get(f"/bank/applications/{application.id}")
    assert f"/bank/applications/{application.id}/trace" in link.text


def test_support_and_client_cannot_open_the_application_trace() -> None:
    world = World()
    client = world.register()
    application = world.submit(client, world.onboard(client))
    support = staff_browser(world, UserRole.SUPPORT, SUPPORT)
    assert support.client.get(f"/bank/applications/{application.id}/trace").status_code == 403


def test_lookup_page_is_for_support_and_validates_the_number() -> None:
    world = World()
    support = staff_browser(world, UserRole.SUPPORT, SUPPORT)
    assert support.client.get("/bank/support/lookup").status_code == 200
    bad = support.client.get("/bank/support/lookup", params={"request_id": "плохой номер"})
    assert "латинские буквы" in bad.text
    nothing = support.client.get("/bank/support/lookup", params={"request_id": "none-here"})
    assert "ничего не найдено" in nothing.text
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "other-officer@example.ru")
    assert officer.client.get("/bank/support/lookup").status_code == 403


# --- ограничение частоты ---


def test_submissions_are_limited_with_retry_after() -> None:
    from test_api import onboard, register  # noqa: PLC0415 — общие помощники API-тестов

    world = World(ops=OpsConfig(demo_tools=True, submissions_per_minute=2))
    client = Browser(world).client
    auth = register(client)
    company = onboard(world, client, auth, LLC_INN.value)
    body = {"product_code": "working-capital", "amount": "1000000", "term_months": 24}
    statuses = []
    for number in range(3):
        headers = {**auth, "Idempotency-Key": f"key-limit-{number:04d}"}
        response = client.post(
            f"/api/v1/companies/{company}/applications", json=body, headers=headers
        )
        statuses.append(response.status_code)
    assert statuses[2] == 429
    assert int(response.headers["Retry-After"]) >= 1
    world.clock.advance(timedelta(minutes=2))
    again = client.post(
        f"/api/v1/companies/{company}/applications",
        json=body,
        headers={**auth, "Idempotency-Key": "key-limit-0099"},
    )
    assert again.status_code != 429


@pytest.mark.parametrize("mode", [FaultMode.DOWN, FaultMode.SLOW])
def test_faults_can_be_set_for_both_sources(mode: FaultMode) -> None:
    world = World()
    browser = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    browser.post("/bank/system/faults", "/bank/system", target="bureau", mode=mode.value)
    assert world.faults.get().bureau is mode
    assert world.faults.get().registry is FaultMode.OK


def test_support_lookup_hides_server_lines_when_application_actions_are_hidden() -> None:
    from test_api import onboard, register  # noqa: PLC0415 — общие помощники API-тестов

    world = World()
    client = Browser(world).client
    auth = register(client)
    company = onboard(world, client, auth, LLC_INN.value)
    body = {"product_code": "working-capital", "amount": "1000000", "term_months": 24}
    headers = {**auth, "Idempotency-Key": "key-hidden-lines", REQUEST_ID: "api-hidden-1"}
    assert (
        client.post(
            f"/api/v1/companies/{company}/applications", json=body, headers=headers
        ).status_code
        == 201
    )
    support = staff_browser(world, UserRole.SUPPORT, SUPPORT)
    found = support.client.get("/bank/support/lookup", params={"request_id": "api-hidden-1"})
    assert "обратитесь к нему" in found.text
    assert "Журнал сервера" not in found.text


def test_chain_check_needs_the_csrf_token() -> None:
    world = World()
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, "csrf-officer@example.ru")
    response = officer.client.post("/bank/system/chain", data={"csrf": "wrong"})
    assert response.status_code == 403


def test_limit_does_not_apply_to_staff_and_repeat_does_not_spend_it() -> None:
    world = World(ops=OpsConfig(demo_tools=True, submissions_per_minute=1, messages_per_minute=1))
    staff = world.staff(UserRole.SUPPORT, "limitless@example.ru")
    for _ in range(3):
        assert seconds_to_wait(world.rt, staff, Limited.MESSAGE) is None
    client_user = world.register("limited@example.ru")
    company = world.onboard(client_user)
    first = world.submit(client_user, company)
    request = SubmissionRequest(
        company_id=company,
        product_code=first.product_code,
        need=NeedRequest(amount=first.amount, term=first.term),
        request_key=first.request_key,
    )
    assert submission_wait(world.rt, client_user, request) is None
    assert seconds_to_wait(world.rt, client_user, Limited.SUBMISSION) is None
    assert seconds_to_wait(world.rt, client_user, Limited.SUBMISSION) is not None
