"""SQLAlchemy 2.0 declarative models for every table in S1_SPEC §2.

Conventions (S1_SPEC §1) and how they are enforced here:

* Primary keys are ``UUID DEFAULT gen_random_uuid()`` (server side), except the natural
  keys the spec names (``org_members``, ``document_pages``, ``photo_rooms``,
  ``classification_cache`` (``(org_id, key)`` since migration ``0014``),
  ``idempotency_keys``).
* Every table has ``created_at TIMESTAMPTZ NOT NULL DEFAULT now()``. Mutable tables
  (``studies``, ``activity_results``, ``classification_cache``) also have ``updated_at``,
  maintained by the ``set_updated_at()`` trigger.
* Tenancy: every study-scoped child carries ``study_id NOT NULL`` and a composite foreign
  key ``(study_id, <parent>_id) -> <parent> (study_id, id)``, backed by
  ``UNIQUE (study_id, id)`` on the parent. A row therefore cannot reference a parent in
  another study. ``study_id`` is NOT NULL everywhere because a NULL in a composite key
  disables the check (``MATCH SIMPLE``).
* Constraint names follow ``ix_``/``uq_``/``fk_``/``ck_``/``pk_`` via the metadata naming
  convention, so Alembic autogenerate and the hand-written migration agree.

Database-side behavior that is not expressible as SQLAlchemy metadata lives in migration
``0001_initial`` as SQL and is listed here so readers of the models know it exists:

* ``set_updated_at()``: ``BEFORE UPDATE`` row trigger on ``studies``,
  ``activity_results`` and ``classification_cache`` that sets ``updated_at = now()``.
* ``forbid_mutation()``: ``BEFORE UPDATE OR DELETE`` row trigger on ``reviews`` and
  ``corrections`` that raises SQLSTATE ``23001`` (restrict_violation, surfaced by
  SQLAlchemy as ``IntegrityError``) with the message ``<table> rows are append-only``.
  Review decisions and corrections are an audit trail and are never edited.
* ``forbid_firebase_uid_change()``: ``BEFORE UPDATE OF firebase_uid`` trigger on
  ``users`` that raises the same SQLSTATE when ``firebase_uid`` would change
  (BUILD_PLAN §6.5 "userId cannot change").
* ``CREATE EXTENSION IF NOT EXISTS vector`` (pgvector) for ``chunks.embedding``.

From migration ``0003_chunks_hnsw``:

* ``forbid_published_corpus_write()``: ``BEFORE INSERT OR UPDATE`` row trigger on
  ``chunks`` and ``evidence_tables`` that raises SQLSTATE ``23001`` when the row's corpus
  version is published, and ``forbid_published_version_update()`` on ``corpus_versions``
  once ``published_at`` is set. A published corpus version is immutable, so a stored
  citation (a chunk id) always means the same text.

From migration ``0044_trace_ids`` (EVAL_REPORT 166):

* ``org_id_from_study()``: ``BEFORE INSERT`` row trigger on ``study_events`` and
  ``llm_calls`` (:data:`ORG_FROM_STUDY_TABLES`) that sets ``org_id`` to the study's firm when
  the insert leaves it NULL. A row that names a firm must name its study's: the composite
  foreign key ``(study_id, org_id) -> studies (id, org_id)`` refuses any other.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CHAR,
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Double,
    FetchedValue,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncAttrs
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from basis.db.enums import (
    Bucket,
    ClassificationMethod,
    Decision,
    DocumentKind,
    OutboxStatus,
    Stage,
    StudyStatus,
)
from basis.domain.intake import StudyIntake
from basis.domain.renovations import StudyRenovations
from basis.report.inputs import FirmProfile, SignerDetails, StudyAnswers

EMBEDDING_DIM: Final = 384

NAMING_CONVENTION: Final[dict[str, str]] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Tables with an ``updated_at`` column maintained by the set_updated_at() trigger.
UPDATED_AT_TABLES: Final = (
    "studies",
    "activity_results",
    "classification_cache",
    "firm_profiles",
    "review_drafts",
    "client_error_issues",
    "signer_details",
    "property_pins",
    "property_captures",
    "capture_state",
    "capture_incidents",
    "geo_gathers",
    "geo_incidents",
)
# Tables whose rows can never be updated or deleted (forbid_mutation() trigger).
APPEND_ONLY_TABLES: Final = (
    "reviews",
    "corrections",
    "study_events",
    "cost_indices",
    "cost_index_runs",
    "org_events",
)
# Tables whose rows are never updated once written (forbid_mutation() on UPDATE only;
# migration 0018): a priced row's takeoff and cost, so the recorded trail cannot change.
# ``client_errors`` (migration 0028) is a record of what a user saw: never edited, deleted
# only by the client-error retention purge.
NO_UPDATE_TABLES: Final = (
    "takeoffs",
    "cost_estimates",
    "report_signatures",
    "client_errors",
    "capture_views",
    "geo_views",
    "geo_parcels",
    "saved_street_views",
    "step_pictures",
)
# Tables whose ``org_id`` the org_id_from_study() trigger fills from the study (migration 0044).
ORG_FROM_STUDY_TABLES: Final = ("study_events", "llm_calls")
# Tables whose rows cannot be inserted or updated once their corpus version is published.
PUBLISHED_IMMUTABLE_TABLES: Final = ("chunks", "evidence_tables")


def _enum_values(enum_cls: type[Any]) -> list[str]:
    return [member.value for member in enum_cls]


def _pg_enum(enum_cls: type[Any], name: str) -> ENUM:
    """A native PostgreSQL enum whose labels are the members' values (not their names)."""
    return ENUM(
        enum_cls,
        name=name,
        values_callable=_enum_values,
        validate_strings=True,
        create_type=False,  # created explicitly by the migration
    )


STUDY_STATUS_ENUM: Final = _pg_enum(StudyStatus, "study_status")
STAGE_ENUM: Final = _pg_enum(Stage, "stage")
DOCUMENT_KIND_ENUM: Final = _pg_enum(DocumentKind, "document_kind")
DECISION_ENUM: Final = _pg_enum(Decision, "decision")
CLASSIFICATION_METHOD_ENUM: Final = _pg_enum(ClassificationMethod, "classification_method")
BUCKET_ENUM: Final = _pg_enum(Bucket, "bucket")
OUTBOX_STATUS_ENUM: Final = _pg_enum(OutboxStatus, "outbox_status")  # migration 0002

PG_ENUMS: Final = (
    STUDY_STATUS_ENUM,
    STAGE_ENUM,
    DOCUMENT_KIND_ENUM,
    DECISION_ENUM,
    CLASSIFICATION_METHOD_ENUM,
    BUCKET_ENUM,
    OUTBOX_STATUS_ENUM,
)

# Python None is stored as SQL NULL, never as the JSON literal 'null', so NOT NULL on a
# JSONB column really rejects a missing document.
JSON_DOC: Final = JSONB(none_as_null=True)
MONEY: Final = Numeric(14, 2)
QUANTITY: Final = Numeric(14, 4)
TIMESTAMPTZ: Final = DateTime(timezone=True)

NOW: Final = text("now()")
GEN_UUID: Final = text("gen_random_uuid()")
FALSE: Final = text("false")
ZERO: Final = text("0")


class IntakeDocument(TypeDecorator[StudyIntake]):
    """``studies.intake`` (migration ``0011_study_intake``): the validated intake as one JSONB
    document, read back as :class:`basis.domain.intake.StudyIntake` so callers write
    ``study.intake.placed_in_service_date``. NULL is "no intake yet"."""

    impl = JSON_DOC
    cache_ok = True

    def process_bind_param(self, value: StudyIntake | None, dialect: Dialect) -> Any:
        return None if value is None else value.model_dump(mode="json")

    def process_result_value(self, value: Any, dialect: Dialect) -> StudyIntake | None:
        return None if value is None else StudyIntake.model_validate(value)


class ReportAnswersDocument(TypeDecorator[StudyAnswers]):
    """``studies.report_answers`` (migration ``0020_report_signing``): the study's answers
    for the report (taxpayer, photographs, interviews, prior depreciation) as one JSONB
    document, read back as :class:`basis.report.inputs.StudyAnswers`. NULL is "none yet"."""

    impl = JSON_DOC
    cache_ok = True

    def process_bind_param(self, value: StudyAnswers | None, dialect: Dialect) -> Any:
        return None if value is None else value.model_dump(mode="json")

    def process_result_value(self, value: Any, dialect: Dialect) -> StudyAnswers | None:
        return None if value is None else StudyAnswers.model_validate(value)


class RenovationsDocument(TypeDecorator[StudyRenovations]):
    """``studies.renovations`` (migration ``0039_study_renovations``): the study's renovation
    projects as one JSONB document, read back as
    :class:`basis.domain.renovations.StudyRenovations`. NULL is "none"."""

    impl = JSON_DOC
    cache_ok = True

    def process_bind_param(self, value: StudyRenovations | None, dialect: Dialect) -> Any:
        return None if value is None else value.model_dump(mode="json")

    def process_result_value(self, value: Any, dialect: Dialect) -> StudyRenovations | None:
        return None if value is None else StudyRenovations.model_validate(value)


class FirmProfileDocument(TypeDecorator[FirmProfile]):
    """``firm_profiles.profile``: :class:`basis.report.inputs.FirmProfile` as JSONB (the
    logo as base64)."""

    impl = JSON_DOC
    cache_ok = True

    def process_bind_param(self, value: FirmProfile | None, dialect: Dialect) -> Any:
        return None if value is None else value.model_dump(mode="json")

    def process_result_value(self, value: Any, dialect: Dialect) -> FirmProfile | None:
        return None if value is None else FirmProfile.model_validate(value)


def _confidence_check(column: str) -> CheckConstraint:
    return CheckConstraint(f"{column} BETWEEN 0 AND 1", name=f"{column}_range")


class Base(AsyncAttrs, DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {
        uuid.UUID: PG_UUID(as_uuid=True),
        datetime: TIMESTAMPTZ,
        date: Date,
        str: Text,
        int: Integer,
        bool: Boolean,
        dict[str, Any]: JSON_DOC,
    }


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, server_default=GEN_UUID)


def _created_at() -> Mapped[datetime]:
    return mapped_column(server_default=NOW)


def _updated_at() -> Mapped[datetime]:
    return mapped_column(server_default=NOW)


# --------------------------------------------------------------------- identity, tenancy


