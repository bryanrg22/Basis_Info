"""``process_assets``: classify, measure and price every component of a revision.

For each component of the revision (S3_SPEC section 5) that the assets are built from
(:func:`asset_components`: a room with a reconciled inventory, written by
``reconcile_rooms``, contributes its inventory rows and not its per-photo rows, which would
count an object once per photo it is in; every other room its per-photo rows; a component
an engineer added to a room at the rooms review always), with the quantity of each row's
``raw["count"]`` (a reviewer's ``count`` correction included):

1. classify it (:func:`basis.classify.router.classify`: the firm's conventions, prefetched
   for the study's ``org_id`` by the context key of every component, then the rules table
   with the component's room, then the bounded residual model), with
   ``settings.classify_concurrency`` components in flight. An asset classified from a
   convention keeps the convention's provenance (``assets.convention``);
2. measure it (:func:`basis.domain.takeoffs.estimate_quantity`). The room area comes
   from the appraisal's extraction fields (:mod:`basis.domain.measurements`,
   ``TAKEOFF_AREAS=appraisal``: the GLA shared over the rooms by room-type weight, the
   finished basement area for basement rooms, the garage area for the garage), the room
   type's typical area when a field is missing or ``TAKEOFF_AREAS=typical``; the takeoff's
   ``inputs`` record which (``room_area_source``) with the formula and the field sources.
   Roof, siding, gutters and landscaping are property-level quantities derived from the
   footprint and the site area, measured once per study (the landscaping is an upper
   bound, the whole unbuilt lot, and is sent to review as ``takeoff:upper_bound``); a site
   label the appraisal cannot size (driveway, fence, ...) stays a count with
   ``needs_measurement`` named.
   Area and perimeter takeoffs are measured once per room (or property) and takeoff row:
   a second photo of the same kitchen floor gets quantity 0 with a formula naming the
   component that carries the area;
   A site item several photo groups show is one item (EVAL_REPORT 119,
   :mod:`basis.domain.site_items`, ``SITE_ITEMS``): the first driveway, parking lot, sidewalk
   or fence row carries it and the others are written at quantity 0 and $0.00 naming that
   row (``measured_with_asset``, ``same_item``; cost trail ``same_item``), as are the rows
   an engineer linked with ``same_item_as``; a row the engineer measured or marked
   ``own_item`` is never folded, and a second patio, pad, deck, porch or retaining wall row
   is only suggested (``site:SAME_ITEM_SUGGESTED``);
   A window, an exterior door or a garage door with a row inside and a row outside is counted
   once per property (EVAL_REPORT 120, :mod:`basis.domain.counted_items`, ``COUNTED_ITEMS``):
   the row with the largest count on the side that counts more carries that side's count
   (``counted_once``; ``site:COUNT_SUMMED_OVER_VIEWS`` when it is a sum of several groups) and
   every other row of the label is written as its item, as above; outside equipment in
   several groups (an air conditioner, a panel, a sign) is only suggested;
3. price it (:func:`basis.domain.costs.estimate_cost`: the six legacy rows, else the
   ``COST_TABLE_PATH`` table's row for the component's label). The cost year and the
   location factor come from the study (``COST_INDEX=study``: the year of the intake's
   ``placed_in_service_date`` and the factor of the intake's ``state``, else the
   appraisal's effective-date year and the appraisal's state, else the setting, with the
   source written on the cost row), else from settings; a missing cost row writes a
   ``cost_estimates`` row with no amounts. Every cost row carries its cost trail
   (``cost_estimates.trail``, :mod:`basis.domain.cost_trail`): the quantity with the
   takeoff inputs, the base unit cost and the cost row it came from, the year factor with
   both index values and the store rows they were read from, the location factor with its
   city row or state mean and table, the intake version and the property class, built
   from the objects the row was priced with and agreeing with its columns; it is written
   once and never recomputed by a reader.

The study's intake (``study.intake``, required before ``start`` since EVAL_REPORT section
37; studies started earlier have none) also decides the property class: its
``property_use`` (``residential_rental`` or ``nonresidential``: the 27.5- or 39-year
building and the rules table's class) replaces the ``PROPERTY_CLASS`` setting. Which
sources applied is written on every takeoff (``cost_year_source``, ``location_source``,
``property_class``, ``property_class_source``) whenever any of them came from the study,
so the export's ``summary.takeoff`` can show them without a second computation; a
revision with no intake and no extraction fields writes exactly what it wrote before;
4. cross-validate classification, takeoff and cost; warnings and errors set
   ``needs_review`` and every reason is kept in ``review_reason``;
5. write ``assets``, ``takeoffs``, ``cost_estimates``, ``citations`` (verified ones only)
   in the activity's one transaction (each model call's ``llm_calls`` row was written by
   the ledger as the call returned, EVAL_REPORT section 40).

Step 1 runs with no database connection held: the revision is read in a short session
first, the model calls run, then steps 2 to 5 are written and the activity key completed
in one transaction (EVAL_REPORT section 32.4: the classification used to run inside that
transaction, holding a pooled connection for minutes).

Idempotent per revision: when assets already exist for the revision (an earlier execution,
a workflow reset), nothing is recomputed and the stored counts are returned.

Budget: before any model call, the worst case for the components that need the model
(``max_iterations`` reservations each) must fit in ``budget_remaining_usd``; otherwise the
non-retryable ``BudgetExceededError`` is raised up front and nothing is written (the
workflow flags the stage and continues to review). The output's ``cost_usd`` is what the
model calls actually cost. Without a wired provider (``Deps.chat_provider is None``)
nothing is reserved and residual components are written ``classifier_unavailable``.
A provider account or configuration error (no credit, a bad key, an unknown model or a
parameter it refuses) stops the classification at once (the
other components' calls are cancelled) and is the non-retryable ``ProviderAccountError``;
nothing is written, and the workflow fails the stage with the reason until a retry.

``asset`` corrections (an assets rejection) name an asset of the rejected revision; the
new revision's component carried from it (``carried_from``, written by
``apply_corrections``) takes the old asset's values overlaid with the correction's
``after``, ``method="manual"``, without a model call. The applied correction is recorded
in the takeoff's ``inputs`` (``asset_correction``). A correction of a concealed row (a row
the structure model wrote, no component) is matched by the row's label: the new revision's
row of that label takes the correction's values the same way, its quantity and cost
recomputed.

The engineer's unit price (EVAL_REPORT 90, :mod:`basis.domain.price_overrides`): a component
row carrying an override (``raw["asset_unit_cost_override"]``, else
``raw["unit_cost_override"]``, stored by ``apply_corrections``) is priced at it: ``unit_cost``
the engineer's, ``total`` it times the quantity, no year, location or overhead factor, the
trail ``kind`` ``engineer_price`` with the override and the cost table's own pricing of the
same quantity (``replaced``). The table's price is still computed, only to be kept. The
pricing reasons that describe the table's price (the missing year index, the converted
index, the location state mismatch, a missing or per-other-unit row) are not written; the
classification's and the quantity's are. A row whose quantity is a missing input
(``input:<code>``) is not priced by an override (a price is not a quantity): it stays
unpriced, its blocker stands, and its trail carries the override waiting for the quantity.
An asset correction that carries only a price leaves the classification to the classifier
(it is not a manual classification); one that carries both applies both.

The engineer's traced measurement (EVAL_REPORT 97, :mod:`basis.domain.traced`): an asset
correction's ``measurement`` replaces the takeoff as a typed ``quantity`` does
(:func:`traced_by_engineer`, :func:`measured_by_engineer`): the quantity and unit computed from
the shape, ``quantity_source`` ``engineer``, ``measured_by_engineer`` the image's source, the
computed quantity kept, a missing input it supplies lifted; the shape with what was computed is
written as ``inputs["measurement"]``. Its review flags (``measure:IMAGE_UNDATED``,
``measure:IMAGE_AFTER_SERVICE`` against the intake's placed-in-service date and
``MEASURE_IMAGE_AFTER_SERVICE_DAYS``, ``measure:ERROR_UNKNOWN``, ``measure:COARSE`` above
``MEASURE_ERROR_FLAG_PCT``) are added to the asset's reasons and never change the quantity.
Like a typed quantity, it makes the asset a manual correction. Of two corrections of the
same asset, the later one's quantity wins, typed or traced. The geometry runs on a thread
(``asyncio.to_thread``), off the worker's event loop.

The structure model (docs/review_2026-10-15/STRUCTURE_MODEL.md, ``STRUCTURE_STEP=on``):
after the components, one concealed row per building system from the appraisal's cost
approach (or the RSMeans square-foot model) carved against the itemized assets, and the
four small systems with code-derived quantities, each an asset without a component whose
takeoff carries ``concealed``, the label, the system, the formula and the assumptions
(:func:`_write_structure`).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio import activity

from basis.activities import draft_inputs, item_links, line_annotations, standing_corrections
from basis.activities._model_calls import call_origin, heartbeating, provider_failure
from basis.activities._support import (
    budget_exceeded,
    heartbeat,
    parse_uuid,
    run_once,
    validation_error,
)
from basis.activities.apply_corrections import CARRIED_FROM
from basis.activities.corrections import (
    QUANTITY_FIELDS,
    check_asset,
    check_component_age,
    check_measurement,
    check_quantity,
    check_removal,
    parse_bucket,
    parse_recovery_period,
)
from basis.activities.deps import Deps
from basis.activities.reprice_corrections import (
    REPRICE,
    STRUCTURE_MODEL,
    STUDY_TARGETED,
    check_reprice,
    check_study_target,
    override_record,
    parse_structure_model,
)
from basis.classify.cache import ClassificationCacheRepository, ConventionIndex
from basis.classify.router import (
    ClassificationResult,
    ClassifyContext,
    classify,
    route,
)
from basis.classify.schemas import ComponentView
from basis.classify.verify import VerifiedCitation
from basis.config import Settings
from basis.costs.indices.select import IndexValues, book_values, load_index_values
from basis.db.enums import ClassificationMethod, Corpus
from basis.db.models import (
    Asset,
    Citation,
    Component,
    CorpusVersion,
    Correction,
    ExtractionField,
    Room,
)
from basis.db.models import Takeoff as TakeoffRow
from basis.db.repositories.activity_result import COMPLETED, ActivityResultRepository
from basis.db.repositories.asset import AssetRepository
from basis.db.repositories.extraction import ExtractionRepository
from basis.db.repositories.room import RoomRepository
from basis.db.repositories.study import StudyRepository
from basis.db.repositories.study_event import StudyEventRepository
from basis.db.session import session_scope
from basis.domain import (
    component_age,
    counted_items,
    price_overrides,
    removals,
    renovations,
    site_items,
    traced,
)
from basis.domain import measure_drafts as md
from basis.domain.cost_table import CostTable, cost_table_for
from basis.domain.cost_trail import (
    TrailContext,
    engineer_trail,
    priced_trail,
    quantity_block,
    same_item_trail,
    structure_block,
    structure_residual_trail,
)
from basis.domain.costs import (
    DEFAULT_COST_BASIS,
    CostBasis,
    CostError,
    CostEstimate,
    Markup,
    MissingCostRow,
    NeedsQuantity,
    estimate_cost,
    year_factor_index,
)
from basis.domain.cross_validation import cross_validate
from basis.domain.intake import StudyIntake
from basis.domain.measurements import (
    NEEDS_MEASUREMENT,
    PROPERTY_LABELS,
    BuildingMeasurements,
    CostIndex,
    Derived,
    RoomArea,
    measurements_from_fields,
    property_missing,
    property_quantities,
    resolve_cost_index,
    room_areas,
)
from basis.domain.money_inputs import (
    GUESSED_RUNS,
    MISSING_INPUT,
    REASON_PREFIX,
    missing,
    with_missing_input,
)
from basis.domain.rooms import guidance_for, typical_area_sf
from basis.domain.rules import RECOVERY_YEARS, PropertyClass, check_property_class, lookup
from basis.domain.structure import (
    STRUCTURE_LABELS,
    BuildingRcn,
    ConcealedRow,
    CostApproach,
    ItemizedRow,
    ModelOverride,
    StructureInputs,
    building_rcn,
    carve_out,
    carved_small_systems,
    concealed_rows,
    cost_approach_from_fields,
    inside_model,
    overhead_markup,
    small_system_inputs,
    small_system_rows,
    split_building,
)
from basis.domain.takeoffs import Method, Takeoff, estimate_quantity, takeoff_key
from basis.domain.validators import validate_classification
from basis.errors.codes import E
from basis.evidence.input_records import record_input_blockers
from basis.evidence.pricing import pricing_method
from basis.evidence.result import concealed_label
from basis.llm.cost import cost_usd
from basis.llm.errors import ProviderAccountError
from basis.llm.provider import Budget
from basis.vision.rooms import is_room_inventory, is_room_manual
from basis.workflow.contracts import CorrectionInput, ProcessAssetsInput, ProcessAssetsOutput

ACTIVITY: Final = "process_assets"
# The concealed rows' synthetic component ids (they have no component row): one per label.
STRUCTURE_NAMESPACE: Final = uuid.UUID("5a1f0d6e-7c3b-4b2e-9c1d-2f6e8a9b0c11")

logger = logging.getLogger(__name__)

# The review reason of a cost row priced on an extrapolated year index (the catalogue's
# COST_YEAR_INDEX_MISSING), and when it is a value converted from another public series
# (COST_YEAR_INDEX_CONVERTED).
EXTRAPOLATED_REASON: Final = "cost:YEAR_INDEX_MISSING"
CONVERTED_REASON: Final = "cost:YEAR_INDEX_CONVERTED"
# The study's ZIP was skipped for a location factor because its row is in another state
# (the catalogue's COST_LOCATION_STATE_MISMATCH, EVAL_REPORT 89).
LOCATION_MISMATCH_REASON: Final = "cost:LOCATION_STATE_MISMATCH"
# Review reasons the pricing, the structure model and a traced measurement write:
# recomputed by every pricing, so a carried classification (a reprice) drops them and keeps
# the classification's own.
PRICING_REASON_PREFIXES: Final = ("cross:", "cost:", "takeoff:", "structure:", "measure:")
# Written on a carried asset's takeoff inputs: the asset its classification came from.
CARRIED_CLASSIFICATION: Final = "carried_classification"
# Written on the concealed rows' takeoff inputs when the engineer set the square-foot model.
STRUCTURE_MODEL_INPUT: Final = "structure_model"


# A room-level row of a room whose photographs mix the acquisition and a project
# (the catalogue's CHECK_RENOVATION_ROOM_MIXED).
ROOM_MIXED_REASON: Final = "renovation:ROOM_MIXED"


def _renovation_inputs(prepared: _Prepared, project: str | None) -> dict[str, Any]:
    """What a row's takeoff records of the renovations: the version read with them (every
    row, only when the study has renovations) and the project it belongs to."""
    out: dict[str, Any] = {}
    if prepared.renovations_version is not None:
        out[renovations.VERSION_INPUT] = prepared.renovations_version
    if project is not None:
        out[renovations.PROJECT_INPUT] = project
    return out


def structure_id(label: str) -> uuid.UUID:
    return uuid.uuid5(STRUCTURE_NAMESPACE, label)


METHODS: Final = {
    "rule": ClassificationMethod.RULE,
    "cache": ClassificationMethod.CACHE,
    "llm": ClassificationMethod.LLM,
}


@dataclass(frozen=True, slots=True)
class Override:
    """An engineer's correction of the rejected revision's asset for this component."""

    old: Asset
    after: dict[str, Any]


class ProcessAssets:
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    @activity.defn(name="process_assets")
    async def run(self, input: ProcessAssetsInput) -> ProcessAssetsOutput:
        """Read, then classify with no database connection held, then write.

        The classification is minutes of model calls (EVAL_REPORT 27.8: 359 calls, about
        three minutes). It runs between two short sessions, as ``analyze_photo`` and
        ``extract_fields`` run their model calls: before EVAL_REPORT section 32 it ran
        inside ``run_once``'s transaction, which held a pooled connection (and the
        activity key's row lock) for the whole classification, while every classifier
        search needed a second connection from the same pool (``DB_POOL_SIZE``, no
        overflow); under load the worker's pool ran dry (section 32.4).
        """
        study_id = parse_uuid(input.study_id, "study_id")
        prepared: _Prepared | None = None
        async with session_scope(self._deps.sessionmaker) as session:
            claimed = await ActivityResultRepository(session).get(input.idempotency_key)
            if claimed is None or claimed.status != COMPLETED:
                prepared = await _prepare(self._deps, session, study_id, input)
        results: dict[uuid.UUID, ClassificationResult] = {}
        if prepared is not None:
            await _ensure_cost_year(self._deps, prepared)
            try:
                results = await _classify_all(
                    [*prepared.views.values(), *prepared.structure_views.values()],
                    prepared.ctx,
                    self._deps.settings.classify_concurrency,
                )
            except ProviderAccountError as exc:
                raise provider_failure(exc, f"assets of study {study_id}") from exc

        async def work(session: AsyncSession) -> ProcessAssetsOutput:
            existing = await AssetRepository(session).list_for_revision(study_id, input.revision)
            if existing or prepared is None:
                # Written by an earlier execution for the same revision (a replay, a reset,
                # or a concurrent attempt that won the key's lock): nothing is recomputed.
                return ProcessAssetsOutput(
                    assets=sum(a.component_id is not None for a in existing),
                    needs_review=sum(a.needs_review for a in existing),
                    concealed=sum(a.component_id is None for a in existing),
                )
            out = await _write(self._deps, session, study_id, input, prepared, results)
            # Every blocker of the revision, recorded for the operators with the firm, the
            # person, the study and its files (EVAL_REPORT 78); never fails the activity.
            await record_input_blockers(session, study_id, input.revision, self._deps.settings)
            return out

        return await run_once(
            self._deps,
            name=ACTIVITY,
            key=input.idempotency_key,
            output_type=ProcessAssetsOutput,
            work=work,
        )


@dataclass(frozen=True, slots=True)
class _Prepared:
    """What the classification and the write need, read in one short session (the rows
    stay readable after it closes: ``expire_on_commit=False``)."""

    components: list[Component]
    rooms: dict[uuid.UUID, Room]
    overrides: dict[uuid.UUID, Override]
    views: dict[uuid.UUID, ComponentView]
    ctx: ClassifyContext
    budget: Budget
    # The appraisal's measurements (None when no extraction has fields, or when neither
    # TAKEOFF_AREAS=appraisal nor COST_INDEX=study needs them).
    measurements: BuildingMeasurements | None = None
    # The study's intake (None for a study started before it was required).
    intake: StudyIntake | None = None
    # The property class the classification ran with (the intake's use, else the setting).
    property_class: PropertyClass = "residential_rental"
    # The appraisal's cost approach and related fields for the structure model (None when
    # STRUCTURE_STEP=off or no extraction has fields).
    cost_approach: CostApproach | None = None
    # The concealed rows' classification views, keyed by ``structure_id(label)``.
    structure_views: dict[uuid.UUID, ComponentView] = field(default_factory=dict)
    # An engineer's corrections of the rejected revision's concealed rows, by label.
    structure_overrides: dict[str, Override] = field(default_factory=dict)
    # ``studies.intake_version`` of the intake read with it (None without an intake),
    # written on every cost trail.
    intake_version: int | None = None
    # A reprice (``reprice`` or ``structure_model`` correction): the rejected revision's
    # asset each component's classification is carried from, by component id, and each
    # concealed row's, by label, with the takeoff key the old asset was measured under.
    carried: dict[uuid.UUID, Asset] = field(default_factory=dict)
    carried_keys: dict[uuid.UUID, str] = field(default_factory=dict)
    carried_structure: dict[str, Asset] = field(default_factory=dict)
    carried_citations: dict[uuid.UUID, list[Citation]] = field(default_factory=dict)
    # The engineer's square-foot model (a ``structure_model`` correction).
    model_override: ModelOverride | None = None
    # EVAL_REPORT 102: the engineer's line annotations (ages, removals) carried and corrected
    # (:mod:`basis.activities.line_annotations`), which project each component belongs to, and the
    # renovations version read with the projects (None: the study has no renovations).
    annotations: line_annotations.Annotations = field(default_factory=line_annotations.Annotations)
    membership: renovations.Membership = field(
        default_factory=lambda: renovations.Membership({}, frozenset())
    )
    renovations_version: int | None = None
    # EVAL_REPORT 110 (basis.activities.draft_inputs): the shell the exterior drafts come from
    # (MEASURE_DRAFTS_EXTERIOR) or why there is none, and each room's draft
    # (MEASURE_DRAFTS_INTERIOR), by room id. Empty with the settings off.
    exterior: md.ShellSource | None = None
    exterior_reason: str | None = None
    room_drafts: dict[uuid.UUID, md.RoomDraft] = field(default_factory=dict)
    # EVAL_REPORT 119 (basis.activities.item_links): the engineer's links between rows (the
    # same item as another row, or its own item), carried and corrected.
    links: item_links.Links = field(default_factory=item_links.Links)
    # EVAL_REPORT 123: the components whose row carried an opening's count in the revision
    # these rows descend from (:func:`_opening_carriers`): they keep the carry. Empty with
    # COUNTED_ITEMS=per_group.
    opening_carriers: frozenset[uuid.UUID] = frozenset()


async def _ensure_cost_year(deps: Deps, prepared: _Prepared) -> None:
    """Ask the index sources for the study's cost year when the store lacks it (EVAL_REPORT
    77), before anything is priced and with no database connection held.

    The year and location are chosen exactly as pricing chooses them (:meth:`TakeoffPlan.build`
    over the store's values: the intake's placed-in-service year, else the appraisal's
    effective date, else ``COST_YEAR``). When that year has no published index loaded, the
    refresh job runs once (``trigger = study``): every enabled source is asked for every year
    it offers that the store lacks, each attempt a ``cost_index_runs`` row, bounded by
    ``COST_INDEX_FETCH_TIMEOUT_S``. ``_write`` then reads the store again, so the study prices
    with the fetched value. A source that cannot answer (offline, no page yet, a parse
    failure) leaves the year missing: the study prices at the latest loaded index and every
    row is flagged ``cost:YEAR_INDEX_MISSING``, as before; the fetch never fails the study.
    Skipped when ``COST_INDEX_FETCH`` is off (the default in test only).
    """
    settings = deps.settings
    if settings.cost_index_fetching == "off" or settings.cost_index != "study":
        return
    async with session_scope(deps.sessionmaker) as session:
        values = await load_index_values(session, settings)
    plan = TakeoffPlan.build(
        settings,
        prepared.measurements,
        list(prepared.rooms.values()),
        intake=prepared.intake,
        values=values,
    )
    year = plan.index.year
    if year is None or not year.extrapolated:
        return
    from basis.costs.refresh import refresh

    try:
        async with heartbeating(f"cost index {plan.index.cost_year}"):
            reports = await refresh(deps.sessionmaker, settings, trigger="study")
    except Exception:  # noqa: BLE001 - pricing goes on with the flagged rule
        logger.warning(
            "cost index fetch for a study failed; pricing at the latest loaded index",
            extra={"cost_year": plan.index.cost_year, "error_code": E.COST_INDEX_FETCH_FAILED},
            exc_info=True,
        )
        return
    logger.info(
        "cost index fetched for a study's cost year",
        extra={
            "cost_year": plan.index.cost_year,
            "runs": [(r.source, r.status, r.rows_added) for r in reports],
        },
    )


async def _prepare(
    deps: Deps, session: AsyncSession, study_id: uuid.UUID, input: ProcessAssetsInput
) -> _Prepared | None:
    """The revision's components, rooms, corrections and classification context; None when
    the revision already has assets (an earlier execution wrote them). Refuses up front,
    before any model call, when the worst case of the model's components exceeds the
    budget."""
    assets = AssetRepository(session)
    if await assets.list_for_revision(study_id, input.revision):
        return None
    settings = deps.settings
    rooms_repo = RoomRepository(session)
    components = asset_components(await rooms_repo.components(study_id, input.revision))
    rooms = {r.id: r for r in await rooms_repo.list_for_revision(study_id, input.revision)}
    measurements = None
    cost_approach = None
    fields = await study_fields(session, study_id, input.revision)
    if fields and (settings.takeoff_areas == "appraisal" or settings.cost_index == "study"):
        read = measurements_from_fields(fields, sketch_tolerance=settings.sketch_tolerance)
        measurements = None if read.is_empty else read
    if fields and settings.structure_step == "on":
        cost_approach = cost_approach_from_fields(fields)
    study = await StudyRepository(session).get(study_id)
    intake = None if study is None else study.intake
    # Read with the intake, from the same row: the version the trail names is the one
    # priced from.
    intake_version = None if study is None or intake is None else study.intake_version
    # An engineer's earlier correction of a row stands until changed (EVAL_REPORT 114).
    standing = (
        await standing_corrections.load(session, study_id, input.revision, components)
        if settings.corrections_stand
        else standing_corrections.Standing()
    )
    overrides, structure_overrides = await _overrides(
        assets, study_id, components, input.corrections, standing
    )
    annotations = await line_annotations.load(
        session, study_id, input.revision, components, input.corrections
    )
    links = await item_links.load(session, study_id, input.revision, components, input.corrections)
    opening_carriers: frozenset[uuid.UUID] = frozenset()
    if settings.counted_items != "per_group":
        opening_carriers = await _opening_carriers(session, study_id, input.revision, components)
    membership = renovations.Membership({}, frozenset())
    renovations_version: int | None = None
    if study is not None and study.renovations is not None:
        renovations_version = study.renovations_version
        room_photos: dict[uuid.UUID, list[uuid.UUID]] = {}
        for assignment in await rooms_repo.photo_rooms(study_id, input.revision):
            room_photos.setdefault(assignment.room_id, []).append(assignment.document_id)
        membership = renovations.membership(
            [(c.id, c.document_id, c.room_id) for c in components],
            room_photos,
            study.renovations.photo_projects(),
        )
    property_class, _ = property_class_for(intake, settings)
    carry, model_override = _rebuild(study_id, input.revision, input.corrections)
    carried: _Carried = _Carried()
    if carry:
        carried = await _carried(
            session,
            assets,
            study_id,
            input.revision - 1,
            components,
            overrides,
            structure_overrides,
            property_class,
            settings,
        )
    views = {
        c.id: component_view(c, rooms.get(c.room_id) if c.room_id else None, property_class)
        for c in components
        if c.id not in overrides and c.id not in carried.assets
    }
    # The structure model's concealed rows, classified like any component (a rule hit, or a
    # firm convention): one view per label when the appraisal gives the model its inputs.
    structure_views: dict[uuid.UUID, ComponentView] = {}
    if settings.structure_step == "on" and (measurements is not None or cost_approach is not None):
        structure_views = {
            structure_id(label): ComponentView(
                component_id=str(structure_id(label)),
                label=label,
                attachment="permanent",
                property_class=property_class,
            )
            for label in STRUCTURE_LABELS
            if label not in carried.structure
        }
    # Every component's label, not only the rules table's misses: a convention beats a
    # rule row (docs/review_2026-10-15/CLASSIFICATION_CONVENTIONS.md section 2), and the
    # tiers of section 9 need every row of the firm with the label, whatever its material,
    # attachment and room. The concealed rows' labels too: their rulings are conventions.
    labels = {v.label for v in (*views.values(), *structure_views.values())}
    org_id = None if study is None else study.org_id
    conventions = ConventionIndex()
    if org_id is not None:
        rows = await ClassificationCacheRepository(session).get_for_labels(org_id, labels)
        conventions = ConventionIndex(rows)
    reference_version, study_version = await corpus_versions(session, study_id)
    budget = Budget(remaining_usd=max(input.budget_remaining_usd, 0.0))
    origin = await call_origin(session, study_id)
    ctx = ClassifyContext(
        study_id=str(study_id),
        property_class=property_class,
        budget=budget,
        call=origin.context(study_id, ACTIVITY, budget, deps.ledger(), revision=input.revision),
        store=deps.chunk_store,
        reference_version_id=reference_version,
        study_version_id=study_version,
        provider=deps.chat_provider,
        cache=conventions,
        org_id=org_id,
        model=settings.classify_model,
        price=cost_usd,
        reasoning_effort=settings.classify_reasoning_effort,
        search=(
            None
            if deps.chunk_store is None
            else deps.retrieval_deps().classifier_search(deps.chunk_store)
        ),
    )
    residual = [
        v for v in (*views.values(), *structure_views.values()) if route(v, ctx)[0] == "llm"
    ]
    if residual and deps.chat_provider is not None:
        worst = round(len(residual) * ctx.limits.worst_case_usd(ctx.reserve_usd_per_call), 6)
        if worst > input.budget_remaining_usd:
            raise budget_exceeded(
                f"{len(residual)} components need the model (up to ${worst}); "
                f"${input.budget_remaining_usd:.4f} remains",
                E.BUDGET_CLASSIFY,
            )
    exterior: md.ShellSource | None = None
    exterior_reason: str | None = None
    if settings.measure_drafts_exterior:
        exterior, exterior_reason = await draft_inputs.exterior_source(session, study_id)
    drafted_rooms: dict[uuid.UUID, md.RoomDraft] = {}
    if settings.measure_drafts_interior:
        drafted_rooms = await draft_inputs.room_drafts(
            session, study_id, input.revision, rooms, input.room_drafts
        )
    return _Prepared(
        components,
        rooms,
        overrides,
        views,
        ctx,
        budget,
        measurements,
        intake,
        property_class,
        cost_approach,
        structure_views,
        structure_overrides,
        intake_version,
        carried.assets,
        carried.keys,
        carried.structure,
        carried.citations,
        model_override,
        annotations,
        membership,
        renovations_version,
        exterior=exterior,
        exterior_reason=exterior_reason,
        room_drafts=drafted_rooms,
        links=links,
        opening_carriers=opening_carriers,
    )


def property_class_for(intake: StudyIntake | None, settings: Settings) -> tuple[PropertyClass, str]:
    """``(property class, its source)``: the intake's ``property_use`` (the taxpayer's
    answer: 27.5 or 39 years, BASIS_RESEARCH section 4), else the ``PROPERTY_CLASS``
    setting for a study that has no intake."""
    if intake is not None:
        return check_property_class(intake.property_use.value), "intake property_use"
    return settings.property_class, "PROPERTY_CLASS setting"


async def study_fields(
    session: AsyncSession, study_id: uuid.UUID, revision: int
) -> list[ExtractionField]:
    """The revision's extraction fields, several extractions in document order."""
    repo = ExtractionRepository(session)
    rows: list[ExtractionField] = []
    for extraction in await repo.list_for_revision(study_id, revision):
        rows.extend(await repo.fields(extraction.id))
    return rows


