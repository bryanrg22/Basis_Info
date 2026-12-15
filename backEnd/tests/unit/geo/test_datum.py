"""basis.geo.datum: the published NAD 83(2011) less ITRF2008 difference and where it applies
(EVAL_REPORT 128.2 and 129.1)."""

from __future__ import annotations

import math

import pytest

from basis.geo import datum


def test_the_difference_by_hand_where_the_axes_line_up() -> None:
    """On the equator at the prime meridian east is +y and north is +z, and the rotations about
    y and z act on the 6,378 km x arm: east = Ty - Rz x, north = Tz + Ry x at 1997.0."""
    east, north = datum.nad83_minus_itrf_m(0.0, 0.0, 1997.0)
    arm = 6378137.0
    mas = math.radians(1 / 3_600_000)
    assert east == pytest.approx(-1.90331 - 11.59935 * mas * arm, abs=1e-3)
    assert north == pytest.approx(-0.52655 + 9.42645 * mas * arm, abs=1e-3)


def test_the_measured_place_and_the_default_epoch() -> None:
    """Fairfax County, where section 128.2 measured the lidar outline 1.05 m south: the
    published difference there is east +0.58 m, north -0.97 m at the epoch the section used."""
    east, north = datum.nad83_minus_itrf_m(38.85, -77.30)
    assert (east, north) == pytest.approx((0.58, -0.97), abs=0.02)
    assert datum.nad83_minus_itrf_m(38.85, -77.30, datum.EPOCH) == (east, north)
    assert datum.EPOCH == 2020.0


def test_the_lidar_move_is_the_negative_and_nothing_outside_the_frame() -> None:
    east, north = datum.nad83_minus_itrf_m(38.85, -77.30)
    assert datum.lidar_shift_m(38.85, -77.30) == (-east, -north)
    for lat, lon in ((21.31, -157.86), (13.44, 144.79), (51.5, -0.1), (-33.9, 151.2)):
        assert datum.lidar_shift_m(lat, lon) == (0.0, 0.0), (lat, lon)


@pytest.mark.parametrize(
    ("place", "lat", "lon", "inside"),
    [
        ("Fairfax, Virginia", 38.85, -77.30, True),
        ("Independence, Missouri", 39.09, -94.41, True),
        ("San Diego, California", 32.72, -117.16, True),
        ("Key West, Florida", 24.55, -81.78, True),
        ("Eastport, Maine", 44.91, -66.99, True),
        ("Anchorage, Alaska", 61.22, -149.90, True),
        ("San Juan, Puerto Rico", 18.47, -66.11, True),
        ("St. Croix, U.S. Virgin Islands", 17.73, -64.73, True),
        ("Honolulu, Hawaii", 21.31, -157.86, False),
        ("Hilo, Hawaii", 19.72, -155.08, False),
        ("Guam", 13.44, 144.79, False),
        ("American Samoa", -14.28, -170.70, False),
        ("Attu, Alaska (east longitude)", 52.9, 172.9, False),
        ("London", 51.5, -0.1, False),
    ],
)
def test_where_nad83_2011_is_the_frame(place: str, lat: float, lon: float, inside: bool) -> None:
    assert datum.covers(lat, lon) is inside, place


def test_size_and_direction_across_the_conterminous_states() -> None:
    """0.8 m (Miami) to under 2 m everywhere, NAD 83 numbers east of the WGS 84 place, more
    east toward the west coast."""
    places = [(38.85, -77.30), (39.1, -94.4), (37.0, -120.0), (47.6, -122.3), (25.8, -80.2)]
    got = [datum.nad83_minus_itrf_m(lat, lon) for lat, lon in places]
    for east, north in got:
        assert 0.75 < math.hypot(east, north) < 2.0
        assert east > 0
    assert got[2][0] > got[1][0] > got[0][0]
    assert math.hypot(*got[4]) == pytest.approx(0.82, abs=0.03)  # the smallest of the five


def test_the_difference_grows_with_the_plate_about_two_centimetres_a_year() -> None:
    e0, n0 = datum.nad83_minus_itrf_m(38.85, -77.30, 2010.0)
    e1, n1 = datum.nad83_minus_itrf_m(38.85, -77.30, 2020.0)
    assert 0.10 < math.hypot(e1 - e0, n1 - n0) < 0.25


@pytest.mark.parametrize(("lat", "lon"), [(91.0, 0.0), (-90.5, 10.0), (10.0, 181.0), (0.0, -200.0)])
def test_a_point_off_the_globe_is_refused(lat: float, lon: float) -> None:
    with pytest.raises(ValueError, match="not a point on the globe"):
        datum.nad83_minus_itrf_m(lat, lon)
