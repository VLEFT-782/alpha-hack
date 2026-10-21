from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import NoReturn
from uuid import UUID

from psycopg.errors import UniqueViolation
from sqlalchemy import Connection, Engine, RowMapping, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.domain.audit import AuditAction, AuditEvent, AuditSubject
from app.domain.banking import (
    ApplicationDecision,
    DecisionOutcome,
    NameChangeAudit,
    SupportCase,
    SupportCaseStatus,
    SupportMessage,
)
from app.domain.base import InvariantError
from app.domain.credit import Application, ApplicationStatus, SnapshotEntry
from app.domain.dossier import (
    Company,
    Consent,
    ConsentKind,
    Membership,
    MembershipRole,
    MembershipStatus,
    RequestStatus,
    SessionRecord,
    SourceRequest,
    SourceResponse,
    User,
    UserRole,
)
from app.domain.facts import Fact, FactCode, FactValue, SourceKind, Trust
from app.domain.identity import Email, Inn, PersonName, Phone
from app.domain.money import Money, TermMonths
from app.ports.repositories import DuplicateError, Repositories
from app.storage import tables


def _duplicate_or_raise(error: IntegrityError) -> NoReturn:
    if isinstance(error.orig, UniqueViolation):
        raise DuplicateError from error
    raise error


def _user(row: RowMapping) -> User:
    return User(
        id=row["id"],
        email=Email(value=row["email"]),
        name=PersonName(
            last_name=row["last_name"],
            first_name=row["first_name"],
            patronymic=row["patronymic"],
        ),
        phone=Phone(value=row["phone"]),
        password_hash=row["password_hash"],
        created_at=row["created_at"],
        role=UserRole(row["role"]),
    )


class PgUsers:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, user: User) -> None:
        try:
            self._connection.execute(
                insert(tables.users).values(
                    id=user.id,
                    email=user.email.value,
                    last_name=user.name.last_name,
                    first_name=user.name.first_name,
                    patronymic=user.name.patronymic,
                    phone=user.phone.value,
                    password_hash=user.password_hash,
                    created_at=user.created_at,
                    role=user.role.value,
                )
            )
        except IntegrityError as error:
            _duplicate_or_raise(error)

    def find_by_email(self, email: Email) -> User | None:
        row = (
            self._connection.execute(
                select(tables.users).where(tables.users.c.email == email.value)
            )
            .mappings()
            .first()
        )
        return _user(row) if row is not None else None

    def find_by_id(self, user_id: UUID) -> User | None:
        row = (
            self._connection.execute(select(tables.users).where(tables.users.c.id == user_id))
            .mappings()
            .first()
        )
        return _user(row) if row is not None else None

    def update_name(self, user_id: UUID, name: PersonName) -> None:
        self._connection.execute(
            update(tables.users)
            .where(tables.users.c.id == user_id)
            .values(
                last_name=name.last_name,
                first_name=name.first_name,
                patronymic=name.patronymic,
            )
        )


