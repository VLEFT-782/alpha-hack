"""Интерактивная документация API на /docs (docs/features/api-docs/spec.md, ADR-0030).

REQ-DOC-002, REQ-DOC-003, REQ-QLT-008, REQ-CON-003. Проверяются страница, файлы Swagger UI,
файл инициализации, политика CSP и конфигурация nginx. Без сети и без браузера: проверка
в браузере (список вызовов без ошибок консоли) ручная, по спецификации.
"""

import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import pytest
from browser import make_client
from fastapi.testclient import TestClient
from test_deployment import ROOT, Block, blocks, directives, http_server, https_server
from world import World

DOCS = "/docs"
BUNDLE_URL = "/static/vendor/swagger-ui/swagger-ui-bundle.js"
CSS_URL = "/static/vendor/swagger-ui/swagger-ui.css"
INIT_URL = "/static/docs-init.js"
OPENAPI_URL = "/openapi.json"

STATIC_DIR = ROOT / "backend" / "src" / "app" / "web" / "static"
VENDOR_DIR = STATIC_DIR / "vendor" / "swagger-ui"
NOTICES = ROOT / "THIRD_PARTY_NOTICES"

BUNDLE_SHA256 = "050bc415ee7048dcd881682678f720264e7da5e373f7461d7c58c755305255f7"
CSS_SHA256 = "1ac324f7dcd27e4b9386b4bd6421271ec147e922a22c05ba24b11515e9aa6321"
LIBRARY_VERSION = "5.33.1"

JAVASCRIPT_TYPES = ("text/javascript", "application/javascript")
# Пространства имён XML не загружаются браузером, это не обращения к чужим сайтам.
NAMESPACE_HOSTS = {"www.w3.org"}
URL_PATTERN = re.compile(r"""(?:https?:)?//[^\s"'<>)]+""", re.IGNORECASE)
LOCAL_SOURCES = {"'self'", "'none'", "blob:", "data:"}


def anonymous_client() -> TestClient:
    return make_client(World())


def docs_page(client: TestClient | None = None) -> str:
    response = (client or anonymous_client()).get(DOCS)
    assert response.status_code == 200, f"GET {DOCS} вернул {response.status_code}"
    return str(response.text)


class PageScan(HTMLParser):
    """Собирает адреса ресурсов страницы, инлайн-скрипты и обработчики событий."""

    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[str] = []
        self.inline_scripts = 0
        self.stylesheets: list[str] = []
        self.references: list[str] = []
        self.event_handlers: list[str] = []
        self._inline_open = False
        self._inline_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        for name, value in values.items():
            if name.startswith("on"):
                self.event_handlers.append(f"{tag}[{name}]")
            if name in {"src", "href", "action", "data", "poster", "srcset", "formaction"}:
                self.references.append(value)
        if tag == "script":
            if "src" in values:
                self.scripts.append(values["src"])
            else:
                self._inline_open = True
                self._inline_text = []
        if tag == "link" and "stylesheet" in values.get("rel", "").lower():
            self.stylesheets.append(values.get("href", ""))

    def handle_data(self, data: str) -> None:
        if self._inline_open:
            self._inline_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._inline_open:
            self._inline_open = False
            self.inline_scripts += 1


def scan(html: str) -> PageScan:
    parser = PageScan()
    parser.feed(html)
    parser.close()
    return parser


def foreign_urls(text: str) -> list[str]:
    """Адреса `http://`, `https://` и `//host` на чужие сайты, кроме пространств имён XML."""
    found = []
    for match in URL_PATTERN.finditer(text):
        url = match.group(0)
        host = urlparse(url if not url.startswith("//") else "https:" + url).hostname or ""
        if host not in NAMESPACE_HOSTS:
            found.append(url)
    return found


def policy_directives(policy: str) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for part in policy.split(";"):
        words = part.split()
        if words:
            result[words[0].lower()] = words[1:]
    return result


def sha256(path: Path) -> str:
    assert path.is_file(), f"нет файла {path.relative_to(ROOT)}"
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# Критерий 1: GET /docs без входа
# ---------------------------------------------------------------------------


