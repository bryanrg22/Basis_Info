"""basis.geo.lcc: Lambert Conformal Conic (2SP), EPSG method 9802 (EVAL_REPORT 155). The
guidance note's worked example, round trips, and the text of the State Plane zones the USGS
work-unit tiles are delivered in."""

from __future__ import annotations

import numpy as np
import pytest

from basis.geo import lcc, tm

FOOT_US = 1200.0 / 3937.0

#: EPSG:6514, NAD83(2011) / Montana, as the 2024 Montana work units' tiles carry it.
MONTANA_TEXT = (
    'COMPD_CS["NAD83(2011) / Montana + NAVD88 height",PROJCS["NAD83(2011) / Montana",'
    'GEOGCS["NAD83(2011)",DATUM["NAD83_National_Spatial_Reference_System_2011",'
    'SPHEROID["GRS 1980",6378137,298.257222101,AUTHORITY["EPSG","7019"]],'
    'AUTHORITY["EPSG","1116"]],PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],'
    'UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","6318"]],'
    'PROJECTION["Lambert_Conformal_Conic_2SP"],PARAMETER["latitude_of_origin",44.25],'
    'PARAMETER["central_meridian",-109.5],PARAMETER["standard_parallel_1",49],'
    'PARAMETER["standard_parallel_2",45],PARAMETER["false_easting",600000],'
    'PARAMETER["false_northing",0],UNIT["metre",1,AUTHORITY["EPSG","9001"]],'
    'AXIS["Easting",EAST],AXIS["Northing",NORTH],AUTHORITY["EPSG","6514"]],'
    'VERT_CS["NAVD88 height",VERT_DATUM["North American Vertical Datum 1988",2005,'
    'AUTHORITY["EPSG","5103"]],UNIT["metre",1,AUTHORITY["EPSG","9001"]],'
    'AXIS["Gravity-related height",UP],AUTHORITY["EPSG","5703"]]]'
)

#: EPSG:2927, NAD83(HARN) / Washington South (ftUS), in the ESRI form, heights in feet.
WASHINGTON_SOUTH_FT_TEXT = (
    'COMPD_CS["NAD83(HARN) / Washington South (ftUS) + NAVD88 height (ftUS)",'
    'PROJCS["NAD_1983_HARN_StatePlane_Washington_South_FIPS_4602_Feet",'
    'GEOGCS["GCS_North_American_1983_HARN",DATUM["D_North_American_1983_HARN",'
    'SPHEROID["GRS_1980",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
    'UNIT["Degree",0.0174532925199433]],PROJECTION["Lambert_Conformal_Conic"],'
    'PARAMETER["False_Easting",1640416.666666667],PARAMETER["False_Northing",0.0],'
    'PARAMETER["Central_Meridian",-120.5],PARAMETER["Standard_Parallel_1",45.83333333333334],'
    'PARAMETER["Standard_Parallel_2",47.33333333333334],PARAMETER["Scale_Factor",1.0],'
    'PARAMETER["Latitude_Of_Origin",45.33333333333334],UNIT["Foot_US",0.3048006096012192]],'
    'VERT_CS["NAVD88 height (ftUS)",VERT_DATUM["North American Vertical Datum 1988",2005],'
    'UNIT["US survey foot",0.3048006096012192],AXIS["Gravity-related height",UP]]]'
)


def test_the_guidance_notes_worked_example() -> None:
    # EPSG Guidance Note 7-2, Lambert Conic Conformal (2SP): NAD27 / Texas South Central on
    # Clarke 1866. 28 30 N, 96 W is E 2963503.91 ftUS, N 254759.80 ftUS.
    p = lcc.Projection(
        lat1=28 + 23 / 60,
        lat2=30 + 17 / 60,
        lat0=27 + 50 / 60,
        lon0=-99.0,
        false_easting=2_000_000.0,
        false_northing=0.0,
        unit_m=FOOT_US,
        a=6378206.400,
        inverse_f=294.97869821,
    )
    east, north = lcc.forward(-96.0, 28.5, p)
    assert float(east) == pytest.approx(2963503.91, abs=0.01)
    assert float(north) == pytest.approx(254759.80, abs=0.01)
    lon, lat = lcc.inverse(east, north, p)
    assert float(lon) == pytest.approx(-96.0, abs=1e-9)
    assert float(lat) == pytest.approx(28.5, abs=1e-9)


