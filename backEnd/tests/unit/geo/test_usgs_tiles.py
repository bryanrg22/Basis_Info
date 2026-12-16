"""basis.geo.usgs_tiles: the third public lidar source, USGS work-unit tiles read whole
(EVAL_REPORT 155). The work-unit lookup, both tile lists, reads of synthetic LAZ 1.4 tiles in a
UTM zone and in a State Plane zone in feet, a house across two and four tiles, tiles with no
building class, every refusal, the byte cap and the deadline; and the client's capped read.
A tile read over several connections (EVAL_REPORT 163): the same points, the tile lists still
one stream, a server that limits the download, the cap and the deadline.
Scripted servers only; no network."""

from __future__ import annotations

import asyncio
import gzip
import io
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import numpy as np
import pytest
from geotest_support import Router
from scipy.spatial import cKDTree

from basis.errors.codes import E
from basis.geo import http as geo_http
from basis.geo import lcc, lidar, shell, tm, usgs_tiles
from basis.geo.geometry import to_mercator
from basis.geo.http import PoliteClient, SourceError

from .test_http_parts import Server, body_of
from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, points
from .test_tm import UTM_10_TEXT

UTM_15_TEXT = UTM_10_TEXT.replace('"central_meridian",-123', '"central_meridian",-93')
ZONE = tm.utm(15)
#: A Lambert zone over the tests' pin, in US survey feet with heights in feet: Iowa South's
#: parameters (EPSG:3418's, the ftUS zone), in the ESRI form the older work units carry.
IOWA_SOUTH_FT_TEXT = (
    'COMPD_CS["Iowa South (ftUS) + NAVD88 height (ftUS)",'
    'PROJCS["NAD_1983_2011_StatePlane_Iowa_South_FIPS_1402_Ft_US",'
    'GEOGCS["GCS_NAD_1983_2011",DATUM["D_NAD_1983_2011",'
    'SPHEROID["GRS_1980",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
    'UNIT["Degree",0.0174532925199433]],PROJECTION["Lambert_Conformal_Conic"],'
    'PARAMETER["False_Easting",1640416.666666667],PARAMETER["False_Northing",0.0],'
    'PARAMETER["Central_Meridian",-93.5],PARAMETER["Standard_Parallel_1",40.61666666666667],'
    'PARAMETER["Standard_Parallel_2",41.78333333333333],PARAMETER["Scale_Factor",1.0],'
    'PARAMETER["Latitude_Of_Origin",40.0],UNIT["Foot_US",0.3048006096012192]],'
    'VERT_CS["NAVD88 height (ftUS)",VERT_DATUM["North American Vertical Datum 1988",2005],'
    'UNIT["US survey foot",0.3048006096012192],AXIS["Gravity-related height",UP]]]'
)
FOOT = 1200.0 / 3937.0
BOX = lidar.box_around(LON, LAT, 40)
LINK = "https://rocky.test/Projects/IA_Test_D24/IA_Test_1_D24"
MS_2024 = 1_704_067_200_000  # 2024-01-01


def unit(
    name: str = "IA_Test_1_D24",
    *,
    link: str = LINK,
    start: int | None = MS_2024,
    category: str = "Meets",
    vert: str = "5703",
) -> usgs_tiles.WorkUnit:
    return usgs_tiles.WorkUnit(name, "IA_Test_D24", link, start, "QL 1", category, vert)


def frame_points(
    p: shell.ShellPoints, projection: tm.Projection | lcc.Projection, z_unit_m: float = 1.0
) -> shell.ShellPoints:
    """The product's points as a tile would hold them: projected, heights in its unit."""
    lon = np.degrees(p.x / 6378137.0)
    lat = np.degrees(2.0 * np.arctan(np.exp(p.y / 6378137.0)) - np.pi / 2.0)
    if isinstance(projection, lcc.Projection):
        x, y = lcc.forward(lon, lat, projection)
    else:
        x, y = tm.forward(lon, lat, projection)
    return shell.ShellPoints(x, y, p.z / z_unit_m, p.cls, p.return_number, p.number_of_returns)


def laz_tile(p: shell.ShellPoints, wkt: str | None, *, extended: bool = False) -> bytes:
    """A LAZ 1.4 point format 6 tile, its system stated as a text record (or not at all); in
    an extended record after the points with ``extended``, as many USGS tiles carry it."""
    import laspy
    from laspy.vlrs.known import WktCoordinateSystemVlr

    header = laspy.LasHeader(point_format=6, version="1.4")
    header.offsets = [float(p.x.min()), float(p.y.min()), float(p.z.min())]
    header.scales = [0.001, 0.001, 0.001]
    if wkt is not None:
        if extended:
            header.evlrs = laspy.vlrs.vlrlist.VLRList([WktCoordinateSystemVlr(wkt)])
        else:
            header.vlrs.append(WktCoordinateSystemVlr(wkt))
        header.global_encoding.wkt = True
    las = laspy.LasData(header)
    las.x, las.y, las.z = p.x, p.y, p.z
    las.classification = p.cls.astype(np.uint8)
    las.return_number = p.return_number.astype(np.uint8)
    las.number_of_returns = p.number_of_returns.astype(np.uint8)
    out = io.BytesIO()
    las.write(out, laz_backend=laspy.LazBackend.Lazrs)
    return out.getvalue()


