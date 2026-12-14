"""``python -m evals.outline_points``: cache, privately, the 3DEP points over each Fairfax
site-truth parcel (:mod:`evals.site_truth`), for the roof-outline harness
(:mod:`evals.outline_eval`).

For every parcel the house is the largest county building outline whose centre lies on the
parcel (the parcel's own building; a shed or a neighbour's house is smaller or off the lot), among
the fixture's ``buildings`` and, with ``--buildings``, the county layer asked again around the
parcel (``<dir>/<parcel id>/buildings.json``, every part of a multipolygon: the fixture build
kept only the first part of each, so 16 of the 36 fixtures lack their own house). The points in
the box production would read for it (the parcel's bounds plus
``basis.geo.gather.LIDAR_MARGIN_M`` each way, as :meth:`basis.geo.gather.Gatherer._lidar` does)
are read through the production reader (:func:`basis.geo.shell.read_points`: the same project
index, ranking, octree walk and :class:`basis.geo.http.PoliteClient`, one request at a time per
host) and written as ``<dir>/<parcel id>/points.npz`` with ``points.json`` (project, nodes,
bytes, seconds, requests, the box, the pin) by :func:`evals.measure_points.save_points`, so
:func:`evals.measure_points.load_points` reads them back.

The pin is a point inside the chosen county outline (its centroid when that is inside, else the
inside point nearest it): the harness tells the shell which building to draft, as an engineer's
pin on the house would. Public data only (3DEP lidar, public domain; the county's outlines are
already in the repository's fixtures). Nothing is written to the repository.

Usage (from ``backEnd/``)::

    uv run python -m evals.outline_points --out "$BASIS_EVAL_DATA_DIR/site_truth/lidar" \\
        [--only ffx01,ffx02]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

from basis.geo import shell
from basis.geo.gather import LIDAR_MARGIN_M
from basis.geo.geometry import ellipsoid_area_m2
from basis.geo.http import PoliteClient
from basis.geo.lidar import box_around
from evals import measure_points
from evals import site_truth as st

MAX_NODES: Final = 64
BUILDINGS_HALF_M: Final = 80.0
LonLat = tuple[float, float]


def buildings_of(parcel: st.Parcel, folder: Path | None = None) -> list[list[LonLat]]:
    """The county building outlines near the parcel: the fixture's, then any in
    ``<folder>/buildings.json`` (:func:`fetch_buildings`) not already among them."""
    rings = [[(float(x), float(y)) for x, y in r] for r in parcel.buildings]
    path = None if folder is None else folder / "buildings.json"
    if path is not None and path.is_file():
        doc = json.loads(path.read_text(encoding="utf-8"))
        for r in doc.get("rings") or []:
            ring = [(float(x), float(y)) for x, y in r]
            if ring not in rings:
                rings.append(ring)
    return rings


def house_outline(parcel: st.Parcel, folder: Path | None = None) -> tuple[int, list[LonLat]] | None:
    """The index (in :func:`buildings_of`) and ring of the parcel's house: the largest county
    building outline whose centre lies on the parcel (``None`` when none does)."""
    best: tuple[float, int, list[LonLat]] | None = None
    for k, raw in enumerate(buildings_of(parcel, folder)):
        ring = [(float(x), float(y)) for x, y in raw]
        if len(ring) > 1 and ring[0] == ring[-1]:
            ring = ring[:-1]
        if len(ring) < 3 or not st.inside(st.centroid(ring), list(parcel.parcel)):
            continue
        area = ellipsoid_area_m2([ring])
        if best is None or area > best[0]:
            best = (area, k, ring)
    return None if best is None else (best[1], best[2])


def interior_point(ring: Sequence[LonLat]) -> LonLat:
    """A point inside the ring: its centroid when inside, else the nearest of a 25 x 25 grid
    of the ring's box that is inside (deterministic)."""
    c = st.centroid(ring)
    if st.inside(c, ring):
        return c
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    best: tuple[float, LonLat] | None = None
    for i in range(25):
        for j in range(25):
            q = (
                min(xs) + (i + 0.5) / 25 * (max(xs) - min(xs)),
                min(ys) + (j + 0.5) / 25 * (max(ys) - min(ys)),
            )
            if st.inside(q, ring):
                d = math.hypot(q[0] - c[0], q[1] - c[1])
                if best is None or d < best[0]:
                    best = (d, q)
    if best is None:
        raise ValueError("no point inside the ring")
    return best[1]


