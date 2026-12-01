"""One counted item, counted once: openings seen from both sides, equipment seen twice
(EVAL_REPORT 120).

Every photograph group ("room") counts what its photographs show, and a counted row is priced
on its count. Two things are then priced twice (measured on seven recorded runs of the client
property, 120.2):

* **An opening in the outside wall is seen from both sides.** A window is counted in the
  bedroom it lights and again on the photograph of the facade; the one garage door was a row
  in the garage and a row outside in seven runs of seven.
* **A piece of equipment outside is seen from two places.** The one air conditioner was a row
  in the group that photographs it and a row in the group that photographs the gas meter
  beside it, each at the full price of a condenser, in seven runs of seven.

The standard (120.1): a take-off identifies each property unit once (IRS Publication 5653
chapter 4 C.8) and is checked for duplication (chapter 5); openings are counted from the
schedule, and where there is none the exterior elevations are where they are counted, and
"exterior elevations ... are similar to photographs of the exterior" (the same guide's
description of construction drawings, p. 133). The engineer's schedule for the property
carries one line each for the windows, the doors and the overhead doors.

What ``COUNTED_ITEMS`` does with the rows :mod:`basis.domain.site_items` left alone (a row
the engineer linked or marked ``own_item`` is the engineer's; a renovation project's rows are
the project's):

``once`` (the default)
    **Openings** (:data:`OPENINGS`: windows, exterior doors, garage doors) with a row inside
    and a row outside are one item per property. The side whose rows count more is the side
    that is counted (outside on a tie: the elevations see every opening of a wall, an
    interior photograph only the rooms someone walked into); its row with the largest count
    carries the whole count, and every other row of the label is written at quantity 0 as
    "the same item, seen in another photograph", exactly as a second driveway row is, so
    every photograph keeps its link to the one line. The larger side is not a guess at the
    truth: the inside count is a floor (no two rooms share a window) and the outside sum is a
    ceiling where the views overlap, so the row says when it is a sum of several groups
    (:data:`SUMMED_REASON`) and the engineer corrects one quantity instead of nine.

    **Equipment** (:data:`EQUIPMENT`) with rows in several outside groups is only suggested
    to be one item (``site:SAME_ITEM_SUGGESTED``, the reason section 119 added): the rows may
    be one condenser seen twice or two condensers, and a row is a unit at a price of
    thousands. The engineer confirms with ``same_item_as`` or declines with ``own_item``.

``suggest``
    Nothing is folded. The rows of an opening on the side that is not counted are suggested
    to be the counted side's; equipment as above.

``per_group``
    Nothing: every row stands alone, as before this section.

An engineer's quantity is treated as section 119 treats it: a row carrying one is never
folded by Basis, the first such row of an opening carries the item (its quantity is the
property's count), and a second also counts. ``own_item: true`` takes a row out of the rule
altogether: it is counted on its own line, beside the property's count.

What this does not do (120.3): tell how far the outside views overlap. Thirteen windows in
the front group and eleven in the right-side group share the corner of the house, and no rule
on the rows can say by how much; reconciling every outside photograph in one call can, and
is measured there.

Pure: no I/O. :func:`extend` is used by ``process_assets`` and by ``evals.counted_items``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from basis.domain.site_items import Membership, Plan

Mode = Literal["per_group", "suggest", "once"]
MODES: Final[tuple[str, ...]] = ("per_group", "suggest", "once")
Side = Literal["inside", "outside"]

# Openings in the outside wall, by takeoff key: seen from inside and from outside alike.
OPENINGS: Final = frozenset({"window", "exterior_door", "garage_door"})
# Equipment that stands outside and that a property has one or two of, each row a unit.
EQUIPMENT: Final = frozenset(
    {"ac_condenser", "electrical_panel", "hvac_unit", "shed", "pool", "signage"}
)
# Room types whose photographs are taken outside (``basis.vision.schemas.RoomType``).
OUTSIDE_ROOMS: Final = frozenset({"exterior", "parking"})

RULE_OPENING: Final = "opening_counted_once"
# On the carrying row's ``takeoffs.inputs``: the two sides' counts and the one used.
COUNTED_INPUT: Final = "counted_once"
# ``takeoffs.inputs["quantity_source"]`` of the row that carries an opening's count.
QUANTITY_SOURCE: Final = "counted_once"
# The review reason of a carried count that is the sum of several photograph groups of the
# counted side, whose views may overlap (the catalogue's CHECK_COUNT_SUMMED_OVER_VIEWS).
SUMMED_REASON: Final = "site:COUNT_SUMMED_OVER_VIEWS"
# The room step's review reason ``outside_slices:<n>`` (the catalogue's
# CHECK_OUTSIDE_ROOM_IN_SLICES, EVAL_REPORT 121): a room photographed from outside had more
# photographs than one call takes, so it was read in ``n`` slices and each label's count is
# the largest slice's. Outside the slices are different walls, so the count may be low. It
# is written on the room, and on every counted row of the room at the assets review.
SLICES_REASON: Final = "outside_slices"


def slices_reason(calls: int) -> str:
    """The reason for an outside room read in ``calls`` slices."""
    return f"{SLICES_REASON}:{calls}"


def slices_in(room_review_reason: object) -> str | None:
    """The ``outside_slices:<n>`` part of a room's review reason (several reasons are joined
    with ``"; "``), or None."""
    if not isinstance(room_review_reason, str):
        return None
    for part in room_review_reason.split(";"):
        text = part.strip()
        if text.startswith(f"{SLICES_REASON}:"):
            return text
    return None


def side_of(room_type: str | None) -> Side | None:
    """The side of the wall a room's photographs are taken from; None for a row in no room
    or a room of no type (it is left alone)."""
    if not room_type:
        return None
    return "outside" if room_type in OUTSIDE_ROOMS else "inside"


@dataclass(frozen=True, slots=True)
class Row:
    """What the rule needs of a component row, in the order the rows would be processed."""

    id: uuid.UUID
    key: str  # the takeoff key of its label
    side: Side | None
    count: int | None  # the photographs' count (None: the row has none and is left alone)
    quantity: bool = False  # an engineer's quantity (typed or traced) stands on it
    # False for a row the engineer linked or marked its own, a renovation project's row and a
    # label the plan already sizes once per property: Basis's rule leaves it alone.
    free: bool = True


@dataclass(frozen=True, slots=True)
class Total:
    """An opening's count for the property, on the row that carries it."""

    key: str
    count: int
    counted_on: Side
    outside: int
    inside: int
    outside_rows: int
    inside_rows: int

    @property
    def summed(self) -> bool:
        """The count is a sum of several rows of the counted side (their views may overlap)."""
        return (self.outside_rows if self.counted_on == "outside" else self.inside_rows) > 1

    def record(self) -> dict[str, str | int]:
        """``takeoffs.inputs["counted_once"]``."""
        return {
            "rule": RULE_OPENING,
            "count": self.count,
            "counted_on": self.counted_on,
            "outside": self.outside,
            "inside": self.inside,
            "outside_rows": self.outside_rows,
            "inside_rows": self.inside_rows,
        }

    def formula(self) -> str:
        other: Side = "inside" if self.counted_on == "outside" else "outside"
        counted_rows = self.outside_rows if self.counted_on == "outside" else self.inside_rows
        other_rows = self.inside_rows if self.counted_on == "outside" else self.outside_rows
        return (
            f"counted once per property: {self.count} from {self.counted_on} "
            f"({_groups(counted_rows)}); the {getattr(self, other)} counted from {other} "
            f"({_groups(other_rows)}) are the same openings seen from the other side"
        )


