"""An engineer's correction of an asset stands until the engineer changes it (EVAL_REPORT 114).

An ``asset`` correction at the assets review (a class, a typed quantity, a traced measurement,
a verified draft) used to apply only to the revision its rejection built: the next rejection
rebuilt every row from the start, so a second round of corrections silently undid the first.
On a real study (live run 8) eleven drafts verified in revision 2 were unverified again in
revision 3, and re-verifying them would have forgotten the driveway measured in revision 3: the
engineer could never finish in more than one send. A unit price never had the problem (it is
stored on the component row, :mod:`basis.domain.price_overrides`), nor a row's age or its
removal by a renovation (:mod:`basis.activities.line_annotations`); this gives the rest of an
asset correction the same footing.

``process_assets`` writes the corrected row's takeoff with ``asset_correction`` (the correction's
``after`` and the asset it corrected). :func:`load` reads, for the revision being built, the
nearest earlier revision its rows descend from that has assets
(:func:`basis.activities.line_annotations.source_revision`: the revision before, or after a
restore the revision restored, EVAL_REPORT 120) and returns each of its corrected rows'
``after`` for the current row of the same line:

* a component row by the ``carried_from`` chain of its component
  (:func:`basis.activities.line_annotations.lineage`: every copy carries it, so a rejection at
  any gate, a reopen and a restore keep the correction);
* a concealed row of the structure model by its label.

``process_assets`` starts its overrides from these, then applies the rejection's own corrections
on top (a new quantity replaces a standing one; ``{"reset": true}`` drops the standing
correction and the row goes back to Basis's own values). A row removed from the study
(``component_remove``) has no component in the new revision, so nothing stands for it.

Behind ``CORRECTIONS_STAND`` (default on): off, an asset correction applies to one revision, as
before.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from basis.activities.line_annotations import lineage, source_revision
from basis.db.models import Asset, Component, Takeoff
from basis.evidence.result import concealed_label

# The takeoff input ``process_assets`` writes on a corrected row.
RECORD: Final = "asset_correction"
# An ``asset`` correction that is exactly ``{"reset": true}`` drops the standing correction.
RESET: Final = "reset"


@dataclass(frozen=True, slots=True)
class Standing:
    """The corrections that stand for the revision being built: the earlier asset each one
    last applied to, and its ``after``."""

    by_component: dict[uuid.UUID, tuple[Asset, dict[str, Any]]] = field(default_factory=dict)
    by_label: dict[str, tuple[Asset, dict[str, Any]]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.by_component or self.by_label)


def is_reset(after: Mapping[str, Any]) -> bool:
    """Whether the correction's ``after`` asks for Basis's own values back."""
    return RESET in after


def _after(inputs: Any) -> dict[str, Any] | None:
    if not isinstance(inputs, Mapping):
        return None
    record = inputs.get(RECORD)
    if not isinstance(record, Mapping):
        return None
    after = record.get("after")
    return dict(after) if isinstance(after, Mapping) and after else None


async def load(
    session: AsyncSession, study_id: uuid.UUID, revision: int, components: Sequence[Component]
) -> Standing:
    """The standing corrections for ``revision``'s rows (module doc); empty for the first
    revision with assets and when no earlier row was corrected."""
    source = await source_revision(session, study_id, revision, components)
    if source is None:
        return Standing()
    old_assets = (
        await session.scalars(
            select(Asset).where(Asset.study_id == study_id, Asset.revision == source)
        )
    ).all()
    if not old_assets:
        return Standing()
    takeoffs = {
        t.asset_id: t
        for t in (
            await session.scalars(
                select(Takeoff).where(Takeoff.asset_id.in_([a.id for a in old_assets]))
            )
        ).all()
    }
    corrected: dict[uuid.UUID, dict[str, Any]] = {}
    for asset in old_assets:
        takeoff = takeoffs.get(asset.id)
        after = _after(takeoff.inputs if takeoff else None)
        if after is not None:
            corrected[asset.id] = after
    if not corrected:
        return Standing()
    by_old_component = {
        a.component_id: (a, corrected[a.id])
        for a in old_assets
        if a.id in corrected and a.component_id is not None
    }
    by_component: dict[uuid.UUID, tuple[Asset, dict[str, Any]]] = {}
    if by_old_component:
        for current, old in (await lineage(session, study_id, source, components)).items():
            if old in by_old_component:
                asset, after = by_old_component[old]
                by_component[current] = (asset, dict(after))
    by_label: dict[str, tuple[Asset, dict[str, Any]]] = {}
    for asset in old_assets:
        if asset.component_id is not None or asset.id not in corrected:
            continue
        takeoff = takeoffs.get(asset.id)
        label, concealed = concealed_label(takeoff.inputs if takeoff else None)
        if concealed and label is not None:
            by_label[label] = (asset, dict(corrected[asset.id]))
    return Standing(by_component, by_label)


__all__ = ["RECORD", "RESET", "Standing", "is_reset", "load"]
