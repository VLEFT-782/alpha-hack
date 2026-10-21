from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.company_steps import (
    CompanyTaken,
    confirm_company,
    decline_bureau_consent,
    give_bureau_consent,
    revoke_bureau_consent,
    save_company_details,
    save_finance,
    start_company,
)
from app.application.dossier import Dossier, load_dossier, refresh_stale_sources
from app.application.forms import parse_company_details, parse_finance
from app.application.queries import list_companies
from app.application.results import NoAccess, NotReady
from app.domain.base import InvariantError, value_object
from app.mocks.scenarios import SCENARIOS
from app.web.deps import Auth, Deps, check_csrf
from app.web.forms import (
    ConsentForm,
    CsrfForm,
    DetailsForm,
    FieldError,
    FinanceForm,
    InnForm,
    consent_form,
    csrf_form,
    details_form,
    finance_form,
    inn_form,
    parse_inn_field,
)
from app.web.render import page_context, render
from app.web.views import DetailsValues, FinanceValues, build_company_view

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER
TAKEN_ERROR = (
    "Эта компания уже зарегистрирована другим пользователем. "
    "Запрос доступа к чужой компании появится в следующей версии."
)
GIVE = "give"
DECLINE = "decline"


def _company_url(company_id: UUID) -> str:
    return f"/companies/{company_id}"


