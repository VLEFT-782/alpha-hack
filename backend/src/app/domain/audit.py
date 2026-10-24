"""Журнал аудита: кто, когда, что сделал и на каком основании (REQ-FUN-020, REQ-QLT-012)."""

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID

from app.domain.base import require, value_object
from app.domain.lifecycle import ActorKind

MAX_SUMMARY_LENGTH = 500
MAX_REASON_LENGTH = 1000
MAX_REQUEST_ID_LENGTH = 64
GENESIS_HASH = "0" * 64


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
    APPLICATION_VIEWED = "application_viewed"
    STUCK_HANDED_OVER = "stuck_handed_over"
    DEMO_FAULT_CHANGED = "demo_fault_changed"
    DEMO_RESET = "demo_reset"
    POLICY_DRAFTED = "policy_drafted"
    POLICY_ACTIVATED = "policy_activated"
    POLICY_DISCARDED = "policy_discarded"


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
    request_id: str | None = None
    from_status: str | None = None
    to_status: str | None = None
    rules_version: str | None = None

    def __post_init__(self) -> None:
        require(self.at.tzinfo is not None, "Время записи указывается с часовым поясом")
        require(
            self.request_id is None or 0 < len(self.request_id) <= MAX_REQUEST_ID_LENGTH,
            "Номер запроса от 1 до 64 знаков",
        )
        require(
            (self.from_status is None) == (self.to_status is None),
            "Переход состояния записывается целиком: откуда и куда",
        )
        require(
            (self.actor_kind is ActorKind.SYSTEM) == (self.actor_id is None),
            "У действия человека есть исполнитель, у действия системы его нет",
        )
        require(0 < len(self.summary) <= MAX_SUMMARY_LENGTH, "Описание действия от 1 до 500 знаков")
        require(
            self.reason is None or 0 < len(self.reason) <= MAX_REASON_LENGTH,
            "Основание от 1 до 1000 знаков",
        )


def _text(value: UUID | str | None) -> str | None:
    return None if value is None else str(value)


def chain_hash(prev_hash: str, event: AuditEvent) -> str:
    """Хэш записи в цепочке: SHA-256 от канонического JSON её полей и хэша предыдущей записи."""
    fields = {
        "id": str(event.id),
        "at": event.at.astimezone(UTC).isoformat(),
        "actor_kind": event.actor_kind.value,
        "actor_id": _text(event.actor_id),
        "action": event.action.value,
        "summary": event.summary,
        "reason": event.reason,
        "application_id": _text(event.application_id),
        "company_id": _text(event.company_id),
        "ticket_id": _text(event.ticket_id),
        "subject_user_id": _text(event.subject_user_id),
        "request_id": event.request_id,
        "from_status": event.from_status,
        "to_status": event.to_status,
        "rules_version": event.rules_version,
        "prev_hash": prev_hash,
    }
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@value_object
class ChainLink:
    """Запись журнала на своём месте в цепочке."""

    seq: int
    event: AuditEvent
    prev_hash: str
    hash: str


@value_object
class ChainIntact:
    checked: int


@value_object
class ChainBroken:
    checked: int
    seq: int
    event_id: UUID


type ChainCheck = ChainIntact | ChainBroken


def first_break(links: tuple[ChainLink, ...], prev_hash: str) -> ChainLink | None:
    """Первая запись, где цепочка не сходится: чужой хэш предыдущей или пересчёт не совпал."""
    expected_prev = prev_hash
    for link in links:
        if link.prev_hash != expected_prev or chain_hash(link.prev_hash, link.event) != link.hash:
            return link
        expected_prev = link.hash
    return None


class Decider(StrEnum):
    """Кто принял решение по заявке: система или специалист."""

    SYSTEM = "system"
    OFFICER = "officer"


OFFICER_DECISIONS = frozenset(
    {AuditAction.APPROVED, AuditAction.REJECTED, AuditAction.COUNTER_OFFERED}
)
AUTO_FINAL_STATUSES = frozenset({"approved", "rejected"})


def decided_by(event: AuditEvent) -> Decider | None:
    """Решение ли эта запись, и чьё: передача специалисту решением не считается."""
    if event.action in OFFICER_DECISIONS:
        return Decider.OFFICER
    if event.action is AuditAction.AUTO_DECISION and event.to_status in AUTO_FINAL_STATUSES:
        return Decider.SYSTEM
    return None


def last_decision(events: tuple[AuditEvent, ...]) -> AuditEvent | None:
    return next((e for e in reversed(events) if decided_by(e) is not None), None)
