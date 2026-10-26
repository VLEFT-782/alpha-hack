"""Ограничение частоты запросов на весь сервер (docs/features/rate-limits/spec.md).

Строгие пределы у входа, регистрации, запросов по ИНН и загрузки выписки, общий потолок на всё
остальное. Ключ это адрес из соединения. Заголовку `X-Forwarded-For` верим только от доверенного
прокси (`TRUSTED_PROXIES`, docs/features/deployment/spec.md): тогда ключ это самый правый
элемент заголовка, который прокси записал по адресу соединения; левые элементы подделывает клиент.
"""

import ipaddress
import re
from collections.abc import Awaitable, Callable
from html import escape
from typing import Final

from fastapi import Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse

from app.application.runtime import Runtime
from app.domain.base import value_object
from app.domain.system import OpsConfig
from app.settings import TrustedProxies

LIMIT_TEXT: Final = "Слишком часто, попробуйте через минуту."
EXEMPT_PREFIXES: Final = ("/static/", "/health", "/ready", "/metrics", "/status")
API_PREFIX: Final = "/api/"
UNKNOWN_CLIENT: Final = "unknown"
STATEMENT = re.compile(r"^/companies/[^/]+/statement(/sample)?$")
POST_BUCKETS: Final = {
    "/register": "register",
    "/api/v1/auth/register": "register",
    "/login": "login",
    "/api/v1/auth/login": "login",
    "/companies/new": "lookup",
    "/companies/request-access": "lookup",
    "/api/v1/companies": "lookup",
}
GENERAL_KEY: Final = "any"
FORWARDED_FOR: Final = "x-forwarded-for"

type Next = Callable[[Request], Awaitable[Response]]


@value_object
class Rule:
    key: str
    limit: int


def rule_for(method: str, path: str, ops: OpsConfig) -> Rule | None:
    """Строгий предел для действия; `None`, если у пути только общий потолок."""
    bucket = POST_BUCKETS.get(path) if method == "POST" else None
    if bucket is None and STATEMENT.match(path):
        bucket = "statement"
    limits = {
        "register": ops.register_per_minute,
        "login": ops.login_per_minute,
        "lookup": ops.lookup_per_minute,
        "statement": ops.lookup_per_minute,
    }
    return None if bucket is None else Rule(key=bucket, limit=limits[bucket])


def _exempt(path: str) -> bool:
    return path.startswith(EXEMPT_PREFIXES)


def _client(request: Request) -> str:
    return request.client.host if request.client is not None else UNKNOWN_CLIENT


def _address(text: str) -> str | None:
    """Адрес из элемента заголовка (порт отбрасывается); `None`, если это не IPv4 и не IPv6."""
    host, port = text.strip(), ""
    if host.startswith("["):
        host, _, port = host[1:].partition("]")
        port = port.removeprefix(":")
    elif host.count(":") == 1:
        host, _, port = host.partition(":")
    if port and not port.isdigit():
        return None
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None


def _forwarded(request: Request) -> str | None:
    values = request.headers.getlist(FORWARDED_FOR)
    return _address(",".join(values).rsplit(",", 1)[-1]) if values else None


def client_address(request: Request, trusted: TrustedProxies) -> str:
    """Кто делает запрос: клиент за доверенным прокси или адрес самого соединения."""
    peer = _client(request)
    return (_forwarded(request) or peer) if trusted.is_trusted(peer) else peer


def _refusal(request: Request, wait: int) -> Response:
    headers = {"Retry-After": str(wait)}
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    if request.url.path.startswith(API_PREFIX):
        return JSONResponse({"detail": LIMIT_TEXT}, status_code=status_code, headers=headers)
    page = (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Слишком часто</title></head><body>"
        f"<main><h1>Слишком часто</h1><p>{escape(LIMIT_TEXT)}</p>"
        '<p><a href="/">На главную</a></p></main></body></html>'
    )
    return HTMLResponse(page, status_code=status_code, headers=headers)


def request_limiter(
    rt: Runtime, trusted: TrustedProxies
) -> Callable[[Request, Next], Awaitable[Response]]:
    async def dispatch(request: Request, call_next: Next) -> Response:
        limiter = rt.limiter
        if limiter is None or _exempt(request.url.path):
            return await call_next(request)
        who, now = client_address(request, trusted), rt.clock.now()
        rule = rule_for(request.method, request.url.path, rt.ops)
        buckets = [(f"{rule.key}:{who}", rule.limit)] if rule is not None else []
        buckets.append((f"{GENERAL_KEY}:{who}", rt.ops.requests_per_minute))
        for key, limit in buckets:
            wait = limiter.hit(key, limit, now)
            if wait is not None:
                return _refusal(request, wait)
        return await call_next(request)

    return dispatch
