"""AI-drafted measurements in the priced path, for the engineer to verify (EVAL_REPORT 110).

Step 6 of ``docs/review_2026-10-15/AI_MEASUREMENT_PLAN.md``: the methods measured to beat
today's formulas draft the quantities they beat, each as a **draft**: priced at once, flagged
for review, and holding the report until the engineer verifies it when the dollars it could
move are above ``MEASURE_DRAFT_VERIFY_USD`` (the maintainer's pricing rule (a), plan section
8.3). Pure: no I/O; ``process_assets`` reads the inputs and writes what this module returns.

**Exterior (M1, EVAL_REPORT 105; ``MEASURE_DRAFTS_EXTERIOR``).** From the building shell the
geo gather stored beside its lidar summary (``GEO_SHELL``; :func:`basis.geo.shell.as_record`):

* *siding*: the walls (the roof's outline less an 18 in overhang) as one closed line, times
  the main eave height (the measurement's ``height_ft``): the gross wall face; less today's
  15 % openings share (:data:`basis.domain.measurements.WALL_OPENINGS_SHARE`; no facade
  measurement is stored in a study yet, EVAL_REPORT 109);
* *roof*: the roof's outline as flown (eaves included) as an area, times the planes' slope
  factor (``roof_area_m2 / roof_plan_m2``: each roof cell's plan area over the cosine of its
  plane's slope, the standard plan x sqrt(1 + (rise/run)^2));
* *gutter*: the outline's eave edges as lines.

The footprint stays the appraisal's (EVAL_REPORT 105.1: the lidar's reads 12 to 43 % high under
porches), so nothing that rests on it changes. The perimeter default is M1's lidar shell, free
and within the noise of M5's vision model (EVAL_REPORT 108: perimeter 3.3 % on five houses
against M1's 5.8 % on six; paired, not separated), the cheapest within the noise of the best.

**Interior (M4d, EVAL_REPORT 107; ``MEASURE_DRAFTS_INTERIOR``).** From one vision call per
room of a measured type with photos (``basis.activities.measure_rooms``): the floor area sizes
the room's floor rows (carpet, tile, flooring, ceiling, concrete floor, with their waste
factors), the wall area its wall rows (paint, wall finish), the perimeter its trim rows
(baseboard, crown molding, wainscoting at 2 ft), and in a kitchen the countertop and cabinet
run their rows, which today stay unpriced (``input:cabinet_run``). A room whose call failed,
was refused or answered null for a quantity keeps today's row: a failed call never becomes a
number (EVAL_REPORT 78).

**The record.** Each drafted row's takeoff carries ``inputs["draft"]`` (:func:`draft_record`):
who drew it (``drawn_by``: ``model:lidar-shell@v1`` or
``model:<model>@measure_interior_reference-v1``), ``verified``, the quantity, its expected
error (the measured mean absolute error of the method for that quantity, with the section that
measured it), the dollars it could move (:func:`exposure_usd`) and whether that holds the report
(``blocks``), what it replaced (today's formula and quantity, or the missing input), and the
factor applied to the shape (``factor``). An exterior draft also carries
``inputs["measurement"]``: the shape as a measurement record (:mod:`basis.domain.traced`, the
same record an engineer's trace makes), so the measure tool draws it dashed with its edges and
Verified box (EVAL_REPORT 104). An interior draft has no shape (the model answers numbers).

**Verifying.** The existing asset correction: the measurement sent back with ``verified: true``
(an untouched draft), an edit of it (``drawn_by: engineer`` with the draft as its ``original``),
or a typed quantity. Each makes the row the engineer's (``quantity_source: engineer``); the
draft's record is kept beside it (:func:`resolved`), so the model's original is never lost. A
measurement descended from an exterior draft keeps the draft's factor (the roof's slope, the
siding's openings): what the engineer checks on the picture is the outline, not the pitch.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, Literal

from basis.domain import traced
from basis.domain.measurements import WALL_OPENINGS_SHARE, Derived
from basis.domain.takeoffs import QUANTITY_ESTIMATES, Takeoff
from basis.geo import outline as ol
from basis.geo import polygons, source_dates

DRAFT: Final = "draft"  # the takeoff input holding the draft's record
# The review reason on every row priced on a draft not yet verified
# (E.MEASURE_DRAFT_UNVERIFIED), and
# the blocker of the result while one's exposure is above the threshold.
DRAFT_UNVERIFIED: Final = "measure:DRAFT_UNVERIFIED"
BLOCKER: Final = "measure:draft_unverified"
BLOCKER_FIX: Final = "verify or edit this measurement in the measure tool"
QUANTITY_SOURCE: Final = "draft"
QUANTUM: Final = Decimal("0.01")
FT_PER_M: Final = Decimal(1) / Decimal("0.3048")
SF_PER_M2: Final = FT_PER_M * FT_PER_M

SHELL_DRAWN_BY: Final = "model:lidar-shell@v1"
INTERIOR_PROMPT: Final = "measure_interior_reference"
INTERIOR_PROMPT_VERSION: Final = "v1"
LIDAR_CELL_M: Final = 0.5  # the shell's grid (basis.geo.lidar.CELL_M): the draft's pixel
# What a shell whose roof reaches the edge of the area read drafts for the roof and the gutters
# (MEASURE_DRAFTS_CUT_ROOF, EVAL_REPORT 131.2), and the reason a row carries when it is not.
CutRoof = Literal["draft", "refuse"]
CUT_ROOF_REASON: Final = (
    "the roof comes within 1 m of the edge of the area read: it may be cut there or be a "
    "block of attached roofs"
)

# The second-source size check (MEASURE_DRAFTS_SIZE_CHECK, EVAL_REPORT 133). The footprint on
# record is off by 13 % in area on average against a county's own outlines and by 44 % at worst
# (section 130.3), so a drafted roof under half or over twice it is not the footprint's error:
# the shell drew part of the building, or the building and what stands beside it.
SizeCheck = Literal["off", "refuse"]
SIZE_AGREES: Final = (Decimal("0.5"), Decimal("2"))
SIZE_UNCHECKED: Final = "not checked: no building footprint on record at the pin"
# ``MEASURE_DRAFTS_WALL_HEIGHT`` (EVAL_REPORT 135): which wall height the siding is drafted on.
# ``eave``: the shell's one read of the main eave, as before. ``reread``: the median of the
# gather's re-reads of it (``shell["wall_height"]``, ``GEO_SHELL_HEIGHT_READS``), and no siding
# where the re-reads do not agree.
WallHeightUse = Literal["eave", "reread"]
WALL_HEIGHT_NOT_REREAD: Final = "one read: the shell was stored without re-reads"
# The member of a draft's record holding the settings it was drafted under (EVAL_REPORT 161).
SETTINGS: Final = "settings"
# The shape-and-place check (MEASURE_DRAFTS_SHAPE_CHECK, EVAL_REPORT 173): the drafted roof's
# outline against the footprint on record's, beyond the size check's area alone. ``flag``
# drafts the rows as before and marks each for the engineer (``SHAPE_FLAG``, with the reason in
# words on ``inputs["shape_check"]``); ``refuse`` drafts none of them and each waits for the
# engineer with the reason, as a size-check refusal does.
ShapeCheck = Literal["off", "flag", "refuse"]
SHAPE_FLAG: Final = "measure:DRAFT_SHAPE_DIFFERS"
SHAPE_UNCHECKED: Final = "not checked: no building footprint outline on record at the pin"
# A kept read that may have left out a part of this building (GEO_SHELL_KEEP_LEFT_OUT, EVAL_REPORT
# 202): the gather's record says what the second read left out and marks it
# (``kept_to_footprint.left_out``); a marked record puts this flag and a sentence
# (``inputs["kept_left_out"]``) on each drafted row. A record without the note (every record
# made with the setting off) drafts the rows as before.
KEPT_LEFT_OUT_FLAG: Final = "measure:DRAFT_KEPT_LEFT_OUT"
# A roof that starts a level above the wall height drafted (GEO_SHELL_UPPER_ROOF, EVAL_REPORT
# 206): the gather's record says how much of the roof starts there and marks it
# (``shell["upper_roof"]``); a marked record puts this flag and a sentence
# (``inputs["upper_roof"]``) on the siding row, the one row the wall height is in. A record
# without the note (every record made with the setting off) drafts the row as before.
UPPER_ROOF_FLAG: Final = "measure:DRAFT_UPPER_ROOF"
# The wall height against the appraisal's storeys (MEASURE_DRAFTS_STORIES_CHECK, EVAL_REPORT
# 207): the second source for the one number the siding row hangs on. The lidar reads a wall
# height as one storey under 5 m and two under 8 m (the shell's own ``stories_estimate``,
# :func:`basis.geo.shell.stories_at`); where that is fewer whole storeys than the appraisal
# prints, the row carries this flag. ``flag`` also writes the comparison on every drafted
# siding row (``inputs["stories_check"]``), or that there was nothing to compare with. No
# quantity changes: the row is drafted on the height read, marked.
StoriesCheck = Literal["off", "flag"]
STORIES_FLAG: Final = "measure:DRAFT_UNDER_STORIES"
STORIES_UNCHECKED: Final = "not checked: the appraisal gives no number of storeys"
# How far the footprint may be moved onto the drafted roof before they are compared: section
# 154's move (``GEO_SHELL_KEEP``'s ``clear``, up to 4 m; the footprint sat 3 to 4 m off on about
# one coverage house in twelve, 154.6).
ALIGN_REACH_M: Final = 4.0
# The overhead check (MEASURE_DRAFTS_OVERHEAD_CHECK, EVAL_REPORT 175): the drafted roof's outline
# against the roof outline the gather's own straight-down picture shows at the pin
# (basis.geo.overhead, stored on the gather's lidar record as ``overhead``). ``flag`` and
# ``refuse`` as the shape check's; ``off``: nothing compared and nothing stored.
OverheadCheck = Literal["off", "flag", "refuse"]
OVERHEAD_FLAG: Final = "measure:DRAFT_OVERHEAD_DIFFERS"
OVERHEAD_UNCHECKED: Final = "not checked: no roof outline from the overhead picture was stored"
# How far the picture's outline may be moved onto the drafted roof before they are compared
# (m): the picture's own registration and the lidar's datum (EVAL_REPORT 175.4 measured the
# moves on the coverage houses).
OVERHEAD_REACH_M: Final = 2.0


def draft_settings(
    cut_roof: CutRoof,
    size_check: SizeCheck,
    wall_height: WallHeightUse,
    shape_check: ShapeCheck = "off",
    overhead_check: OverheadCheck = "off",
    stories_check: StoriesCheck = "off",
) -> dict[str, str]:
    """The three settings that decide what a shell drafts, by the name ``config.py`` documents
    each under (EVAL_REPORT 161). Written on every row :func:`exterior_drafts` drafted or
    refused, whatever their values: ``size_check`` and ``wall_height`` on a row say what a
    rule found, and are there only when the rule is on, so without these a row drafted with a
    rule off reads the same as one the rule let through. ``MEASURE_DRAFTS_SHAPE_CHECK``
    (EVAL_REPORT 173) and ``MEASURE_DRAFTS_OVERHEAD_CHECK`` (EVAL_REPORT 175) are written only
    when on, so a row drafted with them off is the row as it was before the settings."""
    out: dict[str, str] = {
        "MEASURE_DRAFTS_CUT_ROOF": cut_roof,
        "MEASURE_DRAFTS_SIZE_CHECK": size_check,
        "MEASURE_DRAFTS_WALL_HEIGHT": wall_height,
    }
    if shape_check != "off":
        out["MEASURE_DRAFTS_SHAPE_CHECK"] = shape_check
    if overhead_check != "off":
        out["MEASURE_DRAFTS_OVERHEAD_CHECK"] = overhead_check
    if stories_check != "off":
        out["MEASURE_DRAFTS_STORIES_CHECK"] = stories_check
    return out


# The method's measured mean absolute error per drafted quantity, in percent, with the section
# that measured it. Exterior: M1 on the HABS houses standing unchanged (EVAL_REPORT 105.1, six
# houses; roof and gutter two). Interior: claude-sonnet-5-5 with the reference prompt on the
# ARKitScenes rooms (EVAL_REPORT 107.4: 24 rooms; countertop 3 and cabinet run 4 kitchens).
EXTERIOR_ERROR_PCT: Final[dict[str, tuple[Decimal, str]]] = {
    "siding": (Decimal("6.4"), "EVAL_REPORT 105.1: wall face, six houses"),
    "roof": (Decimal("10.4"), "EVAL_REPORT 105.1: roof surface, two houses"),
    "gutter": (Decimal("6.2"), "EVAL_REPORT 105.1: gutter, two houses"),
}
INTERIOR_ERROR_PCT: Final[dict[str, tuple[Decimal, str]]] = {
    "floor_area_sf": (Decimal("22.5"), "EVAL_REPORT 107.4: floor area, 24 rooms"),
    "wall_area_sf": (Decimal("11.9"), "EVAL_REPORT 107.4: wall area, 15 rooms"),
    "perimeter_ft": (Decimal("10.3"), "EVAL_REPORT 107.4: perimeter, 24 rooms"),
    "countertop_sf": (Decimal("20.8"), "EVAL_REPORT 107.4: countertop, 3 kitchens"),
    "cabinet_lf": (Decimal("29.1"), "EVAL_REPORT 107.4: cabinet run, 4 kitchens"),
    "ceiling_height_ft": (Decimal("5.3"), "EVAL_REPORT 107.4: ceiling height, 16 rooms"),
}
# The room types EVAL_REPORT 107 measured (kitchen, bedroom, bathroom, living room; a family
# room is drafted as a living room). Every other room keeps today's rows.
INTERIOR_ROOM_TYPES: Final[dict[str, str]] = {
    "kitchen": "kitchen",
    "bedroom": "bedroom",
    "bathroom": "bathroom",
    "living_room": "living room",
    "family_room": "living room",
}
# Which answer quantity sizes which takeoff row (basis.domain.takeoffs.QUANTITY_ESTIMATES).
FLOOR_ROWS: Final = frozenset({"carpet", "tile", "flooring", "concrete_floor", "ceiling_finish"})
WALL_ROWS: Final = frozenset({"paint", "wall_finish"})
TRIM_ROWS: Final = frozenset({"baseboard", "crown_molding", "wainscoting"})
ROW_QUANTITY: Final[dict[str, str]] = {
    **dict.fromkeys(FLOOR_ROWS, "floor_area_sf"),
    **dict.fromkeys(WALL_ROWS, "wall_area_sf"),
    **dict.fromkeys(TRIM_ROWS, "perimeter_ft"),
    "countertop": "countertop_sf",
    "cabinet": "cabinet_lf",
}
KITCHEN_ONLY: Final = frozenset({"countertop_sf", "cabinet_lf"})
# The answer's quantities a room draft keeps (feet and square feet; the eval's QUANTITIES).
ANSWER_QUANTITIES: Final = (
    "floor_area_sf",
    "length_ft",
    "width_ft",
    "ceiling_height_ft",
    "perimeter_ft",
    "wall_area_sf",
    "countertop_sf",
    "cabinet_lf",
)


def _q(value: Decimal) -> Decimal:
    return value.quantize(QUANTUM, rounding=ROUND_HALF_UP)


def _fmt(value: Decimal) -> str:
    return f"{_q(value):,}"


def _dec(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str | Decimal):
        return None
    try:
        out = Decimal(str(value))
    except ArithmeticError:
        return None
    return out if out.is_finite() else None


@dataclass(frozen=True, slots=True)
class Draft:
    """A drafted row: the takeoff fields, the draft's record and (exterior) the shape."""

    label: str  # the takeoff row (``roof``, ``carpet``, ...)
    quantity: Decimal
    unit: str
    formula: str
    inputs: dict[str, str | int | bool | None]
    assumptions: tuple[str, ...]
    record: dict[str, Any]  # inputs["draft"]
    measurement: dict[str, Any] | None = None  # inputs["measurement"] (Traced.record())
    shape: traced.Traced | None = None
    factor: Decimal = Decimal(1)
    #: Review flags of the draft itself beyond ``DRAFT_UNVERIFIED`` (``SHAPE_FLAG``,
    #: ``OVERHEAD_FLAG``, ``KEPT_LEFT_OUT_FLAG``, ``UPPER_ROOF_FLAG``).
    flags: tuple[str, ...] = ()

    def takeoff(self, method: Literal["count", "area", "perimeter"]) -> Takeoff:
        return Takeoff(
            component=self.label,
            quantity=self.quantity,
            unit=self.unit,
            formula=self.formula,
            inputs=dict(self.inputs),
            method=method,
            assumptions=self.assumptions,
        )


