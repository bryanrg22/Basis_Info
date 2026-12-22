"""The keep-trigger harness (:mod:`evals.keep_trigger`, EVAL_REPORT 201): which area the
keep-to-footprint step compares with the footprint on record, under the grid and the squared
roof outline. Synthetic clouds whose roofs are known; no network."""

from __future__ import annotations

import argparse
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.geo import shell
from evals import draft_shape_check as dsc
from evals import keep_trigger as kt

from ..geo.test_parcels_and_lidar import LAT, LON, box_m
from ..geo.test_shell import points
from ..geo.test_shell_keep import alone, joined, on_record
from .test_lidar_coverage import box_lonlat

PIN = (LON, LAT)
NO_SHIFT = (0.0, 0.0)
SQM_TO_SF = 10.763910416709722
#: A footprint area the lone house's grid outline (187.0 m2) is under 1.5 times of and its
#: squared outline (190.2 m2, drawn half a point spacing outward) is over.
BETWEEN = 125.8


def house(cols: Any, record: Any) -> dict[str, Any]:
    return kt.read_house(points(cols()), PIN, box_m(40), NO_SHIFT, record, Settings())


# ------------------------------------------------------------------ the triggers


def test_the_triggers_and_todays() -> None:
    assert kt.TRIGGERS == (kt.OUTLINE, kt.GRID, kt.CELLS) and kt.TODAY == kt.OUTLINE
    assert kt.OUTLINES == ("grid", "squared") and kt.TODAY_OUTLINE == "squared"
    # The setting's values are the two triggers that have one, and today's is its default.
    assert kt.SETTING == {"outline": kt.OUTLINE, "grid": kt.GRID}
    assert kt.SETTING[Settings().geo_shell_keep_by] == kt.TODAY
    # The shipped outline is the one the harness calls today's.
    assert Settings().geo_lidar_outline == kt.TODAY_OUTLINE
    assert Settings().geo_shell_keep == "larger" and shell.KEEP_OVER == 1.5


def test_fires_only_strictly_over_the_line_and_never_without_an_area() -> None:
    assert kt.fires(150.01, 100.0) and not kt.fires(150.0, 100.0) and not kt.fires(149.9, 100.0)
    assert not kt.fires(None, 100.0) and not kt.fires(200.0, None)
    assert kt.fires(130.0, 100.0, over=1.25) and not kt.fires(130.0, 100.0, over=1.33)


def test_each_triggers_area_is_what_its_name_says() -> None:
    pts = points(alone())
    how = dsc.product_how(Settings(), "squared")
    squared = shell.derive(pts, LON, LAT, box_m(40), **how)
    grid = shell.derive(pts, LON, LAT, box_m(40), **{**how, "outline": "grid"})
    assert squared.outline_method == "squared" and grid.outline_method == "grid"
    areas = kt.trigger_areas(squared, grid)
    assert areas[kt.OUTLINE] == pytest.approx(shell.ring_area(squared.roof_outline_m))
    assert areas[kt.GRID] == pytest.approx(shell.ring_area(grid.roof_outline_m))
    assert areas[kt.CELLS] == squared.roof_plan_m2 == grid.roof_plan_m2 == 187.0
    # The squared outline is drawn outward of the cells: its area is the larger.
    drawn, own = areas[kt.OUTLINE], areas[kt.GRID]
    assert drawn is not None and own is not None and drawn > own == pytest.approx(187.0)
    # Under the grid outline the drawn outline is the cells' own.
    same = kt.trigger_areas(grid, grid)
    assert same[kt.OUTLINE] == same[kt.GRID]
    # A read with no outline falls back on the cells, as derive_kept does.
    assert kt.outline_area(shell.Shell(code=None, classification=None, roof_plan_m2=12.0)) == 12.0


@pytest.mark.parametrize(("cols", "kept"), [(joined, True), (alone, False)])
def test_todays_trigger_chooses_as_the_product_does(cols: Any, kept: bool) -> None:
    got = house(cols, on_record())
    for outline in kt.OUTLINES:
        row = got[outline]
        assert row["same_as_product"] and row["product_fired"] is kept
        assert row["same_as_setting"]
        assert row["triggers"][kt.TODAY]["fires"] is kept
        product = shell.derive_kept(
            points(cols()),
            LON,
            LAT,
            box_m(40),
            on_record(),
            **dsc.product_how(Settings(), outline),
        )
        assert kt.final(got, outline) == kt.describe(product.shell)
        assert kt.final(got, outline)["kept"] is kept
        assert kt.final(got, outline)["outline_method"] == outline


