"""Outside quantities with no measurement wait for the engineer (EVAL_REPORT 169).

The founder's rule (Bryan, 2026-12-16): when the lidar is not available at an address, or its
draft is refused, Basis no longer falls back on formulas from the appraisal (the wall height as
9 ft a storey measured 17 to 32 % low, EVAL_REPORT 145.5); it falls back on nothing, "like a
normal tool where the engineers have to go and put things manually". With
``MEASURE_FORMULA_FALLBACK`` off (the default):

* the roof, siding, gutter and landscaping rows (:data:`CODES`) that no measurement sizes are
  written **unpriced** with ``input:<code>`` (:func:`waiting`): quantity 0 in the row's own
  unit, no formula quantity anywhere on the row, the reason the lidar gave none on it;
* the quantity is measured once for the property, so of several rows of a label the first
  waits and the others are measured with it (quantity 0, ``measured_with_asset``): one blocker
  per quantity, and the engineer measures it once;
* the result's ``blockers`` name it and the report is withheld until the engineer traces or
  types it at the assets review (an ``asset`` correction's ``measurement`` or ``quantity``),
  which prices the row like any measured quantity;
* every one of these rows says where its quantity came from (:func:`source_of`, written as
  ``measure_source`` and ``measure_source_text`` on the takeoff): a lidar draft, the engineer,
  or nothing yet.

What is not changed: a row a measurement sizes (a lidar draft, the engineer's), and every
formula that is not standing in for one of these outside measurements (the room areas shared
from the GLA, the wall area at an 8 ft ceiling, 240 SF a garage car, the building model:
EVAL_REPORT 169.1 lists each, kept for the founder to decide). Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final, Literal

from basis.domain import measure_drafts as md
from basis.domain.money_inputs import MISSING_INPUT, with_missing_input
from basis.domain.takeoffs import Method, Takeoff

# The takeoff label of each outside quantity a measuring source supplies, and the
# ``money_inputs.INPUTS`` code its row waits on when none did.
CODES: Final[dict[str, str]] = {
    "roof": "roof_area",
    "siding": "siding_area",
    "gutter": "gutter_length",
    "landscaping": "landscaping_area",
}
# Each label's unit and method: the units today's formulas and the lidar drafts write.
UNITS: Final[dict[str, tuple[str, Method]]] = {
    "roof": ("SF", "area"),
    "siding": ("SF", "area"),
    "gutter": ("LF", "perimeter"),
    "landscaping": ("SF", "area"),
}
WORDS: Final[dict[str, str]] = {
    "roof": "the roof",
    "siding": "the walls",
    "gutter": "the gutters",
    "landscaping": "the landscaped area",
}
# The takeoff inputs saying where a row's quantity came from.
SOURCE: Final = "measure_source"
SOURCE_TEXT: Final = "measure_source_text"
# Why a label has no measurement when nothing more specific is known.
NO_GATHER: Final = "no lidar was read for this study (no public records gather was asked for)"
NOTHING_MEASURES_IT: Final = "nothing in Basis measures it from the lidar"
NOT_ESTIMATED: Final = "Basis does not estimate it from the appraisal"

Kind = Literal["lidar_draft", "earth_draft", "engineer", "waiting", "with_row"]
# Who drew a draft, in the words a row carries (EVAL_REPORT 176: the aerial 3D surface's drafts
# where there is no lidar, ``basis.domain.earth_drafts``).
_DRAWN: Final[dict[str, tuple[Kind, str]]] = {
    md.SHELL_DRAWN_BY: ("lidar_draft", "the lidar"),
    "model:earth-surface@v1": ("earth_draft", "the aerial 3D surface"),
}


def code_for(label: str) -> str:
    """The missing-input code of ``label``'s quantity; ``KeyError`` for another label."""
    return CODES[label]


def is_waiting_code(code: object) -> bool:
    return isinstance(code, str) and code in CODES.values()


def waiting(label: str, count: int, why: str) -> Takeoff:
    """``label``'s row waiting for the engineer: quantity 0 in its own unit, the missing input
    named, ``why`` no measurement exists on it (``measure_source_text``). No formula quantity
    is computed or recorded."""
    unit, method = UNITS[label]
    base = Takeoff(
        component=label,
        quantity=Decimal("0.00"),
        unit=unit,
        formula="",
        inputs={
            "component": label,
            "count": count,
            "room_area_sf": None,
            SOURCE: "waiting",
            SOURCE_TEXT: waiting_text(label, why),
        },
        method=method,
    )
    return with_missing_input(base, CODES[label])


def waiting_text(label: str, why: str) -> str:
    return f"waiting for the engineer: no measurement of {WORDS[label]} ({why}); {NOT_ESTIMATED}"


def default_why(label: str, exterior_on: bool) -> str:
    """Why ``label`` has no measurement when the lidar gave no reason of its own: a study whose
    roof, siding and gutters were not drafted at all, and the lawn, which no source drafts."""
    if label == "landscaping":
        return NOTHING_MEASURES_IT
    return "no lidar draft" if exterior_on else NO_GATHER


def source_of(inputs: Mapping[str, Any]) -> tuple[Kind, str] | None:
    """``(kind, words)``: where one of these rows' quantity came from, read from its takeoff's
    final inputs (after the engineer's correction and the draft's record are on them); None for
    a row whose quantity came from somewhere this module does not name (a formula with
    ``MEASURE_FORMULA_FALLBACK`` on)."""
    record = inputs.get(md.DRAFT)
    drawn = record.get("drawn_by") if isinstance(record, Mapping) else None
    found = _DRAWN.get(drawn) if isinstance(drawn, str) else None
    with_row = inputs.get("measured_with_asset")
    if isinstance(with_row, str):
        return "with_row", f"measured once for the property: see asset {with_row}"
    if inputs.get("quantity_source") == "engineer":
        by = inputs.get("measured_by_engineer")
        where = f" ({by})" if isinstance(by, str) and by else ""
        if found and isinstance(record, Mapping) and record.get("verified") is True:
            return (
                found[0],
                f"drafted by Basis from {found[1]}, verified by the engineer{where}",
            )
        if found:
            short = "lidar" if found[0] == "lidar_draft" else "aerial surface"
            return "engineer", f"entered by the engineer in place of Basis's {short} draft{where}"
        return "engineer", f"no measurement: entered by the engineer{where}"
    if found and inputs.get("quantity_source") == md.QUANTITY_SOURCE:
        return found[0], f"drafted by Basis from {found[1]}, not verified"
    if is_waiting_code(inputs.get(MISSING_INPUT)):
        text = inputs.get(SOURCE_TEXT)
        return "waiting", text if isinstance(text, str) else "waiting for the engineer"
    return None


__all__ = [
    "CODES",
    "NO_GATHER",
    "NOTHING_MEASURES_IT",
    "NOT_ESTIMATED",
    "SOURCE",
    "SOURCE_TEXT",
    "UNITS",
    "Kind",
    "code_for",
    "default_why",
    "is_waiting_code",
    "source_of",
    "waiting",
    "waiting_text",
]
