"""basis.geo.noaa: the second public lidar source (EVAL_REPORT 137). The packaged index, the
lookup, and a read from a scripted survey served in UTM coordinates: the points come back where
the federal reader would put them, so the shell is the same shell. No network."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from geotest_support import Router

from basis.errors.codes import E
from basis.geo import lidar, noaa, shell, tm
from basis.geo.geometry import from_mercator, to_mercator
from basis.geo.http import SourceError

from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, points
from .test_tm import UTM_10_TEXT

ZONE = tm.utm(15)  # the tests' pin (93.6 W) is in zone 15, central meridian 93 W
UTM_15_TEXT = UTM_10_TEXT.replace('"central_meridian",-123', '"central_meridian",-93')
BOX = lidar.box_around(LON, LAT, 40)


def ring_around(lon: float, lat: float, half_deg: float = 0.2) -> tuple[tuple[float, float], ...]:
    return (
        (lon - half_deg, lat - half_deg),
        (lon + half_deg, lat - half_deg),
        (lon + half_deg, lat + half_deg),
        (lon - half_deg, lat + half_deg),
    )


def survey(ident: str, year: int | None, *, count: int = 10, at: float = LON) -> noaa.Survey:
    ring = ring_around(at, LAT)
    return noaa.Survey(
        id=ident,
        title=f"{year} Test Lidar" if year else "Test Lidar",
        year=year,
        count=count,
        ept_url=f"https://noaa.test/{ident}/ept.json",
        bbox=(at - 0.2, LAT - 0.2, at + 0.2, LAT + 0.2),
        rings=(ring,),
    )


def in_survey_frame(
    p: shell.ShellPoints, projection: tm.Projection | None, z_unit_m: float = 1.0
) -> shell.ShellPoints:
    """The product's points as a survey would hold them: projected, heights in its unit."""
    if projection is None:
        x, y = p.x, p.y
    else:
        lonlat = [from_mercator(float(a), float(b)) for a, b in zip(p.x, p.y, strict=True)]
        x, y = tm.forward(
            np.array([q[0] for q in lonlat]), np.array([q[1] for q in lonlat]), projection
        )
    return shell.ShellPoints(
        x, y, p.z / z_unit_m, p.cls, p.return_number, p.number_of_returns, p.project
    )


def laz(p: shell.ShellPoints) -> bytes:
    import laspy

    header = laspy.LasHeader(point_format=6, version="1.4")
    header.offsets = [float(p.x.min()), float(p.y.min()), float(p.z.min())]
    header.scales = [0.001, 0.001, 0.001]
    las = laspy.LasData(header)
    las.x, las.y, las.z = p.x, p.y, p.z
    las.classification = p.cls.astype(np.uint8)
    las.return_number = p.return_number.astype(np.uint8)
    las.number_of_returns = p.number_of_returns.astype(np.uint8)
    out = io.BytesIO()
    las.write(out, laz_backend=laspy.LazBackend.Lazrs)
    return out.getvalue()


def serve(
    router: Router,
    s: noaa.Survey,
    held: shell.ShellPoints,
    *,
    wkt: str = UTM_15_TEXT,
    horizontal: str = "6344",
    data_type: str = "laszip",
) -> None:
    pad = 2000.0
    root = [
        float(held.x.min()) - pad,
        float(held.y.min()) - pad,
        -pad,
        float(held.x.min()) + pad,
        float(held.y.min()) + pad,
        pad,
    ]
    router.on(
        f"/{s.id}/ept.json",
        {"bounds": root, "srs": {"horizontal": horizontal, "wkt": wkt}, "dataType": data_type},
    )
    router.on(f"/{s.id}/ept-hierarchy/0-0-0-0.json", {"0-0-0-0": int(held.x.size)})
    router.on(f"/{s.id}/ept-data/0-0-0-0.laz", httpx.Response(200, content=laz(held)))


# ------------------------------------------------------------------ the packaged index


