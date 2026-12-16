"""The demo page's overhead figure: the Google Earth picture's crop, the house's public laser
points on it, and the roof outline the product draws from them.

    cd backEnd && BASIS_ENV=test PYTHONPATH=$PWD BASIS_EVAL_DATA_DIR=~/basis-eval-data \
        uv run --offline python ../web/site/landing/tools/earth_measure.py [<capture.png>]

writes web/site/landing/src/data/earth.json (what src/earth.js draws) and, given a capture,
web/assets/earth-house.webp (the crop; not in the repository, like the room photos). Run it from
a checkout of the newest main: the shell's code and its settings are the product's own.

Nothing here measures or draws by hand. The dots are the house's cached federal lidar points
(USGS 3DEP, public domain; ``$BASIS_EVAL_DATA_DIR/measure_truth/geo/mo1222``, read by
``evals.measure_points``), thinned for the page. The outlines and the heights are what the gather
gets for this house under today's settings (backEnd/basis/config.py):

* ``basis.geo.shell.derive_kept`` with ``GEO_LIDAR_DATUM=nad83`` (the points moved onto the pin's
  datum by ``basis.geo.datum.lidar_shift_m``), ``GEO_LIDAR_OUTLINE=grid``, ``GEO_SHELL_PIECES=one``,
  ``GEO_SHELL_OLD_CLASSES=read``, ``GEO_SHELL_WALL_PLANES=drop`` and ``GEO_SHELL_KEEP=larger`` with
  the footprint on record (``basis.geo.structures.pick`` on the cached USA Structures layer),
* the roof dots the way the shell's step 1 classifies them: class 6 when the survey has it,
  else ``basis.geo.shell.own_roof_points`` (this 2018 survey has no building class).

Each dot carries its height above the ground surface (``own_roof_points``' ``hag``) and its kind:
ground (class 2), not roof (trees, wires, walls), roof (another building's), or this house's roof
(a roof dot inside the drafted roof outline). ``side`` holds what the side view draws: the shell's
eave and ridge heights, and where the walls, the roof's edges and the ridge are across the
picture.

This script only places those points and shapes on the picture, the way the app places a study's
shapes on a top-down view (web/live/property-model.js ``georef``; basis/capture/frame.py): the view
is north up, its centre is the point the camera looks at, and a pixel is
``2 * range * tan(fov / 2) / viewport height`` metres (EVAL_REPORT 98). The points are moved by the
same datum shift the shell uses, so dots and outline share one frame, and that frame is WGS 84,
the picture's.

The house is the Frank Wallace House (see tools/street_measure.py): public ground, and drawn to
scale by the Historic American Buildings Survey, so the roof outline is compared with the printed
roof plan (``check`` in the record; ``evals.measure_truth``).

<capture.png> is one top-down screenshot of the viewer at the address form the capture service
uses (basis/capture/camera.py), signed out, in a headed Chromium: the camera over CAMERA below,
1440 x 1100 CSS px at 3x. The range is twice the capture service's and the field of view half,
which covers the same ground with the roof drawn nearer its ground position. Without it the
picture already in web/assets is kept.
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image

from basis.geo import datum, lidar, shell, structures
from basis.geo.geometry import to_mercator
from evals import measure_eval as me
from evals import measure_truth as mt

HOUSE = "mo1222"
ADDRESS = "601 W Truman Rd, Independence, MO 64050"
VIEW = (1440, 1100)  # the viewport, CSS px
# lat, lon and altitude of the point looked at; camera distance (m); vertical field of view
CAMERA = {"lat": 39.0937933, "lon": -94.4226531, "alt_m": 313.98, "range_m": 330.0, "fov_deg": 17.5}
IMAGERY_DATE = "Aug 2022"  # the viewer's status bar on the capture reads 8/6/2022
CROP = (431, 415, 1009, 685)  # CSS px of the capture: the house and its neighbours' edges
OUT = (980, 458)  # the picture's size on the page (the viewBox the shapes are drawn in)
STORED = (1680, 785)  # the stored picture, for dense screens
A, F = 6378137.0, 1 / 298.257223563  # WGS84
R = 6378137.0  # the spherical Web Mercator radius (basis.geo.geometry)
# The product's settings today (backEnd/basis/config.py): derive's keywords, and the keep rule.
SETTINGS = {"outline": "grid", "pieces": "one", "old_classes": "read", "wall_planes": "drop"}
KEEP = "larger"
# Thinning: one dot per THIN_M square, picked at random (seeded) among the points in it, so the
# page draws a few thousand dots spread as evenly as the survey's own.
THIN_M = 0.6
SEED = 20181
KINDS = ["ground", "not roof", "roof", "this roof"]

ROOT = Path(__file__).resolve().parents[4]
DATA = Path(__file__).resolve().parents[1] / "src" / "data" / "earth.json"
PICTURE = ROOT / "web" / "assets" / "earth-house.webp"


def pixel_size_m() -> float:
    return 2 * CAMERA["range_m"] * math.tan(math.radians(CAMERA["fov_deg"]) / 2) / VIEW[1]


def to_picture(lon, lat):  # type: ignore[no-untyped-def]
    """Points' places in the cropped picture, in OUT pixels (scalars or arrays)."""
    lat0 = math.radians(CAMERA["lat"])
    e2 = F * (2 - F)
    w = math.sqrt(1 - e2 * math.sin(lat0) ** 2)
    m, n = A * (1 - e2) / w**3, A / w  # radii of curvature: along the meridian, across it
    s = pixel_size_m()
    x = VIEW[0] / 2 + np.radians(np.subtract(lon, CAMERA["lon"])) * n * math.cos(lat0) / s
    y = VIEW[1] / 2 - np.radians(np.subtract(lat, CAMERA["lat"])) * m / s
    k = OUT[0] / (CROP[2] - CROP[0])
    return (x - CROP[0]) * k, (y - CROP[1]) * k


