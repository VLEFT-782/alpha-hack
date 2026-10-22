"""Обращения в поддержку: переписка внутри приложения и вложения (REQ-CON-004)."""

import re
from dataclasses import field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

from app.domain.base import require, value_object

MAX_SUBJECT_LENGTH = 120
MAX_MESSAGE_LENGTH = 4000
MAX_FILENAME_LENGTH = 120
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
FILENAME_PATTERN = re.compile(r"^[\w\-. ()]+$")

# Тип файла определяется по первым байтам, а не по имени или заголовку браузера.
SIGNATURES = MappingProxyType(
    {
        "application/pdf": b"%PDF-",
        "image/png": b"\x89PNG\r\n\x1a\n",
        "image/jpeg": b"\xff\xd8\xff",
    }
)


class TicketTopic(StrEnum):
    NAME_CORRECTION = "name_correction"
    QUESTION = "question"


class TicketStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class AuthorKind(StrEnum):
    CLIENT = "client"
    SUPPORT = "support"


def _aware(moment: datetime) -> bool:
    return moment.tzinfo is not None


@value_object
class Ticket:
    id: UUID
    user_id: UUID
    topic: TicketTopic
    subject: str
    status: TicketStatus
    created_at: datetime
    updated_at: datetime
    version: int = 1
    assignee_id: UUID | None = None

    def __post_init__(self) -> None:
        require(0 < len(self.subject) <= MAX_SUBJECT_LENGTH, "Тема обращения от 1 до 120 знаков")
        require(_aware(self.created_at) and _aware(self.updated_at), "Время с часовым поясом")
        require(self.version >= 1, "Версия обращения начинается с 1")
        require(
            self.status is TicketStatus.OPEN or self.assignee_id is None,
            "Закрытое обращение ни за кем не закреплено",
        )

    @property
    def is_open(self) -> bool:
        return self.status is TicketStatus.OPEN


@value_object
class Message:
    id: UUID
    ticket_id: UUID
    author_id: UUID
    author_kind: AuthorKind
    text: str
    created_at: datetime
    attachment_id: UUID | None = None

    def __post_init__(self) -> None:
        require(len(self.text) <= MAX_MESSAGE_LENGTH, "Сообщение не длиннее 4000 знаков")
        require(bool(self.text) or self.attachment_id is not None, "Пустое сообщение без файла")
        require(_aware(self.created_at), "Время с часовым поясом")


@value_object
class Attachment:
    id: UUID
    ticket_id: UUID
    uploaded_by: UUID
    filename: str
    content_type: str
    content: bytes = field(repr=False)
    created_at: datetime

    def __post_init__(self) -> None:
        require(
            0 < len(self.filename) <= MAX_FILENAME_LENGTH
            and FILENAME_PATTERN.match(self.filename) is not None,
            "Имя файла: буквы, цифры, пробел, точка, дефис и скобки, до 120 знаков",
        )
        require(0 < len(self.content) <= MAX_ATTACHMENT_BYTES, "Файл от 1 байта до 10 МиБ")
        signature = SIGNATURES.get(self.content_type)
        require(
            signature is not None and self.content.startswith(signature),
            "Подходят только PDF, PNG и JPEG",
        )
        require(_aware(self.created_at), "Время с часовым поясом")

    @property
    def size(self) -> int:
        return len(self.content)


@value_object
class AttachmentInfo:
    """Сведения о файле без содержимого: для показа в переписке."""

    id: UUID
    filename: str
    content_type: str
    size: int


def find_content_type(content: bytes) -> str | None:
    """Тип файла по сигнатуре; None, если тип не из разрешённых."""
    return next(
        (kind for kind, signature in SIGNATURES.items() if content.startswith(signature)), None
    )
