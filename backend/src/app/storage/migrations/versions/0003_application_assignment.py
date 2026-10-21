"""persist ownership of manual application reviews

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


def upgrade() -> None:
    op.add_column("applications", sa.Column("assigned_to", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_applications_assigned_to_users", "applications", "users", ["assigned_to"], ["id"]
    )
    op.create_index("ix_applications_assignment", "applications", ["status", "assigned_to"])


def downgrade() -> None:
    op.drop_index("ix_applications_assignment", table_name="applications")
    op.drop_constraint("fk_applications_assigned_to_users", "applications", type_="foreignkey")
    op.drop_column("applications", "assigned_to")
