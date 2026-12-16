"""The building footprint on record as a second source, and the drafts' size check
(EVAL_REPORT 133; ``GEO_STRUCTURE``, ``MEASURE_DRAFTS_SIZE_CHECK``).

**The reader** (:mod:`basis.geo.structures`): which footprint a point takes (the one that holds
it, the smallest where footprints overlap; else the nearest outline within 10 m; else none),
what a malformed geometry or attribute becomes, the request it sends, and every answer the
service can give.

**The gather**: with the setting and a shell the footprint is stored beside the shell and the
source has its own outcome; a source that fails is an incident and the shell is stored all the
same; with the setting off, or no shell, the source is never asked and the record is what it
was.

**The check** (:func:`basis.domain.measure_drafts.exterior_drafts`): a drafted roof under half
or over twice the footprint drafts nothing and says why on each row; inside the range every
draft carries the comparison; with nothing to compare, the drafts stand and say they were not
checked; with the setting off the drafts are byte for byte what they were.
"""

from __future__ import annotations

import math
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from geotest_support import Router

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import lidar, shell, structures
from basis.geo.gather import GatherConfig
from basis.geo.http import SourceError

from .recorded_settings import draft_differs_only_in, inputs_without_settings
from .test_gather import LAT, LON, servers, setup, shell_points
from .test_shell import cloud, derive

K_LAT = 6_371_008.8 * math.pi / 180


def square(east_m: float, north_m: float, side_m: float, *, at: tuple[float, float] = (LON, LAT)):
    """A closed GeoJSON ring: a square of ``side_m`` whose south-west corner is ``east_m``,
    ``north_m`` from ``at``."""
    k = K_LAT * math.cos(math.radians(at[1]))
    x0, y0 = at[0] + east_m / k, at[1] + north_m / K_LAT
    dx, dy = side_m / k, side_m / K_LAT
    return [[x0, y0], [x0 + dx, y0], [x0 + dx, y0 + dy], [x0, y0 + dy], [x0, y0]]


def feature(ring: list[list[float]], **props: Any) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [ring]},
        "properties": props,
    }


AT = (LON, LAT)


# ------------------------------------------------------------------ which footprint


def test_the_footprint_that_holds_the_point_is_taken_with_its_area_and_attributes() -> None:
    house = feature(
        square(-5, -5, 10),
        OCC_CLS="Residential",
        PRIM_OCC="Single Family Dwelling",
        HEIGHT=6.5,
        SOURCE="ORNL",
        IMAGE_DATE=1734825600000,
    )
    far = feature(square(20, 20, 30))
    got = structures.pick([far, house], AT)
    assert got is not None and got.distance_m == 0.0
    assert got.area_m2 == pytest.approx(100.0, abs=0.3) and len(got.ring) == 4
    assert (got.occupancy, got.occupancy_class) == ("Single Family Dwelling", "Residential")
    assert (got.height_m, got.footprint_source, got.image_date) == (6.5, "ORNL", "2024-12-22")


def test_overlapping_footprints_give_the_smallest_that_holds_the_point() -> None:
    block, unit = feature(square(-30, -30, 60)), feature(square(-4, -4, 8))
    for order in ([block, unit], [unit, block]):
        got = structures.pick(order, AT)
        assert got is not None and got.area_m2 == pytest.approx(64.0, abs=0.3)


def test_a_point_outside_takes_the_nearest_outline_within_ten_metres() -> None:
    near, nearer = feature(square(8, -5, 10)), feature(square(-14, -5, 10))  # 8 m east, 4 m west
    got = structures.pick([near, nearer], AT)
    assert got is not None and got.distance_m == pytest.approx(4.0, abs=0.1)
    # Beyond ten metres it is more likely the neighbour's: nothing.
    assert structures.pick([feature(square(10.5, -5, 10))], AT) is None
    edge = structures.pick([feature(square(9.5, -5, 10))], AT)
    assert edge is not None and edge.distance_m == pytest.approx(9.5, abs=0.1)
    # Two outlines equally near: the larger.
    tie = structures.pick([feature(square(5, -5, 10)), feature(square(-25, -10, 20))], AT)
    assert tie is not None and tie.area_m2 == pytest.approx(400.0, abs=1.0)