def test_docs_page_opens_without_login_as_html() -> None:
    # REQ-DOC-003: успех, вход не нужен, редиректа на /login нет
    response = anonymous_client().get(DOCS)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "swagger-ui" in response.text.lower()


def test_docs_page_links_only_to_its_own_library_files() -> None:
    # REQ-DOC-003, REQ-CON-003: три ресурса с этого же сервера
    page = scan(docs_page())
    assert BUNDLE_URL in page.scripts
    assert INIT_URL in page.scripts
    assert CSS_URL in page.stylesheets


def test_docs_page_scripts_load_in_order_library_before_init() -> None:
    # REQ-DOC-003: инициализация обращается к SwaggerUIBundle, значит идёт после библиотеки
    scripts = scan(docs_page()).scripts
    assert scripts.index(BUNDLE_URL) < scripts.index(INIT_URL)


def test_docs_page_has_no_foreign_urls() -> None:
    # REQ-CON-003: страница работает без интернета; ни одного http(s):// на чужой сайт
    html = docs_page()
    assert foreign_urls(html) == []
    page = scan(html)
    for reference in [*page.scripts, *page.stylesheets, *page.references]:
        assert not reference.lower().startswith(("http:", "https:", "//")), reference


def test_docs_page_references_are_local_paths() -> None:
    # REQ-CON-003: каждая ссылка src/href либо абсолютный путь этого сервера, либо якорь
    page = scan(docs_page())
    assert page.references, "в странице нет ни одной ссылки на ресурсы"
    for reference in page.references:
        assert reference.startswith(("/", "#")), reference


def test_docs_page_has_no_inline_scripts_or_event_handlers() -> None:
    # REQ-CON-003: CSP запрещает инлайн-скрипты, инициализация вынесена в docs-init.js
    html = docs_page()
    page = scan(html)
    assert page.inline_scripts == 0
    assert page.event_handlers == []
    assert "javascript:" not in html.lower()


def test_docs_page_is_available_only_by_get() -> None:
    # REQ-DOC-003: отказ на запись; пустая реализация даёт 404, а не 405
    client = anonymous_client()
    assert client.get(DOCS).status_code == 200
    assert client.post(DOCS).status_code in {403, 405}
    assert client.delete(DOCS).status_code in {403, 405}


# ---------------------------------------------------------------------------
# Критерий 2: файлы библиотеки и docs-init.js, типы и контрольные суммы
# ---------------------------------------------------------------------------


def test_library_script_is_served_as_javascript() -> None:
    # REQ-DOC-003
    response = anonymous_client().get(BUNDLE_URL)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(JAVASCRIPT_TYPES)
    assert response.content == (VENDOR_DIR / "swagger-ui-bundle.js").read_bytes()


def test_library_stylesheet_is_served_as_css() -> None:
    # REQ-DOC-003
    response = anonymous_client().get(CSS_URL)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")
    assert response.content == (VENDOR_DIR / "swagger-ui.css").read_bytes()


def test_init_script_is_served_as_javascript() -> None:
    # REQ-DOC-003: файл лежит в static/docs-init.js
    response = anonymous_client().get(INIT_URL)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(JAVASCRIPT_TYPES)
    assert (STATIC_DIR / "docs-init.js").is_file()


def test_unknown_file_next_to_the_library_is_not_found() -> None:
    # REQ-DOC-003: отказ; отдаётся только то, что лежит в каталоге
    client = anonymous_client()
    assert client.get("/static/vendor/swagger-ui/no-such-file.js").status_code == 404
    assert client.get("/static/vendor/swagger-ui/../../app.py").status_code == 404


def test_library_files_match_checksums_from_the_decision() -> None:
    # REQ-CON-003: файлы библиотеки лежат без правок
    assert sha256(VENDOR_DIR / "swagger-ui-bundle.js") == BUNDLE_SHA256
    assert sha256(VENDOR_DIR / "swagger-ui.css") == CSS_SHA256


