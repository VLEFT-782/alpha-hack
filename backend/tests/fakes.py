"""Заглушки для тестов сценариев: хранилище в памяти, часы, источники."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.domain.audit import (
    GENESIS_HASH,
    AuditAction,
    AuditEvent,
    AuditScope,
    ChainLink,
    chain_hash,
)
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
from app.domain.lifecycle import FINAL_STATUSES
from app.domain.policy import FIRST_NUMBER, PolicyStatus, PolicyVersion
from app.domain.support import Attachment, AttachmentInfo, Message, Ticket, TicketStatus
from app.domain.system import Heartbeat, QueueStat
from app.ports.repositories import DuplicateError, Repositories
from app.ports.services import (
    BureauReply,
    RegistryReply,
    SourceUnavailableError,
)


class Tables:
    def __init__(self) -> None:
        self.users: list[User] = []
        self.sessions: list[SessionRecord] = []
        self.failures: list[tuple[Email, datetime, str]] = []
        self.companies: list[Company] = []
        self.memberships: list[Membership] = []
        self.facts: list[Fact] = []
        self.consents: list[Consent] = []
        self.requests: list[SourceRequest] = []
        self.responses: list[SourceResponse] = []
        self.applications: list[Application] = []
        self.audit: list[AuditEvent] = []
        self.tickets: list[Ticket] = []
        self.messages: list[Message] = []
        self.attachments: list[Attachment] = []
        self.chain: list[ChainLink] = []
        self.heartbeats: dict[str, Heartbeat] = {}
        self.seen: dict[tuple[UUID, UUID], str] = {}
        self.policies: list[PolicyVersion] = []

    def clone(self) -> "Tables":
        other = Tables()
        other.restore(self)
        return other

    def restore(self, saved: "Tables") -> None:
        self.users = list(saved.users)
        self.sessions = list(saved.sessions)
        self.failures = list(saved.failures)
        self.companies = list(saved.companies)
        self.memberships = list(saved.memberships)
        self.facts = list(saved.facts)
        self.consents = list(saved.consents)
        self.requests = list(saved.requests)
        self.responses = list(saved.responses)
        self.applications = list(saved.applications)
        self.audit = list(saved.audit)
        self.tickets = list(saved.tickets)
        self.messages = list(saved.messages)
        self.attachments = list(saved.attachments)
        self.chain = list(saved.chain)
        self.heartbeats = dict(saved.heartbeats)
        self.seen = dict(saved.seen)
        self.policies = list(saved.policies)


class FakeUsers:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, user: User) -> None:
        if self.find_by_email(user.email) is not None:
            raise DuplicateError
        self._tables.users.append(user)

    def find_by_email(self, email: Email) -> User | None:
        return next((user for user in self._tables.users if user.email == email), None)

    def find_by_id(self, user_id: UUID) -> User | None:
        return next((user for user in self._tables.users if user.id == user_id), None)

    def update_name(self, user_id: UUID, name: PersonName) -> None:
        self._tables.users = [
            replace(user, name=name) if user.id == user_id else user for user in self._tables.users
        ]


class FakeSessions:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, session: SessionRecord) -> None:
        self._tables.sessions.append(session)

    def find_by_token_hash(self, token_hash: str) -> SessionRecord | None:
        found = (s for s in self._tables.sessions if s.token_hash == token_hash)
        return next(found, None)

    def delete(self, token_hash: str) -> None:
        self._tables.sessions = [s for s in self._tables.sessions if s.token_hash != token_hash]


class FakeAttempts:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def failure_times(
        self, email: Email, since: datetime, source: str | None
    ) -> tuple[datetime, ...]:
        return tuple(
            at
            for who, at, where in self._tables.failures
            if who == email and at > since and (source is None or where == source)
        )

    def record_failure(self, email: Email, at: datetime, source: str) -> None:
        self._tables.failures.append((email, at, source))

    def clear(self, email: Email) -> None:
        self._tables.failures = [f for f in self._tables.failures if f[0] != email]


class FakeCompanies:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, company: Company) -> None:
        if self.find_by_inn(company.inn) is not None:
            raise DuplicateError
        self._tables.companies.append(company)

    def find_by_inn(self, inn: Inn) -> Company | None:
        return next((c for c in self._tables.companies if c.inn == inn), None)

    def find_by_id(self, company_id: UUID) -> Company | None:
        return next((c for c in self._tables.companies if c.id == company_id), None)

    def save_membership(self, membership: Membership) -> None:
        kept = [
            m
            for m in self._tables.memberships
            if (m.user_id, m.company_id) != (membership.user_id, membership.company_id)
        ]
        self._tables.memberships = [*kept, membership]

    def find_membership(self, user_id: UUID, company_id: UUID) -> Membership | None:
        found = (
            m
            for m in self._tables.memberships
            if m.user_id == user_id and m.company_id == company_id
        )
        return next(found, None)

    def list_memberships(self, user_id: UUID) -> tuple[Membership, ...]:
        return tuple(m for m in self._tables.memberships if m.user_id == user_id)

    def list_members(self, company_id: UUID) -> tuple[Membership, ...]:
        return tuple(m for m in self._tables.memberships if m.company_id == company_id)


class FakeFacts:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add_all(self, facts: tuple[Fact, ...]) -> None:
        self._tables.facts.extend(facts)

    def list_for_company(self, company_id: UUID) -> tuple[Fact, ...]:
        return tuple(f for f in self._tables.facts if f.company_id == company_id)


class FakeConsents:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, consent: Consent) -> None:
        self._tables.consents.append(consent)

    def list_for(
        self, user_id: UUID, company_id: UUID | None, kind: ConsentKind
    ) -> tuple[Consent, ...]:
        return tuple(
            c
            for c in self._tables.consents
            if c.user_id == user_id and c.company_id == company_id and c.kind is kind
        )

    def revoke(self, consent_id: UUID, at: datetime) -> None:
        self._tables.consents = [
            Consent(
                id=c.id,
                user_id=c.user_id,
                company_id=c.company_id,
                kind=c.kind,
                text_version=c.text_version,
                given=c.given,
                decided_at=c.decided_at,
                revoked_at=at if c.id == consent_id else c.revoked_at,
            )
            for c in self._tables.consents
        ]


class FakeRequests:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, request: SourceRequest) -> None:
        self._tables.requests.append(request)

    def list_for_company(self, company_id: UUID) -> tuple[SourceRequest, ...]:
        found = [r for r in self._tables.requests if r.company_id == company_id]
        return tuple(sorted(found, key=lambda r: r.created_at))

    def find_latest(self, company_id: UUID, source: SourceKind) -> SourceRequest | None:
        matching = [
            r for r in self._tables.requests if r.company_id == company_id and r.source is source
        ]
        return max(matching, key=lambda r: r.created_at, default=None)

    def claim_due(
        self, now: datetime, lease_until: datetime, limit: int
    ) -> tuple[SourceRequest, ...]:
        due = [r for r in self._tables.requests if r.is_open and r.next_attempt_at <= now][:limit]
        claimed = tuple(_leased(r, lease_until) for r in due)
        for leased in claimed:
            self.save(leased)
        return claimed

    def save(self, request: SourceRequest) -> None:
        self._tables.requests = [
            request if r.id == request.id else r for r in self._tables.requests
        ]


def _leased(request: SourceRequest, lease_until: datetime) -> SourceRequest:
    return SourceRequest(
        id=request.id,
        company_id=request.company_id,
        source=request.source,
        status=request.status,
        attempts=request.attempts,
        next_attempt_at=lease_until,
        created_at=request.created_at,
        last_error=request.last_error,
    )


class FakeResponses:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, response: SourceResponse) -> None:
        self._tables.responses.append(response)


class FakeApplications:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, application: Application) -> None:
        if self.find_by_key(application.company_id, application.request_key) is not None:
            raise DuplicateError
        same_product_open = [
            a
            for a in self._tables.applications
            if a.company_id == application.company_id
            and a.product_code == application.product_code
            and a.status not in FINAL_STATUSES
            and a.status is not ApplicationStatus.APPROVED
        ]
        if same_product_open:
            raise DuplicateError
        self._tables.applications.append(application)

    def find_by_key(self, company_id: UUID, request_key: str) -> Application | None:
        found = (
            a
            for a in self._tables.applications
            if a.company_id == company_id and a.request_key == request_key
        )
        return next(found, None)

    def find_by_id(self, application_id: UUID) -> Application | None:
        return next((a for a in self._tables.applications if a.id == application_id), None)

    def list_for_company(self, company_id: UUID) -> tuple[Application, ...]:
        return tuple(a for a in self._tables.applications if a.company_id == company_id)

    def save(self, application: Application, expected_version: int) -> bool:
        current = self.find_by_id(application.id)
        if current is None or current.version != expected_version:
            return False
        saved = replace(
            application, decision_terms=current.decision_terms or application.decision_terms
        )
        self._tables.applications = [
            saved if a.id == application.id else a for a in self._tables.applications
        ]
        return True

    def list_by_status(
        self, statuses: tuple[ApplicationStatus, ...], limit: int
    ) -> tuple[Application, ...]:
        found = [a for a in self._tables.applications if a.status in statuses]
        return tuple(sorted(found, key=lambda a: a.created_at)[:limit])

    def list_recent(
        self, statuses: tuple[ApplicationStatus, ...], limit: int
    ) -> tuple[Application, ...]:
        found = [a for a in self._tables.applications if a.status in statuses]
        return tuple(sorted(found, key=lambda a: a.updated_at, reverse=True)[:limit])

    def claim_due(
        self, status: ApplicationStatus, updated_before: datetime, limit: int
    ) -> tuple[Application, ...]:
        found = [
            a
            for a in self._tables.applications
            if a.status is status and a.updated_at <= updated_before
        ]
        return tuple(sorted(found, key=lambda a: a.updated_at)[:limit])


class FakeAudit:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, event: AuditEvent) -> None:
        prev = self.last_hash() or GENESIS_HASH
        link = ChainLink(
            seq=len(self._tables.chain) + 1,
            event=event,
            prev_hash=prev,
            hash=chain_hash(prev, event),
        )
        self._tables.chain.append(link)
        self._tables.audit.append(event)

    def last_hash(self) -> str | None:
        return self._tables.chain[-1].hash if self._tables.chain else None

    def list_for_request(self, request_id: str) -> tuple[AuditEvent, ...]:
        return tuple(e for e in self._tables.audit if e.request_id == request_id)

    def list_chain(self, after_seq: int, limit: int) -> tuple[ChainLink, ...]:
        return tuple(link for link in self._tables.chain if link.seq > after_seq)[:limit]

    def has_since(
        self, application_id: UUID, actor_id: UUID, action: AuditAction, since: datetime
    ) -> bool:
        return any(
            e.application_id == application_id
            and e.actor_id == actor_id
            and e.action is action
            and e.at >= since
            for e in self._tables.audit
        )

    def list_for_application(self, application_id: UUID) -> tuple[AuditEvent, ...]:
        return tuple(e for e in self._tables.audit if e.application_id == application_id)

    def list_for_ticket(self, ticket_id: UUID) -> tuple[AuditEvent, ...]:
        return tuple(e for e in self._tables.audit if e.ticket_id == ticket_id)

    def list_recent(self, scope: AuditScope, limit: int) -> tuple[AuditEvent, ...]:
        visible = tuple(e for e in reversed(self._tables.audit) if _in_scope(e, scope))
        return visible[:limit]


def _in_scope(event: AuditEvent, scope: AuditScope) -> bool:
    if scope is AuditScope.APPLICATIONS:
        return event.application_id is not None or event.action in (
            AuditAction.POLICY_DRAFTED,
            AuditAction.POLICY_ACTIVATED,
            AuditAction.POLICY_DISCARDED,
        )
    return event.ticket_id is not None or event.action is AuditAction.NAME_CORRECTED


class FakeHeartbeats:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def start(self, name: str, at: datetime) -> None:
        self._tables.heartbeats[name] = Heartbeat(
            name=name, started_at=at, last_tick_at=at, ticks=0
        )

    def beat(self, name: str, at: datetime, error: str | None) -> None:
        current = self._tables.heartbeats[name]
        self._tables.heartbeats[name] = replace(
            current,
            last_tick_at=at,
            ticks=current.ticks + 1,
            last_error=error if error is not None else current.last_error,
            last_error_at=at if error is not None else current.last_error_at,
        )

    def set_paused(self, name: str, paused: bool) -> None:  # noqa: FBT001
        current = self._tables.heartbeats[name]
        self._tables.heartbeats[name] = replace(current, paused=paused)

    def find(self, name: str) -> Heartbeat | None:
        return self._tables.heartbeats.get(name)


class FakeMonitor:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def applications_by_status(self) -> tuple[tuple[str, int], ...]:
        counts: dict[str, int] = {}
        for application in self._tables.applications:
            counts[application.status.value] = counts.get(application.status.value, 0) + 1
        return tuple(counts.items())

    def source_queues(self) -> tuple[QueueStat, ...]:
        stats = []
        for kind in (SourceKind.REGISTRY, SourceKind.BUREAU):
            open_requests = [r for r in self._tables.requests if r.source is kind and r.is_open]
            oldest = min((r.created_at for r in open_requests), default=None)
            stats.append(QueueStat(source=kind, depth=len(open_requests), oldest_created_at=oldest))
        return tuple(stats)

    def count_stuck(self, status: ApplicationStatus, updated_before: datetime) -> int:
        return sum(
            1
            for a in self._tables.applications
            if a.status is status and a.updated_at < updated_before
        )

    def oldest_waiting_review(self) -> datetime | None:
        waiting = [
            a.updated_at
            for a in self._tables.applications
            if a.status is ApplicationStatus.MANUAL_REVIEW and a.assignee_id is None
        ]
        return min(waiting, default=None)

    def audit_by_action(self) -> tuple[tuple[str, int], ...]:
        counts: dict[str, int] = {}
        for event in self._tables.audit:
            counts[event.action.value] = counts.get(event.action.value, 0) + 1
        return tuple(counts.items())


class FakeSeen:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def mark(self, user_id: UUID, application_id: UUID, status: str, at: datetime) -> None:
        self._tables.seen[(user_id, application_id)] = status

    def statuses_for(self, user_id: UUID) -> tuple[tuple[UUID, str], ...]:
        return tuple(
            (application_id, status)
            for (owner, application_id), status in self._tables.seen.items()
            if owner == user_id
        )


class FakeTickets:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, ticket: Ticket) -> None:
        if any(t.user_id == ticket.user_id for t in self._tables.tickets):
            raise DuplicateError
        self._tables.tickets.append(ticket)

    def save(self, ticket: Ticket, expected_version: int) -> bool:
        current = self.find_by_id(ticket.id)
        if current is None or current.version != expected_version:
            return False
        self._tables.tickets = [ticket if t.id == ticket.id else t for t in self._tables.tickets]
        return True

    def find_by_id(self, ticket_id: UUID) -> Ticket | None:
        return next((t for t in self._tables.tickets if t.id == ticket_id), None)

    def list_for_user(self, user_id: UUID) -> tuple[Ticket, ...]:
        return tuple(t for t in self._tables.tickets if t.user_id == user_id)

    def list_open(self) -> tuple[Ticket, ...]:
        found = [t for t in self._tables.tickets if t.status is TicketStatus.OPEN]
        return tuple(sorted(found, key=lambda t: t.created_at))


class FakeMessages:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, message: Message) -> None:
        self._tables.messages.append(message)

    def list_for_ticket(self, ticket_id: UUID) -> tuple[Message, ...]:
        return tuple(m for m in self._tables.messages if m.ticket_id == ticket_id)


class FakeAttachments:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, attachment: Attachment) -> None:
        self._tables.attachments.append(attachment)

    def find_by_id(self, attachment_id: UUID) -> Attachment | None:
        return next((a for a in self._tables.attachments if a.id == attachment_id), None)

    def list_info_for_ticket(self, ticket_id: UUID) -> tuple[AttachmentInfo, ...]:
        return tuple(
            AttachmentInfo(id=a.id, filename=a.filename, content_type=a.content_type, size=a.size)
            for a in self._tables.attachments
            if a.ticket_id == ticket_id
        )


_SINGLE_STATUSES = (PolicyStatus.DRAFT, PolicyStatus.ACTIVE)


class FakePolicies:
    """Как в базе: не больше одного черновика и одной действующей версии (частичные индексы)."""

    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def _clashes(self, version_id: UUID, status: PolicyStatus) -> bool:
        return status in _SINGLE_STATUSES and any(
            v.status is status and v.id != version_id for v in self._tables.policies
        )

    def add(self, version: PolicyVersion) -> None:
        taken = (self.find_by_id(version.id), self.find_by_number(version.number))
        if any(found is not None for found in taken) or self._clashes(version.id, version.status):
            raise DuplicateError
        self._tables.policies.append(version)

    def set_status(
        self,
        version_id: UUID,
        status: PolicyStatus,
        *,
        expected_status: PolicyStatus,
        activated_by: UUID | None = None,
        activated_at: datetime | None = None,
    ) -> bool:
        current = self.find_by_id(version_id)
        if current is None or current.status is not expected_status:
            return False
        if self._clashes(version_id, status):
            raise DuplicateError
        self._tables.policies = [
            replace(
                v,
                status=status,
                activated_by=activated_by if activated_by is not None else v.activated_by,
                activated_at=activated_at if activated_at is not None else v.activated_at,
            )
            if v.id == version_id
            else v
            for v in self._tables.policies
        ]
        return True

    def find_by_id(self, version_id: UUID) -> PolicyVersion | None:
        return next((v for v in self._tables.policies if v.id == version_id), None)

    def find_by_number(self, number: int) -> PolicyVersion | None:
        return next((v for v in self._tables.policies if v.number == number), None)

    def active(self) -> PolicyVersion | None:
        found = (v for v in self._tables.policies if v.status is PolicyStatus.ACTIVE)
        return next(found, None)

    def draft(self) -> PolicyVersion | None:
        found = (v for v in self._tables.policies if v.status is PolicyStatus.DRAFT)
        return next(found, None)

    def list_all(self) -> tuple[PolicyVersion, ...]:
        return tuple(sorted(self._tables.policies, key=lambda v: v.number, reverse=True))

    def next_number(self) -> int:
        return max((v.number for v in self._tables.policies), default=FIRST_NUMBER - 1) + 1


class FakeStorage:
    def __init__(self) -> None:
        self.tables = Tables()
        self._repositories = Repositories(
            users=FakeUsers(self.tables),
            sessions=FakeSessions(self.tables),
            attempts=FakeAttempts(self.tables),
            companies=FakeCompanies(self.tables),
            facts=FakeFacts(self.tables),
            consents=FakeConsents(self.tables),
            requests=FakeRequests(self.tables),
            responses=FakeResponses(self.tables),
            applications=FakeApplications(self.tables),
            audit=FakeAudit(self.tables),
            tickets=FakeTickets(self.tables),
            messages=FakeMessages(self.tables),
            attachments=FakeAttachments(self.tables),
            heartbeats=FakeHeartbeats(self.tables),
            monitor=FakeMonitor(self.tables),
            seen=FakeSeen(self.tables),
            policies=FakePolicies(self.tables),
        )

    @contextmanager
    def transaction(self) -> Iterator[Repositories]:
        backup = self.tables.clone()
        try:
            yield self._repositories
        except BaseException:
            self.tables.restore(backup)
            raise

    def wipe(self) -> None:
        self.tables.restore(Tables())


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 10, 21, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now += delta


class FakeIds:
    def __init__(self) -> None:
        self._counter = 0

    def new_id(self) -> UUID:
        self._counter += 1
        return UUID(int=self._counter)

    def new_token(self) -> str:
        self._counter += 1
        return f"token-{self._counter}"


class FakeHasher:
    def hash(self, password: str) -> str:
        return f"hashed:{password}"

    def verify(self, password: str, hashed: str) -> bool:
        return hashed == f"hashed:{password}"


class FakeRegistry:
    def __init__(self) -> None:
        self.replies: dict[str, RegistryReply] = {}
        self.unavailable = False
        self.calls = 0

    def fetch(self, inn: Inn) -> RegistryReply:
        self.calls += 1
        if self.unavailable:
            raise SourceUnavailableError
        return self.replies[inn.value]


class FakeBureau:
    def __init__(self) -> None:
        self.replies: dict[str, BureauReply] = {}
        self.unavailable = False
        self.calls = 0

    def fetch(self, inn: Inn) -> BureauReply:
        self.calls += 1
        if self.unavailable:
            raise SourceUnavailableError
        return self.replies[inn.value]