def draft_record(
    *,
    drawn_by: str,
    quantity: Decimal,
    unit: str,
    error: tuple[Decimal, str],
    source: str,
    replaced: Derived | Takeoff | None,
    missing: str | None,
    factor: Decimal = Decimal(1),
    factor_reason: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The draft's record (module doc), JSON-ready; ``exposure_usd`` and ``blocks`` are set
    once the row is priced (:func:`priced`)."""
    replaces: dict[str, Any] = {}
    if missing is not None:
        replaces["missing_input"] = missing
    elif replaced is not None:
        replaces = {"formula": replaced.formula, "quantity": f"{replaced.quantity} {replaced.unit}"}
    record: dict[str, Any] = {
        "drawn_by": drawn_by,
        "verified": False,
        "quantity": format(_q(quantity), "f"),
        "unit": unit,
        "expected_error_pct": format(error[0], "f"),
        "error_source": error[1],
        "source": source,
        "replaces": replaces,
    }
    if factor != 1:
        record["factor"] = format(factor, "f")
        record["factor_reason"] = factor_reason
    if extra:
        record.update(extra)
    return record


# --------------------------------------------------------------------------- exterior


@dataclass(frozen=True, slots=True)
class ShellSource:
    """Which gather's shell the exterior drafts came from (written on the record)."""

    gather_id: str
    project: str | None
    year: int | None
    shell: Mapping[str, Any]
    #: The building footprint on record the gather stored beside the shell (``GEO_STRUCTURE``),
    #: or None: no gather asked, or one made before the setting.
    structure: Mapping[str, Any] | None = None
    #: The lidar source's name where it is not the federal one (``GEO_LIDAR_FALLBACK``,
    #: EVAL_REPORT 137): the draft names the source its points came from.
    source_name: str | None = None
    #: The roof outline the gather's overhead picture shows at the pin
    #: (:func:`basis.geo.overhead.outline_at`, ``MEASURE_DRAFTS_OVERHEAD_CHECK``), or the reason
    #: there is none, or None: no gather made one.
    overhead: Mapping[str, Any] | None = None
    #: When each source the drafts stand on was captured (``GEO_SOURCE_DATES``, EVAL_REPORT
    #: 178): written on every drafted row; empty for a gather made without them.
    dates: tuple[source_dates.Captured, ...] = ()
    #: The whole source line where the shell is not the lidar's (the aerial 3D surface,
    #: EVAL_REPORT 176: :func:`earth_source`); None for a lidar shell.
    described: str | None = None

    @property
    def dated(self) -> dict[str, Any]:
        """The record's and the row's dates (``source_dates``, ``source_dates_text``); nothing
        for a gather made without them, so its rows are as before."""
        if not self.dates:
            return {}
        return {
            "source_dates": [c.record() for c in self.dates],
            "source_dates_text": source_dates.draft_text(self.dates),
        }

    @property
    def text(self) -> str:
        if self.described is not None:
            return self.described
        when = f" ({self.year})" if self.year is not None else ""
        project = f" {self.project}" if self.project else ""
        if self.source_name:
            named = f",{project}" if project else ""
            return f"{self.source_name}{named}{when}, public records gather {self.gather_id}"
        return f"USGS 3DEP lidar{project}{when}, public records gather {self.gather_id}"


@dataclass(frozen=True, slots=True)
class DraftMethod:
    """What a shell's drafts say about how they were measured: who drew them, in words, their
    measured error per row, the picture's pixel, the assumptions and any setting of their own.
    :data:`LIDAR` is the lidar shell's (EVAL_REPORT 105), whose rows are unchanged by this
    record; :data:`EARTH` the aerial 3D surface's (EVAL_REPORT 176)."""

    drawn_by: str
    words: str
    errors: Mapping[str, tuple[Decimal, str]]
    pixel_size_m: float
    assumptions: Mapping[str, tuple[str, ...]]
    #: The takeoff input naming where the shell is stored (a gather, a capture).
    source_key: str = "gather_id"


LIDAR: Final = DraftMethod(
    drawn_by=SHELL_DRAWN_BY,
    words="the lidar shell",
    errors=EXTERIOR_ERROR_PCT,
    pixel_size_m=LIDAR_CELL_M,
    assumptions={
        "siding": (
            "walls: the lidar roof outline less an 18 in overhang",
            "wall height: the main eave above grade; 15% openings; gable ends not added",
        ),
        "roof": ("roof surface: the outline's plan area x the lidar planes' slope factor",),
        "gutter": ("gutters on the eave edges the lidar planes slope down to",),
    },
)


def _point(value: Any) -> list[float] | None:
    if (
        not isinstance(value, list | tuple)
        or len(value) != 2
        or not all(
            isinstance(c, int | float) and not isinstance(c, bool) and math.isfinite(c)
            for c in value
        )
    ):
        return None
    return [float(value[0]), float(value[1])]


def _ring(value: Any) -> list[list[float]] | None:
    if not isinstance(value, list) or len(value) < 3:
        return None
    out: list[list[float]] = []
    for item in value:
        point = _point(item)
        if point is None:
            return None
        out.append(point)
    return out


def _image(source: ShellSource, what: str, pixel_size_m: float = LIDAR_CELL_M) -> dict[str, Any]:
    return {"source": f"{source.text}: {what}", "pixel_size_m": pixel_size_m}


def _shape_body(
    unit: str,
    shapes: list[dict[str, Any]],
    image: dict[str, Any],
    drawn_by: str = SHELL_DRAWN_BY,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "unit": unit,
        "space": "lonlat",
        "shapes": shapes,
        "image": image,
        **extra,
        "drawn_by": drawn_by,
        "verified": False,
    }


def _measured(body: dict[str, Any]) -> traced.Traced | None:
    try:
        return traced.measure(body)
    except traced.MeasurementError:
        return None


@dataclass(frozen=True, slots=True)
class RereadHeight:
    """The gather's re-reads of the wall height, as a draft uses them."""

    reads: int
    agree: int
    steady: bool
    median_m: Decimal | None
    text: str


def reread_height(shell: Mapping[str, Any]) -> RereadHeight | None:
    """What the stored re-reads say (``shell["wall_height"]``,
    :func:`basis.geo.shell.wall_height_record`), or ``None`` for a shell stored without them
    or with a record that cannot be read. Steady only as the gather judged it, and only with a
    median to draft on."""
    stored = shell.get("wall_height")
    if not isinstance(stored, Mapping):
        return None
    heights = stored.get("heights_m")
    reads, agree = stored.get("reads"), stored.get("agree")
    if (
        not isinstance(heights, list)
        or isinstance(reads, bool)
        or not isinstance(reads, int)
        or reads < 1
        or len(heights) != reads
        or isinstance(agree, bool)
        or not isinstance(agree, int)
    ):
        return None
    found = sorted(h for h in (_dec(v) for v in heights) if h is not None and h > 0)
    median = _dec(stored.get("median_m"))
    steady = stored.get("steady") is True and median is not None and median > 0
    if not found or median is None:
        return RereadHeight(reads, agree, False, None, f"none of {reads} reads found an eave")
    spread = f"{_q(found[0])} to {_q(found[-1])} m"
    text = (
        f"read {reads} times, each leaving out 1 % of the points: {agree} within 10 % of "
        f"their median {_q(median)} m ({spread})"
    )
    one = _dec(shell.get("eave_main_m"))
    if one is not None:
        text += f"; one read of all the points: {_q(one)} m"
    return RereadHeight(reads, agree, steady, median, text)


def exterior_drafts(
    source: ShellSource,
    replaced: Mapping[str, Derived],
    missing: Mapping[str, str],
    *,
    cut_roof: CutRoof = "draft",
    size_check: SizeCheck = "off",
    wall_height: WallHeightUse = "eave",
    shape_check: ShapeCheck = "off",
    shape_rule: ShapeRule | None = None,
    overhead_check: OverheadCheck = "off",
    overhead_rule: OverheadRule | None = None,
    method: DraftMethod = LIDAR,
    settings: Mapping[str, str] | None = None,
    stories_check: StoriesCheck = "off",
    stories: Decimal | None = None,
) -> tuple[dict[str, Draft], dict[str, str]]:
    """``(drafts by label, why each label was not drafted)`` from a stored shell. ``replaced``:
    today's derived quantity per label; ``missing``: the missing input of a label today's
    formulas cannot size. A part the shell refused, or a shell stored before the roof outline
    and the edges' ends were kept, drafts nothing for that label.

    ``cut_roof`` (``MEASURE_DRAFTS_CUT_ROOF``, EVAL_REPORT 131.2): what a shell whose roof
    comes within 1 m of the edge of the area read (``reaches_box_edge``) drafts. Its walls are
    never drafted. ``draft``: its roof and gutters are, as before, from a roof the area read
    may have cut or that runs into its neighbours'; ``refuse``: they are not, and say why.

    ``size_check`` (``MEASURE_DRAFTS_SIZE_CHECK``, EVAL_REPORT 133): ``refuse`` compares the
    drafted roof's plan area with the building footprint on record at the pin
    (:func:`size_verdict`). Under half or over twice it, no row is drafted and each says why;
    otherwise every drafted row carries the comparison (``inputs["size_check"]``), or that
    there was nothing to compare with.

    ``wall_height`` (``MEASURE_DRAFTS_WALL_HEIGHT``, EVAL_REPORT 135): ``reread`` drafts the
    siding on the median of the gather's re-reads of the main eave (:func:`reread_height`)
    and says so on the row (``inputs["wall_height"]``); where the re-reads do not agree no
    siding is drafted and the row says why. A shell stored without re-reads drafts on its one
    read, as before, and says that.

    ``shape_check`` (``MEASURE_DRAFTS_SHAPE_CHECK``, EVAL_REPORT 173): the drafted roof's
    outline against the footprint on record's (:func:`shape_verdict`, under ``shape_rule``,
    default :data:`SHAPE_RULE`). Where they disagree, ``flag`` drafts the rows as before, each
    carrying :data:`SHAPE_FLAG` and the reason in words (``inputs["shape_check"]``), and
    ``refuse`` drafts none and each says why; where they agree, or with nothing to compare,
    each drafted row says so. ``off``: nothing compared, the rows byte for byte as before.

    ``overhead_check`` (``MEASURE_DRAFTS_OVERHEAD_CHECK``, EVAL_REPORT 175): the drafted roof's
    outline against the roof outline the gather's overhead picture shows at the pin
    (:func:`overhead_verdict`, under ``overhead_rule``, default :data:`OVERHEAD_RULE`), with
    ``flag`` and ``refuse`` as the shape check's (:data:`OVERHEAD_FLAG`,
    ``inputs["overhead_check"]``). A gather with no overhead outline leaves the rows drafted
    and saying why it was not checked. ``off``: nothing compared, the rows as before.

    A shell whose roof was kept to the footprint on record (``GEO_SHELL_KEEP``, EVAL_REPORT
    154) says so on every drafted row (``inputs["kept_to_footprint"]``, :func:`kept_text`).
    Where the gather marked what that second read left out as a possible part of this building
    (``GEO_SHELL_KEEP_LEFT_OUT``, EVAL_REPORT 202), every drafted row also carries
    :data:`KEPT_LEFT_OUT_FLAG` and says what was left out (``inputs["kept_left_out"]``,
    :func:`left_out_text`); the quantities are the ones drafted without the mark.

    A shell found only on the second read with the looser flatness limit
    (``GEO_SHELL_ROUGH_ROOFS``, EVAL_REPORT 209) says so on every drafted row
    (``inputs["rough_roof"]``, :func:`rough_text`).
    Where the gather marked a roof that starts a level above the main eave
    (``GEO_SHELL_UPPER_ROOF``, EVAL_REPORT 206), the siding row also carries
    :data:`UPPER_ROOF_FLAG` and says so (``inputs["upper_roof"]``, :func:`upper_roof_text`);
    its quantity is the one drafted without the mark.

    Every drafted row carries the three settings it was drafted under
    (:func:`draft_settings`, EVAL_REPORT 161): on its inputs by their names, and on its record
    (``inputs["draft"]["settings"]``), which stays when the engineer makes the row theirs.

    ``method`` (default :data:`LIDAR`, whose rows are as before) is how the shell was measured
    (:class:`DraftMethod`); ``settings`` adds the method's own settings to the record (the
    aerial surface's ``MEASURE_DRAFTS_EARTH``, :func:`earth_drafts`)."""
    shell = source.shell
    in_force = {
        **draft_settings(
            cut_roof, size_check, wall_height, shape_check, overhead_check, stories_check
        ),
        **(settings or {}),
    }
    pixel = method.pixel_size_m
    drafts: dict[str, Draft] = {}
    skipped: dict[str, str] = {}
    verdict = size_verdict(shell, source.structure) if size_check == "refuse" else None
    shaped = (
        shape_verdict(shell, source.structure, shape_rule or SHAPE_RULE)
        if shape_check != "off"
        else None
    )
    shape_flags = (SHAPE_FLAG,) if shape_check == "flag" and shaped and not shaped.agrees else ()
    seen = (
        overhead_verdict(
            shell, source.overhead, overhead_rule or overhead_rule_for(source.overhead)
        )
        if overhead_check != "off"
        else None
    )
    if overhead_check == "flag" and seen is not None and not seen.agrees:
        shape_flags = (*shape_flags, OVERHEAD_FLAG)
    kept = kept_text(shell, source.structure)
    left_out = left_out_text(shell) if kept is not None else None
    rough = rough_text(shell)
    if left_out is not None:
        shape_flags = (*shape_flags, KEPT_LEFT_OUT_FLAG)
    upper = upper_roof_text(shell)

    def done(
        label: str,
        shape: traced.Traced,
        factor: Decimal,
        reason: str | None,
        what: str,
        extra: Mapping[str, str] | None = None,
        more_flags: tuple[str, ...] = (),
    ) -> None:
        quantity = _q(shape.quantity * factor)
        error = method.errors[label]
        old = replaced.get(label)
        record = draft_record(
            drawn_by=method.drawn_by,
            quantity=quantity,
            unit=shape.unit,
            error=error,
            source=source.text,
            replaced=old,
            missing=None if old is not None else missing.get(label),
            factor=factor,
            factor_reason=reason,
            extra={SETTINGS: dict(in_force), **source.dated},
        )
        tail = f" x {factor} ({reason})" if factor != 1 else ""
        formula = (
            f"{_fmt(quantity)} {shape.unit} drafted by Basis from {method.words}: {what}{tail}; "
            f"not verified; expected error about {error[0]} % (measured on {measured_on(error[1])})"
        )
        inputs: dict[str, str | int | bool | None] = {
            "component": label,
            "room_area_sf": None,
            "quantity_source": QUANTITY_SOURCE,
            "drawn_by": method.drawn_by,
            "shape_quantity": f"{shape.quantity} {shape.unit}",
            "draft_factor": format(factor, "f"),
            "draft_expected_error_pct": format(error[0], "f"),
            method.source_key: source.gather_id,
            **in_force,
        }
        if size_check == "refuse":
            inputs["size_check"] = SIZE_UNCHECKED if verdict is None else verdict.text
        if shape_check != "off":
            inputs["shape_check"] = SHAPE_UNCHECKED if shaped is None else shaped.text
        if overhead_check != "off":
            inputs["overhead_check"] = (
                overhead_unchecked(source.overhead) if seen is None else seen.text
            )
        if kept is not None:
            inputs["kept_to_footprint"] = kept
        if left_out is not None:
            inputs["kept_left_out"] = left_out
        if rough is not None:
            inputs["rough_roof"] = rough
        if source.dates:
            inputs["source_dates"] = source.dated["source_dates_text"]
        if extra:
            inputs.update(extra)
        if old is not None:
            inputs["replaced_formula"] = old.formula
            inputs["replaced_quantity"] = f"{old.quantity} {old.unit}"
        elif label in missing:
            inputs["replaced_missing_input"] = missing[label]
        drafts[label] = Draft(
            label=label,
            quantity=quantity,
            unit=shape.unit,
            formula=formula,
            inputs=inputs,
            assumptions=method.assumptions[label],
            record=record,
            measurement=shape.record(),
            shape=shape,
            factor=factor,
            flags=(*shape_flags, *more_flags),
        )

    refused = {
        str(r.get("part")): str(r.get("code"))
        for r in shell.get("refusals") or []
        if isinstance(r, Mapping)
    }
    if shell.get("code") is not None and "building" in refused:
        reason = f"the shell was refused ({refused['building']})"
        return {}, dict.fromkeys(method.errors, reason)

    walls = _ring(shell.get("wall_outline"))
    eave = _dec(shell.get("eave_main_m"))
    reread = reread_height(shell) if wall_height == "reread" else None
    height_note: dict[str, str] = {}
    height_words = "main eave"
    if wall_height == "reread":
        height_note["wall_height"] = WALL_HEIGHT_NOT_REREAD if reread is None else reread.text
        if reread is not None and reread.steady:
            eave = reread.median_m
            height_words = f"main eave (the median of {reread.reads} reads)"
    if walls is None:
        skipped["siding"] = f"no walls drafted ({refused.get('walls', 'none stored')})"
    elif eave is None or eave <= 0:
        skipped["siding"] = "no main eave height (no roof plane)"
    elif reread is not None and not reread.steady:
        skipped["siding"] = (
            f"the wall height did not hold when the points were read again: {reread.text}"
        )
    else:
        height = float(_q(eave * FT_PER_M))
        told = stories_verdict(eave, stories) if stories_check != "off" else None
        body = _shape_body(
            "SF",
            [{"kind": "line", "path": [*walls, walls[0]]}],
            _image(source, f"walls 18 in inside the roof's edge, {height_words} height", pixel),
            method.drawn_by,
            height_ft=height,
        )
        shape = _measured(body)
        if shape is None:
            skipped["siding"] = "the walls do not make a valid measurement"
        else:
            factor = Decimal(1) - WALL_OPENINGS_SHARE
            assert shape.length_ft is not None
            done(
                "siding",
                shape,
                factor,
                f"less {_q(WALL_OPENINGS_SHARE * 100).normalize()} % openings",
                f"{_fmt(shape.length_ft)} ft of wall x {height:g} ft {height_words}",
                {
                    **height_note,
                    **({} if upper is None else {"upper_roof": upper}),
                    **(
                        {}
                        if stories_check == "off"
                        else {"stories_check": STORIES_UNCHECKED if told is None else told.text}
                    ),
                },
                (
                    *((UPPER_ROOF_FLAG,) if upper is not None else ()),
                    *((STORIES_FLAG,) if told is not None and not told.agrees else ()),
                ),
            )

    roof_ring = _ring(shell.get("roof_outline"))
    area_m2, plan_m2 = _dec(shell.get("roof_area_m2")), _dec(shell.get("roof_plan_m2"))
    cut: str | None = None
    if cut_roof == "refuse" and shell.get("reaches_box_edge") is True:
        # The shell names the walls' refusal with the code (GEO_LIDAR_FOOTPRINT_UNCERTAIN).
        cut = CUT_ROOF_REASON + (f" ({refused['walls']})" if "walls" in refused else "")
    if cut is not None:
        skipped["roof"] = cut
    elif roof_ring is None:
        skipped["roof"] = "no roof outline stored with the shell"
    elif area_m2 is None or plan_m2 is None or plan_m2 <= 0 or area_m2 < plan_m2:
        skipped["roof"] = f"no roof planes ({refused.get('roof', 'none stored')})"
    else:
        shape = _measured(
            _shape_body(
                "SF",
                [{"kind": "area", "ring": roof_ring}],
                _image(source, "the roof's outline as flown, eaves included", pixel),
                method.drawn_by,
            )
        )
        if shape is None:
            skipped["roof"] = "the roof outline does not make a valid measurement"
        else:
            factor = (area_m2 / plan_m2).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            pitch = _dec(shell.get("pitch_deg"))
            reason = "the roof planes' slope" + (
                f", {pitch.quantize(Decimal('0.1'))} degrees on average"
                if pitch is not None
                else ""
            )
            assert shape.area_sf is not None
            done("roof", shape, factor, reason, f"{_fmt(shape.area_sf)} SF of roof in plan")

    eaves: list[dict[str, Any]] = []
    unstored = False
    for edge in shell.get("edges") or []:
        if not isinstance(edge, Mapping) or edge.get("kind") != "eave":
            continue
        start, end = _point(edge.get("start")), _point(edge.get("end"))
        if start is None or end is None:
            unstored = True
            break
        eaves.append({"kind": "line", "path": [start, end]})
    if cut is not None:
        skipped["gutter"] = cut
    elif unstored:
        skipped["gutter"] = "the eaves' ends are not stored with the shell"
    elif not eaves:
        skipped["gutter"] = f"no eave edge ({refused.get('roof', 'no plane slopes to an edge')})"
    else:
        shape = _measured(
            _shape_body(
                "LF", eaves, _image(source, "the roof outline's eave edges", pixel), method.drawn_by
            )
        )
        if shape is None:
            skipped["gutter"] = "the eaves do not make a valid measurement"
        else:
            done("gutter", shape, Decimal(1), None, f"{len(eaves)} eave edges of the roof outline")
    if verdict is not None and not verdict.agrees:
        # Not this building's roof by the second source: nothing is drafted from the shell. A
        # row the shell had already refused keeps its own reason.
        reason = f"{verdict.text}: it may not be this building's roof"
        return {}, {label: skipped.get(label, reason) for label in method.errors}
    if shape_check == "refuse" and shaped is not None and not shaped.agrees:
        # Not this building's roof in shape or place by the second source: nothing is drafted
        # from the shell, and a row the shell had already refused keeps its own reason.
        return {}, {label: skipped.get(label, shaped.text) for label in method.errors}
    if overhead_check == "refuse" and seen is not None and not seen.agrees:
        # Not this roof's outline by the overhead picture: nothing is drafted from the shell,
        # and a row the shell had already refused keeps its own reason.
        return {}, {label: skipped.get(label, seen.text) for label in method.errors}
    return drafts, skipped


@dataclass(frozen=True, slots=True)
class BuildingWalls:
    """The whole building's walls as the siding draft measures them: what a wall measured on a
    photo is completed with (``measurement.facade.building``, EVAL_REPORT 157)."""

    gather_id: str
    walls_ft: Decimal  # every wall's length together
    height_ft: Decimal  # the height the siding draft uses
    gross_sf: Decimal  # the two multiplied: the wall face before any opening
    error_pct: Decimal  # the measured error of a siding drafted from the shell
    source: str

    def body(self) -> dict[str, Any]:
        """The ``building`` member as a facade measurement takes it."""
        return {
            "walls_ft": float(self.walls_ft),
            "height_ft": float(self.height_ft),
            "from": self.source,
            "gather_id": self.gather_id,
            "error_pct": float(self.error_pct),
        }

    def differs(self, given: Mapping[str, Any]) -> str | None:
        """Why a measurement's ``building`` is not this one (None when it is): the walls, the
        height and the error are this shell's to the cent, never the sender's own."""
        for key, mine in (
            ("walls_ft", self.walls_ft),
            ("height_ft", self.height_ft),
            ("error_pct", self.error_pct),
        ):
            got = _dec(given.get(key))
            if got is None or abs(got - mine) > Decimal("0.005"):
                return (
                    f"{key} must be {mine.normalize():f}, the shell's own, got {given.get(key)!r}"
                )
        return None


def building_walls(
    source: ShellSource,
    *,
    cut_roof: CutRoof = "draft",
    size_check: SizeCheck = "off",
    wall_height: WallHeightUse = "eave",
    shape_check: ShapeCheck = "off",
    overhead_check: OverheadCheck = "off",
) -> BuildingWalls | str:
    """The building's walls from a stored shell, or why there are none. They are the siding
    draft's own (:func:`exterior_drafts` under the same settings): the same outline, the same
    height, refused where that draft is refused, so a wall measured on a photo is completed
    with exactly what the lidar row would have been."""
    drafts, skipped = exterior_drafts(
        source,
        {},
        {},
        cut_roof=cut_roof,
        size_check=size_check,
        wall_height=wall_height,
        shape_check=shape_check,
        overhead_check=overhead_check,
    )
    draft = drafts.get("siding")
    shape = None if draft is None else draft.shape
    if shape is None or shape.length_ft is None or shape.height_ft is None:
        return skipped.get("siding", "no siding is drafted from the shell")
    name = source.source_name or "USGS 3DEP lidar"
    when = f" ({source.year})" if source.year is not None else ""
    text = f"the lidar shell's walls and wall height, {name}"
    project = f" {source.project}" if source.project else ""
    if len(text) + len(project) + len(when) <= traced.MAX_VIEW_TEXT:
        text += project
    height = Decimal(str(shape.height_ft))
    return BuildingWalls(
        gather_id=source.gather_id,
        walls_ft=shape.length_ft,
        height_ft=height,
        gross_sf=_q(shape.length_ft * height),
        error_pct=EXTERIOR_ERROR_PCT["siding"][0],
        source=text + when,
    )


@dataclass(frozen=True, slots=True)
class SideRuler:
    """One side of the building shell as the ruler of a photo of that wall (EVAL_REPORT 186):
    its width and its own wall height as the siding draft measures the building, where the two
    come from and when the lidar was flown. Send :meth:`body` with ``tied_by`` as
    ``measurement.facade.side`` (docs/api/OVERRIDES.md 4.1)."""

    gather_id: str
    side: str  # the compass side (``basis.geo.facade.SIDES``)
    width_ft: Decimal  # the side's width (``basis.geo.facade.sides``)
    height_ft: Decimal  # the siding draft's wall height, less this side's ground on a slope
    grade_m: float | None  # this side's ground less the building's (EVAL_REPORT 153), or None
    source: str
    captured: source_dates.Captured  # when the lidar was flown, as the gather knows it

    def body(self) -> dict[str, Any]:
        """The ``side`` member as a facade measurement takes it (without ``tied_by``, which
        says how the photo was tied to this side and is the sender's)."""
        return {
            "side": self.side,
            "width_ft": float(self.width_ft),
            "height_ft": float(self.height_ft),
            "from": self.source,
            "gather_id": self.gather_id,
            "captured": self.captured.record(),
        }

    def differs(self, given: Mapping[str, Any]) -> str | None:
        """Why a measurement's ``side`` is not this one (None when it is): the width, the
        height and the lidar's date are this shell's, never the sender's own."""
        for key, mine in (("width_ft", self.width_ft), ("height_ft", self.height_ft)):
            got = _dec(given.get(key))
            if got is None or abs(got - mine) > Decimal("0.005"):
                return (
                    f"{key} must be {mine.normalize():f}, the {self.side} side's own, got "
                    f"{given.get(key)!r}"
                )
        if given.get("captured") != self.captured.record():
            return (
                f"captured must be the lidar's date as the gather knows it "
                f"({self.captured.text}, {self.captured.how})"
            )
        return None


def wall_ring_m(
    ring: Sequence[Sequence[float]], *extra: tuple[float, float]
) -> list[tuple[float, float]]:
    """A wall outline's ``[lon, lat]`` corners in metres east and north of its first corner
    (the plane the sides are measured in, ``GET .../property/public``'s), followed by any
    ``extra`` ``(lon, lat)`` points in the same plane."""
    points = [(float(lon), float(lat)) for lon, lat in ring]
    lats = [lat for _, lat in points]
    feet = traced.plane([*points, *extra], points[0], (min(lats) + max(lats)) / 2)
    return [(x * 0.3048, y * 0.3048) for x, y in feet]


def lidar_captured(source: ShellSource) -> source_dates.Captured:
    """When the shell's lidar was flown: the date the gather stored (``GEO_SOURCE_DATES``),
    else the year the survey is known by (``how`` ``name``, the weakest), else unknown with the
    reason. Never a guessed day."""
    for found in source.dates:
        if found.what == source_dates.LIDAR:
            return found
    name = source.source_name or "USGS 3DEP lidar"
    if source.year is not None:
        return source_dates.year(
            name,
            source_dates.LIDAR,
            source.year,
            "name",
            "the survey's year as the gather recorded it; this gather stored no flight dates "
            "(made before GEO_SOURCE_DATES)",
        )
    return source_dates.unknown(
        name, source_dates.LIDAR, "the gather recorded no date or year for the survey"
    )


def side_rulers(
    source: ShellSource,
    *,
    cut_roof: CutRoof = "draft",
    size_check: SizeCheck = "off",
    wall_height: WallHeightUse = "eave",
    shape_check: ShapeCheck = "off",
    overhead_check: OverheadCheck = "off",
) -> dict[str, SideRuler] | str:
    """Each side of the stored shell as a photo's ruler (:class:`SideRuler`), or why there is
    none. The height is the siding draft's own (:func:`building_walls`, under the same
    settings, refused where it is), less the side's ground where the gather kept it and it is
    :data:`basis.geo.facade.SIDE_GRADE_MIN_M` or more from the building's (EVAL_REPORT 153; by
    the ramp where the gather marked the record for it, EVAL_REPORT 200);
    the width is the side's (``basis.geo.facade.sides``, EVAL_REPORT 109.4)."""
    from basis.geo import facade

    walls = building_walls(
        source,
        cut_roof=cut_roof,
        size_check=size_check,
        wall_height=wall_height,
        shape_check=shape_check,
        overhead_check=overhead_check,
    )
    if isinstance(walls, str):
        return walls
    ring = source.shell.get("wall_outline")
    if not isinstance(ring, list) or len(ring) < 3:
        return "no wall outline stored with the shell"
    grades: dict[str, float | None] = {}
    kept = source.shell.get("side_grades")
    if isinstance(kept, Mapping):
        for row in kept.get("sides") or []:
            if isinstance(row, Mapping) and isinstance(row.get("side"), str):
                grade = row.get("grade_m")
                ok = isinstance(grade, int | float) and not isinstance(grade, bool)
                grades[row["side"]] = float(grade) if ok and grade is not None else None
    height_m = float(walls.height_ft / FT_PER_M)
    captured = lidar_captured(source)
    name = source.source_name or "USGS 3DEP lidar"
    project = f" {source.project}" if source.project else ""
    when = f" ({source.year})" if source.year is not None else ""
    out: dict[str, SideRuler] = {}
    for side, _, width_m, _ in facade.sides(wall_ring_m(ring)):
        grade = grades.get(side)
        own = facade.side_height_m(height_m, grade, facade.side_grade_rule(kept))
        sloped = own != height_m
        how = "its own height on a sloping lot" if sloped else "the building's wall height"
        text = f"the lidar shell's {side} side ({how}), {name}"
        if len(text) + len(project) + len(when) <= traced.MAX_VIEW_TEXT:
            text += project
        out[side] = SideRuler(
            gather_id=source.gather_id,
            side=side,
            width_ft=_q(Decimal(repr(width_m)) * FT_PER_M),
            height_ft=_q(Decimal(repr(own)) * FT_PER_M),
            grade_m=grade,
            source=(text + when)[: traced.MAX_VIEW_TEXT],
            captured=captured,
        )
    return out or "the wall outline has no side wide enough to measure"


@dataclass(frozen=True, slots=True)
class SizeVerdict:
    ratio: Decimal  # the drafted roof's plan area over the footprint on record
    roof_m2: Decimal
    footprint_m2: Decimal
    name: str

    @property
    def agrees(self) -> bool:
        return SIZE_AGREES[0] <= self.ratio <= SIZE_AGREES[1]

    @property
    def text(self) -> str:
        return (
            f"the drafted roof is {self.ratio} times the building footprint on record at "
            f"the pin ({self.roof_m2} m2 against {self.footprint_m2} m2, {self.name})"
        )


def _ring_m2(ring: Sequence[Sequence[float]]) -> Decimal:
    """The area of a lon/lat ring in square metres on a local plane at its own latitude (a
    building is tens of metres across: the plane's error is far under a tenth of a percent)."""
    lat0 = math.radians(sum(p[1] for p in ring) / len(ring))
    k = 6_371_008.8 * math.cos(lat0)
    xy = [(math.radians(p[0]) * k, math.radians(p[1]) * 6_371_008.8) for p in ring]
    twice = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(xy, [*xy[1:], xy[0]], strict=True))
    return Decimal(str(abs(twice) / 2))


