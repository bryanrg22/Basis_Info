"""A street-level panorama as the page receives it, and the geometry to measure on it
(EVAL_REPORT 145).

**The metadata** (:func:`read_meta`). The viewer's ``/maps/photometa/v1`` answer (JSON after a
``)]}'`` line) carries, for the panorama it shows (positions found on 2026-12-15 and checked on
every capture of the harness; the service does not document them, so :func:`read_meta` refuses
an answer that does not have them rather than guess):

* ``[1][0][1][1]`` the panorama id; ``[1][0][2][2]`` its full size (height, width);
* ``[1][0][5][0][1]`` where the camera was: latitude and longitude (WGS 84), an elevation in
  metres (the first; the third is 30-odd metres less, read as height above the ellipsoid), and
  the camera's heading, tilt and roll in degrees (tilt 90 is level);
* ``[1][0][6][7]`` the year and month the imagery was taken;
* ``[1][0][5][0][8]`` older imagery at the same place (an index into the list below, a year and
  a month);
* ``[1][0][5][0][3][0]`` the panoramas along the street (id, position, elevation, heading,
  tilt, roll);
* ``[1][0][5][0][5][1][2]`` the depth map, base64, in the layout read by the open
  GSVPanoDepth.js and ``streetlevel`` decoders: an 8-byte header (header size, number of planes,
  width, height, offset), one plane index a cell on a 512 x 256 grid, then each plane's unit
  normal and distance (four float32).

**The geometry.** The tiles are an equirectangular image: column ``u`` (0 to 1, left to right)
is the heading ``heading + (u - 0.5) * 360`` in the camera's frame, row ``v`` (0 to 1, top to
bottom) the elevation ``90 - v * 180``. The camera is not level: its frame is turned by the
roll about the forward axis and then by ``tilt - 90`` about the right axis, then by the
heading to east-north-up (:func:`camera_to_enu`). That order and those signs are the ones under
which the depth map's walls land on the lidar (EVAL_REPORT 145.2: a median 0.68 m against
1.6 m for the mirrored reading) and a rendered view's verticals stand vertical.

The depth map's cell ``(x, y)`` is the image's ``(u, v) = ((x + 0.5) / 512, (y + 0.5) / 256)``;
its distance along that ray is ``|d / (n . r)|`` with ``r`` in the decoders' own frame
(:func:`depth_grid`), so only the distance is used and the ray is the image's.

Everything here is pure and deterministic; nothing calls the network.
"""

from __future__ import annotations

import base64
import json
import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

import numpy as np
from numpy.typing import NDArray

DEPTH_HEADER: Final = struct.Struct("<BHHHB")


class MetaError(ValueError):
    """The metadata does not have a field the measuring needs."""


@dataclass(frozen=True, slots=True)
class Neighbour:
    id: str
    lat: float
    lon: float
    elevation_m: float | None
    heading: float | None
    tilt: float | None
    roll: float | None


@dataclass(frozen=True, slots=True)
class Depth:
    """The depth map: ``index`` (rows top to bottom, 256 x 512) into ``planes`` (normal x, y,
    z, distance; plane 0 is the sky)."""

    index: NDArray[np.uint8]
    planes: NDArray[np.float32]

    @property
    def shape(self) -> tuple[int, int]:
        return (int(self.index.shape[0]), int(self.index.shape[1]))


@dataclass(frozen=True, slots=True)
class Meta:
    pano_id: str
    width: int
    height: int
    lat: float
    lon: float
    elevation_m: float
    ellipsoid_m: float | None
    heading: float
    tilt: float
    roll: float
    date: tuple[int, int] | None
    history: tuple[tuple[int, int, int], ...] = ()  # (index into neighbours, year, month)
    neighbours: tuple[Neighbour, ...] = ()
    depth: Depth | None = None
    address: str | None = None
    extra: dict[str, str] = field(default_factory=dict)

    def history_dates(self) -> list[tuple[int, int]]:
        return sorted({(y, m) for _, y, m in self.history}, reverse=True)


def _json(raw: bytes) -> object:
    text = raw.decode("utf-8", "replace")
    if text.startswith(")]}'"):
        text = text[text.index("\n") + 1 :]
    return json.loads(text)


def _b64(text: str) -> bytes:
    text = text.replace("-", "+").replace("_", "/")
    return base64.b64decode(text + "=" * (-len(text) % 4))


