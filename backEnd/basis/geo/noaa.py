"""The second public lidar source: NOAA's Digital Coast point clouds (EVAL_REPORT 137;
``GEO_LIDAR_FALLBACK``).

The federal index the product reads first (:mod:`basis.geo.lidar`) lists no project for about
7 % of people, most of them in Oregon, Washington, North Carolina and Maryland: states whose
own surveys USGS holds only as whole tiles or not at all. NOAA's Office for Coastal Management
serves about a thousand surveys from a public bucket in the same Entwine layout the federal
tiles use (``ept.json``, a JSON hierarchy, laszip nodes), and its outlines hold most of those
people (section 137.1). This module reads a box of points from it, as
:func:`basis.geo.shell.read_points` reads the federal tiles, so everything after the read is
the same code.

What differs from the federal source, and what is done about each:

* **Finding the survey.** NOAA publishes one catalogue file of every survey with its outline
  (190 MB). ``noaa_ept.json`` beside this module is that catalogue cut down to what a lookup
  needs: id, title, year, point count, address and the outline simplified to about 500 m
  (:func:`build_index`; ``python -m basis.geo.noaa --write`` fetches the catalogue and rewrites
  it). :func:`rank` gives the surveys whose outline holds a point, newest first.
* **Coordinates.** Each survey is in its own projected system, a UTM zone of NAD 83 for all but
  a few in Web Mercator. The box is projected into the survey's system to pick the nodes
  (:mod:`basis.geo.tm`), and the points come back as longitude and latitude and then Web
  Mercator, so the shell sees what it sees from the federal tiles. A survey in any other system,
  or whose heights are not in a unit the text names, is passed over, never guessed at.
* **Classes.** The Oregon, Washington and Maryland surveys class ground and nothing else, so
  there is no building class to read: the shell's own classification finds the roof
  (:func:`basis.geo.shell.own_roof_points`), as it does on a federal project without class 6.
* **Age.** Old statewide surveys share outlines with good ones (0.05 points per square metre
  in 2001 beside 6 in 2015). The newest survey with a point in the box is read; the shell's own
  density floor refuses a thin one.

NOAA's terms for the bucket (the AWS open-data registry entry) are that the data are open to
the public and may be used as desired, with credit requested: :data:`CREDIT`.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import math
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.errors.codes import E
from basis.geo import lidar, shell, tm
from basis.geo.geometry import point_in_ring, to_mercator
from basis.geo.http import PoliteClient, SourceError

SOURCE: Final = "us-noaa-digital-coast-lidar"
NAME: Final = "NOAA Digital Coast lidar"
BUCKET: Final = "https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/entwine"
CATALOG_URL: Final = f"{BUCKET}/stac/noaa_item_collection.json"
TITLES_URL: Final = f"{BUCKET}/stac/catalog.json"
INDEX_PATH: Final = Path(__file__).with_name("noaa_ept.json")
CREDIT: Final = "NOAA Office for Coastal Management, Digital Coast lidar"
TERMS_CLASS: Final = "open-with-credit"
TERMS_URL: Final = "https://registry.opendata.aws/noaa-coastal-lidar/"
#: The outlines are simplified to this, in degrees (about 500 m), and kept to this many
#: decimals (about 100 m): a lookup only has to say which surveys are worth asking, and a
#: survey with no point in the box is passed over. Measured on 3,000 block groups the federal
#: index does not cover (section 137.2): the first survey is the exact outlines' on 2,989, an
#: older one comes first on 4 and none is missed; the file is 2.4 MB against 7.2 MB at 100 m.
SIMPLIFY_DEG: Final = 0.005
DECIMALS: Final = 3
MAX_SURVEYS: Final = lidar.MAX_PROJECTS
_EARTH_M: Final = 6378137.0

LonLat = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Survey:
    """One NOAA survey: where it is and where its points are served."""

    id: str
    title: str
    year: int | None
    count: int
    ept_url: str
    bbox: tuple[float, float, float, float]
    rings: tuple[tuple[LonLat, ...], ...]  # outer rings only, lon/lat, simplified

    @property
    def name(self) -> str:
        """The name a stored record carries where a federal project's name would be."""
        return f"NOAA {self.id}: {self.title}" if self.title else f"NOAA {self.id}"

    def holds(self, lon: float, lat: float) -> bool:
        w, s, e, n = self.bbox
        if not (w <= lon <= e and s <= lat <= n):
            return False
        return any(point_in_ring(lon, lat, ring) for ring in self.rings)


