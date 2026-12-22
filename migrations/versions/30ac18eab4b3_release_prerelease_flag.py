"""release prerelease flag: GitHub prereleases are not deploys

Revision ID: 30ac18eab4b3
Revises: 9c4e2f7a1b30
Create Date: 2026-12-21 23:48:52.655894

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "30ac18eab4b3"
down_revision: str | None = "9c4e2f7a1b30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing rows start as releases; the next release sync sets the real flag.
    with op.batch_alter_table("release", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("prerelease", sa.Boolean(), nullable=False, server_default=sa.false())
        )


def downgrade() -> None:
    with op.batch_alter_table("release", schema=None) as batch_op:
        batch_op.drop_column("prerelease")
