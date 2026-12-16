"""The firm on every timeline and ledger row, and what caused each paid call (EVAL_REPORT 166,
docs/api/STUDY_TRACE.md).

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-15

Hand-written to match ``basis.db.models`` (``alembic check`` proves it).

* ``study_events.org_id`` and ``llm_calls.org_id``: the study's firm, NOT NULL. A writer need
  not name it: ``org_id_from_study()``, a ``BEFORE INSERT`` row trigger on both tables, fills
  it from ``studies`` when the insert leaves it NULL (136 places record a study event and the
  evaluation ledger writes the same columns as the table, so one rule in the database rather
  than one per writer). A row that names a firm must name its study's: the composite foreign
  key ``(study_id, org_id) -> studies (id, org_id)`` (backed by a new
  ``UNIQUE (id, org_id)`` on ``studies``, the repository's tenancy pattern) refuses any
  other, and refuses moving a study to another firm while it has history.
* The backfill is plain SQL (the chain renders offline): every row whose ``org_id`` is NULL,
  which before this migration is every row, gets its study's firm, and no row that has one is
  touched. ``study_events`` is append-only (``forbid_mutation()``, migration ``0013``): its
  trigger is disabled for this one statement, inside this migration's transaction, and enabled
  again before the column becomes NOT NULL, so no other writer ever sees it off.
* ``llm_calls.api_request_id`` (the API request, its ``X-Request-Id``; ``request_id`` is the
  provider's) and ``llm_calls.user_id`` (the signed-in user whose request caused the call):
  NULL for every row before, which the study trace reports as missing, not backfilled; there
  is nothing to backfill them from.

The downgrade drops all of it and leaves the rows as they were.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0044"
down_revision: str | Sequence[str] | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("study_events", "llm_calls")

FILL_FUNCTION = """
CREATE FUNCTION org_id_from_study() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.org_id IS NULL THEN
        SELECT org_id INTO NEW.org_id FROM studies WHERE id = NEW.study_id;
    END IF;
    RETURN NEW;
END
$$
"""


def upgrade() -> None:
    op.create_unique_constraint("uq_studies_id_org_id", "studies", ["id", "org_id"])
    for table in TABLES:
        op.add_column(table, sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("llm_calls", sa.Column("api_request_id", sa.Text(), nullable=True))
    op.add_column("llm_calls", sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_llm_calls_user_id_users", "llm_calls", "users", ["user_id"], ["id"])

    # The backfill: the rows without a firm, and only those.
    op.execute("ALTER TABLE study_events DISABLE TRIGGER study_events_append_only")
    op.execute(
        "UPDATE study_events AS e SET org_id = s.org_id FROM studies AS s "
        "WHERE s.id = e.study_id AND e.org_id IS NULL"
    )
    op.execute("ALTER TABLE study_events ENABLE TRIGGER study_events_append_only")
    op.execute(
        "UPDATE llm_calls AS c SET org_id = s.org_id FROM studies AS s "
        "WHERE s.id = c.study_id AND c.org_id IS NULL"
    )

    op.execute(FILL_FUNCTION)
    for table in TABLES:
        op.alter_column(table, "org_id", nullable=False)
        op.create_foreign_key(
            f"fk_{table}_study_id_org_id_studies",
            table,
            "studies",
            ["study_id", "org_id"],
            ["id", "org_id"],
        )
        op.execute(
            f"CREATE TRIGGER {table}_org_id_from_study BEFORE INSERT ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION org_id_from_study()"
        )


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TRIGGER {table}_org_id_from_study ON {table}")
        op.drop_constraint(f"fk_{table}_study_id_org_id_studies", table, type_="foreignkey")
    op.execute("DROP FUNCTION org_id_from_study()")
    op.drop_constraint("fk_llm_calls_user_id_users", "llm_calls", type_="foreignkey")
    op.drop_column("llm_calls", "user_id")
    op.drop_column("llm_calls", "api_request_id")
    for table in TABLES:
        op.drop_column(table, "org_id")
    op.drop_constraint("uq_studies_id_org_id", "studies", type_="unique")
