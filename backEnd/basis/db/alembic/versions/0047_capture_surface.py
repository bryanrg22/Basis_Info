"""``property_captures.surface``: the aerial 3D surface's heights a capture read round the pin
(EVAL_REPORT 176, ``CAPTURE_EARTH_SURFACE``; :mod:`basis.capture.surface`).

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-16

Hand-written to match ``basis.db.models`` (``alembic check`` proves it).

A JSON object or null: null for every capture made before this migration and for every capture
made with the setting off, so nothing is backfilled. The record is written once, by the capture
that read it, and drafts read it (``MEASURE_DRAFTS_EARTH``).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0047"
down_revision: str | Sequence[str] | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "property_captures",
        sa.Column("surface", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_property_captures_surface_is_object"),
        "property_captures",
        "surface IS NULL OR jsonb_typeof(surface) = 'object'",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_property_captures_surface_is_object"), "property_captures", type_="check"
    )
    op.drop_column("property_captures", "surface")
