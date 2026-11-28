"""release commit tickets: Jira keys from commit messages, to split shared projects

Revision ID: 6e3f9a2b1c55
Revises: 5d2e8b1c7a40
Create Date: 2026-11-22 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6e3f9a2b1c55"
down_revision: str | None = "5d2e8b1c7a40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # NULL = not fetched; the next release sync fills it in for existing releases.
    with op.batch_alter_table("release", schema=None) as batch_op:
        batch_op.add_column(sa.Column("commit_tickets", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("release", schema=None) as batch_op:
        batch_op.drop_column("commit_tickets")
