"""The study result: the basis worksheet, the structure model, the depreciated schedule, the
reconciliation and the allocation (docs/api/STUDY_RESULT.md). One representation for the
export summary (``summary.basis`` in ``basis.evidence.pack``) and
``GET /v1/studies/{id}/result``.

:func:`compute_result` is pure: the revision's assets (category, label, bucket, replacement
cost new, whether the row is a concealed row the structure model wrote), the study's intake
(or none) and the structure inputs (the appraisal's readings and the cost index, or none)
give :class:`StudyResultOut`. Without an intake the schedule is still returned and
``missing`` says what is absent; nothing is fabricated.

With structure inputs (docs/review_2026-10-15/STRUCTURE_MODEL.md): the building's RCN is
recomputed from the appraisal, split into the model's components and carved against the
itemized rows, so the result shows top-down, itemized and concealed per component; every row
is depreciated at the appraiser's rate; the RCNLD total is reconciled to the purchase price
less land, and the basis is allocated pro rata on RCNLD only when the two agree within the
square-foot method's tolerance. Otherwise ``allocation`` is null, ``missing`` says
``allocation`` and the reconciliation's diagnosis says why. Without structure inputs (a
caller that has none) the allocation is the uniform factor on RCN as before, with the
``uniform_factor`` check.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from basis.config import Settings
from basis.costs.indices.select import IndexValues, book_values, load_index_values
from basis.db.enums import Bucket
from basis.db.models import Asset, Component, Room
from basis.db.repositories.asset import AssetRepository
from basis.db.repositories.extraction import ExtractionRepository
from basis.db.repositories.room import RoomRepository
from basis.domain import component_age, measure_drafts, renovations, row_order
from basis.domain.basis import (
    BUCKET_ORDER,
    CAPITALIZED,
    ONE,
    REPORT_ROW_SYSTEMS,
    Allocation,
    BasisError,
    BasisWorksheet,
    Check,
    RcnRow,
    allocate,
    worksheet,
)
from basis.domain.costs import MATERIAL_ROW_MISSING_REASON, year_factor_index
from basis.domain.intake import StudyIntake
from basis.domain.measurements import (
    BuildingMeasurements,
    CostIndex,
    measurements_from_fields,
    resolve_cost_index,
)
from basis.domain.money_inputs import Blocker, codes_in, row_blockers
from basis.domain.money_inputs import missing as missing_input
from basis.domain.renovations import StudyRenovations
from basis.domain.structure import (
    CATEGORIES,
    COMPONENT_NAMES,
    DEFAULT_SPLIT,
    ENGINEER_ROWS,
    SMALL_SYSTEM_LABELS,
    SYSTEM_LABELS,
    BuildingRcn,
    CarveOut,
    Depreciation,
    ItemizedRow,
    Reconciliation,
    SplitMethod,
    StructureInputs,
    building_rcn,
    carve_out,
    cost_approach_from_fields,
    depreciate,
    depreciate_by_row,
    depreciation,
    inside_model,
    mapping_for,
    reconcile,
    split_building,
    split_shares,
)
from basis.domain.structure import Check as StructureCheck
from basis.evidence.pricing import (
    PricingStatusOut,
    current_pricing,
    load_recorded,
    pricing_method,
    pricing_status,
    structure_inputs_as_priced,
)
from basis.evidence.renovations import (
    AcquisitionLine,
    ProjectRow,
    RenovationsOut,
    improvements_before_service,
)
from basis.evidence.renovations import compute as compute_renovations

# The blocker of a row left unpriced because the cost table has no row for its label in its
# material, and the review reason that marks such a row (basis.activities.process_assets
# ``MATERIAL_ROW_MISSING_REASON``; EVAL_REPORT 117).
MATERIAL_BLOCKER: Final = "cost_material"


def material_row_missing(review_reason: str | None) -> bool:
    """Whether an asset's review reasons say the cost table has no row for its material."""
    return MATERIAL_ROW_MISSING_REASON in (review_reason or "").split("; ")


NOT_PRODUCED_REASON: Final = (
    "no concealed row of the structure model priced this system (STRUCTURE_MODEL.md 3.5-3.6)"
)
# The concealed systems in the order the result lists them when absent.
NOT_PRODUCED: Final[tuple[tuple[str, str], ...]] = tuple(
    (ENGINEER_ROWS[label], CATEGORIES[label]) for label in SYSTEM_LABELS
)


@dataclass(frozen=True, slots=True)
class ScheduleRow:
    """One asset of the revision as the result sees it."""

    asset_id: str
    category: str
    bucket: str
    rcn: Decimal | None  # None: not priced
    label: str | None = None
    # A row the structure model wrote (``takeoffs.inputs.concealed``); never carved.
    concealed: bool = False
    # The asset's review reasons (``"; "``-joined): its ``input:<code>`` reasons name the
    # missing input that left it unpriced (EVAL_REPORT 78).
    review_reason: str | None = None
    # EVAL_REPORT 102 (RENOVATIONS.md): the row's own age, its removal by a renovation
    # project, the project it belongs to (None: the acquisition), and the renovations
    # version the row was built with; all read from the takeoff (:func:`annotations_of`).
    age: component_age.ComponentAge | None = None
    removal: renovations.Removal | None = None
    project: str | None = None
    renovations_version: int | None = None
    # EVAL_REPORT 110: the row is priced on Basis's draft, not verified, whose exposure was
    # above MEASURE_DRAFT_VERIFY_USD when it was priced (``takeoffs.inputs.draft.blocks``):
    # that threshold in dollars; None when no draft holds the row.
    draft_blocks: Decimal | None = None
    # EVAL_REPORT 118: the row's place in the revision's order (:func:`stable_order`); empty
    # for a row built before it was recorded, which is taken in asset id order as always.
    order: tuple[str, ...] = ()


def annotations_of(inputs: Any) -> dict[str, Any]:
    """The :class:`ScheduleRow` fields a takeoff's inputs give (EVAL_REPORT 102, 110)."""
    version = inputs.get(renovations.VERSION_INPUT) if isinstance(inputs, dict) else None
    out: dict[str, Any] = {
        "age": component_age.from_inputs(inputs),
        "removal": renovations.removal_from_inputs(inputs),
        "project": renovations.project_from_inputs(inputs),
        "renovations_version": version if isinstance(version, int) else None,
    }
    threshold = measure_drafts.blocking_threshold(inputs)
    if threshold is not None:
        out["draft_blocks"] = threshold
    return out