def size_verdict(
    shell: Mapping[str, Any], structure: Mapping[str, Any] | None
) -> SizeVerdict | None:
    """The drafted roof's plan area against the footprint on record, or None when there is
    nothing to compare: no footprint stored (none at the pin, the source failed, a gather made
    before ``GEO_STRUCTURE``) or no roof on the shell. The roof is the outline the rows are
    drafted from, eaves included; a shell stored before the outline was kept gives its cells'
    plan area."""
    if not isinstance(structure, Mapping):
        return None
    footprint = _dec(structure.get("area_m2"))
    if footprint is None or footprint <= 0:
        return None
    ring = _ring(shell.get("roof_outline"))
    roof = _ring_m2(ring) if ring is not None else _dec(shell.get("roof_plan_m2"))
    if roof is None or roof <= 0:
        return None
    name = structure.get("name")
    return SizeVerdict(
        ratio=(roof / footprint).quantize(QUANTUM, rounding=ROUND_HALF_UP),
        roof_m2=roof.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP),
        footprint_m2=footprint.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP),
        name=name if isinstance(name, str) and name else "a second source",
    )


@dataclass(frozen=True, slots=True)
class ShapeMeasures:
    """How the drafted roof's outline sits on the footprint on record (EVAL_REPORT 173), every
    length in ground metres. ``iou``: the shared area over the joined area; ``centroid_m``: how
    far apart their area centres are; ``turn_deg``: how far their walls' directions differ
    (each outline's dominant direction, :func:`basis.geo.outline.dominant_direction`, folded to
    0 to 45 degrees); ``hausdorff_m``: the farthest a point of one boundary lies from the other;
    ``footprint_covered``: the share of the footprint inside the roof (the benchmarks'
    completeness); ``roof_inside``: the share of the roof inside the footprint (correctness);
    ``aligned_iou``: the overlap once the footprint is moved onto the roof by up to
    :data:`ALIGN_REACH_M` (the footprint is drawn from imagery and sits off the building by
    0.7 m at the median and 3 to 4 m on about one house in twelve: EVAL_REPORT 154.3, 154.6),
    and ``aligned_move_m`` how far it was moved."""

    iou: float
    centroid_m: float
    turn_deg: float
    hausdorff_m: float
    footprint_covered: float
    roof_inside: float
    aligned_iou: float
    aligned_move_m: float
    name: str


