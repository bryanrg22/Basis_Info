"""``apply_corrections``: start the next revision after a rejection.

The API has already stored the reviewer's ``corrections`` rows (append-only audit). This
activity builds the new revision's outputs: it copies every revision-scoped output that
the rejected stage does not recompute from ``from_revision`` into ``to_revision`` and
applies the corrections' ``after`` values to the copies. The rows of ``from_revision`` are
never changed, so the decided revision stays as history.

==================  =========================================  ======================
rejected stage      copied to the new revision                 recomputed by
==================  =========================================  ======================
appraisal_review    rooms, photo assignments, components,      extract_fields
                    localized objects
rooms_review        extraction + fields; rooms, assignments,   analyze_photo and
(single gate)       components and localized objects of        localize_photo (only
                    photos not flagged (room/component         the photos flagged by
                    corrections applied)                       a ``photo`` correction)
rooms_review        extraction + fields; rooms (room           nothing (the rooms'
(components gate)   corrections and merges applied),           vote; the room step
                    assignments (``photo_room`` moves          runs once the grouping
                    applied), components (a moved photo's      is approved)
                    rows in its new room), localized objects
components_review   extraction + fields; rooms; assignments    analyze_photo (in the
                    of every photo (a flagged photo keeps its  carried room) and
                    room); components and localized objects    localize_photo (the
                    of photos not flagged (component           flagged photos), then
                    corrections applied, added components)     reconcile_rooms
assets_review       extraction + fields; rooms, assignments,   process_assets
                    components, localized objects
==================  =========================================  ======================

"Single gate" is an execution without patch ``components-gate-v1`` (``components_gate`` in
the input is false): its rooms review takes every rooms and components correction, as the
first row says. With the patch the rooms review takes the grouping (``room``,
``photo_room``) and the components review the rest (``component``, ``room_component``,
``photo``); :func:`basis.workflow.contracts.correction_types`.

Localized objects are the ``photo_localizations`` and active ``photo_objects`` rows of a
photo (an engineer's manual selections included, deleted rows left behind).

A room's inventory rows (``reconcile_rooms``; no document) are copied with the room, except
for a room whose photos are about to change: one that held a photo flagged for re-analysis,
one a photo moved into or out of, and both rooms of a merge. ``reconcile_rooms`` rebuilds
their inventories in the new revision (a correction of one of those rows is not carried; it
would describe photos that changed).

Moving a photo (v0.12, a ``photo_room`` correction ``{"room_id": <room id>}`` at the rooms
review with the components gate): the photo's assignment and its per-photo component rows
go to the target room of the new revision (a merged target: the room it ends in). The photo
must have a room in the rejected revision and the target must be a room of it; a move to the
photo's own room changes nothing. Its objects are carried unchanged (they do not depend on
the room). After the components review a re-analyzed photo stays in the room the rooms
review approved: its assignment is carried and ``analyze_photo`` runs with ``keep_room``.

Counts (v0.11, manual add): a ``component`` correction may set ``count`` (the copy's
``raw["count"]``, the quantity ``process_assets`` takes off and prices; ``count_before``
keeps the old one); a ``room_component`` correction adds a component to the room named by
its ``entity_id`` (``label``, ``count``, optional ``material`` and ``attachment``) as a row
with no document and ``raw.source = "room_manual"``
(:data:`basis.vision.rooms.ROOM_MANUAL_SOURCE`). ``process_assets`` builds an asset from it
whether or not the room has a reconciled inventory, looking its rule up by label, material
and attachment like any component, and the room step never rebuilds it; it is carried into
later revisions like every other row, and keeps its room alive (merged: the target). A
count correction of an inventory row of a room that is rebuilt (a flagged photo) is not
carried, like any correction of those rows.

Merging rooms (EVAL_REPORT section 27): a ``room`` correction ``{"merge_into": <room id>}``
moves the room's photos and per-photo rows into the target room of the new revision (chains
followed; a loop, a self-merge, an unknown target or extra fields are refused). Neither
room's inventory is carried, so ``reconcile_rooms`` rebuilds the merged room. A merge of
two file-name rooms is recorded in ``studies.room_aliases``
(:func:`basis.vision.rooms.merge_alias`); a target keyed by the model's identity adopts the
merged room's file-name key instead. Either way a photo of the merged room re-analyzed
later joins the target.

Removing a row (a ``component_remove`` correction, accepted wherever ``component`` is;
:mod:`basis.domain.removals`): the named component row of the rejected revision (a
reconciled inventory row, an engineer's added row or a photo's row) is not copied into the
new revision, so every later revision lacks it too (each copies from the one before). ``after``
is ``{}`` and the reason is required. Refused before anything is written: a row not in the
rejected revision, a row removed twice or removed and corrected in one rejection, a row the
rejection rebuilds anyway (an inventory row of a room with a flagged photo or a merge, a
flagged photo's row), and the last inventory row of a reconciled room (without one the room
falls back to its per-photo rows and the room step rebuilds it). Each removal is an
``entity.removed`` event (``entity_id`` the removed row, ``before`` its label, material,
attachment, count, room and photo, ``detail.kind``); a removed added row no longer keeps its
room alive. The photo's localized objects (``photo_objects``) are never touched: removing a
detected object is the objects route's ``DELETE``, and the room's suggested counts keep
showing what the photos counted.

A unit price (EVAL_REPORT 90, :mod:`basis.domain.price_overrides`): a ``component``
correction's ``unit_cost`` (the components review) is stored on the component's copy as
``raw["unit_cost_override"]``; an ``asset`` correction's (the assets review) on the copy of
the asset's component as ``raw["asset_unit_cost_override"]``; ``unit_cost: null`` removes
it. The record is built from the correction row (reviewer, time, reason, id) with the
reviewer's display name, and the copy is otherwise unchanged (a price is not an
identification: the label, material, count and confidence stay). Every later copy carries
it, so ``process_assets`` prices with it in every later revision until it is cleared. Each
is an ``entity.corrected`` event on the new component (``detail.level``, and the asset for an
asset's price). Refused before anything is written: a bad price, source or missing reason
(``CORRECT_UNIT_COST``) and a price on a concealed row of the structure model, which has no
unit price (``CORRECT_UNIT_COST_CONCEALED``).

An added appraisal field (``extraction_field_add``, :mod:`basis.extraction.added_fields`)
is validated here (the extraction is of the rejected revision, the key is absent from it,
the page is within its PDF, no key twice) and applied by ``extract_fields``.

``extraction_field``, ``extraction_field_add`` and ``asset`` corrections are applied by the
activity that recomputes those rows (they receive the corrections in their input), so
``applied`` counts only the room, move, removal and component corrections applied here.
Every correction is validated here first, before anything is written: a type the stage does
not accept, a target that is not in ``from_revision`` of this study, an unknown field or a
value that does not parse is a ``ValidationError`` (the workflow then starts the revision
without corrections and flags the stage; see ``StudyWorkflow._reject``).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio import activity

from basis.activities._support import (
    activity_key,
    heartbeat,
    parse_uuid,
    run_once,
    validation_error,
)
from basis.activities.corrections import (
    COMPONENT_FIELDS,
    MERGE_INTO,
    PHOTO_FIELDS,
    ROOM_FIELDS,
    check_asset,
    check_component,
    check_component_age,
    check_component_remove,
    check_extraction_field,
    check_extraction_field_add,
    check_fields,
    check_photo_room,
    check_removal,
    check_room_component,
    check_unit_cost,
)
from basis.activities.deps import Deps
from basis.activities.reprice_corrections import (
    REPRICE,
    STRUCTURE_MODEL,
    check_reprice,
    check_study_target,
    parse_structure_model,
)
from basis.db.enums import DocumentKind
from basis.db.models import Component, Correction, Extraction, Room, Study, User
from basis.db.repositories.asset import AssetRepository
from basis.db.repositories.document import DocumentRepository
from basis.db.repositories.extraction import ExtractionRepository
from basis.db.repositories.photo_object import PhotoObjectRepository
from basis.db.repositories.room import RoomRepository
from basis.db.repositories.study_event import StudyEventRepository
from basis.domain import price_overrides, removals, traced
from basis.domain.rooms import room_field_problems, stored_floor
from basis.errors.codes import E
from basis.extraction import added_fields
from basis.vision.rooms import (
    ROOM_MANUAL_SOURCE,
    is_room_inventory,
    is_room_manual,
    merge_alias,
    optional_value,
)
from basis.workflow.contracts import (
    ApplyCorrectionsInput,
    ApplyCorrectionsOutput,
    CorrectionInput,
    correction_types,
)

CARRIED_FROM: Final = "carried_from"


class _Recorder:
    """Writes the ``entity.*`` events of the corrections applied to the new revision
    (``basis.db.repositories.study_event``): the new row, what it was copied from, the
    correction rows (by study, revision and target) and the reviewer who made them."""

    def __init__(self, session: AsyncSession, study_id: uuid.UUID, from_revision: int) -> None:
        self._events = StudyEventRepository(session)
        self._session = session
        self._study_id = study_id
        self._from_revision = from_revision
        self._to_revision = from_revision + 1
        self._rows: dict[tuple[str, uuid.UUID], list[Correction]] | None = None

    async def corrections(self, entity_type: str, entity_id: uuid.UUID) -> list[Correction]:
        if self._rows is None:
            found = await self._session.scalars(
                select(Correction)
                .where(
                    Correction.study_id == self._study_id,
                    Correction.revision == self._from_revision,
                )
                .order_by(Correction.created_at, Correction.id)
            )
            self._rows = {}
            for row in found.all():
                self._rows.setdefault((row.entity_type, row.entity_id), []).append(row)
        return self._rows.get((entity_type, entity_id), [])

    async def record(
        self,
        event_type: str,
        *,
        entity_type: str,
        entity_id: uuid.UUID,
        corrected: tuple[str, uuid.UUID],
        before: Any | None,
        after: Any | None,
        carried_from: uuid.UUID | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        rows = await self.corrections(*corrected)
        await self._events.record(
            self._study_id,
            event_type,
            actor="engineer",
            actor_id=rows[0].reviewer_id if rows else None,
            revision=self._to_revision,
            entity_type=entity_type,
            entity_id=entity_id,
            before=before,
            after=after,
            detail={
                "carried_from": None if carried_from is None else str(carried_from),
                "correction_ids": [str(row.id) for row in rows],
                "reasons": [row.reason for row in rows if row.reason],
                "from_revision": self._from_revision,
                **(extra or {}),
            },
        )

    async def summary(
        self, stage: str, applied: int, refused: tuple[str | None, str | None]
    ) -> None:
        await self._events.record(
            self._study_id,
            "revision.carried",
            actor="system",
            stage=stage,
            revision=self._to_revision,
            detail={"from_revision": self._from_revision, "applied": applied},
        )
        code, reason = refused
        if code is not None or reason is not None:
            await self._events.record(
                self._study_id,
                "corrections.refused",
                actor="system",
                stage=stage,
                revision=self._to_revision,
                code=code,
                detail={"reason": reason, "from_revision": self._from_revision},
            )


class ApplyCorrections:
    def __init__(self, deps: Deps) -> None:
        self._deps = deps

    @activity.defn(name="apply_corrections")
    async def run(self, input: ApplyCorrectionsInput) -> ApplyCorrectionsOutput:
        study_id = parse_uuid(input.study_id, "study_id")
        if input.to_revision != input.from_revision + 1:
            raise validation_error("to_revision must be from_revision + 1", E.CORRECT_REVISION_STEP)

        async def work(session: AsyncSession) -> ApplyCorrectionsOutput:
            by_type = _group(input.corrections)
            allowed = correction_types(input.stage, components_gate=input.components_gate)
            asset_prices = await _validate(
                session, study_id, input.stage, allowed, input.from_revision, by_type
            )
            if input.stage != "appraisal_review":
                await _carry_extractions(session, study_id, input.from_revision, input.to_revision)
            flagged = {parse_uuid(c.entity_id, "entity_id") for c in by_type.get("photo", [])}
            recorder = _Recorder(session, study_id, input.from_revision)
            applied = await _carry_rooms(
                session,
                study_id,
                input.from_revision,
                input.to_revision,
                skip_photos=flagged,
                keep_rooms_of_skipped=input.stage == "components_review",
                room_corrections=by_type.get("room", []),
                component_corrections=by_type.get("component", []),
                added=by_type.get("room_component", []),
                moves=by_type.get("photo_room", []),
                recorder=recorder,
                component_removals=by_type.get(removals.COMPONENT_REMOVE, []),
                asset_prices=asset_prices,
            )
            # Every removal is applied once validated (a duplicate is refused).
            applied += len(by_type.get(removals.COMPONENT_REMOVE, []))
            await recorder.summary(input.stage, applied, (input.refused_code, input.refused_reason))
            return ApplyCorrectionsOutput(applied=applied)

        return await run_once(
            self._deps,
            name="apply_corrections",
            key=activity_key(),
            output_type=ApplyCorrectionsOutput,
            work=work,
        )


async def _validate(
    session: AsyncSession,
    study_id: uuid.UUID,
    stage: str,
    allowed: frozenset[str],
    from_revision: int,
    by_type: dict[str, list[CorrectionInput]],
) -> dict[uuid.UUID, tuple[uuid.UUID, CorrectionInput]]:
    """Refuse the whole rejection's corrections before anything is written; returns the
    asset corrections that set or clear a unit price, by the asset's component (the row
    the price is stored on) with the asset's id.

    Room, component and move targets are checked while copying (``_targets``, ``_moves``);
    the targets that later activities apply (``extraction_field``, ``asset``) and the
    flagged and moved photos are checked here, so a bad correction never fails a recompute
    halfway through a revision.
    """
    unknown = set(by_type) - allowed
    if unknown:
        raise validation_error(
            f"{stage} does not accept {', '.join(sorted(unknown))} corrections",
            E.CORRECT_STAGE_TYPE,
        )
    extractions = ExtractionRepository(session)
    for correction in by_type.get("extraction_field", []):
        check_extraction_field(correction.after)
        field = await extractions.get_field(study_id, parse_uuid(correction.entity_id, "entity_id"))
        extraction = None if field is None else await session.get(Extraction, field.extraction_id)
        if extraction is None or extraction.revision != from_revision:
            raise validation_error(
                f"extraction field {correction.entity_id} is not in the rejected revision",
                E.CORRECT_FIELD_NOT_IN_REVISION,
            )
    for correction in by_type.get("component", []):
        check_unit_cost(correction.after, correction.reason)
    assets = AssetRepository(session)
    asset_prices: dict[uuid.UUID, tuple[uuid.UUID, CorrectionInput]] = {}
    # The components whose asset this rejection corrects: removing one of them as well would
    # leave the correction nothing to apply to (the assets review takes both types).
    corrected_components: set[uuid.UUID] = set()
    for correction in by_type.get("asset", []):
        if traced.MEASUREMENT in correction.after:
            # A traced shape's checks are geometry (every pair of edges): off the event loop.
            await asyncio.to_thread(check_asset, correction.after)
        else:
            check_asset(correction.after)
        check_unit_cost(correction.after, correction.reason)
        check_component_age(correction.after, correction.reason)
        check_removal(correction.after, correction.reason)
        asset = await assets.get(study_id, parse_uuid(correction.entity_id, "entity_id"))
        if asset is None or asset.revision != from_revision:
            raise validation_error(
                f"asset {correction.entity_id} is not in the rejected revision",
                E.CORRECT_ASSET_NOT_IN_REVISION,
            )
        if price_overrides.has_price(correction.after):
            if asset.component_id is None:
                raise validation_error(
                    f"asset {asset.id} is a concealed row of the structure model: its total "
                    "is a share of the building's replacement cost, not a unit price",
                    E.CORRECT_UNIT_COST_CONCEALED,
                )
            asset_prices[asset.component_id] = (asset.id, correction)
        if asset.component_id is not None:
            corrected_components.add(asset.component_id)
    _validate_removals(by_type, corrected_components)
    await _validate_field_adds(session, study_id, from_revision, by_type)
    for correction in by_type.get(REPRICE, []) + by_type.get(STRUCTURE_MODEL, []):
        # The assets rebuild: its own study, a fingerprint or a square-foot model
        # (``process_assets`` applies it).
        check_study_target(correction.entity_type, correction.entity_id, study_id)
        if correction.entity_type == REPRICE:
            check_reprice(correction.after)
        else:
            parse_structure_model(correction.after, "structure_model correction")
    documents = DocumentRepository(session)
    for correction in by_type.get("photo", []) + by_type.get("photo_room", []):
        if correction.entity_type == "photo":
            check_fields("photo", correction.after, PHOTO_FIELDS)
        else:
            check_photo_room(correction.after)
        document = await documents.get(study_id, parse_uuid(correction.entity_id, "entity_id"))
        if document is None or document.kind is not DocumentKind.PHOTO:
            raise validation_error(
                f"photo {correction.entity_id} is not a photo of this study", E.CORRECT_NOT_A_PHOTO
            )
    return asset_prices


def _validate_removals(
    by_type: dict[str, list[CorrectionInput]],
    corrected_by_asset: AbstractSet[uuid.UUID] = frozenset(),
) -> None:
    """Each ``component_remove`` by itself (``after`` is ``{}``, a reason), and none of a row
    removed twice or also corrected, as a component or through its asset
    (``corrected_by_asset``: the assets review). The row's revision and the rebuilt and
    last-row rules need the revision's rows (:func:`_removed_rows`, :func:`_check_removals`)."""
    seen: set[uuid.UUID] = set()
    corrected = {parse_uuid(c.entity_id, "entity_id") for c in by_type.get("component", [])}
    corrected |= corrected_by_asset
    for correction in by_type.get(removals.COMPONENT_REMOVE, []):
        check_component_remove(correction.after, correction.reason)
        target = parse_uuid(correction.entity_id, "entity_id")
        if target in seen or target in corrected:
            raise validation_error(
                f"component {target} is removed twice or removed and corrected in one rejection",
                E.CORRECT_REMOVE_CONFLICT,
            )
        seen.add(target)


