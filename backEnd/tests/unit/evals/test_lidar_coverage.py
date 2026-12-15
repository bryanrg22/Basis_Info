"""The lidar coverage harness (:mod:`evals.lidar_coverage`, EVAL_REPORT 130): the population it
draws from, the index test, the house it picks, how one house is scored and how the outcomes
are counted. No network: the sources answer through a fake transport and the houses are
synthetic point clouds."""

from __future__ import annotations

import argparse
import json
import math
import random
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from geotest_support import Router

from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo.geometry import from_mercator
from basis.geo.http import SourceError
from evals import lidar_coverage as lc
from evals import measure_points

from ..geo.test_parcels_and_lidar import LAT, LON
from ..geo.test_shell import CX, CY, K, cloud, points

HEADER = "STATEFP,COUNTYFP,TRACTCE,BLKGRPCE,POPULATION,LATITUDE,LONGITUDE\n"


def group(geoid: str, population: int, lat: float = 40.0, lon: float = -90.0) -> lc.BlockGroup:
    return lc.BlockGroup(geoid, geoid[:2], population, lat, lon)


# ------------------------------------------------------------------ the population


def test_the_census_file_is_read_with_its_mark_signs_and_empty_groups(tmp_path: Path) -> None:
    """The file starts with a byte-order mark, writes ``+32.4`` and ``-086.4``, and lists block
    groups nobody lives in: those are dropped (no one to draw, no address to ask about)."""
    path = tmp_path / "bg.txt"
    path.write_bytes(
        b"\xef\xbb\xbf"
        + (
            HEADER + "01,001,020100,1,575,+32.464466,-086.486302\n"
            "01,001,020100,2,0,+32.482744,-086.486741\n"
            "72,127,009800,3,1200,+18.400000,-066.100000\n"
        ).encode()
    )
    got = lc.read_block_groups(path)
    assert [g.geoid for g in got] == ["010010201001", "721270098003"]
    assert got[0] == lc.BlockGroup("010010201001", "01", 575, 32.464466, -86.486302)
    assert lc.STATES[got[1].state] == "PR"


def test_every_state_code_has_one_abbreviation() -> None:
    assert len(lc.STATES) == 52  # 50 states, DC, Puerto Rico
    assert len(set(lc.STATES.values())) == 52
    assert all(len(k) == 2 and k.isdigit() and len(v) == 2 for k, v in lc.STATES.items())
    assert lc.STATES["51"] == "VA" and lc.STATES["11"] == "DC"


def test_a_draw_is_seeded_and_its_first_draws_are_a_draw() -> None:
    groups = [group(f"{i:012d}", 1 + i % 7) for i in range(500)]
    assert lc.draw(groups, 50, seed=3) == lc.draw(groups, 50, seed=3)
    assert lc.draw(groups, 50, seed=3) != lc.draw(groups, 50, seed=4)
    assert lc.draw(groups, 50, seed=3)[:20] == lc.draw(groups, 20, seed=3)
    assert lc.draw(groups, 0) == []
    assert all(0 <= i < 500 for i in lc.draw(groups, 2000, seed=9))


def test_a_draw_follows_the_population() -> None:
    """Three groups of 1, 3 and 6 people: drawn 10 %, 30 % and 60 % of the time."""
    groups = [group("000000000001", 1), group("000000000002", 3), group("000000000003", 6)]
    counts = Counter(lc.draw(groups, 20_000, seed=1))
    assert counts[0] / 20_000 == pytest.approx(0.1, abs=0.01)
    assert counts[1] / 20_000 == pytest.approx(0.3, abs=0.015)
    assert counts[2] / 20_000 == pytest.approx(0.6, abs=0.015)
    assert set(lc.draw([group("000000000009", 5)], 10)) == {0}


def test_a_draw_refuses_nothing_to_draw_from() -> None:
    with pytest.raises(ValueError, match="no block group"):
        lc.draw([], 3)
    with pytest.raises(ValueError, match="negative"):
        lc.draw([group("000000000001", 1)], -1)


# ------------------------------------------------------------------ the index


def square(name: str, west: float, south: float, size: float, count: int = 1) -> dict[str, Any]:
    ring = [
        [west, south],
        [west + size, south],
        [west + size, south + size],
        [west, south + size],
        [west, south],
    ]
    return {
        "type": "Feature",
        "properties": {"name": name, "count": count, "url": f"https://x/{name}/ept.json"},
        "geometry": {"type": "MultiPolygon", "coordinates": [[ring]]},
    }


def test_the_boxed_index_ranks_exactly_as_the_product_does() -> None:
    """Testing only the projects whose box holds the point must change nothing: the same
    projects in the same order as :func:`basis.geo.lidar.rank_projects` over all of them,
    ties, undated names and a feature without an outline included."""
    rng = random.Random(5)
    features: list[dict[str, Any]] = []
    for i in range(120):
        year = rng.choice(["2012", "2018", "2018", "2021", "D22", ""])
        name = f"XX_Place{i}_{year}" if year else f"XX_Place{i}"
        features.append(
            square(name, rng.uniform(-100, -80), rng.uniform(30, 45), rng.uniform(0.5, 6), i % 4)
        )
    features.insert(7, {"type": "Feature", "properties": {"name": "broken"}, "geometry": None})
    index = lc.ProjectIndex(features)
    assert len(index) == 120
    some_covered = 0
    for _ in range(400):
        lon, lat = rng.uniform(-102, -72), rng.uniform(28, 52)
        want = lidar.rank_projects(features, lon, lat)
        assert index.ranked(lon, lat) == want
        some_covered += bool(want)
    assert 50 < some_covered < 400  # the points fall both inside and outside the projects


