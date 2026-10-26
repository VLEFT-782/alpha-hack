from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.access import (
    Member,
    accept_invitation,
    decline_access,
    decline_invitation,
    grant_access,
    has_pending_request,
    invite_member,
    list_invitations,
    list_members,
    list_pending_requests,
    request_access,
)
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
from app.application.progress import updated_applications
from app.application.queries import list_applications, list_companies
from app.application.results import NoAccess, NotReady, Refused, Saved
from app.application.runtime import Runtime
from app.application.support import list_my_tickets
from app.domain.base import InvariantError, value_object
from app.domain.dossier import User
from app.domain.identity import parse_email
from app.domain.support import TicketStatus
from app.logic.statement import (
    StatementError,
    decode_statement,
    parse_statement,
    sample_statement,
    summarize,
)
from app.mocks.scenarios import SCENARIOS
from app.web.deps import ClientAuth, Deps, check_csrf
from app.web.forms import (
    ConsentForm,
    CsrfForm,
    DetailsForm,
    EmailForm,
    FieldError,
    FinanceForm,
    InnForm,
    StatementForm,
    consent_form,
    csrf_form,
    details_form,
    email_form,
    finance_form,
    inn_form,
    parse_inn_field,
    read_statement,
    statement_form,
)
from app.web.labels import MEMBER_LABELS
from app.web.render import page_context, render
from app.web.toasts import Toast, redirect_with_toast
from app.web.views import (
    DetailsValues,
    FinanceValues,
    build_company_view,
    revenue_bars,
    statement_values,
)

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER
TAKEN_ERROR = "Эта компания уже зарегистрирована другим пользователем."
REQUEST_SENT = "Запрос доступа отправлен. Компания появится в кабинете, когда владелец его одобрит."
GIVE = "give"
DECLINE = "decline"


def _company_url(company_id: UUID) -> str:
    return f"/companies/{company_id}"