async def _validate_field_adds(
    session: AsyncSession,
    study_id: uuid.UUID,
    from_revision: int,
    by_type: dict[str, list[CorrectionInput]],
) -> None:
    """Each ``extraction_field_add`` (:mod:`basis.extraction.added_fields`): a valid
    ``after`` and a reason, an extraction of the rejected revision of this study that lacks
    the key, a page within its PDF when its page count is known, no key added twice to one
    extraction."""
    extractions = ExtractionRepository(session)
    keys: dict[uuid.UUID, set[str]] = {}
    added_keys: set[tuple[uuid.UUID, str]] = set()
    for correction in by_type.get("extraction_field_add", []):
        check_extraction_field_add(correction.after, correction.reason)
        added = added_fields.parse(correction.after)
        target = parse_uuid(correction.entity_id, "entity_id")
        extraction = await extractions.get(study_id, target)
        if extraction is None or extraction.revision != from_revision:
            raise validation_error(
                f"extraction {target} is not in the rejected revision",
                E.CORRECT_EXTRACTION_NOT_IN_REVISION,
            )
        if (target, added.key) in added_keys:
            raise validation_error(
                f"{added.key} is added twice to extraction {target}",
                E.CORRECT_FIELD_ADD_DUPLICATE,
            )
        added_keys.add((target, added.key))
        if target not in keys:
            keys[target] = {f"{f.section}.{f.field}" for f in await extractions.fields(target)}
        problems = added_fields.target_problems(
            added.key,
            added.page,
            existing_keys=keys[target],
            page_count=added_fields.page_count(extraction.raw),
        )
        if problems:
            raise validation_error(problems[0].message, problems[0].code)


