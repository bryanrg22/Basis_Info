"""``python -m evals.outline_sam``: roof outlines from SAM 3 on aerial pictures, alone and with
the lidar outline, scored against the county's roof outlines (Fairfax) and the measured
drawings (HABS).

Two steps, so the paid one runs once:

``run`` (paid: SAM 3 on Replicate, billed predict seconds; every call a row of the run's
ledger, the run stops before ``--budget-usd`` through the localizer's :class:`Budget`, and at
once if one call costs more than ``--max-call-usd``). For each house and picture it writes
``<out>/<set>/<house>/<view>/``:

* ``sam.json``: one SAM 3 prediction with every prompt of :func:`build_asks` side by side
  (phrases alone; the lidar outline's box grown by each of :data:`MARGINS_M`; the lidar
  outline's inner point; a point that needs no lidar; the phrase "roof" with each box), every
  instance SAM 3 returned as returned (masks as run lengths), the call (seconds, dollars) and
  the wall seconds;
* ``view.json``: the picture's size, the size SAM 3 saw it at, the pixel-to-ground
  :class:`Frame` and where the picture came from; ``prepared.jpg``: the picture as sent.

and per house ``<out>/<set>/<house>/house.json``: what the scoring needs and no prompt used
(the truth, today's lidar outline, the alpha-shape outline, the lidar roof cells, the eave).

``score`` (free, re-runnable): picks one instance per prompt (:func:`pick`), turns its mask into
a ring with production's mask-to-ring code (:func:`basis.vision.site_items.mask_to_ring`, 0.3 m
Douglas-Peucker) and builds the combinations (:func:`candidates_for`): the ring as is; squared
to its own dominant direction (:func:`basis.geo.outline.regularize`); the lidar outlines moved
to best overlap the SAM 3 mask (registration only); the SAM 3 mask AND / OR the lidar roof
cells, traced, as placed and with the cells moved onto the mask; SAM 3 where it answered, else
today's lidar outline. Fairfax candidates are scored as shapes (:func:`evals.outline_eval.
shape_metrics`) as placed and after a leave-one-out global shift per candidate and picture
(:func:`loo_shifts`); HABS candidates on roof plan area, roof perimeter, wall perimeter and long
side against the drawings, with and without the height correction (:func:`height_factor`).

The truth is used by no prompt and no pick. Fairfax's lidar outline comes from the shell run
at a pin inside the county's outline (:mod:`evals.outline_points`: the harness's stand-in for
the engineer's pin), so the prompts that use lidar inherit that pin.

Usage (from ``backEnd/``)::

    uv run python -m evals.outline_sam run --out "$BASIS_EVAL_DATA_DIR/predictions/<dir>" \\
        --budget-usd 1.5
    uv run python -m evals.outline_sam score --raw "$BASIS_EVAL_DATA_DIR/predictions/<dir>" \\
        --out "$BASIS_EVAL_DATA_DIR/predictions/<dir>_score"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import statistics
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.geo import lidar, shell
from basis.geo import outline as ol
from basis.geo.geometry import from_mercator, to_mercator
from basis.vision import site_items as si
from basis.vision.localize import (
    Box,
    Instance,
    LocalizeCall,
    Point,
    VisualPrompt,
    best_box_match,
    under_point,
)
from basis.vision.schemas import ComponentLabel
from evals import measure_truth as mt
from evals import outline_eval as oe
from evals import record

COMPONENT: Final = "outline_sam"
VERSION: Final = "v1"
PHRASES: Final = ("roof", "house", "building", "rooftop")
BOX_PHRASE: Final = "roof"
MARGINS_M: Final = (1.0, 3.0)
# The raster every shift search and every mask combination is made on (m), and how far a shift
# is searched each way (m): the lidar sits about 1 m from the county's outlines (outline_eval).
GRID_M: Final = 0.1
REACH_M: Final = 5.0
# Douglas-Peucker tolerance of a traced mask combination: production's site-item tolerance.
TRACE_TOLERANCE_M: Final = si.TOLERANCE_M
# The smallest roof kept (m2): a garden shed is smaller than a house.
MIN_ROOF_M2: Final = 20.0
# The HABS capture is cut to its middle square (the close view is 900 px tall).
HABS_SIDE_PX: Final = 900
DEFAULT_TERRAIN: Final = "verification/earth_ruler/2026-12-10/e2-out.json"
M_TO_FT: Final = 1 / 0.3048
SQM_TO_SF: Final = M_TO_FT * M_TO_FT

Ring = list[tuple[float, float]]
BoolArray = NDArray[np.bool_]


# ------------------------------------------------------------------ pixels and ground


@dataclass(frozen=True)
class Frame:
    """A north-up picture's pixels (x right, y down; pixel edges at integers) on the ground,
    in metres east and north of the house's pin (``shell.derive``'s frame): east = sx * x +
    ox, north = sy * y + oy (sy is negative)."""

    sx: float
    ox: float
    sy: float
    oy: float

    def to_local(self, x: float, y: float) -> tuple[float, float]:
        return (self.sx * x + self.ox, self.sy * y + self.oy)

    def to_px(self, east: float, north: float) -> tuple[float, float]:
        return ((east - self.ox) / self.sx, (north - self.oy) / self.sy)

    def scaled(self, factor: float) -> Frame:
        """The frame of the same picture resampled so one new pixel is ``factor`` old ones."""
        return Frame(self.sx * factor, self.ox, self.sy * factor, self.oy)

    @property
    def pixel_m(self) -> float:
        return (abs(self.sx) + abs(self.sy)) / 2


def mercator_frame(bbox: Sequence[float], width: int, height: int, lon: float, lat: float) -> Frame:
    """A Web Mercator view's frame (``basis.geo.geometry.pixel_to_lonlat``), in the shell's
    local metres: Mercator metres from the pin times cos(pin latitude)."""
    xmin, ymin, xmax, ymax = bbox
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    return Frame(
        sx=k * (xmax - xmin) / width,
        ox=k * (xmin - cx),
        sy=-k * (ymax - ymin) / height,
        oy=k * (ymax - cy),
    )


def google_frame(
    county: Frame,
    f: float,
    x0: float,
    y0: float,
    template: Sequence[float],
    left: float,
    top: float,
) -> Frame:
    """Google's straight-down capture cut at ``(left, top)``, on the county view through the
    registration (:class:`evals.site_register.Registration`: county pixel = Google pixel x f +
    (x0, y0) + the template's origin)."""
    return Frame(
        sx=county.sx * f,
        ox=county.ox + county.sx * (left * f + x0 + template[0]),
        sy=county.sy * f,
        oy=county.oy + county.sy * (top * f + y0 + template[1]),
    )


def capture_frame(
    view: Mapping[str, Any], left: float, top: float, lon: float, lat: float
) -> Frame:
    """A property capture's top-down view cut at ``(left, top)``: the recorded pixel size on
    the ground from the capture's centre, placed at the centre's position in the pin's frame
    (the two frames differ in scale by under 0.3 % over a house; the quantities are read in
    the capture's own metres)."""
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    mx, my = to_mercator(float(view["lon"]), float(view["lat"]))
    e0, n0 = (mx - cx) * k, (my - cy) * k
    px = float(view["pixel_size_m"])
    return Frame(
        sx=px,
        ox=e0 + (left - view["width"] / 2) * px,
        sy=-px,
        oy=n0 + (view["height"] / 2 - top) * px,
    )


def local_to_lonlat(east: float, north: float, lon: float, lat: float) -> tuple[float, float]:
    """The inverse of :func:`evals.outline_eval.local_ring`'s mapping."""
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    return from_mercator(cx + east / k, cy + north / k)


# ------------------------------------------------------------------ rasters


@dataclass(frozen=True)
class Grid:
    """Square cells in local metres; a mask is indexed ``[i east, j north]``."""

    west: float
    south: float
    cell: float
    nx: int
    ny: int

    @classmethod
    def around(
        cls, rings: Sequence[Sequence[tuple[float, float]]], cell: float, pad: float
    ) -> Grid:
        pts = np.vstack([np.asarray(r, dtype=np.float64) for r in rings if len(r)])
        lo = np.floor((pts.min(axis=0) - pad) / cell) * cell
        hi = pts.max(axis=0) + pad
        nx, ny = (np.ceil((hi - lo) / cell).astype(int) + 1).tolist()
        return cls(float(lo[0]), float(lo[1]), cell, int(nx), int(ny))

    def centres(self) -> NDArray[np.float64]:
        ii, jj = np.meshgrid(np.arange(self.nx), np.arange(self.ny), indexing="ij")
        return np.column_stack(
            [
                (ii.ravel() + 0.5) * self.cell + self.west,
                (jj.ravel() + 0.5) * self.cell + self.south,
            ]
        )


def rasterize(
    ring: Sequence[tuple[float, float]], grid: Grid, de: float = 0.0, dn: float = 0.0
) -> BoolArray:
    """The cells whose centre lies inside the ring moved by ``(de, dn)``."""
    if len(ring) < 3:
        return np.zeros((grid.nx, grid.ny), dtype=bool)
    r = np.asarray(ring, dtype=np.float64) + np.array([de, dn])
    return oe.points_in(grid.centres(), r).reshape(grid.nx, grid.ny)


def trace(mask: BoolArray, grid: Grid, tolerance: float = TRACE_TOLERANCE_M) -> Ring:
    """The largest part of the mask, holes filled, traced along the cell edges and simplified
    (production's tracing, :func:`basis.geo.outline.trace_cells`); empty when nothing is set."""
    part = si.largest_part(mask)
    if not part.any():
        return []
    return ol.trace_cells(
        part, west=grid.west, south=grid.south, cell=grid.cell, tolerance=tolerance
    )


def best_shift(
    fixed: BoolArray, moving: BoolArray, cell: float, reach: float = REACH_M
) -> tuple[float, float, float]:
    """The translation (east, north, in metres, whole cells) that moves ``moving`` to overlap
    ``fixed`` best (highest intersection over union, the smaller shift on a tie), searched to
    ``reach`` each way, and that IoU. Both masks on the same grid."""
    from scipy.signal import fftconvolve

    a = fixed.astype(np.float64)
    b = moving.astype(np.float64)
    na, nb = float(a.sum()), float(b.sum())
    if na == 0 or nb == 0:
        return 0.0, 0.0, 0.0
    inter = fftconvolve(a, b[::-1, ::-1], mode="full")
    inter = np.rint(inter)  # counts: the FFT's rounding noise removed
    nx, ny = b.shape
    si_ = np.arange(inter.shape[0]) - (nx - 1)
    sj = np.arange(inter.shape[1]) - (ny - 1)
    r = int(math.floor(reach / cell))
    keep_i = np.abs(si_) <= r
    keep_j = np.abs(sj) <= r
    sub = inter[np.ix_(keep_i, keep_j)]
    iou = sub / np.maximum(na + nb - sub, 1.0)
    di, dj = np.meshgrid(si_[keep_i], sj[keep_j], indexing="ij")
    score = iou - 1e-9 * (di * di + dj * dj)
    k = np.unravel_index(int(np.argmax(score)), score.shape)
    return float(di[k] * cell), float(dj[k] * cell), float(iou[k])


def ring_shift(
    fixed: Sequence[tuple[float, float]], moving: Sequence[tuple[float, float]]
) -> tuple[float, float, float]:
    """:func:`best_shift` of two rings on a :data:`GRID_M` grid around both."""
    grid = Grid.around([fixed, moving], GRID_M, REACH_M + 2 * GRID_M)
    return best_shift(rasterize(fixed, grid), rasterize(moving, grid), GRID_M)


def inner_point(ring: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """The ring's centroid when it lies inside, else its innermost cell centre."""
    from scipy import ndimage

    c = oe.centroid(ring)
    if oe.points_in(np.asarray([c]), np.asarray(ring, dtype=np.float64))[0]:
        return c
    grid = Grid.around([ring], GRID_M, 2 * GRID_M)
    mask = rasterize(ring, grid)
    dist = ndimage.distance_transform_edt(mask)
    i, j = np.unravel_index(int(np.argmax(dist)), dist.shape)
    return (grid.west + (i + 0.5) * grid.cell, grid.south + (j + 0.5) * grid.cell)


# ------------------------------------------------------------------ the prompts


@dataclass(frozen=True)
class Ask:
    """One prompt of the prediction: an id, what it is, whether it needs the lidar, and the
    visual prompt itself (normalized to the picture SAM 3 saw)."""

    id: str
    mode: str  # phrase, box, point, phrase_box
    lidar: bool
    prompt: VisualPrompt
    name: str


def _box(ring: Sequence[tuple[float, float]], margin: float, frame: Frame, w: int, h: int) -> Box:
    es = [p[0] for p in ring]
    ns = [p[1] for p in ring]
    x1, y1 = frame.to_px(min(es) - margin, max(ns) + margin)
    x2, y2 = frame.to_px(max(es) + margin, min(ns) - margin)
    return Box.from_pixels(x1, y1, x2, y2, w, h)


def _point(east: float, north: float, frame: Frame, w: int, h: int) -> Point | None:
    x, y = frame.to_px(east, north)
    if not (0 <= x <= w and 0 <= y <= h):
        return None
    return Point(x=min(1.0, max(0.0, x / w)), y=min(1.0, max(0.0, y / h)))


def inside_picture(
    ring: Sequence[tuple[float, float]], frame: Frame, width: int, height: int
) -> bool:
    """Whether every corner of the ring lies on the picture (a lidar outline of another
    building, off the picture, gives no prompt)."""
    for e, n in ring:
        x, y = frame.to_px(e, n)
        if not (0 <= x <= width and 0 <= y <= height):
            return False
    return True


def build_asks(
    lidar_ring: Sequence[tuple[float, float]] | None,
    frame: Frame,
    width: int,
    height: int,
    points: Mapping[str, tuple[float, float]],
) -> list[Ask]:
    """Every prompt for one picture (``frame``: the pixels SAM 3 sees, ``width`` x
    ``height``): each phrase of :data:`PHRASES` alone; with a lidar outline, its bounding box
    grown by each of :data:`MARGINS_M` (only when the outline lies on the picture), its inner
    point (:func:`inner_point`), and
    :data:`BOX_PHRASE` with each box; and each named point of ``points`` that needs no lidar
    (a parcel's centre, the capture's address). A point outside the picture is left out."""
    label = ComponentLabel.ROOF
    asks = [
        Ask(f"phrase:{p}", "phrase", False, VisualPrompt(label=label, text=p), f'phrase "{p}"')
        for p in PHRASES
    ]
    if lidar_ring and inside_picture(lidar_ring, frame, width, height):
        for m in MARGINS_M:
            box = _box(lidar_ring, m, frame, width, height)
            asks.append(
                Ask(
                    f"box+{m:g}m",
                    "box",
                    True,
                    VisualPrompt(label=label, boxes=(box,)),
                    f"lidar box +{m:g} m",
                )
            )
        at = _point(*inner_point(lidar_ring), frame, width, height)
        if at is not None:
            asks.append(
                Ask(
                    "point:lidar",
                    "point",
                    True,
                    VisualPrompt(label=label, points=(at,)),
                    "lidar outline's inner point",
                )
            )
        for m in MARGINS_M:
            box = _box(lidar_ring, m, frame, width, height)
            asks.append(
                Ask(
                    f"{BOX_PHRASE}+box+{m:g}m",
                    "phrase_box",
                    True,
                    VisualPrompt(label=label, text=BOX_PHRASE, boxes=(box,)),
                    f'"{BOX_PHRASE}" + lidar box +{m:g} m',
                )
            )
    for name, (e, n) in points.items():
        at = _point(e, n, frame, width, height)
        if at is not None:
            asks.append(
                Ask(
                    f"point:{name}",
                    "point",
                    False,
                    VisualPrompt(label=label, points=(at,)),
                    f"{name} point (no lidar)",
                )
            )
    return asks


def pick(
    ask: Mapping[str, Any], instances: Sequence[Instance], pick_point: Point | None
) -> tuple[int | None, str]:
    """The instance a prompt stands for, and the rule that chose it. A box (alone or with the
    phrase): production's match (box IoU >= 0.5, :func:`basis.vision.localize.best_box_match`),
    else the instance under ``pick_point`` (a box grown by 3 m is often under half the
    roof's box). A point: the instance under it (production's rule). A phrase alone: the
    instance under ``pick_point`` (the lidar outline's inner point; the address where there is
    no lidar). ``None`` when nothing qualifies."""
    if not instances:
        return None, "none returned"
    prompt = ask["prompt"]
    if prompt.get("boxes"):
        box = Box(**prompt["boxes"][0])
        k = best_box_match(instances, box)
        if k is not None:
            return k, "box IoU"
    elif prompt.get("points"):
        k = under_point(instances, Point(**prompt["points"][0]))
        return (k, "under the point") if k is not None else (None, "none under the point")
    if pick_point is None:
        return None, "no pick point"
    k = under_point(instances, pick_point)
    return (k, "under the pick point") if k is not None else (None, "none under the pick point")


# ------------------------------------------------------------------ the houses


@dataclass
class House:
    """What scoring needs about one house (written to ``house.json`` by ``run``)."""

    set: str
    id: str
    lon: float
    lat: float
    today: Ring  # today's lidar outline (shell.derive's roof_outline_m)
    alpha: Ring  # alpha shape 1.5 x spacing, Douglas-Peucker 0.71 m
    cells: Ring  # the lidar roof cells' exact boundary (0.5 m cells)
    eave_m: float | None
    eave_main_m: float | None
    truth: Ring = field(default_factory=list)  # Fairfax: the county's outline
    points: dict[str, tuple[float, float]] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, doc: Mapping[str, Any]) -> House:
        def ring(v: Any) -> Ring:
            return [(float(x), float(y)) for x, y in v or []]

        return cls(
            set=doc["set"],
            id=doc["id"],
            lon=doc["lon"],
            lat=doc["lat"],
            today=ring(doc["today"]),
            alpha=ring(doc["alpha"]),
            cells=ring(doc["cells"]),
            eave_m=doc.get("eave_m"),
            eave_main_m=doc.get("eave_main_m"),
            truth=ring(doc.get("truth")),
            points={k: (float(v[0]), float(v[1])) for k, v in (doc.get("points") or {}).items()},
            meta=dict(doc.get("meta") or {}),
        )


def _cells_ring(b: oe.Building) -> Ring:
    corners = lidar.trace_outline(b.mask)
    return ol.ccw([(b.west_m + i * lidar.CELL_M, b.south_m + j * lidar.CELL_M) for i, j in corners])


def _alpha_of(b: oe.Building) -> Ring:
    cand = next(c for c in oe.CANDIDATES if c.id == "alpha-1.5L")
    return [(float(x), float(y)) for x, y in cand.run(b)]


def fairfax_houses(points_dir: Path, truth_dir: Path) -> tuple[list[House], list[dict[str, Any]]]:
    """The houses :func:`evals.outline_eval.fairfax_cases` scores (same truth, same pin, same
    rebuild), with the lidar cells and the parcel's centre (the fixture has no address point)."""
    from evals import measure_points
    from evals import site_truth as st
    from evals.outline_points import house_outline, interior_point

    cases, left = oe.fairfax_cases(points_dir, truth_dir)
    parcels = {p.id: p for p in st.load_all(truth_dir)}
    out: list[House] = []
    for c in cases:
        parcel = parcels[c.id]
        sub = points_dir / c.id
        found = house_outline(parcel, sub)
        assert found is not None
        lon, lat = interior_point(found[1])
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        x0, y0 = to_mercator(meta["box_lonlat"][0], meta["box_lonlat"][1])
        x1, y1 = to_mercator(meta["box_lonlat"][2], meta["box_lonlat"][3])
        b = oe.rebuild(measure_points.load_points(sub), lon, lat, (x0, y0, x1, y1))
        assert b is not None
        today = [(float(x), float(y)) for x, y in b.shell.roof_outline_m]
        if today != c.rings["grid-0.5"][0]:
            raise RuntimeError(f"{c.id}: the rebuilt outline differs from outline_eval's")
        k = math.cos(math.radians(lat))
        cx, cy = to_mercator(lon, lat)
        px, py = to_mercator(*parcel.centre)
        out.append(
            House(
                set="fairfax",
                id=c.id,
                lon=lon,
                lat=lat,
                today=today,
                alpha=c.rings["alpha-1.5L"][0],
                cells=_cells_ring(b),
                eave_m=b.shell.eave_m,
                eave_main_m=b.shell.eave_main_m,
                truth=c.truth,
                points={"parcel": ((px - cx) * k, (py - cy) * k)},
                meta={"truth_parts": c.meta["truth_parts"], "project": c.meta["project"]},
            )
        )
    return out, left


def roof_perimeter_ft(house: mt.House) -> float | None:
    """The roof outline's perimeter wherever :func:`evals.measure_truth.truths` gives the roof
    plan: the printed roof outline's perimeter, or the wall outline offset outward by the
    overhang (rectilinear: P + 2 n d, n convex less concave corners)."""
    roof = house.roof
    chain = house.plan.chain
    d = None if roof.overhang is None else roof.overhang.ft
    if roof.outline is not None and mt.closure_ft(roof.outline) <= mt.CLOSE_TOLERANCE_FT:
        return mt.perimeter_ft(roof.outline)
    if (
        roof.derive
        and d is not None
        and mt.is_rectilinear(chain)
        and mt.closure_ft(chain) <= mt.CLOSE_TOLERANCE_FT
    ):
        return mt.perimeter_ft(chain) + 2.0 * mt.convex_minus_concave(chain) * d
    return None


def terrain_m(path: Path) -> dict[str, float]:
    """Google's terrain height under each capture's centre: the median over its shots of the
    measure tool's "Elevation estimate" median (``earth_ruler`` E2)."""
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    by: dict[str, list[float]] = {}
    for r in rows:
        m = re.search(r"Median: ([-\d.]+)", r.get("elevation") or "")
        if m:
            by.setdefault(r["job"], []).append(float(m.group(1)))
    return {k: statistics.median(v) for k, v in by.items()}


def capture_close(folder: Path) -> tuple[dict[str, Any], Path] | None:
    """A capture's straight-down close view and its picture, or ``None``."""
    result = folder / "result.json"
    if not result.is_file():
        return None
    got = json.loads(result.read_text(encoding="utf-8"))
    close = next((v for v in got.get("views") or [] if v["label"] == "aerial-close"), None)
    if close is None:
        return None
    png = next(folder.rglob("aerial-close.png"), None)
    return None if png is None else (close, png)


def habs_houses(
    points_dir: Path, truth_dir: Path, captures: Path, terrain: Mapping[str, float]
) -> list[House]:
    """Every HABS house with a straight-down capture; its lidar outline where the shell drafts
    one (``today`` empty otherwise)."""
    from evals import measure_points

    out: list[House] = []
    for house in mt.load_all(truth_dir):
        cap = capture_close(captures / house.id)
        if cap is None:
            continue
        close, png = cap
        lon, lat = house.location.lon, house.location.lat
        today: Ring = []
        alpha: Ring = []
        cells: Ring = []
        eave = eave_main = None
        sub = points_dir / house.id
        why = None
        if (sub / "points.npz").is_file():
            meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
            x0, y0 = to_mercator(meta["box_lonlat"][0], meta["box_lonlat"][1])
            x1, y1 = to_mercator(meta["box_lonlat"][2], meta["box_lonlat"][3])
            b = oe.rebuild(measure_points.load_points(sub), lon, lat, (x0, y0, x1, y1))
            if b is not None:
                today = [(float(x), float(y)) for x, y in b.shell.roof_outline_m]
                alpha = _alpha_of(b)
                cells = _cells_ring(b)
                eave, eave_main = b.shell.eave_m, b.shell.eave_main_m
            else:
                why = "the shell drafted no outline"
        else:
            why = "no cached points"
        truths = {k: v.value for k, v in mt.truths(house).items()}
        roof_per = roof_perimeter_ft(house)
        if roof_per is not None and "roof_plan_sf" in truths:
            truths["roof_perimeter_ft"] = roof_per
        k = math.cos(math.radians(lat))
        cx, cy = to_mercator(lon, lat)
        mx, my = to_mercator(float(close["lon"]), float(close["lat"]))
        out.append(
            House(
                set="habs",
                id=house.id,
                lon=lon,
                lat=lat,
                today=today,
                alpha=alpha,
                cells=cells,
                eave_m=eave,
                eave_main_m=eave_main,
                points={"address": ((mx - cx) * k, (my - cy) * k)},
                meta={
                    "standing": house.standing.status,
                    "truths": truths,
                    "no_lidar": why,
                    "capture": {
                        k2: close.get(k2)
                        for k2 in (
                            "lat",
                            "lon",
                            "width",
                            "height",
                            "pixel_size_m",
                            "range_m",
                            "ground_alt_m",
                            "fov_deg",
                            "imagery_date",
                        )
                    },
                    "png": str(png),
                    "terrain_m": terrain.get(house.id),
                },
            )
        )
    return out


# ------------------------------------------------------------------ the height correction


def height_factor(range_m: float, ground_alt_m: float, terrain: float, eave_m: float) -> float:
    """The factor a length traced at a roof's eave on Google's straight-down view is
    multiplied by to be true on the ground: the recorded pixel size is the scale on the
    plane at ``ground_alt_m``, ``range_m`` below the camera; the camera stands
    D = range + (ground_alt - terrain) above the terrain, and a plane ``eave_m`` above the
    terrain is D - eave from it, where a pixel covers (D - eave) / range of the recorded size
    (a pinhole camera's scale is proportional to distance)."""
    d = range_m + (ground_alt_m - terrain)
    return (d - eave_m) / range_m


# ------------------------------------------------------------------ the paid run


def _instances(found: Sequence[Sequence[Instance]]) -> list[list[dict[str, Any]]]:
    return [[i.model_dump(mode="json") for i in group] for group in found]


@dataclass
class Job:
    """One house on one picture, ready to send."""

    house: House
    view: str
    data: bytes  # the picture as the view gives it
    width: int
    height: int
    frame: Frame  # the view's own pixels
    source: str
    extra: dict[str, Any]


class CallTooDearError(RuntimeError):
    """One SAM 3 call cost more than the run allows per call."""


class _Closable:
    async def aclose(self) -> None:
        return None


@dataclass
class DryLocalizer:
    """No call at all: every prompt returns nothing (``run --dry-run``: the pictures, frames
    and prompts written so the overlays can be checked before paying)."""

    client: Any = field(default_factory=_Closable)

    async def run_prompts(
        self, image: Any, prompts: Sequence[VisualPrompt], *, threshold: float = si.THRESHOLD
    ) -> tuple[list[list[Instance]], LocalizeCall]:
        call = LocalizeCall(
            prompts=tuple(p.name for p in prompts),
            predict_seconds=0.0,
            cost_usd=0.0,
            status="dry-run",
        )
        return [[] for _ in prompts], call


async def send(
    job: Job, localizer: Any, *, threshold: float = si.THRESHOLD
) -> tuple[dict[str, Any], dict[str, Any], Any]:
    """One prediction for the job: ``sam.json``'s and ``view.json``'s documents and the
    prepared picture."""
    from basis.vision.prep import prepare_image

    prepared = await asyncio.to_thread(prepare_image, job.data)
    f = job.width / prepared.width
    frame_p = job.frame.scaled(f)
    lidar_ring = job.house.today or None
    if lidar_ring and not inside_picture(lidar_ring, frame_p, prepared.width, prepared.height):
        lidar_ring = None
    asks = build_asks(lidar_ring, frame_p, prepared.width, prepared.height, job.house.points)
    pick_at = None
    if lidar_ring:
        pick_at = _point(*inner_point(lidar_ring), frame_p, prepared.width, prepared.height)
    elif job.house.points:
        e, n = next(iter(job.house.points.values()))
        pick_at = _point(e, n, frame_p, prepared.width, prepared.height)
    started = time.monotonic()
    found, call = await localizer.run_prompts(
        prepared, [a.prompt for a in asks], threshold=threshold
    )
    wall = time.monotonic() - started
    sam = {
        "asks": [
            {
                "id": a.id,
                "mode": a.mode,
                "lidar": a.lidar,
                "name": a.name,
                "prompt": a.prompt.model_dump(mode="json"),
            }
            for a in asks
        ],
        "pick_point": pick_at.model_dump() if pick_at is not None else None,
        "threshold": threshold,
        "instances": _instances(found),
        "call": call.model_dump(mode="json"),
        "seconds": round(wall, 3),
    }
    view = {
        "set": job.house.set,
        "house": job.house.id,
        "view": job.view,
        "width": job.width,
        "height": job.height,
        "prepared": [prepared.width, prepared.height],
        "frame": asdict(job.frame),
        "frame_prepared": asdict(frame_p),
        "source": job.source,
        **job.extra,
    }
    return sam, view, prepared


def fairfax_jobs(
    houses: Sequence[House], views_dir: Path, captures: Path, views: Sequence[str]
) -> list[Job]:
    """Each Fairfax house on each picture asked for (``google`` where a capture exists),
    through :mod:`evals.site_draft_run`'s view loading (Google's capture registered on the
    county view and cut to its ground)."""
    from evals import site_draft_run as sdr
    from evals import site_truth as st

    parcels = {p.id: p for p in st.load_all(st.FIXTURES)}
    jobs: list[Job] = []
    for h in houses:
        parcel = parcels[h.id]
        county = json.loads((views_dir / h.id / "county.json").read_text(encoding="utf-8"))
        cframe = mercator_frame(county["bbox"], county["width"], county["height"], h.lon, h.lat)
        for name in views:
            if name == "google":
                got = sdr.google_view(parcel, views_dir, captures)
                if got is None:
                    continue
                view, extra = got
                extra.pop("to_px", None)
                reg = extra["registration"]
                left, top = extra["crop"][0], extra["crop"][1]
                frame = google_frame(
                    cframe, reg["f"], reg["x0"], reg["y0"], reg["template_origin"], left, top
                )
            else:
                view, extra = sdr.public_view(parcel, views_dir, name)
                extra.pop("to_px", None)
                meta = json.loads((views_dir / h.id / f"{name}.json").read_text(encoding="utf-8"))
                frame = mercator_frame(meta["bbox"], meta["width"], meta["height"], h.lon, h.lat)
            jobs.append(Job(h, name, view.data, view.width, view.height, frame, view.source, extra))
    return jobs


def habs_jobs(houses: Sequence[House]) -> list[Job]:
    """Each HABS house on its capture's close view, cut to the middle square."""
    import io

    from PIL import Image

    jobs: list[Job] = []
    for h in houses:
        cap = h.meta["capture"]
        w, hh = int(cap["width"]), int(cap["height"])
        side = min(HABS_SIDE_PX, w, hh)
        left, top = (w - side) // 2, (hh - side) // 2
        with Image.open(h.meta["png"]) as im:
            part = im.convert("RGB").crop((left, top, left + side, top + side))
        buf = io.BytesIO()
        part.save(buf, format="PNG")
        frame = capture_frame(cap, left, top, h.lon, h.lat)
        jobs.append(
            Job(
                h,
                "google",
                buf.getvalue(),
                side,
                side,
                frame,
                "Google Earth straight-down view",
                {"crop": [left, top, side, side], "imagery_date": cap.get("imagery_date")},
            )
        )
    return jobs


async def send_jobs(
    jobs: Sequence[Job],
    localizer: Any,
    out: Path,
    ctx: Any,
    rec: record.EvalRun,
    *,
    version: str,
    again: bool = False,
    max_call_usd: float = 0.01,
    max_failures: int | None = None,
) -> tuple[int, str | None]:
    """Send every job not already answered under ``out``, ledger each paid call, and stop at
    the budget (the localizer's :class:`~basis.llm.provider.Budget` raises before a call) or
    after a call that cost more than ``max_call_usd``, or after ``max_failures`` jobs the
    localizer failed (a provider outage). The calls made and why it stopped."""
    from basis.llm.provider import BudgetExceededError
    from basis.vision.localize import LocalizerError
    from evals import site_draft_run as sdr

    budget = ctx.budget
    stopped: str | None = None
    calls = 0
    failures = 0
    try:
        for job in jobs:
            folder = out / job.house.set / job.house.id / job.view
            house_file = out / job.house.set / job.house.id / "house.json"
            house_file.parent.mkdir(parents=True, exist_ok=True)
            house_file.write_text(json.dumps(job.house.to_json()) + "\n", encoding="utf-8")
            if (folder / "sam.json").is_file() and not again:
                continue
            what = f"{job.house.set}/{job.house.id}/{job.view}"
            try:
                sam, view, prepared = await send(job, localizer)
            except LocalizerError as exc:
                rec.case(what, "test_error", detail={"error": str(exc)})
                print(json.dumps({"job": what, "error": str(exc)}), flush=True)
                failures += 1
                if max_failures is not None and failures >= max_failures:
                    stopped = f"{failures} jobs failed at the localizer; last: {exc}"
                    break
                continue
            call = LocalizeCall(**sam["call"])
            if call.status != "dry-run":
                await sdr.ledger_sam(ctx, call, version, what)
                calls += 1
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "prepared.jpg").write_bytes(prepared.jpeg)
            (folder / "sam.json").write_text(json.dumps(sam) + "\n", encoding="utf-8")
            (folder / "view.json").write_text(json.dumps(view, indent=1) + "\n", encoding="utf-8")
            rec.case(what, "passed", detail={"prompts": len(sam["asks"])})
            print(
                json.dumps(
                    {
                        "job": what,
                        "prompts": len(sam["asks"]),
                        "returned": [len(g) for g in sam["instances"]],
                        "cost_usd": call.cost_usd,
                        "predict_s": call.predict_seconds,
                        "wall_s": sam["seconds"],
                        "spent_usd": round(budget.spent_usd, 6) if budget else None,
                    }
                ),
                flush=True,
            )
            if call.cost_usd > max_call_usd:
                raise CallTooDearError(
                    f"{what} cost ${call.cost_usd:.4f}, over ${max_call_usd} a call"
                )
    except BudgetExceededError as exc:
        stopped = f"budget: {exc}"
    except CallTooDearError as exc:
        stopped = f"call too dear: {exc}"
    return calls, stopped


