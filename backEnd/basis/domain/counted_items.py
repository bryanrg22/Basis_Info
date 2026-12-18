"""One counted item, counted once: openings seen from both sides, equipment seen twice
(EVAL_REPORT 123).

Every photograph group ("room") counts what its photographs show, and a counted row is priced
on its count. Two things are then priced twice (measured on seven recorded runs of the client
property, 123.2):

* **An opening in the outside wall is seen from both sides.** A window is counted in the
  bedroom it lights and again on the photograph of the facade; the one garage door was a row
  in the garage and a row outside in seven runs of seven.
* **A piece of equipment outside is seen from two places.** The one air conditioner was a row
  in the group that photographs it and a row in the group that photographs the gas meter
  beside it, each at the full price of a condenser, in seven runs of seven.

The standard (123.1): a take-off identifies each property unit once (IRS Publication 5653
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
    interior photograph only the rooms someone walked into). One row carries that count
    (below), and every other row of the label nobody decided anything about is written at
    quantity 0 as "the same item, seen in another photograph", exactly as a second driveway
    row is, so every photograph keeps its link to the one line; each fold is flagged on both
    rows (``site:SAME_ITEM_FOLDED``, ``site:SAME_ITEM_CARRIER`` with the two sides' counts).
    The larger side is not a guess at the truth: the inside count is a floor (no two rooms
    share a window) and the outside sum is a ceiling where the views overlap, so the row says
    when it is a sum of several groups (:data:`SUMMED_REASON`) and the engineer corrects one
    quantity instead of nine.

    **Equipment** (:data:`EQUIPMENT`) with rows in several outside groups is only suggested
    to be one item (``site:SAME_ITEM_SUGGESTED``, the reason section 119 added): the rows may
    be one condenser seen twice or two condensers, and a row is a unit at a price of
    thousands. The engineer confirms with ``same_item_as`` or declines with ``own_item``. A
    ``mechanical`` group (the vocabulary's furnace room, "including outdoor equipment such as
    a condenser") counts as a place a unit may be seen again only for what stands outside
    only (:data:`OUTDOOR_ONLY`): a panel or a furnace there is the furnace room's.

``suggest``
    Nothing is folded. The rows of an opening on the side that is not counted are suggested
    to be the counted side's; equipment as above.

``per_group``
    Nothing: every row stands alone, as before this section.

**Sides** (:func:`side_of`). ``exterior`` and ``parking`` are outside; ``other`` (what any
unknown type becomes), ``ambiguous`` and ``mechanical`` say nothing of the side, and an
opening's row in such a group is in neither sum and is suggested to be the counted opening's
(a furnace room's window is very likely one of those counted outside); every other type is a
room indoors.

**Which row carries an opening's count** does not move between revisions. It is the row
that carried in the revision these rows descend from (:attr:`Row.carried`, read from its own
``counted_once`` record through ``line_annotations.source_revision``); only when there is
none is it the row of the counted side, no engineer having decided anything about it, with
the largest count, the first of equals in the rows' order (the carry order of EVAL_REPORT
118, which puts an engineer-decided row and the previous carrier first and is otherwise the
same in every revision); else the first such row of the other side. A row an engineer
decided anything about is never elected: its number would be reread as the line's.

**What an engineer sets** (found in review before merge, 123.7). The first version of this
rule wrote a unit price, a class, an age or a removal on a row that did not carry at 0
without a word, and made a count typed on a room's row the property's count (ten windows
became the bedroom's two). Now:

* **On the carrying row, it is about the line.** A quantity typed there is what the row is
  priced at, in place of Basis's count; the photographs' two counts stay in its record, and
  it is flagged when the opening then counts fewer than the other side's photographs alone
  show (:data:`BELOW_REASON`). A class, a price, an age, a removal or a material there is the
  whole line's.
* **Any other row an engineer decided anything about stands apart** (:attr:`Row.engineer`, the
  same test as the carry order's and section 119's: a quantity, a class or other standing
  correction, a unit price, an age, a removal, its material). It is priced on its own count,
  the photographs' or the engineer's number exactly as typed, with its own price and class,
  on its own schedule line. Its count still feeds its side's sum, the larger side still
  decides the property's count, and the carrying row holds the rest: the property's count
  less the rows apart, never below 0. That subtraction takes the row's openings to be among
  the ones the counted side shows; it is the rule's premise, not a measurement, so the
  carrying row's formula says it in words and both rows are flagged, each naming the other
  (:data:`ROW_APART_REASON`). A number an engineer typed is always exactly what its row is
  priced at, and nothing an engineer set is written at 0 or multiplied by a count they did
  not look at. When the rows apart count more than the property's count, nothing of theirs
  is changed and each is flagged (:data:`OVER_REASON`). When the rows apart hold the whole
  count, a carrying row nobody decided anything about is folded into the largest of them (no
  line of 0 prints; it keeps its record and carries again when the decision is taken off).
* **A quantity that is not a count** (square feet, a traced shape, half a unit) cannot be
  taken out of a count: the row is priced as measured, is in neither sum, and both it and the
  carrying row say so (:data:`NOT_SUBTRACTED_REASON`).
* A folded row that reads another material or class than the carrying row (the same window
  read as wood from inside, vinyl from outside) is said on both rows (:data:`DIFFERS_REASON`):
  the opening is priced and classed as the carrying row reads it.

**Why this differs from the carry of a shared quantity** (EVAL_REPORT 118, ``process_assets``
carry order; section 119's site items). A roof, a driveway, a fence is one thing seen twice:
a decision about any row of it (a class, a price, a material) is a decision about the whole
thing, so that row takes the carry and its decision is the line's. A window line is a count
of many things: a decision about one room's row is about that room's windows (the bedroom's
sashes were replaced, the bedroom's two were quoted), and making that row carry would put
its price, age or removal on every window of the property, or read its two as the
property's ten. So under this rule the decided row keeps its own windows and the carrying
row the others. Labels under this rule: :data:`OPENINGS`. Under the carry of a shared
quantity: every label measured once per property or room (roof, siding, gutters,
landscaping, a room's floor and walls). Under section 119: its site labels (driveway, parking
lot, sidewalk, fence, patio, pad, deck, porch, retaining wall). The cost of this choice: an
engineer who prices one room's window row meaning every window gets two lines, that room's
at their price and the rest at the table's, and corrects it on the carrying row; the other
rule's cost is a price or an age put on windows the engineer did not look at.

``own_item: true`` takes a row out of the rule altogether: it is counted on its own line,
beside the property's count, and is not taken out of the carrying row's. A row the engineer
linked with ``same_item_as`` to a row on the other side of the wall still counts on its side
(the link says which line it is on, not that its room has no window); linked to a row on its
own side, it says the two views overlap and its count is the other's.

What this does not do (123.3): tell how far the outside views overlap. Thirteen windows in
the front group and eleven in the right-side group share the corner of the house, and no rule
on the rows can say by how much (a fix is measured in section 121, not merged).

Pure: no I/O. :func:`extend` is used by ``process_assets`` and by ``evals.counted_items``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final, Literal

from basis.domain.opening_sides import BySide, SideCount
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
# Room types that say nothing of the side: ``other`` is what any unknown type becomes
# (``normalize_room_type``) and ``ambiguous`` is a group the room step could not place, so
# either may be a facade; ``mechanical`` is a furnace room or the equipment outside (the
# vocabulary's own words: "including outdoor equipment such as a condenser"). A row of an
# opening in such a group is left alone: summed into "inside" it would make the inside count
# something other than the floor the rule says it is (found in review, EVAL_REPORT 123.7).
NO_SIDE_ROOMS: Final = frozenset({"other", "ambiguous", "mechanical"})
# Equipment that only ever stands outside. A ``mechanical`` group that shows one is the
# equipment outside (a condenser photographed with the gas meter), so it is a place another
# outside group's unit may be seen again. A panel or a heating unit in a ``mechanical`` group
# is the furnace room's: never suggested to be the box on the outside wall.
OUTDOOR_ONLY: Final = frozenset({"ac_condenser", "shed", "pool", "signage"})

RULE_OPENING: Final = "opening_counted_once"
# On the carrying row's ``takeoffs.inputs``: the two sides' counts and the one used.
COUNTED_INPUT: Final = "counted_once"
# ``takeoffs.inputs["quantity_source"]`` of the row that carries an opening's count.
QUANTITY_SOURCE: Final = "counted_once"
# The review reason of a carried count that is the sum of several photograph groups of the
# counted side, whose views may overlap (the catalogue's CHECK_COUNT_SUMMED_OVER_VIEWS).
SUMMED_REASON: Final = "site:COUNT_SUMMED_OVER_VIEWS"
# An engineer's count for the property below what the other side's photographs alone show
# (the catalogue's CHECK_COUNT_BELOW_OTHER_SIDE), and rows the engineer decided that together
# count more than the property's count (CHECK_ROWS_COUNT_OVER_PROPERTY).
BELOW_REASON: Final = "site:COUNT_BELOW_OTHER_SIDE"
OVER_REASON: Final = "site:ROWS_COUNT_OVER_PROPERTY"
# A row of an opening whose engineer's quantity is not a count (square feet, a traced shape):
# it cannot be taken out of the property's count, so the openings it measures may be counted
# again on the carrying row. Said on both rows (CHECK_COUNT_NOT_SUBTRACTED).
NOT_SUBTRACTED_REASON: Final = "site:COUNT_NOT_SUBTRACTED"
# A row of an opening standing apart from the carrying row, and the carrying row it was taken
# out of: each names the other's photo group (CHECK_COUNT_ROW_APART). The subtraction across
# the wall is the rule's premise, so it is never silent.
ROW_APART_REASON: Final = "site:COUNT_ROW_APART"
# A folded row of an opening whose material or class is not the carrying row's, which the
# opening is priced on: said on both rows (CHECK_FOLDED_ROW_DIFFERS); the folded row's
# ``takeoffs.inputs["folded_row_differs"]`` says what differs.
DIFFERS_REASON: Final = "site:FOLDED_ROW_DIFFERS"
DIFFERS_INPUT: Final = "folded_row_differs"
# The room step's review reason ``outside_slices:<n>`` (the catalogue's
# CHECK_OUTSIDE_ROOM_IN_SLICES, EVAL_REPORT 121): a room photographed from outside had more
# photographs than one call takes, so it was read in ``n`` slices and each label's count is
# the largest slice's. Outside the slices are different walls, so the count may be low. It
# is written on the room, and at the assets review on every counted row of the room that
# holds a count of its own and on the row that carries the count of an opening any of whose
# rows came from such a room (``process_assets._slices``).
SLICES_REASON: Final = "outside_slices"
# ``takeoffs.inputs["outside_slices"]`` on a row whose count rests on such a room: the rows of
# it that were read in slices, with their photo group and side, the reasons, and
# ``answered_by`` "engineer" once an engineer's count stands on the row (the reason then goes;
# the record stays).
SLICES_INPUT: Final = "outside_slices"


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
    """The side of the wall a room's photographs are taken from; None for a row in no room,
    a room of no type or a type that does not say (:data:`NO_SIDE_ROOMS`): it is left alone."""
    if not room_type or room_type in NO_SIDE_ROOMS:
        return None
    return "outside" if room_type in OUTSIDE_ROOMS else "inside"


def equipment_place(room_type: str | None, key: str) -> bool:
    """Whether a row of equipment ``key`` in a room of this type may be the unit another
    outside group shows: an outside group, or a ``mechanical`` group for equipment that only
    stands outside (:data:`OUTDOOR_ONLY`)."""
    if not room_type:
        return False
    return room_type in OUTSIDE_ROOMS or (room_type == "mechanical" and key in OUTDOOR_ONLY)


@dataclass(frozen=True, slots=True)
class Row:
    """What the rule needs of a component row, in the order the rows would be processed."""

    id: uuid.UUID
    key: str  # the takeoff key of its label
    side: Side | None
    count: int | None  # the photographs' count (None: the row has none)
    # An engineer's quantity standing on the row, as a count of the row's unit (None: none).
    # A quantity in another unit or a traced measurement is not a count: the caller passes
    # such a row as not ``free``.
    quantity: int | None = None
    # An engineer decided something about the row's asset: a quantity, a class, a unit price,
    # an age, a removal or its material (``process_assets._engineers``).
    engineer: bool = False
    # What the engineer decided, in words for the record ("quantity", "unit price", "class",
    # "age", "removal", "material"); empty when ``engineer`` is False.
    why: tuple[str, ...] = ()
    # The row carried this opening's count in the revision these rows descend from.
    carried: bool = False
    # The engineer linked the row to a row of the same opening on the other side of the wall
    # (``same_item_as``): it holds no quantity and is no row of this rule's, but its count is
    # what its side's photographs show, so it stays in its side's sum (:func:`extend`).
    linked: bool = False
    # Outside equipment only: the row's group is a place such a unit may be photographed
    # (:func:`equipment_place`). None: its ``side`` says (outside).
    outdoors: bool | None = None
    # The row's group has a type that does not say its side (:data:`NO_SIDE_ROOMS`; ``side``
    # is None). A row in no room or a room of no type is not this.
    no_side: bool = False
    # An engineer's quantity stands on the row that is not a count of its unit (square feet
    # of glass, a traced shape, half a unit): the row is priced as measured and is out of
    # both sides' sums, and that is said on it and on the carrying row.
    measured: bool = False
    # False for a row the engineer linked or marked its own, a renovation project's row and a
    # label the plan already sizes once per property: Basis's rule leaves it alone.
    free: bool = True

    @property
    def own(self) -> int | None:
        """What the row counts on its own: the engineer's number, else the photographs'."""
        return self.quantity if self.quantity is not None else self.count


@dataclass(frozen=True, slots=True)
class Apart:
    """A row an engineer decided, standing apart from the carrying row with its own count."""

    id: uuid.UUID
    count: int
    by: Literal["engineer", "photographs"]  # whose number the count is
    why: tuple[str, ...] = ()  # what the engineer decided on it


@dataclass(frozen=True, slots=True)
class Total:
    """An opening's count for the property, on the row that carries it."""

    key: str
    count: int  # the property's count: the side that counts more
    counted_on: Side
    outside: int
    inside: int
    outside_rows: int
    inside_rows: int
    # The rows standing apart, and what is left for the carrying row (``count`` less theirs,
    # never below 0).
    apart: tuple[Apart, ...] = ()
    # The engineer's quantity on the carrying row: what it is priced at, in place of the rest.
    engineer_count: int | None = None
    # What the photographs alone count on each side (``outside`` and ``inside`` hold an
    # engineer's number where one is typed on a row that does not carry). None: the same.
    seen_outside: int | None = None
    seen_inside: int | None = None
    # Rows whose engineer's quantity is not a count: priced as measured, not taken out of
    # this row's count (they cannot be), so their openings may be counted here again.
    not_subtracted: tuple[uuid.UUID, ...] = ()
    # The row apart this row is folded into when it holds none of the count (no engineer's
    # count on it): its photographs are of that row's line (found in review, 123.7).
    folded_into: uuid.UUID | None = None
    # ``COUNTED_SIDES=max`` (EVAL_REPORT 191): the outside count by side, the largest count of
    # any one photo of each side, in place of the outside rows' sum; or why the rule stood
    # aside for this label (the outside rows' sum is then the outside count, as before).
    by_side: SideCount | None = None
    by_side_aside: str | None = None

    @property
    def rest(self) -> int:
        return max(self.count - sum(a.count for a in self.apart), 0)

    @property
    def carried(self) -> int:
        """What the carrying row is priced at."""
        return self.rest if self.engineer_count is None else self.engineer_count

    @property
    def line(self) -> int:
        """The opening's count on the schedule: the carrying row's and the rows apart."""
        return self.carried + sum(a.count for a in self.apart)

    @property
    def summed(self) -> bool:
        """Basis's count is a sum of several rows of the counted side (their views may
        overlap). Not said of an engineer's count."""
        if self.by_side is not None and self.counted_on == "outside":
            # Counted by side: one count per side, not a sum of overlapping groups.
            return False
        rows = self.outside_rows if self.counted_on == "outside" else self.inside_rows
        return self.engineer_count is None and rows > 1

    @property
    def below(self) -> bool:
        """The engineer's count leaves the opening (this row and the rows apart) with fewer
        than the photographs of the side that counts fewer show."""
        outside = self.outside if self.seen_outside is None else self.seen_outside
        inside = self.inside if self.seen_inside is None else self.seen_inside
        return self.engineer_count is not None and self.line < min(outside, inside)

    @property
    def over(self) -> bool:
        """The rows apart count more than the property's count."""
        return sum(a.count for a in self.apart) > self.count

    def record(self) -> dict[str, Any]:
        """``takeoffs.inputs["counted_once"]``."""
        out: dict[str, Any] = {
            "rule": RULE_OPENING,
            "count": self.count,
            "counted_on": self.counted_on,
            "outside": self.outside,
            "inside": self.inside,
            "outside_rows": self.outside_rows,
            "inside_rows": self.inside_rows,
        }
        if self.apart:
            out["carried"] = self.carried
            out["apart"] = [
                {"component": str(a.id), "count": a.count, "by": a.by, "why": list(a.why)}
                for a in self.apart
            ]
        if self.engineer_count is not None:
            out["engineer_count"] = self.engineer_count
        if self.folded_into is not None:
            out["folded_into"] = str(self.folded_into)
        if self.not_subtracted:
            out["not_subtracted"] = [
                {"component": str(row), "why": "the engineer's quantity is not a count"}
                for row in self.not_subtracted
            ]
        if self.seen_outside is not None or self.seen_inside is not None:
            out["photographs"] = {
                "outside": self.outside if self.seen_outside is None else self.seen_outside,
                "inside": self.inside if self.seen_inside is None else self.seen_inside,
            }
        if self.by_side is not None:
            out["by_side"] = self.by_side.record()
        elif self.by_side_aside is not None:
            out["by_side"] = {"stood_aside": self.by_side_aside}
        return out

    def formula(self, where: Mapping[uuid.UUID, str] | None = None) -> str:
        """The carrying row's formula. ``where``: each row apart in words (its photo group)."""
        other: Side = "inside" if self.counted_on == "outside" else "outside"
        counted_rows = self.outside_rows if self.counted_on == "outside" else self.inside_rows
        other_rows = self.inside_rows if self.counted_on == "outside" else self.outside_rows
        if self.by_side is not None:
            outside = f"{self.outside} from outside, {self.by_side.words()}"
            if self.inside_rows == 0:
                said = (
                    f"counted once per property: {outside}; every outside row "
                    f"({_groups(self.outside_rows)}) is a view of those sides"
                )
            elif self.counted_on == "outside":
                said = (
                    f"counted once per property: {outside}; the {self.inside} counted from "
                    f"inside ({_groups(self.inside_rows)}) are the same openings seen from the "
                    "other side"
                )
            else:
                said = (
                    f"counted once per property: {self.count} from inside "
                    f"({_groups(self.inside_rows)}); the {outside}, are the same openings "
                    "seen from the other side"
                )
        else:
            said = (
                f"counted once per property: {self.count} from {self.counted_on} "
                f"({_groups(counted_rows)}); the {getattr(self, other)} counted from {other} "
                f"({_groups(other_rows)}) are the same openings seen from the other side"
            )
        if self.apart:
            names = where or {}
            one = len(self.apart) == 1
            rows = ", ".join(
                f"{a.count} on the row in {names.get(a.id, 'another photo group')}"
                f"{' (' + ', '.join(a.why) + ')' if a.why else ''}"
                for a in self.apart
            )
            # The subtraction is the rule's premise, not a measurement: said in words.
            said += (
                f"; less {rows}, which the engineer set and which stand{'s' if one else ''} "
                f"on {'its' if one else 'their'} own line{'' if one else 's'}, taken to be "
                f"among the {self.count}"
            )
            if self.engineer_count is None:
                said += f": this row holds the other {self.rest}"
        if self.engineer_count is not None:
            said += f"; this row is priced at the engineer's count, {self.engineer_count}"
        if self.not_subtracted:
            names = where or {}
            rows = ", ".join(
                f"the row in {names.get(row, 'another photo group')}" for row in self.not_subtracted
            )
            said += (
                f"; {rows} hold{'s' if len(self.not_subtracted) == 1 else ''} an engineer's "
                "quantity that is not a count, so nothing was taken out for "
                f"{'it' if len(self.not_subtracted) == 1 else 'them'} and the openings "
                "measured there may be counted here again"
            )
        return said


