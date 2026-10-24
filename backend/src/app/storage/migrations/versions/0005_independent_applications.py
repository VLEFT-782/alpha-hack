"""independent applications: a company may have several open applications at once

Revision ID: 0005
Revises: 0004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OPEN = "status NOT IN ('approved', 'rejected', 'withdrawn', 'disbursed')"


def upgrade() -> None:
    op.drop_index("uq_applications_one_open", table_name="applications")


def downgrade() -> None:
    # При нескольких открытых заявках у компании индекс не создастся: лишние сначала завершают.
    op.create_index(
        "uq_applications_one_open",
        "applications",
        ["company_id"],
        unique=True,
        postgresql_where=sa.text(OPEN),
    )