def _dossier(deps: Deps, auth: Auth, company_id: UUID) -> Dossier:
    dossier = load_dossier(deps.rt, auth.user, company_id)
    if isinstance(dossier, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    return dossier


@value_object
class PageProblem:
    """Ошибка, с которой страница компании показывается заново."""

    message: str
    field: str
    status_code: int
    overrides: tuple[tuple[str, object], ...] = ()


def _company_page(
    deps: Deps,
    request: Request,
    auth: Auth,
    dossier: Dossier,
    problem: PageProblem | None = None,
) -> HTMLResponse:
    refresh_stale_sources(deps.rt, dossier)
    view = build_company_view(dossier)
    context = page_context(
        auth,
        view=view,
        error=problem.message if problem else None,
        error_field=problem.field if problem else "",
        **(dict(problem.overrides) if problem else {}),
    )
    status_code = problem.status_code if problem else status.HTTP_200_OK
    return render(deps, request, "company.html", context, status_code)


@router.get("/cabinet", include_in_schema=False)
def cabinet(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    companies = list_companies(deps.rt, auth.user)
    return render(deps, request, "cabinet.html", page_context(auth, companies=companies))


@router.get("/companies/new", include_in_schema=False)
def new_company_page(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    context = page_context(auth, error=None, inn="", scenarios=SCENARIOS)
    return render(deps, request, "company_new.html", context)


@router.post("/companies/new", include_in_schema=False)
def new_company_submit(
    request: Request,
    deps: Deps,
    auth: Auth,
    form: Annotated[InnForm, Depends(inn_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    try:
        inn = parse_inn_field(form)
    except FieldError as error:
        context = page_context(auth, error=error.message, inn=form.inn, scenarios=SCENARIOS)
        return render(deps, request, "company_new.html", context, status.HTTP_400_BAD_REQUEST)
    result = start_company(deps.rt, auth.user, inn)
    if isinstance(result, CompanyTaken):
        context = page_context(auth, error=TAKEN_ERROR, inn=form.inn, scenarios=SCENARIOS)
        return render(deps, request, "company_new.html", context, status.HTTP_409_CONFLICT)
    return RedirectResponse(_company_url(result.company.id), status_code=SEE_OTHER)


@router.get("/companies/{company_id}", include_in_schema=False)
def company_page(request: Request, deps: Deps, auth: Auth, company_id: UUID) -> HTMLResponse:
    return _company_page(deps, request, auth, _dossier(deps, auth, company_id))


@router.get("/companies/{company_id}/progress", include_in_schema=False)
def company_progress(request: Request, deps: Deps, auth: Auth, company_id: UUID) -> HTMLResponse:
    dossier = _dossier(deps, auth, company_id)
    refresh_stale_sources(deps.rt, dossier)
    context = page_context(auth, view=build_company_view(dossier))
    return render(deps, request, "_progress.html", context)


@router.post("/companies/{company_id}/confirm", include_in_schema=False)
def confirm(
    deps: Deps,
    auth: Auth,
    company_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    result = confirm_company(deps.rt, auth.user, company_id)
    if isinstance(result, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    return RedirectResponse(_company_url(company_id), status_code=SEE_OTHER)


def _details_values(form: DetailsForm) -> DetailsValues:
    raw = form.raw
    return DetailsValues(
        role=raw.role,
        city=raw.city,
        employees=raw.employees,
        tax_system=raw.tax_system,
        role_text="",
        tax_text="",
    )


@router.post("/companies/{company_id}/details", include_in_schema=False)
def details(
    request: Request,
    deps: Deps,
    auth: Auth,
    company_id: UUID,
    form: Annotated[DetailsForm, Depends(details_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    dossier = _dossier(deps, auth, company_id)
    try:
        parsed = parse_company_details(form.raw)
    except InvariantError as error:
        problem = PageProblem(
            message=str(error),
            field="details",
            status_code=status.HTTP_400_BAD_REQUEST,
            overrides=(("details_override", _details_values(form)),),
        )
        return _company_page(deps, request, auth, dossier, problem)
    save_company_details(deps.rt, auth.user, company_id, parsed)
    return RedirectResponse(_company_url(company_id), status_code=SEE_OTHER)


def _finance_values(form: FinanceForm) -> FinanceValues:
    raw = form.raw
    return FinanceValues(
        revenue=raw.revenue_12m,
        previous=raw.revenue_previous_12m,
        tax_debt=raw.has_tax_debt,
        has_loans=raw.has_loans,
        payments=raw.monthly_payments,
        balance=raw.debt_balance,
    )


@router.post("/companies/{company_id}/finance", include_in_schema=False)
def finance(
    request: Request,
    deps: Deps,
    auth: Auth,
    company_id: UUID,
    form: Annotated[FinanceForm, Depends(finance_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    dossier = _dossier(deps, auth, company_id)
    try:
        parsed = parse_finance(form.raw)
    except InvariantError as error:
        problem = PageProblem(
            message=str(error),
            field="finance",
            status_code=status.HTTP_400_BAD_REQUEST,
            overrides=(("finance_override", _finance_values(form)),),
        )
        return _company_page(deps, request, auth, dossier, problem)
    save_finance(deps.rt, auth.user, company_id, parsed)
    return RedirectResponse(_company_url(company_id), status_code=SEE_OTHER)


@router.post("/companies/{company_id}/consent", include_in_schema=False)
def consent(
    request: Request,
    deps: Deps,
    auth: Auth,
    company_id: UUID,
    form: Annotated[ConsentForm, Depends(consent_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    if form.decision == GIVE:
        result = give_bureau_consent(deps.rt, auth.user, company_id)
    elif form.decision == DECLINE:
        result = decline_bureau_consent(deps.rt, auth.user, company_id)
    else:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Неизвестное решение")
    if isinstance(result, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    if isinstance(result, NotReady):
        dossier = _dossier(deps, auth, company_id)
        problem = PageProblem(
            message=result.reason, field="consent", status_code=status.HTTP_409_CONFLICT
        )
        return _company_page(deps, request, auth, dossier, problem)
    return RedirectResponse(_company_url(company_id), status_code=SEE_OTHER)


@router.post("/companies/{company_id}/consent/revoke", include_in_schema=False)
def consent_revoke(
    deps: Deps,
    auth: Auth,
    company_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    result = revoke_bureau_consent(deps.rt, auth.user, company_id)
    if isinstance(result, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    return RedirectResponse(_company_url(company_id), status_code=SEE_OTHER)
