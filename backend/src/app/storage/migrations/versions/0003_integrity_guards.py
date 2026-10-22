"""integrity guards: one open application, attachments index, append-only audit

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OPEN = "status NOT IN ('rejected', 'withdrawn', 'disbursed')"


def upgrade() -> None:
    op.create_index(
        "uq_applications_one_open",
        "applications",
        ["company_id"],
        unique=True,
        postgresql_where=sa.text(OPEN),
    )
    op.create_index("ix_attachments_ticket", "attachments", ["ticket_id"], unique=False)
    # Журнал аудита только дополняется: изменение и удаление записей отклоняет сама база.
    op.execute(
        """
        CREATE FUNCTION audit_events_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_events: записи журнала не изменяются и не удаляются';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_events_append_only
        BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION audit_events_append_only()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER audit_events_append_only ON audit_events")
    op.execute("DROP FUNCTION audit_events_append_only()")
    op.drop_index("ix_attachments_ticket", table_name="attachments")
    op.drop_index("uq_applications_one_open", table_name="applications")