# --------------------------------------------------------------------------- response models


class CheckOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    severity: Literal["ok", "warning", "error", "not_checked"]
    message: str


class AcquisitionCostOut(BaseModel):
    category: str
    amount: Decimal
    description: str | None
    authority: str = Field(description="Why the category is capitalized.")


class WorksheetOut(BaseModel):
    """``price + capitalized acquisition costs − land`` with every check."""

    purchase_price: Decimal
    acquisition_costs: list[AcquisitionCostOut]
    capitalized_costs: Decimal = Field(description="CC: the sum of the accepted costs.")
    land: Decimal
    land_method: str
    land_source: str = Field(description="Where the land figure comes from, in words.")
    building_basis: Decimal = Field(description="B = purchase price − land.")
    total_basis: Decimal = Field(description="T = B + CC: the depreciable basis.")
    property_use: str
    recovery_period: Decimal = Field(description="27.5 or 39 (years) for the building.")
    placed_in_service_date: date
    acquisition_date: date | None
    state: str | None
    zip: str | None
    location_source: str | None
    checks: list[CheckOut]


class ScheduleBucketOut(BaseModel):
    bucket: Bucket
    assets: int
    rcn: Decimal
    rcnld: Decimal | None = Field(
        default=None, description="RCN less depreciation; null undepreciated."
    )


class ScheduleOut(BaseModel):
    """The revision's replacement-cost schedule, with or without an intake."""

    assets: int
    priced: int
    rcn_total: Decimal
    rcnld_total: Decimal | None = Field(
        default=None, description="The priced rows' RCN less depreciation; null undepreciated."
    )
    concealed: int = Field(default=0, description="Rows the structure model wrote.")
    concealed_rcn: Decimal = Field(default=Decimal("0.00"), description="Their RCN.")
    by_bucket: list[ScheduleBucketOut]
    unpriced: list[uuid.UUID] = Field(description="Assets with no cost (no quantity or no row).")
    land: list[uuid.UUID] = Field(
        description="Assets classified as land: not depreciable, not in the schedule."
    )


class AllocatedAssetOut(BaseModel):
    asset_id: uuid.UUID
    category: str
    bucket: Bucket
    rcn: Decimal
    rcnld: Decimal | None = Field(
        default=None, description="RCN less depreciation (when depreciated)."
    )
    allocated: Decimal
    rounding_cents: int = Field(
        description="Cents this row gained (+) or lost (−) against plain half-up rounding so "
        "the rows sum to the total."
    )
    label: str | None = None
    concealed: bool = False


class BucketAllocationOut(BaseModel):
    bucket: Bucket
    rows: int
    rcn: Decimal
    rcnld: Decimal | None = None
    allocated: Decimal
    percent: Decimal = Field(description="Of the total, to 0.1.")
    share: Decimal = Field(description="Of the total, to 6 places.")
    building: Decimal = Field(description="B × allocated / T (the pro-rata block).")
    closing_costs: Decimal = Field(description="allocated − building; sums to CC.")


class SystemAllocationOut(BaseModel):
    system: str
    rcn: Decimal
    rcnld: Decimal | None = None
    allocated: Decimal


class AllocationOut(BaseModel):
    building_basis: Decimal
    closing_costs: Decimal
    total: Decimal
    rcn_total: Decimal
    rcnld_total: Decimal | None = Field(
        default=None, description="ΣRCNLD when the factor scaled RCNLD (`depreciated`)."
    )
    depreciated: bool = Field(
        default=False,
        description="True: the factor is T / ΣRCNLD (the structure model's method); false: "
        "T / ΣRCN (the uniform factor the ATG objects to).",
    )
    factor: Decimal = Field(description="To 9 places (applied at full precision).")
    rows_sum: Decimal = Field(
        description="The allocated rows' sum; equals `total` by construction."
    )
    residual_cents: int = Field(description="Cents moved by the largest-remainder rule in all.")
    by_bucket: list[BucketAllocationOut]
    by_system: list[SystemAllocationOut] | None = Field(
        description="The twelve building systems (every row is mapped by its label; a row "
        "with no label is Miscellaneous Building Components)."
    )
    by_system_reason: str | None
    assets: list[AllocatedAssetOut] = Field(
        description="Every row, in the revision's row order: by room, label and category, "
        "and rows equal on those in an order that is the same in every revision of the study "
        "(EVAL_REPORT 118). A revision built before that order was recorded lists them in "
        "asset id order."
    )
    checks: list[CheckOut]


class NotProducedOut(BaseModel):
    system: str
    reason: str


class ModelOut(BaseModel):
    name: str
    cls: str = Field(description="economy, average, custom or luxury")
    type: str = Field(description="1 story ... 3 story")
    source: str
    class_source: str
    type_source: str


class BuildingRcnOut(BaseModel):
    amount: Decimal
    source: Literal["appraisal_cost_approach", "square_foot_model"]
    formula: str
    inputs: dict[str, str]
    assumptions: list[str]
    checks: list[CheckOut]
    needs_review: bool
    model: ModelOut


class ComponentOut(BaseModel):
    component: str
    name: str
    share: Decimal = Field(description="Of the building RCN after Overhead is spread, to 6 places.")
    top_down: Decimal
    itemized: Decimal
    itemized_assets: int
    unpriced_assets: int
    residual: Decimal = Field(description="top_down − itemized, clamped at zero.")
    clamped: Decimal = Field(description="The excess when the itemized rows exceed the model.")
    concealed: Decimal = Field(description="The concealed rows written against this component.")


class ConcealedOut(BaseModel):
    asset_id: uuid.UUID
    label: str
    system: str = Field(description="The engineer's row.")
    category: str
    bucket: Bucket
    component: str | None
    rcn: Decimal | None


class StructureOut(BaseModel):
    """The structure model as recomputed from the appraisal for this result."""

    building_rcn: BuildingRcnOut | None
    components: list[ComponentOut]
    concealed: list[ConcealedOut] = Field(description="The concealed rows of the schedule.")
    outside_model: Decimal = Field(description="Priced itemized rows the model does not include.")


class DepreciationOut(BaseModel):
    rate: Decimal = Field(description="0..1, applied to every row.")
    method: Literal["appraisal_physical_depreciation", "age_life"]
    source: str
    checks: list[CheckOut]


class CauseOut(BaseModel):
    code: str
    cause: str = Field(description="The guide's words (ATG ch. 3 D(6)).")
    finding: str = Field(description="What this study's data says about it.")