def part(p: shell.ShellPoints, keep: Any) -> shell.ShellPoints:
    return shell.ShellPoints(
        p.x[keep],
        p.y[keep],
        p.z[keep],
        p.cls[keep],
        p.return_number[keep],
        p.number_of_returns[keep],
    )


def index_doc(*units: usgs_tiles.WorkUnit) -> dict[str, Any]:
    return {
        "features": [
            {
                "attributes": {
                    "workunit": u.name,
                    "project": u.project,
                    "lpc_link": u.link,
                    "collect_start": u.collect_start,
                    "ql": u.ql,
                    "lpc_category": u.category,
                    "vert_crs": u.vert_crs,
                }
            }
            for u in units
        ]
    }


def tnm_doc(*tiles: tuple[str, int]) -> dict[str, Any]:
    return {
        "total": len(tiles),
        "items": [{"downloadLazURL": u, "sizeInBytes": s} for u, s in tiles],
    }


class Site:
    """A scripted index, tile list and tile folder for one work unit."""

    def __init__(self, router: Router, u: usgs_tiles.WorkUnit | None = None) -> None:
        self.router = router
        self.unit = unit() if u is None else u
        self.tiles: list[tuple[str, int]] = []

    def tile(self, name: str, body: bytes, *, listed: int | None = None) -> str:
        url = f"{self.unit.link}/LAZ/{name}.laz"
        self.router.on(f"/LAZ/{name}.laz", httpx.Response(200, content=body))
        self.tiles.append((url, len(body) if listed is None else listed))
        return url

    def vpc(self, boxes: dict[str, tuple[float, float, float, float]]) -> None:
        features = [
            {
                "type": "Feature",
                "id": name,
                "bbox": [w, s, 100.0, e, n, 200.0],
                "assets": {"data": {"href": f"./LAZ/{name}.laz", "roles": ["data"]}},
            }
            for name, (w, s, e, n) in boxes.items()
        ]
        self.router.on(
            f"/{self.unit.name}.vpc", {"type": "FeatureCollection", "features": features}
        )

    def lists(self, *, tnm: bool = True) -> None:
        if tnm:
            self.router.on("tnmaccess", tnm_doc(*self.tiles))


def split(
    truth: shell.ShellPoints, wkt: str, projection: Any, z_unit_m: float = 1.0
) -> list[bytes]:
    """The house in four tiles, cut through the pin east-west and north-south."""
    held = frame_points(truth, projection, z_unit_m)
    cx, cy = to_mercator(LON, LAT)
    out = []
    for east in (truth.x < cx, truth.x >= cx):
        for north in (truth.y < cy, truth.y >= cy):
            out.append(laz_tile(part(held, east & north), wkt))
    return out


def assert_same_points(got: shell.ShellPoints, truth: shell.ShellPoints, *, within: float) -> None:
    assert got.x.size == truth.x.size
    apart, nearest = cKDTree(np.column_stack([truth.x, truth.y, truth.z])).query(
        np.column_stack([got.x, got.y, got.z])
    )
    assert float(apart.max()) < within
    assert (got.cls == truth.cls[nearest]).all()


# ------------------------------------------------------------------ finding the tiles


def test_work_units_rank_newest_flight_first_and_unmet_after() -> None:
    old = unit("A_2016", start=1_451_606_400_000)
    new = unit("B_D24")
    twin_unmet = unit("C_Bathy_D24", category="Does not meet")
    undated = unit("D", start=None)
    assert [u.name for u in usgs_tiles.rank([old, twin_unmet, undated, new])] == [
        "B_D24",
        "C_Bathy_D24",
        "A_2016",
        "D",
    ]
    assert new.year == 2024 and old.year == 2016 and undated.year is None
    assert unit("WA_Thing_2018", start=None).year == 2018  # the name's year where no date
    assert new.label == "B_D24"


async def test_the_work_units_come_from_the_index_at_the_pin() -> None:
    router = Router()
    good = unit()
    doc = index_doc(good)
    doc["features"] += [
        {"attributes": {"workunit": "x", "lpc_link": None}},
        {"attributes": {"workunit": "y", "lpc_link": "ftp://old"}},
        "junk",
    ]
    router.on("MapServer/24/query", doc)
    got = await usgs_tiles.work_units(router.client(), LON, LAT)
    assert got == [good]
    (asked,) = router.requests
    assert asked.url.params["geometry"] == f"{LON},{LAT}" and asked.url.params["inSR"] == "4326"
    assert "key" not in str(asked.url).lower() and "token" not in str(asked.url).lower()
    for bad in ({"error": {"code": 400}}, {"features": "no"}):
        router = Router()
        router.on("MapServer/24/query", bad)
        with pytest.raises(SourceError) as err:
            await usgs_tiles.work_units(router.client(), LON, LAT)
        assert err.value.code == E.GEO_SOURCE_BAD_RESPONSE


