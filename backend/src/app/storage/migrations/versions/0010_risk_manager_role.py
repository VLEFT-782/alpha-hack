"""demo account risk@example.ru becomes a risk manager: only that role changes the credit policy

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE users SET role = 'risk_manager' "
        "WHERE email = 'risk@example.ru' AND role = 'credit_officer'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE users SET role = 'credit_officer' "
        "WHERE email = 'risk@example.ru' AND role = 'risk_manager'"
    )