class ComponentLineOut(BaseModel):
    component: str
    top_down: Decimal
    itemized: Decimal
    concealed: Decimal
    clamped: Decimal


class ReconciliationOut(BaseModel):
    status: Literal["reconciled", "unreconciled", "not_checked"]
    building_basis: Decimal = Field(description="B: the purchase price less land.")
    rcn_total: Decimal
    rcnld_total: Decimal | None
    gap: Decimal | None = Field(description="B − RCNLD.")
    gap_share: Decimal | None = Field(description="Of B, to 6 places.")
    tolerance: Decimal
    implied_uniform_factor: Decimal | None = Field(
        description="T / ΣRCN: what the uniform step-up would have been; a diagnostic only."
    )
    by_component: list[ComponentLineOut]
    unassigned_remainders: list[ComponentLineOut] = Field(
        description="Components whose residual has no concealed row (Specialties)."
    )
    outside_model: Decimal
    unpriced_assets: int
    appraisal_check: CheckOut
    causes: list[CauseOut]
    checks: list[CheckOut]


class ComponentAgeOut(BaseModel):
    """A row depreciated on its own age (EVAL_REPORT 102, docs/api/OVERRIDES.md section 7)."""

    asset_id: uuid.UUID
    label: str | None
    category: str
    effective_age: Decimal | None = Field(
        description="Years, as of the acquisition's placed-in-service year; null when a year "
        "installed cannot be turned into an age (no intake) or lies after it."
    )
    year_installed: int | None
    economic_life: Decimal
    rate: Decimal | None = Field(description="effective_age / economic_life, to 6 places.")
    replaced_rate: Decimal = Field(description="The appraiser's rate the row would have had.")
    source: str
    source_detail: str
    reason: str
    rcn: Decimal | None
    rcnld: Decimal | None


class CostIndexStatusOut(BaseModel):
    """The time index the revision's dollars rest on (COST_INDICES.md section 10): what the
    engineer must enter, when the cost year has no loaded index."""

    cost_year: int
    status: Literal["published", "missing", "converted"] = Field(
        description="`published`: the cost year's index is loaded (RSMeans' value, cited); "
        "`missing`: no index for the year, the latest loaded one is applied and every priced "
        "row is flagged `cost:YEAR_INDEX_MISSING`; `converted`: the year's value was converted "
        "from another series (flagged `cost:YEAR_INDEX_CONVERTED`)."
    )
    factor: Decimal = Field(description="The year factor applied (index / Jan. 1, 2020 index).")
    applied: str = Field(description="The index value and citation the factor rests on.")
    needed: str | None = Field(
        description="When not `published`: the value the engineer must enter, in words."
    )
    how: str | None = Field(description="When not `published`: where to enter it.")
    assumption: str | None = Field(description="The assumption written on every priced row.")


class BlockerOut(BaseModel):
    """One reason the allocation (and so the report) is withheld (EVAL_REPORT 78)."""

    code: str = Field(
        description="Stable: `input:<input>` (a missing input; `docs/api/STUDY_RESULT.md` lists "
        "them), `unpriced`, `unclassified`, `appraisal_fields`, `building_rcn`, "
        "`depreciation`, `cost_index`, `measure:draft_unverified` (a measurement Basis drafted, "
        "not verified, could move more dollars than `MEASURE_DRAFT_VERIFY_USD`; EVAL_REPORT "
        "110), `cost_material` (the cost table has no row for an asset's label in its "
        "material; EVAL_REPORT 117)."
    )
    message: str = Field(description="What is missing, in the reviewer's words.")
    assets: int = Field(
        description="The assets it leaves unpriced or unclassified; 0 for the study."
    )
    fix: str = Field(description="Where the engineer supplies it.")


class StudyResultOut(BaseModel):
    """``GET /v1/studies/{id}/result`` and the export's ``summary.basis``."""

    revision: int
    intake: bool = Field(description="Whether the study has an intake.")
    missing: list[str] = Field(
        description="What the result lacks: `intake` (no basis without it), `building_rcn` "
        "(no appraisal cost approach and no living area), `depreciation` (no rate), "
        "`allocation` (nothing priced, or the reconciliation is not within tolerance), "
        "`cost_index` (no loaded index for the cost year: `cost_index` says which value to "
        "enter), `repricing` (the recorded pricing is stale: `pricing` says why), `blockers` "
        "(an input the dollars need is missing: `blockers` lists each), or nothing."
    )
    blockers: list[BlockerOut] = Field(
        default_factory=list,
        description="Every reason the allocation is withheld because an input is missing, an "
        "asset is unpriced or unclassified, or the building model stands on an assumed input "
        "(EVAL_REPORT 78): no report is rendered or signed while one remains.",
    )
    cost_index: CostIndexStatusOut | None = Field(
        default=None,
        description="The time index the dollars rest on; null without structure inputs.",
    )
    worksheet: WorksheetOut | None
    schedule: ScheduleOut
    structure: StructureOut | None = None
    depreciation: DepreciationOut | None = None
    reconciliation: ReconciliationOut | None = None
    allocation: AllocationOut | None
    not_produced: list[NotProducedOut] = Field(
        description="Concealed systems with no priced row in this schedule, so the gap to the "
        "basis is explicit."
    )
    component_ages: list[ComponentAgeOut] | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="The acquisition rows depreciated on their own age-life ratio instead of "
        "the appraiser's rate (EVAL_REPORT 102); absent when no row carries an age.",
    )
    renovations: RenovationsOut | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="The renovation projects: each after-service project's schedule (its own "
        "dates, priced from its invoices), the dispositions of the acquisition lines they "
        "removed, the before-service projects (docs/api/RENOVATIONS.md); absent when the study "
        "has no renovations.",
    )
    pricing: PricingStatusOut | None = Field(
        default=None,
        description="What the revision's dollars were priced with (recorded on its cost rows) "
        "against what the study's current intake and index store give. The structure, the "
        "reconciliation and the allocation use the recorded pricing, never a newer index. "
        "When `stale`, the allocation is withheld (`missing` lists `repricing`) until a "
        "reprice builds a revision priced with the current inputs. Null without structure "
        "inputs.",
    )


# --------------------------------------------------------------------------- compute


def _checks(checks: Iterable[Check | StructureCheck]) -> list[CheckOut]:
    return [
        CheckOut.model_validate(
            {
                "code": c.code,
                "severity": getattr(c.severity, "value", c.severity),
                "message": c.message,
            }
        )
        for c in checks
    ]


