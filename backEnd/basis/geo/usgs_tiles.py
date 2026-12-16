"""The third public lidar source: USGS 3DEP work-unit tiles, read whole (EVAL_REPORT 155;
``GEO_LIDAR_FALLBACK=noaa+usgs``).

The federal index the product reads first (:mod:`basis.geo.lidar`) and NOAA's coastal surveys
(:mod:`basis.geo.noaa`) leave about 2 % of addresses with no lidar, most of them in Idaho,
Montana, inland Washington, North Dakota and Texas. Most of those addresses do have federal
lidar: USGS publishes each newly delivered work unit as plain LAZ tiles (about 1 km square,
tens of MB each) before, and sometimes long before, it is converted to the Entwine tiles the
first reader uses. This module reads those tiles.

How a point's tiles are found (the two lookups USGS publishes; section 155.1):

1. **The work units over the point**: the 3DEP elevation index map service's lidar point
   cloud layer (:data:`INDEX_URL`, one feature per work unit, the Work Unit Extent Spatial
   Metadata's fields: ``workunit``, ``lpc_link`` the folder its tiles are in, ``collect_start``,
   ``ql``, ``lpc_category``, ``vert_crs``), queried at the pin. Ranked newest flight first
   (ties: one that meets the base specification first), the first :data:`MAX_UNITS` tried. If
   the service fails the read fails with its code and the gather goes on with no lidar.
2. **The tiles over the area**: The National Map's products API (:data:`TNM_URL`, dataset
   "Lidar Point Cloud (LPC)", the area's box), one request for every work unit, each tile with
   its address, size and outline. That API is known to time out (it answered 504 at 4 of 11
   points in the research of 2026-12-15), so where it fails the work unit's own virtual point
   cloud (``<lpc_link>/<workunit>.vpc``: a GeoJSON feature collection with every tile's outline,
   2 to 25 MB) is read instead, its bytes counted against the cap.

How a tile is read: downloaded whole through :class:`~basis.geo.http.PoliteClient` (the tiles
have no spatial index, so a range read cannot pick the area out), every work unit's tiles
together capped at ``max_bytes`` (``GEO_LIDAR_TILE_MAX_MB``): a work unit whose listed tiles
exceed what is left of the cap is passed over unread, and a download that would pass it is
stopped. Decoded on a thread in chunks, each chunk cut to the area in the tile's own
coordinates before the next is read (a tile holds 15 to 30 million points; the area about
20,000). The coordinate system is the tile's own well-known text (LAS 1.4 tiles carry it as a
record, some after the points): a UTM zone (:mod:`basis.geo.tm`) or a State Plane zone
(Lambert Conformal Conic, :mod:`basis.geo.lcc`), in metres or feet. The heights' unit is the
text's vertical system, or where the text names none, the index's ``vert_crs`` when it is one of
:data:`VERTICAL_UNITS_M`. A tile in any other system is refused, never guessed at. The points
come back as longitude and latitude, then Web Mercator, exactly as the other two readers return
them; NAD 83 longitude and latitude are taken as WGS 84 as both other readers do
(``GEO_LIDAR_DATUM`` applies on top).

A tile with no building class is read like any other: the shell classifies the roof itself
(:func:`basis.geo.shell.own_roof_points`).

A tile over several connections (EVAL_REPORT 163; ``GEO_LIDAR_TILE_CONNECTIONS``). USGS's
download server sends about 120 KB/s a connection, so with ``connections`` above 1 a tile is
read in parts (:meth:`basis.geo.http.PoliteClient.get`): the plain request first, then a
further connection every :data:`~basis.geo.http.CONNECT_INTERVAL_S` for the second half of
what is left, each only where the server answers that range of the same file, and another in
the place of one that has finished. The server refusing a further connection (429 or 503) is
waited out and the connection asked for again, up to a few times a tile (EVAL_REPORT 165), and
the read says so (``TilesRead.throttled``, ``TilesRead.refusals``). The tile lists are read as
one stream as before.
"""

from __future__ import annotations

import asyncio
import io
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import urljoin

import numpy as np

from basis.errors.codes import E
from basis.geo import lcc, lidar, shell, tm
from basis.geo.geometry import to_mercator
from basis.geo.http import PoliteClient, SourceError