def _local_m(
    ring: Sequence[Sequence[float]], lon0: float, lat0: float
) -> list[tuple[float, float]]:
    """A lon/lat ring in metres east and north of ``(lon0, lat0)`` on a plane at that latitude
    (as :func:`_ring_m2`: a building is tens of metres across)."""
    r = 6_371_008.8
    k = r * math.cos(math.radians(lat0))
    return [(math.radians(p[0] - lon0) * k, math.radians(p[1] - lat0) * r) for p in ring]


def shape_measures(
    shell: Mapping[str, Any], structure: Mapping[str, Any] | None
) -> ShapeMeasures | None:
    """The drafted roof's outline against the footprint on record's, or None when there is
    nothing to compare: no footprint outline stored, or no roof outline on the shell. The roof
    is the outline the rows are drafted from (eaves included, on the pin's datum: the gather
    moved it by ``datum_shift_m``), the footprint the one :mod:`basis.geo.structures` stored."""
    if not isinstance(structure, Mapping):
        return None
    footprint = _ring(structure.get("outline"))
    roof = _ring(shell.get("roof_outline"))
    if footprint is None or roof is None:
        return None
    lon0, lat0 = footprint[0]
    f = _local_m(footprint, lon0, lat0)
    g = _local_m(roof, lon0, lat0)
    f_area, g_area = abs(ol.signed_area(f)), abs(ol.signed_area(g))
    if f_area <= 0 or g_area <= 0:
        return None
    shared = polygons.intersection_area(g, f)
    aligned, (de, dn) = polygons.aligned_iou(g, f, ALIGN_REACH_M)
    fc, gc = polygons.centroid(f), polygons.centroid(g)
    turn = abs(math.degrees(ol.dominant_direction(g) - ol.dominant_direction(f))) % 90.0
    name = structure.get("name")
    return ShapeMeasures(
        iou=shared / (f_area + g_area - shared),
        centroid_m=math.dist(fc, gc),
        turn_deg=min(turn, 90.0 - turn),
        hausdorff_m=polygons.hausdorff(g, f),
        footprint_covered=shared / f_area,
        roof_inside=shared / g_area,
        aligned_iou=aligned,
        aligned_move_m=math.hypot(de, dn),
        name=name if isinstance(name, str) and name else "a second source",
    )


