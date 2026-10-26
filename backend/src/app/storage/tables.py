from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

metadata = MetaData()

users = Table(
    "users",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("email", String(254), nullable=False, unique=True),
    Column("last_name", String(60), nullable=False),
    Column("first_name", String(60), nullable=False),
    Column("patronymic", String(60), nullable=True),
    Column("phone", String(16), nullable=False),
    Column("password_hash", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("role", String(16), nullable=False, server_default="client"),
)

sessions = Table(
    "sessions",
    metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("csrf_token", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)

login_failures = Table(
    "login_failures",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("email", String(254), nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("source", String(64), nullable=False, server_default=""),
    Index("ix_login_failures_email_at", "email", "at"),
)

companies = Table(
    "companies",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("inn", String(12), nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

memberships = Table(
    "memberships",
    metadata,
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True),
    Column("company_id", UUID(as_uuid=True), ForeignKey("companies.id"), primary_key=True),
    Column("role", String(16), nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

facts = Table(
    "facts",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("company_id", UUID(as_uuid=True), ForeignKey("companies.id"), nullable=False),
    Column("code", String(64), nullable=False),
    Column("value", JSONB, nullable=False),
    Column("source", String(16), nullable=False),
    Column("trust", Integer, nullable=False),
    Column("obtained_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("author_user_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=True),
    Index("ix_facts_company_code", "company_id", "code"),
)

consents = Table(
    "consents",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("company_id", UUID(as_uuid=True), ForeignKey("companies.id"), nullable=True),
    Column("kind", String(32), nullable=False),
    Column("text_version", String(32), nullable=False),
    Column("given", Boolean, nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Index("ix_consents_user_company", "user_id", "company_id", "kind"),
)

source_requests = Table(
    "source_requests",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("company_id", UUID(as_uuid=True), ForeignKey("companies.id"), nullable=False),
    Column("source", String(16), nullable=False),
    Column("status", String(16), nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("next_attempt_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("last_error", Text, nullable=True),
    Index("ix_source_requests_due", "status", "next_attempt_at"),
    Index("ix_source_requests_company", "company_id", "source", "created_at"),
)

source_responses = Table(
    "source_responses",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("company_id", UUID(as_uuid=True), ForeignKey("companies.id"), nullable=False),
    Column("request_id", UUID(as_uuid=True), ForeignKey("source_requests.id"), nullable=False),
    Column("source", String(16), nullable=False),
    Column("obtained_at", DateTime(timezone=True), nullable=False),
    Column("payload", Text, nullable=False),
)

applications = Table(
    "applications",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("company_id", UUID(as_uuid=True), ForeignKey("companies.id"), nullable=False),
    Column("created_by", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("product_code", String(64), nullable=False),
    Column("amount", Numeric(18, 2), nullable=False),
    Column("term_months", Integer, nullable=False),
    Column("annual_rate", Numeric(7, 4), nullable=False),
    Column("monthly_payment", Numeric(18, 2), nullable=False),
    Column("risk_points", Integer, nullable=False),
    Column("risk_reasons", JSONB, nullable=False, server_default="[]"),
    Column("snapshot", JSONB, nullable=False),
    Column("decision_terms", JSONB(none_as_null=True), nullable=True),
    Column("status", String(32), nullable=False),
    Column("request_key", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("version", Integer, nullable=False, server_default="1"),
    Column("probability", Integer, nullable=True),
    Column("client_note", Text, nullable=True),
    Column("assignee_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=True),
    Column("offer_amount", Numeric(18, 2), nullable=True),
    Column("offer_term_months", Integer, nullable=True),
    Column("offer_rate", Numeric(7, 4), nullable=True),
    Column("offer_payment", Numeric(18, 2), nullable=True),
    UniqueConstraint("company_id", "request_key", name="uq_applications_company_key"),
    Index("ix_applications_status_updated", "status", "updated_at"),
    # Одна незавершённая заявка компании на один продукт (ADR-0023); на разные продукты независимы.
    Index(
        "uq_applications_one_open_product",
        "company_id",
        "product_code",
        unique=True,
        postgresql_where=text("status NOT IN ('approved', 'rejected', 'withdrawn', 'disbursed')"),
    ),
)

audit_events = Table(
    "audit_events",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("actor_kind", String(16), nullable=False),
    Column("actor_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=True),
    Column("action", String(32), nullable=False),
    Column("summary", String(500), nullable=False),
    Column("reason", Text, nullable=True),
    Column("application_id", UUID(as_uuid=True), ForeignKey("applications.id"), nullable=True),
    Column("company_id", UUID(as_uuid=True), ForeignKey("companies.id"), nullable=True),
    Column("ticket_id", UUID(as_uuid=True), ForeignKey("support_tickets.id"), nullable=True),
    Column("subject_user_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=True),
    # Наблюдаемость и целостность (ADR-0020): номер в цепочке, номер запроса, переход, правила.
    Column("seq", BigInteger, Identity(always=False), nullable=False),
    Column("request_id", String(64), nullable=True),
    Column("from_status", String(32), nullable=True),
    Column("to_status", String(32), nullable=True),
    Column("rules_version", String(32), nullable=True),
    Column("prev_hash", String(64), nullable=False),
    Column("hash", String(64), nullable=False),
    Index("ix_audit_events_application", "application_id", "at"),
    Index("ix_audit_events_request", "request_id"),
    UniqueConstraint("seq", name="uq_audit_events_seq"),
    Index("ix_audit_events_ticket", "ticket_id", "at"),
    Index("ix_audit_events_at", "at"),
)

support_tickets = Table(
    "support_tickets",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("topic", String(32), nullable=False),
    Column("subject", String(120), nullable=False),
    Column("status", String(16), nullable=False),
    Column("assignee_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=True),
    Column("version", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_support_tickets_status_created", "status", "created_at"),
    Index("uq_support_tickets_user", "user_id", unique=True),
)

attachments = Table(
    "attachments",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("ticket_id", UUID(as_uuid=True), ForeignKey("support_tickets.id"), nullable=False),
    Column("uploaded_by", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("filename", String(120), nullable=False),
    Column("content_type", String(64), nullable=False),
    Column("content", LargeBinary, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_attachments_ticket", "ticket_id"),
)

support_messages = Table(
    "support_messages",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("ticket_id", UUID(as_uuid=True), ForeignKey("support_tickets.id"), nullable=False),
    Column("author_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("author_kind", String(16), nullable=False),
    Column("text", Text, nullable=False),
    Column("attachment_id", UUID(as_uuid=True), ForeignKey("attachments.id"), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_support_messages_ticket", "ticket_id", "created_at"),
)

worker_heartbeats = Table(
    "worker_heartbeats",
    metadata,
    Column("name", String(64), primary_key=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("last_tick_at", DateTime(timezone=True), nullable=False),
    Column("ticks", BigInteger, nullable=False),
    Column("paused", Boolean, nullable=False, server_default=text("false")),
    Column("last_error", Text, nullable=True),
    Column("last_error_at", DateTime(timezone=True), nullable=True),
)

application_seen = Table(
    "application_seen",
    metadata,
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True),
    Column("application_id", UUID(as_uuid=True), ForeignKey("applications.id"), primary_key=True),
    Column("status", String(32), nullable=False),
    Column("seen_at", DateTime(timezone=True), nullable=False),
)

policy_versions = Table(
    "policy_versions",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("number", Integer, nullable=False, unique=True),
    Column("auto_approve_from", Integer, nullable=False),
    Column("auto_reject_below", Integer, nullable=False),
    Column("reject_delinquencies", Integer, nullable=False),
    Column("auto_payment_share", Numeric(), nullable=False),
    Column("status", String(16), nullable=False),
    Column("note", Text, nullable=False),
    Column("created_by", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("activated_by", UUID(as_uuid=True), ForeignKey("users.id"), nullable=True),
    Column("activated_at", DateTime(timezone=True), nullable=True),
    # Не больше одной действующей версии и одного черновика: правило проверяет сама база.
    Index(
        "uq_policy_versions_active",
        "status",
        unique=True,
        postgresql_where=text("status = 'active'"),
    ),
    Index(
        "uq_policy_versions_draft",
        "status",
        unique=True,
        postgresql_where=text("status = 'draft'"),
    ),
)