def test_library_files_served_have_the_checksums_listed_in_third_party_notices() -> None:
    # REQ-CON-003: суммы из THIRD_PARTY_NOTICES равны суммам отданных сервером файлов
    notices = NOTICES.read_text(encoding="utf-8").lower()
    client = anonymous_client()
    for url in (BUNDLE_URL, CSS_URL):
        response = client.get(url)
        assert response.status_code == 200, url
        digest = hashlib.sha256(response.content).hexdigest()
        assert digest in notices, f"сумма {digest} файла {url} не записана в THIRD_PARTY_NOTICES"


@pytest.mark.parametrize("digest", [BUNDLE_SHA256, CSS_SHA256])
def test_third_party_notices_contain_expected_checksum(digest: str) -> None:
    # REQ-CON-003
    assert digest in NOTICES.read_text(encoding="utf-8").lower()


def test_third_party_notices_describe_the_library() -> None:
    # REQ-CON-003: имя пакета, версия и лицензия записаны
    text = NOTICES.read_text(encoding="utf-8")
    assert "swagger-ui-dist" in text
    assert LIBRARY_VERSION in text
    assert "Apache-2.0" in text


def test_library_licence_and_notice_lie_next_to_the_files() -> None:
    # REQ-CON-003: лицензия Apache-2.0 требует сопроводить файлы текстом лицензии
    assert "Apache License" in (VENDOR_DIR / "LICENSE").read_text(encoding="utf-8")
    assert (VENDOR_DIR / "NOTICE").is_file()


# ---------------------------------------------------------------------------
# Критерий 3: docs-init.js
# ---------------------------------------------------------------------------


def init_script() -> str:
    response = anonymous_client().get(INIT_URL)
    assert response.status_code == 200, f"GET {INIT_URL} вернул {response.status_code}"
    return str(response.text)


def test_init_script_reads_the_contract_from_the_same_server() -> None:
    # REQ-DOC-003: адрес контракта относительный, без чужого хоста
    script = init_script()
    assert "/openapi.json" in script
    assert "SwaggerUIBundle" in script
    assert foreign_urls(script) == []


def test_init_script_enables_persistent_authorization() -> None:
    # REQ-DOC-003: токен запоминается между запросами «Try it out»
    script = init_script()
    assert re.search(r"persistAuthorization\s*:\s*true\b", script)
    assert not re.search(r"persistAuthorization\s*:\s*false\b", script)


def test_init_script_disables_schema_validator_on_swagger_io() -> None:
    # REQ-CON-003: без validatorUrl: null Swagger UI ходит на validator.swagger.io
    script = init_script()
    assert re.search(r"validatorUrl\s*:\s*null\b", script)
    assert "swagger.io" not in script.lower()
    assert foreign_urls(script) == []


def test_init_script_does_not_need_eval() -> None:
    # REQ-CON-003: политика без unsafe-eval, значит eval и new Function недопустимы
    script = init_script()
    assert not re.search(r"\beval\s*\(|new\s+Function\s*\(", script)


# ---------------------------------------------------------------------------
# Критерий 4: /redoc и /openapi.json
# ---------------------------------------------------------------------------


def test_redoc_stays_unavailable() -> None:
    # REQ-DOC-003: один способ чтения вместо двух
    client = anonymous_client()
    assert client.get("/redoc").status_code == 404
    assert client.get("/redoc/").status_code == 404


def test_openapi_contract_is_open_and_does_not_describe_the_docs_page() -> None:
    # REQ-QLT-008: страница документации не попадает в контракт (сравнение со снимком в test_health)
    response = anonymous_client().get(OPENAPI_URL)
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert DOCS not in paths
    assert "/redoc" not in paths
    assert not [path for path in paths if path.startswith("/static")]
    assert OPENAPI_URL not in paths


def test_contract_offers_bearer_scheme_for_the_authorize_button() -> None:
    # REQ-DOC-003: кнопка Authorize принимает токен по схеме HTTPBearer из контракта
    response = anonymous_client().get(OPENAPI_URL)
    schemes = response.json()["components"]["securitySchemes"]
    assert schemes["HTTPBearer"]["type"] == "http"
    assert schemes["HTTPBearer"]["scheme"] == "bearer"


