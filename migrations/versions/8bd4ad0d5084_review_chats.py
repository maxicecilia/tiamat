"""review chats: /pr-review sessions from the Reviews page, kept across restarts

Revision ID: 8bd4ad0d5084
Revises: 6e3f9a2b1c55
Create Date: 2026-11-28 00:04:18

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "8bd4ad0d5084"
down_revision: str | None = "6e3f9a2b1c55"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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


def downgrade() -> None:
    with op.batch_alter_table("reviewchat", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_reviewchat_pr_url"))
        batch_op.drop_index(batch_op.f("ix_reviewchat_created_at"))
    op.drop_table("reviewchat")