async def study_measurements(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    *,
    sketch_tolerance: Decimal | None = None,
) -> BuildingMeasurements | None:
    """The appraisal measurements of the revision's extraction fields; None when no
    extraction of the revision has a usable field. Several extractions (a UAD 3.6 XML
    and its PDF) are read in document order, the first value of each field winning. The
    intake's own values (placed-in-service date, state) are not fields: ``TakeoffPlan``
    puts them ahead of these when it resolves the cost index.
    """
    repo = ExtractionRepository(session)
    rows = []
    for extraction in await repo.list_for_revision(study_id, revision):
        rows.extend(await repo.fields(extraction.id))
    if not rows:
        return None
    measurements = measurements_from_fields(rows, sketch_tolerance=sketch_tolerance)
    return None if measurements.is_empty else measurements


async def _write(
    deps: Deps,
    session: AsyncSession,
    study_id: uuid.UUID,
    input: ProcessAssetsInput,
    prepared: _Prepared,
    results: dict[uuid.UUID, ClassificationResult],
) -> ProcessAssetsOutput:
    """Measure, price, cross-check and write every component (module doc, steps 2-5)."""
    settings = deps.settings
    property_class = prepared.property_class
    components, rooms, overrides = prepared.components, prepared.rooms, prepared.overrides
    assets = AssetRepository(session)
    budget = prepared.budget
    table = cost_table_for(settings.cost_table_path)
    build = functools.partial(
        TakeoffPlan.build,
        settings,
        prepared.measurements,
        list(rooms.values()),
        intake=prepared.intake,
        values=await load_index_values(session, settings),
        exterior=prepared.exterior,
        exterior_reason=prepared.exterior_reason,
        room_drafts=prepared.room_drafts,
    )
    # The shell's drafts measure its outlines (geometry, as an engineer's trace: off the event
    # loop; about 0.2 ms on the client's 24-corner shell, EVAL_REPORT 110.5).
    plan = await asyncio.to_thread(build) if prepared.exterior is not None else build()
    context = TrailContext(prepared.intake_version, property_class, pricing_method(settings))
    measured: dict[tuple[str, str], uuid.UUID] = {}
    cache_hits: Counter[str] = Counter()
    needs_review = 0
    itemized: list[ItemizedRow] = []
    # The structure model's inputs and building RCN, before the loop: a row inside the model
    # carries the model's general contractor's O&P pro rata (STRUCTURE_MODEL.md section 9.3).
    structure: StructureInputs | None = None
    building: BuildingRcn | None = None
    markup: Markup | None = None
    if prepared.structure_views or prepared.carried_structure:
        structure = _structure_inputs(prepared, plan, settings)
        building = _building(structure)
        if building is not None and settings.structure_overhead_allocation == "pro_rata":
            markup = overhead_markup(building.model)
    # A quantity measured once per property or room is carried by the first row of its kind;
    # the components are ordered by (document, label, id) with ids new on every revision, so the
    # row the engineer verified, measured or typed could come second and the other row price
    # today's formula (or a draft) beside the engineer's quantity: the roof counted twice
    # (EVAL_REPORT 110.6.1). The rows carrying an engineer's quantity go first, always (stable:
    # every other row keeps its order, so a study with no quantity correction is unchanged).
    components = sorted(components, key=lambda c: not _quantity_override(overrides.get(c.id)))
    # EVAL_REPORT 119: which rows are one item (a driveway four photo groups show). A row that
    # is another row's item is written after the row that carries it (stable: with no shared
    # item, every row keeps its place).
    # EVAL_REPORT 120: an opening seen inside and outside is one of those items, and the row
    # that carries it holds the count of the side that counts more (``totals``).
    items, counted = _counted_plan(
        prepared,
        plan,
        results,
        settings.counted_items,
        components,
        _item_plan(prepared, plan, results, settings.site_items, components),
    )
    # A row suggested to be the item of a row that comes after it (the outside row with the
    # largest count, EVAL_REPORT 120) is written after that row too: it names its asset.
    place = {c.id: n for n, c in enumerate(components)}
    late = {r for r, named in items.suggested.items() if place.get(named, -1) > place.get(r, -1)}
    components = sorted(components, key=lambda c: 2 * (c.id in items.followers) + (c.id in late))
    written: dict[uuid.UUID, _Written] = {}
    for component in components:
        heartbeat(str(component.id))
        room = rooms.get(component.room_id) if component.room_id else None
        override = overrides.get(component.id)
        old = prepared.carried.get(component.id)
        if override is not None:
            asset, rule_key, extra_inputs = await _write_manual(
                assets, component, input.revision, override, property_class, room
            )
            await _record_override(session, study_id, asset, override, input.revision)
            citations: tuple[VerifiedCitation, ...] = ()
        elif old is not None:
            asset = await _write_carried(
                assets, input.revision, old, component.id, prepared.carried_citations
            )
            rule_key = prepared.carried_keys.get(component.id)
            extra_inputs = {CARRIED_CLASSIFICATION: _carried_record(old)}
            citations = ()
        else:
            result = results[component.id]
            if result.cache_key is not None:
                cache_hits[result.cache_key] += 1
            asset = await _write_classified(assets, component, input.revision, result)
            rule_key, extra_inputs = result.rule_key, {}
            citations = result.citations
        member = items.followers.get(component.id)
        host = written.get(member.host) if member is not None else None
        with_item: dict[str, Any] | None = None
        if member is not None and host is not None:
            # Another row's item, seen in another photograph: no quantity of its own.
            takeoff, draft = _item_takeoff(component, rule_key, member, host), None
            with_item = {
                "role": "with",
                "asset": str(host.asset_id),
                "component": str(member.host),
                "by": member.by,
                "rule": member.rule,
            }
            if _quantity_override(override):
                # The engineer's link says the other row's quantity is this item's: the
                # quantity standing on this row is set aside while the link stands.
                with_item["quantity_set_aside"] = True
        else:
            takeoff, draft = _draft_takeoff(component, room, rule_key, plan, measured, asset.id)
        # EVAL_REPORT 120: the row that carries an opening's count for the property.
        total = None if with_item is not None else counted.totals.get(component.id)
        if total is not None:
            extra_inputs = {**extra_inputs, counted_items.COUNTED_INPUT: total.record()}
            if total.engineer_count is None:
                # The rest of the property's count: what the rows apart do not hold.
                takeoff = _counted_once(takeoff, total, _apart_words(total, components, rooms))
        measure_reasons: list[str] = []
        # A row priced on Basis's draft (EVAL_REPORT 110): its record, its shape when it has
        # one (the measure tool draws it), and the draft's review flag.
        draft_record: dict[str, Any] | None = None
        if draft is not None:
            draft_record = draft.record
            measure_reasons = [md.DRAFT_UNVERIFIED]
            if draft.measurement is not None and draft.shape is not None:
                extra_inputs = {**extra_inputs, traced.MEASUREMENT: draft.measurement}
                measure_reasons += _measure_flags(draft.shape, prepared, settings)
        if with_item is not None:
            pass  # no quantity of its own
        elif override is not None and traced.MEASUREMENT in override.after:
            # The engineer's traced shape (EVAL_REPORT 97): geometry, so off the event loop.
            shape = await asyncio.to_thread(check_measurement, override.after)
            assert shape is not None
            if draft is not None and shape.by_model and shape.verified is not True:
                # Basis's draft sent back as it was, not verified: it stays the draft.
                pass
            else:
                takeoff = traced_by_engineer(takeoff, shape)
                if draft is not None and draft.factor != 1 and md.descends_from_draft(shape):
                    # The outline is what the engineer checked; the slope or the openings
                    # stay the draft's (basis.domain.measure_drafts, "Verifying").
                    takeoff = _with_factor(takeoff, draft.factor, draft.record)
                extra_inputs = {**extra_inputs, traced.MEASUREMENT: shape.record()}
                measure_reasons = _measure_flags(shape, prepared, settings)
                if draft_record is not None:
                    draft_record = md.resolved(
                        draft_record,
                        verified=shape.by_model and shape.verified is True,
                        by="engineer",
                        quantity=f"{takeoff.quantity} {takeoff.unit}",
                    )
        elif override is not None and check_quantity(override.after) is not None:
            takeoff = measured_by_engineer(takeoff, override.after)
            if draft is not None and draft_record is not None:
                # The engineer's typed quantity replaces the draft; the draft (and its shape)
                # is kept on its record.
                draft_record = md.resolved(
                    draft_record,
                    verified=False,
                    by="engineer",
                    quantity=f"{takeoff.quantity} {takeoff.unit}",
                )
                if draft.measurement is not None:
                    draft_record["measurement"] = draft.measurement
                    extra_inputs = {
                        k: v for k, v in extra_inputs.items() if k != traced.MEASUREMENT
                    }
                measure_reasons = []
            if total is not None and total.engineer_count is not None:
                # The engineer's count on the row that carries an opening: it is what the
                # row is priced at, and the photographs' two counts stay beside it.
                takeoff = replace(
                    takeoff,
                    formula=f"{takeoff.formula}; "
                    f"{total.formula(_apart_words(total, components, rooms))}",
                )
            priced_count = counted.counts.get(component.id)
            if priced_count is not None and takeoff.inputs.get("count") != priced_count:
                # What the row is priced at is the engineer's number: it is the row's count
                # for anything that counts the property's openings (EVAL_REPORT 123.7).
                takeoff = replace(
                    takeoff,
                    inputs={
                        **takeoff.inputs,
                        "own_count": takeoff.inputs.get("count"),
                        "count": priced_count,
                    },
                )
        if with_item is not None:
            # No dollars of its own either: the cost table is not asked (EVAL_REPORT 119).
            cost, priced_per, not_priced = None, None, None
        else:
            cost, priced_per, not_priced = _cost(
                takeoff,
                plan.index,
                table,
                component.label,
                settings.cost_basis,
                markup if inside_model(component.label) else None,
            )
        # The engineer's unit price (module doc): the table's pricing is kept as ``replaced``.
        price = None if with_item is not None else price_overrides.active(component.raw)
        table_priced = (cost, priced_per, not_priced)
        engineer: CostEstimate | None = None
        if price is not None and not isinstance(takeoff.inputs.get(MISSING_INPUT), str):
            engineer = price_overrides.estimate(
                takeoff,
                price,
                cost_year=plan.index.cost_year,
                replaced=_source_row(takeoff, cost, not_priced),
            )
            cost, priced_per, not_priced = engineer, None, None
        issues = [
            i
            for i in cross_validate(
                section=asset.irs_section,
                bucket=asset.bucket,
                takeoff=takeoff,
                cost=cost,
                priced_per=priced_per,
            )
            if i.needs_review
            # A row not priced for a named reason is not a missing cost row; nor is a row
            # that is another row's item.
            and not ((not_priced is not None or with_item is not None) and i.code in UNPRICED_CODES)
        ]
        extra_reasons = [f"cross:{i.code}" for i in issues]
        if not_priced is not None:
            extra_reasons.insert(0, not_priced.reason)
        indexed = cost is not None and engineer is None  # the index priced the dollars
        if indexed and cost is not None and cost.year_assumption is not None:
            # The cost year has no published index loaded (COST_INDICES.md section 4): the
            # dollars stand on the latest index until the firm supplies the year's.
            extra_reasons.append(EXTRAPOLATED_REASON)
        elif indexed and plan.index.year_conversion is not None:
            extra_reasons.append(CONVERTED_REASON)
        if indexed and plan.index.location_mismatch is not None:
            extra_reasons.append(LOCATION_MISMATCH_REASON)
        project = prepared.membership.projects.get(component.id)
        if component.document_id is None and component.room_id in prepared.membership.mixed_rooms:
            # A room mixing the acquisition's photographs and a project's (EVAL_REPORT 102).
            extra_reasons.append(ROOM_MIXED_REASON)
        if takeoff.inputs.get("quantity_bound") == "upper":
            # A derived quantity that is an upper bound (landscaping = the whole unbuilt
            # lot): priced, but the engineer must confirm or measure it.
            extra_reasons.append("takeoff:upper_bound")
        # The traced measurement's flags (basis.domain.traced.review_flags): for the reviewer,
        # never a change of the quantity.
        extra_reasons += measure_reasons
        if total is not None and total.summed:
            # A sum of several photograph groups whose views may overlap: the engineer's to
            # confirm or correct, in this one place.
            extra_reasons.append(counted_items.SUMMED_REASON)
        if total is not None and total.below:
            extra_reasons.append(counted_items.BELOW_REASON)
        if with_item is None and (
            component.id in counted.not_subtracted or (total is not None and total.not_subtracted)
        ):
            # An engineer's quantity that is not a count cannot be taken out of the
            # property's count: said on that row and on the row that carries the count.
            extra_reasons.append(counted_items.NOT_SUBTRACTED_REASON)
        if component.id in counted.over and with_item is None:
            # Rows an engineer decided that together count more than the property: nothing
            # of theirs is changed, and each says the rows may show the same openings.
            extra_reasons.append(counted_items.OVER_REASON)
        if with_item is not None:
            extra_inputs = {**extra_inputs, site_items.ITEM_INPUT: with_item}
        else:
            carried_rows = items.carried.get(component.id)
            if carried_rows:
                extra_inputs = {
                    **extra_inputs,
                    site_items.ITEM_INPUT: {
                        "role": "carrier",
                        "components": [str(c) for c in carried_rows],
                        "by": sorted({items.followers[c].by for c in carried_rows}),
                    },
                }
            named = items.suggested.get(component.id)
            first = written.get(named) if named is not None else None
            if named is not None and first is not None:
                # Probably the same item as an earlier row of the label: said, not applied.
                extra_inputs = {
                    **extra_inputs,
                    site_items.SUGGESTED_INPUT: {
                        "asset": str(first.asset_id),
                        "component": str(named),
                    },
                }
                extra_reasons.append(site_items.SUGGESTED_REASON)
        link = prepared.links.records.get(component.id)
        if link is not None:
            extra_inputs = {**extra_inputs, site_items.LINK_INPUT: link}
        if draft_record is not None:
            # Pricing rule (a): a pending draft's exposure, and whether it holds the report.
            if md.pending(draft_record):
                draft_record = md.priced(
                    draft_record,
                    None if cost is None else cost.total,
                    Decimal(str(settings.measure_draft_verify_usd)),
                )
            extra_inputs = {**extra_inputs, md.DRAFT: draft_record}
        if extra_reasons:
            reasons = [r for r in (asset.review_reason or "").split("; ") if r]
            reasons += extra_reasons
            asset.needs_review = True
            asset.review_reason = "; ".join(dict.fromkeys(reasons))
        takeoff_inputs = {
            **takeoff.inputs,
            "method": takeoff.method,
            "assumptions": list(takeoff.assumptions),
            **plan.study_inputs,
            **extra_inputs,
            **prepared.annotations.for_component(component.id),
            **_renovation_inputs(prepared, project),
        }
        await assets.add_takeoff(
            asset=asset,
            quantity=takeoff.quantity,
            unit=takeoff.unit,
            formula=takeoff.formula,
            inputs=takeoff_inputs,
        )
        source_row = _source_row(takeoff, cost, not_priced)
        quantity = quantity_block(takeoff, takeoff_inputs)
        table_cost, table_per, table_not = table_priced
        table_source = _source_row(takeoff, table_cost, table_not)
        trail = priced_trail(
            quantity,
            table_cost,
            plan.index,
            context=context,
            missing=None if table_cost is not None else table_source,
            priced_per=table_per,
        )
        written[component.id] = _Written(asset.id, takeoff.unit, takeoff.method)
        if with_item is not None and host is not None:
            source_row = f"same item as asset {host.asset_id}: its dollars are on that row"
            trail = same_item_trail(
                quantity,
                plan.index,
                context=context,
                item={k: with_item[k] for k in ("asset", "component", "by", "rule")},
            )
        if engineer is not None:
            assert price is not None
            trail = engineer_trail(
                quantity, engineer, plan.index, context=context, override=price, replaced=trail
            )
        elif price is not None:
            # Waiting for its quantity: unpriced, with the engineer's price on record.
            trail = {**trail, "override": price}
        zero = Decimal("0.00") if with_item is not None else None
        await assets.add_cost_estimate(
            asset=asset,
            unit_cost=None if cost is None else cost.unit_cost,
            total=zero if cost is None else cost.total,
            source_row=source_row,
            location_factor=plan.index.location_factor,
            cost_year=plan.index.cost_year,
            trail=trail,
        )
        for citation in citations:
            row = await assets.add_citation(
                asset=asset,
                chunk_id=citation.chunk_id,
                excerpt=citation.excerpt,
                verification_method=citation.method,
            )
            row.verified_at = datetime.now(UTC)
        needs_review += asset.needs_review
        if project is not None:
            # A project's row is the renovation's, not the acquisition's: the structure model
            # carves the building the taxpayer bought (EVAL_REPORT 102).
            continue
        if with_item is not None:
            continue  # the row that carries the item is the one the model carves
        itemized.append(
            # An unknown count credits nothing found (the study is withheld for it anyway).
            # A row of an opening counted once is the count it is priced at: the rest of the
            # property's on the carrying row, a row apart its own (EVAL_REPORT 123.7: the
            # carrying row's photograph count priced one lockset for two doors).
            ItemizedRow(
                component.label,
                None if cost is None else cost.total,
                counted.counts.get(component.id, _count(component) or 0),
            )
        )
    concealed = 0
    if structure is not None:
        concealed, flagged = await _write_structure(
            session,
            assets,
            study_id,
            input.revision,
            prepared,
            results,
            plan,
            table,
            itemized,
            settings,
            context,
            structure,
            building,
            markup,
        )
        needs_review += flagged
    await session.flush()
    if prepared.ctx.org_id is not None:
        await ClassificationCacheRepository(session).record_hits(prepared.ctx.org_id, cache_hits)
    return ProcessAssetsOutput(
        assets=len(components),
        needs_review=needs_review,
        cost_usd=round(budget.spent_usd, 6),
        concealed=concealed,
    )