def test_a_house_near_the_line_is_kept_under_the_squared_outline_only() -> None:
    # The same cells, the same footprint: only the outline drawn differs.
    got = house(alone, on_record(area=BETWEEN))
    grid, squared = got["grid"]["triggers"], got["squared"]["triggers"]
    assert grid[kt.OUTLINE]["area_m2"] == pytest.approx(187.0)
    assert squared[kt.OUTLINE]["area_m2"] == pytest.approx(190.2, abs=0.1)
    assert [grid[t]["fires"] for t in kt.TRIGGERS] == [False, False, False]
    assert [squared[t]["fires"] for t in kt.TRIGGERS] == [True, False, False]
    assert got["squared"]["same_as_product"] and got["squared"]["product_fired"]
    # The product with GEO_SHELL_KEEP_BY=grid chooses as the harness's grid-ring trigger.
    assert got["squared"]["same_as_setting"] and got["grid"]["same_as_setting"]
    assert not got["grid"]["product_fired"]
    # The grid ring and the cells do not move with the outline.
    for t in (kt.GRID, kt.CELLS):
        assert grid[t]["area_m2"] == squared[t]["area_m2"]
        assert grid[t]["ratio"] == pytest.approx(187.0 / BETWEEN)
    assert kt.final(got, "squared")["kept"] and not kt.final(got, "squared", kt.GRID)["kept"]
    summary = kt.population_summary({"t1": got})
    assert summary["differs_between_outlines"] == {kt.OUTLINE: ["t1"], kt.GRID: [], kt.CELLS: []}
    assert summary["differs_from_today"] == {kt.OUTLINE: [], kt.GRID: ["t1"], kt.CELLS: ["t1"]}
    assert summary["differs_from_measured_rule"][kt.OUTLINE] == ["t1"]
    assert summary["differs_from_measured_rule"][kt.GRID] == []
    assert summary["same_as_product"] and summary["near_line"][0]["house"] == "t1"
    assert summary["same_as_setting"]


@pytest.mark.parametrize("record", [None, {}, {"outline": [], "area_m2": 160.0}])
def test_without_a_usable_footprint_nothing_fires(record: Any) -> None:
    got = house(joined, record)
    for outline in kt.OUTLINES:
        row = got[outline]
        assert row["reads"]["kept"] is None and row["footprint_m2"] is None
        assert not any(row["triggers"][t]["fires"] for t in kt.TRIGGERS)
        assert row["triggers"][kt.TODAY]["ratio"] is None and row["same_as_product"]
        assert row["same_as_setting"]


def test_a_footprint_that_holds_no_building_keeps_nothing() -> None:
    # A small footprint on record 20 m from the house: the roof is far over 1.5 times it, the
    # kept read finds no building, and the first read stands, as in the product.
    away = on_record(20.0, 20.0, 30.0, 30.0)
    got = house(alone, away)
    for outline in kt.OUTLINES:
        row = got[outline]
        assert row["triggers"][kt.TODAY]["ratio"] > shell.KEEP_OVER
        assert row["reads"]["kept"] is None and not row["product_fired"]
        assert not any(row["triggers"][t]["fires"] for t in kt.TRIGGERS)
        assert row["same_as_product"] and not kt.final(got, outline)["kept"]
        assert row["same_as_setting"]


def test_a_read_that_is_not_the_products_is_said_so(monkeypatch: pytest.MonkeyPatch) -> None:
    # The harness keeps to the footprint and 3 m round it; the product still keeps to 2 m.
    monkeypatch.setattr(shell, "KEEP_MARGIN_M", 3.0)
    got = house(joined, on_record())
    assert not got["grid"]["same_as_product"] and not got["squared"]["same_as_product"]
    assert not got["grid"]["same_as_setting"] and not got["squared"]["same_as_setting"]
    assert not kt.population_summary({"t1": got})["same_as_product"]
    assert not kt.population_summary({"t1": got})["same_as_setting"]


