import hmac
from types import MappingProxyType
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.templating import Jinja2Templates

from app.application.accounts import AuthContext, find_auth
from app.application.offers import NeedBounds
from app.application.runtime import Runtime
from app.application.throttle import Limited, seconds_to_wait
from app.domain.base import value_object
from app.domain.dossier import User, UserRole
from app.settings import TrustedProxies

COOKIE_NAME = "session"
FORM_TOKEN_COOKIE = "form_token"  # noqa: S105 — имя cookie, не секрет


@value_object
class WebDeps:
    """Всё, что нужно страницам: сценарии, шаблоны, границы ползунков."""

    rt: Runtime
    templates: Jinja2Templates
    bounds: NeedBounds
    cookie_secure: bool = False
    trusted_proxies: TrustedProxies = TrustedProxies()
    registration_open: bool = True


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
    if auth.user.role is UserRole.SUPPORT and deps.rt.presence is not None:
        deps.rt.presence.touch(auth.user.id, deps.rt.clock.now())
    return auth


Auth = Annotated[AuthContext, Depends(require_auth)]

HOME_BY_ROLE = MappingProxyType(
    {
        UserRole.CLIENT: "/cabinet",
        UserRole.CREDIT_OFFICER: "/bank/applications",
        UserRole.RISK_MANAGER: "/bank/policy",
        UserRole.SUPPORT: "/bank/support",
    }
)


def home_of(user: User) -> str:
    """Стартовая страница роли: клиент в кабинете, сотрудники на своих рабочих местах."""
    return HOME_BY_ROLE[user.role]


class WrongSection(Exception):  # noqa: N818 — не ошибка, а сигнал перехода в свой раздел
    """Сотрудник открыл раздел клиента: отправляем его на рабочее место."""

    def __init__(self, target: str) -> None:
        super().__init__(target)
        self.target = target


def require_client(auth: Auth) -> AuthContext:
    if auth.user.is_staff:
        raise WrongSection(home_of(auth.user))
    return auth


def _require_role(auth: AuthContext, role: UserRole) -> AuthContext:
    if auth.user.role is not role:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел доступен только сотрудникам банка")
    return auth


def require_officer(auth: Auth) -> AuthContext:
    return _require_role(auth, UserRole.CREDIT_OFFICER)


def require_support(auth: Auth) -> AuthContext:
    return _require_role(auth, UserRole.SUPPORT)


ClientAuth = Annotated[AuthContext, Depends(require_client)]
OfficerAuth = Annotated[AuthContext, Depends(require_officer)]
SupportAuth = Annotated[AuthContext, Depends(require_support)]


def _same(known: str, given: str) -> bool:
    """Сравнение токенов за постоянное время; не-ASCII в присланном значении не роняет сервер."""
    return hmac.compare_digest(known.encode(), given.encode())


def check_csrf(auth: AuthContext, token: str) -> None:
    """Форма должна нести токен текущей сессии: иначе запрос подделан или устарел."""
    if not _same(auth.session.csrf_token, token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Страница устарела, обновите её")


def check_form_token(request: Request, token: str) -> None:
    """Защита форм входа и регистрации: токен из формы совпадает с токеном в cookie."""
    cookie = request.cookies.get(FORM_TOKEN_COOKIE, "")
    if not cookie or not _same(cookie, token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Страница устарела, обновите её")


LIMIT_TEXT = "Слишком часто, попробуйте через минуту."


def enforce_rate(rt: Runtime, user: User, action: Limited) -> None:
    """Если лимит действия исчерпан, прерывает запрос ответом 429 с `Retry-After`."""
    refuse_after(seconds_to_wait(rt, user, action))


def refuse_after(wait: int | None) -> None:
    """Ответ 429 с `Retry-After`, если нужно подождать."""
    if wait is not None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            LIMIT_TEXT,
            headers={"Retry-After": str(wait)},
        )
