"""``step_pictures``: a picture of every measuring step, kept with the study (EVAL_REPORT 170,
``basis.pictures``, docs/api/STUDY_TRACE.md "Pictures").

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-16

Hand-written to match ``basis.db.models`` (``alembic check`` proves it).

* ``source``: ``capture``, ``lidar`` or ``photo``; ``step`` 1 to 100 characters, ``label`` 1 to
  200;
* ``status`` ``saved`` holds exactly when ``uri``, ``sha256`` and ``bytes`` are all set;
  ``missing`` always carries a ``code``;
* ``bytes`` never negative.

Rows are never updated (``forbid_mutation()`` on UPDATE). Nothing is backfilled: no picture was
indexed before this migration (the files a capture or a gather stored before it stay where they
were, listed by their own tables).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0045"
down_revision: str | Sequence[str] | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "step_pictures"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("study_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("work_id", sa.UUID(), nullable=True),
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("uri", sa.Text(), nullable=True),
        sa.Column("sha256", sa.Text(), nullable=True),
        sa.Column("bytes", sa.BigInteger(), nullable=True),
        sa.Column("content_type", sa.Text(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("code", sa.Text(), nullable=True),
        sa.Column("detail", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source IN ('capture', 'lidar', 'photo')", name=op.f("ck_step_pictures_source_valid")
        ),
        sa.CheckConstraint(
            "status IN ('saved', 'missing')", name=op.f("ck_step_pictures_status_valid")
        ),
        sa.CheckConstraint(
            "char_length(step) BETWEEN 1 AND 100", name=op.f("ck_step_pictures_step_length")
        ),
        sa.CheckConstraint(
            "char_length(label) BETWEEN 1 AND 200", name=op.f("ck_step_pictures_label_length")
        ),
        sa.CheckConstraint(
            "(status = 'saved') = (uri IS NOT NULL AND sha256 IS NOT NULL AND bytes IS NOT NULL)",
            name=op.f("ck_step_pictures_saved_has_file"),
        ),
        sa.CheckConstraint(
            "status = 'saved' OR code IS NOT NULL",
            name=op.f("ck_step_pictures_missing_has_code"),
        ),
        sa.CheckConstraint(
            "bytes IS NULL OR bytes >= 0", name=op.f("ck_step_pictures_bytes_not_negative")
        ),
        sa.ForeignKeyConstraint(
            ["study_id"], ["studies.id"], name=op.f("fk_step_pictures_study_id_studies")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_step_pictures")),
    )
    op.create_index(op.f("ix_step_pictures_study_id_created_at"), TABLE, ["study_id", "created_at"])
    op.execute(
        f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION forbid_mutation()"
    )


def downgrade() -> None:
    op.drop_table(TABLE)