def test_the_packaged_index_is_whole_and_points_at_noaas_bucket() -> None:
    surveys = noaa.load_index()
    assert len(surveys) > 900
    assert len({s.id for s in surveys}) == len(surveys)
    for s in surveys:
        assert s.ept_url.startswith(noaa.BUCKET + "/") and s.ept_url.endswith("/ept.json")
        assert s.rings and all(len(ring) >= 3 for ring in s.rings)
        w, south, e, n = s.bbox
        assert all(w <= x <= e and south <= y <= n for ring in s.rings for x, y in ring)
        assert s.year is None or 1990 <= s.year <= 2100
    assert noaa.INDEX_PATH.stat().st_size < 5 * 1024 * 1024  # the repository's file limit


def test_the_index_finds_the_surveys_the_research_read() -> None:
    # Section 137.1: Eugene and Raleigh are not in the federal index; NOAA holds the Oregon
    # consortium's 2013 survey and North Carolina's 2015 one. Boise and Denver have none.
    surveys = noaa.load_index()
    eugene = noaa.rank(surveys, -123.087, 44.052)
    assert [s.id for s in eugene[:2]] == ["8866", "1078"] and eugene[0].year == 2013
    raleigh = noaa.rank(surveys, -78.64, 35.78)
    assert raleigh[0].id == "6209" and raleigh[0].year == 2015
    assert raleigh[-1].year == 2001  # the old statewide survey shares the outline, ranked last
    assert noaa.rank(surveys, -116.2, 43.615) == []
    assert noaa.rank(surveys, -104.99, 39.74) == []


def test_ranking_is_newest_first_then_more_points_and_undated_last() -> None:
    surveys = [
        survey("1", 2008),
        survey("2", None, count=99),
        survey("3", 2015, count=5),
        survey("4", 2015, count=50),
        survey("5", 2020, at=LON + 5),  # elsewhere
    ]
    assert [s.id for s in noaa.rank(surveys, LON, LAT)] == ["4", "3", "1", "2"]
    assert noaa.rank(surveys, LON + 2, LAT) == []


def test_a_point_in_the_box_of_an_outline_but_outside_it_is_not_held() -> None:
    wedge = noaa.Survey(
        "9", "", 2010, 1, "https://noaa.test/9/ept.json", (0, 0, 2, 2), (((0, 0), (2, 0), (0, 2)),)
    )
    assert wedge.holds(0.5, 0.5) and not wedge.holds(1.8, 1.8) and not wedge.holds(3, 0.5)
    assert wedge.name == "NOAA 9"
    assert survey("8866", 2013).name == "NOAA 8866: 2013 Test Lidar"


# ------------------------------------------------------------------ building the index


def item(ident: str, ring: list[list[float]], **props: Any) -> dict[str, Any]:
    return {
        "id": f"DigitalCoast_DAV:id_{ident}",
        "geometry": {"type": "Polygon", "coordinates": [ring]},
        "properties": {"pc:count": 7, **props},
        "assets": {"ept": {"href": f"{noaa.BUCKET}/geoid18/{ident}/ept.json"}},
    }


SQUARE = [[-80.0, 30.0], [-79.0, 30.0], [-79.0, 31.0], [-80.0, 31.0], [-80.0, 30.0]]


