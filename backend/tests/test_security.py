"""Проверки безопасности всего приложения: доступ, CSRF, сессии, заголовки, XSS, загрузки, инъекции.

Тесты ходят в приложение как нападающий: без входа, под чужой учётной записью, с подделанными
формами и вредоносным вводом. Падение теста означает дыру.
"""

import re
import uuid
from collections.abc import Iterator, Sequence

import httpx
from browser import Browser, make_client
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount, Route
from test_bank_web import OFFICER, staff_browser, submit
from test_web import finished_path, signed_in
from world import PASSWORD, World

from app.domain.dossier import UserRole
from app.domain.system import OpsConfig
from app.web.deps import COOKIE_NAME

PUBLIC_PATHS = {
    "/",
    "/login",
    "/register",
    "/legal",
    "/health",
    "/ready",
    "/metrics",
    "/status",
    "/openapi.json",
    "/docs",  # REQ-DOC-003: интерактивная документация открыта без входа (ADR-0030)
    "/api/v1/auth/login",
    "/api/v1/auth/register",
    "/api/v1/auth/logout",
}
STATIC_PREFIX = "/static"
SAFE_STATUSES = {301, 302, 303, 307, 308, 400, 401, 403, 404, 405, 409, 413, 415, 422, 429}
SESSION_COOKIE = COOKIE_NAME


def walk(items: Sequence[object], prefix: str = "") -> Iterator[tuple[str, set[str]]]:
    """Маршруты приложения вместе с вложенными роутерами: путь и методы."""
    for route in items:
        if hasattr(route, "original_router"):
            inner = getattr(route, "original_router")  # noqa: B009 — внутренний тип FastAPI
            context = getattr(route, "include_context")  # noqa: B009
            yield from walk(inner.routes, prefix + context.prefix)
        elif not isinstance(route, Mount) and isinstance(route, APIRoute | Route):
            yield prefix + route.path, set(route.methods or ())


def routes(client: TestClient) -> Iterator[tuple[str, str]]:
    """Все пары (метод, путь) приложения, пути с параметрами заполнены случайными значениями."""
    for template, methods in walk(client.app.routes):  # type: ignore[attr-defined]
        path = re.sub(r"\{[^}]+\}", lambda _: str(uuid.uuid4()), template)
        for method in sorted(methods - {"HEAD", "OPTIONS"}):
            yield method, path


def test_no_route_returns_data_or_crashes_without_a_login() -> None:
    client = make_client(World(), raise_server_exceptions=False)
    seen = 0
    for method, path in routes(client):
        if path in PUBLIC_PATHS or path.startswith(STATIC_PREFIX):
            continue
        seen += 1
        response = client.request(method, path, follow_redirects=False)
        assert response.status_code in SAFE_STATUSES, (method, path, response.status_code)
    assert seen > 40


def test_public_pages_do_not_crash_on_any_method() -> None:
    client = make_client(World(), raise_server_exceptions=False)
    for path in PUBLIC_PATHS:
        for method in ("GET", "POST", "PUT", "DELETE", "PATCH"):
            assert client.request(method, path).status_code < 500, (method, path)


def two_users() -> tuple[World, Browser, str, Browser]:
    world = World()
    owner, company = finished_path(world)
    application = submit(world, owner, company)
    intruder = Browser(world)
    assert intruder.register("mallory@example.ru").status_code == 303
    return world, owner, f"{company}|{application}", intruder


def test_another_client_cannot_read_or_change_someone_elses_company_or_application() -> None:
    _, _, ids, intruder = two_users()
    company, application = ids.split("|")
    page = "/cabinet"
    readable = [
        f"/companies/{company}",
        f"/companies/{company}/offers",
        f"/companies/{company}/offers/list",
        f"/companies/{company}/statement/sample",
        f"/applications/{application}",
        f"/applications/{application}/contract",
        f"/applications/{application}/status",
    ]
    for path in readable:
        response = intruder.client.get(path)
        assert response.status_code in {403, 404}, (path, response.status_code)
        assert "Ромашка" not in response.text, path
    writable = [
        (f"/companies/{company}/finance", {"revenue_12m": "1"}),
        (f"/companies/{company}/confirm", {}),
        (f"/companies/{company}/consent", {"decision": "revoke"}),
        (f"/applications/{application}/withdraw", {}),
        (f"/applications/{application}/sign", {"agree": "on"}),
    ]
    for path, data in writable:
        response = intruder.post(path, page, **data)
        assert response.status_code in {303, 400, 403, 404, 409}, (path, response.status_code)
    assert "Ромашка" not in intruder.client.get("/applications").text


