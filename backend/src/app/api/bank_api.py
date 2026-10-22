"""JSON API банка и поддержки: очередь и решение, обращения, журнал (docs/architecture/api.md)."""

from collections.abc import Callable
from typing import Annotated, assert_never
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.client_api import ApiAuth, ClientApi, conflict, invalid, not_found
from app.api.presenters import bank_out, history_out, ticket_out, ticket_summary_out
from app.api.schemas import (
    BankApplicationOut,
    DecisionIn,
    ErrorOut,
    HistoryOut,
    MessageIn,
    NameCorrectionIn,
    TicketIn,
    TicketOut,
    TicketSummaryOut,
)
from app.application.accounts import AuthContext
from app.application.lifecycle import Moved
from app.application.results import Forbidden, NoAccess, Refused
from app.application.review import (
    QueueItem,
    RawDecision,
    ReviewResult,
    decide_application,
    get_bank_card,
    list_recent_applications,
    parse_officer_decision,
    recent_audit,
    release_application,
    review_queue,
    take_application,
)
from app.application.runtime import Runtime
from app.application.support import (
    NameCorrection,
    NewTicket,
    SupportResult,
    TicketSaved,
    close_ticket,
    correct_name,
    get_ticket,
    list_my_tickets,
    open_ticket,
    post_message,
    return_ticket,
    support_queue,
    take_ticket,
)
from app.application.throttle import Limited
from app.domain.base import InvariantError
from app.domain.credit import ApplicationStatus
from app.domain.dossier import User, UserRole
from app.domain.identity import parse_person_name
from app.domain.support import TicketTopic
from app.web.deps import Deps, enforce_rate

router = APIRouter(prefix="/api/v1")
AUDIT_LIMIT = 100
STAFF_RESPONSES: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorOut, "description": "Нет токена или он истёк"},
    403: {"model": ErrorOut, "description": "Действие не разрешено роли"},
    404: {"model": ErrorOut, "description": "Объекта нет или нет доступа"},
    409: {"model": ErrorOut, "description": "Сейчас это действие недоступно"},
}


def _role(auth: AuthContext, role: UserRole) -> AuthContext:
    if auth.user.role is not role:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие не разрешено роли")
    return auth


def api_officer(auth: ApiAuth) -> AuthContext:
    return _role(auth, UserRole.CREDIT_OFFICER)


def api_support(auth: ApiAuth) -> AuthContext:
    return _role(auth, UserRole.SUPPORT)


OfficerApi = Annotated[AuthContext, Depends(api_officer)]
SupportApi = Annotated[AuthContext, Depends(api_support)]


