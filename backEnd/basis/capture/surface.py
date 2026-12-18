"""The aerial 3D surface's heights round the pin, read under the pointer (EVAL_REPORT 176,
``CAPTURE_EARTH_SURFACE``, off by default).

The viewer prints at the right of its status bar the position and the height of whatever is
under the pointer ("39°05'37.72"N 94°25'21.47"W 316 m"): the 3D mesh where it has one (a roof,
a tree), the terrain elsewhere, in whole metres. Its measure tool's elevation profile does not
read the mesh (it read the terrain on 29 of 30 houses, section 176.2), so the capture reads the
status bar instead: the camera straight down at :data:`RANGE_M` over the footprint on record at
the pin where there is one (:func:`centred`), else the pin, the pointer moved to each point of a
square grid :data:`STEP_M` apart out to :data:`HALF_M` metres from that centre (grown by
:func:`band` on any side the building reaches, out to :data:`MAX_HALF_M`),
the status bar's right part kept at each point (:meth:`CaptureBrowser.pointer_strips`), then
read by the same text reader as the imagery date (:mod:`basis.capture.imagery_date`, on a
thread). One camera move; no page load; no click.

:func:`record` is what the capture stores (``property_captures.surface``):
``readings`` ``[[i, j, metres or null], ...]`` with the point ``(i * step_m, j * step_m)``
metres east and north of the camera's target on its plane, the camera, the grid, how many
points were read, what the grid is centred on and the pin it was read for.
:func:`basis.geo.earth_surface.derive` reads it. Nothing is estimated here: a
point whose text does not parse is ``null``.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from basis.capture.camera import Camera
from basis.capture.frame import Layout

METHOD: Final = "basis.capture.surface (EVAL_REPORT 176)"
VERSION: Final = 1
#: The camera's distance from the grid's centre: at 120 m over a 1240-pixel viewport a pixel is
#: 6 cm, and the grid's 15 m reach is 250 pixels from the centre, well inside the view.
RANGE_M: Final = 120.0
#: The grid's spacing and its reach from its centre, in metres on the camera's target plane:
#: 0.6 m (section 176.4) out to 15 m, 51 x 51 points. Section 176.5: 13 m round the pin cut
#: mo1222, a house 19.5 m long whose address point sits 6 m from its north end, so the grid is
#: centred on the footprint on record at the pin where there is one, and reaches 15 m.
STEP_M: Final = 0.6
HALF_M: Final = 15.0
#: Where the building under the pin runs to the grid's edge, the grid grows: a band
#: :data:`GROW_M` wide is read beyond each side it reaches, out to :data:`MAX_HALF_M` from the
#: centre (section 176.5: h007's footprint on record sits 4 m off the house, which ran past
#: 15 m). Only the pointer moves; the camera stays. 21 m is 344 pixels from the centre at 120 m,
#: inside the view's clean margin.
GROW_M: Final = 3.0
MAX_HALF_M: Final = 21.0
#: The footprint's centre is used only when it lies this close to the pin (a footprint that far
#: off is another building's; the pin's own point is used then).
MAX_SHIFT_M: Final = 15.0
#: How long the pointer rests on a point before the status bar is kept (the readout follows the
#: pointer within one frame; 90 ms read 49 of 49 points on the trial, section 176.3).
PAUSE_S: Final = 0.09
#: The most points the pointer visits, and the reader reads, between two heartbeats of the
#: capture activity. EVAL_REPORT 179's live run: the runner first sent the whole grid (2,601
#: points, about six minutes at the 0.14 s a point section 176.7 measured) in one call and
#: heartbeat only after it, so Temporal cancelled the activity at its three-minute heartbeat
#: timeout (``basis.capture.workflow.CAPTURE_HEARTBEAT``) and retried it from a new page load;
#: then, with the pointer in parts, the reading of all 2,601 strips at once (tesseract, about
#: 0.06 s a strip on an idle machine, more on a busy one) ran past it again. 300 points is
#: under a minute of either.
CHUNK_POINTS: Final = 300
#: Seconds a point takes in the live viewer (the move, the pause, the strip's screenshot;
#: EVAL_REPORT 176.7), and to read its strip (tesseract, EVAL_REPORT 179: 0.056 s idle), for the
#: bound above.
POINT_S: Final = 0.14
READ_S: Final = 0.06
#: A point, the pointer and its reading, on the busy machine of EVAL_REPORT 179's live run
#: (2,601 points in 14.4 minutes), for the capture's whole bound
#: (``basis.capture.workflow.CAPTURE_TIMEOUT``).
BUSY_POINT_S: Final = 0.33
#: The status bar's right part, where the position and the height are, measured on the trial
#: screenshots: from 380 pixels left of the viewport's right edge, 28 pixels tall at its bottom.
STRIP_WIDTH: Final = 380
STRIP_HEIGHT: Final = 28
FT_TO_M: Final = 0.3048
#: The height at the end of the readout: "316 m", "1,036 ft", "-3 m".
_HEIGHT: Final = re.compile(r"(-?[0-9][0-9,]*)\s*(m|ft)\s*$")


@dataclass(frozen=True, slots=True)
class Point:
    """A grid point: its index east and north of the pin and where the pointer goes."""

    i: int
    j: int
    x: float
    y: float


def centred(
    lat: float, lon: float, footprint: Sequence[Sequence[float]] | None
) -> tuple[float, float, str]:
    """Where the grid is centred: ``(lat, lon, how)``. The centre of the footprint on record at
    the pin (``[[lon, lat], ...]``, the placement check's building) when there is one within
    :data:`MAX_SHIFT_M` of the pin, else the pin; ``how`` says which."""
    ring = [p for p in footprint or () if len(p) >= 2]
    if len(ring) > 1 and list(ring[0]) == list(ring[-1]):
        ring = ring[:-1]
    if len(ring) >= 3:
        c_lon = sum(float(p[0]) for p in ring) / len(ring)
        c_lat = sum(float(p[1]) for p in ring) / len(ring)
        north = math.radians(c_lat - lat) * 6_371_008.8
        east = math.radians(c_lon - lon) * 6_371_008.8 * math.cos(math.radians(lat))
        if math.hypot(east, north) <= MAX_SHIFT_M:
            return c_lat, c_lon, "footprint on record"
    return lat, lon, "pin"


def camera(centre: Camera, at: tuple[float, float] | None = None) -> Camera:
    """The straight-down camera the grid is read in, over ``at`` (lat, lon; default the
    capture's centre, the pin), with the capture's terrain as its target altitude,
    :data:`RANGE_M` away."""
    lat, lon = at if at is not None else (centre.lat, centre.lon)
    return Camera(lat, lon, centre.alt_m, RANGE_M, centre.fov_deg, 0.0, 0.0)


def grid(
    layout: Layout, cam: Camera, *, step_m: float = STEP_M, half_m: float = HALF_M
) -> list[Point]:
    """The points, row by row from the south-west, each in viewport pixels (the camera looks
    at the viewport's centre; north is up at heading 0)."""
    pixel = layout.pixel_size_m(cam.range_m, cam.fov_deg)
    n = int(round(half_m / step_m))
    cx, cy = layout.width / 2, layout.viewport_height / 2
    out: list[Point] = []
    for j in range(-n, n + 1):
        for i in range(-n, n + 1):
            out.append(Point(i, j, cx + i * step_m / pixel, cy - j * step_m / pixel))
    return out


def at(
    layout: Layout, cam: Camera, cells: Sequence[tuple[int, int]], *, step_m: float = STEP_M
) -> list[Point]:
    """The points of grid cells ``(i, j)`` (as :func:`grid` places them)."""
    pixel = layout.pixel_size_m(cam.range_m, cam.fov_deg)
    cx, cy = layout.width / 2, layout.viewport_height / 2
    return [Point(i, j, cx + i * step_m / pixel, cy - j * step_m / pixel) for i, j in cells]


def band(
    readings: Sequence[Sequence[Any]],
    sides: Sequence[str],
    *,
    step_m: float = STEP_M,
    grow_m: float = GROW_M,
    max_half_m: float = MAX_HALF_M,
) -> list[tuple[int, int]]:
    """The cells to read next where the building reaches ``sides`` of the grid read so far
    (``west``, ``east``, ``south``, ``north``; :func:`basis.geo.earth_surface.cut_sides`): a
    band :data:`GROW_M` wide beyond each, the east and west bands as tall as the grid, the north
    and south ones as wide as the grid with its new east and west bands (so the corners are
    read), none past :data:`MAX_HALF_M`. Empty when there is nothing left to grow into."""
    if not readings:
        return []
    k = max(1, round(grow_m / step_m))
    n_max = int(round(max_half_m / step_m))
    i_lo = min(int(r[0]) for r in readings)
    i_hi = max(int(r[0]) for r in readings)
    j_lo = min(int(r[1]) for r in readings)
    j_hi = max(int(r[1]) for r in readings)
    out: list[tuple[int, int]] = []
    new_i_lo, new_i_hi = i_lo, i_hi
    if "west" in sides:
        new_i_lo = max(-n_max, i_lo - k)
        out += [(i, j) for j in range(j_lo, j_hi + 1) for i in range(new_i_lo, i_lo)]
    if "east" in sides:
        new_i_hi = min(n_max, i_hi + k)
        out += [(i, j) for j in range(j_lo, j_hi + 1) for i in range(i_hi + 1, new_i_hi + 1)]
    if "south" in sides:
        lo = max(-n_max, j_lo - k)
        out += [(i, j) for j in range(lo, j_lo) for i in range(new_i_lo, new_i_hi + 1)]
    if "north" in sides:
        hi = min(n_max, j_hi + k)
        out += [(i, j) for j in range(j_hi + 1, hi + 1) for i in range(new_i_lo, new_i_hi + 1)]
    return out


def strip_box(layout: Layout) -> dict[str, float]:
    """The status bar's right part as a screenshot clip."""
    return {
        "x": float(layout.width - STRIP_WIDTH),
        "y": float(layout.viewport_height - STRIP_HEIGHT),
        "width": float(STRIP_WIDTH),
        "height": float(STRIP_HEIGHT),
    }


def parse_height(text: str) -> float | None:
    """The height at the end of the status bar's readout, in metres; None when there is none."""
    found = _HEIGHT.search(" ".join(text.split()))
    if found is None:
        return None
    try:
        value = float(found.group(1).replace(",", ""))
    except ValueError:
        return None
    return value * FT_TO_M if found.group(2) == "ft" else value


def read_strip(strip_png: bytes, tesseract: str) -> float | None:
    """One strip's height (blocking: run it on a thread). A strip the reader fails on or whose
    text has no height reads None."""
    from basis.capture.imagery_date import _prepared, ocr_line

    try:
        return parse_height(ocr_line(_prepared(strip_png), tesseract))
    except Exception:  # an unreadable picture, a reader that failed or timed out: unread
        return None


def read_strips(strips: Sequence[bytes], tesseract: str) -> list[float | None]:
    """Every strip's height (blocking: run it on a thread)."""
    return [read_strip(s, tesseract) for s in strips]


def record(
    cam: Camera,
    layout: Layout,
    points: Sequence[Point],
    heights: Sequence[float | None],
    *,
    seconds: float,
    step_m: float = STEP_M,
    pin: tuple[float, float] | None = None,
    how: str = "pin",
    footprint: Sequence[Sequence[float]] | None = None,
) -> dict[str, Any]:
    """What the capture stores (module doc). ``pin``: (lat, lon) of the pin, kept beside the
    grid's centre; ``how``: what the grid is centred on (:func:`centred`); ``footprint``: the
    footprint on record at the pin (``[[lon, lat], ...]``), kept so the building can be kept
    to it (:func:`basis.geo.earth_surface.derive`), or None."""
    if len(points) != len(heights):
        raise ValueError("one height per point")
    readings = [
        [p.i, p.j, None if h is None or not math.isfinite(h) else round(float(h), 3)]
        for p, h in zip(points, heights, strict=True)
    ]
    read = sum(1 for r in readings if r[2] is not None)
    return {
        "method": METHOD,
        "version": VERSION,
        "lat": cam.lat,
        "lon": cam.lon,
        "centred_on": how,
        "pin_lat": cam.lat if pin is None else pin[0],
        "pin_lon": cam.lon if pin is None else pin[1],
        "target_alt_m": cam.alt_m,
        "range_m": cam.range_m,
        "fov_deg": cam.fov_deg,
        "pixel_size_m": round(layout.pixel_size_m(cam.range_m, cam.fov_deg), 6),
        "step_m": step_m,
        "unit": "m",
        "quantum_m": 1.0,
        "footprint": None if footprint is None else [[float(p[0]), float(p[1])] for p in footprint],
        "points": len(readings),
        "read": read,
        "seconds": round(seconds, 1),
        "readings": readings,
    }


def seen_fields(
    layout: Layout, before: dict[str, float] | None, after: dict[str, float] | None
) -> dict[str, Any]:
    """Added to the record by the capture (EVAL_REPORT 183): the viewport the grid's pixels
    assume, and the camera the page's address named before the pointer's first point and
    after its last (:func:`seen_camera`; null where the address named none). Nothing reads
    them to derive the surface: they say afterwards which camera and viewport a grid was read
    in, which section 179's two reads of one house could not."""
    return {"viewport_px": [layout.width, layout.viewport_height], "camera_seen": [before, after]}


def seen_camera(address: str) -> dict[str, float] | None:
    """The camera a page address names (:func:`basis.capture.camera.parse`) as the record keeps
    it, None when it names none. EVAL_REPORT 183: two reads of one house (sections 176 and 179)
    differed by a scale of 0.726, which is 900 / 1240 and also 120 / 165.33 (the straight-down
    view's range), so the record keeps where the page says the camera was when the grid was
    read, to tell a camera that did not arrive from a viewport of another size."""
    from basis.capture.camera import parse

    cam = parse(address)
    if cam is None:
        return None
    return {
        "lat": cam.lat,
        "lon": cam.lon,
        "alt_m": cam.alt_m,
        "range_m": cam.range_m,
        "fov_deg": cam.fov_deg,
        "heading_deg": cam.heading_deg,
        "tilt_deg": cam.tilt_deg,
    }


def heights_picture(rec: dict[str, Any]) -> bytes:
    """The grid as a picture (blocking): each point's height above the grid's lowest tenth in
    grey (darker is higher, black at 12 m), unread points red, the pin's point outlined; a JPEG
    for the step's pictures."""
    from PIL import Image, ImageDraw

    readings = rec.get("readings") or []
    values = sorted(r[2] for r in readings if r[2] is not None)
    low = values[len(values) // 10] if values else 0.0
    ii = [r[0] for r in readings] or [0]
    jj = [r[1] for r in readings] or [0]
    i0, j0 = min(ii), min(jj)
    cols, rows = max(ii) - i0 + 1, max(jj) - j0 + 1
    cell = max(4, 540 // max(cols, rows))
    image = Image.new("RGB", (cols * cell, rows * cell), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    for i, j, h in readings:
        x0, y0 = (i - i0) * cell, (rows - 1 - (j - j0)) * cell
        if h is None:
            fill: tuple[int, int, int] = (200, 40, 40)
        else:
            above = max(0.0, min(12.0, float(h) - low))
            shade = int(235 - above * 18)
            fill = (shade, shade, shade)
        draw.rectangle((x0, y0, x0 + cell - 1, y0 + cell - 1), fill=fill)
    pi, pj = 0, 0
    lat, lon, step = rec.get("lat"), rec.get("lon"), rec.get("step_m")
    plat, plon = rec.get("pin_lat"), rec.get("pin_lon")
    if (
        isinstance(lat, int | float)
        and isinstance(lon, int | float)
        and isinstance(plat, int | float)
        and isinstance(plon, int | float)
        and isinstance(step, int | float)
        and step > 0
    ):
        north = math.radians(plat - lat) * 6_371_008.8
        east = math.radians(plon - lon) * 6_371_008.8 * math.cos(math.radians(lat))
        pi, pj = round(east / step), round(north / step)
    px, py = (pi - i0) * cell, (rows - 1 - (pj - j0)) * cell
    draw.rectangle((px, py, px + cell - 1, py + cell - 1), outline=(30, 90, 200), width=2)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=88)
    return buffer.getvalue()


__all__ = [
    "GROW_M",
    "HALF_M",
    "MAX_HALF_M",
    "MAX_SHIFT_M",
    "RANGE_M",
    "STEP_M",
    "Point",
    "at",
    "band",
    "camera",
    "centred",
    "grid",
    "heights_picture",
    "parse_height",
    "read_strip",
    "read_strips",
    "record",
    "strip_box",
]
