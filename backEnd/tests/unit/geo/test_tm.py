"""Transverse Mercator (EVAL_REPORT 137): the projection against published worked examples and
an exact integral, both directions, and the reading of a dataset's projection text."""

from __future__ import annotations

import math

import numpy as np
import pytest

from basis.geo import tm

# Airy 1830 and the British National Grid: the Ordnance Survey's worked example in "A Guide to
# Coordinate Systems in Great Britain" (annexe C), a latitude of origin that is not the equator.
NATIONAL_GRID = tm.Projection(
    lon0=-2.0,
    lat0=49.0,
    k0=0.9996012717,
    false_easting=400000.0,
    false_northing=-100000.0,
    a=6377563.396,
    inverse_f=299.32496,
)
OS_LAT = 52 + 39 / 60 + 27.2531 / 3600
OS_LON = 1 + 43 / 60 + 4.5177 / 3600
OS_EAST, OS_NORTH = 651409.903, 313177.270

UTM_10_TEXT = (
    'COMPD_CS["NAD83(2011) / UTM zone 10N + NAVD88 height",PROJCS["NAD83(2011) / UTM zone 10N",'
    'GEOGCS["NAD83(2011)",DATUM["NAD83_National_Spatial_Reference_System_2011",'
    'SPHEROID["GRS 1980",6378137,298.257222101,AUTHORITY["EPSG","7019"]],'
    'AUTHORITY["EPSG","1116"]],PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],'
    'UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","6318"]],'
    'PROJECTION["Transverse_Mercator"],PARAMETER["latitude_of_origin",0],'
    'PARAMETER["central_meridian",-123],PARAMETER["scale_factor",0.9996],'
    'PARAMETER["false_easting",500000],PARAMETER["false_northing",0],'
    'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Easting",EAST],AXIS["Northing",NORTH],'
    'AUTHORITY["EPSG","6339"]],VERT_CS["NAVD88 height",'
    'VERT_DATUM["North American Vertical Datum 1988",2005,AUTHORITY["EPSG","5103"]],'
    'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Gravity-related height",UP],'
    'AUTHORITY["EPSG","5703"]]]'
)


def test_the_ordnance_surveys_worked_example_forward_to_a_millimetre() -> None:
    east, north = tm.forward(OS_LON, OS_LAT, NATIONAL_GRID)
    assert float(east) == pytest.approx(OS_EAST, abs=0.001)
    assert float(north) == pytest.approx(OS_NORTH, abs=0.001)


def test_the_ordnance_surveys_worked_example_inverse() -> None:
    lon, lat = tm.inverse(OS_EAST, OS_NORTH, NATIONAL_GRID)
    # 1e-8 degrees is about a millimetre on the ground
    assert float(lon) == pytest.approx(OS_LON, abs=2e-8)
    assert float(lat) == pytest.approx(OS_LAT, abs=2e-8)


def test_snyders_worked_example_on_the_clarke_1866_ellipsoid() -> None:
    # USGS Professional Paper 1395, the Transverse Mercator numerical example: latitude
    # 40 30' N, longitude 73 30' W, central meridian 75 W, scale 0.9996, no false origin.
    clarke = tm.Projection(
        lon0=-75.0,
        k0=0.9996,
        false_easting=0.0,
        false_northing=0.0,
        a=6378206.4,
        inverse_f=294.978698214,
    )
    east, north = tm.forward(-73.5, 40.5, clarke)
    assert float(east) == pytest.approx(127106.5, abs=0.05)
    assert float(north) == pytest.approx(4484124.4, abs=0.05)


def test_the_northing_on_the_central_meridian_is_the_meridians_length() -> None:
    from scipy import integrate

    p = tm.utm(17)
    f = 1.0 / p.inverse_f
    e2 = f * (2.0 - f)

    def arc(lat_deg: float) -> float:
        got = integrate.quad(
            lambda t: p.a * (1 - e2) / (1 - e2 * math.sin(t) ** 2) ** 1.5,
            0.0,
            math.radians(lat_deg),
            epsabs=1e-9,
        )
        return float(got[0])

    for lat in (0.0, 18.2, 35.0, 48.9, 71.3):
        east, north = tm.forward(p.lon0, lat, p)
        assert float(east) == pytest.approx(500000.0, abs=1e-6)
        assert float(north) == pytest.approx(p.k0 * arc(lat), abs=1e-4)


def test_forward_then_inverse_returns_the_point_across_a_zone_and_beyond() -> None:
    rng = np.random.default_rng(137)
    p = tm.utm(10)
    lon = rng.uniform(p.lon0 - 6.0, p.lon0 + 6.0, 2000)  # a zone is 3 degrees each way
    lat = rng.uniform(18.0, 72.0, 2000)
    east, north = tm.forward(lon, lat, p)
    back_lon, back_lat = tm.inverse(east, north, p)
    assert float(np.abs(back_lon - lon).max()) < 1e-10
    assert float(np.abs(back_lat - lat).max()) < 1e-10