async def run_paid(args: argparse.Namespace, localizer: Any = None) -> int:
    from basis.config import load_settings
    from basis.llm.call import CallContext
    from basis.llm.provider import Budget
    from basis.vision.localize import build_replicate_localizer
    from evals import site_truth as st

    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    budget = Budget(remaining_usd=args.budget_usd)
    if localizer is None and args.dry_run:
        localizer = DryLocalizer()
    if localizer is None:
        settings = load_settings(args.env_file)
        secret = settings.replicate_api_token
        token = secret.get_secret_value() if secret else ""
        if not token:
            print("REPLICATE_API_TOKEN is not set", file=sys.stderr)
            rec.finish(None, status=record.STATUS_FAILED, exit_code=2, error="no token")
            return 2
        localizer = build_replicate_localizer(token, args.version, concurrency=1, budget=budget)
    ctx = CallContext(
        study_id=uuid.uuid4(),
        run_id=None,
        activity="evals.outline_sam",
        budget=budget,
        recorder=rec.recorder,
    )
    wanted = set(args.only.split(",")) if args.only else None
    sets = args.sets.split(",")
    jobs: list[Job] = []
    if "fairfax" in sets:
        for p in sorted(st.FIXTURES.glob("*.json")):
            rec.dataset(p, name=f"site_truth/{p.stem}")
        rec.input("fairfax_points", args.fairfax)
        houses, left = await asyncio.to_thread(fairfax_houses, args.fairfax, st.FIXTURES)
        rec.note(fairfax_left_out=left)
        houses = [h for h in houses if wanted is None or h.id in wanted]
        jobs += await asyncio.to_thread(
            fairfax_jobs, houses, args.views_dir, args.captures, args.views.split(",")
        )
    if "habs" in sets:
        for p in sorted(mt.FIXTURES.glob("*.json")):
            rec.dataset(p, name=f"measure_truth/{p.stem}")
        rec.input("habs_points", args.habs)
        terrain = terrain_m(args.terrain)
        hh = await asyncio.to_thread(habs_houses, args.habs, mt.FIXTURES, args.captures, terrain)
        hh = [h for h in hh if wanted is None or h.id in wanted]
        jobs += await asyncio.to_thread(habs_jobs, hh)
    print(json.dumps({"jobs": len(jobs)}), flush=True)
    try:
        calls, stopped = await send_jobs(
            jobs,
            localizer,
            args.out,
            ctx,
            rec,
            version=args.version,
            again=args.again,
            max_call_usd=args.max_call_usd,
            max_failures=args.max_failures,
        )
    finally:
        await localizer.client.aclose()
    if stopped:
        print(json.dumps({"stopped": stopped}), flush=True)
    rec.finish(
        {
            "spent_usd": round(budget.spent_usd, 6),
            "calls": calls,
            "jobs": len(jobs),
            "stopped": stopped,
            "budget_usd": args.budget_usd,
        }
    )
    return 0 if stopped is None else 3