def _group(corrections: tuple[CorrectionInput, ...]) -> dict[str, list[CorrectionInput]]:
    grouped: dict[str, list[CorrectionInput]] = {}
    for correction in corrections:
        grouped.setdefault(correction.entity_type, []).append(correction)
    return grouped


async def _carry_extractions(
    session: AsyncSession, study_id: uuid.UUID, from_revision: int, to_revision: int
) -> None:
    repo = ExtractionRepository(session)
    for old in await repo.list_for_revision(study_id, from_revision):
        heartbeat("extraction")
        new = await repo.create(
            study_id=study_id,
            document_id=old.document_id,
            revision=to_revision,
            method=old.method,
            overall_confidence=old.overall_confidence,
            needs_review=old.needs_review,
            raw={**(old.raw if isinstance(old.raw, dict) else {}), CARRIED_FROM: str(old.id)},
        )
        for field in await repo.fields(old.id):
            await repo.set_field(
                extraction=new,
                section=field.section,
                field=field.field,
                value_text=field.value_text,
                value_num=field.value_num,
                value_date=field.value_date,
                confidence=field.confidence,
                source=field.source,
                page=field.page,
            )


async def _carry_rooms(
    session: AsyncSession,
    study_id: uuid.UUID,
    from_revision: int,
    to_revision: int,
    *,
    skip_photos: set[uuid.UUID],
    keep_rooms_of_skipped: bool = False,
    room_corrections: list[CorrectionInput],
    component_corrections: list[CorrectionInput],
    added: list[CorrectionInput],
    moves: list[CorrectionInput],
    recorder: _Recorder | None = None,
    component_removals: Sequence[CorrectionInput] = (),
    rebuild_inventories: bool = False,
    asset_prices: dict[uuid.UUID, tuple[uuid.UUID, CorrectionInput]] | None = None,
) -> int:
    """Copy the rooms, assignments, components and objects (module doc). ``skip_photos``
    are re-analyzed: their rows and objects stay behind, and so does their assignment
    unless ``keep_rooms_of_skipped`` (the components review: the approved room stands).
    ``recorder`` writes the ``entity.*`` timeline events of what the corrections changed.
    ``component_removals`` (``component_remove``) name rows left out of the new revision:
    they are taken out of the rows copied before anything else reads them (so a removed added
    row keeps no room alive); their count is not in the return value (the caller adds it).
    ``rebuild_inventories`` leaves every room's inventory rows behind, as if every room had a
    flagged photo: a reopen below the components review (``carry_revision``,
    docs/api/REVISIONS.md), whose room step rebuilds them from the grouping.
    ``asset_prices``: the assets review's unit prices by the old component (module doc)."""
    repo = RoomRepository(session)
    recorder = recorder or _Recorder(session, study_id, from_revision)
    old_rooms = {room.id: room for room in await repo.list_for_revision(study_id, from_revision)}
    old_components = {c.id: c for c in await repo.components(study_id, from_revision)}
    room_after = _targets(room_corrections, old_rooms, ROOM_FIELDS, "room")
    for after in room_after.values():
        problems = room_field_problems(after)
        if problems:
            raise validation_error("; ".join(problems), E.CORRECT_ROOM_FIELD)
    component_after = _targets(component_corrections, old_components, COMPONENT_FIELDS, "component")
    for after in component_after.values():
        check_component(after)
    prices = await _price_changes(
        session,
        recorder,
        to_revision,
        component_corrections,
        asset_prices or {},
        set(old_components),
    )
    every_row = list(old_components.values())
    removed = _removed_rows(component_removals, old_components)
    for component_id in removed:
        del old_components[component_id]
    additions = _additions(added, old_rooms)
    merges = _merges(room_after, old_rooms)
    for source in merges:
        del room_after[source]

    all_assignments = await repo.photo_rooms(study_id, from_revision)
    moved = _moves(moves, old_rooms, {pr.document_id: pr.room_id for pr in all_assignments})
    assignments = [
        pr for pr in all_assignments if pr.document_id not in skip_photos or keep_rooms_of_skipped
    ]
    room_of = {pr.document_id: moved.get(pr.document_id, pr.room_id) for pr in assignments}
    rebuilt_rooms = {pr.room_id for pr in all_assignments if pr.document_id in skip_photos}
    rebuilt_rooms |= set(merges) | set(merges.values())
    rebuilt_rooms |= {pr.room_id for pr in all_assignments if pr.document_id in moved}
    rebuilt_rooms |= set(moved.values())
    if rebuild_inventories:
        rebuilt_rooms |= set(old_rooms)
    await _check_removals(removed, every_row, skip_photos, rebuilt_rooms, recorder)
    keep_rooms = set(room_of.values()) | set(room_after) | set(merges.values())
    # A room an engineer added a component to stays, now or in an earlier revision.
    keep_rooms |= {room_id for room_id, _ in additions}
    keep_rooms |= {
        c.room_id
        for c in old_components.values()
        if c.room_id is not None and is_room_manual(c.raw, c.document_id)
    }
    keep_rooms = {merges.get(room_id, room_id) for room_id in keep_rooms}
    new_room_ids: dict[uuid.UUID, uuid.UUID] = {}
    adopted = _adopted_keys(merges, old_rooms)
    for room_id in sorted(keep_rooms):
        heartbeat("room")
        new_room_ids[room_id] = await _copy_room(
            repo, old_rooms[room_id], to_revision, room_after, adopted.get(room_id), recorder
        )
    for source, target in merges.items():
        new_room_ids[source] = new_room_ids[target]
        old = old_rooms[source]
        await recorder.record(
            "entity.merged",
            entity_type="room",
            entity_id=source,
            corrected=("room", source),
            before={"name": old.name, "room_type": old.room_type, "floor": old.floor},
            after={MERGE_INTO: str(new_room_ids[target])},
            extra={"merged_into_from_revision": str(target)},
        )
    await _record_merges(session, study_id, merges, old_rooms)
    for document_id, room_id in room_of.items():
        await repo.assign_photo(
            study_id=study_id,
            document_id=document_id,
            room_id=new_room_ids[room_id],
            revision=to_revision,
        )
        if document_id in moved:
            previous = next(pr.room_id for pr in all_assignments if pr.document_id == document_id)
            await recorder.record(
                "entity.moved",
                entity_type="photo_room",
                entity_id=document_id,
                corrected=("photo_room", document_id),
                before={"room_id": str(previous)},
                after={"room_id": str(new_room_ids[room_id])},
                extra={"room_id_from_revision": str(room_id)},
            )
    for component in old_components.values():
        if component.document_id in skip_photos:
            continue
        if is_room_inventory(component.raw, component.document_id) and (
            component.room_id in rebuilt_rooms or component.room_id not in new_room_ids
        ):
            continue
        heartbeat("component")
        moved_to = moved.get(component.document_id) if component.document_id else None
        await _copy_component(
            repo,
            component,
            to_revision,
            new_room_ids,
            component_after,
            room_id=moved_to,
            recorder=recorder,
            prices=prices.get(component.id, ()),
        )
    for room_id, after in additions:
        heartbeat("added component")
        await _add_component(
            repo, study_id, to_revision, new_room_ids[room_id], room_id, after, recorder
        )
    heartbeat("objects")
    await PhotoObjectRepository(session).carry(
        study_id, from_revision, to_revision, skip_photos=skip_photos
    )
    return len(room_after) + len(merges) + len(component_after) + len(additions) + len(moved)