SOURCE: Final = "us-usgs-3dep-lidar-tiles"
NAME: Final = "USGS 3DEP lidar work-unit tiles"
CREDIT: Final = lidar.CREDIT
TERMS_CLASS: Final = "public-domain"
TERMS_URL: Final = lidar.TERMS_URL
INDEX_URL: Final = (
    "https://index.nationalmap.gov/arcgis/rest/services/3DEPElevationIndex/MapServer/24/query"
)
TNM_URL: Final = "https://tnmaccess.nationalmap.gov/api/v1/products"
TNM_DATASET: Final = "Lidar Point Cloud (LPC)"
TNM_MAX_ITEMS: Final = 200
MAX_UNITS: Final = lidar.MAX_PROJECTS
#: Points decoded at a time: about 60 MB of arrays, cut to the area before the next chunk.
CHUNK_POINTS: Final = 2_000_000
#: The vertical systems the index names that a tile's heights may be in, by EPSG code: NAVD 88
#: height in metres, in US survey feet and in international feet.
VERTICAL_UNITS_M: Final[dict[str, float]] = {
    "5703": 1.0,
    "6360": 1200.0 / 3937.0,
    "8228": 0.3048,
}
_UNMET: Final = "Does not meet"


@dataclass(frozen=True, slots=True)
class WorkUnit:
    """One work unit the index lists at a point."""

    name: str
    project: str
    link: str  # the folder its tiles are under, no trailing slash
    collect_start: int | None  # milliseconds since 1970, as the index gives it
    ql: str
    category: str
    vert_crs: str
    #: The last day of collection, as the index gives it (EVAL_REPORT 178); None where it
    #: gives none.
    collect_end: int | None = None

    @property
    def year(self) -> int | None:
        if self.collect_start is None:
            return lidar.survey_year(self.name)
        return datetime.fromtimestamp(self.collect_start / 1000, UTC).year

    @property
    def label(self) -> str:
        """The name a stored record carries where a federal project's name would be: the
        work unit's, as the federal index names a converted one (the record's ``source_name``
        says which source it came from)."""
        return self.name


@dataclass(frozen=True, slots=True)
class Tile:
    url: str
    size: int | None  # bytes, where the tile list gives it


@dataclass(frozen=True, slots=True)
class TilesRead:
    """What :func:`read_points` read: the points as the other readers return them, and how."""

    read: shell.PointsRead
    unit: WorkUnit
    lookup: str  # "tnm" or "vpc": where the tile list came from
    tiles: tuple[str, ...]
    seconds_download: float
    seconds_decode: float
    crs: str = ""  # the tiles' coordinate system, as their text names it
    #: The most connections one tile was read over at one time (EVAL_REPORT 163); 1: one
    #: stream.
    connections: int = 1
    #: The status (429 or 503) the server first refused a connection with while a tile was
    #: read in parts, and the tile's address; ``None`` when it refused none.
    throttled: int | None = None
    throttled_url: str | None = None
    #: How many times the server refused a connection over every tile read (EVAL_REPORT 165:
    #: each was asked for again after a wait, up to a few a tile).
    refusals: int = 0


# ------------------------------------------------------------------ finding the tiles


def _unit(attrs: Mapping[str, Any]) -> WorkUnit | None:
    name, link = attrs.get("workunit"), attrs.get("lpc_link")
    if not isinstance(name, str) or not isinstance(link, str) or not link.startswith("https://"):
        return None
    start, end = attrs.get("collect_start"), attrs.get("collect_end")
    return WorkUnit(
        name=name,
        project=str(attrs.get("project") or ""),
        link=link.rstrip("/"),
        collect_start=int(start) if isinstance(start, int | float) else None,
        ql=str(attrs.get("ql") or ""),
        category=str(attrs.get("lpc_category") or ""),
        vert_crs=str(attrs.get("vert_crs") or ""),
        collect_end=int(end) if isinstance(end, int | float) else None,
    )


def rank(units: Sequence[WorkUnit]) -> list[WorkUnit]:
    """Newest flight first; at the same start, a unit that meets the specification first."""
    return sorted(
        units,
        key=lambda u: (u.collect_start or 0, u.category != _UNMET, u.name),
        reverse=True,
    )


