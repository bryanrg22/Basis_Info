"""``property_pins.placement_check``: which building the typed address names near the point
the capture's search placed (docs/api/PROPERTY_CAPTURE.md "The placement check",
EVAL_REPORT 140; ``CAPTURE_PIN_CHECK``).

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-15

Hand-written to match ``basis.db.models`` (``alembic check`` proves it).

NULL is a pin the check never looked at: every pin before this migration, a pin placed or moved
by the engineer, and every pin while ``CAPTURE_PIN_CHECK`` is ``off``. Nothing is backfilled.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0043"
down_revision: str | Sequence[str] | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "property_pins",
        sa.Column("placement_check", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("property_pins", "placement_check")
