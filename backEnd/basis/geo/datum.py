"""Where the public lidar's points are on the pictures' datum (EVAL_REPORT 128.2 and 129.1).

The federal lidar (USGS 3DEP) is collected on NAD 83(2011). The tiles :mod:`basis.geo.lidar`
reads are the same points re-projected to Web Mercator, and the re-projection leaves every
point where NAD 83 put it (NAD 83 treated as WGS 84, the usual "ballpark" step). Every picture
Basis shows (the viewer's imagery, the government orthophotos as the map servers place them,
an engineer's pin) is on WGS 84, which follows ITRF. One physical point has different numbers
in the two frames: about a metre across the conterminous United States, with a direction that
changes with longitude.

:func:`nad83_minus_itrf_m` is the published 14-parameter transformation ITRF2008 to
NAD 83(2011) (C. Pearson and R. Snay, "Introducing HTDP 3.1 to transform coordinates across
time and spatial reference frames", GPS Solutions 17, 2013; the one the National Geodetic
Survey's HTDP applies), evaluated at a place and an epoch: the east and north metres by which
a point's NAD 83(2011) position exceeds its ITRF2008 position. Points drawn with their NAD 83
numbers on a WGS 84 picture sit that far from where they are, so :func:`lidar_shift_m`, the
move that puts them right, is its negative.

**What was measured** (section 128.2; 33 houses with a county's own roof outlines): the lidar
outline sat 1.05 m south of the outlines; the published difference there is 0.97 m; moved by
it, the outline's overlap with the truth rose from 0.745 to 0.805 (paired, 95 % +-0.011) with
nothing fitted, and three independent pictures showed the same offset. The cause (that the
tile producer applied no datum transformation) is supported at two sites and not read from the
producer's own pipeline.

**The epoch.** NAD 83 is fixed to the North American plate and ITRF is not, so the difference
grows by the plate's motion, 1 to 2.5 cm a year. :data:`EPOCH` is the one the measurement used;
a picture georeferenced ten years either side of it is 10 to 25 cm from this figure, under
the outline's own error (0.56 m).

**Where it applies.** NAD 83(2011) is the frame of the conterminous states, Alaska, Puerto
Rico and the U.S. Virgin Islands. Hawaii and the Pacific territories are on NAD 83(PA11) and
NAD 83(MA11), which have other parameters and were not measured: :func:`covers` is false
there and nothing is moved.
"""

from __future__ import annotations

import math
from typing import Final

EPOCH: Final = 2020.0

# GRS 80, the ellipsoid of NAD 83 (WGS 84's differs by 0.1 mm in the polar axis).
_A: Final = 6378137.0
_F: Final = 1 / 298.257222101
_MAS: Final = math.radians(1 / 3_600_000)
# ITRF2008 -> NAD 83(2011) at 1997.0, and the yearly rates: translations in metres, rotations
# in milliarcseconds, scale in parts per billion (Pearson and Snay 2013).
_T: Final = ((0.99343, 0.00079), (-1.90331, -0.00060), (-0.52655, -0.00134))
_R: Final = ((25.91467, 0.06667), (9.42645, -0.75744), (11.59935, -0.05133))
_S: Final = (1.71504, -0.10201)


def nad83_minus_itrf_m(lat: float, lon: float, epoch: float = EPOCH) -> tuple[float, float]:
    """East and north metres: the NAD 83(2011) position of a point less its ITRF2008 (WGS 84)
    position, at ``epoch`` (a decimal year)."""
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError(f"not a point on the globe: {lat}, {lon}")
    dt = epoch - 1997.0
    tx, ty, tz = (t + rate * dt for t, rate in _T)
    rx, ry, rz = ((r + rate * dt) * _MAS for r, rate in _R)
    s = (_S[0] + _S[1] * dt) * 1e-9
    la, lo = math.radians(lat), math.radians(lon)
    e2 = _F * (2 - _F)
    n = _A / math.sqrt(1 - e2 * math.sin(la) ** 2)
    x, y, z = (
        n * math.cos(la) * math.cos(lo),
        n * math.cos(la) * math.sin(lo),
        n * (1 - e2) * math.sin(la),
    )
    dx = tx + s * x + (1 + s) * (rz * y - ry * z)
    dy = ty + s * y + (1 + s) * (-rz * x + rx * z)
    dz = tz + s * z + (1 + s) * (ry * x - rx * y)
    east = -math.sin(lo) * dx + math.cos(lo) * dy
    north = -math.sin(la) * math.cos(lo) * dx - math.sin(la) * math.sin(lo) * dy + math.cos(la) * dz
    return east, north


def covers(lat: float, lon: float) -> bool:
    """Whether the point is where NAD 83(2011) is the frame: North America and the Caribbean
    between 170 and 60 degrees west. Hawaii (south of 30 north, west of 140 west) and the
    Pacific beyond 170 west are on other realizations."""
    if not (-170.0 <= lon <= -60.0 and 17.0 <= lat <= 72.0):
        return False
    return not (lat < 30.0 and lon < -140.0)


def lidar_shift_m(lat: float, lon: float, epoch: float = EPOCH) -> tuple[float, float]:
    """East and north metres to move a lidar point by so it sits on WGS 84: the negative of
    :func:`nad83_minus_itrf_m`, and ``(0.0, 0.0)`` where :func:`covers` is false."""
    if not covers(lat, lon):
        return (0.0, 0.0)
    east, north = nad83_minus_itrf_m(lat, lon, epoch)
    return (-east, -north)
