"""Страница кредитной политики: только просмотр действующей версии, черновика и истории."""

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse

from app.application.policy import policy_page
from app.application.results import Forbidden, Refused
from app.web.deps import Auth, Deps, WrongSection
from app.web.render import page_context, render

router = APIRouter()
LOCATION = "/bank/policy"


def _available(deps: Deps, auth: Auth) -> None:
    if not deps.rt.extended_process:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Страница не найдена")
    if not auth.user.is_staff:
        raise WrongSection("/login?staff=1")


@router.get(LOCATION, include_in_schema=False)
def policy_get(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    _available(deps, auth)
    data = policy_page(deps.rt, auth.user)
    if isinstance(data, Forbidden):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Раздел для кредитных специалистов")
    if isinstance(data, Refused):
        raise HTTPException(status.HTTP_404_NOT_FOUND, data.reason)
    return render(deps, request, "bank_policy.html", page_context(auth, policy=data))