def decode_depth(blob: str) -> Depth:
    """The depth map from its base64 text (module docstring)."""
    data = _b64(blob)
    if len(data) < DEPTH_HEADER.size:
        raise MetaError("depth map shorter than its header")
    header, planes, width, height, offset = DEPTH_HEADER.unpack_from(data)
    if header != DEPTH_HEADER.size or width <= 0 or height <= 0:
        raise MetaError(f"depth header {header}, {width} x {height}: not the known layout")
    need = offset + width * height + planes * 16
    if len(data) < need:
        raise MetaError(f"depth map is {len(data)} bytes, its header needs {need}")
    index = np.frombuffer(data, np.uint8, width * height, offset).reshape(height, width)
    table = np.frombuffer(data, np.float32, planes * 4, offset + width * height).reshape(planes, 4)
    if int(index.max(initial=0)) >= planes:
        raise MetaError("depth map indexes a plane it does not list")
    return Depth(index.copy(), table.copy())


def read_meta(raw: bytes) -> Meta:
    """The panorama's metadata from the page's ``photometa/v1`` answer."""
    try:
        data = _json(raw)
        root = data[1][0]  # type: ignore[index]
        pano_id = str(root[1][1])
        height, width = int(root[2][2][0]), int(root[2][2][1])
        place = root[5][0]
        lat, lon = float(place[1][0][2]), float(place[1][0][3])
        elevation = float(place[1][1][0])
        ellipsoid = place[1][1][2]
        heading, tilt, roll = (float(v) for v in place[1][2][:3])
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise MetaError(f"metadata without a position or orientation: {exc}") from exc
    date = None
    try:
        y, m = root[6][7][:2]
        date = (int(y), int(m))
    except (IndexError, TypeError, ValueError):
        pass
    neighbours: list[Neighbour] = []
    try:
        for n in place[3][0] or []:
            try:
                ori = n[2][2] if len(n[2]) > 2 and n[2][2] else [None, None, None]
                neighbours.append(
                    Neighbour(
                        str(n[0][1]),
                        float(n[2][0][2]),
                        float(n[2][0][3]),
                        None if n[2][1] is None else float(n[2][1][0]),
                        ori[0],
                        ori[1],
                        ori[2],
                    )
                )
            except (IndexError, TypeError, ValueError):
                continue
    except (IndexError, TypeError):
        pass
    history: list[tuple[int, int, int]] = []
    try:
        for e in place[8] or []:
            try:
                history.append((int(e[0]), int(e[1][0]), int(e[1][1])))
            except (IndexError, TypeError, ValueError):
                continue
    except (IndexError, TypeError):
        pass
    depth = None
    try:
        blob = place[5][1][2]
        if isinstance(blob, str) and blob:
            depth = decode_depth(blob)
    except (IndexError, TypeError):
        pass
    address = None
    try:
        address = str(root[3][2][0][0])
    except (IndexError, TypeError):
        pass
    return Meta(
        pano_id,
        width,
        height,
        lat,
        lon,
        elevation,
        None if ellipsoid is None else float(ellipsoid),
        heading,
        tilt,
        roll,
        date,
        tuple(history),
        tuple(neighbours),
        depth,
        address,
    )


# ------------------------------------------------------------------ rotations


def _rx(a: float) -> NDArray[np.float64]:
    c, s = math.cos(a), math.sin(a)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])


def _ry(a: float) -> NDArray[np.float64]:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])


def camera_to_enu(
    heading: float, tilt: float, roll: float, heading_offset: float = 0.0
) -> NDArray[np.float64]:
    """The rotation from the raw panorama's frame (x right, y forward, z up) to east, north,
    up (module docstring). ``heading_offset`` turns it further, for a fitted correction."""
    level = _ry(math.radians(roll)) @ _rx(math.radians(tilt - 90.0))
    h = math.radians(heading + heading_offset)
    turn = np.array(
        [[math.cos(h), math.sin(h), 0.0], [-math.sin(h), math.cos(h), 0.0], [0.0, 0.0, 1.0]]
    )
    return turn @ level


def uv_to_enu(
    meta: Meta, u: NDArray[np.float64] | float, v: NDArray[np.float64] | float, dh: float = 0.0
) -> NDArray[np.float64]:
    """Unit east-north-up rays of image points (``u``, ``v`` in 0..1)."""
    yaw = np.radians(np.asarray(u, dtype=np.float64) * 360.0 - 180.0)
    pitch = np.radians(90.0 - np.asarray(v, dtype=np.float64) * 180.0)
    cam = np.stack(
        [np.cos(pitch) * np.sin(yaw), np.cos(pitch) * np.cos(yaw), np.sin(pitch)], axis=-1
    )
    out: NDArray[np.float64] = cam @ camera_to_enu(meta.heading, meta.tilt, meta.roll, dh).T
    return out