def _groups(n: int) -> str:
    return f"{n} row{'' if n == 1 else 's'}"


@dataclass(frozen=True, slots=True)
class Counted:
    """Basis's rule on the counted rows: the rows that hold no quantity of their own
    (``followers``), the rows suggested to be another row's item (``suggested``) and the
    count each carrying row holds for the property (``totals``)."""

    followers: dict[uuid.UUID, Membership]
    suggested: dict[uuid.UUID, uuid.UUID]
    totals: dict[uuid.UUID, Total]


def _largest(rows: Sequence[Row]) -> Row:
    """The row with the largest count, the first of them in the rows' order."""
    best = rows[0]
    for row in rows[1:]:
        if (row.count or 0) > (best.count or 0):
            best = row
    return best


def _opening(key: str, rows: Sequence[Row], mode: Mode, out: Counted) -> None:
    """One opening label's rows (free, on a side, with a count or an engineer's quantity)."""
    if not {r.side for r in rows} >= {"inside", "outside"}:
        return  # seen from one side only: nothing is counted twice
    typed = [r for r in rows if r.quantity]
    counted = [r for r in rows if r.count is not None]
    outside = [r for r in counted if r.side == "outside"]
    inside = [r for r in counted if r.side == "inside"]
    total_out = sum(r.count or 0 for r in outside)
    total_in = sum(r.count or 0 for r in inside)
    on: Side = "outside" if total_out >= total_in else "inside"
    if mode == "suggest":
        side_rows = outside if on == "outside" else inside
        if not side_rows:
            return
        carrier = _largest(side_rows)
        for row in rows:
            if row.side != on and not row.quantity:
                out.suggested[row.id] = carrier.id
        return
    if typed:
        # The engineer's quantity is the item's (section 119's rule): the first row carrying
        # one carries the property's count, a second also counts, the rest are its item.
        carrier = typed[0]
    else:
        side_rows = outside if on == "outside" else inside
        if not side_rows:
            return
        carrier = _largest(side_rows)
        out.totals[carrier.id] = Total(
            key=key,
            count=max(total_out, total_in),
            counted_on=on,
            outside=total_out,
            inside=total_in,
            outside_rows=len(outside),
            inside_rows=len(inside),
        )
    for row in rows:
        if row.id != carrier.id and not row.quantity:
            out.followers[row.id] = Membership(carrier.id, "basis", RULE_OPENING)