def test_describe_adds_how_the_outline_was_drawn() -> None:
    got = house(alone, on_record())
    first = got["squared"]["reads"]["first"]
    assert first["corners"] == 4 and first["outline_method"] == "squared"
    assert got["grid"]["reads"]["first"]["outline_method"] == "grid"
    assert {"ring_m2", "roof_plan_m2", "roof_area_m2", "perimeter_m", "eave_main_m"} <= set(first)


# ------------------------------------------------------------------ the roof row


@pytest.mark.parametrize("outline", kt.OUTLINES)
def test_the_roof_row_is_the_products_own_draft(outline: str) -> None:
    pts = points(alone())
    rec = dsc.derive_record(pts, PIN, box_lonlat(), NO_SHIFT, on_record(), outline, Settings())  # type: ignore[arg-type]
    drafts, _ = dsc.drafts_of(rec, on_record())
    got = house(alone, on_record())
    mine = kt.roof_row_m2(kt.final(got, outline))
    assert mine is not None
    assert float(drafts["roof"].quantity) == pytest.approx(mine * SQM_TO_SF, rel=1e-3)
    # The row follows the outline: the cells' roof area is the same under both outlines.
    assert (
        kt.final(got, "grid")["roof_area_m2"] == kt.final(got, "squared")["roof_area_m2"]
        and kt.roof_row_m2(kt.final(got, "squared")) > kt.roof_row_m2(kt.final(got, "grid"))  # type: ignore[operator]
    )


def test_the_roof_row_needs_an_area_and_a_plan() -> None:
    assert kt.roof_row_m2({"ring_m2": 110.0, "roof_area_m2": 120.0, "roof_plan_m2": 100.0}) == 132.0
    assert kt.roof_row_m2({"ring_m2": None, "roof_area_m2": 120.0, "roof_plan_m2": 100.0}) == 120.0
    assert kt.roof_row_m2({"ring_m2": 110.0, "roof_area_m2": None, "roof_plan_m2": 100.0}) is None
    assert kt.roof_row_m2({"ring_m2": 110.0, "roof_area_m2": 120.0, "roof_plan_m2": None}) is None


def test_drafted_needs_a_roof_a_wall_height_and_walls() -> None:
    full = {"code": None, "roof_area_m2": 1.0, "eave_main_m": 2.0, "perimeter_m": 3.0}
    assert kt.drafted(full)
    for key in ("roof_area_m2", "eave_main_m", "perimeter_m"):
        assert not kt.drafted({**full, key: None})
    assert not kt.drafted({**full, "code": "BASIS-GEO-000"})


# ------------------------------------------------------------------ the population


def read(ring: float, roof: float, plan: float = 100.0, kept: bool = False) -> dict[str, Any]:
    return {
        "code": None,
        "ring_m2": ring,
        "roof_area_m2": roof,
        "roof_plan_m2": plan,
        "eave_main_m": 2.5,
        "perimeter_m": 40.0,
        "outline_method": "grid",
        "kept": kept,
    }


def made(
    grid: tuple[float, float],
    squared: tuple[float, float],
    foot: float = 100.0,
    fired: tuple[str, ...] = (),
) -> dict[str, Any]:
    """A house record with a first read of (outline area, cells' roof area) under each
    outline and a kept read of 80 % of it; ``fired``: "<trigger> / <outline>" decisions."""
    out = {}
    for outline, (ring, roof) in (("grid", grid), ("squared", squared)):
        out[outline] = {
            "footprint_m2": foot,
            "same_as_product": True,
            "same_as_setting": True,
            "reads": {
                "first": {**read(ring, roof), "outline_method": outline},
                "kept": {**read(ring * 0.8, roof * 0.8, 80.0, True), "outline_method": outline},
            },
            "triggers": {
                t: {
                    "area_m2": ring,
                    "ratio": ring / foot,
                    "fires": f"{t} / {outline}" in fired,
                    "final": "kept" if f"{t} / {outline}" in fired else "first",
                }
                for t in kt.TRIGGERS
            },
        }
    return out