def test_the_tile_list_keeps_the_units_own_laz_tiles() -> None:
    u = unit()
    items: list[dict[str, Any]] = [
        {"downloadLazURL": f"{LINK}/LAZ/b.laz", "sizeInBytes": 7},
        {"downloadURL": f"{LINK}/LAZ/a.laz", "sizeInBytes": 5.0},
        {"downloadLazURL": f"{LINK}_older/LAZ/c.laz", "sizeInBytes": 1},  # another unit's folder
        {"downloadURL": f"{LINK}/metadata/a.xml"},
        {"downloadURL": f"{LINK}/LAZ/a.laz", "sizeInBytes": 5},  # listed twice
        {"title": "no address"},
    ]
    assert usgs_tiles.tiles_listed(u, items) == [
        usgs_tiles.Tile(f"{LINK}/LAZ/a.laz", 5),
        usgs_tiles.Tile(f"{LINK}/LAZ/b.laz", 7),
    ]


def test_the_virtual_point_cloud_gives_the_tiles_meeting_the_area() -> None:
    w, s, e, n = BOX
    doc = {
        "features": [
            {
                "bbox": [w - 0.01, s - 0.01, 0, w + 0.0001, s + 0.0001, 1],
                "assets": {"data": {"href": "./LAZ/t1.laz"}},
            },
            {"bbox": [e + 0.001, s, e + 0.01, n], "assets": {"data": {"href": "./LAZ/far.laz"}}},
            {"bbox": [w, s, e, n], "assets": {"data": {"href": "./LAZ/t2.laz"}}},
            {"bbox": [w, s, e, n], "assets": {}},
            {"bbox": [1, 2], "assets": {"data": {"href": "./LAZ/bad.laz"}}},
        ]
    }
    got = usgs_tiles.tiles_in_vpc(unit(), doc, BOX)
    assert got == [
        usgs_tiles.Tile(f"{LINK}/LAZ/t1.laz", None),
        usgs_tiles.Tile(f"{LINK}/LAZ/t2.laz", None),
    ]
    assert usgs_tiles.vpc_url(unit()) == f"{LINK}/IA_Test_1_D24.vpc"


def test_a_tile_is_read_only_in_a_system_and_units_its_text_states() -> None:
    frame = usgs_tiles.frame_of(UTM_15_TEXT, "5703")
    assert (
        isinstance(frame, usgs_tiles.Frame) and frame.projection == ZONE and frame.z_unit_m == 1.0
    )
    feet = usgs_tiles.frame_of(IOWA_SOUTH_FT_TEXT, "5703")  # the text's own feet win
    assert isinstance(feet, usgs_tiles.Frame) and isinstance(feet.projection, lcc.Projection)
    assert feet.z_unit_m == pytest.approx(FOOT) and feet.projection.unit_m == pytest.approx(FOOT)
    no_vertical = UTM_15_TEXT.split(",VERT_CS")[0].replace("COMPD_CS[", "X[", 1)
    from_index = usgs_tiles.frame_of(no_vertical, "6360")
    assert isinstance(from_index, usgs_tiles.Frame) and from_index.z_unit_m == pytest.approx(FOOT)
    assert usgs_tiles.frame_of(no_vertical, "Unknown") == "the unit of its heights is not stated"
    odd_vertical = UTM_15_TEXT.replace(
        'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Gravity-related height",UP]',
        'UNIT["fathom",1.8288],AXIS["Gravity-related height",UP]',
    )
    assert usgs_tiles.frame_of(odd_vertical, "5703") == "the unit of its heights is not stated"
    assert "not UTM" in str(usgs_tiles.frame_of('LOCAL_CS["unknown"]', "5703"))
    assert "no text record" in str(usgs_tiles.frame_of("", "5703"))
    assert usgs_tiles.crs_name(UTM_15_TEXT) == "NAD83(2011) / UTM zone 10N"


# ------------------------------------------------------------------ the read


async def test_a_utm_tile_gives_the_shell_the_federal_tiles_would() -> None:
    truth = points(cloud())
    router = Router()
    site = Site(router)
    router.on("MapServer/24/query", index_doc(site.unit))
    url = site.tile("t1", laz_tile(frame_points(truth, ZONE), UTM_15_TEXT))
    site.lists()
    beats: list[int] = []
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, progress=beats.append
    )
    assert got is not None and got.lookup == "tnm" and got.tiles == (url,)
    read = got.read
    assert read.project == "IA_Test_1_D24" and read.ept_url == LINK and read.nodes == 1
    assert read.bytes == site.tiles[0][1] and read.skipped == ()
    assert got.unit == site.unit and got.crs == "NAD83(2011) / UTM zone 10N"
    assert beats and beats[-1] == read.bytes  # the heartbeat saw every byte
    assert_same_points(read.points, truth, within=0.003)
    a = shell.derive(truth, LON, LAT, box_m(40))
    b = shell.derive(read.points, LON, LAT, box_m(40))
    assert b.code is None and b.classification == a.classification
    assert b.roof_plan_m2 == pytest.approx(a.roof_plan_m2, rel=0.01)
    assert b.eave_main_m == pytest.approx(a.eave_main_m, abs=0.02)
    # the requests: the index, the tile list, the tile, and nothing else
    assert [r.url.host for r in router.requests] == [
        "index.nationalmap.gov",
        "tnmaccess.nationalmap.gov",
        "rocky.test",
    ]


