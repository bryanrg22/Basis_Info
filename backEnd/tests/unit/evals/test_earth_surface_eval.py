"""The Google-Earth-alone harness (``evals.earth_surface``, EVAL_REPORT 176): a house is scored
on the product's own derivation, against the lidar shell where the run's pin was on the house
and against the drawings where there are some; a house whose pin went to another building has
no lidar reference; a refusal is counted by its code and drafts nothing; the run writes its
record, JSON and table. Synthetic grids only; no network, nothing paid."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from basis.errors.codes import E
from basis.geo import earth_surface as es
from evals import earth_surface as ev

from ..geo.test_earth_surface import house

LAT, LON = 41.6, -93.6


def lonlat(x: float, y: float) -> list[float]:
    return [LON + x / (111_320.0 * math.cos(math.radians(LAT))), LAT + y / 110_540.0]


def lidar_shell(length: float = 14.0, span: float = 9.0, eave: float = 3.0) -> dict[str, Any]:
    """A lidar shell of the synthetic gable house (30 degrees) as a gather stores it."""
    hx, hy = length / 2, span / 2
    ring = [lonlat(x, y) for x, y in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy), (-hx, -hy))]
    plan = length * span
    walls = 2 * (length - 2 * 0.4572 + span - 2 * 0.4572)
    return {
        "method": "lidar-shell",
        "roof_outline": ring,
        "roof_plan_m2": plan,
        "roof_area_m2": plan / math.cos(math.radians(30)),
        "perimeter_m": walls,
        "eave_main_m": eave,
        "ridge_m": eave + hy * math.tan(math.radians(30)),
        "pitch_deg": 30.0,
        "gutter_m": 2 * length,
        "code": None,
    }


def grid() -> dict[str, Any]:
    return {**house("gable", quantum=1.0), "lat": LAT, "lon": LON, "seconds": 300.0}


def test_a_house_is_scored_against_the_lidar_on_every_outline() -> None:
    scored = ev.score_house(
        "h1", grid(), {"lat": LAT, "lon": LON}, {"typed": {"shell": lidar_shell()}}, None
    )
    assert scored["lidar"]["from"] == "typed" and scored["habs"] is False
    assert scored["grid"] == {"points": 45 * 45, "read": 45 * 45, "seconds": 300.0}
    # A grid read 13 m out cannot be cropped to a fixed 15 or 21 m: those are skipped.
    for how in ("fixed 15 m grid", "fixed 21 m grid"):
        assert scored[how]["skipped"] and scored[how]["q"] == {}
    for how in (h for h in ev.HOWS if not h.startswith("fixed")):
        entry = scored[how]
        assert entry["code"] is None and entry["kind"] == "gable"
        assert entry["vs_truth"] is None
        plan = entry["vs_lidar"]["roof_plan"]
        assert plan is not None and abs(plan) < 15, (how, plan)
        assert entry["iou_lidar"] > 0.75
        assert abs(entry["vs_lidar"]["pitch_deg"]) < 5
    # The product's derivation, not a copy of it: the same numbers as derive().
    shell = es.derive(grid(), (LAT, LON))
    assert scored[ev.PRODUCT]["q"]["roof_plan"] == shell.roof_plan_m2


def test_a_pin_on_another_building_has_no_lidar_reference() -> None:
    scored = ev.score_house(
        "h005", grid(), {"lat": LAT, "lon": LON}, {"typed": {"shell": lidar_shell()}}, None
    )
    assert scored["lidar"]["from"] is None
    assert scored[ev.PRODUCT]["vs_lidar"] is None and "iou_lidar" not in scored[ev.PRODUCT]


def test_the_centre_gather_stands_in_when_the_typed_one_read_no_building() -> None:
    refused = {**lidar_shell(), "code": E.GEO_NO_LIDAR}
    gathers = {"typed": {"shell": refused}, "centre": {"shell": lidar_shell()}}
    scored = ev.score_house("h2", grid(), {"lat": LAT, "lon": LON}, gathers, None)
    assert scored["lidar"]["from"] == "centre"


def test_the_drawings_are_the_truth_where_there_are_some() -> None:
    truth = {k: None for k in ev.QUANTITIES} | {"roof_plan": 14 * 9.0, "eave": 3.0}
    scored = ev.score_house("mo1", grid(), {"lat": LAT, "lon": LON}, {}, truth)
    assert scored["habs"] is True
    v = scored[ev.PRODUCT]["vs_truth"]
    assert v["roof_plan"] is not None and abs(v["roof_plan"]) < 15
    assert v["perimeter"] is None  # no truth, no score


def test_a_refusal_is_counted_and_drafts_nothing() -> None:
    flat = {**house("flat", pitch=0.0, eave=1.0), "lat": LAT, "lon": LON, "seconds": 290.0}
    houses = [
        ev.score_house(
            "a", grid(), {"lat": LAT, "lon": LON}, {"typed": {"shell": lidar_shell()}}, None
        ),
        ev.score_house("b", flat, {"lat": LAT, "lon": LON}, {}, None),
    ]
    s = ev.summary(houses)
    assert s[ev.PRODUCT]["refusals"] == {E.AERIAL_NO_BUILDING: 1}
    assert s[ev.PRODUCT]["drafted"] == {"roof": 1, "siding": 1, "gutter": 1}
    assert s[ev.PRODUCT]["vs_lidar"]["roof_plan"]["n"] == 1
    assert s["seconds"]["n"] == 2


def test_the_footprint_on_record_is_scored_beside() -> None:
    fp = lidar_shell()["roof_outline"]
    pin = {"lat": LAT, "lon": LON, "placement_check": {"building": {"outline": fp}}}
    scored = ev.score_house("h3", grid(), pin, {"typed": {"shell": lidar_shell()}}, None)
    assert scored["footprint"]["iou_lidar"] == pytest.approx(1.0, abs=1e-3)
    assert scored["footprint"]["plan_vs_lidar"] == pytest.approx(0.0, abs=0.5)


def test_the_viewers_two_readings_are_set_against_the_surfaces_ground() -> None:
    pin = {"lat": LAT, "lon": LON, "terrain_m": 1.5, "search_alt_m": 7.0}
    scored = ev.score_house("h4", grid(), pin, {}, None)
    viewer = scored["viewer"]
    assert viewer["search_above_ruler_m"] == pytest.approx(5.5)
    assert viewer["ruler_above_surface_ground_m"] == pytest.approx(
        1.5 - scored[ev.PRODUCT]["ground_m"]
    )


def test_a_run_writes_its_record_json_and_table(tmp_path: Path) -> None:
    inputs = tmp_path / "inputs"
    (inputs / "grids").mkdir(parents=True)
    (inputs / "grids" / "h1.json").write_text(json.dumps(grid()), encoding="utf-8")
    (inputs / "gathers.json").write_text(json.dumps({"h1": {"typed": {"shell": lidar_shell()}}}))
    (inputs / "pins.json").write_text(json.dumps({"h1": {"lat": LAT, "lon": LON}}))
    out = tmp_path / "out"
    assert ev.main(["--inputs", str(inputs), "--out", str(out)]) == 0
    res = json.loads((out / "earth_surface.json").read_text())
    assert [h["house"] for h in res["houses"]] == ["h1"]
    text = (out / "earth_surface.md").read_text()
    assert "| h1 | lidar |" in text and "## Setup: product" in text
    assert (out / "run.json").exists()


def test_the_grid_is_cropped_and_grown_as_the_capture_reads_it() -> None:
    """The product's grid simulated on a wider read: 15 m, then a band where the house is cut;
    a fixed reach is a crop, and a reach the probe did not read is None."""
    n21 = round(21 / 0.6)
    readings = [
        [i, j, 104.0 if abs(i * 0.6) <= 5 and -17 <= j * 0.6 <= -2 else 100.0]
        for i in range(-n21, n21 + 1)
        for j in range(-n21, n21 + 1)
    ]
    wide = {
        "lat": LAT,
        "lon": LON,
        "target_alt_m": 100.0,
        "range_m": 120.0,
        "step_m": 0.6,
        "readings": readings,
    }
    n15 = round(15 / 0.6)
    fixed = ev.crop(wide, 15.0)
    assert fixed is not None and len(fixed["readings"]) == (2 * n15 + 1) ** 2
    assert es.derive(fixed, (LAT, LON)).code == E.AERIAL_CUT
    assert ev.crop(fixed, 21.0) is None
    got = ev.grown(wide, (LAT, LON))
    assert got is not None
    assert len(got["readings"]) == (2 * n15 + 1) ** 2 + (2 * n15 + 1) * 5
    assert es.derive(got, (LAT, LON)).code is None
    # Cut, with the band not read by the probe: not simulated.
    assert ev.grown(fixed, (LAT, LON)) is None


# ------------------------------------------------------------------ EVAL_REPORT 179


def test_the_bootstrap_interval_holds_the_mean_and_is_repeatable() -> None:
    vals = [3.0, -8.0, 12.0, 5.0, -1.0, 20.0, 7.0]
    lo, hi = ev.boot_interval(vals) or (None, None)
    mean = sum(abs(v) for v in vals) / len(vals)
    assert lo is not None and hi is not None and lo < mean < hi
    assert ev.boot_interval(vals) == (lo, hi)  # seeded
    assert ev.boot_interval([4.0]) is None
    # The interval is of the absolute error: signs do not cancel.
    assert ev.boot_interval([10.0, -10.0, 10.0, -10.0]) == (10.0, 10.0)


def test_a_fix_is_compared_house_by_house_with_the_product() -> None:
    pairs = [(2.0, 5.0), (-3.0, 4.0), (6.0, 6.0), (1.0, -7.0)]
    d = ev.boot_difference(pairs)
    assert d["n"] == 4 and d["mean"] == pytest.approx((-3 - 1 + 0 - 6) / 4, abs=0.01)
    assert (d["fix_nearer"], d["product_nearer"]) == (3, 0)
    lo, hi = d["interval"]
    assert lo <= d["mean"] <= hi <= 0


def test_the_fixes_are_set_side_by_side_on_the_named_held_out_houses(tmp_path: Path) -> None:
    inputs = tmp_path / "inputs"
    (inputs / "grids").mkdir(parents=True)
    for h in ("h1", "h2"):
        (inputs / "grids" / f"{h}.json").write_text(json.dumps(grid()), encoding="utf-8")
    gathers = {h: {"typed": {"shell": lidar_shell()}} for h in ("h1", "h2")}
    (inputs / "gathers.json").write_text(json.dumps(gathers))
    (inputs / "pins.json").write_text(json.dumps({h: {"lat": LAT, "lon": LON} for h in gathers}))
    held = tmp_path / "held.json"
    held.write_text(json.dumps(["h2"]))
    out = tmp_path / "out"
    assert ev.main(["--inputs", str(inputs), "--out", str(out), "--held-out", str(held)]) == 0
    res = json.loads((out / "earth_surface.json").read_text())
    assert res["held_out"] == ["h2"]
    assert set(res["fixes_held_out"]) == set(ev.FIXES)
    for fix in ev.FIXES:
        assert fix in ev.SETUPS and fix in res["summary"]
        assert res["fixes_held_out"][fix]["roof_plan"]["n"] == 1
        assert res["fixes_all"][fix]["roof_plan"]["n"] == 2
    every = res["summary"][ev.PRODUCT]
    assert every["derive_s"] is not None and every["derive_s"] > 0
    assert every["vs_ref"]["roof_plan"]["interval"] is not None
    text = (out / "earth_surface.md").read_text()
    assert "Each fix against the product, paired (fixes_held_out)" in text
    assert "95 % bootstrap intervals" in text


# ------------------------------------------------------------------ EVAL_REPORT 185


def entry(roof: float | None, face: float | None, gutter: float | None) -> dict[str, Any]:
    """One setup's scored house: drafted when the wall face is."""
    return {
        "q": {"wall_face": None if face is None else 100.0},
        "vs_ref": {"roof_area": roof, "wall_face": face, "gutter": gutter},
    }