class PgSessions:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, session: SessionRecord) -> None:
        self._connection.execute(
            insert(tables.sessions).values(
                token_hash=session.token_hash,
                user_id=session.user_id,
                csrf_token=session.csrf_token,
                created_at=session.created_at,
                expires_at=session.expires_at,
            )
        )

    def find_by_token_hash(self, token_hash: str) -> SessionRecord | None:
        row = (
            self._connection.execute(
                select(tables.sessions).where(tables.sessions.c.token_hash == token_hash)
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        return SessionRecord(
            token_hash=row["token_hash"],
            user_id=row["user_id"],
            csrf_token=row["csrf_token"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
        )

    def delete(self, token_hash: str) -> None:
        self._connection.execute(
            delete(tables.sessions).where(tables.sessions.c.token_hash == token_hash)
        )


class PgAttempts:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def count_failures_since(self, email: Email, since: datetime) -> int:
        statement = (
            select(func.count())
            .select_from(tables.login_failures)
            .where(tables.login_failures.c.email == email.value)
            .where(tables.login_failures.c.at > since)
        )
        return int(self._connection.execute(statement).scalar_one())

    def record_failure(self, email: Email, at: datetime) -> None:
        self._connection.execute(insert(tables.login_failures).values(email=email.value, at=at))

    def clear(self, email: Email) -> None:
        self._connection.execute(
            delete(tables.login_failures).where(tables.login_failures.c.email == email.value)
        )


def _company(row: RowMapping) -> Company:
    return Company(id=row["id"], inn=Inn(value=row["inn"]), created_at=row["created_at"])


def _membership(row: RowMapping) -> Membership:
    return Membership(
        user_id=row["user_id"],
        company_id=row["company_id"],
        role=MembershipRole(row["role"]),
        status=MembershipStatus(row["status"]),
        created_at=row["created_at"],
    )


class PgCompanies:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, company: Company) -> None:
        try:
            self._connection.execute(
                insert(tables.companies).values(
                    id=company.id, inn=company.inn.value, created_at=company.created_at
                )
            )
        except IntegrityError as error:
            _duplicate_or_raise(error)

    def find_by_inn(self, inn: Inn) -> Company | None:
        row = (
            self._connection.execute(
                select(tables.companies).where(tables.companies.c.inn == inn.value)
            )
            .mappings()
            .first()
        )
        return _company(row) if row is not None else None

    def find_by_id(self, company_id: UUID) -> Company | None:
        row = (
            self._connection.execute(
                select(tables.companies).where(tables.companies.c.id == company_id)
            )
            .mappings()
            .first()
        )
        return _company(row) if row is not None else None

    def save_membership(self, membership: Membership) -> None:
        self._connection.execute(
            delete(tables.memberships)
            .where(tables.memberships.c.user_id == membership.user_id)
            .where(tables.memberships.c.company_id == membership.company_id)
        )
        self._connection.execute(
            insert(tables.memberships).values(
                user_id=membership.user_id,
                company_id=membership.company_id,
                role=membership.role.value,
                status=membership.status.value,
                created_at=membership.created_at,
            )
        )

    def find_membership(self, user_id: UUID, company_id: UUID) -> Membership | None:
        row = (
            self._connection.execute(
                select(tables.memberships)
                .where(tables.memberships.c.user_id == user_id)
                .where(tables.memberships.c.company_id == company_id)
            )
            .mappings()
            .first()
        )
        return _membership(row) if row is not None else None

    def list_memberships(self, user_id: UUID) -> tuple[Membership, ...]:
        rows = self._connection.execute(
            select(tables.memberships)
            .where(tables.memberships.c.user_id == user_id)
            .order_by(tables.memberships.c.created_at)
        ).mappings()
        return tuple(_membership(row) for row in rows)


def _fact(row: RowMapping) -> Fact:
    return Fact(
        id=row["id"],
        company_id=row["company_id"],
        code=FactCode(row["code"]),
        value=row["value"],
        source=SourceKind(row["source"]),
        trust=Trust(row["trust"]),
        obtained_at=row["obtained_at"],
        expires_at=row["expires_at"],
        author_user_id=row["author_user_id"],
    )


class PgFacts:
    """Факты только добавляются: изменения и удаления нет."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add_all(self, facts: tuple[Fact, ...]) -> None:
        if not facts:
            return
        self._connection.execute(
            insert(tables.facts),
            [
                {
                    "id": fact.id,
                    "company_id": fact.company_id,
                    "code": fact.code.value,
                    "value": fact.value,
                    "source": fact.source.value,
                    "trust": int(fact.trust),
                    "obtained_at": fact.obtained_at,
                    "expires_at": fact.expires_at,
                    "author_user_id": fact.author_user_id,
                }
                for fact in facts
            ],
        )

    def list_for_company(self, company_id: UUID) -> tuple[Fact, ...]:
        rows = self._connection.execute(
            select(tables.facts)
            .where(tables.facts.c.company_id == company_id)
            .order_by(tables.facts.c.obtained_at)
        ).mappings()
        return tuple(_fact(row) for row in rows)


def _consent(row: RowMapping) -> Consent:
    return Consent(
        id=row["id"],
        user_id=row["user_id"],
        company_id=row["company_id"],
        kind=ConsentKind(row["kind"]),
        text_version=row["text_version"],
        given=row["given"],
        decided_at=row["decided_at"],
        revoked_at=row["revoked_at"],
    )


class PgConsents:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, consent: Consent) -> None:
        self._connection.execute(
            insert(tables.consents).values(
                id=consent.id,
                user_id=consent.user_id,
                company_id=consent.company_id,
                kind=consent.kind.value,
                text_version=consent.text_version,
                given=consent.given,
                decided_at=consent.decided_at,
                revoked_at=consent.revoked_at,
            )
        )

    def list_for(
        self, user_id: UUID, company_id: UUID | None, kind: ConsentKind
    ) -> tuple[Consent, ...]:
        company_filter = (
            tables.consents.c.company_id.is_(None)
            if company_id is None
            else tables.consents.c.company_id == company_id
        )
        rows = self._connection.execute(
            select(tables.consents)
            .where(tables.consents.c.user_id == user_id)
            .where(company_filter)
            .where(tables.consents.c.kind == kind.value)
            .order_by(tables.consents.c.decided_at)
        ).mappings()
        return tuple(_consent(row) for row in rows)

    def revoke(self, consent_id: UUID, at: datetime) -> None:
        self._connection.execute(
            update(tables.consents).where(tables.consents.c.id == consent_id).values(revoked_at=at)
        )


def _request(row: RowMapping) -> SourceRequest:
    return SourceRequest(
        id=row["id"],
        company_id=row["company_id"],
        source=SourceKind(row["source"]),
        status=RequestStatus(row["status"]),
        attempts=row["attempts"],
        next_attempt_at=row["next_attempt_at"],
        created_at=row["created_at"],
        last_error=row["last_error"],
    )


OPEN_STATUSES = (RequestStatus.PENDING.value, RequestStatus.RETRYING.value)


class PgRequests:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, request: SourceRequest) -> None:
        self._connection.execute(
            insert(tables.source_requests).values(
                id=request.id,
                company_id=request.company_id,
                source=request.source.value,
                status=request.status.value,
                attempts=request.attempts,
                next_attempt_at=request.next_attempt_at,
                created_at=request.created_at,
                last_error=request.last_error,
            )
        )

    def find_latest(self, company_id: UUID, source: SourceKind) -> SourceRequest | None:
        row = (
            self._connection.execute(
                select(tables.source_requests)
                .where(tables.source_requests.c.company_id == company_id)
                .where(tables.source_requests.c.source == source.value)
                .order_by(tables.source_requests.c.created_at.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        return _request(row) if row is not None else None

    def claim_due(
        self, now: datetime, lease_until: datetime, limit: int
    ) -> tuple[SourceRequest, ...]:
        rows = (
            self._connection.execute(
                select(tables.source_requests)
                .where(tables.source_requests.c.status.in_(OPEN_STATUSES))
                .where(tables.source_requests.c.next_attempt_at <= now)
                .order_by(tables.source_requests.c.next_attempt_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            .mappings()
            .all()
        )
        requests = tuple(_request(row) for row in rows)
        if requests:
            self._connection.execute(
                update(tables.source_requests)
                .where(tables.source_requests.c.id.in_([request.id for request in requests]))
                .values(next_attempt_at=lease_until)
            )
        return tuple(
            SourceRequest(
                id=request.id,
                company_id=request.company_id,
                source=request.source,
                status=request.status,
                attempts=request.attempts,
                next_attempt_at=lease_until,
                created_at=request.created_at,
                last_error=request.last_error,
            )
            for request in requests
        )

    def save(self, request: SourceRequest) -> None:
        self._connection.execute(
            update(tables.source_requests)
            .where(tables.source_requests.c.id == request.id)
            .values(
                status=request.status.value,
                attempts=request.attempts,
                next_attempt_at=request.next_attempt_at,
                last_error=request.last_error,
            )
        )


class PgResponses:
    """Исходные ответы источников только добавляются."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, response: SourceResponse) -> None:
        self._connection.execute(
            insert(tables.source_responses).values(
                id=response.id,
                company_id=response.company_id,
                request_id=response.request_id,
                source=response.source.value,
                obtained_at=response.obtained_at,
                payload=response.payload,
            )
        )


def _snapshot_json(entries: tuple[SnapshotEntry, ...]) -> list[dict[str, object]]:
    return [
        {
            "code": entry.code.value,
            "value": entry.value,
            "source": entry.source.value,
            "trust": int(entry.trust),
            "obtained_at": entry.obtained_at.isoformat(),
        }
        for entry in entries
    ]


def _fact_value(raw: object) -> FactValue:
    if isinstance(raw, str | int | bool):
        return raw
    raise InvariantError("В снимке заявки значение факта неверного вида")


def _snapshot_entries(raw: list[dict[str, object]]) -> tuple[SnapshotEntry, ...]:
    return tuple(
        SnapshotEntry(
            code=FactCode(str(item["code"])),
            value=_fact_value(item["value"]),
            source=SourceKind(str(item["source"])),
            trust=Trust(int(str(item["trust"]))),
            obtained_at=datetime.fromisoformat(str(item["obtained_at"])),
        )
        for item in raw
    )


def _application(row: RowMapping) -> Application:
    return Application(
        id=row["id"],
        company_id=row["company_id"],
        created_by=row["created_by"],
        product_code=row["product_code"],
        amount=Money(amount=Decimal(row["amount"])),
        term=TermMonths(value=row["term_months"]),
        annual_rate=Decimal(row["annual_rate"]),
        monthly_payment=Money(amount=Decimal(row["monthly_payment"])),
        risk_points=row["risk_points"],
        snapshot=_snapshot_entries(row["snapshot"]),
        status=ApplicationStatus(row["status"]),
        request_key=row["request_key"],
        created_at=row["created_at"],
        assigned_to=row["assigned_to"],
    )


class PgApplications:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, application: Application) -> None:
        try:
            self._connection.execute(
                insert(tables.applications).values(
                    id=application.id,
                    company_id=application.company_id,
                    created_by=application.created_by,
                    product_code=application.product_code,
                    amount=application.amount.amount,
                    term_months=application.term.value,
                    annual_rate=application.annual_rate,
                    monthly_payment=application.monthly_payment.amount,
                    risk_points=application.risk_points,
                    snapshot=_snapshot_json(application.snapshot),
                    status=application.status.value,
                    request_key=application.request_key,
                    created_at=application.created_at,
                    assigned_to=application.assigned_to,
                )
            )
        except IntegrityError as error:
            _duplicate_or_raise(error)

    def find_by_key(self, company_id: UUID, request_key: str) -> Application | None:
        row = (
            self._connection.execute(
                select(tables.applications)
                .where(tables.applications.c.company_id == company_id)
                .where(tables.applications.c.request_key == request_key)
            )
            .mappings()
            .first()
        )
        return _application(row) if row is not None else None

    def find_by_id(self, application_id: UUID) -> Application | None:
        row = (
            self._connection.execute(
                select(tables.applications).where(tables.applications.c.id == application_id)
            )
            .mappings()
            .first()
        )
        return _application(row) if row is not None else None

    def list_for_company(self, company_id: UUID) -> tuple[Application, ...]:
        rows = self._connection.execute(
            select(tables.applications)
            .where(tables.applications.c.company_id == company_id)
            .order_by(tables.applications.c.created_at.desc())
        ).mappings()
        return tuple(_application(row) for row in rows)

    def list_all(self) -> tuple[Application, ...]:
        rows = self._connection.execute(
            select(tables.applications).order_by(tables.applications.c.created_at)
        ).mappings()
        return tuple(_application(row) for row in rows)

    def assign_to(self, application_id: UUID, user_id: UUID) -> Application | None:
        row = (
            self._connection.execute(
                update(tables.applications)
                .where(tables.applications.c.id == application_id)
                .where(tables.applications.c.status == ApplicationStatus.IN_PROCESSING.value)
                .where(
                    (tables.applications.c.assigned_to.is_(None))
                    | (tables.applications.c.assigned_to == user_id)
                )
                .values(assigned_to=user_id)
                .returning(tables.applications)
            )
            .mappings()
            .first()
        )
        return _application(row) if row is not None else None

    def release_by(self, application_id: UUID, user_id: UUID) -> Application | None:
        row = (
            self._connection.execute(
                update(tables.applications)
                .where(tables.applications.c.id == application_id)
                .where(tables.applications.c.status == ApplicationStatus.IN_PROCESSING.value)
                .where(tables.applications.c.assigned_to == user_id)
                .values(assigned_to=None)
                .returning(tables.applications)
            )
            .mappings()
            .first()
        )
        return _application(row) if row is not None else None

    def save_decision(self, decision: ApplicationDecision) -> bool:
        status = "approved" if decision.outcome is DecisionOutcome.APPROVED else "rejected"
        result = self._connection.execute(
            update(tables.applications)
            .where(tables.applications.c.id == decision.application_id)
            .where(tables.applications.c.status == ApplicationStatus.IN_PROCESSING.value)
            .where(tables.applications.c.assigned_to == decision.actor_id)
            .values(status=status)
        )
        if result.rowcount != 1:
            return False
        self._connection.execute(
            insert(tables.application_decisions).values(
                id=decision.id,
                application_id=decision.application_id,
                actor_id=decision.actor_id,
                outcome=decision.outcome.value,
                reason=decision.reason,
                created_at=decision.created_at,
            )
        )
        return True

    def decisions_for(self, application_id: UUID) -> tuple[ApplicationDecision, ...]:
        rows = self._connection.execute(
            select(tables.application_decisions)
            .where(tables.application_decisions.c.application_id == application_id)
            .order_by(tables.application_decisions.c.created_at)
        ).mappings()
        return tuple(
            ApplicationDecision(
                id=row["id"],
                application_id=row["application_id"],
                actor_id=row["actor_id"],
                outcome=DecisionOutcome(row["outcome"]),
                reason=row["reason"],
                created_at=row["created_at"],
            )
            for row in rows
        )


def _support_case(row: RowMapping) -> SupportCase:
    return SupportCase(
        id=row["id"],
        user_id=row["user_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        status=SupportCaseStatus(row["status"]),
        assigned_to=row["assigned_to"],
    )


def _support_message(row: RowMapping) -> SupportMessage:
    return SupportMessage(
        id=row["id"],
        case_id=row["case_id"],
        author_id=row["author_id"],
        body=row["body"],
        created_at=row["created_at"],
        file_name=row["file_name"],
        media_type=row["media_type"],
        file_content=row["file_content"],
    )


class PgSupportCases:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def find_for_user(self, user_id: UUID) -> SupportCase | None:
        row = (
            self._connection.execute(
                select(tables.support_cases).where(tables.support_cases.c.user_id == user_id)
            )
            .mappings()
            .first()
        )
        return _support_case(row) if row is not None else None

    def find_by_id(self, case_id: UUID) -> SupportCase | None:
        row = (
            self._connection.execute(
                select(tables.support_cases).where(tables.support_cases.c.id == case_id)
            )
            .mappings()
            .first()
        )
        return _support_case(row) if row is not None else None

    def open_for_user(self, user_id: UUID, at: datetime, case_id: UUID) -> SupportCase:
        self._connection.execute(
            pg_insert(tables.support_cases)
            .values(
                id=case_id,
                user_id=user_id,
                created_at=at,
                updated_at=at,
                status=SupportCaseStatus.OPEN.value,
            )
            .on_conflict_do_nothing(index_elements=[tables.support_cases.c.user_id])
        )
        row = (
            self._connection.execute(
                select(tables.support_cases)
                .where(tables.support_cases.c.user_id == user_id)
                .with_for_update()
            )
            .mappings()
            .one()
        )
        case = _support_case(row)
        if case.status is SupportCaseStatus.CLOSED:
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
        statement = select(tables.support_cases).where(
            tables.support_cases.c.status == SupportCaseStatus.OPEN.value
        )
        if assigned_to is not None:
            statement = statement.where(
                (tables.support_cases.c.assigned_to.is_(None))
                | (tables.support_cases.c.assigned_to == assigned_to)
            )
        rows = self._connection.execute(
            statement.order_by(tables.support_cases.c.created_at)
        ).mappings()
        return tuple(_support_case(row) for row in rows)

    def save(self, case: SupportCase) -> None:
        self._connection.execute(
            update(tables.support_cases)
            .where(tables.support_cases.c.id == case.id)
            .values(
                updated_at=case.updated_at,
                status=case.status.value,
                assigned_to=case.assigned_to,
            )
        )


class PgSupportMessages:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, message: SupportMessage) -> None:
        self._connection.execute(
            insert(tables.support_messages).values(
                id=message.id,
                case_id=message.case_id,
                author_id=message.author_id,
                body=message.body,
                created_at=message.created_at,
                file_name=message.file_name,
                media_type=message.media_type,
                file_content=message.file_content,
            )
        )

    def list_for_case(self, case_id: UUID) -> tuple[SupportMessage, ...]:
        rows = self._connection.execute(
            select(tables.support_messages)
            .where(tables.support_messages.c.case_id == case_id)
            .order_by(tables.support_messages.c.created_at)
        ).mappings()
        return tuple(_support_message(row) for row in rows)

    def find_by_id(self, message_id: UUID) -> SupportMessage | None:
        row = (
            self._connection.execute(
                select(tables.support_messages).where(tables.support_messages.c.id == message_id)
            )
            .mappings()
            .first()
        )
        return _support_message(row) if row is not None else None


class PgNameChangeAudits:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, entry: NameChangeAudit) -> None:
        self._connection.execute(
            insert(tables.name_change_audits).values(
                id=entry.id,
                actor_id=entry.actor_id,
                user_id=entry.user_id,
                previous_name=entry.previous_name,
                new_name=entry.new_name,
                reason=entry.reason,
                created_at=entry.created_at,
            )
        )


