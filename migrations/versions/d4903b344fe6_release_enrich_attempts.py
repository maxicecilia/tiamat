"""release enrich attempts: retry a compare that found no range, then give up

Revision ID: d4903b344fe6
Revises: b7d1c3e5f902
Create Date: 2026-12-22 00:20:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4903b344fe6"
down_revision: str | None = "b7d1c3e5f902"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("release", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("enrich_attempts", sa.Integer(), nullable=False, server_default="0")
        )
    # A compare that 404ed used to be stored as enriched with nothing found; retry those.
    op.execute(
        "UPDATE release SET enriched_at = NULL WHERE enriched_at IS NOT NULL "
        "AND lead_time_hours IS NULL AND commit_tickets = '[]'"
    )


def downgrade() -> None:
    with op.batch_alter_table("release", schema=None) as batch_op:
        batch_op.drop_column("enrich_attempts")