# ------------------------------------------------------------------ the index


def _survey(row: Mapping[str, Any]) -> Survey:
    return Survey(
        id=str(row["id"]),
        title=str(row.get("title") or ""),
        year=None if row.get("year") is None else int(row["year"]),
        count=int(row.get("count") or 0),
        ept_url=str(row["ept"]),
        bbox=(
            float(row["bbox"][0]),
            float(row["bbox"][1]),
            float(row["bbox"][2]),
            float(row["bbox"][3]),
        ),
        rings=tuple(tuple((float(x), float(y)) for x, y in ring) for ring in row["rings"]),
    )


@functools.lru_cache(maxsize=1)
def load_index(path: Path = INDEX_PATH) -> tuple[Survey, ...]:
    """Every survey in the packaged index (read once a process)."""
    document = json.loads(path.read_text(encoding="utf-8"))
    return tuple(_survey(row) for row in document["surveys"])


def rank(surveys: Sequence[Survey], lon: float, lat: float) -> list[Survey]:
    """The surveys whose outline holds the point, newest first; a survey with no year after
    every dated one, ties to the survey with more points (the federal ranking's rule,
    :func:`basis.geo.lidar.rank_projects`)."""
    return sorted(
        (s for s in surveys if s.holds(lon, lat)),
        key=lambda s: (s.year or 0, s.count),
        reverse=True,
    )


_TITLE_YEAR: Final = re.compile(r"^\s*((?:19|20)\d{2})\b")


def _outer_rings(geometry: Mapping[str, Any]) -> list[list[LonLat]]:
    kind, coordinates = geometry.get("type"), geometry.get("coordinates")
    if kind == "Polygon" and isinstance(coordinates, list):
        polygons = [coordinates]
    elif kind == "MultiPolygon" and isinstance(coordinates, list):
        polygons = coordinates
    else:
        return []
    out: list[list[LonLat]] = []
    for polygon in polygons:
        if not polygon or len(polygon[0]) < 4:
            continue
        ring = [(float(p[0]), float(p[1])) for p in polygon[0]]
        if ring[0] == ring[-1]:
            ring = ring[:-1]
        out.append(ring)
    return out


def _outward(low: float, high: float) -> tuple[float, float]:
    """The interval rounded outward to :data:`DECIMALS`, never empty."""
    step = 10.0**-DECIMALS
    a = math.floor(low / step) * step
    b = math.ceil(high / step) * step
    if b - a < step:
        b = a + step
    return round(a, DECIMALS), round(b, DECIMALS)


def build_index(
    collection: Mapping[str, Any], titles: Mapping[str, str], *, fetched_on: str
) -> dict[str, Any]:
    """The packaged index from NOAA's catalogue (a GeoJSON feature collection of STAC items)
    and the titles of its surveys by id. A survey's year is the year its flights began, or the
    year its title starts with where the catalogue gives no date. Holes in an outline are
    dropped (a lookup that says yes inside a hole costs one read that finds no point)."""
    rows: list[dict[str, Any]] = []
    for feature in collection.get("features") or []:
        props = feature.get("properties") or {}
        found = re.search(r"id_(\d+)$", str(feature.get("id", "")))
        ept = ((feature.get("assets") or {}).get("ept") or {}).get("href")
        if found is None or not isinstance(ept, str) or not ept.endswith("/ept.json"):
            continue
        ident = found.group(1)
        title = str(titles.get(ident, ""))
        start = str(props.get("start_datetime") or "")[:4]
        in_title = _TITLE_YEAR.match(title)
        year = int(start) if start.isdigit() else (int(in_title.group(1)) if in_title else None)
        rings: list[list[list[float]]] = []
        for ring in _outer_rings(feature.get("geometry") or {}):
            slim = [
                (round(x, DECIMALS), round(y, DECIMALS))
                for x, y in lidar.simplify_ring(ring, SIMPLIFY_DEG)
            ]
            if len(set(slim)) < 3:  # a survey smaller than the tolerance keeps its box
                xs_, ys_ = [p[0] for p in ring], [p[1] for p in ring]
                w, e = _outward(min(xs_), max(xs_))
                s_, n = _outward(min(ys_), max(ys_))
                slim = [(w, s_), (e, s_), (e, n), (w, n)]
            rings.append([[x, y] for x, y in slim])
        if not rings:
            continue
        xs = [p[0] for ring in rings for p in ring]
        ys = [p[1] for ring in rings for p in ring]
        rows.append(
            {
                "id": ident,
                "title": title,
                "year": year,
                "count": int(props.get("pc:count") or 0),
                "ept": ept,
                "bbox": [min(xs), min(ys), max(xs), max(ys)],
                "rings": rings,
            }
        )
    rows.sort(key=lambda r: int(r["id"]))
    return {
        "about": "NOAA Digital Coast lidar surveys served as Entwine point tiles "
        "(basis.geo.noaa, EVAL_REPORT 137). Rewrite with python -m basis.geo.noaa --write.",
        "source": CATALOG_URL,
        "fetched_on": fetched_on,
        "credit": CREDIT,
        "terms_url": TERMS_URL,
        "surveys": rows,
    }