def enu_to_uv(
    meta: Meta, ray: NDArray[np.float64], dh: float = 0.0
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """The image point (``u``, ``v``) of east-north-up directions (any length)."""
    cam = np.asarray(ray, dtype=np.float64) @ camera_to_enu(meta.heading, meta.tilt, meta.roll, dh)
    norm = np.linalg.norm(cam, axis=-1)
    yaw = np.degrees(np.arctan2(cam[..., 0], cam[..., 1]))
    pitch = np.degrees(np.arcsin(np.clip(cam[..., 2] / norm, -1.0, 1.0)))
    return (yaw + 180.0) / 360.0, (90.0 - pitch) / 180.0


def elevation_deg(ray: Sequence[float] | NDArray[np.float64]) -> float:
    """A ray's angle above the horizontal."""
    e, n, up = (float(c) for c in ray[:3])
    return math.degrees(math.atan2(up, math.hypot(e, n)))


def azimuth_deg(ray: Sequence[float] | NDArray[np.float64]) -> float:
    """A ray's compass heading."""
    e, n = float(ray[0]), float(ray[1])
    return math.degrees(math.atan2(e, n)) % 360.0


# ------------------------------------------------------------------ the depth map


def depth_grid(depth: Depth) -> NDArray[np.float64]:
    """Metres along each cell's ray (``inf`` for the sky), rows top to bottom."""
    h, w = depth.shape
    ys, xs = np.mgrid[0:h, 0:w]
    theta = (h - ys - 0.5) / h * np.pi
    phi = (w - xs - 0.5) / w * 2.0 * np.pi + np.pi / 2.0
    ray = np.stack(
        [np.sin(theta) * np.cos(phi), np.sin(theta) * np.sin(phi), np.cos(theta)], axis=-1
    )
    plane = depth.planes[depth.index]
    with np.errstate(divide="ignore", invalid="ignore"):
        dist = np.abs(plane[..., 3] / np.einsum("ijk,ijk->ij", ray, plane[..., :3]))
    dist = np.where(depth.index == 0, np.inf, dist)
    return np.asarray(dist, dtype=np.float64)


def depth_at(depth: Depth, u: float, v: float) -> float:
    """Metres along the ray through image point (``u``, ``v``); ``inf`` for the sky."""
    h, w = depth.shape
    x = min(w - 1, max(0, int(u * w)))
    y = min(h - 1, max(0, int(v * h)))
    return float(depth_grid_cell(depth, x, y))


def depth_grid_cell(depth: Depth, x: int, y: int) -> float:
    h, w = depth.shape
    p = int(depth.index[y, x])
    if p == 0:
        return math.inf
    theta = (h - y - 0.5) / h * math.pi
    phi = (w - x - 0.5) / w * 2.0 * math.pi + math.pi / 2.0
    ray = (math.sin(theta) * math.cos(phi), math.sin(theta) * math.sin(phi), math.cos(theta))
    n = depth.planes[p]
    dot = ray[0] * n[0] + ray[1] * n[1] + ray[2] * n[2]
    return math.inf if dot == 0 else abs(float(n[3]) / dot)


def ground_plane(depth: Depth, max_tilt_deg: float = 10.0) -> tuple[float, bool] | None:
    """The camera's height above the ground under it, from the depth map, and whether it was
    measured: the distance of the near-horizontal plane that covers the most cells in the
    bottom eighth of the sphere (the road under the car). None when no such plane covers a
    quarter of those cells.

    Some panoramas carry a ground plane at exactly 2.5 m, exactly level (and a visitor's photo
    sphere one at exactly 3.0 m, slightly tilted): a value written in, not fitted to the road
    (the fitted ones read 1.85 to 2.45 m to the float's last digits, EVAL_REPORT 145.2). A
    distance of exactly 2.5 or 3.0 comes back with ``False``."""
    h, _w = depth.shape
    bottom = depth.index[h - h // 8 :]
    best: tuple[int, float, bool] | None = None
    for p in np.unique(bottom):
        if p == 0:
            continue
        n = depth.planes[int(p)]
        if abs(float(n[2])) < math.cos(math.radians(max_tilt_deg)):
            continue
        cells = int((bottom == p).sum())
        if best is None or cells > best[0]:
            written = float(n[3]) in (2.5, 3.0)
            best = (cells, abs(float(n[3])), not written)
    if best is None or best[0] < bottom.size / 4:
        return None
    return best[1], best[2]


def ground_plane_height(depth: Depth, max_tilt_deg: float = 10.0) -> float | None:
    """The measured camera height (:func:`ground_plane`); None where the plane was written in."""
    got = ground_plane(depth, max_tilt_deg)
    return None if got is None or not got[1] else got[0]


# ------------------------------------------------------------------ a level view


@dataclass(frozen=True, slots=True)
class View:
    """A level pinhole view rendered from the panorama: ``heading`` and ``pitch`` of its
    centre, horizontal field of view, size in pixels."""

    heading: float
    pitch: float
    fov_deg: float
    width: int
    height: int

    @property
    def focal(self) -> float:
        return (self.width / 2.0) / math.tan(math.radians(self.fov_deg) / 2.0)

    def axes(self) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
        h, p = math.radians(self.heading), math.radians(self.pitch)
        fwd = np.array([math.sin(h) * math.cos(p), math.cos(h) * math.cos(p), math.sin(p)])
        right = np.array([math.cos(h), -math.sin(h), 0.0])
        up = np.cross(right, fwd)
        return fwd, right, up

    def ray(self, x: float, y: float) -> NDArray[np.float64]:
        """The unit east-north-up ray through pixel (``x``, ``y``) (pixel centres at .5)."""
        fwd, right, up = self.axes()
        d = fwd * self.focal + right * (x - self.width / 2.0) - up * (y - self.height / 2.0)
        out: NDArray[np.float64] = d / np.linalg.norm(d)
        return out

    def pixel(self, enu: NDArray[np.float64]) -> tuple[NDArray[np.float64], NDArray[np.bool_]]:
        """Pixels of east-north-up points relative to the camera, and which are in front."""
        fwd, right, up = self.axes()
        p = np.asarray(enu, dtype=np.float64)
        z = p @ fwd
        with np.errstate(divide="ignore", invalid="ignore"):
            x = self.width / 2.0 + self.focal * (p @ right) / z
            y = self.height / 2.0 - self.focal * (p @ up) / z
        return np.stack([x, y], axis=-1), z > 0


def render(meta: Meta, pano: NDArray[np.uint8], view: View, dh: float = 0.0) -> NDArray[np.uint8]:
    """The view's pixels sampled (nearest) from the equirectangular image ``pano`` (rows top
    to bottom, any size covering the whole sphere). CPU work: call it on a thread in a
    service."""
    xs, ys = np.meshgrid(np.arange(view.width) + 0.5, np.arange(view.height) + 0.5)
    fwd, right, up = view.axes()
    d = (
        fwd[None, None, :] * view.focal
        + right[None, None, :] * (xs - view.width / 2.0)[..., None]
        - up[None, None, :] * (ys - view.height / 2.0)[..., None]
    )
    u, v = enu_to_uv(meta, d, dh)
    ph, pw = pano.shape[:2]
    px = np.clip((u * pw).astype(np.int64), 0, pw - 1)
    py = np.clip((v * ph).astype(np.int64), 0, ph - 1)
    out: NDArray[np.uint8] = pano[py, px]
    return out


# ------------------------------------------------------------------ local frame


def local_m(lat0: float, lon0: float, lat: float, lon: float) -> tuple[float, float]:
    """Metres east and north of (``lat0``, ``lon0``) (equirectangular, exact to millimetres
    over the hundred metres a house's street spans)."""
    r = 6_371_008.8
    east = math.radians(lon - lon0) * r * math.cos(math.radians((lat + lat0) / 2.0))
    north = math.radians(lat - lat0) * r
    return east, north


def ray_hits_ring(
    origin: tuple[float, float], azimuth: float, ring: Sequence[tuple[float, float]]
) -> float | None:
    """The horizontal distance from ``origin`` along compass ``azimuth`` to the nearest edge of
    the closed ``ring`` (metres in one frame); None when the ray misses it."""
    a = math.radians(azimuth)
    dx, dy = math.sin(a), math.cos(a)
    best: float | None = None
    pts = list(ring)
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    for i, p in enumerate(pts):
        q = pts[(i + 1) % len(pts)]
        ex, ey = q[0] - p[0], q[1] - p[1]
        den = dx * (-ey) - dy * (-ex)
        if abs(den) < 1e-12:
            continue
        rx, ry = p[0] - origin[0], p[1] - origin[1]
        t = (rx * (-ey) - ry * (-ex)) / den
        s = (dx * ry - dy * rx) / den
        if t > 0 and 0.0 <= s <= 1.0 and (best is None or t < best):
            best = t
    return best


def triangulate(
    p1: tuple[float, float], az1: float, p2: tuple[float, float], az2: float
) -> tuple[float, float, float] | None:
    """Where two horizontal rays cross: the point and its distance from ``p1``; None when they
    are within 2 degrees of parallel or cross behind either camera."""
    a1, a2 = math.radians(az1), math.radians(az2)
    d1 = (math.sin(a1), math.cos(a1))
    d2 = (math.sin(a2), math.cos(a2))
    den = d1[0] * (-d2[1]) - d1[1] * (-d2[0])
    if abs(den) < math.sin(math.radians(2.0)):
        return None
    rx, ry = p2[0] - p1[0], p2[1] - p1[1]
    t1 = (rx * (-d2[1]) - ry * (-d2[0])) / den
    t2 = (d1[0] * ry - d1[1] * rx) / den
    if t1 <= 0 or t2 <= 0:
        return None
    return (p1[0] + t1 * d1[0], p1[1] + t1 * d1[1], t1)