async def _write_structure(
    session: AsyncSession,
    assets: AssetRepository,
    study_id: uuid.UUID,
    revision: int,
    prepared: _Prepared,
    results: dict[uuid.UUID, ClassificationResult],
    plan: TakeoffPlan,
    table: CostTable | None,
    itemized: list[ItemizedRow],
    settings: Settings,
    context: TrailContext,
    inputs: StructureInputs,
    building: BuildingRcn | None,
    markup: Markup | None,
) -> tuple[int, int]:
    """The structure model's concealed rows (docs/review_2026-10-15/STRUCTURE_MODEL.md
    sections 3.5-3.6): the building's RCN from the appraisal, split into the RSMeans
    components and carved against the itemized rows just written; one asset per residual
    (classified by the rules table through the same router as a component), its takeoff
    carrying the formula, inputs and assumptions, its cost the residual (or the cost
    table's row for a small system; the small systems inside the model are carved from
    their component like the itemized rows). Returns ``(rows written, rows needing review)``."""

    def price(
        label: str, takeoff: Takeoff
    ) -> tuple[CostEstimate | None, str | None, NotPriced | None]:
        return _cost(
            takeoff,
            plan.index,
            table,
            label,
            settings.cost_basis,
            markup if inside_model(label) else None,
        )

    small = small_system_inputs(inputs.measurements, inputs.cost_approach, itemized)
    small_priced: dict[str, Decimal | None] = {}
    for small_row in small_system_rows(small):
        estimate, _, _ = price(small_row.label, _small_takeoff(small_row))
        small_priced[small_row.label] = None if estimate is None else estimate.total
    carve = None
    if building is not None:
        carve = carve_out(
            split_building(building, inputs.split),
            [*itemized, *carved_small_systems(small_system_rows(small), small_priced)],
        )
    written = flagged = 0
    for row in concealed_rows(
        building, carve, inputs.living_area, small, inputs.split, inputs.specialties_residual
    ):
        result = results.get(structure_id(row.label))
        override = prepared.structure_overrides.get(row.label)
        carried = None if override is not None else prepared.carried_structure.get(row.label)
        if result is None and override is None and carried is None:
            continue
        heartbeat(f"structure:{row.label}")
        if carried is not None:
            reasons = _classification_reasons(carried)
        elif result is None or override is not None:
            reasons = []
        else:
            reasons = [r for r in (result.review_reason or "").split("; ") if r]
        reasons += list(row.review_reasons)
        takeoff = _small_takeoff(row)
        cost: CostEstimate | None = None
        priced_per: str | None = None
        if row.rcn is not None:
            unit_cost: Decimal | None = (
                (row.rcn / row.quantity).quantize(Decimal("0.01")) if row.quantity > 0 else row.rcn
            )
            total: Decimal | None = row.rcn
            source_row = row.source
            # The appraiser's cost new is a local figure (no location factor); the
            # square-foot model's took the study's factor (recorded on the row).
            location_factor: Decimal | None = (
                None
                if building is None or building.source == "appraisal_cost_approach"
                else inputs.location_factor
            )
            if building is not None and building.source == "square_foot_model":
                if plan.index.year_assumption is not None:
                    reasons.append(EXTRAPOLATED_REASON)
                elif plan.index.year_conversion is not None:
                    reasons.append(CONVERTED_REASON)
                if plan.index.location_mismatch is not None:
                    reasons.append(LOCATION_MISMATCH_REASON)
        else:
            # A small system: priced from the cost table's row for the label, like any
            # other label; without a row it stays unpriced with the reason.
            cost, priced_per, not_priced = price(row.label, takeoff)
            unit_cost = None if cost is None else cost.unit_cost
            total = None if cost is None else cost.total
            source_row = _source_row(takeoff, cost, not_priced)
            location_factor = plan.index.location_factor
            if not_priced is not None:
                reasons.append(not_priced.reason)
            elif cost is None:
                reasons.append(
                    "cross:COST_NEEDS_QUANTITY" if priced_per else "cross:COST_ROW_MISSING"
                )
            elif cost.year_assumption is not None:
                reasons.append(EXTRAPOLATED_REASON)
            elif plan.index.year_conversion is not None:
                reasons.append(CONVERTED_REASON)
            if cost is not None and plan.index.location_mismatch is not None:
                reasons.append(LOCATION_MISMATCH_REASON)
        extra_inputs: dict[str, Any] = {}
        if override is not None:
            # The engineer's correction of the rejected revision's row: their classification,
            # the model's quantity and cost (``_write_manual`` for a component's asset).
            old, after = override.old, override.after
            bucket = parse_bucket(after.get("bucket", old.bucket.value))
            if "recovery_period" in after:
                recovery = parse_recovery_period(after["recovery_period"])
            elif bucket is old.bucket:
                recovery = old.recovery_period
            elif bucket in RECOVERY_YEARS:
                recovery = RECOVERY_YEARS[bucket]
            else:
                raise validation_error(
                    f"asset {old.id}: a {bucket.value} correction needs recovery_period",
                    E.ASSETS_BUCKET_NEEDS_PERIOD,
                )
            section = after.get("irs_section", old.irs_section)
            asset = await assets.create(
                study_id=study_id,
                revision=revision,
                component_id=None,
                category=str(after.get("category", row.category)),
                bucket=bucket,
                recovery_period=recovery,
                irs_section=None if section is None else str(section),
                method=ClassificationMethod.MANUAL,
                confidence=1.0,
                needs_review=bool(reasons),
                review_reason="; ".join(dict.fromkeys(reasons)) or None,
            )
            extra_inputs = {"asset_correction": {"from_asset_id": str(old.id), "after": after}}
            await _record_override(session, study_id, asset, override, revision)
            needs_review = bool(reasons)
        elif carried is not None:
            needs_review = row.needs_review or bool(reasons)
            asset = await _write_carried(
                assets,
                revision,
                carried,
                None,
                prepared.carried_citations,
                reasons=reasons,
                needs_review=needs_review,
            )
            extra_inputs = {CARRIED_CLASSIFICATION: _carried_record(carried)}
        else:
            assert result is not None
            needs_review = result.needs_review or row.needs_review or bool(reasons)
            asset = await assets.create(
                study_id=study_id,
                revision=revision,
                component_id=None,
                category=row.category,
                bucket=result.bucket,
                recovery_period=result.recovery_period,
                irs_section=result.irs_section,
                method=METHODS[result.method],
                confidence=result.confidence,
                needs_review=needs_review,
                review_reason="; ".join(dict.fromkeys(reasons)) or None,
                convention=None if result.convention is None else dict(result.convention),
            )
        takeoff_inputs = {
            **row.inputs,
            **extra_inputs,
            "concealed": True,
            "label": row.label,
            "system": row.system,
            "component": row.component,
            "method": row.method,
            "assumptions": list(row.assumptions),
            "quantity_source": "structure_model",
            "structure_source": row.source,
            **plan.study_inputs,
            **prepared.annotations.for_label(row.label),
            **_renovation_inputs(prepared, None),
        }
        if prepared.model_override is not None:
            takeoff_inputs[STRUCTURE_MODEL_INPUT] = override_record(prepared.model_override)
        await assets.add_takeoff(
            asset=asset,
            quantity=row.quantity,
            unit=row.unit,
            formula=row.formula,
            inputs=takeoff_inputs,
        )
        quantity = quantity_block(takeoff, takeoff_inputs, row.assumptions)
        if row.rcn is not None:
            # A building residual: the square-foot model applied the study's index (its
            # year and location are recorded); the appraiser's cost new did not.
            trail = structure_residual_trail(
                quantity,
                unit_cost=unit_cost,
                total=total,
                cost_year=plan.index.cost_year,
                location_factor=location_factor,
                index=(
                    plan.index
                    if building is not None and building.source == "square_foot_model"
                    else None
                ),
                structure=structure_block(row, building),
                context=context,
            )
        else:
            trail = priced_trail(
                quantity,
                cost,
                plan.index,
                context=context,
                missing=None if cost is not None else source_row,
                priced_per=priced_per,
                structure=structure_block(row, None),
            )
        await assets.add_cost_estimate(
            asset=asset,
            unit_cost=unit_cost,
            total=total,
            source_row=source_row,
            location_factor=location_factor,
            cost_year=plan.index.cost_year,
            trail=trail,
        )
        for citation in (
            ()
            if result is None or override is not None or carried is not None
            else result.citations
        ):
            cited = await assets.add_citation(
                asset=asset,
                chunk_id=citation.chunk_id,
                excerpt=citation.excerpt,
                verification_method=citation.method,
            )
            cited.verified_at = datetime.now(UTC)
        written += 1
        flagged += needs_review
    return written, flagged


