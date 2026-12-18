"""``POST /v1/studies/{id}/decisions``: approve or reject a review stage (S1_SPEC section 5).

One transaction records the review, the corrections, the stage transition
(``DECISION_TRANSITIONS``) and a ``workflow_signal`` outbox row; the workflow is signalled
asynchronously from the outbox, hence 202. A decision for a stage the study is not at, or
for a revision that is not its current one, is 409 (stale). A decision for a gate the
workflow has not opened yet (the study is at the stage but ``processing``: since v0.9 the
photos run behind the appraisal review, so the rooms review opens later; or ``failed``) is
409 ``gate-not-open``; an approval that lands on the next review stage leaves the study
``processing`` until the workflow opens that gate. ``Idempotency-Key`` is
required: a retry with the same key and body replays the 202, and the key is also stored
on the review row as a second guard.

Correction targets are checked here, so the API does not accept a correction that the
workflow's update validator would refuse or that ``apply_corrections`` would drop: each
correction's ``entity_type`` must be one the decided stage accepts
(``basis.workflow.contracts.CORRECTION_TYPES``), and its ``entity_id`` must exist in the
study at the decided revision (``ReviewRepository.missing_targets``). Either failure is a
422 validation problem whose ``errors`` name the offending index
(``["body", "corrections", <i>, "entity_type" | "entity_id"]``). The type check runs
before anything is written. The existence check runs after the compare-and-set
transition, inside the same transaction, so a stale decision is still a 409 and the
targets are checked against the revision the study is verified to be at; a failure rolls
the whole transaction back and, like every validation failure, is not stored under the
idempotency key.

Count values (manual add, :mod:`basis.domain.counts`) are checked with the types, before
anything is written: a ``component`` ``count`` and a ``room_component``'s ``after`` (a
component added to the room named by ``entity_id``) that ``apply_corrections`` would refuse
are a 422 located at ``["body", "corrections", <i>, "after"]``.

Two gates for rooms (v0.12, patch ``components-gate-v1``): a study whose workflow has the
components gate (``studies.components_gate``) reviews the grouping at ``rooms_review``
(``room``, ``photo_room``: a photo moved to the room ``after.room_id``, which must be a room
of the decided revision, else 422 at ``after``) and the components at ``components_review``
(``component``, ``room_component``, ``photo``); a study without it keeps the single rooms
review (:func:`basis.workflow.contracts.correction_types`).

Removing a component row (``component_remove``, wherever ``component`` is accepted;
:mod:`basis.domain.removals`): ``entity_id`` is a component of the decided revision (a
reconciled inventory row, an engineer's added row or a photo's row), ``after`` is exactly
``{}`` and ``reason`` is required. Refused with a 422 naming the correction: a blank or
missing reason (``["body", "corrections", <i>, "reason"]``, ``correction_reason``), fields in
``after`` (``correction_value``), the same row removed twice or removed and corrected
(``correction_duplicate``), a row the rejection rebuilds anyway (an inventory row of a room
with a photo flagged for re-analysis in the same decision, or of a merged room, or a flagged
photo's own row: ``reconcile_rooms`` rebuilds those and corrections of rebuilt rows are not
carried; ``correction_rebuilt``), and the last inventory row of a reconciled room
(``correction_last_inventory``). It never touches a photo's detected objects
(``photo_objects``): deleting one of those is ``DELETE
/v1/studies/{id}/photos/{document_id}/objects/{object_id}``.

Adding an appraisal field (``extraction_field_add`` at the appraisal review;
:mod:`basis.extraction.added_fields`): ``entity_id`` is the extraction of the decided
revision, ``after`` a catalogue ``key``, exactly one value of the key's type, a ``page`` and
the printed ``evidence``; ``reason`` is required. A bad ``after`` is ``correction_value``
(a page past the PDF's page count included), a key the extraction already has
``correction_field_exists`` (correct it with ``extraction_field``), the same key twice
``correction_duplicate``.

A unit price (EVAL_REPORT 90, :mod:`basis.domain.price_overrides`, docs/api/OVERRIDES.md): an
``asset`` or ``component`` correction may carry ``unit_cost`` (dollars per takeoff unit to
the cent, above 0, at most 10,000,000; null clears an override) with ``unit_cost_source``
(1 to 300 characters, required with a number) and a required ``reason``. A bad value is
``correction_value`` at ``after``, a missing reason ``correction_reason`` at ``reason``, and
both are refused while ``UNIT_COST_OVERRIDE`` is off. A price on a concealed row of the
structure model (an asset with no component: its total is a share of the building's cost,
not a unit price) is ``correction_value`` at ``after``, checked with the targets.

A traced measurement (EVAL_REPORT 97, :mod:`basis.domain.traced`, docs/api/OVERRIDES.md
section 4): an ``asset`` correction may carry ``measurement``, the shape the engineer traced,
whose quantity the server computes. A bad one is ``correction_value`` at ``after`` with every
problem named (the activities check the same rules, ``E.CORRECT_MEASUREMENT``), and so is one
beside ``quantity``, ``quantity_unit`` or ``quantity_source``, one on another entity type,
and any while ``TRACED_MEASUREMENT`` is off; an ``image.document_id`` that is not a document
of the study is ``correction_target`` at ``after``, checked with the targets.

The checks that need no database run with the types, before anything is written; the
rebuilt, last-row, existing-key, page, concealed-row and measurement-document checks run
after the target check, in the same transaction, so a stale decision is still a 409.
"""

from __future__ import annotations

import asyncio
import functools
import uuid
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Final

from fastapi import Depends, Request, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.exceptions import ApplicationError

from basis.activities.corrections import check_quantity, measurement_problems
from basis.activities.draft_inputs import exterior_source, shell_options
from basis.activities.reprice_corrections import STUDY_TARGETED
from basis.api.idempotency import IDEMPOTENCY_HEADER, parse_idempotency_key
from basis.api.routes.common import problems, write_router
from basis.api.schemas.reviews import CorrectionIn, DecisionAccepted, DecisionIn, ReviewOut
from basis.api.users import CurrentUserDep, study_access
from basis.config import Settings
from basis.db.enums import OrgRole, Stage
from basis.db.models import Asset, Document, Study, Takeoff
from basis.db.repositories import CorrectionInput, ReviewRepository, VisibleStudy
from basis.db.repositories.extraction import ExtractionRepository
from basis.db.repositories.room import RoomRepository
from basis.db.session import SessionDep
from basis.domain import (
    component_age,
    price_overrides,
    removals,
    renovations,
    site_items,
    traced,
)
from basis.domain import measure_drafts as md
from basis.domain.counts import count_problem, material_problem, room_component_problems
from basis.domain.rooms import room_field_problems
from basis.errors.codes import E
from basis.extraction import added_fields
from basis.workflow.contracts import correction_types

