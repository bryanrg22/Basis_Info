"""evals.measure_commercial: the shell scored against measured drawings of buildings that are
not houses (EVAL_REPORT 156).

A synthetic flat-roofed building with a parapet, of known shell: 30 by 20 m, the roof deck 6 m
above the ground and the parapet's coping 1 m higher, 0.4 m wide, all round. No network and no
stored data."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.geo import lidar, shell
from basis.geo.geometry import from_mercator, to_mercator
from evals import measure_commercial as mc
from evals import measure_points
from evals import measure_truth as mt

LON, LAT = -89.65, 39.80
K = math.cos(math.radians(LAT))
CX, CY = to_mercator(LON, LAT)
FT = 0.3048
WIDE, DEEP, DECK, PARAPET, CAP = 30.0, 20.0, 6.0, 1.0, 0.4


def parapet_points(seed: int = 1, density: float = 8.0) -> shell.ShellPoints:
    """Class-6 roof points: the deck inside, the coping on a band ``CAP`` wide round the edge;
    ground points all round to 50 m."""
    rng = np.random.default_rng(seed)
    hx, hy = WIDE / 2, DEEP / 2
    n = int(WIDE * DEEP * density)
    e, nn = rng.uniform(-hx, hx, n), rng.uniform(-hy, hy, n)
    inner = (np.abs(e) < hx - CAP) & (np.abs(nn) < hy - CAP)
    z = 100.0 + np.where(inner, DECK, DECK + PARAPET) + rng.normal(0, 0.02, n)
    g = 100 * 100 * 4
    ge, gn = rng.uniform(-50, 50, g), rng.uniform(-50, 50, g)
    out = ~((np.abs(ge) <= hx) & (np.abs(gn) <= hy))
    ge, gn = ge[out], gn[out]
    east, north = np.concatenate([e, ge]), np.concatenate([nn, gn])
    height = np.concatenate([z, 100.0 + rng.normal(0, 0.02, ge.size)])
    cls = np.concatenate([np.full(n, lidar.BUILDING), np.full(ge.size, lidar.GROUND)])
    ones = np.ones(east.size, dtype=np.int64)
    return shell.ShellPoints(
        CX + east / K, CY + north / K, height, cls.astype(np.int64), ones, ones, "SYNTHETIC_2020"
    )


def box_lonlat(half_m: float = 50.0) -> list[float]:
    w, s = from_mercator(CX - half_m / K, CY - half_m / K)
    e, n = from_mercator(CX + half_m / K, CY + half_m / K)
    return [w, s, e, n]


def footprint(half_w: float = WIDE / 2, half_d: float = DEEP / 2) -> dict[str, Any]:
    ring = [
        list(from_mercator(CX + x / K, CY + y / K))
        for x, y in ((-half_w, -half_d), (half_w, -half_d), (half_w, half_d), (-half_w, half_d))
    ]
    return {"source": "usa-structures", "outline": ring, "area_m2": 4 * half_w * half_d}


def edge(direction: str, ft: float) -> dict[str, Any]:
    return {"dir": direction, "length": {"ft": ft, "how": "derived", "note": "synthetic"}}


def building(roof_shape: str = "flat with a parapet all round", **heights: Any) -> mt.House:
    """The synthetic building as a truth file: its walls, deck and coping in feet."""
    w, d = WIDE / FT, DEEP / FT
    doc = {
        "schema": "measure_truth/v1",
        "id": "zz0001",
        "name": "Synthetic block",
        "loc_url": "https://example.invalid/zz0001",
        "survey_number": "HABS ZZ-1",
        "drawing_date": "2000",
        "address": "nowhere",
        "location": {"lat": LAT, "lon": LON, "how": "synthetic"},
        "standing": {"status": "unchanged", "source": "synthetic"},
        "sheets": {"1": "plan"},
        "stories": 2,
        "roof_shape": roof_shape,
        "plan": {
            "sheet": "1",
            "scale": '1/8" = 1\'-0"',
            "chain": [edge("E", w), edge("S", d), edge("W", w), edge("N", d)],
        },
        "floors": [
            {"level": "first", "same_as_ground": True},
            {"level": "second", "same_as_ground": True},
        ],
        "heights": heights
        or {
            "eave": {"above_grade_ft": DECK / FT, "how": "derived", "note": "deck"},
            "ridge": {"above_grade_ft": (DECK + PARAPET) / FT, "how": "derived", "note": "coping"},
        },
        "roof": {"overhang": {"ft": 0.0, "how": "derived", "note": "parapet"}, "derive": True},
        "passes": {"a": "synthetic", "b": "synthetic"},
        "flags": [{"code": "no_overall", "note": "synthetic"}],
    }
    return mt.House.model_validate(doc)


HOW: dict[str, Any] = {
    "shift_m": (0.0, 0.0),
    "outline": "grid",  # what the harness was measured on; the product: squared since 194
    "pieces": "one",
    "old_classes": "read",
    "wall_planes": "drop",
}


# ------------------------------------------------------------------ truths


def test_a_parapet_roof_has_the_deck_the_coping_and_two_wall_faces() -> None:
    t = mc.truths(building())
    perimeter = 2 * (WIDE + DEEP) / FT
    assert t["perimeter_ft"] == pytest.approx(perimeter)
    assert t["deck_height_ft"] == pytest.approx(DECK / FT)
    assert t["parapet_height_ft"] == pytest.approx((DECK + PARAPET) / FT)
    assert t["wall_area_deck_sf"] == pytest.approx(perimeter * DECK / FT)
    assert t["wall_area_parapet_sf"] == pytest.approx(perimeter * (DECK + PARAPET) / FT)
    assert t["roof_plan_sf"] == pytest.approx(t["footprint_sf"])
    # A parapet roof has no gutter and no sloped surface to score; nor the houses' eave.
    for missing in ("gutter_ft", "roof_area_sf", "eave_height_ft", "wall_area_eave_sf"):
        assert missing not in t


def test_a_pitched_roof_keeps_the_houses_truths() -> None:
    house = mt.load(mt.FIXTURES / "mo1222.json")
    t, base = mc.truths(house), mt.truths(house)
    assert not mc.has_parapet(house)
    assert t["eave_height_ft"] == base["eave_height_ft"].value
    assert t["wall_area_eave_sf"] == base["wall_area_gross_sf"].value
    assert t["gutter_ft"] == base["gutter_ft"].value
    assert t["roof_area_sf"] == base["roof_area_sf"].value
    assert "deck_height_ft" not in t and "parapet_height_ft" not in t


def test_a_parapet_building_without_heights_has_only_its_plan() -> None:
    t = mc.truths(building(eave=None, ridge=None))
    assert "deck_height_ft" not in t and "wall_area_parapet_sf" not in t
    assert t["roof_plan_sf"] == pytest.approx(WIDE * DEEP / FT / FT)


def test_the_committed_buildings_load_and_declare_every_finding() -> None:
    found = mt.load_all(mc.FIXTURES)
    assert found, "the commercial truth set is committed"
    for house in found:
        assert mt.undeclared(house) == [], house.id
        assert house.id not in {h.id for h in mt.load_all()}  # a separate set
        t = mc.truths(house)
        assert t["perimeter_ft"] > 0 and t["footprint_sf"] > 0
        if mc.has_parapet(house):
            assert t["parapet_height_ft"] > t["deck_height_ft"] > 0


# ------------------------------------------------------------------ the product's read


def test_the_shell_on_a_parapet_roof_takes_the_overhang_off_reads_the_deck_and_drafts_gutters() -> (
    None
):
    """What the measurement found on the drawings, on a shape known exactly: the roof's edge
    is the parapet's outside face, the walls are drawn 18 in inside it, the wall height is the
    roof plane at the edge (the deck, not the coping) and every edge of a flat roof is an
    eave, so a gutter is drafted all round."""
    got, stored = mc.read_product(parapet_points(), (LON, LAT), box_lonlat(), None, HOW, reads=3)
    assert got.code is None
    assert shell.ring_area(got.roof_outline_m) == pytest.approx(WIDE * DEEP, rel=0.01)
    assert got.perimeter_m == pytest.approx(
        2 * (WIDE + DEEP) - 8 * shell.OVERHANG_PRIOR_M, rel=0.01
    )
    assert got.eave_main_m == pytest.approx(DECK, abs=0.05)
    assert got.ridge_m == pytest.approx(DECK + PARAPET, abs=0.1)
    assert all(e.kind == "eave" for e in got.edges)
    assert got.gutter_m == pytest.approx(2 * (WIDE + DEEP), rel=0.01)
    assert stored["wall_height"]["reads"] == 3 and stored["wall_height"]["steady"]

    q = mc.shell_quantities(got, stored)
    err = mc.errors(q, mc.truths(building()))
    assert err["perimeter"]["signed_pct"] == pytest.approx(-3.66, abs=0.3)
    assert err["wall height, against the roof deck"]["signed_pct"] == pytest.approx(0.0, abs=1.0)
    assert err["wall height, against the parapet top"]["signed_pct"] == pytest.approx(
        -100 / 7, abs=1.0
    )
    assert "gutter" not in err  # no truth to score it against


def test_read_product_is_the_gathers_read_and_deterministic() -> None:
    points = parapet_points()
    a = mc.read_product(points, (LON, LAT), box_lonlat(), footprint(), HOW, reads=3)[1]
    b = mc.read_product(points, (LON, LAT), box_lonlat(), footprint(), HOW, reads=3)[1]
    assert a == b
    kept = shell.derive_kept(
        points, LON, LAT, mc.lc.mercator_box(box_lonlat()), footprint(), when="larger", **HOW
    )
    assert a["perimeter_m"] == kept.shell.perimeter_m
    # A footprint on record a third of the roof: the roof is read again kept to it.
    small = mc.read_product(points, (LON, LAT), box_lonlat(), footprint(8.0, 6.0), HOW, reads=1)[1]
    assert small["kept_to_footprint"]["why"] == "larger"


def test_same_as_gather_finds_a_difference() -> None:
    _, stored = mc.read_product(parapet_points(), (LON, LAT), box_lonlat(), None, HOW, reads=3)
    assert mc.same_as_gather(stored, json.loads(json.dumps(stored))) is True
    changed = {**stored, "perimeter_m": stored["perimeter_m"] + 0.01}
    assert mc.same_as_gather(stored, changed) is False
    moved = {**stored, "wall_height": {**stored["wall_height"], "median_m": 1.0}}
    assert mc.same_as_gather(stored, moved) is False
    # A difference in the last digits (JSON round trip, another machine) is the same read.
    heights = stored["wall_height"]["heights_m"]
    noise = [h + 1e-12 for h in heights]
    near = {**stored, "wall_height": {**stored["wall_height"], "heights_m": noise}}
    assert mc.same_as_gather(stored, near) is True
    assert mc.rereads_off(stored, near) == []
    # One re-read that moved under an unchanged median is named, not hidden.
    one = [*heights[:-1], heights[-1] + 0.6]
    drift = {**stored, "wall_height": {**stored["wall_height"], "heights_m": one}}
    assert mc.same_as_gather(stored, drift) is True
    assert mc.rereads_off(stored, drift) == [len(heights) - 1]
    assert mc.same_as_gather(stored, None) is None
    assert mc.same_as_gather(stored, {"code": "BASIS-GEO-010"}) is None


def test_wall_height_is_what_the_siding_draft_uses() -> None:
    assert mc.wall_height_m({"eave_main_m": 5.0}) == 5.0
    steady = {"eave_main_m": 5.0, "wall_height": {"median_m": 6.0, "steady": True}}
    assert mc.wall_height_m(steady) == 6.0
    unsteady = {"eave_main_m": 5.0, "wall_height": {"median_m": 6.0, "steady": False}}
    assert mc.wall_height_m(unsteady) is None
    assert mc.wall_height_m({"eave_main_m": None}) is None


# ------------------------------------------------------------------ scoring


def test_errors_are_signed_percent_of_the_truth_in_its_unit() -> None:
    q: dict[str, float | None] = {"perimeter_m": 30.48, "wall_height_m": None, "gutter_m": 10.0}
    t = {"perimeter_ft": 110.0, "gutter_ft": 0.0}
    got = mc.errors(q, t)
    assert got["perimeter"]["value"] == pytest.approx(100.0)
    assert got["perimeter"]["signed_pct"] == pytest.approx(-9.09, abs=0.01)
    assert set(got) == {"perimeter"}  # no height, and a zero truth is no truth


def test_m0_is_scored_on_the_same_truths() -> None:
    house = building()
    got = mc.m0_errors(house, mc.truths(house))
    # Today's formula: 9 ft a storey against the deck and the coping.
    assert got["wall height, against the roof deck"]["value"] == pytest.approx(18.0)
    assert got["wall height, against the roof deck"]["truth"] == pytest.approx(DECK / FT, 0.01)
    assert "gutter" not in got and "roof surface" not in got


def test_m0_waits_for_every_storeys_floor() -> None:
    # A floor area short of storeys would score the transcription, not the formula.
    house = building()
    assert mc.m0_applies(house)
    taller = house.model_copy(update={"stories": house.stories + 1})
    assert not mc.m0_applies(taller)
    assert mc.m0_errors(taller, mc.truths(taller)) == {}


def test_summary_means_and_worst() -> None:
    rows = [
        {"id": "a", "errors": {"perimeter": {"signed_pct": -4.0}}},
        {"id": "b", "errors": {"perimeter": {"signed_pct": 2.0}}},
        {"id": "c", "errors": {}},
    ]
    (got,) = mc.summary(rows, "errors")
    assert got["n"] == 2 and got["mean_signed_pct"] == -1.0 and got["mean_abs_pct"] == 3.0
    assert got["worst"] == "a" and got["worst_abs_pct"] == 4.0
    assert got["houses_105_abs_pct"] == 5.8
    assert got["sd_signed_pct"] == pytest.approx(math.sqrt(18.0), abs=0.01)


def test_drafting_and_gather_settings_are_the_products() -> None:
    config = mc.product_config()
    assert config.shell and config.structure and config.shell_keep == "larger"
    assert config.lidar_area == "footprint" and config.shell_height_reads == 9
    assert mc.drafting() == {"cut_roof": "refuse", "size_check": "refuse", "wall_height": "reread"}


# ------------------------------------------------------------------ one building end to end


def kept_building(folder: Path, *, stored: dict[str, Any] | None = None) -> None:
    """A building's kept read as the gather and points stages leave it."""
    folder.mkdir(parents=True)
    points = parapet_points()
    np.savez_compressed(
        folder / "points.npz",
        x=points.x,
        y=points.y,
        z=points.z,
        cls=points.cls.astype(np.int16),
        return_number=points.return_number.astype(np.int16),
        number_of_returns=points.number_of_returns.astype(np.int16),
    )
    (folder / "points.json").write_text(
        json.dumps(
            {"project": "SYNTHETIC_2020", "points": int(points.x.size), "box_lonlat": box_lonlat()}
        )
    )
    config = replace(mc.product_config(), lidar_outline=HOW["outline"])
    record = stored
    if record is None:
        record = mc.read_product(points, (LON, LAT), box_lonlat(), footprint(), HOW)[1]
    gather = {
        "status": "succeeded",
        "lon": LON,
        "lat": LAT,
        "config": {k: getattr(config, k) for k in config.__dataclass_fields__},
        "lidar": {
            "project": "SYNTHETIC_2020",
            "year": 2020,
            "box_lonlat": box_lonlat(),
            "shell": record,
            "structure": footprint(),
        },
    }
    (folder / "gather.json").write_text(json.dumps(gather, default=list))