def asset_components(components: list[Component]) -> list[Component]:
    """The rows assets are built from: a room's inventory rows when it has any, else its
    per-photo rows (and the rows of no room), and always the components an engineer added
    to a room (``room_component`` corrections: not counted by any other row). An inventory
    row whose room is gone (none in this revision) is ignored."""
    reconciled = {
        c.room_id
        for c in components
        if c.room_id is not None and is_room_inventory(c.raw, c.document_id)
    }
    return [
        c
        for c in components
        if is_room_manual(c.raw, c.document_id)
        or (
            c.room_id in reconciled
            if is_room_inventory(c.raw, c.document_id)
            else c.room_id is None or c.room_id not in reconciled
        )
    ]


def component_view(component: Component, room: Room | None, property_class: str) -> ComponentView:
    raw = component.raw if isinstance(component.raw, dict) else {}
    notes = raw.get("notes")
    guidance = guidance_for(room.room_type if room else None)
    return ComponentView(
        component_id=str(component.id),
        label=component.label,
        material=component.material,
        attachment=component.attachment,
        room_type=room.room_type if room else None,
        room_name=room.name if room else None,
        property_class=property_class,  # type: ignore[arg-type]
        count=_count(component) or 1,  # context for the classifier only; never priced
        notes=notes[:2000] if isinstance(notes, str) else None,
        room_guidance=guidance.guidance if guidance.found else None,
    )


