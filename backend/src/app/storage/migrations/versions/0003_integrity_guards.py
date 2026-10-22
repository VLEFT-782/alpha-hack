"""integrity guards: one open application, one ticket per client, append-only audit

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

# Одобренная заявка не занимает компанию в базе: без расширенного режима она конечная,
# в расширенном повторную подачу пока заявка не подписана и не выдана запрещает сценарий.
OPEN = "status NOT IN ('approved', 'rejected', 'withdrawn', 'disbursed')"


REPOINT_TICKET = tuple(
    f"UPDATE {table} x SET ticket_id = m.keep_id FROM ticket_merge m "  # noqa: S608
    "WHERE x.ticket_id = m.id AND m.id <> m.keep_id"
    for table in ("support_messages", "attachments", "audit_events")
)


def _resolve_duplicates() -> None:
    """Приводит старые данные к новым ограничениям, чтобы индексы создались."""
    # Незавершённые заявки одной компании: остаётся самая новая, прежние считаются отозванными
    # (кроме подписанных: их не отзывают, и если они мешают индексу, миграция остановится).
    op.execute(
        """
        WITH dropped AS (
            UPDATE applications a
            SET status = 'withdrawn', updated_at = now(), version = version + 1
            WHERE a.status NOT IN ('approved', 'signed', 'rejected', 'withdrawn', 'disbursed')
              AND EXISTS (
                SELECT 1 FROM applications b
                WHERE b.company_id = a.company_id
                  AND b.status NOT IN ('approved', 'rejected', 'withdrawn', 'disbursed')
                  AND (b.created_at, b.id) > (a.created_at, a.id)
            )
            RETURNING a.id, a.company_id
        )
        INSERT INTO audit_events (id, at, actor_kind, action, summary, application_id, company_id)
        SELECT gen_random_uuid(), now(), 'system', 'withdrawn',
               'Заявка отозвана при обновлении базы: по компании есть более новая', id, company_id
        FROM dropped
        """
    )
    # Несколько обращений одного клиента: переписка переносится в самое раннее.
    op.execute(
        """
        CREATE TEMPORARY TABLE ticket_merge ON COMMIT DROP AS
        SELECT id, first_value(id) OVER (PARTITION BY user_id ORDER BY created_at, id) AS keep_id
        FROM support_tickets
        """
    )
    for statement in REPOINT_TICKET:
        op.execute(statement)
    # Если открыто было хотя бы одно из обращений, итоговое остаётся открытым.
    op.execute(
        """
        UPDATE support_tickets k SET status = 'open'
        WHERE k.status <> 'open' AND EXISTS (
            SELECT 1 FROM ticket_merge m JOIN support_tickets x ON x.id = m.id
            WHERE m.keep_id = k.id AND x.status = 'open'
        )
        """
    )
    op.execute(
        """
        DELETE FROM support_tickets t USING ticket_merge m
        WHERE t.id = m.id AND m.id <> m.keep_id
        """
    )


def upgrade() -> None:
    _resolve_duplicates()
    op.create_index(
        "uq_applications_one_open",
        "applications",
        ["company_id"],
        unique=True,
        postgresql_where=sa.text(OPEN),
    )
    op.create_index("ix_attachments_ticket", "attachments", ["ticket_id"], unique=False)
    # У клиента одно обращение в поддержку (ADR-0019, спецификация банковской фичи).
    op.drop_index("ix_support_tickets_user", table_name="support_tickets")
    op.create_index("uq_support_tickets_user", "support_tickets", ["user_id"], unique=True)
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
    op.drop_index("uq_support_tickets_user", table_name="support_tickets")
    op.create_index(
        "ix_support_tickets_user", "support_tickets", ["user_id", "created_at"], unique=False
    )
    op.drop_index("ix_attachments_ticket", table_name="attachments")
    op.drop_index("uq_applications_one_open", table_name="applications")