async def work_units(client: PoliteClient, lon: float, lat: float) -> list[WorkUnit]:
    """The work units whose outline holds the point, ranked (:func:`rank`)."""
    fetched = await client.get(
        INDEX_URL,
        {
            "geometry": f"{lon},{lat}",
            "geometryType": "esriGeometryPoint",
            "inSR": "4326",
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": (
                "workunit,project,lpc_link,collect_start,collect_end,ql,lpc_category,vert_crs"
            ),
            "returnGeometry": "false",
            "f": "json",
        },
    )
    doc = fetched.json()
    if not isinstance(doc, dict) or "error" in doc or not isinstance(doc.get("features"), list):
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE, "the lidar work-unit index gave no features", url=INDEX_URL
        )
    units = [_unit(f.get("attributes") or {}) for f in doc["features"] if isinstance(f, dict)]
    return rank([u for u in units if u is not None])


def _meets(a: Sequence[float], b: Sequence[float]) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


async def tnm_items(client: PoliteClient, box: Sequence[float]) -> list[dict[str, Any]]:
    """Every lidar tile The National Map lists over the lon/lat box."""
    fetched = await client.get(
        TNM_URL,
        {
            "datasets": TNM_DATASET,
            "bbox": ",".join(f"{v:.7f}" for v in box),
            "max": TNM_MAX_ITEMS,
            "outputFormat": "JSON",
        },
    )
    doc = fetched.json()
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE, "the tile list is not a list of items", url=TNM_URL
        )
    return [i for i in doc["items"] if isinstance(i, dict)]


def tiles_listed(unit: WorkUnit, items: Sequence[Mapping[str, Any]]) -> list[Tile]:
    """The unit's tiles among The National Map's items: those under its folder."""
    out: dict[str, Tile] = {}
    for item in items:
        url = item.get("downloadLazURL") or item.get("downloadURL")
        if not isinstance(url, str) or not url.startswith(unit.link + "/"):
            continue
        if not url.lower().endswith(".laz"):
            continue
        size = item.get("sizeInBytes")
        out[url] = Tile(url, int(size) if isinstance(size, int | float) else None)
    return [out[u] for u in sorted(out)]


def vpc_url(unit: WorkUnit) -> str:
    return f"{unit.link}/{unit.name}.vpc"


def tiles_in_vpc(unit: WorkUnit, doc: Mapping[str, Any], box: Sequence[float]) -> list[Tile]:
    """The unit's tiles whose outline (lon/lat, from the virtual point cloud) meets the box."""
    out: dict[str, Tile] = {}
    base = vpc_url(unit)
    for feature in doc.get("features") or []:
        if not isinstance(feature, dict):
            continue
        bbox = feature.get("bbox")
        href = ((feature.get("assets") or {}).get("data") or {}).get("href")
        if not isinstance(bbox, list) or len(bbox) not in (4, 6) or not isinstance(href, str):
            continue
        w, s = float(bbox[0]), float(bbox[1])
        e, n = (float(bbox[2]), float(bbox[3])) if len(bbox) == 4 else (bbox[3], bbox[4])
        if _meets((w, s, float(e), float(n)), box):
            url = urljoin(base, href)
            out[url] = Tile(url, None)
    return [out[u] for u in sorted(out)]


# ------------------------------------------------------------------ reading a tile

Projection = tm.Projection | lcc.Projection


@dataclass(frozen=True, slots=True)
class Frame:
    projection: Projection
    z_unit_m: float
    wkt: str

    def forward(self, lon: tm.Array, lat: tm.Array) -> tuple[tm.Array, tm.Array]:
        if isinstance(self.projection, lcc.Projection):
            return lcc.forward(lon, lat, self.projection)
        return tm.forward(lon, lat, self.projection)

    def inverse(self, x: tm.Array, y: tm.Array) -> tuple[tm.Array, tm.Array]:
        if isinstance(self.projection, lcc.Projection):
            return lcc.inverse(x, y, self.projection)
        return tm.inverse(x, y, self.projection)