def _count(component: Component) -> int | None:
    """The component's count, or None when it has none (a missing or invalid count is not
    taken as 1: EVAL_REPORT 78)."""
    raw = component.raw if isinstance(component.raw, dict) else {}
    count = raw.get("count")
    return count if isinstance(count, int) and not isinstance(count, bool) and count >= 1 else None


async def corpus_versions(
    session: AsyncSession, study_id: uuid.UUID
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """``(newest published reference version, newest study version)``; ``None`` if absent."""
    reference = await session.scalar(
        select(CorpusVersion.id)
        .where(
            CorpusVersion.corpus == Corpus.REFERENCE.value,
            CorpusVersion.published_at.is_not(None),
        )
        .order_by(CorpusVersion.version.desc())
        .limit(1)
    )
    study = await session.scalar(
        select(CorpusVersion.id)
        .where(CorpusVersion.corpus == Corpus.STUDY.value, CorpusVersion.study_id == study_id)
        .order_by(CorpusVersion.version.desc())
        .limit(1)
    )
    return reference, study


async def _classify_all(
    views: list[ComponentView], ctx: ClassifyContext, concurrency: int
) -> dict[uuid.UUID, ClassificationResult]:
    gate = asyncio.Semaphore(concurrency)

    async def one(view: ComponentView) -> tuple[uuid.UUID, ClassificationResult]:
        async with gate:
            result = await classify(view, ctx)
            heartbeat(view.component_id)
            return uuid.UUID(view.component_id), result

    tasks = [asyncio.ensure_future(one(v)) for v in views]
    try:
        return dict(await asyncio.gather(*tasks))
    except BaseException:
        # An account error (or a cancel) stops the rest instead of letting every queued
        # component make a call that fails the same way.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _write_classified(
    assets: AssetRepository, component: Component, revision: int, result: ClassificationResult
) -> Asset:
    return await assets.create(
        study_id=component.study_id,
        revision=revision,
        component_id=component.id,
        category=result.category,
        bucket=result.bucket,
        recovery_period=result.recovery_period,
        irs_section=result.irs_section,
        method=METHODS[result.method],
        confidence=result.confidence,
        needs_review=result.needs_review,
        review_reason=result.review_reason,
        convention=None if result.convention is None else dict(result.convention),
    )


async def _record_override(
    session: AsyncSession, study_id: uuid.UUID, asset: Asset, override: Override, revision: int
) -> None:
    """The ``entity.corrected`` timeline event of an asset built from an ``asset`` correction
    (``basis.db.repositories.study_event``)."""
    old = override.old
    rows = (
        await session.scalars(
            select(Correction).where(
                Correction.study_id == study_id,
                Correction.entity_type == "asset",
                Correction.entity_id == old.id,
                Correction.revision == old.revision,
            )
        )
    ).all()
    await StudyEventRepository(session).record(
        study_id,
        "entity.corrected",
        actor="engineer",
        actor_id=rows[0].reviewer_id if rows else None,
        revision=revision,
        entity_type="asset",
        entity_id=asset.id,
        before={
            "category": old.category,
            "bucket": old.bucket.value,
            "recovery_period": str(old.recovery_period),
            "irs_section": old.irs_section,
        },
        after=dict(override.after),
        detail={
            "carried_from": str(old.id),
            "correction_ids": [str(row.id) for row in rows],
            "reasons": [row.reason for row in rows if row.reason],
            "from_revision": old.revision,
        },
    )


async def _write_manual(
    assets: AssetRepository,
    component: Component,
    revision: int,
    override: Override,
    property_class: str,
    room: Room | None,
) -> tuple[Asset, str | None, dict[str, Any]]:
    old, after = override.old, override.after
    bucket = parse_bucket(after.get("bucket", old.bucket.value))
    if "recovery_period" in after:
        recovery = parse_recovery_period(after["recovery_period"])
    elif bucket is old.bucket:
        recovery = old.recovery_period
    elif bucket in RECOVERY_YEARS:
        recovery = RECOVERY_YEARS[bucket]
    else:
        raise validation_error(
            f"asset {old.id}: a {bucket.value} correction needs recovery_period",
            E.ASSETS_BUCKET_NEEDS_PERIOD,
        )
    section = after.get("irs_section", old.irs_section)
    issues = validate_classification(
        label=component.label,
        section=None if section is None else str(section),
        bucket=bucket,
        recovery_period=recovery,
        property_class=property_class,
        room_type=room.room_type if room else None,
    )
    reasons = [f"validation:{i.code}" for i in issues if i.needs_review]
    asset = await assets.create(
        study_id=component.study_id,
        revision=revision,
        component_id=component.id,
        category=str(after.get("category", old.category)),
        bucket=bucket,
        recovery_period=recovery,
        irs_section=None if section is None else str(section),
        method=ClassificationMethod.MANUAL,
        confidence=1.0,
        needs_review=bool(reasons),
        review_reason="; ".join(reasons) or None,
    )
    hit = lookup(
        component.label,
        component.material,
        component.attachment,
        property_class,
        room_type=room.room_type if room else None,
    )
    record = {"asset_correction": {"from_asset_id": str(old.id), "after": after}}
    return asset, None if hit is None else hit.key, record


