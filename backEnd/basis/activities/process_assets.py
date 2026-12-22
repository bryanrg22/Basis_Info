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
   A site item several photo groups show may be one item (EVAL_REPORT 119,
   :mod:`basis.domain.site_items`, ``SITE_ITEMS``). ``suggest`` (the default): a second
   driveway, parking lot, sidewalk, fence, patio, pad, deck, porch or retaining wall row is
   flagged ``site:SAME_ITEM_SUGGESTED`` naming the first, and nothing else about it changes.
   ``once``: the first driveway, parking lot, sidewalk or fence row carries the item and the
   others are written at quantity 0 and $0.00 naming that row (``measured_with_asset``,
   ``same_item``; cost trail ``same_item``), each fold flagged on both rows
   (``site:SAME_ITEM_FOLDED``, ``site:SAME_ITEM_CARRIER``). Under every setting the rows an
   engineer linked with ``same_item_as`` are written that way, and a row holding anything an
   engineer set (a quantity, a unit price, a class, an age) or marked ``own_item`` is never
   folded or suggested by Basis;
   A window, an exterior door or a garage door with a row inside and a row outside is counted
   once per property (EVAL_REPORT 123, :mod:`basis.domain.counted_items`, ``COUNTED_ITEMS``):
   one row carries the count of the side that counts more (``counted_once``), every other row
   nobody decided is folded onto it as above and flagged on both rows, and a row an engineer
   decided anything about stands apart on its own count while the carrying row holds the
   rest (``site:COUNT_ROW_APART``); outside equipment in several groups (an air conditioner,
   a panel, a sign) is only suggested;
3. price it (:func:`basis.domain.costs.estimate_cost`: the six legacy rows, else the
   ``COST_TABLE_PATH`` table's row for the component's label and, where the table prices
   the label by material, its material: ``COST_MATERIALS``, EVAL_REPORT 117. A material that
   was not identified is priced on the label's row and flagged ``cost:MATERIAL_ASSUMED``; an
   identified material the table has no row for leaves the row unpriced,
   ``cost:MATERIAL_ROW_MISSING``, which holds the report until the engineer prices it or
   corrects the material). The cost year and the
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
``MEASURE_ERROR_FLAG_PCT``, ``measure:SIDE_DISAGREES`` for a wall photo whose length is not its
side's width) are added to the asset's reasons and never change the quantity.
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
import itertools
import logging
import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from sqlalchemy import select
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
    Document,
    ExtractionField,
    Room,
)
from basis.db.models import Takeoff as TakeoffRow
from basis.db.repositories.activity_result import COMPLETED, ActivityResultRepository
from basis.db.repositories.asset import AssetRepository
from basis.db.repositories.extraction import ExtractionRepository
from basis.db.repositories.lineage import (
    MEASURED_WITH,
    component_roots,
    previous_carriers,
    previous_with,
)
from basis.db.repositories.provenance import ProvenanceResolver
from basis.db.repositories.room import RoomRepository
from basis.db.repositories.study import StudyRepository
from basis.db.repositories.study_event import StudyEventRepository
from basis.db.session import session_scope
from basis.domain import (
    component_age,
    counted_items,
    opening_sides,
    price_overrides,
    removals,
    renovations,
    row_order,
    site_items,
    traced,
    unmeasured,
)
from basis.domain import earth_drafts as ed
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
    DEFAULT_MATERIAL_PRICING,
    ENGINEER_MATERIAL_NOT_PRICED_REASON,
    MATERIAL_ASSUMED_REASON,
    MATERIAL_MISMATCH_REASON,
    MATERIAL_ROW_MISSING_REASON,
    CostBasis,
    CostError,
    CostEstimate,
    Markup,
    MaterialNotPriced,
    MaterialPricing,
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
from basis.storage.base import StorageError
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
# Material pricing (EVAL_REPORT 117; basis.domain.costs names the reasons): the review reason
# of a row the table priced on a material it assumed, by how the row was chosen.
MATERIAL_MATCH_REASONS: Final = {
    "assumed": MATERIAL_ASSUMED_REASON,
    "other": MATERIAL_MISMATCH_REASON,
}
# Written on the takeoff inputs of the two rows flagged ``cost:ENGINEER_MATERIAL_NOT_PRICED``
# (EVAL_REPORT 118.10): the other row's photo group and the two materials, in words.
MATERIAL_NOT_PRICED: Final = "material_not_priced"
# Review reasons the pricing, the structure model and a traced measurement write:
# recomputed by every pricing, so a carried classification (a reprice) drops them and keeps
# the classification's own.
PRICING_REASON_PREFIXES: Final = (
    "cross:",
    "cost:",
    "takeoff:",
    "structure:",
    "measure:",
    # EVAL_REPORT 119: a fold and a suggestion are decided again at every build.
    "site:",
)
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
            prepared = await _tie_views(self._deps, prepared)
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
    # (MEASURE_DRAFTS_INTERIOR), by room id. Empty with the settings off. ``exterior_code``:
    # the catalogue code of the cause there is no shell, where it has one (EVAL_REPORT 161).
    # ``exterior_on`` (EVAL_REPORT 162): whether this study's outside rows are drafted at all
    # (``draft_inputs.exterior_on``: the setting, or unset whether the study asked for a gather).
    exterior_on: bool = False
    exterior: md.ShellSource | None = None
    exterior_reason: str | None = None
    exterior_code: str | None = None
    # EVAL_REPORT 176 (MEASURE_DRAFTS_EARTH): the aerial surface the outside rows are drafted
    # from where there is no shell, or None.
    earth: ed.EarthSource | None = None
    room_drafts: dict[uuid.UUID, md.RoomDraft] = field(default_factory=dict)
    # EVAL_REPORT 119 (basis.activities.item_links): the engineer's links between rows (the
    # same item as another row, or its own item), carried and corrected.
    links: item_links.Links = field(default_factory=item_links.Links)
    # EVAL_REPORT 118: the first row of each component's ``carried_from`` chain, by component
    # id (``basis.db.repositories.lineage``); empty with ROW_ORDER=id.
    roots: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    # The components whose row carried a shared quantity in the revision these rows descend
    # from (``lineage.previous_carriers``): they keep the carry. Empty with ROW_ORDER=id.
    carriers: frozenset[uuid.UUID] = frozenset()
    # The components whose material is an engineer's word (a ``component`` correction on the
    # row or a row it was copied from, or a row an engineer added with one): the cost table
    # prices a row by its material (EVAL_REPORT 117), so it is a decision about the dollars
    # and brings the carry (EVAL_REPORT 118.9). Empty with ROW_ORDER=id.
    engineer_materials: frozenset[uuid.UUID] = frozenset()
    # EVAL_REPORT 123: the components whose row carried an opening's count in the revision these
    # rows descend from (its takeoff had the ``counted_once`` record there): they keep the
    # carry. Read whatever ROW_ORDER is; empty with COUNTED_ITEMS=per_group.
    opening_carriers: frozenset[uuid.UUID] = frozenset()
    # EVAL_REPORT 191 (COUNTED_SIDES=max with COUNTED_ITEMS=once): each opening label's count
    # from outside by side, from the outside photos' own rows; None with the setting off.
    by_side: opening_sides.BySide | None = None
    # What ``by_side`` was counted from, kept so image matching (COUNTED_SIDES_TIE, EVAL_REPORT
    # 192) can count it again after the session closes: the outside photos, their files'
    # storage URIs, and the labels an engineer added an outside row of. Empty when off.
    side_photos: tuple[opening_sides.SidePhoto, ...] = ()
    side_uris: Mapping[uuid.UUID, str] = field(default_factory=dict)
    side_manual: frozenset[str] = frozenset()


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
    every_row = await rooms_repo.components(study_id, input.revision)
    components = asset_components(every_row)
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
    exterior = draft_inputs.ExteriorChoice(None)
    exterior_on = await draft_inputs.exterior_on(
        session, study_id, settings.measure_drafts_exterior
    )
    earth: ed.EarthSource | None = None
    if exterior_on:
        exterior = await draft_inputs.exterior_choice(session, study_id)
        if exterior.source is None and draft_inputs.earth_allowed(
            settings.measure_drafts_earth, exterior.cause
        ):
            # EVAL_REPORT 176: no shell, for a cause the setting covers; a lidar shell wins.
            chosen = await draft_inputs.earth_choice(session, study_id)
            earth = chosen.source
            if earth is None:
                exterior = replace(exterior, reason=f"{exterior.reason}; {chosen.reason}")
    drafted_rooms: dict[uuid.UUID, md.RoomDraft] = {}
    if settings.measure_drafts_interior:
        drafted_rooms = await draft_inputs.room_drafts(
            session, study_id, input.revision, rooms, input.room_drafts
        )
    roots: dict[uuid.UUID, uuid.UUID] = {}
    carriers: frozenset[uuid.UUID] = frozenset()
    engineer_materials: frozenset[uuid.UUID] = frozenset()
    opening_carriers: frozenset[uuid.UUID] = frozenset()
    source: int | None = None
    if settings.row_order == "stable" or settings.counted_items != "per_group":
        # The revision these rows descend from, not the latest one with assets: after a
        # restore they differ (EVAL_REPORT 120, 118.11).
        source = await line_annotations.source_revision(
            session, study_id, input.revision, components
        )
    if settings.counted_items != "per_group":
        opening_carriers = await previous_with(
            session, study_id, source, components, counted_items.COUNTED_INPUT
        )
    if settings.row_order == "stable":
        roots = await component_roots(session, study_id, components)
        carriers = await previous_carriers(session, study_id, source, components)
        # The same reading the export reports as ``components[].material_by``.
        by_engineer = await ProvenanceResolver(session, study_id).material_set_by_engineer(
            components
        )
        engineer_materials = frozenset(
            c.id for c in components if c.id in by_engineer and c.material is not None
        )
    side_photos: tuple[opening_sides.SidePhoto, ...] = ()
    side_uris: dict[uuid.UUID, str] = {}
    side_manual: frozenset[str] = frozenset()
    by_side: opening_sides.BySide | None = None
    if settings.counted_sides == "max" and settings.counted_items == "once":
        side_photos, side_uris, side_manual = await _side_photos(
            session, study_id, input.revision, every_row, components, rooms
        )
        by_side = _count_by_side(side_photos, side_manual)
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
        exterior_on=exterior_on,
        exterior=exterior.source,
        exterior_reason=exterior.reason,
        exterior_code=exterior.code,
        earth=earth,
        room_drafts=drafted_rooms,
        links=links,
        roots=roots,
        carriers=carriers,
        engineer_materials=engineer_materials,
        opening_carriers=opening_carriers,
        by_side=by_side,
        side_photos=side_photos,
        side_uris=side_uris,
        side_manual=side_manual,
    )


