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
