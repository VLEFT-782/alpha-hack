from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import NoReturn
from uuid import UUID

from psycopg.errors import UniqueViolation
from sqlalchemy import (
    ColumnElement,
    Connection,
    Engine,
    RowMapping,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.domain.audit import (
    GENESIS_HASH,
    AuditAction,
    AuditEvent,
    AuditScope,
    ChainLink,
    chain_hash,
)
from app.domain.base import InvariantError
from app.domain.credit import Application, ApplicationStatus, SnapshotEntry, Terms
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
from app.domain.lifecycle import ActorKind
from app.domain.money import Money, TermMonths
from app.domain.policy import FIRST_NUMBER, PolicyParams, PolicyStatus, PolicyVersion
from app.domain.support import (
    Attachment,
    AttachmentInfo,
    AuthorKind,
    Message,
    Ticket,
    TicketStatus,
    TicketTopic,
)
from app.domain.system import Heartbeat, QueueStat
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

    def failure_times(
        self, email: Email, since: datetime, source: str | None
    ) -> tuple[datetime, ...]:
        statement = (
            select(tables.login_failures.c.at)
            .where(tables.login_failures.c.email == email.value)
            .where(tables.login_failures.c.at > since)
            .order_by(tables.login_failures.c.at)
        )
        if source is not None:
            statement = statement.where(tables.login_failures.c.source == source)
        return tuple(self._connection.execute(statement).scalars())

    def record_failure(self, email: Email, at: datetime, source: str) -> None:
        self._connection.execute(
            insert(tables.login_failures).values(email=email.value, at=at, source=source)
        )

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

    def list_members(self, company_id: UUID) -> tuple[Membership, ...]:
        rows = self._connection.execute(
            select(tables.memberships)
            .where(tables.memberships.c.company_id == company_id)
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

    def list_for_company(self, company_id: UUID) -> tuple[SourceRequest, ...]:
        columns = tables.source_requests.c
        rows = self._connection.execute(
            select(tables.source_requests)
            .where(columns.company_id == company_id)
            .order_by(columns.created_at, columns.id)
        ).mappings()
        return tuple(_request(row) for row in rows)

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


def _optional_money(raw: Decimal | None) -> Money | None:
    return Money(amount=Decimal(raw)) if raw is not None else None


def _offer(row: RowMapping) -> Terms | None:
    amount = _optional_money(row["offer_amount"])
    payment = _optional_money(row["offer_payment"])
    if amount is None or payment is None:
        return None
    return Terms(
        amount=amount,
        term=TermMonths(value=row["offer_term_months"]),
        annual_rate=Decimal(row["offer_rate"]),
        monthly_payment=payment,
    )


def _reasons(raw: list[object]) -> tuple[str, ...]:
    return tuple(str(item) for item in raw)


def _decision_terms(row: RowMapping) -> Terms | None:
    raw = row["decision_terms"]
    if raw is None:
        return None
    return Terms(
        amount=Money(amount=Decimal(raw["amount"])),
        term=TermMonths(value=raw["term"]),
        annual_rate=Decimal(raw["annual_rate"]),
        monthly_payment=Money(amount=Decimal(raw["monthly_payment"])),
    )


def _terms_json(terms: Terms | None) -> dict[str, object] | None:
    if terms is None:
        return None
    return {
        "amount": str(terms.amount.amount),
        "term": terms.term.value,
        "annual_rate": str(terms.annual_rate),
        "monthly_payment": str(terms.monthly_payment.amount),
    }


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
        risk_reasons=_reasons(row["risk_reasons"]),
        snapshot=_snapshot_entries(row["snapshot"]),
        status=ApplicationStatus(row["status"]),
        request_key=row["request_key"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        version=row["version"],
        probability=row["probability"],
        client_note=row["client_note"],
        assignee_id=row["assignee_id"],
        offer=_offer(row),
        decision_terms=_decision_terms(row),
    )


def _application_values(application: Application) -> dict[str, object]:
    offer = application.offer
    return {
        "product_code": application.product_code,
        "amount": application.amount.amount,
        "term_months": application.term.value,
        "annual_rate": application.annual_rate,
        "monthly_payment": application.monthly_payment.amount,
        "risk_points": application.risk_points,
        "risk_reasons": list(application.risk_reasons),
        "status": application.status.value,
        "updated_at": application.updated_at,
        "version": application.version,
        "probability": application.probability,
        "client_note": application.client_note,
        "assignee_id": application.assignee_id,
        "offer_amount": offer.amount.amount if offer else None,
        "offer_term_months": offer.term.value if offer else None,
        "offer_rate": offer.annual_rate if offer else None,
        "offer_payment": offer.monthly_payment.amount if offer else None,
        "decision_terms": _terms_json(application.decision_terms),
    }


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
                    snapshot=_snapshot_json(application.snapshot),
                    request_key=application.request_key,
                    created_at=application.created_at,
                    **_application_values(application),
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

    def save(self, application: Application, expected_version: int) -> bool:
        values = _application_values(application)
        values["decision_terms"] = func.coalesce(
            tables.applications.c.decision_terms,
            literal(_terms_json(application.decision_terms), type_=JSONB(none_as_null=True)),
        )
        try:
            result = self._connection.execute(
                update(tables.applications)
                .where(tables.applications.c.id == application.id)
                .where(tables.applications.c.version == expected_version)
                .values(**values)
            )
        except IntegrityError as error:
            # Индекс «одна открытая заявка»: другая заявка компании уже занимает её.
            raise DuplicateError from error
        return result.rowcount == 1

    def list_by_status(
        self, statuses: tuple[ApplicationStatus, ...], limit: int
    ) -> tuple[Application, ...]:
        rows = self._connection.execute(
            select(tables.applications)
            .where(tables.applications.c.status.in_([status.value for status in statuses]))
            .order_by(tables.applications.c.created_at)
            .limit(limit)
        ).mappings()
        return tuple(_application(row) for row in rows)

    def list_recent(
        self, statuses: tuple[ApplicationStatus, ...], limit: int
    ) -> tuple[Application, ...]:
        rows = self._connection.execute(
            select(tables.applications)
            .where(tables.applications.c.status.in_([status.value for status in statuses]))
            .order_by(tables.applications.c.updated_at.desc())
            .limit(limit)
        ).mappings()
        return tuple(_application(row) for row in rows)

    def claim_due(
        self, status: ApplicationStatus, updated_before: datetime, limit: int
    ) -> tuple[Application, ...]:
        rows = (
            self._connection.execute(
                select(tables.applications)
                .where(tables.applications.c.status == status.value)
                .where(tables.applications.c.updated_at <= updated_before)
                .order_by(tables.applications.c.updated_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            .mappings()
            .all()
        )
        return tuple(_application(row) for row in rows)


def _audit(row: RowMapping) -> AuditEvent:
    return AuditEvent(
        id=row["id"],
        at=row["at"],
        actor_kind=ActorKind(row["actor_kind"]),
        actor_id=row["actor_id"],
        action=AuditAction(row["action"]),
        summary=row["summary"],
        reason=row["reason"],
        application_id=row["application_id"],
        company_id=row["company_id"],
        ticket_id=row["ticket_id"],
        subject_user_id=row["subject_user_id"],
        request_id=row["request_id"],
        from_status=row["from_status"],
        to_status=row["to_status"],
        rules_version=row["rules_version"],
    )


AUDIT_CHAIN_LOCK = 7_204_100_002


class PgAudit:
    """Журнал аудита только дополняется."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def last_hash(self) -> str | None:
        columns = tables.audit_events.c
        statement = select(columns.hash).order_by(columns.seq.desc()).limit(1)
        return self._connection.execute(statement).scalar_one_or_none()

    def add(self, event: AuditEvent) -> None:
        # Записи цепочки пишутся строго по одной: следующий номер и хэш зависят от последней записи.
        self._connection.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": AUDIT_CHAIN_LOCK}
        )
        prev_hash = self.last_hash() or GENESIS_HASH
        self._connection.execute(
            insert(tables.audit_events).values(
                id=event.id,
                at=event.at,
                actor_kind=event.actor_kind.value,
                actor_id=event.actor_id,
                action=event.action.value,
                summary=event.summary,
                reason=event.reason,
                application_id=event.application_id,
                company_id=event.company_id,
                ticket_id=event.ticket_id,
                subject_user_id=event.subject_user_id,
                request_id=event.request_id,
                from_status=event.from_status,
                to_status=event.to_status,
                rules_version=event.rules_version,
                prev_hash=prev_hash,
                hash=chain_hash(prev_hash, event),
            )
        )

    def list_for_request(self, request_id: str) -> tuple[AuditEvent, ...]:
        columns = tables.audit_events.c
        return self._list(columns.request_id == request_id, None)

    def list_chain(self, after_seq: int, limit: int) -> tuple[ChainLink, ...]:
        columns = tables.audit_events.c
        statement = (
            select(tables.audit_events)
            .where(columns.seq > after_seq)
            .order_by(columns.seq)
            .limit(limit)
        )
        rows = self._connection.execute(statement).mappings()
        return tuple(
            ChainLink(
                seq=row["seq"], event=_audit(row), prev_hash=row["prev_hash"], hash=row["hash"]
            )
            for row in rows
        )

    def has_since(
        self, application_id: UUID, actor_id: UUID, action: AuditAction, since: datetime
    ) -> bool:
        columns = tables.audit_events.c
        statement = (
            select(columns.id)
            .where(columns.application_id == application_id)
            .where(columns.actor_id == actor_id)
            .where(columns.action == action.value)
            .where(columns.at >= since)
            .limit(1)
        )
        return self._connection.execute(statement).first() is not None

    def _list(self, condition: ColumnElement[bool], limit: int | None) -> tuple[AuditEvent, ...]:
        statement = select(tables.audit_events).where(condition)
        if limit is None:
            statement = statement.order_by(tables.audit_events.c.at, tables.audit_events.c.id)
        else:
            statement = statement.order_by(
                tables.audit_events.c.at.desc(), tables.audit_events.c.id.desc()
            ).limit(limit)
        return tuple(_audit(row) for row in self._connection.execute(statement).mappings())

    def list_for_application(self, application_id: UUID) -> tuple[AuditEvent, ...]:
        return self._list(tables.audit_events.c.application_id == application_id, None)

    def list_for_ticket(self, ticket_id: UUID) -> tuple[AuditEvent, ...]:
        return self._list(tables.audit_events.c.ticket_id == ticket_id, None)

    def list_recent(self, scope: AuditScope, limit: int) -> tuple[AuditEvent, ...]:
        columns = tables.audit_events.c
        condition: ColumnElement[bool]
        if scope is AuditScope.APPLICATIONS:
            condition = or_(
                columns.application_id.is_not(None),
                columns.action.in_(
                    (
                        AuditAction.POLICY_DRAFTED,
                        AuditAction.POLICY_ACTIVATED,
                        AuditAction.POLICY_DISCARDED,
                    )
                ),
            )
        else:
            condition = or_(
                columns.ticket_id.is_not(None), columns.action == AuditAction.NAME_CORRECTED
            )
        return self._list(condition, limit)


def _ticket(row: RowMapping) -> Ticket:
    return Ticket(
        id=row["id"],
        user_id=row["user_id"],
        topic=TicketTopic(row["topic"]),
        subject=row["subject"],
        status=TicketStatus(row["status"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        version=row["version"],
        assignee_id=row["assignee_id"],
    )


class PgTickets:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, ticket: Ticket) -> None:
        try:
            self._connection.execute(
                insert(tables.support_tickets).values(
                    id=ticket.id,
                    user_id=ticket.user_id,
                    topic=ticket.topic.value,
                    subject=ticket.subject,
                    status=ticket.status.value,
                    assignee_id=ticket.assignee_id,
                    version=ticket.version,
                    created_at=ticket.created_at,
                    updated_at=ticket.updated_at,
                )
            )
        except IntegrityError as error:
            _duplicate_or_raise(error)

    def save(self, ticket: Ticket, expected_version: int) -> bool:
        result = self._connection.execute(
            update(tables.support_tickets)
            .where(tables.support_tickets.c.id == ticket.id)
            .where(tables.support_tickets.c.version == expected_version)
            .values(
                status=ticket.status.value,
                assignee_id=ticket.assignee_id,
                version=ticket.version,
                updated_at=ticket.updated_at,
            )
        )
        return result.rowcount == 1

    def find_by_id(self, ticket_id: UUID) -> Ticket | None:
        row = (
            self._connection.execute(
                select(tables.support_tickets).where(tables.support_tickets.c.id == ticket_id)
            )
            .mappings()
            .first()
        )
        return _ticket(row) if row is not None else None

    def list_for_user(self, user_id: UUID) -> tuple[Ticket, ...]:
        rows = self._connection.execute(
            select(tables.support_tickets)
            .where(tables.support_tickets.c.user_id == user_id)
            .order_by(tables.support_tickets.c.created_at.desc())
        ).mappings()
        return tuple(_ticket(row) for row in rows)

    def list_open(self) -> tuple[Ticket, ...]:
        rows = self._connection.execute(
            select(tables.support_tickets)
            .where(tables.support_tickets.c.status == TicketStatus.OPEN.value)
            .order_by(tables.support_tickets.c.created_at)
        ).mappings()
        return tuple(_ticket(row) for row in rows)


def _message(row: RowMapping) -> Message:
    return Message(
        id=row["id"],
        ticket_id=row["ticket_id"],
        author_id=row["author_id"],
        author_kind=AuthorKind(row["author_kind"]),
        text=row["text"],
        created_at=row["created_at"],
        attachment_id=row["attachment_id"],
    )


class PgMessages:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, message: Message) -> None:
        self._connection.execute(
            insert(tables.support_messages).values(
                id=message.id,
                ticket_id=message.ticket_id,
                author_id=message.author_id,
                author_kind=message.author_kind.value,
                text=message.text,
                attachment_id=message.attachment_id,
                created_at=message.created_at,
            )
        )

    def list_for_ticket(self, ticket_id: UUID) -> tuple[Message, ...]:
        rows = self._connection.execute(
            select(tables.support_messages)
            .where(tables.support_messages.c.ticket_id == ticket_id)
            .order_by(tables.support_messages.c.created_at, tables.support_messages.c.id)
        ).mappings()
        return tuple(_message(row) for row in rows)


class PgAttachments:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, attachment: Attachment) -> None:
        self._connection.execute(
            insert(tables.attachments).values(
                id=attachment.id,
                ticket_id=attachment.ticket_id,
                uploaded_by=attachment.uploaded_by,
                filename=attachment.filename,
                content_type=attachment.content_type,
                content=attachment.content,
                created_at=attachment.created_at,
            )
        )

    def find_by_id(self, attachment_id: UUID) -> Attachment | None:
        row = (
            self._connection.execute(
                select(tables.attachments).where(tables.attachments.c.id == attachment_id)
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        return Attachment(
            id=row["id"],
            ticket_id=row["ticket_id"],
            uploaded_by=row["uploaded_by"],
            filename=row["filename"],
            content_type=row["content_type"],
            content=bytes(row["content"]),
            created_at=row["created_at"],
        )

    def list_info_for_ticket(self, ticket_id: UUID) -> tuple[AttachmentInfo, ...]:
        table = tables.attachments
        rows = self._connection.execute(
            select(
                table.c.id,
                table.c.filename,
                table.c.content_type,
                func.octet_length(table.c.content).label("size"),
            ).where(table.c.ticket_id == ticket_id)
        ).mappings()
        return tuple(
            AttachmentInfo(
                id=row["id"],
                filename=row["filename"],
                content_type=row["content_type"],
                size=int(row["size"]),
            )
            for row in rows
        )


class PgHeartbeats:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def start(self, name: str, at: datetime) -> None:
        columns = tables.worker_heartbeats.c
        values = {
            "name": name,
            "started_at": at,
            "last_tick_at": at,
            "ticks": 0,
            "paused": False,
            "last_error": None,
            "last_error_at": None,
        }
        statement = pg_insert(tables.worker_heartbeats).values(**values)
        update_values = {key: value for key, value in values.items() if key != "name"}
        self._connection.execute(
            statement.on_conflict_do_update(index_elements=[columns.name], set_=update_values)
        )

    def beat(self, name: str, at: datetime, error: str | None) -> None:
        values: dict[str, object] = {
            "last_tick_at": at,
            "ticks": tables.worker_heartbeats.c.ticks + 1,
        }
        if error is not None:
            values["last_error"] = error
            values["last_error_at"] = at
        self._connection.execute(
            update(tables.worker_heartbeats)
            .where(tables.worker_heartbeats.c.name == name)
            .values(**values)
        )

    def set_paused(self, name: str, paused: bool) -> None:  # noqa: FBT001 — состояние, а не режим
        self._connection.execute(
            update(tables.worker_heartbeats)
            .where(tables.worker_heartbeats.c.name == name)
            .values(paused=paused)
        )

    def find(self, name: str) -> Heartbeat | None:
        row = (
            self._connection.execute(
                select(tables.worker_heartbeats).where(tables.worker_heartbeats.c.name == name)
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        return Heartbeat(
            name=row["name"],
            started_at=row["started_at"],
            last_tick_at=row["last_tick_at"],
            ticks=row["ticks"],
            paused=row["paused"],
            last_error=row["last_error"],
            last_error_at=row["last_error_at"],
        )


OPEN_REQUESTS = (RequestStatus.PENDING.value, RequestStatus.RETRYING.value)


class PgMonitor:
    """Сводные величины для страницы системы и метрик: только чтение."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def applications_by_status(self) -> tuple[tuple[str, int], ...]:
        column = tables.applications.c.status
        rows = self._connection.execute(select(column, func.count()).group_by(column))
        return tuple((status, count) for status, count in rows)

    def source_queues(self) -> tuple[QueueStat, ...]:
        columns = tables.source_requests.c
        rows = self._connection.execute(
            select(columns.source, func.count(), func.min(columns.created_at))
            .where(columns.status.in_(OPEN_REQUESTS))
            .group_by(columns.source)
        )
        found = {SourceKind(source): (count, oldest) for source, count, oldest in rows}
        return tuple(
            QueueStat(
                source=kind,
                depth=found.get(kind, (0, None))[0],
                oldest_created_at=found.get(kind, (0, None))[1],
            )
            for kind in (SourceKind.REGISTRY, SourceKind.BUREAU)
        )

    def count_stuck(self, status: ApplicationStatus, updated_before: datetime) -> int:
        columns = tables.applications.c
        statement = (
            select(func.count())
            .where(columns.status == status.value)
            .where(columns.updated_at < updated_before)
        )
        return int(self._connection.execute(statement).scalar_one())

    def oldest_waiting_review(self) -> datetime | None:
        columns = tables.applications.c
        statement = select(func.min(columns.updated_at)).where(
            columns.status == ApplicationStatus.MANUAL_REVIEW.value,
            columns.assignee_id.is_(None),
        )
        oldest = self._connection.execute(statement).scalar_one()
        return oldest if isinstance(oldest, datetime) else None

    def audit_by_action(self) -> tuple[tuple[str, int], ...]:
        column = tables.audit_events.c.action
        rows = self._connection.execute(select(column, func.count()).group_by(column))
        return tuple((action, count) for action, count in rows)


class PgSeen:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def mark(self, user_id: UUID, application_id: UUID, status: str, at: datetime) -> None:
        columns = tables.application_seen.c
        values = {
            "user_id": user_id,
            "application_id": application_id,
            "status": status,
            "seen_at": at,
        }
        statement = pg_insert(tables.application_seen).values(**values)
        self._connection.execute(
            statement.on_conflict_do_update(
                index_elements=[columns.user_id, columns.application_id],
                set_={"status": status, "seen_at": at},
            )
        )

    def statuses_for(self, user_id: UUID) -> tuple[tuple[UUID, str], ...]:
        columns = tables.application_seen.c
        rows = self._connection.execute(
            select(columns.application_id, columns.status).where(columns.user_id == user_id)
        )
        return tuple((application_id, status) for application_id, status in rows)


def _policy(row: RowMapping) -> PolicyVersion:
    return PolicyVersion(
        id=row["id"],
        number=row["number"],
        params=PolicyParams(
            auto_approve_from=row["auto_approve_from"],
            auto_reject_below=row["auto_reject_below"],
            reject_delinquencies=row["reject_delinquencies"],
            auto_payment_share=Decimal(row["auto_payment_share"]),
        ),
        status=PolicyStatus(row["status"]),
        note=row["note"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        activated_by=row["activated_by"],
        activated_at=row["activated_at"],
    )


class PgPolicies:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def add(self, version: PolicyVersion) -> None:
        params = version.params
        values = {
            "id": version.id,
            "number": version.number,
            "auto_approve_from": params.auto_approve_from,
            "auto_reject_below": params.auto_reject_below,
            "reject_delinquencies": params.reject_delinquencies,
            "auto_payment_share": params.auto_payment_share,
            "status": version.status.value,
            "note": version.note,
            "created_by": version.created_by,
            "created_at": version.created_at,
            "activated_by": version.activated_by,
            "activated_at": version.activated_at,
        }
        try:
            with self._connection.begin_nested():
                self._connection.execute(insert(tables.policy_versions).values(**values))
        except IntegrityError as error:
            _duplicate_or_raise(error)

    def set_status(
        self,
        version_id: UUID,
        status: PolicyStatus,
        *,
        expected_status: PolicyStatus,
        activated_by: UUID | None = None,
        activated_at: datetime | None = None,
    ) -> bool:
        changes: dict[str, object] = {"status": status.value}
        if activated_at is not None:
            changes |= {"activated_by": activated_by, "activated_at": activated_at}
        columns = tables.policy_versions.c
        try:
            with self._connection.begin_nested():
                result = self._connection.execute(
                    update(tables.policy_versions)
                    .where(columns.id == version_id, columns.status == expected_status.value)
                    .values(**changes)
                )
                return result.rowcount == 1
        except IntegrityError as error:
            _duplicate_or_raise(error)
            raise

    def _one(self, condition: ColumnElement[bool]) -> PolicyVersion | None:
        row = (
            self._connection.execute(select(tables.policy_versions).where(condition))
            .mappings()
            .first()
        )
        return _policy(row) if row else None

    def find_by_id(self, version_id: UUID) -> PolicyVersion | None:
        return self._one(tables.policy_versions.c.id == version_id)

    def find_by_number(self, number: int) -> PolicyVersion | None:
        return self._one(tables.policy_versions.c.number == number)

    def active(self) -> PolicyVersion | None:
        return self._one(tables.policy_versions.c.status == PolicyStatus.ACTIVE.value)

    def draft(self) -> PolicyVersion | None:
        return self._one(tables.policy_versions.c.status == PolicyStatus.DRAFT.value)

    def list_all(self) -> tuple[PolicyVersion, ...]:
        columns = tables.policy_versions.c
        rows = self._connection.execute(
            select(tables.policy_versions).order_by(columns.number.desc())
        ).mappings()
        return tuple(_policy(row) for row in rows)

    def next_number(self) -> int:
        top = self._connection.execute(select(func.max(tables.policy_versions.c.number))).scalar()
        return FIRST_NUMBER if top is None else int(top) + 1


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
        audit=PgAudit(connection),
        tickets=PgTickets(connection),
        messages=PgMessages(connection),
        attachments=PgAttachments(connection),
        heartbeats=PgHeartbeats(connection),
        monitor=PgMonitor(connection),
        seen=PgSeen(connection),
        policies=PgPolicies(connection),
    )


class PostgresStorage:
    """Одна транзакция PostgreSQL на блок `with`: при исключении откатывается всё."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @contextmanager
    def transaction(self) -> Iterator[Repositories]:
        with self._engine.begin() as connection:
            yield repositories_for(connection)

    def wipe(self) -> None:
        """Сброс демонстрации: единственный путь, где база пропускает `TRUNCATE` журнала."""
        names = ", ".join(table.name for table in tables.metadata.sorted_tables)
        with self._engine.begin() as connection:
            connection.execute(text("SET LOCAL app.demo_reset = 'on'"))
            connection.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