DECISION_ROLE: Final = OrgRole.ENGINEER
# Pydantic-style error ``type`` values of the two correction checks.
CORRECTION_TYPE_ERROR: Final = "correction_type"
CORRECTION_TARGET_ERROR: Final = "correction_target"
CORRECTION_VALUE_ERROR: Final = "correction_value"
APPROVAL_CORRECTIONS_ERROR: Final = "approval_with_corrections"
CORRECTION_REASON_ERROR: Final = "correction_reason"
CORRECTION_DUPLICATE_ERROR: Final = "correction_duplicate"
CORRECTION_REBUILT_ERROR: Final = "correction_rebuilt"
CORRECTION_LAST_INVENTORY_ERROR: Final = "correction_last_inventory"
CORRECTION_FIELD_EXISTS_ERROR: Final = "correction_field_exists"
FIELD_ADD: Final = "extraction_field_add"
# The correction types that remove or add a row: engineer evidence, so a reason is required.
REASON_REQUIRED: Final = frozenset({removals.COMPONENT_REMOVE, FIELD_ADD})

writes = write_router(tags=["reviews"])


def _correction_error(index: int, member: str, message: str, kind: str) -> dict[str, Any]:
    return {"loc": ("body", "corrections", index, member), "msg": message, "type": kind}


def check_correction_types(
    stage: str, corrections: Sequence[CorrectionIn], *, components_gate: bool = True
) -> None:
    """422 naming every correction whose type the decided stage does not accept (in the
    study's flow: ``components_gate``)."""
    # The assets rebuild (``reprice``, ``structure_model``) is recorded by
    # ``POST .../assets/reprice`` only, after its impact preview and fingerprint check.
    allowed = correction_types(stage, components_gate=components_gate) - STUDY_TARGETED
    errors = [
        _correction_error(
            index,
            "entity_type",
            f"{item.entity_type!r} corrections are requested with POST "
            "/v1/studies/{id}/assets/reprice (after its preview)"
            if item.entity_type in STUDY_TARGETED
            else f"{stage} does not accept {item.entity_type!r} corrections "
            f"(allowed: {', '.join(sorted(allowed))})",
            CORRECTION_TYPE_ERROR,
        )
        for index, item in enumerate(corrections)
        if item.entity_type not in allowed
    ]
    if errors:
        raise RequestValidationError(errors)


async def check_correction_targets(
    reviews: ReviewRepository,
    study: VisibleStudy,
    revision: int,
    corrections: Sequence[CorrectionIn],
) -> None:
    """422 naming every correction whose target is not in the study at ``revision`` (and
    every ``photo_room`` whose ``after.room_id`` is not a room of it)."""
    if not corrections:
        return
    moves = {
        index: uuid.UUID(str(item.after["room_id"]))
        for index, item in enumerate(corrections)
        if item.entity_type == "photo_room"
    }
    missing = await reviews.missing_targets(
        study.study.id,
        revision,
        [(item.entity_type, item.entity_id) for item in corrections]
        + [("room", room_id) for room_id in moves.values()],
    )
    errors = [
        _correction_error(
            index,
            "entity_id",
            f"{item.entity_type} {item.entity_id} is not in revision {revision} of this study",
            CORRECTION_TARGET_ERROR,
        )
        for index, item in enumerate(corrections)
        if (item.entity_type, item.entity_id) in missing
    ] + [
        _correction_error(
            index,
            "after",
            f"room {room_id} is not in revision {revision} of this study",
            CORRECTION_TARGET_ERROR,
        )
        for index, room_id in moves.items()
        if ("room", room_id) in missing
    ]
    if errors:
        raise RequestValidationError(errors)


def check_correction_values(
    corrections: Sequence[CorrectionIn],
    *,
    unit_cost_override: bool = True,
    traced_measurement: bool = True,
    facade_measure: bool = False,
    raised_measure: bool = False,
    facade_no_lens: bool = False,
) -> None:
    """422 naming every count the rooms review would refuse (:mod:`basis.domain.counts`): a
    ``component`` ``count`` that is not a whole number from 1 or ``material`` that is not one
    of the vocabulary's (the message lists them), or a ``room_component`` that
    is not a known label with a count (and known material and attachment), and a
    ``photo_room`` that is not exactly a ``room_id`` UUID, and a ``room`` whose ``name``,
    ``room_type`` or ``floor`` it could not store (:mod:`basis.domain.rooms`). Refused here, because
    ``apply_corrections`` refusing one would start the next revision without any of the
    rejection's corrections. A unit price on an ``asset`` or ``component`` correction is
    checked here too (module doc), and refused outright when ``unit_cost_override`` (the
    ``UNIT_COST_OVERRIDE`` setting) is off; so is a traced measurement
    (:func:`measurement_errors`, ``traced_measurement``: the ``TRACED_MEASUREMENT`` setting;
    ``facade_measure``: ``GEO_FACADE``; ``raised_measure``: ``MEASURE_RAISED_PLANE``;
    ``facade_no_lens``: ``GEO_FACADE_NO_LENS``)."""
    errors = []
    for index, item in enumerate(corrections):
        errors += unit_cost_errors(index, item, enabled=unit_cost_override)
        errors += measurement_errors(
            index,
            item,
            enabled=traced_measurement,
            facade=facade_measure,
            raised=raised_measure,
            no_lens=facade_no_lens,
        )
        errors += annotation_errors(index, item)
        problems: list[str] = []
        if item.entity_type == "component":
            found = [
                count_problem(item.after["count"]) if "count" in item.after else None,
                # EVAL_REPORT 117: the cost table prices by the material, so it is one of
                # the vocabulary's (the 422 lists them), never free text.
                material_problem(item.after["material"]) if "material" in item.after else None,
            ]
            problems = [p for p in found if p is not None]
        elif item.entity_type == "room_component":
            problems = room_component_problems(item.after)
        elif item.entity_type == "photo_room" and not _is_move(item.after):
            problems = ["a photo_room correction takes exactly a room_id (a room id)"]
        elif item.entity_type == "room":
            problems = room_field_problems(item.after)
        elif item.entity_type == "asset" and traced.MEASUREMENT not in item.after:
            problems = quantity_problems(item.after)
        errors += [
            _correction_error(index, "after", problem, CORRECTION_VALUE_ERROR)
            for problem in problems
        ]
    if errors:
        raise RequestValidationError(errors)