def frame_of(wkt: str, vert_crs: str) -> Frame | str:
    """The tile's frame from its well-known text, or the reason it is refused."""
    if not wkt:
        return "the tile states its coordinate system in no text record"
    projection: Projection | None = tm.parse(wkt) or lcc.parse(wkt)
    if projection is None:
        return "its coordinate system is not UTM or a two-parallel Lambert zone"
    z = tm.vertical_unit_m(wkt)
    if z is None and not re.search(r"VERT_?CS\s*\[|VERTCRS\s*\[", wkt, re.IGNORECASE):
        z = VERTICAL_UNITS_M.get(vert_crs)
    if z is None:
        return "the unit of its heights is not stated"
    return Frame(projection, z, wkt)


_CRS_NAME: Final = re.compile(r'(?:PROJCS|PROJCRS)\s*\[\s*"([^"]+)"', re.IGNORECASE)


def crs_name(wkt: str) -> str:
    """The projected system's name in the text (``NAD83(2011) / UTM zone 11N``)."""
    found = _CRS_NAME.search(wkt)
    return found.group(1) if found else ""


def _wkt(header: Any) -> str:
    for record in list(header.vlrs) + list(getattr(header, "evlrs", None) or []):
        if getattr(record, "user_id", "") == "LASF_Projection" and record.record_id == 2112:
            text = getattr(record, "string", None)
            if text is None:
                raw = getattr(record, "record_data", b"") or b""
                text = bytes(raw).decode("utf-8", "replace")
            return str(text).rstrip("\x00").strip()
    return ""


def tile_box(box_lonlat: Sequence[float], frame: Frame) -> tuple[float, float, float, float]:
    """The lon/lat box in the tile's coordinates: the box of its corners and edge midpoints
    projected (a projected box's sides bow, by millimetres at this size)."""
    w, s, e, n = box_lonlat
    lons = np.array([w, (w + e) / 2, e, e, e, (w + e) / 2, w, w])
    lats = np.array([s, s, s, (s + n) / 2, n, n, n, (s + n) / 2])
    x, y = frame.forward(lons, lats)
    return (float(x.min()), float(y.min()), float(x.max()), float(y.max()))


def decode_tile(
    data: bytes, box_lonlat: Sequence[float], vert_crs: str
) -> tuple[shell.ShellPoints, Frame | str]:
    """One whole LAZ tile's points inside the box, in the tile's own coordinates (``z`` in its
    own unit), and its frame; or no points and the reason the tile is refused. Read in chunks
    of :data:`CHUNK_POINTS`, each cut to the box. CPU work: call it on a thread."""
    import laspy

    empty = shell.ShellPoints.concat([])
    try:
        with laspy.open(io.BytesIO(data)) as reader:
            frame = frame_of(_wkt(reader.header), vert_crs)
            if isinstance(frame, str):
                return empty, frame
            x0, y0, x1, y1 = tile_box(box_lonlat, frame)
            parts: list[shell.ShellPoints] = []
            for chunk in reader.chunk_iterator(CHUNK_POINTS):
                x = np.asarray(chunk.x, dtype=np.float64)
                y = np.asarray(chunk.y, dtype=np.float64)
                k = (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
                if not k.any():
                    continue
                parts.append(
                    shell.ShellPoints(
                        x[k],
                        y[k],
                        np.asarray(chunk.z, dtype=np.float64)[k],
                        np.asarray(chunk.classification, dtype=np.int64)[k],
                        np.asarray(chunk.return_number, dtype=np.int64)[k],
                        np.asarray(chunk.number_of_returns, dtype=np.int64)[k],
                        t=None if (t := lidar.gps_time(chunk)) is None else t[k],
                    )
                )
    except Exception as exc:  # laspy raises several types for a bad file
        raise SourceError(E.GEO_LIDAR_UNREADABLE, f"a tile is not readable LAZ: {exc}") from exc
    return shell.ShellPoints.concat(parts), frame


def to_product_frame(
    points: shell.ShellPoints, frame: Frame, box_mercator: Sequence[float], name: str
) -> shell.ShellPoints:
    """The tile's points as the shell takes them: Web Mercator ``x`` and ``y``, heights in
    metres, cut to the box asked for."""
    lon, lat = frame.inverse(points.x, points.y)
    x, y = to_mercator_arrays(lon, lat)
    moved = shell.ShellPoints(
        x,
        y,
        points.z * frame.z_unit_m,
        points.cls,
        points.return_number,
        points.number_of_returns,
        name,
        points.t,
    )
    return moved.within(box_mercator)


def to_mercator_arrays(lon: tm.Array, lat: tm.Array) -> tuple[tm.Array, tm.Array]:
    earth = 6378137.0
    x = np.radians(lon) * earth
    y = np.log(np.tan(np.pi / 4.0 + np.radians(lat) / 2.0)) * earth
    return np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)


