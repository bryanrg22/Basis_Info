"""What ``process_assets`` drafts from (EVAL_REPORT 110; :mod:`basis.domain.measure_drafts`).

* :func:`exterior_on`: whether the study's outside rows are drafted at all (the setting, or
  unset whether the study asked for a gather; EVAL_REPORT 162).
* :func:`exterior_choice` (``MEASURE_DRAFTS_EXTERIOR``): the building shell of the study's
  newest succeeded gather that asked for the lidar (EVAL_REPORT 161: until then, of the newest
  that stored a shell), only when the pin is confirmed and the gather was taken at the pin's
  current point (a pin moved since makes it a shell of another place, as the public route's
  ``stale``). Otherwise the reason, written on the roof, siding and gutter rows, with the code
  of its cause where there is one. :func:`exterior_source` is the same without the code.
* :func:`earth_choice` (``MEASURE_DRAFTS_EARTH``, EVAL_REPORT 176): where there is no shell
  for a cause the setting covers (:func:`earth_allowed`), the aerial 3D surface the newest
  property capture read round the pin, or why there is none.
* :func:`room_drafts` (``MEASURE_DRAFTS_INTERIOR``): each room's draft, from the drafts the
  workflow passed (``ProcessAssetsInput.room_drafts``, keyed by the room ``measure_rooms``
  measured, followed along ``rooms.carried_from``), else from the rejected revision's rows
  (each drafted row's ``takeoffs.inputs.draft`` keeps the room's answer: a reprice, or an
  execution reopened at the assets review, carries the drafts it priced on). A draft is used
  only while the room has exactly the photos it measured and its type is the one measured.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from basis.db.models import (
    Asset,
    CaptureView,
    Component,
    GeoGather,
    PropertyCapture,
    PropertyPin,
    Room,
    Takeoff,
)
from basis.db.repositories.room import RoomRepository
from basis.domain import earth_drafts as ed
from basis.domain import measure_drafts as md
from basis.domain.rooms import normalize_room_type
from basis.errors.codes import E
from basis.geo import source_dates, trace
from basis.workflow.contracts import RoomDraftOut

SAME_POINT_M: Final = 1.0  # as the property routes decide a view or gather is the pin's
MAX_LINEAGE: Final = 1000
INTERIOR_SUFFIX: Final = f"@{md.INTERIOR_PROMPT}-{md.INTERIOR_PROMPT_VERSION}"


def _near(lat1: float, lon1: float, lat2: float, lon2: float) -> bool:
    north = math.radians(lat2 - lat1) * 6_371_008.8
    east = math.radians(lon2 - lon1) * 6_371_008.8 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(north, east) <= SAME_POINT_M


@dataclass(frozen=True, slots=True)
class ExteriorChoice:
    """The shell the exterior drafts stand on, or why there is none: the sentence written on
    the roof, siding and gutter rows (``draft_not_used``) and, where the cause has a
    catalogue code of its own (no lidar at the address, a lidar read that failed, a shell that
    could not be read, a gather that failed), that code (``draft_not_used_code``)."""

    source: md.ShellSource | None
    reason: str | None = None
    code: str | None = None
    #: Why there is no shell, as ``MEASURE_DRAFTS_EARTH`` reads it (EVAL_REPORT 176):
    #: ``no_lidar`` (the newest gather found none at the address), ``no_shell`` (the lidar
    #: could not be read, or no shell was stored or could be read), None otherwise (a shell, or
    #: a cause the aerial surface does not stand in for: no confirmed pin, no finished gather).
    cause: str | None = None


def _coded(why: str, code: str | None, cause: str | None = None) -> ExteriorChoice:
    """No shell, for a cause with a catalogue code: the code after the sentence and beside it."""
    return ExteriorChoice(None, why if code is None else f"{why} ({code})", code, cause)


async def exterior_on(session: AsyncSession, study_id: uuid.UUID, setting: bool | None) -> bool:
    """Whether this study's roof, siding and gutter rows are drafted from a building shell
    (``MEASURE_DRAFTS_EXTERIOR``, EVAL_REPORT 162): the setting where it is set; unset, whether
    the study has asked for a public records gather, in any state (one still running or one
    that failed has :func:`exterior_choice` say so on the rows). A study with none is priced
    as before, with no reason written: nobody asked for its building to be measured."""
    if setting is not None:
        return setting
    asked = await session.scalar(select(exists().where(GeoGather.study_id == study_id)))
    return bool(asked)


async def exterior_choice(session: AsyncSession, study_id: uuid.UUID) -> ExteriorChoice:
    """Which gather the exterior drafts stand on (EVAL_REPORT 161).

    **The newest succeeded gather that asked for the lidar decides**, whatever it found. Until
    section 161 a gather without a shell was passed over, so the shell of an older gather was
    drafted from while a newer gather of the same pin had found no lidar, or had failed to
    read it: the rows then stood on a record the Property page no longer shows, read under
    the settings of another day. A gather that did not ask (``GEO_LIDAR`` off) says nothing
    about the lidar and is passed over; a gather that failed as a whole stored nothing and is
    not the newest record either.

    Then, of that gather: taken around an earlier pin, it is of another place; with no lidar
    at the address, a lidar read that failed, no shell beside the lidar (``GEO_SHELL`` off)
    or a shell whose points could not be read, there is nothing to draft from and the reason
    says which."""
    pin = await session.get(PropertyPin, study_id)
    if pin is None or pin.lat is None or pin.lon is None:
        return ExteriorChoice(None, "the study has no pin on the building")
    if not pin.confirmed:
        return ExteriorChoice(None, "the pin is not confirmed (nothing is measured before it)")
    rows = await session.scalars(
        select(GeoGather)
        .where(GeoGather.study_id == study_id, GeoGather.status == "succeeded")
        .order_by(GeoGather.finished_at.desc(), GeoGather.id)
        .limit(10)
    )
    succeeded = 0
    for gather in rows:
        succeeded += 1
        found = trace.lidar_trace(gather.sources, gather.lidar)
        if found["outcome"] == "off":
            continue
        lidar = gather.lidar if isinstance(gather.lidar, dict) else {}
        shell = lidar.get("shell")
        if not _near(gather.lat, gather.lon, pin.lat, pin.lon):
            what = "shell" if isinstance(shell, dict) else "lidar read"
            return ExteriorChoice(None, f"the newest {what} was gathered around an earlier pin")
        if found["outcome"] == "none":
            return _coded(
                "the newest public records gather found no lidar at this address",
                found["code"] or E.GEO_NO_LIDAR,
                "no_lidar",
            )
        if found["outcome"] == "failed":
            return _coded(
                "the lidar could not be read at the newest public records gather",
                found["code"],
                "no_shell",
            )
        if not isinstance(shell, dict):
            return ExteriorChoice(
                None,
                "the newest public records gather read the lidar but stored no building "
                "shell (GEO_SHELL is off)",
                cause="no_shell",
            )
        if shell.get("method") is None:
            return _coded("the shell could not be read", found["shell_code"], "no_shell")
        return ExteriorChoice(shell_source(str(gather.id), lidar, shell))
    if succeeded:
        return ExteriorChoice(None, "no public records gather asked for the lidar (GEO_LIDAR)")
    newest = await session.scalar(
        select(GeoGather)
        .where(GeoGather.study_id == study_id)
        .order_by(GeoGather.created_at.desc(), GeoGather.id)
        .limit(1)
    )
    if newest is None:
        return ExteriorChoice(None, "no public records gather has been made for this study")
    if newest.status == "failed":
        return _coded("no public records gather has succeeded: the newest failed", newest.code)
    return ExteriorChoice(None, "no public records gather has finished yet")


async def exterior_source(
    session: AsyncSession, study_id: uuid.UUID
) -> tuple[md.ShellSource | None, str | None]:
    """``(the shell to draft from, None)`` or ``(None, why there is none)``
    (:func:`exterior_choice` without the code)."""
    choice = await exterior_choice(session, study_id)
    return choice.source, choice.reason


@dataclass(frozen=True, slots=True)
class EarthChoice:
    """The aerial surface the outside rows are drafted from, or why there is none (EVAL_REPORT
    176): the sentence, with the code of its cause where it has one."""

    source: ed.EarthSource | None
    reason: str | None = None
    code: str | None = None


def shell_options(settings: Any) -> dict[str, Any]:
    """The deployment's settings that decide what a shell drafts, as keyword arguments of
    :func:`basis.domain.measure_drafts.building_walls` and
    :func:`~basis.domain.measure_drafts.side_rulers`."""
    return {
        "cut_roof": settings.measure_drafts_cut_roof,
        "size_check": settings.measure_drafts_size_check,
        "wall_height": settings.measure_drafts_wall_height,
        "shape_check": settings.measure_drafts_shape_check,
        "overhead_check": settings.measure_drafts_overhead_check,
    }


def earth_allowed(mode: str, cause: str | None) -> bool:
    """Whether ``MEASURE_DRAFTS_EARTH`` stands in for a study with no shell for ``cause``."""
    if mode == "no_lidar":
        return cause == "no_lidar"
    if mode == "no_shell":
        return cause in ("no_lidar", "no_shell")
    return False


async def earth_choice(session: AsyncSession, study_id: uuid.UUID) -> EarthChoice:
    """The surface of the study's newest succeeded property capture (EVAL_REPORT 176), only
    when it was taken at the pin's current point and stored the surface's heights
    (``CAPTURE_EARTH_SURFACE``); read with :func:`basis.geo.earth_surface.derive` on a thread.
    A building it could not read gives the reason and its code; the footprint on record, for
    the size and shape checks, is the newest succeeded gather's."""
    import asyncio

    from basis.geo import earth_surface

    pin = await session.get(PropertyPin, study_id)
    if pin is None or pin.lat is None or pin.lon is None or not pin.confirmed:
        return EarthChoice(None, "the pin is not confirmed on the building")
    capture = await session.scalar(
        select(PropertyCapture)
        .where(PropertyCapture.study_id == study_id, PropertyCapture.status == "succeeded")
        .order_by(PropertyCapture.finished_at.desc(), PropertyCapture.id)
        .limit(1)
    )
    if capture is None:
        return EarthChoice(None, "no property pictures have been taken")
    record = capture.surface
    if not isinstance(record, dict):
        noted = {n.get("code") for n in capture.notes or [] if isinstance(n, dict)}
        if E.AERIAL_SURFACE_UNREAD in noted:
            return EarthChoice(
                None,
                f"the aerial 3D surface could not be read ({E.AERIAL_SURFACE_UNREAD})",
                E.AERIAL_SURFACE_UNREAD,
            )
        return EarthChoice(
            None,
            f"the newest property pictures did not read the aerial 3D surface "
            f"({E.AERIAL_NO_SURFACE})",
            E.AERIAL_NO_SURFACE,
        )
    # The grid is centred on the footprint on record where there is one; the pin it was read
    # for is kept beside it (``pin_lat``, ``pin_lon``; the centre on a record without them).
    lat, lon = record.get("pin_lat", record.get("lat")), record.get("pin_lon", record.get("lon"))
    if (
        not isinstance(lat, int | float)
        or not isinstance(lon, int | float)
        or not _near(float(lat), float(lon), pin.lat, pin.lon)
    ):
        return EarthChoice(None, "the aerial 3D surface was read around an earlier pin")
    shell = await asyncio.to_thread(earth_surface.derive, record, (pin.lat, pin.lon))
    if shell.code is not None:
        why = shell.refusals[0][2] if shell.refusals else "the building was not read"
        return EarthChoice(None, f"the aerial 3D surface: {why} ({shell.code})", shell.code)
    structure: dict[str, Any] | None = None
    gather = await session.scalar(
        select(GeoGather)
        .where(GeoGather.study_id == study_id, GeoGather.status == "succeeded")
        .order_by(GeoGather.finished_at.desc(), GeoGather.id)
        .limit(1)
    )
    if gather is not None and isinstance(gather.lidar, dict):
        found = gather.lidar.get("structure")
        structure = found if isinstance(found, dict) else None
    on = capture.finished_at.date().isoformat() if capture.finished_at else None
    return EarthChoice(
        ed.EarthSource(
            str(capture.id), on, shell, structure, await earth_dates(session, capture, structure)
        )
    )