def test_the_distance_is_to_the_outline_not_to_a_corner() -> None:
    ring = [(p[0], p[1]) for p in square(6, -50, 100)[:-1]]  # a long wall 6 m east
    assert structures.outline_distance_m(AT, ring) == pytest.approx(6.0, abs=0.05)
    assert structures.outline_distance_m(AT, [(p[0], p[1]) for p in square(-1, -1, 2)[:-1]]) == 0.0


def test_slivers_and_malformed_geometry_are_not_footprints() -> None:
    assert structures.pick([feature(square(-1, -1, 2))], AT) is None  # 4 m2
    bad: list[dict[str, Any]] = [
        {"geometry": None, "properties": {}},
        {"geometry": {"type": "Point", "coordinates": [LON, LAT]}},
        {"geometry": {"type": "Polygon", "coordinates": "x"}},
        {"geometry": {"type": "Polygon", "coordinates": [[[LON, LAT], [LON, "n"], [1, 2]]]}},
        {"geometry": {"type": "Polygon", "coordinates": [[[LON, LAT], [LON, float("nan")]]]}},
        {"geometry": {"type": "Polygon", "coordinates": [[[LON, LAT], [LON, LAT + 1e-5]]]}},
        {},
    ]
    assert structures.pick(bad, AT) is None
    # A good footprint among them is still found, and its missing attributes are None.
    got = structures.pick([*bad, feature(square(-5, -5, 10), HEIGHT=0, IMAGE_DATE="")], AT)
    assert got is not None and got.height_m is None and got.image_date is None
    assert got.occupancy is None and got.footprint_source is None


def test_a_multipolygon_gives_the_part_at_the_point() -> None:
    multi = {
        "type": "Feature",
        "geometry": {
            "type": "MultiPolygon",
            "coordinates": [[square(40, 40, 20)], [square(-6, -6, 12)]],
        },
        "properties": {"OCC_CLS": "Commercial"},
    }
    got = structures.pick([multi], AT)
    assert got is not None and got.area_m2 == pytest.approx(144.0, abs=0.5)
    assert got.occupancy_class == "Commercial"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2021-06-01", "2021-06-01"),
        (0, "1970-01-01"),
        (True, None),
        (None, None),
        (float("inf"), None),
        (1e30, None),
    ],
)
def test_the_image_date_in_every_form_the_layer_gives(value: Any, expected: str | None) -> None:
    got = structures.pick([feature(square(-5, -5, 10), IMAGE_DATE=value)], AT)
    assert got is not None and got.image_date == expected


# ------------------------------------------------------------------ the request


async def test_the_request_asks_for_footprints_round_the_point_and_reads_the_answer() -> None:
    router = Router()
    router.on("USA_Structures_View", {"features": [feature(square(-5, -5, 10), SOURCE="ORNL")]})
    got = await structures.structure_at(router.client(retries=0), LON, LAT)
    assert got is not None and got.footprint_source == "ORNL"
    (request,) = router.requests
    params = dict(request.url.params)
    assert str(request.url).startswith(structures.URL)
    assert params["geometry"] == f"{LON},{LAT}" and params["geometryType"] == "esriGeometryPoint"
    assert params["distance"] == "30.0" and params["units"] == "esriSRUnit_Meter"
    assert params["inSR"] == params["outSR"] == "4326" and params["f"] == "geojson"
    record = structures.as_record(got)
    assert record["source"] == "us-usa-structures" and record["name"] == "USA Structures"
    assert record["area_m2"] == got.area_m2 and len(record["outline"]) == 4
    assert record["terms_class"] == "open-with-credit" and record["terms_url"].startswith(
        "https://"
    )
    assert "Oak Ridge" in record["credit"]


