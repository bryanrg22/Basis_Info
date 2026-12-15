"""The published NAD 83 less ITRF difference :mod:`evals.outline_datum` moves the outline by."""

from __future__ import annotations

import math

import pytest

from evals import outline_datum as od


def test_translation_only_point_by_hand() -> None:
    """On the equator at the prime meridian east is +y and north is +z, and the rotations about
    y and z act on the 6,378 km x arm: east = Ty - Rz x, north = Tz + Ry x at 1997.0."""
    east, north = od.nad83_minus_itrf_m(0.0, 0.0, 1997.0)
    arm = 6378137.0
    mas = math.radians(1 / 3_600_000)
    assert east == pytest.approx(-1.90331 - 11.59935 * mas * arm, abs=1e-3)
    assert north == pytest.approx(-0.52655 + 9.42645 * mas * arm, abs=1e-3)


def test_the_difference_is_about_a_metre_and_turns_with_longitude() -> None:
    """Across the conterminous states the two frames differ by one to two metres; NAD 83 numbers
    put a point south and east of its WGS 84 place in the east, more east in the middle."""
    places = {"virginia": (38.85, -77.30), "missouri": (39.1, -94.4), "california": (37.0, -120.0)}
    got = {k: od.nad83_minus_itrf_m(*v) for k, v in places.items()}
    for east, north in got.values():
        assert 0.9 < math.hypot(east, north) < 2.0
        assert east > 0
    assert got["virginia"][1] == pytest.approx(-0.97, abs=0.03)
    assert got["virginia"][0] == pytest.approx(0.58, abs=0.03)
    assert got["missouri"][0] > got["virginia"][0]
    assert got["california"][1] > got["virginia"][1]  # north part shrinks westward


def test_the_plate_moves_under_the_fixed_frame() -> None:
    """NAD 83 rides the North American plate; ITRF does not, so the difference drifts by one to
    two centimetres a year."""
    a = od.nad83_minus_itrf_m(38.85, -77.30, 2010.0)
    b = od.nad83_minus_itrf_m(38.85, -77.30, 2020.0)
    drift = math.hypot(b[0] - a[0], b[1] - a[1]) / 10.0
    assert 0.010 < drift < 0.025