async def test_a_house_across_four_tiles_is_read_from_all_four() -> None:
    truth = points(cloud())
    router = Router()
    site = Site(router)
    for k, body in enumerate(split(truth, UTM_15_TEXT, ZONE)):
        site.tile(f"q{k}", body)
    site.lists()
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit]
    )
    assert got is not None and got.read.nodes == 4 and len(got.tiles) == 4
    assert got.read.bytes == sum(size for _, size in site.tiles)
    assert_same_points(got.read.points, truth, within=0.003)


async def test_a_state_plane_tile_in_feet_comes_back_in_metres() -> None:
    truth = points(cloud())
    zone = lcc.parse(IOWA_SOUTH_FT_TEXT)
    assert zone is not None
    router = Router()
    site = Site(router)
    for k, body in enumerate(split(truth, IOWA_SOUTH_FT_TEXT, zone, FOOT)[:2]):
        site.tile(f"h{k}", body)  # the west half, in two tiles
    site.lists()
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit]
    )
    assert got is not None and "Iowa_South" in got.crs
    west = truth.x < to_mercator(LON, LAT)[0]
    assert_same_points(got.read.points, part(truth, west), within=0.004)  # feet at 1 mm
    assert float(got.read.points.z.max()) == pytest.approx(
        float(part(truth, west).z.max()), abs=0.002
    )


async def test_heights_in_feet_named_only_by_the_index_are_converted() -> None:
    truth = points(cloud())
    no_vertical = UTM_15_TEXT.split(",VERT_CS")[0].replace("COMPD_CS[", "X[", 1)
    router = Router()
    site = Site(router, unit(vert="6360"))
    site.tile("t", laz_tile(frame_points(truth, ZONE, FOOT), no_vertical))
    site.lists()
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit]
    )
    assert got is not None
    assert float(got.read.points.z.max()) == pytest.approx(float(truth.z.max()), abs=0.002)


async def test_a_tile_with_no_building_class_is_read_and_the_shell_classifies_it() -> None:
    truth = points(cloud(roof_class=1))
    assert not (truth.cls == lidar.BUILDING).any()
    router = Router()
    site = Site(router)
    site.tile("t", laz_tile(frame_points(truth, ZONE), UTM_15_TEXT))
    site.lists()
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit]
    )
    assert got is not None
    made = shell.derive(got.read.points, LON, LAT, box_m(40))
    assert made.code is None and made.classification == "own"


async def test_only_the_area_asked_for_comes_back() -> None:
    truth = points(cloud())
    router = Router()
    site = Site(router)
    site.tile("t", laz_tile(frame_points(truth, ZONE), UTM_15_TEXT))
    site.lists()
    small = lidar.box_around(LON, LAT, 5)
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, small, max_bytes=10**8, units=[site.unit]
    )
    assert got is not None
    x0, y0 = to_mercator(small[0], small[1])
    x1, y1 = to_mercator(small[2], small[3])
    p = got.read.points
    assert 0 < p.x.size < truth.x.size
    assert ((p.x >= x0) & (p.x <= x1) & (p.y >= y0) & (p.y <= y1)).all()


async def test_a_unit_in_a_system_not_read_is_passed_over_and_the_next_read() -> None:
    truth = points(cloud())
    router = Router()
    new = Site(router, unit("IA_New_D25", link=LINK + "_new", start=MS_2024 + 10**11))
    new.tile("n", laz_tile(frame_points(truth, ZONE), 'LOCAL_CS["arbitrary"]'))
    old = Site(router)
    old.tile("o", laz_tile(frame_points(truth, ZONE), UTM_15_TEXT))
    router.on("tnmaccess", tnm_doc(*new.tiles, *old.tiles))
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[old.unit, new.unit]
    )
    assert got is not None and got.unit == old.unit
    assert got.read.skipped == (
        "IA_New_D25: its coordinate system is not UTM or a two-parallel Lambert zone",
    )
    assert got.read.bytes == new.tiles[0][1] + old.tiles[0][1]  # both were downloaded


async def test_a_tile_with_no_stated_system_is_refused() -> None:
    truth = points(cloud())
    router = Router()
    site = Site(router)
    site.tile("t", laz_tile(frame_points(truth, ZONE), None))
    site.lists()
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit]
    )
    assert got is None


async def test_no_work_unit_no_tile_and_no_point_are_all_no_lidar() -> None:
    truth = points(cloud())
    router = Router()
    router.on("MapServer/24/query", {"features": []})
    assert await usgs_tiles.read_points(router.client(), LON, LAT, BOX, max_bytes=10**8) is None
    assert [r.url.host for r in router.requests] == ["index.nationalmap.gov"]  # no tile list asked
    router = Router()
    router.on("tnmaccess", tnm_doc())
    assert (
        await usgs_tiles.read_points(
            router.client(), LON, LAT, BOX, max_bytes=10**8, units=[unit()]
        )
        is None
    )
    far = shell.ShellPoints(
        truth.x + 5000, truth.y, truth.z, truth.cls, truth.return_number, truth.number_of_returns
    )
    router = Router()
    site = Site(router)
    site.tile("t", laz_tile(frame_points(far, ZONE), UTM_15_TEXT))
    site.lists()
    assert (
        await usgs_tiles.read_points(
            router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit]
        )
        is None
    )