async def test_no_footprint_at_the_point_is_none_not_a_failure() -> None:
    router = Router()
    router.on("USA_Structures_View", {"features": []})
    assert await structures.structure_at(router.client(retries=0), LON, LAT) is None


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(500, content=b"down"), E.GEO_SOURCE_HTTP),
        (httpx.Response(200, content=b"<html>"), E.GEO_SOURCE_BAD_RESPONSE),
        ({"error": {"code": 400, "message": "bad"}}, E.GEO_SOURCE_BAD_RESPONSE),
        ({"type": "FeatureCollection"}, E.GEO_SOURCE_BAD_RESPONSE),
        (httpx.Response(200, content=b"[1, 2]"), E.GEO_SOURCE_BAD_RESPONSE),
    ],
)
async def test_an_unusable_answer_is_a_source_error(answer: Any, code: str) -> None:
    router = Router()
    router.on("USA_Structures_View", answer)
    with pytest.raises(SourceError) as caught:
        await structures.structure_at(router.client(retries=0), LON, LAT)
    assert caught.value.code == code


# ------------------------------------------------------------------ the gather


def lidar_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def found(*_a: Any, **_kw: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read(
        _c: Any, lon: float, lat: float, box: Any, *, max_nodes: int
    ) -> shell.PointsRead:
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)


BASE: dict[str, Any] = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)


def asked(router: Router) -> int:
    return sum("USA_Structures_View" in str(r.url) for r in router.requests)


async def test_the_gather_stores_the_footprint_beside_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)
    router = servers()
    router.on("USA_Structures_View", {"features": [feature(square(-8, -5, 16), HEIGHT=5.0)]})
    store, gatherer, gid, _ = setup(tmp_path, router, GatherConfig(**BASE, structure=True))
    assert await gatherer.run(gid) == "succeeded"
    stored = store.finished[gid]["lidar"]
    assert stored["structure"]["source"] == "us-usa-structures"
    assert stored["structure"]["area_m2"] == pytest.approx(256.0, abs=0.6)
    assert stored["shell"]["method"] is not None and asked(router) == 1
    (outcome,) = [o for o in store.finished[gid]["sources"] if o["kind"] == "structure"]
    assert outcome["status"] == "ok" and outcome["source"] == "us-usa-structures"
    assert not store.incidents
    # The route still reads the stored record with its new key (which it does not return).
    from basis.api.routes.property_public import _lidar_out

    out = _lidar_out(stored)
    assert out is not None and out.shell is not None
    # The draft step reads it: the house's own footprint agrees with its roof.
    verdict = md.size_verdict(stored["shell"], stored["structure"])
    assert verdict is not None and verdict.agrees


async def test_off_or_without_a_shell_the_source_is_never_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)
    records = []
    for config in (
        GatherConfig(**BASE),
        GatherConfig(**BASE, structure=False),
        GatherConfig(**{**BASE, "shell": False}, structure=True),
    ):
        router = servers()
        router.on("USA_Structures_View", {"features": [feature(square(-8, -5, 16))]})
        store, gatherer, gid, _ = setup(tmp_path, router, config)
        assert await gatherer.run(gid) == "succeeded"
        stored = store.finished[gid]["lidar"]
        assert asked(router) == 0 and "structure" not in stored
        assert all(o["kind"] != "structure" for o in store.finished[gid]["sources"])
        records.append(stored)
    # The default and the explicit off store the same record, the shell's timing apart.
    for record in records[:2]:
        record["shell"].pop("seconds")
    assert records[0] == records[1]


async def test_no_footprint_and_a_failed_source_leave_their_code_and_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)
    router = servers()
    router.on("USA_Structures_View", {"features": []})
    store, gatherer, gid, _ = setup(tmp_path, router, GatherConfig(**BASE, structure=True))
    assert await gatherer.run(gid) == "succeeded"
    stored = store.finished[gid]["lidar"]
    assert stored["structure"] == {"source": "us-usa-structures", "code": E.GEO_NO_STRUCTURE}
    (outcome,) = [o for o in store.finished[gid]["sources"] if o["kind"] == "structure"]
    assert (outcome["status"], outcome["code"]) == ("none", E.GEO_NO_STRUCTURE)
    assert not store.incidents and md.size_verdict(stored["shell"], stored["structure"]) is None

    router = servers()
    router.on("USA_Structures_View", httpx.Response(503, content=b"busy"))
    store, gatherer, gid, _ = setup(tmp_path, router, GatherConfig(**BASE, structure=True))
    assert await gatherer.run(gid) == "succeeded"
    stored = store.finished[gid]["lidar"]
    assert stored["structure"] == {"source": "us-usa-structures", "code": E.GEO_SOURCE_HTTP}
    assert stored["shell"]["method"] is not None
    (outcome,) = [o for o in store.finished[gid]["sources"] if o["kind"] == "structure"]
    assert (outcome["status"], outcome["code"]) == ("failed", E.GEO_SOURCE_HTTP)
    (incident,) = store.incidents
    assert incident.source_id == "us-usa-structures" and incident.code == E.GEO_SOURCE_HTTP
    assert md.size_verdict(stored["shell"], stored["structure"]) is None


