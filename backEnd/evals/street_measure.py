"""``python -m evals.street_measure``: what a street-level panorama measures of a house, by
every method, against the truth each house has (EVAL_REPORT 145).

Stages (each can be run alone; every stage reads what the previous left):

``prepare``
    For every captured house (:mod:`evals.street_capture`): the panorama's metadata
    (:mod:`evals.street_pano`), the equirectangular image from its tiles, the house's federal
    footprint (USA Structures) and its lidar shell derived from the cached points with the
    product's settings of today (datum moved, roof kept to one piece, old classes read). The
    wall the camera sees is the footprint edge the ray to the footprint's centre crosses first;
    a level view of it is rendered (``view0.png``, and ``view1.png`` from the second panorama)
    with the camera, the view and the truth written to ``case.json``. Nothing is drawn on the
    views: they are what a labeller reads.

``score``
    Reads each house's labels (``labels/<house>.json``, made by a person reading the views, or
    by a model, the ``by`` field says which) and computes the eave height of the seen wall by
    each method (:data:`METHODS`), against the truth: the lidar eave of the seen wall (the roof
    outline's eave edge the same ray crosses), and for the measured HABS houses the drawn eave.

A method is a distance to the labelled eave points and a vertical reference
(:func:`score_house`), so an error can be traced to its part:

* distance: ``roof``, along each point's ray to the lidar roof outline (the eave is the
  roof's edge); ``footprint``, to the federal footprint less the shell's overhang prior (18 in);
  ``depth``, to the nearest near-vertical plane of the panorama's own depth map; ``two``,
  the point labelled in both views, triangulated.
* vertical: ``lidar``, the camera at the lidar ground under it plus its height, the wall's
  grade the lidar ground in front of it; ``road``, the camera's height above the road and the
  wall's foot on the road's level (no lidar at all); ``foot``, the labelled foot of the wall,
  ``D tan(eave) - D tan(foot)``, which needs no camera height and no grade but needs the foot
  of the wall seen; ``depth foot``, the foot of the wall where the depth map's wall plane meets
  its ground (:func:`depth_wall`), which needs neither a label nor a camera height.
* ``depth only``: no label at all, the depth map's wall plane from its top to its foot (the
  plane's top is the facade's top as the depth map models it, below the eave on h001).
* the camera's height: the depth map's fitted ground plane where it has one, else the 2.5 m
  the published papers use (a written plane is that same 2.5 m, 145.2).

Truth: the lidar eave of the roof outline's edge the ray crosses, above the shell's ground
(``lidar_m``, what the product drafts) and above the lidar grade in front of the seen wall
(``lidar_wall_m``); for the HABS houses the drawn eave above grade (``habs_m``).

Usage (from ``backEnd/``)::

    uv run python -m evals.street_measure prepare --captures "$W/captures" --out "$RUN"
    uv run python -m evals.street_measure score --run "$RUN" --labels "$W/labels"
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np
from PIL import Image

from basis.geo import datum, shell
from basis.geo.geometry import to_mercator
from evals import street_pano as sp
from evals.measure_points import load_points

TILE_NAME: Final = re.compile(r"^(?P<z>\d+)_(?P<x>\d+)_(?P<y>\d+)\.jpg$")
VIEW_W: Final = 1600
VIEW_H: Final = 1200
NOMINAL_CAMERA_M: Final = 2.5
# 145.4: the published 2.5 m, and the median of the depth maps' fitted ground planes
FIXED_CAMERAS: Final = {"2.5 m": 2.5, "2.2 m": 2.2}
GROUND_NEAR_M: Final = 3.0
WALL_MAX_TILT: Final = 0.3  # |n_z| under this: a near-vertical plane in the depth map
DISTANCES: Final = ("roof", "footprint", "depth", "two")
VERTICALS: Final = ("lidar", "road", "foot", "depth foot")


# ------------------------------------------------------------------ the panorama image


def assemble(folder: Path, width: int, zoom: int = 4) -> np.ndarray:
    """The equirectangular image at ``zoom`` from the tiles in ``folder``; tiles the viewer
    never asked for at that zoom are filled from a coarser zoom (or left black). A panorama
    narrower than the zoom's full width (an older camera) keeps its own width."""
    full_w = 512 * 2**zoom
    # The share of the tile grid the image fills: a panorama's widest zoom is the smallest
    # power of two of 512 px tiles that holds its width (16384: all of it; the 13312 and 3328
    # wide panoramas of older cameras: 0.8125), the same share at every zoom.
    share = width / (512 * 2 ** math.ceil(math.log2(width / 512)))
    canvas = Image.new("RGB", (full_w, full_w // 2))
    tiles: dict[int, list[tuple[int, int, Path]]] = {}
    for path in folder.glob("*.jpg"):
        m = TILE_NAME.match(path.name)
        if m:
            tiles.setdefault(int(m["z"]), []).append((int(m["x"]), int(m["y"]), path))
    for z in sorted(t for t in tiles if t <= zoom):
        f = 2 ** (zoom - z)
        for x, y, path in tiles[z]:
            with Image.open(path) as tile:
                t = tile.convert("RGB")
                if f != 1:
                    t = t.resize((t.width * f, t.height * f))
                canvas.paste(t, (x * 512 * f, y * 512 * f))
    if share < 1.0:
        used_w = int(round(full_w * share))
        canvas = canvas.crop((0, 0, used_w, used_w // 2))
    return np.asarray(canvas)


# ------------------------------------------------------------------ the house


@dataclass(frozen=True, slots=True)
class Seen:
    """The wall the camera sees: its edge on the footprint, its outward normal's compass
    direction, the camera's distance to it and the angle the view makes with it."""

    edge: tuple[tuple[float, float], tuple[float, float]]
    facing_deg: float
    distance_m: float
    obliquity_deg: float


def ring_local(
    ring_lonlat: Sequence[Sequence[float]], lat0: float, lon0: float
) -> list[tuple[float, float]]:
    return [sp.local_m(lat0, lon0, p[1], p[0]) for p in ring_lonlat]


def centroid(ring: Sequence[tuple[float, float]]) -> tuple[float, float]:
    pts = list(ring[:-1]) if ring[0] == ring[-1] else list(ring)
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def party_walls(
    ring: Sequence[tuple[float, float]],
    others: Sequence[Sequence[tuple[float, float]]],
    tolerance_m: float = 0.5,
) -> set[int]:
    """The edges of an attached house's footprint that lie along a neighbour's (a row house's
    party walls, 145.9): both ends within ``tolerance_m`` of one of the neighbour's edges. A
    party wall is never a wall the street sees."""
    pts = list(ring[:-1]) if ring[0] == ring[-1] else list(ring)

    def near(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> bool:
        ex, ey = b[0] - a[0], b[1] - a[1]
        n = ex * ex + ey * ey
        t = 0.0 if n == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / n))
        return math.hypot(p[0] - a[0] - t * ex, p[1] - a[1] - t * ey) <= tolerance_m

    out: set[int] = set()
    for other in others:
        o = list(other[:-1]) if other[0] == other[-1] else list(other)
        edges = [(o[j], o[(j + 1) % len(o)]) for j in range(len(o))]
        for i in range(len(pts)):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            if any(near(a, *e) and near(b, *e) for e in edges):
                out.add(i)
    return out


def seen_wall(
    cam: tuple[float, float],
    ring: Sequence[tuple[float, float]],
    party: set[int] | frozenset[int] = frozenset(),
) -> Seen | None:
    """The footprint edge the ray from the camera to the footprint's centre crosses first;
    None when it crosses none, or when that edge is a party wall (:func:`party_walls`: the
    camera looks through the neighbour, so the house's own front is not in view)."""
    c = centroid(ring)
    az = math.degrees(math.atan2(c[0] - cam[0], c[1] - cam[1])) % 360
    pts = list(ring[:-1]) if ring[0] == ring[-1] else list(ring)
    best: tuple[float, int] | None = None
    for i in range(len(pts)):
        d = sp.ray_hits_ring(cam, az, [pts[i], pts[(i + 1) % len(pts)], pts[i]])
        if d is not None and (best is None or d < best[0]):
            best = (d, i)
    if best is None or best[1] in party:
        return None
    a, b = pts[best[1]], pts[(best[1] + 1) % len(pts)]
    ex, ey = b[0] - a[0], b[1] - a[1]
    n1 = (ey, -ex)
    to_cam = (cam[0] - (a[0] + b[0]) / 2, cam[1] - (a[1] + b[1]) / 2)
    if n1[0] * to_cam[0] + n1[1] * to_cam[1] < 0:
        n1 = (-n1[0], -n1[1])
    facing = math.degrees(math.atan2(n1[0], n1[1])) % 360
    view = (az + 180) % 360
    obliq = abs((facing - view + 180) % 360 - 180)
    return Seen((a, b), facing, best[0], obliq)


def lidar_ground_at(
    points: shell.ShellPoints,
    lat0: float,
    lon0: float,
    at: tuple[float, float],
    shift: tuple[float, float],
) -> float | None:
    """The median of the ground-class points within ``GROUND_NEAR_M`` of a point (metres east
    and north of ``lat0``, ``lon0``), the tiles moved onto WGS 84 by ``shift``."""
    x0, y0 = to_mercator(lon0, lat0)
    k = math.cos(math.radians(lat0))
    e = (points.x - x0) * k + shift[0]
    n = (points.y - y0) * k + shift[1]
    near = (points.cls == 2) & (np.hypot(e - at[0], n - at[1]) < GROUND_NEAR_M)
    if int(near.sum()) < 5:
        return None
    return float(np.median(points.z[near]))


def lidar_ground_by_edge(
    points: shell.ShellPoints,
    lat0: float,
    lon0: float,
    seen: Seen,
    shift: tuple[float, float],
    near: float = 0.5,
    far: float = 5.0,
) -> float | None:
    """The median ground-class point in front of the seen wall: along the edge, between
    ``near`` and ``far`` metres out from it on the camera's side. The grade at that wall,
    which on a sloping lot is not the shell's (the median around the whole house)."""
    x0, y0 = to_mercator(lon0, lat0)
    k = math.cos(math.radians(lat0))
    e = (points.x - x0) * k + shift[0]
    n = (points.y - y0) * k + shift[1]
    (ax, ay), (bx, by) = seen.edge
    ex, ey = bx - ax, by - ay
    length = math.hypot(ex, ey)
    if length == 0:
        return None
    ux, uy = ex / length, ey / length
    nx, ny = math.sin(math.radians(seen.facing_deg)), math.cos(math.radians(seen.facing_deg))
    along = (e - ax) * ux + (n - ay) * uy
    out = (e - ax) * nx + (n - ay) * ny
    pick = (points.cls == 2) & (along >= 0) & (along <= length) & (out >= near) & (out <= far)
    if int(pick.sum()) < 5:
        return None
    return float(np.median(points.z[pick]))


def side_name(facing_deg: float) -> str:
    """The compass side a wall faces, as the facade fixtures name it."""
    return ("north", "east", "south", "west")[int(((facing_deg + 45) % 360) // 90)]


def facade_truth(house: str, facing_deg: float, folder: Path) -> dict[str, Any] | None:
    """The transcribed elevation of the side facing ``facing_deg`` (EVAL_REPORT 109's
    fixtures): its length, eave and openings counted by kind."""
    side = side_name(facing_deg)
    path = folder / f"{house}-{side}.json"
    if not path.is_file():
        return {"side": side, "transcribed": False}
    d = json.loads(path.read_text())
    kinds: dict[str, int] = {}
    area = 0.0
    for o in d.get("openings") or []:
        kinds[str(o.get("kind"))] = kinds.get(str(o.get("kind")), 0) + 1
        area += float(o.get("width_ft") or 0) * float(o.get("height_ft") or 0)
    length = (d.get("length") or {}).get("ft")
    eave = (d.get("eave") or {}).get("ft")
    return {
        "side": side,
        "transcribed": True,
        "length_ft": length,
        "eave_ft": eave,
        "openings": kinds,
        "openings_ft2": area,
        "gross_ft2": None if length is None or eave is None else float(length) * float(eave),
    }


# ------------------------------------------------------------------ prepare


def _capture_metas(folder: Path) -> dict[str, sp.Meta]:
    out: dict[str, sp.Meta] = {}
    for path in sorted((folder / "meta").glob("*.json")):
        try:
            m = sp.read_meta(path.read_bytes())
        except sp.MetaError:
            continue
        out.setdefault(m.pano_id, m)
    return out


def _footprint(
    house: str, coverage: Path, habs_geo: Path, at: tuple[float, float] | None = None
) -> tuple[list[list[float]], dict[str, Any]] | None:
    """The house's footprint: the population harness's (section 130) or, for a HABS house,
    the one at ``at`` (lon, lat; default the centre of its lidar box)."""
    hj = coverage / house / "house.json"
    if hj.is_file():
        d = json.loads(hj.read_text())
        return d["ring"], {"height_m": d.get("height_m"), "source": d.get("footprint_source")}
    sj = habs_geo / house / "structures.json"
    if sj.is_file():
        from basis.geo import structures

        d = json.loads(sj.read_text())
        at = at or _habs_pin(house, habs_geo)
        if at is None:
            return None
        # the footprint at the pin, as the product picks it (section 133), not the query's
        # first answer (on mo1222 that was the neighbour, 14 m west)
        found = structures.pick(d.get("features") or [], at)
        if found is not None:
            return [list(p) for p in (*found.ring, found.ring[0])], {
                "height_m": found.height_m,
                "source": found.footprint_source,
            }
    return None


def _habs_pin(house: str, habs_geo: Path) -> tuple[float, float] | None:
    """The HABS house's pin (lon, lat), as its gather was run on."""
    meta = habs_geo / house / "points.json"
    if meta.is_file():
        m = json.loads(meta.read_text())
        for key in ("pin_lonlat", "centre_lonlat", "at_lonlat"):
            if m.get(key):
                return float(m[key][0]), float(m[key][1])
        b = m.get("box_lonlat")
        if b:
            return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return None


def _points_folder(house: str, coverage: Path, habs_geo: Path) -> Path | None:
    for base in (coverage, habs_geo):
        if (base / house / "points.npz").is_file():
            return base / house
    return None


def _box(folder: Path) -> tuple[float, float, float, float] | None:
    meta = json.loads((folder / "points.json").read_text())
    b = meta.get("box_lonlat")
    if not b:
        return None
    x0, y0 = to_mercator(b[0], b[1])
    x1, y1 = to_mercator(b[2], b[3])
    return (x0, y0, x1, y1)


def prepare_house(
    folder: Path, out: Path, coverage: Path, habs_geo: Path, truth_dir: Path
) -> dict[str, Any]:
    """The case of one captured house (module docstring, ``prepare``)."""
    result = json.loads((folder / "result.json").read_text())
    house = result["house"]
    case: dict[str, Any] = {"house": house, "outcome": result.get("outcome")}
    if result.get("outcome") != "captured":
        return case
    metas = _capture_metas(folder)
    views = result.get("views", [])
    main_id = views[0]["pano"] if views else result["pano"]["id"]
    main = metas.get(main_id)
    if main is None:
        case["outcome"] = "no_metadata"
        return case
    lat0, lon0 = float(result["lat"]), float(result["lon"])
    fp = _footprint(house, coverage, habs_geo, (lon0, lat0))
    case["pano"] = {
        "id": main.pano_id,
        "date": main.date,
        "width": main.width,
        "lat": main.lat,
        "lon": main.lon,
        "elevation_m": main.elevation_m,
        "heading": main.heading,
        "tilt": main.tilt,
        "roll": main.roll,
        "history": main.history_dates(),
        "depth": main.depth is not None,
        "camera_above_road_m": None if main.depth is None else sp.ground_plane_height(main.depth),
        "ground_plane": None if main.depth is None else sp.ground_plane(main.depth),
    }
    cam = sp.local_m(lat0, lon0, main.lat, main.lon)
    case["camera_local_m"] = cam
    if fp is None:
        case["outcome"] = "no_footprint"
        return case
    ring = ring_local(fp[0], lat0, lon0)
    case["footprint_local_m"] = ring
    case["footprint_props"] = fp[1]
    seen = seen_wall(cam, ring)
    if seen is None:
        case["outcome"] = "footprint_not_seen"
        return case
    case["seen"] = {
        "edge": seen.edge,
        "facing_deg": seen.facing_deg,
        "distance_m": seen.distance_m,
        "obliquity_deg": seen.obliquity_deg,
    }
    # The lidar shell with today's product settings.
    pf = _points_folder(house, coverage, habs_geo)
    if pf is not None:
        box = _box(pf)
        points = load_points(pf)
        shift = datum.lidar_shift_m(lat0, lon0)
        if box is not None:
            s = shell.derive(
                points, lon0, lat0, box, shift_m=shift, pieces="one", old_classes="read"
            )
            case["shell"] = {
                "code": s.code,
                "eave_main_m": s.eave_main_m,
                "eave_m": s.eave_m,
                "ridge_m": s.ridge_m,
                "ground_m": s.ground_elevation_m,
                "stories": s.stories_estimate,
                "roof_outline_m": s.roof_outline_m,
                "edges": [
                    {
                        "start": e.start,
                        "end": e.end,
                        "kind": e.kind,
                        "facing": e.facing,
                        "height_m": e.height_m,
                        "length_m": e.length_m,
                    }
                    for e in s.edges
                ],
            }
            case["camera_ground_m"] = lidar_ground_at(points, lat0, lon0, cam, shift)
            case["wall_ground_m"] = lidar_ground_by_edge(points, lat0, lon0, seen, shift)
    # The drawn truth of the HABS houses.
    tj = truth_dir / f"{house}.json"
    if tj.is_file():
        t = json.loads(tj.read_text())
        case["habs"] = {
            "eave_m": t["heights"]["eave"]["above_grade_ft"] * 0.3048,
            "ridge_m": (t["heights"].get("ridge") or {}).get("above_grade_ft", 0) * 0.3048,
            "stories": t.get("stories"),
        }
    # The drawn elevation of the side the camera sees, where one was transcribed (section 109).
    facade = facade_truth(house, seen.facing_deg, truth_dir.parent / "measure_facades")
    if facade is not None:
        case["facade"] = facade
    # The views to label.
    out.mkdir(parents=True, exist_ok=True)
    rendered = []
    for i, v in enumerate(views[:2]):
        m = metas.get(v["pano"])
        if m is None:
            continue
        tiles = folder / "tiles" / m.pano_id
        if not tiles.is_dir():
            continue
        pano = assemble(tiles, m.width)
        c = sp.local_m(lat0, lon0, m.lat, m.lon)
        fpc = centroid(ring)
        heading = math.degrees(math.atan2(fpc[0] - c[0], fpc[1] - c[1])) % 360
        # the field of view that holds the footprint, with room on each side
        az = [math.degrees(math.atan2(p[0] - c[0], p[1] - c[1])) for p in ring]
        spread = max(abs((a - heading + 180) % 360 - 180) for a in az)
        fov = float(min(100.0, max(45.0, 2.4 * spread)))
        view = sp.View(heading, 8.0, fov, VIEW_W, VIEW_H)
        img = sp.render(m, pano, view)
        name = f"view{i}.png"
        Image.fromarray(img).save(out / name)
        rendered.append(
            {
                "file": name,
                "pano": m.pano_id,
                "camera_local_m": c,
                "heading": heading,
                "pitch": 8.0,
                "fov_deg": fov,
                "width": VIEW_W,
                "height": VIEW_H,
                "date": m.date,
                "camera_above_road_m": None if m.depth is None else sp.ground_plane_height(m.depth),
            }
        )
    case["views"] = rendered
    case["outcome"] = "prepared"
    return case


# ------------------------------------------------------------------ score


def _view_of(v: dict[str, Any]) -> sp.View:
    return sp.View(v["heading"], v["pitch"], v["fov_deg"], v["width"], v["height"])


def _ray_at(case: dict[str, Any], i: int, xy: Sequence[float]) -> np.ndarray:
    return _view_of(case["views"][i]).ray(float(xy[0]), float(xy[1]))


def roof_ring(case: dict[str, Any]) -> list[tuple[float, float]] | None:
    s = case.get("shell") or {}
    ring = s.get("roof_outline_m")
    return [tuple(p) for p in ring] if ring else None


def eave_truth(case: dict[str, Any], az: float) -> tuple[float | None, str]:
    """The lidar eave of the wall the ray along ``az`` reaches (the roof outline's edge it
    crosses, where that edge is an eave with a height), else the shell's main eave."""
    s = case.get("shell") or {}
    cam = tuple(case["camera_local_m"])
    best = None
    for e in s.get("edges", []):
        d = sp.ray_hits_ring(cam, az, [tuple(e["start"]), tuple(e["end"]), tuple(e["start"])])
        if d is not None and (best is None or d < best[0]):
            best = (d, e)
    if best is not None and best[1]["kind"] == "eave" and best[1]["height_m"] is not None:
        return float(best[1]["height_m"]), "lidar edge"
    if s.get("eave_main_m") is not None:
        return float(s["eave_main_m"]), "lidar main eave"
    return None, "none"


def depth_distance(meta_depth: sp.Depth, meta: sp.Meta, az: float, elev_max: float) -> float | None:
    """The horizontal distance to the nearest near-vertical depth plane along compass ``az``,
    from the cells between the horizon and ``elev_max``."""
    grid = sp.depth_grid(meta_depth)
    h, w = meta_depth.shape
    best: list[float] = []
    for y in range(h // 2 - 1, -1, -1):
        v = (y + 0.5) / h
        # find the column whose ray has this azimuth at this row
        us = (np.arange(w) + 0.5) / w
        rays = sp.uv_to_enu(meta, us, np.full(w, v))
        azs = np.degrees(np.arctan2(rays[:, 0], rays[:, 1])) % 360
        x = int(np.argmin(np.abs((azs - az + 180) % 360 - 180)))
        el = sp.elevation_deg(rays[x])
        if el > elev_max:
            break
        p = int(meta_depth.index[y, x])
        if p == 0 or abs(float(meta_depth.planes[p][2])) > WALL_MAX_TILT:
            continue
        best.append(float(grid[y, x]) * math.cos(math.radians(el)))
    return min(best) if best else None


def _column_at(meta: sp.Meta, depth: sp.Depth, az: float) -> int:
    """The depth map's column whose rays point at compass ``az`` (at the horizon)."""
    h, w = depth.shape
    us = (np.arange(w) + 0.5) / w
    rays = sp.uv_to_enu(meta, us, np.full(w, 0.5))
    azs = np.degrees(np.arctan2(rays[:, 0], rays[:, 1])) % 360
    return int(np.argmin(np.abs((azs - az + 180) % 360 - 180)))


def depth_width(
    depth: sp.Depth, meta: sp.Meta, az: float, d_wall: float, tolerance_m: float = 1.5
) -> dict[str, float] | None:
    """The facade's width from the depth map: the plane the wall's own column meets at the
    wall's distance, and the extent along that plane (horizontally) of its cells joined to the
    wall's own column (end to end: a percentile trims metres at the ends, where a cell covers
    the most wall). None when the column meets no such plane.

    The depth map is a handful of planes for the whole scene, so a plane can run past the wall
    (a fence or a neighbour in line with it) or stop short of it (a corner hidden by a tree):
    the width is read against the footprint's edge, not trusted alone."""
    cells = depth_column(depth, meta, az)
    near = [
        c
        for c in cells
        if abs(c.n_z) < WALL_MAX_TILT and abs(c.horizontal_m - d_wall) <= tolerance_m
    ]
    if not near:
        return None
    plane = max({c.plane for c in near}, key=lambda p: sum(1 for c in near if c.plane == p))
    h, w = depth.shape
    # the cells of that plane joined to the wall's own column (a plane is shared by every
    # surface in line with it: a fence or the next house along the street)
    from scipy import ndimage

    labels, _n = ndimage.label(depth.index == plane)
    x_col = _column_at(meta, depth, az)
    ids = {int(labels[y, x_col]) for y in range(h) if labels[y, x_col]}
    if not ids:
        return None
    ys, xs = np.nonzero(np.isin(labels, list(ids)))
    theta = (h - ys - 0.5) / h * np.pi
    phi = (w - xs - 0.5) / w * 2.0 * np.pi + np.pi / 2.0
    rays = np.stack([np.sin(theta) * np.cos(phi), np.sin(theta) * np.sin(phi), np.cos(theta)], -1)
    n = depth.planes[plane]
    dist = np.abs(n[3] / (rays @ n[:3]))
    pts = rays * dist[:, None]
    t = np.array([-n[1], n[0], 0.0])
    t /= np.linalg.norm(t)
    along = pts @ t
    lo, hi = float(along.min()), float(along.max())
    return {"width_m": hi - lo, "cells": float(len(along)), "plane": float(plane)}


def _ray_hits_line(
    cam: Sequence[float], az: float, edge: Sequence[Sequence[float]], reach_m: float = 2.0
) -> float | None:
    """Metres along compass ``az`` from ``cam`` to the line through the wall ``edge``, where
    the crossing is within ``reach_m`` of the wall's ends (a point just past its corner);
    None otherwise or when the ray runs along the wall."""
    (ax, ay), (bx, by) = edge
    dx, dy = math.sin(math.radians(az)), math.cos(math.radians(az))
    ex, ey = bx - ax, by - ay
    den = dx * ey - dy * ex
    if abs(den) < 1e-9:
        return None
    t = ((ax - cam[0]) * ey - (ay - cam[1]) * ex) / den
    u = ((ax - cam[0]) * dy - (ay - cam[1]) * dx) / den
    length = math.hypot(ex, ey)
    if t <= 0 or not -reach_m / length <= u <= 1 + reach_m / length:
        return None
    return t


def mid_azimuth(azs: Sequence[float]) -> float:
    """The median of compass bearings, taken as offsets from the first so that bearings either
    side of north (359 and 1) give 0, not 180."""
    first = azs[0]
    offsets = [(a - first + 180) % 360 - 180 for a in azs]
    return (first + statistics.median(offsets)) % 360


@dataclass(frozen=True, slots=True)
class Cell:
    """One depth-map cell down a column: its elevation angle, plane, the plane's vertical
    normal component, horizontal distance and height relative to the camera."""

    elevation_deg: float
    plane: int
    n_z: float
    horizontal_m: float
    z_m: float


def depth_column(depth: sp.Depth, meta: sp.Meta, az: float) -> list[Cell]:
    """The depth map's cells along compass ``az``, from the top row to the bottom."""
    grid = sp.depth_grid(depth)
    h, w = depth.shape
    us = (np.arange(w) + 0.5) / w
    out = []
    for y in range(h):
        rays = sp.uv_to_enu(meta, us, np.full(w, (y + 0.5) / h))
        azs = np.degrees(np.arctan2(rays[:, 0], rays[:, 1])) % 360
        x = int(np.argmin(np.abs((azs - az + 180) % 360 - 180)))
        p = int(depth.index[y, x])
        if p == 0:
            continue
        el = sp.elevation_deg(rays[x])
        d = float(grid[y, x])
        out.append(
            Cell(
                el,
                p,
                float(depth.planes[p][2]),
                d * math.cos(math.radians(el)),
                d * math.sin(math.radians(el)),
            )
        )
    return out


def depth_wall(
    cells: Sequence[Cell], d_wall: float, tolerance_m: float = 1.5
) -> tuple[float, float] | None:
    """The top and the foot of the wall in a depth-map column, as heights relative to the
    camera: the run of near-vertical cells within ``tolerance_m`` of the wall's distance
    ``d_wall``; the foot is halfway to the first near-level cell below the run (the ground the
    wall stands on). None when the column has no such run, or no ground under it (a car, a
    hedge or a fence nearer than the wall takes those cells)."""
    run = [
        i
        for i, c in enumerate(cells)
        if abs(c.n_z) < WALL_MAX_TILT and abs(c.horizontal_m - d_wall) <= tolerance_m
    ]
    if not run:
        return None
    top, bottom = run[0], run[-1]
    below = next(
        (c for c in cells[bottom + 1 :] if abs(c.n_z) > 1 - WALL_MAX_TILT / 3),
        None,
    )
    if below is None or below.horizontal_m < d_wall - 2 * tolerance_m:
        return None
    return cells[top].z_m, (cells[bottom].z_m + below.z_m) / 2


def lidar_truth(case: dict[str, Any], az: float) -> dict[str, Any]:
    """The lidar's answers for the wall the ray along ``az`` reaches: the eave of the roof
    outline's edge it crosses (or the shell's main eave) above the shell's ground, and the same
    eave above the grade in front of that wall."""
    eave, how = eave_truth(case, az)
    out: dict[str, Any] = {"lidar_m": eave, "lidar_how": how}
    ground = (case.get("shell") or {}).get("ground_m")
    wall = case.get("wall_ground_m")
    if eave is not None and ground is not None and wall is not None:
        out["lidar_wall_m"] = eave + ground - wall
    return out


def camera_height(view: dict[str, Any]) -> tuple[float, str]:
    """The camera's height above the road: the depth map's fitted ground plane, else the
    published 2.5 m (145.2: a written plane is the same 2.5 m)."""
    h = view.get("camera_above_road_m")
    return (float(h), "depth map") if h is not None else (NOMINAL_CAMERA_M, "2.5 m")


def score_house(
    case: dict[str, Any], labels: dict[str, Any], meta: sp.Meta | None
) -> dict[str, Any]:
    """Every method's eave height for one house (module docstring): a distance to the eave
    point (``roof`` the lidar roof outline, ``footprint`` the federal footprint less the
    overhang prior, ``depth`` the panorama's depth map, ``two`` triangulated from two
    panoramas) and a vertical reference (``lidar`` the camera on the lidar ground and the
    wall's lidar grade, ``road`` the camera above the road and the wall on the road's level,
    ``foot`` the labelled foot of the wall, no camera height)."""
    out: dict[str, Any] = {"house": case["house"], "by": labels.get("by")}
    eave = labels.get("eave0") or []
    if not eave:
        out["refused"] = labels.get("visible", "no eave labelled")
        return out
    cam = tuple(case["camera_local_m"])
    h_cam, h_how = camera_height(case["views"][0])
    cam_ground = case.get("camera_ground_m")
    wall_ground = case.get("wall_ground_m")
    rays = [_ray_at(case, 0, p) for p in eave]
    azs = [sp.azimuth_deg(r) for r in rays]
    els = [sp.elevation_deg(r) for r in rays]
    out.update(lidar_truth(case, mid_azimuth(azs)))
    if "habs" in case and not labels.get("seen_wall_is_a_lower_wing"):
        # the drawing's eave is the main block's; a lower wing seen instead has its own
        out["habs_m"] = case["habs"]["eave_m"]
    facade = case.get("facade") or {}
    if facade.get("transcribed"):
        out["facade_truth"] = facade
    if "habs" in case and case["habs"].get("stories") is not None:
        out["habs_stories"] = case["habs"]["stories"]
    if facade.get("eave_ft"):
        out["habs_wall_m"] = float(facade["eave_ft"]) * 0.3048  # this wall over its own grade
    out["camera_m"], out["camera_how"] = h_cam, h_how
    out["eave_elevation_deg"] = statistics.median(els)
    if cam_ground is not None and meta is not None:
        out["camera_meta_minus_lidar_ground_m"] = meta.elevation_m - cam_ground
    if cam_ground is not None and wall_ground is not None:
        out["wall_above_road_m"] = wall_ground - cam_ground

    fp = [(float(p[0]), float(p[1])) for p in case["footprint_local_m"]]
    overhang = shell.OVERHANG_PRIOR_M / max(
        0.2, math.cos(math.radians(case["seen"]["obliquity_deg"]))
    )
    ring = roof_ring(case)
    # each distance source: (horizontal distance, elevation angle) of the points it places
    dist: dict[str, list[tuple[float | None, float]]] = {}
    if ring:
        dist["roof"] = [(sp.ray_hits_ring(cam, a, ring), e) for a, e in zip(azs, els, strict=True)]
    # A point at the wall's end (a gable's rake foot, a corner) can pass just outside the
    # outline: it is then placed on the seen wall's own line, extended.
    hits = [
        sp.ray_hits_ring(cam, a, fp) or _ray_hits_line(cam, a, case["seen"]["edge"]) for a in azs
    ]
    dist["footprint"] = [
        (None if d is None else max(0.5, d - overhang), e) for d, e in zip(hits, els, strict=True)
    ]
    if meta is not None and meta.depth is not None:
        dist["depth"] = [
            (depth_distance(meta.depth, meta, a, e), e) for a, e in zip(azs, els, strict=True)
        ]
    # the outline against the picture's own geometry: the depth map's distance to the eave
    # beside the footprint's (a replaced house, an outline off its house, a porch)
    fps = [d for d, _ in dist["footprint"] if d is not None]
    deps = [d for d, _ in dist.get("depth", []) if d is not None]
    if fps and deps:
        out["distance_footprint_m"] = statistics.median(fps)
        out["distance_depth_m"] = statistics.median(deps)
    two = labels.get("eave1_point")
    one = labels.get("eave0_point")
    if two and one and len(case["views"]) > 1:
        r0, r1 = _ray_at(case, 0, one), _ray_at(case, 1, two)
        c1 = tuple(case["views"][1]["camera_local_m"])
        tri = sp.triangulate(cam, sp.azimuth_deg(r0), c1, sp.azimuth_deg(r1))
        if tri is not None:
            # the one point labelled in both views, at its own elevation in view 0
            dist["two"] = [(tri[2], sp.elevation_deg(r0))]
            out["two_point_local_m"] = [tri[0], tri[1]]

    foot: float | None = None
    base = labels.get("base0") or []
    if base:
        b_rays = [_ray_at(case, 0, p) for p in base]
        b_el = statistics.median(sp.elevation_deg(r) for r in b_rays)
        b_az = mid_azimuth([sp.azimuth_deg(r) for r in b_rays])
        # The foot is the wall's (the footprint), or where it was labelled under a porch's
        # front, the roof outline's (``base0_at: roof``: a porch under the main roof hides
        # the wall's own foot).
        foot_ring = ring if labels.get("base0_at") == "roof" and ring else fp
        d_wall = sp.ray_hits_ring(cam, b_az, foot_ring)
        if d_wall is not None:
            foot = d_wall * math.tan(math.radians(b_el))  # the wall's foot below the camera
            out["foot_below_camera_m"] = -foot

    # the depth map's own wall: its foot as a vertical reference, its top as a label-free eave
    dfoot: float | None = None
    res: dict[str, float | None] = {}
    if meta is not None and meta.depth is not None:
        mid = mid_azimuth(azs)
        d_mid = sp.ray_hits_ring(cam, mid, fp)
        wall = None if d_mid is None else depth_wall(depth_column(meta.depth, meta, mid), d_mid)
        if wall is not None:
            dfoot = wall[1]
            out["depth_foot_below_camera_m"] = -dfoot
            res["depth only"] = wall[0] - wall[1]
        else:
            out["depth_wall"] = "no wall run with ground under it in the depth map"
        if d_mid is not None:
            width = depth_width(meta.depth, meta, mid, d_mid)
            if width is not None:
                (ax, ay), (bx, by) = case["seen"]["edge"]
                out["depth_width_m"] = width["width_m"]
                out["footprint_edge_m"] = math.hypot(bx - ax, by - ay)
    for name, ds in dist.items():
        rises = [d * math.tan(math.radians(e)) for d, e in ds if d is not None]
        if not rises:
            continue
        rise = statistics.median(rises)  # the eave above the camera
        if cam_ground is not None and wall_ground is not None:
            res[f"{name} / lidar"] = cam_ground + h_cam + rise - wall_ground
            if name in ("roof", "footprint"):
                # what a stored still alone allows (no depth map): a fixed camera height
                for label, fixed in FIXED_CAMERAS.items():
                    res[f"{name} / lidar, camera {label}"] = cam_ground + fixed + rise - wall_ground
        res[f"{name} / road"] = h_cam + rise
        if foot is not None:
            res[f"{name} / foot"] = rise - foot
        if dfoot is not None:
            res[f"{name} / depth foot"] = rise - dfoot
    out["methods"] = res
    wall_q = labels.get("wall0")
    if wall_q:
        out["facade"] = facade_from_labels(case, labels)
    return out


SQFT_PER_M2: Final = 10.7639


def facade_from_labels(case: dict[str, Any], labels: dict[str, Any]) -> dict[str, Any]:
    """Section 109's single-view metrology (:func:`basis.geo.facade.measure`) on the seen
    wall's corners and openings labelled on the rendered view: the view is a level pinhole of
    known field of view, so the focal length is exact; the wall's length is the footprint
    edge's (the same edge the camera sees)."""
    from basis.geo import facade as fc

    def quad(q: dict[str, Any]) -> fc.Quad:
        return fc.Quad(*(tuple(float(v) for v in q[k]) for k in ("bl", "br", "tr", "tl")))  # type: ignore[arg-type]

    v = case["views"][0]
    (ax, ay), (bx, by) = case["seen"]["edge"]
    length = math.hypot(bx - ax, by - ay)
    got = fc.measure(
        fc.Camera(int(v["width"]), int(v["height"]), float(v["fov_deg"])),
        quad(labels["wall0"]),
        length,
        [fc.Opening(o.get("kind", "window"), quad(o)) for o in labels.get("openings0") or []],
        occluded_share=labels.get("occluded_share"),
    )
    gross = None if got.height_m is None else got.height_m * length
    openings = sum(o.width_m * o.height_m for o in got.openings)
    return {
        "code": got.code,
        "wall_length_m": length,
        "height_m": got.height_m,
        "gross_ft2": None if gross is None else gross * SQFT_PER_M2,
        "openings_ft2": openings * SQFT_PER_M2,
        "openings_share": None if not gross else openings / gross,
        "windows": got.windows,
        "doors": got.doors,
        "view_deg": got.view_deg,
        "refusals": [list(r) for r in got.refusals],
    }


# ------------------------------------------------------------------ the command


def prepare(args: argparse.Namespace) -> int:
    captures = Path(args.captures)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    coverage = Path(args.coverage)
    habs = Path(args.habs_geo)
    truth = Path(args.truth)
    cases = []
    for folder in sorted(p for p in captures.iterdir() if (p / "result.json").is_file()):
        if args.only and folder.name not in args.only.split(","):
            continue
        started = time.monotonic()
        case = prepare_house(folder, out / folder.name, coverage, habs, truth)
        case["seconds"] = round(time.monotonic() - started, 2)
        (out / folder.name).mkdir(parents=True, exist_ok=True)
        (out / folder.name / "case.json").write_text(json.dumps(case, indent=1, default=float))
        cases.append(case)
        print(folder.name, case["outcome"], case.get("seen", {}).get("distance_m"), flush=True)
    return 0


def score(args: argparse.Namespace) -> int:
    run = Path(args.run)
    labels_dir = Path(args.labels)
    captures = Path(args.captures)
    rows = []
    for case_path in sorted(run.glob("*/case.json")):
        case = json.loads(case_path.read_text())
        if case.get("outcome") != "prepared":
            rows.append({"house": case["house"], "refused": case.get("outcome")})
            continue
        lp = labels_dir / f"{case['house']}.json"
        if not lp.is_file():
            rows.append({"house": case["house"], "refused": "not labelled"})
            continue
        labels = json.loads(lp.read_text())
        metas = _capture_metas(captures / case["house"])
        meta = metas.get(case["views"][0]["pano"]) if case.get("views") else None
        row = score_house(case, labels, meta)
        row["labels"] = {
            k: v
            for k, v in labels.items()
            if k in ("visible", "storeys", "material", "by", "note", "openings_front", "site")
        }
        rows.append(row)
    (Path(args.out) if getattr(args, "out", None) else run / "scores.json").write_text(
        json.dumps(rows, indent=1)
    )
    for r in rows:
        print(json.dumps(r, default=float)[:400])
    return 0


def method_table(rows: Sequence[dict[str, Any]], truth: str) -> list[dict[str, Any]]:
    """Each method's error against ``truth`` (``lidar_wall_m``, ``habs_wall_m``, ...) over the
    houses that have both: houses, mean signed and mean absolute error in percent, the share
    within 5 % and 10 %, and the worst; methods in order of mean absolute error. The baselines
    are scored the same way: ``9 ft x storeys`` (today's formula without lidar, the labelled
    storeys) and ``lidar eave`` (the shell's main eave above its ground, the draft)."""
    errors: dict[str, list[float]] = {}
    for r in rows:
        t = r.get(truth)
        if not t:
            continue
        got = dict(r.get("methods") or {})
        storeys = (r.get("labels") or {}).get("storeys")
        if storeys:
            got["9 ft x storeys"] = STORY_WALL_HEIGHT_M * float(storeys)
        if r.get("lidar_m") is not None:
            got["lidar eave"] = r["lidar_m"]
        if (r.get("facade") or {}).get("height_m") is not None:
            got["facade metrology"] = r["facade"]["height_m"]
        got["checked"] = checked(r)
        for name, v in got.items():
            if v is not None:
                errors.setdefault(name, []).append(100.0 * (v - t) / t)
    out = []
    for name, es in errors.items():
        out.append(
            {
                "method": name,
                "houses": len(es),
                "mean_pct": statistics.fmean(es),
                "mae_pct": statistics.fmean(abs(e) for e in es),
                "within_5": sum(abs(e) <= 5 for e in es),
                "within_10": sum(abs(e) <= 10 for e in es),
                "worst_pct": max(es, key=abs),
            }
        )
    return sorted(out, key=lambda d: d["mae_pct"])


def count_table(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Storeys and the seen wall's openings read from the street against the drawings: the
    houses compared and how many agree exactly, each house listed."""
    storeys = [
        (r["house"], (r.get("labels") or {}).get("storeys"), r["habs_stories"])
        for r in rows
        if r.get("habs_stories") is not None and (r.get("labels") or {}).get("storeys")
    ]
    openings = []
    for r in rows:
        truth = (r.get("facade_truth") or {}).get("openings")
        seen = (r.get("labels") or {}).get("openings_front")
        if truth is None or seen is None:
            continue
        t = (truth.get("window", 0), truth.get("door", 0))
        g = (seen.get("windows", 0), seen.get("doors", 0))
        openings.append({"house": r["house"], "street": g, "drawing": t, "agree": g == t})
    return {
        "storeys": {
            "houses": len(storeys),
            "agree": sum(1 for _, a, b in storeys if a == b),
            "each": storeys,
        },
        "openings": {
            "houses": len(openings),
            "agree": sum(1 for o in openings if o["agree"]),
            "each": openings,
        },
    }


STORY_WALL_HEIGHT_M: Final = 9 * 0.3048  # basis.domain.measurements.STORY_WALL_HEIGHT_FT


DISTANCE_CHECK: Final = 0.10


def checked(r: dict[str, Any]) -> float | None:
    """The street height with the outline checked against the picture (EVAL_REPORT 145.5):
    where the depth map's distance to the eave is within :data:`DISTANCE_CHECK` of the
    footprint's, the outline places the eave and the lidar gives the datum (``roof / lidar``,
    else ``footprint / lidar``); where they disagree (a porch under the roof, the panorama's
    position off, an outline that is not the house seen) the depth map places it and the
    picture gives the foot (``depth / foot``, else ``depth / depth foot``); the road is never
    the datum. None is a refusal."""
    m = r.get("methods") or {}
    a, b = r.get("distance_footprint_m"), r.get("distance_depth_m")
    agree = a is not None and b is not None and abs(b - a) <= DISTANCE_CHECK * a
    order = (
        ("roof / lidar", "footprint / lidar", "depth / foot", "depth / depth foot")
        if agree
        else ("depth / foot", "depth / depth foot")
    )
    return next((m[k] for k in order if m.get(k) is not None), None)


def summary(args: argparse.Namespace) -> int:
    run = Path(args.run)
    rows = json.loads((run / "scores.json").read_text())
    out: dict[str, Any] = {
        t: method_table(rows, t) for t in ("lidar_wall_m", "habs_wall_m", "habs_m", "lidar_m")
    }
    out["counts"] = count_table(rows)
    (run / "summary.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out["counts"], indent=1))
    for t, table in out.items():
        if t == "counts":
            continue
        print(f"\n{t}")
        for d in table:
            print(
                f"  {d['method']:<28} n={d['houses']:<3} mean {d['mean_pct']:+6.1f} % "
                f"MAE {d['mae_pct']:5.1f} %  <=5 % {d['within_5']}  <=10 % {d['within_10']}  "
                f"worst {d['worst_pct']:+6.1f} %"
            )
    return 0


SHIFTS_M: Final = (-3.0, -1.5, 1.5, 3.0)


def position_shift(
    case: dict[str, Any], labels: dict[str, Any], meta: sp.Meta | None
) -> dict[str, Any] | None:
    """How far each method's height moves when the panorama's stated position is off (EVAL_REPORT
    158.3): the house scored again with the camera moved :data:`SHIFTS_M` metres along the line
    to the footprint's centre (positive: toward the house), everything else as recorded. A
    method that places the eave by the outline moves with the camera; one that places it by the
    panorama's own depth map does not. None where the house has no method to score."""
    base = score_house(case, labels, meta)
    if not base.get("methods"):
        return None
    c = centroid([(float(q[0]), float(q[1])) for q in case["footprint_local_m"]])
    x, y = (float(v) for v in case["camera_local_m"])
    d = math.hypot(c[0] - x, c[1] - y)
    if d == 0:
        return None
    ux, uy = (c[0] - x) / d, (c[1] - y) / d
    moved: dict[float, dict[str, float | None]] = {}
    for shift in SHIFTS_M:
        other = {**case, "camera_local_m": [x + shift * ux, y + shift * uy]}
        moved[shift] = score_house(other, labels, meta).get("methods") or {}
    out: dict[str, Any] = {"house": case["house"], "methods": {}}
    for name, height in base["methods"].items():
        if height is None or "camera" in name or name.startswith("two"):
            continue
        out["methods"][name] = {
            "height_m": height,
            "change_pct": {
                f"{shift:+.1f}": (
                    None
                    if moved[shift].get(name) is None
                    else 100 * (float(moved[shift][name] or 0.0) - height) / height
                )
                for shift in SHIFTS_M
            },
        }
    return out


def shift(args: argparse.Namespace) -> int:
    """The ``shift`` stage: :func:`position_shift` for every labelled house of a run, written
    to ``position_shift.json`` with the mean size of the change per method and shift."""
    run, labels_dir, captures = Path(args.run), Path(args.labels), Path(args.captures)
    rows = []
    for case_path in sorted(run.glob("*/case.json")):
        case = json.loads(case_path.read_text())
        lp = labels_dir / f"{case['house']}.json"
        if case.get("outcome") != "prepared" or not lp.is_file():
            continue
        metas = _capture_metas(captures / case["house"])
        meta = metas.get(case["views"][0]["pano"]) if case.get("views") else None
        row = position_shift(case, json.loads(lp.read_text()), meta)
        if row is not None:
            rows.append(row)
    table = shift_table(rows)
    (run / "position_shift.json").write_text(json.dumps({"rows": rows, "table": table}, indent=1))
    for line in table:
        print(json.dumps(line))
    return 0


def shift_table(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per method: the houses it scored, and for each shift the mean and the largest size of
    the change in its height (percent), over the houses still scored after the move."""
    names: list[str] = []
    for r in rows:
        names += [n for n in r["methods"] if n not in names]
    out = []
    for name in names:
        have = [r["methods"][name] for r in rows if name in r["methods"]]
        line: dict[str, Any] = {"method": name, "houses": len(have)}
        for shift in SHIFTS_M:
            key = f"{shift:+.1f}"
            sizes = [abs(h["change_pct"][key]) for h in have if h["change_pct"][key] is not None]
            line[key] = (
                None
                if not sizes
                else {"mean_pct": statistics.mean(sizes), "worst_pct": max(sizes), "n": len(sizes)}
            )
        out.append(line)
    return out


def _segment_px(
    view: sp.View, cam: tuple[float, float, float], a: Sequence[float], b: Sequence[float]
) -> list[tuple[float, float]]:
    """A 3D segment (metres east, north, up) sampled and projected into ``view``, the points
    behind the camera dropped."""
    pts = np.array(
        [[a[i] + t * (b[i] - a[i]) - cam[i] for i in range(3)] for t in np.linspace(0, 1, 24)]
    )
    xy, front = view.pixel(pts)
    return [(float(x), float(y)) for (x, y), f in zip(xy, front, strict=True) if f]


EAVE_LINE_OFFSET_M: Final = 1.0
EAVE_LINE_TURN_DEG: Final = 10.0
EAVE_LINE_HEIGHT_M: Final = 0.3


def _same_eave(hit: dict[str, Any], edges: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """``hit`` and the outline's other edges on the same eave line: a roof outline traced from
    a grid breaks one straight eave into several edges, and only the piece the ray crosses
    would be drawn otherwise. An edge is on the line when it runs within
    :data:`EAVE_LINE_TURN_DEG` of ``hit``, lies within :data:`EAVE_LINE_OFFSET_M` of its line,
    and, where both have their own eave height, stands within :data:`EAVE_LINE_HEIGHT_M`."""
    (ax, ay), (bx, by) = hit["start"], hit["end"]
    length = math.hypot(bx - ax, by - ay)
    if length == 0:
        return [hit]
    ux, uy = (bx - ax) / length, (by - ay) / length
    out = []
    for e in edges:
        if e is hit:
            out.append(e)
            continue
        (cx, cy), (dx, dy) = e["start"], e["end"]
        own = math.hypot(dx - cx, dy - cy)
        if own == 0 or e.get("kind") != hit.get("kind"):
            continue
        turn = math.degrees(math.asin(min(1.0, abs(ux * (dy - cy) - uy * (dx - cx)) / own)))
        mx, my = (cx + dx) / 2 - ax, (cy + dy) / 2 - ay
        offset = abs(ux * my - uy * mx)
        a, b = hit.get("height_m"), e.get("height_m")
        level = a is None or b is None or abs(a - b) <= EAVE_LINE_HEIGHT_M
        if turn <= EAVE_LINE_TURN_DEG and offset <= EAVE_LINE_OFFSET_M and level:
            out.append(e)
    return out


def seen_lines(
    case: dict[str, Any], labels: dict[str, Any] | None
) -> dict[str, list[list[tuple[float, float]]]]:
    """What the lidar and the footprint say about the one wall the camera sees, as pixel lines
    in view 0. ``eave``: the roof outline's edge the eave's ray crosses, at its own eave
    elevation (the edge :func:`eave_truth` scores against). ``wall``: the footprint's seen edge
    at the wall's lidar grade, the same edge at that eave elevation, and the two corners
    between them: the wall as the sources have it. Every other edge of the roof and footprint
    (the sides, the back seen through the house) is left out. Empty without lidar ground under
    the camera, a shell ground or a wall grade: there is then nothing to place the lines by."""
    cam_ground = case.get("camera_ground_m")
    shell_rec = case.get("shell") or {}
    ground = shell_rec.get("ground_m")
    wall_z = case.get("wall_ground_m")
    out: dict[str, list[list[tuple[float, float]]]] = {"eave": [], "wall": []}
    if cam_ground is None or ground is None or wall_z is None or not case.get("views"):
        return out
    view = _view_of(case["views"][0])
    h_cam, _ = camera_height(case["views"][0])
    cam = (*case["camera_local_m"], cam_ground + h_cam)
    eave = (labels or {}).get("eave0") or []
    if eave:
        az = mid_azimuth([sp.azimuth_deg(_ray_at(case, 0, q)) for q in eave])
    else:
        c = centroid([(float(q[0]), float(q[1])) for q in case["footprint_local_m"]])
        az = math.degrees(math.atan2(c[0] - cam[0], c[1] - cam[1])) % 360
    best: tuple[float, dict[str, Any]] | None = None
    for e in shell_rec.get("edges", []):
        d = sp.ray_hits_ring(cam[:2], az, [tuple(e["start"]), tuple(e["end"]), tuple(e["start"])])
        if d is not None and (best is None or d < best[0]):
            best = (d, e)
    height, _ = eave_truth(case, az)
    if height is None:
        return out
    top = ground + height
    if best is not None:
        for e in _same_eave(best[1], shell_rec.get("edges", [])):
            line = _segment_px(view, cam, (*e["start"], top), (*e["end"], top))
            if len(line) > 1:
                out["eave"].append(line)
    edge = (case.get("seen") or {}).get("edge")
    if edge:
        a, b = edge
        for start, end in (
            ((*a, wall_z), (*b, wall_z)),
            ((*a, top), (*b, top)),
            ((*a, wall_z), (*a, top)),
            ((*b, wall_z), (*b, top)),
        ):
            line = _segment_px(view, cam, start, end)
            if len(line) > 1:
                out["wall"].append(line)
    return out


RED: Final = (230, 30, 30)
ORANGE: Final = (255, 150, 0)
YELLOW: Final = (250, 230, 0)
GREEN: Final = (0, 220, 0)
BLUE: Final = (40, 120, 255)
FT_PER_M: Final = 3.28084


def _both(m: float) -> str:
    return f"{m * FT_PER_M:.1f} ft ({m:.2f} m)"


def draw_case(
    case: dict[str, Any],
    labels: dict[str, Any] | None,
    row: dict[str, Any] | None,
    view_png: Path,
    out_png: Path,
    every_edge: bool = False,
) -> None:
    """The view with what each source says drawn on it (step 8 of the brief).

    By default only the wall the camera sees (:func:`seen_lines`): the lidar roof's edge over
    it (red), the wall as the footprint and the lidar have it (yellow: its foot at the lidar
    grade, its top at the lidar eave, its two corners), the labelled eave points (green) and
    wall-foot points (blue), and three heights in words. A panorama's stated position is a
    few metres off, so the lines sit near the wall and not on it: how far off is the thing to
    look at.

    ``every_edge`` is the working drawing: every edge of the lidar roof outline at its own eave
    elevation (red: eave edges, orange: rakes at the shell's main eave), front and back, the
    whole footprint at the wall's lidar grade (yellow), and every method's height as text. The
    edges stand at different heights and the back ones show through the house, so it reads as
    scattered lines: it is for finding which edge a method took, not for showing anyone."""
    from PIL import ImageDraw, ImageFont

    img = Image.open(view_png).convert("RGB")
    d = ImageDraw.Draw(img)
    view = _view_of(case["views"][0])
    h_cam, _ = camera_height(case["views"][0])
    cam_ground = case.get("camera_ground_m")
    shell_rec = case.get("shell") or {}
    ground = shell_rec.get("ground_m")
    if cam_ground is None:
        # no lidar: the camera at its height over the road, the footprint drawn at road level
        cam0 = (*case["camera_local_m"], h_cam)
        ring0 = case.get("footprint_local_m") or []
        edge = (case.get("seen") or {}).get("edge")
        pairs = list(zip(ring0, ring0[1:], strict=False))
        if not every_edge:
            pairs = [(edge[0], edge[1])] if edge else []
        for a, b in pairs:
            line = _segment_px(view, cam0, (*a, 0.0), (*b, 0.0))
            if len(line) > 1:
                d.line(line, fill=YELLOW, width=2 if every_edge else 4)
    if cam_ground is not None and every_edge:
        cam = (*case["camera_local_m"], cam_ground + h_cam)
        for e in shell_rec.get("edges", []):
            if ground is None:
                break
            height = e["height_m"] if e["height_m"] is not None else shell_rec.get("eave_main_m")
            if height is None:
                continue
            z = ground + height
            line = _segment_px(view, cam, (*e["start"], z), (*e["end"], z))
            if len(line) > 1:
                d.line(line, fill=RED if e["kind"] == "eave" else ORANGE, width=3)
        wall_z = case.get("wall_ground_m")
        if wall_z is not None:
            ring = case["footprint_local_m"]
            for a, b in zip(ring, ring[1:], strict=False):
                line = _segment_px(view, cam, (*a, wall_z), (*b, wall_z))
                if len(line) > 1:
                    d.line(line, fill=YELLOW, width=2)
    if cam_ground is not None and not every_edge:
        seen = seen_lines(case, labels)
        for colour, lines_px, width in ((YELLOW, seen["wall"], 3), (RED, seen["eave"], 4)):
            for line in lines_px:
                d.line(line, fill=(0, 0, 0), width=width + 4)  # a dark edge, to read on any wall
            for line in lines_px:
                d.line(line, fill=colour, width=width)
    for key, colour in (("eave0", GREEN), ("base0", BLUE)):
        for x, y in (labels or {}).get(key) or []:
            d.ellipse((x - 8, y - 8, x + 8, y + 8), outline=(0, 0, 0), width=5)
            d.ellipse((x - 7, y - 7, x + 7, y + 7), outline=colour, width=3)
    if every_edge:
        lines = [f"{case['house']}  pano {case['pano']['date']}  camera {h_cam:.2f} m"]
        if row is not None:
            for k in ("lidar_m", "lidar_wall_m", "habs_m", "habs_wall_m"):
                if row.get(k) is not None:
                    lines.append(f"{k} {row[k]:.2f} m")
            for k, v in (row.get("methods") or {}).items():
                if v is not None:
                    lines.append(f"{k}: {v:.2f} m")
            if row.get("refused"):
                lines.append(f"refused: {row['refused']}")
        box_h = 16 * len(lines) + 8
        d.rectangle((0, 0, 330, box_h), fill=(0, 0, 0))
        for i, text in enumerate(lines):
            d.text((6, 4 + 16 * i), text, fill=(255, 255, 255))
        img.save(out_png)
        return
    font = ImageFont.load_default(size=20)
    said: list[tuple[tuple[int, int, int] | None, str]] = []
    if row is not None and not row.get("refused"):
        street = checked(row)
        if street is not None:
            said.append((GREEN, f"Wall height read on this picture: {_both(street)}"))
        else:
            said.append((None, "Not read on this picture: the outline and the picture disagree"))
        if row.get("lidar_wall_m") is not None:
            said.append((RED, f"From the lidar, this wall: {_both(row['lidar_wall_m'])}"))
        drawn = row.get("habs_wall_m") or row.get("habs_m")
        if drawn is not None:
            said.append((None, f"From the measured drawings: {_both(drawn)}"))
    elif row is not None:
        said.append((None, f"Not measured: {str(row['refused'])[:70]}"))
    said.append((YELLOW, "Yellow: the wall as the building outline and the lidar place it"))
    box_h = 30 * len(said) + 12
    top = img.height - box_h
    d.rectangle((0, top, 760, img.height), fill=(0, 0, 0))
    for i, (swatch, text) in enumerate(said):
        y = top + 8 + 30 * i
        if swatch is not None:
            d.rectangle((10, y + 4, 26, y + 20), fill=swatch)
        d.text((36, y), text, fill=(255, 255, 255), font=font)
    img.save(out_png)


def draw(args: argparse.Namespace) -> int:
    run = Path(args.run)
    scores = {}
    if (run / "scores.json").is_file():
        scores = {r["house"]: r for r in json.loads((run / "scores.json").read_text())}
    for case_path in sorted(run.glob("*/case.json")):
        case = json.loads(case_path.read_text())
        if case.get("outcome") != "prepared" or not case.get("views"):
            continue
        lp = Path(args.labels) / f"{case['house']}.json"
        labels = json.loads(lp.read_text()) if lp.is_file() else None
        row = scores.get(case["house"])
        folder = case_path.parent
        draw_case(case, labels, row, folder / "view0.png", folder / "drawn0.png")
        draw_case(case, labels, row, folder / "view0.png", folder / "drawn0_every_edge.png", True)
    return 0


def sheet(args: argparse.Namespace) -> int:
    """A labelling sheet: the view with a coordinate grid every 50 px (or a zoomed crop)."""
    from PIL import ImageDraw

    img = Image.open(args.view).convert("RGB")
    x0, y0, x1, y1 = (
        (int(v) for v in args.box.split(",")) if args.box else (0, 0, img.width, img.height)
    )
    k = int(args.zoom)
    img = img.crop((x0, y0, x1, y1)).resize(
        ((x1 - x0) * k, (y1 - y0) * k), Image.Resampling.NEAREST
    )
    d = ImageDraw.Draw(img)
    step = int(args.step)
    for y in range((y0 // step) * step, y1, step):
        if y < y0:
            continue
        Y = (y - y0) * k
        d.line(
            (0, Y, img.width, Y),
            fill=(255, 0, 0) if y % (step * 5) == 0 else (255, 160, 160),
            width=1,
        )
        d.text((2, Y + 1), str(y), fill=(255, 0, 0))
    for x in range((x0 // step) * step, x1, step):
        if x < x0:
            continue
        X = (x - x0) * k
        d.line(
            (X, 0, X, img.height),
            fill=(0, 0, 255) if x % (step * 5) == 0 else (160, 160, 255),
            width=1,
        )
        d.text((X + 2, 2), str(x), fill=(0, 0, 255))
    img.save(args.out)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="stage", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--captures", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--coverage", required=True)
    p.add_argument("--habs-geo", required=True)
    p.add_argument("--truth", default=str(Path(__file__).parent / "fixtures" / "measure_truth"))
    p.add_argument("--only", default="")
    sc = sub.add_parser("score")
    sc.add_argument("--run", required=True)
    sc.add_argument("--labels", required=True)
    sc.add_argument("--captures", required=True)
    sc.add_argument("--out", default="", help="the scores file (default <run>/scores.json)")
    su = sub.add_parser("summary")
    su.add_argument("--run", required=True)
    dr = sub.add_parser("draw")
    dr.add_argument("--run", required=True)
    dr.add_argument("--labels", required=True)
    ps = sub.add_parser("shift")
    ps.add_argument("--run", required=True)
    ps.add_argument("--labels", required=True)
    ps.add_argument("--captures", required=True)
    sh = sub.add_parser("sheet")
    sh.add_argument("--view", required=True)
    sh.add_argument("--out", required=True)
    sh.add_argument("--box", default="")
    sh.add_argument("--zoom", default="1")
    sh.add_argument("--step", default="50")
    rd = sub.add_parser("read", help="a model reads every view (EVAL_REPORT 184)")
    rd.add_argument("--run", required=True, help="the prepared cases")
    rd.add_argument("--out", required=True, help="this run's folder")
    rd.add_argument("--root", required=True, help="the task's folder: every run's spend")
    rd.add_argument("--models", default="sol,opus,sonnet,luna")
    rd.add_argument("--repeats", type=int, default=1)
    rd.add_argument("--repeat-start", type=int, default=1)
    rd.add_argument("--houses", default="")
    rd.add_argument("--views", default="0,1")
    rd.add_argument("--limit", type=int, default=0, help="the first N views only")
    rd.add_argument("--cap-usd", type=float, required=True)
    rd.add_argument("--concurrency", type=int, default=4)
    rd.add_argument("--no-refine", action="store_true", help="pass 1 only")
    rd.add_argument("--estimate", action="store_true", help="plan and price, no call")
    rd.add_argument("--dry-run", action="store_true", help="a scripted reader, no call")
    rd.add_argument("--refuse", default="h000", help="dry run: houses the fake reader refuses")
    op = sub.add_parser("openings", help="SAM 3 windows and doors on every view (184)")
    op.add_argument("--run", required=True)
    op.add_argument("--out", required=True)
    op.add_argument("--root", required=True)
    op.add_argument("--cap-usd", type=float, required=True)
    cm = sub.add_parser("compare", help="every reader against the labeller (184)")
    cm.add_argument("--run", required=True, help="the prepared cases")
    cm.add_argument("--captures", required=True)
    cm.add_argument("--labels", required=True, help="the labeller's labels")
    cm.add_argument("--reads", required=True, nargs="+", help="read runs' folders")
    cm.add_argument("--openings", default="", help="the openings run's folder")
    cm.add_argument("--out", required=True)
    fd = sub.add_parser("founder", help="one view's pictures from a compare run (184)")
    fd.add_argument("--run", required=True)
    fd.add_argument("--compare", required=True, help="the compare run's folder")
    fd.add_argument("--labels", required=True, help="the labeller's labels")
    fd.add_argument("--reads", required=True, nargs="+")
    fd.add_argument("--openings", default="")
    fd.add_argument("--house", required=True)
    fd.add_argument("--repeat", default="1")
    fd.add_argument("--methods", default="checked,roof / lidar")
    fd.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    if args.stage in ("read", "openings", "compare", "founder"):
        from evals import street_read

        return int(getattr(street_read, f"{args.stage}_stage")(args))
    if args.stage == "prepare":
        return prepare(args)
    if args.stage == "score":
        return score(args)
    if args.stage == "draw":
        return draw(args)
    if args.stage == "summary":
        return summary(args)
    if args.stage == "shift":
        return shift(args)
    return sheet(args)


if __name__ == "__main__":
    sys.exit(main())
