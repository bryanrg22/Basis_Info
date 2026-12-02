"""The engineer's links between rows, carried from one revision to the next (EVAL_REPORT 119).

An ``asset`` correction may say a row is the same item as another row (``same_item_as``) or
its own item (``own_item``): :mod:`basis.domain.site_items`. Like a row's age
(:mod:`basis.activities.line_annotations`), the link is neither a classification nor a price:
it is kept on the row's takeoff (``takeoffs.inputs["item_link"]``) and every later revision's
row of the same line gets it again here.

* The row is found by its lineage (the ``carried_from`` chain of its component), in **the
  nearest revision of that chain that has assets**
  (:func:`basis.activities.line_annotations.source_revision`, the one reading a row's age,
  its standing corrections and the row that carried use: EVAL_REPORT 120): an assets
  rejection's is the one before, a rejection at an earlier gate's is further back, and a
  restore of an older revision's is the restored revision, not the latest one (EVAL_REPORT
  119.8: read from the latest earlier revision with assets, a restore of revision 2 after
  revision 3 found no row and lost every link). So a rejection at any gate, a reopen and a
  restore keep it.
* The row a link names is found the same way: the record holds the component the target was in
  the revision that wrote it, and ``process_assets`` writes it again with this revision's.
* This rejection's corrections are applied on top: a link replaces the row's earlier one,
  ``same_item_as: null`` or ``own_item: false`` clears it, and so does the row's
  ``{"reset": true}``.
* A link to a row that is no longer in the study (removed, or rebuilt by a re-analysis) is
  dropped: the row is Basis's again. A link on a row of the building model is refused by the
  decision route and ignored here.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from basis.activities import line_annotations
from basis.db.models import Asset, Component, Takeoff
from basis.domain import site_items
from basis.workflow.contracts import CorrectionInput

OWN = "own"
SAME_AS_COMPONENT = "same_as_component"


@dataclass(frozen=True, slots=True)
class Links:
    """The engineer's links for the revision being built, by this revision's component ids:
    the rows that are their own item, the rows that are another row's item (row -> target),
    and each linked row's record as it is written on its takeoff."""

    own: frozenset[uuid.UUID] = frozenset()
    same: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    records: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.own or self.same)


def _edits(corrections: Sequence[CorrectionInput]) -> dict[str, tuple[site_items.Link, str]]:
    """The link change of each corrected asset (by its id as sent), with the reason."""
    out: dict[str, tuple[site_items.Link, str]] = {}
    for correction in corrections:
        if correction.entity_type != "asset":
            continue
        if "reset" in correction.after:
            out[correction.entity_id] = (site_items.Link("clear"), "")
            continue
        link = site_items.link_of(correction.after)
        if link is not None:
            out[correction.entity_id] = (link, correction.reason or "")
    return out


def _kept(inputs: Any) -> dict[str, Any] | None:
    if not isinstance(inputs, Mapping):
        return None
    record = inputs.get(site_items.LINK_INPUT)
    return dict(record) if isinstance(record, Mapping) else None


async def load(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    components: Sequence[Component],
    corrections: Sequence[CorrectionInput],
) -> Links:
    """The links of this revision's rows (module doc); empty for the first revision with
    assets and when nothing earlier or now carries one. ``revision`` is the one being built
    (written on a new record)."""
    edits = _edits(corrections)
    # The revision these rows descend from, as a row's age and standing corrections are read
    # (EVAL_REPORT 120): after a restore it is the restored revision, not the latest one.
    source = await line_annotations.source_revision(session, study_id, revision, components)
    if source is None:
        return Links()
    lineage_of = await line_annotations.lineage(session, study_id, source, components)
    if not lineage_of:
        return Links()
    current_of = {old: current for current, old in lineage_of.items()}
    old_assets = (
        await session.scalars(
            # The ancestors are components of ``source``, so these are its assets.
            select(Asset).where(
                Asset.study_id == study_id, Asset.component_id.in_(list(current_of))
            )
        )
    ).all()
    by_asset = {str(a.id): a for a in old_assets}
    takeoffs = {
        t.asset_id: t
        for t in (
            await session.scalars(
                select(Takeoff).where(Takeoff.asset_id.in_([a.id for a in old_assets]))
            )
        ).all()
    }
    # Each ancestor component's record, then this rejection's edits (by the old asset ids).
    state: dict[uuid.UUID, dict[str, Any]] = {}
    for asset in old_assets:
        if asset.component_id is None:
            continue
        takeoff = takeoffs.get(asset.id)
        kept = _kept(takeoff.inputs if takeoff else None)
        if kept is not None:
            state[asset.component_id] = kept
    for asset_id, (link, reason) in edits.items():
        corrected = by_asset.get(asset_id)
        if corrected is None or corrected.component_id is None:
            continue
        if link.kind == "clear":
            state.pop(corrected.component_id, None)
            continue
        record: dict[str, Any] = {"from_asset_id": asset_id, "revision": revision}
        if reason.strip():
            record["reason"] = reason.strip()
        if link.kind == "own":
            record[OWN] = True
        else:
            named = by_asset.get(str(link.target))
            if named is None or named.component_id is None or named.id == corrected.id:
                continue  # refused by the decision route; nothing to link to
            record[SAME_AS_COMPONENT] = str(named.component_id)
        state[corrected.component_id] = record
    own: set[uuid.UUID] = set()
    same: dict[uuid.UUID, uuid.UUID] = {}
    records: dict[uuid.UUID, dict[str, Any]] = {}
    for old_component, record in state.items():
        current = current_of.get(old_component)
        if current is None:
            continue  # the row is not in this revision
        if record.get(OWN) is True:
            own.add(current)
            records[current] = record
            continue
        try:
            named_old = uuid.UUID(str(record.get(SAME_AS_COMPONENT)))
        except ValueError:
            continue
        named_now = current_of.get(named_old)
        if named_now is None or named_now == current:
            continue  # the row it named is gone: the link goes with it
        same[current] = named_now
        records[current] = {**record, SAME_AS_COMPONENT: str(named_now)}
    return Links(frozenset(own), same, records)


__all__ = ["OWN", "SAME_AS_COMPONENT", "Links", "load"]