def test_the_index_is_built_from_the_catalogue_with_a_year_for_each_survey() -> None:
    wiggly = [
        [-80.0, 30.0],
        [-79.5, 30.0004],
        [-79.0, 30.0],
        [-79.0, 31.0],
        [-80.0, 31.0],
        [-80.0, 30.0],
    ]
    hole = [[-79.6, 30.4], [-79.4, 30.4], [-79.4, 30.6], [-79.6, 30.6], [-79.6, 30.4]]
    tiny = [
        [-70.00001, 40.00001],
        [-70.00002, 40.00001],
        [-70.00002, 40.00002],
        [-70.00001, 40.00001],
    ]
    collection = {
        "features": [
            item("30", wiggly, start_datetime="2015-03-01T00:00:00Z"),
            item("4", SQUARE),  # no date: the title's year
            item("5", SQUARE),  # no date and no year in its title
            {**item("6", SQUARE), "geometry": {"type": "Polygon", "coordinates": [SQUARE, hole]}},
            {
                **item("7", SQUARE),
                "geometry": {"type": "MultiPolygon", "coordinates": [[SQUARE], [tiny]]},
            },
            {**item("8", SQUARE), "assets": {}},  # no tiles: left out
            {**item("9", SQUARE), "id": "something else"},
            {**item("10", SQUARE), "geometry": {"type": "Point", "coordinates": [0, 0]}},
        ]
    }
    titles = {"30": "2014 - 2016 A Lidar", "4": "2009 B Lidar: Somewhere", "5": "C Lidar 2011"}
    doc = noaa.build_index(collection, titles, fetched_on="2026-12-15")
    rows = {r["id"]: r for r in doc["surveys"]}
    assert list(rows) == ["4", "5", "6", "7", "30"]  # by number
    assert rows["30"]["year"] == 2015 and rows["4"]["year"] == 2009 and rows["5"]["year"] is None
    assert len(rows["30"]["rings"][0]) == 4  # the 40 m wiggle is simplified away
    assert len(rows["6"]["rings"]) == 1  # the hole is dropped
    small = rows["7"]["rings"][1]
    assert len(small) == 4 and small[0] != small[2]  # a survey under the tolerance keeps a box
    assert rows["7"]["bbox"][0] == -80.0 and rows["7"]["bbox"][2] == -70.0
    assert rows["4"]["count"] == 7 and rows["4"]["ept"].endswith("/geoid18/4/ept.json")
    assert doc["fetched_on"] == "2026-12-15" and doc["source"] == noaa.CATALOG_URL
    # what is written is what is read back
    assert json.loads(noaa.dump(doc)) == doc
    assert noaa.dump(doc).count("\n") == len(rows) + 9  # one survey a line


def test_titles_come_from_the_catalogues_links() -> None:
    catalog = {
        "links": [
            {"rel": "root", "href": "./catalog.json"},
            {
                "rel": "item",
                "href": "./DigitalCoast_DAV:id_9079/DigitalCoast_DAV:id_9079.json",
                "title": "2017 X",
            },
            {"rel": "item", "href": "./DigitalCoast_DAV:id_12/DigitalCoast_DAV:id_12.json"},
        ]
    }
    assert noaa.titles_of(catalog) == {"9079": "2017 X"}


def test_writing_refuses_a_catalogue_that_is_nearly_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "noaa_ept.json"
    monkeypatch.setattr(noaa, "INDEX_PATH", target)
    collection, catalog = tmp_path / "c.json", tmp_path / "t.json"
    collection.write_text(json.dumps({"features": [item("4", SQUARE)]}))
    catalog.write_text(json.dumps({"links": []}))
    args = ["--write", "--on", "2026-12-15", "--from-files", str(collection), str(catalog)]
    assert noaa.main(args) == 1 and not target.exists()
    assert "not written" in capsys.readouterr().err
    collection.write_text(json.dumps({"features": [item(str(k), SQUARE) for k in range(1, 121)]}))
    assert noaa.main(args) == 0
    assert len(noaa.load_index(target)) == 120
    with pytest.raises(SystemExit):
        noaa.main(["--write"])  # the day the catalogue was fetched is required


# ------------------------------------------------------------------ the coordinate frame


