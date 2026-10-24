"""Страница «Система», путь заявки и поиск по номеру запроса для сотрудников (ADR-0020)."""

import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.context import VALID_REQUEST_ID
from app.application.results import Forbidden, NoAccess, Refused
from app.application.system import (
    RequestTrace,
    SystemState,
    application_trace,
    check_audit_chain,
    lookup_request,
    reset_demo,
    set_source_fault,
    set_worker_paused,
    system_state,
)
from app.domain.facts import SourceKind
from app.domain.system import FaultMode
from app.observability.http import Observer, overall_text
from app.web.deps import Auth, Deps, OfficerAuth, SupportAuth, check_csrf
from app.web.forms import CsrfForm, FaultForm, ResetForm, csrf_form, fault_form, reset_form
from app.web.render import page_context, render

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER
PROBLEMS_SHOWN = 8
RESET_CONFIRMATION = "yes"
SOURCE_TARGETS = {"registry": SourceKind.REGISTRY, "bureau": SourceKind.BUREAU}
logger = logging.getLogger(__name__)


def _observer(request: Request) -> Observer:
    observer = request.app.state.observer
    if not isinstance(observer, Observer):
        raise TypeError("Наблюдаемость не подключена к приложению")
    return observer


def _require_staff(auth: Auth) -> None:
    if not auth.user.is_staff:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел доступен только сотрудникам банка")


def _panel_context(
    request: Request, deps: Deps, auth: Auth, state: SystemState, **values: object
) -> dict[str, object]:
    observer = _observer(request)
    return page_context(
        auth,
        state=state,
        overall=overall_text(state.overall),
        load=observer.metrics.load(datetime.now(UTC)),
        problems=observer.logs.problems(PROBLEMS_SHOWN),
        demo_tools=deps.rt.ops.demo_tools and auth.user.role.value == "credit_officer",
        **values,
    )


@router.get("/bank/system", include_in_schema=False)
def system_page(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    _require_staff(auth)
    state = system_state(deps.rt)
    return render(
        deps, request, "system.html", _panel_context(request, deps, auth, state, chain=None)
    )


@router.get("/bank/system/panel", include_in_schema=False)
def system_panel(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    _require_staff(auth)
    state = system_state(deps.rt)
    return render(
        deps, request, "_system_panel.html", _panel_context(request, deps, auth, state, chain=None)
    )


@router.post("/bank/system/chain", include_in_schema=False)
def chain_check(
    request: Request, deps: Deps, auth: Auth, form: Annotated[CsrfForm, Depends(csrf_form)]
) -> HTMLResponse:
    _require_staff(auth)
    check_csrf(auth, form.csrf)
    result = check_audit_chain(deps.rt)
    return render(deps, request, "_chain_result.html", page_context(auth, chain=result))


def _fault_result(deps: Deps, auth: OfficerAuth, form: FaultForm) -> Forbidden | Refused | None:
    try:
        mode = FaultMode(form.mode)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Неизвестный режим") from error
    if form.target == "worker":
        return set_worker_paused(deps.rt, auth.user, paused=mode is not FaultMode.OK)
    source = SOURCE_TARGETS.get(form.target)
    if source is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Неизвестная цель")
    result = set_source_fault(deps.rt, auth.user, source, mode)
    return result if isinstance(result, Forbidden | Refused) else None


def _demo_guard(deps: Deps) -> None:
    if not deps.rt.ops.demo_tools:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Не найдено")


@router.post("/bank/system/faults", include_in_schema=False)
def faults(
    deps: Deps, auth: OfficerAuth, form: Annotated[FaultForm, Depends(fault_form)]
) -> Response:
    _demo_guard(deps)
    check_csrf(auth, form.csrf)
    outcome = _fault_result(deps, auth, form)
    if isinstance(outcome, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие недоступно")
    if isinstance(outcome, Refused):
        raise HTTPException(status.HTTP_409_CONFLICT, outcome.reason)
    return RedirectResponse("/bank/system", status_code=SEE_OTHER)


@router.post("/bank/system/reset", include_in_schema=False)
def reset(
    deps: Deps, auth: OfficerAuth, form: Annotated[ResetForm, Depends(reset_form)]
) -> Response:
    _demo_guard(deps)
    check_csrf(auth, form.csrf)
    if form.confirm != RESET_CONFIRMATION:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Подтвердите сброс демонстрации")
    outcome = reset_demo(deps.rt, auth.user)
    if isinstance(outcome, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Действие недоступно")
    # Сессии стёрты вместе с данными: сотруднику нужно войти заново.
    return RedirectResponse("/login", status_code=SEE_OTHER)


@router.get("/bank/applications/{application_id}/trace", include_in_schema=False)
def trace_page(
    request: Request, deps: Deps, auth: OfficerAuth, application_id: UUID
) -> HTMLResponse:
    items = application_trace(deps.rt, auth.user, application_id)
    if isinstance(items, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел для кредитных специалистов")
    if isinstance(items, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    logs = _observer(request).logs
    request_ids = {item.request_id for item in items if item.request_id}
    lines = {rid: logs.by_request(rid) for rid in sorted(request_ids)}
    context = page_context(auth, items=items, application_id=application_id, lines=lines)
    return render(deps, request, "trace.html", context)


@router.get("/bank/support/lookup", include_in_schema=False)
def lookup_page(
    request: Request,
    deps: Deps,
    auth: SupportAuth,
    request_id: Annotated[str, Query()] = "",
) -> HTMLResponse:
    trace: RequestTrace | None = None
    lines: tuple[dict[str, object], ...] = ()
    problem = None
    candidate = request_id.strip()
    if candidate and not VALID_REQUEST_ID.fullmatch(candidate):
        problem = "Номер запроса: латинские буквы, цифры и дефис, до 64 знаков"
    elif candidate:
        found = lookup_request(deps.rt, auth.user, candidate)
        if isinstance(found, RequestTrace):
            trace = found
            # Есть записи по заявкам, которые роль не видит: строки журнала того же запроса
            # раскрыли бы их адреса и ошибки, поэтому поддержка их тоже не видит.
            lines = () if found.hidden else _observer(request).logs.by_request(candidate)
    context = page_context(auth, query=candidate, trace=trace, lines=lines, problem=problem)
    return render(deps, request, "lookup.html", context)