def test_a_house_row_sets_the_three_areas_side_by_side() -> None:
    row = kt.house_row("a", made((100.0, 110.0), (120.0, 110.0)))
    assert row["cells_roof_ratio"] == 1.0 and row["outline_ratio"] == pytest.approx(1.2)
    assert row["roof_row_m2"] == {"grid": pytest.approx(110.0), "squared": pytest.approx(132.0)}
    assert row["roof_row_ratio"] == pytest.approx(1.2)
    assert row["outline_over_footprint"] == {"grid": 1.0, "squared": pytest.approx(1.2)}
    assert row["kept"] == {"grid": False, "squared": False}
    kept = kt.house_row("b", made((140.0, 150.0), (160.0, 150.0), fired=("outline / squared",)))
    assert kept["kept"] == {"grid": False, "squared": True}
    assert kept["cells_roof_ratio"] == pytest.approx(0.8)
    assert kept["outline_ratio"] == pytest.approx(160.0 * 0.8 / 140.0)


def test_the_population_summary_counts_and_ranks() -> None:
    houses = {
        "a": made((100.0, 110.0), (100.0, 110.0)),
        "b": made((100.0, 110.0), (112.0, 110.0)),
        "c": made((100.0, 110.0), (90.0, 110.0)),
        "d": made((148.0, 150.0), (160.0, 150.0), fired=("outline / squared",)),
        "e": made(
            (170.0, 180.0),
            (165.0, 180.0),
            fired=tuple(f"{t} / {o}" for t in kt.TRIGGERS for o in kt.OUTLINES),
        ),
        "f": made((100.0, 110.0), (100.0, 110.0)),
    }
    houses["f"]["squared"]["reads"]["first"]["eave_main_m"] = None  # not drafted under squared
    got = kt.population_summary(houses, {"d": "fits", "e": "wrong"})
    assert got["houses"] == 6 and got["drafted_both"] == 5 and got["same_as_product"]
    assert got["cells_roof_differs"]["over_1_pct"] == ["d"]
    assert got["cells_roof_differs"]["identical"] == 4
    assert [r["house"] for r in got["largest_shrinks"]][:2] == ["d", "c"]
    assert [r["house"] for r in got["largest_growths"]][0] == "b"
    assert got["roof_row_within"] == {"1_pct": 1, "5_pct": 2, "10_pct": 3, "of": 5}
    assert got["fires"][kt.OUTLINE] == {"grid": 1, "squared": 2}
    assert got["fires"][kt.GRID] == {"grid": 1, "squared": 1}
    assert got["differs_between_outlines"] == {kt.OUTLINE: ["d"], kt.GRID: [], kt.CELLS: []}
    assert got["differs_from_today"][kt.GRID] == ["d"] and got["readings"] == {"d": "fits"}
    assert got["differs_from_measured_rule"] == {kt.OUTLINE: ["d"], kt.GRID: [], kt.CELLS: []}
    near = {r["house"] for r in got["near_line"]}
    assert near == {"d", "e"}  # ratios 1.48 to 1.7; the others sit at 0.9 to 1.12
    houses["a"]["grid"]["same_as_product"] = False
    assert not kt.population_summary(houses)["same_as_product"]
    assert kt.population_summary(houses)["same_as_setting"]
    houses["a"]["squared"]["same_as_setting"] = False
    assert not kt.population_summary(houses)["same_as_setting"]


def test_quantiles_of_nothing_are_none() -> None:
    assert set(kt._quantiles([]).values()) == {None}
    q = kt._quantiles([3.0, 1.0, 2.0])
    assert (q["min"], q["median"], q["max"]) == (1.0, 2.0, 3.0)


# ------------------------------------------------------------------ the truth sets


def scores(rows: dict[str, dict[str, tuple[bool, float]]], key: str) -> dict[str, Any]:
    """Per house: each trigger's (fires, error) under the squared outline."""
    return {
        h: {
            "squared": {
                t: {"fires": f, "scored": {key: v, "iou": 0.8}} for t, (f, v) in per.items()
            }
        }
        for h, per in rows.items()
    }


