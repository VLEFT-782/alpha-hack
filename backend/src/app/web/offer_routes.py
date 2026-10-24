from dataclasses import replace
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse

from app.application.applications import (
    ApplicationCreated,
    ApplicationExists,
    SubmissionRefused,
    SubmissionRequest,
    submit_application,
)
from app.application.dossier import Dossier, load_dossier, refresh_stale_sources
from app.application.offers import OffersView, calculate_offers
from app.application.results import NoAccess
from app.application.throttle import submission_wait
from app.application.whatif import current_what_if, instant_amounts, what_if
from app.domain.base import value_object
from app.domain.credit import NeedRequest, Suitable
from app.logic.offers import filter_verdicts
from app.web.charts import RepaymentChart, build_chart
from app.web.deps import ClientAuth, Deps, check_csrf, refuse_after
from app.web.forms import (
    FieldError,
    FilterQuery,
    NeedQuery,
    OffersQuery,
    SubmissionForm,
    WhatIfQuery,
    offers_query,
    parse_need_strict,
    parse_need_tolerant,
    parse_offer_filter,
    parse_what_if,
    submission_form,
    what_if_query,
)
from app.web.render import page_context, render
from app.web.toasts import Toast, redirect_with_toast
from app.web.views import build_company_view, plan_guides

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER


def _dossier(deps: Deps, auth: ClientAuth, company_id: UUID) -> Dossier:
    dossier = load_dossier(deps.rt, auth.user, company_id)
    if isinstance(dossier, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    return dossier


def _charts(shown: OffersView | None) -> dict[str, RepaymentChart]:
    """Переплата и графики по каждому подходящему продукту; ключ — код продукта."""
    if shown is None:
        return {}
    return {
        verdict.product.code: build_chart(verdict)
        for verdict in shown.verdicts
        if isinstance(verdict, Suitable)
    }


def _offers_context(
    deps: Deps,
    auth: ClientAuth,
    dossier: Dossier,
    need: NeedRequest,
    chosen_filter: FilterQuery | None = None,
) -> dict[str, object]:
    result = calculate_offers(deps.rt.products, dossier, need, deps.rt.clock.now().date())
    current = current_what_if(dossier)
    chosen = parse_offer_filter(chosen_filter or FilterQuery(), deps.rt.products)
    shown = (
        replace(result, verdicts=filter_verdicts(result.verdicts, chosen))
        if isinstance(result, OffersView)
        else None
    )
    return page_context(
        auth,
        view=build_company_view(dossier),
        offers=shown,
        offers_total=len(result.verdicts) if isinstance(result, OffersView) else 0,
        suitable_total=(
            sum(isinstance(v, Suitable) for v in result.verdicts)
            if isinstance(result, OffersView)
            else 0
        ),
        offer_filter=chosen,
        products=deps.rt.products,
        guides=plan_guides(result, dossier.company.id),
        charts=_charts(shown),
        need=need,
        bounds=deps.bounds,
        request_keys={product.code: deps.rt.ids.new_token() for product in deps.rt.products},
        error=None,
        instant=dict(instant_amounts(deps.rt, dossier, need.term)),
        current=current,
        change=current,
        comparison=what_if(deps.rt, dossier, need, current),
        misread=False,
    )


@router.get("/companies/{company_id}/offers", include_in_schema=False)
def offers_page(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    query: Annotated[OffersQuery, Depends(offers_query)],
) -> HTMLResponse:
    dossier = _dossier(deps, auth, company_id)
    refresh_stale_sources(deps.rt, dossier)
    need = parse_need_tolerant(query.need, deps.bounds)
    context = _offers_context(deps, auth, dossier, need, query.filters)
    return render(deps, request, "offers.html", context)


@router.get("/companies/{company_id}/offers/list", include_in_schema=False)
def offers_list(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    query: Annotated[OffersQuery, Depends(offers_query)],
) -> HTMLResponse:
    dossier = _dossier(deps, auth, company_id)
    need = parse_need_tolerant(query.need, deps.bounds)
    context = _offers_context(deps, auth, dossier, need, query.filters)
    return render(deps, request, "_offers_list.html", context)


@router.get("/companies/{company_id}/offers/what-if", include_in_schema=False)
def offers_what_if(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    values: Annotated[WhatIfQuery, Depends(what_if_query)],
) -> HTMLResponse:
    """Сравнение «сейчас → если»: ничего не сохраняет (docs/features/what-if/spec.md)."""
    dossier = _dossier(deps, auth, company_id)
    need = parse_need_tolerant(values.need, deps.bounds)
    current = current_what_if(dossier)
    parsed = parse_what_if(values, current)
    context = page_context(
        auth,
        view=build_company_view(dossier),
        need=need,
        current=current,
        change=parsed.change,
        comparison=what_if(deps.rt, dossier, need, parsed.change),
        misread=parsed.misread,
    )
    return render(deps, request, "_what_if.html", context)


@router.post("/companies/{company_id}/applications", include_in_schema=False)
def create_application(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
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
    refuse_after(submission_wait(deps.rt, auth.user, submission))
    result = submit_application(deps.rt, auth.user, submission)
    match result:
        case ApplicationCreated() | ApplicationExists():
            return redirect_with_toast(f"/applications/{result.application.id}", Toast.SUBMITTED)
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
    deps: Deps, request: Request, auth: ClientAuth, company_id: UUID, refusal: Refusal
) -> HTMLResponse:
    dossier = _dossier(deps, auth, company_id)
    chosen = refusal.need or parse_need_tolerant(NeedQuery(amount="", term=""), deps.bounds)
    context = _offers_context(deps, auth, dossier, chosen)
    context["error"] = "Заявку отправить не удалось: " + "; ".join(refusal.reasons)
    return render(deps, request, "offers.html", context, status.HTTP_409_CONFLICT)