async def earth_dates(
    session: AsyncSession, capture: PropertyCapture, structure: Mapping[str, Any] | None
) -> tuple[source_dates.Captured, ...]:
    """When the sources an aerial surface draft stands on were captured (EVAL_REPORT 178, as
    the property's ``source_dates`` gives them): the imagery date the capture's views show
    (the surface is Google's mesh of that imagery), and the footprint on record's picture
    date where the gather stored one (the size and shape checks stand on it)."""
    views = list(
        await session.scalars(
            select(CaptureView)
            .where(CaptureView.capture_id == capture.id, CaptureView.kind != "street")
            .order_by(CaptureView.label)
        )
    )
    out: list[source_dates.Captured] = []
    if views:
        out.append(
            source_dates.earth_captured(
                views[0].source, [(v.imagery_on, v.imagery_date_note) for v in views]
            )
        )
    found = source_dates.from_record(structure.get("captured")) if structure else None
    if found is not None:
        out.append(found)
    return tuple(out)


def shell_source(
    gather_id: str, lidar: Mapping[str, Any], shell: Mapping[str, Any]
) -> md.ShellSource:
    """The source a gather's stored lidar record gives the exterior drafts: the survey, its
    year, the shell, the footprint on record, the name of a second lidar source and the
    overhead picture's roof outline (EVAL_REPORT 175). Pure."""
    year, project = lidar.get("year"), lidar.get("project")
    structure, named = lidar.get("structure"), lidar.get("source_name")
    overhead = lidar.get("overhead")
    return md.ShellSource(
        gather_id,
        project if isinstance(project, str) else None,
        year if isinstance(year, int) and not isinstance(year, bool) else None,
        shell,
        structure if isinstance(structure, dict) else None,
        named if isinstance(named, str) and named else None,
        overhead if isinstance(overhead, dict) else None,
        tuple(source_dates.draft_sources(lidar)),
    )