def _groups(n: int) -> str:
    return f"{n} row{'' if n == 1 else 's'}"


@dataclass(frozen=True, slots=True)
class Counted:
    """Basis's rule on the counted rows: the rows that hold no quantity of their own
    (``followers``), the rows suggested to be another row's item (``suggested``), the count
    each carrying row holds for the property (``totals``) and the rows an engineer decided
    that together count more than the property (``over``)."""

    followers: dict[uuid.UUID, Membership]
    suggested: dict[uuid.UUID, uuid.UUID]
    totals: dict[uuid.UUID, Total]
    over: set[uuid.UUID] = field(default_factory=set)
    # What each row of an opening under the rule is priced at (the carrying row, the rows
    # apart): what anything that counts the property's openings reads (the lockset per
    # exterior door, EVAL_REPORT 123.7), in place of the row's own photograph count.
    counts: dict[uuid.UUID, int] = field(default_factory=dict)
    # Rows whose engineer's quantity is not a count, by the carrying row whose count they
    # were not taken out of (:data:`NOT_SUBTRACTED_REASON` on both).
    not_subtracted: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    # ``COUNTED_SIDES=max``: why the side rule stood aside, by opening label (EVAL_REPORT 191).
    sides_aside: dict[str, str] = field(default_factory=dict)