def worksheet_out(ws: BasisWorksheet, intake: StudyIntake) -> WorksheetOut:
    return WorksheetOut(
        purchase_price=ws.purchase_price,
        acquisition_costs=[
            AcquisitionCostOut(
                category=c.category.value,
                amount=c.amount,
                description=c.description,
                authority=CAPITALIZED[c.category],
            )
            for c in ws.acquisition_costs
        ],
        capitalized_costs=ws.capitalized_costs,
        land=ws.land,
        land_method=ws.land_method.value,
        land_source=ws.land_source,
        building_basis=ws.building_basis,
        total_basis=ws.total_basis,
        property_use=ws.property_use.value,
        recovery_period=ws.recovery_period,
        placed_in_service_date=ws.placed_in_service_date,
        acquisition_date=ws.acquisition_date,
        state=intake.state,
        zip=intake.zip,
        location_source=intake.location_source,
        checks=_checks(ws.checks),
    )


def allocation_out(allocation: Allocation, rows: dict[str, ScheduleRow]) -> AllocationOut:
    return AllocationOut(
        building_basis=allocation.building_basis,
        closing_costs=allocation.closing_costs,
        total=allocation.total,
        rcn_total=allocation.rcn_total,
        rcnld_total=allocation.rcnld_total,
        depreciated=allocation.depreciated,
        factor=allocation.factor,
        rows_sum=allocation.rows_sum,
        residual_cents=allocation.residual_cents,
        by_bucket=[
            BucketAllocationOut(
                bucket=Bucket(t.bucket),
                rows=t.rows,
                rcn=t.rcn,
                rcnld=t.rcnld,
                allocated=t.allocated,
                percent=t.percent,
                share=t.share,
                building=t.building,
                closing_costs=t.closing_costs,
            )
            for t in allocation.by_bucket
        ],
        by_system=(
            None
            if allocation.by_system is None
            else [
                SystemAllocationOut(
                    system=s.system, rcn=s.rcn, rcnld=s.rcnld, allocated=s.allocated
                )
                for s in allocation.by_system
            ]
        ),
        by_system_reason=allocation.by_system_reason,
        assets=[
            AllocatedAssetOut(
                asset_id=uuid.UUID(r.id),
                category=rows[r.id].category,
                bucket=Bucket(r.bucket),
                rcn=r.rcn,
                rcnld=r.rcnld,
                allocated=r.allocated,
                rounding_cents=r.rounding_cents,
                label=rows[r.id].label,
                concealed=rows[r.id].concealed,
            )
            for r in allocation.rows
        ],
        checks=_checks(allocation.checks),
    )


def _structure_out(
    building: BuildingRcn | None,
    carve: CarveOut | None,
    concealed: list[ScheduleRow],
    concealed_by_component: dict[str, Decimal],
    split: SplitMethod = DEFAULT_SPLIT,
) -> StructureOut:
    components: list[ComponentOut] = []
    if building is not None and carve is not None:
        shares = split_shares(building.model, split)
        for c in carve.components:
            components.append(
                ComponentOut(
                    component=c.component,
                    name=COMPONENT_NAMES[c.component],
                    share=shares[c.component],
                    top_down=c.top_down,
                    itemized=c.itemized,
                    itemized_assets=c.itemized_assets,
                    unpriced_assets=c.unpriced_assets,
                    residual=c.residual,
                    clamped=c.clamped,
                    concealed=concealed_by_component.get(c.component, Decimal("0.00")),
                )
            )
    return StructureOut(
        building_rcn=(
            None
            if building is None
            else BuildingRcnOut(
                amount=building.amount,
                source=building.source,
                formula=building.formula,
                inputs=building.inputs,
                assumptions=list(building.assumptions),
                checks=_checks(building.checks),
                needs_review=building.needs_review,
                model=ModelOut(
                    name=building.model.name,
                    cls=building.model.cls,
                    type=building.model.type,
                    source=building.model.cite(),
                    class_source=building.model_choice.class_source,
                    type_source=building.model_choice.type_source,
                ),
            )
        ),
        components=components,
        concealed=[
            ConcealedOut(
                asset_id=uuid.UUID(r.asset_id),
                label=r.label or "",
                system=ENGINEER_ROWS.get(r.label or "", r.category),
                category=r.category,
                bucket=Bucket(r.bucket),
                component=mapping_for(r.label).component,
                rcn=r.rcn,
            )
            for r in concealed
        ],
        outside_model=Decimal("0.00") if carve is None else carve.outside_model,
    )


def _reconciliation_out(r: Reconciliation) -> ReconciliationOut:
    def line(
        component: str, top: Decimal, item: Decimal, conc: Decimal, clamp: Decimal
    ) -> ComponentLineOut:
        return ComponentLineOut(
            component=component, top_down=top, itemized=item, concealed=conc, clamped=clamp
        )

    by_component = {c.component: c for c in r.by_component}
    return ReconciliationOut(
        status=r.status,
        building_basis=r.building_basis,
        rcn_total=r.rcn_total,
        rcnld_total=r.rcnld_total,
        gap=r.gap,
        gap_share=r.gap_share,
        tolerance=r.tolerance,
        implied_uniform_factor=r.implied_uniform_factor,
        by_component=[
            line(c.component, c.top_down, c.itemized, c.concealed, c.clamped)
            for c in r.by_component
        ],
        unassigned_remainders=[
            line(
                component,
                by_component[component].top_down,
                by_component[component].itemized,
                Decimal("0.00"),
                by_component[component].clamped,
            )
            for component, _ in r.unassigned_remainders
            if component in by_component
        ],
        outside_model=r.outside_model,
        unpriced_assets=r.unpriced_assets,
        appraisal_check=_checks([r.appraisal_check])[0],
        causes=[
            CauseOut(code=code, cause=cause, finding=finding) for code, cause, finding in r.causes
        ],
        checks=_checks(r.checks),
    )


