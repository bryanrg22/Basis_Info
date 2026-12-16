"""The lidar walk, one picture a step (EVAL_REPORT 170, ``STEP_PICTURES``).

The founder's explainer (2026-12-16), drawn by the product from what the shell itself worked
on (:class:`basis.geo.shell.Seen`, filled by :func:`basis.geo.shell.derive`) and the gather's
own aerial view, never from a second reading of the data:

1. ``pin``: the pin on the aerial photo;
2. ``area read``: the box of lidar read, on the photo;
3. ``all dots``: every dot from above, coloured by its height above the ground (grey: ground or
   under 1 m; red to yellow: 1 m to 10 m and over; dark background);
4. ``roof dots``: the roof dots step 1 kept (orange: the building under the pin; brown: other
   roofs; dark grey: not roof);
5. ``outline``: the roof outline (blue) and the walls (white, the overhang inside it), each
   wall's length;
6. ``side slice``: a 2 m slice across the building, with the ground, the wall top (the main
   eave) and the ridge;
7. ``on the photo``: the outline and walls on the photo, with the numbers the shell drafted.

Each step is drawn on its own: one that cannot be drawn (no aerial view gathered; a shell that
refused before it found a building, for the slice) is a ``missing`` picture with the reason,
and the others are still drawn. A shell that drew no outline still gets steps 5 to 7 with the
refusal written across them. Ground metres east and north of the pin are the frame
throughout, as the shell's outlines are; the photo is placed by its Mercator box
(``X = pin_x + east / cos(lat)``). Pure and CPU-bound: the gather runs :func:`walk` on a thread.
"""

from __future__ import annotations

import io
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageDraw

from basis.errors.codes import E
from basis.geo.geometry import to_mercator
from basis.geo.shell import Seen, Shell
from basis.pictures import draw
from basis.pictures.record import Drawn, NoInput

PANEL_PX: Final = 800
MIN_HALF_M: Final = 20.0
FT_PER_M: Final = 3.28084
SQFT_PER_M2: Final = 10.7639
BACKGROUND: Final = (12, 12, 16)
GROUND_GREY: Final = (95, 95, 100)
ROOF_ORANGE: Final = (255, 150, 40)
OTHER_ROOF: Final = (150, 95, 40)
NOT_ROOF: Final = (45, 45, 52)
OUTLINE_BLUE: Final = (80, 170, 255)
WALL_WHITE: Final = (255, 255, 255)
PIN_RED: Final = (230, 40, 40)
RIDGE_YELLOW: Final = (255, 220, 80)
TREE_GREEN: Final = (60, 140, 60)
#: Heights above the ground under this are drawn grey with the ground.
LOW_M: Final = 1.0
#: The top of the colour ramp: this high and over is yellow.
TOP_M: Final = 10.0
SLICE_HALF_M: Final = 1.0
#: The ASPRS ground class.
GROUND_CLASS: Final = 2

STEPS: Final[tuple[tuple[int, str, str], ...]] = (
    (1, "pin", "01-pin"),
    (2, "area read", "02-area-read"),
    (3, "all dots", "03-all-dots"),
    (4, "roof dots", "04-roof-dots"),
    (5, "outline", "05-outline"),
    (6, "side slice", "06-side-slice"),
    (7, "on the photo", "07-on-the-photo"),
)


@dataclass(frozen=True, slots=True)
class Aerial:
    """The gather's current aerial view: its bytes and its Mercator box."""

    data: bytes
    xmin: float
    ymin: float
    xmax: float
    ymax: float
    label: str


@dataclass(frozen=True, slots=True)
class WalkInput:
    lon: float
    lat: float
    box_lonlat: tuple[float, float, float, float]
    shell: Shell
    seen: Seen
    aerial: Aerial | None
    project: str
    nodes: int
    bytes_read: int


@dataclass(frozen=True, slots=True)
class Step:
    """One step's picture, or why there is none (``missing``: the code and the reason)."""

    position: int
    step: str
    slug: str
    drawn: Drawn | None = None
    missing: tuple[str, str] | None = None


@dataclass(slots=True)
class _Frame:
    """The square every panel shows: centred on the building (else the pin), ``half`` metres
    each way, ``PANEL_PX`` pixels a side."""

    cx: float
    cy: float
    half: float
    px: int = PANEL_PX
    scale: float = field(init=False)

    def __post_init__(self) -> None:
        self.scale = self.px / (2 * self.half)

    def at(self, east: float, north: float) -> tuple[float, float]:
        return (east - self.cx + self.half) * self.scale, (
            self.half - (north - self.cy)
        ) * self.scale