class Org(Base):
    __tablename__ = "orgs"
    __table_args__ = (
        CheckConstraint(
            "retention_days IS NULL OR retention_days >= 1", name="retention_days_positive"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str]
    # The firm's retention rule for client data (migration ``0026_retention_alerts``,
    # docs/api/RETENTION_AND_ALERTS.md): NULL keeps everything; a number of days after
    # which a completed or archived study's uploaded files are purged (``basis.retention``).
    retention_days: Mapped[int | None]
    created_at: Mapped[datetime] = _created_at()


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _uuid_pk()
    firebase_uid: Mapped[str] = mapped_column(unique=True)
    email: Mapped[str | None]
    display_name: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()
    last_seen_at: Mapped[datetime | None]


class UserLinkedAccount(Base):
    """Another sign-in account (Firebase uid) of an existing user (migration
    ``0031_user_linked_accounts``): the same person back with a new uid keeps their firms.
    ``users.firebase_uid`` itself never changes. ``linked_by`` is ``sign_in`` (automatic,
    ``AUTH_LINK_VERIFIED_EMAIL``) or ``operator`` (``basis.admin link-account``)."""

    __tablename__ = "user_linked_accounts"
    __table_args__ = (
        CheckConstraint("linked_by IN ('sign_in', 'operator')", name="linked_by_valid"),
        Index(None, "user_id"),
    )

    firebase_uid: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    # The address the link was made for (normalized), kept for the record.
    email: Mapped[str | None]
    linked_by: Mapped[str]
    created_at: Mapped[datetime] = _created_at()


class OrgMember(Base):
    __tablename__ = "org_members"
    __table_args__ = (
        PrimaryKeyConstraint("org_id", "user_id"),
        CheckConstraint("role IN ('owner', 'engineer', 'viewer')", name="role_valid"),
        # The PK serves lookups by org; "which orgs is this user in" needs its own index.
        Index(None, "user_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orgs.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    role: Mapped[str]
    created_at: Mapped[datetime] = _created_at()


# The open (unanswered) invitations: at most one per firm and email. An expired invitation
# is still open here (an index predicate cannot use now()); re-inviting closes it first.
INVITATION_OPEN: Final = "accepted_at IS NULL AND declined_at IS NULL AND revoked_at IS NULL"


class Invitation(Base):
    """An invitation to join a firm (migration ``0007_invitations``).

    Bound to an email, not a link: the invitee sees it after signing in with that verified
    email (``GET /v1/me``) and accepts it in the app. ``email`` is stored normalized
    (trimmed, lower case). Each outcome records when and by whom (a revocation by the CLI
    has no ``revoked_by``); at most one outcome is set. The status (pending, accepted,
    declined, revoked, expired) is derived (``basis.db.repositories.invitation``).
    ``created_by`` is NULL for invitations issued by the operator CLI
    (``python -m basis.admin``). The email columns record the invitation email's delivery
    (``emailed_at``, ``email_error``); the status it reports is derived
    (``basis.db.repositories.invitation.email_delivery``).
    """

    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'engineer', 'viewer')", name="role_valid"),
        CheckConstraint("email = lower(btrim(email)) AND email <> ''", name="email_normalized"),
        CheckConstraint("expires_at > created_at", name="expires_after_created"),
        CheckConstraint("(accepted_at IS NULL) = (accepted_by IS NULL)", name="accepted_by_whom"),
        CheckConstraint("(declined_at IS NULL) = (declined_by IS NULL)", name="declined_by_whom"),
        # NULL revoked_by on a revoked row: closed by the operator CLI (re-inviting).
        CheckConstraint("revoked_by IS NULL OR revoked_at IS NOT NULL", name="revoked_by_whom"),
        CheckConstraint(
            "num_nonnulls(accepted_at, declined_at, revoked_at) <= 1", name="one_outcome"
        ),
        Index(
            "uq_invitations_org_id_email_open",
            "org_id",
            "email",
            unique=True,
            postgresql_where=text(INVITATION_OPEN),
        ),
        # GET /v1/me looks invitations up by the caller's email.
        Index(None, "email"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orgs.id"))
    email: Mapped[str]
    role: Mapped[str]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime]
    accepted_at: Mapped[datetime | None]
    accepted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    declined_at: Mapped[datetime | None]
    declined_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    revoked_at: Mapped[datetime | None]
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    # The invitation email (migration ``0025_invitation_email``; docs/api/FIRMS.md): when its
    # outbox message was enqueued (NULL for rows created before emails existed), when the
    # relay handed it to the sender, and the last send error (cleared on success).
    email_queued_at: Mapped[datetime | None]
    emailed_at: Mapped[datetime | None]
    email_error: Mapped[str | None]


# --------------------------------------------------------------------- studies, documents


class Study(Base):
    __tablename__ = "studies"
    __table_args__ = (
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint(
            "intake IS NULL OR jsonb_typeof(intake) = 'object'", name="intake_is_object"
        ),
        CheckConstraint("intake_version >= 0", name="intake_version_not_negative"),
        CheckConstraint(
            "report_answers IS NULL OR jsonb_typeof(report_answers) = 'object'",
            name="report_answers_is_object",
        ),
        CheckConstraint("report_answers_version >= 0", name="report_answers_version_not_negative"),
        CheckConstraint(
            "renovations IS NULL OR jsonb_typeof(renovations) = 'object'",
            name="renovations_is_object",
        ),
        CheckConstraint("renovations_version >= 0", name="renovations_version_not_negative"),
        Index("ix_studies_org_id_created_at", "org_id", text("created_at DESC")),
        # The target of the (study_id, org_id) foreign keys of study_events and llm_calls
        # (migration 0044): a row's firm is its study's.
        UniqueConstraint("id", "org_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orgs.id"))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    property_name: Mapped[str]
    status: Mapped[StudyStatus] = mapped_column(STUDY_STATUS_ENUM, server_default=text("'draft'"))
    current_stage: Mapped[Stage] = mapped_column(STAGE_ENUM, server_default=text("'uploading'"))
    # The study's current output revision (S1_SPEC §1: outputs are grouped by revision per
    # study). transition() compares it so a decision on a stale revision cannot apply.
    revision: Mapped[int] = mapped_column(server_default=text("1"))
    workflow_id: Mapped[str | None] = mapped_column(unique=True)
    # The engineer's room aliases: ``{file-name room id: room id}`` (``basis.vision.rooms``).
    # Set at creation and extended by a rooms-review merge; read by ``analyze_photo``.
    room_aliases: Mapped[dict[str, str]] = mapped_column(
        JSON_DOC, server_default=text("'{}'::jsonb"), default=dict
    )
    # Why the study's current stage failed, while ``status`` is ``failed`` (record_failure),
    # and the error code behind it (docs/ERROR_CODES.md; migration ``0013_study_events``).
    failure_reason: Mapped[str | None]
    failure_code: Mapped[str | None]
    # Whether the study's workflow has the components review after the rooms review
    # (patch ``components-gate-v1``), recorded by ``record_run_start``: ``false`` for a
    # study whose execution has the single rooms review (started before the patch),
    # ``null`` until the workflow starts. The decision route and the object edits read it.
    components_gate: Mapped[bool | None]
    # The intake (docs/api/STUDY_RESULT.md): price, acquisition costs, land, use, dates,
    # location. NULL until the engineer sets it; read by the allocation and the takeoff.
    intake: Mapped[StudyIntake | None] = mapped_column(IntakeDocument, nullable=True)
    # The intake's version (migration ``0018``): incremented by every intake write, 0 while
    # there is none; the entity tag ``PUT /v1/studies/{id}/intake`` compares (``If-Match``).
    intake_version: Mapped[int] = mapped_column(server_default=text("0"), default=0)
    # The study's answers for the report (STUDY_REPORT_SPEC 11.6, 11.13; migration ``0020``)
    # and their version, the entity tag of ``PUT /v1/studies/{id}/report-answers``.
    report_answers: Mapped[StudyAnswers | None] = mapped_column(
        ReportAnswersDocument, nullable=True
    )
    report_answers_version: Mapped[int] = mapped_column(server_default=text("0"), default=0)
    # The study's renovation projects (docs/api/RENOVATIONS.md; migration ``0039``) and their
    # version, the entity tag of ``PUT /v1/studies/{id}/renovations``.
    renovations: Mapped[StudyRenovations | None] = mapped_column(RenovationsDocument, nullable=True)
    renovations_version: Mapped[int] = mapped_column(server_default=text("0"), default=0)
    # When the retention purge deleted the study's uploaded files from storage (migration
    # ``0026_retention_alerts``); NULL: never. The export, the signed report and every row
    # survive; ``study.purged`` on the timeline records what went.
    purged_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class StudySearch(Base):
    """The library's search document of one study (migration ``0034_study_search``,
    docs/api/STUDY_LIBRARY.md, EVAL_REPORT 92): the property name, the intake's ZIP and
    state, the taxpayer, the creator's name and email, the appraisal's identifying subject
    fields and the signers' names, one per line, lower-cased and accent-folded
    (``study_search_fold``). Written only by the database's triggers on those sources; the
    application reads it. A table of its own so that a document change never touches
    ``studies.updated_at`` (the library's default order)."""

    __tablename__ = "study_search"
    __table_args__ = (
        Index(
            "ix_study_search_document_trgm",
            "document",
            postgresql_using="gin",
            postgresql_ops={"document": "gin_trgm_ops"},
        ),
    )

    study_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("studies.id", ondelete="CASCADE"), primary_key=True
    )
    document: Mapped[str]
    created_at: Mapped[datetime] = _created_at()


class Document(Base):
    """An uploaded file of a study. Migration ``0040`` (EVAL_REPORT 111): a photo's camera
    fields, read from its EXIF when the upload is confirmed (:mod:`basis.vision.camera`):
    ``focal_length_mm``, ``focal_length_35mm`` and ``camera_model``, for measuring a facade on
    it. Nothing else of the EXIF is kept (never the location, dates, names or serials); NULL
    for every other document and for photos confirmed before 0040."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("study_id", "sha256"),
        UniqueConstraint("study_id", "id"),
        CheckConstraint("bytes > 0", name="bytes_positive"),
        # Lowercase hex only, so case variants cannot slip past the duplicate check.
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        CheckConstraint(
            "focal_length_mm IS NULL OR (focal_length_mm > 0 AND focal_length_mm <= 2000)",
            name="focal_length_mm_range",
        ),
        CheckConstraint(
            "focal_length_35mm IS NULL OR (focal_length_35mm > 0 AND focal_length_35mm <= 5000)",
            name="focal_length_35mm_range",
        ),
        CheckConstraint(
            "camera_model IS NULL OR char_length(camera_model) BETWEEN 1 AND 100",
            name="camera_model_length",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    kind: Mapped[DocumentKind] = mapped_column(DOCUMENT_KIND_ENUM)
    filename: Mapped[str]
    content_type: Mapped[str]
    bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(CHAR(64))
    gcs_uri: Mapped[str] = mapped_column(unique=True)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    uploaded_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created_at()
    focal_length_mm: Mapped[float | None] = mapped_column(Double)
    focal_length_35mm: Mapped[float | None] = mapped_column(Double)
    camera_model: Mapped[str | None]


class DocumentPage(Base):
    __tablename__ = "document_pages"
    __table_args__ = (PrimaryKeyConstraint("document_id", "page_no"),)

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"))
    page_no: Mapped[int]
    gcs_uri: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()


# --------------------------------------------------------------------- extraction


class Extraction(Base):
    __tablename__ = "extractions"
    __table_args__ = (
        UniqueConstraint("document_id", "revision"),
        UniqueConstraint("study_id", "id"),
        ForeignKeyConstraint(["study_id", "document_id"], ["documents.study_id", "documents.id"]),
        _confidence_check("overall_confidence"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    document_id: Mapped[uuid.UUID]
    revision: Mapped[int]
    method: Mapped[str]
    overall_confidence: Mapped[float | None] = mapped_column(REAL)
    needs_review: Mapped[bool] = mapped_column(server_default=FALSE)
    raw: Mapped[Any] = mapped_column(JSON_DOC)
    audit: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


class ExtractionField(Base):
    __tablename__ = "extraction_fields"
    __table_args__ = (
        UniqueConstraint("extraction_id", "section", "field"),
        ForeignKeyConstraint(
            ["study_id", "extraction_id"], ["extractions.study_id", "extractions.id"]
        ),
        _confidence_check("confidence"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    extraction_id: Mapped[uuid.UUID]
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    section: Mapped[str]
    field: Mapped[str]
    value_text: Mapped[str | None]
    value_num: Mapped[Decimal | None] = mapped_column(Numeric)
    value_date: Mapped[date | None]
    confidence: Mapped[float | None] = mapped_column(REAL)
    source: Mapped[str]
    page: Mapped[int | None]
    # Where the value is printed: ``[{"page": n, "bbox": [x0, y0, x1, y1]}]`` page fractions,
    # origin top-left (basis.extraction.regions); ``[]`` when not located.
    regions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON_DOC, server_default=text("'[]'::jsonb"), default=list
    )
    created_at: Mapped[datetime] = _created_at()


# --------------------------------------------------------------------- rooms .. costs


class Room(Base):
    __tablename__ = "rooms"
    __table_args__ = (UniqueConstraint("study_id", "id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    revision: Mapped[int]
    name: Mapped[str]
    room_type: Mapped[str]
    floor: Mapped[str | None]
    source: Mapped[str]
    # The canonical file-name room id the room groups (``basis.vision.rooms.name_hint``
    # after the study's aliases); ``None`` for a room keyed by the model's room identity.
    group_key: Mapped[str | None]
    # The room of the previous revision this one was copied from by ``apply_corrections``
    # (migration ``0013_study_events``; NULL for a room the pipeline grouped, and for copies
    # made before it). The lineage the provenance of a room is resolved along
    # (``basis.db.repositories.provenance``), like ``components.raw["carried_from"]``.
    carried_from: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = _created_at()


class PhotoRoom(Base):
    __tablename__ = "photo_rooms"
    __table_args__ = (
        PrimaryKeyConstraint("document_id", "revision"),
        ForeignKeyConstraint(["study_id", "room_id"], ["rooms.study_id", "rooms.id"]),
        ForeignKeyConstraint(["study_id", "document_id"], ["documents.study_id", "documents.id"]),
    )

    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    document_id: Mapped[uuid.UUID]
    room_id: Mapped[uuid.UUID]
    revision: Mapped[int]
    created_at: Mapped[datetime] = _created_at()


class PhotoRoomAnswer(Base):
    """What the per-photo model said about a photo's room, once per analysis (migration
    ``0017_photo_room_answers``): written by ``analyze_photo`` with the photo's rows, read by
    ``reconcile_rooms``' vote (``basis.vision.rooms.resolve_room``).

    The answer belongs to the photo, not to its room: a revision that carries the photo
    unchanged has no row of its own, and the photo's answer there is its latest row at or
    before that revision, wherever a move or merge put the photo. Kept apart from the
    ``components`` rows because a photo with no component has none, and its answer must
    still vote. ``room_type`` is the normalized value (``ambiguous`` when the model
    abstained); ``floor`` the model's hint (``None``: not visible).
    """

    __tablename__ = "photo_room_answers"
    __table_args__ = (
        PrimaryKeyConstraint("document_id", "revision"),
        ForeignKeyConstraint(["study_id", "document_id"], ["documents.study_id", "documents.id"]),
        _confidence_check("room_confidence"),
        Index(None, "study_id", "revision"),
    )

    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    document_id: Mapped[uuid.UUID]
    revision: Mapped[int]
    room_type: Mapped[str]
    room_confidence: Mapped[float | None] = mapped_column(REAL)
    floor: Mapped[int | None]
    room_ordinal: Mapped[int]
    analysis_uri: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()


class Component(Base):
    __tablename__ = "components"
    __table_args__ = (
        UniqueConstraint("study_id", "id"),
        ForeignKeyConstraint(["study_id", "room_id"], ["rooms.study_id", "rooms.id"]),
        ForeignKeyConstraint(["study_id", "document_id"], ["documents.study_id", "documents.id"]),
        _confidence_check("confidence"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    revision: Mapped[int]
    document_id: Mapped[uuid.UUID | None]
    room_id: Mapped[uuid.UUID | None]
    label: Mapped[str]
    material: Mapped[str | None]
    attachment: Mapped[str | None]
    confidence: Mapped[float | None] = mapped_column(REAL)
    bbox: Mapped[Any | None] = mapped_column(JSON_DOC)
    raw: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


# Migration 0004: SAM 3 localization of the countable objects in each photo.
LOCALIZATION_STATUSES: Final = ("done", "failed", "skipped")
OBJECT_SOURCES: Final = ("model", "manual")


class PhotoLocalization(Base):
    """One photo's localization outcome per revision (``basis.activities.localize_photo``).

    ``status``: ``done`` (the localizer answered; ``instances`` were written, possibly
    none), ``failed`` (it did not, after retries; ``reason`` says why) or ``skipped``
    (no localizer configured, no budget, or nothing to prompt). Rows of a decided revision
    are copied, not changed, into the next one (``carried_from_revision``).
    """

    __tablename__ = "photo_localizations"
    __table_args__ = (
        PrimaryKeyConstraint("document_id", "revision"),
        ForeignKeyConstraint(["study_id", "document_id"], ["documents.study_id", "documents.id"]),
        CheckConstraint("status IN ('done', 'failed', 'skipped')", name="status_valid"),
        CheckConstraint("instances >= 0", name="instances_nonnegative"),
    )

    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    document_id: Mapped[uuid.UUID]
    revision: Mapped[int]
    status: Mapped[str]
    reason: Mapped[str | None]
    instances: Mapped[int] = mapped_column(server_default=ZERO)
    model_version: Mapped[str | None]
    # Prompted labels and phrases, the threshold sent and the per-class count thresholds.
    params: Mapped[Any | None] = mapped_column(JSON_DOC)
    image_width: Mapped[int | None]
    image_height: Mapped[int | None]
    predict_seconds: Mapped[float | None] = mapped_column(Double)
    cost_usd: Mapped[float | None] = mapped_column(Double)
    carried_from_revision: Mapped[int | None]
    created_at: Mapped[datetime] = _created_at()


class PhotoObject(Base):
    """One instance of a component in a photo: a normalized box, an optional run-length
    mask (``basis.vision.localize.Rle``: row-major, zeros first) and where it came from.

    ``source="model"`` rows come from SAM 3; ``counted`` says whether the score clears
    the class's count threshold (lower-scoring candidates are kept so an engineer's tap can
    select one). ``source="manual"`` rows are an engineer's selection (``created_by``),
    always counted; ``derived_from`` names the candidate a tap or box resolved to.
    Deleting is a soft delete (``deleted_at``/``deleted_by``) so the audit trail stays.

    ``mask_source`` says where a manual row's outline came from (NULL on model rows):
    ``candidate`` (a stored candidate promoted), ``sam_box_prompt`` (SAM 3 prompted with the
    engineer's box, ``prompt_id`` names the call) or ``none`` (the box alone; ``mask_reason``
    says why: nothing matched, the call failed or timed out, no localizer).

    Migration 0033 (EVAL_REPORT 90): an engineer may mark a counted instance, model or
    manual, Not counted (``PATCH .../objects/{id}``): ``excluded_at``/``excluded_by``/
    ``exclusion_reason`` say who, when and why, and ``counted`` is false while it is
    excluded, so every reader of counted instances (the per-label counts, the rooms'
    suggested counts, the report's photo exhibit) leaves it out. Counting it again clears
    the three and sets ``counted`` back to true. Nothing is deleted; the copy into the next
    revision keeps the exclusion.
    """

    __tablename__ = "photo_objects"
    __table_args__ = (
        UniqueConstraint("study_id", "id"),
        ForeignKeyConstraint(["study_id", "document_id"], ["documents.study_id", "documents.id"]),
        Index(None, "document_id", "revision"),
        CheckConstraint("source IN ('model', 'manual')", name="source_valid"),
        CheckConstraint(
            "x1 >= 0 AND y1 >= 0 AND x2 <= 1 AND y2 <= 1 AND x1 <= x2 AND y1 <= y2",
            name="box_normalized",
        ),
        CheckConstraint("score IS NULL OR score BETWEEN 0 AND 1", name="score_range"),
        CheckConstraint("area BETWEEN 0 AND 1", name="area_range"),
        CheckConstraint("source = 'manual' OR created_by IS NULL", name="model_has_no_author"),
        CheckConstraint("(deleted_at IS NULL) = (deleted_by IS NULL)", name="deleted_by_whom"),
        CheckConstraint(
            "mask_source IS NULL OR mask_source IN ('candidate', 'sam_box_prompt', 'none')",
            name="mask_source_valid",
        ),
        CheckConstraint(
            "(source = 'manual') = (mask_source IS NOT NULL)", name="manual_has_mask_source"
        ),
        CheckConstraint("(excluded_at IS NULL) = (excluded_by IS NULL)", name="excluded_by_whom"),
        CheckConstraint(
            "(excluded_at IS NULL) = (exclusion_reason IS NULL)", name="exclusion_has_reason"
        ),
        CheckConstraint("excluded_at IS NULL OR NOT counted", name="excluded_not_counted"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    document_id: Mapped[uuid.UUID]
    revision: Mapped[int]
    label: Mapped[str]
    phrase: Mapped[str | None]
    score: Mapped[float | None] = mapped_column(REAL)
    x1: Mapped[float] = mapped_column(Double)
    y1: Mapped[float] = mapped_column(Double)
    x2: Mapped[float] = mapped_column(Double)
    y2: Mapped[float] = mapped_column(Double)
    mask: Mapped[Any | None] = mapped_column(JSON_DOC)
    area: Mapped[float] = mapped_column(REAL)
    source: Mapped[str]
    counted: Mapped[bool] = mapped_column(server_default=text("true"))
    derived_from: Mapped[uuid.UUID | None]
    carried_from: Mapped[uuid.UUID | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    deleted_at: Mapped[datetime | None]
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    mask_source: Mapped[str | None]
    mask_reason: Mapped[str | None]
    prompt_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("object_prompts.id"))
    excluded_at: Mapped[datetime | None]
    excluded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    exclusion_reason: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()


class ObjectPrompt(Base):
    """One SAM 3 call prompted with an engineer's box (``POST .../objects``): the label,
    what was sent (``params``: phrases, box, thresholds), whether the localizer answered
    (``done``) or not (``failed``, ``reason``), how many instances it returned and the
    score of the one kept, the model version, predict seconds and cost, as
    ``photo_localizations`` records a photo's call. Written as soon as the call returns,
    in its own transaction, so a billed call is recorded even when the add that asked
    for it is then refused; the object row it outlined names it (``prompt_id``).
    """

    __tablename__ = "object_prompts"
    __table_args__ = (
        ForeignKeyConstraint(["study_id", "document_id"], ["documents.study_id", "documents.id"]),
        Index(None, "document_id", "revision"),
        CheckConstraint("status IN ('done', 'failed')", name="status_valid"),
        CheckConstraint("returned >= 0", name="returned_nonnegative"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    document_id: Mapped[uuid.UUID]
    revision: Mapped[int]
    label: Mapped[str]
    params: Mapped[Any] = mapped_column(JSON_DOC)
    status: Mapped[str]
    reason: Mapped[str | None]
    returned: Mapped[int] = mapped_column(server_default=ZERO)
    kept_score: Mapped[float | None] = mapped_column(REAL)
    model_version: Mapped[str | None]
    predict_seconds: Mapped[float | None] = mapped_column(Double)
    cost_usd: Mapped[float | None] = mapped_column(Double)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("study_id", "id"),
        ForeignKeyConstraint(
            ["study_id", "component_id"], ["components.study_id", "components.id"]
        ),
        _confidence_check("confidence"),
        CheckConstraint(
            "convention IS NULL OR (method = 'cache' AND jsonb_typeof(convention) = 'object')",
            name="convention_from_cache",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    revision: Mapped[int]
    component_id: Mapped[uuid.UUID | None]
    category: Mapped[str]
    bucket: Mapped[Bucket] = mapped_column(BUCKET_ENUM)
    recovery_period: Mapped[Decimal] = mapped_column(Numeric(4, 1))
    irs_section: Mapped[str | None]
    method: Mapped[ClassificationMethod] = mapped_column(CLASSIFICATION_METHOD_ENUM)
    confidence: Mapped[float | None] = mapped_column(REAL)
    needs_review: Mapped[bool] = mapped_column(server_default=FALSE)
    review_reason: Mapped[str | None]
    verified: Mapped[bool] = mapped_column(server_default=FALSE)
    # The firm convention it was classified from, as of its classification (migration
    # ``0014_firm_conventions``; ``CachedClassification.provenance``): NULL unless
    # ``method = 'cache'``.
    convention: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


class Takeoff(Base):
    __tablename__ = "takeoffs"
    __table_args__ = (
        UniqueConstraint("asset_id"),
        ForeignKeyConstraint(["study_id", "asset_id"], ["assets.study_id", "assets.id"]),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    asset_id: Mapped[uuid.UUID]
    quantity: Mapped[Decimal] = mapped_column(QUANTITY)
    unit: Mapped[str]
    formula: Mapped[str | None]
    inputs: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


class CostEstimate(Base):
    __tablename__ = "cost_estimates"
    __table_args__ = (
        UniqueConstraint("asset_id"),
        ForeignKeyConstraint(["study_id", "asset_id"], ["assets.study_id", "assets.id"]),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    asset_id: Mapped[uuid.UUID]
    unit_cost: Mapped[Decimal | None] = mapped_column(MONEY)
    total: Mapped[Decimal | None] = mapped_column(MONEY)
    source_row: Mapped[str | None]
    location_factor: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))
    cost_year: Mapped[int | None]
    # How the dollars were reached, recorded when the row was priced (migration ``0018``,
    # ``basis.domain.cost_trail``); NULL for a row priced before the trail was recorded.
    trail: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


# --------------------------------------------------------------------- evidence


class CorpusVersion(Base):
    __tablename__ = "corpus_versions"
    __table_args__ = (
        # NULLS NOT DISTINCT: the reference corpus has study_id NULL and its versions must
        # still be unique (with the default NULLS DISTINCT they never collide).
        UniqueConstraint("corpus", "study_id", "version", postgresql_nulls_not_distinct=True),
        CheckConstraint("corpus IN ('reference', 'study')", name="corpus_valid"),
        CheckConstraint("(corpus = 'study') = (study_id IS NOT NULL)", name="study_scope"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    corpus: Mapped[str]
    study_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("studies.id"))
    version: Mapped[int]
    embedding_model: Mapped[str]
    published_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created_at()


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("corpus_version_id", "chunk_key"),
        Index(None, "corpus_version_id", "doc_id"),
        # Migration 0003: approximate nearest neighbour search by cosine distance.
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    corpus_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("corpus_versions.id"))
    doc_id: Mapped[str]
    chunk_key: Mapped[str]
    page_start: Mapped[int | None]
    page_end: Mapped[int | None]
    section_path: Mapped[str | None]
    text: Mapped[str]
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    table_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = _created_at()


class EvidenceTable(Base):
    __tablename__ = "evidence_tables"
    __table_args__ = (UniqueConstraint("corpus_version_id", "doc_id", "page", "id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    corpus_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("corpus_versions.id"))
    doc_id: Mapped[str | None]
    page: Mapped[int | None]
    headers: Mapped[Any | None] = mapped_column(JSON_DOC)
    rows: Mapped[Any | None] = mapped_column(JSON_DOC)
    markdown: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()


class Citation(Base):
    __tablename__ = "citations"
    __table_args__ = (
        ForeignKeyConstraint(["study_id", "asset_id"], ["assets.study_id", "assets.id"]),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    asset_id: Mapped[uuid.UUID]
    chunk_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chunks.id"))
    excerpt: Mapped[str]
    verified_at: Mapped[datetime | None]
    verification_method: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()


# --------------------------------------------------------------------- review, runs, accounting


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (
        UniqueConstraint("study_id", "stage", "revision"),
        UniqueConstraint("idempotency_key"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    stage: Mapped[Stage] = mapped_column(STAGE_ENUM)
    revision: Mapped[int]
    decision: Mapped[Decision] = mapped_column(DECISION_ENUM)
    reviewer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    comment: Mapped[str | None]
    idempotency_key: Mapped[str]
    created_at: Mapped[datetime] = _created_at()


class Correction(Base):
    __tablename__ = "corrections"

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"), index=True)
    entity_type: Mapped[str]
    entity_id: Mapped[uuid.UUID]
    revision: Mapped[int]
    before: Mapped[Any | None] = mapped_column(JSON_DOC)
    after: Mapped[Any] = mapped_column(JSON_DOC)
    reason: Mapped[str | None]
    reviewer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()


class ReviewDraft(Base):
    """An engineer's pending corrections at a review gate, kept on the server (migration
    ``0024_review_drafts``; ``GET``/``PUT``/``DELETE /v1/studies/{id}/drafts/{stage}``).

    One row per ``(study, stage, user)``: two engineers draft apart. ``document`` is the
    pending ``{comment, corrections}`` as one JSON object, validated whole by the draft route
    with the decision route's own checks; ``revision`` is the revision the corrections name
    rows of (a draft for a revision that is no longer the study's is stale); ``version`` is
    the row's entity tag (``If-Match``), incremented by every save. Overwritten by each save,
    deleted by the decision that submits it or by the engineer: work in progress, not history.
    """

    __tablename__ = "review_drafts"
    __table_args__ = (
        UniqueConstraint("study_id", "stage", "user_id"),
        # As text: a new enum label cannot be used in the transaction that added it (0009).
        CheckConstraint(
            "stage::text IN ('appraisal_review', 'rooms_review', 'components_review', "
            "'assets_review')",
            name="stage_is_review",
        ),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("jsonb_typeof(document) = 'object'", name="document_is_object"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    stage: Mapped[Stage] = mapped_column(STAGE_ENUM)
    revision: Mapped[int]
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    document: Mapped[dict[str, Any]] = mapped_column(JSON_DOC)
    version: Mapped[int] = mapped_column(server_default=text("1"), default=1)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (UniqueConstraint("workflow_id", "run_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    workflow_id: Mapped[str]
    run_id: Mapped[str]
    workflow_version: Mapped[str]
    input_revision: Mapped[int]
    started_at: Mapped[datetime] = mapped_column(server_default=NOW)
    ended_at: Mapped[datetime | None]
    outcome: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()


class ActivityResult(Base):
    __tablename__ = "activity_results"

    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    activity: Mapped[str]
    idempotency_key: Mapped[str] = mapped_column(unique=True)
    status: Mapped[str]
    output_ref: Mapped[str | None]
    error: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


EVENT_ACTORS: Final = ("engineer", "model", "system")


class StudyEvent(Base):
    """One occurrence in a study's history (migration ``0013_study_events``): append-only
    (``forbid_mutation()``), written in the same transaction as the change it records where
    there is one, ordered by ``seq`` (docs/api/TIMELINE_AND_AUDIT.md).

    ``event_type`` is a dotted name (``stage.entered``, ``activity.completed``,
    ``review.decided``, ``entity.corrected`` ...; the vocabulary is
    :mod:`basis.db.repositories.study_event`). ``actor_type`` says who caused it: an
    ``engineer`` (``actor_id`` is the user), the ``model`` (a model call's output), the
    ``system`` (the workflow, a rule, bookkeeping) or an ``operator`` (Basis support opening an
    uploaded file, ``actor_id`` the operator; migration ``0030``). ``stage``/``revision`` are
    the study's at the time; an activity event carries ``activity``, ``activity_id``,
    ``attempt`` and the execution (``workflow_id``/``run_id``, Temporal's ids); an entity event
    names the row (``entity_type``, ``entity_id``) with ``before``/``after``; ``code`` is the
    error code of a failure (docs/ERROR_CODES.md); ``detail`` holds the rest (durations,
    counts, reasons).
    """

    __tablename__ = "study_events"
    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('engineer', 'model', 'system', 'operator')", name="actor_valid"
        ),
        CheckConstraint("duration_ms IS NULL OR duration_ms >= 0", name="duration_nonnegative"),
        UniqueConstraint("seq"),
        Index(None, "study_id", "seq"),
        Index(None, "study_id", "entity_id"),
        # Migration 0044: the firm is the study's (org_id_from_study() fills it on insert).
        ForeignKeyConstraint(["study_id", "org_id"], ["studies.id", "studies.org_id"]),
        # ``GET /v1/me/activity`` (migration ``0022``): one user's own actions, newest first.
        Index("ix_study_events_actor_id_seq", "actor_id", text("seq DESC")),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    # The study's firm (migration 0044, EVAL_REPORT 166): set on insert by the database from
    # the study (a writer need not name it), backfilled for the rows written before.
    org_id: Mapped[uuid.UUID] = mapped_column(server_default=FetchedValue())
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    event_type: Mapped[str]
    stage: Mapped[Stage | None] = mapped_column(STAGE_ENUM, nullable=True)
    revision: Mapped[int | None]
    actor_type: Mapped[str]
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    workflow_id: Mapped[str | None]
    run_id: Mapped[str | None]
    activity: Mapped[str | None]
    activity_id: Mapped[str | None]
    attempt: Mapped[int | None]
    started_at: Mapped[datetime | None]
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    entity_type: Mapped[str | None]
    entity_id: Mapped[uuid.UUID | None]
    code: Mapped[str | None]
    request_id: Mapped[str | None]
    before: Mapped[Any | None] = mapped_column(JSON_DOC)
    after: Mapped[Any | None] = mapped_column(JSON_DOC)
    detail: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


ORG_EVENT_ACTORS: Final = ("engineer", "system")


class OrgEvent(Base):
    """One occurrence in a firm's history that is not about a study (migration ``0022``):
    an invitation created, accepted, declined or revoked, a member's role changed, a member
    removed, the report profile set, the firm created. Append-only (``forbid_mutation()``),
    written in the same transaction as the change, ordered by ``seq``; the vocabulary is
    :mod:`basis.db.repositories.org_event` (docs/api/TIMELINE_AND_AUDIT.md). ``actor_type``
    is ``engineer`` for a signed-in member (``actor_id`` the user) and ``system`` for the
    operator CLI or bookkeeping; ``subject_user_id`` is the member the event is about.
    """

    __tablename__ = "org_events"
    __table_args__ = (
        CheckConstraint("actor_type IN ('engineer', 'system')", name="actor_valid"),
        UniqueConstraint("seq"),
        Index(None, "org_id", "seq"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orgs.id"))
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    event_type: Mapped[str]
    actor_type: Mapped[str]
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    subject_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    entity_type: Mapped[str | None]
    entity_id: Mapped[uuid.UUID | None]
    request_id: Mapped[str | None]
    before: Mapped[Any | None] = mapped_column(JSON_DOC)
    after: Mapped[Any | None] = mapped_column(JSON_DOC)
    detail: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


# --------------------------------------------------------------------- the report


class FirmProfileRow(Base):
    """The firm's letterhead and signing engineer for its reports (STUDY_REPORT_SPEC 11.13;
    migration ``0020_report_signing``): one row per firm, ``version`` its entity tag."""

    __tablename__ = "firm_profiles"
    __table_args__ = (
        CheckConstraint("jsonb_typeof(profile) = 'object'", name="profile_is_object"),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orgs.id"), primary_key=True)
    profile: Mapped[FirmProfile] = mapped_column(FirmProfileDocument)
    version: Mapped[int] = mapped_column(server_default=text("1"), default=1)
    updated_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class SignerDetailsRow(Base):
    """One engineer's signer details (EVAL_REPORT 91; migration ``0032_signer_details``): the
    name, credentials and license they sign with, written only by that user
    (``PUT /v1/me/signer``), ``version`` its entity tag. One row per user, not per firm: a
    license is the person's, and a consultant in two firms signs with the same one."""

    __tablename__ = "signer_details"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("(license_number IS NULL) = (license_state IS NULL)", name="license_pair"),
        CheckConstraint("license_state ~ '^[A-Z]{2}$'", name="license_state_code"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    name: Mapped[str]
    credentials: Mapped[str]
    license_number: Mapped[str | None]
    license_state: Mapped[str | None]
    version: Mapped[int] = mapped_column(server_default=text("1"), default=1)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    def details(self) -> SignerDetails:
        """The row as the API and the report read it (validated: the jurisdiction list is the
        API's, the table checks only the code's form)."""
        return SignerDetails.model_validate(
            {
                "name": self.name,
                "credentials": self.credentials,
                "license_number": self.license_number,
                "license_state": self.license_state,
            }
        )


class ReportSignature(Base):
    """An engineer's signature on a revision's report (STUDY_REPORT_SPEC 11.13): who signed,
    the name and credentials they attested, the certification version, and the sha256 of the
    export, of the preview they reviewed and of the signed PDF. One per revision; never
    updated (``forbid_mutation()``). ``firm_profile_version`` and ``report_answers_version``
    (migration 0027) are the versions of the two inputs the signed report was rendered with,
    so ``GET .../report/state`` can say when an input changed after signing; NULL on a
    signature recorded before they were kept. ``signer_details_version`` (migration 0032) is
    the version of the signer's saved details the signature printed, NULL when the details
    were typed at signing (no saved details) or before it was kept; ``letterhead`` is the firm
    profile's name, address, phone and logo sha256 as signed, NULL before 0032."""

    __tablename__ = "report_signatures"
    __table_args__ = (
        UniqueConstraint("study_id", "revision"),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("jsonb_typeof(engineer) = 'object'", name="engineer_is_object"),
        CheckConstraint(
            "letterhead IS NULL OR jsonb_typeof(letterhead) = 'object'",
            name="letterhead_is_object",
        ),
        CheckConstraint(
            "export_sha256 ~ '^[0-9a-f]{64}$' AND reviewed_sha256 ~ '^[0-9a-f]{64}$' "
            "AND pdf_sha256 ~ '^[0-9a-f]{64}$'",
            name="sha256_hex",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    revision: Mapped[int]
    signed_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    signed_at: Mapped[datetime]
    engineer: Mapped[dict[str, Any]] = mapped_column(JSON_DOC)
    statement_version: Mapped[int]
    export_sha256: Mapped[str]
    reviewed_sha256: Mapped[str]
    pdf_uri: Mapped[str]
    pdf_sha256: Mapped[str]
    firm_profile_version: Mapped[int | None]
    report_answers_version: Mapped[int | None]
    signer_details_version: Mapped[int | None]
    letterhead: Mapped[dict[str, Any] | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


class LlmCall(Base):
    """One paid call of a study: the ledger (EVAL_REPORT section 40; migration
    ``0012_call_ledger``). ``kind`` says what was paid for: ``chat`` (a model call through
    ``basis.llm``), ``document_analysis`` (an Azure Document Intelligence analysis, priced
    per page), ``localization`` (a SAM 3 prediction, priced per predict second) or
    ``segmentation`` (a surface segmenter prediction). The study budget is the SUM of
    ``cost_usd`` over every kind.

    Columns follow the OpenTelemetry GenAI semantic conventions where one exists:
    ``requested_model`` / ``model`` (``gen_ai.request.model`` / ``gen_ai.response.model``),
    ``response_id``, ``finish_reason``, ``endpoint`` (``server.address``), the token columns
    (``gen_ai.usage.*``: ``input_tokens`` and ``output_tokens`` are the totals, the cache
    and reasoning columns the parts of those totals billed at their own rates), the request
    parameters (``gen_ai.request.*``) and ``component`` (``code.function.name``: the module
    and function that made the call). ``entity_type``/``entity_id`` say what the call was
    about (a photo document, a room, a component, an appraisal document); ``request_uri``
    and ``response_uri`` reference the stored request (messages as sent, images replaced by
    their ref, size and sha256) and the raw response. Non-token kinds fill ``quantity``,
    ``unit`` and ``unit_price_usd`` instead of the token columns.
    """

    __tablename__ = "llm_calls"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('chat', 'document_analysis', 'localization', 'segmentation')",
            name="kind_valid",
        ),
        CheckConstraint("status IN ('ok', 'error', 'cancelled')", name="status_valid"),
        # Migration 0045 (EVAL_REPORT 168): one row an attempt of a model call.
        CheckConstraint(
            "(logical_call_id IS NULL) = (call_attempt IS NULL)", name="attempt_names_its_call"
        ),
        CheckConstraint("call_attempt >= 1", name="call_attempt_positive"),
        CheckConstraint("followed_by IN ('retry', 'fallback')", name="followed_by_valid"),
        CheckConstraint("NOT developer_only OR cost_usd = 0", name="developer_only_costs_nothing"),
        CheckConstraint("NOT developer_only OR status <> 'ok'", name="developer_only_failed"),
        Index(None, "study_id", "created_at", "id"),
        # Migration 0044: the firm is the study's (org_id_from_study() fills it on insert).
        ForeignKeyConstraint(["study_id", "org_id"], ["studies.id", "studies.org_id"]),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"), index=True)
    # The study's firm (migration 0044, EVAL_REPORT 166), as on study_events.
    org_id: Mapped[uuid.UUID] = mapped_column(server_default=FetchedValue())
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id"))
    activity: Mapped[str | None]
    provider: Mapped[str]
    model: Mapped[str]
    prompt_version: Mapped[str | None]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6))
    latency_ms: Mapped[int | None]
    created_at: Mapped[datetime] = _created_at()
    # --- the ledger (0012_call_ledger) ---
    kind: Mapped[str] = mapped_column(server_default=text("'chat'"))
    status: Mapped[str] = mapped_column(server_default=text("'ok'"))
    error: Mapped[str | None]
    # The calling component: the study stage at the time, the revision, the Temporal
    # activity attempt, the Python module and function, the prompt's name and sha256, and
    # the worker build that ran it.
    stage: Mapped[str | None]
    revision: Mapped[int | None]
    activity_attempt: Mapped[int | None]
    component: Mapped[str | None]
    prompt_name: Mapped[str | None]
    prompt_sha256: Mapped[str | None] = mapped_column(CHAR(64))
    build_sha: Mapped[str | None]
    # What the call was about.
    entity_type: Mapped[str | None]
    entity_id: Mapped[uuid.UUID | None]
    # The exchange as the provider identifies it.
    requested_model: Mapped[str | None]
    endpoint: Mapped[str | None]
    response_id: Mapped[str | None]
    request_id: Mapped[str | None]
    finish_reason: Mapped[str | None]
    # The request parameters as sent (the queryable ones as columns, all in request_params).
    reasoning_effort: Mapped[str | None]
    max_output_tokens: Mapped[int | None]
    temperature: Mapped[float | None] = mapped_column(Double)
    response_format: Mapped[str | None]
    image_count: Mapped[int | None]
    image_bytes: Mapped[int | None]
    request_params: Mapped[Any | None] = mapped_column(JSON_DOC)
    # The token split (parts of input_tokens / output_tokens).
    cache_read_input_tokens: Mapped[int] = mapped_column(server_default=ZERO)
    cache_creation_input_tokens: Mapped[int] = mapped_column(server_default=ZERO)
    reasoning_output_tokens: Mapped[int] = mapped_column(server_default=ZERO)
    # Non-token kinds: pages or seconds at a unit price.
    quantity: Mapped[Decimal | None] = mapped_column(QUANTITY)
    unit: Mapped[str | None]
    unit_price_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 8))
    # How the cost was computed and how long the call took end to end (the provider's
    # retries and the pool's fallback included; latency_ms is the answering round trip).
    price_row: Mapped[str | None]
    pricing_version: Mapped[str | None]
    elapsed_ms: Mapped[int | None]
    # The stored request and raw response (storage URIs and sha256 of the stored bytes).
    request_uri: Mapped[str | None]
    request_sha256: Mapped[str | None] = mapped_column(CHAR(64))
    response_uri: Mapped[str | None]
    response_sha256: Mapped[str | None] = mapped_column(CHAR(64))
    # What caused the call (migration 0044, EVAL_REPORT 166): the API request (its
    # ``X-Request-Id``; ``request_id`` above is the provider's) and the signed-in user who made
    # it, directly for a call the API made and through the workflow for an activity's. NULL
    # for a call no request caused (a system-started run) and for every row written before.
    api_request_id: Mapped[str | None]
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    # One row an attempt (migration 0045, EVAL_REPORT 168; basis.llm.attempts): the logical
    # call the attempt belongs to, its number from 1 (OpenTelemetry's
    # ``http.request.resend_count`` + 1), what followed it (``retry`` on the same host,
    # ``fallback`` to the other host; NULL on the attempt whose outcome the caller got), how
    # a failed one failed (``error_kind``, basis.llm.attempts.ERROR_KINDS) and the HTTP status
    # where one came back. ``developer_only``: a failed attempt the provider reported no usage
    # for (cost 0, which the ledger did not record before 168); every firm-facing read leaves
    # it out (LlmCallRepository). NULL attempt columns: a row written before 0045, with
    # LLM_LEDGER_ATTEMPTS off, or a non-token step.
    logical_call_id: Mapped[uuid.UUID | None]
    call_attempt: Mapped[int | None]
    followed_by: Mapped[str | None]
    error_kind: Mapped[str | None]
    http_status: Mapped[int | None]
    developer_only: Mapped[bool] = mapped_column(server_default=text("false"))


class ClassificationCacheEntry(Base):
    """A firm's convention (migration ``0014_firm_conventions``): an engineer-approved
    classification for one context key (``basis.classify.cache``), scoped by firm.

    ``study_id``/``reviewer_id``/``approved_at`` name the approval that seeded the row;
    ``rule_key``/``agrees_with_rules`` what the rules table says for the same key (NULL when
    no rule row); ``approvals`` how many approved studies at the firm gave the same answer.
    """

    __tablename__ = "classification_cache"
    __table_args__ = (
        PrimaryKeyConstraint("org_id", "key"),
        CheckConstraint("hits >= 0", name="hits_nonnegative"),
        CheckConstraint("approvals >= 1", name="approvals_positive"),
        CheckConstraint("(rule_key IS NULL) = (agrees_with_rules IS NULL)", name="rule_agreement"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orgs.id"))
    key: Mapped[str]
    result: Mapped[Any] = mapped_column(JSON_DOC)
    hits: Mapped[int] = mapped_column(server_default=ZERO)
    source: Mapped[str]
    rules_version: Mapped[str]
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    reviewer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime]
    rule_key: Mapped[str | None]
    agrees_with_rules: Mapped[bool | None]
    approvals: Mapped[int] = mapped_column(server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (Index(None, "expires_at"),)

    # Stored scoped to the user ("<user_id>:<client key>"); see IdempotencyRepository.
    key: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    route: Mapped[str]
    request_hash: Mapped[str] = mapped_column(CHAR(64))
    status_code: Mapped[int | None]
    response: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime]


class OutboxMessage(Base):
    """A message to deliver after the transaction that wrote it commits.

    ``status`` (migration ``0002_outbox_status``) replaces ``delivered_at IS NULL`` as the
    claim predicate so dead rows stop being polled; the relay's claim query is served by
    the ``(status, next_attempt_at)`` index. ``delivered_at`` is set exactly when the row
    is ``delivered`` (``ck_outbox_delivered_at_matches_status``).
    """

    __tablename__ = "outbox"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_nonnegative"),
        CheckConstraint(
            "(status = 'delivered') = (delivered_at IS NOT NULL)",
            name="delivered_at_matches_status",
        ),
        Index(None, "status", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_DOC)
    status: Mapped[OutboxStatus] = mapped_column(
        OUTBOX_STATUS_ENUM, server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(server_default=ZERO)
    next_attempt_at: Mapped[datetime] = mapped_column(server_default=NOW)
    delivered_at: Mapped[datetime | None]
    last_error: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()


class EvalRun(Base):
    """One scored dataset of an ``evals.run`` invocation (``eval_results`` holds its metrics).

    Migration 0015 added the run-record columns (``evals.record``): the dirty flag and the
    nearest release tag of the scorer's checkout, the predictions directory scored, the
    sha256 and version of the dataset's label file, the component and component version the
    scored run is filed under in the verification tree (``manifest.json`` ``tree``; NULL for
    a baseline, which is no component's run), and ``manifest``, the whole ``scores.jsonl``
    entry the row was written from. Rows written before 0015 carry NULL there: the
    information was not recorded.
    """

    __tablename__ = "eval_runs"

    id: Mapped[uuid.UUID] = _uuid_pk()
    dataset: Mapped[str | None]
    split: Mapped[str | None]
    git_sha: Mapped[str | None]
    model: Mapped[str | None]
    prompt_version: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()
    # Migration 0015 (all nullable).
    git_dirty: Mapped[bool | None]
    release: Mapped[str | None]
    run_dir: Mapped[str | None]
    label_sha256: Mapped[str | None] = mapped_column(CHAR(64))
    label_version: Mapped[str | None]
    component: Mapped[str | None]
    component_version: Mapped[str | None]
    manifest: Mapped[Any | None] = mapped_column(JSON_DOC)


class EvalResult(Base):
    __tablename__ = "eval_results"

    id: Mapped[uuid.UUID] = _uuid_pk()
    eval_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("eval_runs.id"))
    metric: Mapped[str | None]
    value: Mapped[float | None] = mapped_column(Double)
    n: Mapped[int | None]
    stderr: Mapped[float | None] = mapped_column(Double)
    details: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


# ------------------------------------------------------------------------- cost indices


class CostIndexValue(Base):
    """One obtained cost index value (migration ``0016_cost_indices``; COST_INDICES.md
    section 9): append-only (``forbid_mutation()``), so a completed study reproduces from
    the rows it cited and a revised value is a new ``version`` of the same key.

    The key is ``(source, series, year, region)``: ``source`` names where the value came
    from (``rsmeans_2020_book``, ``manual``, ``rsmeans_api``, a public fallback such as
    ``bls_ppi``), ``series`` is ``historical`` (the Historical Cost Index, Jan. 1, 1993 =
    100, one value per year, national) or ``city`` (a location factor, the City Cost
    Index's weighted average over 100), ``region`` is ``US`` for a national value, a state
    code for a state value or ``<state>:<zip prefixes>`` for a city row (the city's name in
    ``detail``). ``value`` is the index as published (or as converted: ``derived`` says
    how), ``as_of`` the date it is the value for, ``citation`` the publication, table and
    page or URL as printed. ``obtained_by`` is the user who entered a manual value (their
    name or email in ``obtained_by_name``) and ``obtained_by_name`` alone the fetcher's name
    otherwise; ``document_sha256`` is the fetched document's hash; ``run_id`` the
    ``cost_index_runs`` row that added it.
    """

    __tablename__ = "cost_indices"
    __table_args__ = (
        CheckConstraint("series IN ('historical', 'city')", name="series_valid"),
        CheckConstraint("value > 0", name="value_positive"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("year BETWEEN 1900 AND 2200", name="year_range"),
        UniqueConstraint("source", "series", "year", "region", "version"),
        Index(None, "series", "year"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    source: Mapped[str]
    series: Mapped[str]
    year: Mapped[int]
    region: Mapped[str]
    value: Mapped[Decimal] = mapped_column(QUANTITY)
    as_of: Mapped[date]
    citation: Mapped[str]
    url: Mapped[str | None]
    derived: Mapped[str | None]
    version: Mapped[int]
    obtained_at: Mapped[datetime] = mapped_column(server_default=NOW)
    obtained_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    obtained_by_name: Mapped[str]
    document_sha256: Mapped[str | None] = mapped_column(CHAR(64))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("cost_index_runs.id"))
    detail: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


class CostIndexRun(Base):
    """One attempt to obtain cost index values (migration ``0016_cost_indices``):
    append-only, one row per source per run of the refresh job, per manual entry and per
    file import, so the ledger shows when a value arrived and what a scheduled run found.

    ``trigger`` says what ran it (``seed``, ``refresh``, ``manual``, ``import``);
    ``actor_type``/``actor_id`` who (``engineer`` with the user, or ``system``); ``status``
    is ``ok`` (the source answered, ``rows_added`` rows appended, possibly zero),
    ``skipped`` (the source was not asked: fetching is off, or it is unavailable without
    credentials; ``detail.reason``) or ``failed`` (``failures`` holds the errors);
    ``years_wanted`` the years the store lacked, ``years_added`` the years appended.
    """

    __tablename__ = "cost_index_runs"
    __table_args__ = (
        CheckConstraint("actor_type IN ('engineer', 'system')", name="actor_valid"),
        CheckConstraint("status IN ('ok', 'skipped', 'failed')", name="status_valid"),
        CheckConstraint("rows_added >= 0", name="rows_added_nonnegative"),
        Index(None, "source", "started_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    source: Mapped[str]
    trigger: Mapped[str]
    actor_type: Mapped[str]
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    actor_name: Mapped[str | None]
    status: Mapped[str]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime]
    rows_added: Mapped[int] = mapped_column(server_default=ZERO)
    years_wanted: Mapped[Any | None] = mapped_column(JSON_DOC)
    years_added: Mapped[Any | None] = mapped_column(JSON_DOC)
    failures: Mapped[Any | None] = mapped_column(JSON_DOC)
    document_sha256: Mapped[str | None] = mapped_column(CHAR(64))
    request_id: Mapped[str | None]
    detail: Mapped[Any | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


class ServiceHeartbeat(Base):
    """The latest heartbeat of one worker or relay process (migration
    ``0021_service_heartbeats``), read by ``GET /v1/ops/health``.

    One row per process start (``id`` is a random id, never the host name), upserted
    every ``OPS_HEARTBEAT_SECONDS`` and on every state change. ``state`` is the process's
    lifecycle (``starting``, ``warming``, ``polling``, ``draining``, ``stopped``, ``failed``);
    ``report`` is what the process reports about its effective runtime (models and their
    provider routes, adapters, warm-up, provider probe results), sanitized when written: no
    keys, endpoints, host names or provider error text. A process prunes its service's rows
    older than a day.
    """

    __tablename__ = "service_heartbeats"
    __table_args__ = (
        CheckConstraint("service IN ('worker', 'relay')", name="service_valid"),
        Index(None, "service", "heartbeat_at"),
    )

    # The process's own random id (never the host name).
    id: Mapped[uuid.UUID] = _uuid_pk()
    service: Mapped[str]
    build_sha: Mapped[str]
    state: Mapped[str]
    started_at: Mapped[datetime]
    heartbeat_at: Mapped[datetime]
    report: Mapped[dict[str, Any]] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


class RateLimitHit(Base):
    """One accepted request under a rate-limit key (migration ``0023_rate_limit_hits``), the
    sliding-window log :class:`basis.api.ratelimit_pg.PostgresRateLimiter` keeps so every API
    process shares one budget per caller.

    ``key`` is the limiter's key (``read:uid:<uid>``, ``mutation:ip:<address>``, ...);
    ``created_at`` is the hit's time by the database clock. A hit older than the window is
    deleted on the key's next request, and a sweep removes rows older than an hour. The
    table is ``UNLOGGED``: the log is ephemeral state that a crash may lose (every budget
    then starts over), and skipping the WAL keeps a per-request write cheap.
    """

    __tablename__ = "rate_limit_hits"
    __table_args__ = (Index(None, "key", "created_at"), {"prefixes": ["UNLOGGED"]})

    id: Mapped[uuid.UUID] = _uuid_pk()
    key: Mapped[str]
    created_at: Mapped[datetime] = _created_at()


class Alert(Base):
    """An operator alert the application raised (migration ``0026_retention_alerts``,
    docs/api/RETENTION_AND_ALERTS.md): a study failed (``study_failed``, ``study_id`` set),
    a service's heartbeat went stale (``heartbeat_stale``, ``service`` set) or a block signal
    opened the property-capture breaker (``capture_blocked``, migration ``0036``). ``key`` names
    the occurrence (the failure's activity key; the service and the last heartbeat before
    the silence) and is unique, so a retried activity or a repeated check never raises the
    same alert twice: the insert that loses is a no-op. ``outbox_id`` is the ``notification``
    row that carries it to the email sender; ``payload`` is what that row carries.
    """

    __tablename__ = "alerts"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('study_failed', 'heartbeat_stale', 'capture_blocked')", name="kind_valid"
        ),
        UniqueConstraint("key"),
        Index(None, "study_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    key: Mapped[str]
    kind: Mapped[str]
    study_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("studies.id"))
    service: Mapped[str | None]
    outbox_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("outbox.id"))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


# The kinds of browser error the web app reports (docs/api/CLIENT_ERRORS.md section 2).
CLIENT_ERROR_KINDS: Final = (
    "error",  # window.onerror: an uncaught exception
    "unhandledrejection",  # a promise nobody caught
    "api",  # a /v1 request that failed (status >= 400, or no response)
    "console",  # console.error
    "resource",  # a script, stylesheet or image that failed to load
    "report",  # Basis.reportError(err, context) from a screen
)
# The kinds only the server writes into the same store (never accepted from the browser).
SERVER_RECORD_KINDS: Final = (
    "study_input",  # a study whose dollars are held by a missing input (EVAL_REPORT 78)
)


class ClientError(Base):
    """One error a user hit in the browser, as the web app reported it (migration
    ``0028_client_errors``, docs/api/CLIENT_ERRORS.md).

    The columns are what an operator filters on: when (``occurred_at`` by the client's clock,
    ``created_at`` by the database's when it was received), who (``user_id`` the reporter,
    ``org_id`` the firm, both verified against the memberships, so a claim the reporter cannot
    make is stored only inside ``event``), where (``study_id`` when the reporter can see the
    study, else NULL; ``route`` the hash route, ``screen``), what (``kind``, ``error_type``,
    ``message``, the ``code`` and ``http_status`` and ``request_id`` of a failed request),
    which build (``build_sha``: the API's git sha the client saw at ``/health``;
    ``web_version``: the capture module's asset version) and which browser
    (``user_agent``). ``event`` is the whole event as sent, after redaction of any key that
    looks like a secret, so nothing the client knew is lost: the breadcrumbs, the stack with
    its source location, the viewport, the language, the time since page load.

    ``event_id`` is the client's own id (minted when the error happened), unique, so a batch
    the client retried after a lost response stores each event once. ``seq`` orders the
    records for the operator listing's keyset cursor. Rows are never updated
    (``forbid_mutation()`` on UPDATE) and are deleted only by the retention purge.
    """

    __tablename__ = "client_errors"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('error', 'unhandledrejection', 'api', 'console', 'resource', 'report', "
            "'study_input')",
            name="kind_valid",
        ),
        CheckConstraint(
            "http_status IS NULL OR (http_status >= 0 AND http_status <= 999)",
            name="http_status_range",
        ),
        UniqueConstraint("event_id"),
        UniqueConstraint("seq"),
        Index(None, "org_id", "seq"),
        Index(None, "user_id", "seq"),
        Index(None, "study_id", "seq"),
        Index(None, "code"),
        Index(None, "request_id"),
        Index(None, "created_at"),
        Index(None, "fingerprint", "seq"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    event_id: Mapped[uuid.UUID]
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    org_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("orgs.id"))
    study_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("studies.id"))
    revision: Mapped[int | None]
    stage: Mapped[str | None]
    route: Mapped[str | None]
    screen: Mapped[str | None]
    kind: Mapped[str]
    error_type: Mapped[str | None]
    message: Mapped[str]
    code: Mapped[str | None]
    http_status: Mapped[int | None]
    request_id: Mapped[str | None]
    build_sha: Mapped[str | None]
    web_version: Mapped[str | None]
    user_agent: Mapped[str | None]
    # The issue this record belongs to (``client_error_issues.fingerprint``): the same bug seen
    # again gets the same fingerprint (kind, type, the message with numbers and ids normalized,
    # the top frame's file and function, the route and status of a failed call).
    fingerprint: Mapped[str] = mapped_column(ForeignKey("client_error_issues.fingerprint"))
    event: Mapped[dict[str, Any]] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()


CLIENT_ERROR_ISSUE_STATUSES: Final = ("open", "in_progress", "resolved", "ignored", "regressed")


class ClientErrorIssue(Base):
    """One bug as the operators track it: every ``client_errors`` record with the same
    ``fingerprint`` (docs/api/CLIENT_ERRORS.md section 5.2). The counts and the first/last
    seen are kept by the ingest; the status is a person's call (``open`` when first seen,
    ``in_progress``, ``resolved``, ``ignored``) with a note and who set it when; the one
    automatic transition is ``resolved`` -> ``regressed`` when a new occurrence arrives on a
    build other than the one it was resolved on (``status_build_sha``: the newest build the
    issue had been seen on when the status was set), Sentry's regression rule. Mutable:
    ``set_updated_at()`` maintains ``updated_at``.
    """

    __tablename__ = "client_error_issues"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'in_progress', 'resolved', 'ignored', 'regressed')",
            name="status_valid",
        ),
        CheckConstraint("occurrences >= 1", name="occurrences_positive"),
        Index(None, "status", "last_seen_at"),
        Index(None, "last_seen_at"),
    )

    fingerprint: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    error_type: Mapped[str | None]
    title: Mapped[str]
    route: Mapped[str | None]
    code: Mapped[str | None]
    http_status: Mapped[int | None]
    status: Mapped[str] = mapped_column(server_default=text("'open'"), default="open")
    note: Mapped[str | None]
    status_set_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    status_set_at: Mapped[datetime | None]
    status_build_sha: Mapped[str | None]
    occurrences: Mapped[int] = mapped_column(server_default=text("1"), default=1)
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    last_build_sha: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