def cost_index_status(structure: StructureInputs) -> CostIndexStatusOut:
    """What the cost year's time factor rests on, and what to enter when it is missing."""
    year = structure.year or year_factor_index(structure.cost_year)
    cost_year = structure.cost_year
    if year.assumption is not None:
        status: Literal["published", "missing", "converted"] = "missing"
        needed: str | None = (
            f"the {cost_year} RSMeans Historical Cost Index (Jan. 1, 1993 = 100; the July "
            f"{cost_year} value, as the books' table lists past years) with its citation"
        )
        how: str | None = (
            "POST /v1/cost-indices (series historical, the year, the value, as_of, citation), "
            "python -m basis.costs.refresh enter, or the refresh job with COST_INDEX_FETCH=on "
            "(Gordian publishes the quarterly value free); then rerun the assets step"
        )
    elif year.conversion is not None:
        status, needed, how = (
            "converted",
            f"the published {cost_year} RSMeans Historical Cost Index (the stored value is a "
            "conversion from another series; a published value outranks it)",
            "POST /v1/cost-indices or python -m basis.costs.refresh enter",
        )
    else:
        status, needed, how = "published", None, None
    return CostIndexStatusOut(
        cost_year=cost_year,
        status=status,
        factor=year.factor,
        applied=year.citation(),
        needed=needed,
        how=how,
        assumption=year.assumption or year.conversion,
    )


UNCLASSIFIED_PREFIX: Final = "Unclassified:"


def report_blockers(
    rows: Sequence[ScheduleRow],
    structure: StructureInputs | None,
    building: BuildingRcn | None,
    depr: Depreciation | None,
    index_out: CostIndexStatusOut | None,
) -> list[Blocker]:
    """Every reason the revision's dollars would stand on something missing (EVAL_REPORT 78;
    :mod:`basis.domain.money_inputs`): the rows' missing inputs, the rows left unpriced or
    unclassified for another reason, and the study-level inputs (the appraisal's fields,
    the building's cost new and what it was sized on, the depreciation, the cost year's
    index, the location factor). Land rows are not schedule rows and are not checked."""
    out: list[Blocker] = []
    input_codes = [code for r in rows for code in codes_in(r.review_reason)]
    out += row_blockers(input_codes)
    unpriced = [r for r in rows if r.rcn is None and not codes_in(r.review_reason)]
    # EVAL_REPORT 117: a row the table prices in other materials only has its own blocker,
    # because its fix is not the missing row's (the label has a row; the material has none).
    no_material_row = [r for r in unpriced if material_row_missing(r.review_reason)]
    if no_material_row:
        unpriced = [r for r in unpriced if not material_row_missing(r.review_reason)]
        out.append(
            Blocker(
                MATERIAL_BLOCKER,
                "the cost table prices these assets' labels in other materials than theirs; "
                "another material's price is not used",
                len(no_material_row),
                "set the unit price at the assets review (the cost book's line for the "
                "material), or correct the material at the components review",
            )
        )
    if unpriced:
        out.append(
            Blocker(
                "unpriced",
                "the cost table has no row for these assets, or prices them per a unit the "
                "takeoff does not measure",
                len(unpriced),
                "add the row to the cost table, or enter the measured quantity at the assets "
                "review",
            )
        )
    unclassified = [r for r in rows if r.category.startswith(UNCLASSIFIED_PREFIX)]
    if unclassified:
        out.append(
            Blocker(
                "unclassified",
                "no classification could be made for these assets (the classifier was "
                "unavailable or gave no usable answer); a default building class is not used",
                len(unclassified),
                "set the class at the assets review",
            )
        )
    drafts = [r.draft_blocks for r in rows if r.draft_blocks is not None]
    if drafts:
        # Pricing rule (a), EVAL_REPORT 110: an unverified draft above the threshold.
        out.append(
            Blocker(
                measure_drafts.BLOCKER,
                measure_drafts.blocker_message(len(drafts), min(drafts)),
                len(drafts),
                measure_drafts.BLOCKER_FIX,
            )
        )
    if structure is None:
        out.append(
            Blocker(
                "appraisal_fields",
                "the appraisal has no extracted fields, so the building's cost and its "
                "reconciliation against the purchase price cannot be made",
                0,
                "fix the appraisal's extraction at the appraisal review",
            )
        )
        return out
    study_codes: list[str] = []
    if structure.location_source is None or structure.location_source.startswith(
        "COST_LOCATION_FACTOR setting"
    ):
        study_codes.append("location")
    if structure.year_source is None or structure.year_source.startswith("COST_YEAR setting"):
        study_codes.append("cost_year")
    if building is not None:
        study_codes += [c for c in building.missing_inputs if c not in study_codes]
    for code in study_codes:
        found = missing_input(code)
        out.append(Blocker(f"input:{code}", found.what, 0, found.fix))
    if building is None:
        out.append(
            Blocker(
                "building_rcn",
                "the building's cost new could not be computed (no cost approach and no living "
                "area)",
                0,
                "add the cost approach or the living area at the appraisal review",
            )
        )
    if depr is None:
        out.append(
            Blocker(
                "depreciation",
                "the appraisal prints neither the physical depreciation nor the effective age "
                "and remaining economic life",
                0,
                "add cost_approach.depreciation_physical, or the effective age and remaining "
                "economic life, at the appraisal review",
            )
        )
    if index_out is not None and index_out.status == "missing":
        out.append(
            Blocker(
                "cost_index",
                f"no RSMeans Historical Cost Index is loaded for {index_out.cost_year}",
                0,
                index_out.how or "enter the year's index",
            )
        )
    return out