def _card(rt: Runtime, user: User, application_id: UUID) -> BankApplicationOut:
    card = get_bank_card(rt, user, application_id)
    if isinstance(card, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие не разрешено роли")
    if isinstance(card, NoAccess):
        raise not_found()
    return bank_out(card)


@router.get(
    "/bank/applications",
    operation_id="bankQueue",
    summary="Заявки: ручное рассмотрение (по умолчанию) или любой статус",
    tags=["Банк"],
    responses=STAFF_RESPONSES,
)
def bank_queue(
    deps: Deps,
    auth: OfficerApi,
    status_filter: Annotated[ApplicationStatus | None, Query(alias="status")] = None,
) -> list[BankApplicationOut]:
    found = (
        _queue_items(deps.rt, auth.user)
        if status_filter is None
        else list_recent_applications(deps.rt, auth.user, status_filter)
    )
    if isinstance(found, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие не разрешено роли")
    return [_card(deps.rt, auth.user, item.application.id) for item in found]


def _queue_items(rt: Runtime, user: User) -> tuple[QueueItem, ...] | Forbidden:
    queue = review_queue(rt, user)
    return queue if isinstance(queue, Forbidden) else (*queue.mine, *queue.waiting)


@router.get(
    "/bank/applications/{application_id}",
    operation_id="bankApplication",
    summary="Карточка заявки: оценка, причины, история решений",
    tags=["Банк"],
    responses=STAFF_RESPONSES,
)
def bank_application(deps: Deps, auth: OfficerApi, application_id: UUID) -> BankApplicationOut:
    return _card(deps.rt, auth.user, application_id)


def _reviewed(
    rt: Runtime, user: User, application_id: UUID, result: ReviewResult
) -> BankApplicationOut:
    match result:
        case Forbidden():
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие не разрешено роли")
        case NoAccess():
            raise not_found()
        case Refused(reason=reason):
            raise conflict(reason)
        case Moved():
            return _card(rt, user, application_id)
        case _:
            assert_never(result)


@router.post(
    "/bank/applications/{application_id}/take",
    operation_id="takeApplication",
    summary="Взять заявку в работу",
    tags=["Банк"],
    responses=STAFF_RESPONSES,
)
def take(deps: Deps, auth: OfficerApi, application_id: UUID) -> BankApplicationOut:
    result = take_application(deps.rt, auth.user, application_id)
    return _reviewed(deps.rt, auth.user, application_id, result)


@router.post(
    "/bank/applications/{application_id}/release",
    operation_id="releaseApplication",
    summary="Вернуть заявку в общую очередь",
    tags=["Банк"],
    responses=STAFF_RESPONSES,
)
def release(deps: Deps, auth: OfficerApi, application_id: UUID) -> BankApplicationOut:
    result = release_application(deps.rt, auth.user, application_id)
    return _reviewed(deps.rt, auth.user, application_id, result)


@router.post(
    "/bank/applications/{application_id}/decision",
    operation_id="decideApplication",
    summary="Решение специалиста: одобрить, отказать, предложить другие условия",
    tags=["Банк"],
    responses={**STAFF_RESPONSES, 422: {"model": ErrorOut, "description": "Неверное решение"}},
)
def decide(
    deps: Deps, auth: OfficerApi, application_id: UUID, body: DecisionIn
) -> BankApplicationOut:
    raw = RawDecision(
        outcome=body.outcome,
        note=body.note,
        amount=body.amount or "",
        term="" if body.term_months is None else str(body.term_months),
    )
    try:
        decision = parse_officer_decision(raw)
    except InvariantError as error:
        raise invalid(error) from error
    result = decide_application(deps.rt, auth.user, application_id, decision)
    return _reviewed(deps.rt, auth.user, application_id, result)


@router.get(
    "/bank/audit",
    operation_id="audit",
    summary="Журнал аудита: последние 100 действий",
    tags=["Банк"],
    responses=STAFF_RESPONSES,
)
def audit(deps: Deps, auth: ApiAuth) -> list[HistoryOut]:
    lines = recent_audit(deps.rt, auth.user, AUDIT_LIMIT)
    if isinstance(lines, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие не разрешено роли")
    return [history_out(line) for line in lines]


@router.get(
    "/support/tickets",
    operation_id="listTickets",
    summary="Обращения: клиенту свои, поддержке открытые от старых к новым",
    tags=["Поддержка"],
    responses=STAFF_RESPONSES,
)
def tickets(deps: Deps, auth: ApiAuth) -> list[TicketSummaryOut]:
    if auth.user.role is UserRole.CLIENT:
        return [ticket_summary_out(t) for t in list_my_tickets(deps.rt, auth.user)]
    queue = support_queue(deps.rt, auth.user)
    if isinstance(queue, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие не разрешено роли")
    items = (*queue.mine, *queue.waiting, *queue.others)
    ordered = sorted(items, key=lambda item: item.ticket.created_at)
    return [ticket_summary_out(item.ticket) for item in ordered]


def _ticket(rt: Runtime, user: User, ticket_id: UUID) -> TicketOut:
    view = get_ticket(rt, user, ticket_id)
    if isinstance(view, NoAccess):
        raise not_found()
    return ticket_out(view)


def _supported(rt: Runtime, user: User, ticket_id: UUID, result: SupportResult) -> TicketOut:
    match result:
        case Forbidden():
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие не разрешено роли")
        case NoAccess():
            raise not_found()
        case Refused(reason=reason):
            raise conflict(reason)
        case TicketSaved():
            return _ticket(rt, user, ticket_id)
        case _:
            assert_never(result)


@router.post(
    "/support/tickets",
    status_code=status.HTTP_201_CREATED,
    operation_id="openTicket",
    summary="Открыть обращение (файлы прикладываются в веб-кабинете)",
    tags=["Поддержка"],
    responses=STAFF_RESPONSES,
)
def open_new(deps: Deps, auth: ClientApi, body: TicketIn) -> TicketOut:
    new = NewTicket(topic=TicketTopic(body.topic), subject=body.subject, text=body.text)
    enforce_rate(deps.rt, auth.user, Limited.MESSAGE)
    result = open_ticket(deps.rt, auth.user, new)
    if isinstance(result, Forbidden | NoAccess | Refused):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие не разрешено роли")
    return _ticket(deps.rt, auth.user, result.ticket.id)


@router.get(
    "/support/tickets/{ticket_id}",
    operation_id="getTicket",
    summary="Обращение и переписка",
    tags=["Поддержка"],
    responses=STAFF_RESPONSES,
)
def ticket(deps: Deps, auth: ApiAuth, ticket_id: UUID) -> TicketOut:
    return _ticket(deps.rt, auth.user, ticket_id)


@router.post(
    "/support/tickets/{ticket_id}/messages",
    operation_id="sendMessage",
    summary="Сообщение в обращение",
    tags=["Поддержка"],
    responses=STAFF_RESPONSES,
)
def message(deps: Deps, auth: ApiAuth, ticket_id: UUID, body: MessageIn) -> TicketOut:
    enforce_rate(deps.rt, auth.user, Limited.MESSAGE)
    result = post_message(deps.rt, auth.user, ticket_id, body.text, None)
    return _supported(deps.rt, auth.user, ticket_id, result)


type TicketAction = Callable[[Runtime, User, UUID], SupportResult]


def _act(deps: Deps, auth: AuthContext, ticket_id: UUID, action: TicketAction) -> TicketOut:
    return _supported(deps.rt, auth.user, ticket_id, action(deps.rt, auth.user, ticket_id))


@router.post(
    "/support/tickets/{ticket_id}/take",
    operation_id="takeTicket",
    summary="Взять обращение",
    tags=["Поддержка"],
    responses=STAFF_RESPONSES,
)
def take_one(deps: Deps, auth: SupportApi, ticket_id: UUID) -> TicketOut:
    return _act(deps, auth, ticket_id, take_ticket)


@router.post(
    "/support/tickets/{ticket_id}/return",
    operation_id="returnTicket",
    summary="Вернуть обращение в общую очередь",
    tags=["Поддержка"],
    responses=STAFF_RESPONSES,
)
def return_one(deps: Deps, auth: SupportApi, ticket_id: UUID) -> TicketOut:
    return _act(deps, auth, ticket_id, return_ticket)


@router.post(
    "/support/tickets/{ticket_id}/close",
    operation_id="closeTicket",
    summary="Закрыть обращение",
    tags=["Поддержка"],
    responses=STAFF_RESPONSES,
)
def close_one(deps: Deps, auth: SupportApi, ticket_id: UUID) -> TicketOut:
    return _act(deps, auth, ticket_id, close_ticket)


@router.post(
    "/support/tickets/{ticket_id}/name-correction",
    operation_id="correctName",
    summary="Исправить ФИО клиента по приложенному им документу",
    tags=["Поддержка"],
    responses={**STAFF_RESPONSES, 422: {"model": ErrorOut, "description": "Неверное ФИО"}},
)
def name_correction(
    deps: Deps, auth: SupportApi, ticket_id: UUID, body: NameCorrectionIn
) -> TicketOut:
    try:
        name = parse_person_name(body.last_name, body.first_name, body.patronymic)
        correction = NameCorrection(name=name, reason=body.reason)
    except InvariantError as error:
        raise invalid(error) from error
    result = correct_name(deps.rt, auth.user, ticket_id, correction)
    return _supported(deps.rt, auth.user, ticket_id, result)
