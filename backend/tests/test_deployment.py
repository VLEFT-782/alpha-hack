"""Запуск на внешнем сервере (docs/features/deployment/spec.md, ADR-0029).

Настройки, лимиты за прокси, закрытая регистрация, конфигурация nginx и `compose.yaml` разбором
текста, разбор параметров скриптов `start.sh` и `deploy.sh` с заглушкой `docker` в PATH.
Docker по-настоящему не запускается; сеть не используется.

Что должно появиться в репозитории (контракт с исполнителем):
- `app.settings.parse_trusted_proxies`, `parse_registration_open`, поля
  `AppSettings.trusted_proxies` и `AppSettings.registration_open`, метод
  `TrustedProxies.is_trusted(address)`;
- поля `WebDeps.trusted_proxies` и `WebDeps.registration_open` (со значениями по умолчанию);
- `deploy/nginx/default.conf.template`, `deploy.sh`, профиль `edge` в `compose.yaml`.
"""

import os
import re
import shutil
import socket
import stat
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Protocol

import pytest
from browser import Browser, Edge, registration_form
from world import PASSWORD, WRONG_PASSWORD, World

from app.domain.base import InvariantError, value_object
from app.domain.system import OpsConfig
from app.settings import load_app_settings

ROOT = Path(__file__).resolve().parents[2]
NGINX_TEMPLATE = ROOT / "deploy" / "nginx" / "default.conf.template"
COMPOSE = ROOT / "compose.yaml"
NGINX_IMAGE = "nginxinc/nginx-unprivileged:1.28-alpine"
CLOSED_TEXT = "Регистрация закрыта."
DATABASE_URL = "postgresql+psycopg://alpha:example-pass@db:5432/alpha"


class Trusting(Protocol):
    def is_trusted(self, address: str) -> bool: ...


def parse_trusted_proxies(raw: str | None) -> Trusting:
    """Имя импортируется при вызове: пока его нет, падает только тест, а не сбор файла."""
    from app.settings import parse_trusted_proxies as parse  # noqa: PLC0415

    return parse(raw)


def parse_registration_open(raw: str | None) -> bool:
    from app.settings import parse_registration_open as parse  # noqa: PLC0415

    return parse(raw)


# ---------------------------------------------------------------------------
# Настройки: TRUSTED_PROXIES, REGISTRATION_OPEN, MARKET_SOURCE
# ---------------------------------------------------------------------------

PEER = "203.0.113.5"
OTHER_PEER = "203.0.113.6"
OUTSIDE = "198.51.100.7"


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_empty_trusted_proxies_trust_nobody(raw: str | None) -> None:
    # REQ-QLT-020: пусто по умолчанию, заголовку не верим.
    proxies = parse_trusted_proxies(raw)
    assert not proxies.is_trusted(PEER)
    assert not proxies.is_trusted("2001:db8::1")
    assert not proxies.is_trusted("testclient")


def test_trusted_proxies_accept_a_single_ipv4_address() -> None:
    # REQ-QLT-020
    proxies = parse_trusted_proxies(PEER)
    assert proxies.is_trusted(PEER)
    assert not proxies.is_trusted(OTHER_PEER)


def test_trusted_proxies_accept_a_single_ipv6_address() -> None:
    # REQ-QLT-020
    proxies = parse_trusted_proxies("2001:db8::1")
    assert proxies.is_trusted("2001:db8::1")
    assert not proxies.is_trusted("2001:db8::2")


def test_trusted_proxies_accept_ipv4_and_ipv6_networks() -> None:
    # REQ-QLT-020
    proxies = parse_trusted_proxies("203.0.113.0/24,2001:db8::/32")
    assert proxies.is_trusted(OTHER_PEER)
    assert proxies.is_trusted("2001:db8:1::5")
    assert not proxies.is_trusted(OUTSIDE)
    assert not proxies.is_trusted("2001:db9::1")


def test_trusted_proxies_accept_a_list_with_spaces() -> None:
    # REQ-QLT-020: список через запятую
    proxies = parse_trusted_proxies(" 192.0.2.1 , 203.0.113.0/24 ,2001:db8::1")
    assert proxies.is_trusted("192.0.2.1")
    assert proxies.is_trusted(PEER)
    assert proxies.is_trusted("2001:db8::1")
    assert not proxies.is_trusted(OUTSIDE)


@pytest.mark.parametrize("raw", ["*", " * "])
def test_trusted_proxies_star_trusts_every_connection(raw: str) -> None:
    # REQ-QLT-020
    proxies = parse_trusted_proxies(raw)
    assert proxies.is_trusted(PEER)
    assert proxies.is_trusted("2001:db8::1")
    assert proxies.is_trusted("172.18.0.5")


@pytest.mark.parametrize(
    "raw",
    [
        "not-an-address",
        "203.0.113.999",
        "203.0.113.0/33",
        "2001:db8::/129",
        "203.0.113.5,garbage",
        "garbage,203.0.113.5",
        "**",
        "*,203.0.113.5",
        "203.0.113.5,*",
        "*,*",
    ],
)
def test_invalid_trusted_proxies_are_rejected_with_a_clear_error(raw: str) -> None:
    # REQ-QLT-020: неверный элемент или «*» вместе с другими
    with pytest.raises(InvariantError, match="TRUSTED_PROXIES"):
        parse_trusted_proxies(raw)


def test_empty_trusted_proxies_are_equal_whatever_the_spelling() -> None:
    # REQ-QLT-020: объект значения, неизменяемый и сравнимый
    assert parse_trusted_proxies(None) == parse_trusted_proxies("")


@pytest.mark.parametrize("raw", ["1", "true", "yes", "on", "TRUE", "Yes", "ON"])
def test_registration_open_accepts_positive_values(raw: str) -> None:
    # REQ-CON-002: допустимые значения без учёта регистра
    assert parse_registration_open(raw) is True


@pytest.mark.parametrize("raw", ["0", "false", "no", "off", "FALSE", "No", "OFF"])
def test_registration_open_accepts_negative_values(raw: str) -> None:
    # REQ-CON-002
    assert parse_registration_open(raw) is False


def test_registration_is_open_by_default() -> None:
    # REQ-CON-002: поведение по умолчанию не меняется
    assert parse_registration_open(None) is True


@pytest.mark.parametrize("raw", ["maybe", "2", "y", "n", "enabled", "да", "-1"])
def test_garbage_registration_open_is_rejected(raw: str) -> None:
    # REQ-CON-002
    with pytest.raises(InvariantError, match="REGISTRATION_OPEN"):
        parse_registration_open(raw)


def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    for name in ("TRUSTED_PROXIES", "REGISTRATION_OPEN", "MARKET_SOURCE"):
        monkeypatch.delenv(name, raising=False)


def test_app_settings_defaults_match_the_ordinary_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    # REQ-CON-003, REQ-QLT-020, REQ-CON-002: умолчания обычного режима
    clean_environment(monkeypatch)
    settings = load_app_settings()
    assert settings.market_source == "snapshot"
    assert settings.registration_open is True
    assert not settings.trusted_proxies.is_trusted(PEER)


