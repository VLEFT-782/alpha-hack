"""Тестовый «браузер»: ходит по страницам кабинета так же, как человек, и хранит cookie."""

import re

from fastapi.testclient import TestClient
from httpx import Response
from world import PASSWORD, World

from app.api.application import WebModule, create_app
from app.application.offers import need_bounds
from app.domain.base import value_object
from app.web.deps import WebDeps
from app.web.render import make_templates

CSRF_PATTERN = re.compile(r'name="csrf" value="([^"]+)"')
FORM_TOKEN_PATTERN = re.compile(r'name="form_token" value="([^"]+)"')
LOCATION = "location"


class FakeProbe:
    def is_ready(self) -> bool:
        return True

    def close(self) -> None:
        return None


DEFAULT_PEER = "testclient"
PEER_PORT = 50000


@value_object
class Edge:
    """Приложение за прокси (docs/features/deployment/spec.md): настройки и адрес соединения.

    `trusted_proxies` это значение переменной `TRUSTED_PROXIES` как строка, `registration_open`
    значение `REGISTRATION_OPEN`, `peer` адрес, с которого пришло соединение.
    """

    trusted_proxies: str | None = None
    registration_open: bool = True
    peer: str = DEFAULT_PEER


def _deps(world: World, *, cookie_secure: bool, edge: Edge | None) -> WebDeps:
    if edge is None:
        return WebDeps(
            rt=world.rt,
            templates=make_templates(),
            bounds=need_bounds(world.rt.products),
            cookie_secure=cookie_secure,
        )
    # Импорт здесь: пока настройка не реализована, остальные тесты не должны ломаться.
    from app.settings import parse_trusted_proxies  # noqa: PLC0415

    return WebDeps(
        rt=world.rt,
        templates=make_templates(),
        bounds=need_bounds(world.rt.products),
        cookie_secure=cookie_secure,
        trusted_proxies=parse_trusted_proxies(edge.trusted_proxies),
        registration_open=edge.registration_open,
    )


def make_client(
    world: World,
    *,
    cookie_secure: bool = False,
    raise_server_exceptions: bool = True,
    edge: Edge | None = None,
) -> TestClient:
    deps = _deps(world, cookie_secure=cookie_secure, edge=edge)
    app = create_app(FakeProbe(), WebModule(deps=deps))
    peer = DEFAULT_PEER if edge is None else edge.peer
    return TestClient(
        app,
        client=(peer, PEER_PORT),
        follow_redirects=False,
        raise_server_exceptions=raise_server_exceptions,
    )


def registration_form(
    token: str, *, email: str = "anna@example.ru", consent: str = "on"
) -> dict[str, str]:
    return {
        "form_token": token,
        "email": email,
        "password": PASSWORD,
        "last_name": "Иванова",
        "first_name": "Анна",
        "patronymic": "Сергеевна",
        "phone": "+7 900 000-00-00",
        "consent": consent,
    }


class Browser:
    def __init__(
        self,
        world: World,
        *,
        cookie_secure: bool = False,
        raise_server_exceptions: bool = True,
        edge: Edge | None = None,
    ) -> None:
        self.world = world
        self.client = make_client(
            world,
            cookie_secure=cookie_secure,
            raise_server_exceptions=raise_server_exceptions,
            edge=edge,
        )

    def csrf(self, path: str) -> str:
        found = CSRF_PATTERN.search(self.client.get(path).text)
        assert found is not None, f"на странице {path} нет защитного токена"
        return found.group(1)

    def register(self, email: str = "anna@example.ru", consent: str = "on") -> Response:
        token = self._form_token("/register")
        response: Response = self.client.post(
            "/register", data=registration_form(token, email=email, consent=consent)
        )
        return response

    def form_token(self, path: str) -> str:
        """Токен формы со страницы `path`; cookie с парным токеном остаётся у клиента."""
        return self._form_token(path)

    def login(self, email: str = "anna@example.ru", password: str = PASSWORD) -> Response:
        token = self._form_token("/login")
        data = {"form_token": token, "email": email, "password": password}
        response: Response = self.client.post("/login", data=data)
        return response

    def _form_token(self, path: str) -> str:
        found = FORM_TOKEN_PATTERN.search(self.client.get(path).text)
        assert found is not None, f"на странице {path} нет токена формы"
        return found.group(1)

    def post(self, path: str, page: str, **data: str) -> Response:
        """Отправляет форму со страницы `page`, подставляя её защитный токен."""
        response: Response = self.client.post(path, data={"csrf": self.csrf(page), **data})
        return response

    def location(self, response: Response) -> str:
        return response.headers[LOCATION]
