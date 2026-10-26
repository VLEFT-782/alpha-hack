from dataclasses import replace
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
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
from app.domain.credit import NeedRequest, OfferVerdict, Suitable
from app.logic.market import basket_view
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
from app.web.views import build_company_view, plan_guides, shared_plan

FEED_PAGE = 12
MAX_OFFSET = 1000

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER


def _dossier(deps: Deps, auth: ClientAuth, company_id: UUID) -> Dossier:
    dossier = load_dossier(deps.rt, auth.user, company_id)
    if isinstance(dossier, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    return dossier


def _charts(verdicts: tuple[OfferVerdict, ...]) -> dict[str, RepaymentChart]:
    """Переплата и графики по подходящим предложениям на экране; ключ — `verdict.key`."""
    return {
        verdict.key: build_chart(verdict) for verdict in verdicts if isinstance(verdict, Suitable)
    }


def _more_url(request: Request, next_start: object, *, list_path: bool = False) -> str | None:
    """Адрес следующей порции ленты: те же параметры запроса и сдвиг."""
    if not isinstance(next_start, int):
        return None
    path = request.url.path + ("/list" if list_path else "")
    params = [(k, v) for k, v in request.query_params.multi_items() if k != "offset"]
    return f"{path}?{urlencode([*params, ('offset', str(next_start))])}"


def _offers_context(  # noqa: PLR0913, PLR0917 — контекст страницы собирается из этих частей
    deps: Deps,
    auth: ClientAuth,
    dossier: Dossier,
    need: NeedRequest,
    chosen_filter: FilterQuery | None = None,
    feed_start: int = 0,
) -> dict[str, object]:
    result = calculate_offers(deps.rt.products, dossier, need, deps.rt.clock.now().date())
    current = current_what_if(dossier)
    chosen = parse_offer_filter(chosen_filter or FilterQuery(), deps.rt.products)
    if not deps.rt.extended_process:
        chosen = replace(chosen, instant_only=False)  # решения сразу в режиме спецификации нет
    instant = dict(instant_amounts(deps.rt, dossier, need.term))
    shown = (
        replace(result, verdicts=filter_verdicts(result.verdicts, chosen, instant))
        if isinstance(result, OffersView)
        else None
    )
    guides = plan_guides(result, dossier.company.id)
    own_products = tuple(p for p in deps.rt.products if not p.partner)
    basket = basket_view(shown.verdicts, chosen.sort) if isinstance(shown, OffersView) else None
    feed = basket.feed if basket is not None else ()
    page = feed[feed_start : feed_start + FEED_PAGE]
    next_start = feed_start + FEED_PAGE if feed_start + FEED_PAGE < len(feed) else None
    return page_context(
        auth,
        view=build_company_view(dossier),
        offers=shown,
        offers_total=len({v.product.code for v in result.verdicts})
        if isinstance(result, OffersView)
        else 0,
        suitable_total=sum(isinstance(v, Suitable) for v in result.verdicts)
        if isinstance(result, OffersView)
        else 0,
        offer_filter=chosen,
        products=own_products,
        guides=guides,
        market_info=deps.rt.market.info() if deps.rt.market is not None else None,
        basket=basket,
        feed_page=page,
        feed_total=len(feed),
        next_start=next_start,
        shared_plan=shared_plan(
            guides,
            {product.code: product.display_title for product in deps.rt.products},
            tuple(dict.fromkeys(v.product.code for v in shown.verdicts))
            if isinstance(shown, OffersView)
            else (),
        ),
        charts=_charts(page),
        need=need,
        bounds=deps.bounds,
        request_keys={product.code: deps.rt.ids.new_token() for product in deps.rt.products},
        error=None,
        instant=instant,
        instant_filter=deps.rt.extended_process,
        banks=sorted({product.bank for product in deps.rt.products}),
        current=current,
        change=current,
        comparison=what_if(deps.rt, dossier, need, current) if feed_start == 0 else None,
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
    context["more_url"] = _more_url(request, context.get("next_start"), list_path=True)
    return render(deps, request, "offers.html", context)


@router.get("/companies/{company_id}/offers/list", include_in_schema=False)
def offers_list(  # noqa: PLR0913, PLR0917 — зависимости маршрута и параметры запроса
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    query: Annotated[OffersQuery, Depends(offers_query)],
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> HTMLResponse:
    """Лента кредитов: первая порция целиком, следующие порции подгружаются по мере прокрутки."""
    dossier = _dossier(deps, auth, company_id)
    need = parse_need_tolerant(query.need, deps.bounds)
    context = _offers_context(deps, auth, dossier, need, query.filters, offset)
    context["more_url"] = _more_url(request, context.get("next_start"))
    template = "_offers_list.html" if offset == 0 else "_offers_more.html"
    return render(deps, request, template, context)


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