# ------------------------------------------------------------------ the read


async def read_points(
    client: PoliteClient,
    lon: float,
    lat: float,
    box_lonlat: tuple[float, float, float, float],
    *,
    max_bytes: int,
    progress: Callable[[int], None] | None = None,
    units: Sequence[WorkUnit] | None = None,
    connections: int = 1,
) -> TilesRead | None:
    """The points in the box from the newest work unit that has any there, in the frame
    :func:`basis.geo.shell.read_points` returns them in. ``None`` when no work unit holds the
    point, or none of the first :data:`MAX_UNITS` has a readable point in the box (a unit whose
    tiles are in a system that is not read is passed over and listed in ``skipped``). Raises
    :class:`SourceError` when a source fails, and with
    :data:`~basis.errors.codes.E.GEO_SOURCE_TOO_LARGE` when the only units with tiles there
    were passed over for the cap. ``progress`` is called with the bytes received (a
    heartbeat). ``units`` replaces the index lookup (the tests and the harness).
    ``connections`` above 1 reads each tile over up to that many connections (the module
    docstring); 1 is one stream, as before."""
    ranked = await work_units(client, lon, lat) if units is None else rank(units)
    if not ranked:
        return None
    x0, y0 = to_mercator(box_lonlat[0], box_lonlat[1])
    x1, y1 = to_mercator(box_lonlat[2], box_lonlat[3])
    box = (x0, y0, x1, y1)
    try:
        items: list[dict[str, Any]] | None = await tnm_items(client, box_lonlat)
    except SourceError:
        items = None  # the work units' own tile lists instead
    spent = 0
    skipped: list[str] = []
    too_large: list[str] = []
    received = 0
    most = 1
    throttled: tuple[int, str] | None = None
    refusals = 0

    def counted(now: int) -> None:
        if progress is not None:
            progress(received + now)

    for unit in ranked[:MAX_UNITS]:
        lookup = "tnm"
        if items is not None:
            tiles = tiles_listed(unit, items)
        else:
            lookup = "vpc"
            try:
                got = await client.get(vpc_url(unit), max_bytes=max_bytes - spent, progress=counted)
            except SourceError as exc:
                if exc.code == E.GEO_SOURCE_TOO_LARGE:
                    too_large.append(unit.label)
                    continue
                if exc.status == 404:  # an older unit with no virtual point cloud
                    skipped.append(f"{unit.label}: no tile list")
                    continue
                raise
            spent += len(got.content)
            received += len(got.content)
            doc = await asyncio.to_thread(got.json)
            tiles = tiles_in_vpc(unit, doc if isinstance(doc, dict) else {}, box_lonlat)
        if not tiles:
            skipped.append(f"{unit.label}: no tile over the area")
            continue
        listed = sum(t.size or 0 for t in tiles)
        if spent + listed > max_bytes:
            too_large.append(f"{unit.label}: {listed} bytes in {len(tiles)} tiles")
            continue
        parts: list[shell.ShellPoints] = []
        refused: str | None = None
        unit_bytes = 0
        seconds_download = seconds_decode = 0.0
        crs = ""
        for tile in tiles:
            started = time.monotonic()
            try:
                if connections > 1:
                    fetched = await client.get(
                        tile.url,
                        max_bytes=max_bytes - spent,
                        progress=counted,
                        connections=connections,
                    )
                else:
                    fetched = await client.get(
                        tile.url, max_bytes=max_bytes - spent, progress=counted
                    )
            except SourceError as exc:
                if exc.code != E.GEO_SOURCE_TOO_LARGE:
                    raise
                refused = "too large"
                break
            seconds_download += time.monotonic() - started
            most = max(most, fetched.connections)
            refusals += fetched.refusals
            if fetched.throttled is not None and throttled is None:
                throttled = (fetched.throttled, tile.url)
            spent += len(fetched.content)
            unit_bytes += len(fetched.content)
            received += len(fetched.content)
            started = time.monotonic()
            raw, frame = await asyncio.to_thread(
                decode_tile, fetched.content, box_lonlat, unit.vert_crs
            )
            if isinstance(frame, str):
                refused = frame
                break
            crs = crs_name(frame.wkt)
            parts.append(await asyncio.to_thread(to_product_frame, raw, frame, box, unit.label))
            seconds_decode += time.monotonic() - started
        if refused == "too large":
            too_large.append(f"{unit.label}: over the cap after {unit_bytes} bytes")
            continue
        if refused is not None:
            skipped.append(f"{unit.label}: {refused}")
            continue
        points = shell.ShellPoints.concat(parts, unit.label)
        if points.x.size == 0:
            skipped.append(f"{unit.label}: no point in the area")
            continue
        return TilesRead(
            read=shell.PointsRead(points, unit.label, unit.link, len(tiles), spent, tuple(skipped)),
            unit=unit,
            lookup=lookup,
            tiles=tuple(t.url for t in tiles),
            seconds_download=round(seconds_download, 2),
            seconds_decode=round(seconds_decode, 2),
            crs=crs,
            connections=most,
            throttled=None if throttled is None else throttled[0],
            throttled_url=None if throttled is None else throttled[1],
            refusals=refusals,
        )
    if too_large:
        raise SourceError(
            E.GEO_SOURCE_TOO_LARGE,
            f"lidar tiles over the {max_bytes} byte cap: " + "; ".join(too_large)[:300],
        )
    return None