async def test_only_the_three_newest_units_are_tried() -> None:
    router = Router()
    many = [unit(f"U{k}", start=MS_2024 + k) for k in range(5)]
    for u in many:
        router.on(f"/{u.name}.vpc", {"features": []})
    router.on("tnmaccess", httpx.Response(504))
    assert (
        await usgs_tiles.read_points(router.client(), LON, LAT, BOX, max_bytes=10**8, units=many)
        is None
    )
    asked = [str(r.url).rsplit("/", 1)[1] for r in router.requests if "vpc" in str(r.url)]
    assert asked == ["U4.vpc", "U3.vpc", "U2.vpc"]


async def test_when_the_tile_list_fails_the_units_own_list_is_read() -> None:
    truth = points(cloud())
    router = Router()
    site = Site(router)
    held = frame_points(truth, ZONE)
    site.tile("t", laz_tile(held, UTM_15_TEXT))
    w, s, e, n = BOX
    site.vpc({"t": (w - 0.001, s - 0.001, e + 0.001, n + 0.001), "far": (w + 1, s, e + 1, n)})
    router.on("tnmaccess", httpx.Response(504))
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit]
    )
    assert got is not None and got.lookup == "vpc" and got.tiles == (f"{LINK}/LAZ/t.laz",)
    tnm_asks = [r for r in router.requests if r.url.host == "tnmaccess.nationalmap.gov"]
    assert len(tnm_asks) == 4  # the client's three retries, then the units' own lists
    assert got.read.bytes > site.tiles[0][1]  # the list's bytes count against the cap too
    assert not any("far.laz" in str(r.url) for r in router.requests)


async def test_an_older_unit_with_no_list_of_its_own_is_passed_over() -> None:
    router = Router()
    router.on("tnmaccess", httpx.Response(504))
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[unit()]
    )
    assert got is None


async def test_the_byte_cap_refuses_before_downloading_when_the_sizes_are_listed() -> None:
    truth = points(cloud())
    router = Router()
    site = Site(router)
    body = laz_tile(frame_points(truth, ZONE), UTM_15_TEXT)
    site.tile("t", body, listed=90_000_000)
    site.lists()
    with pytest.raises(SourceError) as err:
        await usgs_tiles.read_points(
            router.client(), LON, LAT, BOX, max_bytes=50_000_000, units=[site.unit]
        )
    assert err.value.code == E.GEO_SOURCE_TOO_LARGE
    assert "90000000 bytes in 1 tiles" in err.value.detail
    assert not any(".laz" in str(r.url) for r in router.requests)  # nothing was fetched


async def test_the_byte_cap_stops_a_download_whose_size_was_not_listed() -> None:
    truth = points(cloud())
    router = Router()
    site = Site(router)
    body = laz_tile(frame_points(truth, ZONE), UTM_15_TEXT)
    site.tile("t", body)
    w, s, e, n = BOX
    site.vpc({"t": (w, s, e, n)})
    router.on("tnmaccess", httpx.Response(504))
    with pytest.raises(SourceError) as err:
        await usgs_tiles.read_points(
            router.client(), LON, LAT, BOX, max_bytes=len(body) // 2, units=[site.unit]
        )
    assert err.value.code == E.GEO_SOURCE_TOO_LARGE
    # one smaller unit after a refused one is still read, within what is left of the cap
    small = Site(router, unit("IA_Small_2015", link=LINK + "_small", start=MS_2024 - 10**11))
    small.tile("s", laz_tile(frame_points(truth, ZONE), UTM_15_TEXT))
    big = Site(router, unit("IA_Big_D24", link=LINK + "_big"))
    big.tile("b", body, listed=10**9)
    listed = tnm_doc(*big.tiles, *small.tiles)
    router.routes.insert(0, ("tnmaccess", lambda _r: httpx.Response(200, json=listed)))
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[big.unit, small.unit]
    )
    assert got is not None and got.unit == small.unit


async def test_a_corrupt_tile_is_unreadable_lidar() -> None:
    router = Router()
    site = Site(router)
    site.tile("t", b"LASF" + b"\x00" * 400)
    site.lists()
    with pytest.raises(SourceError) as err:
        await usgs_tiles.read_points(
            router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit]
        )
    assert err.value.code == E.GEO_LIDAR_UNREADABLE


async def test_an_index_that_fails_fails_the_read() -> None:
    router = Router()
    router.on("MapServer/24/query", httpx.Response(503))
    with pytest.raises(SourceError) as err:
        await usgs_tiles.read_points(router.client(), LON, LAT, BOX, max_bytes=10**8)
    assert err.value.code == E.GEO_SOURCE_HTTP and err.value.status == 503


async def test_a_read_past_its_deadline_is_a_timeout() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        if "tnmaccess" in str(request.url):
            return httpx.Response(200, json=tnm_doc((f"{LINK}/LAZ/t.laz", 10)))
        await asyncio.sleep(5)
        return httpx.Response(200, content=b"never")

    client = PoliteClient(transport=httpx.MockTransport(slow), host_interval_s=0)
    with pytest.raises(SourceError) as err:
        await usgs_tiles.read_points_within(
            0.2, client, LON, LAT, BOX, max_bytes=10**8, units=[unit()]
        )
    assert err.value.code == E.GEO_SOURCE_TIMEOUT and "0.2 s" in err.value.detail