def test_a_metre_east_at_the_central_meridian_is_a_scaled_metre() -> None:
    # the scale on the central meridian is k0: 100 m of ground is 99.96 m of grid
    p = tm.utm(18)
    lat = 40.0
    dlon = 100.0 / (111_320.0 * math.cos(math.radians(lat)))
    east, _ = tm.forward(np.array([p.lon0, p.lon0 + dlon]), np.array([lat, lat]), p)
    assert float(east[1] - east[0]) == pytest.approx(99.96, abs=0.3)


def test_a_projection_in_survey_feet_gives_feet_and_takes_them_back() -> None:
    metres = tm.Projection(lon0=-81.0, lat0=31.0, k0=0.9999, false_easting=200000.0)
    feet = tm.Projection(
        lon0=-81.0,
        lat0=31.0,
        k0=0.9999,
        false_easting=200000.0 * 3937.0 / 1200.0,
        unit_m=1200.0 / 3937.0,
    )
    em, nm = tm.forward(-80.4, 33.7, metres)
    ef, nf = tm.forward(-80.4, 33.7, feet)
    assert float(ef) == pytest.approx(float(em) * 3937.0 / 1200.0, abs=1e-6)
    assert float(nf) == pytest.approx(float(nm) * 3937.0 / 1200.0, abs=1e-6)
    lon, lat = tm.inverse(ef, nf, feet)
    assert float(lon) == pytest.approx(-80.4, abs=1e-10)
    assert float(lat) == pytest.approx(33.7, abs=1e-10)


def test_the_southern_zone_has_the_ten_million_false_northing() -> None:
    assert tm.utm(19, south=True).false_northing == 10_000_000.0
    with pytest.raises(ValueError, match="no UTM zone"):
        tm.utm(61)


def test_a_datasets_text_is_read_as_its_utm_zone() -> None:
    assert tm.parse(UTM_10_TEXT) == tm.utm(10)
    assert tm.vertical_unit_m(UTM_10_TEXT) == 1.0


def test_the_2019_form_of_the_text_is_read_too() -> None:
    text = (
        'PROJCRS["NAD83(2011) / UTM zone 18N",BASEGEOGCRS["NAD83(2011)",'
        'DATUM["NAD83 (National Spatial Reference System 2011)",'
        'ELLIPSOID["GRS 1980",6378137,298.257222101,LENGTHUNIT["metre",1]]],'
        'PRIMEM["Greenwich",0,ANGLEUNIT["degree",0.0174532925199433]]],'
        'CONVERSION["UTM zone 18N",METHOD["Transverse Mercator",ID["EPSG",9807]],'
        'PARAMETER["Latitude of natural origin",0,ANGLEUNIT["degree",0.0174532925199433]],'
        'PARAMETER["Longitude of natural origin",-75,ANGLEUNIT["degree",0.0174532925199433]],'
        'PARAMETER["Scale factor at natural origin",0.9996,SCALEUNIT["unity",1]],'
        'PARAMETER["False easting",500000,LENGTHUNIT["metre",1]],'
        'PARAMETER["False northing",0,LENGTHUNIT["metre",1]]],'
        'CS[Cartesian,2],AXIS["(E)",east],AXIS["(N)",north],LENGTHUNIT["metre",1]]'
    )
    assert tm.parse(text) == tm.utm(18)
    assert tm.vertical_unit_m(text) is None  # no vertical system named


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (('PROJECTION["Transverse_Mercator"]', 'PROJECTION["Lambert_Conformal_Conic_2SP"]'), "lcc"),
        (('PARAMETER["central_meridian",-123],', ""), "no central meridian"),
        (('SPHEROID["GRS 1980",6378137,298.257222101,', 'SPHEROID["GRS 1980",'), "no ellipsoid"),
        (
            (
                'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Easting"',
                'UNIT["chain",20.1168],AXIS["Easting"',
            ),
            "unit",
        ),
        (
            (
                'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Easting"',
                'UNIT["metre",0.3048],AXIS["Easting"',
            ),
            "unit lies",
        ),
    ],
)
def test_a_text_that_is_not_a_readable_transverse_mercator_is_refused(
    change: tuple[str, str], why: str
) -> None:
    assert change[0] in UTM_10_TEXT, why
    assert tm.parse(UTM_10_TEXT.replace(*change)) is None


def test_the_horizontal_unit_is_not_taken_from_the_vertical_system() -> None:
    feet_up = UTM_10_TEXT.replace(
        'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Gravity-related height",UP]',
        'UNIT["US survey foot",0.3048006096012192,AUTHORITY["EPSG","9003"]],'
        'AXIS["Gravity-related height",UP]',
    )
    assert feet_up != UTM_10_TEXT
    assert tm.parse(feet_up) == tm.utm(10)
    assert tm.vertical_unit_m(feet_up) == pytest.approx(1200.0 / 3937.0)
    unknown = UTM_10_TEXT.replace(
        'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Gravity-related height",UP]',
        'UNIT["fathom",1.8288],AXIS["Gravity-related height",UP]',
    )
    assert tm.vertical_unit_m(unknown) is None