async def check_values(corrections: Sequence[CorrectionIn], settings: Settings) -> None:
    """:func:`check_correction_values` with the deployment's settings; on a thread when a
    correction carries a traced measurement (its checks compare every pair of a ring's edges:
    tens of milliseconds at the point cap, EVAL_REPORT 97), so the event loop keeps serving."""
    check = functools.partial(
        check_correction_values,
        corrections,
        unit_cost_override=settings.unit_cost_override,
        traced_measurement=settings.traced_measurement,
        facade_measure=settings.geo_facade,
        raised_measure=settings.measure_raised_plane,
        facade_no_lens=settings.geo_facade_no_lens,
    )
    if any(traced.MEASUREMENT in item.after for item in corrections):
        await asyncio.to_thread(check)
    else:
        check()


async def check_measurement_buildings(
    session: AsyncSession,
    study_id: uuid.UUID,
    corrections: Sequence[CorrectionIn],
    settings: Settings,
) -> None:
    """422 naming every facade measurement whose ``facade.building`` names a public records
    gather (``gather_id``) and is not the walls of this study's building shell (EVAL_REPORT
    157): the gather must be the one the exterior drafts would use, and the walls' length,
    their height and the draft's error must be that shell's own
    (:func:`basis.domain.measure_drafts.building_walls`, under the deployment's draft
    settings). So a quantity that says it is completed from the lidar is. A ``building``
    without ``gather_id`` is the engineer's own figures and is not checked here."""
    named: dict[int, Mapping[str, Any]] = {}
    for index, item in enumerate(corrections):
        value = item.after.get(traced.MEASUREMENT) if item.entity_type == "asset" else None
        facade = value.get(traced.FACADE) if isinstance(value, dict) else None
        building = facade.get("building") if isinstance(facade, dict) else None
        if isinstance(building, dict) and building.get("gather_id") is not None:
            named[index] = building
    if not named:
        return
    source, why = await exterior_source(session, study_id)
    walls: md.BuildingWalls | str | None = None
    if source is not None:
        walls = md.building_walls(
            source,
            cut_roof=settings.measure_drafts_cut_roof,
            size_check=settings.measure_drafts_size_check,
            wall_height=settings.measure_drafts_wall_height,
            shape_check=settings.measure_drafts_shape_check,
            overhead_check=settings.measure_drafts_overhead_check,
        )
    errors: list[dict[str, Any]] = []
    where = "measurement.facade.building"
    for index, building in named.items():
        kind = CORRECTION_TARGET_ERROR
        if walls is None:
            problem: str | None = (
                f"{where}.gather_id: the study has no building shell to take the walls from ({why})"
            )
        elif isinstance(walls, str):
            problem = f"{where}: the study's building shell gives no walls ({walls})"
        elif str(building["gather_id"]).lower() != walls.gather_id.lower():
            problem = (
                f"{where}.gather_id is not the public records gather the study's building "
                f"shell is from ({walls.gather_id})"
            )
        else:
            differs = walls.differs(building)
            problem, kind = (
                None if differs is None else f"{where}.{differs}",
                CORRECTION_VALUE_ERROR,
            )
        if problem is not None:
            errors.append(_correction_error(index, "after", problem, kind))
    if errors:
        raise RequestValidationError(errors)


def _facade_walls(value: Any) -> list[tuple[str, Mapping[str, Any], str | None]]:
    """A facade measurement's walls that name a side (EVAL_REPORT 186): ``(where, side, the
    photo's document id)``, the first wall, then each of ``other_walls``."""
    if not isinstance(value, dict) or value.get("space") != traced.FACADE:
        return []
    body = value.get(traced.FACADE)
    if not isinstance(body, dict):
        return []
    image = value.get("image")
    first = image.get("document_id") if isinstance(image, dict) else None
    out: list[tuple[str, Mapping[str, Any], str | None]] = []
    if isinstance(body.get("side"), dict):
        out.append(("measurement.facade.side", body["side"], first))
    for k, wall in enumerate(body.get("other_walls") or []):
        if isinstance(wall, dict) and isinstance(wall.get("side"), dict):
            other = wall.get("image")
            doc = other.get("document_id") if isinstance(other, dict) else None
            out.append((f"measurement.facade.other_walls[{k}].side", wall["side"], doc))
    return out


async def check_measurement_sides(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    corrections: Sequence[CorrectionIn],
    settings: Settings,
) -> None:
    """422 naming every facade wall whose ``side`` (EVAL_REPORT 186) is not this study's: a
    side that names a gather must be that side of the shell the exterior drafts use, its
    width, its own height and the lidar's date the shell's own
    (:func:`basis.domain.measure_drafts.side_rulers`, under the deployment's draft settings);
    a wall tied by ``street side`` or ``compass word`` must be on a photo whose group's name
    ties to that side (:func:`basis.geo.photo_walls.tie`, the street picture's camera giving
    the front). A side without ``gather_id`` is the engineer's own figures, and ``tied_by``
    ``engineer`` the engineer's own choice of side: neither is checked here."""
    from basis.api.routes.property_public import street_camera
    from basis.geo import photo_walls

    named: list[tuple[int, str, Mapping[str, Any], str | None]] = []
    for index, item in enumerate(corrections):
        if item.entity_type != "asset":
            continue
        for where, side, document in _facade_walls(item.after.get(traced.MEASUREMENT)):
            if side.get("gather_id") is not None or side.get("tied_by") in (
                "street side",
                "compass word",
            ):
                named.append((index, where, side, document))
    if not named:
        return
    source, why = await exterior_source(session, study_id)
    rulers: dict[str, md.SideRuler] | str | None = None
    if source is not None:
        rulers = md.side_rulers(source, **shell_options(settings))
    ring = None if source is None else source.shell.get("wall_outline")
    front: Any = None
    walls_m: list[tuple[float, float]] = []
    if any(s.get("tied_by") != "engineer" for _, _, s, _ in named) and isinstance(ring, list):
        camera, _ = await street_camera(session, study_id)
        if camera is None:
            walls_m = md.wall_ring_m(ring)
            front = photo_walls.street_side(walls_m, None)
        else:
            *walls_m, point = md.wall_ring_m(ring, camera)
            front = photo_walls.street_side(walls_m, point)
    errors: list[dict[str, Any]] = []
    for index, where, side, document in named:
        problem: str | None = None
        kind = CORRECTION_VALUE_ERROR
        if side.get("gather_id") is not None:
            if rulers is None:
                problem = (
                    f"{where}.gather_id: the study has no building shell to take the side "
                    f"from ({why})"
                )
                kind = CORRECTION_TARGET_ERROR
            elif isinstance(rulers, str):
                problem = f"{where}: the study's building shell gives no sides ({rulers})"
                kind = CORRECTION_TARGET_ERROR
            else:
                mine = rulers.get(str(side.get("side")))
                if str(side["gather_id"]).lower() != source.gather_id.lower():  # type: ignore[union-attr]
                    problem = (
                        f"{where}.gather_id is not the public records gather the study's "
                        f"building shell is from ({source.gather_id})"  # type: ignore[union-attr]
                    )
                    kind = CORRECTION_TARGET_ERROR
                elif mine is None:
                    problem = (
                        f"{where}.side: the study's building shell has no {side.get('side')} "
                        f"side (it has {', '.join(sorted(rulers))})"
                    )
                else:
                    differs = mine.differs(side)
                    problem = None if differs is None else f"{where}.{differs}"
        if problem is None and side.get("tied_by") in ("street side", "compass word"):
            problem = await _tie_problem(
                session, study_id, revision, where, side, document, walls_m, front
            )
        if problem is not None:
            errors.append(_correction_error(index, "after", problem, kind))
    if errors:
        raise RequestValidationError(errors)