def test_the_settings_reach_the_gather_and_the_example_file_names_them() -> None:
    plain = Settings(_env_file=None, env="test")
    # On by default (EVAL_REPORT 133); a config built with no setting does not ask.
    assert GatherConfig().structure is False
    assert (plain.geo_structure, plain.measure_drafts_size_check) == (True, "refuse")
    assert GatherConfig.of(plain).structure is True
    off = Settings(_env_file=None, env="test", geo_structure=False, measure_drafts_size_check="off")
    on = Settings(
        _env_file=None, env="test", geo_structure=True, measure_drafts_size_check="refuse"
    )
    assert GatherConfig.of(off).structure is False and GatherConfig.of(on).structure is True
    assert (off.measure_drafts_size_check, on.measure_drafts_size_check) == ("off", "refuse")
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", measure_drafts_size_check="flag")  # type: ignore[arg-type]
    text = (Path(__file__).parents[3] / ".env.example").read_text(encoding="utf-8")
    assert "\nGEO_STRUCTURE=\n" in text and "\nMEASURE_DRAFTS_SIZE_CHECK=\n" in text


# ------------------------------------------------------------------ the check


def house_record() -> dict[str, Any]:
    return shell.as_record(derive(cloud(), overhang_m=0.5))  # a 17 x 11 m roof: 187 m2


def footprint(area_m2: float, name: str | None = "USA Structures") -> dict[str, Any]:
    return {"source": "us-usa-structures", "name": name, "area_m2": area_m2}


def drafts(
    rec: dict[str, Any], structure: dict[str, Any] | None, **kw: Any
) -> tuple[dict[str, md.Draft], dict[str, str]]:
    source = md.ShellSource("g-1", "IA_Test_2020", 2020, rec, structure)
    return md.exterior_drafts(source, {}, {}, **kw)


def test_the_verdict_is_the_drafted_roof_over_the_footprint() -> None:
    rec = house_record()
    verdict = md.size_verdict(rec, footprint(170.0))
    assert verdict is not None and verdict.agrees
    assert float(verdict.roof_m2) == pytest.approx(187.0, rel=0.04)
    assert verdict.ratio == (verdict.roof_m2 / Decimal("170.0")).quantize(Decimal("0.01"))
    assert verdict.text == (
        f"the drafted roof is {verdict.ratio} times the building footprint on record at the "
        f"pin ({verdict.roof_m2} m2 against 170.0 m2, USA Structures)"
    )
    # The range's ends agree; a hair outside does not.
    roof = float(md._ring_m2(rec["roof_outline"]))
    for area, agrees in (
        (roof / 0.5, True),
        (roof / 2.0, True),
        (roof / 0.49, False),
        (roof / 2.02, False),
    ):
        got = md.size_verdict(rec, footprint(area))
        assert got is not None and got.agrees is agrees, area


def test_nothing_to_compare_is_no_verdict() -> None:
    rec = house_record()
    for structure in (
        None,
        {"source": "us-usa-structures", "code": E.GEO_NO_STRUCTURE},
        footprint(0.0),
        {"area_m2": "large"},
        {"area_m2": True},
    ):
        assert md.size_verdict(rec, structure) is None  # type: ignore[arg-type]
    # A shell with no roof at all.
    assert md.size_verdict({}, footprint(100.0)) is None
    assert md.size_verdict({"roof_plan_m2": 0}, footprint(100.0)) is None
    # A shell stored before the outline was kept: its cells' plan area; an unnamed source.
    old = md.size_verdict({"roof_plan_m2": 150.0}, footprint(100.0, None))
    assert old is not None and old.ratio == Decimal("1.50") and "a second source" in old.text