def _largest(rows: Sequence[Row]) -> Row:
    """The row with the largest count, the first of them in the rows' order."""
    best = rows[0]
    for row in rows[1:]:
        if (row.count or 0) > (best.count or 0):
            best = row
    return best


def _carrier(rows: Sequence[Row], on: Side) -> Row | None:
    """The row elected to carry an opening's count when no row carried it before (the caller
    keeps that one): the row of the counted side no engineer decided anything about with the
    largest count; else the first such row of the other side. A row an engineer decided is
    never elected (its number would be reread as the line's): None when every row is."""
    undecided = [r for r in rows if not r.engineer and r.count is not None]
    counted = [r for r in undecided if r.side == on]
    if counted:
        return _largest(counted)
    return undecided[0] if undecided else None


def _opening(
    key: str,
    every: Sequence[Row],
    mode: Mode,
    out: Counted,
    loose: Sequence[Row] = (),
    measured: Sequence[Row] = (),
    side: SideCount | None = None,
    aside: str | None = None,
) -> None:
    """One opening label's rows (on a side, with a count or an engineer's quantity): the
    rule's own rows and the rows the engineer linked across the wall, which only count.
    ``loose``: the label's rows in groups whose type does not say their side, suggested to
    be the counted opening's. ``measured``: its rows holding an engineer's quantity that is
    not a count, named on the carrying row. ``side`` (``COUNTED_SIDES=max``): the outside
    count by side, which replaces the outside rows' sum; with it, outside rows alone are one
    opening too (several outside groups are views of the sides counted). ``aside``: why the
    side rule stood aside for this label, said in the record."""
    sides = {r.side for r in every}
    if side is not None and "outside" in sides:
        pass  # counted by side: the outside rows are views of the sides counted
    elif not sides >= {"inside", "outside"}:
        return  # seen from one side only: nothing is counted twice
    rows = [r for r in every if not r.linked]
    # The carrying row's own count is the photographs' whatever is typed on it (what is typed
    # there is the line's); every other row counts what the engineer typed on it.
    before = next((r for r in rows if r.carried), None)

    def own(row: Row) -> int | None:
        return row.count if before is not None and row.id == before.id else row.own

    outside = [r for r in every if r.side == "outside" and own(r) is not None]
    inside = [r for r in every if r.side == "inside" and own(r) is not None]
    total_out = sum(own(r) or 0 for r in outside)
    total_in = sum(own(r) or 0 for r in inside)
    seen_out = sum(r.count or 0 for r in outside)
    seen_in = sum(r.count or 0 for r in inside)
    if side is not None:
        # The side rule applies only where no outside row holds anything an engineer set
        # (:func:`plan`), so what the photographs show from outside is the sides' count.
        total_out = seen_out = side.count
    on: Side = "outside" if total_out >= total_in else "inside"
    if mode == "suggest":
        side_rows = [r for r in rows if r.side == on and r.count is not None]
        if not side_rows:
            return
        named = _largest(side_rows)
        for row in [*rows, *loose]:
            if row.side != on and not row.engineer:
                out.suggested[row.id] = named.id
        return
    carrier = before if before is not None else _carrier(rows, on)
    apart = tuple(
        Apart(r.id, r.own or 0, "engineer" if r.quantity is not None else "photographs", r.why)
        for r in rows
        if r.engineer and (carrier is None or r.id != carrier.id) and r.own is not None
    )
    out.counts.update({a.id: a.count for a in apart})
    count = max(total_out, total_in)
    if carrier is None:
        # An engineer decided every row: each stands as it is, and together they count the
        # openings from both sides (never fewer than the larger side: nothing is lost).
        out.over.update(a.id for a in apart)
        return
    differs = (seen_out, seen_in) != (total_out, total_in)
    total = Total(
        key=key,
        count=count,
        counted_on=on,
        outside=total_out,
        inside=total_in,
        outside_rows=len(outside),
        inside_rows=len(inside),
        apart=apart,
        engineer_count=carrier.quantity,
        seen_outside=seen_out if differs else None,
        seen_inside=seen_in if differs else None,
        not_subtracted=tuple(r.id for r in measured),
        by_side=side,
        by_side_aside=aside,
    )
    out.not_subtracted.update({r.id: carrier.id for r in measured})
    # A row in a group that does not say its side is very likely one of the openings counted
    # here (the furnace room's window): said, never folded.
    host = carrier.id
    if total.carried == 0 and not carrier.engineer and apart:
        # The rows apart hold the whole count: a line of 0 would print. The carrying row,
        # which nobody decided anything about, is folded into the row apart with the largest
        # count (the first of equals) like the opening's other rows, and keeps its record, so
        # it carries again in the next revision when the engineer's decision is taken off
        # (found in review, 123.7). A carrying row an engineer decided stands, at 0, flagged:
        # folding it would set aside what they set.
        largest = max(apart, key=lambda a: a.count)
        host = largest.id
        total = replace(total, folded_into=host)
        out.followers[carrier.id] = Membership(host, "basis", RULE_OPENING)
    out.suggested.update({r.id: host for r in loose if not r.engineer})
    out.totals[carrier.id] = total
    out.counts[carrier.id] = total.carried
    if total.over:
        out.over.update(a.id for a in apart)
        out.over.add(carrier.id)
    for row in rows:
        if row.id != carrier.id and not row.engineer:
            out.followers[row.id] = Membership(host, "basis", RULE_OPENING)


