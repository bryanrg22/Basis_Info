"""One site item, one row: which rows of a revision are the same item (EVAL_REPORT 119).

A photograph group ("room") that shows the driveway gets a driveway row. A driveway is seen
from the street, from the front of the house, from its side and from the parking area, so one
driveway became four rows (live run 8; four to seven over seven runs of the same property),
each waiting for the same measurement. The engineer measured one and removed the others, and
a removed row loses its photograph's link to the schedule line.

The standard (the section's research): a take-off identifies each property unit once (IRS
Publication 5653 chapter 4 C.8, "individual property units are clearly identified or
highlighted"; RSMeans' estimating rules: mark what is taken off, "so as not to omit or
duplicate an area"), and a schedule carries one line per site system with its total quantity
(the client's engineer: one line each for the driveway, the sidewalks, the fencing, the
retaining walls and the equipment pads).

Three things decide which rows are one item, in this order:

1. **The engineer's link**, an ``asset`` correction's fields, kept on the row and carried to
   every later revision like the row's age (:mod:`basis.activities.item_links`):

   * ``same_item_as``: the asset id of another row of the decided revision. The row is that
     row's item, seen in another photograph: it holds no quantity and no dollars of its own.
     Any two component rows may be linked (two rows of one air conditioner, a parking area
     and the driveway it is part of). A quantity standing on the linked row is set aside
     while the link stands (the other row's is the item's) and comes back when it is cleared.
   * ``own_item: true``: the row is its own item (the back fence, the second patio). Basis's
     rule never folds it and never suggests it again.
   * ``same_item_as: null`` or ``own_item: false`` clears the link, and so does the row's
     ``{"reset": true}``: the row is Basis's again.

2. **The engineer's quantity.** A row carrying a typed or traced quantity is never folded by
   Basis: the quantity an engineer stated is the one that counts. When one row of an item has
   it, that row carries the item; when two have, both count (two measured items).

3. **Basis's rule** (``SITE_ITEMS``), for the rows left:

   * ``once`` (the default): a label in :data:`ONCE` is one item per property. Its first row
     carries the measurement; every other row is written at quantity 0 as "the same item,
     seen in another photograph", exactly as a second roof row is. A label in
     :data:`SUGGESTED` is only suggested (below).
   * ``suggest``: nothing is folded. Every other row of a label in :data:`ONCE` or
     :data:`SUGGESTED` names the row it is probably the same item as
     (``takeoffs.inputs["same_item_suggested"]``, review reason ``site:SAME_ITEM_SUGGESTED``)
     and the engineer confirms with ``same_item_as`` or declines with ``own_item``.
   * ``per_group``: nothing. Every row stands alone, as before this section.

Why the two lists (EVAL_REPORT 119.3 has the counts). :data:`ONCE` holds the paving, the
walks and the fencing: systems that run across the property and are seen from several sides,
that the engineer's schedule carries as one line each, and that have no dollar before the
engineer measures them (they are priced per square or linear foot of a measurement only an
engineer supplies). Folding them can therefore never put a wrong dollar on the schedule: it
changes how many rows wait for the one measurement. On seven runs of the client property 69
such rows were 21 schedule lines, and the rule leaves 21. :data:`SUGGESTED` holds the labels
where the rows are, or may be, the quantity: a porch or a deck is counted, so two rows folded
into one would halve a count an engineer's price multiplies, and a property often has two (a
front porch and a back deck); a patio, a pad and a retaining wall showed no duplicate to
measure. There Basis says what it thinks and leaves the row alone.

Pure: no I/O. :func:`plan` is used by ``process_assets`` and by ``evals.site_items``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

Mode = Literal["per_group", "suggest", "once"]
MODES: Final[tuple[str, ...]] = ("per_group", "suggest", "once")

# One item per property under ``SITE_ITEMS=once``: paving, walks, fencing and walls, by
# takeoff key (``basis.domain.takeoffs.takeoff_key``).
ONCE: Final = frozenset({"driveway", "parking_lot", "sidewalk", "fence"})
# Suggested, never folded by Basis: discrete places a property often has two of, and the
# labels the measurement gave no duplicate of.
SUGGESTED: Final = frozenset({"retaining_wall", "patio", "concrete_pad", "deck", "porch"})
SITE_LABELS: Final = ONCE | SUGGESTED

# The ``asset`` correction's fields.
SAME_ITEM_AS: Final = "same_item_as"
OWN_ITEM: Final = "own_item"
FIELDS: Final = frozenset({SAME_ITEM_AS, OWN_ITEM})
# On ``takeoffs.inputs``: the engineer's link (carried), what was applied to the row (written
# for every row of a shared item, every revision) and Basis's suggestion.
LINK_INPUT: Final = "item_link"
ITEM_INPUT: Final = "same_item"
SUGGESTED_INPUT: Final = "same_item_suggested"
# The review reason of a suggested row (the catalogue's CHECK_SAME_ITEM_SUGGESTED).
SUGGESTED_REASON: Final = "site:SAME_ITEM_SUGGESTED"
# ``takeoffs.inputs["quantity_source"]`` of a row that is another row's item.
QUANTITY_SOURCE: Final = "same_item"
RULE_ONCE: Final = "once_per_property"
RULE_LINK: Final = "same_item_as"
# Fields that state a quantity on an asset correction (``basis.activities.corrections``).
_QUANTITY_FIELDS: Final = frozenset({"quantity", "quantity_unit", "quantity_source", "measurement"})


def has_link(after: Mapping[str, Any]) -> bool:
    """Whether an ``asset`` correction sets or clears the row's link."""
    return bool(FIELDS & set(after))


