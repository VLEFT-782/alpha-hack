"""Случайные запросы с мусорными данными по всем маршрутам: сервер не должен отвечать ошибкой 500.

Данные детерминированы (seed), поэтому падение воспроизводится. Это не замена осмысленным тестам,
а сетка для багов, которые никто не придумал заранее.
"""

import random
import re
import uuid

from browser import make_client
from test_bank_web import OFFICER, staff_browser, submit
from test_security import walk
from test_web import finished_path
from world import PASSWORD, World

from app.domain.dossier import UserRole
from app.domain.system import OpsConfig

JUNK = [
    "",
    " ",
    "0",
    "-1",
    "1e999",
    "NaN",
    "9" * 40,
    "00000000-0000-0000-0000-000000000000",
    "' OR 1=1 --",
    "<script>alert(1)</script>",
    "{{7*7}}",
    "${jndi:ldap://x}",
    "../../etc/passwd",
    "\x00",
    "а" * 3000,
    "true",
    "null",
    "[]",
    "{}",
    "💥",
]
PATH_JUNK = [value for value in JUNK if value.isprintable()]
NO_LIMITS = OpsConfig(
    demo_tools=True,
    requests_per_minute=10**8,
    login_per_minute=10**8,
    register_per_minute=10**8,
    lookup_per_minute=10**8,
    submissions_per_minute=10**8,
    messages_per_minute=10**8,
)
SEEDS = (1, 2, 3)
REQUESTS_PER_SEED = 220
SKIP = ("/static", "/logout", "/openapi.json")


def fill(template: str, ids: dict[str, str], rng: random.Random) -> str:
    def pick(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in ids and rng.random() < 0.8:
            return ids[name]
        return (
            str(uuid.UUID(int=rng.getrandbits(128)))
            if rng.random() < 0.7
            else rng.choice(PATH_JUNK)
        )

    return re.sub(r"\{([^}:]+)(?::[^}]*)?\}", pick, template)


def junk_params(rng: random.Random) -> dict[str, str]:
    names = (
        "amount",
        "term",
        "amount_from",
        "term_from",
        "sort",
        "bank",
        "max_rate",
        "instant",
        "q",
        "fit",
        "offset",
    )
    return {name: rng.choice(JUNK) for name in rng.sample(names, rng.randint(0, 5))}


def junk_form(rng: random.Random, csrf: str) -> dict[str, str]:
    names = (
        "inn",
        "revenue_12m",
        "role",
        "city",
        "employees",
        "decision",
        "text",
        "subject",
        "note",
        "amount",
        "term",
        "agree",
        "email",
        "password",
    )
    data = {name: rng.choice(JUNK) for name in rng.sample(names, rng.randint(0, 6))}
    if rng.random() < 0.8:
        data["csrf"] = csrf
    return data


def test_random_garbage_never_causes_a_server_error_for_a_client() -> None:
    world = World(with_market=True, ops=NO_LIMITS)
    browser, company = finished_path(world)
    application = submit(world, browser, company)
    browser.client.raise_server_exceptions = False
    ids = {"company_id": str(company), "application_id": str(application), "id": str(company)}
    routes = [
        (path, methods)
        for path, methods in walk(browser.client.app.routes)  # type: ignore[attr-defined]
        if not path.startswith(SKIP) and not path.startswith("/api/")
    ]
    failures: list[str] = []
    for seed in SEEDS:
        rng = random.Random(seed)  # noqa: S311 — детерминированный генератор для воспроизводимости
        csrf = browser.csrf("/cabinet")
        for _ in range(REQUESTS_PER_SEED):
            path, methods = rng.choice(routes)
            method = rng.choice(sorted(methods - {"HEAD", "OPTIONS"}))
            url = fill(path, ids, rng)
            if method == "GET":
                response = browser.client.get(
                    url, params=junk_params(rng), headers={"HX-Request": rng.choice(["true", ""])}
                )
            else:
                response = browser.client.request(method, url, data=junk_form(rng, csrf))
            if response.status_code >= 500:
                failures.append(f"{method} {url[:80]} -> {response.status_code}")
    assert not failures, "\n".join(sorted(set(failures))[:15])


def test_random_garbage_never_causes_a_server_error_for_staff() -> None:
    world = World(with_market=True, ops=NO_LIMITS)
    client_browser, company = finished_path(world)
    application = submit(world, client_browser, company)
    world.decide_in_background()
    officer = staff_browser(world, UserRole.CREDIT_OFFICER, OFFICER)
    officer.client.raise_server_exceptions = False
    ids = {"application_id": str(application), "company_id": str(company), "id": str(application)}
    routes = [
        (path, methods)
        for path, methods in walk(officer.client.app.routes)  # type: ignore[attr-defined]
        if path.startswith("/bank") and not path.startswith(SKIP)
    ]
    failures: list[str] = []
    rng = random.Random(7)  # noqa: S311 — детерминированный генератор для воспроизводимости
    csrf = officer.csrf("/bank/applications")
    for _ in range(REQUESTS_PER_SEED * 2):
        path, methods = rng.choice(routes)
        method = rng.choice(sorted(methods - {"HEAD", "OPTIONS"}))
        url = fill(path, ids, rng)
        if method == "GET":
            response = officer.client.get(url, params=junk_params(rng))
        else:
            response = officer.client.request(method, url, data=junk_form(rng, csrf))
        if response.status_code >= 500:
            failures.append(f"{method} {url[:80]} -> {response.status_code}")
    assert not failures, "\n".join(sorted(set(failures))[:15])


def test_random_garbage_in_the_api_never_causes_a_server_error() -> None:
    world = World(with_market=True, ops=NO_LIMITS)
    client = make_client(world, raise_server_exceptions=False)
    body = {
        "email": "fuzz@example.ru",
        "password": PASSWORD,
        "last_name": "Фаззер",
        "first_name": "Иван",
        "phone": "+7 900 000-00-00",
        "personal_data_consent": True,
    }
    token = client.post("/api/v1/auth/register", json=body).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    routes = [
        (path, methods)
        for path, methods in walk(client.app.routes)  # type: ignore[attr-defined]
        if path.startswith("/api/") and "auth" not in path
    ]
    rng = random.Random(11)  # noqa: S311 — детерминированный генератор для воспроизводимости
    failures: list[str] = []
    for _ in range(REQUESTS_PER_SEED * 2):
        path, methods = rng.choice(routes)
        method = rng.choice(sorted(methods - {"HEAD", "OPTIONS"}))
        url = fill(path, {}, rng)
        payload = {
            name: rng.choice(JUNK)
            for name in rng.sample(
                ("inn", "revenue_12m", "amount", "term", "decision", "text", "role", "city"),
                rng.randint(0, 5),
            )
        }
        response = client.request(
            method,
            url,
            json=payload if method != "GET" else None,
            params=junk_params(rng) if method == "GET" else None,
            headers=headers,
        )
        if response.status_code >= 500:
            failures.append(f"{method} {url[:80]} -> {response.status_code}")
    assert not failures, "\n".join(sorted(set(failures))[:15])


def test_fuzz_helpers_are_deterministic() -> None:
    first = random.Random(1)  # noqa: S311 — детерминированный генератор для воспроизводимости
    second = random.Random(1)  # noqa: S311 — детерминированный генератор для воспроизводимости
    assert fill("/a/{x}", {}, first) == fill("/a/{x}", {}, second)
