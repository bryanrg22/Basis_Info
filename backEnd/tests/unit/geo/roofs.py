"""Synthetic roofs of known shape for the outline tests (EVAL_REPORT 139): flat roofs 5 m up
on flat ground, drawn in the building's own frame and turned by any angle, so the true area,
perimeter and corner count of each are known exactly. Points are scattered at random, as a
scan's are, at a density a square metre; ``striped`` lays them on flight lines instead."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from basis.geo import lidar, shell
from basis.geo.geometry import to_mercator

from .test_parcels_and_lidar import LAT, LON

K = math.cos(math.radians(LAT))
CX, CY = to_mercator(LON, LAT)
Array = NDArray[np.float64]
Inside = Callable[[Array, Array], NDArray[np.bool_]]


@dataclass(frozen=True)
class Roof:
    """A roof in its own frame (metres): where it is, and what its outline truly measures."""

    name: str
    inside: Inside
    area: float
    perimeter: float
    corners: int | None  # None: a curved edge has no corner count


def box(u0: float, u1: float, v0: float, v1: float) -> Inside:
    return lambda u, v: (u >= u0) & (u <= u1) & (v >= v0) & (v <= v1)


def either(*parts: Inside) -> Inside:
    def inside(u: Array, v: Array) -> NDArray[np.bool_]:
        out = parts[0](u, v)
        for part in parts[1:]:
            out = out | part(u, v)
        return out

    return inside


def less(whole: Inside, hole: Inside) -> Inside:
    return lambda u, v: whole(u, v) & ~hole(u, v)


def turned_box(at: tuple[float, float], size: tuple[float, float], deg: float) -> Inside:
    """A rectangle ``size`` centred ``at``, turned ``deg`` degrees in the building's frame."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))

    def inside(u: Array, v: Array) -> NDArray[np.bool_]:
        du, dv = u - at[0], v - at[1]
        a, b = c * du + s * dv, -s * du + c * dv
        return (np.abs(a) <= size[0] / 2) & (np.abs(b) <= size[1] / 2)

    return inside


RECTANGLE = Roof("rectangle 16 x 10", box(-8, 8, -5, 5), 160.0, 52.0, 4)
L_SHAPE = Roof("L", less(box(-8, 8, -5, 5), box(0, 8, 0, 5)), 120.0, 52.0, 6)
T_SHAPE = Roof("T", either(box(-8, 8, 0, 5), box(-3, 3, -7, 0)), 122.0, 56.0, 8)
U_SHAPE = Roof("U", less(box(-8, 8, -6, 6), box(-3, 3, 0, 6)), 156.0, 68.0, 8)
COURTYARD = Roof("courtyard", less(box(-9, 9, -9, 9), box(-3, 3, -3, 3)), 324.0, 72.0, 4)
SMALL = Roof("shed 3 x 3", box(-1.5, 1.5, -1.5, 1.5), 9.0, 12.0, 4)
LARGE = Roof("hall 60 x 40", box(-30, 30, -20, 20), 2400.0, 200.0, 4)
#: A 14 x 10 block with a half-round end of radius 5 on its east side.
ROUND_WING = Roof(
    "round wing",
    either(box(-9, 5, -5, 5), lambda u, v: (u - 5) ** 2 + v**2 <= 25.0),
    140.0 + math.pi * 12.5,
    14 + 14 + 10 + math.pi * 5,
    None,
)
#: A 14 x 8 block and a 12 x 6 wing at 45 degrees to it, through the block's east end.
ANGLED_WING = Roof(
    "angled wing",
    either(box(-10, 4, -4, 4), turned_box((7.0, 5.0), (12.0, 6.0), 45.0)),
    float("nan"),
    float("nan"),
    None,
)
#: Two roofs 3 m apart (a house and its garage).
TWO_PIECES = Roof("two pieces", either(box(-8, 4, -5, 5), box(7, 12, -3, 3)), 120.0, 44.0, 4)
#: A terrace of four 6 m houses, each set 2 m forward or back of its neighbour.
ROW = Roof(
    "attached row",
    either(box(-12, -6, -5, 5), box(-6, 0, -3, 7), box(0, 6, -5, 5), box(6, 12, -3, 7)),
    240.0,
    2 * 24 + 2 * 10 + 6 * 2.0,
    16,
)


def scatter(
    roof: Roof,
    *,
    deg: float = 0.0,
    density: float = 6.0,
    seed: int = 1,
    half: float = 40.0,
    striped: float | None = None,
    centre: tuple[float, float] = (0.0, 0.0),
    height: float = 5.0,
) -> tuple[Array, Array, Array, NDArray[np.int64]]:
    """East, north, height and class of every point over ``2 * half`` metres square: roof
    points (class 6) where the roof is, turned ``deg`` and moved to ``centre``, ground
    elsewhere. ``striped``: the points lie on east-west flight lines that far apart."""
    rng = np.random.default_rng(seed)
    count = int((2 * half) ** 2 * density)
    e = rng.uniform(-half, half, count)
    if striped is None:
        n = rng.uniform(-half, half, count)
    else:
        lines = np.arange(-half + striped / 2, half, striped)
        n = rng.choice(lines, count) + rng.normal(0.0, 0.03, count)
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    de, dn = e - centre[0], n - centre[1]
    u, v = c * de + s * dn, -s * de + c * dn
    on = roof.inside(u, v)
    z = np.where(on, 100.0 + height, 100.0) + rng.normal(0.0, 0.02, count)
    cls = np.where(on, lidar.BUILDING, lidar.GROUND).astype(np.int64)
    return e, n, z, cls


def shell_points(
    e: Array, n: Array, z: Array, cls: NDArray[np.int64], *, project: str = ""
) -> shell.ShellPoints:
    ones = np.ones(e.size, dtype=np.int64)
    return shell.ShellPoints(CX + e / K, CY + n / K, z, cls, ones, ones, project)


def summary_points(e: Array, n: Array, z: Array, cls: NDArray[np.int64]) -> lidar.Points:
    return lidar.Points(CX + e / K, CY + n / K, z, cls)


def perimeter(ring: list[tuple[float, float]] | tuple[tuple[float, float], ...]) -> float:
    return sum(math.dist(ring[k], ring[(k + 1) % len(ring)]) for k in range(len(ring)))


def right_angles(ring: list[tuple[float, float]] | tuple[tuple[float, float], ...]) -> int:
    """How many corners turn 90 degrees, within 1."""
    count = 0
    m = len(ring)
    for k in range(m):
        a, b, c = ring[k - 1], ring[k], ring[(k + 1) % m]
        turn = math.degrees(
            math.atan2(c[1] - b[1], c[0] - b[0]) - math.atan2(b[1] - a[1], b[0] - a[0])
        )
        if abs(abs(math.remainder(turn, 360.0)) - 90.0) <= 1.0:
            count += 1
    return count