# ------------------------------------------------------------------ scoring: the rings


@dataclass
class Answer:
    """One prompt's picked instance on one picture, as rings in local metres."""

    ask: dict[str, Any]
    index: int | None
    rule: str
    returned: int
    ring: Ring  # production's mask-to-ring (0.3 m), in local metres
    exact: Ring  # the mask's pixel-edge outline, unsimplified
    touches_edge: bool = False


def answers(sam: Mapping[str, Any], view: Mapping[str, Any]) -> list[Answer]:
    """Every prompt's pick (:func:`pick`) turned into rings: the mask's largest part, traced
    and simplified at production's 0.3 m on the ground (:func:`basis.vision.site_items.
    mask_to_ring`), in the pin's metres. A mask under :data:`MIN_ROOF_M2` is no answer."""
    frame = Frame(**view["frame_prepared"])
    pick_at = Point(**sam["pick_point"]) if sam.get("pick_point") else None
    out: list[Answer] = []
    for ask, group in zip(sam["asks"], sam["instances"], strict=True):
        inst = [Instance.model_validate(i) for i in group]
        k, rule = pick(ask, inst, pick_at)
        ans = Answer(ask, k, rule, len(inst), [], [])
        rle = inst[k].mask if k is not None else None
        if rle is not None:
            mask = rle.decode().astype(bool)
            area = float(si.largest_part(mask).sum()) * frame.pixel_m**2
            if area >= MIN_ROOF_M2:
                ring_px = si.mask_to_ring(mask, si.TOLERANCE_M / frame.pixel_m)
                exact_px = si.mask_to_ring(mask, 0.0)
                ans.ring = ol.ccw([frame.to_local(x, y) for x, y in ring_px])
                ans.exact = ol.ccw([frame.to_local(x, y) for x, y in exact_px])
                ans.touches_edge = si.touches_edge(mask)
            else:
                ans.rule += f"; under {MIN_ROOF_M2:g} m2"
                ans.index = None
        out.append(ans)
    return out


