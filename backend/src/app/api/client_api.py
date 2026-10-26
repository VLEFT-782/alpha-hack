"""JSON API клиента: вход, компания и досье, предложения, заявка (docs/architecture/api.md)."""

import math
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.presenters import application_out, dossier_out, offers_out, user_out
from app.api.schemas import (
    ApplicationOut,
    CompanySummaryOut,
    ConsentIn,
    DetailsIn,
    DossierOut,
    ErrorOut,
    FinanceIn,
    InnIn,
    LoginIn,
    OffersOut,
    RefusalOut,
    RegisterIn,
    SignIn,
    SubmissionIn,
    TokenOut,
    UserOut,
)
from app.application.accounts import (
    AuthContext,
    EmailTaken,
    LoggedIn,
    LoginLocked,
    Password,
    RegistrationData,
    find_auth,
    login,
    logout,
    open_session,
    register_user,
)
from app.application.applications import (
    ApplicationCreated,
    ApplicationExists,
    SubmissionRefused,
    SubmissionRequest,
    submit_application,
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
from app.application.forms import (
    RawCompanyDetails,
    RawFinanceForm,
    parse_company_details,
    parse_finance,
)
from app.application.lifecycle import (
    Acknowledgement,
    Moved,
    MoveResult,
    accept_counter_offer,
    decline_counter_offer,
    sign_contract,
    withdraw_application,
)
from app.application.offers import OffersView, calculate_offers, default_need
from app.application.queries import get_application, list_applications, list_companies
from app.application.results import NoAccess, NotReady, Saved
from app.application.runtime import Runtime
from app.application.throttle import submission_wait
from app.domain.base import InvariantError
from app.domain.credit import Application, NeedRequest
from app.domain.dossier import User
from app.domain.identity import parse_email, parse_inn, parse_person_name, parse_phone
from app.domain.money import Money, TermMonths
from app.web.deps import Deps, refuse_after
from app.web.limits import client_address

router = APIRouter(prefix="/api/v1")
bearer = HTTPBearer(auto_error=False, description="Токен из POST /api/v1/auth/login")
NOT_FOUND = "Не найдено"
UNAUTHORIZED = {"model": ErrorOut, "description": "Нет токена или он истёк"}
NOT_FOUND_RESPONSE = {"model": ErrorOut, "description": "Объекта нет или нет доступа"}
CONFLICT = {"model": ErrorOut, "description": "Сейчас это действие недоступно"}
INVALID = {"model": ErrorOut, "description": "Данные не прошли проверку"}
CLOSED = {"model": ErrorOut, "description": "Регистрация закрыта"}


def api_auth(
    deps: Deps, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
) -> AuthContext:
    auth = find_auth(deps.rt, credentials.credentials) if credentials else None
    if auth is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Нужен действующий токен: POST /api/v1/auth/login",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return auth


ApiAuth = Annotated[AuthContext, Depends(api_auth)]


def api_client(auth: ApiAuth) -> AuthContext:
    if auth.user.is_staff:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Метод для клиентов")
    return auth


ClientApi = Annotated[AuthContext, Depends(api_client)]


def not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)


def conflict(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, detail)


def invalid(error: InvariantError) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error))


@router.post(
    "/auth/register",
    status_code=status.HTTP_201_CREATED,
    operation_id="register",
    summary="Регистрация клиента",
    tags=["Вход"],
    responses={403: CLOSED, 409: CONFLICT, 422: INVALID},
)
def register(deps: Deps, body: RegisterIn) -> TokenOut:
    if not body.personal_data_consent:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Нужно согласие на обработку персональных данных"
        )
    try:
        data = RegistrationData(
            email=parse_email(body.email),
            password=Password(value=body.password),
            name=parse_person_name(body.last_name, body.first_name, body.patronymic),
            phone=parse_phone(body.phone),
        )
    except InvariantError as error:
        raise invalid(error) from error
    result = register_user(deps.rt, data)
    if isinstance(result, EmailTaken):
        raise conflict("Этот адрес уже зарегистрирован")
    session = open_session(deps.rt, result.user)
    return TokenOut(token=session.token, user=user_out(result.user))