def test_availability_names_the_project_the_product_reads_first() -> None:
    index = lc.ProjectIndex(
        [
            square("AA_Old_2010", -91, 39, 2),
            square("AA_New_2019", -91, 39, 2),
            square("AA_Delivery_D22", -80, 30, 1),
        ]
    )
    rows = lc.availability(
        [
            group("010000000001", 100, 40.0, -90.0),
            group("020000000001", 300, 30.5, -79.5),
            group("020000000002", 600, 10.0, -10.0),
        ],
        index,
    )
    assert [(r["projects"], r["newest"], r["year"]) for r in rows] == [
        (2, "AA_New_2019", 2019),
        (1, "AA_Delivery_D22", None),
        (0, None, None),
    ]
    got = lc.summarize_availability(rows)
    assert got["block_groups"] == 3 and got["population"] == 1000
    assert got["population_share"] == pytest.approx(0.4)
    assert got["block_group_share"] == pytest.approx(2 / 3)
    bands = {b["band"]: b["population"] for b in got["bands"]}
    assert bands == {
        "2020 or later": 0,
        "2017 to 2019": 100,
        "2013 to 2016": 0,
        "2012 or earlier": 0,
        lc.UNDATED: 300,
        lc.NO_PROJECT: 600,
    }
    assert sum(bands.values()) == got["population"]
    # The candidate reads D22 as 2022: nobody's first project changes here (each point has one
    # ranking either way), and the undated 300 people move into the newest band.
    assert [(r["newest_by_suffix"], r["year_by_suffix"]) for r in rows] == [
        ("AA_New_2019", 2019),
        ("AA_Delivery_D22", 2022),
        (None, None),
    ]
    assert got["suffix"]["changed_share"] == 0.0
    assert got["suffix"]["years_newer_median"] is None
    suffix = {b["band"]: b["population"] for b in got["suffix"]["bands"]}
    assert suffix["2020 or later"] == 300 and suffix[lc.UNDATED] == 0
    assert sum(suffix.values()) == got["population"]
    # Lowest share first: state 02 has 300 of 900 people under a project.
    assert [(s["state"], s["block_groups"]) for s in got["states"]] == [("AK", 2), ("AL", 1)]
    assert got["states"][0]["share"] == pytest.approx(1 / 3)


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("AL_SWCentral_1_B22", 2022),
        ("AK_EMRI_1_D24", 2024),
        ("AK_TyphoonMerbokNV5_1_F23", 2023),
        ("VA_Fairfax_County_2018", 2018),  # a four-digit year is read as the product reads it
        ("USGS_LPC_TN_27County_blk2_2015_LAS_2017", 2017),
        ("FL_Everglades_2020_D20", 2020),
        ("MN_FullState", None),
        ("NY_NewYorkCity", None),
        ("XX_Place_D2", None),  # one digit is not a year
        ("XX_Place_d22", None),  # the letter is a capital
        ("XX_Place_D22_extra", None),  # only at the end
        ("XX_PlaceD22", None),  # only after an underscore
        ("", None),
    ],
)
def test_the_two_digit_year_at_the_end_of_a_name(name: str, want: int | None) -> None:
    assert lc.suffix_year(name) == want
    if lidar.project_year(name) is not None:
        assert lc.suffix_year(name) == lidar.project_year(name)


def test_ranking_by_the_suffix_reads_the_newer_survey_first_and_is_undone_after() -> None:
    """Where an older dated project and a newer one named by work unit both hold the point,
    the product reads the older one; within :func:`ranking` its own function reads the newer;
    after the block (and after an error inside it) the product ranks as before."""
    features = [square("XX_County_2014", -91, 39, 2, 9), square("XX_Region_3_D22", -91, 39, 2, 1)]
    index = lc.ProjectIndex(features)
    product = lidar.project_year
    assert [lc._name(f) for f in index.ranked(-90, 40)] == ["XX_County_2014", "XX_Region_3_D22"]
    with lc.ranking(lc.suffix_year):
        assert [lc._name(f) for f in index.ranked(-90, 40)][0] == "XX_Region_3_D22"
        assert lidar.rank_projects(features, -90, 40)[0] is features[1]
    assert lidar.project_year is product
    with pytest.raises(RuntimeError), lc.ranking(lc.suffix_year):
        raise RuntimeError("stopped")
    assert lidar.project_year is product
    assert [lc._name(f) for f in index.ranked(-90, 40)][0] == "XX_County_2014"
    rows = lc.availability([group("010000000001", 50, 40.0, -90.0)], index)
    assert (
        rows[0]["newest"] == "XX_County_2014" and rows[0]["newest_by_suffix"] == "XX_Region_3_D22"
    )
    got = lc.summarize_availability(rows)["suffix"]
    assert got["changed_share"] == 1.0 and got["years_newer_median"] == 8


def registry_source(
    ident: str, kind: str, state: str, box: list[float], pixel: float | None
) -> Any:
    from basis.geo import registry

    return registry.Source.model_validate(
        {
            "id": ident,
            "kind": kind,
            "name": ident,
            "states": [state],
            "bbox": box,
            "protocol": "arcgis-feature" if kind == "parcels" else "wms",
            "url": "https://example.test/x",
            "native_pixel_m": pixel,
            "terms_class": "public-domain",
            "terms_quote": "public",
            "terms_url": "https://example.test/terms",
            "credit": "x",
            "fields": {"id": "PID"} if kind == "parcels" else None,
        }
    )


def test_the_other_sources_count_only_in_their_own_state() -> None:
    """A state layer's box spills over its neighbours: the product asks it there and gets
    nothing, so it counts only for points in its own state. A national source counts anywhere
    in its box. The best photograph is the finest pixel class that can answer."""
    sources = [
        registry_source("wi-parcels", "parcels", "WI", [-93, 42, -86, 47], None),
        registry_source("wi-ortho", "imagery", "WI", [-93, 42, -86, 47], 0.15),
        registry_source("mn-ortho", "imagery", "MN", [-97, 43, -89, 49], 0.30),
        registry_source("naip", "imagery", "US", [-125, 24, -66, 50], 0.6),
    ]
    assert lc.other_sources(sources, "WI", 44.0, -90.0) == (True, 0)
    assert lc.other_sources(sources, "MN", 44.0, -92.0) == (False, 1)  # inside WI's box too
    assert lc.other_sources(sources, "IA", 42.5, -92.0) == (False, 2)  # the national one only
    assert lc.other_sources(sources, "HI", 21.3, -157.8) == (False, 3)
    index = lc.ProjectIndex([square("WI_Place_2019", -91, 43, 2)])
    rows = lc.availability(
        [
            group("550000000001", 100, 44.0, -90.0),  # lidar, parcels, sharp
            group("270000000001", 300, 44.0, -92.0),
            group("150000000001", 600, 21.3, -157.8),
        ],
        index,
        sources,
    )
    assert [(r["parcel_layer"], r["pixel_class"]) for r in rows] == [
        (True, 0),
        (False, 1),
        (False, 3),
    ]
    got = lc.summarize_availability(rows)["others"]
    assert got["parcel_layer_share"] == pytest.approx(0.1)
    assert [round(c["share"], 2) for c in got["pixels"]] == [0.1, 0.3, 0.0, 0.6]
    assert got["all_three_share"] == pytest.approx(0.1)
    assert "A lidar project, a parcel layer and a sharp photograph together: 10.0 %" in lc.markdown(
        {"availability": lc.summarize_availability(rows)}
    )


def test_the_shipped_registry_is_what_availability_reads_by_default() -> None:
    rows = lc.availability([group("510000000001", 10, 38.85, -77.30)], lc.ProjectIndex([]))
    assert rows[0]["pixel_class"] in (0, 1, 2) and rows[0]["parcel_layer"] is False  # Virginia