class PgAuditEvents:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, event: AuditEvent) -> None:
        self._connection.execute(
            insert(tables.audit_events).values(
                id=event.id,
                subject=event.subject.value,
                subject_id=event.subject_id,
                actor_id=event.actor_id,
                action=event.action.value,
                previous_value=event.previous_value,
                current_value=event.current_value,
                reason=event.reason,
                created_at=event.created_at,
            )
        )

    def list_for(self, subject: AuditSubject, subject_id: UUID) -> tuple[AuditEvent, ...]:
        rows = self._connection.execute(
            select(tables.audit_events)
            .where(tables.audit_events.c.subject == subject.value)
            .where(tables.audit_events.c.subject_id == subject_id)
            .order_by(tables.audit_events.c.created_at)
        ).mappings()
        return tuple(
            AuditEvent(
                id=row["id"],
                subject=AuditSubject(row["subject"]),
                subject_id=row["subject_id"],
                actor_id=row["actor_id"],
                action=AuditAction(row["action"]),
                previous_value=row["previous_value"],
                current_value=row["current_value"],
                reason=row["reason"],
                created_at=row["created_at"],
            )
            for row in rows
        )


def repositories_for(connection: Connection) -> Repositories:
    return Repositories(
        users=PgUsers(connection),
        sessions=PgSessions(connection),
        attempts=PgAttempts(connection),
        companies=PgCompanies(connection),
        facts=PgFacts(connection),
        consents=PgConsents(connection),
        requests=PgRequests(connection),
        responses=PgResponses(connection),
        applications=PgApplications(connection),
        support_cases=PgSupportCases(connection),
        support_messages=PgSupportMessages(connection),
        name_changes=PgNameChangeAudits(connection),
        audit_events=PgAuditEvents(connection),
    )


class PostgresStorage:
    """Одна транзакция PostgreSQL на блок `with`: при исключении откатывается всё."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @contextmanager
    def transaction(self) -> Iterator[Repositories]:
        with self._engine.begin() as connection:
            yield repositories_for(connection)