def _dossier(deps: Deps, auth: ClientAuth, company_id: UUID) -> Dossier:
    dossier = load_dossier(deps.rt, auth.user, company_id)
    if isinstance(dossier, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    return dossier


@value_object
class PageProblem:
    """С чем страница компании показывается заново: ошибка или подставленные значения формы
    (тогда `message` пустое, например после разбора выписки)."""

    message: str | None
    field: str
    status_code: int
    overrides: tuple[tuple[str, object], ...] = ()


def _company_page(
    deps: Deps,
    request: Request,
    auth: ClientAuth,
    dossier: Dossier,
    problem: PageProblem | None = None,
) -> HTMLResponse:
    refresh_stale_sources(deps.rt, dossier)
    view = build_company_view(dossier)
    members = list_members(deps.rt, auth.user, dossier.company.id)
    applications = tuple(
        item
        for item in list_applications(deps.rt, auth.user)
        if item.application.company_id == dossier.company.id
    )
    open_chat = next(
        (t for t in list_my_tickets(deps.rt, auth.user) if t.status is TicketStatus.OPEN), None
    )
    context = page_context(
        auth,
        view=view,
        company_id=dossier.company.id,
        support_chat_id=open_chat.id if open_chat else None,
        members=None if isinstance(members, NoAccess) else members,
        member_labels=MEMBER_LABELS,
        applications=applications,
        error=problem.message if problem else None,
        error_field=problem.field if problem else "",
        **(dict(problem.overrides) if problem else {}),
    )
    status_code = problem.status_code if problem else status.HTTP_200_OK
    return render(deps, request, "company.html", context, status_code)


@router.get("/cabinet", include_in_schema=False)
def cabinet(request: Request, deps: Deps, auth: ClientAuth) -> HTMLResponse:
    return render(deps, request, "cabinet.html", _cabinet_context(deps, auth))


def _cabinet_context(deps: Deps, auth: ClientAuth, notice: str | None = None) -> dict[str, object]:
    return page_context(
        auth,
        companies=list_companies(deps.rt, auth.user),
        applications=list_applications(deps.rt, auth.user),
        updated=updated_applications(deps.rt, auth.user),
        invitations=list_invitations(deps.rt, auth.user),
        pending=list_pending_requests(deps.rt, auth.user),
        notice=notice,
    )


@router.get("/companies/new", include_in_schema=False)
def new_company_page(request: Request, deps: Deps, auth: ClientAuth) -> HTMLResponse:
    context = _new_context(auth, inn="")
    return render(deps, request, "company_new.html", context)


def _new_context(auth: ClientAuth, inn: str, **values: object) -> dict[str, object]:
    defaults: dict[str, object] = {"error": None, "notice": None, "taken": False}
    defaults.update(values)
    return page_context(auth, inn=inn, scenarios=SCENARIOS, **defaults)


@router.post("/companies/new", include_in_schema=False)
def new_company_submit(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    form: Annotated[InnForm, Depends(inn_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    try:
        inn = parse_inn_field(form)
    except FieldError as error:
        context = _new_context(auth, form.inn, error=error.message)
        return render(deps, request, "company_new.html", context, status.HTTP_400_BAD_REQUEST)
    result = start_company(deps.rt, auth.user, inn)
    if isinstance(result, CompanyTaken):
        if has_pending_request(deps.rt, auth.user, inn):
            context = _new_context(auth, form.inn, notice=REQUEST_SENT)
            return render(deps, request, "company_new.html", context, status.HTTP_409_CONFLICT)
        context = _new_context(auth, inn.value, error=TAKEN_ERROR, taken=True)
        return render(deps, request, "company_new.html", context, status.HTTP_409_CONFLICT)
    return RedirectResponse(_company_url(result.company.id), status_code=SEE_OTHER)


@router.get("/companies/{company_id}", include_in_schema=False)
def company_page(request: Request, deps: Deps, auth: ClientAuth, company_id: UUID) -> HTMLResponse:
    return _company_page(deps, request, auth, _dossier(deps, auth, company_id))


@router.get("/companies/{company_id}/progress", include_in_schema=False)
def company_progress(
    request: Request, deps: Deps, auth: ClientAuth, company_id: UUID
) -> HTMLResponse:
    dossier = _dossier(deps, auth, company_id)
    refresh_stale_sources(deps.rt, dossier)
    context = page_context(auth, view=build_company_view(dossier))
    return render(deps, request, "_progress.html", context)


@router.post("/companies/{company_id}/confirm", include_in_schema=False)
def confirm(
    deps: Deps,
    auth: ClientAuth,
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
    auth: ClientAuth,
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
        expenses=raw.monthly_expenses,
        active_loans=raw.active_loans,
        reserve=raw.cash_reserve,
        customer_share=raw.customer_share,
        supplier_share=raw.supplier_share,
        import_share=raw.import_share,
    )


@router.post("/companies/{company_id}/finance", include_in_schema=False)
def finance(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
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


@router.post("/companies/{company_id}/statement", include_in_schema=False)
def statement(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    form: Annotated[StatementForm, Depends(statement_form)],
) -> Response:
    """Выписка заполняет поля финансовой анкеты; сохраняет клиент обычной кнопкой."""
    check_csrf(auth, form.csrf)
    dossier = _dossier(deps, auth, company_id)
    try:
        text = decode_statement(read_statement(form.file))
        summary = summarize(parse_statement(text), dossier.company.inn.value)
    except StatementError as error:
        problem = PageProblem(
            message=error.message, field="statement", status_code=status.HTTP_400_BAD_REQUEST
        )
        return _company_page(deps, request, auth, dossier, problem)
    values = statement_values(summary, build_company_view(dossier).finance)
    extra = (
        ("finance_override", values),
        ("statement", summary),
        ("bars", revenue_bars(summary)),
    )
    filled = PageProblem(message=None, field="", status_code=status.HTTP_200_OK, overrides=extra)
    return _company_page(deps, request, auth, dossier, filled)


@router.get("/companies/{company_id}/statement/sample", include_in_schema=False)
def statement_sample(deps: Deps, auth: ClientAuth, company_id: UUID) -> Response:
    """Синтетическая выписка для показа: ИНН этой компании, 24 месяца до сегодня."""
    dossier = _dossier(deps, auth, company_id)
    inn = dossier.company.inn.value
    content = sample_statement(inn, deps.rt.clock.now().date())
    disposition = f'attachment; filename="vypiska-{inn}.txt"'
    return Response(
        content=content,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": disposition},
    )


@router.post("/companies/{company_id}/consent", include_in_schema=False)
def consent(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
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
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    result = revoke_bureau_consent(deps.rt, auth.user, company_id)
    if isinstance(result, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    if isinstance(result, NotReady):
        problem = PageProblem(
            message=result.reason, field="consent", status_code=status.HTTP_409_CONFLICT
        )
        return _company_page(deps, request, auth, _dossier(deps, auth, company_id), problem)
    return RedirectResponse(_company_url(company_id), status_code=SEE_OTHER)


@router.post("/companies/request-access", include_in_schema=False)
def request_company_access(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    form: Annotated[InnForm, Depends(inn_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    try:
        inn = parse_inn_field(form)
    except FieldError as error:
        context = _new_context(auth, form.inn, error=error.message)
        return render(deps, request, "company_new.html", context, status.HTTP_400_BAD_REQUEST)
    result = request_access(deps.rt, auth.user, inn)
    if isinstance(result, NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    message = result.reason if isinstance(result, Refused) else REQUEST_SENT
    return render(deps, request, "company_new.html", _new_context(auth, "", notice=message))


type MemberAnswer = Callable[[Runtime, User, Member], Saved | Refused | NoAccess]


def _answer_member(
    deps: Deps, auth: ClientAuth, member: Member, answer: MemberAnswer
) -> RedirectResponse:
    if isinstance(answer(deps.rt, auth.user, member), NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    return RedirectResponse(_company_url(member.company_id), status_code=SEE_OTHER)


@router.post("/companies/{company_id}/members/{member_id}/grant", include_in_schema=False)
def grant_member(
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    member_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    member = Member(company_id=company_id, user_id=member_id)
    return _answer_member(deps, auth, member, grant_access)


@router.post("/companies/{company_id}/members/{member_id}/decline", include_in_schema=False)
def decline_member(
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    member_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    member = Member(company_id=company_id, user_id=member_id)
    return _answer_member(deps, auth, member, decline_access)


@router.post("/companies/{company_id}/invite", include_in_schema=False)
def invite(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    form: Annotated[EmailForm, Depends(email_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    dossier = _dossier(deps, auth, company_id)
    try:
        email = parse_email(form.email)
    except InvariantError as error:
        problem = PageProblem(
            message=str(error), field="invite", status_code=status.HTTP_400_BAD_REQUEST
        )
        return _company_page(deps, request, auth, dossier, problem)
    if isinstance(invite_member(deps.rt, auth.user, company_id, email), NoAccess):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Компания не найдена")
    return redirect_with_toast(_company_url(company_id), Toast.INVITED)


type InvitationAnswer = Callable[[Runtime, User, UUID], Saved | Refused | NoAccess]


def _answer_invitation(
    request: Request, deps: Deps, auth: ClientAuth, company_id: UUID, answer: InvitationAnswer
) -> Response:
    result = answer(deps.rt, auth.user, company_id)
    if isinstance(result, Refused):
        context = _cabinet_context(deps, auth, notice=result.reason)
        return render(deps, request, "cabinet.html", context, status.HTTP_409_CONFLICT)
    return RedirectResponse("/cabinet", status_code=SEE_OTHER)


@router.post("/invitations/{company_id}/accept", include_in_schema=False)
def invitation_accept(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    return _answer_invitation(request, deps, auth, company_id, accept_invitation)


@router.post("/invitations/{company_id}/decline", include_in_schema=False)
def invitation_decline(
    request: Request,
    deps: Deps,
    auth: ClientAuth,
    company_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    check_csrf(auth, form.csrf)
    return _answer_invitation(request, deps, auth, company_id, decline_invitation)