def test_the_ring_area_is_the_ground_area() -> None:
    ring = [[p[0], p[1]] for p in square(0, 0, 20)[:-1]]
    assert float(md._ring_m2(ring)) == pytest.approx(400.0, rel=1e-3)
    assert md._ring_m2(list(reversed(ring))) == md._ring_m2(ring)  # either winding


def test_a_roof_twice_the_footprint_drafts_nothing_and_says_why() -> None:
    rec = house_record()
    for area in (80.0, 400.0):  # 2.3 times; 0.47 times
        got, skipped = drafts(rec, footprint(area), size_check="refuse")
        assert got == {} and set(skipped) == {"siding", "roof", "gutter"}
        verdict = md.size_verdict(rec, footprint(area))
        assert verdict is not None and not verdict.agrees
        reason = f"{verdict.text}: it may not be this building's roof"
        assert skipped == dict.fromkeys(("siding", "roof", "gutter"), reason)
        assert "basis." not in reason and "lidar" not in reason


def test_a_roof_that_agrees_is_drafted_as_before_with_the_comparison_on_each_row() -> None:
    rec = house_record()
    plain, _ = drafts(rec, None)
    got, skipped = drafts(rec, footprint(170.0), size_check="refuse")
    verdict = md.size_verdict(rec, footprint(170.0))
    assert verdict is not None and skipped == {} and set(got) == {"siding", "roof", "gutter"}
    for label, draft in got.items():
        before = plain[label]
        # The comparison, and the setting that asked for it (EVAL_REPORT 161), are all that
        # the row gains.
        draft_differs_only_in(before, draft, measure_drafts_size_check=("off", "refuse"))
        assert inputs_without_settings(draft.inputs) == {
            **inputs_without_settings(before.inputs),
            "size_check": verdict.text,
        }


def test_with_nothing_to_compare_the_drafts_stand_and_say_so() -> None:
    rec = house_record()
    for structure in (None, {"source": "us-usa-structures", "code": E.GEO_NO_STRUCTURE}):
        got, skipped = drafts(rec, structure, size_check="refuse")
        assert skipped == {} and set(got) == {"siding", "roof", "gutter"}
        assert {d.inputs["size_check"] for d in got.values()} == {md.SIZE_UNCHECKED}


def test_off_the_drafts_are_what_they_were_whatever_is_stored() -> None:
    rec = house_record()
    plain = drafts(rec, None)
    for structure in (None, footprint(170.0), footprint(10.0)):
        for kw in ({}, {"size_check": "off"}):
            got = drafts(rec, structure, **kw)
            assert got[1] == plain[1] == {}
            for label, draft in plain[0].items():
                other = got[0][label]
                assert "size_check" not in other.inputs
                assert (other.quantity, other.formula, other.inputs, other.record) == (
                    draft.quantity,
                    draft.formula,
                    draft.inputs,
                    draft.record,
                )


def test_a_row_the_shell_already_refused_keeps_its_own_reason() -> None:
    from .test_parcels_and_lidar import box_m
    from .test_shell import points

    cut = shell.as_record(shell.derive(points(cloud()), LON, LAT, box_m(8.0), overhang_m=0.5))
    got, skipped = drafts(cut, footprint(20.0), cut_roof="refuse", size_check="refuse")
    assert got == {}
    assert E.GEO_LIDAR_FOOTPRINT_UNCERTAIN in skipped["siding"]
    assert skipped["roof"].startswith(md.CUT_ROOF_REASON) and skipped["gutter"] == skipped["roof"]
    # With the cut roof drafted, the size check is what refuses it, and the walls keep theirs.
    got, skipped = drafts(cut, footprint(20.0), cut_roof="draft", size_check="refuse")
    assert got == {} and "times the building footprint on record" in skipped["roof"]
    assert E.GEO_LIDAR_FOOTPRINT_UNCERTAIN in skipped["siding"]


def test_a_refused_building_reads_the_same_with_the_check() -> None:
    rec = dict(house_record(), code=E.GEO_SHELL_NO_BUILDING)
    rec["refusals"] = [{"part": "building", "code": E.GEO_SHELL_NO_BUILDING, "reason": "x"}]
    assert drafts(rec, footprint(10.0), size_check="refuse") == drafts(rec, None)
