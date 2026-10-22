from types import MappingProxyType

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.web import (
    application_routes,
    auth_routes,
    bank_routes,
    company_routes,
    offer_routes,
    support_routes,
)
from app.web.deps import LoginRequired, WebDeps, WrongSection
from app.web.render import STATIC_DIR, page_context, render

HX_REQUEST = "HX-Request"
API_PREFIX = "/api/"
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
}
ERROR_TITLES = MappingProxyType(
    {
        status.HTTP_403_FORBIDDEN: "Действие недоступно",
        status.HTTP_404_NOT_FOUND: "Не найдено",
        status.HTTP_413_CONTENT_TOO_LARGE: "Слишком большой файл",
    }
)
MAX_BODY_BYTES = 11 * 1024 * 1024


def _login_required(request: Request, _error: Exception) -> Response:
    if request.headers.get(HX_REQUEST):
        return Response(status_code=status.HTTP_200_OK, headers={"HX-Redirect": "/login"})
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


def _wrong_section(request: Request, error: Exception) -> Response:
    target = error.target if isinstance(error, WrongSection) else "/"
    if request.headers.get(HX_REQUEST):
        return Response(status_code=status.HTTP_200_OK, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=status.HTTP_303_SEE_OTHER)


def _http_error(request: Request, error: Exception) -> Response:
    if not isinstance(error, HTTPException):
        raise error
    if request.url.path.startswith(API_PREFIX):
        return JSONResponse({"detail": error.detail}, error.status_code, headers=error.headers)
    deps = request.app.state.web
    title = ERROR_TITLES.get(error.status_code, "Что-то пошло не так")
    context = page_context(None, title=title, message=str(error.detail))
    page: HTMLResponse = render(deps, request, "error.html", context, error.status_code)
    return page


async def _security_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        # Тело больше разрешённого не принимается вовсе: файл до 10 МиБ плюс поля формы.
        return PlainTextResponse("Файл больше 10 МиБ", status.HTTP_413_CONTENT_TOO_LARGE)
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


def mount_web(app: FastAPI, deps: WebDeps) -> None:
    """Подключает страницы кабинета к приложению."""
    app.state.web = deps
    app.add_middleware(BaseHTTPMiddleware, dispatch=_security_headers)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(auth_routes.router)
    app.include_router(company_routes.router)
    app.include_router(offer_routes.router)
    app.include_router(application_routes.router)
    app.include_router(support_routes.router)
    app.include_router(bank_routes.router)
    app.add_exception_handler(LoginRequired, _login_required)
    app.add_exception_handler(WrongSection, _wrong_section)
    app.add_exception_handler(HTTPException, _http_error)