async def _tie_problem(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    where: str,
    side: Mapping[str, Any],
    document: str | None,
    walls_m: Sequence[tuple[float, float]],
    front: Any,
) -> str | None:
    """Why a wall said to be tied by its photo's group name is not (None when it is)."""
    from basis.db.models import PhotoRoom, Room
    from basis.geo import photo_walls

    if len(walls_m) < 3:
        return f"{where}.tied_by: the study has no building shell to tie the photo to"
    try:
        doc_id = uuid.UUID(str(document))
    except ValueError:
        return f"{where}.tied_by: the wall names no photo of this study"
    name = await session.scalar(
        select(Room.name)
        .join(PhotoRoom, PhotoRoom.room_id == Room.id)
        .where(
            PhotoRoom.study_id == study_id,
            PhotoRoom.document_id == doc_id,
            PhotoRoom.revision == revision,
            Room.room_type == "exterior",
        )
    )
    if name is None:
        return (
            f"{where}.tied_by: the photo is in no outside photo group of revision "
            f"{revision}, so no group name ties it; send tied_by engineer for your own "
            "choice of side"
        )
    known = front if front is not None and front.side is not None else None
    tied = photo_walls.tie(name, walls_m, known)
    if tied is None:
        why = photo_walls.untied(name, walls_m, known) or "no side"
        return (
            f"{where}.tied_by: the photo's group '{name}' ties to no side ({why}); send "
            "tied_by engineer for your own choice of side"
        )
    if tied.side != side.get("side"):
        return (
            f"{where}.side: the photo's group '{name}' ties to the {tied.side} side, not the "
            f"{side.get('side')}; send tied_by engineer to measure it as another side"
        )
    if tied.tied_by != side.get("tied_by"):
        return f"{where}.tied_by must be {tied.tied_by}: that is how '{name}' ties to the side"
    return None


def unit_cost_errors(index: int, item: CorrectionIn, *, enabled: bool) -> list[dict[str, Any]]:
    """The 422 entries of a correction's unit price (none when it carries none)."""
    if item.entity_type not in ("asset", "component") or not price_overrides.has_price(item.after):
        return []
    if not enabled:
        return [
            _correction_error(
                index,
                "after",
                "unit price overrides are turned off on this deployment (GET /v1/capabilities)",
                CORRECTION_VALUE_ERROR,
            )
        ]
    errors = [
        _correction_error(index, "after", problem, CORRECTION_VALUE_ERROR)
        for problem in price_overrides.problems(item.after, "-")
    ]
    if item.reason is None or not item.reason.strip():
        errors.append(
            _correction_error(
                index,
                "reason",
                "a unit price override needs a reason",
                CORRECTION_REASON_ERROR,
            )
        )
    return errors


def measurement_errors(
    index: int,
    item: CorrectionIn,
    *,
    enabled: bool,
    facade: bool = False,
    raised: bool = False,
    no_lens: bool = False,
) -> list[dict[str, Any]]:
    """The 422 entries of a correction's traced measurement (none when it carries none). A
    measurement in space ``facade`` (EVAL_REPORT 111) also needs ``GEO_FACADE``; one that
    carries ``raised``, or whose ``original`` does (EVAL_REPORT 128.1, 129.4), also needs
    ``MEASURE_RAISED_PLANE``; a facade any of whose walls (or its original's) carries
    ``no_lens`` (EVAL_REPORT 187) also needs ``GEO_FACADE_NO_LENS``."""
    if traced.MEASUREMENT not in item.after:
        return []
    value = item.after[traced.MEASUREMENT]
    is_facade = isinstance(value, dict) and value.get("space") == traced.FACADE
    is_raised = _carries_raised(value)
    is_no_lens = _carries_no_lens(value)
    if item.entity_type != "asset":
        problems = [
            f"measurement is an asset correction's field (the assets review); a "
            f"{item.entity_type} correction cannot carry it"
        ]
    elif not enabled:
        problems = ["traced measurements are turned off on this deployment (GET /v1/capabilities)"]
    elif is_facade and not facade:
        problems = [
            "facade measurements are turned off on this deployment (GET /v1/capabilities "
            "facade_measure)"
        ]
    elif is_raised and not raised:
        problems = [
            "raised-plane measurements are turned off on this deployment (GET /v1/capabilities "
            "raised_measure)"
        ]
    elif is_no_lens and not no_lens:
        problems = [
            "sizing a wall photo without its lens is turned off on this deployment (GET "
            "/v1/capabilities facade_no_lens)"
        ]
    else:
        problems = measurement_problems(item.after)
    return [
        _correction_error(index, "after", problem, CORRECTION_VALUE_ERROR) for problem in problems
    ]


def _carries_no_lens(value: Any) -> bool:
    """Whether a facade measurement, or the original it keeps, has a wall (the first or one of
    ``other_walls``) carrying ``no_lens``, whatever its value (a bad value is refused only
    where the method may be asked for at all)."""
    if not isinstance(value, dict):
        return False
    for body in (value, value.get("original")):
        facade = body.get(traced.FACADE) if isinstance(body, dict) else None
        if not isinstance(facade, dict):
            continue
        others = facade.get("other_walls")
        walls = [facade, *(others if isinstance(others, list) else [])]
        if any(isinstance(w, dict) and w.get("no_lens") is not None for w in walls):
            return True
    return False


