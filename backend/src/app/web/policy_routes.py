"""Страница кредитной политики: смотрят специалист и риск-менеджер, меняет только риск-менеджер."""

from typing import Annotated, assert_never
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.policy import (
    activate_policy,
    create_policy_draft,
    discard_policy,
    policy_page,
    restore_policy,
)
from app.application.results import Forbidden, Refused
from app.domain.dossier import UserRole
from app.domain.policy import PolicyVersion
from app.web.deps import Auth, Deps, WrongSection, check_csrf
from app.web.forms import CsrfForm, FieldError, PolicyForm, csrf_form, parse_policy, policy_form
from app.web.render import page_context, render

router = APIRouter()
LOCATION = "/bank/policy"


def _available(deps: Deps, auth: Auth) -> None:
    if not deps.rt.extended_process:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Страница не найдена")
    if not auth.user.is_staff:
        raise WrongSection("/login?staff=1")


def _page(request: Request, deps: Deps, auth: Auth, **values: object) -> HTMLResponse:
    _available(deps, auth)
    data = policy_page(deps.rt, auth.user)
    if isinstance(data, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел для сотрудников по кредитам")
    if isinstance(data, Refused):
        raise HTTPException(status.HTTP_404_NOT_FOUND, data.reason)
    context = page_context(auth, policy=data, **values)
    code = status.HTTP_400_BAD_REQUEST if values.get("error") else status.HTTP_200_OK
    return render(deps, request, "bank_policy.html", context, code)


@router.get(LOCATION, include_in_schema=False)
def policy_get(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    return _page(request, deps, auth)


def _after(
    request: Request, deps: Deps, auth: Auth, result: PolicyVersion | Refused | Forbidden
) -> Response:
    match result:
        case PolicyVersion():
            return RedirectResponse(LOCATION, status_code=status.HTTP_303_SEE_OTHER)
        case Forbidden():
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел для сотрудников по кредитам")
        case Refused(reason=reason):
            return _page(request, deps, auth, error=reason)
        case _:
            assert_never(result)


@router.post(LOCATION, include_in_schema=False)
def policy_create(
    request: Request, deps: Deps, auth: Auth, form: Annotated[PolicyForm, Depends(policy_form)]
) -> Response:
    _available(deps, auth)
    check_csrf(auth, form.csrf)
    if auth.user.role is not UserRole.RISK_MANAGER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Политику меняет риск-менеджер")
    try:
        draft = parse_policy(form)
    except FieldError as error:
        return _page(request, deps, auth, error=error.message, error_field=error.field, form=form)
    return _after(request, deps, auth, create_policy_draft(deps.rt, auth.user, draft))


@router.post("/bank/policy/{version_id}/activate", include_in_schema=False)
def policy_activate(
    request: Request,
    deps: Deps,
    auth: Auth,
    version_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    _available(deps, auth)
    check_csrf(auth, form.csrf)
    return _after(request, deps, auth, activate_policy(deps.rt, auth.user, version_id))


@router.post("/bank/policy/{version_id}/discard", include_in_schema=False)
def policy_discard(
    request: Request,
    deps: Deps,
    auth: Auth,
    version_id: UUID,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    _available(deps, auth)
    check_csrf(auth, form.csrf)
    return _after(request, deps, auth, discard_policy(deps.rt, auth.user, version_id))


@router.post("/bank/policy/restore/{label}", include_in_schema=False)
def policy_restore(
    request: Request,
    deps: Deps,
    auth: Auth,
    label: str,
    form: Annotated[CsrfForm, Depends(csrf_form)],
) -> Response:
    _available(deps, auth)
    check_csrf(auth, form.csrf)
    return _after(request, deps, auth, restore_policy(deps.rt, auth.user, label))