def parcel_box(parcel: st.Parcel) -> tuple[float, float, float, float]:
    """The box production reads for a parcel: its bounds plus ``LIDAR_MARGIN_M`` each way."""
    xs = [p[0] for p in parcel.parcel]
    ys = [p[1] for p in parcel.parcel]
    w, s, e, n = min(xs), min(ys), max(xs), max(ys)
    pad = box_around((w + e) / 2, (s + n) / 2, LIDAR_MARGIN_M)
    grow = (pad[2] - pad[0]) / 2, (pad[3] - pad[1]) / 2
    return (w - grow[0], s - grow[1], e + grow[0], n + grow[1])


def outer_rings(geometry: dict[str, object]) -> list[list[LonLat]]:
    """The outer ring of every part of a GeoJSON polygon or multipolygon (the closing point
    dropped, rounded to 1e-8 degree as :func:`evals.site_truth._outer` rounds). The county's
    building features are often multipolygons of two or three houses; ``_outer`` keeps the
    first part only, which is why 16 of the 36 fixtures have no outline of their own house."""
    kind, coords = geometry.get("type"), geometry.get("coordinates")
    parts: list[Any] = []
    if kind == "Polygon" and isinstance(coords, list):
        parts = [coords]
    elif kind == "MultiPolygon" and isinstance(coords, list):
        parts = list(coords)
    out = []
    for part in parts:
        if not part or len(part[0]) < 4:
            continue
        ring = [(round(float(x), 8), round(float(y), 8)) for x, y, *_ in part[0]]
        if ring[0] == ring[-1]:
            ring = ring[:-1]
        if len(ring) >= 3:
            out.append(ring)
    return out


async def fetch_buildings(client: PoliteClient, parcel: st.Parcel) -> dict[str, object]:
    """The county's building outlines (``IMPERVIOUS_TYPE`` Building of the impervious layer
    the fixtures were built from) within ``BUILDINGS_HALF_M`` of the parcel's centre. Some
    fixtures lack their own house: the fixture build kept the buildings of a square around the
    neighbourhood, and a parcel at its edge has its house outside it."""
    lon, lat = parcel.centre
    features = await st.query(
        client, st.LAYERS["impervious"], lat, lon, BUILDINGS_HALF_M, "IMPERVIOUS_TYPE"
    )
    rings = []
    for f in features:
        if (f.get("properties") or {}).get("IMPERVIOUS_TYPE") != "Building":
            continue
        rings += outer_rings(f.get("geometry") or {})
    return {
        "layer": st.LAYERS["impervious"],
        "revision": st.REVISIONS["impervious"],
        "half_m": BUILDINGS_HALF_M,
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "rings": rings,
    }


async def run(args: argparse.Namespace) -> int:
    parcels = st.load_all(args.truth)
    wanted = set(args.only.split(",")) if args.only else None
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        for parcel in parcels:
            if wanted is not None and parcel.id not in wanted:
                continue
            folder = args.out / parcel.id
            if args.buildings and not (folder / "buildings.json").is_file():
                folder.mkdir(parents=True, exist_ok=True)
                doc = await fetch_buildings(client, parcel)
                (folder / "buildings.json").write_text(json.dumps(doc, indent=1) + "\n")
            house = house_outline(parcel, folder)
            if house is None:
                print(json.dumps({"parcel": parcel.id, "points": "no building on the parcel"}))
                continue
            if (folder / "points.npz").is_file() and not args.refresh:
                print(json.dumps({"parcel": parcel.id, "points": "cached"}))
                continue
            folder.mkdir(parents=True, exist_ok=True)
            pin = interior_point(house[1])
            box = parcel_box(parcel)
            started = time.monotonic()
            before = client.requests
            read = await shell.read_points(client, pin[0], pin[1], box, max_nodes=MAX_NODES)
            if read is None:
                print(json.dumps({"parcel": parcel.id, "points": "none"}))
                continue
            measure_points.save_points(folder, read)
            meta = {
                "parcel": parcel.id,
                "building_index": house[0],
                "pin": list(pin),
                "project": read.project,
                "ept_url": read.ept_url,
                "nodes": read.nodes,
                "bytes": read.bytes,
                "skipped": list(read.skipped),
                "points": int(read.points.x.size),
                "box_lonlat": list(box),
                "seconds": round(time.monotonic() - started, 2),
                "requests": client.requests - before,
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            (folder / "points.json").write_text(json.dumps(meta, indent=1) + "\n")
            print(json.dumps(meta))
    finally:
        await client.aclose()
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.outline_points", description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="the private points cache")
    parser.add_argument("--truth", type=Path, default=st.FIXTURES)
    parser.add_argument("--only", help="comma-separated parcel ids")
    parser.add_argument("--refresh", action="store_true", help="read cached points again")
    parser.add_argument(
        "--buildings", action="store_true", help="ask the county layer for building outlines too"
    )
    parser.add_argument("--interval-s", type=float, default=1.0)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