def _carries_raised(value: Any) -> bool:
    """Whether a measurement body, or the original it keeps, carries a raised plane."""
    if not isinstance(value, dict):
        return False
    original = value.get("original")
    return value.get(traced.RAISED) is not None or (
        isinstance(original, dict) and original.get(traced.RAISED) is not None
    )


async def check_measurement_targets(
    session: AsyncSession, study_id: uuid.UUID, corrections: Sequence[CorrectionIn]
) -> None:
    """422 naming every asset correction whose measurement's ``image.document_id`` is not a
    document of this study. Runs after the target check (the values were checked before)."""
    named: list[tuple[int, str, uuid.UUID]] = []
    for index, item in enumerate(corrections):
        value = item.after.get(traced.MEASUREMENT) if item.entity_type == "asset" else None
        image = value.get("image") if isinstance(value, dict) else None
        places: list[tuple[str, Any]] = [
            ("measurement.image", image.get("document_id") if isinstance(image, dict) else None)
        ]
        body = value.get(traced.FACADE) if isinstance(value, dict) else None
        others = body.get("other_walls") if isinstance(body, dict) else None
        # The walls measured on other photos (EVAL_REPORT 186) name their photos too.
        for k, wall in enumerate(others if isinstance(others, list) else []):
            other = wall.get("image") if isinstance(wall, dict) else None
            raw_other = other.get("document_id") if isinstance(other, dict) else None
            places.append((f"measurement.facade.other_walls[{k}].image", raw_other))
        for where, raw in places:
            if isinstance(raw, str):
                try:
                    named.append((index, where, uuid.UUID(raw)))
                except ValueError:  # pragma: no cover - refused with the values
                    continue
    if not named:
        return
    found = set(
        (
            await session.scalars(
                select(Document.id).where(
                    Document.study_id == study_id,
                    Document.id.in_(list({d for _, _, d in named})),
                )
            )
        ).all()
    )
    errors = [
        _correction_error(
            index,
            "after",
            f"{where}.document_id {document_id} is not a document of this study",
            CORRECTION_TARGET_ERROR,
        )
        for index, where, document_id in named
        if document_id not in found
    ]
    if errors:
        raise RequestValidationError(errors)


def annotation_errors(index: int, item: CorrectionIn) -> list[dict[str, Any]]:
    """The 422 entries of an ``asset`` correction's age or removal (EVAL_REPORT 102; none when
    it carries neither): the value problems at ``after``, a missing reason at ``reason``."""
    if item.entity_type != "asset":
        return []
    found: list[str] = []
    if component_age.has_age(item.after):
        found += component_age.problems(item.after, "-")
    if renovations.has_removal(item.after):
        found += renovations.removal_problems(item.after, "-")
    # The row's link to another row (EVAL_REPORT 119): the values; the target is checked
    # against the revision by :func:`check_item_link_targets`.
    found += site_items.problems(item.after)
    errors = [_correction_error(index, "after", p, CORRECTION_VALUE_ERROR) for p in found]
    carries = component_age.has_age(item.after) or renovations.has_removal(item.after)
    if carries and (item.reason is None or not item.reason.strip()):
        errors.append(
            _correction_error(
                index,
                "reason",
                "a component age or a removal needs a reason (what it rests on)",
                CORRECTION_REASON_ERROR,
            )
        )
    return errors


async def check_removal_projects(
    session: AsyncSession, study_id: uuid.UUID, corrections: Sequence[CorrectionIn]
) -> None:
    """422 naming every removal whose project the study's renovations do not list (an
    ``after_service`` project: a before-service one replaced nothing that was in service)."""
    named = {
        index: item.after.get(renovations.REMOVED_BY_PROJECT)
        for index, item in enumerate(corrections)
        if item.entity_type == "asset"
        and isinstance(item.after.get(renovations.REMOVED_BY_PROJECT), str)
    }
    if not named:
        return
    study = await session.get(Study, study_id)
    document = None if study is None else study.renovations
    keys = (
        set()
        if document is None
        else {p.key for p in document.projects if p.kind == "after_service"}
    )
    errors = [
        _correction_error(
            index,
            "after",
            f"removed_by_project {key!r} is not an after-service project of this study's "
            "renovations (PUT /v1/studies/{id}/renovations)",
            CORRECTION_VALUE_ERROR,
        )
        for index, key in named.items()
        if key not in keys
    ]
    if errors:
        raise RequestValidationError(errors)


async def check_unit_cost_targets(
    session: AsyncSession, study_id: uuid.UUID, corrections: Sequence[CorrectionIn]
) -> None:
    """422 naming every asset correction that prices a concealed row of the structure model
    (no component: its total is a share of the building's cost, not a unit price). Runs
    after the target check."""
    priced = {
        index: item.entity_id
        for index, item in enumerate(corrections)
        if item.entity_type == "asset" and price_overrides.has_price(item.after)
    }
    if not priced:
        return
    concealed = set(
        (
            await session.scalars(
                select(Asset.id).where(
                    Asset.study_id == study_id,
                    Asset.id.in_(list(priced.values())),
                    Asset.component_id.is_(None),
                )
            )
        ).all()
    )
    errors = [
        _correction_error(
            index,
            "after",
            f"asset {asset_id} is a concealed row of the structure model: its total is a share "
            "of the building's replacement cost, not a unit price; correct the square-foot "
            "model instead (POST /v1/studies/{id}/assets/reprice)",
            CORRECTION_VALUE_ERROR,
        )
        for index, asset_id in priced.items()
        if asset_id in concealed
    ]
    if errors:
        raise RequestValidationError(errors)


