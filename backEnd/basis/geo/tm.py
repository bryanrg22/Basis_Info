"""Transverse Mercator coordinates to longitude and latitude and back (EVAL_REPORT 137).

The federal lidar the product reads first (:mod:`basis.geo.lidar`) is served in Web Mercator.
The second public source (:mod:`basis.geo.noaa`) serves each dataset in its own projected
system, nearly always a UTM zone of NAD 83: a Transverse Mercator projection. This module is
that projection and nothing else, so no projection library is needed for one formula.

**The method** is the one EPSG Guidance Note 7-2 gives for Transverse Mercator (coordinate
operation method 9807, the "JHS formulas": the Krueger series in the third flattening ``n`` to
its fourth power, after Karney 2011, "Transverse Mercator with an accuracy of a few
nanometers"). It is exact to well under a millimetre within a zone and a few zones beyond,
unlike the older series in the eccentricity that degrade away from the central meridian.
Checked against the Ordnance Survey's worked example (*A Guide to Coordinate Systems in Great
Britain*: to 0.1 mm), Snyder's (USGS Professional Paper 1395: to its 0.1 m) and the meridian's
length by numerical integration: ``tests/unit/geo/test_tm.py``.

:func:`parse` reads the projection's parameters from the well-known text an Entwine dataset
carries (``ept.json``'s ``srs.wkt``); it answers ``None`` for anything that is not a Transverse
Mercator projection with a known linear unit, and the caller refuses the dataset. Arrays in,
arrays out: a tile's points are converted in one call.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Final

import numpy as np
from numpy.typing import NDArray

Array = NDArray[np.float64]

#: GRS 80, the ellipsoid of NAD 83 (every realisation).
GRS80_A: Final = 6378137.0
GRS80_INVERSE_F: Final = 298.257222101
#: Linear units a dataset's text may name, in metres. The US survey foot is 1200/3937 m.
UNITS_M: Final[dict[str, float]] = {
    "metre": 1.0,
    "meter": 1.0,
    "m": 1.0,
    "us survey foot": 1200.0 / 3937.0,
    "foot_us": 1200.0 / 3937.0,
    "us_foot": 1200.0 / 3937.0,
    "ussurveyfoot": 1200.0 / 3937.0,
    "foot": 0.3048,
    "international foot": 0.3048,
    "ft": 0.3048,
}


@dataclass(frozen=True, slots=True)
class Projection:
    """One Transverse Mercator projection. Angles in degrees; false easting and northing in
    the projection's own linear unit, ``unit_m`` metres long."""

    lon0: float
    lat0: float = 0.0
    k0: float = 0.9996
    false_easting: float = 500000.0
    false_northing: float = 0.0
    unit_m: float = 1.0
    a: float = GRS80_A
    inverse_f: float = GRS80_INVERSE_F


def utm(zone: int, *, south: bool = False) -> Projection:
    """The UTM zone (1 to 60) on GRS 80."""
    if not 1 <= zone <= 60:
        raise ValueError(f"no UTM zone {zone}")
    return Projection(lon0=-183.0 + 6.0 * zone, false_northing=10_000_000.0 if south else 0.0)


@dataclass(frozen=True, slots=True)
class _Series:
    b: float  # the rectifying radius
    e: float  # first eccentricity
    forward: tuple[float, float, float, float]
    inverse: tuple[float, float, float, float]


def _series(p: Projection) -> _Series:
    f = 1.0 / p.inverse_f
    n = f / (2.0 - f)
    n2, n3, n4 = n * n, n**3, n**4
    return _Series(
        b=p.a / (1.0 + n) * (1.0 + n2 / 4.0 + n4 / 64.0),
        e=math.sqrt(f * (2.0 - f)),
        forward=(
            n / 2.0 - 2.0 * n2 / 3.0 + 5.0 * n3 / 16.0 + 41.0 * n4 / 180.0,
            13.0 * n2 / 48.0 - 3.0 * n3 / 5.0 + 557.0 * n4 / 1440.0,
            61.0 * n3 / 240.0 - 103.0 * n4 / 140.0,
            49561.0 * n4 / 161280.0,
        ),
        inverse=(
            n / 2.0 - 2.0 * n2 / 3.0 + 37.0 * n3 / 96.0 - n4 / 360.0,
            n2 / 48.0 + n3 / 15.0 - 437.0 * n4 / 1440.0,
            17.0 * n3 / 480.0 - 37.0 * n4 / 840.0,
            4397.0 * n4 / 161280.0,
        ),
    )


def _origin_arc(p: Projection, s: _Series) -> float:
    """The meridian's length from the equator to the latitude of origin, in metres."""
    if p.lat0 == 0.0:
        return 0.0
    phi = math.radians(p.lat0)
    q = math.asinh(math.tan(phi)) - s.e * math.atanh(s.e * math.sin(phi))
    xi0 = math.atan(math.sinh(q))
    return s.b * (xi0 + sum(h * math.sin(2.0 * (j + 1) * xi0) for j, h in enumerate(s.forward)))


def forward(lon: Array | float, lat: Array | float, p: Projection) -> tuple[Array, Array]:
    """Easting and northing (the projection's unit) of longitude and latitude in degrees."""
    s = _series(p)
    phi = np.radians(np.asarray(lat, dtype=np.float64))
    lam = np.radians(np.asarray(lon, dtype=np.float64) - p.lon0)
    q = np.arcsinh(np.tan(phi)) - s.e * np.arctanh(s.e * np.sin(phi))
    beta = np.arctan(np.sinh(q))
    eta0 = np.arctanh(np.cos(beta) * np.sin(lam))
    xi0 = np.arcsin(np.clip(np.sin(beta) * np.cosh(eta0), -1.0, 1.0))
    xi, eta = xi0.copy(), eta0.copy()
    for j, h in enumerate(s.forward):
        k = 2.0 * (j + 1)
        xi = xi + h * np.sin(k * xi0) * np.cosh(k * eta0)
        eta = eta + h * np.cos(k * xi0) * np.sinh(k * eta0)
    east = p.false_easting + p.k0 * s.b * eta / p.unit_m
    north = p.false_northing + p.k0 * (s.b * xi - _origin_arc(p, s)) / p.unit_m
    return east, north


