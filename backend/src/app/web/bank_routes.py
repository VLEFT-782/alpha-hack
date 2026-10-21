"""Рабочее место кредитного специалиста (/bank/applications) и журнал аудита (/bank/audit)."""

from decimal import Decimal, InvalidOperation
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.lifecycle import Moved
from app.application.results import Forbidden, NoAccess, Refused
from app.application.review import (
    BankCard,
    OfficerDecision,
    OfficerOutcome,
    ReviewResult,
    decide_application,
    get_bank_card,
    recent_audit,
    release_application,
    review_queue,
    take_application,
)
from app.domain.base import InvariantError
from app.domain.money import Money, TermMonths
from app.web.deps import Auth, Deps, OfficerAuth, check_csrf
from app.web.forms import CsrfForm, DecisionForm, csrf_form, decision_form
from app.web.render import page_context, render
from app.web.views import product_title, totals_of

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER
AUDIT_LIMIT = 100


def _card(deps: Deps, auth: OfficerAuth, application_id: UUID) -> BankCard:
    card = get_bank_card(deps.rt, auth.user, application_id)
    if isinstance(card, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел для кредитных специалистов")
    if isinstance(card, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    return card


@router.get("/bank/applications", include_in_schema=False)
def queue_page(request: Request, deps: Deps, auth: OfficerAuth) -> HTMLResponse:
    queue = review_queue(deps.rt, auth.user)
    if isinstance(queue, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел для кредитных специалистов")
    titles = {product.code: product.title for product in deps.rt.products}
    return render(deps, request, "bank_queue.html", page_context(auth, queue=queue, titles=titles))


def _card_page(
    deps: Deps,
    request: Request,
    auth: OfficerAuth,
    application_id: UUID,
    error: str | None = None,
) -> HTMLResponse:
    card = _card(deps, auth, application_id)
    context = page_context(
        auth,
        card=card,
        error=error,
        product_name=product_title(deps.rt.products, card.application.product_code),
        totals=totals_of(card.application.terms),
    )
    code = status.HTTP_409_CONFLICT if error else status.HTTP_200_OK
    return render(deps, request, "bank_card.html", context, code)


@router.get("/bank/applications/{application_id}", include_in_schema=False)
def card_page(
    request: Request, deps: Deps, auth: OfficerAuth, application_id: UUID
) -> HTMLResponse:
    return _card_page(deps, request, auth, application_id)


@router.get("/bank/applications/{application_id}/status", include_in_schema=False)
def card_status(
    request: Request, deps: Deps, auth: OfficerAuth, application_id: UUID
) -> HTMLResponse:
    context = page_context(auth, card=_card(deps, auth, application_id))
    return render(deps, request, "_bank_status.html", context)


def _after(
    deps: Deps, request: Request, auth: OfficerAuth, application_id: UUID, result: ReviewResult
) -> Response:
    if isinstance(result, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел для кредитных специалистов")
    if isinstance(result, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    if isinstance(result, Refused):
        return _card_page(deps, request, auth, application_id, result.reason)
    return RedirectResponse(f"/bank/applications/{application_id}", status_code=SEE_OTHER)


@router.post("/bank/applications/{application_id}/take", include_in_schema=False)
def take(
    request: Request,
    deps: Deps,
    auth: OfficerAuth,
    application_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    result = take_application(deps.rt, auth.user, application_id)
    return _after(deps, request, auth, application_id, result)


@router.post("/bank/applications/{application_id}/release", include_in_schema=False)
def release(
    request: Request,
    deps: Deps,
    auth: OfficerAuth,
    application_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    result = release_application(deps.rt, auth.user, application_id)
    if isinstance(result, Moved):
        return RedirectResponse("/bank/applications", status_code=SEE_OTHER)
    return _after(deps, request, auth, application_id, result)


def parse_decision(form: DecisionForm) -> OfficerDecision:
    """Решение специалиста из формы; сумма и срок нужны только для других условий."""
    outcome = OfficerOutcome(form.outcome)
    if outcome is not OfficerOutcome.COUNTER:
        return OfficerDecision(outcome=outcome, note=form.note)
    try:
        amount = Money(amount=Decimal(form.amount.replace(" ", "")))
        term = TermMonths(value=int(form.term))
    except (InvalidOperation, ValueError) as error:
        raise InvariantError("Укажите сумму и срок цифрами") from error
    return OfficerDecision(outcome=outcome, note=form.note, amount=amount, term=term)


@router.post("/bank/applications/{application_id}/decision", include_in_schema=False)
def decision(
    request: Request,
    deps: Deps,
    auth: OfficerAuth,
    application_id: UUID,
    form: Annotated[DecisionForm, Depends(decision_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    try:
        parsed = parse_decision(form)
    except (InvariantError, ValueError) as error:
        return _card_page(deps, request, auth, application_id, str(error))
    result = decide_application(deps.rt, auth.user, application_id, parsed)
    return _after(deps, request, auth, application_id, result)


@router.get("/bank/audit", include_in_schema=False)
def audit_page(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    lines = recent_audit(deps.rt, auth.user, AUDIT_LIMIT)
    if isinstance(lines, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел доступен только сотрудникам банка")
    return render(deps, request, "audit.html", page_context(auth, lines=lines))
