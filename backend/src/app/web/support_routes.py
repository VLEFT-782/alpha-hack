"""Чат поддержки: страницы клиента (/support) и сотрудника поддержки (/bank/support)."""

from collections.abc import Callable
from typing import Annotated, assert_never
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.accounts import AuthContext
from app.application.dossier import load_dossier
from app.application.results import Forbidden, NoAccess, Refused
from app.application.runtime import Runtime
from app.application.support import (
    NameCorrection,
    NewTicket,
    SupportResult,
    TicketSaved,
    TicketView,
    close_ticket,
    correct_name,
    get_attachment,
    get_ticket,
    list_my_tickets,
    open_ticket,
    post_message,
    return_ticket,
    support_draft,
    support_queue,
    support_signal,
    take_ticket,
)
from app.application.throttle import Limited
from app.domain.base import InvariantError
from app.domain.dossier import User
from app.domain.identity import parse_person_name
from app.domain.support import TicketTopic
from app.web.deps import Auth, ClientAuth, Deps, SupportAuth, check_csrf, enforce_rate
from app.web.forms import (
    CsrfForm,
    FieldError,
    MessageForm,
    NameForm,
    TicketForm,
    csrf_form,
    message_form,
    name_form,
    read_upload,
    ticket_form,
)
from app.web.render import page_context, render
from app.web.toasts import Toast, redirect_with_toast, remember_toast
from app.web.views import build_company_view

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER
NAME_SUBJECT = "Исправить ФИО"
PREFILL_LIMIT = 400