def test_a_survey_is_read_only_in_a_system_and_units_its_text_states() -> None:
    meta = {"dataType": "laszip", "srs": {"horizontal": "6344", "wkt": UTM_15_TEXT}}
    frame = noaa.frame_of(meta, "n", "u")
    assert frame.projection == ZONE and frame.z_unit_m == 1.0
    feet = UTM_15_TEXT.replace(
        'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Gravity-related height",UP]',
        'UNIT["US survey foot",0.3048006096012192],AXIS["Gravity-related height",UP]',
    )
    assert noaa.frame_of(
        {**meta, "srs": {"horizontal": "6344", "wkt": feet}}, "n", "u"
    ).z_unit_m == pytest.approx(0.3048006096)
    mercator = noaa.frame_of({**meta, "srs": {"horizontal": "3857", "wkt": UTM_15_TEXT}}, "n", "u")
    assert mercator.projection is None
    refused = [
        {**meta, "dataType": "binary"},
        {
            **meta,
            "srs": {"horizontal": "6344", "wkt": UTM_15_TEXT.split(",VERT_CS")[0] + "]"},
        },  # no heights' unit
        {
            **meta,
            "srs": {
                "horizontal": "2264",
                "wkt": UTM_15_TEXT.replace("Transverse_Mercator", "Lambert_Conformal_Conic_2SP"),
            },
        },
        {**meta, "srs": {}},
        {"dataType": "laszip"},
    ]
    for bad in refused:
        with pytest.raises(SourceError) as err:
            noaa.frame_of(bad, "n", "u")
        assert err.value.code == E.GEO_LIDAR_UNREADABLE


# ------------------------------------------------------------------ the read


async def test_a_utm_survey_gives_the_shell_the_federal_tiles_would() -> None:
    truth = points(cloud())
    s = survey("8866", 2013)
    router = Router()
    serve(router, s, in_survey_frame(truth, ZONE))
    read = await noaa.read_points(router.client(), LON, LAT, BOX, max_nodes=8, surveys=[s])
    assert read is not None and read.project == "NOAA 8866: 2013 Test Lidar"
    assert read.ept_url == s.ept_url and read.nodes == 1 and read.bytes > 0 and read.skipped == ()
    got = read.points
    assert got.x.size == truth.x.size
    from scipy.spatial import cKDTree

    # the tile stores millimetres: every point is back within 3 mm of where it was
    apart, nearest = cKDTree(np.column_stack([truth.x, truth.y, truth.z])).query(
        np.column_stack([got.x, got.y, got.z])
    )
    assert float(apart.max()) < 0.003
    assert (got.cls == truth.cls[nearest]).all()
    a = shell.derive(truth, LON, LAT, box_m(40))
    b = shell.derive(got, LON, LAT, box_m(40))
    assert b.code is None and b.classification == a.classification
    assert b.roof_plan_m2 == pytest.approx(a.roof_plan_m2, rel=0.01)  # type: ignore[arg-type]
    assert b.perimeter_m == pytest.approx(a.perimeter_m, rel=0.01)  # type: ignore[arg-type]
    assert b.eave_main_m == pytest.approx(a.eave_main_m, abs=0.02)  # type: ignore[arg-type]


async def test_heights_in_feet_come_back_in_metres() -> None:
    truth = points(cloud())
    foot = 1200.0 / 3937.0
    feet_text = UTM_15_TEXT.replace(
        'UNIT["metre",1,AUTHORITY["EPSG","9001"]],AXIS["Gravity-related height",UP]',
        'UNIT["US survey foot",0.3048006096012192],AXIS["Gravity-related height",UP]',
    )
    s = survey("7", 2012)
    router = Router()
    serve(router, s, in_survey_frame(truth, ZONE, foot), wkt=feet_text)
    read = await noaa.read_points(router.client(), LON, LAT, BOX, max_nodes=8, surveys=[s])
    assert read is not None
    assert float(read.points.z.min()) == pytest.approx(float(truth.z.min()), abs=0.002)
    assert float(read.points.z.max()) == pytest.approx(float(truth.z.max()), abs=0.002)


async def test_a_survey_already_in_web_mercator_is_read_as_it_is() -> None:
    truth = points(cloud())
    s = survey("3", 2019)
    router = Router()
    serve(router, s, in_survey_frame(truth, None), horizontal="3857")
    read = await noaa.read_points(router.client(), LON, LAT, BOX, max_nodes=8, surveys=[s])
    assert read is not None and read.points.x.size == truth.x.size
    assert float(np.abs(np.sort(read.points.x) - np.sort(truth.x)).max()) < 0.002