CandidateRings = dict[str, Ring | None]


def candidates_for(house: House, got: Sequence[Answer]) -> tuple[CandidateRings, dict[str, Any]]:
    """Every candidate ring for one house on one picture (module docstring), and per prompt
    the registration shifts found (lidar onto SAM 3)."""
    rings: CandidateRings = {"lidar:today": house.today or None, "lidar:alpha": house.alpha or None}
    info: dict[str, Any] = {}
    for a in got:
        aid = a.ask["id"]
        if not a.ring:
            for suffix in ("", "+sq", "@today", "@alpha", "&cells", "|cells", "&cells@", "|cells@"):
                rings[aid + suffix] = None
            rings[aid + "/else-today"] = house.today or None
            continue
        rings[aid] = a.ring
        sq = ol.regularize(a.ring, ol.dominant_direction(a.ring))
        rings[aid + "+sq"] = sq or None
        rings[aid + "/else-today"] = a.ring
        if not house.today:
            for suffix in ("@today", "@alpha", "&cells", "|cells", "&cells@", "|cells@"):
                rings[aid + suffix] = None
            continue
        grid = Grid.around([a.exact, house.today, house.alpha, house.cells], GRID_M, REACH_M + 0.5)
        sam_m = rasterize(a.exact, grid)
        de, dn, iou_t = best_shift(sam_m, rasterize(house.today, grid), GRID_M)
        rings[aid + "@today"] = oe.shifted(house.today, de, dn)
        ae, an, iou_a = (
            best_shift(sam_m, rasterize(house.alpha, grid), GRID_M) if house.alpha else (0, 0, 0)
        )
        rings[aid + "@alpha"] = oe.shifted(house.alpha, ae, an) if house.alpha else None
        cells = rasterize(house.cells, grid)
        moved = rasterize(house.cells, grid, de, dn)
        rings[aid + "&cells"] = trace(sam_m & cells, grid) or None
        rings[aid + "|cells"] = trace(sam_m | cells, grid) or None
        rings[aid + "&cells@"] = trace(sam_m & moved, grid) or None
        rings[aid + "|cells@"] = trace(sam_m | moved, grid) or None
        info[aid] = {"today_shift": [de, dn, iou_t], "alpha_shift": [ae, an, iou_a]}
    return rings, info


