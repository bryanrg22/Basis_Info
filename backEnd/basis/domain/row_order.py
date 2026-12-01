"""The order of a revision's rows that is the same in every revision (EVAL_REPORT 118).

Every revision of a study is a copy: ``apply_corrections`` and ``carry_revision`` write each
room and component again with a new id and name the row it was copied from (``carried_from``).
Wherever two rows were equal on everything a sort looked at, the id decided, and ids are
random, so two revisions with the same content put those rows in a different order. Order is
not only presentation here: the first row of a kind carries a quantity measured once per room
or property, and the last cents of the allocation go to the first of the rows that tie. Live
run 8 signed revisions 8 and 9 with nothing changed between them and 19 rows differed
(EVAL_REPORT 116.4, 118.1).

The rule: a tie is broken by what the row *is*, then by where it came from, and by its id only
when both are equal.

1. **The photographs it was seen in.** A per-photo row has its photograph's document id; a
   room's inventory row the file names of the photographs the object was seen in and the
   document ids of the room's (``raw.seen_in``, ``raw.photos``, written by ``reconcile_rooms``
   and copied with the row). A document's id and its file name are given once, at upload, and
   no revision changes them. Two rows of one label in different rooms are therefore always
   told apart by a fact that no correction edits, so correcting one row's material never
   moves a quantity carried by another.
2. **What the row says**: its room's name, floor and type, its material, attachment and count.
   This separates rows of one label seen in the same photographs, and it is all there is for a
   row an engineer added (no photograph) and for a room rebuilt with the same answer under new
   ids (a reopen below the components review).
3. **The root of its lineage**: the first row of its ``carried_from`` chain. Rows equal on
   everything above (two identical countertops in one photograph) keep the order of their
   first revision, where the root is the row's own id.
4. **Its id**, last: only rows that are new in this revision and equal on everything else.

A first revision has no lineage (the root is the id), so where no two rows tie on a sort's
leading keys its order is exactly what it was.

The order is the last thing that decides which row carries a quantity several rows share
(``basis.activities.process_assets``): a row with the engineer's quantity comes first, then a
row the engineer decided anything else about, then the row that carried in the revision
before, and only then this key. The carrying row is the row whose class and price the dollars
take, so it follows the engineer's decisions and otherwise stays where it was.

:func:`item_material` is the other half of the same defect: a quantity measured once for
several rows (the gutter seen in three photographs) printed the material of whichever row
carried it. The item's material is what the rows say together, an engineer's word first;
the report prints it where it is the same rules row as the carrying row's
(``basis.report.model``), since the line's category, class and dollars are that row's.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, Final, Protocol

Key = tuple[str, ...]

# ``takeoffs.inputs["lineage"]``: the id of the first row of the component's ``carried_from``
# chain (for a concealed row of the structure model, the id its label always has), written by
# ``process_assets`` on every row it builds with ROW_ORDER=stable. It is what a row is across
# revisions, and it says the revision was built in the stable order: a reader orders a row
# that has it by :func:`asset_key`, and a row that does not (a revision built before
# EVAL_REPORT 118) by its id, exactly as it always was, so nothing already exported or signed
# is reordered.
LINEAGE: Final = "lineage"
# ``takeoffs.inputs["ordered_as"]``: on a row copied (a reopen at the assets review) from a
# revision built before the lineage was recorded, the id of the asset it is a copy of in that
# revision. A row without lineage is ordered by its asset id; its copy has another, random id,
# so it is ordered by this one instead and the copy is in the order of the revision it copies,
# to the cent. Copied on with the row; gone when ``process_assets`` next builds the assets.
ORDERED_AS: Final = "ordered_as"

# Materials that say nothing about the item (the report never prints them either).
NO_MATERIAL: Final = frozenset({"", "other", "unknown"})


class ComponentRow(Protocol):
    """What the key reads of a component (``basis.db.models.Component`` satisfies it)."""

    @property
    def id(self) -> uuid.UUID: ...
    @property
    def document_id(self) -> uuid.UUID | None: ...
    @property
    def material(self) -> str | None: ...
    @property
    def attachment(self) -> str | None: ...
    @property
    def raw(self) -> Any: ...


class RoomRow(Protocol):
    """What the key reads of a room (``basis.db.models.Room`` satisfies it)."""

    @property
    def id(self) -> uuid.UUID: ...
    @property
    def name(self) -> str: ...
    @property
    def room_type(self) -> str: ...
    @property
    def floor(self) -> str | None: ...


def lineage_of(inputs: Any) -> str | None:
    """The lineage a takeoff's inputs record (:data:`LINEAGE`); None for a row built before
    it was recorded."""
    value = inputs.get(LINEAGE) if isinstance(inputs, Mapping) else None
    return value if isinstance(value, str) and value else None


def ordered_as(inputs: Any, own_id: uuid.UUID | str) -> str:
    """The id a row with no lineage is ordered by: the asset's own, or for a copy of such a
    row the id of the asset it copies (:data:`ORDERED_AS`)."""
    value = inputs.get(ORDERED_AS) if isinstance(inputs, Mapping) else None
    return value if isinstance(value, str) and value else str(own_id)


def _ids(value: Any) -> str:
    """A list of document ids as one sortable string, in id order."""
    if not isinstance(value, list | tuple):
        return ""
    return ",".join(sorted(str(v) for v in value))


def photographs(document_id: uuid.UUID | None, raw: Any) -> tuple[str, str]:
    """``(seen in, the room's)``: the photographs a component row stands on. A per-photo row
    has one; an inventory row those ``reconcile_rooms`` recorded; a row an engineer added
    none."""
    if document_id is not None:
        return str(document_id), str(document_id)
    if not isinstance(raw, Mapping):
        return "", ""
    return _ids(raw.get("seen_in")), _ids(raw.get("photos"))


def _count(raw: Any) -> str:
    count = raw.get("count") if isinstance(raw, Mapping) else None
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        return f"{count:09d}"
    return ""


def room_key(room: RoomRow | None, photos: Iterable[uuid.UUID | str] = ()) -> Key:
    """A room's place among rooms of one name: its floor, its type and its photographs."""
    if room is None:
        return ("", "", "", "")
    return (room.name, room.floor or "", room.room_type, _ids(list(photos)))


def component_key(
    component: ComponentRow | None, room: RoomRow | None, root: uuid.UUID | str | None = None
) -> Key:
    """The tie-break of a component row (module doc, rules 1 to 4), to be put after a sort's
    own leading keys. ``root``: the first row of its ``carried_from`` chain (its own id when
    None). A row without a component (a concealed row of the structure model, one per label)
    has the empty key."""
    if component is None:
        return ()
    seen, room_photos = photographs(component.document_id, component.raw)
    return (
        seen,
        room_photos,
        "" if room is None else room.name,
        "" if room is None else (room.floor or ""),
        "" if room is None else room.room_type,
        (component.material or "").strip().lower(),
        (component.attachment or "").strip().lower(),
        _count(component.raw),
        str(root or component.id),
        str(component.id),
    )


def asset_key(
    *,
    room_name: str | None,
    label: str | None,
    category: str,
    component: Key,
    asset_id: uuid.UUID | str,
) -> Key:
    """The order of a revision's assets in the export, the result and the allocation: by
    room, label and category as the export always was, then the component's key in place of
    the asset's id, which comes last."""
    return (room_name or "", label or "", category, *component, str(asset_id))


def item_material(materials: Iterable[tuple[str | None, bool]]) -> str | None:
    """The material of an item measured once for several rows, from each row's
    ``(material, an engineer set it)``.

    An engineer's material wins over what the photographs were read as. Among the rows that
    count, the material most rows state; when two are stated equally often, the first in
    alphabetical order, so the answer never depends on which row carried the quantity. A
    material that says nothing (none, ``other``, ``unknown``) is not counted; None when no
    row states one.
    """
    stated = [
        (text, bool(engineer))
        for material, engineer in materials
        if (text := (material or "").strip().lower()) not in NO_MATERIAL
    ]
    if not stated:
        return None
    pool = [m for m, engineer in stated if engineer] or [m for m, _ in stated]
    counts = Counter(pool)
    return min(counts, key=lambda m: (-counts[m], m))


__all__ = [
    "ComponentRow",
    "Key",
    "LINEAGE",
    "ORDERED_AS",
    "NO_MATERIAL",
    "RoomRow",
    "asset_key",
    "component_key",
    "item_material",
    "lineage_of",
    "ordered_as",
    "photographs",
    "room_key",
]
