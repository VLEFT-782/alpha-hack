from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.base import require, value_object


class AuditSubject(StrEnum):
    APPLICATION = "application"
    SUPPORT_CASE = "support_case"


class AuditAction(StrEnum):
    SUBMITTED = "submitted"
    ASSIGNED = "assigned"
    RETURNED = "returned"
    APPROVED = "approved"
    REJECTED = "rejected"
    CLOSED = "closed"
    REOPENED = "reopened"
    NAME_CORRECTED = "name_corrected"


@value_object
class AuditEvent:
    id: UUID
    subject: AuditSubject
    subject_id: UUID
    actor_id: UUID
    action: AuditAction
    previous_value: str | None
    current_value: str | None
    reason: str | None
    created_at: datetime

    def __post_init__(self) -> None:
        require(self.created_at.tzinfo is not None, "Время аудита указывается с часовым поясом")
