"""Заглушки для тестов сценариев: хранилище в памяти, часы, источники."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.domain.audit import AuditEvent, AuditSubject
from app.domain.banking import (
    ApplicationDecision,
    DecisionOutcome,
    NameChangeAudit,
    SupportCase,
    SupportCaseStatus,
    SupportMessage,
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
        self.failures: list[tuple[Email, datetime]] = []
        self.companies: list[Company] = []
        self.memberships: list[Membership] = []
        self.facts: list[Fact] = []
        self.consents: list[Consent] = []
        self.requests: list[SourceRequest] = []
        self.responses: list[SourceResponse] = []
        self.applications: list[Application] = []
        self.decisions: list[ApplicationDecision] = []
        self.support_cases: list[SupportCase] = []
        self.support_messages: list[SupportMessage] = []
        self.name_changes: list[NameChangeAudit] = []
        self.audit_events: list[AuditEvent] = []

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
        self.decisions = list(saved.decisions)
        self.support_cases = list(saved.support_cases)
        self.support_messages = list(saved.support_messages)
        self.name_changes = list(saved.name_changes)
        self.audit_events = list(saved.audit_events)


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
            User(
                id=user.id,
                email=user.email,
                name=name if user.id == user_id else user.name,
                phone=user.phone,
                password_hash=user.password_hash,
                created_at=user.created_at,
                role=user.role,
            )
            for user in self._tables.users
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

    def count_failures_since(self, email: Email, since: datetime) -> int:
        return sum(1 for who, at in self._tables.failures if who == email and at > since)

    def record_failure(self, email: Email, at: datetime) -> None:
        self._tables.failures.append((email, at))

    def clear(self, email: Email) -> None:
        self._tables.failures = [(who, at) for who, at in self._tables.failures if who != email]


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

    def list_all(self) -> tuple[Application, ...]:
        return tuple(self._tables.applications)

    def assign_to(self, application_id: UUID, user_id: UUID) -> Application | None:
        application = self.find_by_id(application_id)
        if application is None or application.status is not ApplicationStatus.IN_PROCESSING:
            return None
        if application.assigned_to not in {None, user_id}:
            return None
        assigned = Application(
            id=application.id,
            company_id=application.company_id,
            created_by=application.created_by,
            product_code=application.product_code,
            amount=application.amount,
            term=application.term,
            annual_rate=application.annual_rate,
            monthly_payment=application.monthly_payment,
            risk_points=application.risk_points,
            snapshot=application.snapshot,
            status=application.status,
            request_key=application.request_key,
            created_at=application.created_at,
            assigned_to=user_id,
        )
        self._tables.applications = [
            assigned if item.id == application_id else item for item in self._tables.applications
        ]
        return assigned

    def release_by(self, application_id: UUID, user_id: UUID) -> Application | None:
        application = self.find_by_id(application_id)
        if (
            application is None
            or application.status is not ApplicationStatus.IN_PROCESSING
            or application.assigned_to != user_id
        ):
            return None
        released = Application(
            id=application.id,
            company_id=application.company_id,
            created_by=application.created_by,
            product_code=application.product_code,
            amount=application.amount,
            term=application.term,
            annual_rate=application.annual_rate,
            monthly_payment=application.monthly_payment,
            risk_points=application.risk_points,
            snapshot=application.snapshot,
            status=application.status,
            request_key=application.request_key,
            created_at=application.created_at,
        )
        self._tables.applications = [
            released if item.id == application_id else item for item in self._tables.applications
        ]
        return released

    def save_decision(self, decision: ApplicationDecision) -> bool:
        application = self.find_by_id(decision.application_id)
        if (
            application is None
            or application.status is not ApplicationStatus.IN_PROCESSING
            or application.assigned_to != decision.actor_id
        ):
            return False
        self._tables.decisions.append(decision)
        self._tables.applications = [
            Application(
                id=application.id,
                company_id=application.company_id,
                created_by=application.created_by,
                product_code=application.product_code,
                amount=application.amount,
                term=application.term,
                annual_rate=application.annual_rate,
                monthly_payment=application.monthly_payment,
                risk_points=application.risk_points,
                snapshot=application.snapshot,
                status=(
                    ApplicationStatus.APPROVED
                    if decision.outcome is DecisionOutcome.APPROVED
                    else ApplicationStatus.REJECTED
                )
                if application.id == decision.application_id
                else application.status,
                request_key=application.request_key,
                created_at=application.created_at,
                assigned_to=application.assigned_to,
            )
            for application in self._tables.applications
        ]
        return True

    def decisions_for(self, application_id: UUID) -> tuple[ApplicationDecision, ...]:
        return tuple(d for d in self._tables.decisions if d.application_id == application_id)


class FakeSupportCases:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def find_for_user(self, user_id: UUID) -> SupportCase | None:
        return next((case for case in self._tables.support_cases if case.user_id == user_id), None)

    def find_by_id(self, case_id: UUID) -> SupportCase | None:
        return next((case for case in self._tables.support_cases if case.id == case_id), None)

    def open_for_user(self, user_id: UUID, at: datetime, case_id: UUID) -> SupportCase:
        case = self.find_for_user(user_id)
        if case is None:
            case = SupportCase(
                id=case_id,
                user_id=user_id,
                created_at=at,
                updated_at=at,
                status=SupportCaseStatus.OPEN,
            )
            self._tables.support_cases.append(case)
        elif case.status is SupportCaseStatus.CLOSED:
            case = SupportCase(
                id=case.id,
                user_id=case.user_id,
                created_at=case.created_at,
                updated_at=at,
                status=SupportCaseStatus.OPEN,
            )
            self.save(case)
        return case

    def list_queue(self, *, assigned_to: UUID | None = None) -> tuple[SupportCase, ...]:
        return tuple(
            sorted(
                (
                    case
                    for case in self._tables.support_cases
                    if case.status is SupportCaseStatus.OPEN
                    and (
                        assigned_to is None
                        or case.assigned_to is None
                        or case.assigned_to == assigned_to
                    )
                ),
                key=lambda case: case.created_at,
            )
        )

    def save(self, case: SupportCase) -> None:
        self._tables.support_cases = [
            case if current.id == case.id else current for current in self._tables.support_cases
        ]


class FakeSupportMessages:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, message: SupportMessage) -> None:
        self._tables.support_messages.append(message)

    def list_for_case(self, case_id: UUID) -> tuple[SupportMessage, ...]:
        return tuple(
            sorted(
                (
                    message
                    for message in self._tables.support_messages
                    if message.case_id == case_id
                ),
                key=lambda message: message.created_at,
            )
        )

    def find_by_id(self, message_id: UUID) -> SupportMessage | None:
        return next((m for m in self._tables.support_messages if m.id == message_id), None)


class FakeNameChangeAudits:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, entry: NameChangeAudit) -> None:
        self._tables.name_changes.append(entry)


class FakeAuditEvents:
    def __init__(self, tables: Tables) -> None:
        self._tables = tables

    def add(self, event: AuditEvent) -> None:
        self._tables.audit_events.append(event)

    def list_for(self, subject: AuditSubject, subject_id: UUID) -> tuple[AuditEvent, ...]:
        matching = (
            event
            for event in self._tables.audit_events
            if event.subject is subject and event.subject_id == subject_id
        )
        return tuple(sorted(matching, key=lambda event: event.created_at))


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
            support_cases=FakeSupportCases(self.tables),
            support_messages=FakeSupportMessages(self.tables),
            name_changes=FakeNameChangeAudits(self.tables),
            audit_events=FakeAuditEvents(self.tables),
        )

    @contextmanager
    def transaction(self) -> Iterator[Repositories]:
        backup = self.tables.clone()
        try:
            yield self._repositories
        except BaseException:
            self.tables.restore(backup)
            raise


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