def test_a_set_table_scores_each_trigger_against_todays() -> None:
    got = kt.set_table(
        "fairfax",
        scores(
            {
                "x1": {kt.OUTLINE: (True, -30.0), kt.GRID: (False, 4.0), kt.CELLS: (True, -30.0)},
                "x2": {kt.OUTLINE: (False, 10.0), kt.GRID: (False, 10.0), kt.CELLS: (True, -22.0)},
                "x3": {kt.OUTLINE: (False, 6.0), kt.GRID: (False, 6.0), kt.CELLS: (False, 6.0)},
            },
            "area_pct",
        ),
        "squared",
    )
    by = {r["trigger"]: r for r in got}
    assert by[kt.OUTLINE]["differs_from_today"] == [] and by[kt.OUTLINE]["kept"] == 1
    assert by[kt.OUTLINE]["mean_abs"]["area_pct"] == pytest.approx((30 + 10 + 6) / 3)
    assert by[kt.GRID]["differs_from_today"] == ["x1"]
    assert (by[kt.GRID]["nearer"], by[kt.GRID]["farther"]) == (1, 0)
    assert by[kt.GRID]["worst_house_points"] == 0.0 and by[kt.GRID]["iou"] == pytest.approx(0.8)
    assert by[kt.GRID]["moved"] == {"x1": {"today": -30.0, "candidate": 4.0}}
    assert by[kt.CELLS]["differs_from_today"] == ["x2"]
    assert (by[kt.CELLS]["nearer"], by[kt.CELLS]["farther"]) == (0, 1)
    assert by[kt.CELLS]["worst_house_points"] == pytest.approx(12.0)
    habs = kt.set_table(
        "habs", scores({"m1": {t: (False, 5.0) for t in kt.TRIGGERS}}, "perimeter_m"), "squared"
    )
    assert habs[0]["mean_abs"]["perimeter_m"] == 5.0 and habs[0]["iou"] is None


def table(area: float, nearer: int = 0, farther: int = 0, worst: float = 0.0) -> dict[str, Any]:
    return {
        "mean_abs": {"area_pct": area, "perimeter_m": area},
        "nearer": nearer,
        "farther": farther,
        "worst_house_points": worst,
        "differs_from_today": ["x"] if nearer or farther else [],
    }


def verdict(
    county: dict[str, Any] | None = None,
    drawings: dict[str, Any] | None = None,
    population: dict[str, Any] | None = None,
) -> dict[str, Any]:
    base = {
        "fired_houses": {
            kt.OUTLINE: {"grid": ["k"], "squared": ["k", "a"]},
            kt.GRID: {"grid": ["k"], "squared": ["k"]},
            kt.CELLS: {"grid": ["k"], "squared": ["k"]},
        },
        "readings": {"a": "fits"},
        "differs_between_outlines": {kt.OUTLINE: ["a"], kt.GRID: [], kt.CELLS: []},
        "differs_from_measured_rule": {kt.OUTLINE: ["a"], kt.GRID: [], kt.CELLS: []},
    }
    base.update(population or {})
    c = [{"trigger": kt.OUTLINE, **table(15.0)}, {"trigger": kt.GRID, **(county or table(15.0))}]
    d = [{"trigger": kt.OUTLINE, **table(8.0)}, {"trigger": kt.GRID, **(drawings or table(8.0))}]
    return kt.adopt(kt.GRID, base, c, d)


def test_the_frozen_rule_line_by_line() -> None:
    ok = verdict()
    assert ok["passes"] and all(v["holds"] for v in ok["lines"].values())
    assert ok["lines"]["county"]["no_house_differs"] and ok["lines"]["drawings"]["no_house_differs"]
    assert ok["lines"]["readings"]["right"] == {"candidate": 1, "today": 0}
    assert ok["lines"]["steady"]["differs_between_outlines"] == [1, 0]
    # The county: farther on more houses than nearer.
    assert not verdict(county=table(15.0, nearer=1, farther=2))["lines"]["county"]["holds"]
    assert verdict(county=table(15.0, nearer=2, farther=2))["lines"]["county"]["holds"]
    # The county's mean: half a point of slack, no more.
    assert verdict(county=table(15.5))["lines"]["county"]["holds"]
    assert not verdict(county=table(15.51))["lines"]["county"]["holds"]
    # No county house more than ten points worse.
    assert verdict(county=table(15.0, nearer=3, farther=1, worst=10.0))["passes"]
    assert not verdict(county=table(15.0, nearer=3, farther=1, worst=10.1))["passes"]
    # The drawings: half a point of slack on the perimeter.
    assert verdict(drawings=table(8.5))["lines"]["drawings"]["holds"]
    assert not verdict(drawings=table(8.51))["passes"]
    # The readings: the first read was wrong, so keeping was right and today had it right.
    wrong = verdict(population={"readings": {"a": "wrong"}})
    assert wrong["lines"]["readings"]["right"] == {"candidate": 0, "today": 1}
    assert not wrong["passes"]
    # A reading that says neither, or none, decides nothing: the candidate is not right on more.
    for reading in ("unclear", None):
        unread = verdict(population={"readings": {"a": reading}})
        assert unread["lines"]["readings"]["houses"]["a"]["right"] is None
        assert not unread["lines"]["readings"]["holds"]
    # Steady: strictly fewer houses decided differently between the outlines.
    same = verdict(
        population={"differs_between_outlines": {kt.OUTLINE: ["a"], kt.GRID: ["b"], kt.CELLS: []}}
    )
    assert not same["lines"]["steady"]["holds"] and not same["passes"]