@router.post(
    "/auth/login",
    operation_id="login",
    summary="Вход: токен для остальных вызовов",
    tags=["Вход"],
    responses={401: UNAUTHORIZED, 429: {"model": ErrorOut, "description": "Вход временно закрыт"}},
)
def api_login(request: Request, deps: Deps, body: LoginIn) -> TokenOut:
    try:
        email = parse_email(body.email)
    except InvariantError as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Неверный адрес или пароль") from error
    result = login(deps.rt, email, body.password, client_address(request, deps.trusted_proxies))
    if isinstance(result, LoginLocked):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Слишком много попыток, подождите и повторите",
            headers={"Retry-After": str(max(1, math.ceil(result.retry_after.total_seconds())))},
        )
    if not isinstance(result, LoggedIn):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Неверный адрес или пароль")
    return TokenOut(token=result.token, user=user_out(result.user))


@router.post(
    "/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="logout",
    summary="Выход: токен перестаёт действовать",
    tags=["Вход"],
    responses={401: UNAUTHORIZED},
)
def api_logout(
    deps: Deps, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
) -> Response:
    if credentials is not None:
        logout(deps.rt, credentials.credentials)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/me",
    operation_id="me",
    summary="Текущий пользователь",
    tags=["Вход"],
    responses={401: UNAUTHORIZED},
)
def me(auth: ApiAuth) -> UserOut:
    return user_out(auth.user)


@router.get(
    "/companies",
    operation_id="listCompanies",
    summary="Компании пользователя",
    tags=["Компания"],
    responses={401: UNAUTHORIZED},
)
def companies(deps: Deps, auth: ClientApi) -> list[CompanySummaryOut]:
    return [
        CompanySummaryOut(
            id=item.company.id,
            inn=item.company.inn.value,
            title=item.title,
            can_submit=item.can_submit,
            stop=item.stop,
        )
        for item in list_companies(deps.rt, auth.user)
    ]


def _dossier(rt: Runtime, user: User, company_id: UUID) -> Dossier:
    dossier = load_dossier(rt, user, company_id)
    if isinstance(dossier, NoAccess):
        raise not_found()
    return dossier


@router.post(
    "/companies",
    status_code=status.HTTP_201_CREATED,
    operation_id="addCompany",
    summary="Добавить компанию по ИНН; данные реестра загружаются в фоне",
    tags=["Компания"],
    responses={401: UNAUTHORIZED, 409: CONFLICT, 422: INVALID},
)
def add_company(deps: Deps, auth: ClientApi, body: InnIn) -> DossierOut:
    try:
        inn = parse_inn(body.inn)
    except InvariantError as error:
        raise invalid(error) from error
    result = start_company(deps.rt, auth.user, inn)
    if isinstance(result, CompanyTaken):
        raise conflict("Компания уже зарегистрирована другим пользователем: запросите доступ")
    return dossier_out(_dossier(deps.rt, auth.user, result.company.id))


@router.get(
    "/companies/{company_id}",
    operation_id="getCompany",
    summary="Досье компании: факты, что мешает подать заявку",
    tags=["Компания"],
    responses={401: UNAUTHORIZED, 404: NOT_FOUND_RESPONSE},
)
def get_company(deps: Deps, auth: ClientApi, company_id: UUID) -> DossierOut:
    dossier = _dossier(deps.rt, auth.user, company_id)
    refresh_stale_sources(deps.rt, dossier)
    return dossier_out(dossier)


def _saved(result: Saved | NoAccess | NotReady) -> None:
    if isinstance(result, NoAccess):
        raise not_found()
    if isinstance(result, NotReady):
        raise conflict(result.reason)


@router.post(
    "/companies/{company_id}/confirm",
    operation_id="confirmCompany",
    summary="Подтвердить, что это моя компания",
    tags=["Компания"],
    responses={401: UNAUTHORIZED, 404: NOT_FOUND_RESPONSE, 409: CONFLICT},
)
def confirm(deps: Deps, auth: ClientApi, company_id: UUID) -> DossierOut:
    _saved(confirm_company(deps.rt, auth.user, company_id))
    return dossier_out(_dossier(deps.rt, auth.user, company_id))


@router.put(
    "/companies/{company_id}/details",
    operation_id="saveDetails",
    summary="Сведения о компании (анкета 2)",
    tags=["Компания"],
    responses={401: UNAUTHORIZED, 404: NOT_FOUND_RESPONSE, 422: INVALID},
)
def details(deps: Deps, auth: ClientApi, company_id: UUID, body: DetailsIn) -> DossierOut:
    raw = RawCompanyDetails(
        role=body.role, city=body.city, employees=str(body.employees), tax_system=body.tax_system
    )
    try:
        parsed = parse_company_details(raw)
    except InvariantError as error:
        raise invalid(error) from error
    _saved(save_company_details(deps.rt, auth.user, company_id, parsed))
    return dossier_out(_dossier(deps.rt, auth.user, company_id))