def _removed_rows(
    corrections: Sequence[CorrectionInput], rows: dict[uuid.UUID, Component]
) -> dict[uuid.UUID, Component]:
    """``{row id: row}`` of the ``component_remove`` corrections; a row that is not in the
    rejected revision is a ``ValidationError`` (shape, reason and duplicates were checked by
    :func:`_validate_removals`)."""
    found: dict[uuid.UUID, Component] = {}
    for correction in corrections:
        target = parse_uuid(correction.entity_id, "entity_id")
        if target not in rows:
            raise validation_error(
                f"component {target} is not in the rejected revision",
                E.CORRECT_TARGET_NOT_IN_REVISION,
            )
        found[target] = rows[target]
    return found


async def _check_removals(
    removed: dict[uuid.UUID, Component],
    every_row: Sequence[Component],
    flagged_photos: set[uuid.UUID],
    rebuilt_rooms: set[uuid.UUID],
    recorder: _Recorder,
) -> None:
    """Refuse a removal the rejection would undo (:mod:`basis.domain.removals`: a rebuilt
    row, a room's last inventory row), then record each as ``entity.removed``. Runs before
    the first row of the new revision is written."""
    if not removed:
        return
    for component in removed.values():
        problem = removals.rebuilt_problem(
            removals.as_row(component), flagged_photos=flagged_photos, rebuilt=rebuilt_rooms
        )
        if problem is not None:
            raise validation_error(problem, E.CORRECT_REMOVE_REBUILT)
    emptied = removals.emptied_rooms((removals.as_row(c) for c in every_row), removed)
    for component in removed.values():
        if component.room_id in emptied:
            raise validation_error(
                removals.emptied_message(removals.as_row(component)),
                E.CORRECT_REMOVE_LAST_INVENTORY,
            )
    for component in removed.values():
        raw = component.raw if isinstance(component.raw, dict) else {}
        await recorder.record(
            "entity.removed",
            entity_type="component",
            entity_id=component.id,
            corrected=(removals.COMPONENT_REMOVE, component.id),
            before={
                "label": component.label,
                "material": component.material,
                "attachment": component.attachment,
                "count": raw.get("count"),
                "room_id": None if component.room_id is None else str(component.room_id),
                "document_id": (
                    None if component.document_id is None else str(component.document_id)
                ),
            },
            after=None,
            extra={"kind": removals.row_kind(component.raw, component.document_id)},
        )