def candidate_name(cid: str, ask_names: Mapping[str, str]) -> str:
    """A plain name for a candidate id."""
    if cid == "lidar:today":
        return "Today's lidar outline (0.5 m cells)"
    if cid == "lidar:alpha":
        return "Lidar alpha shape 1.5L (best lidar-only)"
    for suffix, words in (
        ("+sq", "{a}, squared"),
        ("@today", "today's lidar outline moved onto SAM 3 ({a})"),
        ("@alpha", "alpha-1.5L moved onto SAM 3 ({a})"),
        ("&cells@", "SAM 3 ({a}) AND lidar cells moved onto it"),
        ("|cells@", "SAM 3 ({a}) OR lidar cells moved onto it"),
        ("&cells", "SAM 3 ({a}) AND lidar cells as placed"),
        ("|cells", "SAM 3 ({a}) OR lidar cells as placed"),
        ("/else-today", "SAM 3 ({a}), else today's lidar"),
    ):
        if cid.endswith(suffix):
            base = cid[: -len(suffix)]
            return words.format(a=ask_names.get(base, base))
    return f"SAM 3, {ask_names.get(cid, cid)}"


# ------------------------------------------------------------------ scoring: Fairfax


@dataclass
class Scored:
    """One picture source's houses: per house the candidates' rings and scores."""

    view: str
    houses: list[str] = field(default_factory=list)
    rings: dict[str, CandidateRings] = field(default_factory=dict)
    placed: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)
    to_truth: dict[str, dict[str, tuple[float, float, float]]] = field(default_factory=dict)
    shifted: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)
    loo: dict[str, dict[str, tuple[float, float]]] = field(default_factory=dict)
    answers: dict[str, list[Answer]] = field(default_factory=dict)
    info: dict[str, dict[str, Any]] = field(default_factory=dict)
    calls: dict[str, dict[str, Any]] = field(default_factory=dict)


def loo_shifts(per_house: Mapping[str, tuple[float, float]]) -> dict[str, tuple[float, float]]:
    """Each house's shift: the median (east and north apart) of the other houses' best-fit
    shifts; nothing for a house that is the only one."""
    out: dict[str, tuple[float, float]] = {}
    for h in per_house:
        others = [v for k, v in per_house.items() if k != h]
        if others:
            out[h] = (
                statistics.median(v[0] for v in others),
                statistics.median(v[1] for v in others),
            )
    return out


def score_view(
    view: str, houses: Mapping[str, House], raw: Path, ask_names: dict[str, str]
) -> Scored:
    """Every Fairfax house on one picture source: rings, scores as placed, each candidate's
    best-fit shift to the truth, and the scores after the leave-one-out shift."""
    s = Scored(view)
    for hid, house in houses.items():
        folder = raw / "fairfax" / hid / view
        if not (folder / "sam.json").is_file():
            continue
        sam = json.loads((folder / "sam.json").read_text(encoding="utf-8"))
        meta = json.loads((folder / "view.json").read_text(encoding="utf-8"))
        got = answers(sam, meta)
        for a in got:
            ask_names[a.ask["id"]] = a.ask["name"]
        rings, info = candidates_for(house, got)
        s.houses.append(hid)
        s.rings[hid] = rings
        s.answers[hid] = got
        s.info[hid] = info
        s.calls[hid] = {**sam["call"], "wall_s": sam["seconds"]}
        s.placed[hid] = {}
        s.to_truth[hid] = {}
        for cid, ring in rings.items():
            if ring is None or len(ring) < 3:
                continue
            s.placed[hid][cid] = oe.shape_metrics(ring, house.truth)
            s.to_truth[hid][cid] = ring_shift(house.truth, ring)
    cids = sorted({c for h in s.placed.values() for c in h})
    for cid in cids:
        per = {h: s.to_truth[h][cid][:2] for h in s.houses if cid in s.to_truth[h]}
        for h, (de, dn) in loo_shifts(per).items():
            s.loo.setdefault(h, {})[cid] = (de, dn)
            ring = s.rings[h][cid]
            assert ring is not None
            s.shifted.setdefault(h, {})[cid] = oe.shape_metrics(
                oe.shifted(ring, de, dn), houses[h].truth
            )
    return s


