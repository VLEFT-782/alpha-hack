from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.domain.audit import AuditEvent, AuditScope
from app.domain.base import value_object
from app.domain.credit import Application, ApplicationStatus
from app.domain.dossier import (
    Company,
    Consent,
    ConsentKind,
    Membership,
    SessionRecord,
    SourceRequest,
    SourceResponse,
    User,
)
from app.domain.facts import Fact, SourceKind
from app.domain.identity import Email, Inn, PersonName
from app.domain.support import Attachment, AttachmentInfo, Message, Ticket


class DuplicateError(Exception):
    """Запись с таким уникальным значением уже есть (например, гонка двух запросов)."""


class UserRepository(Protocol):
    def add(self, user: User) -> None: ...

    def find_by_email(self, email: Email) -> User | None: ...

    def find_by_id(self, user_id: UUID) -> User | None: ...

    def update_name(self, user_id: UUID, name: PersonName) -> None: ...


class SessionRepository(Protocol):
    def add(self, session: SessionRecord) -> None: ...

    def find_by_token_hash(self, token_hash: str) -> SessionRecord | None: ...

    def delete(self, token_hash: str) -> None: ...


class LoginAttemptRepository(Protocol):
    def count_failures_since(self, email: Email, since: datetime) -> int: ...

    def record_failure(self, email: Email, at: datetime) -> None: ...

    def clear(self, email: Email) -> None: ...


class CompanyRepository(Protocol):
    def add(self, company: Company) -> None: ...

    def find_by_inn(self, inn: Inn) -> Company | None: ...

    def find_by_id(self, company_id: UUID) -> Company | None: ...

    def save_membership(self, membership: Membership) -> None: ...

    def find_membership(self, user_id: UUID, company_id: UUID) -> Membership | None: ...

    def list_memberships(self, user_id: UUID) -> tuple[Membership, ...]: ...

    def list_members(self, company_id: UUID) -> tuple[Membership, ...]: ...


class FactRepository(Protocol):
    def add_all(self, facts: tuple[Fact, ...]) -> None: ...

    def list_for_company(self, company_id: UUID) -> tuple[Fact, ...]: ...


class ConsentRepository(Protocol):
    def add(self, consent: Consent) -> None: ...

    def list_for(
        self, user_id: UUID, company_id: UUID | None, kind: ConsentKind
    ) -> tuple[Consent, ...]: ...

    def revoke(self, consent_id: UUID, at: datetime) -> None: ...


class SourceRequestRepository(Protocol):
    def add(self, request: SourceRequest) -> None: ...

    def find_latest(self, company_id: UUID, source: SourceKind) -> SourceRequest | None: ...

    def claim_due(
        self, now: datetime, lease_until: datetime, limit: int
    ) -> tuple[SourceRequest, ...]:
        """Забирает готовые запросы и продлевает им срок, чтобы другой работник их не взял."""
        ...

    def save(self, request: SourceRequest) -> None: ...


class SourceResponseRepository(Protocol):
    def add(self, response: SourceResponse) -> None: ...


class ApplicationRepository(Protocol):
    def add(self, application: Application) -> None: ...

    def find_by_key(self, company_id: UUID, request_key: str) -> Application | None: ...

    def find_by_id(self, application_id: UUID) -> Application | None: ...

    def list_for_company(self, company_id: UUID) -> tuple[Application, ...]: ...

    def save(self, application: Application, expected_version: int) -> bool:
        """Сохраняет, только если заявку никто не изменил с версии `expected_version`."""
        ...

    def list_by_status(
        self, statuses: tuple[ApplicationStatus, ...], limit: int
    ) -> tuple[Application, ...]:
        """Заявки в этих состояниях, сначала самые старые."""
        ...

    def list_recent(
        self, statuses: tuple[ApplicationStatus, ...], limit: int
    ) -> tuple[Application, ...]:
        """Заявки в этих состояниях, сначала недавно изменённые."""
        ...

    def claim_due(
        self, status: ApplicationStatus, updated_before: datetime, limit: int
    ) -> tuple[Application, ...]:
        """Заявки для фоновой обработки; занятые другой транзакцией пропускаются."""
        ...


class AuditRepository(Protocol):
    def add(self, event: AuditEvent) -> None: ...

    def list_for_application(self, application_id: UUID) -> tuple[AuditEvent, ...]: ...

    def list_for_ticket(self, ticket_id: UUID) -> tuple[AuditEvent, ...]: ...

    def list_recent(self, scope: AuditScope, limit: int) -> tuple[AuditEvent, ...]: ...


class TicketRepository(Protocol):
    def add(self, ticket: Ticket) -> None: ...

    def save(self, ticket: Ticket, expected_version: int) -> bool:
        """Сохраняет, только если обращение никто не изменил с версии `expected_version`."""
        ...

    def find_by_id(self, ticket_id: UUID) -> Ticket | None: ...

    def list_for_user(self, user_id: UUID) -> tuple[Ticket, ...]: ...

    def list_open(self) -> tuple[Ticket, ...]:
        """Открытые обращения, сначала самые старые по времени создания."""
        ...


class MessageRepository(Protocol):
    def add(self, message: Message) -> None: ...

    def list_for_ticket(self, ticket_id: UUID) -> tuple[Message, ...]: ...


class AttachmentRepository(Protocol):
    def add(self, attachment: Attachment) -> None: ...

    def find_by_id(self, attachment_id: UUID) -> Attachment | None: ...

    def list_info_for_ticket(self, ticket_id: UUID) -> tuple[AttachmentInfo, ...]:
        """Файлы обращения без содержимого."""
        ...


@value_object
class Repositories:
    """Все хранилища одной транзакции."""

    users: UserRepository
    sessions: SessionRepository
    attempts: LoginAttemptRepository
    companies: CompanyRepository
    facts: FactRepository
    consents: ConsentRepository
    requests: SourceRequestRepository
    responses: SourceResponseRepository
    applications: ApplicationRepository
    audit: AuditRepository
    tickets: TicketRepository
    messages: MessageRepository
    attachments: AttachmentRepository


class Storage(Protocol):
    def transaction(self) -> AbstractContextManager[Repositories]:
        """Одна транзакция: либо всё записано, либо ничего."""
        ...