def ring_on_picture(ring) -> list[list[float]]:  # type: ignore[no-untyped-def]
    x, y = to_picture(np.array([p[0] for p in ring]), np.array([p[1] for p in ring]))
    return [[round(float(a), 1), round(float(b), 1)] for a, b in zip(x, y, strict=True)]


def min_rectangle(ring) -> tuple[float, float, float]:  # type: ignore[no-untyped-def]
    """The smallest rectangle around a ring: long side, short side (metres), long side's bearing."""
    p = np.asarray(ring, dtype=float)
    best = None
    for i in range(len(p)):
        d = p[(i + 1) % len(p)] - p[i]
        if not d.any():
            continue
        a = math.atan2(d[1], d[0])
        c, s = math.cos(a), math.sin(a)
        u, v = p[:, 0] * c + p[:, 1] * s, -p[:, 0] * s + p[:, 1] * c
        w, h = u.max() - u.min(), v.max() - v.min()
        if best is None or w * h < best[0]:
            best = (w * h, w, h, a)
    assert best is not None
    _, w, h, a = best
    long_, short = max(w, h), min(w, h)
    bearing = (90 - math.degrees(a if w >= h else a + math.pi / 2)) % 180
    return long_, short, bearing


def main() -> int:
    if len(sys.argv) > 2:
        print(__doc__)
        return 2
    data = Path(os.environ.get("BASIS_EVAL_DATA_DIR", "~/basis-eval-data")).expanduser()
    geo = data / "measure_truth" / "geo"
    house = {h.id: h for h in mt.load_all(mt.FIXTURES)}[HOUSE]
    got = me.house_points(geo, HOUSE)
    if got is None:
        print("no cached lidar points for", HOUSE)
        return 1
    points, meta = got
    lon, lat = house.location.lon, house.location.lat
    box = me.mercator_box(meta["box_lonlat"])
    shift = datum.lidar_shift_m(lat, lon)
    features = json.loads((geo / HOUSE / "structures.json").read_text(encoding="utf-8"))
    found = structures.pick(features.get("features") or [], (lon, lat))
    on_record = structures.as_record(found) if found is not None else None
    kept = shell.derive_kept(points, lon, lat, box, on_record, when=KEEP, shift_m=shift, **SETTINGS)
    s = kept.shell
    if s.code is not None or len(s.roof_outline_m) < 3 or len(s.wall_outline_m) < 3:
        print("the shell did not draft this house:", s.code, s.refusals)
        return 1

    # Every point east and north of the pin on its datum, as derive measures them.
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    px, py = cx - shift[0] / k, cy - shift[1] / k
    east, north = (points.x - px) * k, (points.y - py) * k
    west_m, south_m = (box[0] - px) * k, (box[1] - py) * k
    own = shell.own_roof_points(
        east,
        north,
        points.z,
        points.cls,
        points.return_number,
        points.number_of_returns,
        west=west_m,
        south=south_m,
        width=(box[2] - box[0]) * k,
        height=(box[3] - box[1]) * k,
        old_classes=SETTINGS["old_classes"],
    )
    if own is None:
        print("the survey has no ground class")
        return 1
    roof = (points.cls == lidar.BUILDING) if s.classification == "lidar" else own.roof
    ring = np.asarray(s.roof_outline_m, dtype=float)
    this = roof & shell.points_in_ring(np.column_stack([east, north]), ring)
    kind = np.where(points.cls == lidar.GROUND, 0, np.where(this, 3, np.where(roof, 2, 1)))

    # On the picture: the points' WGS 84 places (pin + east/north, as derive's to_lonlat).
    lon_p = np.degrees((cx + east / k) / R)
    lat_p = np.degrees(2 * np.arctan(np.exp((cy + north / k) / R)) - math.pi / 2)
    x, y = to_picture(lon_p, lat_p)
    inside = (x >= 2) & (x <= OUT[0] - 2) & (y >= 2) & (y <= OUT[1] - 2) & (points.cls != 7)

    # Thin to one dot per THIN_M square.
    rng = np.random.default_rng(SEED)
    idx = np.nonzero(inside)[0]
    idx = idx[rng.permutation(idx.size)]
    col = np.floor(east[idx] / THIN_M).astype(np.int64)
    cell = col * 100003 + np.floor(north[idx] / THIN_M).astype(np.int64)
    _, first = np.unique(cell, return_index=True)
    pick = np.sort(idx[first])
    pick = pick[np.lexsort((x[pick], y[pick]))]  # north to south, as the scan is drawn

    hag = own.hag
    rows = [
        [
            round(float(x[i]), 1),
            round(float(y[i]), 1),
            round(max(0.0, float(hag[i])), 1),
            int(kind[i]),
        ]
        for i in pick
    ]

    # The side view, across the picture (east): where the walls and the roof's edges end, and
    # where the ridge is (the middle of this roof's highest 3 % of points), at the shell's heights.
    def across(e: float) -> float:
        return round(float(to_picture(math.degrees((cx + e / k) / R), lat)[0]), 1)

    walls_m = np.asarray(s.wall_outline_m, dtype=float)
    top = this & (hag >= np.quantile(hag[this], 0.97))
    side = {
        "eave_m": round(float(s.eave_main_m), 2),
        "ridge_m": round(float(s.ridge_m), 2),
        "walls_x": [across(walls_m[:, 0].min()), across(walls_m[:, 0].max())],
        "roof_x": [across(ring[:, 0].min()), across(ring[:, 0].max())],
        "ridge_x": across(float(np.median(east[top]))),
        "metres_per_px": round(pixel_size_m() * (CROP[2] - CROP[0]) / OUT[0], 5),
    }

    # The check: the drafted roof outline against the printed roof plan (sheet 4).
    ft = 0.3048
    plan = house.roof.outline if house.roof else []
    long_m, short_m, bearing = min_rectangle(ring)
    t_long, t_short = sorted(mt.extent_ft(plan), reverse=True)
    t_area, t_perim = mt.area_sf(plan), mt.perimeter_ft(plan)
    d_area = shell.ring_area(s.roof_outline_m) / ft**2
    d_perim = shell.ring_perimeter(s.roof_outline_m) / ft
    check = {
        "against": "the Historic American Buildings Survey's roof plan of the house "
        "(sheet 4, printed 61'-0 1/4\" x 31'-11\")",
        "roof_outline": {
            "plan_area_sf": [round(d_area, 1), round(t_area, 1), round(d_area / t_area - 1, 4)],
            "perimeter_ft": [round(d_perim, 1), round(t_perim, 1), round(d_perim / t_perim - 1, 4)],
            "long_side_ft": [
                round(long_m / ft, 1),
                round(t_long, 1),
                round(long_m / ft / t_long - 1, 4),
            ],
            "short_side_ft": [
                round(short_m / ft, 1),
                round(t_short, 1),
                round(short_m / ft / t_short - 1, 4),
            ],
            "columns": ["drafted", "drawings", "difference"],
        },
        "long_side_bearing_deg": round(bearing, 1),
    }

    if len(sys.argv) == 2:
        capture = Image.open(sys.argv[1]).convert("RGB")
        kpx = capture.size[0] / VIEW[0]
        crop = capture.crop(tuple(round(v * kpx) for v in CROP)).resize(STORED, Image.LANCZOS)
        PICTURE.parent.mkdir(parents=True, exist_ok=True)
        crop.save(PICTURE, "WEBP", quality=82, method=6)

    pin = to_picture(lon, lat)
    out = {
        "address": ADDRESS,
        "photo": {
            "src": "../../assets/earth-house.webp",
            "width": OUT[0],
            "height": OUT[1],
            "source": "Google Earth",
            "captured": IMAGERY_DATE,
            "camera": CAMERA,
            "viewport": list(VIEW),
            "pixel_size_m": round(pixel_size_m(), 5),
            "crop": list(CROP),
        },
        "engine": {
            "shell": "basis.geo.shell.derive_kept",
            "settings": {**SETTINGS, "datum": "nad83", "keep": KEEP},
            "datum_shift_m": [round(shift[0], 3), round(shift[1], 3)],
            "kept_to_footprint": kept.note is not None,
            "classification": s.classification,
            "points": f"USGS 3DEP lidar {meta.get('project')}",
            "points_read": int(points.x.size),
            "thin_m": THIN_M,
        },
        "pin": [round(float(pin[0]), 1), round(float(pin[1]), 1)],
        "roof": ring_on_picture(s.roof_outline_lonlat),
        "walls": ring_on_picture(s.wall_outline_lonlat),
        "side": side,
        "dots": {"fields": ["x", "y", "height_m", "kind"], "kinds": KINDS, "rows": rows},
        "check": check,
        "note": "The public laser survey of the house, and the roof outline basis drafts from it.",
    }
    text = json.dumps(out, separators=(",", ":"), ensure_ascii=False)
    DATA.write_text(text + "\n", encoding="utf-8")

    counts = {KINDS[j]: sum(1 for r in rows if r[3] == j) for j in range(4)}
    print(
        f"shift {shift[0]:+.2f} E {shift[1]:+.2f} N m; "
        f"classification {s.classification}; kept {kept.note}"
    )
    print(
        f"dots {len(rows)} of {int(inside.sum())} in the picture: {counts}; {len(text) // 1024} KB"
    )
    ro = check["roof_outline"]
    for key in ("plan_area_sf", "perimeter_ft", "long_side_ft", "short_side_ft"):
        d, t, e = ro[key]
        print(f"roof outline {key:14s} drafted {d:8.1f}  drawings {t:8.1f}  {e:+.1%}")
    print("side", side)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