@dataclass(frozen=True, slots=True)
class ShapeRule:
    """Where a drafted roof's outline and the footprint on record stop agreeing on shape and
    place (EVAL_REPORT 173): a floor or a ceiling per measure of :class:`ShapeMeasures`, each
    left out when None."""

    iou_min: float | None = None
    centroid_max_m: float | None = None
    turn_max_deg: float | None = None
    hausdorff_max_m: float | None = None
    covered_min: float | None = None
    inside_min: float | None = None
    aligned_iou_min: float | None = None

    def problems(self, m: ShapeMeasures) -> tuple[str, ...]:
        """What fails, each in plain words (empty when the outlines agree)."""
        out: list[str] = []
        if self.iou_min is not None and m.iou < self.iou_min:
            out.append(
                f"the drafted roof and the footprint share {m.iou:.2f} of the area they cover "
                f"together (at least {self.iou_min:g} expected)"
            )
        if self.centroid_max_m is not None and m.centroid_m > self.centroid_max_m:
            out.append(
                f"their centres are {m.centroid_m:.1f} m apart "
                f"(at most {self.centroid_max_m:g} m expected)"
            )
        if self.turn_max_deg is not None and m.turn_deg > self.turn_max_deg:
            out.append(
                f"their walls run {m.turn_deg:.0f} degrees apart "
                f"(at most {self.turn_max_deg:g} expected)"
            )
        if self.hausdorff_max_m is not None and m.hausdorff_m > self.hausdorff_max_m:
            out.append(
                f"an edge of one lies {m.hausdorff_m:.1f} m from the other "
                f"(at most {self.hausdorff_max_m:g} m expected)"
            )
        if self.covered_min is not None and m.footprint_covered < self.covered_min:
            out.append(
                f"the drafted roof covers {m.footprint_covered:.0%} of the footprint "
                f"(at least {self.covered_min:.0%} expected)"
            )
        if self.inside_min is not None and m.roof_inside < self.inside_min:
            out.append(
                f"{m.roof_inside:.0%} of the drafted roof lies on the footprint "
                f"(at least {self.inside_min:.0%} expected)"
            )
        if self.aligned_iou_min is not None and m.aligned_iou < self.aligned_iou_min:
            out.append(
                f"moved onto the drafted roof by up to {ALIGN_REACH_M:g} m, the footprint shares "
                f"{m.aligned_iou:.2f} of the area the two cover together "
                f"(at least {self.aligned_iou_min:g} expected)"
            )
        return tuple(out)


