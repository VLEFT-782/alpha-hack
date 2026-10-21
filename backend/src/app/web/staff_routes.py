from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.application.banking import (
    correct_customer_name,
    customer_conversation,
    decide_application,
    get_attachment,
    get_banking_application,
    list_credit_queue,
    send_support_message,
    support_conversation,
    support_queue,
    update_application_assignment,
    update_support_case,
)
from app.application.results import NoAccess
from app.web.banking_forms import (
    ApplicationAssignmentForm,
    CaseActionForm,
    DecisionForm,
    NameCorrectionForm,
    SupportMessageForm,
    application_assignment_form,
    case_action_form,
    decision_form,
    name_correction_form,
    support_message_form,
)
from app.web.deps import Auth, Deps, check_csrf
from app.web.render import page_context, render

router = APIRouter()
SEE_OTHER = status.HTTP_303_SEE_OTHER


def _require_result[Result](result: Result | NoAccess) -> Result:
    match result:
        case NoAccess():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Раздел не найден")
        case value:
            return value


@router.get("/staff/credit", include_in_schema=False)
def credit_queue_page(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    applications = list_credit_queue(deps.rt, auth.user)
    applications = _require_result(applications)
    return render(
        deps,
        request,
        "staff_credit.html",
        page_context(auth, applications=applications),
    )


@router.get("/staff/credit/{application_id}", include_in_schema=False)
def credit_application_page(
    request: Request, deps: Deps, auth: Auth, application_id: UUID
) -> HTMLResponse:
    result = get_banking_application(deps.rt, auth.user, application_id)
    result = _require_result(result)
    card, decisions = result
    return render(
        deps,
        request,
        "staff_application.html",
        page_context(auth, card=card, decisions=decisions),
    )


@router.post("/staff/credit/{application_id}/decision", include_in_schema=False)
def credit_decision_submit(
    deps: Deps,
    auth: Auth,
    application_id: UUID,
    form: Annotated[DecisionForm, Depends(decision_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    result = decide_application(deps.rt, auth.user, application_id, form.outcome, form.reason)
    _require_result(result)
    return RedirectResponse(f"/staff/credit/{application_id}", status_code=SEE_OTHER)


@router.post("/staff/credit/{application_id}/assignment", include_in_schema=False)
def credit_assignment_submit(
    deps: Deps,
    auth: Auth,
    application_id: UUID,
    form: Annotated[ApplicationAssignmentForm, Depends(application_assignment_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    result = update_application_assignment(deps.rt, auth.user, application_id, form.action)
    _require_result(result)
    return RedirectResponse(f"/staff/credit/{application_id}", status_code=SEE_OTHER)


@router.get("/support", include_in_schema=False)
def customer_support_page(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    conversation = _require_result(customer_conversation(deps.rt, auth.user))
    return render(
        deps,
        request,
        "support_chat.html",
        page_context(auth, conversation=conversation),
    )


@router.post("/support/messages", include_in_schema=False)
async def customer_message_submit(
    deps: Deps,
    auth: Auth,
    form: Annotated[SupportMessageForm, Depends(support_message_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    result = send_support_message(deps.rt, auth.user, form.draft)
    _require_result(result)
    return RedirectResponse("/support", status_code=SEE_OTHER)


@router.get("/support/fragment", include_in_schema=False)
def customer_support_fragment(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    conversation = _require_result(customer_conversation(deps.rt, auth.user))
    return render(
        deps,
        request,
        "_support_messages.html",
        page_context(auth, conversation=conversation),
    )


@router.get("/staff/support", include_in_schema=False)
def support_queue_page(request: Request, deps: Deps, auth: Auth) -> HTMLResponse:
    cases = support_queue(deps.rt, auth.user)
    cases = _require_result(cases)
    return render(deps, request, "staff_support.html", page_context(auth, cases=cases))


@router.get("/staff/support/{case_id}", include_in_schema=False)
def support_case_page(request: Request, deps: Deps, auth: Auth, case_id: UUID) -> HTMLResponse:
    result = support_conversation(deps.rt, auth.user, case_id)
    result = _require_result(result)
    return render(
        deps,
        request,
        "staff_conversation.html",
        page_context(auth, conversation=result),
    )


@router.get("/staff/support/{case_id}/fragment", include_in_schema=False)
def staff_support_fragment(request: Request, deps: Deps, auth: Auth, case_id: UUID) -> HTMLResponse:
    conversation = _require_result(support_conversation(deps.rt, auth.user, case_id))
    return render(
        deps,
        request,
        "_support_messages.html",
        page_context(auth, conversation=conversation),
    )


@router.post("/staff/support/{case_id}/message", include_in_schema=False)
async def staff_message_submit(
    deps: Deps,
    auth: Auth,
    case_id: UUID,
    form: Annotated[SupportMessageForm, Depends(support_message_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    result = send_support_message(deps.rt, auth.user, form.draft, case_id)
    result = _require_result(result)
    return RedirectResponse(f"/staff/support/{case_id}", status_code=SEE_OTHER)


@router.post("/staff/support/{case_id}/action", include_in_schema=False)
def support_action_submit(
    deps: Deps,
    auth: Auth,
    case_id: UUID,
    form: Annotated[CaseActionForm, Depends(case_action_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    result = update_support_case(deps.rt, auth.user, case_id, form.action)
    result = _require_result(result)
    destination = (
        "/staff/support"
        if result.assigned_to is None or result.status.value == "closed"
        else f"/staff/support/{case_id}"
    )
    return RedirectResponse(destination, status_code=SEE_OTHER)


@router.post("/staff/support/{case_id}/name", include_in_schema=False)
def support_name_submit(
    deps: Deps,
    auth: Auth,
    case_id: UUID,
    form: Annotated[NameCorrectionForm, Depends(name_correction_form)],
) -> RedirectResponse:
    check_csrf(auth, form.csrf)
    result = correct_customer_name(deps.rt, auth.user, case_id, form.correction)
    result = _require_result(result)
    return RedirectResponse(f"/staff/support/{case_id}", status_code=SEE_OTHER)


@router.get("/support/attachments/{message_id}", include_in_schema=False)
def attachment_download(deps: Deps, auth: Auth, message_id: UUID) -> Response:
    message = get_attachment(deps.rt, auth.user, message_id)
    message = _require_result(message)
    if message.file_content is None or message.file_name is None or message.media_type is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Файл не найден")
    safe_name = quote(message.file_name, safe="")
    return Response(
        content=message.file_content,
        media_type=message.media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}"},
    )