# ---------------------------------------------------------------------------
# Критерий 5: Content-Security-Policy ответа /docs
# ---------------------------------------------------------------------------


def docs_policy() -> str:
    response = anonymous_client().get(DOCS)
    assert response.status_code == 200, f"GET {DOCS} вернул {response.status_code}"
    return str(response.headers["content-security-policy"])


def test_docs_policy_has_no_unsafe_eval() -> None:
    # REQ-CON-003
    assert "unsafe-eval" not in docs_policy()


def test_docs_policy_script_source_is_own_server_only() -> None:
    # REQ-CON-003: скрипты только свои, без unsafe-inline
    directives = policy_directives(docs_policy())
    assert directives["script-src"] == ["'self'"]
    assert "'unsafe-inline'" not in directives["script-src"]


def test_docs_policy_has_no_external_sources() -> None:
    # REQ-CON-003: во всех директивах только свои источники, blob: и data:
    for name, sources in policy_directives(docs_policy()).items():
        if name == "frame-ancestors":
            continue
        for source in sources:
            allowed = source in LOCAL_SOURCES or (
                source == "'unsafe-inline'" and name == "style-src"
            )
            assert allowed, (name, source)


def test_docs_policy_is_not_weaker_than_policy_of_other_pages() -> None:
    # REQ-CON-003: политика не ослаблена ради /docs
    client = anonymous_client()
    login = client.get("/login")
    docs = client.get(DOCS)
    assert docs.status_code == 200
    assert policy_directives(docs.headers["content-security-policy"]) == policy_directives(
        login.headers["content-security-policy"]
    )


# ---------------------------------------------------------------------------
# Критерий 6: конфигурация nginx не закрывает /docs
# ---------------------------------------------------------------------------

OPEN_PATHS = (DOCS, OPENAPI_URL, INIT_URL, BUNDLE_URL, CSS_URL)
BLOCKING = re.compile(r"^(return\s+(4|5)\d\d\b|deny\b)")


def location_matches(head: str, path: str) -> bool:
    """Выбор блока `location` по строке заголовка и пути запроса (достаточный для проверки)."""
    parts = head.split()[1:]
    if len(parts) == 1:
        return path.startswith(parts[0])
    modifier, pattern = parts[0], parts[1]
    if modifier == "=":
        return path == pattern
    if modifier == "^~":
        return path.startswith(pattern)
    flags = re.IGNORECASE if modifier == "~*" else 0
    return re.search(pattern, path, flags) is not None


def all_locations() -> list[Block]:
    found: list[Block] = []
    for server in (https_server(), http_server()):
        found.extend(block for block in blocks(server.body) if block.head.startswith("location"))
    return found


def blocking_directives(location: Block) -> list[str]:
    return [item for item in directives(location.body) if BLOCKING.match(item)]


@pytest.mark.parametrize("path", OPEN_PATHS)
def test_nginx_does_not_close_documentation_paths(path: str) -> None:
    # REQ-DOC-003: за nginx страница работает так же; ни return 4xx/5xx, ни deny для этих путей
    for location in all_locations():
        if location_matches(location.head, path):
            assert blocking_directives(location) == [], (path, location.head)


def test_nginx_closes_internal_paths_so_the_check_is_meaningful() -> None:
    # REQ-DOC-003: те же правила разбора видят закрытые /metrics и /status (отказ работает)
    closed = [location.head for location in all_locations() if blocking_directives(location)]
    assert "location = /metrics" in closed
    assert "location = /status" in closed
    assert not any(location_matches(head, DOCS) for head in closed)


def test_nginx_proxies_documentation_paths_to_the_application() -> None:
    # REQ-DOC-003: HTTPS-сервер отдаёт /docs приложению через общий proxy_pass
    matching = [
        location
        for location in blocks(https_server().body)
        if location.head.startswith("location") and location_matches(location.head, DOCS)
    ]
    assert matching
    assert any(
        item.startswith("proxy_pass") for location in matching for item in directives(location.body)
    )
