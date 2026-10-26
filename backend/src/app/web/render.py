from pathlib import Path

from fastapi import Request, Response
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.application.accounts import SESSION_TTL, AuthContext
from app.domain.dossier import User
from app.domain.facts import definition_of
from app.logic.formatting import format_percent
from app.web.deps import COOKIE_NAME, FORM_TOKEN_COOKIE, WebDeps
from app.web.labels import (
    AUDIT_LABELS,
    BANK_STATUS,
    CLIENT_STATUS,
    GRADE_LABELS,
    ROLE_LABELS,
    TAX_LABELS,
    TOPIC_LABELS,
    date_text,
    datetime_text,
    duration_text,
    fact_value_text,
    money_text,
    role_label,
    share_text,
    size_text,
    tax_label,
    time_text,
)
from app.web.toasts import clear_toast, read_toast

TEMPLATES_DIR = Path(__file__).with_name("templates")
STATIC_DIR = Path(__file__).with_name("static")
FORM_TOKEN_MAX_AGE_SECONDS = 3600
ASSET_FILES = ("app.css", "app.js", "shaders.js")


def asset_version() -> str:
    """Метка свежести статики в адресах base.html: после правки браузер берёт новый файл, не кеш."""
    return str(max((STATIC_DIR / name).stat().st_mtime_ns for name in ASSET_FILES))


def make_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=TEMPLATES_DIR)
    templates.env.filters["money"] = money_text
    templates.env.filters["percent"] = format_percent
    templates.env.filters["share_text"] = share_text
    templates.env.filters["date_ru"] = date_text
    templates.env.filters["role"] = role_label
    templates.env.filters["tax"] = tax_label
    templates.env.filters["datetime_ru"] = datetime_text
    templates.env.filters["size"] = size_text
    templates.env.filters["time_ru"] = time_text
    templates.env.filters["duration"] = duration_text
    templates.env.globals["asset_version"] = asset_version()
    templates.env.globals["audit_labels"] = AUDIT_LABELS
    templates.env.globals["bank_status"] = BANK_STATUS
    templates.env.globals["bank_status_by_value"] = {
        status.value: label.title for status, label in BANK_STATUS.items()
    }
    templates.env.globals["client_status"] = CLIENT_STATUS
    templates.env.globals["topic_labels"] = TOPIC_LABELS
    templates.env.globals["fact_value"] = fact_value_text
    templates.env.globals["grades"] = GRADE_LABELS
    templates.env.globals["fact_title"] = lambda code: definition_of(code).title
    templates.env.globals["role_options"] = tuple(
        (role.value, label) for role, label in ROLE_LABELS.items()
    )
    templates.env.globals["tax_options"] = tuple(
        (tax.value, label) for tax, label in TAX_LABELS.items()
    )
    return templates


def page_context(auth: AuthContext | None, **values: object) -> dict[str, object]:
    context: dict[str, object] = {
        "user": auth.user if auth else None,
        "csrf": auth.session.csrf_token if auth else "",
    }
    context.update(values)
    return context


def _support_online(deps: WebDeps, context: dict[str, object]) -> int | None:
    """Сколько сотрудников поддержки на связи: только клиенту и только числом."""
    user = context.get("user")
    presence = deps.rt.presence
    if presence is None or not isinstance(user, User) or user.is_staff:
        return None
    return presence.online(deps.rt.clock.now(), deps.rt.ops.support_presence)


def render(
    deps: WebDeps,
    request: Request,
    name: str,
    context: dict[str, object],
    status_code: int = 200,
) -> HTMLResponse:
    toast = read_toast(request)
    context.setdefault("toast", toast)
    context.setdefault("demo_tools", deps.rt.ops.demo_tools)
    context.setdefault("extended_process", deps.rt.extended_process)
    context.setdefault("support_online", _support_online(deps, context))
    response = deps.templates.TemplateResponse(request, name, context, status_code=status_code)
    if toast is not None:
        clear_toast(response)
    return response


def set_session_cookie(response: Response, deps: WebDeps, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=deps.cookie_secure,
    )


def set_form_token_cookie(response: Response, deps: WebDeps, token: str) -> None:
    response.set_cookie(
        FORM_TOKEN_COOKIE,
        token,
        max_age=FORM_TOKEN_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=deps.cookie_secure,
    )
