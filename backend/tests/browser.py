"""Тестовый «браузер»: ходит по страницам кабинета так же, как человек, и хранит cookie."""

import re

from fastapi.testclient import TestClient
from httpx import Response
from world import PASSWORD, World

from app.api.application import WebModule, create_app
from app.application.offers import need_bounds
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


def make_client(
    world: World, *, cookie_secure: bool = False, raise_server_exceptions: bool = True
) -> TestClient:
    deps = WebDeps(
        rt=world.rt,
        templates=make_templates(),
        bounds=need_bounds(world.rt.products),
        cookie_secure=cookie_secure,
    )
    app = create_app(FakeProbe(), WebModule(deps=deps))
    return TestClient(app, follow_redirects=False, raise_server_exceptions=raise_server_exceptions)


class Browser:
    def __init__(
        self, world: World, *, cookie_secure: bool = False, raise_server_exceptions: bool = True
    ) -> None:
        self.world = world
        self.client = make_client(
            world, cookie_secure=cookie_secure, raise_server_exceptions=raise_server_exceptions
        )

    def csrf(self, path: str) -> str:
        found = CSRF_PATTERN.search(self.client.get(path).text)
        assert found is not None, f"на странице {path} нет защитного токена"
        return found.group(1)

    def register(self, email: str = "anna@example.ru", consent: str = "on") -> Response:
        token = self._form_token("/register")
        response: Response = self.client.post(
            "/register",
            data={
                "form_token": token,
                "email": email,
                "password": PASSWORD,
                "last_name": "Иванова",
                "first_name": "Анна",
                "patronymic": "Сергеевна",
                "phone": "+7 900 000-00-00",
                "consent": consent,
            },
        )
        return response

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