def _moves(
    corrections: list[CorrectionInput],
    old_rooms: dict[uuid.UUID, Room],
    rooms_of: dict[uuid.UUID, uuid.UUID],
) -> dict[uuid.UUID, uuid.UUID]:
    """``{photo: room it moves to}`` from the ``photo_room`` corrections (the last one of a
    photo wins; a move to its own room is dropped). A photo with no room in the rejected
    revision (its analysis failed) or a target that is not a room of it is a
    ``ValidationError``."""
    moved: dict[uuid.UUID, uuid.UUID] = {}
    for correction in corrections:
        document_id = parse_uuid(correction.entity_id, "entity_id")
        check_photo_room(correction.after)
        target = parse_uuid(str(correction.after["room_id"]), "room_id")
        if document_id not in rooms_of:
            raise validation_error(
                f"photo {document_id} has no room in the rejected revision (its analysis "
                "failed); flag it for re-analysis instead",
                E.CORRECT_PHOTO_HAS_NO_ROOM,
            )
        if target not in old_rooms:
            raise validation_error(
                f"room {target} (room_id) is not in the rejected revision",
                E.CORRECT_MOVE_TARGET_UNKNOWN,
            )
        moved[document_id] = target
    return {d: room for d, room in moved.items() if rooms_of[d] != room}


