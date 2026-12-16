"""The demo page's overhead figure: the public aerial photo of the house, the house's public laser
points on it, and the roof outline the product draws from them.

    cd backEnd && BASIS_ENV=test PYTHONPATH=$PWD BASIS_EVAL_DATA_DIR=~/basis-eval-data \
        uv run --offline python ../web/site/landing/tools/earth_measure.py

writes web/site/landing/src/data/earth.json (what src/earth.js draws) and
web/assets/aerial-house.webp (the photo's crop; kept out of the repository like the other
pictures). Run it from a checkout of the newest main: the shell's code and its settings are the
product's own.

Nothing here measures or draws by hand. The photo is the one the study's public-records gather
stored for this house (the Missouri Spatial Data Information Service's 2023-2024 leaf-off aerial,
15 cm, open with credit; ``gather.json`` ``views``), placed by its own Web Mercator box, as the
app places it. The dots are the house's cached federal lidar points (USGS 3DEP, public domain;
``$BASIS_EVAL_DATA_DIR/measure_truth/geo/mo1222``, read by ``evals.measure_points``), every one
inside the picture. The outlines and the heights are what the gather gets for this house under
today's settings (backEnd/basis/config.py):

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

The house is the Frank Wallace House (see tools/street_measure.py): public ground, and drawn to
scale by the Historic American Buildings Survey, so the roof outline is compared with the printed
roof plan (``check`` in the record; ``evals.measure_truth``).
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
AERIAL = "current-mo-2023-2024-2024"  # the gather's view: MSDIS leaf-off aerial, 15 cm
SPAN_M = (40.0, 26.0)  # the picture's ground width and height (m), centred on the roof
OUT = (980, 637)  # the picture's size on the page (the viewBox the shapes are drawn in)
STORED = (1280, 832)  # the stored picture, for dense screens (the photo is 15 cm, about 2x here)
R = 6378137.0  # the spherical Web Mercator radius (basis.geo.geometry)
# The product's settings today (backEnd/basis/config.py): derive's keywords, and the keep rule.
SETTINGS = {"outline": "grid", "pieces": "one", "old_classes": "read", "wall_planes": "drop"}
KEEP = "larger"
KINDS = ["ground", "not roof", "roof", "this roof"]

ROOT = Path(__file__).resolve().parents[4]
DATA = Path(__file__).resolve().parents[1] / "src" / "data" / "earth.json"
PICTURE = ROOT / "web" / "assets" / "aerial-house.webp"
FRAME: dict[str, float] = {}  # the crop in Web Mercator: x0, y1 (top-left), metres per OUT pixel


def to_picture(lon, lat):  # type: ignore[no-untyped-def]
    """Points' places in the cropped picture, in OUT pixels (scalars or arrays)."""
    mx = R * np.radians(lon)
    my = R * np.log(np.tan(math.pi / 4 + np.radians(lat) / 2))
    return (mx - FRAME["x0"]) / FRAME["mpp"], (FRAME["y1"] - my) / FRAME["mpp"]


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
    if len(sys.argv) > 1:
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

    # The picture: the gather's aerial, cropped SPAN_M around the roof outline's middle.
    gather = json.loads((geo / HOUSE / "gather.json").read_text(encoding="utf-8"))
    view = next(v for v in gather["views"] if v["label"] == AERIAL)
    k = math.cos(math.radians(lat))
    rl = np.asarray(s.roof_outline_lonlat, dtype=float)
    mx = R * np.radians(rl[:, 0])
    my = R * np.log(np.tan(math.pi / 4 + np.radians(rl[:, 1]) / 2))
    mid = ((mx.min() + mx.max()) / 2, (my.min() + my.max()) / 2)
    mpp = SPAN_M[0] / k / OUT[0]  # Web Mercator metres per OUT pixel
    FRAME.update(x0=mid[0] - OUT[0] * mpp / 2, y1=mid[1] + OUT[1] * mpp / 2, mpp=mpp)
    photo = Image.open(geo / HOUSE / view["file"]).convert("RGB")
    bx0, by0, bx1, by1 = view["bbox"]
    sx, sy = photo.size[0] / (bx1 - bx0), photo.size[1] / (by1 - by0)
    x0m, y1m = FRAME["x0"], FRAME["y1"]
    x1m, y0m = x0m + OUT[0] * mpp, y1m - OUT[1] * mpp
    crop = ((x0m - bx0) * sx, (by1 - y1m) * sy, (x1m - bx0) * sx, (by1 - y0m) * sy)
    PICTURE.parent.mkdir(parents=True, exist_ok=True)
    photo.transform(STORED, Image.EXTENT, crop, Image.BICUBIC).save(PICTURE, "WEBP", quality=86, method=6)

    # Every point east and north of the pin on its datum, as derive measures them.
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

    # Every dot inside the picture, north to south, as the scan is drawn.
    pick = np.nonzero(inside)[0]
    pick = pick[np.lexsort((x[pick], y[pick]))]

    hag = own.hag
    rows = [
        [
            round(float(x[i])),
            round(float(y[i])),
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
        "metres_per_px": round(mpp * k, 5),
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

    pin = to_picture(lon, lat)
    out = {
        "address": ADDRESS,
        "photo": {
            "src": "../../assets/aerial-house.webp",
            "width": OUT[0],
            "height": OUT[1],
            "source": "Aerial photo",
            "credit": view["credit"],
            "credit_short": "MSDIS",
            "year": view["year_label"] or str(view["year"]),
            "native_pixel_m": view["native_pixel_m"],
            "ground_m": list(SPAN_M),
        },
        "engine": {
            "shell": "basis.geo.shell.derive_kept",
            "settings": {**SETTINGS, "datum": "nad83", "keep": KEEP},
            "datum_shift_m": [round(shift[0], 3), round(shift[1], 3)],
            "kept_to_footprint": kept.note is not None,
            "classification": s.classification,
            "points": f"USGS 3DEP lidar {meta.get('project')}",
            "points_read": int(points.x.size),
            "points_in_picture": int(inside.sum()),
        },
        "pin": [round(float(pin[0]), 1), round(float(pin[1]), 1)],
        "roof": ring_on_picture(s.roof_outline_lonlat),
        "walls": ring_on_picture(s.wall_outline_lonlat),
        "side": side,
        # What the engineer is shown at the end, straight from the shell (metres; the page shows feet):
        # the sloped roof surface, the gutters (the eaves' length), the main wall height, the wall
        # perimeter and the wall face before windows and doors are taken out.
        "readings": {
            "roof_surface_m2": round(float(s.roof_area_m2), 2),
            "gutters_m": round(float(s.gutter_m), 2),
            "wall_height_m": round(float(s.eave_main_m), 2),
            "wall_perimeter_m": round(float(s.perimeter_m), 2),
            "siding_m2": round(float(s.wall_face_m2), 2),
        },
        "dots": {"fields": ["x", "y", "height_m", "kind"], "kinds": KINDS, "rows": rows},
        "check": check,
        "note": "The public laser survey of the house, and the outline and measurements basis drafts from it.",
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