def _equipment(rows: Sequence[Row], out: Counted) -> None:
    """One equipment label's rows in outside groups: every row after the first is suggested
    to be the first's item (the rows carrying an engineer's quantity first, then the largest
    count; a row carrying an engineer's quantity is never suggested)."""
    if len(rows) < 2:
        return
    ordered = sorted(rows, key=lambda r: not r.quantity)  # stable
    carrier = ordered[0] if ordered[0].quantity else _largest(ordered)
    for row in ordered:
        if row.id != carrier.id and not row.quantity:
            out.suggested[row.id] = carrier.id


def plan(rows: Iterable[Row], mode: Mode) -> Counted:
    """Basis's rule on the rows (module doc). ``rows`` in processing order."""
    out = Counted({}, {}, {})
    if mode == "per_group":
        return out
    openings: dict[str, list[Row]] = {}
    equipment: dict[str, list[Row]] = {}
    for row in rows:
        if not row.free or row.side is None or (row.count is None and not row.quantity):
            continue
        if row.key in OPENINGS:
            openings.setdefault(row.key, []).append(row)
        elif row.key in EQUIPMENT and row.side == "outside":
            equipment.setdefault(row.key, []).append(row)
    for key, group in openings.items():
        _opening(key, group, mode, out)
    for group in equipment.values():
        _equipment(group, out)
    return out


def extend(items: Plan, rows: Sequence[Row], mode: Mode) -> tuple[Plan, dict[uuid.UUID, Total]]:
    """``items`` (the engineer's links and the site rule, :func:`basis.domain.site_items.plan`)
    with this module's rule on the rows it left alone: the plan ``process_assets`` applies,
    and the count each carrying row holds. ``rows``: every row of the revision, in
    processing order. A row the engineer linked to a row this rule folds follows that row's
    carrier."""
    taken = set(items.followers) | set(items.suggested)
    made = plan([r for r in rows if r.id not in taken], mode)
    if not (made.followers or made.suggested):
        return items, {}
    followers = dict(made.followers)
    for row_id, member in items.followers.items():
        through = made.followers.get(member.host)
        followers[row_id] = (
            member if through is None else Membership(through.host, member.by, member.rule)
        )
    carried: dict[uuid.UUID, list[uuid.UUID]] = {}
    for row in rows:
        folded = followers.get(row.id)
        if folded is not None:
            carried.setdefault(folded.host, []).append(row.id)
    return (
        Plan(
            followers,
            {**items.suggested, **made.suggested},
            {k: tuple(v) for k, v in carried.items()},
        ),
        made.totals,
    )


__all__ = [
    "COUNTED_INPUT",
    "EQUIPMENT",
    "MODES",
    "OPENINGS",
    "OUTSIDE_ROOMS",
    "QUANTITY_SOURCE",
    "RULE_OPENING",
    "SLICES_REASON",
    "SUMMED_REASON",
    "Counted",
    "Membership",
    "Mode",
    "Row",
    "Side",
    "Total",
    "extend",
    "plan",
    "side_of",
    "slices_in",
    "slices_reason",
]