def compute_result(
    rows: Iterable[ScheduleRow],
    intake: StudyIntake | None,
    revision: int,
    structure: StructureInputs | None = None,
    pricing: PricingStatusOut | None = None,
    renovations: StudyRenovations | None = None,
    renovations_version: int = 0,
) -> StudyResultOut:
    """The result of one revision (pure). Rows are taken in their ``order`` (the revision's
    stable row order, :func:`stable_order`), the asset id last; rows that carry none (a
    revision built before EVAL_REPORT 118, a caller that gives none) in asset id order. The
    order decides which of two rows with equal remainders takes the allocation's last cent,
    and the order every list of the result is in. ``structure``
    is the revision's structure inputs as priced (:func:`load_result_inputs`); a stale
    ``pricing`` withholds the allocation. ``renovations`` (with its version) is the study's
    renovations document (EVAL_REPORT 102): the rows a project holds leave the acquisition
    and make its schedule (:mod:`basis.evidence.renovations`)."""
    every = sorted(rows, key=lambda r: (r.order, r.asset_id))
    project_rows = [r for r in every if r.project is not None]
    ordered = [r for r in every if r.project is None]
    by_id = {r.asset_id: r for r in ordered}
    land = [uuid.UUID(r.asset_id) for r in ordered if r.bucket == Bucket.LAND.value]
    schedule_rows = [r for r in ordered if r.bucket != Bucket.LAND.value]
    priced = [r for r in schedule_rows if r.rcn is not None]
    unpriced = [uuid.UUID(r.asset_id) for r in schedule_rows if r.rcn is None]
    rcn_of = {r.asset_id: r.rcn for r in priced if r.rcn is not None}
    concealed = [r for r in schedule_rows if r.concealed]
    itemized = [r for r in schedule_rows if not r.concealed]
    zero = Decimal("0.00")

    # The structure model, recomputed from the appraisal (the pure pieces of
    # basis.domain.structure); the concealed rows themselves are in the schedule.
    building: BuildingRcn | None = None
    carve: CarveOut | None = None
    depr: Depreciation | None = None
    if structure is not None:
        building = building_rcn(
            structure.measurements,
            structure.cost_approach,
            cost_year=structure.cost_year,
            year_source=structure.year_source,
            location_factor=structure.location_factor,
            location_source=structure.location_source,
            rcn_source=structure.rcn_source,
            year=structure.year,
            model_override=structure.model_override,
            modifications=structure.modifications,
        )
        depr = depreciation(structure.cost_approach, structure.depreciation_method)
        if building is not None:
            # The small systems inside the model are carved from their component like the
            # itemized rows (STRUCTURE_MODEL.md section 3.6).
            carve = carve_out(
                split_building(building, structure.split),
                [ItemizedRow(r.label, r.rcn) for r in itemized]
                + [
                    ItemizedRow(r.label, r.rcn)
                    for r in concealed
                    if r.label in SMALL_SYSTEM_LABELS and inside_model(r.label)
                ],
                carve=structure.carve,
            )
    concealed_by_component: dict[str, Decimal] = {}
    for r in concealed:
        component = mapping_for(r.label).component
        if component is not None and r.rcn is not None:
            concealed_by_component[component] = concealed_by_component.get(component, zero) + r.rcn

    # Depreciation on every priced row: the appraiser's rate, or a row's own age-life ratio
    # (EVAL_REPORT 102).
    rcnld_of: dict[str, Decimal] = {}
    as_of = None if intake is None else intake.placed_in_service_date.year
    ages = _ages(schedule_rows, as_of, depr)
    if depr is not None and priced:
        if not ages:
            values = depreciate([rcn_of[r.asset_id] for r in priced], depr.rate)
        else:
            rates = [ages.get(r.asset_id) or depr.rate for r in priced]
            values = depreciate_by_row([rcn_of[r.asset_id] for r in priced], rates)
        rcnld_of = {r.asset_id: v for r, v in zip(priced, values, strict=True)}

    by_bucket = [
        ScheduleBucketOut(
            bucket=Bucket(bucket),
            assets=sum(r.bucket == bucket for r in schedule_rows),
            rcn=sum((rcn_of[r.asset_id] for r in priced if r.bucket == bucket), zero),
            rcnld=(
                sum((rcnld_of[r.asset_id] for r in priced if r.bucket == bucket), zero)
                if rcnld_of
                else None
            ),
        )
        for bucket in BUCKET_ORDER
        if any(r.bucket == bucket for r in schedule_rows)
    ]
    rcn_total = sum(rcn_of.values(), zero)
    rcnld_total = sum(rcnld_of.values(), zero) if rcnld_of else None
    schedule = ScheduleOut(
        assets=len(schedule_rows),
        priced=len(priced),
        rcn_total=rcn_total,
        rcnld_total=rcnld_total,
        concealed=len(concealed),
        concealed_rcn=sum((r.rcn for r in concealed if r.rcn is not None), zero),
        by_bucket=by_bucket,
        unpriced=unpriced,
        land=land,
    )
    produced = {r.label for r in concealed if r.rcn is not None and r.label}
    not_produced = [
        NotProducedOut(
            system=ENGINEER_ROWS[label], reason=f"{CATEGORIES[label]}; {NOT_PRODUCED_REASON}"
        )
        for label in SYSTEM_LABELS
        if label not in produced
    ]

    missing: list[str] = []
    ws_out: WorksheetOut | None = None
    alloc_out: AllocationOut | None = None
    reconciliation_out: ReconciliationOut | None = None
    index_out = None if structure is None else cost_index_status(structure)
    project_schedule = [r for r in project_rows if r.bucket != Bucket.LAND.value]
    blockers = report_blockers(
        schedule_rows + project_schedule, structure, building, depr, index_out
    )
    blockers += _age_blockers(schedule_rows, as_of, depr)
    if index_out is not None and index_out.status == "missing":
        missing.append("cost_index")
    if structure is not None and building is None:
        missing.append("building_rcn")
    if structure is not None and depr is None:
        missing.append("depreciation")
    if intake is None:
        missing.append("intake")
    else:
        if blockers:
            missing.append("blockers")
        ws = worksheet(intake.to_basis_inputs())
        ws_out = worksheet_out(ws, intake)
        rcn_rows = [
            RcnRow(
                id=r.asset_id,
                bucket=r.bucket,
                rcn=rcn_of[r.asset_id],
                label=r.category,
                systems=REPORT_ROW_SYSTEMS.get(r.category) or ((mapping_for(r.label).system, ONE),),
                rcnld=rcnld_of.get(r.asset_id),
            )
            for r in priced
        ]
        if structure is not None:
            reconciliation = reconcile(
                # A before-service renovation is in what the photographs show (EVAL_REPORT 102).
                building_basis=ws.building_basis + improvements_before_service(intake),
                total_basis=ws.total_basis,
                rcn_total=rcn_total,
                rcnld_total=rcnld_total,
                building=building,
                carve=carve,
                concealed_by_component=concealed_by_component,
                unpriced_assets=len(unpriced),
                land_checks=[
                    StructureCheck(c.code, c.severity.value, c.message)
                    for c in ws.checks
                    if c.code.startswith("land_")
                ],
                depreciation_=depr,
                purchase_price=ws.purchase_price,
                pricing=structure.pricing(),
            )
            reconciliation_out = _reconciliation_out(reconciliation)
            allocate_rows = reconciliation.status == "reconciled"
            depreciated = True
            if pricing is not None and pricing.stale:
                # Reconciled against dollars the current inputs no longer give: withheld
                # until a reprice (the reconciliation itself is still shown).
                allocate_rows = False
                missing.append("repricing")
        else:
            allocate_rows = True
            depreciated = False
        if blockers:
            # A dollar the report would show stands on a missing input (EVAL_REPORT 78): no
            # allocation, so no report and no signature, until every blocker is resolved.
            allocate_rows = False
        if allocate_rows:
            try:
                allocation = allocate(
                    rcn_rows, ws.building_basis, ws.capitalized_costs, depreciated=depreciated
                )
            except BasisError:
                # No rows, or a schedule whose RCN is zero: nothing to allocate to.
                missing.append("allocation")
            else:
                alloc_out = allocation_out(allocation, by_id)
        else:
            missing.append("allocation")
    built_with = {r.renovations_version for r in every if r.renovations_version is not None}
    allocated_of = (
        {} if alloc_out is None else {str(a.asset_id): a.allocated for a in alloc_out.assets}
    )
    renovations_out, renovation_blockers = compute_renovations(
        renovations,
        renovations_version,
        max(built_with) if built_with else None,
        intake=intake,
        acquisition=None
        if alloc_out is None
        else [
            AcquisitionLine(
                asset_id=r.asset_id,
                label=r.label,
                category=r.category,
                bucket=r.bucket,
                allocated=allocated_of.get(r.asset_id, Decimal("0.00")),
                removal_project=None if r.removal is None else r.removal.project,
                disposition_date=None if r.removal is None else r.removal.disposition_date,
                removed_share=Decimal(1) if r.removal is None else r.removal.share,
                removal_reason="" if r.removal is None else r.removal.reason,
            )
            for r in schedule_rows
            if r.asset_id in allocated_of
        ],
        project_rows=[
            ProjectRow(
                asset_id=r.asset_id,
                label=r.label,
                category=r.category,
                bucket=r.bucket,
                rcn=r.rcn,
                project=r.project or "",
                removal_project=None if r.removal is None else r.removal.project,
            )
            for r in project_schedule
        ],
        ages=[(r.label or "", r.age) for r in schedule_rows if r.age is not None],
    )
    if renovation_blockers:
        blockers += renovation_blockers
        if intake is not None and "blockers" not in missing:
            missing.append("blockers")
        if alloc_out is not None:
            # Withheld like any other blocker: no report while one remains.
            alloc_out = None
            missing.append("allocation")
    structure_out = (
        None
        if structure is None
        else _structure_out(building, carve, concealed, concealed_by_component, structure.split)
    )
    return StudyResultOut(
        revision=revision,
        intake=intake is not None,
        missing=missing,
        blockers=[BlockerOut(**asdict(b)) for b in blockers],
        cost_index=index_out,
        worksheet=ws_out,
        schedule=schedule,
        structure=structure_out,
        depreciation=(
            None
            if depr is None
            else DepreciationOut(
                rate=depr.rate, method=depr.method, source=depr.source, checks=_checks(depr.checks)
            )
        ),
        reconciliation=reconciliation_out,
        allocation=alloc_out,
        not_produced=not_produced,
        component_ages=_ages_out(schedule_rows, ages, as_of, depr, rcn_of, rcnld_of),
        renovations=renovations_out,
        pricing=pricing,
    )