def _frame(shell: Shell) -> _Frame:
    ring = shell.roof_outline_m
    if len(ring) >= 3:
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        half = max(MIN_HALF_M, 0.5 * max(max(xs) - min(xs), max(ys) - min(ys)) + 8.0)
        return _Frame(cx, cy, half)
    return _Frame(0.0, 0.0, MIN_HALF_M + 4.0)


def _feet(metres: float | None) -> str:
    return "not read" if metres is None else f"{metres * FT_PER_M:,.1f} ft"


def _sqft(m2: float | None) -> str:
    return "not read" if m2 is None else f"{m2 * SQFT_PER_M2:,.0f} sq ft"


def _refusal(shell: Shell) -> str | None:
    if shell.code is None:
        return None
    reason = shell.refusals[0][2] if shell.refusals else ""
    return f"{shell.code}: {reason}" if reason else shell.code


# ------------------------------------------------------------------ the photo


def _photo(w: WalkInput, frame: _Frame) -> Image.Image:
    """The aerial photo cropped to ``frame`` (black beyond the photo), at panel size."""
    if w.aerial is None:
        raise NoInput("no aerial view was gathered at the point to draw on")
    a = w.aerial
    with Image.open(io.BytesIO(a.data)) as source:
        photo = source.convert("RGB")
    k = math.cos(math.radians(w.lat))
    pin_x, pin_y = to_mercator(w.lon, w.lat)
    wpx, hpx = photo.size

    def pixel(east: float, north: float) -> tuple[float, float]:
        x, y = pin_x + east / k, pin_y + north / k
        return (x - a.xmin) / (a.xmax - a.xmin) * wpx, (a.ymax - y) / (a.ymax - a.ymin) * hpx

    x0, y0 = pixel(frame.cx - frame.half, frame.cy + frame.half)
    x1, y1 = pixel(frame.cx + frame.half, frame.cy - frame.half)
    crop = photo.crop((round(x0), round(y0), round(x1), round(y1)))
    return crop.resize((frame.px, frame.px), Image.Resampling.LANCZOS)


def _pin(d: ImageDraw.ImageDraw, frame: _Frame) -> None:
    x, y = frame.at(0.0, 0.0)
    d.ellipse((x - 11, y - 11, x + 11, y + 11), fill=PIN_RED, outline=(255, 255, 255), width=3)


def _ring(
    d: ImageDraw.ImageDraw,
    frame: _Frame,
    ring: Sequence[tuple[float, float]],
    colour: tuple[int, int, int],
    width: int,
) -> None:
    if len(ring) < 2:
        return
    points = [frame.at(e, n) for e, n in ring]
    d.line([*points, points[0]], fill=colour, width=width, joint="curve")


# ------------------------------------------------------------------ the dots


def _heights(w: WalkInput) -> NDArray[np.float64]:
    """Each dot's height above the ground: the own classification's ground surface where it
    measured one, else the shell's ground elevation, else the ground class's median."""
    seen = w.seen
    assert seen.z is not None and seen.cls is not None
    if seen.hag is not None:
        return seen.hag
    if w.shell.ground_elevation_m is not None:
        return seen.z - w.shell.ground_elevation_m
    ground = seen.cls == GROUND_CLASS
    base = float(np.median(seen.z[ground])) if ground.any() else float(np.min(seen.z))
    return seen.z - base


def _dots(
    w: WalkInput, frame: _Frame, colours: NDArray[np.uint8], order: NDArray[np.float64]
) -> Image.Image:
    """Every dot in ``frame`` as a small square of its colour, the highest drawn last."""
    seen = w.seen
    if seen.east is None or seen.north is None or len(seen.east) == 0:
        raise NoInput("the shell read no lidar point in the area")
    canvas = np.zeros((frame.px, frame.px, 3), dtype=np.uint8)
    canvas[:, :] = BACKGROUND
    x = (seen.east - frame.cx + frame.half) * frame.scale
    y = (frame.half - (seen.north - frame.cy)) * frame.scale
    inside = (x >= 0) & (x < frame.px) & (y >= 0) & (y < frame.px)
    idx = np.nonzero(inside)[0]
    idx = idx[np.argsort(order[idx], kind="stable")]
    xi, yi = x[idx].astype(np.int64), y[idx].astype(np.int64)
    r = max(1, int(round(0.12 * frame.scale)))
    for dx in range(-r, r + 1):
        for dy in range(-r, r + 1):
            cx = np.clip(xi + dx, 0, frame.px - 1)
            cy = np.clip(yi + dy, 0, frame.px - 1)
            canvas[cy, cx] = colours[idx]
    return Image.fromarray(canvas, "RGB")


