"""``carry_revision``: the first activity of a resumed execution (docs/api/REVISIONS.md).

A completed study reopened at a review gate, or an earlier revision restored, starts a new
execution whose first revision is a **copy**: every revision-scoped row the gate shows is
copied from ``from_revision`` into ``to_revision`` with no corrections, each copy naming its
parent (``carried_from``) as :mod:`basis.activities.apply_corrections` does after a rejection,
so provenance, the audit listing and the revision diff read across the reopen. The rows of
``from_revision`` are never changed.

What is copied depends on the gate (``through``; :data:`basis.workflow.contracts.CARRIED_THROUGH`):

===================  =====================================================================
through              copied into the new revision
===================  =====================================================================
appraisal_review,    the extraction and its fields; the rooms, the photo assignments, the
rooms_review         per-photo components and the engineer-added components, the localized
                     objects. The reconciled room inventories are left behind: the room step
                     rebuilds them from the grouping the engineer approves.
components_review    the same, plus the room inventories (the room step finds them current).
assets_review        the same, plus the assets with their takeoffs, cost estimates and
                     citations, each asset on its component's copy (a concealed row, which
                     has no component, as it is).
===================  =====================================================================

Nothing is re-analyzed, re-localized or re-voted here. The output carries what the intake
would have told the workflow: the extraction source (``document_id``, which an appraisal
rejection's re-extraction needs) and the report PDF it was read with (from the extraction's
own record; None when it has none, and ``extract_fields`` then applies the companion rule).

Idempotent on its key (``run_once``): a retried attempt returns the stored output; the whole
copy is one transaction, so a failure leaves no partial revision.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio import activity

from basis.activities._support import activity_key, heartbeat, parse_uuid, run_once
from basis.activities.apply_corrections import (
    CARRIED_FROM,
    _carry_extractions,
    _carry_rooms,
)
from basis.activities.appraisal_sources import recorded_pdf
from basis.activities.deps import Deps
from basis.db.models import Asset, Citation, Component, Extraction, PhotoObject
from basis.db.repositories.asset import AssetRepository
from basis.db.repositories.room import RoomRepository
from basis.db.repositories.study_event import StudyEventRepository
from basis.domain import row_order, site_items
from basis.workflow.contracts import (
    CARRIED_THROUGH,
    CarryRevisionInput,
    CarryRevisionOutput,
    ReportPdf,
)

INVENTORIES: Final = "room_inventories"
ASSETS: Final = "assets"
# ``takeoffs.inputs``: the asset that carries a quantity this row shares (``process_assets``).
MEASURED_WITH: Final = "measured_with_asset"


class CarryRevision:
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    @activity.defn(name="carry_revision")
    async def run(self, input: CarryRevisionInput) -> CarryRevisionOutput:
        study_id = parse_uuid(input.study_id, "study_id")

        async def work(session: AsyncSession) -> CarryRevisionOutput:
            return await carry_revision(session, study_id, input)

        return await run_once(
            self._deps,
            name="carry_revision",
            key=activity_key(input.idempotency_key),
            output_type=CarryRevisionOutput,
            work=work,
        )


async def carry_revision(
    session: AsyncSession, study_id: uuid.UUID, input: CarryRevisionInput
) -> CarryRevisionOutput:
    """The copy (module doc), in the caller's transaction, and its ``revision.carried``
    event."""
    carried = CARRIED_THROUGH[input.through]
    await _carry_extractions(session, study_id, input.from_revision, input.to_revision)
    extractions = len(
        (
            await session.scalars(
                select(Extraction.id).where(
                    Extraction.study_id == study_id, Extraction.revision == input.to_revision
                )
            )
        ).all()
    )
    document_id, report_pdf = await _extraction_source(session, study_id, input.from_revision)
    rooms = RoomRepository(session)
    await _carry_rooms(
        session,
        study_id,
        input.from_revision,
        input.to_revision,
        skip_photos=set(),
        room_corrections=[],
        component_corrections=[],
        added=[],
        moves=[],
        rebuild_inventories=INVENTORIES not in carried,
    )
    new_rooms = await rooms.list_for_revision(study_id, input.to_revision)
    new_components = await rooms.components(study_id, input.to_revision)
    # ``_carry_rooms`` carried the localizations and active objects with the rooms.
    objects = len(
        (
            await session.scalars(
                select(PhotoObject.id).where(
                    PhotoObject.study_id == study_id, PhotoObject.revision == input.to_revision
                )
            )
        ).all()
    )
    assets = 0
    if ASSETS in carried:
        assets = await _carry_assets(
            session, study_id, input.from_revision, input.to_revision, new_components
        )
    await StudyEventRepository(session).record(
        study_id,
        "revision.carried",
        actor="system",
        stage=input.through,
        revision=input.to_revision,
        detail={
            "from_revision": input.from_revision,
            "to_revision": input.to_revision,
            "through": input.through,
            "reason": input.reason,
            "applied": 0,
            "extractions": extractions,
            "rooms": len(new_rooms),
            "components": len(new_components),
            "objects": objects,
            "assets": assets,
        },
    )
    return CarryRevisionOutput(
        document_id=document_id,
        report_pdf=report_pdf,
        extractions=extractions,
        rooms=len(new_rooms),
        components=len(new_components),
        objects=objects,
        assets=assets,
    )


async def _extraction_source(
    session: AsyncSession, study_id: uuid.UUID, revision: int
) -> tuple[str | None, ReportPdf | None]:
    """The extraction source of ``revision`` (its first extraction's document) and the report
    PDF recorded on it; ``(None, None)`` for a revision with no extraction."""
    extraction = await session.scalar(
        select(Extraction)
        .where(Extraction.study_id == study_id, Extraction.revision == revision)
        .order_by(Extraction.created_at, Extraction.id)
        .limit(1)
    )
    if extraction is None:
        return None, None
    known, pdf_id = recorded_pdf(extraction.raw)
    report = ReportPdf(document_id=pdf_id) if known else None
    return str(extraction.document_id), report


# ``takeoffs.inputs``: the records of an item several rows show (EVAL_REPORT 119). Each names
# a row of the same revision, by its asset or its component.
ITEM_RECORDS: Final = (
    site_items.ITEM_INPUT,
    site_items.SUGGESTED_INPUT,
    site_items.LINK_INPUT,
)


def _repointed(inputs: Any, pointers: dict[str, str]) -> Any:
    """Takeoff inputs with the item records (:data:`ITEM_RECORDS`) naming this revision's
    rows: every copied asset's and component's id in them replaced by its copy's. Only those
    records: an ``asset_correction`` names the asset it corrected, of an earlier revision,
    and is left as it is. (:func:`_renamed` renames the one row a quantity is carried by,
    wherever it is quoted; these records name other rows too, and by component.)"""
    if not isinstance(inputs, dict):
        return inputs
    return {
        key: _pointed(value, pointers) if key in ITEM_RECORDS else value
        for key, value in inputs.items()
    }


def _pointed(value: Any, pointers: dict[str, str]) -> Any:
    if isinstance(value, str):
        return pointers.get(value, value)
    if isinstance(value, dict):
        return {key: _pointed(item, pointers) for key, item in value.items()}
    if isinstance(value, list):
        return [_pointed(item, pointers) for item in value]
    return value


async def _carry_assets(
    session: AsyncSession,
    study_id: uuid.UUID,
    from_revision: int,
    to_revision: int,
    new_components: list[Component],
) -> int:
    """Copy the assets of ``from_revision`` with their takeoffs, cost estimates and citations;
    an asset of a component goes on the component's copy (``raw.carried_from``), a concealed
    row (no component) is copied as it is. A component with no copy (its room was dropped: no
    photo, no engineer-added row) loses its asset with it. A row whose quantity was measured
    with another row (``inputs.measured_with_asset``) names that row's copy, in its takeoff
    and in the copy of the takeoff its cost trail keeps: it named the asset of
    ``from_revision``, which the report could not find in this revision, so the row became a
    line of its own at $0 instead of part of the measured line (EVAL_REPORT 118). The same
    holds for a row that is another row's item (a driveway seen in another photograph,
    EVAL_REPORT 119), and its records name rows by component too: :func:`_repointed`."""
    copies: dict[uuid.UUID, uuid.UUID] = {}
    for component in new_components:
        raw = component.raw if isinstance(component.raw, dict) else {}
        parent = raw.get(CARRIED_FROM)
        if isinstance(parent, str):
            copies[uuid.UUID(parent)] = component.id
    repo = AssetRepository(session)
    old_assets = await repo.list_for_revision(study_id, from_revision)
    ids = [a.id for a in old_assets]
    takeoffs = await repo.takeoffs(ids)
    costs = await repo.cost_estimates(ids)
    by_asset: dict[uuid.UUID, list[Citation]] = {}
    for citation in await repo.citations(ids):
        by_asset.setdefault(citation.asset_id, []).append(citation)
    made: list[tuple[Asset, Asset]] = []
    for old in old_assets:
        heartbeat("asset")
        if old.component_id is not None and old.component_id not in copies:
            continue
        new = await repo.create(
            study_id=study_id,
            revision=to_revision,
            component_id=None if old.component_id is None else copies[old.component_id],
            category=old.category,
            bucket=old.bucket,
            recovery_period=old.recovery_period,
            irs_section=old.irs_section,
            method=old.method,
            confidence=old.confidence,
            needs_review=old.needs_review,
            review_reason=old.review_reason,
            convention=dict(old.convention) if isinstance(old.convention, dict) else None,
        )
        made.append((old, new))
    new_ids = {old.id: new.id for old, new in made}
    # The records of an item several rows show name a row of the same revision by its
    # asset or its component (EVAL_REPORT 119): every copied asset and component.
    pointers = {
        **{str(old_id): str(new_id) for old_id, new_id in new_ids.items()},
        **{str(parent): str(copy) for parent, copy in copies.items()},
    }
    for old, new in made:
        heartbeat("asset")
        takeoff = takeoffs.get(old.id)
        named: tuple[str, str] | None = None
        copy_of: str | None = None
        if takeoff is not None:
            inputs, formula, named = _measured_with(takeoff.inputs, takeoff.formula, new_ids)
            inputs = _repointed(inputs, pointers)
            if isinstance(inputs, dict) and row_order.lineage_of(inputs) is None:
                # A row built before its lineage was recorded is ordered by its asset id, and
                # this copy has another: it is ordered as the asset it copies (EVAL_REPORT
                # 118.8), so the copy is the revision it copies, to the cent.
                copy_of = inputs.setdefault(row_order.ORDERED_AS, str(old.id))
            await repo.add_takeoff(
                asset=new,
                quantity=takeoff.quantity,
                unit=takeoff.unit,
                formula=formula,
                inputs=inputs,
            )
        cost = costs.get(old.id)
        if cost is not None:
            await repo.add_cost_estimate(
                asset=new,
                unit_cost=cost.unit_cost,
                total=cost.total,
                # A row that is another row's item names it here too (EVAL_REPORT 119).
                source_row=_renamed(cost.source_row, named),
                location_factor=cost.location_factor,
                cost_year=cost.cost_year,
                trail=_copied_trail(cost.trail, named, copy_of, pointers),
            )
        for citation in by_asset.get(old.id, []):
            row = await repo.add_citation(
                asset=new,
                chunk_id=citation.chunk_id,
                excerpt=citation.excerpt,
                verification_method=citation.verification_method,
            )
            row.verified_at = citation.verified_at
    await session.flush()
    return len(made)


def _measured_with(
    inputs: Any, formula: str | None, new_ids: dict[uuid.UUID, uuid.UUID]
) -> tuple[Any, str | None, tuple[str, str] | None]:
    """A copied takeoff's inputs and formula, the row it was measured with
    (``measured_with_asset``, and the id the formula quotes) replaced by that row's copy, and
    ``(the id named, the copy's)``. Unchanged, and None, when it names no row or a row that
    was not copied."""
    if not isinstance(inputs, dict):
        return inputs, formula, None
    named = inputs.get(MEASURED_WITH)
    try:
        host = new_ids.get(uuid.UUID(str(named))) if named else None
    except ValueError:
        host = None
    if host is None:
        return dict(inputs), formula, None
    renamed = (str(named), str(host))
    return _renamed(dict(inputs), renamed), _renamed(formula, renamed), renamed


def _copied_trail(
    trail: Any,
    named: tuple[str, str] | None,
    copy_of: str | None,
    pointers: dict[str, str] | None = None,
) -> Any:
    """A copied cost trail: the carrying row it quotes renamed (:func:`_renamed`), the item
    records of the takeoff inputs it keeps and the ``item`` of a ``same_item`` row naming
    this revision's rows (:func:`_repointed`, also in the pricing an engineer's price
    replaced), and those inputs given the copy's ``ordered_as``, so they stay the takeoff's."""
    if not isinstance(trail, dict):
        return None
    out = _renamed(dict(trail), named)
    if pointers:
        out = _trail_repointed(out, pointers)
    quantity = out.get("quantity")
    if (
        copy_of is not None
        and isinstance(quantity, dict)
        and isinstance(quantity.get("inputs"), dict)
    ):
        out["quantity"] = {
            **quantity,
            "inputs": {**quantity["inputs"], row_order.ORDERED_AS: copy_of},
        }
    return out


def _trail_repointed(trail: dict[str, Any], pointers: dict[str, str]) -> dict[str, Any]:
    out = dict(trail)
    quantity = out.get("quantity")
    if isinstance(quantity, dict) and isinstance(quantity.get("inputs"), dict):
        out["quantity"] = {**quantity, "inputs": _repointed(quantity["inputs"], pointers)}
    if "item" in out:
        out["item"] = _pointed(out["item"], pointers)
    if isinstance(out.get("replaced"), dict):
        out["replaced"] = _trail_repointed(out["replaced"], pointers)
    return out


def _renamed(value: Any, named: tuple[str, str] | None) -> Any:
    """``value`` with every mention of the asset id ``named[0]`` replaced by ``named[1]``, in
    its strings at any depth (a cost trail keeps the takeoff's inputs and formula)."""
    if named is None:
        return value
    if isinstance(value, str):
        return value.replace(*named)
    if isinstance(value, dict):
        return {key: _renamed(item, named) for key, item in value.items()}
    if isinstance(value, list):
        return [_renamed(item, named) for item in value]
    return value