#: The rule the product checks with (EVAL_REPORT 173.4): the footprint, moved onto the drafted
#: roof by up to :data:`ALIGN_REACH_M`, shares under 0.6 of the area the two cover together. On
#: the 170 drafted coverage roofs it marked 11: three of the seven read wrong on the pictures
#: (each a roof that is not the one at the pin), one that fits, seven unclear. It is a check of
#: place more than of shape: no rule caught the strips and lobes of 159 without marking a fifth
#: of the roofs that fit.
SHAPE_RULE: Final = ShapeRule(aligned_iou_min=0.6)


@dataclass(frozen=True, slots=True)
class ShapeVerdict:
    measures: ShapeMeasures
    problems: tuple[str, ...]

    @property
    def agrees(self) -> bool:
        return not self.problems

    @property
    def text(self) -> str:
        m = self.measures
        where = f"the building footprint on record at the pin ({m.name})"
        if self.agrees:
            return (
                f"the drafted roof agrees in shape and place with {where}: they share "
                f"{m.iou:.2f} of the area they cover together ({m.aligned_iou:.2f} with the "
                f"footprint moved {m.aligned_move_m:.1f} m onto the roof), their centres are "
                f"{m.centroid_m:.1f} m apart"
            )
        return (
            f"the drafted roof does not match {where} in shape or place: "
            f"{'; '.join(self.problems)}. It may be another building's roof, or take in a "
            "neighbour's roof or a tree: check the outline on the picture"
        )


def shape_verdict(
    shell: Mapping[str, Any], structure: Mapping[str, Any] | None, rule: ShapeRule
) -> ShapeVerdict | None:
    """:func:`shape_measures` judged by ``rule``; None with nothing to compare."""
    m = shape_measures(shell, structure)
    if m is None:
        return None
    return ShapeVerdict(m, rule.problems(m))


@dataclass(frozen=True, slots=True)
class OverheadMeasures:
    """How the drafted roof's outline sits on the roof outline of the overhead picture
    (EVAL_REPORT 175), every length in ground metres. ``iou``: the shared area over the joined
    area as placed; ``aligned_iou``: the same once the picture's outline is moved onto the
    draft by up to :data:`OVERHEAD_REACH_M`, ``move_m`` how far; after that move,
    ``draft_outside``: the share of the drafted roof the picture shows no roof under (a
    neighbour's strip, a lobe into a tree: one-sided, so a picture outline that also takes in
    a patio does not raise it), and ``picture_missed``: the share of the picture's roof the
    draft leaves out (a quarter of the roof missing); ``hausdorff_m``: the farthest a point of
    one boundary lies from the other, as placed."""

    iou: float
    aligned_iou: float
    move_m: float
    draft_outside: float
    picture_missed: float
    hausdorff_m: float
    picture: str


def overhead_measures(
    shell: Mapping[str, Any],
    overhead: Mapping[str, Any] | None,
    reach_m: float = OVERHEAD_REACH_M,
) -> OverheadMeasures | None:
    """The drafted roof's outline against the overhead picture's, or None with nothing to
    compare: no overhead record, one that holds only why there is no outline, or no roof
    outline on the shell. ``reach_m``: how far the other outline may be moved onto the draft
    (EVAL_REPORT 179 reads the aerial 3D surface's outline with it)."""
    if not isinstance(overhead, Mapping):
        return None
    seen = _ring(overhead.get("outline"))
    roof = _ring(shell.get("roof_outline"))
    if seen is None or roof is None:
        return None
    lon0, lat0 = roof[0]
    g = _local_m(roof, lon0, lat0)
    p = _local_m(seen, lon0, lat0)
    g_area, p_area = abs(ol.signed_area(g)), abs(ol.signed_area(p))
    if g_area <= 0 or p_area <= 0:
        return None
    shared = polygons.intersection_area(g, p)
    aligned, (de, dn) = polygons.aligned_iou(g, p, reach_m)
    moved = [(x + de, y + dn) for x, y in p]
    after = polygons.intersection_area(g, moved)
    picture = overhead.get("picture")
    return OverheadMeasures(
        iou=shared / (g_area + p_area - shared),
        aligned_iou=aligned,
        move_m=math.hypot(de, dn),
        draft_outside=max(0.0, 1.0 - after / g_area),
        picture_missed=max(0.0, 1.0 - after / p_area),
        hausdorff_m=polygons.hausdorff(g, p),
        picture=picture if isinstance(picture, str) and picture else "the gather's aerial view",
    )


@dataclass(frozen=True, slots=True)
class OverheadRule:
    """Where the drafted roof and the overhead picture's roof stop agreeing (EVAL_REPORT 175):
    a floor or a ceiling per measure of :class:`OverheadMeasures`, each left out when None."""

    iou_min: float | None = None
    aligned_iou_min: float | None = None
    outside_max: float | None = None
    missed_max: float | None = None
    hausdorff_max_m: float | None = None

    def problems(self, m: OverheadMeasures) -> tuple[str, ...]:
        """What fails, each in plain words (empty when the outlines agree)."""
        out: list[str] = []
        if self.iou_min is not None and m.iou < self.iou_min:
            out.append(
                f"the drafted roof and the picture's roof share {m.iou:.2f} of the area they "
                f"cover together (at least {self.iou_min:g} expected)"
            )
        if self.aligned_iou_min is not None and m.aligned_iou < self.aligned_iou_min:
            out.append(
                f"moved onto the drafted roof by up to {OVERHEAD_REACH_M:g} m, the picture's "
                f"roof shares {m.aligned_iou:.2f} of the area the two cover together (at least "
                f"{self.aligned_iou_min:g} expected)"
            )
        if self.outside_max is not None and m.draft_outside > self.outside_max:
            out.append(
                f"{m.draft_outside:.0%} of the drafted roof lies where the picture shows no roof "
                f"(at most {self.outside_max:.0%} expected)"
            )
        if self.missed_max is not None and m.picture_missed > self.missed_max:
            out.append(
                f"the drafted roof leaves out {m.picture_missed:.0%} of the roof the picture "
                f"shows (at most {self.missed_max:.0%} expected)"
            )
        if self.hausdorff_max_m is not None and m.hausdorff_m > self.hausdorff_max_m:
            out.append(
                f"an edge of one lies {m.hausdorff_m:.1f} m from the other "
                f"(at most {self.hausdorff_max_m:g} m expected)"
            )
        return tuple(out)