def test_the_pick_is_the_passing_candidate_nearest_the_measured_rule() -> None:
    def v(trigger: str, passes: bool, far: int) -> dict[str, Any]:
        return {"trigger": trigger, "passes": passes, "from_measured_rule": far}

    assert kt.pick([v(kt.GRID, False, 0), v(kt.CELLS, False, 2)]) is None
    assert kt.pick([v(kt.GRID, True, 0), v(kt.CELLS, True, 2)]) == kt.GRID
    assert kt.pick([v(kt.GRID, True, 3), v(kt.CELLS, True, 2)]) == kt.CELLS
    assert kt.pick([v(kt.CELLS, True, 1), v(kt.GRID, True, 1)]) == kt.GRID  # a tie: the earlier
    assert kt.pick([v(kt.GRID, False, 0), v(kt.CELLS, True, 2)]) == kt.CELLS


def test_the_rule_is_hashed_and_the_held_out_sets_wait_for_the_freeze(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert kt.RULE["held_out"] == list(kt.HELD_OUT) == ["fairfax", "habs"]
    before = kt.rule_hash()
    args = kt.parse_args(["sets", "--out", str(tmp_path / "s"), "--root", str(tmp_path)])
    assert kt.run_sets(args) == 2 and "only after `freeze`" in capsys.readouterr().out
    (tmp_path / "frozen.json").write_text(json.dumps({"rule_sha256": "another rule"}))
    assert kt.run_sets(args) == 2  # frozen under another rule: still refused
    monkeypatch.setitem(kt.RULE["county"], "worst_house_points", 99.0)
    assert kt.rule_hash() != before
    assert not (tmp_path / "s").exists()  # nothing was read


def test_a_freeze_is_made_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "frozen.json").write_text("{}")
    assert kt.run_freeze(argparse.Namespace(root=tmp_path)) == 2
    assert "already frozen" in capsys.readouterr().out


# ------------------------------------------------------------------ one house in full


def test_the_points_the_keep_step_leaves_out_are_the_neighbours() -> None:
    pts = points(joined())
    got = kt.lost_points(pts, PIN, box_m(40), NO_SHIFT, on_record(), Settings())
    assert got is not None
    east = got["seen"].east[got["lost"]]
    assert east.size == got["summary"]["points_lost"] > 100
    assert east.min() > 8.0  # every point left out lies past this house's east wall
    assert got["summary"]["cells_lost_m2"] == pytest.approx(374.0 - 187.0 - 2 * 11.0, abs=12.0)
    assert got["first"].roof_plan_m2 == 374.0 and got["kept"].kept_to_footprint
    assert got["summary"]["lost_height_m"]["median"] > 2.0
    assert kt.lost_points(pts, PIN, box_m(40), NO_SHIFT, None, Settings()) is None


def test_the_products_checks_on_a_draft_say_whether_it_was_kept() -> None:
    pts = points(joined())
    args = (pts, PIN, box_lonlat(), NO_SHIFT, on_record(), Settings(), "squared")
    kept = kt.checks(*args, "larger")  # type: ignore[arg-type]
    plain = kt.checks(*args, "off")  # type: ignore[arg-type]
    by_grid = kt.checks(*args, "larger", "grid")  # type: ignore[arg-type]
    assert by_grid["kept_to_footprint"]["by"] == "grid" and "by" not in kept["kept_to_footprint"]
    assert by_grid["rows"] == kept["rows"]  # two roofs joined are over the line by either area
    assert kept["kept_to_footprint"]["why"] == "larger" and plain["kept_to_footprint"] is None
    assert kept["size_agrees"] is True and plain["size_agrees"] is False
    assert plain["size_ratio"] > float(md.SIZE_AGREES[1]) > kept["size_ratio"]
    assert kept["rows"]["roof"]["says_kept"] and kept["rows"]["roof"]["quantity"] > 0
    assert "roof" not in plain["rows"] and "roof" in plain["skipped"]
    assert isinstance(kept["shape_flagged"], list) and kept["shape_measures"] is not None
    assert Decimal(str(kept["size_ratio"])) > 0