def _additions(
    corrections: list[CorrectionInput], old_rooms: dict[uuid.UUID, Room]
) -> list[tuple[uuid.UUID, dict[str, Any]]]:
    """``(room, after)`` of each ``room_component`` correction, in order; a room not in the
    rejected revision or an invalid component is a ``ValidationError``."""
    found: list[tuple[uuid.UUID, dict[str, Any]]] = []
    for correction in corrections:
        room_id = parse_uuid(correction.entity_id, "entity_id")
        if room_id not in old_rooms:
            raise validation_error(
                f"room {room_id} is not in the rejected revision", E.CORRECT_ROOM_NOT_IN_REVISION
            )
        check_room_component(correction.after)
        found.append((room_id, dict(correction.after)))
    return found


def _merges(
    room_after: dict[uuid.UUID, dict[str, Any]], old_rooms: dict[uuid.UUID, Room]
) -> dict[uuid.UUID, uuid.UUID]:
    """``{merged room: room it ends in}`` from the ``merge_into`` corrections, chains
    followed (``a -> b -> c`` ends ``a`` and ``b`` in ``c``). A merge with other fields,
    into an unknown room, into itself, or in a loop is a ``ValidationError``."""
    direct: dict[uuid.UUID, uuid.UUID] = {}
    for room_id, after in room_after.items():
        if MERGE_INTO not in after:
            continue
        if len(after) > 1:
            raise validation_error(
                f"room {room_id}: merge_into takes no other field",
                E.CORRECT_MERGE_WITH_OTHER_FIELDS,
            )
        target = parse_uuid(str(after[MERGE_INTO]), "merge_into")
        if target not in old_rooms:
            raise validation_error(
                f"room {target} (merge_into) is not in the rejected revision",
                E.CORRECT_MERGE_TARGET_UNKNOWN,
            )
        if target == room_id:
            raise validation_error(
                f"room {room_id} cannot be merged into itself", E.CORRECT_MERGE_INTO_SELF
            )
        direct[room_id] = target
    final: dict[uuid.UUID, uuid.UUID] = {}
    for start in direct:
        seen = [start]
        current = direct[start]
        while current in direct:
            if current in seen:
                raise validation_error(
                    "room merges loop: " + " -> ".join(map(str, seen)), E.CORRECT_MERGE_LOOP
                )
            seen.append(current)
            current = direct[current]
        final[start] = current
    return final