def test_score_building_end_to_end(tmp_path: Path) -> None:
    kept_building(tmp_path / "zz0001")
    row = mc.score_building(building(), tmp_path / "zz0001", mc.drafting())
    assert row["outcome"] == "read" and row["same_as_gather"] is True
    assert row["parapet"] is True
    assert set(row["drafts"]["rows"]) == {"siding", "roof", "gutter"}
    assert row["drafts"]["size_ratio"] == pytest.approx(1.0, abs=0.02)
    assert row["errors"]["roof plan"]["signed_pct"] == pytest.approx(0.0, abs=1.0)
    assert row["errors"]["wall face, against the wall to the parapet top"]["signed_pct"] < -15
    md_text = mc.markdown(
        {
            "settings": {},
            "buildings": [row],
            "summary": mc.summary([row], "errors"),
            "m0_summary": mc.summary([row], "m0"),
        }
    )
    assert "| zz0001 | parapet | perimeter |" in md_text


def test_score_building_says_when_the_kept_read_differs_or_is_missing(tmp_path: Path) -> None:
    house = building()
    assert mc.score_building(house, tmp_path / "none", mc.drafting())["outcome"] == "no points kept"
    points = parapet_points()
    stored = mc.read_product(points, (LON, LAT), box_lonlat(), footprint(), HOW)[1]
    stored["perimeter_m"] += 1.0
    kept_building(tmp_path / "zz0001", stored=stored)
    assert mc.score_building(house, tmp_path / "zz0001", mc.drafting())["same_as_gather"] is False


def test_the_picture_draws_the_building(tmp_path: Path) -> None:
    kept_building(tmp_path / "zz0001")
    gather = json.loads((tmp_path / "zz0001" / "gather.json").read_text())
    image = mc.picture(measure_points.load_points(tmp_path / "zz0001"), {"id": "zz0001"}, gather)
    assert image.size[0] > 100 and image.size[1] > 100


def test_score_and_pictures_need_a_run_folder() -> None:
    with pytest.raises(SystemExit):
        mc.parse_args(["score"])
    assert mc.parse_args(["gather"]).stage == "gather"


def test_a_candidate_is_screened_by_its_pin_before_its_truth_file() -> None:
    args = mc.parse_args(["gather", "--point", "aa0001:41.5,-92.25", "--point", "bb0002:35,-97"])
    assert mc.pins(args) == [("aa0001", -92.25, 41.5), ("bb0002", -97.0, 35.0)]
    # Without a pin, every committed building at the centre its truth file names.
    every = mc.pins(mc.parse_args(["gather"]))
    assert {name for name, _, _ in every} == {"ia0174", "il1145", "ks0160", "ok0013"}
