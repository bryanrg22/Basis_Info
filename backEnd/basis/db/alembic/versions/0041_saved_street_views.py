"""``saved_street_views``: the street-level views an engineer saved from the viewer on the
Property page (docs/api/PROPERTY_CAPTURE.md "Looking around", EVAL_REPORT 126).

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-06

Hand-written to match ``basis.db.models`` (``alembic check`` proves it).

* ``pano_id``: the panorama's id, 1 to 200 characters (the provider's terms allow caching it);
* ``heading_deg`` in [0, 360), ``pitch_deg`` in [-90, 90], ``zoom`` in [0, 5]: the engineer's
  camera direction;
* ``note``: 1 to 300 characters or NULL;
* ``saved_by``: the engineer; ``created_at``: when.

Rows are never updated (``forbid_mutation()`` on UPDATE); removing a view deletes its row.
Nothing is backfilled: nothing was saved before.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0041"
down_revision: str | Sequence[str] | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "saved_street_views"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("study_id", sa.UUID(), nullable=False),
        sa.Column("pano_id", sa.Text(), nullable=False),
        sa.Column("heading_deg", sa.Double(), nullable=False),
        sa.Column("pitch_deg", sa.Double(), nullable=False),
        sa.Column("zoom", sa.Double(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("saved_by", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(pano_id) BETWEEN 1 AND 200",
            name=op.f("ck_saved_street_views_pano_id_length"),
        ),
        sa.CheckConstraint(
            "heading_deg >= 0 AND heading_deg < 360",
            name=op.f("ck_saved_street_views_heading_range"),
        ),
        sa.CheckConstraint(
            "pitch_deg >= -90 AND pitch_deg <= 90",
            name=op.f("ck_saved_street_views_pitch_range"),
        ),
        sa.CheckConstraint(
            "zoom >= 0 AND zoom <= 5", name=op.f("ck_saved_street_views_zoom_range")
        ),
        sa.CheckConstraint(
            "note IS NULL OR char_length(note) BETWEEN 1 AND 300",
            name=op.f("ck_saved_street_views_note_length"),
        ),
        sa.ForeignKeyConstraint(
            ["saved_by"], ["users.id"], name=op.f("fk_saved_street_views_saved_by_users")
        ),
        sa.ForeignKeyConstraint(
            ["study_id"], ["studies.id"], name=op.f("fk_saved_street_views_study_id_studies")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_saved_street_views")),
    )
    op.create_index(
        op.f("ix_saved_street_views_study_id_created_at"), TABLE, ["study_id", "created_at"]
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION forbid_mutation()"
    )


def downgrade() -> None:
    op.drop_table(TABLE)