@router.get("/pulse", include_in_schema=False)
def pulse(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    """Данные для кружка у вкладки поддержки; страница опрашивает раз в 15 секунд."""
    context = page_context(auth, signal=support_signal(deps.rt, auth.user))
    return render(deps, request, "_pulse.html", context)


def _client_url(ticket_id: UUID) -> str:
    return f"/support/{ticket_id}"


def _staff_url(ticket_id: UUID) -> str:
    return f"/bank/support/{ticket_id}"


def _prefill(request: Request) -> str:
    """Готовый текст письма из адреса (например, со страницы ошибки), не длиннее лимита."""
    return request.query_params.get("text", "")[:PREFILL_LIMIT]


def _company_note(deps: Deps, auth: ClientAuth, raw: str) -> str:
    """Строка о компании, с которой клиент пришёл в поддержку: сотрудник видит, о какой речь."""
    try:
        company_id = UUID(raw)
    except ValueError:
        return ""
    dossier = load_dossier(deps.rt, auth.user, company_id)
    if isinstance(dossier, NoAccess):
        return ""
    view = build_company_view(dossier)
    return f"Компания «{view.title}», ИНН {view.inn}."


def _list_page(  # noqa: PLR0913, PLR0917 — страница собирается из запроса, ошибки и подсказки
    deps: Deps,
    request: Request,
    auth: ClientAuth,
    error: str | None,
    topic: str,
    company_note: str = "",
) -> HTMLResponse:
    context = page_context(
        auth,
        error=error,
        topic=topic,
        company_note=company_note,
        name_subject=NAME_SUBJECT,
        prefill=_prefill(request),
    )
    code = status.HTTP_400_BAD_REQUEST if error else status.HTTP_200_OK
    return render(deps, request, "support_list.html", context, code)


@router.get("/support", include_in_schema=False)
def support_list(  # noqa: PLR0913, PLR0917 — параметры страницы приходят из адреса
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    topic: str = "",
    text: str = "",
    company: str = "",
) -> Response:
    """У клиента один чат: он есть, открываем его; нет, показываем форму первого письма."""
    note = _company_note(deps, auth, company) if company else ""
    mine = list_my_tickets(deps.rt, auth.user)
    if mine:
        target = _client_url(mine[0].id)
        prefill = f"{note} {text}".strip()[:PREFILL_LIMIT]
        return RedirectResponse(
            f"{target}?text={quote(prefill)}" if prefill else target,
            status_code=SEE_OTHER,
        )
    return _list_page(deps, request, auth, None, topic, note)


def _parse_topic(raw: str) -> TicketTopic:
    if not raw:
        return TicketTopic.QUESTION
    try:
        return TicketTopic(raw)
    except ValueError as error:
        raise InvariantError("Такой темы обращения нет: выберите тему из списка.") from error


@router.post("/support", include_in_schema=False)
def support_open(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    form: Annotated[TicketForm, Depends(ticket_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    try:
        topic = _parse_topic(form.topic)
        subject = form.subject.strip() or (
            NAME_SUBJECT if topic is TicketTopic.NAME_CORRECTION else "Вопрос"
        )
        new = NewTicket(topic=topic, subject=subject, text=form.text, upload=read_upload(form.file))
        enforce_rate(deps.rt, auth.user, Limited.MESSAGE)
        result = open_ticket(deps.rt, auth.user, new)
    except (InvariantError, ValueError) as error:
        return _list_page(deps, request, auth, str(error), form.topic)
    except FieldError as error:
        return _list_page(deps, request, auth, error.message, form.topic)
    if not isinstance(result, TicketSaved):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Обращение открыть нельзя")
    return redirect_with_toast(_client_url(result.ticket.id), Toast.MESSAGE_SENT)


def _view(rt: Runtime, user: User, ticket_id: UUID) -> TicketView:
    view = get_ticket(rt, user, ticket_id)
    if isinstance(view, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Обращение не найдено")
    return view


def _ticket_page(
    deps: Deps,
    request: Request,
    auth: AuthContext,
    ticket_id: UUID,
    error: str | None = None,
) -> HTMLResponse:
    view = _view(deps.rt, auth.user, ticket_id)
    staff = auth.user.is_staff
    context = page_context(
        auth,
        t=view,
        staff=staff,
        error=error,
        base=_base(staff, ticket_id),
        prefill=_prefill(request),
        draft=support_draft(deps.rt, auth.user, ticket_id) if staff else None,
    )
    code = status.HTTP_409_CONFLICT if error else status.HTTP_200_OK
    return render(deps, request, "ticket.html", context, code)


def _base(staff: bool, ticket_id: UUID) -> str:  # noqa: FBT001 — выбор адреса по роли, не флаг поведения
    return _staff_url(ticket_id) if staff else _client_url(ticket_id)


def _chat(deps: Deps, request: Request, auth: AuthContext, ticket_id: UUID) -> HTMLResponse:
    view = _view(deps.rt, auth.user, ticket_id)
    staff = auth.user.is_staff
    context = page_context(auth, t=view, staff=staff, base=_base(staff, ticket_id))
    return render(deps, request, "_chat.html", context)


@router.get("/support/{ticket_id}", include_in_schema=False)
def client_ticket(request: Request, deps: Deps, auth: ClientAuth, ticket_id: UUID) -> HTMLResponse:
    return _ticket_page(deps, request, auth, ticket_id)


@router.get("/support/{ticket_id}/chat", include_in_schema=False)
def client_chat(request: Request, deps: Deps, auth: ClientAuth, ticket_id: UUID) -> HTMLResponse:
    return _chat(deps, request, auth, ticket_id)


def _live(request: Request) -> bool:
    """Запрос пришёл от htmx: страница уже открыта и ждёт только новый чат или текст ошибки."""
    return request.headers.get("HX-Request") == "true"


def _problem(
    deps: Deps, request: Request, auth: AuthContext, ticket_id: UUID, message: str
) -> HTMLResponse:
    """Ошибка отправки. Без htmx отдаётся вся страница, с htmx только текст над полем ввода."""
    if not _live(request):
        return _ticket_page(deps, request, auth, ticket_id, message)
    response = render(deps, request, "_chat_error.html", page_context(auth, error=message))
    response.headers["HX-Retarget"] = "#composer-error"
    response.headers["HX-Reswap"] = "innerHTML"
    return response


def _post(deps: Deps, auth: AuthContext, ticket_id: UUID, form: MessageForm) -> SupportResult | str:
    """Итог отправки или текст ошибки для человека."""
    try:
        enforce_rate(deps.rt, auth.user, Limited.MESSAGE)
        return post_message(deps.rt, auth.user, ticket_id, form.text, read_upload(form.file))
    except InvariantError as error:
        return str(error)
    except FieldError as error:
        return error.message


def _send(
    deps: Deps, request: Request, auth: AuthContext, ticket_id: UUID, form: MessageForm
) -> Response:
    check_csrf(auth, form.csrf)
    result = _post(deps, auth, ticket_id, form)
    if isinstance(result, str):
        return _problem(deps, request, auth, ticket_id, result)
    if isinstance(result, Refused):
        return _problem(deps, request, auth, ticket_id, result.reason)
    if _live(request) and isinstance(result, TicketSaved):
        return _chat(deps, request, auth, ticket_id)
    response = _after(deps, request, auth, ticket_id, result)
    if isinstance(result, TicketSaved):
        remember_toast(response, Toast.MESSAGE_SENT)
    return response


def _after(
    deps: Deps,
    request: Request,
    auth: AuthContext,
    ticket_id: UUID,
    result: SupportResult,
) -> Response:
    match result:
        case NoAccess() | Forbidden():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Обращение не найдено")
        case Refused(reason=reason):
            return _ticket_page(deps, request, auth, ticket_id, reason)
        case TicketSaved():
            target = _base(auth.user.is_staff, ticket_id)
            return RedirectResponse(target, status_code=SEE_OTHER)
        case _:
            assert_never(result)


@router.post("/support/{ticket_id}/messages", include_in_schema=False)
def client_send(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    ticket_id: UUID,
    form: Annotated[MessageForm, Depends(message_form)],
) -> Response:
    return _send(deps, request, auth, ticket_id, form)


@router.get("/attachments/{attachment_id}", include_in_schema=False)
def attachment(deps: Deps, auth: Auth, attachment_id: UUID) -> Response:
    found = get_attachment(deps.rt, auth.user, attachment_id)
    if isinstance(found, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Файл не найден")
    disposition = f"attachment; filename*=UTF-8''{quote(found.filename)}"
    headers = {"Content-Disposition": disposition, "Cache-Control": "private, no-store"}
    return Response(content=found.content, media_type=found.content_type, headers=headers)


@router.get("/bank/support", include_in_schema=False)
def staff_queue(request: Request, deps: Deps, auth: SupportAuth) -> HTMLResponse:
    queue = support_queue(deps.rt, auth.user)
    if isinstance(queue, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел для сотрудников поддержки")
    return render(deps, request, "bank_support.html", page_context(auth, queue=queue))


@router.get("/bank/support/{ticket_id}", include_in_schema=False)
def staff_ticket(request: Request, deps: Deps, auth: SupportAuth, ticket_id: UUID) -> HTMLResponse:
    return _ticket_page(deps, request, auth, ticket_id)


@router.get("/bank/support/{ticket_id}/chat", include_in_schema=False)
def staff_chat(request: Request, deps: Deps, auth: SupportAuth, ticket_id: UUID) -> HTMLResponse:
    return _chat(deps, request, auth, ticket_id)


@router.post("/bank/support/{ticket_id}/messages", include_in_schema=False)
def staff_send(
    request: Request,
    deps: Deps,
    auth: SupportAuth,
    ticket_id: UUID,
    form: Annotated[MessageForm, Depends(message_form)],
) -> Response:
    return _send(deps, request, auth, ticket_id, form)


type TicketAction = Callable[[Runtime, User, UUID], SupportResult]


def _staff_act(
    request: Request, deps: Deps, auth: AuthContext, ticket_id: UUID, action: TicketAction
) -> Response:
    return _after(deps, request, auth, ticket_id, action(deps.rt, auth.user, ticket_id))


@router.post("/bank/support/{ticket_id}/take", include_in_schema=False)
def staff_take(
    request: Request,
    deps: Deps,
    auth: SupportAuth,
    ticket_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    return _staff_act(request, deps, auth, ticket_id, take_ticket)


@router.post("/bank/support/{ticket_id}/close", include_in_schema=False)
def staff_close(
    request: Request,
    deps: Deps,
    auth: SupportAuth,
    ticket_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    return _staff_act(request, deps, auth, ticket_id, close_ticket)


@router.post("/bank/support/{ticket_id}/return", include_in_schema=False)
def staff_return(
    request: Request,
    deps: Deps,
    auth: SupportAuth,
    ticket_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    result = return_ticket(deps.rt, auth.user, ticket_id)
    if isinstance(result, TicketSaved):
        return RedirectResponse("/bank/support", status_code=SEE_OTHER)
    return _after(deps, request, auth, ticket_id, result)


@router.post("/bank/support/{ticket_id}/name", include_in_schema=False)
def staff_correct_name(
    request: Request,
    deps: Deps,
    auth: SupportAuth,
    ticket_id: UUID,
    form: Annotated[NameForm, Depends(name_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    try:
        name = parse_person_name(form.last_name, form.first_name, form.patronymic)
        correction = NameCorrection(name=name, reason=form.reason)
    except InvariantError as error:
        return _ticket_page(deps, request, auth, ticket_id, str(error))
    return _after(
        deps, request, auth, ticket_id, correct_name(deps.rt, auth.user, ticket_id, correction)
    )
