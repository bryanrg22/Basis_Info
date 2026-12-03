"""The first row of a row's ``carried_from`` chain: its root (EVAL_REPORT 118).

A revision's rooms and components are copies of the revision before
(``apply_corrections``, ``carry_revision``), each naming its parent: ``rooms.carried_from``
and ``components.raw["carried_from"]``. The root is the row the chain started with, the same
for every copy, so it orders rows that are otherwise equal the same way in every revision
(:mod:`basis.domain.row_order`). A row that was never copied is its own root; a chain whose
earlier rows are gone ends at the last row found.

One query per revision between the row and its root, reading two columns
(:func:`basis.activities.line_annotations.lineage` walks the same chain to a given revision).

:func:`previous_carriers` reads the other fact a new revision needs of the one its rows
descend from: which of its rows carried a quantity that several rows share. That row keeps
the carry.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from basis.db.models import Asset, Component, Room, Takeoff

CARRIED_FROM: Final = "carried_from"
# ``takeoffs.inputs``: the asset that carries a quantity this row shares (``process_assets``).
MEASURED_WITH: Final = "measured_with_asset"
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


async def component_ancestors(
    session: AsyncSession, study_id: uuid.UUID, revision: int, components: Sequence[Component]
) -> dict[uuid.UUID, uuid.UUID]:
    """``{component id: the row of ``revision`` it was copied from}``, through the revisions
    between; a component with no ancestor there is left out."""
    found: dict[uuid.UUID, uuid.UUID] = {}
    frontier = {c.id: p for c in components if (p := parent_of(c.raw)) is not None}
    for _ in range(MAX_HOPS):
        if not frontier:
            break
        rows = await session.execute(
            select(Component.id, Component.revision, Component.raw[CARRIED_FROM].astext).where(
                Component.study_id == study_id, Component.id.in_(set(frontier.values()))
            )
        )
        seen = {row_id: (at, _uuid(parent)) for row_id, at, parent in rows}
        nxt: dict[uuid.UUID, uuid.UUID] = {}
        for leaf, parent in frontier.items():
            if parent not in seen:
                continue
            at, grand = seen[parent]
            if at == revision:
                found[leaf] = parent
            elif at > revision and grand is not None:
                nxt[leaf] = grand
        frontier = nxt
    return found


async def previous_carriers(
    session: AsyncSession,
    study_id: uuid.UUID,
    source: int | None,
    components: Sequence[Component],
) -> frozenset[uuid.UUID]:
    """The given components whose row carried a quantity other rows shared in revision
    ``source`` (another row's ``measured_with_asset`` named its asset there).

    ``source`` is the earlier revision these rows descend from that has assets, which the
    caller finds (:func:`basis.activities.line_annotations.source_revision`; this layer does
    not import that one). It is usually the revision before. After a restore it is not:
    revision 4 restored from 2 holds copies of revision 2's rows, and revision 3's are their
    cousins. Reading the latest earlier revision with assets found no ancestor there and
    forgot the row that carried without a word (EVAL_REPORT 118.11). Empty when ``source`` is
    None (a first revision) and when no quantity was shared."""
    if source is None:
        return frozenset()
    rows = (
        await session.execute(
            select(Asset.id, Asset.component_id, Takeoff.inputs[MEASURED_WITH].astext)
            .join(Takeoff, Takeoff.asset_id == Asset.id)
            .where(Asset.study_id == study_id, Asset.revision == source)
        )
    ).all()
    named = {host for _, _, named_host in rows if (host := _uuid(named_host)) is not None}
    carried = {component for asset, component, _ in rows if asset in named and component}
    if not carried:
        return frozenset()
    ancestors = await component_ancestors(session, study_id, source, components)
    return frozenset(leaf for leaf, ancestor in ancestors.items() if ancestor in carried)


async def previous_with(
    session: AsyncSession,
    study_id: uuid.UUID,
    source: int | None,
    components: Sequence[Component],
    key: str,
) -> frozenset[uuid.UUID]:
    """The given components whose row in revision ``source`` has the record ``key`` on its
    takeoff inputs: for ``counted_once``, the row that carried an opening's count, which
    keeps it (EVAL_REPORT 123). ``source`` as :func:`previous_carriers` takes it, the
    revision these rows descend from. Empty when it is None or no row had the record."""
    if source is None:
        return frozenset()
    found = (
        await session.execute(
            select(Asset.component_id)
            .join(Takeoff, Takeoff.asset_id == Asset.id)
            .where(
                Asset.study_id == study_id,
                Asset.revision == source,
                Takeoff.inputs[key].astext.is_not(None),
            )
        )
    ).scalars()
    carried = {component for component in found if component is not None}
    if not carried:
        return frozenset()
    ancestors = await component_ancestors(session, study_id, source, components)
    return frozenset(leaf for leaf, ancestor in ancestors.items() if ancestor in carried)


__all__ = [
    "CARRIED_FROM",
    "MAX_HOPS",
    "MEASURED_WITH",
    "component_ancestors",
    "component_roots",
    "parent_of",
    "previous_carriers",
    "previous_with",
    "room_roots",
]