def _ages(
    rows: Sequence[ScheduleRow], as_of: int | None, depr: Depreciation | None
) -> dict[str, Decimal | None]:
    """Each aged acquisition row's age-life rate (None when its age cannot be used: a year
    installed with no intake, after the placed-in-service year, or an age at or past its
    life; those are blockers, :func:`_age_blockers`)."""
    out: dict[str, Decimal | None] = {}
    for r in rows:
        if r.age is None:
            continue
        age = r.age.age_at(as_of)
        if age is None or age < 0 or age >= r.age.economic_life:
            out[r.asset_id] = None
        else:
            out[r.asset_id] = component_age.age_life_rate(age, r.age.economic_life)
    return out


def _age_blockers(
    rows: Sequence[ScheduleRow], as_of: int | None, depr: Depreciation | None
) -> list[Blocker]:
    bad = [
        r
        for r in rows
        if r.age is not None
        and ((age := r.age.age_at(as_of)) is None or age < 0 or age >= r.age.economic_life)
    ]
    if not bad:
        return []
    return [
        Blocker(
            "component_age",
            "a row's age cannot be used: its year installed is after the acquisition's "
            "placed-in-service year (that is a renovation of the buyer's, a project), the study "
            "has no intake to date it against, or the age reaches its economic life",
            len(bad),
            "correct or clear the row's age at the assets review",
        )
    ]


def _ages_out(
    rows: Sequence[ScheduleRow],
    ages: dict[str, Decimal | None],
    as_of: int | None,
    depr: Depreciation | None,
    rcn_of: dict[str, Decimal],
    rcnld_of: dict[str, Decimal],
) -> list[ComponentAgeOut] | None:
    if not ages:
        return None
    out: list[ComponentAgeOut] = []
    for r in rows:
        if r.age is None:
            continue
        age = r.age.age_at(as_of)
        out.append(
            ComponentAgeOut(
                asset_id=uuid.UUID(r.asset_id),
                label=r.label,
                category=r.category,
                effective_age=age if ages.get(r.asset_id) is not None else None,
                year_installed=r.age.year_installed,
                economic_life=r.age.economic_life,
                rate=ages.get(r.asset_id),
                replaced_rate=Decimal(0) if depr is None else depr.rate,
                source=r.age.source,
                source_detail=r.age.source_detail,
                reason=r.age.reason,
                rcn=rcn_of.get(r.asset_id),
                rcnld=rcnld_of.get(r.asset_id),
            )
        )
    return out


# --------------------------------------------------------------------------- loading


def concealed_label(inputs: Any) -> tuple[str | None, bool]:
    """``(label, concealed)`` from a takeoff's inputs: the structure model writes
    ``concealed: true`` and the row's ``label``."""
    if not isinstance(inputs, dict):
        return None, False
    concealed = inputs.get("concealed") is True
    label = inputs.get("label")
    return (label if isinstance(label, str) else None), concealed