type ConsentAction = Callable[[Runtime, User, UUID], Saved | NoAccess | NotReady]
CONSENT_ACTIONS: Mapping[str, ConsentAction] = MappingProxyType(
    {
        "give": give_bureau_consent,
        "decline": decline_bureau_consent,
        "revoke": revoke_bureau_consent,
    }
)


@router.post(
    "/companies/{company_id}/bureau-consent",
    operation_id="bureauConsent",
    summary="Согласие на запрос в БКИ: дать, отказать, отозвать",
    tags=["Компания"],
    responses={401: UNAUTHORIZED, 404: NOT_FOUND_RESPONSE, 409: CONFLICT},
)
def consent(deps: Deps, auth: ClientApi, company_id: UUID, body: ConsentIn) -> DossierOut:
    _saved(CONSENT_ACTIONS[body.decision](deps.rt, auth.user, company_id))
    return dossier_out(_dossier(deps.rt, auth.user, company_id))


@router.put(
    "/companies/{company_id}/finance",
    operation_id="saveFinance",
    summary="Финансовая анкета (анкета 4)",
    tags=["Компания"],
    responses={401: UNAUTHORIZED, 404: NOT_FOUND_RESPONSE, 422: INVALID},
)
def finance(deps: Deps, auth: ClientApi, company_id: UUID, body: FinanceIn) -> DossierOut:
    raw = RawFinanceForm(
        revenue_12m=body.revenue_12m,
        revenue_previous_12m=body.revenue_previous_12m,
        has_tax_debt="yes" if body.has_tax_debt else "no",
        has_loans="yes" if body.has_loans else "no",
        monthly_payments=body.monthly_payments,
        debt_balance=body.debt_balance,
        monthly_expenses=body.monthly_expenses,
        active_loans=body.active_loans,
        cash_reserve=body.cash_reserve,
        customer_share=body.customer_share,
        supplier_share=body.supplier_share,
        import_share=body.import_share,
    )
    try:
        parsed = parse_finance(raw)
    except InvariantError as error:
        raise invalid(error) from error
    _saved(save_finance(deps.rt, auth.user, company_id, parsed))
    return dossier_out(_dossier(deps.rt, auth.user, company_id))


def parse_need(amount: str, term: int) -> NeedRequest:
    try:
        return NeedRequest(amount=Money(amount=Decimal(amount)), term=TermMonths(value=term))
    except InvalidOperation as error:
        raise InvariantError("Сумма указывается числом") from error


@router.get(
    "/companies/{company_id}/offers",
    operation_id="listOffers",
    summary="Подбор продуктов под сумму и срок",
    tags=["Предложения"],
    responses={401: UNAUTHORIZED, 404: NOT_FOUND_RESPONSE, 409: CONFLICT, 422: INVALID},
)
def offers(
    deps: Deps,
    auth: ClientApi,
    company_id: UUID,
    amount: Annotated[str | None, Query(examples=["1000000"])] = None,
    term_months: Annotated[int | None, Query(ge=1, le=120, examples=[24])] = None,
) -> OffersOut:
    default = default_need(deps.bounds)
    try:
        need = parse_need(amount or default.amount.text(), term_months or default.term.value)
    except InvariantError as error:
        raise invalid(error) from error
    dossier = _dossier(deps.rt, auth.user, company_id)
    view = calculate_offers(deps.rt.products, dossier, need, deps.rt.clock.now().date())
    if not isinstance(view, OffersView):
        stop = dossier.readiness.stop
        raise conflict(stop.message if stop else "Для расчёта нужна финансовая анкета")
    return offers_out(view)


@router.post(
    "/companies/{company_id}/applications",
    status_code=status.HTTP_201_CREATED,
    operation_id="submitApplication",
    response_model=ApplicationOut,
    summary="Подать заявку; повтор с тем же Idempotency-Key вернёт ту же заявку",
    tags=["Заявка"],
    responses={
        200: {"model": ApplicationOut, "description": "Заявка с этим ключом уже создана"},
        401: UNAUTHORIZED,
        404: NOT_FOUND_RESPONSE,
        409: {"model": RefusalOut, "description": "Подать нельзя: причины в reasons"},
        422: INVALID,
    },
)
def submit(
    deps: Deps,
    auth: ClientApi,
    company_id: UUID,
    body: SubmissionIn,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=64)],
) -> Response:
    try:
        need = parse_need(body.amount, body.term_months)
    except InvariantError as error:
        raise invalid(error) from error
    request = SubmissionRequest(
        company_id=company_id,
        product_code=body.product_code,
        need=need,
        request_key=idempotency_key,
    )
    refuse_after(submission_wait(deps.rt, auth.user, request))
    match submit_application(deps.rt, auth.user, request):
        case NoAccess():
            raise not_found()
        case SubmissionRefused(reasons=reasons):
            refusal = RefusalOut(detail="Подать заявку сейчас нельзя", reasons=tuple(reasons))
            return _json(refusal, status.HTTP_409_CONFLICT)
        case ApplicationCreated(application=created):
            return _json(_application_json(deps.rt, auth.user, created), status.HTTP_201_CREATED)
        case ApplicationExists(application=existing):
            return _json(_application_json(deps.rt, auth.user, existing), status.HTTP_200_OK)