async def test_only_the_box_asked_for_comes_back() -> None:
    truth = points(cloud())
    s = survey("8866", 2013)
    router = Router()
    serve(router, s, in_survey_frame(truth, ZONE))
    small = lidar.box_around(LON, LAT, 5)
    read = await noaa.read_points(router.client(), LON, LAT, small, max_nodes=8, surveys=[s])
    assert read is not None and 0 < read.points.x.size < truth.x.size
    x0, y0 = to_mercator(small[0], small[1])
    x1, y1 = to_mercator(small[2], small[3])
    p = read.points
    assert ((p.x >= x0) & (p.x <= x1) & (p.y >= y0) & (p.y <= y1)).all()
    inside = (truth.x >= x0) & (truth.x <= x1) & (truth.y >= y0) & (truth.y <= y1)
    assert abs(int(p.x.size) - int(inside.sum())) <= 3  # points within a millimetre of the edge


async def test_the_newest_survey_with_a_point_in_the_box_is_read() -> None:
    truth = points(cloud())
    far = shell.ShellPoints(
        truth.x + 5000, truth.y, truth.z, truth.cls, truth.return_number, truth.number_of_returns
    )
    new, unreadable, old = survey("30", 2022), survey("20", 2018), survey("10", 2009)
    router = Router()
    serve(router, new, in_survey_frame(far, ZONE))  # its outline holds the pin, its points do not
    serve(router, unreadable, in_survey_frame(truth, ZONE), wkt='LOCAL_CS["unknown"]')
    serve(router, old, in_survey_frame(truth, ZONE))
    read = await noaa.read_points(
        router.client(), LON, LAT, BOX, max_nodes=8, surveys=[old, new, unreadable]
    )
    assert read is not None and read.project == old.name
    assert read.skipped == (new.name, unreadable.name)
    # the unreadable survey's tiles were never fetched
    assert not any("/20/ept-data/" in str(r.url) for r in router.requests)


async def test_no_survey_and_no_points_are_both_no_lidar() -> None:
    truth = points(cloud())
    far = shell.ShellPoints(
        truth.x + 5000, truth.y, truth.z, truth.cls, truth.return_number, truth.number_of_returns
    )
    router = Router()
    assert await noaa.read_points(router.client(), LON, LAT, BOX, max_nodes=8, surveys=[]) is None
    assert router.requests == []
    empties = [survey(str(k), 2000 + k) for k in range(1, 6)]
    for s in empties:
        serve(router, s, in_survey_frame(far, ZONE))
    assert (
        await noaa.read_points(router.client(), LON, LAT, BOX, max_nodes=8, surveys=empties) is None
    )
    asked = {str(r.url).split("/")[3] for r in router.requests}
    assert asked == {"5", "4", "3"}  # the three newest, as the federal reader tries three


async def test_a_source_that_fails_raises_as_the_federal_reader_does() -> None:
    truth = points(cloud())
    s = survey("8866", 2013)
    router = Router()
    router.on("/8866/ept.json", {"no": "bounds"})
    with pytest.raises(SourceError) as err:
        await noaa.read_points(router.client(), LON, LAT, BOX, max_nodes=8, surveys=[s])
    assert err.value.code == E.GEO_LIDAR_UNREADABLE
    router = Router()
    serve(router, s, in_survey_frame(truth, ZONE))
    with pytest.raises(SourceError) as many:
        await noaa.read_points(router.client(), LON, LAT, BOX, max_nodes=0, surveys=[s])
    assert many.value.code == E.GEO_LIDAR_UNREADABLE  # more tiles than the limit


def test_the_year_of_a_stored_record_is_its_surveys() -> None:
    surveys = [survey("8866", 2013), survey("5", None)]
    assert noaa.survey_year("NOAA 8866: 2013 Test Lidar", surveys) == 2013
    assert noaa.survey_year("NOAA 5", surveys) is None
    assert noaa.survey_year("NOAA 77: gone from the index", surveys) is None
    assert noaa.survey_year("WI_Test_2018", surveys) is None
    assert (
        noaa.survey_year("NOAA 6209: 2015 NCFMP Lidar: Statewide North Carolina (Phase 3)") == 2015
    )
