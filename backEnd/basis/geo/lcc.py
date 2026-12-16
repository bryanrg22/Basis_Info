"""Lambert Conformal Conic coordinates to longitude and latitude and back (EVAL_REPORT 155).

The third public lidar source (:mod:`basis.geo.usgs_tiles`) reads USGS work-unit tiles in the
coordinate system each was delivered in. Most are a UTM zone (:mod:`basis.geo.tm`); the rest
are a State Plane zone, and every State Plane zone of the states that source is for (Montana,
Washington, Idaho's west, North Dakota, Tennessee) is a Lambert Conformal Conic projection with
two standard parallels. This module is that projection and nothing else.

**The method** is the one EPSG Guidance Note 7-2 gives for Lambert Conic Conformal (2SP),
coordinate operation method 9802: closed formulas forward, and the latitude found by the
fixed-point iteration the note gives for the inverse (it converges to machine precision in a
handful of passes at these latitudes). Checked against the note's own worked example (Texas
South Central on Clarke 1866, to 0.01 US survey foot) and by a round trip:
``tests/unit/geo/test_lcc.py``.

:func:`parse` reads the parameters from a tile's well-known text (the older form, the 2019
form and the ESRI names); it answers ``None`` for anything that is not a two-parallel Lambert
projection with a known linear unit, and the caller refuses the tile.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Final

import numpy as np

from basis.geo import tm

Array = tm.Array


@dataclass(frozen=True, slots=True)
class Projection:
    """One Lambert Conformal Conic (2SP) projection. Angles in degrees; false easting and
    northing in the projection's own linear unit, ``unit_m`` metres long."""

    lat1: float
    lat2: float
    lat0: float  # latitude of the false origin
    lon0: float  # longitude of the false origin
    false_easting: float = 0.0
    false_northing: float = 0.0
    unit_m: float = 1.0
    a: float = tm.GRS80_A
    inverse_f: float = tm.GRS80_INVERSE_F


@dataclass(frozen=True, slots=True)
class _Cone:
    e: float
    n: float
    af: float  # a times F, in metres
    r0: float  # the radius at the false origin, in metres


def _m(phi: float, e: float) -> float:
    return math.cos(phi) / math.sqrt(1.0 - (e * math.sin(phi)) ** 2)


def _t(phi: Array | float, e: float) -> Array:
    p = np.asarray(phi, dtype=np.float64)
    s = e * np.sin(p)
    return np.tan(np.pi / 4.0 - p / 2.0) / ((1.0 - s) / (1.0 + s)) ** (e / 2.0)


def _cone(p: Projection) -> _Cone:
    f = 1.0 / p.inverse_f
    e = math.sqrt(f * (2.0 - f))
    phi1, phi2, phi0 = (math.radians(v) for v in (p.lat1, p.lat2, p.lat0))
    m1, m2 = _m(phi1, e), _m(phi2, e)
    t1, t2, t0 = (float(_t(v, e)) for v in (phi1, phi2, phi0))
    if abs(phi1 - phi2) < 1e-12:
        n = math.sin(phi1)
    else:
        n = (math.log(m1) - math.log(m2)) / (math.log(t1) - math.log(t2))
    big_f = m1 / (n * t1**n)
    af = p.a * big_f
    return _Cone(e=e, n=n, af=af, r0=af * t0**n)


def forward(lon: Array | float, lat: Array | float, p: Projection) -> tuple[Array, Array]:
    """Easting and northing (the projection's unit) of longitude and latitude in degrees."""
    c = _cone(p)
    phi = np.radians(np.asarray(lat, dtype=np.float64))
    r = c.af * _t(phi, c.e) ** c.n
    theta = c.n * np.radians(np.asarray(lon, dtype=np.float64) - p.lon0)
    east = p.false_easting + r * np.sin(theta) / p.unit_m
    north = p.false_northing + (c.r0 - r * np.cos(theta)) / p.unit_m
    return east, north


def inverse(east: Array | float, north: Array | float, p: Projection) -> tuple[Array, Array]:
    """Longitude and latitude in degrees of an easting and northing (the projection's unit)."""
    c = _cone(p)
    de = (np.asarray(east, dtype=np.float64) - p.false_easting) * p.unit_m
    dn = c.r0 - (np.asarray(north, dtype=np.float64) - p.false_northing) * p.unit_m
    sign = 1.0 if c.n > 0 else -1.0
    r = sign * np.sqrt(de * de + dn * dn)
    t = (r / c.af) ** (1.0 / c.n)
    theta = np.arctan2(sign * de, sign * dn)
    phi = np.pi / 2.0 - 2.0 * np.arctan(t)
    for _ in range(12):
        s = c.e * np.sin(phi)
        phi = np.pi / 2.0 - 2.0 * np.arctan(t * ((1.0 - s) / (1.0 + s)) ** (c.e / 2.0))
    lon = p.lon0 + np.degrees(theta / c.n)
    return lon, np.degrees(phi)


_NAMES: Final[dict[str, str]] = {
    "standard_parallel_1": "lat1",
    "latitude of 1st standard parallel": "lat1",
    "standard_parallel_2": "lat2",
    "latitude of 2nd standard parallel": "lat2",
    "latitude_of_origin": "lat0",
    "latitude of false origin": "lat0",
    "central_meridian": "lon0",
    "longitude of false origin": "lon0",
    "false_easting": "false_easting",
    "easting at false origin": "false_easting",
    "false_northing": "false_northing",
    "northing at false origin": "false_northing",
    "scale_factor": "k0",
}
_PARAMETER: Final = re.compile(r'PARAMETER\s*\[\s*"([^"]+)"\s*,\s*' + tm._NUMBER, re.IGNORECASE)
_SPHEROID: Final = tm._SPHEROID
_UNIT: Final = tm._UNIT


def parse(wkt: str) -> Projection | None:
    """The projection a tile's well-known text names, or ``None`` when it is not a
    two-parallel Lambert Conformal Conic, a parameter is missing, a scale factor other than one
    is named (the one-parallel form, not read), or its linear unit is not one of
    :data:`basis.geo.tm.UNITS_M`."""
    text = tm._horizontal(wkt)
    if not re.search(r"Lambert[_ ]Conic[_ ]Conformal|Lambert[_ ]Conformal[_ ]Conic", text, re.I):
        return None
    if re.search(r"1SP", text, re.IGNORECASE):
        return None
    values: dict[str, float] = {}
    for name, number in _PARAMETER.findall(text):
        key = _NAMES.get(name.strip().lower())
        if key is not None:
            values[key] = float(number)
    if not {"lat1", "lat2", "lat0", "lon0", "false_easting", "false_northing"} <= set(values):
        return None
    if abs(values.get("k0", 1.0) - 1.0) > 1e-12:
        return None
    spheroid = _SPHEROID.search(text)
    if spheroid is None:
        return None
    a, inverse_f = float(spheroid.group(1)), float(spheroid.group(2))
    if a <= 0 or inverse_f <= 1:
        return None
    unit_m: float | None = None
    for name, number in _UNIT.findall(text):
        known = tm.UNITS_M.get(name.strip().lower())
        if known is not None and abs(known - float(number)) < 1e-9:
            unit_m = known
    if unit_m is None:
        return None
    return Projection(
        lat1=values["lat1"],
        lat2=values["lat2"],
        lat0=values["lat0"],
        lon0=values["lon0"],
        false_easting=values["false_easting"],
        false_northing=values["false_northing"],
        unit_m=unit_m,
        a=a,
        inverse_f=inverse_f,
    )