def _height_colours(w: WalkInput) -> NDArray[np.uint8]:
    seen = w.seen
    assert seen.cls is not None
    hag = _heights(w)
    t = np.clip(hag / TOP_M, 0.0, 1.0)
    colours = np.stack([200 + 55 * t, 60 + 180 * t, 40 + 20 * t], axis=1).astype(np.uint8)
    low = (seen.cls == GROUND_CLASS) | (hag < LOW_M)
    colours[low] = GROUND_GREY
    return colours


def _roof_masks(seen: Seen) -> tuple[NDArray[np.bool_], NDArray[np.bool_]]:
    """(the building's roof dots, every roof dot step 1 kept)."""
    assert seen.east is not None
    none = np.zeros(len(seen.east), dtype=bool)
    roof = seen.roof if seen.roof is not None else seen.candidates
    roof = none if roof is None else roof
    building = none if seen.building is None else seen.building
    return building, roof


def _roof_colours(seen: Seen) -> NDArray[np.uint8]:
    building, roof = _roof_masks(seen)
    assert seen.east is not None
    colours = np.empty((len(seen.east), 3), dtype=np.uint8)
    colours[:] = NOT_ROOF
    colours[roof] = OTHER_ROOF
    colours[building] = ROOF_ORANGE
    return colours


def _roof_order(seen: Seen) -> NDArray[np.float64]:
    building, roof = _roof_masks(seen)
    return roof.astype(np.float64) + building.astype(np.float64)


# ------------------------------------------------------------------ the steps


def _step_pin(w: WalkInput, frame: _Frame) -> Drawn:
    pic = _photo(w, frame)
    _pin(ImageDraw.Draw(pic), frame)
    out = draw.captioned(
        pic,
        "1. The pin",
        [
            "Where the study's address or the engineer's point put the property.",
            f"Aerial view: {w.aerial.label if w.aerial else 'none'}.",
        ],
        [(PIN_RED, "the pin")],
    )
    return Drawn(draw.jpeg(out), "image/jpeg", {"caption": "the pin on the aerial view"})


def _step_area(w: WalkInput, frame: _Frame) -> Drawn:
    k = math.cos(math.radians(w.lat))
    pin_x, pin_y = to_mercator(w.lon, w.lat)
    west, south, east, north = w.box_lonlat
    corners_xy = [
        to_mercator(lo, la)
        for lo, la in ((west, south), (east, south), (east, north), (west, north))
    ]
    corners = [((x - pin_x) * k, (y - pin_y) * k) for x, y in corners_xy]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    wide = _Frame(
        (min(xs) + max(xs)) / 2,
        (min(ys) + max(ys)) / 2,
        max(max(xs) - min(xs), max(ys) - min(ys)) / 2 * 1.15,
    )
    try:
        pic = _photo(w, wide)
    except NoInput:  # the box and the pin still say what was read: on a plain ground
        pic = Image.new("RGB", (wide.px, wide.px), BACKGROUND)
        draw.banner(pic, "No aerial view was gathered: the box is drawn on a plain ground")
    d = ImageDraw.Draw(pic)
    _ring(d, wide, corners, OUTLINE_BLUE, 4)
    _pin(d, wide)
    width_m, height_m = max(xs) - min(xs), max(ys) - min(ys)
    seen_points = 0 if w.seen.east is None else len(w.seen.east)
    out = draw.captioned(
        pic,
        "2. The lidar read for this box",
        [
            f"{width_m:.0f} m x {height_m:.0f} m; survey {w.project or 'not named'}.",
            f"{w.nodes} pieces of the survey's index, {w.bytes_read / 1e6:.1f} MB; "
            f"{seen_points:,} dots inside the box.",
        ],
        [(OUTLINE_BLUE, "the area read"), (PIN_RED, "the pin")],
    )
    return Drawn(
        draw.jpeg(out),
        "image/jpeg",
        {
            "box_m": [round(width_m, 1), round(height_m, 1)],
            "project": w.project,
            "nodes": w.nodes,
            "bytes_read": w.bytes_read,
            "dots": seen_points,
            "aerial": None if w.aerial is None else w.aerial.label,
        },
    )


