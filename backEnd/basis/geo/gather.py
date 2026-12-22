"""One gather of the public sources around a study's pin, start to end (EVAL_REPORT 101).

In order, each source on its own (one failing never stops the others):

1. **Parcels** from every open parcel layer covering the point: the parcel under the pin and the
   owner's adjacent ones (:mod:`.parcels`).
2. **The current view**: the covering imagery sources ranked (:func:`basis.geo.registry.rank`,
   with the year read at the point where a mosaic mixes years); the first that answers with real
   imagery is kept as ``current``.
3. **History** (``GEO_HISTORY``): for every year a covering source has, the best source of that
   year, as ``history``; the current view's own year is not fetched twice.
4. **Lidar** (``GEO_LIDAR``): the summary over the parcel's outline plus 10 m, else 40 m each way
   from the pin (:mod:`.lidar`); with ``GEO_SHELL``, the building shell drafted from the same
   tiles beside it (:mod:`.shell`, EVAL_REPORT 105; stored, never priced). ``GEO_LIDAR_DATUM``
   places both on WGS 84 (:mod:`.datum`) and ``GEO_LIDAR_OUTLINE`` chooses how the roof outline
   is drawn (EVAL_REPORT 129); the summary then records ``datum_shift_m`` and each outline its
   ``outline_method``. With ``GEO_STRUCTURE`` and a shell, the building footprint on record at
   the pin is stored beside it as ``structure`` (:mod:`.structures`, EVAL_REPORT 133): a
   second source the drafts are checked against, never drafted from.
5. **The site check** against the appraisal (:mod:`.site_check`), recorded on the timeline.

Each source's outcome (``ok``, ``blank``: the point is outside its coverage, ``none``: nothing
there, ``failed``) goes into the gather's ``sources``; a failure is also an incident (code and
source) and a ``geo.source_failed`` timeline event, and the worker logs it with its
``error_code``. A retried activity skips the views and parcels it already stored.

**What the gather says about its own lidar** (EVAL_REPORT 161). The settings in force
(:meth:`GatherConfig.lidar_settings`: every setting that shapes the source chosen and the shell
drawn, by its name) are stored with the result: on the lidar record as ``settings``, or, where
no record is stored (no lidar at the point, a failed read, ``GEO_LIDAR`` off), on the
``geo.completed`` event. That event's ``detail.lidar`` says in a few words what was found
(:func:`basis.geo.trace.lidar_trace`): used, none, failed or not asked, the source, the survey,
the shell's first refusal and whether the footprint on record was found.

**Its steps** (EVAL_REPORT 167, :mod:`basis.worker.work_steps`): each source asked (a parcel
layer, an imagery year read, a view, each lidar source, the footprint on record, the shell) and
each part (``lidar``, ``site check``) is a step on the study's timeline, ``geo.step_started``
before it and ``geo.step_ended`` after it with its duration and outcome (``ok``, ``blank``,
``none``, ``failed`` with the source's code, or ``error`` when an exception ended it), and a log
line for each.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Any, Final, Literal

from basis.errors.codes import E
from basis.geo import (
    datum,
    facade,
    imagery,
    lidar,
    noaa,
    overhead,
    parcels,
    registry,
    shell,
    site_check,
    source_dates,
    step_pictures,
    structures,
    trace,
    usgs_tiles,
)
from basis.geo.geometry import geojson_bounds, to_mercator
from basis.geo.http import PoliteClient, SourceError
from basis.geo.lidar import OutlineMethod
from basis.geo.registry import Source
from basis.geo.shell import (
    KeepBy,
    KeepLeftOut,
    KeepWhen,
    OldClasses,
    Pieces,
    RoughRoofs,
    UpperRoofMode,
    WallPlanes,
)
from basis.geo.store import GatherRow, GeoStore, Incident, ViewRecord
from basis.pictures import SOURCE_LIDAR, Drawn, Pictures, Where
from basis.storage import Storage
from basis.worker.work_steps import FAILED, StepHandle, StepRecorder, WorkRef

logger = logging.getLogger(__name__)

LIDAR_MARGIN_M: Final = 10.0
LIDAR_NO_PARCEL_HALF_M: Final = 40.0
#: ``GEO_LIDAR_AREA=footprint`` (EVAL_REPORT 136): the area read is never grown further than
#: this from the pin, each way. A building that runs past it is cut there, and refused as cut.
LIDAR_AREA_CAP_HALF_M: Final = 250.0
LidarArea = Literal["fixed", "footprint"]
LidarFallback = Literal["off", "noaa", "noaa+usgs"]
Box = tuple[float, float, float, float]
LIDAR_SOURCE: Final = trace.FEDERAL_LIDAR_SOURCE


@dataclass(frozen=True, slots=True)
class GatherConfig:
    extent_m: float = 160.0
    max_px: int = 2048
    history: bool = True
    lidar: bool = True
    lidar_max_nodes: int = 64
    tolerance_pct: float = 5.0
    shell: bool = False
    lidar_datum: str = "off"
    lidar_outline: OutlineMethod = "grid"
    shell_pieces: Pieces = "all"
    shell_old_classes: OldClasses = "off"
    #: ``GEO_SHELL_WALL_PLANES`` (EVAL_REPORT 150): a fitted plane steeper than a wall's angle
    #: is not a roof plane. ``keep``: the shell as it was.
    shell_wall_planes: WallPlanes = "keep"
    #: ``GEO_SHELL_SIDE_GRADES`` (EVAL_REPORT 153): the ground at each side of the building,
    #: kept beside the shell. ``off``: the shell as it was.
    shell_side_grades: Literal["off", "read"] = "off"
    #: ``GEO_SHELL_SIDE_GRADE_RULE`` (EVAL_REPORT 200): ``ramp`` reads each side's ground 0.5 to
    #: 3 m out and marks the record for the ramp rule. ``line``: the record as it was.
    shell_side_grade_rule: Literal["line", "ramp"] = "line"
    #: ``GEO_SHELL_KEEP`` (EVAL_REPORT 154): a roof over 1.5 times the footprint on record is
    #: read again with its points kept to that footprint. ``off``: the shell as it was.
    shell_keep: KeepWhen = "off"
    #: ``GEO_SHELL_KEEP_BY`` (EVAL_REPORT 201): ``grid`` puts that line to the cells' own
    #: outline whichever outline is drawn. ``outline``: the outline drawn, as it was.
    shell_keep_by: KeepBy = "outline"
    #: ``GEO_SHELL_KEEP_LEFT_OUT`` (EVAL_REPORT 202): ``flag`` adds what a kept read left out
    #: of the first roof, and whether it looks like a part of this building, to the kept
    #: read's note. ``off``: the note as it was. The shell is the same either way.
    shell_keep_left_out: KeepLeftOut = "off"
    #: ``GEO_SHELL_UPPER_ROOF`` (EVAL_REPORT 206): ``flag`` keeps, beside the shell, how much
    #: of the roof starts a level above the main eave and marks it from a fifth. ``off``: the
    #: record as it was. The shell is the same either way.
    shell_upper_roof: UpperRoofMode = "off"
    #: ``GEO_SHELL_ROUGH_ROOFS`` (EVAL_REPORT 209): ``retry`` reads a shell that found no
    #: building once more with a looser flatness limit, and marks the shell it then stores.
    #: ``off``: the refusal stands, as it was. A shell that found a building is the same either way.
    shell_rough_roofs: RoughRoofs = "off"
    lidar_suffix_year: bool = False
    structure: bool = False
    shell_height_reads: int = 1
    lidar_area: LidarArea = "fixed"
    lidar_fallback: LidarFallback = "off"
    #: ``GEO_LIDAR_TILE_MAX_MB`` and ``GEO_LIDAR_TILE_DEADLINE_S`` (EVAL_REPORT 155): the bytes
    #: and the seconds the third source may spend on one address.
    lidar_tile_max_bytes: int = 400_000_000
    lidar_tile_deadline_s: float = 600.0
    #: ``GEO_LIDAR_TILE_CONNECTIONS`` (EVAL_REPORT 163): the connections one tile of the third
    #: source is read over. 1: one stream, as before.
    lidar_tile_connections: int = 1
    #: ``MEASURE_DRAFTS_OVERHEAD_CHECK`` (EVAL_REPORT 175) on: the roof the current view shows
    #: at the pin is outlined and kept beside the shell (``lidar["overhead"]``). Off: nothing
    #: made, the record as before.
    overhead: bool = False
    #: ``MEASURE_DRAFTS_OVERHEAD_SEGMENTER`` (EVAL_REPORT 188): what outlines that roof
    #: (``mask2former`` the worker's local model, ``sam3`` the paid SAM 3 call).
    overhead_segmenter: str = "mask2former"
    #: ``GEO_SOURCE_DATES`` (EVAL_REPORT 178) on: when each source was captured is stored
    #: beside it (the lidar record's ``captured`` and ``dates``, each view's outcome's and the
    #: footprint's ``captured``). Off: no request made, the records as before.
    source_dates: bool = False

    @classmethod
    def of(cls, settings: Any) -> GatherConfig:
        return cls(
            extent_m=settings.geo_extent_m,
            max_px=settings.geo_max_image_px,
            history=settings.geo_history,
            lidar=settings.geo_lidar,
            lidar_max_nodes=settings.geo_lidar_max_nodes,
            tolerance_pct=settings.geo_site_tolerance_pct,
            shell=settings.geo_shell,
            lidar_datum=settings.geo_lidar_datum,
            lidar_outline=settings.geo_lidar_outline,
            shell_pieces=settings.geo_shell_pieces,
            shell_old_classes=settings.geo_shell_old_classes,
            shell_wall_planes=settings.geo_shell_wall_planes,
            shell_side_grades=settings.geo_shell_side_grades,
            shell_side_grade_rule=settings.geo_shell_side_grade_rule,
            shell_keep=settings.geo_shell_keep,
            shell_keep_by=settings.geo_shell_keep_by,
            shell_keep_left_out=settings.geo_shell_keep_left_out,
            shell_upper_roof=settings.geo_shell_upper_roof,
            shell_rough_roofs=settings.geo_shell_rough_roofs,
            lidar_suffix_year=settings.geo_lidar_suffix_year,
            structure=settings.geo_structure,
            shell_height_reads=settings.geo_shell_height_reads,
            lidar_area=settings.geo_lidar_area,
            lidar_fallback=settings.geo_lidar_fallback,
            lidar_tile_max_bytes=settings.geo_lidar_tile_max_mb * 1_000_000,
            lidar_tile_deadline_s=settings.geo_lidar_tile_deadline_s,
            lidar_tile_connections=settings.geo_lidar_tile_connections,
            overhead=settings.measure_drafts_overhead_check != "off",
            overhead_segmenter=settings.measure_drafts_overhead_segmenter,
            source_dates=settings.geo_source_dates,
        )

    def lidar_settings(self) -> dict[str, Any]:
        """Every setting that shapes the lidar source chosen and the shell drawn, by the name
        ``config.py`` documents it under (EVAL_REPORT 161). Stored with the result
        (``lidar["settings"]``; on the ``geo.completed`` event where there is no lidar
        record), so a later reader knows which rules produced it, a rule that did not fire
        included: the shell's own record marks a setting only where it changed the shell."""
        megabytes = self.lidar_tile_max_bytes / 1_000_000  # the setting's unit
        return {
            "GEO_LIDAR": self.lidar,
            "GEO_LIDAR_MAX_NODES": self.lidar_max_nodes,
            "GEO_LIDAR_DATUM": self.lidar_datum,
            "GEO_LIDAR_OUTLINE": self.lidar_outline,
            "GEO_LIDAR_AREA": self.lidar_area,
            "GEO_LIDAR_FALLBACK": self.lidar_fallback,
            "GEO_LIDAR_TILE_MAX_MB": int(megabytes) if megabytes.is_integer() else megabytes,
            "GEO_LIDAR_TILE_DEADLINE_S": self.lidar_tile_deadline_s,
            "GEO_LIDAR_TILE_CONNECTIONS": self.lidar_tile_connections,
            "GEO_LIDAR_SUFFIX_YEAR": self.lidar_suffix_year,
            "GEO_SHELL": self.shell,
            "GEO_SHELL_PIECES": self.shell_pieces,
            "GEO_SHELL_OLD_CLASSES": self.shell_old_classes,
            "GEO_SHELL_WALL_PLANES": self.shell_wall_planes,
            "GEO_SHELL_SIDE_GRADES": self.shell_side_grades,
            "GEO_SHELL_KEEP": self.shell_keep,
            "GEO_SHELL_HEIGHT_READS": self.shell_height_reads,
            "GEO_STRUCTURE": self.structure,
            # Written only when on, so a gather made with it off stores the record as before.
            **(
                {"GEO_SHELL_KEEP_BY": self.shell_keep_by} if self.shell_keep_by != "outline" else {}
            ),
            **(
                {"GEO_SHELL_KEEP_LEFT_OUT": self.shell_keep_left_out}
                if self.shell_keep_left_out != "off"
                else {}
            ),
            **(
                {"GEO_SHELL_UPPER_ROOF": self.shell_upper_roof}
                if self.shell_upper_roof != "off"
                else {}
            ),
            **(
                {"GEO_SHELL_ROUGH_ROOFS": self.shell_rough_roofs}
                if self.shell_rough_roofs != "off"
                else {}
            ),
            **(
                {"GEO_SHELL_SIDE_GRADE_RULE": self.shell_side_grade_rule}
                if self.shell_side_grade_rule != "line"
                else {}
            ),
            **({"MEASURE_DRAFTS_OVERHEAD_CHECK": True} if self.overhead else {}),
            **(
                {"MEASURE_DRAFTS_OVERHEAD_SEGMENTER": self.overhead_segmenter}
                if self.overhead and self.overhead_segmenter != "mask2former"
                else {}
            ),
            **({"GEO_SOURCE_DATES": True} if self.source_dates else {}),
        }


