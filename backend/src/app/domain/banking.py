from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.base import require, value_object

MAX_MESSAGE_LENGTH = 4000
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
ALLOWED_ATTACHMENT_TYPES = frozenset({"application/pdf", "image/jpeg", "image/png"})


class DecisionOutcome(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class ApplicationAssignmentAction(StrEnum):
    TAKE = "take"
    RETURN = "return"


class SupportCaseStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class SupportCaseAction(StrEnum):
    TAKE = "take"
    RETURN = "return"
    CLOSE = "close"


@value_object
class ApplicationDecision:
    id: UUID
    application_id: UUID
    actor_id: UUID
    outcome: DecisionOutcome
    reason: str
    created_at: datetime

    def __post_init__(self) -> None:
        require(bool(self.reason.strip()), "Для решения укажите основание")
        require(self.created_at.tzinfo is not None, "Время решения указывается с часовым поясом")


@value_object
class SupportCase:
    id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime
    status: SupportCaseStatus
    assigned_to: UUID | None = None

    def __post_init__(self) -> None:
        require(
            self.created_at.tzinfo is not None and self.updated_at.tzinfo is not None,
            "Время обращения указывается с часовым поясом",
        )


@value_object
class SupportMessage:
    id: UUID
    case_id: UUID
    author_id: UUID
    body: str
    created_at: datetime
    file_name: str | None = None
    media_type: str | None = None
    file_content: bytes | None = None

    def __post_init__(self) -> None:
        require(bool(self.body.strip()), "Сообщение не может быть пустым")
        require(len(self.body) <= MAX_MESSAGE_LENGTH, "Сообщение слишком длинное")
        require(self.created_at.tzinfo is not None, "Время сообщения указывается с часовым поясом")
        attachment = (self.file_name, self.media_type, self.file_content)
        require(
            all(item is None for item in attachment)
            or all(item is not None for item in attachment),
            "Вложение хранит имя, тип и содержимое",
        )
        if self.file_content is not None and self.media_type is not None:
            require(len(self.file_content) <= MAX_ATTACHMENT_BYTES, "Файл превышает 10 МБ")
            require(
                self.media_type in ALLOWED_ATTACHMENT_TYPES,
                "Разрешены только PDF, JPG и PNG",
            )


@value_object
class SupportMessageDraft:
    body: str
    file_name: str | None = None
    media_type: str | None = None
    file_content: bytes | None = None

    def __post_init__(self) -> None:
        require(bool(self.body.strip()), "Сообщение не может быть пустым")
        require(len(self.body) <= MAX_MESSAGE_LENGTH, "Сообщение слишком длинное")
        attachment = (self.file_name, self.media_type, self.file_content)
        require(
            all(item is None for item in attachment)
            or all(item is not None for item in attachment),
            "Вложение хранит имя, тип и содержимое",
        )
        if self.file_content is not None and self.media_type is not None:
            require(len(self.file_content) <= MAX_ATTACHMENT_BYTES, "Файл превышает 10 МБ")
            require(
                self.media_type in ALLOWED_ATTACHMENT_TYPES,
                "Разрешены только PDF, JPG и PNG",
            )


@value_object
class NameCorrection:
    last_name: str
    first_name: str
    patronymic: str
    reason: str

    def __post_init__(self) -> None:
        require(bool(self.reason.strip()), "Укажите причину изменения ФИО")


@value_object
class NameChangeAudit:
    id: UUID
    actor_id: UUID
    user_id: UUID
    previous_name: str
    new_name: str
    reason: str
    created_at: datetime

    def __post_init__(self) -> None:
        require(bool(self.reason.strip()), "Укажите причину изменения ФИО")
        require(self.created_at.tzinfo is not None, "Время аудита указывается с часовым поясом")