def test_app_settings_read_edge_values_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # REQ-QLT-020, REQ-CON-002, REQ-CON-003
    clean_environment(monkeypatch)
    monkeypatch.setenv("TRUSTED_PROXIES", "*")
    monkeypatch.setenv("REGISTRATION_OPEN", "0")
    monkeypatch.setenv("MARKET_SOURCE", "live")
    settings = load_app_settings()
    assert settings.trusted_proxies.is_trusted(PEER)
    assert settings.registration_open is False
    assert settings.market_source == "live"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TRUSTED_PROXIES", "garbage"),
        ("TRUSTED_PROXIES", "*,10.0.0.1"),
        ("REGISTRATION_OPEN", "maybe"),
        ("MARKET_SOURCE", "web"),
    ],
)
def test_app_settings_reject_bad_values(
    name: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # REQ-QLT-020, REQ-CON-002, REQ-CON-003: запуск завершается понятной ошибкой
    clean_environment(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(InvariantError, match=name):
        load_app_settings()


# ---------------------------------------------------------------------------
# Лимиты за прокси
# ---------------------------------------------------------------------------

TIGHT = OpsConfig(demo_tools=True, requests_per_minute=100, register_per_minute=2)
TOO_MANY = 429
REGISTER_API = "/api/v1/auth/register"


def hits(web: Browser, forwarded: Sequence[str | None]) -> list[int]:
    """Коды ответов на запросы регистрации API с заданными значениями `X-Forwarded-For`."""
    codes = []
    for value in forwarded:
        headers = {} if value is None else {"X-Forwarded-For": value}
        codes.append(web.client.post(REGISTER_API, json={}, headers=headers).status_code)
    return codes


def behind(trusted: str | None, peer: str) -> Browser:
    return Browser(World(ops=TIGHT), edge=Edge(trusted_proxies=trusted, peer=peer))


def test_header_is_ignored_when_trusted_proxies_are_not_set() -> None:
    # REQ-QLT-020: разные значения заголовка с одного адреса соединения делят один предел
    codes = hits(behind(None, PEER), ["1.1.1.1", "2.2.2.2", "3.3.3.3"])
    assert codes[2] == TOO_MANY
    assert TOO_MANY not in codes[:2]


def test_header_is_ignored_when_trusted_proxies_are_empty() -> None:
    # REQ-QLT-020
    codes = hits(behind("", PEER), ["1.1.1.1", "2.2.2.2", "3.3.3.3"])
    assert codes[2] == TOO_MANY


TRUSTED_CONNECTIONS = [
    pytest.param("*", "testclient", id="star-any-peer"),
    pytest.param("*", "2001:db8::1", id="star-ipv6-peer"),
    pytest.param(PEER, PEER, id="address"),
    pytest.param("203.0.113.0/24", PEER, id="network"),
    pytest.param("192.0.2.1, 203.0.113.0/24", PEER, id="list-with-network"),
    pytest.param("2001:db8::/32", "2001:db8::1", id="ipv6-network"),
    pytest.param("2001:db8::1", "2001:db8::1", id="ipv6-address"),
]


@pytest.mark.parametrize(("trusted", "peer"), TRUSTED_CONNECTIONS)
def test_trusted_connection_counts_by_forwarded_address(trusted: str, peer: str) -> None:
    # REQ-QLT-020: клиенты с разными A не делят предел
    codes = hits(behind(trusted, peer), ["198.51.100.1", "198.51.100.2", "198.51.100.3"])
    assert TOO_MANY not in codes


@pytest.mark.parametrize(("trusted", "peer"), TRUSTED_CONNECTIONS)
def test_trusted_connection_limits_one_forwarded_address(trusted: str, peer: str) -> None:
    # REQ-QLT-020: предел считается по A; другой A после исчерпания принимается
    web = behind(trusted, peer)
    codes = hits(web, ["198.51.100.1", "198.51.100.1", "198.51.100.1", "198.51.100.2"])
    assert codes[2] == TOO_MANY
    assert codes[3] != TOO_MANY


@pytest.mark.parametrize(
    ("trusted", "peer"),
    [
        pytest.param("203.0.113.0/24", OUTSIDE, id="network-other-peer"),
        pytest.param(PEER, OTHER_PEER, id="address-other-peer"),
        pytest.param("2001:db8::/32", "2001:db9::1", id="ipv6-network-other-peer"),
    ],
)
def test_untrusted_connection_ignores_the_header(trusted: str, peer: str) -> None:
    # REQ-QLT-020: недоверенное соединение, заголовок игнорируется
    codes = hits(behind(trusted, peer), ["198.51.100.1", "198.51.100.2", "198.51.100.3"])
    assert codes[2] == TOO_MANY


def assert_one_limit_then_another(shared: Sequence[str | None], other: str) -> None:
    """Все `shared` попадают в один предел (третий отказ), а `other` считается отдельно."""
    codes = hits(behind("*", PEER), [*shared, other])
    assert TOO_MANY not in codes[:2]
    assert codes[2] == TOO_MANY
    assert codes[3] != TOO_MANY


def test_rightmost_address_of_a_chain_is_the_key() -> None:
    # REQ-QLT-020: самый правый; левые элементы подделывает клиент
    chain = ["9.9.9.9, 198.51.100.1", "8.8.8.8, 198.51.100.1", "7.7.7.7,198.51.100.1"]
    assert_one_limit_then_another(chain, "9.9.9.9, 198.51.100.2")


def test_chains_with_different_rightmost_addresses_do_not_share_a_limit() -> None:
    # REQ-QLT-020
    chain = ["198.51.100.1, 9.9.9.1", "198.51.100.1, 9.9.9.2", "198.51.100.1, 9.9.9.3"]
    codes = hits(behind("*", PEER), chain)
    assert TOO_MANY not in codes


@pytest.mark.parametrize("junk", ["", "   ", "unknown", "not-an-ip", ",", "999.1.1.1"])
def test_empty_or_garbage_header_falls_back_to_the_connection_address(junk: str) -> None:
    # REQ-QLT-020: ключ это адрес соединения, значения мусора не получают своих пределов
    assert_one_limit_then_another([None, junk, "first-junk-" + junk + "x"], "198.51.100.9")


def test_garbage_on_the_right_does_not_fall_back_to_a_left_element() -> None:
    # REQ-QLT-020: берётся самый правый, и если он не разбирается, то адрес соединения
    chain = ["198.51.100.1, junk", "198.51.100.2, junk", "198.51.100.3, junk"]
    assert_one_limit_then_another(chain, "198.51.100.9")


def test_port_is_dropped_from_an_ipv4_address() -> None:
    # REQ-QLT-020
    ports = ["198.51.100.1:5000", "198.51.100.1:5001", "198.51.100.1:5002"]
    assert_one_limit_then_another(ports, "198.51.100.2:5000")


def test_ipv4_addresses_with_ports_are_still_told_apart() -> None:
    # REQ-QLT-020
    codes = hits(behind("*", PEER), ["198.51.100.1:5000", "198.51.100.2:5000", "198.51.100.3:5000"])
    assert TOO_MANY not in codes


def test_port_is_dropped_from_a_bracketed_ipv6_address() -> None:
    # REQ-QLT-020: IPv6 поддерживается
    chain = ["2001:db8::1", "[2001:db8::1]:5000", "[2001:db8::1]:6000"]
    assert_one_limit_then_another(chain, "[2001:db8::2]:5000")


def test_ipv6_addresses_are_told_apart() -> None:
    # REQ-QLT-020
    codes = hits(behind("*", PEER), ["2001:db8::1", "2001:db8::2", "2001:db8::3"])
    assert TOO_MANY not in codes


def test_forwarded_address_does_not_spend_the_connection_budget() -> None:
    # REQ-QLT-020: ключи раздельны, соединение без заголовка считается отдельно
    web = behind("*", PEER)
    assert hits(web, ["198.51.100.1", "198.51.100.1", "198.51.100.1"])[2] == TOO_MANY
    assert hits(web, [None])[0] != TOO_MANY


# ---------------------------------------------------------------------------
# Закрытая регистрация и предупреждение о данных
# ---------------------------------------------------------------------------

CLOSED = Edge(registration_open=False)
REGISTER_BODY = {
    "email": "closed@example.ru",
    "password": PASSWORD,
    "last_name": "Иванова",
    "first_name": "Анна",
    "patronymic": "Сергеевна",
    "phone": "+7 900 000-00-00",
    "personal_data_consent": True,
}


def closed_browser(world: World | None = None) -> Browser:
    return Browser(world or World(), edge=CLOSED)


def test_closed_registration_page_answers_403_with_a_way_to_log_in() -> None:
    # REQ-CON-002: GET /register при REGISTRATION_OPEN=0
    response = closed_browser().client.get("/register")
    assert response.status_code == 403
    assert "text/html" in response.headers["content-type"]
    assert "Регистрация закрыта" in response.text
    assert 'href="/login"' in response.text
    assert 'name="last_name"' not in response.text


def test_closed_registration_post_answers_403_and_creates_nobody() -> None:
    # REQ-CON-002: POST /register с настоящим токеном формы всё равно закрыт
    world = World()
    opened = Browser(world)
    token = opened.form_token("/register")
    closed = closed_browser(world)
    closed.client.cookies.update(opened.client.cookies)
    response = closed.client.post("/register", data=registration_form(token))
    assert response.status_code == 403
    assert "Регистрация закрыта" in response.text
    assert world.tables.users == []


def test_closed_registration_post_without_form_is_forbidden() -> None:
    # REQ-CON-002
    world = World()
    response = closed_browser(world).client.post("/register", data={})
    assert response.status_code == 403
    assert world.tables.users == []


def test_open_registration_still_creates_a_user_with_the_same_form() -> None:
    # REQ-CON-002: для сравнения, с умолчанием поведение прежнее
    world = World()
    response = Browser(world).register()
    assert response.status_code == 303
    assert len(world.tables.users) == 1


@pytest.mark.parametrize(
    "body",
    [{}, REGISTER_BODY, {"email": "no-consent@example.ru"}],
    ids=["empty-object", "valid-body", "partial-body"],
)
def test_closed_registration_api_answers_403_before_the_body_is_checked(
    body: dict[str, object],
) -> None:
    # REQ-CON-002: 403 раньше проверки тела (не 422)
    world = World()
    response = closed_browser(world).client.post(REGISTER_API, json=body)
    assert response.status_code == 403
    assert response.json() == {"detail": CLOSED_TEXT}
    assert world.tables.users == []


def test_closed_registration_api_answers_403_without_any_body() -> None:
    # REQ-CON-002: даже без тела
    response = closed_browser().client.post(REGISTER_API)
    assert response.status_code == 403
    assert response.json() == {"detail": CLOSED_TEXT}


@pytest.mark.parametrize(
    "content", [b"not json", b"\xff\xfe", b'{"email": '], ids=["text", "bytes", "cut"]
)
def test_closed_registration_api_answers_403_to_a_broken_json_body(content: bytes) -> None:
    # REQ-CON-002: закрыто раньше разбора тела, не 422
    world = World()
    response = closed_browser(world).client.post(
        REGISTER_API, content=content, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 403
    assert response.json() == {"detail": CLOSED_TEXT}
    assert world.tables.users == []


def test_closed_registration_page_answers_403_to_a_broken_multipart_body() -> None:
    # REQ-CON-002: закрыто раньше разбора формы, не 400
    world = World()
    response = closed_browser(world).client.post(
        "/register",
        content=b"garbage",
        headers={"Content-Type": "multipart/form-data; boundary=xyz"},
    )
    assert response.status_code == 403
    assert world.tables.users == []


def test_open_registration_api_creates_a_user_and_checks_the_body() -> None:
    # REQ-CON-002: умолчание не меняется
    web = Browser(World())
    assert web.client.post(REGISTER_API, json=REGISTER_BODY).status_code == 201
    assert web.client.post(REGISTER_API, json={}).status_code == 422


def test_login_screen_has_no_registration_link_when_closed() -> None:
    # REQ-CON-002: на экране входа нет ссылки «Зарегистрироваться»
    response = closed_browser().client.get("/login")
    assert response.status_code == 200
    assert 'href="/register"' not in response.text


def test_login_screen_keeps_demo_access_when_registration_is_closed() -> None:
    # REQ-CON-002: демо-доступ остаётся
    response = closed_browser().client.get("/login")
    assert "data-demo-login" in response.text


def test_login_screen_links_to_registration_by_default() -> None:
    # REQ-CON-002: как раньше
    response = Browser(World()).client.get("/login")
    assert 'href="/register"' in response.text


def test_existing_user_signs_in_through_the_page_when_registration_is_closed() -> None:
    # REQ-CON-002: вход существующих пользователей работает
    world = World()
    world.register()
    web = closed_browser(world)
    response = web.login()
    assert response.status_code == 303
    assert web.client.get("/cabinet").status_code == 200


def test_wrong_password_is_still_refused_when_registration_is_closed() -> None:
    # REQ-CON-002: закрытая регистрация не отключает проверку пароля
    world = World()
    world.register()
    assert closed_browser(world).login(password=WRONG_PASSWORD).status_code == 400


def test_existing_user_signs_in_through_the_api_when_registration_is_closed() -> None:
    # REQ-CON-002
    world = World()
    world.register()
    response = closed_browser(world).client.post(
        "/api/v1/auth/login", json={"email": "anna@example.ru", "password": PASSWORD}
    )
    assert response.status_code == 200


def main_text(html: str) -> str:
    """Текст внутри `<main>`: подвал есть на каждой странице и в счёт не идёт."""
    found = re.search(r"<main[^>]*>(.*?)</main>", html, flags=re.DOTALL)
    assert found is not None, "на странице нет <main>"
    return re.sub(r"<[^>]+>", " ", found.group(1))


def test_registration_screen_warns_about_synthetic_data() -> None:
    # REQ-CON-002: заметная строка в самой странице, не в подвале
    response = Browser(World()).client.get("/register")
    assert response.status_code == 200
    text = main_text(response.text)
    assert "синтетическ" in text.lower()
    assert "ИНН" in text
    assert "ФИО" in text


# ---------------------------------------------------------------------------
# Конфигурация nginx (разбор текста шаблона)
# ---------------------------------------------------------------------------


@value_object
class Block:
    head: str
    body: str


def _normalised(text: str) -> str:
    """Без комментариев; `${NAME}` становится `$NAME`, чтобы скобки не мешали разбору блоков."""
    lines = [line.split("#", 1)[0] for line in text.splitlines()]
    return re.sub(r"\$\{(\w+)\}", r"$\1", "\n".join(lines))


def blocks(text: str) -> tuple[Block, ...]:
    """Блоки `имя { ... }` верхнего уровня."""
    found: list[Block] = []
    depth, head_start, body_start, head = 0, 0, 0, ""
    for index, char in enumerate(text):
        if char == "{":
            if depth == 0:
                head, body_start = " ".join(text[head_start:index].split()), index + 1
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                found.append(Block(head=head, body=text[body_start:index]))
                head_start = index + 1
        elif char == ";" and depth == 0:
            head_start = index + 1
    return tuple(found)


def directives(body: str) -> tuple[str, ...]:
    """Директивы блока верхнего уровня, без вложенных блоков."""
    found: list[str] = []
    depth, chunk = 0, ""
    for char in body:
        if char == "{":
            if depth == 0:
                chunk = ""
            depth += 1
        elif char == "}":
            depth -= 1
        elif depth == 0 and char == ";":
            found.append(" ".join(chunk.split()))
            chunk = ""
        elif depth == 0:
            chunk += char
    return tuple(found)


def nginx_text() -> str:
    assert NGINX_TEMPLATE.is_file(), f"нет файла {NGINX_TEMPLATE.relative_to(ROOT)}"
    return _normalised(NGINX_TEMPLATE.read_text(encoding="utf-8"))


def servers() -> tuple[Block, ...]:
    return tuple(block for block in blocks(nginx_text()) if block.head == "server")


def find_server(pattern: str) -> Block:
    for server in servers():
        if any(re.match(pattern, item) for item in directives(server.body)):
            return server
    raise AssertionError(f"нет блока server с директивой listen по шаблону {pattern}")


def https_server() -> Block:
    return find_server(r"listen (\[::\]:)?8443 .*\bssl\b")


def http_server() -> Block:
    return find_server(r"listen (\[::\]:)?8080(?!.*\bssl\b)")


def locations(server: Block) -> Mapping[str, Block]:
    return {block.head: block for block in blocks(server.body) if block.head.startswith("location")}


def proxy_headers(location: Block, server: Block) -> tuple[str, ...]:
    """Заголовки, которые nginx реально передаёт: свои заменяют унаследованные целиком."""
    own = tuple(item for item in directives(location.body) if item.startswith("proxy_set_header"))
    return own or tuple(
        item for item in directives(server.body) if item.startswith("proxy_set_header")
    )


def proxying(server: Block) -> Iterator[tuple[str, Block]]:
    for head, location in locations(server).items():
        if any(item.startswith("proxy_pass") for item in directives(location.body)):
            yield head, location


def test_nginx_template_exists_and_is_not_empty() -> None:
    # REQ-DEL-004: путь зафиксирован в контракте
    assert nginx_text().strip()
    assert len(servers()) == 2


def test_nginx_listens_on_unprivileged_ports_for_http_and_https() -> None:
    # REQ-DEL-004: внутри контейнера 8080 и 8443
    assert http_server() != https_server()


def test_nginx_replaces_forwarded_for_with_the_connection_address() -> None:
    # REQ-QLT-020: заголовок клиента отбрасывается, а не дополняется
    server = https_server()
    proxied = dict(proxying(server))
    assert proxied, "в HTTPS-сервере нет ни одного proxy_pass"
    for head, location in proxied.items():
        assert "proxy_set_header X-Forwarded-For $remote_addr" in proxy_headers(location, server), (
            head
        )


def test_nginx_never_appends_to_forwarded_for() -> None:
    # REQ-QLT-020
    text = nginx_text()
    assert "$proxy_add_x_forwarded_for" not in text
    assert "X-Forwarded-For $remote_addr" in text


def test_nginx_passes_host_and_protocol_for_reference() -> None:
    # REQ-DEL-004
    server = https_server()
    for head, location in proxying(server):
        headers = proxy_headers(location, server)
        assert "proxy_set_header Host $host" in headers, head
        assert "proxy_set_header X-Forwarded-Proto $scheme" in headers, head


def test_nginx_proxies_to_the_application_container() -> None:
    # REQ-DEL-004
    server = https_server()
    passes = [
        item
        for _, location in proxying(server)
        for item in directives(location.body)
        if item.startswith("proxy_pass")
    ]
    assert passes
    assert set(passes) == {"proxy_pass $upstream"}
    assert "proxy_pass http://server" not in nginx_text()


def upstream_is_set(location: Block, server: Block) -> bool:
    wanted = "set $upstream http://server:8000"
    return wanted in directives(location.body) or wanted in directives(server.body)


def test_nginx_resolves_the_application_name_at_request_time() -> None:
    # REQ-DEL-004: nginx не падает при старте, пока контейнер приложения ещё не виден
    resolver = "resolver 127.0.0.11 valid=10s"
    top = directives(nginx_text())
    for server in servers():
        assert resolver in (*top, *directives(server.body))
        for head, location in proxying(server):
            assert upstream_is_set(location, server), head


@pytest.mark.parametrize("path", ["/metrics", "/status"])
def test_nginx_closes_service_paths_from_outside(path: str) -> None:
    # REQ-QLT-021: точные адреса закрыты ответом 404
    found = locations(https_server()).get(f"location = {path}")
    assert found is not None, f"нет точного location = {path}"
    assert "return 404" in directives(found.body)


def test_nginx_does_not_close_application_status_pages() -> None:
    # REQ-QLT-021: /applications/{id}/status и /bank/applications/{id}/status идут как есть
    for server in servers():
        for head in locations(server):
            if "status" in head or "metrics" in head:
                assert head in {"location = /status", "location = /metrics"}, head


def test_nginx_limits_body_to_11_mib() -> None:
    # REQ-QLT-021: чат принимает вложения до 10 МиБ
    assert "client_max_body_size 11m" in directives(https_server().body)


def test_nginx_accepts_only_tls_12_and_13() -> None:
    # REQ-QLT-021
    protocols = [
        item for item in directives(https_server().body) if item.startswith("ssl_protocols")
    ]
    assert len(protocols) == 1
    assert protocols[0].split()[1:] == ["TLSv1.2", "TLSv1.3"]


def test_nginx_takes_the_certificate_from_the_documented_file_names() -> None:
    # REQ-DEL-004: fullchain.pem и privkey.pem
    items = directives(https_server().body)
    assert any(re.fullmatch(r"ssl_certificate \S*/fullchain\.pem", item) for item in items)
    assert any(re.fullmatch(r"ssl_certificate_key \S*/privkey\.pem", item) for item in items)


def redirect_target(server: Block) -> str:
    for head, location in locations(server).items():
        for item in directives(location.body):
            if item.startswith("return 301"):
                assert head in {"location /", "location ~ ^/", "location ^~ /"}, head
                return item.removeprefix("return 301").strip()
    raise AssertionError("в HTTP-сервере нет return 301")


def test_nginx_redirects_http_to_https_with_the_https_port() -> None:
    # REQ-QLT-021: Location с портом HTTPS и исходным адресом
    target = redirect_target(http_server())
    assert "$host" not in target
    assert target == "https://$EDGE_SERVER_NAME$EDGE_URL_PORT$request_uri"


def test_nginx_redirect_is_not_applied_before_the_location_choice() -> None:
    # REQ-QLT-021: return на уровне server сработал бы раньше location и закрыл /health и /ready
    assert not [item for item in directives(http_server().body) if item.startswith("return")]


@pytest.mark.parametrize("path", ["/health", "/ready"])
def test_nginx_http_serves_probes_without_redirect(path: str) -> None:
    # REQ-QLT-021: исключение для проверок
    server = http_server()
    found = locations(server).get(f"location = {path}")
    assert found is not None, f"в HTTP-сервере нет точного location = {path}"
    items = directives(found.body)
    assert "proxy_pass $upstream" in items
    assert upstream_is_set(found, server)
    assert not [item for item in items if item.startswith("return")]


def test_nginx_hides_its_version_on_both_ports() -> None:
    # REQ-QLT-021
    for server in servers():
        assert "server_tokens off" in directives(server.body)


def test_nginx_compresses_text() -> None:
    # REQ-QLT-021
    items = directives(https_server().body)
    assert "gzip on" in items
    assert any(item.startswith("gzip_types") for item in items)


def test_nginx_adds_no_security_headers_of_its_own() -> None:
    # REQ-QLT-021: заголовки безопасности выставляет приложение, дублей нет
    assert "add_header" not in nginx_text()


def test_nginx_template_uses_only_variables_the_edge_service_receives() -> None:
    # REQ-DEL-004: envsubst подставляет только заданные переменные окружения контейнера
    used = set(re.findall(r"\$([A-Z][A-Z0-9_]*)\b", nginx_text()))
    given = set(environment_names(service("edge")))
    assert used <= given, f"шаблону нужны переменные, которых нет в окружении edge: {used - given}"


# ---------------------------------------------------------------------------
# compose.yaml (разбор текста)
# ---------------------------------------------------------------------------


def compose_services() -> Mapping[str, str]:
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    inside = False
    for line in COMPOSE.read_text(encoding="utf-8").splitlines():
        if line.startswith("services:"):
            inside = True
        elif inside and line and not line.startswith(" "):
            break
        elif inside and (match := re.fullmatch(r"  ([\w-]+):\s*", line)):
            current = found.setdefault(match.group(1), [])
        elif inside and current is not None:
            current.append(line)
    return {name: "\n".join(lines) for name, lines in found.items()}


def service(name: str) -> str:
    services = compose_services()
    assert name in services, f"в compose.yaml нет сервиса {name}"
    return services[name]


def section(text: str, key: str) -> tuple[str, ...]:
    """Строки раздела `key:` сервиса, без отступов, кавычек и маркеров списка."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if re.fullmatch(rf"    {re.escape(key)}:\s*", line):
            body = []
            for follower in lines[index + 1 :]:
                if follower.strip() and not follower.startswith("     "):
                    break
                body.append(follower.strip().removeprefix("- ").strip().strip("\"'"))
            return tuple(item for item in body if item)
    return ()


def environment_names(text: str) -> tuple[str, ...]:
    names = (re.match(r"([A-Z][A-Z0-9_]*)\s*[:=]", item) for item in section(text, "environment"))
    return tuple(match.group(1) for match in names if match)


def has_profile_edge(text: str) -> bool:
    return bool(
        re.search(r'^    profiles:\s*\[\s*["\']?edge["\']?\s*\]\s*$', text, flags=re.MULTILINE)
    ) or section(text, "profiles") == ("edge",)


def test_ordinary_services_do_not_belong_to_a_profile() -> None:
    # REQ-DEL-004: обычный режим не меняется
    for name in ("db", "mocks", "server"):
        assert "profiles" not in service(name), name


def test_nginx_service_exists_only_in_the_edge_profile() -> None:
    # REQ-DEL-004
    assert has_profile_edge(service("edge"))


def test_nginx_service_uses_the_pinned_unprivileged_image() -> None:
    # REQ-DEL-004, REQ-QLT-021
    assert f"    image: {NGINX_IMAGE}" in service("edge").splitlines()


def test_nginx_service_is_hardened_like_the_others() -> None:
    # REQ-QLT-021
    edge = service("edge")
    assert section(edge, "cap_drop") == ("ALL",)
    assert "    read_only: true" in edge.splitlines()
    assert "no-new-privileges:true" in section(edge, "security_opt")
    assert section(edge, "tmpfs")


def test_nginx_service_publishes_only_its_own_ports() -> None:
    # REQ-DEL-004: наружу открыты только порты nginx
    ports = section(service("edge"), "ports")
    assert set(ports) == {"${EDGE_HTTP_PORT:-8080}:8080", "${EDGE_HTTPS_PORT:-8443}:8443"}


def test_nginx_service_mounts_template_and_certificates_read_only() -> None:
    # REQ-DEL-004: сертификаты из deploy/certs, шаблон из deploy/nginx
    volumes = section(service("edge"), "volumes")
    template = [item for item in volumes if "deploy/nginx/default.conf.template" in item]
    certs = [item for item in volumes if "deploy/certs" in item]
    assert template
    assert certs
    assert all(item.endswith(":ro") for item in (*template, *certs))


def test_nginx_service_receives_server_name_and_ports() -> None:
    # REQ-DEL-004
    names = environment_names(service("edge"))
    assert "EDGE_SERVER_NAME" in names
    assert "EDGE_URL_PORT" in names
    url_port = "EDGE_URL_PORT: ${EDGE_URL_PORT-:${EDGE_HTTPS_PORT:-8443}}"
    assert url_port in section(service("edge"), "environment")


def test_certificate_service_runs_once_on_the_postgres_image() -> None:
    # REQ-DEL-004: openssl на компьютере не нужен, нового образа нет
    certs = service("edge-certs")
    assert has_profile_edge(certs)
    assert "    image: postgres:17.11" in certs.splitlines()
    assert "restart: unless-stopped" not in certs
    assert "restart: always" not in certs
    assert any("deploy/certs" in item for item in section(certs, "volumes"))


def test_certificate_service_never_overwrites_existing_files() -> None:
    # REQ-QLT-013: существующий privkey.pem не затирается, при любом из двух файлов выпуска нет
    script = service("edge-certs")
    assert "openssl" in script
    assert re.search(r"-[es]\s+\S*fullchain\.pem", script)
    assert re.search(r"-[es]\s+\S*privkey\.pem", script)


def test_application_port_stays_on_localhost_by_default() -> None:
    # REQ-DEL-004, REQ-QLT-021: порт приложения прежний
    assert section(service("server"), "ports") == (
        "${APP_BIND:-127.0.0.1}:${APP_PORT:-18000}:8000",
    )


def test_only_the_application_and_nginx_publish_ports() -> None:
    # REQ-DEL-004
    for name in ("db", "mocks", "edge-certs"):
        assert "ports" not in service(name), name


@pytest.mark.parametrize(
    "line",
    [
        "TRUSTED_PROXIES: ${TRUSTED_PROXIES:-}",
        "REGISTRATION_OPEN: ${REGISTRATION_OPEN:-1}",
        "MARKET_SOURCE: ${MARKET_SOURCE:-snapshot}",
        "COOKIE_SECURE: ${COOKIE_SECURE:-0}",
        "SEED_DEMO: ${SEED_DEMO:-1}",
        "DEMO_TOOLS: ${DEMO_TOOLS:-1}",
        "PROCESS_EXTENDED: ${PROCESS_EXTENDED:-1}",
        "REGISTRY_SOURCE: ${REGISTRY_SOURCE:-mock}",
        "WEB_CONCURRENCY: ${WEB_CONCURRENCY:-1}",
    ],
)
def test_application_defaults_are_unchanged_except_market_source(line: str) -> None:
    # REQ-DEL-004, REQ-QLT-020, REQ-CON-002, REQ-CON-003
    assert line in section(service("server"), "environment")


def docker_compose(*args: str) -> subprocess.CompletedProcess[str]:
    docker = shutil.which("docker")
    assert docker is not None
    return subprocess.run(  # noqa: S603 — фиксированная команда без пользовательского ввода
        [docker, "compose", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


needs_docker = pytest.mark.skipif(
    shutil.which("docker") is None, reason="docker не найден: проверка compose config пропущена"
)


@needs_docker
def test_compose_file_with_edge_profile_is_valid() -> None:
    # REQ-DEL-004
    result = docker_compose("--profile", "edge", "config", "-q")
    assert result.returncode == 0, result.stderr


@needs_docker
def test_ordinary_mode_has_no_nginx_and_edge_profile_adds_it() -> None:
    # REQ-DEL-004: nginx создаётся только в профиле edge
    ordinary = docker_compose("config", "--services")
    edge = docker_compose("--profile", "edge", "config", "--services")
    assert ordinary.returncode == 0, ordinary.stderr
    assert edge.returncode == 0, edge.stderr
    assert set(ordinary.stdout.split()) == {"db", "mocks", "server"}
    assert set(edge.stdout.split()) == {"db", "mocks", "server", "edge", "edge-certs"}


@needs_docker
def test_nginx_accepts_the_rendered_configuration(tmp_path: Path) -> None:
    # REQ-DEL-004: nginx -t; нужен загруженный образ и openssl, иначе пропускаем (без сети)
    docker = shutil.which("docker")
    openssl = shutil.which("openssl")
    assert docker is not None
    present = subprocess.run(  # noqa: S603 — фиксированная команда
        [docker, "image", "inspect", NGINX_IMAGE],
        capture_output=True,
        check=False,
        timeout=60,
    )
    if present.returncode != 0 or openssl is None:
        pytest.skip(
            f"нет образа {NGINX_IMAGE} или openssl: nginx -t пропущен, сеть не используется"
        )
    assert nginx_text(), "нет шаблона nginx"
    values = {"EDGE_SERVER_NAME": "localhost", "EDGE_HTTP_PORT": "8080", "EDGE_HTTPS_PORT": "8443"}
    raw = NGINX_TEMPLATE.read_text(encoding="utf-8")
    rendered = re.sub(r"\$\{?([A-Z][A-Z0-9_]*)\}?", lambda m: values.get(m.group(1), ""), raw)
    certificate = next(
        item.split()[1]
        for item in directives(https_server().body)
        if item.startswith("ssl_certificate ")
    )
    certs, conf = tmp_path / "certs", tmp_path / "default.conf"
    certs.mkdir()
    conf.write_text(rendered, encoding="utf-8")
    subprocess.run(  # noqa: S603 — фиксированная команда
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-keyout",
            str(certs / "privkey.pem"),
            "-out",
            str(certs / "fullchain.pem"),
        ],
        capture_output=True,
        check=True,
        timeout=120,
    )
    (certs / "privkey.pem").chmod(0o644)
    result = subprocess.run(  # noqa: S603 — фиксированная команда
        [
            docker,
            "run",
            "--rm",
            "--add-host",
            "server:127.0.0.1",
            "-v",
            f"{conf}:/etc/nginx/conf.d/default.conf:ro",
            "-v",
            f"{certs}:{Path(certificate).parent}:ro",
            NGINX_IMAGE,
            "nginx",
            "-t",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------------
# .env.example, .gitignore, THIRD_PARTY_NOTICES
# ---------------------------------------------------------------------------


def env_example() -> str:
    return (ROOT / ".env.example").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "name", ["TRUSTED_PROXIES", "REGISTRATION_OPEN", "EDGE_HTTP_PORT", "EDGE_HTTPS_PORT"]
)
def test_env_example_documents_the_new_settings(name: str) -> None:
    # REQ-DEL-005
    assert name in env_example()


def test_env_example_does_not_switch_server_values_on() -> None:
    # REQ-DEL-005: значения сервера в .env не пишутся, в примере они только закомментированы
    active = [line for line in env_example().splitlines() if not line.lstrip().startswith("#")]
    for name in ("TRUSTED_PROXIES", "REGISTRATION_OPEN"):
        assert not [line for line in active if re.match(rf"{name}=\S", line)], name


def test_env_example_names_snapshot_as_the_market_default() -> None:
    # REQ-CON-003
    text = env_example()
    assert "MARKET_SOURCE=snapshot" in text
    assert "live (по умолчанию" not in text


def test_certificates_directory_stays_out_of_the_repository() -> None:
    # REQ-QLT-013, REQ-DEL-004
    lines = {line.strip() for line in (ROOT / ".gitignore").read_text("utf-8").splitlines()}
    assert lines & {"deploy/certs", "deploy/certs/", "/deploy/certs", "/deploy/certs/"}


def test_nginx_image_is_recorded_in_third_party_notices() -> None:
    # REQ-DEL-004: ADR-0029, п. 7
    assert "nginx-unprivileged" in (ROOT / "THIRD_PARTY_NOTICES").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Скрипты: разбор параметров до Docker и значения запуска
# ---------------------------------------------------------------------------

FAKE_DOCKER = """#!/usr/bin/env bash
# Заглушка docker: пишет вызов и значения нужных переменных в файл журнала, всегда успех.
{
  printf 'CALL'
  for argument in "$@"; do printf ' %s' "$argument"; done
  printf '\\n'
  for name in COOKIE_SECURE REGISTRATION_OPEN TRUSTED_PROXIES MARKET_SOURCE APP_BIND APP_PORT \\
      EDGE_HTTP_PORT EDGE_HTTPS_PORT EDGE_URL_PORT EDGE_SERVER_NAME SEED_DEMO DEMO_TOOLS \\
      COMPOSE_PROFILES; do
    if [ -n "${!name+x}" ]; then printf 'ENV %s=%s\\n' "$name" "${!name}"; fi
  done
} >> "$FAKE_DOCKER_LOG"
if [ -n "${FAKE_EDGE_RUNNING:-}" ]; then
  case " $* " in *" ps "*--services*) printf 'edge\\n' ;; esac
fi
for argument in "$@"; do
  if [ "$argument" = "edge-certs" ]; then
    directory="deploy/certs/${EDGE_SERVER_NAME:-localhost}"
    mkdir -p "$directory"
    printf synthetic > "$directory/fullchain.pem"
    printf synthetic > "$directory/privkey.pem"
  fi
done
exit 0
"""
FAKE_CURL = "#!/bin/sh\nexit 0\n"
CLEARED = frozenset(
    {
        "COOKIE_SECURE",
        "REGISTRATION_OPEN",
        "TRUSTED_PROXIES",
        "MARKET_SOURCE",
        "APP_BIND",
        "APP_PORT",
        "EDGE_HTTP_PORT",
        "EDGE_HTTPS_PORT",
        "EDGE_URL_PORT",
        "EDGE_SERVER_NAME",
        "SEED_DEMO",
        "DEMO_TOOLS",
        "COMPOSE_PROFILES",
        "POSTGRES_PASSWORD",
        "PROCESS_EXTENDED",
        "WEB_CONCURRENCY",
        "REGISTRY_SOURCE",
        "REGISTRY_URL",
    }
)
EXECUTABLE = stat.S_IRWXU
DOMAIN = "example.ru"
SERVER_VALUES = {
    "COOKIE_SECURE": "1",
    "REGISTRATION_OPEN": "0",
    "TRUSTED_PROXIES": "*",
    "MARKET_SOURCE": "snapshot",
    "APP_BIND": "127.0.0.1",
    "EDGE_HTTP_PORT": "80",
    "EDGE_HTTPS_PORT": "443",
    "EDGE_URL_PORT": "",
    "EDGE_SERVER_NAME": DOMAIN,
}
USAGE_ERROR = 2
FAILURE = 1


@value_object
class Call:
    """Один вызов заглушки docker: аргументы и значения отслеживаемых переменных."""

    args: tuple[str, ...]
    env: tuple[str, ...]

    def value(self, name: str) -> str | None:
        prefix = f"{name}="
        return next(
            (item.removeprefix(prefix) for item in self.env if item.startswith(prefix)), None
        )

    @property
    def edge_profile(self) -> bool:
        flagged = any(
            first == "--profile" and second == "edge"
            for first, second in zip(self.args, self.args[1:], strict=False)
        )
        return flagged or "edge" in (self.value("COMPOSE_PROFILES") or "").split(",")


@value_object
class Run:
    code: int
    output: str
    calls: tuple[Call, ...]

    def starting_calls(self) -> tuple[Call, ...]:
        """Вызовы `docker compose ... up`, кроме разового выпуска сертификата."""
        return tuple(c for c in self.calls if "up" in c.args and "edge-certs" not in c.args)

    def starting(self) -> Call:
        calls = self.starting_calls()
        assert calls, f"docker compose up не вызывался; вывод:\n{self.output}"
        return calls[-1]


def read_calls(log: Path) -> tuple[Call, ...]:
    if not log.exists():
        return ()
    calls: list[Call] = []
    for line in log.read_text(encoding="utf-8").splitlines():
        if line.startswith("CALL"):
            calls.append(Call(args=tuple(line.split()[1:]), env=()))
        elif line.startswith("ENV ") and calls:
            last = calls.pop()
            calls.append(Call(args=last.args, env=(*last.env, line.removeprefix("ENV "))))
    return tuple(calls)


@value_object
class Sandbox:
    """Копия скриптов во временном каталоге: `.env` и сертификаты репозитория не затрагиваются."""

    root: Path
    bin_dir: Path
    log: Path
    ports: tuple[int, int, int]

    def environment(self, extra: Mapping[str, str]) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in CLEARED}
        env["PATH"] = f"{self.bin_dir}{os.pathsep}{env.get('PATH', '')}"
        env["FAKE_DOCKER_LOG"] = str(self.log)
        env["NO_OPEN"] = "1"
        env["APP_PORT"], env["EDGE_HTTP_PORT"], env["EDGE_HTTPS_PORT"] = map(str, self.ports)
        env.update(extra)
        return env

    def run(
        self,
        script: str,
        *args: str,
        extra: Mapping[str, str] | None = None,
        unset: Sequence[str] = (),
    ) -> Run:
        bash = shutil.which("bash")
        assert bash is not None
        done = subprocess.run(  # noqa: S603 — скрипты из репозитория, заглушка docker в PATH
            [bash, f"./{script}", *args],
            cwd=self.root,
            env={k: v for k, v in self.environment(extra or {}).items() if k not in unset},
            capture_output=True,
            text=True,
            check=False,
            timeout=90,
        )
        return Run(
            code=done.returncode,
            output=done.stdout + done.stderr,
            calls=read_calls(self.log),
        )

    def put_certificates(
        self, domain: str = DOMAIN, *, only: str | None = None, empty: str | None = None
    ) -> None:
        directory = self.root / "deploy" / "certs" / domain
        directory.mkdir(parents=True)
        for name in ("fullchain.pem", "privkey.pem"):
            if only is None or only == name:
                (directory / name).write_text(
                    "" if empty == name else "synthetic", encoding="utf-8"
                )

    @property
    def env_file(self) -> str:
        path = self.root / ".env"
        return path.read_text(encoding="utf-8") if path.exists() else ""


def free_port() -> int:
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    if shutil.which("bash") is None:
        pytest.skip("bash не найден: скрипты не проверяются")
    root, bin_dir = tmp_path / "project", tmp_path / "bin"
    root.mkdir()
    bin_dir.mkdir()
    for name in ("start.sh", "deploy.sh", "compose.yaml", ".env.example"):
        if (ROOT / name).exists():
            shutil.copy2(ROOT / name, root / name)
    if (ROOT / "deploy").is_dir():
        shutil.copytree(ROOT / "deploy", root / "deploy", ignore=shutil.ignore_patterns("certs"))
    for name, text in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL)):
        (bin_dir / name).write_text(text, encoding="utf-8")
        (bin_dir / name).chmod(EXECUTABLE)
    return Sandbox(
        root=root,
        bin_dir=bin_dir,
        log=tmp_path / "docker.log",
        ports=(free_port(), free_port(), free_port()),
    )


def test_deploy_script_is_an_executable_bash_script() -> None:
    # REQ-DEL-004
    path = ROOT / "deploy.sh"
    assert path.is_file(), "нет deploy.sh"
    assert os.access(path, os.X_OK)
    assert path.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash")


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("--no-demo", "--open-registration"),
        ("--bogus",),
        (DOMAIN, "--bogus"),
        (DOMAIN, "bogus"),
        (DOMAIN, "--no-demo"),
        (DOMAIN, "--self-signed", "--no-demo"),
    ],
    ids=[
        "no-domain",
        "flags-without-domain",
        "unknown-flag",
        "unknown-flag-with-domain",
        "unknown-subcommand",
        "no-demo-closed",
        "no-demo-closed-self-signed",
    ],
)
def test_deploy_rejects_bad_input_before_docker(sandbox: Sandbox, args: tuple[str, ...]) -> None:
    # REQ-DEL-004, REQ-QLT-020: справка или объяснение, код 2, Docker не вызывается
    sandbox.put_certificates()
    result = sandbox.run("deploy.sh", *args)
    assert result.code == USAGE_ERROR, result.output
    assert result.calls == ()
    assert result.output.strip()
    assert sandbox.env_file == ""


def test_deploy_help_lists_parameters(sandbox: Sandbox) -> None:
    # REQ-DEL-004: справка без домена называет параметры
    result = sandbox.run("deploy.sh")
    assert result.code == USAGE_ERROR
    for flag in ("--self-signed", "--no-demo", "--open-registration"):
        assert flag in result.output


def test_deploy_names_the_offending_parameter(sandbox: Sandbox) -> None:
    # REQ-DEL-004
    result = sandbox.run("deploy.sh", DOMAIN, "--bogus")
    assert "--bogus" in result.output


def test_deploy_explains_why_no_demo_needs_open_registration(sandbox: Sandbox) -> None:
    # REQ-CON-002: сервер, куда никто не может войти, не имеет смысла
    sandbox.put_certificates()
    result = sandbox.run("deploy.sh", DOMAIN, "--no-demo")
    assert result.code == USAGE_ERROR
    assert "--open-registration" in result.output


def test_deploy_without_certificate_stops_and_prints_certbot_command(sandbox: Sandbox) -> None:
    # REQ-DEL-004: код 1, команда выпуска с доменом и вариант --self-signed
    result = sandbox.run("deploy.sh", DOMAIN)
    assert result.code == FAILURE, result.output
    assert "certbot" in result.output
    assert DOMAIN in result.output
    assert "--self-signed" in result.output
    assert result.starting_calls() == ()


def test_deploy_needs_both_certificate_files(sandbox: Sandbox) -> None:
    # REQ-DEL-004: одного fullchain.pem мало
    sandbox.put_certificates(only="fullchain.pem")
    result = sandbox.run("deploy.sh", DOMAIN)
    assert result.code == FAILURE, result.output
    assert result.starting_calls() == ()


def test_deploy_starts_with_server_values_in_the_environment_only(sandbox: Sandbox) -> None:
    # REQ-DEL-004, REQ-CON-002, REQ-QLT-020, REQ-CON-003: значения только на время up
    sandbox.put_certificates()
    result = sandbox.run("deploy.sh", DOMAIN)
    assert result.code == 0, result.output
    started = result.starting()
    assert started.edge_profile
    for name, expected in SERVER_VALUES.items():
        assert started.value(name) == expected, name
    for name in SERVER_VALUES:
        assert name not in sandbox.env_file, f"{name} не должен попасть в .env"


def test_deploy_keeps_demo_accounts_and_tools_by_default(sandbox: Sandbox) -> None:
    # REQ-CON-002: жюри нужно войти
    sandbox.put_certificates()
    started = sandbox.run("deploy.sh", DOMAIN).starting()
    assert started.value("SEED_DEMO") != "0"
    assert started.value("DEMO_TOOLS") != "0"


def test_deploy_prints_address_and_demo_logins(sandbox: Sandbox) -> None:
    # REQ-CON-002: адрес и демо-логины
    sandbox.put_certificates()
    result = sandbox.run("deploy.sh", DOMAIN)
    assert result.code == 0, result.output
    assert f"https://{DOMAIN}" in result.output
    for login in ("anna@example.ru", "credit@example.ru", "support@example.ru"):
        assert login in result.output


def test_deploy_no_demo_with_open_registration_turns_demo_off(sandbox: Sandbox) -> None:
    # REQ-CON-002: --no-demo отключает записи и инструменты, регистрация открыта
    sandbox.put_certificates()
    result = sandbox.run("deploy.sh", DOMAIN, "--no-demo", "--open-registration")
    assert result.code == 0, result.output
    started = result.starting()
    assert started.value("SEED_DEMO") == "0"
    assert started.value("DEMO_TOOLS") == "0"
    assert started.value("REGISTRATION_OPEN") != "0"


def test_deploy_open_registration_opens_it(sandbox: Sandbox) -> None:
    # REQ-CON-002
    sandbox.put_certificates()
    started = sandbox.run("deploy.sh", DOMAIN, "--open-registration").starting()
    assert started.value("REGISTRATION_OPEN") != "0"
    assert started.value("SEED_DEMO") != "0"


def test_deploy_self_signed_does_not_ask_for_certbot(sandbox: Sandbox) -> None:
    # REQ-DEL-004: сертификат на домен создаёт сам разовый контейнер
    result = sandbox.run("deploy.sh", DOMAIN, "--self-signed")
    assert result.code == 0, result.output
    assert "certbot" not in result.output
    assert result.starting().value("EDGE_SERVER_NAME") == DOMAIN


@pytest.mark.parametrize("order", [("--edge", "--lan"), ("--lan", "--edge")])
def test_start_edge_with_lan_is_refused_before_docker(
    sandbox: Sandbox, order: tuple[str, str]
) -> None:
    # REQ-QLT-020: прокси доверен, пока порт приложения виден только этому компьютеру
    result = sandbox.run("start.sh", *order)
    assert result.code == USAGE_ERROR, result.output
    assert result.calls == ()
    assert "--lan" in result.output
    assert sandbox.env_file == ""


@pytest.mark.parametrize("flag", ["--help", "help", "-h"])
def test_start_help_mentions_edge(sandbox: Sandbox, flag: str) -> None:
    # REQ-DEL-004
    result = sandbox.run("start.sh", flag)
    assert result.code == 0, result.output
    assert "--edge" in result.output
    assert result.calls == ()


def test_start_edge_runs_the_proxy_with_trusting_values(sandbox: Sandbox) -> None:
    # REQ-DEL-004, REQ-QLT-020: TRUSTED_PROXIES=*, COOKIE_SECURE=0, регистрация открыта
    result = sandbox.run("start.sh", "--edge")
    assert result.code == 0, result.output
    started = result.starting()
    assert started.edge_profile
    assert started.value("TRUSTED_PROXIES") == "*"
    assert started.value("COOKIE_SECURE") in {"0", None}
    assert started.value("REGISTRATION_OPEN") != "0"
    assert started.value("APP_BIND") in {"127.0.0.1", None}
    assert f"https://localhost:{sandbox.ports[2]}" in result.output


def test_start_edge_lets_the_human_turn_secure_cookies_on(sandbox: Sandbox) -> None:
    # REQ-QLT-020: COOKIE_SECURE=1 ./start.sh --edge включается явно
    result = sandbox.run("start.sh", "--edge", extra={"COOKIE_SECURE": "1"})
    assert result.starting().value("COOKIE_SECURE") == "1"


def test_start_without_edge_keeps_the_ordinary_mode(sandbox: Sandbox) -> None:
    # REQ-DEL-004: обычный режим не меняется
    result = sandbox.run("start.sh")
    assert result.code == 0, result.output
    started = result.starting()
    assert not started.edge_profile
    assert started.value("TRUSTED_PROXIES") is None
    assert started.value("REGISTRATION_OPEN") is None
    assert started.value("COOKIE_SECURE") is None


@pytest.mark.parametrize("command", ["stop", "status"])
def test_start_subcommands_include_the_edge_profile(sandbox: Sandbox, command: str) -> None:
    # REQ-DEL-004: после ./start.sh stop контейнера nginx не остаётся
    result = sandbox.run("start.sh", command)
    assert result.code == 0, result.output
    verb = {"stop": "down", "status": "ps"}[command]
    wanted = [call for call in result.calls if verb in call.args]
    assert wanted, result.output
    assert all(call.edge_profile for call in wanted)


@pytest.mark.parametrize(
    ("index", "name"), [(1, "EDGE_HTTP_PORT"), (2, "EDGE_HTTPS_PORT")], ids=["http", "https"]
)
def test_start_edge_names_the_variable_of_a_busy_port(
    sandbox: Sandbox, index: int, name: str
) -> None:
    # REQ-DEL-004: понятное сообщение с названием переменной, запуск не начинается
    with closing(socket.socket()) as busy:
        busy.bind(("127.0.0.1", sandbox.ports[index]))
        busy.listen()
        result = sandbox.run("start.sh", "--edge")
    assert result.code != 0
    assert name in result.output
    assert result.starting_calls() == ()


# ---------------------------------------------------------------------------
# Второй круг: решения ревью
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bind", ["0.0.0.0", "192.168.1.5"])  # noqa: S104 — значение для проверки
def test_start_edge_refuses_a_public_app_bind_from_environment(sandbox: Sandbox, bind: str) -> None:
    # REQ-QLT-020: прокси доверен, пока порт приложения виден только этому компьютеру
    result = sandbox.run("start.sh", "--edge", extra={"APP_BIND": bind})
    assert result.code == USAGE_ERROR, result.output
    assert result.calls == ()
    assert "APP_BIND" in result.output


def test_start_edge_refuses_a_public_app_bind_from_env_file(sandbox: Sandbox) -> None:
    # REQ-QLT-020: то же значение из .env
    (sandbox.root / ".env").write_text("APP_BIND=0.0.0.0\nAPP_PORT=18000\n", encoding="utf-8")
    result = sandbox.run("start.sh", "--edge")
    assert result.code == USAGE_ERROR, result.output
    assert result.calls == ()
    assert "APP_BIND" in result.output


@pytest.mark.parametrize("bind", ["127.0.0.1", "localhost"])
def test_start_edge_accepts_a_local_app_bind(sandbox: Sandbox, bind: str) -> None:
    # REQ-QLT-020
    result = sandbox.run("start.sh", "--edge", extra={"APP_BIND": bind})
    assert result.code == 0, result.output


def test_start_edge_reads_https_port_from_env_file(sandbox: Sandbox) -> None:
    # REQ-DEL-004: EDGE_HTTPS_PORT из .env, как APP_PORT
    port = sandbox.ports[2]
    (sandbox.root / ".env").write_text(f"EDGE_HTTPS_PORT={port}\n", encoding="utf-8")
    result = sandbox.run("start.sh", "--edge", unset=("EDGE_HTTPS_PORT",))
    assert result.code == 0, result.output
    assert f"https://localhost:{port}" in result.output
    assert result.starting().value("EDGE_URL_PORT") != ""


def test_start_edge_checks_busy_ports_taken_from_env_file(sandbox: Sandbox) -> None:
    # REQ-DEL-004: занятость проверяется именно у портов из .env
    port = sandbox.ports[2]
    (sandbox.root / ".env").write_text(f"EDGE_HTTPS_PORT={port}\n", encoding="utf-8")
    with closing(socket.socket()) as busy:
        busy.bind(("127.0.0.1", port))
        busy.listen()
        result = sandbox.run("start.sh", "--edge", unset=("EDGE_HTTPS_PORT",))
    assert result.code != 0
    assert "EDGE_HTTPS_PORT" in result.output
    assert result.starting_calls() == ()


def test_start_edge_leaves_the_url_port_to_compose_default(sandbox: Sandbox) -> None:
    # REQ-DEL-004: EDGE_URL_PORT пустым задаёт только deploy.sh
    result = sandbox.run("start.sh", "--edge")
    assert result.starting().value("EDGE_URL_PORT") != ""


@pytest.mark.parametrize(
    "command", [(), ("restart",), ("rebuild",)], ids=["start", "restart", "rebuild"]
)
def test_ordinary_start_refuses_while_nginx_is_running(
    sandbox: Sandbox, command: tuple[str, ...]
) -> None:
    # REQ-DEL-004: обычный запуск при работающем edge не создаёт второго приложения на тех же данных
    result = sandbox.run("start.sh", *command, extra={"FAKE_EDGE_RUNNING": "1"})
    assert result.code == FAILURE, result.output
    assert "остановите" in result.output.lower()
    assert "./start.sh stop" in result.output
    assert result.starting_calls() == ()


def test_ordinary_start_works_as_before_without_running_nginx(sandbox: Sandbox) -> None:
    # REQ-DEL-004
    result = sandbox.run("start.sh")
    assert result.code == 0, result.output
    assert result.starting_calls()


def test_edge_start_is_allowed_while_nginx_is_running(sandbox: Sandbox) -> None:
    # REQ-DEL-004: повторный --edge это обычный перезапуск того же режима
    result = sandbox.run("start.sh", "--edge", extra={"FAKE_EDGE_RUNNING": "1"})
    assert result.code == 0, result.output


@pytest.mark.parametrize("empty", ["fullchain.pem", "privkey.pem"])
def test_deploy_treats_an_empty_certificate_file_as_missing(sandbox: Sandbox, empty: str) -> None:
    # REQ-DEL-004: сертификатом считаются два непустых файла
    sandbox.put_certificates(empty=empty)
    result = sandbox.run("deploy.sh", DOMAIN)
    assert result.code == FAILURE, result.output
    assert "certbot" in result.output
    assert result.starting_calls() == ()
    assert not [call for call in result.calls if "edge-certs" in call.args]


def test_deploy_lowercases_the_domain(sandbox: Sandbox) -> None:
    # REQ-DEL-004: каталог и EDGE_SERVER_NAME строчные
    sandbox.put_certificates(DOMAIN)
    result = sandbox.run("deploy.sh", "Example.RU")
    assert result.code == 0, result.output
    assert result.starting().value("EDGE_SERVER_NAME") == DOMAIN
    assert f"https://{DOMAIN}" in result.output


@pytest.mark.parametrize("address", ["203.0.113.5", "127.0.0.1"])
def test_deploy_rejects_an_ip_address_instead_of_a_domain(sandbox: Sandbox, address: str) -> None:
    # REQ-DEL-004: сертификат Let's Encrypt выдаётся на имя
    result = sandbox.run("deploy.sh", address)
    assert result.code == USAGE_ERROR, result.output
    assert result.calls == ()
    assert "доменное имя" in result.output.lower()


def test_deploy_banner_does_not_claim_self_signed_for_existing_certificates(
    sandbox: Sandbox,
) -> None:
    # REQ-DEL-004: сертификат уже лежал, значит самоподписанным он не назван
    sandbox.put_certificates()
    result = sandbox.run("deploy.sh", DOMAIN, "--self-signed")
    assert result.code == 0, result.output
    assert "самоподписанный" not in result.output.lower()
    assert f"deploy/certs/{DOMAIN}" in result.output


def test_deploy_banner_names_a_freshly_created_self_signed_certificate(sandbox: Sandbox) -> None:
    # REQ-DEL-004
    result = sandbox.run("deploy.sh", DOMAIN, "--self-signed")
    assert result.code == 0, result.output
    assert "сертификат: самоподписанный" in result.output.lower()


def test_deploy_banner_names_the_certificate_directory(sandbox: Sandbox) -> None:
    # REQ-DEL-004
    sandbox.put_certificates()
    result = sandbox.run("deploy.sh", DOMAIN)
    assert f"сертификат из deploy/certs/{DOMAIN}" in result.output.lower()