def _equipment(rows: Sequence[Row], out: Counted) -> None:
    """One equipment label's rows in outside groups: every other row is suggested to be one
    row's item. The row named is a row an engineer decided something about, else the row with
    the largest count; a row an engineer decided is never suggested."""
    if len(rows) < 2:
        return
    ordered = sorted(rows, key=lambda r: not r.engineer)  # stable
    carrier = ordered[0] if ordered[0].engineer else _largest(ordered)
    for row in ordered:
        if row.id != carrier.id and not row.engineer:
            out.suggested[row.id] = carrier.id


def _side_aside(group: Sequence[Row], measured: Sequence[Row]) -> str | None:
    """Why the side rule stands aside for one opening label's rows: an outside row holds
    something an engineer set (a quantity, a class, a price, an age, a removal, a material,
    a link), which today's rule already weighs row by row; None when it applies."""
    for row in [*group, *measured]:
        if row.side == "outside" and (row.engineer or row.linked or row.measured):
            return "an engineer decided something about an outside row of this label"
    return None


def plan(rows: Iterable[Row], mode: Mode, by_side: BySide | None = None) -> Counted:
    """Basis's rule on the rows (module doc). ``rows`` in processing order. ``by_side``
    (``COUNTED_SIDES=max``, EVAL_REPORT 191): the outside count of each opening label by
    side, used in place of the outside rows' sum wherever no outside row of the label holds
    anything an engineer set."""
    out = Counted({}, {}, {}, set())
    if mode == "per_group":
        return out
    openings: dict[str, list[Row]] = {}
    loose: dict[str, list[Row]] = {}
    measured: dict[str, list[Row]] = {}
    equipment: dict[str, list[Row]] = {}
    for row in rows:
        if not row.free:
            continue
        if row.key in OPENINGS and row.measured:
            if not row.linked and (row.side is not None or row.no_side):
                measured.setdefault(row.key, []).append(row)
            continue
        if row.own is None:
            continue
        if row.key in OPENINGS:
            if row.side is not None:
                openings.setdefault(row.key, []).append(row)
            elif row.no_side and not row.linked:
                loose.setdefault(row.key, []).append(row)
        elif row.key in EQUIPMENT and not row.linked:
            outdoors = row.side == "outside" if row.outdoors is None else row.outdoors
            if outdoors:
                equipment.setdefault(row.key, []).append(row)
    for key, group in openings.items():
        if any(not r.linked for r in group):
            side: SideCount | None = None
            aside: str | None = None
            if by_side is not None and mode == "once":
                aside = by_side.stood_aside(key) or _side_aside(group, measured.get(key, ()))
                side = None if aside is not None else by_side.counts.get(key)
                if side is not None and side.count == 0 and side.untied == ():
                    # The photos of the sides show none where the groups' rows count some:
                    # two readings disagree, and 0 is not put in place of a count.
                    seen = sum(r.count or 0 for r in group if r.side == "outside")
                    if seen > 0:
                        side = None
                        aside = (
                            f"the photos of the sides show none; the outside groups count {seen}"
                        )
                if aside is not None:
                    out.sides_aside[key] = aside
            _opening(key, group, mode, out, loose.get(key, ()), measured.get(key, ()), side, aside)
    for group in equipment.values():
        _equipment(group, out)
    return out


