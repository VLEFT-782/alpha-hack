from types import MappingProxyType

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import Scope

from app.application.accounts import AuthContext, find_auth
from app.domain.base import InvariantError
from app.observability.http import REQUEST_ID_HEADER, request_id_of
from app.web import (
    application_routes,
    auth_routes,
    bank_routes,
    company_routes,
    offer_routes,
    policy_routes,
    support_routes,
    system_routes,
)
from app.web.deps import COOKIE_NAME, LoginRequired, WebDeps, WrongSection
from app.web.render import STATIC_DIR, page_context, render

HX_REQUEST = "HX-Request"
API_PREFIX = "/api/"
CSP = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self'",
        "connect-src 'self' blob:",
        "object-src 'none'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    )
)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": CSP,
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
HSTS = "max-age=31536000; includeSubDomains"
NO_STORE = "no-store"
STATIC_PREFIX = "/static/"
ERROR_TITLES = MappingProxyType(
    {
        status.HTTP_403_FORBIDDEN: "Действие недоступно",
        status.HTTP_404_NOT_FOUND: "Не найдено",
        status.HTTP_413_CONTENT_TOO_LARGE: "Слишком большой файл",
        status.HTTP_429_TOO_MANY_REQUESTS: "Слишком часто",
    }
)
MAX_BODY_BYTES = 11 * 1024 * 1024
STATIC_CACHE = "public, max-age=86400"
STATIC_CACHE_VERSIONED = "public, max-age=31536000, immutable"


def _login_required(request: Request, _error: Exception) -> Response:
    if request.headers.get(HX_REQUEST):
        return Response(status_code=status.HTTP_200_OK, headers={"HX-Redirect": "/login"})
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


def _wrong_section(request: Request, error: Exception) -> Response:
    target = error.target if isinstance(error, WrongSection) else "/"
    if request.headers.get(HX_REQUEST):
        return Response(status_code=status.HTTP_200_OK, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER)


REGISTRATION_CLOSED = "Регистрация закрыта."
REGISTRATION_PATHS = ("/register", "/api/v1/auth/register")


def _registration_closed(request: Request) -> Response:
    if request.url.path.startswith(API_PREFIX):
        return JSONResponse({"detail": REGISTRATION_CLOSED}, status.HTTP_403_FORBIDDEN)
    deps = request.app.state.web
    page: HTMLResponse = render(
        deps,
        request,
        "registration_closed.html",
        page_context(_known_user(request, deps)),
        status.HTTP_403_FORBIDDEN,
    )
    return page


def _error_page(request: Request, title: str, message: str, code: int) -> HTMLResponse:
    deps = request.app.state.web
    context = page_context(_known_user(request, deps), title=title, message=message)
    page: HTMLResponse = render(deps, request, "error.html", context, code)
    return page


def _invalid_data(request: Request, error: Exception) -> Response:
    """Данные не прошли проверку предметной области: API отвечает 422, страница — 400 с выходом."""
    if request.url.path.startswith(API_PREFIX):
        return JSONResponse({"detail": str(error)}, status.HTTP_422_UNPROCESSABLE_CONTENT)
    return _error_page(
        request, "Данные не прошли проверку", str(error), status.HTTP_400_BAD_REQUEST
    )


def _http_error(request: Request, error: Exception) -> Response:
    if not isinstance(error, HTTPException):
        raise error
    if request.url.path.startswith(API_PREFIX):
        return JSONResponse({"detail": error.detail}, error.status_code, headers=error.headers)
    title = ERROR_TITLES.get(error.status_code, "Что-то пошло не так")
    page = _error_page(request, title, str(error.detail), error.status_code)
    for name, value in (error.headers or {}).items():
        page.headers[name] = value
    return page


UNEXPECTED_MESSAGE = (
    "Мы уже знаем об ошибке. Ваши данные сохранены: всё, что вы успели отправить, на месте. "
    "Попробуйте обновить страницу или вернуться на главную."
)


def _known_user(request: Request, deps: WebDeps) -> AuthContext | None:
    """Кто открыл страницу, если это можно выяснить: для ссылки в поддержку на странице ошибки."""
    token = request.cookies.get(COOKIE_NAME)
    try:
        return find_auth(deps.rt, token) if token else None
    except Exception:  # noqa: BLE001 — сбой базы не должен ломать страницу ошибки
        return None


def _unexpected_error(request: Request, _error: Exception) -> Response:
    """Непредвиденная ошибка: страница с номером запроса, без сведений об исключении."""
    request_id = request_id_of(request)
    headers = {REQUEST_ID_HEADER: request_id}
    if request.url.path.startswith(API_PREFIX) or not hasattr(request.app.state, "web"):
        body = {"detail": "Внутренняя ошибка сервера", "request_id": request_id}
        return JSONResponse(body, status.HTTP_500_INTERNAL_SERVER_ERROR, headers)
    deps = request.app.state.web
    context = page_context(
        _known_user(request, deps),
        title="Что-то пошло не так",
        message=UNEXPECTED_MESSAGE,
        request_id=request_id,
    )
    page: HTMLResponse = render(
        deps, request, "error.html", context, status.HTTP_500_INTERNAL_SERVER_ERROR
    )
    page.headers[REQUEST_ID_HEADER] = request_id
    return page


async def _security_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        # Тело больше разрешённого не принимается вовсе: файл до 10 МиБ плюс поля формы.
        if request.url.path.startswith(API_PREFIX):
            return PlainTextResponse("Файл больше 10 МиБ", status.HTTP_413_CONTENT_TOO_LARGE)
        return _error_page(
            request,
            ERROR_TITLES[status.HTTP_413_CONTENT_TOO_LARGE],
            "Файл больше 10 МиБ. Уменьшите его или пришлите частями.",
            status.HTTP_413_CONTENT_TOO_LARGE,
        )
    web: WebDeps = request.app.state.web
    # Раньше разбора формы и тела: битое тело закрытой регистрации тоже получает 403.
    closed = not web.registration_open and request.url.path in REGISTRATION_PATHS
    response = _registration_closed(request) if closed else await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    # Страницы и ответы API с личными данными не кешируются; у статики свой заголовок.
    if not request.url.path.startswith(STATIC_PREFIX):
        response.headers.setdefault("Cache-Control", NO_STORE)
    if request.app.state.web.cookie_secure:
        response.headers.setdefault("Strict-Transport-Security", HSTS)
    return response


class CachedStatic(StaticFiles):
    """Статика с кеш-заголовками: файл с меткой версии (?v=) не меняется, остальное живёт сутки."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == status.HTTP_200_OK:
            versioned = b"v=" in scope.get("query_string", b"")
            response.headers["Cache-Control"] = (
                STATIC_CACHE_VERSIONED if versioned else STATIC_CACHE
            )
        return response


def mount_web(app: FastAPI, deps: WebDeps) -> None:
    """Подключает страницы кабинета к приложению."""
    app.state.web = deps
    app.add_middleware(BaseHTTPMiddleware, dispatch=_security_headers)
    app.mount("/static", CachedStatic(directory=STATIC_DIR), name="static")
    app.include_router(auth_routes.router)
    app.include_router(company_routes.router)
    app.include_router(offer_routes.router)
    app.include_router(application_routes.router)
    app.include_router(system_routes.router)
    app.include_router(support_routes.router)
    app.include_router(bank_routes.router)
    app.include_router(policy_routes.router)
    app.add_exception_handler(LoginRequired, _login_required)
    app.add_exception_handler(WrongSection, _wrong_section)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(InvariantError, _invalid_data)
    app.add_exception_handler(Exception, _unexpected_error)