def _adopted_keys(
    merges: dict[uuid.UUID, uuid.UUID], old_rooms: dict[uuid.UUID, Room]
) -> dict[uuid.UUID, str]:
    """A target room with no file-name key takes the key of the first file-name room merged
    into it (in room id order), so a photo of that room re-analyzed later joins it."""
    adopted: dict[uuid.UUID, str] = {}
    for source in sorted(merges):
        target = merges[source]
        key = old_rooms[source].group_key
        if old_rooms[target].group_key is None and key is not None:
            adopted.setdefault(target, key)
    return adopted


async def _record_merges(
    session: AsyncSession,
    study_id: uuid.UUID,
    merges: dict[uuid.UUID, uuid.UUID],
    old_rooms: dict[uuid.UUID, Room],
) -> None:
    """Record each merge of two file-name rooms as a study room alias (``merge_alias``)."""
    pairs = [
        (old_rooms[s].group_key, old_rooms[t].group_key)
        for s, t in sorted(merges.items())
        if old_rooms[s].group_key is not None and old_rooms[t].group_key is not None
    ]
    if not pairs:
        return
    study = await session.get(Study, study_id)
    if study is None:  # pragma: no cover - the rooms exist, so the study does
        raise validation_error(f"study {study_id} not found", E.CORRECT_STUDY_NOT_FOUND)
    aliases = dict(study.room_aliases or {})
    for source, target in pairs:
        assert source is not None and target is not None
        if source != target:
            aliases = merge_alias(aliases, source, target)
    study.room_aliases = aliases


def _targets(
    corrections: list[CorrectionInput],
    rows: dict[uuid.UUID, Any],
    allowed: frozenset[str],
    kind: str,
) -> dict[uuid.UUID, dict[str, Any]]:
    after: dict[uuid.UUID, dict[str, Any]] = {}
    for correction in corrections:
        target = parse_uuid(correction.entity_id, "entity_id")
        if target not in rows:
            raise validation_error(
                f"{kind} {target} is not in the rejected revision", E.CORRECT_TARGET_NOT_IN_REVISION
            )
        check_fields(kind, correction.after, allowed)
        after.setdefault(target, {}).update(correction.after)
    return after


async def _copy_room(
    repo: RoomRepository,
    old: Room,
    to_revision: int,
    room_after: dict[uuid.UUID, dict[str, Any]],
    adopted_key: str | None = None,
    recorder: _Recorder | None = None,
) -> uuid.UUID:
    changes = room_after.get(old.id, {})
    new = await repo.create(
        study_id=old.study_id,
        revision=to_revision,
        name=str(changes.get("name", old.name)),
        room_type=str(changes.get("room_type", old.room_type)),
        floor=stored_floor(changes["floor"]) if "floor" in changes else old.floor,
        source="manual" if changes else old.source,
        group_key=old.group_key if old.group_key is not None else adopted_key,
        carried_from=old.id,
    )
    if changes and recorder is not None:
        await recorder.record(
            "entity.corrected",
            entity_type="room",
            entity_id=new.id,
            corrected=("room", old.id),
            before={key: getattr(old, key) for key in changes if hasattr(old, key)},
            after=changes,
            carried_from=old.id,
        )
    return new.id