def titles_of(catalog: Mapping[str, Any]) -> dict[str, str]:
    """Survey titles by id, from the links of NOAA's ``catalog.json``."""
    out: dict[str, str] = {}
    for link in catalog.get("links") or []:
        found = re.search(r"id_(\d+)\.json$", str(link.get("href", "")))
        title = link.get("title")
        if found is not None and isinstance(title, str):
            out[found.group(1)] = title
    return out


# ------------------------------------------------------------------ the read


def _mercator(lon: NDArray[np.float64], lat: NDArray[np.float64]) -> tuple[Any, Any]:
    x = np.radians(lon) * _EARTH_M
    y = np.log(np.tan(np.pi / 4.0 + np.radians(lat) / 2.0)) * _EARTH_M
    return x, y


@dataclass(frozen=True, slots=True)
class _Frame:
    """How one survey's coordinates relate to the product's."""

    projection: tm.Projection | None  # None: the survey is in Web Mercator already
    z_unit_m: float


def frame_of(meta: Mapping[str, Any], name: str, url: str) -> _Frame:
    """The survey's coordinate system from its ``ept.json``, or a refusal naming what is not
    understood: the tiles are never read on a guessed projection or unit."""
    if meta.get("dataType") != "laszip":
        raise SourceError(
            E.GEO_LIDAR_UNREADABLE, f"{name}: data {meta.get('dataType')!r}, not laszip", url=url
        )
    srs = meta.get("srs") or {}
    wkt = str(srs.get("wkt") or "")
    height = tm.vertical_unit_m(wkt)
    if height is None:
        raise SourceError(
            E.GEO_LIDAR_UNREADABLE, f"{name}: the unit of its heights is not stated", url=url
        )
    if str(srs.get("horizontal")) == "3857":
        return _Frame(None, height)
    projection = tm.parse(wkt)
    if projection is None:
        raise SourceError(
            E.GEO_LIDAR_UNREADABLE,
            f"{name}: coordinate system {srs.get('horizontal')!r} is not one that is read",
            url=url,
        )
    return _Frame(projection, height)


def _survey_box(box_lonlat: Sequence[float], frame: _Frame) -> tuple[float, float, float, float]:
    """The lon/lat box in the survey's own coordinates: the box of its corners and edge
    midpoints projected (a projected box's sides bow, by millimetres at this size)."""
    w, s, e, n = box_lonlat
    lons = np.array([w, (w + e) / 2, e, e, e, (w + e) / 2, w, w])
    lats = np.array([s, s, s, (s + n) / 2, n, n, n, (s + n) / 2])
    if frame.projection is None:
        x, y = _mercator(lons, lats)
    else:
        x, y = tm.forward(lons, lats, frame.projection)
    return (float(x.min()), float(y.min()), float(x.max()), float(y.max()))