@dataclass(frozen=True, slots=True)
class TakeoffPlan:
    """What the revision's takeoffs and prices draw on: each room's floor area, the
    property-level quantities, the cost index and the property class (module doc, steps 2
    and 3), and ``study_inputs``: the sources that came from the study (the intake or the
    appraisal), written on every takeoff; empty when everything came from settings."""

    room_areas: dict[uuid.UUID, RoomArea]
    property: dict[str, Derived]
    index: CostIndex
    property_class: str
    from_appraisal: bool
    study_inputs: dict[str, str | int | bool | None]
    # For each property-level label the appraisal cannot size, the missing input (a
    # ``money_inputs.INPUTS`` code): its row is written unpriced (EVAL_REPORT 78).
    property_missing: dict[str, str] = field(default_factory=dict)
    # Why no room has a measured area (no extraction fields: ``gla``; TAKEOFF_AREAS=typical:
    # ``takeoff_areas_typical``); None when the rooms are sized from the appraisal.
    area_missing: str | None = None
    # EVAL_REPORT 110: the property rows drafted from the lidar shell (by takeoff label) and,
    # for each shell label not drafted, why (``inputs["draft_not_used"]``); each room's draft.
    # All empty with MEASURE_DRAFTS_EXTERIOR and MEASURE_DRAFTS_INTERIOR off.
    drafts: dict[str, md.Draft] = field(default_factory=dict)
    drafts_not_used: dict[str, str] = field(default_factory=dict)
    room_drafts: dict[uuid.UUID, md.RoomDraft] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        settings: Settings,
        measurements: BuildingMeasurements | None,
        rooms: list[Room],
        intake: StudyIntake | None = None,
        values: IndexValues | None = None,
        *,
        exterior: md.ShellSource | None = None,
        exterior_reason: str | None = None,
        room_drafts: dict[uuid.UUID, md.RoomDraft] | None = None,
    ) -> TakeoffPlan:
        """``values``: the store's index values (:func:`load_index_values`); the released
        book's alone when None (tests, and a process without a database). ``exterior`` and
        ``room_drafts``: what the drafts come from (EVAL_REPORT 110), only read with their
        settings on; ``exterior_reason`` why there is no shell."""
        property_class, class_source = property_class_for(intake, settings)
        values = values or book_values()
        areas: dict[uuid.UUID, RoomArea] = {}
        quantities: dict[str, Derived] = {}
        from_appraisal = measurements is not None and settings.takeoff_areas == "appraisal"
        if measurements is not None and from_appraisal:
            areas = {
                room_id: area  # type: ignore[misc]
                for room_id, area in room_areas(measurements, rooms, property_class).items()
            }
            quantities = property_quantities(measurements)
        area_missing: str | None = None
        if from_appraisal:
            assert measurements is not None
            missing_property = property_missing(measurements)
        else:
            # The setting first: with TAKEOFF_AREAS=typical (and COST_INDEX=setting) the
            # appraisal's fields are not even read, so the GLA is not what is missing.
            area_missing = "takeoff_areas_typical" if settings.takeoff_areas == "typical" else "gla"
            missing_property = dict.fromkeys(PROPERTY_LABELS, area_missing)
        setting_factor = Decimal(str(settings.cost_location_factor))
        if settings.cost_index == "study" and (measurements is not None or intake is not None):
            index = resolve_cost_index(
                measurements,
                cost_year=settings.cost_year,
                location_factor=setting_factor,
                placed_in_service=None if intake is None else intake.placed_in_service_date,
                state=None if intake is None else intake.state,
                zip_code=None if intake is None else intake.zip,
                supplement=values.years,
                location_tables=values.location_tables,
            )
        else:
            index = CostIndex(
                settings.cost_year,
                None,
                setting_factor,
                None,
                year_factor_index(settings.cost_year, values.years),
            )
        study_inputs: dict[str, str | int | bool | None] = {}
        if intake is not None or index.year_source is not None:
            study_inputs = {
                "cost_year_source": index.year_source or "COST_YEAR setting",
                "location_source": index.location_source or "COST_LOCATION_FACTOR setting",
                "property_class": property_class,
                "property_class_source": class_source,
            }
        if index.year_assumption is not None:
            # Every priced row rests on the assumption; it is written where the sources are.
            study_inputs["cost_year_assumption"] = index.year_assumption
        if index.year_conversion is not None:
            study_inputs["cost_year_conversion"] = index.year_conversion
        drafts: dict[str, md.Draft] = {}
        not_used: dict[str, str] = {}
        if settings.measure_drafts_exterior:
            if exterior is None:
                not_used = dict.fromkeys(
                    md.EXTERIOR_ERROR_PCT, exterior_reason or "no building shell"
                )
            else:
                drafts, not_used = md.exterior_drafts(exterior, quantities, missing_property)
                # A drafted row is the draft's: today's formula is kept on its record only.
                quantities = {k: v for k, v in quantities.items() if k not in drafts}
                missing_property = {k: v for k, v in missing_property.items() if k not in drafts}
        return cls(
            areas,
            quantities,
            index,
            property_class,
            from_appraisal,
            study_inputs,
            missing_property,
            area_missing,
            drafts,
            not_used,
            dict(room_drafts or {}) if settings.measure_drafts_interior else {},
        )


def _takeoff(
    component: Component,
    room: Room | None,
    rule_key: str | None,
    plan: TakeoffPlan,
    measured: dict[tuple[str, str], uuid.UUID],
    asset_id: uuid.UUID,
) -> Takeoff:
    """The component's takeoff (:func:`_draft_takeoff` without the draft)."""
    return _draft_takeoff(component, room, rule_key, plan, measured, asset_id)[0]


def _draft_takeoff(
    component: Component,
    room: Room | None,
    rule_key: str | None,
    plan: TakeoffPlan,
    measured: dict[tuple[str, str], uuid.UUID],
    asset_id: uuid.UUID,
) -> tuple[Takeoff, md.Draft | None]:
    """The component's takeoff, and the draft it stands on (EVAL_REPORT 110; None for a row
    today's formulas size, and for a second row of a drafted quantity, which is 0)."""
    key = takeoff_key(rule_key or component.label)
    derived = plan.property.get(key)
    exterior = plan.drafts.get(key)
    count = _count(component)
    draft: md.Draft | None = None
    if exterior is not None:
        draft = exterior
        base = exterior.takeoff("perimeter" if exterior.unit == "LF" else "area")
        takeoff = Takeoff(**{**_fields(base), "inputs": {**base.inputs, "count": count or 1}})
        scope = "property"
    elif derived is not None:
        takeoff = _not_used(_property_takeoff(key, derived, count or 1), plan, key)
        scope = "property"
    elif key in plan.property_missing:
        room_takeoff, _ = _room_takeoff(component, room, key, plan)
        missing_takeoff = with_missing_input(room_takeoff, plan.property_missing[key])
        return _not_used(missing_takeoff, plan, key), None
    else:
        takeoff, draft = _room_takeoff(component, room, key, plan)
        scope = f"room:{component.room_id}"
    if takeoff.inputs.get(MISSING_INPUT):
        return takeoff, None
    if not takeoff.is_measured:
        # A counted item prices on its count: a component with none is not counted as 1
        # (before EVAL_REPORT 78 it was).
        return (takeoff if count is not None else with_missing_input(takeoff, "count")), None
    first = measured.setdefault((scope, takeoff_key(takeoff.component)), asset_id)
    if first == asset_id:
        return takeoff, draft
    inputs: dict[str, str | int | bool | None] = {
        **takeoff.inputs,
        "measured_with_asset": str(first),
    }
    where = "property" if scope == "property" else "room"
    zero = Takeoff(
        component=takeoff.component,
        quantity=Decimal("0.00"),
        unit=takeoff.unit,
        formula=f"measured once per {where}: see asset {first}",
        inputs=inputs,
        method=takeoff.method,
        assumptions=takeoff.assumptions,
    )
    return zero, None


@dataclass(frozen=True, slots=True)
class _Written:
    """A row already written in this revision: what a row that is its item needs of it."""

    asset_id: uuid.UUID
    unit: str
    method: Method


def _rule_key(
    component: Component,
    prepared: _Prepared,
    results: dict[uuid.UUID, ClassificationResult],
) -> str | None:
    """The rule key the row's takeoff will be keyed by, before the row is written: the
    classification's, a carried classification's, or the rules table's for a row the
    engineer classified (as :func:`_write_manual` looks it up)."""
    if component.id in prepared.overrides:
        room = prepared.rooms.get(component.room_id) if component.room_id else None
        hit = lookup(
            component.label,
            component.material,
            component.attachment,
            prepared.property_class,
            room_type=room.room_type if room else None,
        )
        return None if hit is None else hit.key
    if component.id in prepared.carried:
        return prepared.carried_keys.get(component.id)
    result = results.get(component.id)
    return None if result is None else result.rule_key


def _item_plan(
    prepared: _Prepared,
    plan: TakeoffPlan,
    results: dict[uuid.UUID, ClassificationResult],
    mode: site_items.Mode,
    components: list[Component],
) -> site_items.Plan:
    """Which rows of the revision are one item (:func:`basis.domain.site_items.plan`): the
    engineer's links, then ``SITE_ITEMS``. Basis's own rule leaves alone a label the plan
    already sizes once per property (a patio on the sketch) and a renovation project's rows
    (a project's new driveway is not the acquisition's)."""
    rows = []
    for component in components:
        key = takeoff_key(_rule_key(component, prepared, results) or component.label)
        rows.append(
            site_items.Row(
                id=component.id,
                key=key,
                quantity=_quantity_override(prepared.overrides.get(component.id)),
                own=component.id in prepared.links.own,
                same_as=prepared.links.same.get(component.id),
                eligible=key not in plan.property
                and key not in plan.drafts
                and component.id not in prepared.membership.projects,
            )
        )
    return site_items.plan(rows, mode)


def _counted_plan(
    prepared: _Prepared,
    plan: TakeoffPlan,
    results: dict[uuid.UUID, ClassificationResult],
    mode: counted_items.Mode,
    components: list[Component],
    items: site_items.Plan,
) -> tuple[site_items.Plan, counted_items.Counted]:
    """``items`` with ``COUNTED_ITEMS`` on the rows it left alone
    (:func:`basis.domain.counted_items.extend`, EVAL_REPORT 123), and what the rule made: the
    count each row that carries an opening holds, the rows to flag. The rule leaves alone what
    :func:`_item_plan` does, a row the engineer marked its own and a label waiting for a
    property-level input. A row whose engineer's quantity is not a count (a traced shape,
    square feet, half a unit) stands as the engineer measured it, out of both sums, and is
    named on the row that carries the count."""
    rows = []
    for component in components:
        # The row's own label, as section 119 keys its rows: a rules-table alias (a hot tub
        # priced as a pool, a storage shed as a shed) is not that thing seen twice.
        key = takeoff_key(component.label)
        room = prepared.rooms.get(component.room_id) if component.room_id else None
        room_type = room.room_type if room else None
        override = prepared.overrides.get(component.id)
        typed = _typed_count(override)
        why = _decisions(component, prepared)
        rows.append(
            counted_items.Row(
                id=component.id,
                key=key,
                side=counted_items.side_of(room_type),
                count=_count(component),
                quantity=typed,
                engineer=bool(why),
                why=why,
                carried=component.id in prepared.opening_carriers,
                outdoors=counted_items.equipment_place(room_type, key),
                no_side=room_type in counted_items.NO_SIDE_ROOMS,
                measured=_quantity_override(override) and typed is None,
                free=key not in plan.property
                and key not in plan.drafts
                and key not in plan.property_missing
                and component.id not in prepared.membership.projects
                and component.id not in prepared.links.own,
            )
        )
    return counted_items.extend(items, rows, mode)


def _decisions(component: Component, prepared: _Prepared) -> tuple[str, ...]:
    """What an engineer decided about the row's asset, in words for the record: a quantity,
    a class (any other correction that stands or is new), a unit price, an age, a removal.
    Empty when nothing: the row is Basis's."""
    out: list[str] = []
    override = prepared.overrides.get(component.id)
    if override is not None:
        if _quantity_override(override):
            out.append("quantity")
        if not _quantity_override(override) or set(override.after) - QUANTITY_FIELDS - {
            traced.MEASUREMENT
        }:
            out.append("class")
    if price_overrides.active(component.raw) is not None:
        out.append("unit price")
    annotations = prepared.annotations.by_component.get(component.id) or {}
    if component_age.INPUT_KEY in annotations:
        out.append("age")
    if renovations.REMOVAL_INPUT in annotations:
        out.append("removal")
    return tuple(out)


def _typed_count(override: Override | None) -> int | None:
    """The engineer's typed quantity as a count (a whole number of ``EA``), or None when the
    correction states no quantity or states one that is not a count."""
    if override is None or traced.MEASUREMENT in override.after:
        return None
    after = override.after
    if not QUANTITY_FIELDS <= set(after) or after.get("quantity_unit") != "EA":
        return None
    try:
        quantity = Decimal(str(after["quantity"]))
    except InvalidOperation:
        return None
    return int(quantity) if quantity == quantity.to_integral_value() and quantity > 0 else None


def _apart_words(
    total: counted_items.Total, components: list[Component], rooms: dict[uuid.UUID, Room]
) -> dict[uuid.UUID, str]:
    """Each row standing apart from an opening's carrying row, in words: its photo group."""
    by_id = {c.id: c for c in components}
    out: dict[uuid.UUID, str] = {}
    for row_id in (*(a.id for a in total.apart), *total.not_subtracted):
        component = by_id.get(row_id)
        room = rooms.get(component.room_id) if component and component.room_id else None
        if room is not None:
            out[row_id] = f'"{room.name}"'
    return out