def _step_all_dots(w: WalkInput, frame: _Frame) -> Drawn:
    if w.seen.z is None:
        raise NoInput("the shell read no lidar point in the area")
    hag = _heights(w)
    pic = _dots(w, frame, _height_colours(w), hag)
    shown = int(
        (
            (np.abs(w.seen.east - frame.cx) < frame.half)  # type: ignore[operator]
            & (np.abs(w.seen.north - frame.cy) < frame.half)  # type: ignore[operator]
        ).sum()
    )
    out = draw.captioned(
        pic,
        "3. Every dot, from above",
        [
            "Coloured by height above the ground: red low, yellow 10 m and higher.",
            f"{shown:,} dots in this square; roofs and trees both stand up.",
        ],
        [(GROUND_GREY, "ground / under 1 m"), ((200, 60, 40), "1 m"), ((255, 240, 60), "10 m +")],
    )
    return Drawn(draw.jpeg(out), "image/jpeg", {"dots_shown": shown, "top_m": TOP_M})


def _step_roof_dots(w: WalkInput, frame: _Frame) -> Drawn:
    seen = w.seen
    if seen.east is None:
        raise NoInput("the shell read no lidar point in the area")
    building, roof = _roof_masks(seen)
    pic = _dots(w, frame, _roof_colours(seen), _roof_order(seen))
    how = {
        "lidar": "the survey's own building class (6).",
        "own": "2 m or more above the ground, one echo, on a flat or sloped surface.",
    }.get(seen.classification or "", "none found.")
    out = draw.captioned(
        pic,
        "4. The roof dots",
        [
            f"Rule: {how}",
            f"{int(building.sum()):,} dots on this building's roof; "
            f"{int((roof & ~building).sum()):,} on other roofs.",
        ],
        [(ROOF_ORANGE, "this building"), (OTHER_ROOF, "other roofs"), (NOT_ROOF, "not roof")],
    )
    return Drawn(
        draw.jpeg(out),
        "image/jpeg",
        {
            "classification": seen.classification,
            "building_dots": int(building.sum()),
            "other_roof_dots": int((roof & ~building).sum()),
        },
    )


