from pathlib import PurePath
from typing import Annotated

from fastapi import File, Form, HTTPException, UploadFile, status

from app.domain.banking import (
    ApplicationAssignmentAction,
    DecisionOutcome,
    NameCorrection,
    SupportCaseAction,
    SupportMessageDraft,
)
from app.domain.base import InvariantError, value_object
from app.domain.identity import parse_person_name


@value_object
class SupportMessageForm:
    csrf: str
    draft: SupportMessageDraft


@value_object
class DecisionForm:
    csrf: str
    outcome: DecisionOutcome
    reason: str


@value_object
class ApplicationAssignmentForm:
    csrf: str
    action: ApplicationAssignmentAction


@value_object
class CaseActionForm:
    csrf: str
    action: SupportCaseAction


@value_object
class NameCorrectionForm:
    csrf: str
    correction: NameCorrection


def _media_type(content: bytes) -> str | None:
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


async def support_message_form(
    csrf: Annotated[str, Form()] = "",
    body: Annotated[str, Form()] = "",
    attachment: Annotated[UploadFile | None, File()] = None,
) -> SupportMessageForm:
    try:
        if attachment is None or not attachment.filename:
            draft = SupportMessageDraft(body=body)
        else:
            content = await attachment.read(10 * 1024 * 1024 + 1)
            media_type = _media_type(content)
            if media_type is None:
                raise HTTPException(
                    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    "Разрешены только корректные PDF, JPG и PNG",
                )
            filename = attachment.filename.replace("\\", "/").rsplit("/", maxsplit=1)[-1]
            draft = SupportMessageDraft(
                body=body,
                file_name=PurePath(filename).name[:255],
                media_type=media_type,
                file_content=content,
            )
    except InvariantError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
    return SupportMessageForm(csrf=csrf, draft=draft)


def decision_form(
    csrf: Annotated[str, Form()] = "",
    outcome: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
) -> DecisionForm:
    try:
        parsed_outcome = DecisionOutcome(outcome)
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Выберите решение") from error
    return DecisionForm(csrf=csrf, outcome=parsed_outcome, reason=reason)


def application_assignment_form(
    csrf: Annotated[str, Form()] = "",
    action: Annotated[str, Form()] = "",
) -> ApplicationAssignmentForm:
    try:
        parsed_action = ApplicationAssignmentAction(action)
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Неизвестное действие") from error
    return ApplicationAssignmentForm(csrf=csrf, action=parsed_action)


def case_action_form(
    csrf: Annotated[str, Form()] = "",
    action: Annotated[str, Form()] = "",
) -> CaseActionForm:
    try:
        parsed_action = SupportCaseAction(action)
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Неизвестное действие") from error
    return CaseActionForm(csrf=csrf, action=parsed_action)


def name_correction_form(
    csrf: Annotated[str, Form()] = "",
    last_name: Annotated[str, Form()] = "",
    first_name: Annotated[str, Form()] = "",
    patronymic: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
) -> NameCorrectionForm:
    try:
        parse_person_name(last_name, first_name, patronymic)
        correction = NameCorrection(
            last_name=last_name,
            first_name=first_name,
            patronymic=patronymic,
            reason=reason,
        )
    except InvariantError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
    return NameCorrectionForm(csrf=csrf, correction=correction)
