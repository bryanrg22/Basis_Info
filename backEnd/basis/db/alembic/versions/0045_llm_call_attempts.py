"""One ledger row for every attempt of a model call (EVAL_REPORT 168, basis.llm.attempts).

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-16

Hand-written to match ``basis.db.models`` (``alembic check`` proves it).

* ``llm_calls.logical_call_id`` (the logical call the attempt belongs to; every attempt of
  one call shares it), ``call_attempt`` (the attempt's number from 1), ``followed_by``
  (``retry`` on the same host or ``fallback`` to the other host; NULL on the attempt whose
  outcome the caller got), ``error_kind`` (how a failed attempt failed), ``http_status``:
  all NULL, nothing to backfill them from. A row written before this migration does not say
  which of its call's attempts it was or whether others failed; the study trace reports that
  as a gap (``call_attempts_not_recorded``), not as a complete call.
* ``developer_only`` (NOT NULL, false): a failed attempt the provider reported no usage for,
  which the ledger did not record before. Every row before is false, which is what they are
  (each was an answer or a failure that reported usage). The database holds what a firm-facing
  total depends on: such a row costs 0 (``developer_only_costs_nothing``) and is never ``ok``.
* ``status`` admits ``cancelled`` (an attempt the caller cancelled, not an error).

The downgrade drops the columns and the constraints; a ``cancelled`` row becomes ``error``
(the status the old constraint admits for a call that did not answer), so the old check can
be put back. No row is deleted: the developer-only rows cost 0, so every sum is unchanged.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0045"
down_revision: str | Sequence[str] | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "llm_calls"
CHECKS = (
    ("attempt_names_its_call", "(logical_call_id IS NULL) = (call_attempt IS NULL)"),
    ("call_attempt_positive", "call_attempt >= 1"),
    ("followed_by_valid", "followed_by IN ('retry', 'fallback')"),
    ("developer_only_costs_nothing", "NOT developer_only OR cost_usd = 0"),
    ("developer_only_failed", "NOT developer_only OR status <> 'ok'"),
)


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("logical_call_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column(TABLE, sa.Column("call_attempt", sa.Integer(), nullable=True))
    op.add_column(TABLE, sa.Column("followed_by", sa.Text(), nullable=True))
    op.add_column(TABLE, sa.Column("error_kind", sa.Text(), nullable=True))
    op.add_column(TABLE, sa.Column("http_status", sa.Integer(), nullable=True))
    op.add_column(
        TABLE,
        sa.Column("developer_only", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.drop_constraint(op.f("ck_llm_calls_status_valid"), TABLE, type_="check")
    op.create_check_constraint(
        op.f("ck_llm_calls_status_valid"), TABLE, "status IN ('ok', 'error', 'cancelled')"
    )
    for name, rule in CHECKS:
        op.create_check_constraint(op.f(f"ck_llm_calls_{name}"), TABLE, rule)


def downgrade() -> None:
    for name, _rule in reversed(CHECKS):
        op.drop_constraint(op.f(f"ck_llm_calls_{name}"), TABLE, type_="check")
    op.drop_constraint(op.f("ck_llm_calls_status_valid"), TABLE, type_="check")
    op.execute("UPDATE llm_calls SET status = 'error' WHERE status = 'cancelled'")
    op.create_check_constraint(
        op.f("ck_llm_calls_status_valid"), TABLE, "status IN ('ok', 'error')"
    )
    for name in (
        "developer_only",
        "http_status",
        "error_kind",
        "followed_by",
        "call_attempt",
        "logical_call_id",
    ):
        op.drop_column(TABLE, name)