def test_a_draft_is_wrong_past_twice_the_error_its_row_carries() -> None:
    # The rows carry 8.7 (roof), 10.9 (siding) and 19.9 % (gutter), EVAL_REPORT 181.
    assert ev.wrong_rows(entry(17.4, -21.8, 39.8)) == []
    assert ev.wrong_rows(entry(17.5, 0.0, 0.0)) == ["roof"]
    assert ev.wrong_rows(entry(0.0, -21.9, 0.0)) == ["siding"]
    assert ev.wrong_rows(entry(0.0, 0.0, -39.9)) == ["gutter"]
    assert ev.wrong_rows(entry(None, None, None)) == []
    assert ev.wrong_rows({"q": {}}) == []


def test_each_candidate_is_set_against_the_products_drafts_house_by_house() -> None:
    houses = [
        # Drafted by both; the candidate's gutter 6 points worse (over the 5-point line).
        {"house": "a", "product": entry(5.0, 5.0, 10.0), "c": entry(5.0, 9.0, -16.0)},
        # Refused by the product, drafted wrong by the candidate.
        {"house": "b", "product": entry(None, None, None), "c": entry(30.0, 2.0, 1.0)},
        # Drafted by the product, refused by the candidate.
        {"house": "c", "product": entry(1.0, 1.0, 1.0), "c": entry(None, None, None)},
        # Refused by both; and a house the candidate could not be run on.
        {"house": "d", "product": entry(None, None, None), "c": entry(None, None, None)},
        {"house": "e", "product": entry(1.0, 1.0, 1.0), "c": {"skipped": "x", "q": {}}},
    ]
    for h in houses:
        h["c"]["derive_s"] = 0.01
    got = ev.changes(houses, "c")
    assert got["drafted"] == ["a", "b"] and got["refused"] == ["c", "d"]
    assert got["newly_drafted"] == ["b"] and got["newly_refused"] == ["c"]
    assert got["wrong"] == {"b": ["roof"]}
    assert got["worse"] == {"a": {"gutter": 6.0}}
    assert got["derive_s"] == 0.01
    table = "\n".join(ev.changes_table({"c": got}))
    assert "| c | 2 | 2 | b | c | b (roof) | a (gutter +6.0) | 0.01 |" in table