async def check_item_link_targets(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    corrections: Sequence[CorrectionIn],
    renovations_doc: renovations.StudyRenovations | None = None,
) -> None:
    """422 naming every asset correction whose link cannot be applied or would do nothing
    (EVAL_REPORT 119, :mod:`basis.domain.site_items`): the corrected row is a row of the
    building model (it has no component; its total is a share of the building), or
    ``same_item_as`` names the row itself, an asset that is not in the decided revision, a row
    of the building model, a row this same decision removes (``component_remove``), a row
    that, with the links already standing and this decision's, leads back to the row itself
    (A is B's item and B is A's), or a row of another schedule (a renovation project's row
    and the acquisition's: the report folds a row only into a line of its own schedule).
    Runs after the target check (the values were checked before)."""
    linked = {
        index: item
        for index, item in enumerate(corrections)
        if item.entity_type == "asset" and site_items.has_link(item.after)
    }
    if not linked:
        return
    named: dict[int, uuid.UUID] = {}
    for index, item in linked.items():
        link = site_items.link_of(item.after)
        if link is not None and link.target is not None:
            named[index] = link.target
    wanted = {item.entity_id for item in linked.values()} | set(named.values())
    found = await session.execute(
        select(Asset.id, Asset.component_id).where(
            Asset.study_id == study_id, Asset.revision == revision, Asset.id.in_(list(wanted))
        )
    )
    component_of = dict(found.tuples().all())
    removed = {
        item.entity_id for item in corrections if item.entity_type == removals.COMPONENT_REMOVE
    }
    errors: list[dict[str, Any]] = []
    sound: dict[int, tuple[uuid.UUID, uuid.UUID]] = {}  # index -> (row, the row it names)
    for index, item in linked.items():
        own = component_of.get(item.entity_id)
        if own is None:
            errors.append(
                _correction_error(
                    index,
                    "after",
                    f"asset {item.entity_id} is a row of the building model, not a row of the "
                    "photographs: it is not another row's item and cannot be split from one",
                    CORRECTION_VALUE_ERROR,
                )
            )
            continue
        target = named.get(index)
        if target is None:
            continue
        if target == item.entity_id:
            problem = f"{site_items.SAME_ITEM_AS} names the row itself"
        elif target not in component_of:
            problem = (
                f"{site_items.SAME_ITEM_AS} {target} is not an asset of revision {revision} "
                "of this study"
            )
        elif (other := component_of[target]) is None:
            problem = (
                f"{site_items.SAME_ITEM_AS} {target} is a row of the building model, not a row "
                "of the photographs"
            )
        elif other in removed:
            problem = (
                f"{site_items.SAME_ITEM_AS} {target} is a row this decision removes "
                "(component_remove): the link would have nothing to name; keep the row or "
                "name another"
            )
        else:
            sound[index] = (own, other)
            continue
        errors.append(_correction_error(index, "after", problem, CORRECTION_TARGET_ERROR))
    if sound:
        errors += await _link_graph_errors(
            session, study_id, revision, corrections, component_of, sound, renovations_doc
        )
    if errors:
        raise RequestValidationError(errors)


async def _link_graph_errors(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    corrections: Sequence[CorrectionIn],
    component_of: Mapping[uuid.UUID, uuid.UUID | None],
    sound: Mapping[int, tuple[uuid.UUID, uuid.UUID]],
    renovations_doc: renovations.StudyRenovations | None,
) -> list[dict[str, Any]]:
    """The 422 entries of links that are each well formed and together do nothing: a circle
    (with the links standing on the decided revision's rows and this decision's other
    changes), and a link across two schedules. ``sound``: ``index -> (the row's component,
    the component it names)``."""
    # The links standing on the decided revision, by component.
    standing = await session.execute(
        select(Asset.component_id, Takeoff.inputs)
        .join(Takeoff, Takeoff.asset_id == Asset.id)
        .where(
            Asset.study_id == study_id,
            Asset.revision == revision,
            Asset.component_id.is_not(None),
        )
    )
    edges: dict[uuid.UUID, uuid.UUID] = {}
    for component_id, inputs in standing.tuples():
        record = inputs.get(site_items.LINK_INPUT) if isinstance(inputs, dict) else None
        target = record.get("same_as_component") if isinstance(record, dict) else None
        if component_id is not None and isinstance(target, str):
            try:
                edges[component_id] = uuid.UUID(target)
            except ValueError:
                continue
    # This decision's changes on top: a link replaces, a split, a clear or a reset removes.
    for item in corrections:
        if item.entity_type != "asset":
            continue
        component = component_of.get(item.entity_id)
        if component is None:
            continue
        if "reset" in item.after or site_items.has_link(item.after):
            edges.pop(component, None)
    for own, other in sound.values():
        edges[own] = other
    errors: list[dict[str, Any]] = []
    for index, (own, _other) in sound.items():
        at, seen = edges.get(own), {own}
        while at is not None and at not in seen:
            seen.add(at)
            at = edges.get(at)
        if at == own:
            errors.append(
                _correction_error(
                    index,
                    "after",
                    f"{site_items.SAME_ITEM_AS} leads back to the row itself through the "
                    "other rows' links (a circle: each row is another's item and none carries "
                    "it); link the rows to one row that carries the item",
                    CORRECTION_TARGET_ERROR,
                )
            )
    if renovations_doc is not None:
        repo = RoomRepository(session)
        room_photos: dict[uuid.UUID, list[uuid.UUID]] = {}
        for assignment in await repo.photo_rooms(study_id, revision):
            room_photos.setdefault(assignment.room_id, []).append(assignment.document_id)
        projects = renovations.membership(
            [(c.id, c.document_id, c.room_id) for c in await repo.components(study_id, revision)],
            room_photos,
            renovations_doc.photo_projects(),
        ).projects
        for index, (own, other) in sound.items():
            if projects.get(own) != projects.get(other):
                errors.append(
                    _correction_error(
                        index,
                        "after",
                        f"{site_items.SAME_ITEM_AS} names a row of another schedule (a "
                        "renovation project's rows and the acquisition's are scheduled apart): "
                        "a row is folded only into a line of its own schedule",
                        CORRECTION_TARGET_ERROR,
                    )
                )
    return errors


def quantity_problems(after: dict[str, Any]) -> list[str]:
    """The asset correction's measured quantity (EVAL_REPORT 78) as ``process_assets`` would
    refuse it: refused here so the rejection's other corrections are not lost with it."""
    try:
        check_quantity(after)
    except ApplicationError as exc:
        return [str(exc.message).split(" [BASIS-")[0]]
    return []


def _is_move(after: dict[str, Any]) -> bool:
    if set(after) != {"room_id"} or not isinstance(after["room_id"], str):
        return False
    try:
        uuid.UUID(after["room_id"])
    except ValueError:
        return False
    return True


