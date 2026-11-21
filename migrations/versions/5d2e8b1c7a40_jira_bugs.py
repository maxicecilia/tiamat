"""jira bugs: team jira projects and synced issues

Revision ID: 5d2e8b1c7a40
Revises: fa6529d9a11a
Create Date: 2026-11-20 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "5d2e8b1c7a40"
down_revision: str | None = "fa6529d9a11a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("team", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("jira_projects", sa.JSON(), nullable=False, server_default="[]")
        )
    op.create_table(
        "jira_issue",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("project_key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("issue_type", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("summary", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("status_category", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("resolution", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("priority", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("labels", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("synced_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("jira_issue", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_jira_issue_key"), ["key"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_jira_issue_project_key"), ["project_key"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_jira_issue_created_at"), ["created_at"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_jira_issue_resolved_at"), ["resolved_at"], unique=False
        )
    # The initial team -> Jira project mapping is seeded by api/seed.py.


def downgrade() -> None:
    op.drop_table("jira_issue")
    with op.batch_alter_table("team", schema=None) as batch_op:
        batch_op.drop_column("jira_projects")