def test_another_client_cannot_use_the_api_on_someone_elses_data() -> None:
    world, _, ids, _ = two_users()
    company, application = ids.split("|")
    client = make_client(world)
    body = {
        "email": "eve@example.ru",
        "password": PASSWORD,
        "last_name": "Петрова",
        "first_name": "Ева",
        "phone": "+7 900 000-00-00",
        "personal_data_consent": True,
    }
    token = client.post("/api/v1/auth/register", json=body).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    for path in (
        f"/api/v1/companies/{company}",
        f"/api/v1/applications/{application}",
        f"/api/v1/companies/{company}/offers",
    ):
        assert client.get(path, headers=headers).status_code in {403, 404}, path
    assert client.put(
        f"/api/v1/companies/{company}/finance", json={"revenue_12m": "1"}, headers=headers
    ).status_code in {403, 404}


def test_a_client_cannot_open_staff_pages_or_staff_api() -> None:
    world, owner, ids, _ = two_users()
    application = ids.split("|")[1]
    for path in (
        "/bank/applications",
        f"/bank/applications/{application}",
        "/bank/audit",
        "/bank/system",
        "/bank/support",
    ):
        assert owner.client.get(path).status_code == 403, path
    assert owner.client.post(f"/bank/applications/{application}/take").status_code in {403, 404}
    client = make_client(world)
    login = client.post(
        "/api/v1/auth/login", json={"email": "anna@example.ru", "password": PASSWORD}
    )
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    assert client.get("/api/v1/bank/applications", headers=headers).status_code == 403


def test_registration_cannot_grant_a_staff_role() -> None:
    world = World()
    browser = Browser(world)
    token = browser.client.get("/register").text
    form = re.search(r'name="form_token" value="([^"]+)"', token)
    assert form
    response = browser.client.post(
        "/register",
        data={
            "form_token": form.group(1),
            "email": "boss@example.ru",
            "password": PASSWORD,
            "last_name": "Хакер",
            "first_name": "Иван",
            "phone": "+7 900 000-00-00",
            "consent": "on",
            "role": "credit_officer",
            "is_staff": "true",
        },
    )
    assert response.status_code == 303
    assert browser.client.get("/bank/applications").status_code == 403
    assert browser.client.get("/bank/system").status_code == 403


def test_state_changing_forms_need_the_csrf_token() -> None:
    _world, owner, ids, _ = two_users()
    company, application = ids.split("|")
    forms = [
        (f"/companies/{company}/finance", {"revenue_12m": "1", "has_tax_debt": "no"}),
        (f"/companies/{company}/confirm", {}),
        (f"/companies/{company}/consent", {"decision": "revoke"}),
        (f"/applications/{application}/withdraw", {}),
        ("/companies/new", {"inn": "7707083893"}),
        ("/support", {"subject": "x", "text": "y"}),
    ]
    for path, data in forms:
        assert owner.client.post(path, data=data).status_code == 403, ("без токена", path)
        wrong = owner.client.post(path, data={**data, "csrf": "подделка"})
        assert wrong.status_code == 403, ("чужой токен", path)


def test_logout_ends_the_session_and_the_old_cookie_is_useless() -> None:
    world = World()
    browser = signed_in(world)
    cookie = browser.client.cookies.get(SESSION_COOKIE)
    assert cookie
    assert browser.client.get("/cabinet").status_code == 200
    browser.post("/logout", "/cabinet")
    browser.client.cookies.clear()
    browser.client.cookies.set(SESSION_COOKIE, cookie)
    after = browser.client.get("/cabinet", follow_redirects=False)
    assert after.status_code in {303, 401}