def test_the_candidates_run_beside_the_product_on_every_house(tmp_path: Path) -> None:
    assert ev.CANDIDATES[0] == "wings, cuts within 1.5 m as one"
    assert set(ev.CANDIDATES) <= set(ev.SETUPS) and not set(ev.CANDIDATES) & set(ev.FIXES)
    inputs = tmp_path / "inputs"
    (inputs / "grids").mkdir(parents=True)
    (inputs / "grids" / "h1.json").write_text(json.dumps(grid()), encoding="utf-8")
    (inputs / "gathers.json").write_text(json.dumps({"h1": {"typed": {"shell": lidar_shell()}}}))
    (inputs / "pins.json").write_text(json.dumps({"h1": {"lat": LAT, "lon": LON}}))
    out = tmp_path / "out"
    assert ev.main(["--inputs", str(inputs), "--out", str(out)]) == 0
    res = json.loads((out / "earth_surface.json").read_text())
    assert set(res["candidates_all"]) == set(ev.CANDIDATES)
    assert set(res["changes_all"]) == {ev.PRODUCT, *ev.CANDIDATES}
    # A plain gable: every candidate drafts it as the product does.
    for c in ev.CANDIDATES:
        assert res["changes_all"][c]["drafted"] == ["h1"], c
        assert res["houses"][0][c]["kind"] == "gable", c
    text = (out / "earth_surface.md").read_text()
    assert "Drafted, refused, wrong and worse, against the product (changes_all)" in text
