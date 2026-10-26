"""Preserve policy precision and original automatic decision terms.

Revision ID: 0006
Revises: 0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "policy_versions",
        "auto_payment_share",
        existing_type=sa.Numeric(precision=5, scale=4),
        type_=sa.Numeric(),
        existing_nullable=False,
    )
    op.add_column("applications", sa.Column("decision_terms", postgresql.JSONB(), nullable=True))
    # Без принятого встречного предложения текущие условия совпадают с исходными.
    # У старых принятых предложений исходные числа неизвестны: не восстанавливаем их из текста.
    op.execute(
        sa.text(
            "UPDATE applications AS a SET decision_terms = jsonb_build_object("
            "'amount', a.amount::text, 'term', a.term_months, "
            "'annual_rate', a.annual_rate::text, 'monthly_payment', a.monthly_payment::text) "
            "WHERE NOT EXISTS (SELECT 1 FROM audit_events AS e "
            "WHERE e.application_id = a.id AND e.action = 'counter_accepted')"
        )
    )


def downgrade() -> None:
    # Откат не должен незаметно округлять уже включённые параметры политики.
    op.execute(
        sa.text(
            "DO $$ BEGIN IF EXISTS (SELECT 1 FROM policy_versions "
            "WHERE auto_payment_share <> round(auto_payment_share, 4)) THEN "
            "RAISE EXCEPTION 'Policy precision cannot be reduced without losing data'; "
            "END IF; END $$"
        )
    )
    op.drop_column("applications", "decision_terms")
    op.alter_column(
        "policy_versions",
        "auto_payment_share",
        existing_type=sa.Numeric(),
        type_=sa.Numeric(precision=5, scale=4),
        existing_nullable=False,
    )
