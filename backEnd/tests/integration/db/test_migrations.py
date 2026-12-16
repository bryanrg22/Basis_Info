"""Alembic migrations (S1_SPEC §7, BUILD_PLAN §6.5).

* upgrade from an empty database (no ``vector`` extension yet) creates every table,
  enum, trigger function and trigger;
* ``alembic check`` reports no drift between the models and the migrations, and does
  report drift when the models change (so the check is not vacuous);
* downgrade to base removes everything and upgrading again restores it;
* ``0002_outbox_status`` backfills ``status`` from ``delivered_at``, enforces that the
  two agree, and downgrades back to the ``0001`` outbox;
* ``0003_chunks_hnsw`` adds the HNSW cosine index on ``chunks.embedding`` and makes
  published corpus versions immutable, and downgrades back to ``0002``;
* ``0004_photo_objects`` adds ``photo_localizations`` and ``photo_objects`` with their
  checks (normalized ordered box, known source and status, no author on model rows,
  deletion recorded with who) and tenancy key, and downgrades back to ``0003``;
* ``0005_room_grouping`` adds ``rooms.group_key`` (NULL for existing rooms) and
  ``studies.room_aliases`` (``{}`` for existing studies), and downgrades back to ``0004``;
* ``0006_study_failed`` adds ``failed`` to ``study_status`` and ``studies.failure_reason``;
  its downgrade turns failed studies back into ``processing`` and recreates the enum;
* ``0007_invitations`` adds ``invitations`` (normalized email, known role, one outcome
  recorded with who, one open invitation per firm and email) and changes no existing row;
  it downgrades back to ``0006``;
* ``0008_object_prompts`` adds ``object_prompts`` (known status, returned >= 0, tenancy key)
  and ``photo_objects.mask_source``/``mask_reason``/``prompt_id``, backfilling existing
  manual rows (``candidate`` when derived from one, else ``none``) and requiring a mask
  source on manual rows only; it downgrades back to ``0007``;
* ``0009_components_gate`` adds ``components_processing`` and ``components_review`` to
  ``stage`` before ``assets_processing`` and ``studies.components_gate`` (``false`` for
  existing studies, null for new ones); its downgrade refuses while a study or a review is
  at a components stage, else restores ``0008`` exactly;
* ``0011_study_intake`` adds ``studies.intake`` (NULL for existing studies; a non-null value
  must be a JSON object) and downgrades back to ``0010``;
* ``0012_call_ledger`` widens ``llm_calls`` into the ledger of every paid call (every new
  column nullable or defaulted, so rows written before it stay valid; EVAL_REPORT section 40);
* ``0013_study_events`` adds the append-only ``study_events`` (the per-study timeline, with
  the ``forbid_mutation()`` trigger), ``rooms.carried_from`` and ``studies.failure_code``,
  and downgrades back to ``0012``;
* ``0014_firm_conventions`` recreates ``classification_cache`` scoped by firm (primary key
  ``(org_id, key)``, the seeding approval, the rules-table agreement, ``approvals >= 1``,
  its ``updated_at`` trigger) and adds ``assets.convention`` (only on ``cache`` assets);
  rows of the old table are dropped, and it downgrades back to ``0013`` exactly;
* ``0015_eval_run_manifest`` adds the run-record columns of ``eval_runs`` (``git_dirty``,
  ``release``, ``run_dir``, ``label_sha256``, ``label_version``, ``component``,
  ``component_version``, ``manifest``; NULL for rows written before, nothing backfilled) and
  downgrades back to ``0014``;
* ``0016_cost_indices`` creates the cost index store (``cost_indices``: one row per obtained
  value, keyed by source, series, year and region, versioned, append-only) and its ledger
  (``cost_index_runs``, append-only), both under ``forbid_mutation()``; nothing is seeded;
  it downgrades back to ``0015`` exactly;
* ``0017_photo_room_answers`` creates the per-photo room answers (one row per document and
  revision analyzed, confidence in range, tenancy through the document), nothing backfilled;
  it downgrades back to ``0016`` exactly;
* ``0019_convention_rule_fingerprints`` re-keys ``classification_cache`` from the rules version
  to the fingerprint of the rule each row was made under (CLASSIFICATION_CONVENTIONS.md 10.4):
  one context across releases merges when the answer agrees, the latest approval keeps the
  key when it does not, unknown versions and malformed keys are left alone; it downgrades
  back to the version keys;
* ``0030_operator_document_access`` lets ``study_events.actor_type`` be ``operator`` (Basis
  support opened a firm's file) and downgrades back to ``0029`` only while no such row exists
  (access records are append-only and never deleted);
* ``0031_user_linked_accounts`` adds the table of extra sign-in accounts per user, with a
  check on who linked it, and downgrades back to ``0030`` exactly;
* ``0029_study_input_records`` lets ``client_errors.kind`` be ``study_input`` (a study held by a
  missing input, written by the server) and downgrades back to ``0028`` (those rows deleted);
* ``0028_client_errors`` creates ``client_errors`` (the browser error records: the client's
  unique ``event_id``, the filter columns, the event as JSONB, never updated), nothing
  backfilled; it downgrades back to ``0027`` exactly;
* ``0025_invitation_email`` adds ``invitations.email_queued_at``, ``emailed_at`` and
  ``email_error`` (NULL for existing rows: ``delivery: not_sent``) and downgrades back;
* ``0020_report_signing`` creates ``firm_profiles`` (one per firm, a JSON object, version
  >= 1, its ``updated_at`` trigger), ``studies.report_answers``/``report_answers_version``
  (NULL and 0 for existing studies) and ``report_signatures`` (one per revision, sha256 hex,
  never updated, deletable); it downgrades back to ``0019`` exactly;
* ``0021_service_heartbeats`` adds the ops health heartbeats (one row per worker or relay
  process), checked by ``alembic check`` and the downgrade to base;
* ``0022_user_activity_org_events`` adds the ``(actor_id, seq DESC)`` index on
  ``study_events`` and the append-only ``org_events`` (the firm's own history, under the
  ``forbid_mutation()`` trigger), nothing backfilled; it downgrades back to ``0021`` exactly;
* ``0023_rate_limit_hits`` adds the Postgres-backed rate limiter's sliding-window log (an
  ``UNLOGGED`` table, one row per accepted request), checked the same way;
* ``0024_review_drafts`` creates an engineer's pending corrections at a review gate (one row
  per study, stage and user; a review stage only; a JSON object; revision and version from 1;
  its ``updated_at`` trigger), nothing backfilled; it downgrades back to ``0023`` exactly;
* ``0032_signer_details`` creates ``signer_details`` (one row per user, a license number only
  with its state, a two-letter state, version >= 1, its ``updated_at`` trigger) and adds
  ``report_signatures.signer_details_version`` and ``letterhead`` (NULL on existing
  signatures, which keep every value), nothing backfilled; it downgrades back to ``0031``
  exactly;
* ``0033_object_exclusion`` adds ``photo_objects.excluded_at``, ``excluded_by`` and
  ``exclusion_reason`` (an engineer's Not counted, EVAL_REPORT 90): the three go together and
  an excluded row is never counted; it downgrades back to ``0032`` exactly, and refuses while
  any row is excluded (who and why would be lost);
* ``0034_study_search`` (on 0030 until 0031 and 0032 land) creates ``study_search``, the
  library's folded search document, backfills every study, keeps it by triggers on
  ``studies``, ``extraction_fields``, ``report_signatures`` and ``users``, and downgrades
  back to ``0033``
  exactly (``pg_trgm`` and ``unaccent`` dropped with it);
* ``0035_demo_requests`` creates ``demo_requests`` (the public site's demo form: a role in
  the four the form offers, ``seq`` unique and generated), nothing backfilled; it downgrades
  back to ``0034`` exactly;
* ``0038_public_geo`` creates the public geographic sources' tables (gathers with one active per
  study, views and parcels never updated, incidents by code and source) and drops them exactly;
* ``0036_property_capture`` creates the property pictures' tables (the pin, the captures with
  one active per study, the never-updated views, the one-row capture state seeded with
  ``id = 1``, the navigation log, the incidents) and lets ``alerts.kind`` be
  ``capture_blocked``; it downgrades back to ``0035`` exactly;
* ``0037_capture_history`` adds the capture's ``notes`` (default ``[]``) and the views'
  imagery date, its note, the leaf label (three values), the green share (0 to 1) and the
  street-level camera point (both or neither) and panorama id, nothing backfilled; it
  downgrades back to ``0036`` exactly;
* ``0039_study_renovations`` adds ``studies.renovations`` (an object or NULL) and
  ``studies.renovations_version`` (0, never negative), nothing backfilled; it downgrades back
  to ``0038`` exactly;
* ``0040_document_camera`` adds a photo's camera fields (``focal_length_mm`` in (0, 2000],
  ``focal_length_35mm`` in (0, 5000], ``camera_model`` 1 to 100 characters, each NULL by
  default and nothing backfilled); it downgrades back to ``0039`` exactly;
* ``0041_saved_street_views`` creates the saved street-level views (panorama id 1 to 200
  characters, heading in [0, 360), pitch in [-90, 90], zoom in [0, 5], a note of 1 to 300
  characters or NULL), never updated, deleted to remove; it downgrades back to ``0040``
  exactly;
* ``0042_street_view_label`` adds ``saved_street_views.label`` (1 to 200 characters or NULL,
  NULL for every view saved before it), with the no-update trigger still in force; it
  downgrades back to ``0041`` exactly;
* ``0043_pin_placement_check`` adds ``property_pins.placement_check`` (a JSON object or NULL,
  NULL for every pin before it); it downgrades back to ``0042`` exactly;
* ``0044_trace_ids`` (EVAL_REPORT 166) gives ``study_events`` and ``llm_calls`` their study's
  ``org_id``: every row before it is backfilled with its own study's firm (two firms, so one
  firm for every row is caught), a row written after it gets its firm from the database, a
  row naming another firm is refused, the timeline stays append-only; ``llm_calls`` gains
  ``api_request_id`` and ``user_id``, NULL before it; it downgrades back to ``0043`` exactly;
* ``0045_llm_call_attempts`` (EVAL_REPORT 168) gives ``llm_calls`` one row an attempt: the
  attempt columns are NULL and ``developer_only`` false on every row before it (nothing else
  changes); a developer-only row that costs anything or reads ``ok``, an attempt numbered 0,
  an attempt with no call, an unknown ``followed_by`` are refused; ``cancelled`` is a status;
  it downgrades back to ``0044`` exactly, a cancelled row reading ``error``;
* ``0046_step_pictures`` (EVAL_REPORT 170, numbered after 0045 llm call attempts) adds
  ``step_pictures``: a saved row names its file with its sha256 and size and a missing row has a
  code and no file (either half alone is refused), the source and status are from their lists,
  a row is never updated, and it downgrades back to ``0045`` exactly;
* ``0047_capture_surface`` (EVAL_REPORT 176) adds ``property_captures.surface``: null on every
  capture before it, a JSON object or null after (an array or a scalar is refused), and it
  downgrades back to ``0046`` exactly;
* upgrading at head is a no-op; offline (``--sql``) rendering works.

Each test that changes the schema gets its own throwaway database in the shared
container, so the session-wide test database is never disturbed.
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from alembic import command
from alembic.script import ScriptDirectory
from alembic.util.exc import AutogenerateDiffsDetected
from dbtest_support import alembic_config, execute_admin, plain_dsn
from sqlalchemy import Column, MetaData, Text
from sqlalchemy.engine import make_url

from basis.classify.cache import answer_of
from basis.db.models import (
    APPEND_ONLY_TABLES,
    NO_UPDATE_TABLES,
    ORG_FROM_STUDY_TABLES,
    PG_ENUMS,
    PUBLISHED_IMMUTABLE_TABLES,
    UPDATED_AT_TABLES,
    Base,
)
from basis.domain.rules import resolve_fingerprint

pytestmark = pytest.mark.integration

# 0025_invitation_email lands after 0022 (user activity), 0023 (rate-limit hits) and 0024
# (review drafts); 0026 (retention and alerts) revises 0025, and 0027_signature_input_versions
# revises 0026 (it was 0024, then 0026, until the branches before it landed).
HEAD = "0047"
HISTORY = [f"{n:04d}" for n in range(47, 0, -1)]  # "0047" .. "0001"
EXPECTED_TRIGGERS = (
    {(f"{table}_set_updated_at", table) for table in UPDATED_AT_TABLES}
    | {(f"{table}_append_only", table) for table in APPEND_ONLY_TABLES}
    | {(f"{table}_no_update", table) for table in NO_UPDATE_TABLES}
    | {("users_firebase_uid_immutable", "users")}
    | {(f"{table}_published_immutable", table) for table in PUBLISHED_IMMUTABLE_TABLES}
    | {("corpus_versions_published_immutable", "corpus_versions")}
    # 0044: a timeline or ledger row's firm is its study's.
    | {(f"{table}_org_id_from_study", table) for table in ORG_FROM_STUDY_TABLES}
    # 0034: the library's search document.
    | {
        ("study_search_study", "studies"),
        ("study_search_field_insert", "extraction_fields"),
        ("study_search_field_update", "extraction_fields"),
        ("study_search_field_delete", "extraction_fields"),
        ("study_search_signature", "report_signatures"),
        ("study_search_user", "users"),
    }
)
EXPECTED_FUNCTIONS = {
    "set_updated_at",
    "forbid_mutation",
    "forbid_firebase_uid_change",
    "forbid_published_corpus_write",
    "forbid_published_version_update",
    # 0034 (the SQL-language study_search_document and study_search_fold are not listed:
    # snapshot() reads plpgsql functions only).
    "study_search_refresh",
    "study_search_from_study",
    "study_search_from_child",
    "study_search_from_user",
    # 0044
    "org_id_from_study",
}


@pytest.fixture
async def empty_database_url(database_url: str) -> AsyncIterator[str]:
    name = f"migrations_{uuid.uuid4().hex[:12]}"
    await execute_admin(database_url, f'CREATE DATABASE "{name}"')
    try:
        yield make_url(database_url).set(database=name).render_as_string(hide_password=False)
    finally:
        await execute_admin(database_url, f'DROP DATABASE "{name}" WITH (FORCE)')


async def upgrade(url: str, target: str = "head") -> None:
    # env.py calls asyncio.run(); run it in a worker thread so it gets its own loop.
    await asyncio.to_thread(command.upgrade, alembic_config(url), target)


async def downgrade(url: str, target: str) -> None:
    await asyncio.to_thread(command.downgrade, alembic_config(url), target)


async def snapshot(url: str) -> dict[str, object]:
    """Tables, enum labels, triggers, functions, extensions and version of a database."""
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        tables = {
            r["tablename"]
            for r in await connection.fetch(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            )
        }
        enums: dict[str, list[str]] = {}
        for r in await connection.fetch(
            "SELECT t.typname, e.enumlabel FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid "
            "ORDER BY t.typname, e.enumsortorder"
        ):
            enums.setdefault(r["typname"], []).append(r["enumlabel"])
        triggers = {
            (r["tgname"], r["relname"])
            for r in await connection.fetch(
                "SELECT tg.tgname, c.relname FROM pg_trigger tg "
                "JOIN pg_class c ON c.oid = tg.tgrelid WHERE NOT tg.tgisinternal"
            )
        }
        functions = {
            r["proname"]
            for r in await connection.fetch(
                "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.prolang = "
                "(SELECT oid FROM pg_language WHERE lanname = 'plpgsql')"
            )
        }
        extensions = {
            r["extname"] for r in await connection.fetch("SELECT extname FROM pg_extension")
        }
        version = None
        if "alembic_version" in tables:
            version = await connection.fetchval("SELECT version_num FROM alembic_version")
        return {
            "tables": tables,
            "enums": enums,
            "triggers": triggers,
            "functions": functions,
            "extensions": extensions,
            "version": version,
        }
    finally:
        await connection.close()


def model_tables() -> set[str]:
    return set(Base.metadata.tables)


def model_enums() -> dict[str, list[str]]:
    return {enum.name: list(enum.enums) for enum in PG_ENUMS if enum.name}


def test_migration_history_is_linear_with_expected_head() -> None:
    script = ScriptDirectory.from_config(alembic_config("postgresql+asyncpg://unused/unused"))
    assert script.get_heads() == [HEAD]
    assert [rev.revision for rev in script.walk_revisions()] == HISTORY


async def test_upgrade_from_empty_creates_everything(empty_database_url: str) -> None:
    before = await snapshot(empty_database_url)
    assert before["tables"] == set()
    assert "vector" not in before["extensions"]  # the migration must install it itself

    await upgrade(empty_database_url)

    after = await snapshot(empty_database_url)
    assert after["tables"] == model_tables() | {"alembic_version"}
    assert after["enums"] == model_enums()
    assert after["triggers"] == EXPECTED_TRIGGERS
    assert after["functions"] == EXPECTED_FUNCTIONS
    assert "vector" in after["extensions"]
    assert after["version"] == HEAD


async def test_alembic_check_reports_no_drift(database_url: str) -> None:
    await asyncio.to_thread(command.check, alembic_config(database_url))


async def test_alembic_check_detects_drift(database_url: str) -> None:
    drifted = MetaData(naming_convention=Base.metadata.naming_convention)
    for table in Base.metadata.sorted_tables:
        table.to_metadata(drifted)
    drifted.tables["orgs"].append_column(Column("not_migrated", Text))
    config = alembic_config(database_url, target_metadata=drifted)
    with pytest.raises(AutogenerateDiffsDetected, match="not_migrated"):
        await asyncio.to_thread(command.check, config)


async def test_downgrade_to_base_then_upgrade_again(empty_database_url: str) -> None:
    # S2: was "downgrade -1"; with 0002 on top of 0001, base is what removes everything.
    await upgrade(empty_database_url)
    upgraded = await snapshot(empty_database_url)

    await downgrade(empty_database_url, "base")
    down = await snapshot(empty_database_url)
    assert down["tables"] == {"alembic_version"}
    assert down["version"] is None
    assert down["enums"] == {}
    assert down["triggers"] == set()
    assert down["functions"] == set()
    # The extension is deliberately left installed (see the migration docstring).
    assert "vector" in down["extensions"]

    await upgrade(empty_database_url)
    assert await snapshot(empty_database_url) == upgraded
    await asyncio.to_thread(command.check, alembic_config(empty_database_url))


async def test_upgrade_at_head_is_a_noop(empty_database_url: str) -> None:
    await upgrade(empty_database_url)
    first = await snapshot(empty_database_url)
    await upgrade(empty_database_url)
    assert await snapshot(empty_database_url) == first


async def test_upgrade_with_extension_already_installed(empty_database_url: str) -> None:
    await execute_admin(empty_database_url, "CREATE EXTENSION vector")
    await upgrade(empty_database_url)
    assert (await snapshot(empty_database_url))["version"] == HEAD


def test_offline_sql_rendering() -> None:
    buffer = io.StringIO()
    config = alembic_config("postgresql+asyncpg://user@localhost/offline")
    config.output_buffer = buffer
    command.upgrade(config, "head", sql=True)
    sql = buffer.getvalue()
    assert "CREATE EXTENSION IF NOT EXISTS vector" in sql
    assert "CREATE TYPE stage AS ENUM" in sql
    for table in model_tables():
        assert f"CREATE TABLE {table} " in sql or f"CREATE UNLOGGED TABLE {table} " in sql, table
    assert "CREATE UNLOGGED TABLE rate_limit_hits " in sql  # 0022: ephemeral, no WAL
    assert "CREATE TRIGGER reviews_append_only" in sql
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm" in sql  # 0034
    assert "USING gin (document gin_trgm_ops)" in sql
    assert "CREATE TYPE outbox_status AS ENUM ('pending', 'delivered', 'dead')" in sql
    assert "UPDATE outbox SET status = 'delivered' WHERE delivered_at IS NOT NULL" in sql
    assert (
        "CREATE INDEX ix_chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)"
        in sql
    )
    assert "CREATE TRIGGER chunks_published_immutable" in sql
    assert "CREATE TEMPORARY TABLE _fp_rekey AS" in sql  # 0019 is plain SQL
    assert "CREATE TRIGGER report_signatures_no_update" in sql


# --------------------------------------------------------------------------- 0002


async def fetch(url: str, query: str) -> list[asyncpg.Record]:
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        return list(await connection.fetch(query))
    finally:
        await connection.close()


async def outbox_columns(url: str) -> dict[str, str]:
    rows = await fetch(
        url,
        "SELECT column_name, udt_name FROM information_schema.columns WHERE table_name = 'outbox'",
    )
    return {r["column_name"]: r["udt_name"] for r in rows}


async def outbox_indexes(url: str) -> set[str]:
    rows = await fetch(url, "SELECT indexname FROM pg_indexes WHERE tablename = 'outbox'")
    return {r["indexname"] for r in rows}


async def test_0002_backfills_status_from_delivered_at(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0001")
    await execute_admin(
        empty_database_url,
        """INSERT INTO outbox (kind, payload) VALUES ('workflow_signal', '{"n": 1}')""",
        """INSERT INTO outbox (kind, payload, attempts, last_error)
           VALUES ('workflow_signal', '{"n": 2}', 3, 'boom')""",
        """INSERT INTO outbox (kind, payload, delivered_at)
           VALUES ('notification', '{"n": 3}', now())""",
    )

    await upgrade(empty_database_url, "0002")

    rows = await fetch(
        empty_database_url,
        "SELECT payload->>'n' AS n, status::text AS status, attempts, last_error "
        "FROM outbox ORDER BY n",
    )
    assert [(r["n"], r["status"], r["attempts"], r["last_error"]) for r in rows] == [
        ("1", "pending", 0, None),
        ("2", "pending", 3, "boom"),  # failed-but-retrying rows stay pending, attempts kept
        ("3", "delivered", 0, None),
    ]
    assert await outbox_indexes(empty_database_url) == {
        "pk_outbox",
        "ix_outbox_status_next_attempt_at",
    }
    for statement in (
        "UPDATE outbox SET status = 'delivered' WHERE delivered_at IS NULL",
        "UPDATE outbox SET status = 'dead' WHERE delivered_at IS NOT NULL",
        "UPDATE outbox SET delivered_at = NULL WHERE status = 'delivered'",
    ):
        with pytest.raises(asyncpg.CheckViolationError, match="delivered_at_matches_status"):
            await execute_admin(empty_database_url, statement)
    with pytest.raises(asyncpg.InvalidTextRepresentationError):
        await execute_admin(empty_database_url, "UPDATE outbox SET status = 'lost'")


async def test_0002_downgrade_restores_the_0001_outbox(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0001")
    at_0001 = await snapshot(empty_database_url)
    columns_0001 = await outbox_columns(empty_database_url)
    indexes_0001 = await outbox_indexes(empty_database_url)
    await upgrade(empty_database_url)
    assert (await outbox_columns(empty_database_url))["status"] == "outbox_status"

    await downgrade(empty_database_url, "0001")

    assert await outbox_columns(empty_database_url) == columns_0001
    assert await outbox_indexes(empty_database_url) == indexes_0001
    assert await snapshot(empty_database_url) == at_0001
    assert at_0001["version"] == "0001"


# --------------------------------------------------------------------------- 0003


async def test_0003_creates_the_hnsw_cosine_index(empty_database_url: str) -> None:
    await upgrade(empty_database_url)
    [row] = await fetch(
        empty_database_url,
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_chunks_embedding_hnsw'",
    )
    assert row["indexdef"].endswith("USING hnsw (embedding vector_cosine_ops)")


async def test_0003_published_corpus_versions_are_immutable(empty_database_url: str) -> None:
    await upgrade(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        version = await connection.fetchval(
            "INSERT INTO corpus_versions (corpus, version, embedding_model) "
            "VALUES ('reference', 1, 'm') RETURNING id"
        )
        insert_chunk = (
            "INSERT INTO chunks (corpus_version_id, doc_id, chunk_key, text) "
            "VALUES ($1, 'd', $2, 't') RETURNING id"
        )
        draft_chunk = await connection.fetchval(insert_chunk, version, "d:1:0")  # unpublished
        await connection.execute(
            "INSERT INTO evidence_tables (corpus_version_id, doc_id) VALUES ($1, 'd')", version
        )
        await connection.execute(
            "UPDATE corpus_versions SET published_at = now() WHERE id = $1", version
        )
        statements = [
            (insert_chunk, (version, "d:1:1")),
            ("UPDATE chunks SET text = 'changed' WHERE id = $1", (draft_chunk,)),
            (
                "INSERT INTO evidence_tables (corpus_version_id, doc_id) VALUES ($1, 'd')",
                (version,),
            ),
            ("UPDATE evidence_tables SET markdown = 'x' WHERE corpus_version_id = $1", (version,)),
            ("UPDATE corpus_versions SET embedding_model = 'other' WHERE id = $1", (version,)),
            ("UPDATE corpus_versions SET published_at = NULL WHERE id = $1", (version,)),
        ]
        for statement, args in statements:
            with pytest.raises(asyncpg.RestrictViolationError):
                await connection.execute(statement, *args)
        # Moving a chunk out of a published version is an update of that version too.
        other = await connection.fetchval(
            "INSERT INTO corpus_versions (corpus, version, embedding_model) "
            "VALUES ('reference', 2, 'm') RETURNING id"
        )
        with pytest.raises(asyncpg.RestrictViolationError):
            await connection.execute(
                "UPDATE chunks SET corpus_version_id = $1 WHERE id = $2", other, draft_chunk
            )
        # Erasure stays possible.
        await connection.execute("DELETE FROM chunks WHERE corpus_version_id = $1", version)
        assert await connection.fetchval("SELECT count(*) FROM chunks") == 0
    finally:
        await connection.close()


async def test_0003_downgrade_restores_0002(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0002")
    at_0002 = await snapshot(empty_database_url)
    await upgrade(empty_database_url)
    await downgrade(empty_database_url, "0002")
    assert await snapshot(empty_database_url) == at_0002
    assert (
        await fetch(
            empty_database_url,
            "SELECT 1 FROM pg_indexes WHERE indexname = 'ix_chunks_embedding_hnsw'",
        )
        == []
    )


# --------------------------------------------------------------------------- 0004


async def _photo(connection: asyncpg.Connection) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """(study id, photo document id, user id) of a minimal study."""
    org = await connection.fetchval("INSERT INTO orgs (name) VALUES ('o') RETURNING id")
    user = await connection.fetchval(
        "INSERT INTO users (firebase_uid) VALUES ('u-0004') RETURNING id"
    )
    study = await connection.fetchval(
        "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'p') RETURNING id",
        org,
        user,
    )
    document = await connection.fetchval(
        "INSERT INTO documents (study_id, kind, filename, content_type, bytes, sha256, gcs_uri) "
        "VALUES ($1, 'photo', 'k.jpg', 'image/jpeg', 1, $2, 'gs://b/k.jpg') RETURNING id",
        study,
        "a" * 64,
    )
    return study, document, user


async def test_0004_photo_objects_constraints(empty_database_url: str) -> None:
    # At 0004 itself: 0008 also requires a mask source on manual rows (its own test).
    await upgrade(empty_database_url, "0004")
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        study, document, user = await _photo(connection)
        insert = (
            "INSERT INTO photo_objects (study_id, document_id, revision, label, score, "
            "x1, y1, x2, y2, area, source, created_by, deleted_at, deleted_by) "
            "VALUES ($1, $2, 1, 'window', $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) "
            "RETURNING id, counted"
        )
        ok = (study, document, 0.9, 0.1, 0.1, 0.5, 0.5, 0.16, "model", None, None, None)
        row = await connection.fetchrow(insert, *ok)
        assert row["counted"] is True  # the default
        manual = (study, document, None, 0.1, 0.1, 0.5, 0.5, 0.16, "manual", user, None, None)
        await connection.fetchrow(insert, *manual)
        bad = [
            (study, document, 0.9, 0.6, 0.1, 0.5, 0.5, 0.16, "model", None, None, None),  # x1>x2
            (study, document, 0.9, 0.1, 0.1, 1.5, 0.5, 0.16, "model", None, None, None),  # > 1
            (study, document, 1.5, 0.1, 0.1, 0.5, 0.5, 0.16, "model", None, None, None),  # score
            (study, document, 0.9, 0.1, 0.1, 0.5, 0.5, 1.6, "model", None, None, None),  # area
            (study, document, 0.9, 0.1, 0.1, 0.5, 0.5, 0.16, "guess", None, None, None),
            (study, document, 0.9, 0.1, 0.1, 0.5, 0.5, 0.16, "model", user, None, None),
            (study, document, 0.9, 0.1, 0.1, 0.5, 0.5, 0.16, "model", None, None, user),
        ]
        for values in bad:
            with pytest.raises(asyncpg.CheckViolationError):
                await connection.fetchrow(insert, *values)
        other_study, _, _ = await _other_study(connection, user)
        with pytest.raises(asyncpg.ForeignKeyViolationError):  # tenancy: the photo's study
            await connection.fetchrow(insert, other_study, *ok[1:])
        status = (
            "INSERT INTO photo_localizations (study_id, document_id, revision, status) "
            "VALUES ($1, $2, $3, $4)"
        )
        await connection.execute(status, study, document, 1, "done")
        with pytest.raises(asyncpg.CheckViolationError):
            await connection.execute(status, study, document, 2, "maybe")
        with pytest.raises(asyncpg.UniqueViolationError):
            await connection.execute(status, study, document, 1, "failed")
    finally:
        await connection.close()


async def _other_study(
    connection: asyncpg.Connection, user: uuid.UUID
) -> tuple[uuid.UUID, None, None]:
    org = await connection.fetchval("INSERT INTO orgs (name) VALUES ('o2') RETURNING id")
    study = await connection.fetchval(
        "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'q') RETURNING id",
        org,
        user,
    )
    return study, None, None


async def test_0004_downgrade_restores_0003(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0003")
    at_0003 = await snapshot(empty_database_url)
    await upgrade(empty_database_url)
    after = await snapshot(empty_database_url)
    assert {"photo_localizations", "photo_objects"} <= after["tables"]  # type: ignore[operator]
    await downgrade(empty_database_url, "0003")
    assert await snapshot(empty_database_url) == at_0003


# --------------------------------------------------------------------------- 0005


async def test_0005_room_grouping_columns_default_for_existing_rows(
    empty_database_url: str,
) -> None:
    await upgrade(empty_database_url, "0004")
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        study, _, _ = await _photo(connection)
        room = await connection.fetchval(
            "INSERT INTO rooms (study_id, revision, name, room_type, source) "
            "VALUES ($1, 1, 'Kitchen', 'kitchen', 'vision') RETURNING id",
            study,
        )
    finally:
        await connection.close()
    await upgrade(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        assert await connection.fetchval("SELECT group_key FROM rooms WHERE id = $1", room) is None
        aliases = await connection.fetchval("SELECT room_aliases FROM studies WHERE id = $1", study)
        assert aliases == "{}"
        with pytest.raises(asyncpg.NotNullViolationError):
            await connection.execute("UPDATE studies SET room_aliases = NULL WHERE id = $1", study)
    finally:
        await connection.close()


async def test_0005_downgrade_restores_0004(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0004")
    at_0004 = await snapshot(empty_database_url)
    await upgrade(empty_database_url)
    assert await _columns(empty_database_url) == {
        ("rooms", "group_key"),
        ("studies", "room_aliases"),
    }
    await downgrade(empty_database_url, "0004")
    assert await snapshot(empty_database_url) == at_0004
    assert await _columns(empty_database_url) == set()


async def _columns(url: str) -> set[tuple[str, str]]:
    """Which of 0005's columns exist (the snapshot lists tables, not columns)."""
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        rows = await connection.fetch(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE (table_name, column_name) IN (('rooms', 'group_key'), "
            "('studies', 'room_aliases'))"
        )
    finally:
        await connection.close()
    return {(r["table_name"], r["column_name"]) for r in rows}


# --------------------------------------------------------------------------- 0006


async def _labels(url: str) -> list[str]:
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        rows = await connection.fetch(
            "SELECT enumlabel FROM pg_enum JOIN pg_type t ON t.oid = enumtypid "
            "WHERE t.typname = 'study_status' ORDER BY enumsortorder"
        )
    finally:
        await connection.close()
    return [r["enumlabel"] for r in rows]


async def test_0006_failed_status_and_downgrade(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0005")
    before = await _labels(empty_database_url)
    await upgrade(empty_database_url)
    assert await _labels(empty_database_url) == [*before, "failed"]
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        study, _, _ = await _photo(connection)
        await connection.execute(
            "UPDATE studies SET status = 'failed', failure_reason = 'boom' WHERE id = $1", study
        )
    finally:
        await connection.close()
    await downgrade(empty_database_url, "0005")
    assert await _labels(empty_database_url) == before
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        status = await connection.fetchval("SELECT status::text FROM studies WHERE id = $1", study)
        default = await connection.fetchval(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_name = 'studies' AND column_name = 'status'"
        )
        column = await connection.fetchval(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'studies' AND column_name = 'failure_reason'"
        )
    finally:
        await connection.close()
    assert status == "processing" and "draft" in default and column == 0
    await upgrade(empty_database_url)  # and back up again
    assert await _labels(empty_database_url) == [*before, "failed"]


# --------------------------------------------------------------------------- 0007


async def test_0007_invitations_constraints_and_downgrade(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0006")
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        study, _, user = await _photo(connection)
        org = await connection.fetchval("SELECT org_id FROM studies WHERE id = $1", study)
        before = await connection.fetch("SELECT org_id, user_id, role FROM org_members")
    finally:
        await connection.close()
    at_0006 = await snapshot(empty_database_url)
    await upgrade(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        # Existing orgs and memberships are untouched.
        assert await connection.fetch("SELECT org_id, user_id, role FROM org_members") == before
        insert = (
            "INSERT INTO invitations (org_id, email, role, expires_at, accepted_at, accepted_by, "
            "revoked_at, revoked_by) VALUES ($1, $2, $3, now() + interval '14 days', $4, $5, "
            "$6, $7) RETURNING id"
        )
        first = await connection.fetchval(
            insert, org, "a@x.test", "engineer", None, None, None, None
        )
        with pytest.raises(asyncpg.UniqueViolationError):  # one open per firm and email
            await connection.fetchval(insert, org, "a@x.test", "owner", None, None, None, None)
        await connection.execute(
            "UPDATE invitations SET revoked_at = now(), revoked_by = $2 WHERE id = $1", first, user
        )
        await connection.fetchval(insert, org, "a@x.test", "owner", None, None, None, None)
        bad = [
            (org, "A@x.test", "engineer", None, None, None, None),  # not lower case
            (org, " b@x.test", "engineer", None, None, None, None),  # not trimmed
            (org, "", "engineer", None, None, None, None),
            (org, "c@x.test", "admin", None, None, None, None),
            (org, "d@x.test", "viewer", None, user, None, None),  # accepted_by without when
            (org, "e@x.test", "viewer", None, None, None, user),  # revoked_by without when
        ]
        for values in bad:
            with pytest.raises(asyncpg.CheckViolationError):
                await connection.fetchval(insert, *values)
        with pytest.raises(asyncpg.CheckViolationError):  # two outcomes
            await connection.execute(
                "INSERT INTO invitations (org_id, email, role, expires_at, accepted_at, "
                "accepted_by, declined_at, declined_by) VALUES ($1, 'f@x.test', 'viewer', "
                "now() + interval '1 day', now(), $2, now(), $2)",
                org,
                user,
            )
        with pytest.raises(asyncpg.CheckViolationError):  # expires before it was created
            await connection.execute(
                "INSERT INTO invitations (org_id, email, role, expires_at) "
                "VALUES ($1, 'g@x.test', 'viewer', now() - interval '1 day')",
                org,
            )
    finally:
        await connection.close()
    await downgrade(empty_database_url, "0006")
    assert await snapshot(empty_database_url) == at_0006
    await upgrade(empty_database_url)  # and back up again
    assert "invitations" in (await snapshot(empty_database_url))["tables"]  # type: ignore[operator]


# --------------------------------------------------------------------------- 0008


async def test_0008_backfills_mask_sources_and_constrains_them(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0007")
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        study, document, user = await _photo(connection)
        insert = (
            "INSERT INTO photo_objects (study_id, document_id, revision, label, score, x1, y1, "
            "x2, y2, area, source, created_by, derived_from) VALUES ($1, $2, 1, 'window', "
            "0.9, 0.1, 0.1, 0.5, 0.5, 0.16, $3, $4, $5) RETURNING id"
        )
        model = await connection.fetchval(insert, study, document, "model", None, None)
        promoted = await connection.fetchval(insert, study, document, "manual", user, model)
        boxed = await connection.fetchval(insert, study, document, "manual", user, None)
    finally:
        await connection.close()
    at_0007 = await snapshot(empty_database_url)
    await upgrade(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        sources = {
            r["id"]: r["mask_source"]
            for r in await connection.fetch("SELECT id, mask_source FROM photo_objects")
        }
        assert sources == {model: None, promoted: "candidate", boxed: "none"}
        prompt = await connection.fetchval(
            "INSERT INTO object_prompts (study_id, document_id, revision, label, params, status, "
            "returned, cost_usd, created_by) VALUES ($1, $2, 1, 'window', '{}', 'done', 3, "
            "0.004, $3) RETURNING id",
            study,
            document,
            user,
        )
        manual = (
            "INSERT INTO photo_objects (study_id, document_id, revision, label, x1, y1, x2, y2, "
            "area, source, created_by, mask_source, prompt_id) VALUES ($1, $2, 1, 'window', "
            "0.1, 0.1, 0.5, 0.5, 0.16, $3, $4, $5, $6)"
        )
        await connection.execute(manual, study, document, "manual", user, "sam_box_prompt", prompt)
        bad = [
            ("manual", user, None, None),  # a manual row needs a mask source
            ("manual", user, "guess", None),
            ("model", None, "candidate", None),  # a model row has none
        ]
        for source, author, mask_source, prompt_id in bad:
            with pytest.raises(asyncpg.CheckViolationError):
                await connection.execute(
                    manual, study, document, source, author, mask_source, prompt_id
                )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await connection.execute(
                manual, study, document, "manual", user, "sam_box_prompt", uuid.uuid4()
            )
        calls = (
            "INSERT INTO object_prompts (study_id, document_id, revision, label, params, status, "
            "returned, created_by) VALUES ($1, $2, 1, 'window', '{}', $3, $4, $5)"
        )
        for status, returned in (("maybe", 0), ("done", -1)):
            with pytest.raises(asyncpg.CheckViolationError):
                await connection.execute(calls, study, document, status, returned, user)
        other_study, _, _ = await _other_study(connection, user)
        with pytest.raises(asyncpg.ForeignKeyViolationError):  # tenancy: the photo's study
            await connection.execute(calls, other_study, document, "failed", 0, user)
    finally:
        await connection.close()
    await downgrade(empty_database_url, "0007")
    assert await snapshot(empty_database_url) == at_0007


# --------------------------------------------------------------------------- 0009


async def _stages(url: str) -> list[str]:
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        rows = await connection.fetch(
            "SELECT enumlabel FROM pg_enum JOIN pg_type t ON t.oid = enumtypid "
            "WHERE t.typname = 'stage' ORDER BY enumsortorder"
        )
    finally:
        await connection.close()
    return [r["enumlabel"] for r in rows]


async def test_0009_components_stages_and_gate_round_trip(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0008")
    before = await _stages(empty_database_url)
    at_0008 = await snapshot(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        existing, _, user = await _photo(connection)
    finally:
        await connection.close()
    await upgrade(empty_database_url)
    at = before.index("assets_processing")
    stages = [*before[:at], "components_processing", "components_review", *before[at:]]
    assert await _stages(empty_database_url) == stages
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        # Existing studies ran the single rooms review; a new one is null until it starts.
        assert (
            await connection.fetchval("SELECT components_gate FROM studies WHERE id = $1", existing)
            is False
        )
        new, _, _ = await _other_study(connection, user)
        assert (
            await connection.fetchval("SELECT components_gate FROM studies WHERE id = $1", new)
            is None
        )
        await connection.execute(
            "UPDATE studies SET current_stage = 'components_review', components_gate = true "
            "WHERE id = $1",
            new,
        )
    finally:
        await connection.close()
    # A study at a components stage blocks the downgrade (nothing is rewritten) ...
    with pytest.raises(Exception, match="components stage"):
        await downgrade(empty_database_url, "0008")
    assert await _stages(empty_database_url) == stages
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        await connection.execute("DELETE FROM studies WHERE id = $1", new)
    finally:
        await connection.close()
    # ... and without one it restores 0008 exactly, and upgrades again.
    await downgrade(empty_database_url, "0008")
    assert await snapshot(empty_database_url) == at_0008
    assert await _stages(empty_database_url) == before
    await upgrade(empty_database_url)
    assert await _stages(empty_database_url) == stages


# --------------------------------------------------------------------------- 0013


async def test_0013_study_events_append_only_and_downgrade(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0012")
    at_0012 = await snapshot(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        study, _, user = await _photo(connection)
    finally:
        await connection.close()
    await upgrade(empty_database_url)
    assert ("study_events_append_only", "study_events") in (await snapshot(empty_database_url))[
        "triggers"  # type: ignore[index]
    ]
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        first = await connection.fetchrow(
            "INSERT INTO study_events (study_id, event_type, actor_type, actor_id, stage, "
            "revision, detail) VALUES ($1, 'study.created', 'engineer', $2, 'uploading', 1, "
            "'{\"intake\": false}'::jsonb) RETURNING id, seq, created_at",
            study,
            user,
        )
        second = await connection.fetchrow(
            "INSERT INTO study_events (study_id, event_type, actor_type, activity, activity_id, "
            "attempt, duration_ms) VALUES ($1, 'activity.completed', 'system', 'transition', "
            "'transition:extracting:r1', 1, 42) RETURNING seq",
            study,
        )
        assert second["seq"] > first["seq"]  # the identity orders the timeline
        assert first["created_at"] is not None
        with pytest.raises(asyncpg.RestrictViolationError):
            await connection.execute(
                "UPDATE study_events SET event_type = 'x' WHERE id = $1", first["id"]
            )
        with pytest.raises(asyncpg.RestrictViolationError):
            await connection.execute("DELETE FROM study_events WHERE id = $1", first["id"])
        with pytest.raises(asyncpg.CheckViolationError, match="actor_valid"):
            await connection.execute(
                "INSERT INTO study_events (study_id, event_type, actor_type) "
                "VALUES ($1, 'x', 'robot')",
                study,
            )
        with pytest.raises(asyncpg.CheckViolationError, match="duration_nonnegative"):
            await connection.execute(
                "INSERT INTO study_events (study_id, event_type, actor_type, duration_ms) "
                "VALUES ($1, 'x', 'system', -1)",
                study,
            )
        assert await connection.fetchval("SELECT carried_from FROM rooms LIMIT 1") is None
        assert (
            await connection.fetchval("SELECT failure_code FROM studies WHERE id = $1", study)
            is None
        )
        # The downgrade drops the table (and its rows): an append-only table cannot be
        # emptied row by row, the trigger forbids it.
    finally:
        await connection.close()
    await downgrade(empty_database_url, "0012")
    assert await snapshot(empty_database_url) == at_0012
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        for table, column in (("rooms", "carried_from"), ("studies", "failure_code")):
            assert not await connection.fetch(
                "SELECT 1 FROM information_schema.columns WHERE table_name = $1 "
                "AND column_name = $2",
                table,
                column,
            )
    finally:
        await connection.close()
    await upgrade(empty_database_url)


# --------------------------------------------------------------------------- 0014


async def _table_columns(url: str, table: str) -> list[tuple[str, str, str]]:
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        rows = await connection.fetch(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = $1 ORDER BY ordinal_position",
            table,
        )
    finally:
        await connection.close()
    return [(r["column_name"], r["data_type"], r["is_nullable"]) for r in rows]


async def test_0014_firm_conventions_scoped_by_firm_and_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0013")
    at_0013 = await snapshot(url)
    cache_0013 = await _table_columns(url, "classification_cache")
    assets_0013 = await _table_columns(url, "assets")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        study, _, user = await _photo(connection)
        org = await connection.fetchval("SELECT org_id FROM studies WHERE id = $1", study)
        # A row of the old, unscoped table has no firm: the upgrade drops it (the table was
        # empty everywhere; the migration says so).
        await connection.execute(
            "INSERT INTO classification_cache (key, result, source, rules_version) "
            "VALUES ('k|||residential_rental|v', '{}'::jsonb, 's', 'v')"
        )
    finally:
        await connection.close()
    await upgrade(url)
    triggers = (await snapshot(url))["triggers"]
    assert ("classification_cache_set_updated_at", "classification_cache") in triggers  # type: ignore[operator]
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        assert await connection.fetchval("SELECT count(*) FROM classification_cache") == 0
        other_org = await connection.fetchval("INSERT INTO orgs (name) VALUES ('p') RETURNING id")
        insert = (
            "INSERT INTO classification_cache (org_id, key, result, source, rules_version, "
            "study_id, reviewer_id, approved_at, rule_key, agrees_with_rules{extra}) "
            "VALUES ($1, $2, '{{}}'::jsonb, 's', 'v', $3, $4, now(), $5, $6{values}) "
            "RETURNING approvals, hits, updated_at"
        )
        plain = insert.format(extra="", values="")
        row = await connection.fetchrow(plain, org, "k", study, user, None, None)
        assert (row["approvals"], row["hits"]) == (1, 0)
        # The same key at another firm is another convention; twice at one firm is not.
        await connection.execute(plain, other_org, "k", study, user, "carpet", False)
        with pytest.raises(asyncpg.UniqueViolationError):
            await connection.execute(plain, org, "k", study, user, None, None)
        with pytest.raises(asyncpg.CheckViolationError, match="approvals_positive"):
            await connection.execute(
                insert.format(extra=", approvals", values=", 0"),
                org,
                "k2",
                study,
                user,
                None,
                None,
            )
        with pytest.raises(asyncpg.CheckViolationError, match="rule_agreement"):
            await connection.execute(plain, org, "k3", study, user, "carpet", None)
        with pytest.raises(asyncpg.NotNullViolationError):
            await connection.execute(plain, None, "k4", study, user, None, None)
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await connection.execute(plain, uuid.uuid4(), "k5", study, user, None, None)
        updated = await connection.fetchval(
            "UPDATE classification_cache SET approvals = approvals + 1 "
            "WHERE org_id = $1 AND key = 'k' RETURNING updated_at",
            org,
        )
        assert updated >= row["updated_at"]  # the set_updated_at trigger is back
        asset = (
            "INSERT INTO assets (study_id, revision, category, bucket, recovery_period, method, "
            "convention) VALUES ($1, 1, 'c', 'y5', 5, $2, $3::jsonb)"
        )
        await connection.execute(asset, study, "cache", '{"key": "k"}')
        await connection.execute(asset, study, "rule", None)
        for method, value in (("rule", '{"key": "k"}'), ("cache", '["k"]')):
            with pytest.raises(asyncpg.CheckViolationError, match="convention_from_cache"):
                await connection.execute(asset, study, method, value)
    finally:
        await connection.close()
    await downgrade(url, "0013")
    assert await snapshot(url) == at_0013
    assert await _table_columns(url, "classification_cache") == cache_0013
    assert await _table_columns(url, "assets") == assets_0013
    await upgrade(url)


# --------------------------------------------------------------------------- 0015

EVAL_RUN_COLUMNS_0015 = (
    "git_dirty",
    "release",
    "run_dir",
    "label_sha256",
    "label_version",
    "component",
    "component_version",
    "manifest",
)


async def test_0015_eval_run_manifest_columns_and_downgrade(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0014")
    at_0014 = await snapshot(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        existing = await connection.fetchval(
            "INSERT INTO eval_runs (dataset, split, git_sha, model) "
            "VALUES ('assets', 'dev', 'abc1234', 'rules_table') RETURNING id"
        )
    finally:
        await connection.close()
    await upgrade(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        # Rows written before carry NULL in every new column: nothing is backfilled.
        row = await connection.fetchrow(
            f"SELECT {', '.join(EVAL_RUN_COLUMNS_0015)} FROM eval_runs WHERE id = $1", existing
        )
        assert row is not None and all(row[c] is None for c in EVAL_RUN_COLUMNS_0015)
        await connection.execute(
            "UPDATE eval_runs SET git_dirty = true, release = 'v0.9.0', run_dir = 'out/run', "
            "label_sha256 = $2, label_version = 'v1', component = 'photo_countables', "
            "component_version = 'v3', manifest = '{\"kind\": \"scores\"}'::jsonb "
            "WHERE id = $1",
            existing,
            "a" * 64,
        )
        row = await connection.fetchrow(
            "SELECT manifest->>'kind' AS kind, component, component_version FROM eval_runs "
            "WHERE id = $1",
            existing,
        )
        assert row is not None
        assert (row["kind"], row["component"], row["component_version"]) == (
            "scores",
            "photo_countables",
            "v3",
        )
        with pytest.raises(asyncpg.StringDataRightTruncationError):
            await connection.execute(
                "UPDATE eval_runs SET label_sha256 = $2 WHERE id = $1", existing, "a" * 65
            )
    finally:
        await connection.close()
    await downgrade(empty_database_url, "0014")
    assert await snapshot(empty_database_url) == at_0014
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        assert not await connection.fetch(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'eval_runs' "
            "AND column_name = ANY($1::text[])",
            list(EVAL_RUN_COLUMNS_0015),
        )
        # The pre-0015 row is still there, untouched by the round trip.
        assert (
            await connection.fetchval("SELECT git_sha FROM eval_runs WHERE id = $1", existing)
            == "abc1234"
        )
    finally:
        await connection.close()
    await upgrade(empty_database_url)


# --------------------------------------------------------------------------- 0011


async def test_0011_study_intake_column_and_downgrade(empty_database_url: str) -> None:
    await upgrade(empty_database_url, "0010")
    at_0010 = await snapshot(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        existing, _, _ = await _photo(connection)
    finally:
        await connection.close()
    await upgrade(empty_database_url)
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        intake = await connection.fetchval("SELECT intake FROM studies WHERE id = $1", existing)
        assert intake is None
        await connection.execute(
            'UPDATE studies SET intake = \'{"purchase_price": "1.00"}\'::jsonb WHERE id = $1',
            existing,
        )
        for not_object in ("'[]'", "'\"x\"'", "'1'"):
            with pytest.raises(asyncpg.CheckViolationError, match="intake_is_object"):
                await connection.execute(
                    f"UPDATE studies SET intake = {not_object}::jsonb WHERE id = $1", existing
                )
        await connection.execute("UPDATE studies SET intake = NULL WHERE id = $1", existing)
    finally:
        await connection.close()
    await downgrade(empty_database_url, "0010")
    assert await snapshot(empty_database_url) == at_0010
    connection = await asyncpg.connect(plain_dsn(empty_database_url))
    try:
        assert not await connection.fetch(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'studies' "
            "AND column_name = 'intake'"
        )
    finally:
        await connection.close()
    await upgrade(empty_database_url)


async def test_0016_cost_indices_store_append_only_and_downgrade(empty_database_url: str) -> None:
    url = empty_database_url
    await upgrade(url, "0015")
    at_0015 = await snapshot(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        _, _, user = await _photo(connection)
    finally:
        await connection.close()
    await upgrade(url)
    triggers = (await snapshot(url))["triggers"]
    assert ("cost_indices_append_only", "cost_indices") in triggers  # type: ignore[operator]
    assert ("cost_index_runs_append_only", "cost_index_runs") in triggers  # type: ignore[operator]
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        assert await connection.fetchval("SELECT count(*) FROM cost_indices") == 0  # not seeded
        run = await connection.fetchrow(
            "INSERT INTO cost_index_runs (source, trigger, actor_type, actor_id, actor_name, "
            "status, started_at, finished_at, rows_added, years_added) VALUES ('manual', "
            "'manual', 'engineer', $1, 'ann', 'ok', now(), now(), 1, '[2024]'::jsonb) "
            "RETURNING id, created_at",
            user,
        )
        assert run is not None and run["created_at"] is not None
        insert = (
            "INSERT INTO cost_indices (source, series, year, region, value, as_of, citation, "
            "version, obtained_by, obtained_by_name, run_id) VALUES ('manual', 'historical', "
            "2024, 'US', $1, '2024-07-01', 'the page', $2, $3, 'ann', $4) RETURNING id, obtained_at"
        )
        first = await connection.fetchrow(insert, 294.8, 1, user, run["id"])
        assert first is not None and first["obtained_at"] is not None
        second = await connection.fetchrow(insert, 295.0, 2, user, run["id"])
        assert second is not None
        with pytest.raises(asyncpg.UniqueViolationError):
            await connection.fetchrow(insert, 296.0, 2, user, run["id"])  # one row per version
        for statement in (
            "UPDATE cost_indices SET value = 1 WHERE id = $1",
            "DELETE FROM cost_indices WHERE id = $1",
        ):
            with pytest.raises(asyncpg.RestrictViolationError):
                await connection.execute(statement, first["id"])
        for statement in (
            "UPDATE cost_index_runs SET status = 'failed' WHERE id = $1",
            "DELETE FROM cost_index_runs WHERE id = $1",
        ):
            with pytest.raises(asyncpg.RestrictViolationError):
                await connection.execute(statement, run["id"])
        for bad in (
            ("'manual', 'quarterly', 2024, 'US', 1, '2024-07-01', 'c', 1", "series_valid"),
            ("'manual', 'historical', 2024, 'US', 0, '2024-07-01', 'c', 1", "value_positive"),
            ("'manual', 'historical', 2024, 'US', 1, '2024-07-01', 'c', 0", "version_positive"),
            ("'manual', 'historical', 1800, 'US', 1, '1800-07-01', 'c', 1", "year_range"),
        ):
            with pytest.raises(asyncpg.CheckViolationError, match=bad[1]):
                await connection.execute(
                    "INSERT INTO cost_indices (source, series, year, region, value, as_of, "
                    f"citation, version, obtained_by_name) VALUES ({bad[0]}, 'ann')"
                )
        with pytest.raises(asyncpg.CheckViolationError, match="status_valid"):
            await connection.execute(
                "INSERT INTO cost_index_runs (source, trigger, actor_type, status, started_at, "
                "finished_at) VALUES ('x', 'refresh', 'system', 'done', now(), now())"
            )
        with pytest.raises(asyncpg.CheckViolationError, match="actor_valid"):
            await connection.execute(
                "INSERT INTO cost_index_runs (source, trigger, actor_type, status, started_at, "
                "finished_at) VALUES ('x', 'refresh', 'model', 'ok', now(), now())"
            )
    finally:
        await connection.close()
    await downgrade(url, "0015")
    assert await snapshot(url) == at_0015


async def test_0017_photo_room_answers_and_downgrade(empty_database_url: str) -> None:
    url = empty_database_url
    await upgrade(url, "0016")
    at_0016 = await snapshot(url)
    await upgrade(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        study, photo, _ = await _photo(connection)
        insert = (
            "INSERT INTO photo_room_answers (study_id, document_id, revision, room_type, "
            "room_confidence, floor, room_ordinal) VALUES ($1, $2, $3, $4, $5, $6, 1)"
        )
        await connection.execute(insert, study, photo, 1, "bathroom", 0.9, 0)
        await connection.execute(insert, study, photo, 2, "ambiguous", None, None)
        with pytest.raises(asyncpg.UniqueViolationError):  # one answer per analysis
            await connection.execute(insert, study, photo, 1, "kitchen", 0.5, 1)
        with pytest.raises(asyncpg.CheckViolationError, match="room_confidence_range"):
            await connection.execute(insert, study, photo, 3, "kitchen", 1.5, 1)
        with pytest.raises(asyncpg.ForeignKeyViolationError):  # the photo of another study
            await connection.execute(insert, uuid.uuid4(), photo, 3, "kitchen", 0.5, 1)
        floor = await connection.fetchval(
            "SELECT floor FROM photo_room_answers WHERE document_id = $1 AND revision = 1", photo
        )
        assert floor == 0  # the basement is a value, not a null
    finally:
        await connection.close()
    await downgrade(url, "0016")
    assert await snapshot(url) == at_0016


# --------------------------------------------------------------------------- 0019


def _migration_0019() -> Any:
    path = (
        Path(__file__).resolve().parents[3]
        / "basis/db/alembic/versions/0019_convention_rule_fingerprints.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0019", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _frozen_fingerprint(m: Any, label: str, material: str, version: str) -> str:
    """The reference: the live resolver over the release's frozen table."""
    table = m.FROZEN[version]
    return resolve_fingerprint(
        label,
        material,
        row_digests=table["row_digests"],
        aliases=table["aliases"],
        material_rules=table["material_rules"],
        generic_floors=frozenset(table["generic_floors"]),
    )


async def test_0019_resolves_every_label_and_compares_answers_as_the_live_code(
    empty_database_url: str,
) -> None:
    """Every way into each frozen table (row keys, aliases, plurals, generic floors by
    material, unknown labels) re-keys to what the live resolver gives over that table; and
    the merge treats two rulings as one answer exactly when ``answer_of`` does."""
    url = empty_database_url
    m = _migration_0019()
    await upgrade(url, "0018")
    connection = await asyncpg.connect(plain_dsn(url))
    expected: dict[str, str] = {}
    try:
        study, _, user = await _photo(connection)
        org = await connection.fetchval("SELECT org_id FROM studies WHERE id = $1", study)
        insert = (
            "INSERT INTO classification_cache (org_id, key, result, source, rules_version, "
            "study_id, reviewer_id, approved_at, rule_key, agrees_with_rules, approvals) "
            "VALUES ($1, $2, $3::jsonb, 's', $4, $5, $6, "
            "timestamptz '2026-10-30 00:00+00' + make_interval(secs => $7), NULL, NULL, 1)"
        )
        rows: list[tuple[str, str, str]] = []
        for version, table in sorted(m.FROZEN.items()):
            names = sorted(set(table["row_digests"]) | set(table["aliases"]))
            cases = [(n, "") for n in names] + [(f"{n}s", "") for n in names]
            materials = [*table["material_rules"], "", "cork"]
            cases += [(f, x) for f in table["generic_floors"] for x in materials]
            cases += [("other", ""), ("", ""), ("s", ""), ("fireplace", "wood"), ("widget", "x")]
            for label, material in cases:
                ctx = f"{label}|{material}||room_{len(rows)}|nonresidential"
                rows.append((f"{ctx}|{version}", ctx, version))
                expected[f"{ctx}|{version}"] = (
                    f"{ctx}|{_frozen_fingerprint(m, label, material, version)}"
                )
        result = json.dumps({"bucket": "y5", "category": "c"})
        for second, (key, _ctx, version) in enumerate(rows):
            await connection.execute(insert, org, key, result, version, study, user, second)
        # Answers: pairs in one context (two releases), each merged or not as answer_of says.
        pairs = [
            ({"bucket": "y5"}, {"bucket": "y5", "recovery_period": "5"}),
            ({"bucket": "y5", "recovery_period": "5.0"}, {"bucket": "y5", "recovery_period": 5}),
            ({"bucket": "y5", "section": "1245"}, {"bucket": "y5", "section": 1245}),
            ({"bucket": "y5"}, {"bucket": "y5", "recovery_period": "7"}),
            ({"bucket": "y5", "section": "1245"}, {"bucket": "y5"}),
            ({"bucket": "y39"}, {"bucket": "y27_5"}),
            ({"bucket": "y39", "recovery_period": "x"}, {"bucket": "y39", "recovery_period": "y"}),
        ]
        for i, (older, newer) in enumerate(pairs):
            ctx = f"carpet|||pair_{i}|nonresidential"
            for minute, (version, value) in enumerate(
                (("2026-10-29.1", older), ("2026-10-31.1", newer))
            ):
                await connection.execute(
                    insert,
                    org,
                    f"{ctx}|{version}",
                    json.dumps({"category": "c", **value}),
                    version,
                    study,
                    user,
                    10_000 + 60 * minute + i,
                )
    finally:
        await connection.close()
    await upgrade(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        stored = {r["key"] for r in await connection.fetch("SELECT key FROM classification_cache")}
        assert set(expected.values()) <= stored
        for i, (older, newer) in enumerate(pairs):
            ctx = f"carpet|||pair_{i}|nonresidential"
            merged = answer_of(older) == answer_of(newer)
            assert (f"{ctx}|2026-10-29.1" in stored) is not merged, (older, newer)
            approvals = await connection.fetchval(
                "SELECT approvals FROM classification_cache WHERE key = $1",
                _frozen_fingerprint(m, "carpet", "", "2026-10-31.1").join((f"{ctx}|", "")),
            )
            assert approvals == (2 if merged else 1), (older, newer)
    finally:
        await connection.close()


async def test_0019_rekeys_conventions_to_rule_fingerprints_and_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    m = _migration_0019()
    await upgrade(url, "0018")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        study, _, user = await _photo(connection)
        org = await connection.fetchval("SELECT org_id FROM studies WHERE id = $1", study)
        other = await connection.fetchval("INSERT INTO orgs (name) VALUES ('p') RETURNING id")
        insert = (
            "INSERT INTO classification_cache (org_id, key, result, source, rules_version, "
            "study_id, reviewer_id, approved_at, rule_key, agrees_with_rules, approvals, hits) "
            "VALUES ($1, $2, $3::jsonb, 's', $4, $5, $6, "
            "timestamptz '2026-10-30 00:00+00' + make_interval(mins => $7), NULL, NULL, $8, $9)"
        )

        async def put(
            firm: uuid.UUID,
            ctx: str,
            version: str,
            bucket: str,
            minute: int,
            approvals: int = 1,
            hits: int = 0,
        ) -> str:
            key = f"{ctx}|{version}"
            result = json.dumps({"bucket": bucket, "category": "c", "method": "manual"})
            await connection.execute(
                insert, firm, key, result, version, study, user, minute, approvals, hits
            )
            return key

        baseboard = "baseboard|wood|permanent|bathroom|nonresidential"
        hardwood = "hardwood_floor|wood||bedroom|nonresidential"
        tile = "flooring|tile||kitchen|nonresidential"
        fireplace = "fireplace|wood|permanent|living_room|nonresidential"
        # One context over two releases with the same answer: merged.
        await put(org, baseboard, "2026-10-29.1", "y5", 1, approvals=2, hits=3)
        await put(org, baseboard, "2026-10-31.1", "y5", 9, hits=1)
        # The same context at another firm stays that firm's.
        await put(other, baseboard, "2026-10-29.1", "y39", 2)
        # Different answers: the latest approval keeps the key, the older stays stranded.
        stranded = await put(org, hardwood, "2026-10-29.1", "y5", 3, approvals=2)
        await put(org, hardwood, "2026-10-31.1", "y39", 10)
        await put(org, tile, "2026-10-30.1", "y39", 4)  # a generic floor, by material
        await put(org, fireplace, "2026-10-29.1", "y5", 5)  # a label without a row
        unknown = await put(org, baseboard, "2025-01-01.1", "y5", 6)
        await connection.execute(insert, org, "k", "{}", "v", study, user, 7, 1, 0)
        before = await connection.fetchval("SELECT count(*) FROM classification_cache")
    finally:
        await connection.close()

    await upgrade(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        rows = {
            (r["org_id"], r["key"]): r
            for r in await connection.fetch(
                "SELECT org_id, key, result, rules_version, approvals, hits, approved_at "
                "FROM classification_cache"
            )
        }

        def fp(ctx: str, version: str) -> str:
            label, material = ctx.split("|")[:2]
            return f"{ctx}|{_frozen_fingerprint(m, label, material, version)}"

        tables = m.FROZEN
        assert fp(baseboard, "2026-10-29.1") == fp(baseboard, "2026-10-31.1")  # untouched row
        merged = rows[(org, fp(baseboard, "2026-10-31.1"))]
        assert (merged["approvals"], merged["hits"], merged["rules_version"]) == (
            3,
            4,
            "2026-10-29.1",  # the earliest ruling stays the seed
        )
        assert rows[(other, fp(baseboard, "2026-10-29.1"))]["approvals"] == 1
        held = rows[(org, fp(hardwood, "2026-10-31.1"))]
        assert (json.loads(held["result"])["bucket"], held["approvals"]) == ("y39", 1)
        assert json.loads(rows[(org, stranded)]["result"])["bucket"] == "y5"
        tile_key = fp(tile, "2026-10-30.1")
        assert tile_key.endswith(tables["2026-10-30.1"]["row_digests"]["tile"])
        assert (org, tile_key) in rows
        assert (org, f"{fireplace}|r1-none") in rows
        assert (org, unknown) in rows and (org, "k") in rows
        assert len(rows) == before - 1  # only the merged baseboard row is gone
        # Rows the downgrade must settle: a version key that a fingerprint row goes back to.
        # The older one gives way: here the version row (the tile ruling is newer) ...
        await put(org, tile, "2026-10-30.1", "y5", 0, approvals=5)
        # ... and here the fingerprint row (this fireplace ruling is newer than it).
        await put(org, fireplace, "2026-10-29.1", "y39", 50, approvals=7)
    finally:
        await connection.close()

    await downgrade(url, "0018")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        keys = {
            (r["org_id"], r["key"]): r["approvals"]
            for r in await connection.fetch(
                "SELECT org_id, key, approvals FROM classification_cache"
            )
        }
        assert keys == {
            (org, f"{baseboard}|2026-10-29.1"): 3,  # merged rows stay merged
            (other, f"{baseboard}|2026-10-29.1"): 1,
            (org, stranded): 2,
            (org, f"{hardwood}|2026-10-31.1"): 1,
            (org, f"{tile}|2026-10-30.1"): 1,  # the newer fingerprint row kept it
            (org, f"{fireplace}|2026-10-29.1"): 7,  # the newer version row kept it
            (org, unknown): 1,
            (org, "k"): 1,
        }
    finally:
        await connection.close()
    await upgrade(url)


# --------------------------------------------------------------------------- 0020


async def test_0020_report_signing_and_downgrade(empty_database_url: str) -> None:
    url = empty_database_url
    await upgrade(url, "0019")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        existing, _, _ = await _photo(connection)
    finally:
        await connection.close()
    at_0019 = await snapshot(url)
    await upgrade(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        answers = await connection.fetchrow(
            "SELECT report_answers, report_answers_version FROM studies WHERE id = $1", existing
        )
        assert answers["report_answers"] is None and answers["report_answers_version"] == 0
        org, user = await connection.fetchrow(
            "SELECT org_id, created_by FROM studies WHERE id = $1", existing
        )
        profile = "INSERT INTO firm_profiles (org_id, profile, updated_by) VALUES ($1, $2, $3)"
        await connection.execute(profile, org, '{"name": "f"}', user)
        with pytest.raises(asyncpg.UniqueViolationError):  # one profile per firm
            await connection.execute(profile, org, '{"name": "g"}', user)
        other = await connection.fetchval("INSERT INTO orgs (name) VALUES ('x') RETURNING id")
        with pytest.raises(asyncpg.CheckViolationError, match="profile_is_object"):
            await connection.execute(profile, other, '"a string"', user)
        before = await connection.fetchval(
            "SELECT updated_at FROM firm_profiles WHERE org_id = $1", org
        )
        await connection.execute("UPDATE firm_profiles SET version = 2 WHERE org_id = $1", org)
        after = await connection.fetchval(
            "SELECT updated_at FROM firm_profiles WHERE org_id = $1", org
        )
        assert after >= before  # set_updated_at() ran (same transaction time at worst)
        with pytest.raises(asyncpg.CheckViolationError, match="report_answers_is_object"):
            await connection.execute(
                "UPDATE studies SET report_answers = '[1]' WHERE id = $1", existing
            )
        sign = (
            "INSERT INTO report_signatures (study_id, revision, signed_by, signed_at, engineer, "
            "statement_version, export_sha256, reviewed_sha256, pdf_uri, pdf_sha256) "
            "VALUES ($1, $2, $3, now(), '{}', 1, $4, $4, 'gs://b/r.pdf', $5)"
        )
        await connection.execute(sign, existing, 1, user, "a" * 64, "b" * 64)
        with pytest.raises(asyncpg.UniqueViolationError):  # one signature per revision
            await connection.execute(sign, existing, 1, user, "a" * 64, "c" * 64)
        with pytest.raises(asyncpg.CheckViolationError, match="sha256_hex"):
            await connection.execute(sign, existing, 2, user, "A" * 64, "b" * 64)
        with pytest.raises(asyncpg.exceptions.RestrictViolationError):
            await connection.execute("UPDATE report_signatures SET pdf_uri = 'x'")
        await connection.execute("DELETE FROM report_signatures")  # a purge may remove it
    finally:
        await connection.close()
    await downgrade(url, "0019")
    assert await snapshot(url) == at_0019


# --------------------------------------------------------------------------- 0022


async def test_0022_actor_index_and_org_events_append_only_and_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0021")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        study, _, user = await _photo(connection)
        org = await connection.fetchval("SELECT org_id FROM studies WHERE id = $1", study)
    finally:
        await connection.close()
    at_0021 = await snapshot(url)
    await upgrade(url)
    after = await snapshot(url)
    assert "org_events" in after["tables"]  # type: ignore[operator]
    assert ("org_events_append_only", "org_events") in after["triggers"]  # type: ignore[operator]
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        index = await connection.fetchval(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_study_events_actor_id_seq'"
        )
        assert index is not None and index.endswith("(actor_id, seq DESC)")
        first = await connection.fetchrow(
            "INSERT INTO org_events (org_id, event_type, actor_type, actor_id, subject_user_id, "
            "entity_type, entity_id, before, after, detail) VALUES ($1, 'member.role_changed', "
            "'engineer', $2, $2, 'member', $2, '{\"role\": \"engineer\"}'::jsonb, "
            '\'{"role": "owner"}\'::jsonb, NULL) RETURNING id, seq, created_at',
            org,
            user,
        )
        second = await connection.fetchrow(
            "INSERT INTO org_events (org_id, event_type, actor_type) "
            "VALUES ($1, 'org.created', 'system') RETURNING seq",
            org,
        )
        assert second["seq"] > first["seq"] and first["created_at"] is not None
        with pytest.raises(asyncpg.RestrictViolationError):
            await connection.execute(
                "UPDATE org_events SET event_type = 'x' WHERE id = $1", first["id"]
            )
        with pytest.raises(asyncpg.RestrictViolationError):
            await connection.execute("DELETE FROM org_events WHERE id = $1", first["id"])
        with pytest.raises(asyncpg.CheckViolationError, match="actor_valid"):
            await connection.execute(
                "INSERT INTO org_events (org_id, event_type, actor_type) VALUES ($1, 'x', 'model')",
                org,
            )
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await connection.execute(
                "INSERT INTO org_events (org_id, event_type, actor_type) "
                "VALUES ($1, 'x', 'system')",
                uuid.uuid4(),
            )
        # The study_events rows are untouched by the index.
        assert await connection.fetchval("SELECT count(*) FROM study_events") == 0
    finally:
        await connection.close()
    await downgrade(url, "0021")
    assert await snapshot(url) == at_0021
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        assert not await connection.fetch(
            "SELECT 1 FROM pg_indexes WHERE indexname = 'ix_study_events_actor_id_seq'"
        )
    finally:
        await connection.close()
    await upgrade(url)


# --------------------------------------------------------------------------- 0024


async def test_0024_review_drafts_and_downgrade(empty_database_url: str) -> None:
    url = empty_database_url
    await upgrade(url, "0023")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        study, _, user = await _photo(connection)
    finally:
        await connection.close()
    at_0023 = await snapshot(url)
    await upgrade(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        draft = (
            "INSERT INTO review_drafts (study_id, stage, revision, user_id, document) "
            "VALUES ($1, $2, $3, $4, $5) RETURNING id"
        )
        row = await connection.fetchval(draft, study, "appraisal_review", 1, user, '{"a": 1}')
        with pytest.raises(asyncpg.UniqueViolationError):  # one draft per study, stage and user
            await connection.execute(draft, study, "appraisal_review", 1, user, '{"b": 2}')
        await connection.execute(draft, study, "rooms_review", 1, user, "{}")  # another stage
        with pytest.raises(asyncpg.CheckViolationError, match="stage_is_review"):
            await connection.execute(draft, study, "extracting", 1, user, "{}")
        with pytest.raises(asyncpg.CheckViolationError, match="revision_positive"):
            await connection.execute(draft, study, "assets_review", 0, user, "{}")
        with pytest.raises(asyncpg.CheckViolationError, match="document_is_object"):
            await connection.execute(draft, study, "assets_review", 1, user, "[1]")
        with pytest.raises(asyncpg.CheckViolationError, match="version_positive"):
            await connection.execute("UPDATE review_drafts SET version = 0 WHERE id = $1", row)
        updated_at = "SELECT updated_at FROM review_drafts WHERE id = $1"
        before = await connection.fetchval(updated_at, row)
        await connection.execute("UPDATE review_drafts SET version = 2 WHERE id = $1", row)
        after = await connection.fetchval(updated_at, row)
        assert after >= before  # set_updated_at() ran (same transaction time at worst)
        await connection.execute("DELETE FROM review_drafts WHERE id = $1", row)  # discardable
    finally:
        await connection.close()
    await downgrade(url, "0023")
    assert await snapshot(url) == at_0023


async def test_0030_operator_actor_and_a_downgrade_that_keeps_access_records(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0029")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        study, _, user = await _photo(connection)
    finally:
        await connection.close()
    at_0029 = await snapshot(url)
    await upgrade(url)
    await downgrade(url, "0029")  # no access recorded: back to 0029 exactly
    assert await snapshot(url) == at_0029
    await upgrade(url)
    event = (
        "INSERT INTO study_events (study_id, event_type, actor_type, actor_id) "
        "VALUES ($1, $2, $3, $4)"
    )
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        await connection.execute(event, study, "operator.document_accessed", "operator", user)
        with pytest.raises(asyncpg.CheckViolationError, match="actor_valid"):
            await connection.execute(event, study, "x", "support", user)
    finally:
        await connection.close()
    with pytest.raises(Exception, match="operator access records"):
        await downgrade(url, "0029")


async def test_0031_linked_accounts_table_and_an_exact_downgrade(empty_database_url: str) -> None:
    url = empty_database_url
    await upgrade(url, "0030")
    at_0030 = await snapshot(url)
    await upgrade(url, "0031")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        user = await connection.fetchval(
            "INSERT INTO users (firebase_uid, email) VALUES ('uid-a', 'a@example.test') "
            "RETURNING id"
        )
        link = (
            "INSERT INTO user_linked_accounts (firebase_uid, user_id, email, linked_by) "
            "VALUES ($1, $2, 'a@example.test', $3)"
        )
        await connection.execute(link, "uid-b", user, "sign_in")
        await connection.execute(link, "uid-c", user, "operator")
        with pytest.raises(asyncpg.CheckViolationError, match="linked_by_valid"):
            await connection.execute(link, "uid-d", user, "someone")
        with pytest.raises(asyncpg.UniqueViolationError):
            await connection.execute(link, "uid-b", user, "operator")
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await connection.execute(link, "uid-e", uuid.uuid4(), "operator")
        await connection.execute("DELETE FROM user_linked_accounts")
        await connection.execute("DELETE FROM users")
    finally:
        await connection.close()
    await downgrade(url, "0030")
    assert await snapshot(url) == at_0030


async def test_0032_signer_details_and_signature_columns_and_downgrade(
    empty_database_url: str,
) -> None:
    """``signer_details``: one row per user, a license number only with its state, the state a
    two-letter upper-case code, ``updated_at`` maintained. ``report_signatures`` gains two
    nullable columns; an existing signature keeps every value and reads NULL in both (the
    append-only trigger does not fire on ``ADD COLUMN``). Back to 0031 exactly."""
    url = empty_database_url
    await upgrade(url, "0031")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        study, _, user = await _photo(connection)
        await connection.execute(
            "INSERT INTO report_signatures (study_id, revision, signed_by, signed_at, engineer, "
            "statement_version, export_sha256, reviewed_sha256, pdf_uri, pdf_sha256, "
            "firm_profile_version, report_answers_version) "
            "VALUES ($1, 1, $2, now(), '{\"name\": \"A\"}', 1, $3, $3, 'gs://b/r.pdf', $3, 1, 1)",
            study,
            user,
            "a" * 64,
        )
    finally:
        await connection.close()
    at_0031 = await snapshot(url)
    await upgrade(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        kept = await connection.fetchrow("SELECT * FROM report_signatures")
        assert json.loads(kept["engineer"]) == {"name": "A"}
        assert kept["firm_profile_version"] == 1
        assert kept["signer_details_version"] is None and kept["letterhead"] is None
        assert await connection.fetchval("SELECT count(*) FROM signer_details") == 0
        insert = (
            "INSERT INTO signer_details (user_id, name, credentials, license_number, "
            "license_state) VALUES ($1, 'A. Engineer', 'PE', $2, $3)"
        )
        with pytest.raises(asyncpg.CheckViolationError, match="license_pair"):
            await connection.execute(insert, user, "123", None)
        with pytest.raises(asyncpg.CheckViolationError, match="license_pair"):
            await connection.execute(insert, user, None, "NY")
        with pytest.raises(asyncpg.CheckViolationError, match="license_state_code"):
            await connection.execute(insert, user, "123", "ny")
        await connection.execute(insert, user, "123", "NY")
        with pytest.raises(asyncpg.UniqueViolationError):  # one row per user
            await connection.execute(insert, user, None, None)
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await connection.execute(insert, uuid.uuid4(), None, None)
        with pytest.raises(asyncpg.CheckViolationError, match="version_positive"):
            await connection.execute("UPDATE signer_details SET version = 0")
        before = await connection.fetchval("SELECT updated_at FROM signer_details")
        await connection.execute("UPDATE signer_details SET version = 2")
        assert await connection.fetchval("SELECT updated_at FROM signer_details") >= before
        with pytest.raises(asyncpg.CheckViolationError, match="letterhead_is_object"):
            await connection.execute(
                "INSERT INTO report_signatures (study_id, revision, signed_by, signed_at, "
                "engineer, statement_version, export_sha256, reviewed_sha256, pdf_uri, "
                "pdf_sha256, letterhead) VALUES ($1, 2, $2, now(), '{}', 1, $3, $3, 'u', $3, "
                "'[1]')",
                study,
                user,
                "a" * 64,
            )
        await connection.execute("DELETE FROM signer_details")
    finally:
        await connection.close()
    await downgrade(url, "0031")
    assert await snapshot(url) == at_0031


async def test_0033_object_exclusion_constraints_and_a_downgrade_that_keeps_them(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0032")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        study, document, user = await _photo(connection)
        await connection.execute(
            "INSERT INTO photo_objects (study_id, document_id, revision, label, score, "
            "x1, y1, x2, y2, area, source) "
            "VALUES ($1, $2, 1, 'window', 0.9, 0.1, 0.1, 0.5, 0.5, 0.16, 'model')",
            study,
            document,
        )
    finally:
        await connection.close()
    at_0032 = await snapshot(url)
    await upgrade(url)
    await downgrade(url, "0032")  # nothing excluded: back to 0032 exactly
    assert await snapshot(url) == at_0032
    await upgrade(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        row = await connection.fetchrow(
            "SELECT id, excluded_at, excluded_by, exclusion_reason FROM photo_objects"
        )
        assert tuple(row)[1:] == (None, None, None)  # nothing backfilled
        exclude = (
            "UPDATE photo_objects SET counted = $2, excluded_at = $3, excluded_by = $4, "
            "exclusion_reason = $5 WHERE id = $1"
        )
        at = datetime.now(UTC)
        for counted, when, who, why, check in (
            (False, at, None, "a reflection", "excluded_by_whom"),
            (False, at, user, None, "exclusion_has_reason"),
            (False, None, None, "a reflection", "exclusion_has_reason"),
            (True, at, user, "a reflection", "excluded_not_counted"),
        ):
            with pytest.raises(asyncpg.CheckViolationError, match=check):
                await connection.execute(exclude, row["id"], counted, when, who, why)
        await connection.execute(exclude, row["id"], False, at, user, "a reflection")
    finally:
        await connection.close()
    with pytest.raises(Exception, match="marked Not counted"):
        await downgrade(url, "0032")


async def test_0034_backfills_every_study_and_downgrades_exactly(empty_database_url: str) -> None:
    url = empty_database_url
    await upgrade(url, "0033")
    at_0033 = await snapshot(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        study, _, _ = await _photo(connection)
        await connection.execute(
            "UPDATE studies SET property_name = 'Café Lofts', "
            'intake = \'{"zip": "93035", "state": "CA"}\' WHERE id = $1',
            study,
        )
        appraisal = await connection.fetchval(
            "INSERT INTO documents (study_id, kind, filename, content_type, bytes, sha256, "
            "gcs_uri) VALUES ($1, 'appraisal', 'a.pdf', 'application/pdf', 1, $2, 'gs://b/a') "
            "RETURNING id",
            study,
            "b" * 64,
        )
        extraction = await connection.fetchval(
            "INSERT INTO extractions (study_id, document_id, revision, method, raw) "
            "VALUES ($1, $2, 1, 'm', '{}') RETURNING id",
            study,
            appraisal,
        )
        field = (
            "INSERT INTO extraction_fields (extraction_id, study_id, section, field, value_text, "
            "source) VALUES ($1, $2, $3, $4, $5, 's')"
        )
        await connection.execute(
            field, extraction, study, "subject", "property_address", "4417 Quillon Ave"
        )
        await connection.execute(field, extraction, study, "improvements", "year_built", "1987")
        empty = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) "
            "SELECT org_id, created_by, 'Zephyrine' FROM studies WHERE id = $1 RETURNING id",
            study,
        )
    finally:
        await connection.close()

    await upgrade(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        rows = dict(await connection.fetch("SELECT study_id, document FROM study_search"))
        # Folded (lower case, no accents), one value per line; filler fields left out.
        assert rows == {study: "cafe lofts\n93035\nca\n4417 quillon ave", empty: "zephyrine"}
        assert "pg_trgm" in (await snapshot(url))["extensions"]
    finally:
        await connection.close()
    await downgrade(url, "0033")
    assert await snapshot(url) == at_0033  # the extensions it installed are gone too


async def test_0035_demo_requests_role_check_and_an_exact_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0034")
    at_0034 = await snapshot(url)
    await upgrade(url, "0035")
    connection = await asyncpg.connect(plain_dsn(url))
    insert = (
        "INSERT INTO demo_requests (name, email, company, role) "
        "VALUES ('Dana', 'dana@acme.example', 'Acme', $1) RETURNING seq, created_at, notified_at"
    )
    try:
        first = await connection.fetchrow(insert, "engineer")
        second = await connection.fetchrow(insert, "owner_partner")
        assert second["seq"] > first["seq"]  # generated, ordered
        assert first["created_at"] is not None and first["notified_at"] is None
        with pytest.raises(asyncpg.CheckViolationError, match="role_valid"):
            await connection.execute(
                insert.replace(" RETURNING seq, created_at, notified_at", ""), "ceo"
            )
        with pytest.raises(asyncpg.exceptions.GeneratedAlwaysError):
            await connection.execute(
                "INSERT INTO demo_requests (seq, name, email, company, role) "
                "VALUES (99, 'x', 'x@x.example', 'x', 'other')"
            )
        await connection.execute("DELETE FROM demo_requests")
    finally:
        await connection.close()
    await downgrade(url, "0034")
    assert await snapshot(url) == at_0034


async def test_0036_property_capture_rules_and_an_exact_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0035")
    at_0035 = await snapshot(url)
    await upgrade(url, "0036")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        assert await connection.fetchval("SELECT count(*) FROM capture_state") == 1
        with pytest.raises(asyncpg.CheckViolationError, match="single_row"):
            await connection.execute("INSERT INTO capture_state (id) VALUES (2)")
        org = await connection.fetchval("INSERT INTO orgs (name) VALUES ('Firm') RETURNING id")
        user = await connection.fetchval(
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u@x.example') RETURNING id"
        )
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'P') "
            "RETURNING id",
            org,
            user,
        )
        with pytest.raises(asyncpg.CheckViolationError, match="point_whole"):
            await connection.execute(
                "INSERT INTO property_pins (study_id, lat, source) VALUES ($1, 43.8, 'engineer')",
                study,
            )
        with pytest.raises(asyncpg.CheckViolationError, match="something_to_find"):
            await connection.execute(
                "INSERT INTO property_pins (study_id, source) VALUES ($1, 'engineer')", study
            )
        await connection.execute(
            "INSERT INTO property_pins (study_id, address, source) "
            "VALUES ($1, '1 Main', 'engineer')",
            study,
        )
        insert = (
            "INSERT INTO property_captures (study_id, pin_version, status) VALUES ($1, 1, $2) "
            "RETURNING id"
        )
        first = await connection.fetchval(insert, study, "running")
        with pytest.raises(asyncpg.UniqueViolationError, match="one_active"):
            await connection.fetchval(insert, study, "queued")
        await connection.fetchval(insert, study, "failed")  # an ended one is not active
        await connection.execute(
            "INSERT INTO capture_views (study_id, capture_id, pin_version, kind, label, lat, lon, "
            "ground_alt_m, range_m, fov_deg, heading_deg, tilt_deg, width, height, uri, sha256, "
            "bytes, source, captured_at) VALUES ($1, $2, 1, 'aerial', 'today', 41.6, -93.6, 250, "
            "150, 35, 0, 0, 1440, 900, 'gs://b/x.png', $3, 10, 's', now())",
            study,
            first,
            "0" * 64,
        )
        with pytest.raises(asyncpg.exceptions.RestrictViolationError):
            await connection.execute("UPDATE capture_views SET label = 'other'")
        await connection.execute(
            "INSERT INTO outbox (kind, payload) VALUES ('notification', '{}') "
        )
        outbox = await connection.fetchval("SELECT id FROM outbox LIMIT 1")
        await connection.execute(
            "INSERT INTO alerts (key, kind, outbox_id, payload) "
            "VALUES ('capture-blocked:1:x', 'capture_blocked', $1, '{}')",
            outbox,
        )
        for table in (
            "alerts",
            "outbox",
            "capture_views",
            "property_captures",
            "property_pins",
            "studies",
            "users",
            "orgs",
        ):
            await connection.execute(f"DELETE FROM {table}")
    finally:
        await connection.close()
    await downgrade(url, "0035")
    assert await snapshot(url) == at_0035


async def test_0037_capture_history_columns_and_an_exact_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0036")
    at_0036 = await snapshot(url)
    await upgrade(url, "0037")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        org = await connection.fetchval("INSERT INTO orgs (name) VALUES ('Firm') RETURNING id")
        user = await connection.fetchval(
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u@x.example') RETURNING id"
        )
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'P') "
            "RETURNING id",
            org,
            user,
        )
        await connection.execute(
            "INSERT INTO property_pins (study_id, address, source) "
            "VALUES ($1, '1 Main', 'engineer')",
            study,
        )
        capture = await connection.fetchval(
            "INSERT INTO property_captures (study_id, pin_version, status) "
            "VALUES ($1, 1, 'running') RETURNING id",
            study,
        )
        assert (
            await connection.fetchval("SELECT notes FROM property_captures WHERE id = $1", capture)
            == "[]"
        )
        insert = (
            "INSERT INTO capture_views (study_id, capture_id, pin_version, kind, label, lat, lon, "
            "ground_alt_m, range_m, fov_deg, heading_deg, tilt_deg, width, height, uri, sha256, "
            "bytes, source, captured_at, imagery_on, leaf, green_share, camera_lat, camera_lon) "
            "VALUES ($1, $2, 1, 'history', $3, 41.6, -93.6, 250, 165, 35, 0, 0, 1440, 900, "
            "'gs://b/x.png', $4, 10, 's', now(), '2021-03-12', $5, $6, $7, $8)"
        )
        await connection.execute(
            insert, study, capture, "history-2021-03-12", "0" * 64, "leaf-off", 0.17, None, None
        )
        with pytest.raises(asyncpg.CheckViolationError, match="leaf_valid"):
            await connection.execute(
                insert, study, capture, "a", "0" * 64, "bare", None, None, None
            )
        with pytest.raises(asyncpg.CheckViolationError, match="green_share_range"):
            await connection.execute(insert, study, capture, "b", "0" * 64, None, 1.5, None, None)
        with pytest.raises(asyncpg.CheckViolationError, match="camera_point_whole"):
            await connection.execute(insert, study, capture, "c", "0" * 64, None, None, 43.8, None)
        for table in ("capture_views", "property_captures", "property_pins", "studies", "users"):
            await connection.execute(f"DELETE FROM {table}")
        await connection.execute("DELETE FROM orgs")
    finally:
        await connection.close()
    await downgrade(url, "0036")
    assert await snapshot(url) == at_0036


async def test_0038_public_geo_rules_and_an_exact_downgrade(empty_database_url: str) -> None:
    url = empty_database_url
    await upgrade(url, "0037")
    at_0037 = await snapshot(url)
    await upgrade(url, "0038")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        org = await connection.fetchval("INSERT INTO orgs (name) VALUES ('Firm') RETURNING id")
        user = await connection.fetchval(
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u@x.example') RETURNING id"
        )
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'P') "
            "RETURNING id",
            org,
            user,
        )
        insert = (
            "INSERT INTO geo_gathers (study_id, pin_version, lat, lon, status) "
            "VALUES ($1, 1, 41.60, -93.60, $2) RETURNING id"
        )
        first = await connection.fetchval(insert, study, "running")
        with pytest.raises(asyncpg.UniqueViolationError, match="one_active"):
            await connection.fetchval(insert, study, "queued")
        await connection.fetchval(insert, study, "succeeded")
        with pytest.raises(asyncpg.CheckViolationError, match="status_valid"):
            await connection.fetchval(insert, study, "waiting")
        await connection.execute(
            "INSERT INTO geo_views (study_id, gather_id, source_id, kind, label, lat, lon, "
            "pixel_size_m, bbox, width, height, uri, content_type, sha256, bytes, credit, "
            "terms_class, terms_url, captured_at) VALUES ($1, $2, 's', 'current', 'c', 41.60, "
            "-93.60, 0.15, '[0, 0, 1, 1]', 10, 10, 'gs://b/x.jpg', 'image/jpeg', $3, 1, 'c', "
            "'public-domain', 'https://x', now())",
            study,
            first,
            "0" * 64,
        )
        with pytest.raises(asyncpg.exceptions.RestrictViolationError):
            await connection.execute("UPDATE geo_views SET label = 'other'")
        with pytest.raises(asyncpg.CheckViolationError, match="kind_valid"):
            await connection.execute(
                "INSERT INTO geo_views (study_id, gather_id, source_id, kind, label, lat, lon, "
                "pixel_size_m, bbox, width, height, uri, content_type, sha256, bytes, credit, "
                "terms_class, terms_url, captured_at) VALUES ($1, $2, 's', 'oblique', 'o', 0, 0, "
                "1, '[]', 1, 1, 'u', 't', $3, 1, 'c', 't', 'u', now())",
                study,
                first,
                "0" * 64,
            )
        await connection.execute(
            "INSERT INTO geo_incidents (code, source_id, first_seen_at, last_seen_at, "
            "last_gather_id) VALUES ('BASIS-GEO-005', 'a', now(), now(), $1)",
            first,
        )
        for table in ("geo_incidents", "geo_views", "geo_gathers", "studies", "users", "orgs"):
            await connection.execute(f"DELETE FROM {table}")
    finally:
        await connection.close()
    await downgrade(url, "0037")
    assert await snapshot(url) == at_0037


async def test_0039_study_renovations_checks_and_an_exact_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0038")
    at_0038 = await snapshot(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        await connection.execute(
            "INSERT INTO orgs (name) VALUES ('Acme'); "
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u1@example.test')"
        )
        org = await connection.fetchval("SELECT id FROM orgs LIMIT 1")
        user = await connection.fetchval("SELECT id FROM users LIMIT 1")
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'x') "
            "RETURNING id",
            org,
            user,
        )
    finally:
        await connection.close()
    await upgrade(url, "0039")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        row = await connection.fetchrow(
            "SELECT renovations, renovations_version FROM studies WHERE id = $1", study
        )
        assert (row["renovations"], row["renovations_version"]) == (None, 0)  # not backfilled
        await connection.execute(
            "UPDATE studies SET renovations = '{\"projects\": []}', renovations_version = 1"
        )
        with pytest.raises(asyncpg.CheckViolationError, match="renovations_is_object"):
            await connection.execute("UPDATE studies SET renovations = '[]'")
        with pytest.raises(asyncpg.CheckViolationError, match="renovations_version_not_negative"):
            await connection.execute("UPDATE studies SET renovations_version = -1")
        await connection.execute("DELETE FROM studies")
        await connection.execute("DELETE FROM users")
        await connection.execute("DELETE FROM orgs")
    finally:
        await connection.close()
    await downgrade(url, "0038")
    assert await snapshot(url) == at_0038


async def test_0040_document_camera_checks_and_an_exact_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0039")
    at_0039 = await snapshot(url)
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        await connection.execute(
            "INSERT INTO orgs (name) VALUES ('Acme'); "
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u1@example.test')"
        )
        org = await connection.fetchval("SELECT id FROM orgs LIMIT 1")
        user = await connection.fetchval("SELECT id FROM users LIMIT 1")
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'x') "
            "RETURNING id",
            org,
            user,
        )
        document = await connection.fetchval(
            "INSERT INTO documents (study_id, kind, filename, content_type, bytes, sha256, "
            "gcs_uri) VALUES ($1, 'photo', 'a.jpg', 'image/jpeg', 10, $2, 'gs://b/a.jpg') "
            "RETURNING id",
            study,
            "a" * 64,
        )
    finally:
        await connection.close()
    await upgrade(url, "0040")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        row = await connection.fetchrow(
            "SELECT focal_length_mm, focal_length_35mm, camera_model FROM documents WHERE id = $1",
            document,
        )
        assert tuple(row) == (None, None, None)  # not backfilled
        await connection.execute(
            "UPDATE documents SET focal_length_mm = 3.7, focal_length_35mm = 28, "
            "camera_model = 'samsung SM-J727U'"
        )
        for column, bad, check in (
            ("focal_length_mm", "0", "focal_length_mm_range"),
            ("focal_length_mm", "2000.5", "focal_length_mm_range"),
            ("focal_length_35mm", "-1", "focal_length_35mm_range"),
            ("focal_length_35mm", "5001", "focal_length_35mm_range"),
            ("camera_model", "''", "camera_model_length"),
            ("camera_model", "repeat('x', 101)", "camera_model_length"),
        ):
            with pytest.raises(asyncpg.CheckViolationError, match=check):
                await connection.execute(f"UPDATE documents SET {column} = {bad}")
        await connection.execute(
            "UPDATE documents SET focal_length_mm = 2000, focal_length_35mm = 5000, "
            "camera_model = repeat('x', 100)"
        )
        for table in ("documents", "studies", "users", "orgs"):
            await connection.execute(f"DELETE FROM {table}")
    finally:
        await connection.close()
    await downgrade(url, "0039")
    assert await snapshot(url) == at_0039


async def test_0041_saved_street_views_checks_and_an_exact_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0040")
    at_0040 = await snapshot(url)
    await upgrade(url, "0041")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        await connection.execute(
            "INSERT INTO orgs (name) VALUES ('Acme'); "
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u1@example.test')"
        )
        org = await connection.fetchval("SELECT id FROM orgs LIMIT 1")
        user = await connection.fetchval("SELECT id FROM users LIMIT 1")
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'x') "
            "RETURNING id",
            org,
            user,
        )
        insert = (
            "INSERT INTO saved_street_views (study_id, pano_id, heading_deg, pitch_deg, zoom, "
            "note, saved_by) VALUES ($1, {pano}, {heading}, {pitch}, {zoom}, {note}, $2)"
        )
        good = {"pano": "'p'", "heading": "0", "pitch": "-90", "zoom": "0", "note": "NULL"}
        await connection.execute(insert.format(**good), study, user)
        edge = {"pano": "repeat('p', 200)", "heading": "359.99", "pitch": "90", "zoom": "5"}
        await connection.execute(insert.format(**{**good, **edge, "note": "'n'"}), study, user)
        for field, bad, check in (
            ("pano", "''", "pano_id_length"),
            ("pano", "repeat('p', 201)", "pano_id_length"),
            ("heading", "360", "heading_range"),
            ("heading", "-0.01", "heading_range"),
            ("pitch", "90.01", "pitch_range"),
            ("zoom", "-1", "zoom_range"),
            ("zoom", "5.01", "zoom_range"),
            ("note", "''", "note_length"),
            ("note", "repeat('n', 301)", "note_length"),
        ):
            with pytest.raises(asyncpg.CheckViolationError, match=check):
                await connection.execute(insert.format(**{**good, field: bad}), study, user)
        with pytest.raises(asyncpg.exceptions.RestrictViolationError):
            await connection.execute("UPDATE saved_street_views SET zoom = 1")
        await connection.execute("DELETE FROM saved_street_views")  # removal is a delete
        for table in ("studies", "users", "orgs"):
            await connection.execute(f"DELETE FROM {table}")
    finally:
        await connection.close()
    await downgrade(url, "0040")
    assert await snapshot(url) == at_0040


async def test_0042_street_view_label_check_and_an_exact_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0041")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        await connection.execute(
            "INSERT INTO orgs (name) VALUES ('Acme'); "
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u1@example.test')"
        )
        org = await connection.fetchval("SELECT id FROM orgs LIMIT 1")
        user = await connection.fetchval("SELECT id FROM users LIMIT 1")
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'x') "
            "RETURNING id",
            org,
            user,
        )
        # A view saved before the migration.
        await connection.execute(
            "INSERT INTO saved_street_views (study_id, pano_id, heading_deg, pitch_deg, zoom, "
            "saved_by) VALUES ($1, 'p', 0, 0, 1, $2)",
            study,
            user,
        )
    finally:
        await connection.close()
    at_0041 = await snapshot(url)
    await upgrade(url, "0042")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        # Nothing is backfilled: the earlier view has no label.
        assert await connection.fetchval("SELECT label FROM saved_street_views") is None
        insert = (
            "INSERT INTO saved_street_views (study_id, pano_id, heading_deg, pitch_deg, zoom, "
            "label, saved_by) VALUES ($1, 'p', 0, 0, 1, {label}, $2)"
        )
        for good in ("NULL", "'driveway'", "repeat('l', 200)"):
            await connection.execute(insert.format(label=good), study, user)
        for bad in ("''", "repeat('l', 201)"):
            with pytest.raises(asyncpg.CheckViolationError, match="label_length"):
                await connection.execute(insert.format(label=bad), study, user)
        # A label is set when the view is saved and never changed.
        with pytest.raises(asyncpg.exceptions.RestrictViolationError):
            await connection.execute("UPDATE saved_street_views SET label = 'fence'")
        await connection.execute("DELETE FROM saved_street_views WHERE label IS NOT NULL")
        await connection.execute(
            "DELETE FROM saved_street_views WHERE id NOT IN "
            "(SELECT id FROM saved_street_views ORDER BY created_at LIMIT 1)"
        )
    finally:
        await connection.close()
    await downgrade(url, "0041")
    assert await snapshot(url) == at_0041
    # The snapshot does not list columns or checks: look for both.
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        assert not await connection.fetchval(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'saved_street_views' AND column_name = 'label'"
        )
        assert not await connection.fetchval(
            "SELECT count(*) FROM pg_constraint WHERE conname = $1",
            "ck_saved_street_views_label_length",
        )
        assert await connection.fetchval("SELECT count(*) FROM saved_street_views") == 1
    finally:
        await connection.close()


async def test_0043_pin_placement_check_and_an_exact_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0042")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        await connection.execute(
            "INSERT INTO orgs (name) VALUES ('Acme'); "
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u1@example.test')"
        )
        org = await connection.fetchval("SELECT id FROM orgs LIMIT 1")
        user = await connection.fetchval("SELECT id FROM users LIMIT 1")
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'x') "
            "RETURNING id",
            org,
            user,
        )
        # A pin placed before the migration.
        await connection.execute(
            "INSERT INTO property_pins (study_id, address, lat, lon, source) "
            "VALUES ($1, '1 Main St', 35.0, -80.0, 'search')",
            study,
        )
    finally:
        await connection.close()
    at_0042 = await snapshot(url)
    await upgrade(url, "0043")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        # Nothing is backfilled: the earlier pin was never checked.
        assert await connection.fetchval("SELECT placement_check FROM property_pins") is None
        await connection.execute(
            'UPDATE property_pins SET placement_check = \'{"status": "moved"}\'::jsonb'
        )
        assert (
            await connection.fetchval("SELECT placement_check->>'status' FROM property_pins")
            == "moved"
        )
    finally:
        await connection.close()
    await downgrade(url, "0042")
    assert await snapshot(url) == at_0042
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        assert not await connection.fetchval(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'property_pins' AND column_name = 'placement_check'"
        )
        assert await connection.fetchval("SELECT count(*) FROM property_pins") == 1
    finally:
        await connection.close()


async def test_0044_trace_ids_backfill_each_row_with_its_own_firm_and_an_exact_downgrade(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0043")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        user = await connection.fetchval(
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u1@example.test') RETURNING id"
        )
        firms, studies = [], []
        for name in ("Acme", "Bolt"):
            org = await connection.fetchval(
                "INSERT INTO orgs (name) VALUES ($1) RETURNING id", name
            )
            study = await connection.fetchval(
                "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'x') "
                "RETURNING id",
                org,
                user,
            )
            firms.append(org)
            studies.append(study)
            # Rows written before the migration: two events and a call a study.
            for event_type in ("study.created", "entity.corrected"):
                await connection.execute(
                    "INSERT INTO study_events (study_id, event_type, actor_type) "
                    "VALUES ($1, $2, 'system')",
                    study,
                    event_type,
                )
            await connection.execute(
                "INSERT INTO llm_calls (study_id, provider, model, input_tokens, output_tokens, "
                "cost_usd) VALUES ($1, 'p', 'm', 1, 1, 0.01)",
                study,
            )
        other_rows = await connection.fetch("SELECT * FROM studies ORDER BY id")
    finally:
        await connection.close()
    at_0043 = await snapshot(url)
    await upgrade(url, "0044")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        # Every old row has its own study's firm, and nothing else changed.
        for table in ("study_events", "llm_calls"):
            pairs = await connection.fetch(
                f"SELECT t.org_id, s.org_id AS study_org FROM {table} t "
                "JOIN studies s ON s.id = t.study_id"
            )
            assert len(pairs) == (4 if table == "study_events" else 2)
            assert all(row["org_id"] == row["study_org"] for row in pairs)
            assert {row["org_id"] for row in pairs} == set(firms)
        assert await connection.fetch("SELECT * FROM studies ORDER BY id") == other_rows
        # The old calls name no request and no user: nothing to fill them from.
        assert (
            await connection.fetchval(
                "SELECT count(*) FROM llm_calls WHERE api_request_id IS NULL AND user_id IS NULL"
            )
            == 2
        )
        # A row written now gets its study's firm from the database.
        org = await connection.fetchval(
            "INSERT INTO study_events (study_id, event_type, actor_type) "
            "VALUES ($1, 'x.y', 'system') RETURNING org_id",
            studies[1],
        )
        assert org == firms[1]
        org = await connection.fetchval(
            "INSERT INTO llm_calls (study_id, provider, model, input_tokens, output_tokens, "
            "cost_usd, api_request_id, user_id) VALUES ($1, 'p', 'm', 1, 1, 0.01, 'req-1', $2) "
            "RETURNING org_id",
            studies[0],
            user,
        )
        assert org == firms[0]
        # A row that names another firm is refused.
        for table, columns, values in (
            ("study_events", "study_id, org_id, event_type, actor_type", "$1, $2, 'x', 'system'"),
            (
                "llm_calls",
                "study_id, org_id, provider, model, input_tokens, output_tokens, cost_usd",
                "$1, $2, 'p', 'm', 1, 1, 0.01",
            ),
        ):
            with pytest.raises(asyncpg.ForeignKeyViolationError):
                await connection.execute(
                    f"INSERT INTO {table} ({columns}) VALUES ({values})", studies[0], firms[1]
                )
        # A study cannot move to another firm while it has history.
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await connection.execute(
                "UPDATE studies SET org_id = $1 WHERE id = $2", firms[1], studies[0]
            )
        # The timeline is still append-only after the backfill.
        with pytest.raises(asyncpg.RestrictViolationError):
            await connection.execute("UPDATE study_events SET org_id = org_id")
        # A user that does not exist is refused on a call.
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await connection.execute(
                "INSERT INTO llm_calls (study_id, provider, model, input_tokens, output_tokens, "
                "cost_usd, user_id) VALUES ($1, 'p', 'm', 1, 1, 0.01, $2)",
                studies[0],
                uuid.uuid4(),
            )
        await connection.execute(
            "ALTER TABLE study_events DISABLE TRIGGER study_events_append_only; "
            "DELETE FROM study_events WHERE event_type = 'x.y'; "
            "ALTER TABLE study_events ENABLE TRIGGER study_events_append_only; "
            "DELETE FROM llm_calls WHERE api_request_id = 'req-1'"
        )
    finally:
        await connection.close()
    await downgrade(url, "0043")
    assert await snapshot(url) == at_0043
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        assert await connection.fetchval("SELECT count(*) FROM study_events") == 4
        assert await connection.fetchval("SELECT count(*) FROM llm_calls") == 2
    finally:
        await connection.close()


async def test_0045_llm_call_attempts_leaves_old_rows_alone_holds_the_rules_and_downgrades(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0044")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        user = await connection.fetchval(
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u1@example.test') RETURNING id"
        )
        org = await connection.fetchval("INSERT INTO orgs (name) VALUES ('Acme') RETURNING id")
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'x') "
            "RETURNING id",
            org,
            user,
        )
        for status, cost in (("ok", "0.01"), ("error", "0.002")):
            await connection.execute(
                "INSERT INTO llm_calls (study_id, provider, model, input_tokens, output_tokens, "
                "cost_usd, status) VALUES ($1, 'p', 'm', 1, 1, $2::numeric, $3)",
                study,
                cost,
                status,
            )
        before = await connection.fetch("SELECT * FROM llm_calls ORDER BY id")
    finally:
        await connection.close()
    at_0044 = await snapshot(url)
    await upgrade(url, "0045")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        after = await connection.fetch("SELECT * FROM llm_calls ORDER BY id")
        new = ("logical_call_id", "call_attempt", "followed_by", "error_kind", "http_status")
        for old_row, row in zip(before, after, strict=True):
            assert {k: row[k] for k in old_row.keys()} == dict(old_row)  # nothing else moved
            assert all(row[k] is None for k in new) and row["developer_only"] is False
        insert = (
            "INSERT INTO llm_calls (study_id, provider, model, input_tokens, output_tokens, "
            "cost_usd, status, logical_call_id, call_attempt, followed_by, error_kind, "
            "http_status, developer_only) VALUES ($1, 'p', 'm', 0, 0, $2::numeric, $3, $4, $5, "
            "$6, $7, $8, $9)"
        )
        call = uuid.uuid4()
        # One retried attempt, a cancelled one and the answer: accepted.
        await connection.execute(
            insert, study, "0", "error", call, 1, "retry", "rate_limited", 429, True
        )
        await connection.execute(
            insert, study, "0", "cancelled", call, 2, None, "cancelled", None, True
        )
        await connection.execute(
            insert, study, "0.01", "ok", uuid.uuid4(), 1, None, None, None, False
        )
        refused = (
            ("0.01", "error", call, 3, None, "timeout", None, True),  # a developer row with a cost
            ("0", "ok", call, 3, None, None, None, True),  # a developer row that answered
            ("0", "error", call, 0, None, "timeout", None, True),  # attempt 0
            ("0", "error", None, 1, None, "timeout", None, True),  # an attempt with no call
            ("0", "error", call, None, None, "timeout", None, True),  # a call with no attempt
            ("0", "error", call, 3, "again", "timeout", None, True),  # an unknown followed_by
            ("0", "unknown", call, 3, None, "timeout", None, True),  # an unknown status
        )
        for values in refused:
            with pytest.raises(asyncpg.CheckViolationError):
                await connection.execute(insert, study, *values)
    finally:
        await connection.close()
    await downgrade(url, "0044")
    assert await snapshot(url) == at_0044
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        statuses = await connection.fetch("SELECT status, count(*) FROM llm_calls GROUP BY status")
        assert dict((r["status"], r["count"]) for r in statuses) == {"ok": 2, "error": 3}
        assert await connection.fetchval("SELECT sum(cost_usd) FROM llm_calls") == Decimal("0.022")
    finally:
        await connection.close()


async def test_0046_step_pictures_keeps_what_each_row_says_and_downgrades_exactly(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0045")
    at_0045 = await snapshot(url)
    await upgrade(url, "0046")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        user = await connection.fetchval(
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u1@example.test') RETURNING id"
        )
        org = await connection.fetchval("INSERT INTO orgs (name) VALUES ('Acme') RETURNING id")
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'x') "
            "RETURNING id",
            org,
            user,
        )
        insert = (
            "INSERT INTO step_pictures (study_id, source, step, label, status, uri, sha256, "
            "bytes, code) VALUES ($1, $2, 'all dots', '03-all-dots', $3, $4, $5, $6, $7) "
            "RETURNING id"
        )
        sha = "a" * 64
        saved = await connection.fetchval(
            insert, study, "lidar", "saved", "gs://b/studies/x/p.jpg", sha, 10, None
        )
        await connection.fetchval(
            insert, study, "capture", "missing", None, None, None, "BASIS-PICTURE-003"
        )
        refused = (
            ("lidar", "saved", None, sha, 10, None),  # saved without its file
            ("lidar", "saved", "gs://b/p.jpg", None, 10, None),  # saved without its hash
            ("lidar", "missing", "gs://b/p.jpg", sha, 10, "c"),  # missing with a file
            ("lidar", "missing", None, None, None, None),  # missing without a code
            ("satellite", "saved", "gs://b/p.jpg", sha, 10, None),  # not a source
            ("lidar", "drawn", "gs://b/p.jpg", sha, 10, None),  # not a status
            ("lidar", "saved", "gs://b/p.jpg", sha, -1, None),  # negative size
        )
        for source, status, uri, digest, size, code in refused:
            with pytest.raises(asyncpg.CheckViolationError):
                await connection.fetchval(insert, study, source, status, uri, digest, size, code)
        with pytest.raises(asyncpg.RestrictViolationError):
            await connection.execute(
                "UPDATE step_pictures SET label = 'changed' WHERE id = $1", saved
            )
        assert await connection.fetchval("SELECT count(*) FROM step_pictures") == 2
    finally:
        await connection.close()
    await downgrade(url, "0045")
    assert await snapshot(url) == at_0045


async def test_0047_capture_surface_is_null_before_an_object_after_and_downgrades_exactly(
    empty_database_url: str,
) -> None:
    url = empty_database_url
    await upgrade(url, "0046")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        user = await connection.fetchval(
            "INSERT INTO users (firebase_uid, email) VALUES ('u1', 'u1@example.test') RETURNING id"
        )
        org = await connection.fetchval("INSERT INTO orgs (name) VALUES ('Acme') RETURNING id")
        study = await connection.fetchval(
            "INSERT INTO studies (org_id, created_by, property_name) VALUES ($1, $2, 'x') "
            "RETURNING id",
            org,
            user,
        )
        before = await connection.fetchval(
            "INSERT INTO property_captures (study_id, status, pin_version) "
            "VALUES ($1, 'succeeded', 1) RETURNING id",
            study,
        )
    finally:
        await connection.close()
    at_0046 = await snapshot(url)
    await upgrade(url, "0047")
    connection = await asyncpg.connect(plain_dsn(url))
    try:
        assert (
            await connection.fetchval("SELECT surface FROM property_captures WHERE id = $1", before)
            is None
        )
        record = {"readings": [[0, 0, 316.0], [1, 0, None]], "step_m": 0.6}
        await connection.execute(
            "UPDATE property_captures SET surface = $2::jsonb WHERE id = $1",
            before,
            json.dumps(record),
        )
        stored = await connection.fetchval(
            "SELECT surface FROM property_captures WHERE id = $1", before
        )
        assert json.loads(stored) == record
        for bad in ("[1, 2]", "3", '"text"'):
            with pytest.raises(asyncpg.CheckViolationError):
                await connection.execute(
                    "UPDATE property_captures SET surface = $2::jsonb WHERE id = $1", before, bad
                )
        await connection.execute(
            "UPDATE property_captures SET surface = NULL WHERE id = $1", before
        )
    finally:
        await connection.close()
    await downgrade(url, "0046")
    assert await snapshot(url) == at_0046