#: The rule the product checks with (EVAL_REPORT 175.5).
OVERHEAD_RULE: Final = OverheadRule(outside_max=0.2)
#: The rule for an outline SAM 3 drew (``MEASURE_DRAFTS_OVERHEAD_SEGMENTER=sam3``): the line
#: section 188 chose on its development houses (3 of 77 fitting drafts flagged on the public
#: pictures at 30 %, 7 of 77 at 20 %).
OVERHEAD_RULE_SAM3: Final = OverheadRule(outside_max=0.3)


def overhead_rule_for(overhead: Mapping[str, Any] | None) -> OverheadRule:
    """The rule for the stored outline, by the segmenter that drew it (the record says which,
    so a setting changed after the gather does not change how its outline is judged)."""
    if isinstance(overhead, Mapping) and overhead.get("segmenter") == "sam3":
        return OVERHEAD_RULE_SAM3
    return OVERHEAD_RULE


@dataclass(frozen=True, slots=True)
class OverheadVerdict:
    measures: OverheadMeasures
    problems: tuple[str, ...]

    @property
    def agrees(self) -> bool:
        return not self.problems

    @property
    def text(self) -> str:
        m = self.measures
        where = f"the roof the overhead picture shows at the pin ({m.picture})"
        if self.agrees:
            return (
                f"the drafted roof agrees with {where}: {m.draft_outside:.0%} of it lies where "
                f"the picture shows no roof, and they share {m.aligned_iou:.2f} of the area they "
                f"cover together with the picture's outline moved {m.move_m:.1f} m"
            )
        return (
            f"the drafted roof does not match {where}: {'; '.join(self.problems)}. It may take "
            "in a neighbour's roof or a tree, or leave part of this roof out: check the outline "
            "on the picture"
        )


def overhead_verdict(
    shell: Mapping[str, Any], overhead: Mapping[str, Any] | None, rule: OverheadRule
) -> OverheadVerdict | None:
    """:func:`overhead_measures` judged by ``rule``; None with nothing to compare."""
    m = overhead_measures(shell, overhead)
    if m is None:
        return None
    return OverheadVerdict(m, rule.problems(m))


def overhead_unchecked(overhead: Mapping[str, Any] | None) -> str:
    """Why a drafted row was not checked against the overhead picture, in words."""
    if isinstance(overhead, Mapping):
        why = overhead.get("why")
        if isinstance(why, str) and why:
            return f"not checked: {why}"
        if _ring(overhead.get("outline")) is not None:
            return "not checked: no roof outline on the shell to compare"
    return OVERHEAD_UNCHECKED


def rough_text(shell: Mapping[str, Any]) -> str | None:
    """What a drafted row says when the shell is the second read with the looser flatness
    limit (``GEO_SHELL_ROUGH_ROOFS``, EVAL_REPORT 209): the engineer sees that the usual read
    found no building here and why this one did. ``None``: the first read stands."""
    note = shell.get("rough_roof")
    if not isinstance(note, Mapping):
        return None
    limit, usual = _dec(note.get("planar_std_m")), _dec(note.get("usual_m"))
    if limit is None or usual is None or limit <= usual:
        return None
    return (
        "the lidar's usual read found no building at the pin: this survey's roof points are "
        f"rougher than its flatness limit allows ({usual.normalize():f} m off a flat roof "
        f"surface), so the roof was read again with the limit at {limit.normalize():f} m. A "
        "rougher roof is harder to tell from a tree: check the outline on the picture"
    )


def kept_text(shell: Mapping[str, Any], structure: Mapping[str, Any] | None) -> str | None:
    """What a drafted row says when the shell's roof was kept to the footprint on record
    (``GEO_SHELL_KEEP``, EVAL_REPORT 154): the engineer sees that the lidar first gave a much
    larger roof and what was left out of it. ``None``: the roof is as the lidar gave it."""
    note = shell.get("kept_to_footprint")
    if not isinstance(note, Mapping):
        return None
    before, footprint = _dec(note.get("roof_before_m2")), _dec(note.get("footprint_m2"))
    margin = _dec(note.get("margin_m"))
    if before is None or footprint is None or footprint <= 0 or margin is None:
        return None
    name = structure.get("name") if isinstance(structure, Mapping) else None
    times = (before / footprint).quantize(QUANTUM, rounding=ROUND_HALF_UP)
    # The aerial surface's note names itself (EVAL_REPORT 176); the lidar's has no source.
    source = note.get("source")
    source = source if isinstance(source, str) and source else "the lidar"
    return (
        f"the roof {source} first gave was {times} times the building footprint on record at "
        f"the pin ({before.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)} m2 against "
        f"{footprint.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)} m2, "
        f"{name if isinstance(name, str) and name else 'a second source'}), so it was read "
        f"again from the points within {margin.normalize():f} m of that footprint: a "
        "neighbouring roof or a tree joined to it is left out, and so is any part of this "
        "building the footprint does not show"
    )


def _ft(metres: Decimal) -> Decimal:
    return (metres * FT_PER_M).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class StoriesVerdict:
    """The wall height a siding row uses against the appraisal's storeys (EVAL_REPORT 207)."""

    stories: Decimal  # as the appraisal prints them
    height_m: Decimal  # the wall height the row is drafted on
    reads: int  # the storeys that height reads as (1, 2 or 3)
    #: The appraisal's whole storeys, as far as a wall height can tell them apart (3).
    whole: int
    #: The wall height from which ``whole`` storeys are read (None for one storey).
    line_m: Decimal | None

    @property
    def agrees(self) -> bool:
        return self.reads >= self.whole

    @property
    def text(self) -> str:
        count = format(self.stories.normalize(), "f")
        said = f"the appraisal gives {count} {_storeys(self.stories)}"
        read = f"{_ft(self.height_m)} ft, which reads as {self.reads} {_storeys(self.reads)}"
        if self.agrees or self.line_m is None:
            return f"the wall height read is {read}; {said}"
        return (
            f"{said}, and the wall height read is {read} ({self.whole} storeys read from "
            f"{_ft(self.line_m)} ft): the lidar may have read the edge of a porch roof or a "
            "lower wing and not the main walls; check the wall height against a photo of the "
            "house; this row was drafted on the height read and is not changed"
        )


def _storeys(count: Decimal | int) -> str:
    return "storey" if count == 1 else "storeys"


def stories_verdict(eave_m: Decimal | None, stories: Decimal | None) -> StoriesVerdict | None:
    """The wall height against the appraisal's storeys, or None when there is nothing to
    compare: no storeys printed (or under one, or not a number), or no wall height. The lines
    are the shell's own (:data:`basis.geo.shell.STOREY_EAVE_M`), read where they are used so
    this module does not load the lidar reader for a caller that never asks."""
    if eave_m is None or eave_m <= 0 or stories is None:
        return None
    if not stories.is_finite() or stories < 1:
        return None
    from basis.geo import shell

    lines = shell.STOREY_EAVE_M
    whole = min(int(stories), len(lines) + 1)
    return StoriesVerdict(
        stories=stories,
        height_m=eave_m,
        reads=shell.stories_at(float(eave_m)),
        whole=whole,
        line_m=None if whole < 2 else Decimal(str(lines[whole - 2])),
    )


