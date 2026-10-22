"""Журнал аудита: кто, когда, что сделал и на каком основании (REQ-FUN-020, REQ-QLT-012)."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.base import require, value_object
from app.domain.lifecycle import ActorKind

MAX_SUMMARY_LENGTH = 500
MAX_REASON_LENGTH = 1000


class AuditScope(StrEnum):
    """Какую часть журнала видит роль: специалист заявки, поддержка обращения и исправления ФИО."""

    APPLICATIONS = "applications"
    SUPPORT = "support"


class AuditAction(StrEnum):
    APPLICATION_SUBMITTED = "application_submitted"
    AUTO_DECISION = "auto_decision"
    SENT_TO_REVIEW = "sent_to_review"
    REVIEW_TAKEN = "review_taken"
    REVIEW_RELEASED = "review_released"
    APPROVED = "approved"
    REJECTED = "rejected"
    COUNTER_OFFERED = "counter_offered"
    COUNTER_ACCEPTED = "counter_accepted"
    WITHDRAWN = "withdrawn"
    SIGNED = "signed"
    DISBURSED = "disbursed"
    TICKET_OPENED = "ticket_opened"
    TICKET_TAKEN = "ticket_taken"
    TICKET_RETURNED = "ticket_returned"
    TICKET_CLOSED = "ticket_closed"
    TICKET_REOPENED = "ticket_reopened"
    MESSAGE_SENT = "message_sent"
    NAME_CORRECTED = "name_corrected"
    ACCESS_REQUESTED = "access_requested"
    ACCESS_GRANTED = "access_granted"
    ACCESS_DECLINED = "access_declined"
    MEMBER_INVITED = "member_invited"
    INVITATION_ACCEPTED = "invitation_accepted"
    INVITATION_DECLINED = "invitation_declined"


@value_object
class AuditEvent:
    """Запись журнала. Записи только добавляются: изменения и удаления нет."""

    id: UUID
    at: datetime
    actor_kind: ActorKind
    actor_id: UUID | None
    action: AuditAction
    summary: str
    reason: str | None = None
    application_id: UUID | None = None
    company_id: UUID | None = None
    ticket_id: UUID | None = None
    subject_user_id: UUID | None = None

    def __post_init__(self) -> None:
        require(self.at.tzinfo is not None, "Время записи указывается с часовым поясом")
        require(
            (self.actor_kind is ActorKind.SYSTEM) == (self.actor_id is None),
            "У действия человека есть исполнитель, у действия системы его нет",
        )
        require(0 < len(self.summary) <= MAX_SUMMARY_LENGTH, "Описание действия от 1 до 500 знаков")
        require(
            self.reason is None or 0 < len(self.reason) <= MAX_REASON_LENGTH,
            "Основание от 1 до 1000 знаков",
        )