def test_forged_and_malformed_session_cookies_are_rejected() -> None:
    client = make_client(World(), raise_server_exceptions=False)
    for value in (
        "",
        "x" * 5000,
        "../../etc/passwd",
        "' OR '1'='1",
        "00000000-0000-0000-0000-0000",
    ):
        client.cookies.set(SESSION_COOKIE, value)
        response = client.get("/cabinet", follow_redirects=False)
        assert response.status_code in {303, 401}, value


def test_session_cookie_is_http_only_same_site_and_secure_when_configured() -> None:
    for secure in (False, True):
        browser = Browser(World(), cookie_secure=secure)
        if secure:
            browser.client.base_url = httpx.URL("https://testserver")
        response = browser.register("sec@example.ru")
        assert response.status_code == 303
        header = next(
            value
            for key, value in response.headers.multi_items()
            if key == "set-cookie" and value.startswith(f"{SESSION_COOKIE}=")
        ).lower()
        assert "httponly" in header
        assert "samesite=lax" in header
        assert ("secure" in header) is secure
        hsts = browser.client.get("/login").headers.get("strict-transport-security", "")
        assert ("max-age=" in hsts) is secure


def test_login_does_not_reveal_whether_an_account_exists() -> None:
    world = World()
    signed_in(world)
    browser = Browser(world)
    unknown = browser.login("nobody@example.ru", "Неверный-пароль-1")
    wrong = browser.login("anna@example.ru", "Неверный-пароль-1")
    assert unknown.status_code == wrong.status_code

    def strip(html: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r'value="[^"]*"', "", html))

    assert strip(unknown.text) == strip(wrong.text)


def test_security_headers_are_on_every_kind_of_response() -> None:
    world = World()
    browser = signed_in(world)
    pages = [
        "/login",
        "/cabinet",
        "/nonexistent",
        "/static/app.css",
        "/api/v1/auth/login",
        "/docs",
        "/static/docs-init.js",
        "/static/vendor/swagger-ui/swagger-ui-bundle.js",
    ]
    for path in pages:
        headers = browser.client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff", path
        assert headers["x-frame-options"] == "DENY", path
        assert "referrer-policy" in headers, path
        csp = headers["content-security-policy"]
        for directive in (
            "default-src 'self'",
            "script-src 'self'",
            "object-src 'none'",
            "connect-src 'self' blob:",
        ):
            assert directive in csp, (path, directive)
        assert "frame-ancestors 'none'" in csp
        assert "'unsafe-eval'" not in csp
        assert "script-src 'self' 'unsafe-inline'" not in csp
        assert "permissions-policy" in headers, path


def test_pages_with_personal_data_are_not_cached() -> None:
    browser, company = finished_path(World())
    for path in ("/cabinet", f"/companies/{company}", "/applications", "/login"):
        cache = browser.client.get(path).headers.get("cache-control", "")
        assert "no-store" in cache, path
    assert "no-store" not in browser.client.get("/static/app.css").headers["cache-control"]


def test_pages_do_not_load_scripts_or_styles_from_other_hosts() -> None:
    browser, company = finished_path(World())
    for path in ("/login", "/cabinet", f"/companies/{company}", f"/companies/{company}/offers"):
        html = browser.client.get(path).text
        assert not re.search(r'<script[^>]+src="https?://', html), path
        assert not re.search(r'<link[^>]+href="https?://', html), path
        assert not re.search(r"<script>[^<]", html), (path, "встроенный скрипт")
        assert not re.search(r"\son(click|input|change|submit|load|error)=", html), path


def test_user_text_is_escaped_on_every_page_where_it_is_shown() -> None:
    world = World()
    browser, _ = finished_path(world)
    payload = "<img src=x onerror=alert(1)><script>alert(2)</script>"
    response = browser.client.post(
        "/support",
        data={"csrf": browser.csrf("/support"), "subject": payload, "text": payload},
    )
    assert response.status_code == 303
    thread = browser.client.get(browser.location(response))
    assert "<script>alert(2)" not in thread.text
    assert "<img src=x" not in thread.text
    assert "&lt;script&gt;" in thread.text
    staff = staff_browser(world, UserRole.SUPPORT, "agent@example.ru")
    queue = staff.client.get("/bank/support")
    assert "<script>alert(2)" not in queue.text
    assert "<img src=x" not in queue.text


