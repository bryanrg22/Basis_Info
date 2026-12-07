"""``saved_street_views.label``: the component label a street-level view was saved for at the
assets review (docs/api/PROPERTY_CAPTURE.md "Looking around", EVAL_REPORT 127).

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-06

Hand-written to match ``basis.db.models`` (``alembic check`` proves it).

``label`` is 1 to 200 characters or NULL. NULL is a view saved from the Property page, which
is every row saved before this migration, so nothing is backfilled. The table's no-update
trigger is untouched: a view's label is set when it is saved and never changed.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | Sequence[str] | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "saved_street_views"
CHECK = "ck_saved_street_views_label_length"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("label", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f(CHECK), TABLE, "label IS NULL OR char_length(label) BETWEEN 1 AND 200"
    )


def downgrade() -> None:
    op.drop_constraint(op.f(CHECK), TABLE, type_="check")
    op.drop_column(TABLE, "label")
