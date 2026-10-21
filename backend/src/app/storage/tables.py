from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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
    UniqueConstraint("company_id", "request_key", name="uq_applications_company_key"),
)