def test_hostile_inputs_never_cause_a_server_error() -> None:
    world = World()
    client_browser, company = finished_path(world)
    client_browser.client.raise_server_exceptions = False
    evil = [
        "' OR 1=1 --",
        "'; DROP TABLE users; --",
        "\x00",
        "%00",
        "a" * 20000,
        "<script>",
        "../../x",
    ]
    for value in evil:
        for response in (
            client_browser.client.post(
                "/companies/new", data={"csrf": client_browser.csrf("/companies/new"), "inn": value}
            ),
            client_browser.client.get(f"/companies/{company}/offers", params={"amount": value}),
            client_browser.client.get(
                f"/companies/{company}/offers/list", params={"bank": value, "sort": value}
            ),
            client_browser.client.get("/bank/support/lookup", params={"q": value}),
        ):
            assert response.status_code < 500, (value[:20], response.status_code)


def test_invalid_identifiers_in_paths_are_not_found_not_errors() -> None:
    browser, _ = finished_path(World())
    browser.client.raise_server_exceptions = False
    for path in ("/companies/not-a-uuid", "/applications/123", "/companies/../etc", "/support/xyz"):
        assert browser.client.get(path).status_code in {404, 422}, path


def test_static_files_do_not_allow_path_traversal() -> None:
    client = make_client(World(), raise_server_exceptions=False)
    for path in (
        "/static/../app.py",
        "/static/..%2f..%2fsettings.py",
        "/static/%2e%2e/%2e%2e/etc/passwd",
        "/static/....//....//etc/passwd",
    ):
        response = client.get(path)
        assert response.status_code in {400, 404}, path
        assert "root:" not in response.text


def test_oversized_and_garbage_uploads_are_refused_politely() -> None:
    world = World()
    browser, company = finished_path(world)
    browser.client.raise_server_exceptions = False
    url = f"/companies/{company}/statement"
    token = browser.csrf(f"/companies/{company}")
    big = browser.client.post(
        url, data={"csrf": token}, files={"file": ("a.txt", b"x" * (3 * 1024 * 1024))}
    )
    assert big.status_code in {400, 413}
    junk = browser.client.post(
        url, data={"csrf": token}, files={"file": ("a.txt", bytes(range(256)) * 50)}
    )
    assert junk.status_code in {303, 400, 422}
    huge_body = browser.client.post(
        url, data={"csrf": token}, files={"file": ("a.txt", b"x" * (12 * 1024 * 1024))}
    )
    assert huge_body.status_code in {400, 413}


def test_error_pages_do_not_leak_internals() -> None:
    world = World()
    client = make_client(world, raise_server_exceptions=False)
    bodies = [
        client.get("/nonexistent").text,
        client.post("/login", data={"form_token": "x"}).text,
        client.get("/api/v1/companies/not-a-uuid", headers={"Authorization": "Bearer x"}).text,
    ]
    for body in bodies:
        assert "Traceback" not in body
        assert "site-packages" not in body
        assert "sqlalchemy" not in body.lower()
        assert "postgresql" not in body.lower()


def test_api_user_output_has_no_password_hash_or_token_hash() -> None:
    world = World()
    client = make_client(world)
    body = {
        "email": "leak@example.ru",
        "password": PASSWORD,
        "last_name": "Иванова",
        "first_name": "Анна",
        "phone": "+7 900 000-00-00",
        "personal_data_consent": True,
    }
    text = client.post("/api/v1/auth/register", json=body).text.lower()
    for forbidden in ("password_hash", "hash", "scrypt", PASSWORD.lower()):
        assert forbidden not in text, forbidden


def test_repeated_wrong_passwords_lock_the_account_for_a_while() -> None:
    world = World()
    signed_in(world)
    attacker = Browser(world)
    for _ in range(5):
        attacker.login("anna@example.ru", "Неверный-пароль-1")
    locked = attacker.login("anna@example.ru", PASSWORD)
    assert locked.status_code != 303


def test_staff_demo_tools_are_closed_when_demo_mode_is_off() -> None:
    world = World(ops=OpsConfig(demo_tools=False))
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    token = officer.csrf("/bank/system")
    for path in ("/bank/system/reset", "/bank/system/faults"):
        response = officer.client.post(path, data={"csrf": token})
        assert response.status_code == 404, path