def check_removals_and_additions(corrections: Sequence[CorrectionIn]) -> None:
    """422 naming every ``component_remove`` and ``extraction_field_add`` the workflow would
    refuse on its face (module doc): a missing reason, a bad ``after``, a duplicate. Needs
    no database, so it runs before anything is written."""
    errors: list[dict[str, Any]] = []
    removed: set[uuid.UUID] = set()
    corrected = {item.entity_id for item in corrections if item.entity_type == "component"}
    added: set[tuple[uuid.UUID, str]] = set()
    for index, item in enumerate(corrections):
        if item.entity_type not in REASON_REQUIRED:
            continue
        if item.reason is None or not item.reason.strip():
            errors.append(
                _correction_error(
                    index,
                    "reason",
                    f"a {item.entity_type} correction needs a reason (it removes or adds a row)",
                    CORRECTION_REASON_ERROR,
                )
            )
        if item.entity_type == removals.COMPONENT_REMOVE:
            if item.after:
                errors.append(
                    _correction_error(
                        index,
                        "after",
                        "a component_remove correction takes no fields (after must be {})",
                        CORRECTION_VALUE_ERROR,
                    )
                )
            if item.entity_id in removed or item.entity_id in corrected:
                errors.append(
                    _correction_error(
                        index,
                        "entity_id",
                        f"component {item.entity_id} is already removed or corrected by this "
                        "decision; send one correction per row",
                        CORRECTION_DUPLICATE_ERROR,
                    )
                )
            removed.add(item.entity_id)
            continue
        problems = added_fields.problems(item.after)
        errors += [
            _correction_error(index, "after", problem.message, CORRECTION_VALUE_ERROR)
            for problem in problems
        ]
        key = item.after.get(added_fields.KEY)
        if not problems and isinstance(key, str):
            if (item.entity_id, key) in added:
                errors.append(
                    _correction_error(
                        index,
                        "after",
                        f"{key} is already added to extraction {item.entity_id} by this decision",
                        CORRECTION_DUPLICATE_ERROR,
                    )
                )
            added.add((item.entity_id, key))
    if errors:
        raise RequestValidationError(errors)


async def check_removal_targets(
    session: AsyncSession, study_id: uuid.UUID, revision: int, corrections: Sequence[CorrectionIn]
) -> None:
    """422 naming every ``component_remove`` that the rejection would undo
    (:mod:`basis.domain.removals`): a row it rebuilds (an inventory row of a room with a photo
    flagged by this decision or of a merged room, a flagged photo's row), and the last
    inventory row of a reconciled room. Runs after the targets are known to exist."""
    indexed = [
        (index, item)
        for index, item in enumerate(corrections)
        if item.entity_type == removals.COMPONENT_REMOVE
    ]
    if not indexed:
        return
    repo = RoomRepository(session)
    rows = {c.id: removals.as_row(c) for c in await repo.components(study_id, revision)}
    assignments = await repo.photo_rooms(study_id, revision)
    room_of_photo = {pr.document_id: pr.room_id for pr in assignments}
    flagged = {item.entity_id for item in corrections if item.entity_type == "photo"}
    merged: set[uuid.UUID] = set()
    for item in corrections:
        if item.entity_type == "room" and "merge_into" in item.after:
            merged.add(item.entity_id)
            try:
                merged.add(uuid.UUID(str(item.after["merge_into"])))
            except ValueError:
                pass  # apply_corrections refuses the merge itself
    rebuilt = removals.rebuilt_rooms(flagged, room_of_photo, merged)
    emptied = removals.emptied_rooms(rows.values(), {item.entity_id for _, item in indexed})
    # At the assets review a row can be removed or its asset corrected, not both: the
    # correction would have nothing to apply to.
    asset_ids = [item.entity_id for item in corrections if item.entity_type == "asset"]
    corrected_by_asset: dict[uuid.UUID, uuid.UUID] = {}
    if asset_ids:
        found = await session.execute(
            select(Asset.component_id, Asset.id).where(
                Asset.study_id == study_id,
                Asset.revision == revision,
                Asset.id.in_(asset_ids),
                Asset.component_id.is_not(None),
            )
        )
        corrected_by_asset = {
            component_id: asset_id
            for component_id, asset_id in found.tuples()
            if component_id is not None
        }
    errors: list[dict[str, Any]] = []
    for index, item in indexed:
        row = rows.get(item.entity_id)
        if row is None:  # pragma: no cover - the target check ran first
            continue
        if item.entity_id in corrected_by_asset:
            errors.append(
                _correction_error(
                    index,
                    "entity_id",
                    f"component {item.entity_id} is removed by this decision and its asset "
                    f"{corrected_by_asset[item.entity_id]} corrected; send one or the other",
                    CORRECTION_DUPLICATE_ERROR,
                )
            )
            continue
        problem = removals.rebuilt_problem(row, flagged_photos=flagged, rebuilt=rebuilt)
        if problem is not None:
            errors.append(_correction_error(index, "entity_id", problem, CORRECTION_REBUILT_ERROR))
        elif row.room_id in emptied:
            errors.append(
                _correction_error(
                    index,
                    "entity_id",
                    removals.emptied_message(row),
                    CORRECTION_LAST_INVENTORY_ERROR,
                )
            )
    if errors:
        raise RequestValidationError(errors)


async def check_field_add_targets(
    session: AsyncSession, study_id: uuid.UUID, corrections: Sequence[CorrectionIn]
) -> None:
    """422 naming every ``extraction_field_add`` whose key the extraction already has, or
    whose page is past the appraisal PDF's page count when the extraction recorded it
    (:func:`basis.extraction.added_fields.target_problems`). Runs after the target check."""
    extractions = ExtractionRepository(session)
    keys: dict[uuid.UUID, set[str]] = {}
    errors: list[dict[str, Any]] = []
    for index, item in enumerate(corrections):
        if item.entity_type != FIELD_ADD:
            continue
        extraction = await extractions.get(study_id, item.entity_id)
        if extraction is None:  # pragma: no cover - the target check ran first
            continue
        if extraction.id not in keys:
            keys[extraction.id] = {
                f"{f.section}.{f.field}" for f in await extractions.fields(extraction.id)
            }
        added = added_fields.parse(item.after)
        for problem in added_fields.target_problems(
            added.key,
            added.page,
            existing_keys=keys[extraction.id],
            page_count=added_fields.page_count(extraction.raw),
        ):
            kind = (
                CORRECTION_FIELD_EXISTS_ERROR
                if problem.code == E.CORRECT_FIELD_ADD_EXISTS
                else CORRECTION_VALUE_ERROR
            )
            errors.append(_correction_error(index, "after", problem.message, kind))
    if errors:
        raise RequestValidationError(errors)


def check_no_corrections_on_approve(decision: str, corrections: Sequence[CorrectionIn]) -> None:
    """422: an approval cannot carry corrections.

    The workflow's update validator refuses such a decision, and because a validator
    refusal is final for the outbox relay, the decision would be recorded by the API but
    never applied. Reject with corrections instead.
    """
    if decision == "approve" and corrections:
        raise RequestValidationError(
            [
                {
                    "loc": ("body", "corrections"),
                    "msg": "an approval cannot carry corrections; reject with corrections",
                    "type": APPROVAL_CORRECTIONS_ERROR,
                }
            ]
        )


