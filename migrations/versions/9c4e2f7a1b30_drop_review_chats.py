"""drop review chats: the Reviews feature was removed

Revision ID: 9c4e2f7a1b30
Revises: 8bd4ad0d5084
Create Date: 2026-12-21 21:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "9c4e2f7a1b30"
down_revision: str | None = "8bd4ad0d5084"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("reviewchat", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_reviewchat_pr_url"))
        batch_op.drop_index(batch_op.f("ix_reviewchat_created_at"))
    op.drop_table("reviewchat")


def downgrade() -> None:
    op.create_table(
        "reviewchat",
        sa.Column("id", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("pr_url", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("title", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("created_at", sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column("session_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("busy", sa.Boolean(), nullable=False),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("rereview_hours", sa.Integer(), nullable=True),
        sa.Column("next_rereview_at", sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.Column("reviewed_sha", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("schedule_note", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("reviewchat", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_reviewchat_created_at"), ["created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_reviewchat_pr_url"), ["pr_url"], unique=False)
