"""The study report as data: an approved export plus the report inputs, every figure
computed here and every total checked (STUDY_REPORT_SPEC section 11).

:func:`build_report` is pure: the same export, inputs and date give the same
:class:`StudyReport`. It adds no number of its own: each figure comes from the export
(``summary.basis``: the worksheet, the allocation, the reconciliation, the structure model)
or is a sum of figures that do, and :func:`check` proves the sums tie to the cent before
anything is rendered. A failed check raises :class:`ReportError` with a ``BASIS-REPORT``
code: a schedule with a broken total is never shipped.

Lines: one per priced asset (its allocated share from ``allocation.assets``); an unpriced
asset whose quantity was measured with another one (``takeoff_inputs.measured_with_asset``,
the site-wide landscaping) is folded into that line as "also seen in"; any other unpriced
asset is listed as awaiting a measurement, outside the totals. Categories use the rules
table's name for the asset's row (one name per row, ATG C.5), else the component label.

Order (EVAL_REPORT 118): lines equal on class, category, location and description keep the
order of the export's assets, which is the same in every revision of a study. A line that
stands for several rows is the carrying row's in everything it prints: the category, the
class, the dollars and the material, which is the material the cost table priced it on
(EVAL_REPORT 117). An export whose rows carry no lineage (written before that order was
recorded) is reported exactly as it was: ties by asset id.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final

from basis.db.enums import Bucket
from basis.domain import counted_items
from basis.domain.row_order import lineage_of, ordered_as
from basis.domain.rules import RULES, canonical_key, lookup
from basis.errors.codes import E
from basis.report.inputs import ReportInputs, missing_for_final
from basis.report.tax import (
    QIP_AUTHORITY,
    QIP_TERMS,
    BonusDefault,
    ClassTerms,
    bonus_default,
    terms,
)

TEMPLATE_VERSION: Final = "1"
CENT: Final = Decimal("0.01")
EXPORT_FORMATS: Final = frozenset({"basis-export/2"})
CLASS_ORDER: Final = (Bucket.Y5, Bucket.Y7, Bucket.Y15, Bucket.Y27_5, Bucket.Y39)
# "08 71 20.40 0400" or "32 92 23.10 0200" in a cost source (RSMeans line numbers follow
# CSI MasterFormat: division, section, subsection, line).
MASTERFORMAT: Final = re.compile(r"\b(\d{2} \d{2} \d{2}(?:\.\d{2})?(?: \d{4})?)\b")


class ReportError(ValueError):
    """The export cannot be reported: ``code`` names why (``BASIS-REPORT-<nnn>``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{message} [{code}]")
        self.code = code


def money(value: Any) -> Decimal:
    """A stored amount as cents; ``None`` and ``""`` are zero."""
    if value is None or value == "":
        return Decimal(0)
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def masterformat_of(source: str | None) -> tuple[str, ...]:
    """The MasterFormat line numbers a cost source names, in order, without repeats."""
    seen: list[str] = []
    for found in MASTERFORMAT.findall(source or ""):
        if found not in seen:
            seen.append(found)
    return tuple(seen)


def category_name(label: str | None, material: str | None = None) -> tuple[str, str]:
    """``(key, display name)`` of an item's category: the rules-table row the label resolves
    to (its category, the table's one name for it), else the component label."""
    hit = lookup(label, material)
    key = hit.key if hit is not None else None
    if key is None and label:
        resolved = canonical_key(label)
        key = resolved[0] if resolved else None
    if key is not None and key in RULES:
        return key, RULES[key].category
    name = (label or "other").strip().lower()
    return name, name.replace("_", " ").capitalize()


# ------------------------------------------- plain words for what the export records in code
#
# The export keeps where a figure came from in the system's own terms: an extraction field's
# path and the reader that produced it (``cost_approach.depreciation_physical (azure)``), a
# setting's value (``square_foot_model``), a takeoff's source code (``default_150_sf``), a
# check's code (``land_hierarchy``). Those are for the study record. The report states the
# same facts in words a reader outside Basis can follow, and never names the reader: which
# service read a field is not the client's concern (EVAL_REPORT 115). An unknown code is shown
# with its underscores removed, never dropped.

_READING: Final = re.compile(
    r"\b(?P<section>[a-z][a-z0-9_]*)\.(?P<name>[a-z][a-z0-9_]*) "
    r"\((?P<reader>[a-z][a-z0-9_-]*)(?:, page (?P<page>\d+))?\)"
)
_FIELD_WORDS: Final[Mapping[str, str]] = {
    "cost_approach.depreciation_physical": "physical depreciation",
    "cost_approach.depreciation": "total depreciation",
    "cost_approach.total_cost_new": "total cost new",
    "cost_approach.remaining_economic_life": "remaining economic life",
    "improvements.effective_age_years": "effective age",
}
# A reading the engineer entered or corrected at the appraisal review.
_ENGINEER_READERS: Final = frozenset({"manual", "engineer"})


def plain_readings(text: str) -> str:
    """``text`` with each extraction reading (``section.field (reader[, page n])``) in words:
    "the appraisal's physical depreciation (page 3)"; a value the engineer entered says so.
    Anything else in ``text`` is kept as written."""

    def words(match: re.Match[str]) -> str:
        path = f"{match['section']}.{match['name']}"
        name = _FIELD_WORDS.get(path) or match["name"].replace("_", " ")
        by = ", entered by the engineer" if match["reader"] in _ENGINEER_READERS else ""
        page = f" (page {match['page']})" if match["page"] else ""
        return f"the appraisal's {name}{by}{page}"

    return _READING.sub(words, text)


_BUILDING_SOURCES: Final[Mapping[str, str]] = {
    "square_foot_model": "the cost source's square-foot model",
    "appraisal_cost_approach": "the appraisal's cost approach",
}

# Where a row's quantity came from, most specific first (:func:`quantity_basis`).
_QUANTITY_SOURCES: Final[Mapping[str, str]] = {
    "engineer": "measured, entered or verified by the engineer",
    "draft": "drafted by Basis from the photographs and public records",
    "appraisal_derived": "from the appraisal's dimensions",
    "structure_model": "from the cost source's building model",
    # EVAL_REPORT 119: a row that is another row's item (basis.domain.site_items). Said of
    # one row; such rows are left out of the methodology table's count (quantity_sources).
    "same_item": "the same item as another line, seen in another photograph",
    # EVAL_REPORT 123: an opening counted once for the property (basis.domain.counted_items).
    "counted_once": "counted in the photographs, once for the property",
}
SAME_ITEM_SOURCE: Final = "same_item"
_ROOM_AREA_SOURCES: Final[Mapping[str, str]] = {
    "gla_share": "from the room's share of the gross living area",
    "basement_share": "from the room's share of the basement area",
    "garage_area": "from the garage area",
    "room_photos_draft": "drafted by Basis from the photographs and public records",
}
COUNTED: Final = "counted in the photographs"


def quantity_basis(inputs: Mapping[str, Any]) -> str:
    """Where one row's quantity came from, from its takeoff inputs: the row's own source (the
    engineer, a draft, the appraisal's dimensions, the building model), else a count, else the
    room area it was sized on. A counted row is a count whatever its room's area came from:
    the export's summary files it under the room's area source, which read as "28 default 150
    sf" for 28 lights, doors and windows counted outside (live run 8)."""
    source = inputs.get("quantity_source")
    if source:
        return _QUANTITY_SOURCES.get(str(source)) or str(source).replace("_", " ")
    if inputs.get("method") == "count":
        return COUNTED
    area = inputs.get("room_area_source")
    if area:
        return _ROOM_AREA_SOURCES.get(str(area)) or str(area).replace("_", " ")
    return "not recorded"


def quantity_sources(assets: Sequence[Mapping[str, Any]], summary: Mapping[str, Any]) -> str:
    """The methodology table's Quantities line: how many rows per :func:`quantity_basis`, most
    rows first. An export whose assets carry no takeoff inputs (before they were exported)
    falls back to the summary's counts, in words where the code is known."""
    counts: dict[str, int] = defaultdict(int)
    for asset in assets:
        inputs = asset.get("takeoff_inputs")
        if isinstance(inputs, Mapping) and inputs:
            if inputs.get("quantity_source") == SAME_ITEM_SOURCE:
                # Another line's item seen in another photograph: it has no quantity of its
                # own, so it is not a quantity the client's table counts (EVAL_REPORT 119.8).
                continue
            counts[quantity_basis(inputs)] += 1
    if not counts:
        for code, n in (summary.get("area_sources") or {}).items():
            words = (
                _QUANTITY_SOURCES.get(code)
                or _ROOM_AREA_SOURCES.get(code)
                or str(code).replace("_", " ")
            )
            counts[words] += int(n)
    return "; ".join(
        f"{n} {words}" for words, n in sorted(counts.items(), key=lambda c: (-c[1], c[0]))
    )


# What each check is about, for the open review items (the code stays in the study record).
_CHECK_NAMES: Final[Mapping[str, str]] = {
    "land_hierarchy": "Land value: source used",
    "land_flat_percentage": "Land value: flat percentage",
    "land_share_of_price": "Land value: share of the price",
    "land_vs_appraisal_site_value": "Land value against the appraisal's site value",
    "land_vs_assessor_ratio": "Land value against the assessor's ratio",
    "land_value_date": "Land value: date",
    "recovery_period": "Recovery period of the building",
    "placed_in_service_date": "Placed-in-service date",
    "reconciliation": "Reconciliation to the actual cost",
    "appraisal_reconciles": "The appraisal's cost approach",
    "building_rcn_source": "Source of the building's replacement cost",
    "cost_approach_parts": "The appraisal's cost approach: its parts",
    "cost_year_index": "Cost year and index",
    "depreciation_age_life": "Physical depreciation against the age-life method",
    "depreciation_uniform": "Physical depreciation: one rate",
    "rcnld_factor": "Allocation to the basis",
    "uniform_factor": "Allocation to the basis",
}


def check_name(code: str) -> str:
    return _CHECK_NAMES.get(code) or code.replace("_", " ").capitalize()


# A check's finding names the land method by its code; the report by what it is.
_FINDING_WORDS: Final[Mapping[str, str]] = {
    "appraisal_site_value": "the appraisal's site value",
    "land_appraisal": "a land appraisal",
    "flat_percentage": "a flat percentage",
}
_FINDING_CODE: Final = re.compile(r"\b(" + "|".join(_FINDING_WORDS) + r")\b")


def plain_finding(message: str) -> str:
    return plain_readings(_FINDING_CODE.sub(lambda m: _FINDING_WORDS[m[1]], message))


# ------------------------------------------------------------------ the report's parts


@dataclass(frozen=True, slots=True)
class ClassLine:
    bucket: Bucket
    name: str
    irc_section: str
    allocated: Decimal
    share: Decimal  # of the depreciable basis, 4 places
    items: int


@dataclass(frozen=True, slots=True)
class BasisLine:
    label: str
    amount: Decimal
    source: str


@dataclass(frozen=True, slots=True)
class Fact:
    label: str
    value: str
    source: str


@dataclass(frozen=True, slots=True)
class ItemLine:
    line: int
    description: str
    category_key: str
    category: str
    location: str
    quantity: str
    masterformat: tuple[str, ...]
    rcn: Decimal
    allocated: Decimal
    bucket: Bucket
    asset_class: str | None
    asset_class_source: str
    authority: str
    estimated: bool  # concealed: not seen in a photograph (the structure model)
    contested: bool
    also_in: tuple[str, ...]
    asset_ids: tuple[str, ...]
    # EVAL_REPORT 90: priced at the engineer's unit price, not the cost table: the price
    # and its source, as the report prints them; None for a table or model price.
    engineer_price: str | None = None
    # EVAL_REPORT 102: a renovation row the schedule prints as qualified improvement property.
    qip: bool = False
    # EVAL_REPORT 123: an opening counted once whose carrying row holds the property's count
    # less rows an engineer set apart: those rows' lines (with their category keys), and the
    # rows of this line photographed from the side the count was taken on, whose photographs
    # are taken to show the openings set apart too (the rule's premise).
    apart: tuple[tuple[int, str], ...] = ()
    shows_apart: tuple[str, ...] = ()

    @property
    def terms(self) -> ClassTerms:
        return QIP_TERMS if self.qip else terms(self.bucket)


@dataclass(frozen=True, slots=True)
class RenovationSchedule:
    """One after-service renovation project's schedule (EVAL_REPORT 102): its own dates, its
    rows priced from its invoices (the capitalized amount apportioned by the estimates)."""

    key: str
    scope: str
    addition: bool
    acquired: date  # the contract date, else the work-start date
    acquired_source: str
    placed_in_service: date
    capitalized: Decimal
    confirmed_by: str
    invoice_total: Decimal
    estimate_total: Decimal
    bonus: BonusDefault | None
    items: tuple[ItemLine, ...]
    classes: tuple[tuple[str, Decimal, int], ...]  # (class name, allocated, items)
    invoices: tuple[tuple[str, Decimal, str, str], ...]  # (document id, amount, date, words)
    after_photos: int
    aerial: str  # the dated views, in words ("" when none)


@dataclass(frozen=True, slots=True)
class DispositionLine:
    """An acquisition line removed by a renovation (EVAL_REPORT 102)."""

    line: int  # the acquisition line in Appendix 1
    description: str
    project: str
    bucket: Bucket
    parent: str
    placed_in_service: date
    disposed: date
    tax_year: int
    unadjusted: Decimal
    allowed: Decimal
    adjusted: Decimal
    treatment: str
    method: str


@dataclass(frozen=True, slots=True)
class AgeLine:
    """An acquisition line depreciated on its own age (EVAL_REPORT 102)."""

    line: int
    description: str
    effective_age: Decimal | None
    year_installed: int | None
    economic_life: Decimal
    rate: Decimal | None
    replaced_rate: Decimal
    source: str
    detail: str


@dataclass(frozen=True, slots=True)
class AwaitingLine:
    description: str
    location: str
    reason: str
    asset_id: str


@dataclass(frozen=True, slots=True)
class CategoryLine:
    key: str
    name: str
    bucket: Bucket
    items: int
    rcn: Decimal
    allocated: Decimal


@dataclass(frozen=True, slots=True)
class ScheduleLine:
    """One preparer's schedule row: a class, or an item when the schedule is itemized."""

    terms: ClassTerms
    basis: Decimal
    acquired: date | None
    placed_in_service: date
    bonus: BonusDefault | None


@dataclass(frozen=True, slots=True)
class Flag:
    """An open review item: ``code`` is the check's code (the study record's), ``name`` and
    ``message`` what the report prints (:func:`check_name`, :func:`plain_finding`)."""

    severity: str
    code: str
    message: str
    name: str = ""


@dataclass(frozen=True, slots=True)
class UnpricedSystem:
    """A building system with no priced line in the schedule (``summary.basis.not_produced``):
    disclosed, so the remaining gap to the basis is explicit."""

    system: str
    reason: str


@dataclass(frozen=True, slots=True)
class ReconciliationLine:
    component: str
    top_down: Decimal
    itemized: Decimal
    concealed: Decimal


@dataclass(frozen=True, slots=True)
class StudyReport:
    study_id: str
    revision: int
    template_version: str
    report_date: date | None
    draft: bool
    missing_for_final: tuple[str, ...]
    inputs: ReportInputs
    property_name: str | None
    property_facts: tuple[Fact, ...]
    property_use: str
    recovery_period: str
    basis_lines: tuple[BasisLine, ...]
    land: Decimal
    land_method: str
    land_source: str
    depreciable_basis: Decimal
    classes: tuple[ClassLine, ...]
    accelerated: Decimal
    categories: tuple[CategoryLine, ...]
    items: tuple[ItemLine, ...]
    awaiting: tuple[AwaitingLine, ...]
    schedule: tuple[ScheduleLine, ...]
    methodology: tuple[Fact, ...]
    reconciliation: tuple[ReconciliationLine, ...]
    unpriced_systems: tuple[UnpricedSystem, ...]
    reconciliation_status: str
    gap_share: Decimal
    tolerance: Decimal
    flags: tuple[Flag, ...]
    contested: int
    conventions_used: int
    photographs: int
    look_back: bool
    checklist: tuple[tuple[str, str, str], ...] = field(default=())
    # EVAL_REPORT 102: every field below is empty for a study without renovations or ages.
    renovations: tuple[RenovationSchedule, ...] = field(default=())
    dispositions: tuple[DispositionLine, ...] = field(default=())
    ages: tuple[AgeLine, ...] = field(default=())
    exterior_views: tuple[str, ...] = field(default=())

    @property
    def renovations_basis(self) -> Decimal:
        return sum((r.capitalized for r in self.renovations), Decimal(0))


# ------------------------------------------------------------------ building it

PROPERTY_FIELDS: Final = (
    ("property_address", "Address"),
    ("city", "City"),
    ("state", "State"),
    ("zip", "ZIP"),
    ("county", "County"),
    ("legal_description", "Legal description"),
    ("assessors_parcel", "Assessor's parcel number"),
    ("zoning_classification", "Zoning"),
    ("area_sqft", "Site area (sq ft)"),
    ("type", "Type"),
    ("design_style", "Design / style"),
    ("stories", "Stories"),
    ("year_built", "Year built"),
    ("effective_age_years", "Effective age (years)"),
    ("gla_sqft", "Gross living area (sq ft)"),
    ("basement_area_sqft", "Basement (sq ft)"),
    ("basement_finish_percent", "Basement finished (%)"),
    ("garage_cars", "Garage (cars)"),
    ("foundation_type", "Foundation"),
    ("exterior_walls", "Exterior walls"),
    ("roof_surface", "Roof surface"),
    ("heating_type", "Heating"),
    ("cooling", "Cooling"),
    ("quality", "Quality"),
    ("condition", "Condition"),
)

CHECKLIST: Final = (
    ("C.1", "Preparation by an individual with expertise and experience", "Section 10"),
    ("C.2", "Detailed description of the methodology", "Section 4"),
    ("C.3", "Use of appropriate documentation", "Section 4, Exhibit A"),
    ("C.4", "Interviews conducted with appropriate parties", "Section 4"),
    ("C.5", "Use of common nomenclature", "Sections 6 and 7"),
    ("C.6", "Use of a standard numbering system", "Section 7 (CSI MasterFormat)"),
    ("C.7", "Explanation of the legal analysis", "Section 5"),
    ("C.8", "Determination of unit costs and engineering take-off", "Section 4, Section 7"),
    ("C.9", "Organization of assets into lists or groups", "Section 6"),
    (
        "C.10",
        "Reconciliation of total allocated costs to total actual costs",
        "Section 3, Exhibit B",
    ),
    ("C.11", "Explanation of the treatment of indirect costs", "Section 3"),
    ("C.12", "Identification and listing of section 1245 property", "Section 7"),
    ("C.13", "Consideration of related issues", "Section 8"),
)


def _fields(document: Mapping[str, Any]) -> dict[str, str]:
    """The appraisal's extracted fields by name (the first value when a name repeats)."""
    out: dict[str, str] = {}
    for extraction in document.get("extraction") or []:
        for f in extraction.get("fields") or []:
            name = f.get("field")
            value = f.get("value_text") or f.get("value_num") or f.get("value_date")
            if name and value not in (None, "") and name not in out:
                out[str(name)] = str(value)
    return out


def _date(value: Any) -> date | None:
    return date.fromisoformat(str(value)) if value else None


def _location(asset: Mapping[str, Any]) -> str:
    floor, room = asset.get("room_floor"), asset.get("room_name")
    if room and floor not in (None, ""):
        level = "basement" if str(floor) == "0" else f"floor {floor}"
        return f"{room} ({level})"
    return str(room or "Site")


def _quantity(asset: Mapping[str, Any]) -> str:
    q = asset.get("quantity")
    unit = asset.get("unit") or ""
    if q in (None, ""):
        return ""
    n = Decimal(str(q))
    text = f"{n.normalize():f}" if n == n.to_integral_value() else f"{n.quantize(Decimal('0.01'))}"
    return f"{text} {unit}".strip()


def _asset_class(
    asset: Mapping[str, Any], property_class: str, bucket: Bucket
) -> tuple[str | None, str]:
    """The Rev. Proc. 87-56 class of an item: its rules-table row's when the row gives the
    item's bucket, else the class's default."""
    hit = lookup(
        asset.get("label"),
        asset.get("material"),
        asset.get("attachment"),
        property_class,
        asset.get("room_type"),
    )
    if hit is not None and hit.bucket is bucket and hit.asset_class:
        return hit.asset_class, f"rules table row {hit.key}"
    default = terms(bucket).default_asset_class
    return default, ("the class's default" if default else "real property (IRC 168(e)(2))")


def engineer_price(asset: Mapping[str, Any]) -> str | None:
    """``$<price> per <unit>: <source>`` when the engineer priced the row (its cost trail is
    an ``engineer_price``, EVAL_REPORT 90); None otherwise."""
    trail = asset.get("cost_trail")
    if not isinstance(trail, Mapping) or trail.get("kind") != "engineer_price":
        return None
    override = trail.get("override")
    if not isinstance(override, Mapping):
        return None
    unit = asset.get("unit") or (trail.get("quantity") or {}).get("unit") or "unit"
    return f"${money(override.get('unit_cost')):,.2f} per {unit}: {override.get('source')}"


def _description(name: str, material: str | None) -> str:
    """The item's category name (one name per row, ATG C.5) with its material when the
    name does not already say it."""
    m = (material or "").replace("_", " ").strip().lower()
    if not m or m in ("other", "unknown") or m in name.lower():
        return name
    return f"{name} ({m})"


def _ranks(assets: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """What breaks a tie between two lines, by asset id: the asset's place in the export for
    a row with its lineage recorded (the export's order is the same in every revision,
    EVAL_REPORT 118), else its id, as before (the id of the asset it copies, for a copy of a
    row built before the lineage was recorded)."""
    return {
        str(a["id"]): (
            f"{n:09d}"
            if lineage_of(a.get("takeoff_inputs")) is not None
            else ordered_as(a.get("takeoff_inputs"), str(a["id"]))
        )
        for n, a in enumerate(assets)
    }


def _percent(value: Any) -> str:
    try:
        return f"{Decimal(str(value)) * 100:.1f} %"
    except ArithmeticError:
        return str(value)


def _authority(asset: Mapping[str, Any]) -> str:
    refs = []
    for c in asset.get("citations") or []:
        ref = c.get("reference") or c.get("doc_id")
        if ref and ref not in refs:
            refs.append(str(ref))
    return "; ".join(refs[:2]) or (asset.get("method") or "")


def _with_rows_apart(items: tuple[ItemLine, ...], by_id: Mapping[str, Any]) -> tuple[ItemLine, ...]:
    """Each line of an opening counted once whose carrying row holds the property's count less
    rows an engineer set apart (``counted_once.apart``, EVAL_REPORT 123): its location names
    the lines set apart (it is no longer the whole property's), and it records which of its
    rows were photographed from the side the count was taken on, for the captions."""
    line_of = {aid: i for i in items for aid in i.asset_ids}
    asset_of_component = {
        str(a.get("component_id")): aid for aid, a in by_id.items() if a.get("component_id")
    }
    out: list[ItemLine] = []
    for item in items:
        # The record is on the carrying row, the line's first row; or on a row folded into
        # the line when the carrying row held none of the count and was folded into a row
        # apart (EVAL_REPORT 123.7).
        record: Any = None
        for row_id in item.asset_ids:
            inputs = by_id[row_id].get("takeoff_inputs") or {}
            found = inputs.get("counted_once") if isinstance(inputs, Mapping) else None
            if isinstance(found, Mapping):
                record = found
                break
        rows = record.get("apart") if isinstance(record, Mapping) else None
        lines = sorted(
            {
                line_of[other]
                for r in rows or []
                if (other := asset_of_component.get(str(r.get("component")))) in line_of
                and line_of[other].line != item.line
            },
            key=lambda i: i.line,
        )
        if not lines:
            out.append(item)
            continue
        numbers = ", ".join(str(i.line) for i in lines)
        location = (
            f"Whole property, other than line{'s' if len(lines) > 1 else ''} {numbers}"
            if item.location == "Whole property"
            else item.location
        )
        counted_on = record.get("counted_on") if isinstance(record, Mapping) else None
        shows = tuple(
            aid
            for aid in item.asset_ids
            if counted_items.side_of(by_id[aid].get("room_type")) == counted_on
        )
        out.append(
            replace(
                item,
                location=location,
                apart=tuple((i.line, i.category_key) for i in lines),
                shows_apart=shows,
            )
        )
    return tuple(out)


def build_report(
    document: Mapping[str, Any],
    inputs: ReportInputs | None = None,
    *,
    report_date: date | None = None,
) -> StudyReport:
    """The report of an approved export (``basis-export/2``). Raises :class:`ReportError`
    when the export has no allocation to report or a total does not tie."""
    if document.get("format") not in EXPORT_FORMATS:
        raise ReportError(E.REPORT_NOT_AN_EXPORT, f"not a study export: {document.get('format')!r}")
    inputs = inputs or ReportInputs()
    basis = (document.get("summary") or {}).get("basis") or {}
    allocation = basis.get("allocation")
    if not allocation:
        why = [str(m) for m in basis.get("missing") or []] or ["no allocation in the export"]
        # EVAL_REPORT 78: each missing input, unpriced or unclassified group, named.
        named = [
            f"{b.get('message')} ({b.get('assets')} assets): {b.get('fix')}"
            if b.get("assets")
            else f"{b.get('message')}: {b.get('fix')}"
            for b in basis.get("blockers") or []
        ]
        raise ReportError(
            E.REPORT_NOT_PRODUCED,
            "the allocation was withheld (missing: "
            + ", ".join(why)
            + ")"
            + ("; " + "; ".join(named) if named else ""),
        )
    worksheet = basis["worksheet"]
    reconciliation = basis.get("reconciliation") or {}
    property_class = (document.get("summary") or {}).get("takeoff", {}).get("property_class") or (
        "nonresidential" if worksheet.get("recovery_period") == "39" else "residential_rental"
    )
    assets = list(document.get("assets") or [])
    by_id = {str(a["id"]): a for a in assets}
    rank = _ranks(assets)
    allocated = {str(a["asset_id"]): a for a in allocation.get("assets") or []}
    renovations = basis.get("renovations") or {}
    # EVAL_REPORT 102: a project's rows are on its own schedule, not the acquisition's.
    project_rows = {
        str(row["asset_id"]): (project, row)
        for project in renovations.get("projects") or []
        for row in project.get("rows") or []
    }

    # ---- lines
    folded: dict[str, list[str]] = defaultdict(list)
    awaiting: list[AwaitingLine] = []
    for a in assets:
        aid = str(a["id"])
        host = (a.get("takeoff_inputs") or {}).get("measured_with_asset")
        unpriced = aid not in allocated or money(allocated[aid].get("allocated")) == 0
        if host and str(host) in allocated and str(host) != aid and unpriced:
            # Its quantity was measured once with another asset (the site-wide landscaping):
            # it is that line, seen in another photograph.
            folded[str(host)].append(aid)
            allocated.pop(aid, None)
            continue
        if aid in allocated or aid in project_rows:
            continue
        else:
            awaiting.append(
                AwaitingLine(
                    description=(a.get("label") or "item").replace("_", " "),
                    location=_location(a),
                    reason=a.get("review_reason") or "no price: awaiting a measurement",
                    asset_id=aid,
                )
            )
    raw: list[ItemLine] = []
    for aid, row in allocated.items():
        a = by_id.get(aid)
        if a is None:
            raise ReportError(
                E.REPORT_ASSET_UNACCOUNTED, f"allocated asset {aid} is not in the export"
            )
        bucket = Bucket(row["bucket"])
        stable = lineage_of(a.get("takeoff_inputs")) is not None
        others = folded.get(aid, [])
        whole = bool(others)
        # A line that stands for several rows is the carrying row's throughout: its category,
        # class and dollars, and its material, which is what the cost table priced it on
        # (EVAL_REPORT 117). Who carries is settled when the assets are built, an engineer's
        # word first (``process_assets``), and is the same in every revision.
        material = a.get("material")
        key, name = category_name(a.get("label"), material)
        cls, cls_source = _asset_class(a, property_class, bucket)
        seen_in = sorted({_location(by_id[o]) for o in (aid, *others)})
        raw.append(
            ItemLine(
                line=0,
                description=_description(name, material),
                category_key=key,
                category=name,
                location=(
                    "Building (concealed)"
                    if row.get("concealed")
                    else "Whole property"
                    if whole
                    else _location(a)
                ),
                quantity=_quantity(a),
                masterformat=masterformat_of(a.get("cost_source")),
                rcn=money(row.get("rcn")),
                allocated=money(row.get("allocated")),
                bucket=bucket,
                asset_class=cls,
                asset_class_source=cls_source,
                authority=_authority(a),
                estimated=bool(row.get("concealed")),
                contested=str(a.get("review_reason") or "").find("rule_contested") >= 0,
                also_in=tuple(seen_in) if whole else (),
                # The carrying row, then the rows folded into it in the export's order.
                asset_ids=(aid, *(others if stable else sorted(others, key=rank.__getitem__))),
                engineer_price=engineer_price(a),
            )
        )
    order = {b: i for i, b in enumerate(CLASS_ORDER)}
    raw.sort(
        key=lambda i: (
            order.get(i.bucket, 9),
            i.category,
            i.location,
            i.description,
            rank[i.asset_ids[0]],
        )
    )
    items = tuple(
        ItemLine(**{**{f: getattr(i, f) for f in ItemLine.__dataclass_fields__}, "line": n})
        for n, i in enumerate(raw, start=1)
    )
    items = _with_rows_apart(items, by_id)

    # ---- renovations (EVAL_REPORT 102)
    renovation_schedules, next_line = _renovation_schedules(
        renovations, by_id, property_class, start=len(items) + 1, rank=rank
    )
    line_of = {aid: i.line for i in items for aid in i.asset_ids}
    dispositions = tuple(
        DispositionLine(
            line=line_of.get(str(d["asset_id"]), 0),
            description=next(
                (i.description for i in items if str(d["asset_id"]) in i.asset_ids),
                str(d.get("category") or ""),
            ),
            project=str(d["project"]),
            bucket=Bucket(d["bucket"]),
            parent=str(d["parent"]),
            placed_in_service=date.fromisoformat(str(d["parent_placed_in_service"])),
            disposed=date.fromisoformat(str(d["disposition_date"])),
            tax_year=int(d["tax_year"]),
            unadjusted=money(d["unadjusted_basis"]),
            allowed=money(d["allowed_or_allowable"]),
            adjusted=money(d["adjusted_basis"]),
            treatment=str(d["treatment"]),
            method=str(d.get("method") or ""),
        )
        for d in renovations.get("dispositions") or []
    )
    ages = tuple(
        AgeLine(
            line=line_of.get(str(a["asset_id"]), 0),
            description=next(
                (i.description for i in items if str(a["asset_id"]) in i.asset_ids),
                str(a.get("category") or ""),
            ),
            effective_age=None
            if a.get("effective_age") is None
            else Decimal(str(a["effective_age"])),
            year_installed=a.get("year_installed"),
            economic_life=Decimal(str(a["economic_life"])),
            rate=None if a.get("rate") is None else Decimal(str(a["rate"])),
            replaced_rate=Decimal(str(a.get("replaced_rate") or 0)),
            source=str(a.get("source") or "").replace("_", " "),
            detail=str(a.get("source_detail") or ""),
        )
        for a in basis.get("component_ages") or []
    )
    exterior_views = tuple(
        f"{b.get('label')}: last view without it {b['bracket']['last_without']['date']} "
        f"({b['bracket']['last_without']['reference']}), first with it "
        f"{b['bracket']['first_with']['date']} ({b['bracket']['first_with']['reference']})"
        for b in renovations.get("exterior_brackets") or []
    )

    # ---- classes and categories
    depreciable = money(allocation["total"])
    class_lines = []
    for bucket in CLASS_ORDER:
        mine = [i for i in items if i.bucket is bucket]
        if not mine:
            continue
        total = sum((i.allocated for i in mine), Decimal(0))
        t = terms(bucket)
        class_lines.append(
            ClassLine(
                bucket=bucket,
                name=t.name,
                irc_section=t.irc_section,
                allocated=total,
                share=(total / depreciable).quantize(Decimal("0.0001"))
                if depreciable
                else Decimal(0),
                items=len(mine),
            )
        )
    groups: dict[tuple[str, Bucket], list[ItemLine]] = defaultdict(list)
    for i in items:
        groups[(i.category_key, i.bucket)].append(i)
    categories = tuple(
        sorted(
            (
                CategoryLine(
                    key=k,
                    name=v[0].category,
                    bucket=b,
                    items=len(v),
                    rcn=sum((i.rcn for i in v), Decimal(0)),
                    allocated=sum((i.allocated for i in v), Decimal(0)),
                )
                for (k, b), v in groups.items()
            ),
            key=lambda c: (order.get(c.bucket, 9), c.name),
        )
    )

    # ---- basis, schedule, facts
    land = money(worksheet.get("land"))
    price = money(worksheet.get("purchase_price"))
    capitalized = money(worksheet.get("capitalized_costs"))
    basis_lines = [BasisLine("Purchase price", price, "intake (closing statement)")]
    for c in worksheet.get("acquisition_costs") or []:
        basis_lines.append(
            BasisLine(
                f"Acquisition cost: {c.get('description') or c.get('category')}",
                money(c.get("amount")),
                # A worksheet recorded before EVAL_REPORT 115 ends this authority with an
                # instruction to the engineer; the report prints the authority alone.
                str(c.get("authority") or "intake").removesuffix(" (describe it)"),
            )
        )
    basis_lines.append(BasisLine("Less land", -land, str(worksheet.get("land_source") or "")))
    basis_lines.append(BasisLine("Depreciable basis", depreciable, "allocated below"))
    acquired = _date(worksheet.get("acquisition_date"))
    placed = _date(worksheet.get("placed_in_service_date"))
    if placed is None:
        raise ReportError(E.REPORT_TOTALS_DO_NOT_TIE, "the worksheet has no placed-in-service date")
    schedule = tuple(
        ScheduleLine(
            terms=terms(c.bucket),
            basis=c.allocated,
            acquired=acquired,
            placed_in_service=placed,
            bonus=bonus_default(acquired, placed) if terms(c.bucket).bonus_eligible else None,
        )
        for c in class_lines
    )
    fields_ = _fields(document)
    facts = tuple(
        Fact(label, fields_[name], "appraisal")
        for name, label in PROPERTY_FIELDS
        if name in fields_
    )
    takeoff = (document.get("summary") or {}).get("takeoff") or {}
    cost_index = basis.get("cost_index") or {}
    depreciation = basis.get("depreciation") or {}
    structure = (basis.get("structure") or {}).get("building_rcn") or {}
    photos = len(document.get("photos") or [])
    model = structure.get("model") or {}
    methodology: tuple[Fact, ...] = (
        Fact(
            "Cost source",
            "RSMeans Residential Costs 2020, unit costs including the installing "
            "contractor's overhead and profit",
            "cost table",
        ),
        Fact(
            "Cost year",
            f"{cost_index.get('cost_year')}: costs brought from 2020 by the RSMeans "
            f"Historical Cost Index, factor {cost_index.get('factor')}",
            str(cost_index.get("applied") or ""),
        ),
        Fact(
            "Location",
            f"factor {takeoff.get('location_factor')}",
            str(takeoff.get("location_source") or ""),
        ),
        Fact(
            "Building systems",
            "RSMeans square-foot model"
            + (
                f" ({model.get('name') or model.get('class') or ''})"
                if isinstance(model, Mapping) and (model.get("name") or model.get("class"))
                else ""
            )
            + "; see Exhibit B",
            _BUILDING_SOURCES.get(str(structure.get("source") or ""))
            or str(structure.get("source") or "").replace("_", " "),
        ),
        Fact(
            "Physical depreciation",
            f"{_percent(depreciation.get('rate'))}, from the appraisal's cost approach, "
            "checked against the age-life method",
            plain_readings(str(depreciation.get("source") or "")),
        ),
        Fact(
            "Quantities",
            quantity_sources(document.get("assets") or [], takeoff),
            "the schedule's rows",
        ),
    )
    if ages:
        methodology = (
            *methodology,
            Fact(
                "Component ages",
                f"{len(ages)} item{'s' if len(ages) != 1 else ''} depreciated on its own age "
                "over its economic life (the age-life method) instead of the appraiser's rate; "
                "the ages and their sources are in section 8",
                "engineer",
            ),
        )
    engineer_priced = sum(1 for i in items if i.engineer_price)
    if engineer_priced:
        # EVAL_REPORT 90: the methodology names the lines the cost table did not price.
        methodology = (
            *methodology,
            Fact(
                "Engineer's prices",
                f"{engineer_priced} item{'s' if engineer_priced != 1 else ''} priced at the "
                "unit price the engineer set, from the source shown in Appendix 1, instead "
                "of the cost table; the table's price is kept in the cost trail",
                "engineer",
            ),
        )
    recon_lines = tuple(
        ReconciliationLine(
            component=str(r.get("component")).replace("_", " "),
            top_down=money(r.get("top_down")),
            itemized=money(r.get("itemized")),
            concealed=money(r.get("concealed")),
        )
        for r in reconciliation.get("by_component") or []
    )
    flags = tuple(
        Flag(
            str(c.get("severity")),
            str(c.get("code")),
            plain_finding(str(c.get("message"))),
            check_name(str(c.get("code"))),
        )
        for group in (
            worksheet.get("checks"),
            reconciliation.get("checks"),
            depreciation.get("checks"),
            allocation.get("checks"),
        )
        for c in group or []
        if c.get("severity") not in ("ok", None)
    )
    missing = missing_for_final(inputs)
    look_back = inputs.study is not None and inputs.study.prior_depreciation is not None
    report = StudyReport(
        study_id=str(document["study_id"]),
        revision=int(document["revision"]),
        template_version=TEMPLATE_VERSION,
        report_date=report_date,
        draft=bool(missing),
        missing_for_final=missing,
        inputs=inputs,
        property_name=document.get("property_name"),
        property_facts=facts,
        property_use=str(worksheet.get("property_use") or property_class),
        recovery_period=str(worksheet.get("recovery_period") or ""),
        basis_lines=tuple(basis_lines),
        land=land,
        land_method=str(worksheet.get("land_method") or ""),
        land_source=str(worksheet.get("land_source") or ""),
        depreciable_basis=depreciable,
        classes=tuple(class_lines),
        accelerated=sum(
            (c.allocated for c in class_lines if terms(c.bucket).bonus_eligible), Decimal(0)
        ),
        categories=categories,
        items=items,
        awaiting=tuple(awaiting),
        schedule=schedule,
        methodology=methodology,
        reconciliation=recon_lines,
        unpriced_systems=tuple(
            UnpricedSystem(str(n.get("system")), str(n.get("reason")))
            for n in basis.get("not_produced") or []
            if isinstance(n, Mapping)
        ),
        reconciliation_status=str(reconciliation.get("status") or ""),
        gap_share=Decimal(str(reconciliation.get("gap_share") or 0)),
        tolerance=Decimal(str(reconciliation.get("tolerance") or 0)),
        flags=flags,
        contested=sum(1 for i in items if i.contested),
        conventions_used=sum(1 for a in assets if a.get("convention")),
        photographs=photos,
        look_back=look_back,
        checklist=CHECKLIST,
        renovations=renovation_schedules,
        dispositions=dispositions,
        ages=ages,
        exterior_views=exterior_views,
    )
    check(report, price=price, capitalized=capitalized, export_assets=assets)
    return report


def _renovation_schedules(
    renovations: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
    property_class: str,
    *,
    start: int,
    rank: Mapping[str, str],
) -> tuple[tuple[RenovationSchedule, ...], int]:
    """Each after-service project with a schedule, its rows numbered on from ``start``;
    ``rank`` breaks a tie between two rows (:func:`_ranks`)."""
    out: list[RenovationSchedule] = []
    line = start
    order = {b: i for i, b in enumerate(CLASS_ORDER)}
    for p in renovations.get("projects") or []:
        if p.get("kind") != "after_service" or not p.get("rows"):
            continue
        rows = []
        for row in p["rows"]:
            aid = str(row["asset_id"])
            a = by_id.get(aid)
            if a is None:
                raise ReportError(
                    E.REPORT_ASSET_UNACCOUNTED, f"renovation row {aid} is not in the export"
                )
            bucket = Bucket(row["bucket"])
            key, name = category_name(a.get("label"), a.get("material"))
            qip = row.get("schedule_class") == "qip"
            cls, _ = _asset_class(a, property_class, bucket)
            rows.append(
                ItemLine(
                    line=0,
                    description=_description(name, a.get("material")),
                    category_key=key,
                    category=name,
                    location=_location(a),
                    quantity=_quantity(a),
                    masterformat=masterformat_of(a.get("cost_source")),
                    rcn=money(row.get("estimate")),
                    allocated=money(row.get("allocated")),
                    bucket=bucket,
                    asset_class=None if qip else cls,
                    asset_class_source="qualified improvement property" if qip else "",
                    authority=QIP_AUTHORITY if qip else _authority(a),
                    estimated=False,
                    contested=False,
                    also_in=(),
                    asset_ids=(aid,),
                    engineer_price=engineer_price(a),
                    qip=qip,
                )
            )
        rows.sort(
            key=lambda i: (
                order.get(i.bucket, 9),
                i.qip,
                i.category,
                i.location,
                rank[i.asset_ids[0]],
            )
        )
        numbered = []
        for i in rows:
            numbered.append(
                ItemLine(
                    **{**{f: getattr(i, f) for f in ItemLine.__dataclass_fields__}, "line": line}
                )
            )
            line += 1
        bonus = p.get("bonus")
        contract = p.get("contract_date")
        acquired = date.fromisoformat(str(contract or p["work_start_date"]))
        aerial = p.get("aerial")
        out.append(
            RenovationSchedule(
                key=str(p["key"]),
                scope=str(p.get("scope") or ""),
                addition=bool(p.get("addition")),
                acquired=acquired,
                acquired_source="contract date" if contract else "work-start date",
                placed_in_service=date.fromisoformat(str(p["placed_in_service_date"])),
                capitalized=money(p["capitalized_amount"]),
                confirmed_by=str(p.get("capitalized_confirmed_by") or ""),
                invoice_total=money(p["invoice_total"]),
                estimate_total=money(p.get("estimate_total")),
                bonus=None
                if not bonus
                else BonusDefault(
                    None if bonus.get("rate") is None else Decimal(str(bonus["rate"])),
                    str(bonus.get("reason") or ""),
                    str(bonus.get("source") or ""),
                ),
                items=tuple(numbered),
                classes=tuple(
                    (str(c["name"]), money(c["allocated"]), int(c["rows"]))
                    for c in p.get("by_class") or []
                ),
                invoices=tuple(
                    (
                        str(i["document_id"]),
                        money(i["amount"]),
                        str(i.get("invoice_date") or ""),
                        str(i.get("description") or ""),
                    )
                    for i in p.get("invoice_documents") or []
                ),
                after_photos=int(p.get("after_photos") or 0),
                aerial=""
                if not aerial
                else (
                    f"last view without the work {aerial['last_without']['date']} "
                    f"({aerial['last_without']['reference']}), first with it "
                    f"{aerial['first_with']['date']} ({aerial['first_with']['reference']})"
                ),
            )
        )
    return tuple(out), line


def check(
    report: StudyReport,
    *,
    price: Decimal,
    capitalized: Decimal,
    export_assets: Sequence[Mapping[str, Any]],
) -> None:
    """Every total ties to the cent, every export asset is on exactly one line."""
    items_sum = sum((i.allocated for i in report.items), Decimal(0))
    if items_sum != report.depreciable_basis:
        raise ReportError(
            E.REPORT_TOTALS_DO_NOT_TIE,
            f"the items sum to {items_sum}, the depreciable basis is {report.depreciable_basis}",
        )
    if price + capitalized - report.land != report.depreciable_basis:
        raise ReportError(
            E.REPORT_TOTALS_DO_NOT_TIE,
            f"price {price} + capitalized costs {capitalized} - land {report.land} is not the "
            f"depreciable basis {report.depreciable_basis}",
        )
    if sum((c.allocated for c in report.classes), Decimal(0)) != report.depreciable_basis:
        raise ReportError(
            E.REPORT_TOTALS_DO_NOT_TIE, "the classes do not sum to the depreciable basis"
        )
    if sum((c.allocated for c in report.categories), Decimal(0)) != report.depreciable_basis:
        raise ReportError(
            E.REPORT_TOTALS_DO_NOT_TIE, "the categories do not sum to the depreciable basis"
        )
    if sum((s.basis for s in report.schedule), Decimal(0)) != report.depreciable_basis:
        raise ReportError(
            E.REPORT_TOTALS_DO_NOT_TIE, "the schedule does not sum to the depreciable basis"
        )
    for r in report.renovations:
        rows_sum = sum((i.allocated for i in r.items), Decimal(0))
        if rows_sum != r.capitalized:
            raise ReportError(
                E.REPORT_TOTALS_DO_NOT_TIE,
                f"renovation {r.key}: the items sum to {rows_sum}, the capitalized amount is "
                f"{r.capitalized}",
            )
        if sum((c[1] for c in r.classes), Decimal(0)) != r.capitalized:
            raise ReportError(
                E.REPORT_TOTALS_DO_NOT_TIE, f"renovation {r.key}: the classes do not sum"
            )
    placed = (
        [aid for i in report.items for aid in i.asset_ids]
        + [w.asset_id for w in report.awaiting]
        + [aid for r in report.renovations for i in r.items for aid in i.asset_ids]
    )
    exported = [str(a["id"]) for a in export_assets]
    if sorted(placed) != sorted(exported):
        missing = sorted(set(exported) - set(placed))
        twice = sorted({p for p in placed if placed.count(p) > 1})
        raise ReportError(
            E.REPORT_ASSET_UNACCOUNTED,
            f"assets not on exactly one line: missing {missing[:5]}, repeated {twice[:5]}",
        )


__all__ = [
    "AgeLine",
    "AwaitingLine",
    "BasisLine",
    "CHECKLIST",
    "CategoryLine",
    "ClassLine",
    "DispositionLine",
    "Fact",
    "Flag",
    "ItemLine",
    "ReconciliationLine",
    "RenovationSchedule",
    "ReportError",
    "ScheduleLine",
    "StudyReport",
    "TEMPLATE_VERSION",
    "UnpricedSystem",
    "build_report",
    "category_name",
    "check",
    "check_name",
    "masterformat_of",
    "money",
    "plain_finding",
    "plain_readings",
    "quantity_basis",
    "quantity_sources",
]
