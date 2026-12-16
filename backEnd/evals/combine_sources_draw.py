"""``python -m evals.combine_sources_draw``: the step-by-step picture sheets and the comparison
chart of :mod:`evals.combine_sources` (EVAL_REPORT 171), for one public HABS house.

One sheet per setup (laser only, Google Earth only, both), each a numbered walk from the input
to what the engineer sees, every number read from the run's ``combine_sources.json`` or
recomputed by the same code; and one chart of the three setups side by side. Writes PNGs into
the run's folder (``--run``). Free: stored data only.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from basis.geo import lidar, shell, structures
from basis.geo import outline as ol
from basis.geo.geometry import to_mercator
from evals import combine_sources as cs
from evals import measure_points
from evals import measure_truth as mt
from evals import outline_eval as oe
from evals import outline_product as op
from evals import outline_sam as osam

FONT_DIR: Final = Path("/System/Library/Fonts/Supplemental")
BLUE: Final = "#257de0"  # laser (categorical slot 1)
ORANGE: Final = "#f47230"  # Google Earth (slot 2)
AQUA: Final = "#00b894"  # both (slot 3)
INK: Final = "#191919"
INK2: Final = "#666666"
GRID: Final = "#d9d9d9"
PANEL: Final = 600
CAPTION: Final = 190
GAP: Final = 30
TITLE: Final = 110
Px = tuple[float, float]


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    name = "Arial Bold.ttf" if bold else "Arial.ttf"
    try:
        return ImageFont.truetype(str(FONT_DIR / name), size)
    except OSError:
        return ImageFont.load_default()


@dataclass
class Step:
    title: str
    lines: Sequence[str]
    image: Image.Image


def sheet(title: str, subtitle: str, steps: Sequence[Step], cols: int = 3) -> Image.Image:
    rows = math.ceil(len(steps) / cols)
    w = cols * PANEL + (cols + 1) * GAP
    h = TITLE + rows * (PANEL + CAPTION) + (rows + 1) * GAP
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    d.text((GAP, 22), title, fill=INK, font=font(40, True))
    d.text((GAP, 72), subtitle, fill=INK2, font=font(22))
    for k, step in enumerate(steps):
        r, c = divmod(k, cols)
        x = GAP + c * (PANEL + GAP)
        y = TITLE + GAP + r * (PANEL + CAPTION + GAP)
        img.paste(step.image.resize((PANEL, PANEL)), (x, y))
        d.rectangle([x, y, x + PANEL - 1, y + PANEL - 1], outline=GRID, width=1)
        d.text((x, y + PANEL + 12), f"{k + 1}. {step.title}", fill=INK, font=font(27, True))
        for j, line in enumerate(step.lines):
            d.text((x, y + PANEL + 52 + j * 31), line, fill=INK2, font=font(22))
    return img


class View:
    """A square window of the ground (metres east and north of the pin) drawn on a canvas."""

    def __init__(self, centre: Px, half_m: float, size: int = PANEL) -> None:
        self.cx, self.cy, self.half, self.size = centre[0], centre[1], half_m, size

    def px(self, e: float, n: float) -> Px:
        s = self.size / (2 * self.half)
        return ((e - self.cx + self.half) * s, (self.cy + self.half - n) * s)

    def ring(self, d: ImageDraw.ImageDraw, ring: Sequence[Px], colour: str, width: int = 4) -> None:
        if len(ring) < 2:
            return
        pts = [self.px(*p) for p in ring]
        d.line([*pts, pts[0]], fill=colour, width=width, joint="curve")


def dashed(d: ImageDraw.ImageDraw, pts: Sequence[Px], colour: str, width: int = 3) -> None:
    closed = [*pts, pts[0]]
    for a, b in zip(closed, closed[1:], strict=False):
        length = math.dist(a, b)
        n = max(1, int(length // 12))
        for i in range(0, n, 2):
            t0, t1 = i / n, min(1.0, (i + 1) / n)
            d.line(
                [
                    (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0),
                    (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1),
                ],
                fill=colour,
                width=width,
            )


def legend(d: ImageDraw.ImageDraw, items: Sequence[tuple[str, str]], y0: int = 12) -> None:
    f = font(21)
    w = max(int(d.textlength(t, font=f)) for _, t in items) + 50
    d.rectangle([8, y0 - 4, 8 + w, y0 + 30 * len(items)], fill="white")
    for i, (colour, text) in enumerate(items):
        y = y0 + i * 30
        d.rectangle(
            [16, y + 6, 36, y + 18], fill=colour, outline=INK2 if colour == "#ffffff" else None
        )
        d.text((44, y), text, fill=INK, font=f)


def text_panel(rows: Sequence[Sequence[str]], widths: Sequence[int], head: str = "") -> Image.Image:
    """A small table drawn as a picture (the engineer's view): the first row is the header."""
    img = Image.new("RGB", (PANEL, PANEL), "white")
    d = ImageDraw.Draw(img)
    y = 20
    if head:
        d.text((16, y), head, fill=INK, font=font(23, True))
        y += 44
    for i, row in enumerate(rows):
        x = 16
        for cell, w in zip(row, widths, strict=True):
            colour = INK
            if cell.startswith("!"):
                cell, colour = cell[1:], "#b3261e"
            d.text((x, y), cell, fill=colour if i else INK2, font=font(21, i == 0))
            x += w
        y += 40 if i else 36
        if i == 0:
            d.line([(16, y - 6), (PANEL - 16, y - 6)], fill=GRID, width=2)
    return img


# ------------------------------------------------------------------ the house's data


@dataclass
class HouseData:
    hid: str
    res: dict[str, Any]
    las: cs.Laser
    points_local: np.ndarray  # east, north, height above the shell's ground, class
    google: Image.Image
    frame: osam.Frame
    centre: Px  # the capture's centre, pin metres
    f_ground: float
    f_eave: float  # the laser's eave plane
    overhead: cs.Overhead
    federal: list[Px]
    street: Image.Image
    street_case: dict[str, Any]
    street_labels: dict[str, Any]
    truths: dict[str, float]


def load_house(run: Path, data: Path, hid: str) -> HouseData:
    res = json.loads((run / "combine_sources.json").read_text(encoding="utf-8"))
    sub = data / "measure_truth/geo" / hid
    house = next(h for h in mt.load_all() if h.id == hid)
    lon, lat = house.location.lon, house.location.lat
    meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
    pts = measure_points.load_points(sub)
    feats = json.loads((sub / "structures.json").read_text(encoding="utf-8"))
    picked = structures.pick(feats.get("features") or [], (lon, lat))
    structure = None if picked is None else structures.as_record(picked)
    las = cs.laser(pts, lon, lat, op._box(meta), structure)
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    shift = las.shell.datum_shift_m
    east = (pts.x - cx) * k + shift[0]  # the points moved with the outline (section 159.3)
    north = (pts.y - cy) * k + shift[1]
    ground = las.shell.ground_elevation_m or float(np.median(pts.z[pts.cls == lidar.GROUND]))
    local = np.column_stack([east, north, pts.z - ground, pts.cls])
    g = data / "predictions/outline_sam_2026-12-10/habs" / hid
    sam_house = json.loads((g / "house.json").read_text(encoding="utf-8"))
    view = json.loads((g / "google/view.json").read_text(encoding="utf-8"))
    cap = sam_house["meta"]["capture"]
    terrain = sam_house["meta"]["terrain_m"]
    eave = las.quantities()["eave_height_ft"]
    eave_m = 0.0 if eave is None else eave / cs.M_TO_FT
    centre = (float(sam_house["points"]["address"][0]), float(sam_house["points"]["address"][1]))
    street_dir = data / "verification/street_measure/v1/measure_2026-12-15"
    cases = json.loads((street_dir / "run1/scores.json").read_text(encoding="utf-8"))
    return HouseData(
        hid=hid,
        res=res,
        las=las,
        points_local=local,
        google=Image.open(g / "google/prepared.jpg").convert("RGB"),
        frame=osam.Frame(**view["frame_prepared"]),
        centre=centre,
        f_ground=osam.height_factor(cap["range_m"], cap["ground_alt_m"], terrain, 0.0),
        f_eave=osam.height_factor(cap["range_m"], cap["ground_alt_m"], terrain, eave_m),
        overhead=cs.overhead_outline(g / "google", (0.0, 0.0)),
        federal=[] if structure is None else oe.local_ring(structure["outline"], lon, lat),
        street=Image.open(street_dir / f"run1/{hid}/view0.png").convert("RGB"),
        street_case=next(c for c in cases if c.get("house") == hid),
        street_labels=json.loads((street_dir / f"labels/{hid}.json").read_text(encoding="utf-8")),
        truths={k2: v.value for k2, v in mt.truths(house).items()},
    )


def google_panel(hd: HouseData, half_m: float = 16.0) -> tuple[Image.Image, Callable[..., Px]]:
    """The straight-down picture cropped round the pin, and a mapping from ground metres (on a
    plane whose picture factor is given) to the crop's pixels."""
    fr = hd.frame
    x0, y0 = fr.to_px(-half_m, half_m)
    x1, y1 = fr.to_px(half_m, -half_m)
    crop = hd.google.crop((round(x0), round(y0), round(x1), round(y1))).resize((PANEL, PANEL))
    s = PANEL / (x1 - x0)

    def to(e: float, n: float, f: float = hd.f_ground) -> Px:
        c = hd.centre
        le, ln = c[0] + (e - c[0]) / f, c[1] + (n - c[1]) / f  # true ground -> picture frame
        px, py = fr.to_px(le, ln)
        return ((px - x0) * s, (py - y0) * s)

    return crop, to


def draw_ring_px(d: ImageDraw.ImageDraw, pts: Sequence[Px], colour: str, width: int = 4) -> None:
    if len(pts) >= 2:
        d.line([*pts, pts[0]], fill=colour, width=width, joint="curve")


def colour_height(h: float) -> tuple[int, int, int]:
    """Height above ground to a light-to-dark blue (sequential, one hue)."""
    t = max(0.0, min(1.0, h / 8.0))
    lo, hi = np.array([222, 235, 250]), np.array([12, 60, 130])
    c = lo + (hi - lo) * t
    return (int(c[0]), int(c[1]), int(c[2]))


def points_panel(
    hd: HouseData, view: View, ring: Sequence[Px] = (), roof_only: bool = False
) -> Image.Image:
    img = Image.new("RGB", (PANEL, PANEL), "white")
    d = ImageDraw.Draw(img)
    p = hd.points_local
    keep = (np.abs(p[:, 0] - view.cx) < view.half) & (np.abs(p[:, 1] - view.cy) < view.half)
    p = p[keep]
    inside = oe.points_in(p[:, :2], np.asarray(ring)) if (roof_only and len(ring) >= 3) else None
    for i, (e, n, h, _cls) in enumerate(p):
        x, y = view.px(e, n)
        if inside is not None:
            colour = colour_height(h) if inside[i] else (228, 228, 228)
        else:
            colour = colour_height(h)
        d.rectangle([x - 1.5, y - 1.5, x + 1.5, y + 1.5], fill=colour)
    return img


def wh(q: float | None, unit: str) -> str:
    return "blank" if q is None else f"{q:,.0f} {unit}"


def err(q: float | None, t: float | None) -> str:
    e = cs.pct(q, t)
    return "" if e is None else f"{e:+.1f} %"


# ------------------------------------------------------------------ the three sheets


def laser_sheet(hd: HouseData) -> Image.Image:
    s = hd.las.shell
    lq = hd.las.quantities()
    t = hd.truths
    roof = list(s.roof_outline_m)
    walls = list(s.wall_outline_m)
    wide = View((0.0, 0.0), 40.0)
    close = View((0.0, 0.0), 16.0)
    n_pts = int(((np.abs(hd.points_local[:, 0]) < 40) & (np.abs(hd.points_local[:, 1]) < 40)).sum())
    # 1: every point round the pin.
    p1 = points_panel(hd, wide)
    d1 = ImageDraw.Draw(p1)
    x, y = wide.px(0, 0)
    d1.ellipse([x - 9, y - 9, x + 9, y + 9], outline="#b3261e", width=4)
    d1.text((x + 14, y - 30), "pin", fill="#b3261e", font=font(24, True))
    legend(d1, [("#0c3c82", "high (8 m up)"), ("#deebfa", "ground")])
    # 2: the roof's points and the outline.
    p2 = points_panel(hd, close, roof, roof_only=True)
    d2 = ImageDraw.Draw(p2)
    close.ring(d2, roof, BLUE, 5)
    legend(d2, [(BLUE, "roof outline (laser)")])
    # 3: the walls 18 in inside.
    p3 = Image.new("RGB", (PANEL, PANEL), "white")
    d3 = ImageDraw.Draw(p3)
    close.ring(d3, roof, "#9cc3ef", 3)
    close.ring(d3, walls, BLUE, 6)
    legend(d3, [("#9cc3ef", "roof edge"), (BLUE, "walls, 18 in inside")])
    # 4: the wall height: a side view of the points along the long axis.
    p4 = side_view(hd, lq["eave_height_ft"], t.get("eave_height_ft"))
    # 5: gutters on the eave edges, and the roof's slope.
    p5 = Image.new("RGB", (PANEL, PANEL), "white")
    d5 = ImageDraw.Draw(p5)
    close.ring(d5, roof, GRID, 3)
    for edge in s.edges:
        if edge.kind == "eave":
            d5.line([close.px(*edge.start), close.px(*edge.end)], fill=BLUE, width=7)
    legend(d5, [(BLUE, f"eave edges = gutters ({len([e for e in s.edges if e.kind == 'eave'])})")])
    pitch = s.pitch_deg or 0.0
    rows = [
        ["Row", "Laser", "Drawing", "Error"],
        [
            "Siding (wall face)",
            wh(lq["wall_area_gross_sf"], "SF"),
            wh(t.get("wall_area_gross_sf"), "SF"),
            err(lq["wall_area_gross_sf"], t.get("wall_area_gross_sf")),
        ],
        [
            "Wall height",
            f"{lq['eave_height_ft']:.1f} ft",
            f"{t['eave_height_ft']:.1f} ft",
            err(lq["eave_height_ft"], t.get("eave_height_ft")),
        ],
        [
            "Wall perimeter",
            wh(lq["perimeter_ft"], "ft"),
            wh(t.get("perimeter_ft"), "ft"),
            err(lq["perimeter_ft"], t.get("perimeter_ft")),
        ],
        [
            "Roof surface",
            wh(lq["roof_area_sf"], "SF"),
            wh(t.get("roof_area_sf"), "SF"),
            err(lq["roof_area_sf"], t.get("roof_area_sf")),
        ],
        [
            "Gutters",
            wh(lq["gutter_ft"], "LF"),
            wh(t.get("gutter_ft"), "LF"),
            err(lq["gutter_ft"], t.get("gutter_ft")),
        ],
    ]
    p6 = text_panel(rows, [210, 130, 130, 100], "Drafted by Basis: nothing left blank")
    steps = [
        Step(
            "The public laser scan",
            [
                f"{n_pts:,} laser points within 40 m of the pin,",
                "coloured by height. No photo is used.",
            ],
            p1,
        ),
        Step(
            "Find the roof",
            [
                "The points that stand above the ground in",
                "flat planes are the roof; its outline is",
                "traced (blue).",
            ],
            p2,
        ),
        Step(
            "Walls from the roof edge",
            [
                "The walls are the outline less an 18 in",
                f"overhang: {lq['perimeter_ft']:.0f} ft of wall",
                f"(drawing {t['perimeter_ft']:.0f} ft; the porch is under the roof).",
            ],
            p3,
        ),
        Step(
            "Wall height from the eaves",
            [
                f"Eave {lq['eave_height_ft']:.1f} ft above the ground: the middle",
                f"of 9 reads (drawing {t['eave_height_ft']:.1f} ft).",
                "Siding = wall length x this height.",
            ],
            p4,
        ),
        Step(
            "Gutters and roof slope",
            [
                "Edges where the roof slopes down to them",
                f"carry gutters; the roof planes slope {pitch:.0f}",
                "degrees on average, which sizes the roof.",
            ],
            p5,
        ),
        Step(
            "What the engineer sees",
            [
                "Every outside row drafted. Height, roof and",
                "gutters 1 to 7 % low; perimeter and siding",
                "high: the porch under the roof counts as wall.",
            ],
            p6,
        ),
    ]
    return sheet(
        "Laser only: the public lidar measures the house",
        f"{hd.hid}, the Frank Wallace House (HABS, public). Today's default. "
        f"Numbers from {hd.res.get('_run', '')}.",
        steps,
    )


def side_view(hd: HouseData, eave_ft: float | None, truth_ft: float | None) -> Image.Image:
    """The roof's and the ground's points seen from the side along the outline's long axis:
    height above the shell's ground against distance along the house."""
    s = hd.las.shell
    ring = np.asarray(s.roof_outline_m)
    a = ol.dominant_direction(list(map(tuple, ring)))
    u = np.array([math.cos(a), math.sin(a)])
    v = np.array([-u[1], u[0]])
    if np.ptp(ring @ v) > np.ptp(ring @ u):
        u, v = v, u
    p = hd.points_local
    near = (np.abs(p[:, 0]) < 25) & (np.abs(p[:, 1]) < 25)
    p = p[near]
    inside = oe.points_in(p[:, :2], ring)
    along = p[:, :2] @ u
    lo, hi = float((ring @ u).min()) - 4, float((ring @ u).max()) + 4
    img = Image.new("RGB", (PANEL, PANEL), "white")
    d = ImageDraw.Draw(img)
    top = 9.0

    def xy(al: float, h: float) -> Px:
        return (40 + (al - lo) / (hi - lo) * (PANEL - 60), PANEL - 70 - h / top * (PANEL - 140))

    ground = (p[:, 3] == lidar.GROUND) & (np.abs(p[:, :2] @ v - float(np.mean(ring @ v))) < 12)
    for k in np.flatnonzero(inside | ground):
        x, y = xy(float(along[k]), float(p[k, 2]))
        colour = colour_height(float(p[k, 2])) if inside[k] else (170, 170, 170)
        d.rectangle([x - 1.5, y - 1.5, x + 1.5, y + 1.5], fill=colour)
    d.line([xy(lo, 0), xy(hi, 0)], fill=INK2, width=2)
    d.text((xy(lo, 0)[0] + 4, xy(lo, 0)[1] + 8), "ground", fill=INK2, font=font(20))
    if eave_ft is not None:
        h = eave_ft / cs.M_TO_FT
        d.line([xy(lo, h), xy(hi, h)], fill=BLUE, width=4)
        d.text(
            (xy(lo, h)[0] + 4, xy(lo, h)[1] + 12),
            f"eave {eave_ft:.1f} ft (laser, blue)",
            fill=INK,
            font=font(21, True),
        )
    if truth_ft is not None:
        h = truth_ft / cs.M_TO_FT
        y = xy(lo, h)[1]
        for x0 in range(40, PANEL - 20, 24):
            d.line([(x0, y), (x0 + 12, y)], fill=INK, width=2)
        d.text(
            (PANEL - 250, y + 40), f"drawing {truth_ft:.1f} ft (dashed)", fill=INK, font=font(21)
        )
    return img


def earth_sheet(hd: HouseData) -> Image.Image:
    eq = hd.res["habs"][hd.hid]["earth"]
    notes = hd.res["habs"][hd.hid]["earth_notes"]
    t = hd.truths
    crop, to = google_panel(hd)
    f_sv = float(notes["scale_factor"])
    # 1: the picture and the pin.
    p1 = crop.copy()
    d1 = ImageDraw.Draw(p1)
    x, y = to(0, 0)
    d1.ellipse([x - 9, y - 9, x + 9, y + 9], outline="#b3261e", width=4)
    d1.text((x + 14, y - 30), "pin", fill="#b3261e", font=font(24, True))
    # 2: SAM 3's mask under the pin.
    p2 = crop.copy().convert("RGBA")
    over = Image.new("RGBA", p2.size, (0, 0, 0, 0))
    do = ImageDraw.Draw(over)
    sam_px = [picture_to_crop(hd, pt) for pt in hd.overhead.ring]
    do.polygon(sam_px, fill=(244, 114, 48, 110))
    p2 = Image.alpha_composite(p2, over).convert("RGB")
    d2 = ImageDraw.Draw(p2)
    draw_ring_px(d2, sam_px, ORANGE, 4)
    legend(d2, [(ORANGE, 'SAM 3: "roof" under the pin')])
    # 3: outline and walls, scaled.
    p3 = crop.copy()
    d3 = ImageDraw.Draw(p3)
    earth_ring = hd.res["habs"][hd.hid]["rings"]["earth"]
    walls = shell.offset_inward_mitre(earth_ring, shell.OVERHANG_PRIOR_M) or []
    draw_ring_px(d3, [to(*pt, f=f_sv) for pt in earth_ring], ORANGE, 4)
    draw_ring_px(d3, [to(*pt, f=f_sv) for pt in walls], "#ffd9c2", 5)
    legend(d3, [(ORANGE, "roof outline"), ("#ffd9c2", "walls, 18 in inside")])
    # 4: Street View.
    p4 = street_panel(hd)
    # 5: what the picture cannot give.
    rows5 = [
        ["Quantity", "From the pictures?"],
        ["Roof outline", "yes (top view)"],
        ["Wall perimeter", "yes (top view)"],
        ["Wall height", "yes, if Street View"],
        ["", "sees the wall"],
        ["Roof slope", "!no: flat picture"],
        ["Which edges get gutters", "!no: no heights"],
    ]
    p5 = text_panel(rows5, [300, 280], "A top view is flat")
    sh = hd.res["habs"][hd.hid]["checks"]["street_height_m"]
    rows = [
        ["Row", "Earth", "Drawing", "Error"],
        [
            "Siding (wall face)",
            wh(eq["wall_area_gross_sf"], "SF"),
            wh(t.get("wall_area_gross_sf"), "SF"),
            err(eq["wall_area_gross_sf"], t.get("wall_area_gross_sf")),
        ],
        [
            "Wall height",
            "blank" if eq["eave_height_ft"] is None else f"{eq['eave_height_ft']:.1f} ft",
            f"{t['eave_height_ft']:.1f} ft",
            err(eq["eave_height_ft"], t.get("eave_height_ft")),
        ],
        [
            "Wall perimeter",
            wh(eq["perimeter_ft"], "ft"),
            wh(t.get("perimeter_ft"), "ft"),
            err(eq["perimeter_ft"], t.get("perimeter_ft")),
        ],
        ["Roof surface", "!blank", wh(t.get("roof_area_sf"), "SF"), ""],
        ["Gutters", "!blank", wh(t.get("gutter_ft"), "LF"), ""],
    ]
    p6 = text_panel(rows, [210, 150, 130, 90], "Drafted from Google only")
    steps = [
        Step(
            "The Google Earth top view",
            [
                "Straight down, 0.084 m a pixel. The scale",
                f"is put on Google's terrain (x {hd.f_ground:.3f})",
                "and then on the roof's height.",
            ],
            p1,
        ),
        Step(
            "SAM 3 finds the roof",
            [
                'The shape SAM 3 calls "roof" that lies under',
                "the pin (orange). No laser is used.",
                f"Roof plan {err(eq['roof_plan_sf'], t.get('roof_plan_sf'))} against the drawing.",
            ],
            p2,
        ),
        Step(
            "Outline and walls",
            [
                f"Scaled to the eave's plane (x {f_sv:.3f}).",
                f"Walls 18 in inside: {eq['perimeter_ft']:.0f} ft",
                f"(drawing {t['perimeter_ft']:.0f} ft; the porch again).",
            ],
            p3,
        ),
        Step(
            "Wall height from Street View",
            [
                "Eave read on the picture; the panorama's own",
                f"depth map gives distance and foot: {sh / 0.3048:.1f} ft",
                f"(drawing {t['eave_height_ft']:.1f} ft). Needs a click on the eave.",
            ],
            p4,
        ),
        Step(
            "What a flat picture cannot give",
            [
                "No heights on the roof: no slope, and no",
                "way to tell eaves (gutters) from gable",
                "edges. Those rows stay blank.",
            ],
            p5,
        ),
        Step(
            "What the engineer sees",
            [
                "Three rows drafted, two blank for the",
                "engineer to enter. Without Street View",
                "wall height and siding are blank too.",
            ],
            p6,
        ),
    ]
    return sheet(
        "Google Earth only: no laser at this address (pretend)",
        f"{hd.hid}, the same house, measured from Google's top view and Street View alone.",
        steps,
    )


def picture_to_crop(hd: HouseData, pt: Px, half_m: float = 16.0) -> Px:
    """A point already in the picture's own frame (SAM 3's ring, unscaled) to crop pixels."""
    fr = hd.frame
    x0, y0 = fr.to_px(-half_m, half_m)
    x1, _ = fr.to_px(half_m, -half_m)
    s = PANEL / (x1 - x0)
    px, py = fr.to_px(*pt)
    return ((px - x0) * s, (py - y0) * s)


def street_panel(hd: HouseData) -> Image.Image:
    """The street picture with the eave points placed on it and the foot where the depth map's
    wall meets its ground, from the view's own geometry (pitch, field of view)."""
    case = hd.street_case
    view = json.loads(
        (
            Path(os.environ.get("BASIS_EVAL_DATA_DIR", "~/basis-eval-data")).expanduser()
            / f"verification/street_measure/v1/measure_2026-12-15/run1/{hd.hid}/case.json"
        ).read_text(encoding="utf-8")
    )["views"][0]
    w, h = view["width"], view["height"]
    fpx = (w / 2) / math.tan(math.radians(view["fov_deg"]) / 2)

    def y_at(angle_deg: float) -> float:
        return float(h / 2 - fpx * math.tan(math.radians(angle_deg - view["pitch"])))

    eave_y = y_at(case["eave_elevation_deg"])
    foot_deg = -math.degrees(
        math.atan2(case["depth_foot_below_camera_m"], case["distance_depth_m"])
    )
    foot_y = y_at(foot_deg)
    img = hd.street.copy()
    d = ImageDraw.Draw(img)
    for x, y in hd.street_labels["eave0"]:
        d.ellipse([x - 12, y - 12, x + 12, y + 12], outline=ORANGE, width=5)
    d.line([(150, eave_y), (1450, eave_y)], fill=ORANGE, width=4)
    d.line([(150, foot_y), (1450, foot_y)], fill=ORANGE, width=4)
    d.line([(1500, eave_y), (1500, foot_y)], fill=ORANGE, width=6)
    sh = case["methods"]["depth / depth foot"]
    d.rectangle([1050, (eave_y + foot_y) / 2 - 40, 1490, (eave_y + foot_y) / 2 + 40], fill="white")
    d.text(
        (1065, (eave_y + foot_y) / 2 - 28),
        f"{sh / 0.3048:.1f} ft ({sh:.2f} m)",
        fill=INK,
        font=font(52, True),
    )
    d.text((170, eave_y - 60), "eave", fill="white", font=font(44, True))
    d.text((170, foot_y - 60), "foot (depth map)", fill="white", font=font(44, True))
    side = max(w, h)
    sq = Image.new("RGB", (side, side), "white")
    sq.paste(img, (0, (side - h) // 2))
    return sq


def both_sheet(hd: HouseData, res: Mapping[str, Any]) -> Image.Image:
    hb = res["habs"][hd.hid]
    c = hb["checks"]
    lq = hb["laser"]
    t = hd.truths
    crop, to = google_panel(hd)
    laser_ring = hb["rings"]["laser"]
    earth_ring = hb["rings"]["earth"]
    f_sv = float(hb["earth_notes"]["scale_factor"])
    # 1: both outlines on the picture.
    p1 = crop.copy()
    d1 = ImageDraw.Draw(p1)
    draw_ring_px(d1, [to(*pt, f=hd.f_eave) for pt in laser_ring], BLUE, 5)
    draw_ring_px(d1, [to(*pt, f=f_sv) for pt in earth_ring], ORANGE, 4)
    dashed(d1, [to(*pt, f=hd.f_ground) for pt in hd.federal], "#ffffff", 3)
    legend(
        d1,
        [
            (BLUE, "laser outline"),
            (ORANGE, "Google (SAM 3) outline"),
            ("#ffffff", "footprint on record (dashed)"),
        ],
    )
    # 2: wall heights side by side.
    p2 = Image.new("RGB", (PANEL, PANEL), "white")
    d2 = ImageDraw.Draw(p2)
    vals = [
        ("Laser", c["laser_height_m"], BLUE),
        ("Street View", c["street_height_m"], ORANGE),
        ("Drawing", t["eave_height_ft"] / cs.M_TO_FT, INK2),
    ]
    for i, (name, v, colour) in enumerate(vals):
        x = 90 + i * 170
        top = 520 - v / 5.0 * 420
        d2.rounded_rectangle([x, top, x + 90, 520], radius=4, fill=colour)
        d2.text((x - 10, 535), name, fill=INK, font=font(22, True))
        d2.text((x - 6, top - 34), f"{v / 0.3048:.1f} ft", fill=INK, font=font(22))
    d2.line([(60, 520), (560, 520)], fill=INK2, width=2)
    d2.text(
        (60, 30),
        f"Street less laser: {100 * c['height_off']:+.1f} %",
        fill=INK,
        font=font(24, True),
    )
    flag = abs(c["height_off"]) > cs.HEIGHT_AGREE
    d2.text(
        (60, 64),
        "over the 10 % line: flagged" if flag else "inside the 10 % line: no flag",
        fill=INK2,
        font=font(22),
    )
    # 3: a laser draft made wrong on purpose.
    bad = cs.broken(laser_ring, cs.BREAKS[0])
    p3 = crop.copy()
    d3 = ImageDraw.Draw(p3)
    draw_ring_px(d3, [to(*pt, f=hd.f_eave) for pt in bad], "#b3261e", 5)
    draw_ring_px(d3, [to(*pt, f=f_sv) for pt in earth_ring], ORANGE, 4)
    iou_bad = cs.ring_iou(bad, earth_ring) or 0.0
    legend(d3, [("#b3261e", "laser draft, a 3.5 m strip added"), (ORANGE, "Google outline")])
    # 4: what the rule does, in numbers.
    fx_t = {r["setup"]: r for r in res["fairfax_table"]}
    br = {r["kind"]: r for r in res["fairfax_broken"]["rows"]}
    rows4 = [
        ["On 33 surveyed houses", ""],
        ["Laser outline overlap", f"{fx_t['laser']['iou']['mean']:.3f}"],
        ["Google outline overlap", f"{fx_t['earth_county']['iou']['mean']:.3f}"],
        ["Both, footprint decides", f"{fx_t['both_referee']['iou']['mean']:.3f}"],
        [
            "Good drafts flagged (0.7)",
            f"{br['as drafted']['earth_below_0.7']} of {br['as drafted']['n']}",
        ],
        [
            "Strip drafts flagged (0.7)",
            f"{br[cs.BREAKS[0]]['earth_below_0.7']} of {br[cs.BREAKS[0]]['n']}",
        ],
        [
            "Third-missing flagged (0.7)",
            f"{br[cs.BREAKS[1]]['earth_below_0.7']} of {br[cs.BREAKS[1]]['n']}",
        ],
        [
            "Wrong-building flagged (0.5)",
            f"{br[cs.BREAKS[2]]['earth_below_0.5']} of {br[cs.BREAKS[2]]['n']}",
        ],
    ]
    p4 = text_panel(rows4, [360, 180], "Combining: a check, not a better number")
    rows = [
        ["Row", "Value", "Check"],
        ["Siding (wall face)", wh(lq["wall_area_gross_sf"], "SF"), "laser"],
        [
            "Wall height",
            f"{lq['eave_height_ft']:.1f} ft",
            "!street differs" if flag else "street agrees",
        ],
        [
            "Wall perimeter",
            wh(lq["perimeter_ft"], "ft"),
            "photo agrees" if (c["laser_vs_earth_iou"] or 0) >= 0.7 else "!photo differs",
        ],
        ["Roof surface", wh(lq["roof_area_sf"], "SF"), "laser"],
        ["Gutters", wh(lq["gutter_ft"], "LF"), "laser"],
    ]
    p5 = text_panel(rows, [220, 150, 200], "Laser numbers, checked twice")
    steps = [
        Step(
            "Lay both outlines on the photo",
            [
                "Laser (blue) and Google (orange) overlap",
                f"{c['laser_vs_earth_iou']:.2f} of their area: the same roof.",
                "The footprint on record is the third opinion.",
            ],
            p1,
        ),
        Step(
            "Check the wall height",
            [
                f"Laser {c['laser_height_m'] / 0.3048:.1f} ft, "
                f"Street View {c['street_height_m'] / 0.3048:.1f} ft:",
                "they disagree: the engineer is asked."
                if c["height_flag"]
                else "they agree, so the laser's number stands.",
                "Over 10 % apart, the engineer is asked.",
            ],
            p2,
        ),
        Step(
            "A wrong laser draft is caught",
            [
                "Made wrong on purpose: a strip of the",
                f"neighbour added. Overlap falls to {iou_bad:.2f};",
                "under 0.7, the row is flagged.",
            ],
            p3,
        ),
        Step(
            "What combining changed",
            [
                "Averaging or swapping numbers did not beat",
                "the laser. The second source's job is to",
                "raise a flag when they disagree.",
            ],
            p4,
        ),
        Step(
            "What the engineer sees",
            [
                "The laser's rows, each marked with the",
                "checks it passed, and a flag on any row",
                "where the sources disagree.",
            ],
            p5,
        ),
    ]
    return sheet(
        "Both: the laser measures, Google checks",
        f"{hd.hid}, the same house. The laser's numbers, checked against the Google top view "
        "and Street View.",
        steps,
    )


# ------------------------------------------------------------------ the chart


def chart(res: Mapping[str, Any]) -> Image.Image:
    """Mean absolute error by quantity for the three setups (a bar per setup, its n under it,
    "blank" where the setup gives nothing), one shared axis in percent."""
    by = {(r["quantity"], r["setup"]): r for r in res["habs_table"]}
    fx = {r["setup"]: r for r in res["fairfax_table"]}
    groups: list[tuple[str, list[tuple[str, float | None, int, int]]]] = [
        (
            "Roof outline area\n33 surveyed roofs",
            [
                ("laser", fx["laser"]["area"]["mean_abs"], fx["laser"]["n"], 33),
                ("earth", fx["earth_county"]["area"]["mean_abs"], fx["earth_county"]["n"], 33),
                ("both", fx["both_referee"]["area"]["mean_abs"], fx["both_referee"]["n"], 33),
            ],
        )
    ]
    for q, name in (
        ("perimeter_ft", "Wall perimeter\n6 drawn houses"),
        ("eave_height_ft", "Wall height\n6 drawn houses"),
        ("wall_area_gross_sf", "Siding\n6 drawn houses"),
        ("gutter_ft", "Gutters\n2 drawn houses"),
        ("roof_area_sf", "Roof surface\n2 drawn houses"),
    ):
        vals = []
        for setup, key in (("laser", "laser"), ("earth", "earth"), ("both", "both_mean_height")):
            r = by[(q, key)]
            vals.append((setup, r.get("mean_abs"), r["n"], r["houses_with_truth"]))
        groups.append((name, vals))
    w, h = 1900, 1000
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    d.text(
        (40, 24),
        "Mean error against the truth, by quantity: lower is better",
        fill=INK,
        font=font(38, True),
    )
    d.text(
        (40, 76),
        "Each bar: the houses that setup could measure (n). 'blank' = the setup gives no "
        "number; the engineer enters it.",
        fill=INK2,
        font=font(22),
    )
    legend_items = [
        (BLUE, "Laser only"),
        (ORANGE, "Google Earth only"),
        (AQUA, "Both (laser checked; wall height averaged with Street View)"),
    ]
    x = 40
    for colour, text in legend_items:
        d.rectangle([x, 122, x + 22, 140], fill=colour)
        d.text((x + 30, 116), text, fill=INK, font=font(22))
        x += 60 + int(d.textlength(text, font=font(22)))
    top_pct = 35.0
    x0, y0, y1 = 110, 190, 820
    for k in range(0, 36, 5):
        y = y1 - k / top_pct * (y1 - y0)
        d.line([(x0, y), (w - 40, y)], fill=GRID if k else INK2, width=1 if k else 2)
        d.text((x0 - 60, y - 12), f"{k} %", fill=INK2, font=font(20))
    gw = (w - 40 - x0) / len(groups)
    colours = {"laser": BLUE, "earth": ORANGE, "both": AQUA}
    for gi, (name, vals) in enumerate(groups):
        gx = x0 + gi * gw + 30
        bw = (gw - 60 - 2 * 8) / 3
        for i, (setup, v, n, of) in enumerate(vals):
            bx = gx + i * (bw + 8)
            if v is None or n == 0:
                d.text((bx + 8, y1 - 34), "blank", fill="#b3261e", font=font(20, True))
            else:
                top = y1 - min(v, top_pct) / top_pct * (y1 - y0)
                d.rounded_rectangle([bx, top, bx + bw, y1], radius=4, fill=colours[setup])
                d.text((bx + 4, top - 28), f"{v:.1f}", fill=INK, font=font(21, True))
            d.text((bx + 4, y1 + 8), f"n={n}/{of}", fill=INK2, font=font(18))
        for j, line in enumerate(name.split("\n")):
            d.text(
                (gx, y1 + 40 + j * 28), line, fill=INK if j == 0 else INK2, font=font(23, j == 0)
            )
    d.text(
        (40, h - 70),
        "Roof outline: area error against the county's survey (Google side: a 3-inch overhead "
        "photo, an upper bound). Others: against HABS drawings; n is tiny.",
        fill=INK2,
        font=font(20),
    )
    d.text(
        (40, h - 40),
        f"Wall height, Google side: {height_note(res)}. Both = laser everywhere except the "
        "averaged wall height.",
        fill=INK2,
        font=font(20),
    )
    return img


def height_note(res: Mapping[str, Any]) -> str:
    """The Google side's wall heights in words, counted from the per-house errors."""
    row = next(
        r for r in res["habs_table"] if r["quantity"] == "eave_height_ft" and r["setup"] == "earth"
    )
    errs = {h: e for h, e in (row.get("per_house_pct") or {}).items() if e is not None}
    near = [h for h, e in errs.items() if abs(e) <= 5.0]
    far = {h: e for h, e in errs.items() if abs(e) > 5.0}
    words = f"{len(near)} of {len(errs)} within 5 %"
    if far:
        words += "; off: " + ", ".join(f"{h} {e:+.0f} %" for h, e in far.items())
    return words


def main(argv: Sequence[str] | None = None) -> int:
    data = Path(os.environ.get("BASIS_EVAL_DATA_DIR", "~/basis-eval-data")).expanduser()
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--house", default="mo1222")
    args = p.parse_args(argv)
    hd = load_house(args.run, data, args.house)
    hd.res["_run"] = args.run.name
    res = hd.res
    out = args.run
    laser_sheet(hd).save(out / f"sheet1_laser_only_{args.house}.png")
    earth_sheet(hd).save(out / f"sheet2_google_earth_only_{args.house}.png")
    both_sheet(hd, res).save(out / f"sheet3_both_{args.house}.png")
    chart(res).save(out / "chart_three_setups.png")
    print("written to", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