def inverse(east: Array | float, north: Array | float, p: Projection) -> tuple[Array, Array]:
    """Longitude and latitude in degrees of an easting and northing (the projection's unit)."""
    s = _series(p)
    e = (np.asarray(east, dtype=np.float64) - p.false_easting) * p.unit_m
    n = (np.asarray(north, dtype=np.float64) - p.false_northing) * p.unit_m
    eta1 = e / (s.b * p.k0)
    xi1 = (n + p.k0 * _origin_arc(p, s)) / (s.b * p.k0)
    xi0, eta0 = xi1.copy(), eta1.copy()
    for j, h in enumerate(s.inverse):
        k = 2.0 * (j + 1)
        xi0 = xi0 - h * np.sin(k * xi1) * np.cosh(k * eta1)
        eta0 = eta0 - h * np.cos(k * xi1) * np.sinh(k * eta1)
    beta = np.arcsin(np.clip(np.sin(xi0) / np.cosh(eta0), -1.0, 1.0))
    q1 = np.arcsinh(np.tan(beta))
    q = q1.copy()
    for _ in range(8):  # converges in three or four passes to machine precision
        q = q1 + s.e * np.arctanh(s.e * np.tanh(q))
    lat = np.degrees(np.arctan(np.sinh(q)))
    lon = p.lon0 + np.degrees(np.arcsin(np.clip(np.tanh(eta0) / np.cos(beta), -1.0, 1.0)))
    return lon, lat


_NUMBER: Final = r"(-?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?)"
_PARAMETER: Final = re.compile(r'PARAMETER\s*\[\s*"([^"]+)"\s*,\s*' + _NUMBER, re.IGNORECASE)
_SPHEROID: Final = re.compile(
    r'(?:SPHEROID|ELLIPSOID)\s*\[\s*"[^"]*"\s*,\s*' + _NUMBER + r"\s*,\s*" + _NUMBER,
    re.IGNORECASE,
)
_UNIT: Final = re.compile(r'(?:LENGTH)?UNIT\s*\[\s*"([^"]+)"\s*,\s*' + _NUMBER, re.IGNORECASE)
_NAMES: Final[dict[str, str]] = {
    "central_meridian": "lon0",
    "longitude_of_origin": "lon0",
    "longitude of natural origin": "lon0",
    "latitude_of_origin": "lat0",
    "latitude of natural origin": "lat0",
    "scale_factor": "k0",
    "scale factor at natural origin": "k0",
    "false_easting": "false_easting",
    "false easting": "false_easting",
    "false_northing": "false_northing",
    "false northing": "false_northing",
}


def _horizontal(wkt: str) -> str:
    """The projected system's text without a vertical system that may follow it."""
    cut = re.search(r"VERT_?CS\s*\[|VERTCRS\s*\[", wkt, re.IGNORECASE)
    return wkt if cut is None else wkt[: cut.start()]


def parse(wkt: str) -> Projection | None:
    """The projection a dataset's well-known text names (the older or the 2019 form), or
    ``None`` when it is not Transverse Mercator, a parameter is missing, or its linear unit is
    not one of :data:`UNITS_M`."""
    text = _horizontal(wkt)
    if not re.search(r"Transverse[_ ]Mercator", text, re.IGNORECASE):
        return None
    values: dict[str, float] = {}
    for name, number in _PARAMETER.findall(text):
        key = _NAMES.get(name.strip().lower())
        if key is not None:
            values[key] = float(number)
    if not {"lon0", "k0", "false_easting", "false_northing"} <= set(values):
        return None
    spheroid = _SPHEROID.search(text)
    if spheroid is None:
        return None
    a, inverse_f = float(spheroid.group(1)), float(spheroid.group(2))
    if a <= 0 or inverse_f <= 1:
        return None
    # The projected system's linear unit is the last unit of its text; the ones before it are
    # the angle's (degree) and, in the 2019 form, the parameters' own.
    unit_m: float | None = None
    for name, number in _UNIT.findall(text):
        known = UNITS_M.get(name.strip().lower())
        if known is not None and abs(known - float(number)) < 1e-9:
            unit_m = known
    if unit_m is None:
        return None
    return Projection(
        lon0=values["lon0"],
        lat0=values.get("lat0", 0.0),
        k0=values["k0"],
        false_easting=values["false_easting"],
        false_northing=values["false_northing"],
        unit_m=unit_m,
        a=a,
        inverse_f=inverse_f,
    )


_VERTICAL_UNIT: Final = re.compile(
    r"(?:VERT_?CS|VERTCRS)\s*\[.*?(?:LENGTH)?UNIT\s*\[\s*\"([^\"]+)\"\s*,\s*" + _NUMBER,
    re.IGNORECASE | re.DOTALL,
)


def vertical_unit_m(wkt: str) -> float | None:
    """How many metres one unit of height is, from the text's vertical system; ``None`` when
    the text names no vertical system or a unit that is not known."""
    found = _VERTICAL_UNIT.search(wkt)
    if found is None:
        return None
    known = UNITS_M.get(found.group(1).strip().lower())
    if known is None or abs(known - float(found.group(2))) > 1e-9:
        return None
    return known