def summarize(
    s: Scored, scores: Mapping[str, Mapping[str, Mapping[str, float]]], ask_names: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Per candidate on the houses it answered: the table's columns and the paired
    differences against today's lidar outline and the alpha shape on the same houses."""
    cids = sorted({c for h in scores.values() for c in h}, key=_order)
    rows = []
    asked = len(s.houses)
    for cid in cids:
        hs = [h for h in s.houses if cid in scores.get(h, {})]
        if not hs:
            continue
        v = [scores[h][cid] for h in hs]
        iou_v = [x["iou"] for x in v]
        row: dict[str, Any] = {
            "candidate": cid,
            "name": candidate_name(cid, ask_names),
            "asked": asked,
            "answered": len(hs),
            "iou_mean": statistics.fmean(iou_v),
            "iou_median": statistics.median(iou_v),
            "iou_worst": min(iou_v),
            "iou_worst_id": hs[int(np.argmin(iou_v))],
            "dist_mean_m": statistics.fmean(x["dist_mean_m"] for x in v),
            "dist_p95_m": statistics.fmean(x["dist_p95_m"] for x in v),
            "area_signed_pct": statistics.fmean(x["area_pct"] for x in v),
            "area_abs_pct": statistics.fmean(abs(x["area_pct"]) for x in v),
            "perimeter_signed_pct": statistics.fmean(x["perimeter_pct"] for x in v),
            "perimeter_abs_pct": statistics.fmean(abs(x["perimeter_pct"]) for x in v),
            "corner_ratio_mean": statistics.fmean(x["corner_ratio"] for x in v),
            "centroid_east_median_m": statistics.median(x["centroid_east_m"] for x in v),
            "centroid_north_median_m": statistics.median(x["centroid_north_m"] for x in v),
        }
        for base in ("lidar:today", "lidar:alpha"):
            if cid == base:
                continue
            both = [h for h in hs if base in scores.get(h, {})]
            if len(both) < 2:
                continue
            a = [scores[h][base] for h in both]
            b = [scores[h][cid] for h in both]
            row[f"vs_{base}"] = {
                "iou": oe.paired([x["iou"] for x in a], [x["iou"] for x in b]),
                "dist_mean_m": oe.paired(
                    [x["dist_mean_m"] for x in a], [x["dist_mean_m"] for x in b]
                ),
                "area_abs_pct": oe.paired(
                    [abs(x["area_pct"]) for x in a], [abs(x["area_pct"]) for x in b]
                ),
            }
        rows.append(row)
    return rows


def _order(cid: str) -> tuple[int, str]:
    if cid.startswith("lidar:"):
        return (0, cid)
    return (1, cid)


def offsets(s: Scored, houses: Mapping[str, House], ask_ids: Sequence[str]) -> list[dict[str, Any]]:
    """Per prompt: the median position (east, north) of the SAM 3 ring relative to the truth
    and to today's lidar outline (each the best-overlap shift, :func:`ring_shift`), and the
    median of today's lidar outline relative to the truth on the same houses."""
    rows = []
    for aid in ask_ids:
        rel_t, rel_l, lid_t = [], [], []
        for h in s.houses:
            ring = s.rings[h].get(aid)
            if not ring:
                continue
            house = houses[h]
            t = ring_shift(ring, house.truth)
            rel_t.append(t)
            if house.today:
                rel_l.append(ring_shift(ring, house.today))
                lid_t.append(ring_shift(house.today, house.truth))
        if not rel_t:
            continue
        rows.append(
            {
                "ask": aid,
                "n": len(rel_t),
                "sam_vs_truth_m": [
                    statistics.median(-x[0] for x in rel_t),
                    statistics.median(-x[1] for x in rel_t),
                ],
                "sam_vs_today_m": [
                    statistics.median(-x[0] for x in rel_l),
                    statistics.median(-x[1] for x in rel_l),
                ]
                if rel_l
                else None,
                "today_vs_truth_m": [
                    statistics.median(-x[0] for x in lid_t),
                    statistics.median(-x[1] for x in lid_t),
                ]
                if lid_t
                else None,
            }
        )
    return rows


def costs(calls: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    if not calls:
        return {}
    c = list(calls.values())
    return {
        "calls": len(c),
        "cost_usd": sum(float(x["cost_usd"]) for x in c),
        "usd_per_house": statistics.fmean(float(x["cost_usd"]) for x in c),
        "billed_s_per_house": statistics.fmean(float(x["predict_seconds"]) for x in c),
        "wall_s_per_house": statistics.fmean(float(x["wall_s"]) for x in c),
    }


def pick_stats(s: Scored) -> list[dict[str, Any]]:
    """Per prompt: houses asked, answered, instances returned (mean, max) and the pick rules
    used."""
    by: dict[str, list[Answer]] = {}
    for got in s.answers.values():
        for a in got:
            by.setdefault(a.ask["id"], []).append(a)
    rows = []
    for aid, got in sorted(by.items()):
        rules: dict[str, int] = {}
        for a in got:
            rules[a.rule] = rules.get(a.rule, 0) + 1
        rows.append(
            {
                "ask": aid,
                "asked": len(got),
                "answered": sum(1 for a in got if a.ring),
                "returned_mean": statistics.fmean(a.returned for a in got),
                "returned_max": max(a.returned for a in got),
                "at_edge": sum(1 for a in got if a.touches_edge),
                "rules": rules,
            }
        )
    return rows


def edge_offsets(raw: Path, houses: Mapping[str, House], view: str) -> dict[str, Any]:
    """Where each picture's strongest edge lies against the county outline
    (:func:`evals.site_register.edge_offset_px`, metres, positive outward): the truth's fit to
    the picture itself (EVAL_REPORT 106.1's check, on roofs)."""
    from PIL import Image, ImageDraw

    from evals import site_register as sr

    vals = []
    for hid, house in houses.items():
        folder = raw / "fairfax" / hid / view
        if not (folder / "prepared.jpg").is_file():
            continue
        meta = json.loads((folder / "view.json").read_text(encoding="utf-8"))
        frame = Frame(**meta["frame_prepared"])
        with Image.open(folder / "prepared.jpg") as im:
            grey = np.asarray(im.convert("L"), dtype=np.float64)
            size = im.size
        img = Image.new("L", size, 0)
        ImageDraw.Draw(img).polygon([frame.to_px(e, n) for e, n in house.truth], fill=1)
        mask = np.asarray(img, dtype=bool)
        reach = max(3, round(2.5 / frame.pixel_m))
        vals.append(sr.edge_offset_px(grey, mask, reach_px=reach) * frame.pixel_m)
    if not vals:
        return {}
    return {
        "n": len(vals),
        "median_m": statistics.median(vals),
        "median_abs_m": statistics.median(abs(v) for v in vals),
        "within_0_25_m": sum(1 for v in vals if abs(v) <= 0.25),
    }


# ------------------------------------------------------------------ scoring: HABS


def quantities(ring: Sequence[tuple[float, float]], factor: float = 1.0) -> dict[str, float | None]:
    """The drawn quantities of a roof ring scaled by ``factor`` (about any point: lengths
    scale by it, areas by its square): roof plan area and perimeter; the walls (the ring
    offset inward by the shell's overhang prior, production's mitre then raster offset) and
    their perimeter and long side (:func:`evals.outline_eval.downstream`'s walls)."""
    roof = [(x * factor, y * factor) for x, y in ring]
    walls = shell.offset_inward_mitre(roof, shell.OVERHANG_PRIOR_M) or shell.offset_inward_raster(
        roof, shell.OVERHANG_PRIOR_M
    )
    return {
        "roof_plan_sf": ol.signed_area(ol.ccw(roof)) * SQM_TO_SF,
        "roof_perimeter_ft": shell.ring_perimeter(roof) * M_TO_FT,
        "perimeter_ft": shell.ring_perimeter(walls) * M_TO_FT if walls is not None else None,
        "long_side_ft": shell.long_side(walls) * M_TO_FT if walls is not None else None,
    }


HABS_QUANTITIES: Final = ("roof_plan_sf", "roof_perimeter_ft", "perimeter_ft", "long_side_ft")
HABS_ASKS: Final = (
    "box+1m",
    "box+3m",
    "point:lidar",
    "point:address",
    "phrase:roof",
    "roof+box+1m",
)


def habs_rows(
    raw: Path, ask_names: dict[str, str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Per house and candidate, each quantity's signed % error against the drawings,
    uncorrected and height-corrected (SAM 3 rings only: the lidar is measured on the ground),
    and per house what the correction used."""
    rows: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    for hf in sorted((raw / "habs").glob("*/house.json")):
        house = House.from_json(json.loads(hf.read_text(encoding="utf-8")))
        folder = hf.parent / "google"
        if not (folder / "sam.json").is_file():
            continue
        sam = json.loads((folder / "sam.json").read_text(encoding="utf-8"))
        view = json.loads((folder / "view.json").read_text(encoding="utf-8"))
        got = {a.ask["id"]: a for a in answers(sam, view)}
        for a in got.values():
            ask_names[a.ask["id"]] = a.ask["name"]
        cap = house.meta["capture"]
        terrain = house.meta.get("terrain_m")
        # The eave edges' height (the main eave, by length: the 4.09 m the earth_ruler R check
        # used on mo1222), else the roof points' 5th percentile.
        eave = house.eave_main_m if house.eave_main_m is not None else house.eave_m
        factor: float | None = None
        why = None
        if terrain is None:
            why = "no terrain reading for this capture"
        elif eave is None:
            why = "no lidar eave height"
        else:
            factor = height_factor(cap["range_m"], cap["ground_alt_m"], terrain, eave)
        notes.append(
            {
                "house": house.id,
                "standing": house.meta.get("standing"),
                "eave_used_m": eave,
                "eave_main_m": house.eave_main_m,
                "terrain_m": terrain,
                "ground_alt_m": cap["ground_alt_m"],
                "range_m": cap["range_m"],
                "factor": factor,
                "uncorrected_because": why,
                "no_lidar": house.meta.get("no_lidar"),
                "imagery_date": cap.get("imagery_date"),
                "cost_usd": sam["call"]["cost_usd"],
                "predict_s": sam["call"]["predict_seconds"],
                "wall_s": sam["seconds"],
                "answered": {k: bool(v.ring) for k, v in got.items()},
            }
        )
        cands: dict[str, tuple[Ring, bool]] = {}
        if house.today:
            cands["lidar:today"] = (house.today, False)
        if house.alpha:
            cands["lidar:alpha"] = (house.alpha, False)
        for aid in HABS_ASKS:
            hit = got.get(aid)
            if hit is None or not hit.ring:
                continue
            cands[aid] = (hit.ring, True)
            sq = ol.regularize(hit.ring, ol.dominant_direction(hit.ring))
            if sq:
                cands[aid + "+sq"] = (sq, True)
        truths = house.meta["truths"]
        for cid, (ring, is_sam) in cands.items():
            for corrected in (False, True):
                if corrected and not is_sam:
                    continue
                f = factor if corrected else 1.0
                if f is None:
                    continue
                q = quantities(ring, f)
                for key in HABS_QUANTITIES:
                    t = truths.get(key)
                    got_v = q.get(key)
                    if t is None or got_v is None:
                        continue
                    rows.append(
                        {
                            "house": house.id,
                            "standing": house.meta.get("standing"),
                            "candidate": cid,
                            "corrected": corrected,
                            "quantity": key,
                            "truth": t,
                            "value": got_v,
                            "pct": (got_v - t) / t * 100.0,
                        }
                    )
    return rows, notes


def habs_summary(
    rows: Sequence[Mapping[str, Any]], *, unchanged_only: bool
) -> list[dict[str, Any]]:
    keep = [r for r in rows if not unchanged_only or r["standing"] == "unchanged"]
    groups: dict[tuple[str, bool, str], list[Mapping[str, Any]]] = {}
    for r in keep:
        groups.setdefault((r["candidate"], r["corrected"], r["quantity"]), []).append(r)
    out = []
    for (cid, corr, qty), g in sorted(groups.items(), key=lambda kv: (_order(kv[0][0]), kv[0])):
        out.append(
            {
                "candidate": cid,
                "corrected": corr,
                "quantity": qty,
                "n": len(g),
                "signed_pct": statistics.fmean(r["pct"] for r in g),
                "abs_pct": statistics.fmean(abs(r["pct"]) for r in g),
                "worst_abs_pct": max(abs(r["pct"]) for r in g),
                "per_house": {r["house"]: r["pct"] for r in g},
            }
        )
    return out


# ------------------------------------------------------------------ rendering


def _f(v: Any, digits: int = 2) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return ""
    return f"{v:.{digits}f}"


def _pm(d: Mapping[str, float] | None, digits: int = 3) -> str:
    if not d or not math.isfinite(d.get("ci95", math.nan)):
        return ""
    return f"{d['mean']:+.{digits}f} (+-{d['ci95']:.{digits}f}, n {d['n']})"


def render_rows(rows: Sequence[Mapping[str, Any]], title: str) -> str:
    lines = [
        f"### {title}",
        "",
        "| Candidate | Asked | Answered | IoU mean / median / worst | Boundary mean / p95 (m) | "
        "Area signed / abs % | Perimeter signed / abs % | Corner ratio | Centroid E / N median "
        "(m) | IoU diff vs today (95 %) | IoU diff vs alpha-1.5L (95 %) | Boundary diff vs today | "
        "Abs area diff vs today |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        vt = r.get("vs_lidar:today") or {}
        va = r.get("vs_lidar:alpha") or {}
        lines.append(
            "| "
            + " | ".join(
                [
                    f"{r['name']} `{r['candidate']}`",
                    str(r["asked"]),
                    str(r["answered"]),
                    f"{_f(r['iou_mean'], 3)} / {_f(r['iou_median'], 3)} / "
                    f"{_f(r['iou_worst'], 3)} ({r['iou_worst_id']})",
                    f"{_f(r['dist_mean_m'])} / {_f(r['dist_p95_m'])}",
                    f"{_f(r['area_signed_pct'], 1)} / {_f(r['area_abs_pct'], 1)}",
                    f"{_f(r['perimeter_signed_pct'], 1)} / {_f(r['perimeter_abs_pct'], 1)}",
                    _f(r["corner_ratio_mean"]),
                    f"{_f(r['centroid_east_median_m'])} / {_f(r['centroid_north_median_m'])}",
                    _pm(vt.get("iou")),
                    _pm(va.get("iou")),
                    _pm(vt.get("dist_mean_m")),
                    _pm(vt.get("area_abs_pct"), 1),
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def render_habs(rows: Sequence[Mapping[str, Any]], title: str, ask_names: Mapping[str, str]) -> str:
    lines = [
        f"### {title}",
        "",
        "| Candidate | Height-corrected | Quantity | n | Signed % | Abs % | Worst abs % | "
        "Per house signed % |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {candidate_name(r['candidate'], ask_names)} `{r['candidate']}` | "
            f"{'yes' if r['corrected'] else 'no'} | {r['quantity']} | {r['n']} | "
            f"{_f(r['signed_pct'], 1)} | {_f(r['abs_pct'], 1)} | {_f(r['worst_abs_pct'], 1)} | "
            + ", ".join(f"{k} {v:+.1f}" for k, v in r["per_house"].items())
            + " |"
        )
    return "\n".join(lines) + "\n"


def contact_sheet(
    raw: Path,
    houses: Mapping[str, House],
    view: str,
    out: Path,
    asks: Sequence[str] = ("box+1m", "phrase:roof"),
    set_name: str = "fairfax",
    tile: int = 320,
    cols: int = 6,
) -> int:
    """Every house on one picture source, cut around the house: the truth (green, Fairfax),
    today's lidar outline (blue), SAM 3's rings for ``asks`` (red, then yellow). Returns the
    tiles drawn."""
    from PIL import Image, ImageDraw

    colours = [(255, 40, 40), (255, 220, 0), (255, 0, 255)]
    tiles = []
    for hid, house in houses.items():
        folder = raw / set_name / hid / view
        if not (folder / "sam.json").is_file():
            continue
        sam = json.loads((folder / "sam.json").read_text(encoding="utf-8"))
        meta = json.loads((folder / "view.json").read_text(encoding="utf-8"))
        frame = Frame(**meta["frame_prepared"])
        got = {a.ask["id"]: a for a in answers(sam, meta)}
        refs = [r for r in (house.truth, house.today) if r] or [
            got[a].ring for a in asks if a in got and got[a].ring
        ]
        if not refs:
            continue
        g = Grid.around(refs, 1.0, 6.0)
        x1, y1 = frame.to_px(g.west, g.south + g.ny * g.cell)
        x2, y2 = frame.to_px(g.west + g.nx * g.cell, g.south)
        with Image.open(folder / "prepared.jpg") as im:
            crop = im.convert("RGB").crop((int(x1), int(y1), int(x2), int(y2)))
        sx = tile / max(1, crop.width)
        sy = tile / max(1, crop.height)
        crop = crop.resize((tile, tile))
        draw = ImageDraw.Draw(crop)

        def px(e: float, n: float) -> tuple[float, float]:
            x, y = frame.to_px(e, n)  # noqa: B023
            return ((x - int(x1)) * sx, (y - int(y1)) * sy)  # noqa: B023

        def poly(ring: Sequence[tuple[float, float]], colour: tuple[int, int, int]) -> None:
            if len(ring) >= 3:
                pts = [px(e, n) for e, n in ring]
                draw.line([*pts, pts[0]], fill=colour, width=2)  # noqa: B023

        poly(house.truth, (0, 220, 0))
        poly(house.today, (40, 120, 255))
        for k, aid in enumerate(asks):
            a = got.get(aid)
            if a is not None and a.ring:
                poly(a.ring, colours[k % len(colours)])
        draw.rectangle((0, 0, tile, 14), fill=(0, 0, 0))
        draw.text((3, 1), f"{hid} {view}", fill=(255, 255, 255))
        tiles.append(crop)
    if not tiles:
        return 0
    rows_n = math.ceil(len(tiles) / cols)
    sheet = Image.new("RGB", (cols * tile, rows_n * tile + 18), (30, 30, 30))
    for k, t in enumerate(tiles):
        sheet.paste(t, ((k % cols) * tile, (k // cols) * tile + 18))
    ImageDraw.Draw(sheet).text(
        (4, 3),
        f"{set_name} {view}: green truth, blue today's lidar, red {asks[0]}"
        + (f", yellow {asks[1]}" if len(asks) > 1 else ""),
        fill=(255, 255, 255),
    )
    sheet.save(out)
    return len(tiles)


# ------------------------------------------------------------------ the scoring run


def score(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rec.input("sam_raw", args.raw)
    ask_names: dict[str, str] = {}
    result: dict[str, Any] = {}
    text = "# Roof outlines from SAM 3 on aerial pictures\n\n"
    houses = {
        hf.parent.name: House.from_json(json.loads(hf.read_text(encoding="utf-8")))
        for hf in sorted((args.raw / "fairfax").glob("*/house.json"))
    }
    total = {"calls": 0, "cost_usd": 0.0}
    for view in args.views.split(","):
        s = score_view(view, houses, args.raw, ask_names)
        if not s.houses:
            continue
        placed = summarize(s, s.placed, ask_names)
        moved = summarize(s, s.shifted, ask_names)
        ask_ids = sorted({a.ask["id"] for got in s.answers.values() for a in got})
        offs = offsets(s, houses, ask_ids)
        cost = costs(s.calls)
        picks = pick_stats(s)
        edges = edge_offsets(args.raw, {h: houses[h] for h in s.houses}, view)
        loo = {
            cid: [
                statistics.median(s.loo[h][cid][0] for h in s.loo if cid in s.loo[h]),
                statistics.median(s.loo[h][cid][1] for h in s.loo if cid in s.loo[h]),
            ]
            for cid in {c for h in s.loo.values() for c in h}
        }
        total["calls"] += cost.get("calls", 0)
        total["cost_usd"] += cost.get("cost_usd", 0.0)
        sheet = args.out / f"contact_fairfax_{view}.png"
        tiles = contact_sheet(args.raw, {h: houses[h] for h in s.houses}, view, sheet)
        result[view] = {
            "houses": s.houses,
            "placed": placed,
            "shift_removed": moved,
            "loo_shift_median_m": loo,
            "offsets": offs,
            "cost": cost,
            "picks": picks,
            "truth_edge_offset": edges,
            "contact_sheet": str(sheet),
            "contact_tiles": tiles,
            "per_house": {
                h: {
                    "placed": s.placed[h],
                    "shifted": s.shifted.get(h, {}),
                    "to_truth": s.to_truth[h],
                    "registration": s.info[h],
                    "call": s.calls[h],
                }
                for h in s.houses
            },
        }
        text += f"## Fairfax, {view} picture ({len(s.houses)} houses)\n\n"
        text += (
            f"Cost: {cost['calls']} calls, ${cost['cost_usd']:.4f} (${cost['usd_per_house']:.5f} "
            f"a house, every prompt in one call); billed {cost['billed_s_per_house']:.2f} s and "
            f"wall {cost['wall_s_per_house']:.2f} s a house. The truth's own fit to this "
            f"picture's strongest edge (m, + outward): median "
            f"{_f(edges.get('median_m'))}, median abs {_f(edges.get('median_abs_m'))}, within "
            f"0.25 m {edges.get('within_0_25_m')} of {edges.get('n')}.\n\n"
        )
        text += render_rows(placed, f"{view}: as placed")
        text += "\n" + render_rows(
            moved,
            f"{view}: shift removed (each candidate moved by the median of the other houses' "
            "best-fit shifts to the truth)",
        )
        text += "\n### Prompts: asked, answered, instances returned, pick rules\n\n"
        text += "| Prompt | Asked | Answered | Returned mean / max | At the edge | Rules |\n"
        text += "|---|---|---|---|---|---|\n"
        for p in picks:
            text += (
                f"| {p['ask']} | {p['asked']} | {p['answered']} | {p['returned_mean']:.1f} / "
                f"{p['returned_max']} | {p['at_edge']} | "
                + "; ".join(f"{k}: {v}" for k, v in p["rules"].items())
                + " |\n"
            )
        text += "\n### Where the SAM 3 ring sits (median best-overlap offset, m east / north)\n\n"
        text += (
            "| Prompt | n | SAM 3 vs truth | SAM 3 vs today's lidar | Today's lidar vs truth |\n"
        )
        text += "|---|---|---|---|---|\n"
        for o in offs:

            def en(v: Sequence[float] | None) -> str:
                return "" if v is None else f"{v[0]:+.2f} / {v[1]:+.2f}"

            text += (
                f"| {o['ask']} | {o['n']} | {en(o['sam_vs_truth_m'])} | "
                f"{en(o['sam_vs_today_m'])} | {en(o['today_vs_truth_m'])} |\n"
            )
        text += "\n"
    habs_text = ""
    if (args.raw / "habs").is_dir():
        rows, notes = habs_rows(args.raw, ask_names)
        summ_all = habs_summary(rows, unchanged_only=False)
        summ_unch = habs_summary(rows, unchanged_only=True)
        habs_houses_ = {
            hf.parent.name: House.from_json(json.loads(hf.read_text(encoding="utf-8")))
            for hf in sorted((args.raw / "habs").glob("*/house.json"))
        }
        sheet = args.out / "contact_habs_google.png"
        tiles = contact_sheet(
            args.raw,
            habs_houses_,
            "google",
            sheet,
            asks=("box+1m", "point:address"),
            set_name="habs",
        )
        result["habs"] = {
            "rows": rows,
            "notes": notes,
            "summary_all": summ_all,
            "summary_unchanged": summ_unch,
            "contact_sheet": str(sheet),
            "contact_tiles": tiles,
        }
        total["calls"] += len(notes)
        total["cost_usd"] += sum(float(n["cost_usd"]) for n in notes)
        habs_text += "## HABS houses: Google's straight-down capture\n\n"
        habs_text += (
            "| House | Standing | Eave used (m) | Eave main (m) | Terrain (m) | Address alt (m) | "
            "Factor | Why uncorrected | Lidar | Imagery |\n"
            "|---|---|---|---|---|---|---|---|---|---|\n"
        )
        for n in notes:
            habs_text += (
                f"| {n['house']} | {n['standing']} | {_f(n['eave_used_m'])} | "
                f"{_f(n['eave_main_m'])} | "
                f"{_f(n['terrain_m'])} | {_f(n['ground_alt_m'])} | {_f(n['factor'], 4)} | "
                f"{n['uncorrected_because'] or ''} | {n['no_lidar'] or 'yes'} | "
                f"{n['imagery_date']} |\n"
            )
        habs_text += "\n" + render_habs(summ_unch, "Houses standing unchanged", ask_names)
        habs_text += "\n" + render_habs(summ_all, "Every house with a capture", ask_names)
    text += habs_text
    text += f"\nTotal from the stored calls: {total['calls']} calls, ${total['cost_usd']:.4f}.\n"
    result["total"] = total
    (args.out / "outline_sam.md").write_text(text, encoding="utf-8")
    (args.out / "outline_sam.json").write_text(
        json.dumps(result, indent=1, default=float) + "\n", encoding="utf-8"
    )
    print(text)
    rec.finish({"cost_usd": 0.0, "scored_calls": total["calls"], "scored_usd": total["cost_usd"]})
    return 0


# ------------------------------------------------------------------ main


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    from evals import site_draft_run as sdr

    data = Path.home() / "basis-eval-data"
    parser = argparse.ArgumentParser(prog="python -m evals.outline_sam", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="the paid SAM 3 calls (writes raw output once)")
    run_p.add_argument("--out", type=Path, required=True)
    run_p.add_argument("--fairfax", type=Path, default=data / "site_truth/lidar")
    run_p.add_argument("--habs", type=Path, default=data / "measure_truth/geo")
    run_p.add_argument("--views-dir", type=Path, default=data / "site_truth/views")
    run_p.add_argument("--captures", type=Path, default=data / "measure_truth/captures")
    run_p.add_argument("--terrain", type=Path, default=data / DEFAULT_TERRAIN)
    run_p.add_argument("--views", default="county,naip,google")
    run_p.add_argument("--sets", default="fairfax,habs")
    run_p.add_argument("--only")
    run_p.add_argument("--version", default=sdr.DEFAULT_VERSION)
    run_p.add_argument("--budget-usd", type=float, default=1.5)
    run_p.add_argument("--max-call-usd", type=float, default=0.01)
    run_p.add_argument(
        "--max-failures", type=int, default=None, help="stop after this many failed jobs"
    )
    run_p.add_argument("--env-file", default=".env")
    run_p.add_argument("--again", action="store_true")
    run_p.add_argument(
        "--dry-run", action="store_true", help="no call: write the pictures and prompts only"
    )
    score_p = sub.add_parser("score", help="free scoring of a run's raw output")
    score_p.add_argument("--raw", type=Path, required=True)
    score_p.add_argument("--out", type=Path, required=True)
    score_p.add_argument("--views", default="county,naip,google")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.command == "run":
        return asyncio.run(run_paid(args))
    return score(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