# ------------------------------------------------------------------ a tile in parts


def in_ranges(
    body: bytes,
    *,
    refuse_from: int | None = None,
    status: int = 429,
    refuse_only: frozenset[int] = frozenset(),
) -> Any:
    """A file served as USGS's server serves a tile: a length, an entity tag, ranges. The
    range request numbered ``refuse_from`` (1 is the first) and those after get ``status``,
    and so do those numbered in ``refuse_only``."""
    asked = {"ranges": 0}

    def answer(request: httpx.Request) -> httpx.Response:
        headers = {"etag": '"t1"', "accept-ranges": "bytes"}
        wanted = request.headers.get("range")
        if wanted is None:
            return httpx.Response(200, content=body, headers=headers)
        asked["ranges"] += 1
        if refuse_from is not None and asked["ranges"] >= refuse_from:
            return httpx.Response(status)
        if asked["ranges"] in refuse_only:
            return httpx.Response(status)
        first, last = (int(v) for v in wanted.removeprefix("bytes=").split("-"))
        headers["content-range"] = f"bytes {first}-{last}/{len(body)}"
        return httpx.Response(206, content=body[first : last + 1], headers=headers)

    return answer


def tile_requests(router: Router, name: str) -> list[httpx.Request]:
    return [r for r in router.requests if r.url.path.endswith(name)]


async def test_a_tile_over_four_connections_gives_the_points_one_stream_gives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(geo_http, "MIN_PART_BYTES", 1)  # a synthetic tile is a few KB
    truth = points(cloud())
    body = laz_tile(frame_points(truth, ZONE), UTM_15_TEXT)
    reads = []
    for connections in (1, 4):
        router = Router()
        site = Site(router)
        url = site.tile("t1", b"")
        router.routes.insert(0, ("/LAZ/t1.laz", in_ranges(body)))
        site.tiles[0] = (url, len(body))
        site.lists()
        beats: list[int] = []
        got = await usgs_tiles.read_points(
            router.client(),
            LON,
            LAT,
            BOX,
            max_bytes=10**8,
            progress=beats.append,
            units=[site.unit],
            connections=connections,
        )
        assert got is not None and got.connections == connections and got.throttled is None
        assert got.read.bytes == len(body) and beats[-1] == len(body)
        asked = tile_requests(router, "t1.laz")
        assert len(asked) == connections and "range" not in asked[0].headers
        assert all("range" in r.headers for r in asked[1:])
        # the tile list is asked once, as one stream
        assert len(router.requests) == connections + 1
        reads.append(got.read.points)
    one, four = reads
    for name in ("x", "y", "z", "cls", "return_number", "number_of_returns"):
        assert np.array_equal(getattr(one, name), getattr(four, name)), name


async def test_with_one_connection_the_client_is_asked_as_it_always_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    truth = points(cloud())
    router = Router()
    site = Site(router)
    site.tile("t1", laz_tile(frame_points(truth, ZONE), UTM_15_TEXT))
    site.lists()
    client = router.client()
    asked: list[dict[str, Any]] = []
    plain = client.get

    async def spy(url: str, params: Any = None, **kw: Any) -> Any:
        asked.append({"url": url, **kw})
        return await plain(url, params, **kw)

    monkeypatch.setattr(client, "get", spy)
    for kw in ({}, {"connections": 1}):
        asked.clear()
        got = await usgs_tiles.read_points(
            client, LON, LAT, BOX, max_bytes=10**8, units=[site.unit], **kw
        )
        assert got is not None and got.connections == 1
        (tile,) = [a for a in asked if a["url"].endswith(".laz")]
        assert set(tile) == {"url", "max_bytes", "progress"}  # nothing of connections


async def test_the_tile_list_of_a_work_unit_is_one_stream_whatever_the_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(geo_http, "MIN_PART_BYTES", 1)
    truth = points(cloud())
    body = laz_tile(frame_points(truth, ZONE), UTM_15_TEXT)
    router = Router()
    site = Site(router)
    router.on("tnmaccess", httpx.Response(504))  # the products API fails: the unit's own list
    site.tile("t1", body)
    listing = json.dumps(
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "bbox": [BOX[0], BOX[1], 100.0, BOX[2], BOX[3], 200.0],
                    "assets": {"data": {"href": "./LAZ/t1.laz"}},
                }
            ],
        }
    ).encode()
    router.on(f"/{site.unit.name}.vpc", in_ranges(listing))
    got = await usgs_tiles.read_points(
        router.client(retries=0), LON, LAT, BOX, max_bytes=10**8, units=[site.unit], connections=4
    )
    assert got is not None and got.lookup == "vpc"
    (asked,) = tile_requests(router, ".vpc")
    assert "range" not in asked.headers


