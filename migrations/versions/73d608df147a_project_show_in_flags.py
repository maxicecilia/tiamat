"""project show_in flags: which dashboard surfaces list a project

Revision ID: 73d608df147a
Revises: d4903b344fe6
Create Date: 2026-12-22 17:37:33.239322

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "73d608df147a"
down_revision: str | None = "d4903b344fe6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FLAGS = ("show_in_queue", "show_in_deploys", "show_in_metrics")


def upgrade() -> None:
    # Existing projects stay visible everywhere.
    with op.batch_alter_table("project", schema=None) as batch_op:
        for flag in FLAGS:
            batch_op.add_column(
                sa.Column(flag, sa.Boolean(), nullable=False, server_default=sa.true())
            )


def downgrade() -> None:
    with op.batch_alter_table("project", schema=None) as batch_op:
        for flag in reversed(FLAGS):
            batch_op.drop_column(flag)