DEMO_REQUEST_ROLES: Final = ("owner_partner", "engineer", "analyst_staff", "other")


class DemoRequest(Base):
    """A request for a demo from the public site's "Book a demo" form (migration
    ``0035_demo_requests``, docs/api/DEMO_REQUESTS.md).

    What the visitor typed (``name``, ``email`` trimmed and lower-cased, ``company``,
    ``role``, the optional ``note``, the ``page`` the form was on) and what the server saw
    (``created_at`` by the database's clock, ``remote_addr`` the client address the rate
    limit keys on, ``user_agent``, the API ``request_id``). ``notified_at`` is set when the
    relay handed the notification email to the sender, ``notify_error`` says why it has not
    been (no recipient configured, the sender failed); both are written only by the relay.
    ``seq`` orders the operator listing's keyset cursor. Personal data: deleted by
    ``python -m basis.retention purge-demo-requests`` after ``DEMO_REQUESTS_RETENTION_DAYS``.
    """

    __tablename__ = "demo_requests"
    __table_args__ = (
        CheckConstraint(
            "role IN ('owner_partner', 'engineer', 'analyst_staff', 'other')", name="role_valid"
        ),
        UniqueConstraint("seq"),
        Index(None, "email", "created_at"),
        Index(None, "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    name: Mapped[str]
    email: Mapped[str]
    company: Mapped[str]
    role: Mapped[str]
    note: Mapped[str | None]
    page: Mapped[str | None]
    remote_addr: Mapped[str | None]
    user_agent: Mapped[str | None]
    request_id: Mapped[str | None]
    notified_at: Mapped[datetime | None]
    notify_error: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()


# ------------------------------------------------------------------ property pictures (0036)

PIN_SOURCES: Final = ("engineer", "search")
CAPTURE_STATUSES: Final = ("queued", "waiting", "running", "succeeded", "failed")
CAPTURE_ACTIVE_STATUSES: Final = ("queued", "waiting", "running")
CAPTURE_VIEW_KINDS: Final = ("aerial", "oblique", "history", "street")
CAPTURE_NAVIGATION_KINDS: Final = ("load", "move")


class PropertyPin(Base):
    """Where a study's property is (migration ``0036_property_capture``,
    docs/api/PROPERTY_CAPTURE.md): the address the engineer typed and the point the views are
    centred on. ``source`` says who placed the point: ``search`` (the capture's address
    search; not yet confirmed) or ``engineer`` (dropped or moved by hand). ``confirmed`` is the
    engineer's word that the point is on the right house; nothing should be measured before
    it. ``version`` is the entity tag of ``PUT .../property/pin`` (``If-Match``), incremented
    by every write, the capture's own placement included. Mutable (``set_updated_at()``).
    """

    __tablename__ = "property_pins"
    __table_args__ = (
        CheckConstraint("(lat IS NULL) = (lon IS NULL)", name="point_whole"),
        CheckConstraint("lat IS NULL OR (lat >= -90 AND lat <= 90)", name="lat_range"),
        CheckConstraint("lon IS NULL OR (lon >= -180 AND lon <= 180)", name="lon_range"),
        CheckConstraint("address IS NOT NULL OR lat IS NOT NULL", name="something_to_find"),
        CheckConstraint("source IN ('engineer', 'search')", name="source_valid"),
        CheckConstraint("version >= 1", name="version_positive"),
    )

    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"), primary_key=True)
    address: Mapped[str | None]
    lat: Mapped[float | None] = mapped_column(Double)
    lon: Mapped[float | None] = mapped_column(Double)
    source: Mapped[str]
    # The place the search matched (its name and address as the page showed it).
    place_label: Mapped[str | None]
    # Which building the typed address names near the search's point (migration 0043,
    # ``CAPTURE_PIN_CHECK``, EVAL_REPORT 140): ``basis.geo.pin_check.check_pin``'s record, or
    # NULL when nothing checked this point (the engineer placed it, or the check is off).
    placement_check: Mapped[dict[str, Any] | None] = mapped_column(JSON_DOC)
    confirmed: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    confirmed_at: Mapped[datetime | None]
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    version: Mapped[int] = mapped_column(server_default=text("1"), default=1)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class PropertyCapture(Base):
    """One capture of a study's property: its status and why (migration ``0036``).

    ``status``: ``queued`` (the workflow was asked to start), ``waiting`` (paused by the
    breaker or the caps until ``resume_at``; it resumes on its own), ``running``,
    ``succeeded`` or ``failed``. ``code`` is the catalogue code of the last pause or the
    failure (docs/ERROR_CODES.md, area ``CAPTURE``); ``reason`` the plain sentence the
    engineer sees, which never names the imagery provider. ``pin_version`` is the pin it
    was asked for: a view taken around an older pin is stale. One active capture per study
    (a partial unique index on ``study_id`` while queued, waiting or running).
    """

    __tablename__ = "property_captures"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'waiting', 'running', 'succeeded', 'failed')",
            name="status_valid",
        ),
        CheckConstraint("views >= 0", name="views_not_negative"),
        CheckConstraint(
            "surface IS NULL OR jsonb_typeof(surface) = 'object'", name="surface_is_object"
        ),
        UniqueConstraint("study_id", "id"),
        Index("ix_property_captures_study_id_created_at", "study_id", text("created_at DESC")),
        Index(
            "uq_property_captures_one_active",
            "study_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'waiting', 'running')"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(server_default=text("'queued'"), default="queued")
    pin_version: Mapped[int]
    workflow_id: Mapped[str | None]
    code: Mapped[str | None]
    reason: Mapped[str | None]
    resume_at: Mapped[datetime | None]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    views: Mapped[int] = mapped_column(server_default=text("0"), default=0)
    # Migration 0037: the parts that did not work while the capture went on (history, street
    # level, an unread date), each ``{"part", "code", "message"}``; the message is the
    # engineer's and never names the provider (EVAL_REPORT 99).
    notes: Mapped[Any] = mapped_column(JSON_DOC, server_default=text("'[]'::jsonb"), default=list)
    # Migration 0047 (EVAL_REPORT 176, CAPTURE_EARTH_SURFACE): the heights of the aerial 3D
    # surface read under the pointer on a grid round the pin (basis.capture.surface), or null.
    surface: Mapped[Any] = mapped_column(JSON_DOC, nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class CaptureView(Base):
    """One stored view of the property (migration ``0036``): the image under the study's
    storage prefix (``studies/<id>/captures/<capture id>/<label>.png``, so the retention purge
    takes it with the study's files) and how it was taken: the camera (``lat``/``lon`` of the
    point looked at, ``ground_alt_m``, ``range_m`` from the camera to it, ``fov_deg`` the
    vertical field of view, ``heading_deg``, ``tilt_deg``; 0 tilt looks straight down),
    ``pixel_size_m`` (metres per pixel at the centre, top-down views only: ``2 * range *
    tan(fov / 2) / height``, EVAL_REPORT 98), the imagery date the page showed
    (``imagery_date``, as text: the page's own format), the size and the sha256. ``source``
    is the provenance line shown with the view (Bryan's decision, PROPERTY_CAPTURE.md 6).
    Never updated (``forbid_mutation()`` on UPDATE).

    Migration ``0037`` (EVAL_REPORT 99): ``imagery_on`` the imagery date as a date,
    ``imagery_date_note`` how it was read or why it was not, ``leaf`` (``leaf-off``,
    ``leaf-on``, ``unknown``) by the month and latitude rule, ``green_share`` the green
    vegetation share of a top-down view, and for a ``street`` view where the camera stood
    (``camera_lat``, ``camera_lon``) and the panorama's id (``pano_id``).
    """

    __tablename__ = "capture_views"
    __table_args__ = (
        CheckConstraint("kind IN ('aerial', 'oblique', 'history', 'street')", name="kind_valid"),
        CheckConstraint("width > 0 AND height > 0", name="size_positive"),
        CheckConstraint("pixel_size_m IS NULL OR pixel_size_m > 0", name="pixel_size_positive"),
        CheckConstraint("leaf IN ('leaf-off', 'leaf-on', 'unknown')", name="leaf_valid"),
        CheckConstraint(
            "green_share IS NULL OR (green_share >= 0 AND green_share <= 1)",
            name="green_share_range",
        ),
        CheckConstraint("(camera_lat IS NULL) = (camera_lon IS NULL)", name="camera_point_whole"),
        ForeignKeyConstraint(
            ["study_id", "capture_id"], ["property_captures.study_id", "property_captures.id"]
        ),
        UniqueConstraint("capture_id", "label"),
        Index(None, "study_id", "captured_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    capture_id: Mapped[uuid.UUID]
    pin_version: Mapped[int]
    kind: Mapped[str]
    label: Mapped[str]
    lat: Mapped[float] = mapped_column(Double)
    lon: Mapped[float] = mapped_column(Double)
    ground_alt_m: Mapped[float] = mapped_column(Double)
    range_m: Mapped[float] = mapped_column(Double)
    fov_deg: Mapped[float] = mapped_column(Double)
    heading_deg: Mapped[float] = mapped_column(Double)
    tilt_deg: Mapped[float] = mapped_column(Double)
    pixel_size_m: Mapped[float | None] = mapped_column(Double)
    imagery_date: Mapped[str | None]
    width: Mapped[int]
    height: Mapped[int]
    uri: Mapped[str]
    sha256: Mapped[str] = mapped_column(CHAR(64))
    bytes: Mapped[int] = mapped_column(BigInteger)
    source: Mapped[str]
    captured_at: Mapped[datetime]
    imagery_on: Mapped[date | None]
    imagery_date_note: Mapped[str | None]
    leaf: Mapped[str | None]
    green_share: Mapped[float | None] = mapped_column(Double)
    camera_lat: Mapped[float | None] = mapped_column(Double)
    camera_lon: Mapped[float | None] = mapped_column(Double)
    pano_id: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()


class SavedStreetView(Base):
    """A street-level view the engineer saved from the viewer on the Property page (migration
    ``0041``, docs/api/PROPERTY_CAPTURE.md "Looking around", EVAL_REPORT 126).

    Only what reopens the view is kept: the panorama's id (``pano_id``, the provider's own id,
    which its terms allow caching) and the engineer's camera direction (``heading_deg`` 0 to
    360 clockwise from north, ``pitch_deg`` -90 to 90, ``zoom`` 0 to 5), with an optional
    ``note``. No image, date or position from the provider is stored; the page shows the view
    live. Never updated (``forbid_mutation()`` on UPDATE); removing a view deletes its row.

    ``label`` (migration ``0042``, EVAL_REPORT 127): the component label the view was saved
    for at the assets review ("Check from the street" on an outside row), NULL for a view
    saved from the Property page. A label, not an asset id: an asset row is rebuilt on every
    revision and the label is what stays (as renovations key an exterior component's dated
    views, ``exterior_brackets``).
    """

    __tablename__ = "saved_street_views"
    __table_args__ = (
        CheckConstraint("char_length(pano_id) BETWEEN 1 AND 200", name="pano_id_length"),
        CheckConstraint("heading_deg >= 0 AND heading_deg < 360", name="heading_range"),
        CheckConstraint("pitch_deg >= -90 AND pitch_deg <= 90", name="pitch_range"),
        CheckConstraint("zoom >= 0 AND zoom <= 5", name="zoom_range"),
        CheckConstraint("note IS NULL OR char_length(note) BETWEEN 1 AND 300", name="note_length"),
        CheckConstraint(
            "label IS NULL OR char_length(label) BETWEEN 1 AND 200", name="label_length"
        ),
        Index(None, "study_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    pano_id: Mapped[str]
    heading_deg: Mapped[float] = mapped_column(Double)
    pitch_deg: Mapped[float] = mapped_column(Double)
    zoom: Mapped[float] = mapped_column(Double)
    note: Mapped[str | None]
    label: Mapped[str | None]
    saved_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()


class CaptureState(Base):
    """The one row every capture worker shares (migration ``0036``; ``id`` is always 1).

    The lease (``lease_holder``, ``lease_expires_at``): one capture at a time across every
    worker, taken with one atomic ``UPDATE ... WHERE lease_holder IS NULL OR
    lease_expires_at < now()`` and renewed while the capture runs, so a dead worker's lease
    lapses. The breaker (``breaker_open_until``, ``breaker_code``, ``breaker_reason``,
    ``breaker_opened_at``, ``trips`` consecutive trips; the wait doubles with each): opened by
    a block signal, closed by the next successful capture after it lapsed. ``last_success_at``,
    ``last_navigation_at`` (the spacing between navigations), ``worker_seen_at`` (the capture
    worker's own heartbeat, read by ``GET /v1/ops/health``). Mutable (``set_updated_at()``).
    """

    __tablename__ = "capture_state"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("trips >= 0", name="trips_not_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    lease_holder: Mapped[str | None]
    lease_expires_at: Mapped[datetime | None]
    breaker_open_until: Mapped[datetime | None]
    breaker_opened_at: Mapped[datetime | None]
    breaker_code: Mapped[str | None]
    breaker_reason: Mapped[str | None]
    trips: Mapped[int] = mapped_column(server_default=text("0"), default=0)
    last_success_at: Mapped[datetime | None]
    last_navigation_at: Mapped[datetime | None]
    worker_seen_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class CaptureNavigation(Base):
    """One navigation the capture browser made (migration ``0036``): a page ``load`` or a
    camera ``move`` (the page's address changed without a load). The caps count these rows
    per hour and per day, so a restarted worker does not start its budget over. Rows older
    than two days are deleted by the worker (the longest window is a day).
    """

    __tablename__ = "capture_navigations"
    __table_args__ = (
        CheckConstraint("kind IN ('load', 'move')", name="kind_valid"),
        Index(None, "kind", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    kind: Mapped[str]
    capture_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("property_captures.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()


class CaptureIncident(Base):
    """One kind of capture failure as operators track it (migration ``0036``): every
    occurrence of one ``code`` (docs/ERROR_CODES.md, area ``CAPTURE``), the grouping of
    ``client_error_issues`` applied to the capture worker, whose failures have no user.
    ``occurrences`` and ``first_seen_at``/``last_seen_at`` are kept by the worker; the
    ``last_*`` columns describe the newest occurrence: its study and capture, the page's
    address and HTTP status, a plain detail, and ``last_evidence`` (the prefix holding its
    screenshot, HTML and page record, beside the capture's files). Each occurrence is also a
    ``capture.paused`` or ``capture.failed`` row on the study's timeline. Mutable.
    """

    __tablename__ = "capture_incidents"
    __table_args__ = (
        CheckConstraint("occurrences >= 1", name="occurrences_positive"),
        Index(None, "last_seen_at"),
    )

    code: Mapped[str] = mapped_column(primary_key=True)
    occurrences: Mapped[int] = mapped_column(server_default=text("1"), default=1)
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    last_study_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studies.id", ondelete="SET NULL")
    )
    last_capture_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("property_captures.id", ondelete="SET NULL")
    )
    last_url: Mapped[str | None]
    last_http_status: Mapped[int | None]
    last_detail: Mapped[str | None]
    last_evidence: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


# ------------------------------------------------------------ public geographic sources (0038)

GEO_GATHER_STATUSES: Final = ("queued", "running", "succeeded", "failed")
GEO_ACTIVE_STATUSES: Final = ("queued", "running")
GEO_VIEW_KINDS: Final = ("current", "history")


class GeoGather(Base):
    """One gather of the public geographic sources for a study's pin (migration ``0038``,
    docs/api/PUBLIC_GEO.md, EVAL_REPORT 101): ``queued`` (the workflow was asked to start),
    ``running``, ``succeeded`` (every source was asked; each one's outcome is in ``sources``) or
    ``failed`` (the step itself failed: ``code``, ``reason``). ``lat``/``lon`` and
    ``pin_version`` are the pin it was taken around. ``sources`` is ``[{"source", "kind",
    "status" (ok, blank, failed, none), "code", "detail", "seconds", "year"}]``; ``lidar`` the
    lidar summary (project, year, density, the building's heights and footprint) or null. One
    active gather per study (a partial unique index while queued or running). Mutable.
    """

    __tablename__ = "geo_gathers"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')", name="status_valid"
        ),
        CheckConstraint("lat >= -90 AND lat <= 90 AND lon >= -180 AND lon <= 180", name="point"),
        UniqueConstraint("study_id", "id"),
        Index("ix_geo_gathers_study_id_created_at", "study_id", text("created_at DESC")),
        Index(
            "uq_geo_gathers_one_active",
            "study_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(server_default=text("'queued'"), default="queued")
    pin_version: Mapped[int]
    lat: Mapped[float] = mapped_column(Double)
    lon: Mapped[float] = mapped_column(Double)
    workflow_id: Mapped[str | None]
    code: Mapped[str | None]
    reason: Mapped[str | None]
    sources: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON_DOC, server_default=text("'[]'::jsonb"), default=list
    )
    lidar: Mapped[dict[str, Any] | None] = mapped_column(JSON_DOC)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class GeoView(Base):
    """One public top-down image of the property (migration ``0038``): ``current`` (the best
    source at the point: basis.geo.registry) or ``history`` (one per year). The image is under
    the study's prefix (``studies/<id>/public/<gather id>/<label>.<ext>``) so the retention purge
    takes it with the study's files. The georeference: north up in Web Mercator (``crs``
    ``EPSG:3857``), ``bbox`` ``[xmin, ymin, xmax, ymax]`` in its metres, ``width`` x
    ``height`` pixels, ``lat``/``lon`` the centre and ``pixel_size_m`` the ground metres per
    pixel there (Mercator is conformal: square on the ground). ``source_id`` names the registry
    entry; ``credit``, ``terms_class`` and ``terms_url`` travel with the image. ``year`` the
    imagery's year (``year_label`` when the source mixes years), ``leaf_off`` as the source
    states it. Never updated.
    """

    __tablename__ = "geo_views"
    __table_args__ = (
        CheckConstraint("kind IN ('current', 'history')", name="kind_valid"),
        CheckConstraint("width > 0 AND height > 0", name="size_positive"),
        CheckConstraint("pixel_size_m > 0", name="pixel_size_positive"),
        ForeignKeyConstraint(["study_id", "gather_id"], ["geo_gathers.study_id", "geo_gathers.id"]),
        UniqueConstraint("gather_id", "label"),
        Index(None, "study_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    gather_id: Mapped[uuid.UUID]
    source_id: Mapped[str]
    kind: Mapped[str]
    label: Mapped[str]
    year: Mapped[int | None]
    year_label: Mapped[str | None]
    leaf_off: Mapped[bool | None]
    lat: Mapped[float] = mapped_column(Double)
    lon: Mapped[float] = mapped_column(Double)
    pixel_size_m: Mapped[float] = mapped_column(Double)
    native_pixel_m: Mapped[float | None] = mapped_column(Double)
    crs: Mapped[str] = mapped_column(server_default=text("'EPSG:3857'"), default="EPSG:3857")
    bbox: Mapped[list[float]] = mapped_column(JSON_DOC)
    width: Mapped[int]
    height: Mapped[int]
    uri: Mapped[str]
    content_type: Mapped[str]
    sha256: Mapped[str] = mapped_column(CHAR(64))
    bytes: Mapped[int] = mapped_column(BigInteger)
    credit: Mapped[str]
    terms_class: Mapped[str]
    terms_url: Mapped[str]
    captured_at: Mapped[datetime]
    created_at: Mapped[datetime] = _created_at()


class GeoParcel(Base):
    """One parcel from the state's open parcel layer (migration ``0038``): the one under the pin
    (``under_pin``) or one of the same owner's adjacent parcels. ``area_m2`` is its polygon
    measured on the WGS84 ellipsoid; ``layer_acres`` the layer's own acres (null when it has
    none); the values and building fields as the layer has them (null when it has none);
    ``geometry`` the GeoJSON polygon in lon/lat; ``attributes`` the raw fields read. Never
    updated.
    """

    __tablename__ = "geo_parcels"
    __table_args__ = (
        CheckConstraint("area_m2 >= 0", name="area_not_negative"),
        ForeignKeyConstraint(["study_id", "gather_id"], ["geo_gathers.study_id", "geo_gathers.id"]),
        Index(None, "gather_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    gather_id: Mapped[uuid.UUID]
    source_id: Mapped[str]
    parcel_id: Mapped[str | None]
    under_pin: Mapped[bool]
    owner: Mapped[str | None]
    address: Mapped[str | None]
    area_m2: Mapped[float] = mapped_column(Double)
    layer_acres: Mapped[float | None] = mapped_column(Double)
    land_value: Mapped[float | None] = mapped_column(Double)
    improvement_value: Mapped[float | None] = mapped_column(Double)
    total_value: Mapped[float | None] = mapped_column(Double)
    year_built: Mapped[int | None]
    building_area_sqft: Mapped[float | None] = mapped_column(Double)
    stories: Mapped[float | None] = mapped_column(Double)
    geometry: Mapped[dict[str, Any]] = mapped_column(JSON_DOC)
    attributes: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOC, server_default=text("'{}'::jsonb"), default=dict
    )
    credit: Mapped[str]
    terms_class: Mapped[str]
    created_at: Mapped[datetime] = _created_at()


class GeoIncident(Base):
    """One kind of public-source failure as operators track it (migration ``0038``): every
    occurrence of one ``code`` at one ``source_id`` (``"gather"`` for the step itself), the
    grouping of ``capture_incidents`` keyed also by source, since a public server fails on its
    own. The ``last_*`` columns describe the newest occurrence. Each occurrence is also a
    ``geo.source_failed`` or ``geo.failed`` row on the study's timeline. Mutable.
    """

    __tablename__ = "geo_incidents"
    __table_args__ = (
        CheckConstraint("occurrences >= 1", name="occurrences_positive"),
        Index(None, "last_seen_at"),
    )

    code: Mapped[str] = mapped_column(primary_key=True)
    source_id: Mapped[str] = mapped_column(primary_key=True)
    occurrences: Mapped[int] = mapped_column(server_default=text("1"), default=1)
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    last_study_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studies.id", ondelete="SET NULL")
    )
    last_gather_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("geo_gathers.id", ondelete="SET NULL")
    )
    last_url: Mapped[str | None]
    last_http_status: Mapped[int | None]
    last_detail: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


STEP_PICTURE_SOURCES: Final = ("capture", "lidar", "photo")
STEP_PICTURE_STATUSES: Final = ("saved", "missing")


class StepPicture(Base):
    """One picture of one measuring step, kept with the study (migration ``0046``,
    EVAL_REPORT 170, :mod:`basis.pictures`): the original input a step saw or a picture of
    what it produced, for a Basis developer to open from the study trace.

    ``source`` is the measuring source (``capture``: the aerial viewer; ``lidar``: the public
    lidar walk; ``photo``: a photo and its marks); ``work_id`` the gather, capture or photo
    document it belongs to; ``step`` the step's name and ``label`` the picture's own name
    (``position`` orders a numbered walk); ``revision`` a photo's revision.

    ``status`` ``saved``: the file is at ``uri`` with ``sha256``, ``bytes`` and its size in
    pixels (a row may name a file another table also names, such as an upload or a view: it
    is listed here so the trace has one list). ``missing``: the picture could not be made or
    stored; ``code`` says why (an ``E.PICTURE_*`` code) and ``uri`` is NULL. ``detail`` is what
    the picture shows (its caption, legend and the numbers drawn on it) or the error. Rows are
    never updated (``forbid_mutation()`` on UPDATE); the retention purge deletes the files
    with the study's, and the rows stay as the record of what was kept.
    """

    __tablename__ = "step_pictures"
    __table_args__ = (
        CheckConstraint("source IN ('capture', 'lidar', 'photo')", name="source_valid"),
        CheckConstraint("status IN ('saved', 'missing')", name="status_valid"),
        CheckConstraint("char_length(step) BETWEEN 1 AND 100", name="step_length"),
        CheckConstraint("char_length(label) BETWEEN 1 AND 200", name="label_length"),
        CheckConstraint(
            "(status = 'saved') = (uri IS NOT NULL AND sha256 IS NOT NULL AND bytes IS NOT NULL)",
            name="saved_has_file",
        ),
        CheckConstraint("status = 'saved' OR code IS NOT NULL", name="missing_has_code"),
        CheckConstraint("bytes IS NULL OR bytes >= 0", name="bytes_not_negative"),
        Index(None, "study_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    study_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("studies.id"))
    source: Mapped[str]
    work_id: Mapped[uuid.UUID | None]
    step: Mapped[str]
    label: Mapped[str]
    position: Mapped[int | None]
    revision: Mapped[int | None]
    status: Mapped[str]
    uri: Mapped[str | None]
    sha256: Mapped[str | None]
    bytes: Mapped[int | None] = mapped_column(BigInteger)
    content_type: Mapped[str | None]
    width: Mapped[int | None]
    height: Mapped[int | None]
    code: Mapped[str | None]
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON_DOC)
    created_at: Mapped[datetime] = _created_at()
