"""The first row of a row's ``carried_from`` chain: its root (EVAL_REPORT 118).

A revision's rooms and components are copies of the revision before
(``apply_corrections``, ``carry_revision``), each naming its parent: ``rooms.carried_from``
and ``components.raw["carried_from"]``. The root is the row the chain started with, the same
for every copy, so it orders rows that are otherwise equal the same way in every revision
(:mod:`basis.domain.row_order`). A row that was never copied is its own root; a chain whose
earlier rows are gone ends at the last row found.

One query per revision between the row and its root, reading two columns
(:func:`basis.activities.line_annotations.lineage` walks the same chain to a given revision).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from basis.db.models import Component, Room

CARRIED_FROM: Final = "carried_from"
# How many revisions back a chain is followed (a study has far fewer); also what ends a
# chain that names itself.
MAX_HOPS: Final = 100


def parent_of(raw: Any) -> uuid.UUID | None:
    """The row a component was copied from (``raw["carried_from"]``), or None."""
    return _uuid(raw.get(CARRIED_FROM)) if isinstance(raw, Mapping) else None


def _uuid(value: Any) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _advance(
    roots: dict[uuid.UUID, uuid.UUID],
    frontier: Mapping[uuid.UUID, uuid.UUID],
    parents: Mapping[uuid.UUID, uuid.UUID | None],
) -> dict[uuid.UUID, uuid.UUID]:
    """One step up every chain: each leaf whose parent exists moves its root to it, and goes
    on when that parent has one of its own."""
    nxt: dict[uuid.UUID, uuid.UUID] = {}
    for leaf, parent in frontier.items():
        if parent not in parents:
            continue
        roots[leaf] = parent
        grand = parents[parent]
        if grand is not None:
            nxt[leaf] = grand
    return nxt


async def component_roots(
    session: AsyncSession, study_id: uuid.UUID, components: Sequence[Component]
) -> dict[uuid.UUID, uuid.UUID]:
    """``{component id: its root's id}`` for the given components of one study."""
    roots = {c.id: c.id for c in components}
    frontier = {c.id: p for c in components if (p := parent_of(c.raw)) is not None}
    for _ in range(MAX_HOPS):
        if not frontier:
            break
        rows = await session.execute(
            select(Component.id, Component.raw[CARRIED_FROM].astext).where(
                Component.study_id == study_id, Component.id.in_(set(frontier.values()))
            )
        )
        frontier = _advance(roots, frontier, {row_id: _uuid(parent) for row_id, parent in rows})
    return roots


async def room_roots(
    session: AsyncSession, study_id: uuid.UUID, rooms: Sequence[Room]
) -> dict[uuid.UUID, uuid.UUID]:
    """``{room id: its root's id}`` for the given rooms of one study."""
    roots = {r.id: r.id for r in rooms}
    frontier = {r.id: r.carried_from for r in rooms if r.carried_from is not None}
    for _ in range(MAX_HOPS):
        if not frontier:
            break
        rows = await session.execute(
            select(Room.id, Room.carried_from).where(
                Room.study_id == study_id, Room.id.in_(set(frontier.values()))
            )
        )
        frontier = _advance(roots, frontier, {row_id: parent for row_id, parent in rows})
    return roots


__all__ = ["CARRIED_FROM", "MAX_HOPS", "component_roots", "parent_of", "room_roots"]