def to_product_frame(
    points: shell.ShellPoints, frame: _Frame, box_mercator: Sequence[float], name: str
) -> shell.ShellPoints:
    """The survey's points as the shell takes them: Web Mercator x and y, heights in metres,
    cut to the box that was asked for."""
    if frame.projection is None:
        x, y = points.x, points.y
    else:
        lon, lat = tm.inverse(points.x, points.y, frame.projection)
        x, y = _mercator(lon, lat)
    moved = shell.ShellPoints(
        np.asarray(x, dtype=np.float64),
        np.asarray(y, dtype=np.float64),
        points.z * frame.z_unit_m,
        points.cls,
        points.return_number,
        points.number_of_returns,
        name,
        points.t,
    )
    return moved.within(box_mercator)


async def read_points(
    client: PoliteClient,
    lon: float,
    lat: float,
    box_lonlat: tuple[float, float, float, float],
    *,
    max_nodes: int,
    surveys: Sequence[Survey] | None = None,
) -> shell.PointsRead | None:
    """The points in the box from the newest NOAA survey that has any there, in the frame
    :func:`basis.geo.shell.read_points` returns them in. ``None`` when no survey's outline
    holds the point or none of the first :data:`MAX_SURVEYS` has a point in the box. A survey
    whose coordinate system or units are not understood is passed over and listed in
    ``skipped``; a source that fails raises, as the federal reader does."""
    index = load_index() if surveys is None else surveys
    x0, y0 = to_mercator(box_lonlat[0], box_lonlat[1])
    x1, y1 = to_mercator(box_lonlat[2], box_lonlat[3])
    box = (x0, y0, x1, y1)
    skipped: list[str] = []
    for survey in rank(index, lon, lat)[:MAX_SURVEYS]:
        base = survey.ept_url[: -len("/ept.json")]
        meta = (await client.get(survey.ept_url)).json()
        if not isinstance(meta, dict) or "bounds" not in meta:
            raise SourceError(
                E.GEO_LIDAR_UNREADABLE, f"{survey.name}: no bounds", url=survey.ept_url
            )
        try:
            frame = frame_of(meta, survey.name, survey.ept_url)
        except SourceError:
            skipped.append(survey.name)
            continue
        own = _survey_box(box_lonlat, frame)
        nodes = await lidar.nodes_over(client, base, meta["bounds"], own, limit=max_nodes)
        parts: list[shell.ShellPoints] = []
        size = 0
        for node in nodes:
            fetched = await client.get(f"{base}/ept-data/{node.key}.laz")
            size += len(fetched.content)
            tile = await asyncio.to_thread(shell.decode_laz_returns, fetched.content)
            parts.append(tile.within(own))
        raw = shell.ShellPoints.concat(parts, survey.name)
        points = await asyncio.to_thread(to_product_frame, raw, frame, box, survey.name)
        if points.x.size > 0:
            return shell.PointsRead(
                points, survey.name, survey.ept_url, len(nodes), size, tuple(skipped)
            )
        skipped.append(survey.name)
    return None


def summarize(
    read: shell.PointsRead,
    lon: float,
    lat: float,
    box_lonlat: Sequence[float],
    shift_m: tuple[float, float] = lidar.NO_SHIFT,
    outline: lidar.OutlineMethod = "grid",
) -> lidar.LidarSummary:
    """The lidar summary the gather stores, from points already read: what
    :func:`basis.geo.lidar.summarize` makes from the federal tiles, measured by the same
    :func:`basis.geo.lidar.measure_drawn`. CPU work: call it on a thread."""
    x0, y0 = to_mercator(box_lonlat[0], box_lonlat[1])
    x1, y1 = to_mercator(box_lonlat[2], box_lonlat[3])
    got = read.points
    points = lidar.Points(got.x, got.y, got.z, got.cls)
    in_box, area, building, drawn_as = lidar.measure_drawn(
        points, lon, lat, (x0, y0, x1, y1), shift_m=shift_m, outline=outline
    )
    return lidar.LidarSummary(
        project=read.project,
        year=survey_year(read.project),
        ept_url=read.ept_url,
        points=in_box,
        box_area_m2=area,
        density_per_m2=in_box / area if area > 0 else 0.0,
        building_points=int((got.cls == lidar.BUILDING).sum()),
        ground_points=int((got.cls == lidar.GROUND).sum()),
        building=building,
        nodes=read.nodes,
        bytes=read.bytes,
        skipped=read.skipped,
        outline_method=drawn_as,
        flown=lidar.flown_of(got.x, got.y, got.t, (x0, y0, x1, y1), building, lon),
    )