def upper_roof_text(shell: Mapping[str, Any]) -> str | None:
    """What the siding row says when the gather marked a roof that starts a level above the
    main eave (``GEO_SHELL_UPPER_ROOF``, EVAL_REPORT 206): how much of the roof, how high, and
    what to check. ``None``: no mark (or a record made without the setting)."""
    note = shell.get("upper_roof")
    if not isinstance(note, Mapping) or note.get("marked") is not True:
        return None
    share, height, eave = (
        _dec(note.get("share")),
        _dec(note.get("height_m")),
        _dec(shell.get("eave_main_m")),
    )
    if share is None or height is None or eave is None or share <= 0 or height <= eave:
        return None
    pct = (share * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return (
        f"about {pct} % of the roof starts about {_ft(height)} ft above the ground, a "
        f"storey or more above the {_ft(eave)} ft wall height read at the roof's "
        "outer edge: a part of this building may be taller than the wall height this row "
        "uses (a two-storey block behind a porch roof or between lower wings); check the wall "
        "height against a photo of the house; this row was drafted on the lower height and "
        "is not changed"
    )


def left_out_text(shell: Mapping[str, Any]) -> str | None:
    """What a drafted row says when the gather marked what the kept read left out as a
    possible part of this building (``GEO_SHELL_KEEP_LEFT_OUT``, EVAL_REPORT 202): how much
    roof, and what to look at. ``None``: no mark (or a record made without the setting)."""
    note = shell.get("kept_to_footprint")
    left = note.get("left_out") if isinstance(note, Mapping) else None
    if not isinstance(left, Mapping) or left.get("marked") is not True:
        return None
    before, after = _dec(left.get("plan_first_m2")), _dec(left.get("plan_kept_m2"))
    first, lost = left.get("points_first"), left.get("points_lost")
    if before is None or after is None or not isinstance(first, int) or not isinstance(lost, int):
        return None
    if first <= 0 or lost <= 0:
        return None
    area = (before - after).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    share = (Decimal(lost) * 100 / Decimal(first)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return (
        f"the second read left out about {area} m2 of roof ({lost} of {first} roof points, "
        f"{share} %) that lies on roof planes: it may be a part of this building the footprint "
        "on record does not show (a porch roof, a lean-to, an attached garage, an addition) "
        "rather than a neighbour's roof or a tree; this row was drafted without it and is not "
        "changed"
    )


def measured_on(error_source: str) -> str:
    """The sample an expected error was measured on, in words a client's file can carry ("two
    houses", "3 kitchens"): the end of ``error_source`` ("EVAL_REPORT 105.1: roof surface, two
    houses"). The formula and the assumptions reach the evidence export, so they never cite an
    internal report; the record keeps ``error_source`` whole for the audit trail."""
    return error_source.rsplit(", ", 1)[-1].strip()


def shell_factor(record: Mapping[str, Any] | None) -> Decimal:
    """The factor a draft's record applies to its shape (1 when it has none)."""
    if not isinstance(record, Mapping):
        return Decimal(1)
    value = _dec(record.get("factor"))
    return value if value is not None and value > 0 else Decimal(1)


def descends_from_draft(shape: traced.Traced) -> bool:
    """Whether an engineer's measurement is a model draft (verified or not) or an edit of one."""
    return shape.by_model or (shape.original is not None and shape.original.by_model)


# --------------------------------------------------------------------------- interior


@dataclass(frozen=True, slots=True)
class RoomDraft:
    """One room's drafted quantities (the activity's answer, in feet and square feet)."""

    room_type: str
    quantities: Mapping[str, Decimal]
    model: str
    photos: tuple[str, ...]
    notes: str | None = None
    confidence: str | None = None
    room_fully_seen: bool | None = None

    @property
    def drawn_by(self) -> str:
        return f"model:{self.model}@{INTERIOR_PROMPT}-{INTERIOR_PROMPT_VERSION}"


def answer_quantities(values: Mapping[str, Any], room_type: str) -> dict[str, Decimal]:
    """The usable quantities of an answer: positive finite numbers; a kitchen's counters and
    cabinets only in a kitchen (the prompt asks for null elsewhere)."""
    out: dict[str, Decimal] = {}
    for key in ANSWER_QUANTITIES:
        value = _dec(values.get(key))
        if value is None or value <= 0:
            continue
        if key in KITCHEN_ONLY and room_type != "kitchen":
            continue
        out[key] = value
    return out


def room_takeoff(key: str, room: RoomDraft, today: Takeoff, missing: str | None) -> Draft | None:
    """The row ``key`` of a drafted room, or None when the draft does not size it (a counted
    row, a row no answer quantity sizes, or the answer gave no number for it). ``today``: the
    row as today's formulas write it (its formula is kept as what the draft replaced);
    ``missing``: its missing input when today's row is unpriced."""
    name = ROW_QUANTITY.get(key)
    spec = QUANTITY_ESTIMATES.get(key)
    if name is None or spec is None or spec.method == "count":
        return None
    value = room.quantities.get(name)
    if value is None:
        return None
    error = INTERIOR_ERROR_PCT[name]
    if key in FLOOR_ROWS:
        quantity = value * spec.per_sf * spec.waste_factor
        unit = spec.unit
        what = (
            f"{_fmt(value)} SF of floor / 9 x {spec.waste_factor} waste"
            if unit == "SY"
            else f"{_fmt(value)} SF of floor x {spec.waste_factor} waste"
        )
    elif key in WALL_ROWS:
        quantity, unit, what = value, "SF", f"{_fmt(value)} SF of wall"
    elif key == "wainscoting":
        quantity, unit = value * spec.per_sf, "SF"
        what = f"{_fmt(value)} ft of wall x {spec.per_sf} ft height"
    elif key in TRIM_ROWS:
        quantity, unit, what = value, "LF", f"{_fmt(value)} ft of wall"
    elif key == "countertop":
        quantity, unit, what = value, "SF", f"{_fmt(value)} SF of counter top"
    else:  # cabinet
        quantity, unit, what = value, "LF", f"{_fmt(value)} ft of base cabinet run"
    quantity = _q(quantity)
    record = draft_record(
        drawn_by=room.drawn_by,
        quantity=quantity,
        unit=unit,
        error=error,
        source=f"{len(room.photos)} photos of the room",
        replaced=None if missing is not None else today,
        missing=missing,
        extra={
            "photos": list(room.photos),
            "answer": {k: format(v, "f") for k, v in room.quantities.items()},
            **({"notes": room.notes} if room.notes else {}),
            **({"confidence": room.confidence} if room.confidence else {}),
            **(
                {"room_fully_seen": room.room_fully_seen}
                if room.room_fully_seen is not None
                else {}
            ),
        },
    )
    floor = room.quantities.get("floor_area_sf")
    inputs: dict[str, str | int | bool | None] = {
        **{k: v for k, v in today.inputs.items() if k not in ("missing_input",)},
        "room_area_sf": None if floor is None else format(floor.normalize(), "f"),
        "replaced_room_area_sf": today.inputs.get("room_area_sf"),
        "quantity_source": QUANTITY_SOURCE,
        "drawn_by": room.drawn_by,
        "room_area_source": "room_photos_draft",
        "draft_expected_error_pct": format(error[0], "f"),
        "draft_quantity": name,
    }
    if missing is None:
        inputs["replaced_formula"] = today.formula
        inputs["replaced_quantity"] = f"{today.quantity} {today.unit}"
    else:
        inputs["replaced_missing_input"] = missing
    formula = (
        f"{_fmt(quantity)} {unit} drafted by Basis from the room's photos: {what}; not verified; "
        f"expected error about {error[0]} % (measured on {measured_on(error[1])})"
    )
    note = "measured from ordinary room photos against objects of known size"
    extra_note = (f"Legacy note replaced: {spec.note}",) if key in ("cabinet", "countertop") else ()
    return Draft(
        label=key,
        quantity=quantity,
        unit=unit,
        formula=formula,
        inputs=inputs,
        assumptions=(note, *extra_note),
        record=record,
    )


# --------------------------------------------------------------------------- pricing rule (a)


def exposure_usd(record: Mapping[str, Any], total: Decimal | None) -> Decimal | None:
    """The dollars an unverified draft could move: its expected error times its priced total
    (EVAL_REPORT 110.4 chose it); None when the row is not priced."""
    error = _dec(record.get("expected_error_pct"))
    if total is None or error is None:
        return None
    return _q(abs(total) * error / 100)


def priced(record: Mapping[str, Any], total: Decimal | None, threshold: Decimal) -> dict[str, Any]:
    """The record with its exposure and whether it holds the report: a pending draft whose
    exposure is above ``threshold``. A row the cost table cannot price moves no dollars (its
    own ``unpriced`` blocker holds the report until it is priced, and the next pricing
    decides)."""
    exposure = exposure_usd(record, total)
    out = dict(record)
    out["exposure_usd"] = None if exposure is None else format(exposure, "f")
    out["verify_above_usd"] = format(threshold, "f")
    out["blocks"] = pending(out) and exposure is not None and exposure > threshold
    return out


def pending(record: Any) -> bool:
    """Whether a row's quantity still stands on a model's draft nobody verified."""
    return (
        isinstance(record, Mapping)
        and record.get("verified") is not True
        and record.get("replaced_by") is None
    )


def blocking_threshold(inputs: Any) -> Decimal | None:
    """The threshold an unverified draft's exposure was above when the row was priced, when a
    takeoff's inputs hold the report for it; None otherwise."""
    record = inputs.get(DRAFT) if isinstance(inputs, Mapping) else None
    if not pending(record) or not isinstance(record, Mapping) or record.get("blocks") is not True:
        return None
    threshold = _dec(record.get("verify_above_usd"))
    return Decimal(0) if threshold is None else threshold


def resolved(
    record: Mapping[str, Any], *, verified: bool, by: str, quantity: str
) -> dict[str, Any]:
    """The draft's record once the engineer acted: ``verified`` (the untouched draft marked
    verified), or replaced by an edit or a typed quantity (``replaced_by``); the model's own
    numbers stay as they were."""
    out = {
        k: v for k, v in record.items() if k not in ("blocks", "exposure_usd", "verify_above_usd")
    }
    if verified:
        out["verified"] = True
    else:
        out["replaced_by"] = by
        out["engineer_quantity"] = quantity
    return out


def blocker_message(count: int, threshold: Decimal) -> str:
    noun = "measurement" if count == 1 else "measurements"
    return (
        f"{count} {noun} drafted by Basis {'is' if count == 1 else 'are'} not verified and "
        f"could each move more than ${_fmt(threshold)} (its expected error times its price)"
    )


@dataclass(frozen=True, slots=True)
class Sweep:
    """One threshold of the sweep (EVAL_REPORT 110.4): the drafts it holds and their share."""

    threshold: Decimal
    held: int
    drafts: int
    held_usd: Decimal
    drafted_usd: Decimal
    exposure_held_usd: Decimal
    exposure_usd: Decimal
    extra: dict[str, Any] = field(default_factory=dict)


def sweep(
    rows: Sequence[tuple[Decimal | None, Decimal | None]], thresholds: Sequence[Decimal]
) -> list[Sweep]:
    """For each threshold: of the drafted rows ``(priced total, expected error %)``, how many
    it holds, the dollars they carry, and the share of the drafts' exposure it covers."""
    out = []
    exposures = [
        (total, None if total is None or err is None else _q(abs(total) * err / 100))
        for total, err in rows
    ]
    for t in thresholds:
        held = [(tot, e) for tot, e in exposures if e is not None and e > t]
        out.append(
            Sweep(
                threshold=t,
                held=len(held),
                drafts=len(rows),
                held_usd=sum((tot or Decimal(0) for tot, _ in held), Decimal(0)),
                drafted_usd=sum((tot or Decimal(0) for tot, _ in exposures), Decimal(0)),
                exposure_held_usd=sum((e or Decimal(0) for _, e in held), Decimal(0)),
                exposure_usd=sum((e or Decimal(0) for _, e in exposures), Decimal(0)),
            )
        )
    return out


__all__ = [
    "OVERHEAD_RULE_SAM3",
    "overhead_rule_for",
    "BLOCKER",
    "BLOCKER_FIX",
    "DRAFT",
    "DRAFT_UNVERIFIED",
    "EXTERIOR_ERROR_PCT",
    "INTERIOR_ERROR_PCT",
    "INTERIOR_ROOM_TYPES",
    "QUANTITY_SOURCE",
    "ROW_QUANTITY",
    "SETTINGS",
    "SHAPE_FLAG",
    "KEPT_LEFT_OUT_FLAG",
    "STORIES_FLAG",
    "STORIES_UNCHECKED",
    "UPPER_ROOF_FLAG",
    "StoriesCheck",
    "StoriesVerdict",
    "stories_verdict",
    "left_out_text",
    "rough_text",
    "upper_roof_text",
    "SHAPE_RULE",
    "SHAPE_UNCHECKED",
    "SHELL_DRAWN_BY",
    "BuildingWalls",
    "Draft",
    "RoomDraft",
    "ShapeCheck",
    "ShapeMeasures",
    "ShapeRule",
    "ShapeVerdict",
    "ShellSource",
    "SideRuler",
    "Sweep",
    "answer_quantities",
    "blocker_message",
    "blocking_threshold",
    "building_walls",
    "descends_from_draft",
    "draft_record",
    "draft_settings",
    "exposure_usd",
    "exterior_drafts",
    "lidar_captured",
    "pending",
    "priced",
    "resolved",
    "room_takeoff",
    "shape_measures",
    "shape_verdict",
    "shell_factor",
    "side_rulers",
    "sweep",
    "wall_ring_m",
]
