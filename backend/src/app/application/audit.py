from datetime import datetime
from types import MappingProxyType
from uuid import UUID

from app.application.context import current_request_id
from app.domain.audit import AuditAction, AuditEvent
from app.domain.base import require, value_object
from app.domain.dossier import User, UserRole
from app.domain.lifecycle import ActorKind
from app.ports.repositories import Repositories
from app.ports.services import IdSource

_ACTOR_BY_ROLE = MappingProxyType(
    {
        UserRole.CLIENT: ActorKind.CLIENT,
        UserRole.CREDIT_OFFICER: ActorKind.OFFICER,
        UserRole.RISK_MANAGER: ActorKind.OFFICER,
        UserRole.SUPPORT: ActorKind.SUPPORT,
    }
)


@value_object
class Actor:
    kind: ActorKind
    user_id: UUID | None

    def __post_init__(self) -> None:
        require(
            (self.kind is ActorKind.SYSTEM) == (self.user_id is None),
            "У системы нет учётной записи, у человека есть",
        )


SYSTEM = Actor(kind=ActorKind.SYSTEM, user_id=None)


def actor_of(user: User) -> Actor:
    return Actor(kind=_ACTOR_BY_ROLE[user.role], user_id=user.id)


@value_object
class AuditDraft:
    """Что записать в журнал; время и идентификатор добавляет `write_audit`."""

    action: AuditAction
    summary: str
    reason: str | None = None
    application_id: UUID | None = None
    company_id: UUID | None = None
    ticket_id: UUID | None = None
    subject_user_id: UUID | None = None
    from_status: str | None = None
    to_status: str | None = None
    rules_version: str | None = None


def write_audit(
    repos: Repositories, ids: IdSource, now: datetime, actor: Actor, draft: AuditDraft
) -> AuditEvent:
    event = AuditEvent(
        id=ids.new_id(),
        at=now,
        actor_kind=actor.kind,
        actor_id=actor.user_id,
        action=draft.action,
        summary=draft.summary,
        reason=draft.reason,
        application_id=draft.application_id,
        company_id=draft.company_id,
        ticket_id=draft.ticket_id,
        subject_user_id=draft.subject_user_id,
        request_id=current_request_id(),
        from_status=draft.from_status,
        to_status=draft.to_status,
        rules_version=draft.rules_version,
    )
    repos.audit.add(event)
    return event