def widen_to_footprint(pin: tuple[float, float], box: Box, ring: Sequence[Sequence[float]]) -> Box:
    """``box`` (west, south, east, north) grown to hold the footprint ``ring`` with
    :data:`LIDAR_MARGIN_M` round it, and never further than :data:`LIDAR_AREA_CAP_HALF_M` from
    the pin (EVAL_REPORT 136). A footprint already inside the box with its margin returns the
    box itself, so a house is read exactly as before; a ring that is no ring changes nothing."""
    points = [(float(p[0]), float(p[1])) for p in ring if len(p) >= 2]
    if len(points) < 3:
        return box
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    pad = lidar.box_around((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, LIDAR_MARGIN_M)
    gx, gy = (pad[2] - pad[0]) / 2, (pad[3] - pad[1]) / 2
    cap = lidar.box_around(pin[0], pin[1], LIDAR_AREA_CAP_HALF_M)
    wide = (
        min(box[0], max(min(xs) - gx, cap[0])),
        min(box[1], max(min(ys) - gy, cap[1])),
        max(box[2], min(max(xs) + gx, cap[2])),
        max(box[3], min(max(ys) + gy, cap[3])),
    )
    return box if wide == tuple(box) else wide


def lot_part(pin: tuple[float, float], lot: Box, ring: object) -> Box:
    """The part of a lot's area round its building: the 80 m square at the pin, grown to the
    footprint ``ring`` as :func:`widen_to_footprint` grows it, and cut to the lot's own area, so
    nothing past the lot is read (EVAL_REPORT 136). For a lot of more tiles than the limit."""
    square = lidar.box_around(pin[0], pin[1], LIDAR_NO_PARCEL_HALF_M)
    wide = widen_to_footprint(pin, square, ring) if isinstance(ring, list) else square
    part = (
        max(wide[0], lot[0]),
        max(wide[1], lot[1]),
        min(wide[2], lot[2]),
        min(wide[3], lot[3]),
    )
    return lot if part == tuple(lot) or part[0] >= part[2] or part[1] >= part[3] else part


def gather_prefix(bucket: str, study_id: uuid.UUID, gather_id: uuid.UUID) -> str:
    """Under the study's own prefix, so the retention purge takes it with the study's files."""
    return f"gs://{bucket}/studies/{study_id}/public/{gather_id}/"


def view_label(kind: str, source_id: str, year: int | None) -> str:
    return f"{kind}-{source_id}" if year is None else f"{kind}-{source_id}-{year}"


class Gatherer:
    def __init__(
        self,
        store: GeoStore,
        storage: Storage,
        bucket: str,
        client: PoliteClient,
        *,
        config: GatherConfig,
        sources: Sequence[Source] | None = None,
        heartbeat: Callable[[str], None] = lambda _step: None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        pictures: Pictures | None = None,
        keep_points: bool = True,
        segmenter: overhead.BuildingSegmenter | None = None,
        outliner: overhead.Sam3Outliner | None = None,
    ) -> None:
        self._store = store
        self._storage = storage
        self._bucket = bucket
        self._client = client
        self._config = config
        self._sources = tuple(sources) if sources is not None else registry.load()
        self._beat = heartbeat
        self._now = clock
        self._steps = StepRecorder.off("geo")
        # EVAL_REPORT 170 (STEP_PICTURES): the lidar walk's pictures, and the points it was
        # drawn from (STEP_PICTURES_LIDAR_POINTS).
        self._pictures = pictures or Pictures.off()
        self._keep_points = keep_points
        self._aerial: step_pictures.Aerial | None = None
        # EVAL_REPORT 178 (GEO_SOURCE_DATES): when the current view was taken, for the overhead
        # outline drawn on it.
        self._current_captured: dict[str, Any] | None = None
        # EVAL_REPORT 175 (MEASURE_DRAFTS_OVERHEAD_CHECK): the segmenter the roof at the pin is
        # outlined with on the current view; None: no outline is made.
        self._segmenter = segmenter
        # EVAL_REPORT 188 (MEASURE_DRAFTS_OVERHEAD_SEGMENTER=sam3): SAM 3 in its place, a paid
        # call on the study's ledger; when set it outlines the roof, not the segmenter.
        self._outliner = outliner

    @asynccontextmanager
    async def _step(
        self, name: str, outcomes: list[dict[str, Any]] | None = None, **detail: Any
    ) -> AsyncIterator[StepHandle]:
        """One step (module doc). Unless the body marks how it ended, its outcome is the status
        of the last outcome it added to ``outcomes``, else ``ok``; a source's error that ends
        it is ``failed`` with the source's code."""
        before = 0 if outcomes is None else len(outcomes)
        async with self._steps.step(name, **detail) as handle:
            yield handle
            if handle.outcome is None and outcomes is not None and len(outcomes) > before:
                last = outcomes[-1]
                handle.mark(str(last.get("status")), last.get("code"))

    async def run(self, gather_id: uuid.UUID) -> str:
        """Run the gather; the final status (``succeeded``, or what it already was)."""
        row = await self._store.start(gather_id, now=self._now())
        if row is None:
            existing = await self._store.gather(gather_id)
            return "missing" if existing is None else existing.status
        self._steps = StepRecorder(
            self._store.record_step, WorkRef("geo", row.id, row.study_id), classify=_source_error
        )
        outcomes: list[dict[str, Any]] = []
        found = await self._parcels(row, outcomes)
        stored = await self._store.labels(row.id)
        current, years = await self._imagery(row, outcomes, stored)
        if self._config.history:
            await self._history(row, outcomes, stored, current, years)
        summary = None
        if self._config.lidar:
            async with self._step("lidar") as step:
                before = len(outcomes)
                summary = await self._lidar(row, outcomes, found)
                if summary is None:
                    asked = trace.lidar_outcomes(outcomes[before:])
                    step.mark(str(asked[-1].get("status")) if asked else "none")
        async with self._step("site check"):
            await self._site_check(row, found)
        await self._store.finish(
            row.id,
            sources=outcomes,
            lidar=summary,
            code=E.GEO_COMPLETED,
            now=self._now(),
            settings=self._config.lidar_settings(),
        )
        logger.info(
            "public geo gathered",
            extra={
                "gather_id": str(row.id),
                "study_id": str(row.study_id),
                "sources": len(outcomes),
                "failed": sum(1 for o in outcomes if o["status"] == "failed"),
            },
        )
        return "succeeded"

    # ------------------------------------------------------------------ helpers
    async def _failed(
        self,
        row: GatherRow,
        outcomes: list[dict[str, Any]],
        source_id: str,
        kind: str,
        exc: SourceError,
        started: float,
    ) -> None:
        outcome = {
            "source": source_id,
            "kind": kind,
            "status": "failed",
            "code": exc.code,
            "detail": exc.detail[:300],
            "seconds": round(time.monotonic() - started, 2),
        }
        outcomes.append(outcome)
        logger.warning(
            "public source failed",
            extra={
                "error_code": exc.code,
                "source_id": source_id,
                "gather_id": str(row.id),
                "http_status": exc.status,
            },
        )
        await self._store.source_failed(
            row,
            outcome,
            Incident(
                code=exc.code,
                source_id=source_id,
                at=self._now(),
                study_id=row.study_id,
                gather_id=row.id,
                url=exc.url,
                http_status=exc.status,
                detail=exc.detail[:500],
            ),
        )

    async def _parcels(
        self, row: GatherRow, outcomes: list[dict[str, Any]]
    ) -> list[parcels.Parcel]:
        layers = registry.covering(self._sources, row.lat, row.lon, "parcels")
        layers = [s for s in layers if s.protocol == "arcgis-feature"]
        if not layers:
            outcomes.append(
                {"source": None, "kind": "parcels", "status": "none", "code": E.GEO_NO_PARCEL}
            )
            return []
        already = await self._store.has_parcels(row.id)
        found: list[parcels.Parcel] = []
        for source in layers:
            self._beat(f"parcels {source.id}")
            async with self._step("parcels", outcomes, source=source.id):
                got = await self._parcel_layer(row, outcomes, source, already)
            if got:
                found.extend(got)
                break  # one parcel layer per point (the states' layers do not overlap)
        return found

    async def _parcel_layer(
        self, row: GatherRow, outcomes: list[dict[str, Any]], source: Source, already: bool
    ) -> list[parcels.Parcel] | None:
        """One parcel layer asked: its parcels (stored unless an earlier attempt stored them),
        an empty list when it has none at the point, None when it failed."""
        started = time.monotonic()
        try:
            got = await parcels.parcels_at(self._client, source, row.lat, row.lon)
        except SourceError as exc:
            await self._failed(row, outcomes, source.id, "parcels", exc, started)
            return None
        seconds = round(time.monotonic() - started, 2)
        if not got:
            outcomes.append(
                {
                    "source": source.id,
                    "kind": "parcels",
                    "status": "none",
                    "code": E.GEO_NO_PARCEL,
                    "seconds": seconds,
                }
            )
            return []
        outcomes.append(
            {
                "source": source.id,
                "kind": "parcels",
                "status": "ok",
                "seconds": seconds,
                "parcels": len(got),
            }
        )
        if not already:
            await self._store.add_parcels(
                row, got, credit=source.credit, terms_class=source.terms_class
            )
        return got

    async def _year(self, source: Source, row: GatherRow) -> int | None:
        if source.year_query is None:
            return source.year
        async with self._step("imagery year", source=source.id) as step:
            try:
                return await imagery.year_at(self._client, source, row.lat, row.lon)
            except SourceError as exc:
                # The image is still usable without the year read at the point.
                step.mark(FAILED, exc.code, year_used=source.year)
                return source.year

    async def _store_view(
        self, row: GatherRow, source: Source, kind: str, year: int | None, image: imagery.Image
    ) -> None:
        label = view_label(kind, source.id, year)
        ext = "png" if image.content_type == "image/png" else "jpg"
        uri = f"{gather_prefix(self._bucket, row.study_id, row.id)}{label}.{ext}"
        await self._storage.put(uri, image.data, image.content_type)
        await self._store.add_view(
            ViewRecord(
                gather_id=row.id,
                study_id=row.study_id,
                source_id=source.id,
                kind=kind,
                label=label,
                year=year,
                year_label=source.year_label,
                leaf_off=source.leaf_off,
                lat=row.lat,
                lon=row.lon,
                pixel_size_m=image.box.pixel_size_m,
                native_pixel_m=source.native_pixel_m,
                bbox=image.box.bbox,
                width=image.box.width,
                height=image.box.height,
                uri=uri,
                content_type=image.content_type,
                sha256=hashlib.sha256(image.data).hexdigest(),
                bytes=len(image.data),
                credit=source.credit,
                terms_class=source.terms_class,
                terms_url=source.terms_url,
                captured_at=self._now(),
            )
        )

    async def _try(
        self,
        row: GatherRow,
        outcomes: list[dict[str, Any]],
        source: Source,
        kind: str,
        year: int | None,
        stored: set[str],
    ) -> bool:
        """Fetch and keep one view; True when it is stored (now or by an earlier attempt)."""
        if view_label(kind, source.id, year) in stored:
            outcomes.append(
                {"source": source.id, "kind": kind, "status": "ok", "year": year, "kept": "earlier"}
            )
            return True
        self._beat(f"{kind} {source.id}")
        async with self._step("imagery", outcomes, view=kind, source=source.id, year=year):
            return await self._fetch_view(row, outcomes, source, kind, year)

    async def _fetch_view(
        self,
        row: GatherRow,
        outcomes: list[dict[str, Any]],
        source: Source,
        kind: str,
        year: int | None,
    ) -> bool:
        started = time.monotonic()
        try:
            image = await imagery.fetch(
                self._client,
                source,
                row.lat,
                row.lon,
                extent_m=self._config.extent_m,
                max_px=self._config.max_px,
            )
        except SourceError as exc:
            await self._failed(row, outcomes, source.id, kind, exc, started)
            return False
        seconds = round(time.monotonic() - started, 2)
        if image.blank:
            outcomes.append(
                {
                    "source": source.id,
                    "kind": kind,
                    "status": "blank",
                    "year": year,
                    "seconds": seconds,
                }
            )
            return False
        await self._store_view(row, source, kind, year, image)
        if kind == "current":
            self._aerial = step_pictures.Aerial(
                image.data, *image.box.bbox, view_label(kind, source.id, year)
            )
        outcome: dict[str, Any] = {
            "source": source.id,
            "kind": kind,
            "status": "ok",
            "year": year,
            "seconds": seconds,
            "pixel_size_m": round(image.box.pixel_size_m, 4),
            "bytes": len(image.data),
        }
        if self._config.source_dates:
            outcome["captured"] = await self._view_captured(row, source, kind, year)
        outcomes.append(outcome)
        return True

    async def _view_captured(
        self, row: GatherRow, source: Source, kind: str, year: int | None
    ) -> dict[str, Any]:
        """``GEO_SOURCE_DATES`` (EVAL_REPORT 178): when the view was taken. The current view's
        image catalogue is asked (:func:`basis.geo.imagery.acquired_at`, one request); a
        history view is dated by its registry year. Never fails the gather."""
        if kind != "current":
            return source_dates.registry_year(source.id, year, source.year_label).record()
        async with self._step("imagery date", source=source.id):
            try:
                got = await imagery.acquired_at(self._client, source, row.lat, row.lon, year)
            except Exception as exc:  # a date is a record; it never fails the gather
                logger.warning(
                    "imagery date not read",
                    extra={"source_id": source.id, "gather_id": str(row.id), "error": repr(exc)},
                )
                got = source_dates.unknown(
                    source.id, source_dates.OVERHEAD, f"the date could not be read: {exc!r}"[:200]
                )
        self._current_captured = got.record()
        return self._current_captured

    async def _imagery(
        self, row: GatherRow, outcomes: list[dict[str, Any]], stored: set[str]
    ) -> tuple[tuple[str, int | None] | None, dict[str, int | None]]:
        candidates = registry.covering(self._sources, row.lat, row.lon, "imagery")
        years = {s.id: await self._year(s, row) for s in candidates if s.year_query is not None}
        for source in registry.rank(candidates, years):
            year = years.get(source.id, source.year)
            if await self._try(row, outcomes, source, "current", year, stored):
                return (source.id, year), years
        outcomes.append(
            {"source": None, "kind": "current", "status": "none", "code": E.GEO_NO_IMAGERY}
        )
        return None, years

    async def _history(
        self,
        row: GatherRow,
        outcomes: list[dict[str, Any]],
        stored: set[str],
        current: tuple[str, int | None] | None,
        years: dict[str, int | None],
    ) -> None:
        candidates = registry.covering(self._sources, row.lat, row.lon, "imagery")
        for year, ranked in registry.history_plan(registry.rank(candidates, years), years):
            if current is not None and current[1] == year:
                continue  # the current view is that year's view
            for source in ranked:
                if await self._try(row, outcomes, source, "history", year, stored):
                    break

    async def _lidar(
        self, row: GatherRow, outcomes: list[dict[str, Any]], found: Sequence[parcels.Parcel]
    ) -> dict[str, Any] | None:
        self._beat("lidar")
        under = [p for p in found if p.under_pin]
        if under:
            w, s, e, n = geojson_bounds(under[0].geometry)
            pad = lidar.box_around((w + e) / 2, (s + n) / 2, LIDAR_MARGIN_M)
            grow = (pad[2] - pad[0]) / 2, (pad[3] - pad[1]) / 2
            box = (w - grow[0], s - grow[1], e + grow[0], n + grow[1])
        else:
            box = lidar.box_around(row.lon, row.lat, LIDAR_NO_PARCEL_HALF_M)
        on_record: dict[str, Any] | None = None
        widened = False
        narrow = box
        not_widened: str | None = None
        by_footprint = (
            self._config.lidar_area == "footprint" and self._config.shell and self._config.structure
        )
        lot_note: str | None = None
        if by_footprint and not under:
            # GEO_LIDAR_AREA (EVAL_REPORT 136): where no parcel bounds the read, the footprint
            # on record is asked first and the 80 m square grows to hold it. The same one
            # request, made earlier. A parcel's area is never grown: the lot is the property,
            # and the cut at its edge is what refuses one unit of an attached row.
            on_record = await self._structure(row, outcomes)
            ring = on_record.get("outline")
            if isinstance(ring, list):
                wide = widen_to_footprint((row.lon, row.lat), box, ring)
                widened, box = wide != box, wide
        shift = (
            datum.lidar_shift_m(row.lat, row.lon)
            if self._config.lidar_datum == "nad83"
            else lidar.NO_SHIFT
        )
        asked = self._config.lidar_outline
        started = time.monotonic()

        async def summarized(area: Box) -> lidar.LidarSummary | None:
            async with self._step("lidar source", source=LIDAR_SOURCE) as step:
                got = await lidar.summarize(
                    self._client,
                    row.lon,
                    row.lat,
                    area,
                    max_nodes=self._config.lidar_max_nodes,
                    shift_m=shift,
                    outline=asked,
                    **self._ranking(),
                )
                if got is None:
                    step.mark("none", E.GEO_NO_LIDAR)
                return got

        try:
            try:
                summary = await summarized(box)
            except SourceError as exc:
                if widened:
                    # The larger area could not be read (more tiles than GEO_LIDAR_MAX_NODES
                    # over a very large building, most often): the area as it was, and the
                    # record says.
                    widened, box, not_widened = False, narrow, exc.detail[:200]
                elif by_footprint and under and exc.code == E.GEO_LIDAR_UNREADABLE:
                    # A lot of more tiles than the limit (a campus, a plant): the lidar was
                    # not read at all. The part of the lot round the building is.
                    on_record = await self._structure(row, outcomes)
                    part = lot_part((row.lon, row.lat), box, on_record.get("outline"))
                    if part == box:
                        raise
                    box, lot_note = part, exc.detail[:200]
                else:
                    raise
                summary = await summarized(box)
        except SourceError as exc:
            await self._failed(row, outcomes, LIDAR_SOURCE, "lidar", exc, started)
            return None
        seconds = round(time.monotonic() - started, 2)
        second: shell.PointsRead | None = None
        fallback: Any = None  # the module of the source that read the points, past the first
        third: usgs_tiles.TilesRead | None = None
        if summary is None:
            outcomes.append(
                {
                    "source": LIDAR_SOURCE,
                    "kind": "lidar",
                    "status": "none",
                    "code": E.GEO_NO_LIDAR,
                    "seconds": seconds,
                }
            )
            if self._config.lidar_fallback == "off" or not self._config.shell:
                return None
            # GEO_LIDAR_FALLBACK=noaa+usgs (EVAL_REPORT 155): where NOAA has none either, or
            # fails, the USGS work-unit tiles. With noaa, everything below is as it was.
            then_usgs = self._config.lidar_fallback == "noaa+usgs"
            noaa_failed = False
            # GEO_LIDAR_FALLBACK (EVAL_REPORT 137): where the federal index has no lidar, the
            # same area from NOAA's coastal surveys, read once for the summary and the shell.
            started = time.monotonic()
            try:
                try:
                    second = await self._second(row, box)
                except SourceError as exc:
                    if not widened:
                        raise
                    widened, box, not_widened = False, narrow, exc.detail[:200]
                    second = await self._second(row, box)
            except SourceError as exc:
                await self._failed(row, outcomes, noaa.SOURCE, "lidar", exc, started)
                if not then_usgs:
                    return None
                noaa_failed, second = True, None
            seconds = round(time.monotonic() - started, 2)
            if second is None:
                if not noaa_failed:
                    outcomes.append(
                        {
                            "source": noaa.SOURCE,
                            "kind": "lidar",
                            "status": "none",
                            "code": E.GEO_NO_LIDAR,
                            "seconds": seconds,
                        }
                    )
                if not then_usgs:
                    return None
                started = time.monotonic()
                third = await self._third(row, box, outcomes, started)
                if third is None:
                    return None
                seconds = round(time.monotonic() - started, 2)
                second, fallback = third.read, usgs_tiles
                summary = await asyncio.to_thread(
                    usgs_tiles.summarize, third, row.lon, row.lat, box, shift, asked
                )
            else:
                fallback = noaa
                summary = await asyncio.to_thread(
                    noaa.summarize, second, row.lon, row.lat, box, shift, asked
                )
        outcomes.append(
            {
                "source": LIDAR_SOURCE if fallback is None else fallback.SOURCE,
                "kind": "lidar",
                "status": "ok",
                "seconds": seconds,
                "nodes": summary.nodes,
                "bytes": summary.bytes,
            }
        )
        out = asdict(summary)
        # The reader's days flown are stored as the record's dates (GEO_SOURCE_DATES), never as
        # themselves: a record made with the setting off holds what it held before.
        out.pop("flown", None)
        # The settings in force, always (EVAL_REPORT 161). Beside them, a record made with the
        # defaults holds exactly what it held before EVAL_REPORT 129.
        out[trace.SETTINGS] = self._config.lidar_settings()
        if asked == "grid":
            out.pop("outline_method", None)
        if shift != lidar.NO_SHIFT:
            out["datum_shift_m"] = [round(shift[0], 3), round(shift[1], 3)]
        out["box_lonlat"] = list(box)
        if widened:
            out["area"] = "footprint"
        elif not_widened is not None:
            out["area"] = "fixed"
            out["area_note"] = (
                f"the area holding the footprint on record was not read: {not_widened}"
            )
        elif lot_note is not None:
            out["area"] = "lot_part"
            out["area_note"] = (
                f"the lot was not read whole ({lot_note}): the part round the building was"
            )
        if second is None:
            out["credit"] = lidar.CREDIT
            out["terms_class"] = "public-domain"
            out["terms_url"] = lidar.TERMS_URL
        else:
            out["source"] = fallback.SOURCE
            out["source_name"] = fallback.NAME
            out["credit"] = fallback.CREDIT
            out["terms_class"] = fallback.TERMS_CLASS
            out["terms_url"] = fallback.TERMS_URL
            if third is not None:
                out["tile_lookup"] = third.lookup
                out["tile_connections"] = third.connections
        if self._config.source_dates:
            out.update(await self._lidar_dates(row, summary, fallback, third))
        if summary.building is None:
            out["code"] = E.GEO_NO_BUILDING
        elif summary.building.reaches_box_edge:
            out["code"] = E.GEO_LIDAR_FOOTPRINT_UNCERTAIN
        else:
            out["code"] = None
        if self._config.shell:
            needs_footprint = (
                self._config.shell_keep != "off" or self._config.shell_rough_roofs != "off"
            )
            if self._config.structure and needs_footprint and on_record is None:
                # GEO_SHELL_KEEP (EVAL_REPORT 154) and GEO_SHELL_ROUGH_ROOFS (EVAL_REPORT
                # 209): the shell needs the footprint on record, so the same one request is
                # made before it.
                on_record = await self._structure(row, outcomes)
            out["shell"] = await self._shell(row, box, shift, asked, second, on_record)
            if self._config.structure:
                out["structure"] = (
                    on_record if on_record is not None else await self._structure(row, outcomes)
                )
            if self._config.overhead and isinstance(out["shell"], dict) and out["shell"]:
                out["overhead"] = await self._overhead(row)
        return out

    async def _lidar_dates(
        self,
        row: GatherRow,
        summary: lidar.LidarSummary,
        fallback: Any,
        third: usgs_tiles.TilesRead | None,
    ) -> dict[str, Any]:
        """``GEO_SOURCE_DATES`` (EVAL_REPORT 178): the survey's dates, as
        :func:`basis.geo.source_dates.lidar_record` stores them: the days its points over the
        building were flown (read with them), its published collection window (the federal
        index's work unit, asked once; NOAA's catalogue, packaged; the USGS work unit read)
        and the year in its name. Never fails the gather: what could not be read is a date
        unknown with the reason."""
        source = LIDAR_SOURCE if fallback is None else str(fallback.SOURCE)
        name = summary.project
        if fallback is noaa:
            name_year = source_dates.title_year(name)
        else:
            name_year = lidar.survey_year(name)
        named = source_dates.name_captured(source, name, name_year)
        published: source_dates.Captured | None
        unit: str | None = None
        self._beat("lidar dates")
        async with self._step("lidar dates", source=source):
            try:
                if fallback is None:
                    published, unit = await source_dates.work_unit_window(
                        self._client, row.lon, row.lat, name, summary.flown, source
                    )
                elif fallback is noaa:
                    published = source_dates.noaa_captured(source, name)
                elif third is not None:
                    got = third.unit
                    unit = got.name
                    published = source_dates.window_captured(
                        source,
                        source_dates.WorkUnit(
                            got.name,
                            got.project,
                            got.link,
                            source_dates.ms_date(got.collect_start),
                            source_dates.ms_date(got.collect_end),
                        ),
                        "read",
                    )
                else:
                    published = None
            except Exception as exc:  # a date is a record; it never fails the gather
                logger.warning(
                    "lidar dates not read",
                    extra={"source_id": source, "gather_id": str(row.id), "error": repr(exc)},
                )
                published = source_dates.unknown(
                    source,
                    source_dates.LIDAR,
                    f"the published dates could not be read: {exc!r}"[:200],
                )
        return source_dates.lidar_record(source, summary.flown, published, named, unit)

    async def _overhead(self, row: GatherRow) -> dict[str, Any]:
        """``MEASURE_DRAFTS_OVERHEAD_CHECK`` (EVAL_REPORT 175): the roof outline the current view
        shows at the pin (:func:`basis.geo.overhead.outline_at`), or why there is none. The
        drafts are checked against it; a failure here never fails the gather."""
        self._beat("overhead outline")
        async with self._step("overhead outline") as step:
            aerial = self._aerial or await self._stored_aerial(row)
            if aerial is None:
                got: dict[str, Any] = {
                    "code": E.GEO_NO_OVERHEAD_OUTLINE,
                    "why": "the gather stored no current aerial view",
                }
            elif self._outliner is not None:
                got = await self._outliner.outline(
                    overhead.View(
                        aerial.data,
                        aerial.xmin,
                        aerial.ymin,
                        aerial.xmax,
                        aerial.ymax,
                        aerial.label,
                    ),
                    row.lon,
                    row.lat,
                    row.study_id,
                )
            elif self._segmenter is None:
                got = {
                    "picture": aerial.label,
                    "code": E.GEO_NO_OVERHEAD_OUTLINE,
                    "why": "no segmenter in this worker",
                }
            else:
                view = overhead.View(
                    aerial.data, aerial.xmin, aerial.ymin, aerial.xmax, aerial.ymax, aerial.label
                )
                got = await asyncio.to_thread(
                    overhead.outline_at, view, row.lon, row.lat, self._segmenter
                )
            step.mark("ok" if got.get("code") is None else "none", got.get("code"))
            if self._config.source_dates and self._current_captured is not None:
                got = {**got, "captured": self._current_captured}
            return got

    async def _structure(self, row: GatherRow, outcomes: list[dict[str, Any]]) -> dict[str, Any]:
        """``GEO_STRUCTURE``: the building footprint on record at the pin (EVAL_REPORT 133),
        kept beside the shell for the drafts' size check. A source that fails is an incident
        like any other and leaves its code here; the shell is stored either way."""
        self._beat("structure")
        async with self._step("structure", outcomes, source=structures.SOURCE):
            return await self._structure_read(row, outcomes)

    async def _structure_read(
        self, row: GatherRow, outcomes: list[dict[str, Any]]
    ) -> dict[str, Any]:
        started = time.monotonic()
        try:
            found = await structures.structure_at(self._client, row.lon, row.lat)
        except SourceError as exc:
            await self._failed(row, outcomes, structures.SOURCE, "structure", exc, started)
            return {"source": structures.SOURCE, "code": exc.code}
        seconds = round(time.monotonic() - started, 2)
        if found is None:
            outcomes.append(
                {
                    "source": structures.SOURCE,
                    "kind": "structure",
                    "status": "none",
                    "code": E.GEO_NO_STRUCTURE,
                    "seconds": seconds,
                }
            )
            return {"source": structures.SOURCE, "code": E.GEO_NO_STRUCTURE}
        outcomes.append(
            {"source": structures.SOURCE, "kind": "structure", "status": "ok", "seconds": seconds}
        )
        record = structures.as_record(found)
        if self._config.source_dates:
            record["captured"] = source_dates.structure_captured(
                structures.SOURCE, found.image_date
            ).record()
        return record

    async def _second(self, row: GatherRow, box: Box) -> shell.PointsRead | None:
        self._beat("lidar second source")
        async with self._step("lidar source", source=noaa.SOURCE) as step:
            got = await noaa.read_points(
                self._client, row.lon, row.lat, box, max_nodes=self._config.lidar_max_nodes
            )
            if got is None:
                step.mark("none", E.GEO_NO_LIDAR)
            return got

    async def _third(
        self, row: GatherRow, box: Box, outcomes: list[dict[str, Any]], started: float
    ) -> usgs_tiles.TilesRead | None:
        """The third source (EVAL_REPORT 155): the USGS work-unit tiles over the area, read
        whole, capped in bytes and seconds, each over ``GEO_LIDAR_TILE_CONNECTIONS``
        connections (EVAL_REPORT 163). A failure is recorded as any source's is, and the
        gather goes on with no lidar. A read the server limited (it refused a connection with
        429 or 503, waited out and asked again up to a few times a tile, EVAL_REPORT 165) is
        recorded as an incident too, with that status and the count, though the read
        succeeded."""
        self._beat("lidar third source")
        async with self._step("lidar source", outcomes, source=usgs_tiles.SOURCE):
            return await self._third_read(row, box, outcomes, started)

    async def _third_read(
        self, row: GatherRow, box: Box, outcomes: list[dict[str, Any]], started: float
    ) -> usgs_tiles.TilesRead | None:
        more: dict[str, Any] = {}
        if self._config.lidar_tile_connections > 1:  # 1: the call it always was
            more["connections"] = self._config.lidar_tile_connections
        try:
            got = await usgs_tiles.read_points_within(
                self._config.lidar_tile_deadline_s,
                self._client,
                row.lon,
                row.lat,
                box,
                max_bytes=self._config.lidar_tile_max_bytes,
                progress=lambda n: self._beat(f"lidar third source {n} bytes"),
                **more,
            )
        except SourceError as exc:
            await self._failed(row, outcomes, usgs_tiles.SOURCE, "lidar", exc, started)
            return None
        if got is not None and got.throttled is not None:
            await self._throttled(row, got, started)
        if got is None:
            outcomes.append(
                {
                    "source": usgs_tiles.SOURCE,
                    "kind": "lidar",
                    "status": "none",
                    "code": E.GEO_NO_LIDAR,
                    "seconds": round(time.monotonic() - started, 2),
                }
            )
        return got

    async def _throttled(self, row: GatherRow, got: usgs_tiles.TilesRead, started: float) -> None:
        """The incident of a tile download the server limited (EVAL_REPORT 163): the code and
        the status a failed request has, and a ``geo.source_failed`` event whose ``status`` is
        ``throttled`` and whose ``refusals`` is how many times the server refused (EVAL_REPORT
        165). It is not one of the gather's ``sources``: the read went on, and its own outcome
        there is ``ok``."""
        detail = (
            f"HTTP {got.throttled} to a further connection for a lidar tile, "
            f"{got.refusals} refusal{'' if got.refusals == 1 else 's'} in all: read over "
            f"{got.connections} of {self._config.lidar_tile_connections} connections"
        )
        logger.warning(
            "public source limited a download",
            extra={
                "error_code": E.GEO_SOURCE_HTTP,
                "source_id": usgs_tiles.SOURCE,
                "gather_id": str(row.id),
                "http_status": got.throttled,
            },
        )
        await self._store.source_failed(
            row,
            {
                "source": usgs_tiles.SOURCE,
                "kind": "lidar",
                "status": "throttled",
                "code": E.GEO_SOURCE_HTTP,
                "detail": detail,
                "refusals": got.refusals,
                "seconds": round(time.monotonic() - started, 2),
            },
            Incident(
                code=E.GEO_SOURCE_HTTP,
                source_id=usgs_tiles.SOURCE,
                at=self._now(),
                study_id=row.study_id,
                gather_id=row.id,
                url=got.throttled_url,
                http_status=got.throttled,
                detail=detail,
            ),
        )

    def _ranking(self) -> dict[str, bool]:
        """The readers' ranking argument, sent only when ``GEO_LIDAR_SUFFIX_YEAR`` is on: off,
        both calls are the calls they were."""
        return {"suffix_year": True} if self._config.lidar_suffix_year else {}

    async def _shell(
        self,
        row: GatherRow,
        box: tuple[float, float, float, float],
        shift: tuple[float, float] = lidar.NO_SHIFT,
        asked: OutlineMethod = "grid",
        second: shell.PointsRead | None = None,
        on_record: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``GEO_SHELL``: the building shell drafted from the same lidar (EVAL_REPORT 105), kept
        beside the summary; nothing prices it. The tiles are read a second time, with their
        return numbers (the summary's reader drops them); ``second`` is the second source's
        points, already read with them (EVAL_REPORT 137). ``on_record`` is the footprint on
        record, which ``GEO_SHELL_KEEP`` keeps a roof larger than it to (EVAL_REPORT 154)."""
        self._beat("lidar shell")
        async with self._step("lidar shell") as step:
            record = await self._shell_read(row, box, shift, asked, second, on_record)
            if set(record) <= {"code", "detail"}:  # no shell: why
                code = record.get("code")
                step.mark("none" if code == E.GEO_NO_LIDAR else FAILED, code)
            return record

    async def _shell_read(
        self,
        row: GatherRow,
        box: tuple[float, float, float, float],
        shift: tuple[float, float],
        asked: OutlineMethod,
        second: shell.PointsRead | None,
        on_record: dict[str, Any] | None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        read = second
        try:
            if read is None:
                read = await shell.read_points(
                    self._client,
                    row.lon,
                    row.lat,
                    box,
                    max_nodes=self._config.lidar_max_nodes,
                    **self._ranking(),
                )
        except SourceError as exc:
            return {"code": exc.code, "detail": exc.detail}
        if read is None:
            return {"code": E.GEO_NO_LIDAR}
        x0, y0 = to_mercator(box[0], box[1])
        x1, y1 = to_mercator(box[2], box[3])
        how: dict[str, Any] = {
            "shift_m": shift,
            "outline": asked,
            "pieces": self._config.shell_pieces,
            "old_classes": self._config.shell_old_classes,
            "wall_planes": self._config.shell_wall_planes,
        }
        seen = shell.Seen()
        kept = await asyncio.to_thread(
            shell.derive_kept,
            read.points,
            row.lon,
            row.lat,
            (x0, y0, x1, y1),
            on_record,
            when=self._config.shell_keep,
            by=self._config.shell_keep_by,
            left=self._config.shell_keep_left_out,
            rough=self._config.shell_rough_roofs,
            seen=seen,
            **how,
        )
        # A roof kept to the footprint is re-read below as it was read here.
        got, how = kept.shell, kept.how
        record = shell.as_record(got)
        if kept.note is not None:
            record["kept_to_footprint"] = kept.note
        if kept.rough is not None:
            # GEO_SHELL_ROUGH_ROOFS (EVAL_REPORT 209): this shell is the second read, made
            # with the looser flatness limit because the first found no building.
            record["rough_roof"] = kept.rough
        if self._config.shell_upper_roof == "flag" and got.eave_main_m is not None:
            # GEO_SHELL_UPPER_ROOF (EVAL_REPORT 206): how much of the roof starts a level above
            # the main eave, kept beside the shell; the shell itself is the shell it was.
            upper = await asyncio.to_thread(shell.upper_roof, got, seen, how)
            if upper is not None:
                record["upper_roof"] = shell.upper_roof_record(upper)
        if self._config.shell_height_reads > 1 and got.eave_main_m is not None:
            # GEO_SHELL_HEIGHT_READS (EVAL_REPORT 135): the wall height read again, kept
            # beside the one read; the shell itself is the shell it was.
            heights: list[float | None] = []
            for k in range(self._config.shell_height_reads):
                # One re-read a thread call, with a heartbeat between: a large roof's nine
                # re-reads took 71 CPU seconds (EVAL_REPORT 136); the heartbeat is 5 minutes.
                self._beat(f"lidar shell wall height {k + 1}")
                heights.append(
                    await asyncio.to_thread(
                        shell.reread_one, read.points, row.lon, row.lat, (x0, y0, x1, y1), k, **how
                    )
                )
            again = shell.weigh_rereads(heights)
            record["wall_height"] = shell.wall_height_record(again)
        if self._config.shell_side_grades == "read" and got.eave_main_m is not None:
            # GEO_SHELL_SIDE_GRADES (EVAL_REPORT 153): each side's own ground, kept beside the
            # shell; the shell itself is the shell it was.
            named = [(name, az) for name, az, _, _ in facade.sides(list(got.wall_outline_m))]
            if named and self._config.shell_side_grade_rule == "ramp":
                # GEO_SHELL_SIDE_GRADE_RULE (EVAL_REPORT 200): the ground a metre deeper, and
                # the record marked so its readers take it by the ramp.
                strip = shell.SIDE_GRADE_RAMP_STRIP_M
                grades = await asyncio.to_thread(
                    shell.side_grades, read.points, row.lon, row.lat, got, named, strip_m=strip
                )
                record["side_grades"] = shell.side_grades_record(grades, strip_m=strip, rule="ramp")
            elif named:
                grades = await asyncio.to_thread(
                    shell.side_grades, read.points, row.lon, row.lat, got, named
                )
                record["side_grades"] = shell.side_grades_record(grades)
        if asked != "grid":
            record["outline_method"] = got.outline_method
        if self._config.shell_pieces != "all":
            record["pieces"] = self._config.shell_pieces
        if self._config.shell_old_classes != "off":
            record["old_classes"] = self._config.shell_old_classes
        if self._config.shell_wall_planes != "keep":
            record["wall_planes"] = self._config.shell_wall_planes
        if shift != lidar.NO_SHIFT:
            record["datum_shift_m"] = [round(shift[0], 3), round(shift[1], 3)]
        record.update(
            project=read.project,
            nodes=read.nodes,
            bytes=read.bytes,
            seconds=round(time.monotonic() - started, 2),
        )
        if self._pictures.enabled:
            await self._walk_pictures(row, box, read, got, seen)
        return record

    # ------------------------------------------------------------------ step pictures
    async def _walk_pictures(
        self,
        row: GatherRow,
        box: tuple[float, float, float, float],
        read: shell.PointsRead,
        got: shell.Shell,
        seen: shell.Seen,
    ) -> None:
        """EVAL_REPORT 170: the lidar walk, one picture a step (:mod:`basis.geo.step_pictures`),
        and the points it was drawn from, under ``.../public/<gather>/lidar/``. Drawn on a
        thread; a step that cannot be drawn is a ``missing`` row, and nothing here fails the
        gather."""
        self._beat("lidar pictures")
        prefix = f"{gather_prefix(self._bucket, row.study_id, row.id)}lidar/"
        where = Where(row.study_id, SOURCE_LIDAR, row.id, "points", "points")
        if self._keep_points:
            try:
                data = await asyncio.to_thread(step_pictures.points_npz, read.points)
            except Exception as exc:  # the walk is still drawn
                await self._pictures.missing(
                    where, E.PICTURE_RENDER_FAILED, f"{type(exc).__name__}: {exc}"
                )
            else:
                await self._pictures.keep(
                    replace(where, position=0),
                    f"{prefix}points.npz",
                    Drawn(
                        data,
                        "application/x-npz",
                        {
                            "points": int(len(read.points.x)),
                            "project": read.project,
                            "nodes": read.nodes,
                            "bytes_read": read.bytes,
                            "columns": "x y (Web Mercator m) z cls return_number number_of_returns",
                        },
                    ),
                )
        aerial = self._aerial or await self._stored_aerial(row)
        walk_input = step_pictures.WalkInput(
            row.lon, row.lat, box, got, seen, aerial, read.project, read.nodes, read.bytes
        )
        try:
            steps = await asyncio.to_thread(step_pictures.walk, walk_input)
        except Exception as exc:
            await self._pictures.missing(
                replace(where, step="walk", label="walk"),
                E.PICTURE_RENDER_FAILED,
                f"{type(exc).__name__}: {exc}",
            )
            return
        for step in steps:
            at = replace(where, step=step.step, label=step.slug, position=step.position)
            if step.drawn is not None:
                await self._pictures.keep(at, f"{prefix}{step.slug}.jpg", step.drawn)
            elif step.missing is not None:
                await self._pictures.missing(at, step.missing[0], step.missing[1])

    async def _stored_aerial(self, row: GatherRow) -> step_pictures.Aerial | None:
        """The current view an earlier attempt of this gather stored, read back (a retried
        gather keeps its views); None when there is none or it cannot be read."""
        try:
            view = await self._store.current_view(row.id)
            if view is None:
                return None
            data = await self._storage.read(view.uri)
        except Exception:
            logger.warning(
                "the stored aerial view could not be read for the lidar walk", exc_info=True
            )
            return None
        return step_pictures.Aerial(data, *view.bbox, view.label)

    async def _site_check(self, row: GatherRow, found: Sequence[parcels.Parcel]) -> None:
        appraisal = await self._store.appraisal_site_sqft(row.study_id)
        result = site_check.check(found, appraisal, tolerance_pct=self._config.tolerance_pct)
        if result.status in ("no_parcel", "no_appraisal"):
            self._steps.mark("none", None, status=result.status)
            return
        detail = asdict(result)
        detail["parcels"] = list(result.parcels)
        await self._store.site_checked(row, detail, result.code)


def _source_error(exc: BaseException) -> tuple[str, str | None] | None:
    """A public source's error ends its step ``failed`` with the source's code."""
    return (FAILED, exc.code) if isinstance(exc, SourceError) else None