def _wall_lengths(
    d: ImageDraw.ImageDraw, frame: _Frame, walls: Sequence[tuple[float, float]]
) -> list[float]:
    lengths = []
    for a, b in zip(walls, [*walls[1:], walls[0]], strict=True):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        lengths.append(round(length, 2))
        if length < 3.0:
            continue
        mx, my = frame.at((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        draw.label(d, (mx - 26, my - 12), f"{length * FT_PER_M:.0f} ft")
    return lengths


def _step_outline(w: WalkInput, frame: _Frame) -> Drawn:
    seen, shell = w.seen, w.shell
    pic = _dots(w, frame, _roof_colours(seen), _roof_order(seen))
    d = ImageDraw.Draw(pic)
    lengths: list[float] = []
    if len(shell.roof_outline_m) >= 3:
        _ring(d, frame, shell.roof_outline_m, OUTLINE_BLUE, 4)
    if len(shell.wall_outline_m) >= 3:
        _ring(d, frame, shell.wall_outline_m, WALL_WHITE, 3)
        lengths = _wall_lengths(d, frame, shell.wall_outline_m)
    refused = _refusal(shell)
    if len(shell.roof_outline_m) < 3:
        draw.banner(pic, f"No outline drawn: {refused or 'no building found'}")
    elif len(shell.wall_outline_m) < 3:
        draw.banner(pic, f"No walls drawn: {refused or 'the walls could not be offset'}")
    overhang = shell.overhang_m
    out = draw.captioned(
        pic,
        "5. The outline and the walls",
        [
            "Blue: the roof's edge traced round the roof dots.",
            f"White: the walls, {_feet(overhang)} inside it (the overhang); each side's length.",
        ],
        [(OUTLINE_BLUE, "roof edge"), (WALL_WHITE, "walls")],
    )
    return Drawn(
        draw.jpeg(out),
        "image/jpeg",
        {
            "roof_outline_points": len(shell.roof_outline_m),
            "wall_lengths_m": lengths,
            "perimeter_m": shell.perimeter_m,
            "overhang_m": overhang,
            "refusal": refused,
        },
    )


def _step_slice(w: WalkInput, frame: _Frame) -> Drawn:
    seen, shell = w.seen, w.shell
    if seen.east is None or seen.north is None or seen.z is None or seen.cls is None:
        raise NoInput("the shell read no lidar point in the area")
    walls = shell.wall_outline_m if len(shell.wall_outline_m) >= 3 else shell.roof_outline_m
    if len(walls) >= 3:
        ring = np.asarray(walls, dtype=np.float64)
        edges = np.diff(np.vstack([ring, ring[:1]]), axis=0)
        longest = edges[int(np.argmax(np.hypot(edges[:, 0], edges[:, 1])))]
        angle = math.atan2(float(longest[1]), float(longest[0]))
    else:
        angle = 0.0
    building_dots, _ = _roof_masks(seen)
    east, north, heights = seen.east, seen.north, seen.z

    def rise(theta: float) -> float:
        """How far this building's roof rises and falls in the strip cut at ``theta``."""
        cut = np.abs((east - frame.cx) * math.cos(theta) + (north - frame.cy) * math.sin(theta))
        z = heights[(cut < SLICE_HALF_M) & building_dots]
        return float(np.percentile(z, 95) - np.percentile(z, 5)) if z.size >= 10 else -1.0

    # Square to the longest wall, or to the next one when the roof rises more that way: the
    # slice crosses the ridge (a hip roof's ridge can run across the longest wall).
    angle = max((angle, angle + math.pi / 2), key=rise)
    ux, uy = math.cos(angle), math.sin(angle)
    vx, vy = -uy, ux
    along = (seen.east - frame.cx) * ux + (seen.north - frame.cy) * uy
    across = (seen.east - frame.cx) * vx + (seen.north - frame.cy) * vy
    ground = shell.ground_elevation_m
    if ground is None:
        g = seen.cls == GROUND_CLASS
        ground = float(np.median(seen.z[g])) if g.any() else float(np.min(seen.z))
    top = max(12.0, (shell.ridge_m or 0.0) + 3.0)
    lo, hi = ground - 2.0, ground + top
    half = frame.half
    px = frame.px
    sx, sy = px / (2 * half), px / (hi - lo)
    pick = (np.abs(along) < SLICE_HALF_M) & (np.abs(across) < half) & (seen.z > lo) & (seen.z < hi)
    building, _roof = _roof_masks(seen)
    hag = _heights(w)
    pic = Image.new("RGB", (px, px), BACKGROUND)
    d = ImageDraw.Draw(pic)
    for a, h, i in zip(across[pick], seen.z[pick], np.nonzero(pick)[0], strict=True):
        x, y = (a + half) * sx, (hi - h) * sy
        if building[i]:
            colour = ROOF_ORANGE
        elif seen.cls[i] == GROUND_CLASS or hag[i] < LOW_M:
            colour = (120, 120, 125)
        else:
            colour = TREE_GREEN
        d.ellipse((x - 3, y - 3, x + 3, y + 3), fill=colour)
    lines: list[tuple[float, tuple[int, int, int], str]] = [(ground, (200, 200, 200), "ground")]
    if shell.eave_main_m is not None:
        lines.append(
            (ground + shell.eave_main_m, OUTLINE_BLUE, f"wall top: {_feet(shell.eave_main_m)}")
        )
    if shell.ridge_m is not None:
        lines.append((ground + shell.ridge_m, RIDGE_YELLOW, f"ridge: {_feet(shell.ridge_m)}"))
    for level, colour, text in lines:
        y = (hi - level) * sy
        d.line([(0, y), (px, y)], fill=colour, width=2)
        d.text((10, y - 28), text, font=draw.font(20), fill=colour)
    if shell.eave_main_m is None:
        draw.banner(pic, f"No wall height read: {_refusal(shell) or 'no eave found'}")
    pitch = "not read" if shell.pitch_deg is None else f"{shell.pitch_deg:.0f} degrees"
    out = draw.captioned(
        pic,
        "6. From the side: the heights",
        [
            f"A {2 * SLICE_HALF_M:.0f} m slice across the building and its ridge, square to a "
            "wall.",
            f"Heights are the dots' own, less the ground's. Roof pitch: {pitch}.",
        ],
        [(ROOF_ORANGE, "this roof"), ((120, 120, 125), "ground"), (TREE_GREEN, "other")],
    )
    return Drawn(
        draw.jpeg(out),
        "image/jpeg",
        {
            "dots_in_slice": int(pick.sum()),
            "slice_bearing_deg": round(math.degrees(angle) % 180.0, 1),
            "ground_elevation_m": ground,
            "eave_main_m": shell.eave_main_m,
            "ridge_m": shell.ridge_m,
            "pitch_deg": shell.pitch_deg,
        },
    )


def _step_photo(w: WalkInput, frame: _Frame) -> Drawn:
    shell = w.shell
    pic = _photo(w, frame)
    d = ImageDraw.Draw(pic)
    if len(shell.wall_outline_m) >= 3:
        _ring(d, frame, shell.wall_outline_m, WALL_WHITE, 4)
    if len(shell.roof_outline_m) >= 3:
        _ring(d, frame, shell.roof_outline_m, OUTLINE_BLUE, 3)
    else:
        draw.banner(pic, f"No outline drawn: {_refusal(shell) or 'no building found'}")
    rows = [
        ("Roof (sloped surface)", _sqft(shell.roof_area_m2)),
        ("Gutters", _feet(shell.gutter_m)),
        ("Wall height", _feet(shell.eave_main_m)),
        ("Wall perimeter", _feet(shell.perimeter_m)),
        ("Siding (before openings)", _sqft(shell.wall_face_m2)),
    ]
    out = draw.captioned(
        pic,
        "7. What the lidar drafts, on the photo",
        [f"{name}: {value}" for name, value in rows],
        [(OUTLINE_BLUE, "roof edge"), (WALL_WHITE, "walls")],
    )
    return Drawn(
        draw.jpeg(out),
        "image/jpeg",
        {
            "roof_area_m2": shell.roof_area_m2,
            "gutter_m": shell.gutter_m,
            "eave_main_m": shell.eave_main_m,
            "perimeter_m": shell.perimeter_m,
            "wall_face_m2": shell.wall_face_m2,
            "code": shell.code,
        },
    )


_DRAWERS: Final[dict[str, Callable[[WalkInput, _Frame], Drawn]]] = {
    "pin": _step_pin,
    "area read": _step_area,
    "all dots": _step_all_dots,
    "roof dots": _step_roof_dots,
    "outline": _step_outline,
    "side slice": _step_slice,
    "on the photo": _step_photo,
}


def walk(w: WalkInput) -> list[Step]:
    """Every step's picture, or why it has none (module doc). Never raises: a step whose
    drawing fails is ``missing`` with ``E.PICTURE_RENDER_FAILED`` and the error."""
    try:
        frame = _frame(w.shell)
    except Exception as exc:  # no square to draw in: every step says so
        why = f"{type(exc).__name__}: {exc}"[:500]
        return [
            Step(position, step, slug, missing=(E.PICTURE_RENDER_FAILED, why))
            for position, step, slug in STEPS
        ]
    out: list[Step] = []
    for position, step, slug in STEPS:
        try:
            out.append(Step(position, step, slug, drawn=_DRAWERS[step](w, frame)))
        except NoInput as exc:
            out.append(Step(position, step, slug, missing=(E.PICTURE_INPUT_MISSING, str(exc))))
        except Exception as exc:
            out.append(
                Step(
                    position,
                    step,
                    slug,
                    missing=(E.PICTURE_RENDER_FAILED, f"{type(exc).__name__}: {exc}"[:500]),
                )
            )
    return out


def points_npz(points: Any) -> bytes:
    """The points the shell was drawn from, compressed (``x``, ``y`` Web Mercator, ``z``,
    ``cls``, ``return_number``, ``number_of_returns``): the walk's original input."""
    buffer = io.BytesIO()
    np.savez_compressed(
        buffer,
        x=np.asarray(points.x, dtype=np.float64),
        y=np.asarray(points.y, dtype=np.float64),
        z=np.asarray(points.z, dtype=np.float64),
        cls=np.asarray(points.cls, dtype=np.uint8),
        return_number=np.asarray(points.return_number, dtype=np.uint8),
        number_of_returns=np.asarray(points.number_of_returns, dtype=np.uint8),
    )
    return buffer.getvalue()