def stable_order(
    asset: Asset, component: Component | None, room: Room | None, inputs: Any
) -> tuple[str, ...]:
    """The asset's place in its revision's order (:func:`basis.domain.row_order.asset_key`:
    room, label, category, then what the row is and where it came from, its id last), from
    the lineage ``process_assets`` recorded on its takeoff (``inputs``). Empty for a row with
    no lineage recorded (a revision built before EVAL_REPORT 118): that row keeps the order
    it always had, by id. The export (:func:`basis.evidence.pack.assemble_pack`) and the
    result (:func:`load_schedule`) both order by this, so they agree to the cent. For a copy
    of such an older row (``inputs.ordered_as``, a reopen at the assets review): the id of the
    asset it copies alone, so the copy is allocated in the order the copied revision was."""
    lineage = row_order.lineage_of(inputs)
    if lineage is None:
        # A copy of a row built before the lineage was recorded is ordered as that row was.
        copied = row_order.ordered_as(inputs, "")
        return (copied,) if copied else ()
    return row_order.asset_key(
        room_name=None if room is None else room.name,
        label=component.label if component is not None else concealed_label(inputs)[0],
        category=asset.category,
        component=row_order.component_key(component, room, lineage),
        asset_id=asset.id,
    )


async def load_schedule(
    session: AsyncSession, study_id: uuid.UUID, revision: int
) -> list[ScheduleRow]:
    """The revision's assets with their cost estimates' totals, labels and concealed flags,
    each with its place in the revision's order (:func:`stable_order`)."""
    repo = AssetRepository(session)
    assets = await repo.list_for_revision(study_id, revision)
    ids = [a.id for a in assets]
    costs = await repo.cost_estimates(ids)
    takeoffs = await repo.takeoffs(ids)
    rooms_repo = RoomRepository(session)
    components = {c.id: c for c in await rooms_repo.components(study_id, revision)}
    rooms: dict[uuid.UUID, Room] = {}
    if any(row_order.lineage_of(t.inputs) for t in takeoffs.values()):
        rooms = {r.id: r for r in await rooms_repo.list_for_revision(study_id, revision)}
    rows: list[ScheduleRow] = []
    for asset in assets:
        cost = costs.get(asset.id)
        takeoff = takeoffs.get(asset.id)
        component = components.get(asset.component_id) if asset.component_id else None
        room = rooms.get(component.room_id) if component and component.room_id else None
        label, concealed = concealed_label(takeoff.inputs if takeoff else None)
        rows.append(
            ScheduleRow(
                asset_id=str(asset.id),
                category=asset.category,
                bucket=asset.bucket.value,
                rcn=None if cost is None or cost.total is None else cost.total,
                label=component.label if component is not None else label,
                concealed=concealed,
                review_reason=asset.review_reason,
                order=stable_order(asset, component, room, takeoff.inputs if takeoff else None),
                **annotations_of(takeoff.inputs if takeoff else None),
            )
        )
    return rows


async def load_structure_inputs(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    intake: StudyIntake | None,
    settings: Settings,
) -> StructureInputs | None:
    """The structure inputs of a revision: the appraisal's readings from its extraction
    fields and the study's cost index; None when no extraction has fields."""
    repo = ExtractionRepository(session)
    fields = []
    for extraction in await repo.list_for_revision(study_id, revision):
        fields.extend(await repo.fields(extraction.id))
    if not fields:
        return None
    measurements: BuildingMeasurements | None = measurements_from_fields(
        fields, sketch_tolerance=settings.sketch_tolerance
    )
    if measurements is not None and measurements.is_empty:
        measurements = None
    cost_approach = cost_approach_from_fields(fields)
    values = await load_index_values(session, settings)
    return structure_inputs(measurements, cost_approach, intake, settings, values)


async def load_result_inputs(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    intake: StudyIntake | None,
    intake_version: int | None,
    settings: Settings,
) -> tuple[StructureInputs | None, PricingStatusOut | None]:
    """The structure inputs of the revision *as it was priced* (the year, location and
    square-foot model recorded on its cost rows; :mod:`basis.evidence.pricing`) and its
    pricing status against the current intake and index store. ``(None, None)`` when the
    revision has no extraction fields."""
    live = await load_structure_inputs(session, study_id, revision, intake, settings)
    if live is None:
        return None, None
    recorded = await load_recorded(session, study_id, revision)
    values = await load_index_values(session, settings)
    index = resolve_index(live.measurements, intake, settings, values)
    current = current_pricing(
        live,
        intake_version=intake_version if intake is not None else None,
        property_class=intake.property_use.value if intake is not None else settings.property_class,
        location_citation=None if index.location is None else index.location.citation(),
        method=pricing_method(settings),
    )
    status = pricing_status(recorded, current, live)
    return structure_inputs_as_priced(live, recorded), status


def resolve_index(
    measurements: BuildingMeasurements | None,
    intake: StudyIntake | None,
    settings: Settings,
    values: IndexValues | None = None,
) -> CostIndex:
    """The cost index as ``process_assets`` resolves it (``TakeoffPlan.build``)."""
    setting_factor = Decimal(str(settings.cost_location_factor))
    values = values or book_values()
    if settings.cost_index == "study" and (measurements is not None or intake is not None):
        return resolve_cost_index(
            measurements,
            cost_year=settings.cost_year,
            location_factor=setting_factor,
            placed_in_service=None if intake is None else intake.placed_in_service_date,
            state=None if intake is None else intake.state,
            zip_code=None if intake is None else intake.zip,
            supplement=values.years,
            location_tables=values.location_tables,
        )
    return CostIndex(
        settings.cost_year,
        None,
        setting_factor,
        None,
        year_factor_index(settings.cost_year, values.years),
    )


def structure_inputs(
    measurements: BuildingMeasurements | None,
    cost_approach: Any,
    intake: StudyIntake | None,
    settings: Settings,
    values: IndexValues | None = None,
) -> StructureInputs:
    """The inputs with the cost index resolved as ``process_assets`` resolves it, from
    the store's ``values`` (the released book's alone when None)."""
    index = resolve_index(measurements, intake, settings, values)
    return StructureInputs(
        measurements=measurements,
        cost_approach=cost_approach,
        cost_year=index.cost_year,
        year_source=index.year_source,
        location_factor=index.location_factor,
        location_source=index.location_source,
        year=index.year,
        rcn_source=settings.structure_rcn_source,
        modifications=settings.structure_modifications == "on",
        specialties_residual=settings.structure_specialties_residual,
        cost_basis=settings.cost_basis,
        overhead_allocation=settings.structure_overhead_allocation,
    )


__all__ = [
    "NOT_PRODUCED",
    "AllocationOut",
    "ReconciliationOut",
    "ScheduleRow",
    "StructureOut",
    "StudyResultOut",
    "WorksheetOut",
    "annotations_of",
    "compute_result",
    "concealed_label",
    "load_schedule",
    "load_result_inputs",
    "load_structure_inputs",
    "resolve_index",
    "structure_inputs",
]