async def read_points_within(
    deadline_s: float,
    client: PoliteClient,
    lon: float,
    lat: float,
    box_lonlat: tuple[float, float, float, float],
    *,
    max_bytes: int,
    progress: Callable[[int], None] | None = None,
    units: Sequence[WorkUnit] | None = None,
    connections: int = 1,
) -> TilesRead | None:
    """:func:`read_points` stopped at ``deadline_s`` (``GEO_LIDAR_TILE_DEADLINE_S``) with
    :data:`~basis.errors.codes.E.GEO_SOURCE_TIMEOUT`: the whole gather has 30 minutes, and a
    tile on a slow link takes ten."""
    try:
        async with asyncio.timeout(deadline_s):
            return await read_points(
                client,
                lon,
                lat,
                box_lonlat,
                max_bytes=max_bytes,
                progress=progress,
                units=units,
                connections=connections,
            )
    except TimeoutError as exc:
        raise SourceError(
            E.GEO_SOURCE_TIMEOUT, f"the lidar tiles were not read within {deadline_s:g} s"
        ) from exc


def summarize(
    got: TilesRead,
    lon: float,
    lat: float,
    box_lonlat: Sequence[float],
    shift_m: tuple[float, float] = lidar.NO_SHIFT,
    outline: lidar.OutlineMethod = "grid",
) -> lidar.LidarSummary:
    """The lidar summary the gather stores, from the points read: what
    :func:`basis.geo.lidar.summarize` makes from the federal tiles, measured by the same
    :func:`basis.geo.lidar.measure_drawn`; the year is the work unit's first flight. CPU work:
    call it on a thread."""
    x0, y0 = to_mercator(box_lonlat[0], box_lonlat[1])
    x1, y1 = to_mercator(box_lonlat[2], box_lonlat[3])
    read = got.read
    pts = read.points
    points = lidar.Points(pts.x, pts.y, pts.z, pts.cls)
    in_box, area, building, drawn_as = lidar.measure_drawn(
        points, lon, lat, (x0, y0, x1, y1), shift_m=shift_m, outline=outline
    )
    return lidar.LidarSummary(
        project=read.project,
        year=got.unit.year,
        ept_url=read.ept_url,
        points=in_box,
        box_area_m2=area,
        density_per_m2=in_box / area if area > 0 else 0.0,
        building_points=int((pts.cls == lidar.BUILDING).sum()),
        ground_points=int((pts.cls == lidar.GROUND).sum()),
        building=building,
        nodes=read.nodes,
        bytes=read.bytes,
        skipped=read.skipped,
        outline_method=drawn_as,
        flown=lidar.flown_of(pts.x, pts.y, pts.t, (x0, y0, x1, y1), building, lon),
    )