@pytest.mark.parametrize("status", [429, 503])
async def test_a_server_that_refuses_a_connection_is_reported_and_the_tile_is_read(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    monkeypatch.setattr(geo_http, "MIN_PART_BYTES", 1)
    truth = points(cloud())
    body = laz_tile(frame_points(truth, ZONE), UTM_15_TEXT)
    router = Router()
    site = Site(router)
    url = site.tile("t1", b"")
    router.routes.insert(0, ("/LAZ/t1.laz", in_ranges(body, refuse_from=2, status=status)))
    site.tiles[0] = (url, len(body))
    site.lists()
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit], connections=8
    )
    assert got is not None and (got.connections, got.throttled) == (2, status)
    assert got.throttled_url == url
    # refused, waited out and asked again up to the cap (EVAL_REPORT 165), then no more
    assert got.refusals == geo_http.MAX_PART_REFUSALS
    assert len(tile_requests(router, "t1.laz")) == 2 + geo_http.MAX_PART_REFUSALS
    assert_same_points(got.read.points, truth, within=0.003)


@pytest.mark.parametrize("status", [429, 503])
async def test_a_refused_connection_asked_again_is_used_and_counted(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """EVAL_REPORT 165: refused once, accepted when asked again; the read reports the refusal
    and its count, and the points are the ones one stream gives."""
    monkeypatch.setattr(geo_http, "MIN_PART_BYTES", 1)
    truth = points(cloud())
    body = laz_tile(frame_points(truth, ZONE), UTM_15_TEXT)
    router = Router()
    site = Site(router)
    url = site.tile("t1", b"")
    router.routes.insert(
        0, ("/LAZ/t1.laz", in_ranges(body, refuse_only=frozenset({2}), status=status))
    )
    site.tiles[0] = (url, len(body))
    site.lists()
    got = await usgs_tiles.read_points(
        router.client(), LON, LAT, BOX, max_bytes=10**8, units=[site.unit], connections=3
    )
    assert got is not None and (got.throttled, got.refusals) == (status, 1)
    assert got.throttled_url == url and got.connections == 3
    assert_same_points(got.read.points, truth, within=0.003)


async def test_the_cap_holds_over_several_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(geo_http, "MIN_PART_BYTES", 1)
    truth = points(cloud())
    body = laz_tile(frame_points(truth, ZONE), UTM_15_TEXT)
    for listed in (len(body), 10):  # listed over the cap; listed small and over it in truth
        router = Router()
        site = Site(router)
        url = site.tile("t1", b"")
        router.routes.insert(0, ("/LAZ/t1.laz", in_ranges(body)))
        site.tiles[0] = (url, listed)
        site.lists()
        with pytest.raises(SourceError) as err:
            await usgs_tiles.read_points(
                router.client(),
                LON,
                LAT,
                BOX,
                max_bytes=len(body) - 1,
                units=[site.unit],
                connections=4,
            )
        assert err.value.code == E.GEO_SOURCE_TOO_LARGE
        # never a part of a tile that is over the cap
        assert len(tile_requests(router, "t1.laz")) == (0 if listed == len(body) else 1)


async def test_a_read_in_parts_past_its_deadline_is_a_timeout_and_leaves_nothing_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Four connections open and every one held by the server: the deadline stops them all."""
    monkeypatch.setattr(geo_http, "MIN_PART_BYTES", 1)
    never = asyncio.Event()
    tile = Server(body_of(40_000))
    for ordinal in range(4):
        tile.stream_options[ordinal] = {"hold_after": 2_000, "gate": never}

    class Both(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if "tnmaccess" in str(request.url):
                listed = tnm_doc((f"{LINK}/LAZ/t.laz", 40_000))
                return httpx.Response(200, json=listed, request=request)
            return await tile.handle_async_request(request)

    async def at_once(_s: float) -> None:
        return None

    client = PoliteClient(transport=Both(), host_interval_s=0, sleep=at_once)
    before = asyncio.all_tasks()
    with pytest.raises(SourceError) as err:
        await usgs_tiles.read_points_within(
            0.2, client, LON, LAT, BOX, max_bytes=10**8, units=[unit()], connections=4
        )
    assert err.value.code == E.GEO_SOURCE_TIMEOUT and "0.2 s" in err.value.detail
    assert len(tile.requests) == 4 and all(s.closed for s in tile.streams)
    assert asyncio.all_tasks() == before


def test_the_summary_is_measured_as_the_federal_one_is_with_the_units_year() -> None:
    p = points(cloud())
    got = usgs_tiles.TilesRead(
        read=shell.PointsRead(p, "IA_Test_1_D24", LINK, 2, 999, ("X: thin",)),
        unit=unit(),
        lookup="tnm",
        tiles=("a", "b"),
        seconds_download=1.0,
        seconds_decode=1.0,
    )
    summary = usgs_tiles.summarize(got, LON, LAT, BOX)
    plain = lidar.Points(p.x, p.y, p.z, p.cls)
    x0, y0 = to_mercator(BOX[0], BOX[1])
    x1, y1 = to_mercator(BOX[2], BOX[3])
    in_box, area, building, drawn = lidar.measure_drawn(plain, LON, LAT, (x0, y0, x1, y1))
    assert (summary.points, summary.box_area_m2, summary.building, summary.outline_method) == (
        in_box,
        area,
        building,
        drawn,
    )
    assert (summary.project, summary.year, summary.ept_url, summary.nodes, summary.bytes) == (
        "IA_Test_1_D24",
        2024,
        LINK,
        2,
        999,
    )
    assert summary.skipped == ("X: thin",)


# ------------------------------------------------------------------ the client's capped read


def body_server(body: bytes, *, length: bool = True, gzip_it: bool = False) -> Router:
    router = Router()
    data = gzip.compress(body) if gzip_it else body
    headers = {"content-encoding": "gzip"} if gzip_it else {}

    def answer(_r: httpx.Request) -> httpx.Response:
        if length:
            return httpx.Response(200, content=data, headers=headers)

        async def chunks() -> AsyncIterator[bytes]:  # no length: the body as it comes
            for i in range(0, len(data), 1000):
                yield data[i : i + 1000]

        return httpx.Response(200, content=chunks(), headers=headers)

    router.on("/file", answer)
    return router


async def test_the_capped_read_returns_what_the_plain_one_does() -> None:
    body = bytes(range(256)) * 400
    for length in (True, False):
        router = body_server(body, length=length)
        client = router.client()
        plain = await client.get("https://h.test/file")
        seen: list[int] = []
        capped = await client.get("https://h.test/file", max_bytes=len(body), progress=seen.append)
        assert capped.content == plain.content == body and capped.status == 200
        assert seen and seen[-1] == len(body) and seen == sorted(seen)
    zipped = body_server(json.dumps({"a": list(range(500))}).encode(), gzip_it=True)
    got = await zipped.client().get("https://h.test/file", max_bytes=10**6)
    assert got.json() == {"a": list(range(500))}


async def test_the_capped_read_stops_past_the_cap_and_is_not_retried() -> None:
    body = b"x" * 50_000
    for length in (True, False):
        router = body_server(body, length=length)
        with pytest.raises(SourceError) as err:
            await router.client().get("https://h.test/file", max_bytes=10_000)
        assert err.value.code == E.GEO_SOURCE_TOO_LARGE and len(router.requests) == 1


async def test_the_capped_read_still_retries_a_server_error() -> None:
    router = Router()
    answers = iter([httpx.Response(503), httpx.Response(200, content=b"ok")])
    router.on("/file", lambda _r: next(answers))
    got = await router.client().get("https://h.test/file", max_bytes=10)
    assert got.content == b"ok" and len(router.requests) == 2
    router = Router()
    router.on("/file", httpx.Response(404))
    with pytest.raises(SourceError) as err:
        await router.client().get("https://h.test/file", max_bytes=10)
    assert err.value.status == 404 and err.value.code == E.GEO_SOURCE_HTTP


def test_the_area_box_is_held_by_the_tiles_box() -> None:
    zone = lcc.parse(IOWA_SOUTH_FT_TEXT)
    assert zone is not None
    frame = usgs_tiles.Frame(zone, FOOT, IOWA_SOUTH_FT_TEXT)
    x0, y0, x1, y1 = usgs_tiles.tile_box(BOX, frame)
    w, s, e, n = BOX
    lons = np.linspace(w, e, 9)
    lats = np.linspace(s, n, 9)
    lon, lat = np.meshgrid(lons, lats)
    x, y = lcc.forward(lon.ravel(), lat.ravel(), zone)
    assert (x >= x0 - 1e-6).all() and (x <= x1 + 1e-6).all()
    assert (y >= y0 - 1e-6).all() and (y <= y1 + 1e-6).all()
    assert (x1 - x0) * FOOT == pytest.approx(80, rel=0.01)  # 80 m on the ground


def test_a_tile_is_cut_to_the_area_as_it_is_decoded() -> None:
    # A tile holds millions of points and the area thousands: each chunk is cut on both axes
    # before the next is read, so what is kept is the area's points and no more.
    truth = points(cloud())
    held = frame_points(truth, ZONE)
    small = lidar.box_around(LON, LAT, 5)
    raw, frame = usgs_tiles.decode_tile(laz_tile(held, UTM_15_TEXT), small, "5703")
    assert isinstance(frame, usgs_tiles.Frame)
    x0, y0, x1, y1 = usgs_tiles.tile_box(small, frame)
    assert 0 < raw.x.size < held.x.size
    assert ((raw.x >= x0) & (raw.x <= x1) & (raw.y >= y0) & (raw.y <= y1)).all()


async def test_a_stated_length_over_the_cap_is_refused_before_the_body_is_read() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(50):
            yield b"x" * 1000

    router = Router()
    router.on(
        "/file",
        lambda _r: httpx.Response(200, content=chunks(), headers={"content-length": "50000"}),
    )
    seen: list[int] = []
    with pytest.raises(SourceError) as err:
        await router.client().get("https://h.test/file", max_bytes=10_000, progress=seen.append)
    assert err.value.code == E.GEO_SOURCE_TOO_LARGE and seen == []


def test_a_system_stated_after_the_points_is_read() -> None:
    truth = points(cloud())
    held = frame_points(truth, ZONE)
    data = laz_tile(held, UTM_15_TEXT, extended=True)
    import laspy

    with laspy.open(io.BytesIO(data)) as reader:
        assert not [v for v in reader.header.vlrs if v.record_id == 2112]
    raw, frame = usgs_tiles.decode_tile(data, BOX, "5703")
    assert isinstance(frame, usgs_tiles.Frame) and raw.x.size == held.x.size
