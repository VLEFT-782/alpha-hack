import math
from datetime import timedelta
from typing import Annotated, assert_never

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.accounts import (
    EmailTaken,
    LoggedIn,
    LoginFailed,
    LoginLocked,
    Registered,
    find_auth,
    login,
    logout,
    open_session,
    register_user,
)
from app.application.demo import DEMO_LOGINS
from app.web.deps import (
    COOKIE_NAME,
    Auth,
    Deps,
    check_csrf,
    check_form_token,
    home_of,
)
from app.web.forms import (
    CsrfForm,
    FieldError,
    LoginForm,
    RegistrationForm,
    csrf_form,
    login_form,
    parse_login_email,
    parse_registration,
    registration_form,
)
from app.web.limits import client_address
from app.web.render import page_context, render, set_form_token_cookie, set_session_cookie

router = APIRouter()
SECONDS_IN_MINUTE = 60


def retry_seconds(wait: timedelta) -> int:
    return max(1, math.ceil(wait.total_seconds()))


def wait_text(wait: timedelta) -> str:
    """«1 минуту», «5 минут»: сколько осталось до новой попытки, с округлением вверх."""
    minutes = max(1, math.ceil(wait.total_seconds() / SECONDS_IN_MINUTE))
    last, tens = minutes % 10, minutes % 100
    if last == 1 and tens != 11:  # noqa: PLR2004 — правило русских числительных
        return f"{minutes} минуту"
    if 2 <= last <= 4 and not 12 <= tens <= 14:  # noqa: PLR2004
        return f"{minutes} минуты"
    return f"{minutes} минут"


LOGIN_ERROR = "Неверный адрес или пароль"
LOCKED_ERROR = (
    "Слишком много неудачных попыток входа с этого устройства. "
    "Подождите {minutes} и попробуйте снова."
)
TAKEN_ERROR = "Этот адрес уже зарегистрирован. Войдите в кабинет."
SEE_OTHER = status.HTTP_303_SEE_OTHER


def _page(
    deps: Deps,
    request: Request,
    template: str,
    values: dict[str, object],
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    token = deps.rt.ids.new_token()
    if template == "login.html" and deps.rt.ops.demo_tools:
        values = {**values, "demo_logins": DEMO_LOGINS}
    if template == "login.html":
        values = {**values, "registration_open": deps.registration_open}
    response = render(
        deps, request, template, page_context(None, form_token=token, **values), status_code
    )
    set_form_token_cookie(response, deps, token)
    return response


@router.get("/", include_in_schema=False)
def index(request: Request) -> RedirectResponse:
    target = "/cabinet" if request.cookies.get(COOKIE_NAME) else "/login"
    return RedirectResponse(target, status_code=SEE_OTHER)


@router.get("/legal", include_in_schema=False)
def legal_page(request: Request, deps: Deps) -> HTMLResponse:
    """Условия и обработка данных: открыты без входа, их можно прочитать до регистрации."""
    token = request.cookies.get(COOKIE_NAME)
    auth = find_auth(deps.rt, token) if token else None
    return render(deps, request, "legal.html", page_context(auth))


@router.get("/docs", include_in_schema=False)
def api_docs_page(request: Request, deps: Deps) -> HTMLResponse:
    """Интерактивная документация API (Swagger UI): открыта без входа, как и /openapi.json."""
    return render(deps, request, "docs.html", page_context(None))


@router.get("/login", include_in_schema=False)
def login_page(request: Request, deps: Deps) -> HTMLResponse:
    return _page(deps, request, "login.html", {"error": None, "email": ""})


@router.post("/login", include_in_schema=False)
def login_submit(
    request: Request,
    deps: Deps,
    form: Annotated[LoginForm, Depends(login_form)],
) -> Response:
    check_form_token(request, form.token)
    try:
        email = parse_login_email(form)
    except FieldError:
        return _page(deps, request, "login.html", {"error": LOGIN_ERROR, "email": form.email}, 400)
    result = login(deps.rt, email, form.password, client_address(request, deps.trusted_proxies))
    match result:
        case LoggedIn():
            response = RedirectResponse(home_of(result.user), status_code=SEE_OTHER)
            set_session_cookie(response, deps, result.token)
            return response
        case LoginLocked():
            locked = _page(
                deps,
                request,
                "login.html",
                {
                    "error": LOCKED_ERROR.format(minutes=wait_text(result.retry_after)),
                    "email": form.email,
                },
                status.HTTP_429_TOO_MANY_REQUESTS,
            )
            locked.headers["Retry-After"] = str(retry_seconds(result.retry_after))
            return locked
        case LoginFailed():
            error = LOGIN_ERROR
        case _:
            assert_never(result)
    return _page(deps, request, "login.html", {"error": error, "email": form.email}, 400)


@router.get("/register", include_in_schema=False)
def register_page(request: Request, deps: Deps) -> HTMLResponse:
    return _page(deps, request, "register.html", {"error": None, "error_field": "", "form": None})


@router.post("/register", include_in_schema=False)
def register_submit(
    request: Request,
    deps: Deps,
    form: Annotated[RegistrationForm, Depends(registration_form)],
) -> Response:
    check_form_token(request, form.token)
    try:
        data = parse_registration(form)
    except FieldError as error:
        values = {"error": error.message, "error_field": error.field, "form": form}
        return _page(deps, request, "register.html", values, 400)
    result = register_user(deps.rt, data)
    match result:
        case EmailTaken():
            values = {"error": TAKEN_ERROR, "error_field": "email", "form": form}
            return _page(deps, request, "register.html", values, 400)
        case Registered():
            session = open_session(deps.rt, result.user)
            response = RedirectResponse("/cabinet", status_code=SEE_OTHER)
            set_session_cookie(response, deps, session.token)
            return response
        case _:
            assert_never(result)


@router.post("/logout", include_in_schema=False)
def logout_submit(
    request: Request,
    deps: Deps,
    auth: Auth,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    token = request.cookies.get(COOKIE_NAME)
    if token:
        logout(deps.rt, token)
    response = RedirectResponse("/login", status_code=SEE_OTHER)
    response.delete_cookie(COOKIE_NAME)
    return response
