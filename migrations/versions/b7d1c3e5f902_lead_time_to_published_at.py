"""lead time to published_at: releases are now timed by when they were published

Stored lead times ran from the oldest commit to GitHub's `created_at` (the tagged
commit's date); move them to `published_at` without refetching anything.

Revision ID: b7d1c3e5f902
Revises: 30ac18eab4b3
Create Date: 2026-12-22 00:10:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "b7d1c3e5f902"
down_revision: str | None = "30ac18eab4b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SHIFT = "(julianday(published_at) - julianday(created_at)) * 24"


def upgrade() -> None:
    op.execute(
        f"UPDATE release SET lead_time_hours = round(lead_time_hours + {_SHIFT}, 2) "
        "WHERE lead_time_hours IS NOT NULL AND created_at IS NOT NULL"
    )


def downgrade() -> None:
    op.execute(
        f"UPDATE release SET lead_time_hours = round(lead_time_hours - {_SHIFT}, 2) "
        "WHERE lead_time_hours IS NOT NULL AND created_at IS NOT NULL"
    )