def survey_year(name: str, surveys: Sequence[Survey] | None = None) -> int | None:
    """The year of the survey a stored record names (:attr:`Survey.name`), or ``None``."""
    found = re.match(r"NOAA (\d+)", name)
    if found is None:
        return None
    for survey in load_index() if surveys is None else surveys:
        if survey.id == found.group(1):
            return survey.year
    return None


# ------------------------------------------------------------------ rewriting the index


async def fetch_index(client: PoliteClient, *, fetched_on: str) -> dict[str, Any]:
    collection = await asyncio.to_thread((await client.get(CATALOG_URL)).json)
    catalog = (await client.get(TITLES_URL)).json()
    if not isinstance(collection, dict) or not isinstance(catalog, dict):
        raise SourceError(E.GEO_SOURCE_BAD_RESPONSE, "NOAA's catalogue is not an object")
    return build_index(collection, titles_of(catalog), fetched_on=fetched_on)


def dump(document: Mapping[str, Any]) -> str:
    """The index as it is written: one survey a line, so a refresh shows as changed lines."""
    head = {k: v for k, v in document.items() if k != "surveys"}
    lines = [json.dumps(row, separators=(",", ":"), sort_keys=True) for row in document["surveys"]]
    body = json.dumps(head, indent=1)[:-2] + ',\n "surveys": [\n  '
    return body + ",\n  ".join(lines) + "\n ]\n}\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m basis.geo.noaa")
    parser.add_argument("--write", action="store_true", help="fetch the catalogue and rewrite")
    parser.add_argument("--from-files", nargs=2, type=Path, metavar=("COLLECTION", "CATALOG"))
    parser.add_argument("--on", help="the date the catalogue was fetched (YYYY-MM-DD)")
    parser.add_argument(
        "--write-dates",
        type=Path,
        metavar="COLLECTION",
        help="rewrite noaa_dates.json (EVAL_REPORT 178) from a downloaded item collection",
    )
    args = parser.parse_args(argv)
    if args.write_dates is not None:
        if args.on is None:
            parser.error("--write-dates needs --on YYYY-MM-DD, the day the catalogue was fetched")
        from basis.geo import source_dates

        dates = source_dates.noaa_dates_of(
            json.loads(args.write_dates.read_text(encoding="utf-8")), fetched_on=args.on
        )
        if len(dates["surveys"]) < 100:
            print(f"only {len(dates['surveys'])} surveys dated: not written", file=sys.stderr)
            return 1
        head = {k: v for k, v in dates.items() if k != "surveys"}
        rows = [f'  "{k}":{json.dumps(v)}' for k, v in dates["surveys"].items()]
        body = json.dumps(head, indent=1)[:-2] + ',\n "surveys": {\n' + ",\n".join(rows)
        source_dates.NOAA_DATES_PATH.write_text(body + "\n }\n}\n", encoding="utf-8")
        print(f"wrote {len(dates['surveys'])} survey dates to {source_dates.NOAA_DATES_PATH}")
        return 0
    if not args.write:
        surveys = load_index()
        dated = sum(1 for s in surveys if s.year is not None)
        print(f"{len(surveys)} surveys, {dated} dated, {INDEX_PATH.stat().st_size} bytes")
        return 0
    if args.on is None:
        parser.error("--write needs --on YYYY-MM-DD, the day the catalogue was fetched")
    if args.from_files:
        collection = json.loads(args.from_files[0].read_text(encoding="utf-8"))
        catalog = json.loads(args.from_files[1].read_text(encoding="utf-8"))
        document = build_index(collection, titles_of(catalog), fetched_on=args.on)
    else:

        async def run() -> dict[str, Any]:
            client = PoliteClient()
            try:
                return await fetch_index(client, fetched_on=args.on)
            finally:
                await client.aclose()

        document = asyncio.run(run())
    if len(document["surveys"]) < 100:
        print(f"only {len(document['surveys'])} surveys: not written", file=sys.stderr)
        return 1
    INDEX_PATH.write_text(dump(document), encoding="utf-8")
    load_index.cache_clear()
    print(f"wrote {len(document['surveys'])} surveys to {INDEX_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