def test_a_round_trip_across_a_zone_is_exact_to_a_millimetre() -> None:
    p = lcc.parse(MONTANA_TEXT)
    assert p is not None
    lons = np.linspace(-116.0, -104.0, 25)
    lats = np.linspace(44.3, 49.0, 25)
    lon, lat = np.meshgrid(lons, lats)
    east, north = lcc.forward(lon.ravel(), lat.ravel(), p)
    back_lon, back_lat = lcc.inverse(east, north, p)
    again_e, again_n = lcc.forward(back_lon, back_lat, p)
    assert float(np.abs(again_e - east).max()) < 0.001
    assert float(np.abs(again_n - north).max()) < 0.001
    assert float(np.abs(back_lat - lat.ravel()).max()) < 1e-9


def test_the_false_origin_maps_to_the_false_easting_and_northing() -> None:
    p = lcc.parse(MONTANA_TEXT)
    assert p is not None
    east, north = lcc.forward(-109.5, 44.25, p)
    assert float(east) == pytest.approx(600000.0, abs=1e-6)
    assert float(north) == pytest.approx(0.0, abs=1e-6)


def test_a_one_metre_step_on_the_ground_is_a_metre_on_a_standard_parallel() -> None:
    # The scale is exactly one along both standard parallels.
    p = lcc.parse(MONTANA_TEXT)
    assert p is not None
    for lat in (45.0, 49.0):
        d_lon = 1.0 / (6378137.0 * np.cos(np.radians(lat))) * 180 / np.pi
        e0, _ = lcc.forward(-109.5, lat, p)
        e1, _ = lcc.forward(-109.5 + d_lon, lat, p)
        assert float(e1 - e0) == pytest.approx(1.0, abs=0.004)  # ellipsoid vs sphere step


def test_the_text_of_the_zones_is_read_in_every_form() -> None:
    montana = lcc.parse(MONTANA_TEXT)
    assert montana == lcc.Projection(
        lat1=49.0, lat2=45.0, lat0=44.25, lon0=-109.5, false_easting=600000.0
    )
    wa = lcc.parse(WASHINGTON_SOUTH_FT_TEXT)
    assert wa is not None and wa.unit_m == pytest.approx(FOOT_US)
    assert wa.false_easting == pytest.approx(1640416.666666667)
    assert (wa.lat1, wa.lat2, wa.lat0, wa.lon0) == pytest.approx(
        (45.8333333, 47.3333333, 45.3333333, -120.5)
    )
    assert tm.vertical_unit_m(WASHINGTON_SOUTH_FT_TEXT) == pytest.approx(FOOT_US)
    two_thousand_nineteen = (
        'PROJCRS["NAD83(2011) / Montana",BASEGEOGCRS["NAD83(2011)",DATUM["NAD83 (National '
        'Spatial Reference System 2011)",ELLIPSOID["GRS 1980",6378137,298.257222101,'
        'LENGTHUNIT["metre",1]]]],CONVERSION["SPCS83 Montana zone (meter)",METHOD["Lambert '
        'Conic Conformal (2SP)",ID["EPSG",9802]],PARAMETER["Latitude of false origin",44.25,'
        'ANGLEUNIT["degree",0.0174532925199433]],PARAMETER["Longitude of false origin",-109.5,'
        'ANGLEUNIT["degree",0.0174532925199433]],PARAMETER["Latitude of 1st standard parallel",'
        '49,ANGLEUNIT["degree",0.0174532925199433]],PARAMETER["Latitude of 2nd standard '
        'parallel",45,ANGLEUNIT["degree",0.0174532925199433]],PARAMETER["Easting at false '
        'origin",600000,LENGTHUNIT["metre",1]],PARAMETER["Northing at false origin",0,'
        'LENGTHUNIT["metre",1]]],CS[Cartesian,2],LENGTHUNIT["metre",1]]'
    )
    assert lcc.parse(two_thousand_nineteen) == montana


def test_anything_else_is_refused_never_guessed() -> None:
    assert (
        lcc.parse(MONTANA_TEXT.replace("Lambert_Conformal_Conic_2SP", "Transverse_Mercator"))
        is None
    )
    assert lcc.parse(MONTANA_TEXT.replace("_2SP", "_1SP")) is None
    assert lcc.parse(MONTANA_TEXT.replace('PARAMETER["standard_parallel_2",45],', "")) is None
    assert (
        lcc.parse(
            MONTANA_TEXT.replace(
                'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Easting"',
                'UNIT["link",0.201168,AUTHORITY["EPSG","9001"]],AXIS["Easting"',
            )
        )
        is None
    )
    scaled = WASHINGTON_SOUTH_FT_TEXT.replace('"Scale_Factor",1.0', '"Scale_Factor",0.9999')
    assert lcc.parse(scaled) is None
    assert (
        lcc.parse(
            MONTANA_TEXT.replace('SPHEROID["GRS 1980",6378137,298.257222101', 'SPHEROID["x",-1,298')
        )
        is None
    )
    assert lcc.parse("") is None