async def _side_photos(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    every_row: Sequence[Component],
    components: Sequence[Component],
    rooms: Mapping[uuid.UUID, Room],
) -> tuple[tuple[opening_sides.SidePhoto, ...], dict[uuid.UUID, str], frozenset[str]]:
    """``COUNTED_SIDES=max`` (EVAL_REPORT 191): what each opening label's count from outside
    by side is counted from. Every photo in an outside room (``counted_items.OUTSIDE_ROOMS``)
    at this revision, the group its room is (``photo_rooms``), its own count of each label (its
    per-photo rows), its file name and upload day; each photo's storage URI (for image
    matching, EVAL_REPORT 192); and the labels with an outside row an engineer added to a room
    (no photo counts it), which are left to the rule before (:func:`_count_by_side`)."""
    outside = {
        room_id: room
        for room_id, room in rooms.items()
        if room.room_type in counted_items.OUTSIDE_ROOMS
    }
    placed = {
        a.document_id: a.room_id
        for a in await RoomRepository(session).photo_rooms(study_id, revision)
        if a.room_id in outside
    }
    counts: dict[uuid.UUID, dict[str, int]] = defaultdict(dict)
    for row in every_row:
        if row.document_id is None or row.document_id not in placed:
            continue
        key = takeoff_key(row.label)
        n = _count(row)
        if key in counted_items.OPENINGS and n is not None:
            counts[row.document_id][key] = counts[row.document_id].get(key, 0) + n
    documents = {
        d.id: d
        for d in (
            await session.scalars(
                select(Document).where(Document.study_id == study_id, Document.id.in_(list(placed)))
            )
        ).all()
    }
    photos = []
    uris: dict[uuid.UUID, str] = {}
    for document_id, room_id in placed.items():
        document = documents.get(document_id)
        uploaded = document.uploaded_at if document is not None else None
        if document is not None and document.gcs_uri:
            uris[document_id] = document.gcs_uri
        photos.append(
            opening_sides.SidePhoto(
                document=document_id,
                file=document.filename if document is not None else "",
                group=outside[room_id].name,
                counts=counts.get(document_id, {}),
                uploaded=uploaded.date() if uploaded is not None else None,
            )
        )
    manual = frozenset(
        takeoff_key(c.label)
        for c in components
        if c.room_id in outside and is_room_manual(c.raw, c.document_id)
    )
    return tuple(photos), uris, manual


def _count_by_side(
    photos: Sequence[opening_sides.SidePhoto],
    manual: frozenset[str],
    ties: Mapping[uuid.UUID, opening_sides.PhotoTie] | None = None,
) -> opening_sides.BySide:
    """Each opening label's count from outside by side (:func:`opening_sides.by_side`); a
    label an engineer added an outside row of stands aside. ``ties``: image matching's
    answers for the photos of groups named for no side (EVAL_REPORT 192)."""
    found = opening_sides.by_side(photos, sorted(counted_items.OPENINGS), ties)
    if manual and found.aside is None:
        aside = dict(found.aside_keys or {})
        for key in sorted(manual & counted_items.OPENINGS):
            aside[key] = "an engineer added a row of this label to an outside group"
        found = replace(
            found,
            counts={k: v for k, v in found.counts.items() if k not in aside},
            aside_keys=aside or None,
        )
    return found