def test_the_picture_is_drawn_from_the_points(tmp_path: Path) -> None:
    from PIL import Image

    pts = points(joined())
    got = kt.lost_points(pts, PIN, box_m(40), NO_SHIFT, on_record(), Settings())
    assert got is not None
    grid = shell.derive(pts, LON, LAT, box_m(40), **dsc.product_how(Settings(), "grid"))
    h = dsc.House("t1", {"pin": [LON, LAT], "lidar": {"structure": on_record()}}, None)
    path = kt.picture(h, got, grid, tmp_path)
    assert path == tmp_path / "pictures" / "t1.png"
    img = Image.open(path).convert("RGB")
    colours = {c for _, c in img.getcolors(maxcolors=1 << 20) or []}
    # The footprint, both outlines and the points left out are all drawn.
    assert {(255, 255, 0), (0, 255, 255), (255, 0, 255), (255, 40, 40)} <= colours
    # The kept outline is the only white above the scale bar and the words under the picture.
    above = np.asarray(img)[: img.height - 110 - 30]
    assert int((above == 255).all(axis=2).sum()) > 200


# ------------------------------------------------------------------ the report and repeats


def test_the_report_names_the_houses_and_the_verdict() -> None:
    houses = {
        "a": made((100.0, 110.0), (104.0, 110.0)),
        "d": made((148.0, 150.0), (160.0, 150.0), fired=("outline / squared",)),
    }
    population = kt.population_summary(houses, {"d": "fits"})
    c = [{"trigger": t, "houses": 3, "kept": 1, **table(15.0)} for t in kt.TRIGGERS]
    verdicts = [kt.adopt(t, population, c, c) for t in (kt.GRID, kt.CELLS)]
    doc: dict[str, Any] = {
        "population": population,
        "sets": {"fairfax": c, "habs": c},
        "verdicts": verdicts,
        "picked": kt.pick(verdicts),
    }
    text = kt.report_markdown(doc)
    assert doc["picked"] == kt.GRID
    assert "| d | 0.865 |" in text and "picked: grid ring" in text
    assert "The cells' roof area differs by more than 1 %: d;" in text
    assert "## fairfax, under the squared outline" in text and "- grid ring: passes" in text


def test_two_runs_are_the_same_but_for_their_seconds(tmp_path: Path) -> None:
    a = {"x": [{"seconds": 1.0, "v": 2}], "seconds": 3}
    assert kt.same_run(a, {"x": [{"seconds": 9.0, "v": 2}], "seconds": 4})
    assert not kt.same_run(a, {"x": [{"seconds": 1.0, "v": 3}], "seconds": 3})
    for name, doc in (("r1", a), ("r2", a), ("r3", {"x": []})):
        (tmp_path / name).mkdir()
        (tmp_path / name / "population.json").write_text(json.dumps(doc))
    assert kt.main(["compare", str(tmp_path / "r1"), str(tmp_path / "r2")]) == 0
    assert kt.main(["compare", str(tmp_path / "r1"), str(tmp_path / "r3")]) == 1
    assert kt.main(["compare", str(tmp_path / "r1")]) == 2
    assert kt.main(["population"]) == 2  # no --out


def test_the_report_stage_keeps_its_tables_beside_the_run_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BASIS_EVAL_DATA_DIR", raising=False)  # no verification-tree link
    houses = {"a": made((100.0, 110.0), (104.0, 110.0))}
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "population.json").write_text(
        json.dumps({"summary": kt.population_summary(houses), "houses": houses})
    )
    out = tmp_path / "report"
    assert kt.main(["report", "--population", str(tmp_path / "p"), "--out", str(out)]) == 0
    tables = (out / kt.TABLES).read_text(encoding="utf-8")
    assert tables.startswith("# The keep step's trigger under the grid and the squared outline")
    # The run record's own report is another file, and neither overwrites the other.
    assert kt.TABLES != "report.md" and (out / "report.md").read_text() != tables
    assert json.loads((out / "report.json").read_text())["rule_sha256"] == kt.rule_hash()