def _from_out(draft: RoomDraftOut) -> md.RoomDraft | None:
    if draft.status != "drafted" or draft.model is None:
        return None
    return md.RoomDraft(
        room_type=draft.room_type,
        quantities=md.answer_quantities(draft.quantities, draft.room_type),
        model=draft.model,
        photos=tuple(draft.photos),
        notes=draft.notes,
        confidence=draft.confidence,
        room_fully_seen=draft.room_fully_seen,
    )


def _from_record(record: Mapping[str, Any], room_type: str) -> md.RoomDraft | None:
    """A room's draft as a drafted row recorded it (``takeoffs.inputs.draft``)."""
    drawn = record.get("drawn_by")
    photos, answer = record.get("photos"), record.get("answer")
    if (
        not isinstance(drawn, str)
        or not drawn.startswith("model:")
        or not drawn.endswith(INTERIOR_SUFFIX)
        or not isinstance(photos, list)
        or not isinstance(answer, dict)
    ):
        return None
    model = drawn[len("model:") : -len(INTERIOR_SUFFIX)]
    notes, confidence = record.get("notes"), record.get("confidence")
    seen = record.get("room_fully_seen")
    return md.RoomDraft(
        room_type=room_type,
        quantities=md.answer_quantities(answer, room_type),
        model=model,
        photos=tuple(str(p) for p in photos),
        notes=notes if isinstance(notes, str) else None,
        confidence=confidence if isinstance(confidence, str) else None,
        room_fully_seen=seen if isinstance(seen, bool) else None,
    )


