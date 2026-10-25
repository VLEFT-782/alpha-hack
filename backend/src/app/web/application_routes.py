"""Заявка глазами клиента: статус, следующий шаг, другие условия, договор, подписание."""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.applications import ApplicationCreated, ApplicationExists
from app.application.dossier import load_dossier
from app.application.lifecycle import (
    Acknowledgement,
    Moved,
    MoveResult,
    accept_counter_offer,
    decline_counter_offer,
    sign_contract,
    withdraw_application,
)
from app.application.progress import (
    client_progress,
    count_updates,
    mark_seen,
    updated_applications,
)
from app.application.queries import ApplicationCard, get_application, list_applications
from app.application.results import NoAccess, Refused
from app.application.runtime import Runtime
from app.application.whatif import instant_for, switch_to_instant
from app.domain.base import value_object
from app.domain.credit import ApplicationStatus
from app.domain.dossier import User
from app.domain.money import Money
from app.web.deps import ClientAuth, Deps, check_csrf
from app.web.forms import CsrfForm, InstantForm, SignForm, csrf_form, instant_form, sign_form
from app.web.render import page_context, render
from app.web.toasts import Toast, redirect_with_toast
from app.web.views import ApplicationView, build_application_view

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER
SIGN_CONFIRMATION = "on"


def _card(deps: Deps, auth: ClientAuth, application_id: UUID) -> ApplicationCard:
    card = get_application(deps.rt, auth.user, application_id)
    if isinstance(card, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    return card


def _instant(deps: Deps, auth: ClientAuth, card: ApplicationCard) -> Money | None:
    """Сумма решения сразу вместо ожидания специалиста (docs/features/what-if/spec.md)."""
    if card.application.status is not ApplicationStatus.MANUAL_REVIEW or not card.is_owner:
        return None
    dossier = load_dossier(deps.rt, auth.user, card.company.id)
    if isinstance(dossier, NoAccess):
        return None
    return instant_for(deps.rt, dossier, card.application)


def _view(deps: Deps, auth: ClientAuth, card: ApplicationCard) -> ApplicationView:
    """Страница заявки с живым статусом и историей; открытие гасит отметку обновлений."""
    mark_seen(deps.rt, auth.user, card.application)
    return build_application_view(
        card,
        deps.rt.products,
        extended=deps.rt.extended_process,
        progress=client_progress(deps.rt, card.application),
        instant=_instant(deps, auth, card),
    )


def _page(
    deps: Deps, request: Request, auth: ClientAuth, card: ApplicationCard, error: str | None = None
) -> HTMLResponse:
    view = _view(deps, auth, card)
    code = status.HTTP_409_CONFLICT if error else status.HTTP_200_OK
    return render(deps, request, "application.html", page_context(auth, v=view, error=error), code)


@router.get("/applications", include_in_schema=False)
def applications_page(request: Request, deps: Deps, auth: ClientAuth) -> HTMLResponse:
    titles = {product.code: product.display_title for product in deps.rt.products}
    context = page_context(
        auth,
        applications=list_applications(deps.rt, auth.user),
        product_titles=titles,
        updated=updated_applications(deps.rt, auth.user),
    )
    return render(deps, request, "applications.html", context)


@router.get("/applications/{application_id}", include_in_schema=False)
def application_page(
    request: Request, deps: Deps, auth: ClientAuth, application_id: UUID
) -> HTMLResponse:
    return _page(deps, request, auth, _card(deps, auth, application_id))


@router.get("/applications/{application_id}/status", include_in_schema=False)
def application_status(
    request: Request, deps: Deps, auth: ClientAuth, application_id: UUID
) -> HTMLResponse:
    view = _view(deps, auth, _card(deps, auth, application_id))
    return render(deps, request, "_application_status.html", page_context(auth, v=view))


@router.get("/updates", include_in_schema=False)
def updates(request: Request, deps: Deps, auth: ClientAuth) -> HTMLResponse:
    context = page_context(auth, count=count_updates(deps.rt, auth.user))
    return render(deps, request, "_updates.html", context)


type ClientAction = Callable[[Runtime, User, UUID], MoveResult]


@value_object
class ClientStep:
    """Действие клиента над заявкой и уведомление, которое покажет страница после него."""

    action: ClientAction
    toast: Toast


def _act(
    request: Request, deps: Deps, auth: ClientAuth, application_id: UUID, step: ClientStep
) -> Response:
    result = step.action(deps.rt, auth.user, application_id)
    if isinstance(result, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    if isinstance(result, Moved):
        return redirect_with_toast(f"/applications/{application_id}", step.toast)
    return _page(deps, request, auth, _card(deps, auth, application_id), result.reason)


@router.post("/applications/{application_id}/withdraw", include_in_schema=False)
def withdraw(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    application_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    step = ClientStep(action=withdraw_application, toast=Toast.WITHDRAWN)
    return _act(request, deps, auth, application_id, step)


@router.post("/applications/{application_id}/instant", include_in_schema=False)
def instant(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    application_id: UUID,
    form: Annotated[InstantForm, Depends(instant_form)],
) -> Response:
    """Замена заявки, которая ждёт специалиста, на заявку с решением сразу."""
    check_csrf(auth, form.csrf)
    result = switch_to_instant(deps.rt, auth.user, application_id, form.request_key)
    if isinstance(result, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    if isinstance(result, ApplicationCreated | ApplicationExists):
        return redirect_with_toast(f"/applications/{result.application.id}", Toast.SUBMITTED)
    reason = result.reason if isinstance(result, Refused) else "; ".join(result.reasons)
    return _page(deps, request, auth, _card(deps, auth, application_id), reason)


@router.post("/applications/{application_id}/offer/accept", include_in_schema=False)
def accept_offer(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    application_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    step = ClientStep(action=accept_counter_offer, toast=Toast.OFFER_ACCEPTED)
    return _act(request, deps, auth, application_id, step)


@router.post("/applications/{application_id}/offer/decline", include_in_schema=False)
def decline_offer(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    application_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    step = ClientStep(action=decline_counter_offer, toast=Toast.OFFER_DECLINED)
    return _act(request, deps, auth, application_id, step)


@router.get("/applications/{application_id}/contract", include_in_schema=False)
def contract_page(request: Request, deps: Deps, auth: ClientAuth, application_id: UUID) -> Response:
    card = _card(deps, auth, application_id)
    view = build_application_view(card, deps.rt.products, extended=deps.rt.extended_process)
    if not view.can_sign:
        return RedirectResponse(f"/applications/{application_id}", status_code=SEE_OTHER)
    return render(deps, request, "contract.html", page_context(auth, v=view, error=None))


@router.post("/applications/{application_id}/sign", include_in_schema=False)
def sign(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    application_id: UUID,
    form: Annotated[SignForm, Depends(sign_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    if form.agree != SIGN_CONFIRMATION:
        view = build_application_view(
            _card(deps, auth, application_id), deps.rt.products, extended=deps.rt.extended_process
        )
        error = "Подтвердите, что ознакомились с условиями договора"
        context = page_context(auth, v=view, error=error)
        return render(deps, request, "contract.html", context, status.HTTP_400_BAD_REQUEST)
    acknowledgement = Acknowledgement(read_terms=True)
    step = ClientStep(
        action=lambda rt, user, target: sign_contract(rt, user, target, acknowledgement),
        toast=Toast.SIGNED,
    )
    return _act(request, deps, auth, application_id, step)