def _json(content: RefusalOut | ApplicationOut, code: int) -> Response:
    return JSONResponse(jsonable_encoder(content), code)


def _application_json(rt: Runtime, user: User, created: Application) -> ApplicationOut:
    return application_out(created, _title(rt, user, created.id), extended=rt.extended_process)


def _title(rt: Runtime, user: User, application_id: UUID) -> str:
    card = get_application(rt, user, application_id)
    if isinstance(card, NoAccess):
        raise not_found()
    return card.title


@router.get(
    "/applications",
    operation_id="listApplications",
    summary="Заявки клиента по всем его компаниям",
    tags=["Заявка"],
    responses={401: UNAUTHORIZED},
)
def applications(deps: Deps, auth: ClientApi) -> list[ApplicationOut]:
    return [
        application_out(item.application, item.title, extended=deps.rt.extended_process)
        for item in list_applications(deps.rt, auth.user)
    ]


@router.get(
    "/applications/{application_id}",
    operation_id="getApplication",
    summary="Статус заявки и следующий шаг",
    tags=["Заявка"],
    responses={401: UNAUTHORIZED, 404: NOT_FOUND_RESPONSE},
)
def application(deps: Deps, auth: ClientApi, application_id: UUID) -> ApplicationOut:
    card = get_application(deps.rt, auth.user, application_id)
    if isinstance(card, NoAccess):
        raise not_found()
    return application_out(card.application, card.title, extended=deps.rt.extended_process)


def _move(rt: Runtime, user: User, application_id: UUID, result: MoveResult) -> ApplicationOut:
    if isinstance(result, NoAccess):
        raise not_found()
    if not isinstance(result, Moved):
        raise conflict(result.reason)
    return application_out(
        result.application, _title(rt, user, application_id), extended=rt.extended_process
    )


MOVE_RESPONSES: dict[int | str, dict[str, object]] = {
    401: UNAUTHORIZED,
    404: NOT_FOUND_RESPONSE,
    409: CONFLICT,
}


@router.post(
    "/applications/{application_id}/withdraw",
    operation_id="withdrawApplication",
    summary="Отозвать заявку",
    tags=["Заявка"],
    responses=MOVE_RESPONSES,
)
def withdraw(deps: Deps, auth: ClientApi, application_id: UUID) -> ApplicationOut:
    result = withdraw_application(deps.rt, auth.user, application_id)
    return _move(deps.rt, auth.user, application_id, result)


@router.post(
    "/applications/{application_id}/offer/accept",
    operation_id="acceptCounterOffer",
    summary="Принять предложенные банком условия",
    tags=["Заявка"],
    responses=MOVE_RESPONSES,
)
def accept(deps: Deps, auth: ClientApi, application_id: UUID) -> ApplicationOut:
    result = accept_counter_offer(deps.rt, auth.user, application_id)
    return _move(deps.rt, auth.user, application_id, result)


@router.post(
    "/applications/{application_id}/offer/decline",
    operation_id="declineCounterOffer",
    summary="Отказаться от предложенных банком условий",
    tags=["Заявка"],
    responses=MOVE_RESPONSES,
)
def decline(deps: Deps, auth: ClientApi, application_id: UUID) -> ApplicationOut:
    result = decline_counter_offer(deps.rt, auth.user, application_id)
    return _move(deps.rt, auth.user, application_id, result)


@router.post(
    "/applications/{application_id}/sign",
    operation_id="signContract",
    summary="Подписать договор (смоделировано): agree=true подтверждает ознакомление",
    tags=["Заявка"],
    responses=MOVE_RESPONSES,
)
def sign(deps: Deps, auth: ClientApi, application_id: UUID, body: SignIn) -> ApplicationOut:
    acknowledgement = Acknowledgement(read_terms=body.agree)
    result = sign_contract(deps.rt, auth.user, application_id, acknowledgement)
    return _move(deps.rt, auth.user, application_id, result)