def split(after: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(the rest, the link fields)`` of an ``asset`` correction's ``after``."""
    rest = {k: v for k, v in after.items() if k not in FIELDS}
    return rest, {k: v for k, v in after.items() if k in FIELDS}


def problems(after: Mapping[str, Any]) -> list[str]:
    """Why the link fields of an ``asset`` correction cannot be applied (empty when they can
    or when there are none). Whether ``same_item_as`` names a row of the decided revision is
    the caller's check (it needs the revision)."""
    if not has_link(after):
        return []
    found: list[str] = []
    target = after.get(SAME_ITEM_AS)
    own = after.get(OWN_ITEM)
    if SAME_ITEM_AS in after and target is not None:
        try:
            uuid.UUID(str(target))
        except ValueError:
            found.append(f"{SAME_ITEM_AS} must be the id of another row's asset, or null")
        if not isinstance(target, str):
            found.append(f"{SAME_ITEM_AS} must be a string (an asset id), or null")
    if OWN_ITEM in after and own is not None and not isinstance(own, bool):
        found.append(f"{OWN_ITEM} must be true, false or null")
    if target is not None and own is True:
        found.append(
            f"{SAME_ITEM_AS} and {OWN_ITEM} say opposite things; send one (a row is the same "
            "item as another, or its own)"
        )
    if target is not None and _QUANTITY_FIELDS & set(after):
        found.append(
            f"a row that is the same item as another holds no quantity of its own; send "
            f"{SAME_ITEM_AS} without a quantity or a measurement (state it on the other row)"
        )
    return found


@dataclass(frozen=True, slots=True)
class Link:
    """What a correction asks of a row's link: ``own``, ``same`` (as ``target``, an asset id of
    the decided revision) or ``clear``."""

    kind: Literal["own", "same", "clear"]
    target: uuid.UUID | None = None


def link_of(after: Mapping[str, Any]) -> Link | None:
    """The link change an ``asset`` correction carries, or None. ``after`` must already be
    checked (:func:`problems`)."""
    if not has_link(after):
        return None
    target = after.get(SAME_ITEM_AS)
    if target is not None:
        return Link("same", uuid.UUID(str(target)))
    if after.get(OWN_ITEM) is True:
        return Link("own")
    return Link("clear")


@dataclass(frozen=True, slots=True)
class Row:
    """What the rule needs of a component row, in the order the rows would be processed."""

    id: uuid.UUID
    key: str  # the takeoff key of its label
    quantity: bool = False  # an engineer's quantity (typed or traced) stands on it
    own: bool = False  # the engineer's ``own_item``
    same_as: uuid.UUID | None = None  # the engineer's ``same_item_as``: a row of this list
    # False for a row the plan already sizes once per property (a patio on the sketch): the
    # rule leaves it to that.
    eligible: bool = True


@dataclass(frozen=True, slots=True)
class Membership:
    """A row that is another row's item: the row that carries it, and who said so."""

    host: uuid.UUID
    by: Literal["basis", "engineer"]
    rule: str


@dataclass(frozen=True, slots=True)
class Plan:
    """Which rows hold no quantity of their own (``followers``), which rows Basis suggests are
    another row's item (``suggested``: row -> the row it names), and each carrier's rows."""

    followers: dict[uuid.UUID, Membership] = field(default_factory=dict)
    suggested: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    carried: dict[uuid.UUID, tuple[uuid.UUID, ...]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.followers or self.suggested)


def _roots(rows: Sequence[Row]) -> dict[uuid.UUID, uuid.UUID]:
    """``{linked row: the row its chain of links ends at}``. A link to a row that is not in
    the revision, to itself, or round a cycle is no link."""
    by_id = {r.id: r for r in rows}
    out: dict[uuid.UUID, uuid.UUID] = {}
    for row in rows:
        if row.same_as is None or row.own:
            continue
        seen = {row.id}
        at = row.same_as
        while True:
            target = by_id.get(at)
            if target is None or at in seen:
                break  # dangling, or a cycle: not a link
            nxt = target.same_as
            if nxt is None or target.own:
                out[row.id] = at
                break
            seen.add(at)
            at = nxt
    return out


def plan(rows: Iterable[Row], mode: Mode) -> Plan:
    """The items of a revision's rows (module doc). ``rows`` in processing order; the rows
    carrying an engineer's quantity are taken first within each label, in their order, so a
    study with no quantity keeps the order it was given."""
    ordered = list(rows)
    roots = _roots(ordered)
    followers: dict[uuid.UUID, Membership] = {}
    suggested: dict[uuid.UUID, uuid.UUID] = {}
    if mode != "per_group":
        groups: dict[str, list[Row]] = {}
        for row in ordered:
            if row.id in roots or row.own or not row.eligible or row.key not in SITE_LABELS:
                continue
            groups.setdefault(row.key, []).append(row)
        for key, group in groups.items():
            group.sort(key=lambda r: not r.quantity)  # stable
            carrier = group[0]
            for row in group[1:]:
                if row.quantity:
                    continue  # the engineer's quantity counts: its own line
                if mode == "once" and key in ONCE:
                    followers[row.id] = Membership(carrier.id, "basis", RULE_ONCE)
                else:
                    suggested[row.id] = carrier.id
    for row_id, root in roots.items():
        through = followers.get(root)
        host = root if through is None else through.host
        followers[row_id] = Membership(host, "engineer", RULE_LINK)
        suggested.pop(row_id, None)
    carried: dict[uuid.UUID, list[uuid.UUID]] = {}
    for row in ordered:
        member = followers.get(row.id)
        if member is not None:
            carried.setdefault(member.host, []).append(row.id)
    return Plan(followers, suggested, {k: tuple(v) for k, v in carried.items()})


def applied_from_inputs(inputs: Any) -> Mapping[str, Any] | None:
    """The ``same_item`` record of a takeoff's inputs, or None."""
    if not isinstance(inputs, Mapping):
        return None
    record = inputs.get(ITEM_INPUT)
    return record if isinstance(record, Mapping) else None


__all__ = [
    "FIELDS",
    "ITEM_INPUT",
    "LINK_INPUT",
    "MODES",
    "ONCE",
    "OWN_ITEM",
    "QUANTITY_SOURCE",
    "RULE_LINK",
    "RULE_ONCE",
    "SAME_ITEM_AS",
    "SITE_LABELS",
    "SUGGESTED",
    "SUGGESTED_INPUT",
    "SUGGESTED_REASON",
    "Link",
    "Membership",
    "Mode",
    "Plan",
    "Row",
    "applied_from_inputs",
    "has_link",
    "link_of",
    "plan",
    "problems",
    "split",
]