def extend(
    items: Plan, rows: Sequence[Row], mode: Mode, by_side: BySide | None = None
) -> tuple[Plan, Counted]:
    """``items`` (the engineer's links and the site rule, :func:`basis.domain.site_items.plan`)
    with this module's rule on the rows it left alone: the plan ``process_assets`` applies,
    and what the rule made (the count each carrying row holds, the rows to flag). ``rows``:
    every row of the revision, in processing order. A row the engineer linked to a row this
    rule folds follows that row's carrier."""
    by_id = {r.id: r for r in rows}
    taken = set(items.followers) | set(items.suggested)
    mine: list[Row] = []
    for row in rows:
        member = items.followers.get(row.id)
        host = by_id.get(member.host) if member is not None else None
        if (
            member is not None
            and member.by == "engineer"
            and host is not None
            and row.key in OPENINGS
            and host.key == row.key
            and None not in (row.side, host.side)
            and host.side != row.side
        ):
            # The engineer linked it to a row across the wall: what the rule itself takes an
            # inside and an outside row to be. Its count is still what its side shows. (A
            # link between two rows of one side says their views overlap: that row's count
            # is the other's, and it stays out.)
            mine.append(replace(row, linked=True, free=True))
        elif row.id not in taken:
            mine.append(row)
    made = plan(mine, mode, by_side)
    if not (made.followers or made.suggested):
        return items, made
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
        made,
    )


__all__ = [
    "BELOW_REASON",
    "COUNTED_INPUT",
    "DIFFERS_INPUT",
    "DIFFERS_REASON",
    "EQUIPMENT",
    "MODES",
    "NOT_SUBTRACTED_REASON",
    "NO_SIDE_ROOMS",
    "OPENINGS",
    "OUTDOOR_ONLY",
    "OUTSIDE_ROOMS",
    "OVER_REASON",
    "QUANTITY_SOURCE",
    "ROW_APART_REASON",
    "RULE_OPENING",
    "SLICES_INPUT",
    "SLICES_REASON",
    "SUMMED_REASON",
    "Apart",
    "Counted",
    "Membership",
    "Mode",
    "Row",
    "Side",
    "Total",
    "equipment_place",
    "extend",
    "plan",
    "side_of",
    "slices_in",
    "slices_reason",
]