@writes.post(
    "/studies/{study_id}/decisions",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Approve or reject the current review stage",
    description=(
        "Records the decision and queues it for the workflow (202). A stage the study is "
        "not at, or a revision that is not its current one, is 409; so is a gate the "
        "workflow has not opened yet (`gate-not-open`: the study is at the stage but "
        "`processing` or `failed`). Each correction's "
        "`entity_type` must be one the stage accepts (appraisal_review: extraction_field, "
        "extraction_field_add; rooms_review: room, photo_room; components_review: component, "
        "component_remove, room_component, photo; assets_review: asset, component_remove; "
        "a study whose "
        "`components_gate` is false has the single rooms_review: room, component, "
        "component_remove, room_component, photo) and "
        "its `entity_id` must exist in the study at the decided revision (a photo or "
        "photo_room: a photo document of the study; a room_component: the room it adds a "
        "component to); a `photo_room` `after` is exactly a `room_id` of that revision; a "
        "`component` `count` must be a whole number from 1, an `asset`'s measured quantity "
        "(EVAL_REPORT 78) is `quantity` (positive), `quantity_unit` (EA, SF, LF, SY) and "
        "`quantity_source` (where it was measured) together, or a traced `measurement` "
        "(EVAL_REPORT 97: the shape the engineer traced on an image, in lon/lat or in pixels "
        "with a scale; the server computes the quantity; never with the three, refused for a "
        "shape that breaks a rule of docs/api/OVERRIDES.md section 4, for an `image."
        "document_id` that is not a document of the study and while `GET /v1/capabilities` "
        "says `traced_measurement: false`, or `raised_measure: false` for one that carries "
        "`raised`), and a `room_component` "
        "`after` a taxonomy `label` with a `count` (optional `material`, `attachment` from "
        "their vocabularies); an `asset` or `component` correction may carry the "
        "engineer's unit price, `unit_cost` (dollars per takeoff unit to the cent, above 0, "
        "at most 10,000,000; null clears it) with `unit_cost_source` (1 to 300 characters) "
        "and a required `reason`, refused for a concealed row of the structure model and "
        "while `GET /v1/capabilities` says `unit_cost_override: false` "
        "(docs/api/OVERRIDES.md); an `asset` correction may also say the row is another "
        "row's item seen in another photograph, `same_item_as` (the other row's asset id; "
        "null clears it), or its own item, `own_item` (true; false or null clears it) "
        "(EVAL_REPORT 119, docs/api/REVIEW_RULES.md 7.6), refused when the two are sent as a "
        "link and a split, when a quantity or a measurement rides with a link, on a row of "
        "the building model, and for a `same_item_as` that names the row itself, an asset "
        "that is not in the decided revision, a row of the building model, a row the same "
        "decision removes, a row of another schedule (a renovation project's and the "
        "acquisition's) or a row whose own links lead back to this one; "
        "otherwise 422 with one `errors` entry per offending "
        'correction, located at `["body", "corrections", <index>, "entity_type" | '
        '"entity_id" | "after" | "reason"]`. '
        "A `component_remove` (an erroneous room inventory component row: `entity_id` a "
        "component of the revision, `after` exactly `{}`, `reason` required) leaves the row "
        "out of the next revision (at the assets review: the row's asset is not built, so a "
        "row that does not belong in the study or cannot be priced is removed where it is "
        "seen; `entity_id` is the asset's `component_id`); refused: the same row removed "
        "twice or also corrected, as a component or through its asset "
        "(`correction_duplicate`), a row the rejection rebuilds anyway (an inventory row of a "
        "room whose photo the same decision flags for re-analysis, or of a merged room, or a "
        "flagged photo's row: `correction_rebuilt`), a room's last inventory row "
        "(`correction_last_inventory`). It never deletes a photo's detected object (that is "
        "`DELETE .../photos/{document_id}/objects/{object_id}`). An `extraction_field_add` "
        "(an appraisal field the extraction missed: `entity_id` the extraction, `after` "
        "`{key, value_text | value_num | value_date, page, evidence}`, `reason` required) "
        "is refused for an unknown key, a value of the wrong type, a page past the PDF "
        "(`correction_value`), a key the extraction has (`correction_field_exists`: correct "
        "it with `extraction_field`) or a key added twice (`correction_duplicate`); a missing "
        "reason is `correction_reason` at `reason`."
    ),
    responses=problems(403, 404),
)
async def record_decision(
    body: DecisionIn,
    request: Request,
    access: Annotated[VisibleStudy, Depends(study_access(DECISION_ROLE))],
    user: CurrentUserDep,
    session: SessionDep,
) -> DecisionAccepted:
    # Already validated by the idempotency dependency; read again for the review row.
    key = parse_idempotency_key(request.headers.get(IDEMPOTENCY_HEADER))
    check_correction_types(
        body.stage, body.corrections, components_gate=access.study.components_gate is True
    )
    check_no_corrections_on_approve(body.decision, body.corrections)
    settings: Settings = request.app.state.settings
    await check_values(body.corrections, settings)
    check_removals_and_additions(body.corrections)
    reviews = ReviewRepository(session)
    record = await reviews.record_decision(
        study_id=access.study.id,
        stage=Stage(body.stage),
        revision=body.revision,
        decision=body.decision,
        reviewer_id=user.id,
        idempotency_key=key,
        comment=body.comment,
        corrections=[
            CorrectionInput(
                entity_type=item.entity_type,
                entity_id=item.entity_id,
                before=item.before,
                after=item.after,
                reason=item.reason,
            )
            for item in body.corrections
        ],
    )
    await check_correction_targets(reviews, access, body.revision, body.corrections)
    await check_removal_targets(session, access.study.id, body.revision, body.corrections)
    await check_field_add_targets(session, access.study.id, body.corrections)
    await check_unit_cost_targets(session, access.study.id, body.corrections)
    await check_item_link_targets(
        session, access.study.id, body.revision, body.corrections, access.study.renovations
    )
    await check_measurement_targets(session, access.study.id, body.corrections)
    await check_measurement_buildings(session, access.study.id, body.corrections, settings)
    await check_measurement_sides(
        session, access.study.id, body.revision, body.corrections, settings
    )
    await check_removal_projects(session, access.study.id, body.corrections)
    return DecisionAccepted(
        review=ReviewOut.model_validate(record.review),
        current_stage=record.study.current_stage,
        revision=record.study.revision,
        corrections_recorded=len(record.corrections),
    )
