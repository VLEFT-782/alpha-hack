"""one open application per product: a company may apply to different products independently

Revision ID: 0007
Revises: 0006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OPEN = "status NOT IN ('approved', 'rejected', 'withdrawn', 'disbursed')"


def upgrade() -> None:
    # Повторные незавершённые заявки на один продукт: остаётся самая новая, прежние отзываются
    # (подписанные не трогаются: если они мешают индексу, миграция остановится).
    op.execute(
        """
        WITH dropped AS (
            UPDATE applications a
            SET status = 'withdrawn', updated_at = now(), version = version + 1
            WHERE a.status NOT IN ('approved', 'signed', 'rejected', 'withdrawn', 'disbursed')
              AND EXISTS (
                SELECT 1 FROM applications b
                WHERE b.company_id = a.company_id
                  AND b.product_code = a.product_code
                  AND b.status NOT IN ('approved', 'rejected', 'withdrawn', 'disbursed')
                  AND (b.created_at, b.id) > (a.created_at, a.id)
            )
            RETURNING a.id, a.company_id
        )
        INSERT INTO audit_events (id, at, actor_kind, action, summary, application_id, company_id)
        SELECT gen_random_uuid(), now(), 'system', 'withdrawn',
               'Заявка отозвана при обновлении базы: по продукту есть более новая', id, company_id
        FROM dropped
        """
    )
    op.create_index(
        "uq_applications_one_open_product",
        "applications",
        ["company_id", "product_code"],
        unique=True,
        postgresql_where=sa.text(OPEN),
    )


def downgrade() -> None:
    op.drop_index("uq_applications_one_open_product", table_name="applications")