async def _opening_carriers(
    session: AsyncSession, study_id: uuid.UUID, revision: int, components: list[Component]
) -> frozenset[uuid.UUID]:
    """The given components whose row carried an opening's count in the revision they descend
    from: the row whose takeoff holds the ``counted_once`` record there. That row keeps the
    carry (EVAL_REPORT 123.7): which row a count sits on does not move because another row's
    count grew or the rows came in another order."""
    source = await session.scalar(
        select(func.max(Asset.revision)).where(
            Asset.study_id == study_id, Asset.revision < revision
        )
    )
    if source is None:
        return frozenset()
    found = (
        await session.execute(
            select(Asset.component_id)
            .join(TakeoffRow, TakeoffRow.asset_id == Asset.id)
            .where(
                Asset.study_id == study_id,
                Asset.revision == source,
                TakeoffRow.inputs[counted_items.COUNTED_INPUT].astext.is_not(None),
            )
        )
    ).scalars()
    carried = {c for c in found if c is not None}
    if not carried:
        return frozenset()
    ancestors = await line_annotations.lineage(session, study_id, source, components)
    return frozenset(leaf for leaf, ancestor in ancestors.items() if ancestor in carried)


def _counted_once(
    takeoff: Takeoff, total: counted_items.Total, where: dict[uuid.UUID, str]
) -> Takeoff:
    """The counted takeoff of the row that carries an opening's count for the property
    (:mod:`basis.domain.counted_items`): what the property counts on the side that counts
    more, less the rows an engineer set apart, in place of the row's own count (kept as
    ``own_count``)."""
    return Takeoff(
        component=takeoff.component,
        quantity=Decimal(total.carried).quantize(Decimal("0.01")),
        unit=takeoff.unit,
        formula=total.formula(where),
        inputs={
            **takeoff.inputs,
            "own_count": takeoff.inputs.get("count"),
            "count": total.carried,
            "quantity_source": counted_items.QUANTITY_SOURCE,
        },
        method=takeoff.method,
        assumptions=takeoff.assumptions,
    )


def _item_takeoff(
    component: Component, rule_key: str | None, member: site_items.Membership, host: _Written
) -> Takeoff:
    """The takeoff of a row that is another row's item, seen in another photograph: quantity
    0 in the carrying row's unit, naming the row that carries it (as a second roof row names
    the first: ``measured_with_asset``)."""
    said = (
        "counted once per property"
        if member.rule in (site_items.RULE_ONCE, counted_items.RULE_OPENING)
        else "the same item, set by the engineer"
    )
    return Takeoff(
        component=takeoff_key(rule_key or component.label),
        quantity=Decimal("0.00"),
        unit=host.unit,
        formula=f"{said}: see asset {host.asset_id}",
        inputs={
            "component": takeoff_key(rule_key or component.label),
            "count": _count(component) or 1,
            "room_area_sf": None,
            "quantity_source": site_items.QUANTITY_SOURCE,
            "measured_with_asset": str(host.asset_id),
        },
        method=host.method,
    )


def _not_used(takeoff: Takeoff, plan: TakeoffPlan, key: str) -> Takeoff:
    """A shell label's row with why the lidar shell did not draft it (MEASURE_DRAFTS_EXTERIOR
    on; the catalogue's MEASURE_EXTERIOR_NOT_DRAFTED). Unchanged with the setting off."""
    reason = plan.drafts_not_used.get(key)
    if reason is None:
        return takeoff
    inputs = {
        **takeoff.inputs,
        "draft_not_used": reason,
        "draft_not_used_code": E.MEASURE_EXTERIOR_NOT_DRAFTED,
    }
    return Takeoff(**{**_fields(takeoff), "inputs": inputs})


def _room_takeoff(
    component: Component, room: Room | None, key: str, plan: TakeoffPlan
) -> tuple[Takeoff, md.Draft | None]:
    """A room-level takeoff on the room's planned area. A measured item whose room has no
    measured area (no GLA, no garage or basement area or finish, an exterior room, no room,
    or TAKEOFF_AREAS=typical), and a cabinet run (the room's perimeter is not one), is
    written unpriced with the missing input named (EVAL_REPORT 78); the typical area once
    priced it. A counted item does not use the area. A room with a draft (EVAL_REPORT 110,
    MEASURE_DRAFTS_INTERIOR) has its floor, wall, trim, countertop and cabinet rows sized by
    it instead, each with the draft returned; a quantity the draft has no number for keeps
    today's row."""
    planned = plan.room_areas.get(room.id) if room is not None else None
    count = _count(component) or 1  # the count is checked by _takeoff; not used for areas
    if planned is None:
        area, known = typical_area_sf(room.room_type if room else None, plan.property_class)
        source = "typical_for_room_type" if known else "default_150_sf"
        extra: dict[str, str | int | bool | None] = {}
        assumptions: tuple[str, ...] = ()
        missing_code: str | None = "room" if room is None else (plan.area_missing or "gla")
    else:
        area, source = planned.area_sf, planned.source
        extra = {"room_area_formula": planned.formula, **planned.inputs}
        assumptions = planned.assumptions
        missing_code = planned.missing
    takeoff = estimate_quantity(key, area, count)
    inputs: dict[str, str | int | bool | None] = {
        **takeoff.inputs,
        "room_area_source": source,
    }
    if takeoff.is_measured and planned is not None:
        inputs.update(extra)
    if plan.from_appraisal and key in NEEDS_MEASUREMENT:
        inputs["needs_measurement"] = NEEDS_MEASUREMENT[key]
    built = Takeoff(
        **{
            **_fields(takeoff),
            "inputs": inputs,
            "assumptions": (*takeoff.assumptions, *assumptions)
            if takeoff.is_measured
            else takeoff.assumptions,
        }
    )
    room_draft = plan.room_drafts.get(room.id) if room is not None else None
    if built.is_measured and room_draft is not None:
        missing_now = "cabinet_run" if key in GUESSED_RUNS else missing_code
        drafted = md.room_takeoff(key, room_draft, built, missing_now)
        if drafted is not None:
            return drafted.takeoff(built.method), drafted
    if built.is_measured and key in GUESSED_RUNS:
        return with_missing_input(built, "cabinet_run"), None
    if built.is_measured and missing_code is not None:
        return with_missing_input(built, missing_code), None
    return built, None


def _property_takeoff(key: str, derived: Derived, count: int) -> Takeoff:
    """A property-level takeoff (roof, siding, gutters, landscaping) from the appraisal."""
    inputs: dict[str, str | int | bool | None] = {
        "component": key,
        "count": count,
        "room_area_sf": None,
        "quantity_source": "appraisal_derived",
        **derived.inputs,
    }
    return Takeoff(
        component=key,
        quantity=derived.quantity,
        unit=derived.unit,
        formula=derived.formula,
        inputs=inputs,
        method="perimeter" if derived.unit == "LF" else "area",
        assumptions=derived.assumptions,
    )


def _fields(takeoff: Takeoff) -> dict[str, Any]:
    return {
        "component": takeoff.component,
        "quantity": takeoff.quantity,
        "unit": takeoff.unit,
        "formula": takeoff.formula,
        "inputs": takeoff.inputs,
        "method": takeoff.method,
        "assumptions": takeoff.assumptions,
    }


def _structure_inputs(
    prepared: _Prepared, plan: TakeoffPlan, settings: Settings
) -> StructureInputs:
    """The structure model's inputs for this revision, with the settings' variant."""
    return StructureInputs(
        measurements=prepared.measurements,
        cost_approach=prepared.cost_approach,
        cost_year=plan.index.cost_year,
        year_source=plan.index.year_source,
        location_factor=plan.index.location_factor,
        location_source=plan.index.location_source,
        year=plan.index.year,
        rcn_source=settings.structure_rcn_source,
        modifications=settings.structure_modifications == "on",
        specialties_residual=settings.structure_specialties_residual,
        cost_basis=settings.cost_basis,
        overhead_allocation=settings.structure_overhead_allocation,
        model_override=prepared.model_override,
    )


def _building(inputs: StructureInputs) -> BuildingRcn | None:
    return building_rcn(
        inputs.measurements,
        inputs.cost_approach,
        cost_year=inputs.cost_year,
        year_source=inputs.year_source,
        location_factor=inputs.location_factor,
        location_source=inputs.location_source,
        rcn_source=inputs.rcn_source,
        year=inputs.year,
        modifications=inputs.modifications,
        model_override=inputs.model_override,
    )


UNIT_METHODS: Final[dict[str, Method]] = {
    "EA": "count",
    "SF": "area",
    "SY": "area",
    "LF": "perimeter",
}


def _engineer_inputs(takeoff: Takeoff, source: str) -> dict[str, str | int | bool | None]:
    """The takeoff's inputs once the engineer measured it: the missing input and the
    measured-elsewhere markers go, the computed quantity is kept (None when it was a missing
    input)."""
    inputs = {
        k: v
        for k, v in takeoff.inputs.items()
        if k not in (MISSING_INPUT, "needs_measurement", "measured_with_asset")
    }
    inputs.update(
        {
            "quantity_source": "engineer",
            "measured_by_engineer": source,
            "computed_quantity": None
            if takeoff.inputs.get(MISSING_INPUT)
            else f"{takeoff.quantity} {takeoff.unit}",
        }
    )
    return inputs


def measured_by_engineer(takeoff: Takeoff, after: dict[str, Any]) -> Takeoff:
    """The takeoff with the engineer's measured quantity (an asset correction's
    ``quantity``, ``quantity_unit``, ``quantity_source``: EVAL_REPORT 78) in place of the
    computed one; a missing input it supplied no longer holds the row."""
    quantity = Decimal(str(after["quantity"])).quantize(Decimal("0.01"))
    unit, source = str(after["quantity_unit"]), str(after["quantity_source"]).strip()
    inputs = _engineer_inputs(takeoff, source)
    return Takeoff(
        component=takeoff.component,
        quantity=quantity,
        unit=unit,
        formula=f"{quantity} {unit} measured by the engineer ({source})",
        inputs=inputs,
        method=UNIT_METHODS[unit],
        assumptions=(),
    )


def traced_by_engineer(takeoff: Takeoff, shape: traced.Traced) -> Takeoff:
    """The takeoff with the quantity of the engineer's traced shape (EVAL_REPORT 97) in
    place of the computed one, as :func:`measured_by_engineer` does for a typed one:
    ``quantity_source`` ``engineer``, ``measured_by_engineer`` the image's source text, the
    computed quantity kept; the formula says how it was traced. The shape itself is written
    by the caller as ``inputs["measurement"]`` (a nested record, which the flat inputs of a
    :class:`~basis.domain.takeoffs.Takeoff` do not hold)."""
    return Takeoff(
        component=takeoff.component,
        quantity=shape.quantity,
        unit=shape.unit,
        formula=traced.formula(shape),
        inputs=_engineer_inputs(takeoff, shape.source),
        method=UNIT_METHODS[shape.unit],
        assumptions=(),
    )


def _quantity_override(override: Override | None) -> bool:
    """Whether an asset correction states a quantity, typed or traced."""
    return override is not None and (
        traced.MEASUREMENT in override.after or bool(QUANTITY_FIELDS & set(override.after))
    )


def _measure_flags(shape: traced.Traced, prepared: _Prepared, settings: Settings) -> list[str]:
    """A measurement's review flags (:func:`basis.domain.traced.review_flags`) for the study."""
    return traced.review_flags(
        shape,
        placed_in_service=None
        if prepared.intake is None
        else prepared.intake.placed_in_service_date,
        after_service_days=settings.measure_image_after_service_days,
        error_flag_pct=Decimal(str(settings.measure_error_flag_pct)),
    )


def _with_factor(takeoff: Takeoff, factor: Decimal, record: dict[str, Any]) -> Takeoff:
    """An engineer's measurement of a drafted shell row times the draft's factor (the roof's
    slope, the siding's openings: EVAL_REPORT 110); the shape's own quantity is kept."""
    quantity = (takeoff.quantity * factor).quantize(Decimal("0.01"))
    reason = record.get("factor_reason") or "the draft's factor"
    return Takeoff(
        component=takeoff.component,
        quantity=quantity,
        unit=takeoff.unit,
        formula=f"{takeoff.formula}; x {factor} ({reason}, kept from Basis's draft) = "
        f"{quantity:,} {takeoff.unit}",
        inputs={
            **takeoff.inputs,
            "shape_quantity": f"{takeoff.quantity} {takeoff.unit}",
            "draft_factor": format(factor, "f"),
        },
        method=takeoff.method,
        assumptions=takeoff.assumptions,
    )


def _small_takeoff(row: ConcealedRow) -> Takeoff:
    """A structure-model row as a takeoff; a row missing an input (an ``input:<code>``
    review reason, e.g. the fire alarm without stories) is written unpriced."""
    takeoff = Takeoff(
        component=row.label,
        quantity=row.quantity,
        unit=row.unit,
        formula=row.formula,
        method=row.method,
    )
    for reason in row.review_reasons:
        if reason.startswith(REASON_PREFIX):
            return with_missing_input(takeoff, reason[len(REASON_PREFIX) :])
    return takeoff