async def _tie_views(deps: Deps, prepared: _Prepared) -> _Prepared:
    """``COUNTED_SIDES_TIE=image_match`` (EVAL_REPORT 192): each outside photo of a group named
    for no side that shows an opening is matched against the photos of the groups named for a
    side (:mod:`basis.vision.view_tie`), and the count by side is counted again with the ones
    tied. Runs with no database connection held (the files are read from storage and the
    matching is CPU work, on a thread: about 60 ms a photo and 30 ms a pair, 192.4). A file
    that cannot be read is not matched (refused, and said in the record). Nothing changes when
    the setting is off, the side rule is off or stood aside, or no group is named for a side."""
    if (
        deps.settings.counted_sides_tie != "image_match"
        or prepared.by_side is None
        or prepared.by_side.aside is not None
    ):
        return prepared
    named, loose = opening_sides.references(prepared.side_photos)
    probes = [p for p in loose if any(p.counts.get(k, 0) > 0 for k in counted_items.OPENINGS)]
    if not named or not probes:
        return prepared
    files: dict[uuid.UUID, bytes | None] = {}
    for photo in [*(p for _, p in named), *probes]:
        uri = prepared.side_uris.get(photo.document)
        try:
            files[photo.document] = None if uri is None else await deps.storage.read(uri)
        except StorageError as exc:
            logger.warning("photo %s could not be read for image matching: %s", uri, exc)
            files[photo.document] = None
    # Imported here: OpenCV is loaded only by a worker that runs the setting.
    from basis.vision import view_tie

    references = [(str(p.document), side, files[p.document]) for side, p in named]
    found = await asyncio.to_thread(
        view_tie.tie_photos, {str(p.document): files[p.document] for p in probes}, references
    )
    by_file = {str(p.document): p.file for _, p in named}
    ties = {
        p.document: opening_sides.PhotoTie(
            outcome=t.outcome,
            side=t.side,
            score=t.score,
            second=t.second,
            threshold=t.threshold,
            matched=None if t.matched is None else uuid.UUID(t.matched),
            matched_file=None if t.matched is None else by_file.get(t.matched),
            spread=t.spread,
            sides=t.sides if t.outcome == "two_sides" else (),
            note=t.note,
        )
        for p in probes
        for t in (found[str(p.document)],)
    }
    return replace(
        prepared, by_side=_count_by_side(prepared.side_photos, prepared.side_manual, ties)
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
        exterior_on=prepared.exterior_on,
        exterior=prepared.exterior,
        exterior_reason=prepared.exterior_reason,
        exterior_code=prepared.exterior_code,
        earth=prepared.earth,
        room_drafts=prepared.room_drafts,
    )
    # The shell's drafts measure its outlines (geometry, as an engineer's trace: off the event
    # loop; about 0.2 ms on the client's 24-corner shell, EVAL_REPORT 110.5).
    shaped = prepared.exterior is not None or prepared.earth is not None
    plan = await asyncio.to_thread(build) if shaped else build()
    context = TrailContext(prepared.intake_version, property_class, pricing_method(settings))
    measured: dict[tuple[str, str], uuid.UUID] = {}
    # Each row as built, by asset id, and the rows whose engineer's material is not the
    # material their item is priced on, by the asset that carries it (EVAL_REPORT 118.10).
    # A row's takeoff and cost rows are written after the loop: the carrying row of such an
    # item names rows built after it, and a cost row is never updated once written.
    written: dict[uuid.UUID, _Written] = {}
    unpriced_materials: dict[uuid.UUID, list[tuple[Component, Room | None]]] = defaultdict(list)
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
    # A quantity measured once per property or room is carried by the first row of its kind.
    # The components come ordered by (document, label, id) and ids are new on every revision,
    # so between two revisions of the same content another row carried it (EVAL_REPORT 116.4).
    # Rows of one document and label now keep one order in every revision
    # (:func:`carry_order`, EVAL_REPORT 118; ROW_ORDER=id is the order before it).
    stable = settings.row_order == "stable"
    if stable:
        components = carry_order(components, rooms, prepared.roots)
        # The carry is not only an order. The row that carries is the row whose class, price,
        # material, age and removal the dollars take, so: a row the engineer decided something
        # about (a standing or new asset correction, a unit price, an age or a removal, or its
        # material, which picks the cost table's row: EVAL_REPORT 117) comes before one they
        # did not, and the row that carried in the revision before keeps the carry.
        # Without this an engineer's class on the carrying row lost its dollars to another
        # row the first time the order was applied, or when a row was added (EVAL_REPORT
        # 118.8). Stable sorts: rows equal on these keep the order above.
        components = sorted(
            components,
            key=lambda c: (
                not _engineers(c, overrides, prepared.annotations, prepared.engineer_materials),
                c.id not in prepared.carriers,
            ),
        )
    # And the row the engineer verified, measured or typed could come second, the other row
    # pricing today's formula (or a draft) beside the engineer's quantity: the roof counted
    # twice (EVAL_REPORT 110.6.1). The rows carrying an engineer's quantity go first, always
    # (a stable sort: every other row keeps its place).
    components = sorted(components, key=lambda c: not _quantity_override(overrides.get(c.id)))
    # EVAL_REPORT 119: which rows are one item (a driveway four photo groups show). The plan
    # reads the rows in the order just built, so one order picks the row that carries, for a
    # quantity several rows share and for an item several rows show: a row the engineer
    # decided something about, then the row that carried before, then the stable order. A row
    # that is another row's item is built after the row that carries it (a stable sort: with
    # no shared item, every row keeps its place), so an engineer's link outranks that order.
    # EVAL_REPORT 123: an opening seen inside and outside is one of those items, read from the
    # same order. Its carrying row differs from the other two kinds in one thing: a row the
    # engineer decided something about never carries an opening's count (it stands apart on
    # its own count and the carrying row holds the rest; :mod:`basis.domain.counted_items`).
    items, counted = _counted_plan(
        prepared,
        plan,
        settings.counted_items,
        components,
        _item_plan(prepared, plan, settings.site_items, components),
    )
    # A row suggested to be the item of a row that comes after it (an opening's carrying row is
    # its side's largest count, not its first row) is built after that row too: it names it.
    place = {c.id: n for n, c in enumerate(components)}
    late = {r for r, named in items.suggested.items() if place.get(named, -1) > place.get(r, -1)}
    components = sorted(components, key=lambda c: 2 * (c.id in items.followers) + (c.id in late))
    # Each row of an opening standing apart, by the carrying row whose count it was taken out
    # of (the two rows' flags name each other's photo group), and the folded rows that read
    # another material or class than their carrying row, by its asset.
    apart_from = {a.id: carrier for carrier, total in counted.totals.items() for a in total.apart}
    differs_into: dict[uuid.UUID, list[str]] = defaultdict(list)
    # ``written`` by component id, and the rows folded into each carrying row, by its asset.
    by_component: dict[uuid.UUID, _Written] = {}
    folded_into: dict[uuid.UUID, list[tuple[Component, site_items.Membership]]] = defaultdict(list)
    groups = {c.id: _group(c, rooms) for c in components}
    # EVAL_REPORT 121: the rows whose count comes from an outside room read in several slices,
    # and each carrying row's rows of its opening (the folded rows and the rows apart).
    sliced_rows = _sliced_rows(components, rooms, groups)
    rows_of = _opening_rows(items, counted)
    answered = {c for c, o in overrides.items() if _quantity_override(o)}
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
        host = by_component.get(member.host) if member is not None else None
        if host is not None and (through := _carried_by(host.takeoff)) in written:
            # The row named shares another row's quantity (a second roof row): the item is on
            # the row that carries it, and that is the row this one names. A row naming a
            # row at quantity 0 would print as a line of its own at $0.00.
            assert through is not None
            host = written[through]
        with_item: dict[str, Any] | None = None
        if member is not None and host is not None:
            # Another row's item, seen in another photograph: no quantity of its own.
            takeoff, draft = _item_takeoff(component, rule_key, member, host), None
            with_item = {
                "role": "with",
                "asset": str(host.asset.id),
                "component": str(host.component.id),
                "by": member.by,
                "rule": member.rule,
            }
            # The engineer's link says the other row's quantity and price are this item's:
            # what stands on this row is set aside while the link stands, and said.
            if _quantity_override(override):
                with_item["quantity_set_aside"] = True
            if price_overrides.active(component.raw) is not None:
                with_item["unit_price_set_aside"] = True
        else:
            takeoff, draft = _draft_takeoff(component, room, rule_key, plan, measured, asset.id)
        # EVAL_REPORT 123: the row that carries an opening's count for the property.
        total = None if with_item is not None else counted.totals.get(component.id)
        if with_item is not None and component.id in counted.totals:
            # The carrying row folded into a row apart because it holds none of the count: it
            # keeps its record, which the next revision reads to keep the carry on it.
            extra_inputs = {
                **extra_inputs,
                counted_items.COUNTED_INPUT: counted.totals[component.id].record(),
            }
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
            # MEASURE_DRAFTS_SHAPE_CHECK=flag (EVAL_REPORT 173): a roof that does not match the
            # footprint on record in shape or place is marked for the engineer;
            # MEASURE_DRAFTS_OVERHEAD_CHECK=flag (EVAL_REPORT 175) one that does not match the
            # overhead picture's roof.
            measure_reasons = [md.DRAFT_UNVERIFIED, *draft.flags]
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
                material=component.material,
                # A row whose quantity another row carries has no dollars of its own: the
                # item is priced once, on the carrying row's material. Its own material is
                # not looked at, so a material the table has no row for does not leave a
                # $0.00 row unpriced and the report withheld for it (EVAL_REPORT 118.9).
                materials="label" if MEASURED_WITH in takeoff.inputs else settings.cost_materials,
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
        if indexed and (material_reason := _material_reason(cost)) is not None:
            # The table priced the row on a material it had to assume (EVAL_REPORT 117); an
            # engineer's price stands on no row, so it carries no such flag.
            extra_reasons.append(material_reason)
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
        extra_reasons += _counted_reasons(component, total, counted, apart_from, groups)
        slices = _slices(component, total, with_item, takeoff, sliced_rows, rows_of, answered)
        if slices is not None:
            # EVAL_REPORT 121: a count from an outside room read in several slices may be low.
            extra_inputs = {**extra_inputs, counted_items.SLICES_INPUT: slices}
            if slices["answered_by"] is None:
                extra_reasons += slices["reasons"]
        if with_item is not None and member is not None and host is not None:
            extra_inputs = {**extra_inputs, site_items.ITEM_INPUT: with_item}
            # The row that carries is marked once every row is built, as below.
            folded_into[host.asset.id].append((component, member))
            if member.by == "basis":
                # No fold of Basis's is silent: the folded row names the row that carries it.
                extra_reasons.append(f"{site_items.FOLDED_REASON}:{groups[host.component.id]}")
            differs = _folded_differs(component, asset, member, host)
            if differs:
                # The opening is priced and classed as the carrying row reads it: a folded row
                # that reads otherwise is said on both rows (EVAL_REPORT 123.7).
                extra_inputs = {**extra_inputs, counted_items.DIFFERS_INPUT: differs}
                extra_reasons.append(f"{counted_items.DIFFERS_REASON}:{groups[host.component.id]}")
                differs_into[host.asset.id].append(groups[component.id])
        else:
            named = items.suggested.get(component.id)
            first = by_component.get(named) if named is not None else None
            if named is not None and first is not None:
                # Probably the same item as an earlier row of the label: said, not applied.
                extra_inputs = {
                    **extra_inputs,
                    site_items.SUGGESTED_INPUT: {
                        "asset": str(first.asset.id),
                        "component": str(named),
                    },
                }
                extra_reasons.append(site_items.SUGGESTED_REASON)
        link = prepared.links.records.get(component.id)
        if link is not None:
            extra_inputs = {**extra_inputs, site_items.LINK_INPUT: link}
        shared_with = _carried_by(takeoff)
        carrying = None if shared_with is None else written.get(shared_with)
        if (
            carrying is not None
            and component.id in prepared.engineer_materials
            and component.material != carrying.component.material
        ):
            # An engineer said what this row is, another row carries the item's quantity, and
            # that row's material is a different one: the item is priced and printed as the
            # carrying row's. Who carries does not change for it; both rows are flagged and
            # each names the other, the carrying row once the loop has written every row.
            extra_reasons.append(ENGINEER_MATERIAL_NOT_PRICED_REASON)
            extra_inputs = {
                **extra_inputs,
                MATERIAL_NOT_PRICED: (
                    f"An engineer set this row's material to {_material_words(component)}. "
                    f"The item's quantity is carried by the row in {_where(carrying.room)}, "
                    f"so the item is priced and printed as "
                    f"{_material_words(carrying.component)}, that row's material."
                ),
            }
            unpriced_materials[carrying.asset.id].append((component, room))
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
        if stable:
            # What the row is across revisions: every reader orders by it (EVAL_REPORT 118).
            takeoff_inputs[row_order.LINEAGE] = str(prepared.roots.get(component.id, component.id))
        if (
            not settings.measure_formula_fallback
            and with_item is None
            and takeoff_key(takeoff.component) in unmeasured.CODES
        ):
            _measure_source(takeoff_inputs, written)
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
        if with_item is not None and host is not None:
            source_row = f"same item as asset {host.asset.id}: its dollars are on that row"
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
        written[asset.id] = by_component[component.id] = _Written(
            asset,
            component,
            room,
            takeoff,
            takeoff_inputs,
            None if cost is None else cost.unit_cost,
            # A row that is another row's item is $0.00, not unpriced (EVAL_REPORT 119).
            (Decimal("0.00") if with_item is not None else None) if cost is None else cost.total,
            source_row,
            trail,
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
            # An unknown count credits nothing found (the study is withheld for it anyway). A
            # row of an opening counted once is the count it is priced at: the rest of the
            # property's on the carrying row, a row apart its own (EVAL_REPORT 123.7: the
            # carrying row's photograph count priced one lockset for two doors).
            ItemizedRow(
                component.label,
                None if cost is None else cost.total,
                counted.counts.get(component.id, _count(component) or 0),
            )
        )
    for carrying_id, others in unpriced_materials.items():
        needs_review += _flag_carrying_row(written[carrying_id], others)
    for carrying_id, members in folded_into.items():
        needs_review += _mark_item_carrier(written[carrying_id], members, groups)
    for carrying_id, folded in differs_into.items():
        needs_review += _add_reason(
            written[carrying_id].asset,
            f"{counted_items.DIFFERS_REASON}:{', '.join(dict.fromkeys(folded))}",
        )
    for built in written.values():
        # As the loop does for each row it builds: the writes are two flushes a row.
        heartbeat(str(built.component.id), "written")
        await assets.add_takeoff(
            asset=built.asset,
            quantity=built.takeoff.quantity,
            unit=built.takeoff.unit,
            formula=built.takeoff.formula,
            inputs=built.inputs,
        )
        await assets.add_cost_estimate(
            asset=built.asset,
            unit_cost=built.unit_cost,
            total=built.total,
            source_row=built.source_row,
            location_factor=plan.index.location_factor,
            cost_year=plan.index.cost_year,
            trail=built.trail,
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
            # A concealed row is no photographed component: it has no material.
            materials=settings.cost_materials,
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
            if (material_reason := _material_reason(cost)) is not None:
                reasons.append(material_reason)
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
        if settings.row_order == "stable":
            # A concealed row is one per label in every revision (EVAL_REPORT 118).
            takeoff_inputs[row_order.LINEAGE] = str(structure_id(row.label))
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


def carry_order(
    components: list[Component],
    rooms: dict[uuid.UUID, Room],
    roots: dict[uuid.UUID, uuid.UUID],
) -> list[Component]:
    """``components`` (ordered by document and label, as the repository returns them) with
    the rows of one document and label in the order that is the same in every revision
    (:func:`basis.domain.row_order.component_key`: the photographs a row was seen in, what
    it says, the root of its lineage, and its id only last) instead of by id. The order of
    the documents and labels themselves is the repository's, untouched, so a revision in
    which no two rows share a document and label is processed exactly as before."""
    out: list[Component] = []
    for _, group in itertools.groupby(components, key=lambda c: (c.document_id, c.label)):
        out.extend(
            sorted(
                group,
                key=lambda c: row_order.component_key(
                    c, rooms.get(c.room_id) if c.room_id else None, roots.get(c.id)
                ),
            )
        )
    return out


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
    (``basis.db.repositories.study_event``). The engineer is the one whose correction it is:
    the rejection's own, or for a correction that stands from an earlier revision
    (:mod:`basis.activities.standing_corrections`) the one that made it, found by following the
    ``asset_correction`` record back to the row the correction was sent for (EVAL_REPORT 166).
    None only when no correction row is found on the way."""
    old = override.old
    rows, standing_from = await _corrections_of(session, study_id, old)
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
            # A correction standing from an earlier revision: the revision it was sent for.
            **({} if standing_from is None else {"standing_from_revision": standing_from}),
        },
    )


# How far the asset_correction record is followed back (one link per revision the correction
# stood through); a study has far fewer revisions, so the bound only stops a cycle.
_CORRECTION_CHAIN_LIMIT: Final = 64


async def _corrections_of(
    session: AsyncSession, study_id: uuid.UUID, old: Asset
) -> tuple[Sequence[Correction], int | None]:
    """The ``asset`` correction rows behind ``old``: those sent for it, else (a correction that
    stands) those sent for the row its ``asset_correction`` record names, and so on back. The
    second value is the revision they were sent for when it is not ``old``'s."""
    asset: Asset | None = old
    seen: set[uuid.UUID] = set()
    while asset is not None and asset.id not in seen and len(seen) < _CORRECTION_CHAIN_LIMIT:
        seen.add(asset.id)
        rows = (
            await session.scalars(
                select(Correction)
                .where(
                    Correction.study_id == study_id,
                    Correction.entity_type == "asset",
                    Correction.entity_id == asset.id,
                    Correction.revision == asset.revision,
                )
                .order_by(Correction.created_at, Correction.id)
            )
        ).all()
        if rows:
            return rows, None if asset.id == old.id else asset.revision
        inputs = await session.scalar(
            select(TakeoffRow.inputs).where(
                TakeoffRow.study_id == study_id, TakeoffRow.asset_id == asset.id
            )
        )
        record = inputs.get(standing_corrections.RECORD) if isinstance(inputs, dict) else None
        source = record.get("from_asset_id") if isinstance(record, dict) else None
        try:
            source_id = uuid.UUID(str(source)) if source is not None else None
        except ValueError:
            source_id = None
        asset = (
            None
            if source_id is None
            else await session.scalar(
                select(Asset).where(Asset.study_id == study_id, Asset.id == source_id)
            )
        )
    return (), None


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
    # EVAL_REPORT 161. The catalogue code of the cause no shell was drafted from, where the
    # cause has one of its own (no lidar at the address, a read that failed); and the three
    # draft settings in force, when a shell was read under them (empty when there was none:
    # no rule ran).
    drafts_not_used_code: str | None = None
    draft_settings: dict[str, str] = field(default_factory=dict)
    # Whether the outside rows were drafted for this study (``draft_inputs.exterior_on``): with
    # MEASURE_FORMULA_FALLBACK off a row waiting for the engineer says why there is no draft.
    exterior_on: bool = False

    @classmethod
    def build(
        cls,
        settings: Settings,
        measurements: BuildingMeasurements | None,
        rooms: list[Room],
        intake: StudyIntake | None = None,
        values: IndexValues | None = None,
        *,
        exterior_on: bool | None = None,
        exterior: md.ShellSource | None = None,
        exterior_reason: str | None = None,
        exterior_code: str | None = None,
        earth: ed.EarthSource | None = None,
        room_drafts: dict[uuid.UUID, md.RoomDraft] | None = None,
    ) -> TakeoffPlan:
        """``values``: the store's index values (:func:`load_index_values`); the released
        book's alone when None (tests, and a process without a database). ``exterior`` and
        ``room_drafts``: what the drafts come from (EVAL_REPORT 110), only read with their
        settings on; ``exterior_reason`` why there is no shell, and ``exterior_code`` the
        catalogue code of that cause where it has one. ``exterior_on``: whether the outside
        rows are drafted for this study (``draft_inputs.exterior_on``, EVAL_REPORT 162); a
        caller that did not look at the study leaves it None and the setting alone decides,
        an unset one as off. ``earth``: the aerial surface the outside rows are drafted from
        where there is no shell (EVAL_REPORT 176, ``MEASURE_DRAFTS_EARTH``); a shell wins."""
        if exterior_on is None:
            exterior_on = bool(settings.measure_drafts_exterior)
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
        not_used_code: str | None = None
        in_force: dict[str, str] = {}
        if exterior_on:
            if exterior is None and earth is not None and settings.measure_drafts_earth != "off":
                drafts, not_used, in_force = ed.earth_drafts(
                    earth,
                    quantities,
                    missing_property,
                    mode=settings.measure_drafts_earth,
                    size_check=settings.measure_drafts_size_check,
                    shape_check=settings.measure_drafts_shape_check,
                )
                # A row the surface did not draft says why there is no shell, then why the
                # surface did not draft it.
                not_used = {
                    k: f"{exterior_reason or 'no building shell'}; the aerial 3D surface: {why}"
                    for k, why in not_used.items()
                }
                not_used_code = exterior_code
                quantities = {k: v for k, v in quantities.items() if k not in drafts}
                missing_property = {k: v for k, v in missing_property.items() if k not in drafts}
            elif exterior is None:
                not_used = dict.fromkeys(
                    md.EXTERIOR_ERROR_PCT, exterior_reason or "no building shell"
                )
                not_used_code = exterior_code
            else:
                in_force = md.draft_settings(
                    settings.measure_drafts_cut_roof,
                    settings.measure_drafts_size_check,
                    settings.measure_drafts_wall_height,
                    settings.measure_drafts_shape_check,
                    settings.measure_drafts_overhead_check,
                    settings.measure_drafts_stories_check,
                )
                drafts, not_used = md.exterior_drafts(
                    exterior,
                    quantities,
                    missing_property,
                    cut_roof=settings.measure_drafts_cut_roof,
                    size_check=settings.measure_drafts_size_check,
                    wall_height=settings.measure_drafts_wall_height,
                    shape_check=settings.measure_drafts_shape_check,
                    overhead_check=settings.measure_drafts_overhead_check,
                    stories_check=settings.measure_drafts_stories_check,
                    stories=(
                        None
                        if measurements is None or measurements.stories is None
                        else measurements.stories.value
                    ),
                )
                # A drafted row is the draft's: today's formula is kept on its record only.
                quantities = {k: v for k, v in quantities.items() if k not in drafts}
                missing_property = {k: v for k, v in missing_property.items() if k not in drafts}
        if not settings.measure_formula_fallback:
            # EVAL_REPORT 169: no formula stands in for an outside measurement. A quantity no
            # draft gives waits for the engineer, whatever the appraisal prints (with the GLA
            # or the stories missing too, the engineer's measurement is still what it needs).
            for label in unmeasured.CODES:
                if label not in drafts:
                    quantities.pop(label, None)
                    missing_property[label] = unmeasured.code_for(label)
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
            not_used_code,
            in_force,
            exterior_on,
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
    elif unmeasured.is_waiting_code(plan.property_missing.get(key)):
        # EVAL_REPORT 169: no measurement and no formula. The quantity is the property's, so
        # one row waits for the engineer and the others are measured with it (below).
        why = plan.drafts_not_used.get(key) or unmeasured.default_why(key, plan.exterior_on)
        takeoff = _not_used(unmeasured.waiting(key, count or 1, why), plan, key)
        scope = "property"
    elif key in plan.property_missing:
        room_takeoff, _ = _room_takeoff(component, room, key, plan)
        missing_takeoff = with_missing_input(room_takeoff, plan.property_missing[key])
        return _not_used(missing_takeoff, plan, key), None
    else:
        takeoff, draft = _room_takeoff(component, room, key, plan)
        scope = f"room:{component.room_id}"
    waits = unmeasured.is_waiting_code(takeoff.inputs.get(MISSING_INPUT))
    if takeoff.inputs.get(MISSING_INPUT) and not waits:
        return takeoff, None
    if not takeoff.is_measured:
        # A counted item prices on its count: a component with none is not counted as 1
        # (before EVAL_REPORT 78 it was).
        return (takeoff if count is not None else with_missing_input(takeoff, "count")), None
    first = measured.setdefault((scope, takeoff_key(takeoff.component)), asset_id)
    if first == asset_id:
        return takeoff, draft
    inputs: dict[str, str | int | bool | None] = {
        # A row measured with the one waiting for the engineer does not wait itself: the
        # engineer measures the property's quantity once, on that row.
        **{k: v for k, v in takeoff.inputs.items() if not (waits and k == MISSING_INPUT)},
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


def _group(component: Component, rooms: dict[uuid.UUID, Room]) -> str:
    """The photo group a row is of, for a review reason's text (no ``;``: reasons are joined
    by it)."""
    room = rooms.get(component.room_id) if component.room_id else None
    name = (room.name if room is not None else None) or "no room"
    return name.replace(";", ",").strip() or "no room"


def _item_plan(
    prepared: _Prepared,
    plan: TakeoffPlan,
    mode: site_items.Mode,
    components: list[Component],
) -> site_items.Plan:
    """Which rows of the revision are one item (:func:`basis.domain.site_items.plan`): the
    engineer's links, then ``SITE_ITEMS``, by each row's own label. ``components`` in the
    order the rows are built in: the first row of an item in it carries the item. Basis's own
    rule leaves alone a row an engineer decided something about (:func:`_engineers`, the one
    reading the carry order uses: a fold would set aside the row's class, quantity, price,
    age, removal or material all the same), a label the plan already sizes once per property
    (a patio on the sketch) and a renovation project's rows (a project's new driveway is not
    the acquisition's); a link between two schedules' rows is no link."""
    rows = []
    for component in components:
        key = takeoff_key(component.label)
        project = prepared.membership.projects.get(component.id)
        rows.append(
            site_items.Row(
                id=component.id,
                key=key,
                engineer=_engineers(
                    component,
                    prepared.overrides,
                    prepared.annotations,
                    prepared.engineer_materials,
                ),
                own=component.id in prepared.links.own,
                same_as=prepared.links.same.get(component.id),
                eligible=key not in plan.property and key not in plan.drafts and project is None,
                scope=project or "",
            )
        )
    return site_items.plan(rows, mode)


def _counted_plan(
    prepared: _Prepared,
    plan: TakeoffPlan,
    mode: counted_items.Mode,
    components: list[Component],
    items: site_items.Plan,
) -> tuple[site_items.Plan, counted_items.Counted]:
    """``items`` with ``COUNTED_ITEMS`` on the rows it left alone
    (:func:`basis.domain.counted_items.extend`, EVAL_REPORT 123), and what the rule made: the
    count each row that carries an opening holds, the rows to flag. ``components`` in the
    order the rows are built in (the carry order), which breaks a tie between two rows of
    equal count. A row the engineer decided something about is :func:`_engineers`'s, the one
    definition the carry order and section 119's plan read. The rule leaves alone what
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
        engineer = _engineers(
            component, prepared.overrides, prepared.annotations, prepared.engineer_materials
        )
        rows.append(
            counted_items.Row(
                id=component.id,
                key=key,
                side=counted_items.side_of(room_type),
                count=_count(component),
                quantity=typed,
                engineer=engineer,
                why=_decisions(component, prepared) if engineer else (),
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
    return counted_items.extend(items, rows, mode, prepared.by_side)


def _decisions(component: Component, prepared: _Prepared) -> tuple[str, ...]:
    """What an engineer decided about a row :func:`_engineers` says they decided something
    about, in words for the record: a quantity, a class (any other correction that stands or
    is new), a unit price, an age, a removal, its material."""
    out: list[str] = []
    override = prepared.overrides.get(component.id)
    if override is not None:
        if _quantity_override(override):
            out.append("quantity")
        if set(override.after) - QUANTITY_FIELDS - {traced.MEASUREMENT}:
            out.append("class")
    if price_overrides.active(component.raw) is not None:
        out.append("unit price")
    annotations = prepared.annotations.by_component.get(component.id) or {}
    if component_age.INPUT_KEY in annotations:
        out.append("age")
    if renovations.REMOVAL_INPUT in annotations:
        out.append("removal")
    if component.id in prepared.engineer_materials:
        out.append("material")
    return tuple(out) or ("a correction",)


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
    """Each row a carrying row's formula names (standing apart, or not subtracted), in words:
    its photo group."""
    by_id = {c.id: c for c in components}
    out: dict[uuid.UUID, str] = {}
    for row_id in (*(a.id for a in total.apart), *total.not_subtracted):
        component = by_id.get(row_id)
        room = rooms.get(component.room_id) if component and component.room_id else None
        if room is not None:
            out[row_id] = f'"{room.name}"'
    return out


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


def _counted_reasons(
    component: Component,
    total: counted_items.Total | None,
    counted: counted_items.Counted,
    apart_from: Mapping[uuid.UUID, uuid.UUID],
    groups: Mapping[uuid.UUID, str],
) -> list[str]:
    """The review reasons :mod:`basis.domain.counted_items` puts on a row (EVAL_REPORT 123):
    on the carrying row, a sum over several groups, an engineer's count below the other
    side, the rows standing apart; on a row standing apart, the carrying row it was taken out
    of; on either, a quantity that is not a count and rows that count over the property."""
    out: list[str] = []
    if total is not None and total.summed:
        # A sum of several photograph groups whose views may overlap: the engineer's to
        # confirm or correct, in this one place.
        out.append(counted_items.SUMMED_REASON)
    if total is not None and total.below:
        out.append(counted_items.BELOW_REASON)
    if total is not None and total.by_side is not None and total.counted_on == "outside":
        # COUNTED_SIDES=max (EVAL_REPORT 191): a side no photo shows is not counted, and a
        # group tied to no side is taken to show the sides counted; both said here.
        out.extend(total.by_side.reasons())
    if total is not None and total.apart:
        named = ", ".join(dict.fromkeys(groups[a.id] for a in total.apart))
        out.append(f"{counted_items.ROW_APART_REASON}:{named}")
    carrier = apart_from.get(component.id)
    if carrier is not None:
        out.append(f"{counted_items.ROW_APART_REASON}:{groups[carrier]}")
    if component.id in counted.not_subtracted or (total is not None and total.not_subtracted):
        # An engineer's quantity that is not a count cannot be taken out of the property's
        # count: said on that row and on the row that carries the count.
        out.append(counted_items.NOT_SUBTRACTED_REASON)
    if component.id in counted.over:
        # Rows an engineer decided that together count more than the property: nothing of
        # theirs is changed, and each says the rows may show the same openings.
        out.append(counted_items.OVER_REASON)
    return out


def _sliced_rows(
    components: Sequence[Component],
    rooms: Mapping[uuid.UUID, Room],
    groups: Mapping[uuid.UUID, str],
) -> dict[uuid.UUID, dict[str, Any]]:
    """The rows whose room the room step read in several slices (``outside_slices:<n>`` in the
    room's review reason, EVAL_REPORT 121): the reason, the row's photo group and its side."""
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for component in components:
        raw = component.raw if isinstance(component.raw, dict) else {}
        reason = counted_items.slices_in(raw.get("room_review_reason"))
        if reason is None:
            continue
        room = rooms.get(component.room_id) if component.room_id else None
        out[component.id] = {
            "reason": reason,
            "group": groups.get(component.id),
            "side": counted_items.side_of(room.room_type if room else None),
        }
    return out


def _opening_rows(
    items: site_items.Plan, counted: counted_items.Counted
) -> dict[uuid.UUID, tuple[uuid.UUID, ...]]:
    """Each carrying row of an opening with the rows of that opening: itself, the rows folded
    into it and the rows standing apart from it."""
    folded: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for row, member in items.followers.items():
        folded[member.host].append(row)
    return {
        carrier: (carrier, *folded.get(carrier, ()), *(a.id for a in total.apart))
        for carrier, total in counted.totals.items()
    }


def _slices(
    component: Component,
    total: counted_items.Total | None,
    with_item: Mapping[str, Any] | None,
    takeoff: Takeoff,
    sliced_rows: Mapping[uuid.UUID, Mapping[str, Any]],
    rows_of: Mapping[uuid.UUID, tuple[uuid.UUID, ...]],
    answered: frozenset[uuid.UUID] | set[uuid.UUID],
) -> dict[str, Any] | None:
    """``takeoffs.inputs["outside_slices"]`` of a row whose count rests on an outside room read
    in several slices (EVAL_REPORT 121), or None.

    The row that carries an opening's count rests on every row of the opening: on its own
    count, on the rows folded into it and standing apart from it, and on the comparison of
    the two sides that chose it, so any of its rows read in slices concerns it, whichever side
    won. A row standing apart and any other counted row rest on their own count. A row that
    is another row's item holds no count, and a measured row's quantity is not a slice's.

    An engineer's count answers the flag (``answered``: the rows whose standing correction
    states a quantity): on the row itself, or on the carrying row for the property; a sliced
    row whose own count the engineer typed no longer weighs on its carrying row. The record
    stays with ``answered_by`` "engineer" and the review reason goes; a reset brings the
    reason back."""
    if with_item is not None or takeoff.method != "count":
        return None
    rows = rows_of.get(component.id, (component.id,)) if total is not None else (component.id,)
    found = [
        {"component": str(r), **sliced_rows[r], "answered": r in answered}
        for r in rows
        if r in sliced_rows
    ]
    if not found:
        return None
    pending = [f for f in found if not f["answered"]]
    # The carrying row's count for the property typed by the engineer is a quantity on that
    # row (``Total.engineer_count`` comes from it), so ``answered`` holds it too.
    engineer = component.id in answered
    return {
        "rows": found,
        "sides": sorted({str(f["side"]) for f in found if f["side"] is not None}),
        "reasons": list(dict.fromkeys(str(f["reason"]) for f in pending)),
        "answered_by": "engineer" if engineer or not pending else None,
    }


def _folded_differs(
    component: Component, asset: Asset, member: site_items.Membership, host: _Written
) -> dict[str, Any]:
    """What a row Basis folded onto an opening's carrying row reads otherwise than that row
    (its material, its class), which the opening is priced and classed on; empty when the
    two agree, when either has no reading (nothing contradicts) or the fold is not an
    opening's."""
    if member.rule != counted_items.RULE_OPENING:
        return {}
    out: dict[str, Any] = {}
    mine, theirs = component.material, host.component.material
    if mine is not None and theirs is not None and mine != theirs:
        out["material"] = {"this_row": mine, "priced_as": theirs}
    if None not in (asset.bucket, host.asset.bucket) and asset.bucket != host.asset.bucket:
        out["class"] = {
            "this_row": None if asset.bucket is None else str(asset.bucket.value),
            "priced_as": None if host.asset.bucket is None else str(host.asset.bucket.value),
        }
    return out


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
        unit=host.takeoff.unit,
        formula=f"{said}: see asset {host.asset.id}",
        inputs={
            "component": takeoff_key(rule_key or component.label),
            "count": _count(component) or 1,
            "room_area_sf": None,
            "quantity_source": site_items.QUANTITY_SOURCE,
            MEASURED_WITH: str(host.asset.id),
        },
        method=host.takeoff.method,
    )


def _measure_source(inputs: dict[str, Any], written: Mapping[uuid.UUID, _Written]) -> None:
    """Write where an outside row's quantity came from (EVAL_REPORT 169,
    :func:`basis.domain.unmeasured.source_of`) on its final takeoff inputs. A row measured with
    the one that waited for the engineer takes that row's source as it was written, so a
    second roof row reads "the engineer's" once the engineer has measured the roof."""
    waited = inputs.get(unmeasured.SOURCE) == "waiting"
    found = unmeasured.source_of(inputs)
    if found is None:
        return
    kind, text = found
    named = inputs.get(MEASURED_WITH)
    carrier = written.get(uuid.UUID(named)) if isinstance(named, str) else None
    if kind == "with_row" and waited and carrier is not None:
        theirs = carrier.inputs
        if isinstance(theirs.get("quantity_source"), str):
            inputs["quantity_source"] = theirs["quantity_source"]
        else:
            inputs.pop("quantity_source", None)
        if isinstance(theirs.get(unmeasured.SOURCE_TEXT), str):
            text = f"{text} ({theirs[unmeasured.SOURCE_TEXT]})"
    inputs[unmeasured.SOURCE] = kind
    inputs[unmeasured.SOURCE_TEXT] = text


def _not_used(takeoff: Takeoff, plan: TakeoffPlan, key: str) -> Takeoff:
    """A shell label's row with why the lidar shell did not draft it (MEASURE_DRAFTS_EXTERIOR
    on). Unchanged with the setting off. The code is the cause's own where there is no shell
    for a cause the catalogue names (no lidar at the address, a lidar read or a gather that
    failed, a shell that could not be read: EVAL_REPORT 161), else the catalogue's
    MEASURE_EXTERIOR_NOT_DRAFTED. A row a stored shell refused also carries the three draft
    settings it was read under, as a drafted row does."""
    reason = plan.drafts_not_used.get(key)
    if reason is None:
        return takeoff
    inputs = {
        **takeoff.inputs,
        "draft_not_used": reason,
        "draft_not_used_code": plan.drafts_not_used_code or E.MEASURE_EXTERIOR_NOT_DRAFTED,
        **plan.draft_settings,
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


def _engineers(
    component: Component,
    overrides: dict[uuid.UUID, Override],
    annotations: line_annotations.Annotations,
    engineer_materials: frozenset[uuid.UUID] = frozenset(),
) -> bool:
    """Whether an engineer decided something about the row's asset: a correction that stands
    or is new (a class, a quantity, a measurement), a unit price on the row, an age or a
    removal recorded on it, or the row's material (``engineer_materials``: the cost table
    prices the row by it)."""
    return (
        component.id in overrides
        or price_overrides.active(component.raw) is not None
        or bool(annotations.by_component.get(component.id))
        or component.id in engineer_materials
    )


@dataclass(slots=True)
class _Written:
    """A component's row as the loop built it, written once every row is known: what a later
    row of the same item needs of the row that carries its quantity, and the takeoff inputs
    and cost trail that row is given when a later row is flagged against it."""

    asset: Asset
    component: Component
    room: Room | None
    takeoff: Takeoff
    inputs: dict[str, Any]
    unit_cost: Decimal | None
    total: Decimal | None
    source_row: str | None
    trail: dict[str, Any]


def _carried_by(takeoff: Takeoff) -> uuid.UUID | None:
    """The asset that carries the quantity this takeoff shares, or None when it carries its
    own (or an engineer's quantity replaced the shared one)."""
    named = takeoff.inputs.get(MEASURED_WITH)
    return uuid.UUID(named) if isinstance(named, str) else None


def _material_words(component: Component) -> str:
    return (component.material or "").replace("_", " ") or "no identified material"


def _where(room: Room | None) -> str:
    """A row's photo group in words: its room's name, with the floor when it has one."""
    if room is None:
        return "no room"
    return f'"{room.name}"' + (f" (floor {room.floor})" if room.floor else "")


def _flag_carrying_row(carrying: _Written, others: list[tuple[Component, Room | None]]) -> int:
    """Flag the row that carries an item for the engineer's materials on its other rows that
    are not the one priced (``cost:ENGINEER_MATERIAL_NOT_PRICED``), naming each in words on
    its takeoff inputs and in the copy of them its cost trail keeps. Returns 1 when the row
    did not need review before."""
    said = "; ".join(
        f"{_material_words(component)} on the row in {_where(room)}" for component, room in others
    )
    words = (
        f"An engineer set this item's material to {said}. The quantity is carried by this "
        f"row, so the item is priced and printed as {_material_words(carrying.component)}, "
        f"this row's material."
    )
    asset = carrying.asset
    newly = 0 if asset.needs_review else 1
    reasons = [r for r in (asset.review_reason or "").split("; ") if r]
    asset.needs_review = True
    asset.review_reason = "; ".join(dict.fromkeys([*reasons, ENGINEER_MATERIAL_NOT_PRICED_REASON]))
    carrying.inputs = {**carrying.inputs, MATERIAL_NOT_PRICED: words}
    carrying.trail = _with_quantity_input(carrying.trail, MATERIAL_NOT_PRICED, words)
    return newly


def _mark_item_carrier(
    carrying: _Written,
    members: list[tuple[Component, site_items.Membership]],
    groups: Mapping[uuid.UUID, str],
) -> int:
    """Say on the row that carries an item which rows are folded into it (EVAL_REPORT 119):
    ``same_item`` ``{role: "carrier", components, by}`` on its takeoff inputs and in the copy
    of them its cost trail keeps, and, for the rows Basis folded itself, the flag
    ``site:SAME_ITEM_CARRIER:<their photo groups>`` (no fold of Basis's is silent). Returns 1
    when the row did not need review before and does now."""
    record = {
        "role": "carrier",
        "components": [str(component.id) for component, _ in members],
        "by": sorted({member.by for _, member in members}),
    }
    carrying.inputs = {**carrying.inputs, site_items.ITEM_INPUT: record}
    carrying.trail = _with_quantity_input(carrying.trail, site_items.ITEM_INPUT, record)
    folded = [groups[component.id] for component, member in members if member.by == "basis"]
    if not folded:
        return 0
    said = f"{site_items.CARRIER_REASON}:{', '.join(dict.fromkeys(folded))}"
    counted = carrying.inputs.get(counted_items.COUNTED_INPUT)
    if isinstance(counted, Mapping):
        # An opening counted once: what the photographs count from each side, so the
        # engineer sees the two numbers the carried count was chosen from (EVAL_REPORT 123).
        seen = counted.get("photographs") or counted
        said += (
            f" (the photographs count {seen.get('outside')} from outside and "
            f"{seen.get('inside')} from inside)"
        )
    return _add_reason(carrying.asset, said)


def _add_reason(asset: Asset, reason: str) -> int:
    """Add a review reason to an asset already built; 1 when it did not need review before."""
    newly = 0 if asset.needs_review else 1
    reasons = [r for r in (asset.review_reason or "").split("; ") if r]
    reasons.append(reason)
    asset.needs_review = True
    asset.review_reason = "; ".join(dict.fromkeys(reasons))
    return newly


def _with_quantity_input(trail: Mapping[str, Any], key: str, value: Any) -> dict[str, Any]:
    """``trail`` with one more of the takeoff's inputs in its quantity block, and in the
    quantity block of the pricing an engineer's price replaced."""
    out = dict(trail)
    quantity = out.get("quantity")
    if isinstance(quantity, Mapping) and isinstance(quantity.get("inputs"), Mapping):
        out["quantity"] = {**quantity, "inputs": {**quantity["inputs"], key: value}}
    if isinstance(out.get("replaced"), Mapping):
        out["replaced"] = _with_quantity_input(out["replaced"], key, value)
    return out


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
    *,
    material: str | None = None,
    materials: MaterialPricing = DEFAULT_MATERIAL_PRICING,
) -> tuple[CostEstimate | None, str | None, NotPriced | None]:
    """``(estimate, priced_per, not_priced)``: the estimate; or None with the unit a table
    row prices the label in when the takeoff is in another unit (``NeedsQuantity``); or None
    with why it is not priced. A takeoff missing an input (``inputs[MISSING_INPUT]``) is
    never priced, and an error other than a missing row (a cost year before the index, a
    table on another base year, a bad location factor) is named, not reported as a missing
    row (it was until EVAL_REPORT 78). A component whose identified ``material`` no row of
    its label lists is not priced either (``materials`` ``strict``, EVAL_REPORT 117): the
    reason and the source name the material and what the table prices instead. ``basis``,
    ``markup``, ``material`` and ``materials`` as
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
            material=material,
            materials=materials,
        )
    except NeedsQuantity as exc:
        return None, exc.unit, None
    except MaterialNotPriced as exc:
        assumes = f", assuming {exc.assumption}" if exc.assumption else ""
        return (
            None,
            None,
            NotPriced(
                MATERIAL_ROW_MISSING_REASON,
                f"missing: {exc} ({exc.row}{assumes}); not priced as another material",
            ),
        )
    except MissingCostRow:
        return None, None, None
    except CostError as exc:
        return None, None, NotPriced("cost:not_priced", f"not priced: {exc}")
    return estimate, None, None


def _material_reason(cost: CostEstimate | None) -> str | None:
    """The review reason of a row the table priced on a material it assumed (EVAL_REPORT 117):
    the material was not identified (``cost:MATERIAL_ASSUMED``), or, under
    ``COST_MATERIALS=flag``, no row lists it (``cost:MATERIAL_MISMATCH``); None otherwise."""
    if cost is None or cost.row is None or cost.row.material_match is None:
        return None
    return MATERIAL_MATCH_REASONS.get(cost.row.material_match)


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
    "carry_order",
    "component_view",
    "corpus_versions",
    "study_measurements",
]