async def _copy_component(
    repo: RoomRepository,
    old: Component,
    to_revision: int,
    new_room_ids: dict[uuid.UUID, uuid.UUID],
    component_after: dict[uuid.UUID, dict[str, Any]],
    *,
    room_id: uuid.UUID | None = None,
    recorder: _Recorder | None = None,
    prices: Sequence[_PriceChange] = (),
) -> None:
    """Copy ``old`` with its corrections, into its room's copy or, for a moved photo's row,
    into ``room_id``'s. ``prices``: the unit prices set or cleared on it (module doc); a
    price alone leaves the row's identification as it was."""
    changes, _ = price_overrides.split(component_after.get(old.id, {}))
    source_room = room_id if room_id is not None else old.room_id
    old_raw = old.raw if isinstance(old.raw, dict) else {}
    raw = {**old_raw, CARRIED_FROM: str(old.id)}
    for change in prices:
        if change.record is None:
            raw.pop(change.key, None)
        else:
            raw[change.key] = change.record
    if changes:
        raw["corrected"] = sorted(changes)
    if "count" in changes:
        raw["count_before"] = raw.get("count")
        raw["count"] = changes["count"]
    new = await repo.add_component(
        study_id=old.study_id,
        revision=to_revision,
        document_id=old.document_id,
        room_id=new_room_ids.get(source_room) if source_room is not None else None,
        label=str(changes.get("label", old.label)),
        material=changes.get("material", old.material),
        attachment=changes.get("attachment", old.attachment),
        confidence=1.0 if changes else old.confidence,
        bbox=old.bbox,
        raw=raw,
    )
    if changes and recorder is not None:
        before = {
            key: (old_raw.get("count") if key == "count" else getattr(old, key, None))
            for key in changes
        }
        await recorder.record(
            "entity.corrected",
            entity_type="component",
            entity_id=new.id,
            corrected=("component", old.id),
            before=before,
            after=changes,
            carried_from=old.id,
        )
    if recorder is not None:
        for change in prices:
            previous = old_raw.get(change.key)
            await recorder.record(
                "entity.corrected",
                entity_type="component",
                entity_id=new.id,
                corrected=change.corrected,
                before={change.key: previous if isinstance(previous, dict) else None},
                after={change.key: change.record},
                carried_from=old.id,
                extra={
                    "level": change.level,
                    "asset_id": None if change.asset_id is None else str(change.asset_id),
                },
            )


@dataclass(frozen=True, slots=True)
class _PriceChange:
    """A unit price set (``record``) or cleared (None) on a component's copy: the raw key
    it is stored under, the correction it came from (``corrected``: type and target, for the
    event) and, for an asset's price, the asset."""

    level: price_overrides.Level
    key: str
    record: dict[str, Any] | None
    corrected: tuple[str, uuid.UUID]
    asset_id: uuid.UUID | None = None


async def _price_changes(
    session: AsyncSession,
    recorder: _Recorder,
    to_revision: int,
    component_corrections: Sequence[CorrectionInput],
    asset_prices: dict[uuid.UUID, tuple[uuid.UUID, CorrectionInput]],
    old_components: set[uuid.UUID],
) -> dict[uuid.UUID, list[_PriceChange]]:
    """``{old component id: its price changes}``: each component correction that sets or
    clears a unit price (the last one of a component wins) and each asset correction's, on
    its asset's component. The record names the correction row it came from (reviewer, time,
    reason) and the reviewer's display name now; without a stored row (an activity run
    with no API in front) the input's reason and the current time stand in."""
    wanted: dict[tuple[str, uuid.UUID], tuple[uuid.UUID, CorrectionInput, uuid.UUID | None]] = {}
    for correction in component_corrections:
        if price_overrides.has_price(correction.after):
            target = parse_uuid(correction.entity_id, "entity_id")
            wanted[("component", target)] = (target, correction, None)
    for component_id, (asset, correction) in asset_prices.items():
        wanted[("asset", asset)] = (component_id, correction, asset)
    changes: dict[uuid.UUID, list[_PriceChange]] = {}
    for (entity_type, entity_id), (component_id, correction, asset_id) in wanted.items():
        if component_id not in old_components:
            continue  # a removed row, or one the asset's revision no longer has
        rows = [
            row
            for row in await recorder.corrections(entity_type, entity_id)
            if isinstance(row.after, dict) and price_overrides.has_price(row.after)
        ]
        row = rows[-1] if rows else None
        after = row.after if row is not None else correction.after
        reason = (row.reason if row is not None else correction.reason) or ""
        by = row.reviewer_id if row is not None else None
        by_name = (
            None
            if by is None
            else await session.scalar(select(User.display_name).where(User.id == by))
        )
        level: price_overrides.Level = "asset" if asset_id is not None else "component"
        record = price_overrides.record(
            after,
            reason,
            level=level,
            by=by,
            by_name=by_name,
            at=row.created_at if row is not None else datetime.now(UTC),
            correction_id=None if row is None else row.id,
            revision=to_revision,
        )
        changes.setdefault(component_id, []).append(
            _PriceChange(
                level=level,
                key=price_overrides.KEYS[level],
                record=record,
                corrected=(entity_type, entity_id),
                asset_id=asset_id,
            )
        )
    return changes


async def _add_component(
    repo: RoomRepository,
    study_id: uuid.UUID,
    to_revision: int,
    room_id: uuid.UUID,
    corrected_room: uuid.UUID,
    after: dict[str, Any],
    recorder: _Recorder | None = None,
) -> None:
    """A component an engineer added to a room (module doc)."""
    material = str(after.get("material") or "unknown")
    attachment = str(after.get("attachment") or "unknown")
    new = await repo.add_component(
        study_id=study_id,
        revision=to_revision,
        document_id=None,
        room_id=room_id,
        label=str(after["label"]),
        material=optional_value(material),
        attachment=optional_value(attachment),
        confidence=1.0,
        bbox=None,
        raw={
            "source": ROOM_MANUAL_SOURCE,
            "count": after["count"],
            "material": material,
            "attachment": attachment,
            "room_from": str(corrected_room),
        },
    )
    if recorder is not None:
        await recorder.record(
            "entity.added",
            entity_type="component",
            entity_id=new.id,
            corrected=("room_component", corrected_room),
            before=None,
            after=after,
            extra={"room_id": str(room_id), "room_from_revision": str(corrected_room)},
        )
