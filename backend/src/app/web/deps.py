import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.templating import Jinja2Templates

from app.application.accounts import AuthContext, find_auth
from app.application.offers import NeedBounds
from app.application.runtime import Runtime
from app.domain.base import value_object
from app.domain.dossier import User, UserRole

COOKIE_NAME = "session"
FORM_TOKEN_COOKIE = "form_token"  # noqa: S105 — имя cookie, не секрет


@value_object
class WebDeps:
    """Всё, что нужно страницам: сценарии, шаблоны, границы ползунков."""

    rt: Runtime
    templates: Jinja2Templates
    bounds: NeedBounds
    cookie_secure: bool = False


class LoginRequired(Exception):  # noqa: N818 — не ошибка, а сигнал перехода на страницу входа
    """Страница требует входа."""


def get_deps(request: Request) -> WebDeps:
    deps = request.app.state.web
    if not isinstance(deps, WebDeps):
        raise TypeError("Веб-часть не подключена к приложению")
    return deps


Deps = Annotated[WebDeps, Depends(get_deps)]


def require_auth(request: Request, deps: Deps) -> AuthContext:
    token = request.cookies.get(COOKIE_NAME)
    auth = find_auth(deps.rt, token) if token else None
    if auth is None:
        raise LoginRequired
    path = request.url.path
    if auth.user.role is UserRole.CLIENT and (path == "/support" or path.startswith("/support/")):
        return auth
    if auth.user.role is UserRole.CLIENT and (
        path.startswith(("/cabinet/", "/applications/", "/companies/"))
        or path in {"/cabinet", "/applications", "/companies", "/logout"}
    ):
        return auth
    if auth.user.role is UserRole.CREDIT_OFFICER and (
        path.startswith("/staff/credit/") or path in {"/staff/credit", "/logout"}
    ):
        return auth
    if auth.user.role is UserRole.SUPPORT_AGENT and (
        path.startswith(("/staff/support/", "/support/attachments/"))
        or path in {"/staff/support", "/logout"}
    ):
        return auth
    raise HTTPException(status.HTTP_404_NOT_FOUND, "Раздел не найден")


Auth = Annotated[AuthContext, Depends(require_auth)]


def home_for_user(user: User) -> str:
    match user.role:
        case UserRole.CLIENT:
            return "/cabinet"
        case UserRole.CREDIT_OFFICER:
            return "/staff/credit"
        case UserRole.SUPPORT_AGENT:
            return "/staff/support"


def check_csrf(auth: AuthContext, token: str) -> None:
    """Форма должна нести токен текущей сессии: иначе запрос подделан или устарел."""
    if not hmac.compare_digest(auth.session.csrf_token, token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Страница устарела, обновите её")


def check_form_token(request: Request, token: str) -> None:
    """Защита форм входа и регистрации: токен из формы совпадает с токеном в cookie."""
    cookie = request.cookies.get(FORM_TOKEN_COOKIE, "")
    if not cookie or not hmac.compare_digest(cookie, token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Страница устарела, обновите её")