async def room_drafts(
    session: AsyncSession,
    study_id: uuid.UUID,
    revision: int,
    rooms: Mapping[uuid.UUID, Room],
    given: Sequence[RoomDraftOut],
) -> dict[uuid.UUID, md.RoomDraft]:
    """Each current room's draft (module doc), by room id."""
    repo = RoomRepository(session)
    photos: dict[uuid.UUID, set[str]] = {}
    for assignment in await repo.photo_rooms(study_id, revision):
        photos.setdefault(assignment.room_id, set()).add(str(assignment.document_id))
    parents = dict(
        (await session.execute(select(Room.id, Room.carried_from).where(Room.study_id == study_id)))
        .tuples()
        .all()
    )
    by_measured = {uuid.UUID(d.room_id): d for d in given}
    previous: dict[uuid.UUID, dict[str, Any]] = {}
    if revision > 1:
        previous = await _previous_records(session, study_id, revision - 1)
    out: dict[uuid.UUID, md.RoomDraft] = {}
    for room in rooms.values():
        kind = normalize_room_type(room.room_type)
        if kind not in md.INTERIOR_ROOM_TYPES:
            continue
        draft: md.RoomDraft | None = None
        node: uuid.UUID | None = room.id
        for _ in range(MAX_LINEAGE):
            if node is None:
                break
            if node in by_measured:
                found = by_measured[node]
                draft = _from_out(found) if found.room_type == kind else None
                break
            node = parents.get(node)
        if draft is None and room.carried_from in previous:
            draft = _from_record(previous[room.carried_from], kind)
        if draft is None or set(draft.photos) != photos.get(room.id, set()):
            continue
        out[room.id] = draft
    return out


async def _previous_records(
    session: AsyncSession, study_id: uuid.UUID, revision: int
) -> dict[uuid.UUID, dict[str, Any]]:
    """The interior draft records of a revision's rows, by the room their component is in."""
    rows = await session.execute(
        select(Component.room_id, Takeoff.inputs)
        .join(Asset, Asset.component_id == Component.id)
        .join(Takeoff, Takeoff.asset_id == Asset.id)
        .where(Asset.study_id == study_id, Asset.revision == revision)
    )
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for room_id, inputs in rows.tuples():
        record = inputs.get(md.DRAFT) if isinstance(inputs, dict) else None
        drawn = record.get("drawn_by") if isinstance(record, dict) else None
        if room_id is None or not isinstance(drawn, str) or not drawn.endswith(INTERIOR_SUFFIX):
            continue
        assert isinstance(record, dict)
        out.setdefault(room_id, record)
    return out


__all__ = [
    "EarthChoice",
    "ExteriorChoice",
    "earth_allowed",
    "earth_choice",
    "exterior_choice",
    "exterior_on",
    "exterior_source",
    "room_drafts",
]