# The cross-validation codes of a row the cost table cannot price; a row not priced for a
# named reason (a missing input, a pricing error) carries that reason instead.
UNPRICED_CODES: Final = frozenset({"COST_ROW_MISSING", "COST_NEEDS_QUANTITY"})


@dataclass(frozen=True, slots=True)
class NotPriced:
    """Why a row is not priced, when it is not the cost table lacking a row (that stays
    ``cross:COST_ROW_MISSING`` / ``COST_NEEDS_QUANTITY``): the review ``reason`` written on
    the asset and the ``source`` written on its cost row (EVAL_REPORT 78)."""

    reason: str
    source: str


def _cost(
    takeoff: Takeoff,
    index: CostIndex,
    table: CostTable | None,
    label: str,
    basis: CostBasis = DEFAULT_COST_BASIS,
    markup: Markup | None = None,
) -> tuple[CostEstimate | None, str | None, NotPriced | None]:
    """``(estimate, priced_per, not_priced)``: the estimate; or None with the unit a table
    row prices the label in when the takeoff is in another unit (``NeedsQuantity``); or None
    with why it is not priced. A takeoff missing an input (``inputs[MISSING_INPUT]``) is
    never priced, and an error other than a missing row (a cost year before the index, a
    table on another base year, a bad location factor) is named, not reported as a missing
    row (it was until EVAL_REPORT 78). ``basis`` and ``markup`` as
    :func:`basis.domain.costs.estimate_cost` takes them."""
    code = takeoff.inputs.get(MISSING_INPUT)
    if isinstance(code, str):
        return None, None, NotPriced(f"input:{code}", f"missing input: {missing(code).what}")
    try:
        estimate = estimate_cost(
            takeoff,
            index.cost_year,
            index.location_factor,
            table=table,
            label=label,
            year_source=index.year_source,
            location_source=index.location_source,
            year=index.year,
            basis=basis,
            markup=markup,
        )
    except NeedsQuantity as exc:
        return None, exc.unit, None
    except MissingCostRow:
        return None, None, None
    except CostError as exc:
        return None, None, NotPriced("cost:not_priced", f"not priced: {exc}")
    return estimate, None, None


def _source_row(takeoff: Takeoff, cost: CostEstimate | None, why: NotPriced | None = None) -> str:
    if cost is not None:
        return cost.source_row
    if why is not None:
        return why.source
    return f"missing: no cost row for {takeoff.component!r} per {takeoff.unit}"


async def _overrides(
    assets: AssetRepository,
    study_id: uuid.UUID,
    components: list[Component],
    corrections: tuple[CorrectionInput, ...],
    standing: standing_corrections.Standing | None = None,
) -> tuple[dict[uuid.UUID, Override], dict[str, Override]]:
    """``(by component id, by concealed-row label)``: the corrections of the rejected
    revision's assets, each checked and matched to this revision's component (carried from
    the corrected asset's) or, for a concealed row, to its label; on top of the corrections
    that stand from earlier revisions (``standing``:
    :mod:`basis.activities.standing_corrections`), which a new correction of the same row
    adds to or replaces and ``{"reset": true}`` drops."""
    by_origin = {
        str(c.raw[CARRIED_FROM]): c.id
        for c in components
        if isinstance(c.raw, dict) and CARRIED_FROM in c.raw
    }
    overrides: dict[uuid.UUID, Override] = {}
    structure_overrides: dict[str, Override] = {}
    if standing:
        present = {c.id for c in components}
        overrides = {
            cid: Override(old=asset, after=dict(after))
            for cid, (asset, after) in standing.by_component.items()
            if cid in present
        }
        structure_overrides = {
            label: Override(old=asset, after=dict(after))
            for label, (asset, after) in standing.by_label.items()
        }
    for correction in corrections:
        if correction.entity_type in STUDY_TARGETED:
            continue  # the rebuild itself: ``_rebuild``
        if correction.entity_type == removals.COMPONENT_REMOVE:
            # A row removed at the assets review (EVAL_REPORT 114): ``apply_corrections``
            # already left its component out of this revision, so there is nothing to build.
            continue
        if correction.entity_type != "asset":
            raise validation_error(
                f"process_assets cannot apply a {correction.entity_type}", E.ASSETS_CORRECTION_TYPE
            )
        if traced.MEASUREMENT in correction.after:
            await asyncio.to_thread(check_asset, correction.after)  # geometry: off the loop
        else:
            check_asset(correction.after)
        old = await assets.get(study_id, parse_uuid(correction.entity_id, "entity_id"))
        if old is None:
            raise validation_error(
                f"asset {correction.entity_id} not found in study {study_id}",
                E.ASSETS_ASSET_NOT_FOUND,
            )
        # A unit price was stored on the component by ``apply_corrections`` (EVAL_REPORT
        # 90): it is not a classification, and a correction carrying only a price leaves
        # the asset to the classifier.
        after, price = price_overrides.split(correction.after)
        # The row's age and its removal by a renovation (EVAL_REPORT 102) are annotations, not
        # a classification: ``basis.activities.line_annotations`` writes them on the new row.
        check_component_age(correction.after, correction.reason)
        check_removal(correction.after, correction.reason)
        after, _ = component_age.split(after)
        after, _ = renovations.split_removal(after)
        # The row's link to another row (EVAL_REPORT 119) is not a classification either:
        # ``basis.activities.item_links`` carries it.
        after, _ = site_items.split(after)
        if price and old.component_id is None:
            raise validation_error(
                f"asset {old.id} is a concealed row of the structure model; it has no unit "
                "price to override",
                E.CORRECT_UNIT_COST_CONCEALED,
            )
        if not after:
            continue
        reset = standing_corrections.is_reset(after)
        if old.component_id is None:
            # A concealed row of the structure model: matched by its label.
            takeoff = (await assets.takeoffs([old.id])).get(old.id)
            label, concealed = concealed_label(takeoff.inputs if takeoff else None)
            if not concealed or label is None:
                raise validation_error(
                    f"asset {correction.entity_id} has no component and is not a concealed row",
                    E.ASSETS_NO_COMPONENT,
                )
            if reset:
                structure_overrides.pop(label, None)
                continue
            previous = structure_overrides.get(label)
            structure_overrides[label] = Override(
                old=old, after={**(previous.after if previous else {}), **after}
            )
            continue
        component_id = by_origin.get(str(old.component_id))
        if component_id is None:
            raise validation_error(
                f"asset {old.id} has no component in this revision", E.ASSETS_NO_COMPONENT
            )
        if reset:
            overrides.pop(component_id, None)  # back to Basis's own values
            continue
        previous = overrides.get(component_id)
        base = dict(previous.after) if previous else {}
        # A later correction's quantity replaces an earlier one's, typed or traced (EVAL_REPORT
        # 97): the two ways of stating it never stand together.
        if traced.MEASUREMENT in after:
            base = {k: v for k, v in base.items() if k not in QUANTITY_FIELDS}
        elif QUANTITY_FIELDS & set(after):
            base.pop(traced.MEASUREMENT, None)
        merged = {**base, **after}
        overrides[component_id] = Override(old=old, after=merged)
    return overrides, structure_overrides


def _rebuild(
    study_id: uuid.UUID, revision: int, corrections: tuple[CorrectionInput, ...]
) -> tuple[bool, ModelOverride | None]:
    """``(carry, model override)`` from the rejection's ``reprice`` and ``structure_model``
    corrections (:mod:`basis.activities.reprice_corrections`); ``(False, None)`` for an
    ordinary rejection."""
    carry = False
    override: ModelOverride | None = None
    for correction in corrections:
        if correction.entity_type not in STUDY_TARGETED:
            continue
        check_study_target(correction.entity_type, correction.entity_id, study_id)
        carry = True
        if correction.entity_type == REPRICE:
            check_reprice(correction.after)
        elif correction.entity_type == STRUCTURE_MODEL:
            override = parse_structure_model(
                correction.after,
                f"the engineer's structure_model correction at the revision {revision - 1} "
                "assets review",
            )
    return carry, override


@dataclass(frozen=True, slots=True)
class _Carried:
    assets: dict[uuid.UUID, Asset] = field(default_factory=dict)
    keys: dict[uuid.UUID, str] = field(default_factory=dict)
    structure: dict[str, Asset] = field(default_factory=dict)
    citations: dict[uuid.UUID, list[Citation]] = field(default_factory=dict)


async def _carried(
    session: AsyncSession,
    assets: AssetRepository,
    study_id: uuid.UUID,
    previous: int,
    components: list[Component],
    overrides: dict[uuid.UUID, Override],
    structure_overrides: dict[str, Override],
    property_class: str,
    settings: Settings,
) -> _Carried:
    """The rejected revision's asset each uncorrected component (by ``carried_from``) and
    concealed row (by label) keeps its classification from. Nothing is carried when the
    property class the rejected revision was classified under is not the current one (the
    27.5- or 39-year building and the rules table's class change): every asset is
    classified again, and an ``assets.reprice_reclassified`` event says why. The API
    refuses such a reprice up front; this covers an intake changed in between."""
    old_assets = await assets.list_for_revision(study_id, previous)
    takeoffs = await assets.takeoffs([a.id for a in old_assets])
    classes = {
        str(t.inputs.get("property_class"))
        for t in takeoffs.values()
        if isinstance(t.inputs, dict) and t.inputs.get("property_class")
    }
    old_class = classes.pop() if len(classes) == 1 else settings.property_class
    if classes or old_class != property_class:
        await StudyEventRepository(session).record(
            study_id,
            "assets.reprice_reclassified",
            actor="system",
            revision=previous + 1,
            code=E.ASSETS_REPRICE_CLASS_CHANGED,
            detail={"classified_as": old_class, "now": property_class},
        )
        return _Carried()
    by_component = {a.component_id: a for a in old_assets if a.component_id is not None}
    carried: dict[uuid.UUID, Asset] = {}
    keys: dict[uuid.UUID, str] = {}
    for component in components:
        raw = component.raw if isinstance(component.raw, dict) else {}
        origin = raw.get(CARRIED_FROM)
        if component.id in overrides or not isinstance(origin, str):
            continue
        old = by_component.get(uuid.UUID(origin))
        if old is None:
            continue
        carried[component.id] = old
        takeoff = takeoffs.get(old.id)
        key = (
            takeoff.inputs.get("component")
            if takeoff and isinstance(takeoff.inputs, dict)
            else None
        )
        if isinstance(key, str):
            keys[component.id] = key
    structure: dict[str, Asset] = {}
    for old in old_assets:
        if old.component_id is not None:
            continue
        takeoff = takeoffs.get(old.id)
        label, concealed = concealed_label(takeoff.inputs if takeoff else None)
        if concealed and label is not None and label not in structure_overrides:
            structure[label] = old
    citations: dict[uuid.UUID, list[Citation]] = {}
    wanted = [a.id for a in (*carried.values(), *structure.values())]
    for citation in await assets.citations(wanted):
        citations.setdefault(citation.asset_id, []).append(citation)
    return _Carried(carried, keys, structure, citations)


def _classification_reasons(old: Asset) -> list[str]:
    """The old asset's review reasons less those the pricing writes again."""
    return [
        r
        for r in (old.review_reason or "").split("; ")
        if r and not r.startswith(PRICING_REASON_PREFIXES)
    ]


def _carried_record(old: Asset) -> dict[str, Any]:
    return {"from_asset_id": str(old.id), "from_revision": old.revision, "method": old.method.value}


async def _write_carried(
    assets: AssetRepository,
    revision: int,
    old: Asset,
    component_id: uuid.UUID | None,
    citations: dict[uuid.UUID, list[Citation]],
    *,
    reasons: list[str] | None = None,
    needs_review: bool | None = None,
) -> Asset:
    """A new asset with ``old``'s classification (category, bucket, period, section,
    method, confidence, convention) and its verified citations as they were verified;
    the pricing reasons are dropped (written again by the caller)."""
    kept = _classification_reasons(old) if reasons is None else reasons
    asset = await assets.create(
        study_id=old.study_id,
        revision=revision,
        component_id=component_id,
        category=old.category,
        bucket=old.bucket,
        recovery_period=old.recovery_period,
        irs_section=old.irs_section,
        method=old.method,
        confidence=old.confidence,
        needs_review=bool(kept) if needs_review is None else needs_review,
        review_reason="; ".join(dict.fromkeys(kept)) or None,
        convention=old.convention,
    )
    for citation in citations.get(old.id, []):
        row = await assets.add_citation(
            asset=asset,
            chunk_id=citation.chunk_id,
            excerpt=citation.excerpt,
            verification_method=citation.verification_method,
        )
        row.verified_at = citation.verified_at
    return asset


__all__ = [
    "ProcessAssets",
    "TakeoffPlan",
    "asset_components",
    "component_view",
    "corpus_versions",
    "study_measurements",
]
