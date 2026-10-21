from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.applications import (
    ApplicationCreated,
    ApplicationExists,
    SubmissionRefused,
    SubmissionRequest,
    submit_application,
)
from app.application.dossier import Dossier, load_dossier, refresh_stale_sources
from app.application.offers import OffersView, calculate_offers
from app.application.queries import get_application, list_applications
from app.application.results import NoAccess
from app.domain.base import value_object
from app.domain.credit import NeedRequest
from app.web.deps import Auth, Deps, check_csrf
from app.web.forms import (
    FieldError,
    NeedQuery,
    SubmissionForm,
    need_query,
    parse_need_strict,
    parse_need_tolerant,
    submission_form,
)
from app.web.render import page_context, render
from app.web.views import build_company_view

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER


def _dossier(deps: Deps, auth: Auth, company_id: UUID) -> Dossier:
    dossier = load_dossier(deps.rt, auth.user, company_id)
    if isinstance(dossier, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    return dossier


def _offers_context(
    deps: Deps, auth: Auth, dossier: Dossier, need: NeedRequest
) -> dict[str, object]:
    result = calculate_offers(deps.rt.products, dossier, need, deps.rt.clock.now().date())
    return page_context(
        auth,
        view=build_company_view(dossier),
        offers=result if isinstance(result, OffersView) else None,
        need=need,
        bounds=deps.bounds,
        request_key=deps.rt.ids.new_token(),
        error=None,
    )


@router.get("/companies/{company_id}/offers", include_in_schema=False)
def offers_page(
    request: Request,
    deps: Deps,
    auth: Auth,
    company_id: UUID,
    query: Annotated[NeedQuery, Depends(need_query)],
) -> HTMLResponse:
    dossier = _dossier(deps, auth, company_id)
    refresh_stale_sources(deps.rt, dossier)
    need = parse_need_tolerant(query, deps.bounds)
    return render(deps, request, "offers.html", _offers_context(deps, auth, dossier, need))


@router.get("/companies/{company_id}/offers/list", include_in_schema=False)
def offers_list(
    request: Request,
    deps: Deps,
    auth: Auth,
    company_id: UUID,
    query: Annotated[NeedQuery, Depends(need_query)],
) -> HTMLResponse:
    dossier = _dossier(deps, auth, company_id)
    need = parse_need_tolerant(query, deps.bounds)
    return render(deps, request, "_offers_list.html", _offers_context(deps, auth, dossier, need))


@router.post("/companies/{company_id}/applications", include_in_schema=False)
def create_application(
    request: Request,
    deps: Deps,
    auth: Auth,
    company_id: UUID,
    form: Annotated[SubmissionForm, Depends(submission_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    try:
        need = parse_need_strict(form.amount, form.term)
    except FieldError as error:
        return _refused(
            deps, request, auth, company_id, Refusal(reasons=(error.message,), need=None)
        )
    submission = SubmissionRequest(
        company_id=company_id,
        product_code=form.product_code,
        need=need,
        request_key=form.request_key,
    )
    result = submit_application(deps.rt, auth.user, submission)
    match result:
        case ApplicationCreated() | ApplicationExists():
            return RedirectResponse(f"/applications/{result.application.id}", status_code=SEE_OTHER)
        case SubmissionRefused():
            refusal = Refusal(reasons=result.reasons, need=need)
            return _refused(deps, request, auth, company_id, refusal)
        case NoAccess():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")


@value_object
class Refusal:
    reasons: tuple[str, ...]
    need: NeedRequest | None


def _refused(
    deps: Deps, request: Request, auth: Auth, company_id: UUID, refusal: Refusal
) -> HTMLResponse:
    dossier = _dossier(deps, auth, company_id)
    chosen = refusal.need or parse_need_tolerant(NeedQuery(amount="", term=""), deps.bounds)
    context = _offers_context(deps, auth, dossier, chosen)
    context["error"] = "Заявку отправить не удалось: " + "; ".join(refusal.reasons)
    return render(deps, request, "offers.html", context, status.HTTP_409_CONFLICT)


@router.get("/applications/{application_id}", include_in_schema=False)
def application_page(
    request: Request, deps: Deps, auth: Auth, application_id: UUID
) -> HTMLResponse:
    card = get_application(deps.rt, auth.user, application_id)
    if isinstance(card, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    with deps.rt.storage.transaction() as repos:
        decisions = repos.applications.decisions_for(application_id)
    return render(
        deps,
        request,
        "application.html",
        page_context(auth, card=card, decisions=decisions),
    )


@router.get("/applications", include_in_schema=False)
def applications_page(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    cards = list_applications(deps.rt, auth.user)
    return render(deps, request, "applications.html", page_context(auth, applications=cards))