def test_the_weighted_median() -> None:
    assert lc._weighted_median([(5, 1), (1, 1), (3, 1)]) == 3
    assert lc._weighted_median([(1, 10), (9, 1)]) == 1
    assert lc._weighted_median([(1, 1), (9, 10)]) == 9
    assert lc._weighted_median([]) is None and lc._weighted_median([(4, 0)]) is None


@pytest.mark.parametrize(
    ("projects", "year", "want"),
    [
        (0, None, lc.NO_PROJECT),
        (0, 2019, lc.NO_PROJECT),
        (1, None, lc.UNDATED),
        (1, 2012, "2012 or earlier"),
        (1, 2013, "2013 to 2016"),
        (1, 2016, "2013 to 2016"),
        (1, 2017, "2017 to 2019"),
        (2, 2019, "2017 to 2019"),
        (1, 2020, "2020 or later"),
        (1, 2031, "2020 or later"),
    ],
)
def test_year_bands_meet_without_a_gap(projects: int, year: int | None, want: str) -> None:
    assert lc.year_band(projects, year) == want


# ------------------------------------------------------------------ the house at a point


def footprint(
    east: float, north: float, w: float, h: float, at: tuple[float, float] = (LON, LAT)
) -> list[list[float]]:
    """A closed ``w`` by ``h`` metre rectangle centred ``east``, ``north`` metres from ``at``."""
    k = math.cos(math.radians(at[1]))
    per_lat = 6_371_008.8 * math.radians(1)
    corners = [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
    ring = [[at[0] + (east + x) / (per_lat * k), at[1] + (north + y) / per_lat] for x, y in corners]
    return [*ring, ring[0]]


def structure(ring: list[list[float]], kind: str = "Residential", **props: Any) -> dict[str, Any]:
    return {
        "type": "Feature",
        "properties": {"OCC_CLS": kind, "PRIM_OCC": "Single Family Dwelling", **props},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


def test_outer_rings_of_polygons_and_multipolygons() -> None:
    a, b = footprint(0, 0, 10, 8), footprint(40, 0, 6, 6)
    hole = footprint(0, 0, 2, 2)
    assert lc.outer_rings({"type": "Polygon", "coordinates": [a, hole]}) == [
        [tuple(p) for p in a[:-1]]
    ]
    both = lc.outer_rings({"type": "MultiPolygon", "coordinates": [[a], [b, hole]]})
    assert [len(r) for r in both] == [4, 4] and both[1][0] == tuple(b[0])
    for bad in (
        None,
        {},
        {"type": "Point", "coordinates": [1, 2]},
        {"type": "Polygon", "coordinates": []},
        {"type": "Polygon", "coordinates": [[[1, 2], [3, 4]]]},  # two corners are not a ring
        {"type": "Polygon", "coordinates": [[["a", 2], [3, 4], [5, 6]]]},
        {"type": "Polygon", "coordinates": "x"},
    ):
        assert lc.outer_rings(bad) == []


def test_ground_distance() -> None:
    assert lc.ground_m((-90.0, 40.0), (-90.0, 41.0)) == pytest.approx(111_195, rel=1e-4)
    assert lc.ground_m((-90.0, 60.0), (-89.0, 60.0)) == pytest.approx(111_195 / 2, rel=1e-3)
    assert lc.ground_m((-90.0, 40.0), (-90.0, 40.0)) == 0.0


def test_the_house_is_the_nearest_dwelling_not_a_shed_or_a_shop() -> None:
    at = (LON, LAT)
    shed = structure(footprint(3, 0, 4, 4))  # 16 m2, nearest
    shop = structure(footprint(10, 0, 20, 20), "Commercial")
    near = structure(footprint(30, 0, 12, 10), PRIM_OCC="Multi - Family Dwelling", HEIGHT=7.5)
    far = structure(footprint(-60, 10, 15, 10))
    got = lc.pick_house([far, shed, shop, near], at)
    assert got is not None
    assert got["occupancy"] == "Multi - Family Dwelling" and got["height_m"] == 7.5
    assert got["area_m2"] == pytest.approx(120, rel=0.01)
    assert got["distance_m"] == pytest.approx(30, abs=0.2)
    assert len(got["ring"]) == 4  # open: the closing point dropped
    assert lc.pick_house([shed, shop], at) is None
    assert lc.pick_house([], at) is None
    assert lc.pick_house([{"properties": None, "geometry": None}], at) is None


def test_two_dwellings_at_one_distance_give_the_larger() -> None:
    at = (LON, LAT)
    small, large = structure(footprint(20, 0, 8, 8)), structure(footprint(-20, 0, 12, 12))
    for order in ([small, large], [large, small]):
        got = lc.pick_house(order, at)
        assert got is not None and got["area_m2"] == pytest.approx(144, rel=0.01)


def test_a_multipart_structure_offers_each_part() -> None:
    at = (LON, LAT)
    feature = structure(footprint(0, 0, 1, 1))
    feature["geometry"] = {
        "type": "MultiPolygon",
        "coordinates": [[footprint(5, 0, 3, 3)], [footprint(25, 0, 10, 10)]],
    }
    got = lc.pick_house([feature], at)
    assert got is not None and got["area_m2"] == pytest.approx(100, rel=0.01)


async def test_the_search_widens_until_a_dwelling_is_found() -> None:
    router = Router()
    asked: list[dict[str, str]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        query = dict(request.url.params)
        asked.append(query)
        features = [structure(footprint(250, 0, 12, 10))] if query["distance"] == "400" else []
        return httpx.Response(200, json={"type": "FeatureCollection", "features": features})

    router.on("USA_Structures_View", answer)
    client = router.client()
    try:
        got = await lc.nearest_house(client, (LON, LAT))
    finally:
        await client.aclose()
    assert got is not None and got["radius_m"] == 400
    assert got["distance_m"] == pytest.approx(250, abs=1)
    assert [q["distance"] for q in asked] == ["100", "400"]
    assert all(q["where"] == "OCC_CLS = 'Residential'" for q in asked)
    assert asked[0]["geometry"] == f"{LON},{LAT}" and asked[0]["f"] == "geojson"
    assert "PROP_ADDR" not in asked[0]["outFields"]  # no street address is asked for


async def test_no_dwelling_within_reach_and_an_answer_that_is_not_features() -> None:
    router = Router()
    router.on("USA_Structures_View", {"type": "FeatureCollection", "features": []})
    client = router.client()
    try:
        assert await lc.nearest_house(client, (LON, LAT)) is None
        assert len(router.requests) == len(lc.HOUSE_RADII_M)
        every = await lc.structures_near(client, (LON, LAT), 30, residential=False)
        assert every == [] and "where" not in dict(router.requests[-1].url.params)
    finally:
        await client.aclose()
    broken = Router()
    broken.on("USA_Structures_View", {"error": {"code": 400, "message": "bad"}})
    client = broken.client()
    try:
        with pytest.raises(SourceError) as caught:
            await lc.nearest_house(client, (LON, LAT))
    finally:
        await client.aclose()
    assert caught.value.code == E.GEO_SOURCE_BAD_RESPONSE


# ------------------------------------------------------------------ one house, scored


def box_lonlat(half: float = 40.0) -> tuple[float, float, float, float]:
    h = half / K
    west, south = from_mercator(CX - h, CY - h)
    east, north = from_mercator(CX + h, CY + h)
    return (west, south, east, north)


def roof_ring(w: float = 17.0, h: float = 11.0) -> list[tuple[float, float]]:
    """The synthetic house's roof as flown (16 x 10 m walls, 0.5 m overhang), in lon/lat."""
    return [
        from_mercator(CX + x / K, CY + y / K)
        for x, y in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))
    ]


def test_a_house_the_shell_drafts_gets_every_row() -> None:
    got = lc.score_house(points(cloud()), (LON, LAT), box_lonlat(), roof_ring(), project="X_2019")
    assert got["outcome"] == "drafted" and got["labels"] == ["siding", "roof", "gutter"]
    assert got["skipped"] == {} and got["shell_code"] is None and got["refusals"] == []
    assert got["classification"] == "lidar" and got["summary_building"] is True
    assert got["building_class_points"] > 1000 and got["ground_class_points"] > 10_000
    assert got["density_per_m2"] == pytest.approx(got["points"] / 6400, abs=0.01)
    assert got["roof_plan_m2"] == pytest.approx(17 * 11, rel=0.01)
    assert got["iou"] > 0.97  # the drafted roof is the roof
    assert got["area_ratio"] == pytest.approx(1.0, abs=0.02)
    assert set(got["quantities"]) == {"siding", "roof", "gutter"}
    assert got["quantities"]["gutter"].endswith(" LF") and got["quantities"]["roof"].endswith(" SF")
    # Central Iowa: the lidar is moved about a metre west and north-west onto the pin's datum,
    # and the synthetic roof is where the points are, so the move lowers the overlap here.
    east, north = got["datum_shift_m"]
    assert 0.8 < math.hypot(east, north) < 1.6 and east < 0 < north
    assert got["iou_datum"] < got["iou"]


def test_a_roof_the_project_did_not_classify_is_found_by_the_shell_not_the_summary() -> None:
    """Six of the eight measured houses' projects have no building class (EVAL_REPORT 103): the
    lidar summary then reports no building, and the shell classifies the roof itself."""
    cols = cloud(roof_class=1)
    got = lc.score_house(points(cols), (LON, LAT), box_lonlat(), roof_ring())
    assert got["building_class_points"] == 0 and got["summary_building"] is False
    assert got["classification"] == "own" and got["outcome"] == "drafted"
    assert got["iou"] > 0.9


def test_a_pin_with_no_building_drafts_nothing_and_says_why() -> None:
    rng = np.random.default_rng(2)
    e, n = rng.uniform(-40, 40, 20_000), rng.uniform(-40, 40, 20_000)
    ones = np.ones(e.size, dtype=np.int64)
    bare = [e, n, 100.0 + rng.normal(0, 0.02, e.size), ones * lidar.GROUND, ones, ones]
    got = lc.score_house(points(bare), (LON, LAT), box_lonlat(), roof_ring())
    assert got["outcome"] == "refused" and got["labels"] == []
    assert got["refused_building"] is True and got["shell_code"] == E.GEO_SHELL_NO_BUILDING
    assert set(got["skipped"]) == {"siding", "roof", "gutter"}
    assert "iou" not in got and "iou_datum" not in got and got["quantities"] == {}
    assert "area_ratio" not in got


def test_a_roof_with_no_plane_drafts_no_row_though_the_building_was_found() -> None:
    """Without a roof plane there is no main eave height, no slope and no eave edge, so none
    of the three rows is drafted; the refusal names the roof, not the building."""
    cols = cloud(roof="rough", density=2.0)
    got = lc.score_house(points(cols), (LON, LAT), box_lonlat(), roof_ring())
    assert got["outcome"] == "refused" and got["labels"] == []
    assert set(got["skipped"]) == {"siding", "roof", "gutter"}
    assert got["refused_building"] is False and got["shell_code"] == E.GEO_SHELL_NO_PLANES
    assert [r["part"] for r in got["refusals"]] == ["roof"]
    assert got["iou"] > 0.8  # the outline is still drawn, and it is the building


def test_no_point_at_all() -> None:
    empty = shell.ShellPoints.concat([], "X")
    got = lc.score_house(empty, (LON, LAT), box_lonlat(), roof_ring())
    assert got["outcome"] == "refused" and got["points"] == 0 and got["density_per_m2"] == 0.0


# ------------------------------------------------------------------ the stage


def structures_router(features: list[dict[str, Any]]) -> Router:
    router = Router()
    router.on("USA_Structures_View", {"type": "FeatureCollection", "features": features})
    return router


async def test_one_draw_end_to_end_writes_what_it_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ring = [*map(list, roof_ring()), list(roof_ring()[0])]
    client = structures_router([structure(ring)]).client()
    cloud_points = points(cloud())
    seen: dict[str, Any] = {}

    async def read_points(_client: Any, lon: float, lat: float, box: Any, *, max_nodes: int) -> Any:
        seen.update(lon=lon, lat=lat, box=box, max_nodes=max_nodes)
        return shell.PointsRead(
            cloud_points, "XX_Test_2019", "https://x/ept.json", 14, 4_000_000, ()
        )

    monkeypatch.setattr(shell, "read_points", read_points)
    index = lc.ProjectIndex([square("XX_Test_2019", LON - 1, LAT - 1, 2)])
    try:
        got = await lc.run_house(client, index, tmp_path, group("190000000001", 900, LAT, LON))
    finally:
        await client.aclose()
    assert got["outcome"] == "drafted" and got["state"] == "IA" and got["projects"] == 1
    assert got["project"] == "XX_Test_2019" and got["year"] == 2019
    assert got["nodes"] == 14 and got["bytes"] == 4_000_000 and got["house_requests"] == 1
    assert got["occupancy"] == "Single Family Dwelling"
    # The pin is inside the footprint and the box is the product's without a parcel: 40 m each
    # way, read with the product's tile limit.
    assert (seen["lon"], seen["lat"]) == pytest.approx((LON, LAT), abs=1e-6)
    assert seen["max_nodes"] == 64
    width = lc.ground_m((seen["box"][0], LAT), (seen["box"][2], LAT))
    assert width == pytest.approx(80, rel=0.01)
    house = json.loads((tmp_path / "house.json").read_text())
    assert house["pin"] == pytest.approx([LON, LAT], abs=1e-6) and len(house["ring"]) == 4
    assert json.loads((tmp_path / "points.json").read_text())["project"] == "XX_Test_2019"
    assert (tmp_path / "points.npz").is_file()


@pytest.mark.parametrize(
    ("covered", "want"), [(True, "no_points"), (False, "no_project")], ids=["listed", "unlisted"]
)
async def test_no_lidar_is_told_apart_by_whether_the_index_lists_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, covered: bool, want: str
) -> None:
    ring = [*map(list, roof_ring()), list(roof_ring()[0])]
    client = structures_router([structure(ring)]).client()

    async def nothing(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(shell, "read_points", nothing)
    index = lc.ProjectIndex([square("XX_Test_2019", LON - 1, LAT - 1, 2)] if covered else [])
    try:
        got = await lc.run_house(client, index, tmp_path, group("190000000001", 900, LAT, LON))
    finally:
        await client.aclose()
    assert got["outcome"] == want and "points" not in got
    assert not (tmp_path / "points.npz").exists()


async def test_a_refused_read_no_dwelling_and_a_failed_footprint_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ring = [*map(list, roof_ring()), list(roof_ring()[0])]
    index = lc.ProjectIndex([])
    here = group("190000000001", 900, LAT, LON)

    async def too_many(*_a: Any, **_k: Any) -> None:
        raise SourceError(E.GEO_LIDAR_UNREADABLE, "more than 64 lidar tiles over the lot")

    monkeypatch.setattr(shell, "read_points", too_many)
    client = structures_router([structure(ring)]).client()
    try:
        got = await lc.run_house(client, index, tmp_path, here)
    finally:
        await client.aclose()
    assert got["outcome"] == "lidar_failed" and got["code"] == E.GEO_LIDAR_UNREADABLE

    client = structures_router([]).client()
    try:
        assert (await lc.run_house(client, index, tmp_path, here))["outcome"] == "no_house"
    finally:
        await client.aclose()

    down = Router()
    down.on("USA_Structures_View", httpx.Response(500, content=b"down"))
    client = down.client(retries=0)
    try:
        got = await lc.run_house(client, index, tmp_path, here)
    finally:
        await client.aclose()
    assert got["outcome"] == "house_source_failed" and got["code"] == E.GEO_SOURCE_HTTP


def test_cached_houses_are_scored_again_from_their_files(tmp_path: Path) -> None:
    sub = tmp_path / "houses" / "h000"
    sub.mkdir(parents=True)
    measure_points.save_points(
        sub, shell.PointsRead(points(cloud()), "XX_Test_2019", "u", 1, 1, ())
    )
    (sub / "points.json").write_text(
        json.dumps({"project": "XX_Test_2019", "box_lonlat": list(box_lonlat())})
    )
    (sub / "house.json").write_text(
        json.dumps({"pin": [LON, LAT], "ring": [list(p) for p in roof_ring()]})
    )
    (sub / "result.json").write_text(json.dumps({"draw": 0, "state": "IA", "outcome": "stale"}))
    other = tmp_path / "houses" / "h001"  # a draw with no lidar keeps its result as it is
    other.mkdir()
    (other / "result.json").write_text(json.dumps({"draw": 1, "outcome": "no_project"}))
    assert lc.rescore(tmp_path) == 1
    got = json.loads((sub / "result.json").read_text())
    assert got["outcome"] == "drafted" and got["state"] == "IA" and got["draw"] == 0
    assert json.loads((other / "result.json").read_text())["outcome"] == "no_project"


async def test_a_house_the_candidate_would_read_elsewhere_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three cached houses: one whose first project the suffix changes (read again, ranked by
    the candidate while it is read), one it does not change and one whose read failed (both
    left alone)."""
    old, new = "XX_County_2014", "XX_Region_3_D22"
    features = [square(old, LON - 1, LAT - 1, 2, 9), square(new, LON - 1, LAT - 1, 2, 1)]
    router = Router()
    router.on("resources.geojson", {"type": "FeatureCollection", "features": features})
    lidar._index_cache.clear()
    house = {
        "pin": [LON, LAT],
        "box_lonlat": list(box_lonlat()),
        "ring": [list(p) for p in roof_ring()],
    }
    for name, result in (
        ("h000", read("refused", [], project=old, year=2014)),
        ("h001", read("drafted", ["siding", "roof", "gutter"], project=new)),
        ("h002", {"outcome": "lidar_failed", "state": "IA", "code": E.GEO_LIDAR_UNREADABLE}),
    ):
        sub = tmp_path / "houses" / name
        sub.mkdir(parents=True)
        (sub / "result.json").write_text(json.dumps(result))
        (sub / "house.json").write_text(json.dumps(house))
    ranked_first: list[str] = []

    async def read_points(
        _client: Any, lon: float, lat: float, _box: Any, *, max_nodes: int
    ) -> Any:
        ranked_first.append(lc._name(lidar.rank_projects(features, lon, lat)[0]))
        return shell.PointsRead(points(cloud()), new, "https://x/ept.json", 14, 4_000_000, ())

    monkeypatch.setattr(shell, "read_points", read_points)
    monkeypatch.setattr(lc, "PoliteClient", lambda **_k: router.client())
    try:
        assert await lc.run_newer(argparse.Namespace(out=tmp_path, interval_s=0.0)) == 0
    finally:
        lidar._index_cache.clear()
    assert ranked_first == [new]  # one read, and the reader ranked by the candidate
    assert lidar.project_year("XX_Region_3_D22") is None  # and the product's rule is back
    got = json.loads((tmp_path / "houses" / "h000" / "newer.json").read_text())
    assert got["project"] == new and got["year"] == 2022 and got["outcome"] == "drafted"
    assert (tmp_path / "houses" / "h000" / "newer" / "points.npz").is_file()
    assert not (tmp_path / "houses" / "h001" / "newer.json").exists()
    assert not (tmp_path / "houses" / "h002" / "newer.json").exists()
    doc = lc.build_report(tmp_path)
    # The house whose tiles could not be read was asked too: a refused read is an outcome.
    assert doc["newer"]["houses"] == 1 and doc["newer"]["of_houses"] == 3
    assert doc["newer"]["was"]["drafted_all"]["k"] == 0
    assert doc["newer"]["now"]["drafted_all"]["k"] == 1
    assert "1 of the 3 houses asked would be read from another project" in lc.markdown(doc)


def test_the_two_readings_of_the_same_houses_side_by_side() -> None:
    was = [
        read("refused", [], iou=0.50, building_class_points=0, density_per_m2=1.5, year=2012),
        read("drafted", ["siding", "roof", "gutter"], iou=0.70, density_per_m2=3.0, year=2014),
        {"outcome": "no_points"},
    ]
    now = [
        read("drafted", ["siding", "roof", "gutter"], iou=0.80, density_per_m2=9.0, year=2022),
        read("drafted", ["siding", "roof", "gutter"], iou=0.74, density_per_m2=12.0, year=2021),
        read("partial", ["siding"], density_per_m2=20.0, year=2023),
    ]
    got = lc.summarize_newer(list(zip(was, now, strict=True)))
    assert got["houses"] == 3
    assert got["was"]["drafted_all"]["k"] == 1 and got["now"]["drafted_all"]["k"] == 2
    assert got["was"]["drafted_any"]["k"] == 1 and got["now"]["drafted_any"]["k"] == 3
    assert got["was"]["classified"]["k"] == 1 and got["now"]["classified"]["k"] == 3
    assert got["was"]["density"]["median"] == pytest.approx(2.25)
    assert got["now"]["density"]["median"] == pytest.approx(12.0)
    assert got["was"]["year"]["median"] == 2013 and got["now"]["year"]["median"] == 2022
    # Paired on the two houses with an outline both ways: +0.30 and +0.04.
    assert got["iou_houses"] == 2 and got["iou_paired"]["mean"] == pytest.approx(0.17)
    assert lc.summarize_newer([])["was"]["density"] is None


# ------------------------------------------------------------------ the counting


def test_the_wilson_interval() -> None:
    low, high = lc.wilson(5, 10)
    assert (low, high) == pytest.approx((0.2366, 0.7634), abs=5e-4)
    low, high = lc.wilson(0, 10)
    assert low == 0.0 and high == pytest.approx(0.2775, abs=5e-4)
    low, high = lc.wilson(10, 10)
    assert low == pytest.approx(0.7225, abs=5e-4) and high == 1.0
    assert lc.wilson(0, 0) == (0.0, 1.0)
    low, high = lc.wilson(170, 200)
    assert low < 0.85 < high and high - low < 0.11


@pytest.mark.parametrize(
    ("density", "want"),
    [(0.0, 0), (1.99, 0), (2.0, 1), (7.99, 1), (8.0, 2), (40.0, 2)],
)
def test_density_bands_meet_without_a_gap(density: float, want: int) -> None:
    assert lc.density_band(density) == lc.DENSITY_BANDS[want][0]


def read(outcome: str, labels: list[str], **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "outcome": outcome,
        "state": "VA",
        "occupancy": "Single Family Dwelling",
        "labels": labels,
        "refusals": [],
        "points": 30_000,
        "density_per_m2": 5.0,
        "building_class_points": 900,
        "summary_building": True,
        "year": 2018,
        "lidar_seconds": 20.0,
        "bytes": 4_000_000,
        "nodes": 14,
        "derive_seconds": 0.3,
        "skipped_projects": 0,
    }
    return {**base, **over}


def test_outcomes_are_counted_over_the_houses_asked() -> None:
    every = ["siding", "roof", "gutter"]
    trees = [{"part": "building", "code": E.GEO_SHELL_UNDER_TREES, "reason": "trees"}]
    planes = [{"part": "roof", "code": E.GEO_SHELL_NO_PLANES, "reason": "no plane"}]
    results = [
        read("drafted", every, iou=0.80, iou_datum=0.90, area_ratio=1.1),
        read("drafted", every, iou=0.70, iou_datum=0.74, density_per_m2=12.0, year=2021),
        read("drafted", every, iou=0.20, iou_datum=0.20, state="TX", area_ratio=4.2),
        read(
            "partial",
            ["siding"],
            refusals=planes,
            building_class_points=0,
            summary_building=False,
            area_ratio=0.3,
        ),
        # A roof that was outlined and then refused is not a draft: its size is not counted.
        read("refused", [], refusals=trees, density_per_m2=1.0, year=None, area_ratio=2.0),
        {"outcome": "no_project", "state": "OR", "occupancy": "Manufactured Home"},
        {"outcome": "no_points", "state": "OR", "occupancy": None},
        {"outcome": "lidar_failed", "state": "CA", "code": E.GEO_LIDAR_UNREADABLE},
        {"outcome": "lidar_failed", "state": "CA", "code": E.GEO_SOURCE_TIMEOUT},  # the network
        {"outcome": "no_house", "state": "AK"},
        {"outcome": "house_source_failed", "state": "AK", "code": E.GEO_SOURCE_HTTP},
    ]
    got = lc.summarize_houses(results)
    assert got["draws"] == 11 and got["houses"] == 8
    assert got["left_out"] == {"lidar_failed": 1, "no_house": 1, "house_source_failed": 1}
    counts = {o["outcome"]: o["k"] for o in got["outcomes"]}
    assert counts == {
        "drafted": 3,
        "partial": 1,
        "refused": 1,
        "no_points": 1,
        "no_project": 1,
        "lidar_failed": 1,
    }
    assert sum(counts.values()) == got["houses"]
    assert all(o["n"] == 8 and o["what_happens"] for o in got["outcomes"])
    assert got["any_draft"]["k"] == 4 and got["any_draft"]["share"] == pytest.approx(0.5)
    assert {r["label"]: r["k"] for r in got["labels"]} == {"siding": 4, "roof": 3, "gutter": 3}
    assert got["summary_building"]["k"] == 4
    assert got["codes"] == {
        f"{E.GEO_SHELL_NO_PLANES} (roof)": 1,
        f"{E.GEO_SHELL_UNDER_TREES} (building)": 1,
        f"{E.GEO_LIDAR_UNREADABLE} (reading the tiles)": 1,
    }
    density = {g["group"]: (g["houses"], g["drafted_all"]["k"]) for g in got["by_density"]}
    assert density == {"under 2 points a m2": (1, 0), "2 to under 8": (3, 2), "8 or more": (1, 1)}
    years = {g["group"]: g["houses"] for g in got["by_year"]}
    assert years == {"2020 or later": 1, "2017 to 2019": 3, lc.UNDATED: 1}
    classes = {g["group"]: g["drafted_any"]["k"] for g in got["by_class"]}
    assert classes == {
        "the project classified buildings": 3,
        "no building class in the area read": 1,
    }
    occupancy = {g["group"]: g["houses"] for g in got["by_occupancy"]}
    assert occupancy == {"Single Family Dwelling": 5, "Manufactured Home": 1, "not stated": 2}
    fp = got["footprint"]
    assert fp["compared"] == 3 and fp["same_building"]["k"] == 2
    assert fp["iou"]["worst"] == 0.20 and fp["iou_same_building"]["n"] == 2
    # The move's effect is the moved overlap less the overlap as placed: +0.10, +0.04, 0.
    assert fp["datum"]["mean"] == pytest.approx(0.14 / 3) and fp["datum_houses"] == 3
    assert fp["sized"] == 3 and fp["area_agrees"]["k"] == 1
    assert fp["much_larger"]["k"] == 1 and fp["much_smaller"]["k"] == 1
    assert got["cost"]["megabytes"]["median"] == pytest.approx(4.0)
    assert got["cost"]["second_project_read"] == 0


def test_no_house_asked_is_not_a_division_by_zero() -> None:
    got = lc.summarize_houses([{"outcome": "no_house", "state": "AK"}])
    assert got["houses"] == 0 and got["any_draft"]["share"] == 0.0
    assert got["footprint"]["iou"] is None and got["cost"]["lidar_seconds"] is None
    assert "Houses read" not in lc.markdown({"houses": got})


def test_the_calibration_summary() -> None:
    rows = [
        {"id": "a", "footprints": 1, "iou": 0.9, "area_pct": 4.0},
        {"id": "b", "footprints": 2, "iou": 0.4, "area_pct": -10.0},
        {"id": "c", "footprints": 0},
    ]
    got = lc.summarize_calibration(rows)
    assert got["houses"] == 3 and got["with_footprint"] == 2
    assert got["same_building"]["k"] == 1 and got["area_abs_pct"] == pytest.approx(7.0)
    assert got["iou"]["mean"] == pytest.approx(0.65)
    assert lc.summarize_calibration([])["iou"] is None


def test_the_report_reads_what_the_stages_left_and_names_no_house(tmp_path: Path) -> None:
    rows = lc.availability(
        [group("010000000001", 100, 40.0, -90.0)],
        lc.ProjectIndex([square("AA_New_2019", -91, 39, 2)]),
    )
    (tmp_path / "availability.json").write_text(
        json.dumps({"summary": lc.summarize_availability(rows)})
    )
    for k, result in enumerate(
        [
            read("drafted", ["siding", "roof", "gutter"], iou=0.8, iou_datum=0.9, area_ratio=1),
            read("drafted", ["siding", "roof", "gutter"], iou=0.7, iou_datum=0.75, area_ratio=3),
            {"outcome": "no_project", "state": "OR", "occupancy": "Manufactured Home"},
        ]
    ):
        sub = tmp_path / "houses" / f"h{k:03d}"
        sub.mkdir(parents=True)
        (sub / "result.json").write_text(json.dumps({"draw": k, **result}))
    (tmp_path / "calibrate.json").write_text(
        json.dumps({"houses": [{"id": "a", "footprints": 1, "iou": 0.8, "area_pct": 5.0}]})
    )
    doc = lc.build_report(tmp_path)
    assert set(doc) == {"availability", "houses", "calibration"}
    text = lc.markdown(doc)
    assert "100.00 % of the people live" in text
    assert "2 of 3 (67 %, 21 to 94)" in text  # drafted, with its interval
    assert "every row keeps the appraisal formula" in text
    assert "Moved onto the pin's datum (2 houses): overlap changes by +0.075" in text
    assert "between 0.5 and 2 times the federal footprint's area on 1 of 2 (50 %" in text
    assert "1 of 1 houses have a footprint over the pin" in text
    assert "None" not in text and "nan" not in text


def test_the_stages_need_their_inputs(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        lc.parse_args(["houses", "--out", str(tmp_path)])
    args = lc.parse_args(["report", "--out", str(tmp_path)])
    assert isinstance(args, argparse.Namespace) and args.n == 200 and args.seed == lc.SEED


# ------------------------------------------------------------------ the fixes stage (131)


def in_pieces() -> list[np.ndarray]:
    from ..geo.test_shell_pieces_and_cut_roof import house_neighbour_and_canopy

    return house_neighbour_and_canopy()


def test_a_house_in_one_piece_inside_the_area_is_the_same_under_every_setup() -> None:
    got = lc.score_fixes(points(cloud()), (LON, LAT), box_lonlat(), roof_ring(), project="X_2019")
    assert list(got) == ["today", "one piece", "no cut roof", "both"]
    assert all(row == got["today"] for row in got.values())
    today = got["today"]
    assert today["outcome"] == "drafted" and today["reaches_box_edge"] is False
    assert today["roof_outline_m2"] == pytest.approx(today["roof_plan_m2"], rel=0.01)
    assert lc.outline_matches(today) is True
    # And today's setup is what the houses stage scores.
    stored = lc.score_house(
        points(cloud()), (LON, LAT), box_lonlat(), roof_ring(), project="X_2019"
    )
    assert all(today[k] == stored[k] for k in lc.SAME_AS_STORED)


def test_a_roof_in_pieces_shows_in_the_outline_and_one_piece_mends_it() -> None:
    got = lc.score_fixes(points(in_pieces()), (LON, LAT), box_lonlat(), roof_ring())
    today, one = got["today"], got["one piece"]
    assert today["outcome"] == "drafted" and lc.outline_matches(today) is False
    assert today["iou"] < 0.05 and one["iou"] > 0.95
    assert lc.outline_matches(one) is True and one["outcome"] == "drafted"
    assert got["no cut roof"] == today and got["both"] == one  # nothing is at the edge
    # The roof row: the 17 x 11 m roof on its 30 degree planes, against the canopy's sliver.
    whole_sf = 17 * 11 / math.cos(math.radians(30)) / 0.3048**2
    assert float(one["quantities"]["roof"].split()[0]) == pytest.approx(whole_sf, rel=0.03)
    assert float(today["quantities"]["roof"].split()[0]) < 0.2 * whole_sf


def test_a_roof_at_the_edge_loses_its_roof_and_gutter_rows_only_under_refuse() -> None:
    got = lc.score_fixes(points(cloud()), (LON, LAT), box_lonlat(8.0), roof_ring())
    assert got["today"]["outcome"] == "partial" and got["today"]["labels"] == ["roof", "gutter"]
    assert got["one piece"] == got["today"]
    for name in ("no cut roof", "both"):
        assert got[name]["outcome"] == "refused" and got[name]["labels"] == []
        assert got[name]["reaches_box_edge"] is True and "iou" in got[name]  # still drawn
        assert set(got[name]["skipped"]) == {"siding", "roof", "gutter"}


def test_nothing_to_compare_is_not_a_mismatch() -> None:
    assert lc.outline_matches({"roof_plan_m2": None}) is None
    assert lc.outline_matches({"roof_plan_m2": 100.0}) is None
    assert lc.outline_matches({"roof_plan_m2": 100.0, "roof_outline_m2": 91.0}) is True
    assert lc.outline_matches({"roof_plan_m2": 100.0, "roof_outline_m2": 89.0}) is False
    assert lc.outline_matches({"roof_plan_m2": 100.0, "roof_outline_m2": 111.0}) is False


def fix_row(labels: list[str], **over: Any) -> dict[str, Any]:
    base = {
        "outcome": lc.outcome_of(labels),
        "labels": labels,
        "quantities": {label: "1.00 SF" for label in labels},
        "roof_plan_m2": 100.0,
        "roof_outline_m2": 100.0,
        "iou": 0.7,
        "shell_code": None,
    }
    return {**base, **over}


def test_the_fixes_summary_counts_outcomes_changes_and_the_readers_wrong_drafts() -> None:
    whole = fix_row(["siding", "roof", "gutter"])
    cut = fix_row(["roof", "gutter"])
    sliver = fix_row(["siding", "roof", "gutter"], roof_outline_m2=4.0)
    mended = fix_row(["siding", "roof", "gutter"], quantities={"roof": "9.00 SF"})
    houses = {
        "h000": dict.fromkeys(("today", "one piece", "no cut roof", "both"), whole),
        "h001": {"today": cut, "one piece": cut, "no cut roof": fix_row([]), "both": fix_row([])},
        "h002": {"today": sliver, "one piece": mended, "no cut roof": sliver, "both": mended},
    }
    stored = {
        "h000": whole,
        "h001": cut,
        "h002": {**sliver, "iou": 0.1},  # the stored result disagrees with today's setup
        "h003": {"outcome": "no_project"},
        "h004": {"outcome": "no_points"},
    }
    readings = {"h000": "fits", "h001": "wrong", "h002": "wrong"}
    doc = lc.summarize_fixes(houses, stored, readings)
    assert (doc["asked"], doc["scored"]) == (5, 3)
    assert doc["today_differs_from_stored"] == ["h002"]
    today, one, refuse, both = (
        doc["setups"][n] for n in ("today", "one piece", "no cut roof", "both")
    )
    assert today["outcomes"] == {"drafted": 2, "no_points": 1, "no_project": 1, "partial": 1}
    assert both["outcomes"] == {"drafted": 2, "no_points": 1, "no_project": 1, "refused": 1}
    assert today["rows"] == {"siding": 2, "roof": 3, "gutter": 3}
    assert both["rows"] == {"siding": 2, "roof": 2, "gutter": 2}
    assert today["outline_not_the_roof"] == ["h002"] and one["outline_not_the_roof"] == []
    assert today["changed_from_today"] == [] and one["changed_from_today"] == ["h002"]
    assert refuse["changed_from_today"] == ["h001"]
    assert both["changed_from_today"] == ["h001", "h002"]
    assert today["read_wrong_still_drafted"] == ["h001", "h002"]
    assert both["read_wrong_still_drafted"] == ["h002"]  # drafted still, with another outline
    assert all(doc["setups"][n]["read_fits_and_changed"] == [] for n in doc["setups"])
    text = lc.fixes_markdown(doc)
    assert "differs from the stored result on 1 houses" in text
    assert "| both | 2 | 1 | 1 | 0 | 1 | 2 | 2 | 2 | 0 | 2 |" in text
    assert "both: changed h001, h002" in text and "one piece: changed h002" in text
    # Without a readings file the second table is left out.
    plain = lc.summarize_fixes(houses, stored)
    assert "read_wrong_still_drafted" not in plain["setups"]["today"]
    assert "a reader called wrong" not in lc.fixes_markdown(plain)


def test_a_draft_a_reader_called_right_that_a_setup_changes_is_named() -> None:
    whole = fix_row(["siding", "roof", "gutter"])
    houses = {
        "h000": {
            "today": whole,
            "one piece": whole,
            "no cut roof": fix_row([]),
            "both": fix_row([]),
        }
    }
    doc = lc.summarize_fixes(houses, {"h000": whole}, {"h000": "fits"})
    assert doc["setups"]["both"]["read_fits_and_changed"] == ["h000"]
    assert doc["setups"]["one piece"]["read_fits_and_changed"] == []


def cached_house(root: Path, name: str, cols: list[np.ndarray], half: float = 40.0) -> None:
    sub = root / "houses" / name
    sub.mkdir(parents=True)
    measure_points.save_points(sub, shell.PointsRead(points(cols), "XX_Test_2019", "u", 1, 1, ()))
    (sub / "points.json").write_text(
        json.dumps({"project": "XX_Test_2019", "box_lonlat": list(box_lonlat(half))})
    )
    (sub / "house.json").write_text(
        json.dumps({"pin": [LON, LAT], "ring": [list(p) for p in roof_ring()]})
    )
    stored = lc.score_house(
        points(cols), (LON, LAT), box_lonlat(half), roof_ring(), project="XX_Test_2019"
    )
    (sub / "result.json").write_text(json.dumps({"draw": 0, "state": "IA", **stored}))


def test_the_fixes_stage_scores_another_runs_houses_into_its_own_folder(tmp_path: Path) -> None:
    source, out = tmp_path / "run", tmp_path / "fixes"
    cached_house(source, "h000", cloud())
    cached_house(source, "h001", cloud(), half=8.0)
    cached_house(source, "h002", in_pieces())
    bare = source / "houses" / "h003"
    bare.mkdir()
    (bare / "result.json").write_text(json.dumps({"draw": 3, "outcome": "no_project"}))
    readings = tmp_path / "readings.json"
    readings.write_text(
        json.dumps({"houses": {"h001": {"reading": "wrong"}, "h002": {"reading": "wrong"}}})
    )
    before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    args = lc.parse_args(
        ["fixes", "--out", str(out), "--from", str(source), "--readings", str(readings)]
    )
    assert (
        lc.main(["fixes", "--out", str(out), "--from", str(source), "--readings", str(readings)])
        == 0
    )
    assert args.source == source and args.readings == readings
    assert {p: p.read_bytes() for p in source.rglob("*") if p.is_file()} == before  # read only
    doc = json.loads((out / "fixes.json").read_text())
    summary = doc["summary"]
    assert (summary["asked"], summary["scored"]) == (4, 3)
    assert summary["today_differs_from_stored"] == []
    assert summary["setups"]["today"]["outline_not_the_roof"] == ["h002"]
    assert summary["setups"]["both"]["outline_not_the_roof"] == []
    assert summary["setups"]["both"]["changed_from_today"] == ["h001", "h002"]
    assert summary["setups"]["both"]["outcomes"] == {"drafted": 2, "no_project": 1, "refused": 1}
    assert summary["setups"]["both"]["read_wrong_still_drafted"] == ["h002"]
    assert set(doc["houses"]) == {"h000", "h001", "h002"}
    assert (out / "fixes.md").read_text().startswith("# Lidar coverage: the two fixes")
    assert (out / "manifest.json").is_file() and (out / "results.json").is_file()


def test_the_fixes_stage_fails_when_todays_setup_is_not_the_stored_result(tmp_path: Path) -> None:
    cached_house(tmp_path, "h000", cloud())
    path = tmp_path / "houses" / "h000" / "result.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "roof_plan_m2": 1.0}))
    assert lc.main(["fixes", "--out", str(tmp_path / "out"), "--from", str(tmp_path)]) == 1
    doc = json.loads((tmp_path / "out" / "fixes.json").read_text())
    assert doc["summary"]["today_differs_from_stored"] == ["h000"]
