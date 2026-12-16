"""The aerial 3D surface's heights round the pin, read under the pointer (EVAL_REPORT 176,
``CAPTURE_EARTH_SURFACE``, off by default).

The viewer prints at the right of its status bar the position and the height of whatever is
under the pointer ("39°05'37.72"N 94°25'21.47"W 316 m"): the 3D mesh where it has one (a roof,
a tree), the terrain elsewhere, in whole metres. Its measure tool's elevation profile does not
read the mesh (it read the terrain on 29 of 30 houses, section 176.2), so the capture reads the
status bar instead: the camera straight down over the pin at :data:`RANGE_M`, the pointer moved
to each point of a square grid :data:`STEP_M` apart out to :data:`HALF_M` metres from the pin,
the status bar's right part kept at each point (:meth:`CaptureBrowser.pointer_strips`), then
read by the same text reader as the imagery date (:mod:`basis.capture.imagery_date`, on a
thread). One camera move; no page load; no click.

:func:`record` is what the capture stores (``property_captures.surface``):
``readings`` ``[[i, j, metres or null], ...]`` with the point ``(i * step_m, j * step_m)``
metres east and north of the camera's target on its plane, the camera, the grid and how many
points were read. :func:`basis.geo.earth_surface.derive` reads it. Nothing is estimated here: a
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
#: The camera's distance from the pin: at 120 m over a 1240-pixel viewport a pixel is 6 cm,
#: and 13 m round the pin stays inside the middle third of the view (the mesh's least lean).
RANGE_M: Final = 120.0
#: The grid's spacing and its reach from the pin, in metres on the camera's target plane: 0.6 m
#: (section 176.4: 1.2 m drew the outline 2 to 4 % smaller on the synthetic roofs) out to 13 m,
#: so a house up to about 22 m across sits inside with ground round it; 45 x 45 points.
STEP_M: Final = 0.6
HALF_M: Final = 13.0
#: How long the pointer rests on a point before the status bar is kept (the readout follows the
#: pointer within one frame; 90 ms read 49 of 49 points on the trial, section 176.3).
PAUSE_S: Final = 0.09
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


def camera(centre: Camera) -> Camera:
    """The straight-down camera over the pin the grid is read in (the capture's terrain as its
    target altitude, :data:`RANGE_M` away)."""
    return Camera(centre.lat, centre.lon, centre.alt_m, RANGE_M, centre.fov_deg, 0.0, 0.0)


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
) -> dict[str, Any]:
    """What the capture stores (module doc)."""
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
        "target_alt_m": cam.alt_m,
        "range_m": cam.range_m,
        "fov_deg": cam.fov_deg,
        "pixel_size_m": round(layout.pixel_size_m(cam.range_m, cam.fov_deg), 6),
        "step_m": step_m,
        "unit": "m",
        "quantum_m": 1.0,
        "points": len(readings),
        "read": read,
        "seconds": round(seconds, 1),
        "readings": readings,
    }


def heights_picture(rec: dict[str, Any]) -> bytes:
    """The grid as a picture (blocking): each point's height above the grid's lowest tenth in
    grey, unread points red, the pin's point outlined; a JPEG for the step's pictures."""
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
    px, py = (0 - i0) * cell, (rows - 1 - (0 - j0)) * cell
    draw.rectangle((px, py, px + cell - 1, py + cell - 1), outline=(30, 90, 200), width=2)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=88)
    return buffer.getvalue()


__all__ = [
    "HALF_M",
    "RANGE_M",
    "STEP_M",
    "Point",
    "camera",
    "grid",
    "heights_picture",
    "parse_height",
    "read_strip",
    "read_strips",
    "record",
    "strip_box",
]
