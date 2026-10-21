from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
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
    Column("role", String(24), nullable=False, server_default="client"),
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
    Column("snapshot", JSONB, nullable=False),
    Column("status", String(32), nullable=False),
    Column("request_key", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("assigned_to", UUID(as_uuid=True), ForeignKey("users.id"), nullable=True),
    UniqueConstraint("company_id", "request_key", name="uq_applications_company_key"),
)

application_decisions = Table(
    "application_decisions",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("application_id", UUID(as_uuid=True), ForeignKey("applications.id"), nullable=False),
    Column("actor_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("outcome", String(16), nullable=False),
    Column("reason", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_application_decisions_application", "application_id", "created_at"),
)

support_cases = Table(
    "support_cases",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("status", String(16), nullable=False),
    Column("assigned_to", UUID(as_uuid=True), ForeignKey("users.id"), nullable=True),
    Index("ix_support_cases_queue", "status", "created_at"),
    Index("ix_support_cases_assignee", "assigned_to", "status"),
)

support_messages = Table(
    "support_messages",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("case_id", UUID(as_uuid=True), ForeignKey("support_cases.id"), nullable=False),
    Column("author_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("body", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("file_name", String(255), nullable=True),
    Column("media_type", String(64), nullable=True),
    Column("file_content", LargeBinary, nullable=True),
    Index("ix_support_messages_case", "case_id", "created_at"),
)

name_change_audits = Table(
    "name_change_audits",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("actor_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("previous_name", String(200), nullable=False),
    Column("new_name", String(200), nullable=False),
    Column("reason", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_name_change_audits_user", "user_id", "created_at"),
)

audit_events = Table(
    "audit_events",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("subject", String(24), nullable=False),
    Column("subject_id", UUID(as_uuid=True), nullable=False),
    Column("actor_id", UUID(as_uuid=True), ForeignKey("users.id"), nullable=False),
    Column("action", String(24), nullable=False),
    Column("previous_value", Text, nullable=True),
    Column("current_value", Text, nullable=True),
    Column("reason", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_audit_events_subject", "subject", "subject_id", "created_at"),
)
