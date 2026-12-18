"""The side-ground harness (:mod:`evals.side_ground`, EVAL_REPORT 200): each side's ground
under the grid and the squared roof outline, every reading and rule, against a wall measured
another way. Synthetic clouds whose ground is known; no network."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.geo import facade as fc
from basis.geo import lidar, shell
from evals import side_eaves as se
from evals import side_ground as sg

from ..geo.test_parcels_and_lidar import LAT, LON, box_m
from ..geo.test_shell import points, stack
from ..geo.test_side_grades import falling_east, house_on, level
from .test_lidar_coverage import box_lonlat

NAMED = [("north", 0.0), ("east", 90.0), ("south", 180.0), ("west", 270.0)]
TODAY = sg.label(sg.TODAY)
ALWAYS = sg.label((sg.STRIP, sg.ALWAYS))


def derived(cols: list[np.ndarray]) -> tuple[shell.ShellPoints, shell.Shell]:
    pts = points(cols)
    return pts, shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)


def grounds(cols: list[np.ndarray]) -> dict[str, dict[str, tuple[float | None, int]]]:
    pts, s = derived(cols)
    return sg.side_grounds(pts, LON, LAT, s, NAMED)


def bed_east(e: np.ndarray, n: np.ndarray) -> np.ndarray:
    """Level ground with a bed raised 0.6 m along the east wall, 2.5 m deep."""
    return np.where((e >= 8.5) & (e <= 11.0) & (np.abs(n) <= 5.5), 100.6, 100.0)


# ------------------------------------------------------------------ the rules


def test_a_line_gives_a_side_its_own_height_only_at_or_past_it() -> None:
    assert sg.RULES[0] == sg.BUILDING and sg.line(0.5) in sg.RULES and sg.ALWAYS in sg.RULES
    for at in sg.LINES_M:
        rule = sg.line(at)
        assert sg.rule_height(rule, 3.0, at - 0.01) == 3.0
        assert sg.rule_height(rule, 3.0, -(at - 0.01)) == 3.0
        assert sg.rule_height(rule, 3.0, at) == pytest.approx(3.0 - at)  # higher ground: shorter
        assert sg.rule_height(rule, 3.0, -at - 0.2) == pytest.approx(3.2 + at)  # lower: taller
        assert sg.rule_height(rule, 3.0, None) == 3.0
    assert sg.line_of(sg.line(0.4)) == 0.4 and sg.line_of(sg.ALWAYS) is None
    assert sg.line_of(sg.ACROSS) is None and sg.line_of(sg.ramp(0.25, 0.5)) is None


def test_todays_line_is_the_products_own_rule() -> None:
    assert sg.TODAY == (sg.STRIP, sg.line(fc.SIDE_GRADE_MIN_M)) and fc.SIDE_GRADE_MIN_M == 0.5
    for grade in (None, 0.0, 0.49, -0.49, 0.5, -0.5, 1.3, -2.0):
        assert sg.rule_height(sg.TODAY[1], 4.0, grade) == fc.side_height_m(4.0, grade)


def test_the_setup_that_passed_is_the_products_ramp_rule_and_strip() -> None:
    # EVAL_REPORT 200's pick, built behind GEO_SHELL_SIDE_GRADE_RULE=ramp (off by default).
    assert sg.PICKED == (sg.STRIP_3, sg.ramp(*fc.SIDE_GRADE_RAMP_M))
    assert fc.SIDE_GRADE_RAMP_M == (0.25, 0.5) and shell.SIDE_GRADE_RAMP_STRIP_M == (0.5, 3.0)
    for grade in (None, 0.0, 0.2, 0.25, -0.3, 0.375, -0.49, 0.5, -0.63, 1.7):
        assert sg.rule_height(sg.PICKED[1], 4.0, grade) == fc.side_height_m(4.0, grade, "ramp")
    pts, s = derived(house_on(falling_east))
    got = sg.side_grounds(pts, LON, LAT, s, NAMED)[sg.STRIP_3]
    own = shell.side_grades(pts, LON, LAT, s, NAMED, strip_m=shell.SIDE_GRADE_RAMP_STRIP_M)
    assert got == {g.side: (g.grade_m, g.points) for g in own}
    assert sg.label(sg.PICKED) in {sg.label(x) for x in sg.setups()}


def test_the_building_keeps_one_height_and_always_takes_every_sides_ground() -> None:
    assert sg.rule_height(sg.BUILDING, 3.0, -2.0) == 3.0
    assert sg.rule_height(sg.ALWAYS, 3.0, -0.05) == pytest.approx(3.05)
    assert sg.rule_height(sg.ALWAYS, 3.0, 0.3) == pytest.approx(2.7)
    assert sg.rule_height(sg.ALWAYS, 3.0, None) == 3.0
    with pytest.raises(ValueError, match="unknown rule"):
        sg.rule_height("line 9 m", 3.0, 1.0)


def test_a_ramp_takes_a_share_of_the_ground_between_its_two_figures() -> None:
    rule = sg.ramp(0.25, 0.5)
    assert rule in sg.RULES
    assert sg.rule_height(rule, 3.0, 0.25) == 3.0 and sg.rule_height(rule, 3.0, -0.1) == 3.0
    assert sg.rule_height(rule, 3.0, -0.5) == pytest.approx(3.5)
    assert sg.rule_height(rule, 3.0, -1.0) == pytest.approx(4.0)
    # Half way up the ramp: half of the 0.375 m is taken.
    assert sg.rule_height(rule, 3.0, -0.375) == pytest.approx(3.0 + 0.5 * 0.375)
    assert sg.rule_height(rule, 3.0, 0.375) == pytest.approx(3.0 - 0.5 * 0.375)
    # No jump anywhere: a centimetre of ground moves the wall by centimetres.
    steps = [sg.rule_height(rule, 3.0, -g) for g in np.arange(0.0, 1.0, 0.01)]
    assert max(abs(b - a) for a, b in zip(steps, steps[1:], strict=False)) < 0.03
    jump = [sg.rule_height(sg.line(0.5), 3.0, -g) for g in (0.49, 0.5)]
    assert jump[1] - jump[0] == pytest.approx(0.5)
    wide = sg.ramp(0.3, 0.6)
    assert sg.rule_height(wide, 3.0, -0.45) == pytest.approx(3.0 + 0.5 * 0.45)
    assert sg.rule_height(wide, 3.0, -1.0) == pytest.approx(4.0)  # past the ramp: all of it
    assert sg.rule_height(wide, 3.0, 0.2) == 3.0  # short of it: none


def test_across_takes_a_side_under_the_line_only_on_a_lot_that_slopes_through() -> None:
    r = sg.ACROSS
    assert sg.rule_height(r, 3.0, -0.6, None) == pytest.approx(3.6)  # past today's line
    # 0.4 m low with the far side 0.4 m high: 0.8 m across the building.
    assert sg.rule_height(r, 3.0, -0.4, 0.4) == pytest.approx(3.4)
    assert sg.rule_height(r, 3.0, 0.4, -0.4) == pytest.approx(2.6)
    assert sg.rule_height(r, 3.0, -0.4, 0.3) == 3.0  # 0.7 m apart: not enough
    assert sg.rule_height(r, 3.0, -0.4, -0.4) == 3.0  # both low: a bump, not a slope
    assert sg.rule_height(r, 3.0, -0.3, -1.1) == 3.0  # 0.8 m apart, both low: no slope through
    assert sg.rule_height(r, 3.0, -0.2, 0.9) == 3.0  # this side under 0.25 m
    assert sg.rule_height(r, 3.0, -0.4, None) == 3.0  # no ground read across
    assert sg.rule_height(r, 3.0, None, 0.9) == 3.0


def test_the_setups_are_every_reading_under_every_rule_and_the_building_once() -> None:
    got = sg.setups()
    assert got[0] == (sg.STRIP, sg.BUILDING) and sg.label(got[0]) == sg.BUILDING
    assert [s for s in got if s[1] == sg.BUILDING] == [got[0]]
    assert len(got) == 1 + len(sg.READINGS) * (len(sg.RULES) - 1)
    assert sg.TODAY in got and TODAY == "strip, line 0.5 m"
    assert len({sg.label(s) for s in got}) == len(got)
    assert sg.opposite(NAMED, "north") == "south" and sg.opposite(NAMED, "east") == "west"
    turned = [("north", 20.0), ("east", 110.0), ("south", 200.0), ("west", 290.0)]
    assert sg.opposite(turned, "west") == "east"
    assert sg.opposite([("north", 0.0), ("east", 90.0)], "north") is None  # nothing across
    assert sg.opposite(NAMED, "up") is None and sg.opposite([("north", 0.0)], "north") is None


# ------------------------------------------------------------------ the readings


def test_on_level_ground_every_reading_is_the_buildings_ground() -> None:
    got = grounds(house_on(level))
    assert list(got) == list(sg.READINGS)
    for reading, sides in got.items():
        assert set(sides) == {"north", "east", "south", "west"}
        for grade, count in sides.values():
            assert grade == pytest.approx(0.0, abs=0.03), reading
            assert count >= 30


def test_on_a_slope_each_reading_reads_the_fall_where_it_looks() -> None:
    got = grounds(house_on(falling_east))  # 1 in 5; the roof outline is 8.5 m from the centre
    # Today's strip is 0.5 to 2 m out: its middle is 9.75 m from the centre.
    assert got[sg.STRIP]["east"][0] == pytest.approx(-0.2 * 9.75, abs=0.15)
    assert got[sg.STRIP_3]["east"][0] == pytest.approx(-0.2 * 10.25, abs=0.15)
    assert got[sg.STRIP_5]["east"][0] == pytest.approx(-0.2 * 11.25, abs=0.15)
    assert got[sg.BOX]["east"][0] == pytest.approx(-0.2 * 9.75, abs=0.15)
    # The plane is read 1.25 m beyond the outline's reach: the same spot as today's strip.
    assert got[sg.PLANE]["east"][0] == pytest.approx(-0.2 * 9.75, abs=0.05)
    assert got[sg.PLANE]["west"][0] == pytest.approx(+0.2 * 9.75, abs=0.05)
    for reading in sg.READINGS:
        assert got[reading]["west"][0] == pytest.approx(-(got[reading]["east"][0] or 0), abs=0.2)
        assert got[reading]["north"][0] == pytest.approx(0.0, abs=0.25)
    assert got[sg.PLANE]["north"][0] == pytest.approx(0.0, abs=0.03)
    assert got[sg.STRIP]["east"][1] < got[sg.STRIP_3]["east"][1] < got[sg.STRIP_5]["east"][1]


def test_todays_reading_is_the_products_function_untouched() -> None:
    pts, s = derived(house_on(falling_east))
    product = {g.side: (g.grade_m, g.points) for g in shell.side_grades(pts, LON, LAT, s, NAMED)}
    assert sg.side_grounds(pts, LON, LAT, s, NAMED)[sg.STRIP] == product
    wide = shell.side_grades(pts, LON, LAT, s, NAMED, strip_m=(0.5, 3.0))
    assert sg.side_grounds(pts, LON, LAT, s, NAMED)[sg.STRIP_3] == {
        g.side: (g.grade_m, g.points) for g in wide
    }


def test_a_bed_beside_one_wall_moves_the_strip_and_not_the_plane() -> None:
    got = grounds(house_on(bed_east))
    assert got[sg.STRIP]["east"][0] == pytest.approx(0.6, abs=0.05)  # over today's line
    assert got[sg.BOX]["east"][0] == pytest.approx(0.6, abs=0.05)
    # The lot is level and the bed's returns are trimmed from the refit (untrimmed: 0.10 m).
    assert got[sg.PLANE]["east"][0] == pytest.approx(0.0, abs=0.03)
    assert got[sg.STRIP]["west"][0] == pytest.approx(0.0, abs=0.03)


def test_the_box_strip_reads_beyond_the_outlines_reach_not_inside_a_notch() -> None:
    # The roof rectangle with a notch 9 m wide cut 4 m into its east side, and sunken ground
    # in it: most of the ground in front of an east-facing edge is the notch's floor.
    rng = np.random.default_rng(5)
    e, n = rng.uniform(4.5, 8.5, 600), rng.uniform(-4.5, 4.5, 600)
    ones = np.ones(e.size, dtype=np.int64)
    sunk = [e, n, np.full(e.size, 99.0), ones * lidar.GROUND, ones, ones]
    pts, s = derived(stack(house_on(level), sunk))
    ring = (
        (-8.5, -5.5), (8.5, -5.5), (8.5, -4.5), (4.5, -4.5), (4.5, 4.5), (8.5, 4.5),
        (8.5, 5.5), (-8.5, 5.5),
    )  # fmt: skip
    notched = replace(s, roof_outline_m=ring)
    strip = shell.side_grades(pts, LON, LAT, notched, NAMED)
    east = next(g for g in strip if g.side == "east")
    assert east.grade_m is not None and east.grade_m < -0.5  # the notch's floor is read
    box = sg.box_grades(pts, LON, LAT, notched, NAMED)
    assert box["east"][0] == pytest.approx(0.0, abs=0.03)
    # The box strip is no wider than the outline across the side, and 0.5 to 2 m beyond it.
    whole = sg.box_grades(pts, LON, LAT, s, NAMED)
    density = 25600 / 6400.0
    ends = whole["east"][1] + whole["west"][1]
    long_sides = whole["north"][1] + whole["south"][1]
    assert ends == pytest.approx(2 * 1.5 * 11.0 * density, rel=0.25)
    assert long_sides == pytest.approx(2 * 1.5 * 17.0 * density, rel=0.25)
    assert long_sides > ends
    far = sg.box_grades(pts, LON, LAT, s, NAMED, strip_m=(0.5, 5.0))
    assert far["east"][1] > 2 * whole["east"][1]
    # Along a bearing the outline is not square to, the strip is still its whole width: the
    # rectangle about a 17 x 11 m roof turned 45 degrees is 19.8 m across.
    turned = sg.box_grades(pts, LON, LAT, s, [("north-east", 45.0)])["north-east"]
    assert turned[1] == pytest.approx(1.5 * 19.8 * density, rel=0.25)
    assert turned[0] == pytest.approx(0.0, abs=0.03)


def test_too_few_ground_returns_read_nothing() -> None:
    def near_house(e: np.ndarray, n: np.ndarray) -> np.ndarray:
        return (np.abs(e) <= 14.5) & (np.abs(n) <= 11.5)  # no ground within 6 m of the roof

    pts, s = derived(house_on(level, drop=near_house))
    assert s.ground_elevation_m is not None
    assert all(v == (None, 0) for v in sg.plane_grades(pts, LON, LAT, s, NAMED).values())
    assert all(v[0] is None for v in sg.box_grades(pts, LON, LAT, s, NAMED).values())
    bare = replace(s, ground_elevation_m=None)
    assert sg.plane_grades(pts, LON, LAT, bare, NAMED) == dict.fromkeys(NAMED_NAMES, (None, 0))
    assert sg.box_grades(pts, LON, LAT, bare, NAMED) == dict.fromkeys(NAMED_NAMES, (None, 0))
    assert sg.PLANE_MIN_POINTS == 30 and sg.PLANE_RING_M == (0.5, 5.0)
    assert shell.SIDE_GRADE_MIN_POINTS == 5


NAMED_NAMES = [name for name, _ in NAMED]


def test_the_plane_is_read_in_the_shells_frame_whatever_the_datum_shift() -> None:
    cols = house_on(falling_east)
    pts = points(cols)
    plain = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    moved = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5, shift_m=(1.0, -0.5))
    a = sg.plane_grades(pts, LON, LAT, plain, NAMED)
    b = sg.plane_grades(pts, LON, LAT, moved, NAMED)
    c = sg.box_grades(pts, LON, LAT, moved, NAMED)
    # The outline moves with the shift and the points with it: the same ground beside it.
    assert b["east"][0] == pytest.approx(a["east"][0] or 0, abs=0.03)
    assert c["east"][0] == pytest.approx(-0.2 * 9.75, abs=0.15)


# ------------------------------------------------------------------ one house


def read(cols: list[np.ndarray]) -> dict[str, Any]:
    return sg.read_house(
        points(cols), (LON, LAT), box_lonlat(40.0), lidar.NO_SHIFT, None, Settings()
    )


def test_a_house_is_read_under_both_outlines_from_the_same_points() -> None:
    h = read(house_on(falling_east))
    assert list(h) == ["grid", "squared"]
    assert h["grid"]["outline"] == "grid" and h["squared"]["outline"] == "squared"
    for outline in sg.OUTLINES:
        got = h[outline]
        assert got["code"] is None and not got.get("refused")
        assert [s["side"] for s in got["sides"]] == ["north", "east", "south", "west"]
        east = next(s for s in got["sides"] if s["side"] == "east")
        assert east["opposite"] == "west" and set(east["grade_m"]) == set(sg.READINGS)
        assert set(east["heights_m"]) == {sg.label(s) for s in sg.setups()}
        eave = got["eave_main_m"]
        assert east["heights_m"][sg.BUILDING] == eave
        assert east["grade_m"][sg.STRIP] == pytest.approx(-1.95, abs=0.2)
        assert east["heights_m"][TODAY] == pytest.approx(eave + 1.95, abs=0.2)
        assert east["heights_m"][TODAY] == fc.side_height_m(eave, east["grade_m"][sg.STRIP])
        north = next(s for s in got["sides"] if s["side"] == "north")
        assert north["heights_m"][TODAY] == eave  # along the slope: the building's
        assert north["heights_m"][ALWAYS] == eave - north["grade_m"][sg.STRIP]
        assert set(got["seconds"]) == {"today", "all_readings"}
    # A lot falling 0.04 m a metre: both ends under today's line, 0.8 m apart across the house.
    for got in read(house_on(lambda e, n: 100.0 - 0.04 * e)).values():
        east = next(s for s in got["sides"] if s["side"] == "east")
        low = east["grade_m"][sg.STRIP]
        assert low == pytest.approx(-0.4, abs=0.03)
        assert east["heights_m"][TODAY] == got["eave_main_m"]
        assert east["heights_m"][sg.label((sg.STRIP, sg.ACROSS))] == got["eave_main_m"] - low
    empty = read(_only_ground())
    assert empty["grid"]["refused"] is True and "sides" not in empty["squared"]


def _only_ground() -> list[np.ndarray]:
    rng = np.random.default_rng(9)
    e, n = rng.uniform(-40, 40, 4000), rng.uniform(-40, 40, 4000)
    ones = np.ones(e.size, dtype=np.int64)
    return [e, n, np.full(e.size, 100.0), ones * lidar.GROUND, ones, ones]


# ------------------------------------------------------------------ the truth walls


def wall(house: str, part: str = "main", side: str | None = "north", **kw: Any) -> se.Wall:
    return se.Wall(
        f"{house}-{side or 'street'}-{part}", house, side, part, kw.get("truth", 3.0), "drawn",
        kw.get("facing"),
    )  # fmt: skip


def test_the_split_deals_the_two_sloped_houses_apart_and_then_the_rest() -> None:
    walls = [wall(h) for h in ("h002", "c", "a", "h001", "d", "b")]
    got = sg.half(walls)
    assert got == {
        "h001": "dev", "h002": "heldout", "a": "dev", "b": "heldout", "c": "dev", "d": "heldout",
    }  # fmt: skip
    assert sg.half(list(reversed(walls))) == got
    assert sg.half([wall("b"), wall("a")]) == {"a": "dev", "b": "heldout"}
    # The sloped houses are dealt first, whatever the count of the others.
    odd = sg.half([wall(h) for h in ("a", "b", "c", "h001", "h002")])
    assert (odd["h001"], odd["h002"], odd["c"]) == ("dev", "heldout", "dev")
    assert sg.SLOPED == ("h001", "h002")


def test_only_main_walls_are_scored(monkeypatch: pytest.MonkeyPatch) -> None:
    given = [wall("a"), wall("a", "lower", "east"), wall("b", "gable", "west"),
             wall("c", side=None, facing=90.0)]  # fmt: skip
    monkeypatch.setattr(se, "truth_walls", lambda run=None: given)
    assert [w.id for w in sg.main_walls()] == ["a-north-main", "c-street-main"]
    real = se.drawn_walls()
    assert {w.part for w in real} >= {"main", "lower"}


def outline(eave: float = 3.0, **sides: dict[str, float | None]) -> dict[str, Any]:
    """A read outline whose sides hold the grounds given: ``{reading: grade}``; a reading not
    given reads level."""
    at = dict(NAMED)
    names = list(sides)
    rows = []
    for name, given in sides.items():
        grade = {r: given.get(r, 0.0) for r in sg.READINGS}
        across = sg.opposite([(n, at[n]) for n in names], name)
        heights = {}
        for reading, rule in sg.setups():
            other = None if across is None else sides[across].get(reading, 0.0)
            heights[sg.label((reading, rule))] = sg.rule_height(rule, eave, grade[reading], other)
        rows.append(
            {
                "side": name, "azimuth_deg": at[name], "width_m": 10.0, "opposite": across,
                "grade_m": grade, "points": dict.fromkeys(sg.READINGS, 50), "heights_m": heights,
            }
        )  # fmt: skip
    return {
        "code": None, "eave_main_m": eave, "ground_m": 100.0, "sides": rows,
        "seconds": {"today": 0.001, "all_readings": 0.01},
    }  # fmt: skip


def house(grid: dict[str, Any], squared: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"grid": grid, "squared": grid if squared is None else squared}


def test_a_wall_is_scored_on_its_side_under_both_outlines() -> None:
    h = house(
        outline(east={sg.STRIP: -0.63, sg.STRIP_3: -0.67}, west={sg.STRIP: 0.57}),
        outline(3.1, east={sg.STRIP: -0.46, sg.STRIP_3: -0.55}, west={sg.STRIP: 0.17}),
    )
    row = sg.wall_row(wall("h001", side="east", truth=3.6), h)
    assert row is not None and row["sloped"] is True and row["truth_m"] == 3.6
    assert row["grid"]["grade_m"][sg.STRIP] == -0.63
    assert row["grid"]["pct"][TODAY] == pytest.approx(100 * (3.63 - 3.6) / 3.6)
    assert row["grid"]["pct"][sg.BUILDING] == pytest.approx(100 * (3.0 - 3.6) / 3.6)
    # Under the squared outline the side reads short of the line: the building's height.
    assert row["squared"]["pct"][TODAY] == pytest.approx(100 * (3.1 - 3.6) / 3.6)
    assert row["squared"]["pct"][sg.label((sg.STRIP_3, sg.line(0.5)))] == pytest.approx(
        100 * (3.65 - 3.6) / 3.6
    )
    assert row["squared"]["pct"][ALWAYS] == pytest.approx(100 * (3.56 - 3.6) / 3.6)
    level_row = sg.wall_row(wall("a", side="west", truth=3.0), h)
    assert level_row is not None and level_row["sloped"] is False
    assert sg.wall_row(wall("a", side="north"), h) is None  # no such side
    refused = {"grid": h["grid"], "squared": {"refused": True, "code": "x"}}
    assert sg.wall_row(wall("a", side="east"), refused) is None


def test_a_street_wall_takes_the_side_it_faces_and_is_dropped_under_a_drawn_lower_eave() -> None:
    h = house(outline(east={sg.STRIP: -0.7}, north={}))
    seen = wall("h", side=None, facing=100.0, truth=3.7)
    row = sg.wall_row(seen, h)
    assert row is not None and row["grid"]["side"] == "east"
    assert row["grid"]["pct"][TODAY] == pytest.approx(0.0)
    drawn = [wall("h", "lower", "east")]
    assert sg.wall_row(seen, h, drawn) is None
    assert sg.wall_row(seen, h, [wall("h", "lower", "north")]) is not None
    rows = sg.scored_walls([seen, wall("z")], {"h": h})
    assert [r["wall"] for r in rows] == [seen.id]


def rows_of(*given: tuple[str, bool, float, float, float]) -> list[dict[str, Any]]:
    """Rows of (wall, sloped, the side's ground under every reading, today's %, every other
    setup's %), the same under both outlines."""
    out = []
    for name, sloped, grade, today, other in given:
        pct = {sg.label(s): (today if s == sg.TODAY else other) for s in sg.setups()}
        per = {"pct": pct, "grade_m": dict.fromkeys(sg.READINGS, grade)}
        row = {"wall": name, "sloped": sloped, "truth_m": 3.0, "grid": per, "squared": per}
        out.append(row)
    return out


def test_the_tables_keep_the_sign_and_split_the_sloped_walls() -> None:
    rows = rows_of(("a", False, 0.1, 4.0, -2.0), ("b", False, 0.2, -8.0, 12.0),
                   ("h001", True, -0.6, -19.0, -3.0))  # fmt: skip
    got = sg.tables(rows)
    assert set(got) == set(sg.OUTLINES) and set(got["squared"]) == {"all", "level", "sloped"}
    lvl = {t["setup"]: t for t in got["squared"]["level"]}
    assert lvl[TODAY]["walls"] == 2 and lvl[TODAY]["mean_abs_pct"] == pytest.approx(6.0)
    assert lvl[TODAY]["mean_pct"] == pytest.approx(-2.0)
    assert (lvl[TODAY]["worst_pct"], lvl[TODAY]["worst_wall"]) == (-8.0, "b")
    assert (lvl[TODAY]["within_5"], lvl[TODAY]["within_10"]) == (1, 2)
    assert (lvl[ALWAYS]["within_5"], lvl[ALWAYS]["within_10"]) == (1, 1)
    slope = {t["setup"]: t for t in got["grid"]["sloped"]}
    assert slope[TODAY]["walls"] == 1 and slope[TODAY]["worst_pct"] == -19.0
    assert sg.table([], "grid") == []
    text = sg.walls_markdown({"half": "dev", "rows": rows, "tables": got})
    assert "| h001 | " in text and "## squared outline, sloped walls (1)" in text


# ------------------------------------------------------------------ the population


def test_the_population_counts_the_sides_the_outline_moves_across_the_line() -> None:
    flips = house(
        outline(east={sg.STRIP: -0.63}, west={sg.STRIP: 0.57}, north={sg.STRIP: 0.45}),
        outline(3.1, east={sg.STRIP: -0.46}, west={sg.STRIP: 0.17}, north={sg.STRIP: 0.52}),
    )
    steady = house(outline(east={sg.STRIP: -1.2}, west={sg.STRIP: 1.1}))
    flat = house(outline(east={sg.STRIP: 0.1}, west={sg.STRIP: -0.2}),
                 outline(east={sg.STRIP: 0.12}, west={sg.STRIP: -0.24}))  # fmt: skip
    gone = {"grid": outline(east={}), "squared": {"refused": True, "code": "x"}}
    got = sg.population_summary({"a": flips, "b": steady, "c": flat, "d": gone})
    assert (got["houses"], got["drafted_both"], got["sides"]) == (4, 3, 7)
    ln = got["line"]
    assert (ln["over_grid"], ln["over_squared"], ln["over_both"]) == (4, 3, 2)
    assert ln["grid_only"] == ["a-east", "a-west"] and ln["squared_only"] == ["a-north"]
    assert [f["side"] for f in ln["flips"]] == ["a-east", "a-west", "a-north"]
    assert (ln["flips"][0]["grid_m"], ln["flips"][0]["squared_m"]) == (-0.63, -0.46)
    assert ln["flips"][0]["turned_deg"] == 0.0 and ln["flips"][0]["area_change_pct"] is None
    # The outline itself: a fifth less roof and the side's bearing turned 15 degrees.
    turned = house(outline(east={sg.STRIP: -0.63}), outline(east={sg.STRIP: -0.46}))
    turned["grid"]["roof_area_m2"], turned["squared"]["roof_area_m2"] = 200.0, 160.0
    turned["squared"]["sides"][0]["azimuth_deg"] = 75.0
    (flip,) = sg.population_summary({"a": turned})["line"]["flips"]
    assert flip["area_change_pct"] == pytest.approx(-20.0) and flip["turned_deg"] == 15.0
    assert got["bands"]["grid"]["0.4 to 0.5"] == 1 and got["bands"]["squared"]["0.4 to 0.5"] == 1
    assert got["bands"]["squared"]["0.5 to 0.6"] == 1 and got["bands"]["grid"]["sides"] == 7
    apart = got["apart_m"][sg.STRIP]
    assert apart["sides"] == 7 and apart["max"] == pytest.approx(0.40)
    assert (apart["over_0_1"], apart["over_0_25"]) == (2, 1)
    assert got["apart_m"][sg.PLANE]["max"] == 0.0
    assert got["level_houses"] == 1  # only c: every side under 0.25 m under both outlines
    setups = {p["setup"]: p for p in got["setups"]}
    # Today's line: the three sides that cross it move by their whole ground; the rest do not.
    assert setups[TODAY]["outline_moves"] == 3
    assert setups[sg.BUILDING]["outline_moves"] == 0 and setups[sg.BUILDING]["sides_own"] == 0
    # Every side its own: a side moves only as far as its ground does (0.17 and 0.40 m here).
    assert setups[ALWAYS]["outline_moves"] == 2
    assert setups[TODAY]["sides_own"] == 3 and setups[TODAY]["houses_own"] == 2
    assert setups[ALWAYS]["sides_own"] == 7 and setups[ALWAYS]["against_today"] == 4
    assert setups[TODAY]["against_today"] == 0 and setups[TODAY]["against_today_m"]["max"] is None
    # Unlike today's under the squared outline: 0.46, 0.17, 0.12 and 0.24 m.
    assert setups[ALWAYS]["against_today_m"]["max"] == pytest.approx(0.46)
    assert setups[ALWAYS]["against_today_m"]["median"] == pytest.approx(0.205)
    assert setups[ALWAYS]["level_largest_m"] == pytest.approx(0.24)
    assert setups[TODAY]["level_largest_m"] == 0.0
    assert (setups[TODAY]["level_sides"], setups[TODAY]["level_moved"]) == (2, 0)
    assert setups[ALWAYS]["level_moved"] == 1 and setups[ALWAYS]["level_moved_pct"] == 50.0
    assert got["seconds_per_house"] == {"today": 0.001, "all_readings": 0.01}
    assert got["eave_apart_m"]["max"] == pytest.approx(0.1)
    text = sg.population_markdown({"summary": got})
    assert "Grid only: 2; squared only: 1." in text and f"| {TODAY} | 3 | 2 |" in text
    assert "| a-east | -0.63 / -0.46 | - | 0.0 |" in text
    assert f"| {ALWAYS} | 7 | 3 | 0.46 | 2 (28.6 %) | 1 of 2 (0.24) | 4 | 0.21/0.46/0.46 |" in text


def test_a_level_house_is_level_under_both_outlines() -> None:
    one = house(outline(east={sg.STRIP: 0.1}), outline(east={sg.STRIP: 0.3}))
    other = house(outline(east={sg.STRIP: 0.3}), outline(east={sg.STRIP: 0.1}))
    flat = house(outline(east={sg.STRIP: 0.24}), outline(east={sg.STRIP: -0.24}))
    assert sg.population_summary({"a": one})["level_houses"] == 0
    assert sg.population_summary({"a": other})["level_houses"] == 0
    assert sg.population_summary({"a": one, "b": flat})["level_houses"] == 1


def test_a_moved_eave_is_not_counted_as_the_ground_moving() -> None:
    same_ground = house(outline(3.0, east={sg.STRIP: -0.7}), outline(4.0, east={sg.STRIP: -0.7}))
    got = sg.population_summary({"a": same_ground})
    setups = {p["setup"]: p for p in got["setups"]}
    assert setups[TODAY]["outline_moves"] == 0 and got["eave_apart_m"]["max"] == 1.0


# ------------------------------------------------------------------ the adopt rule


def population(today: int = 10, other: int = 5, **kw: Any) -> dict[str, Any]:
    return {
        "apart_m": {r: {"p90": kw.get("p90", 0.1)} for r in sg.READINGS},
        "seconds_per_house": {"today": 0.001, "all_readings": kw.get("seconds", 0.01)},
        "setups": [
            {
                "setup": sg.label(s),
                "outline_moves": today if s == sg.TODAY else other,
                "level_moved_pct": kw.get("level", 0.0),
            }
            for s in sg.setups()
        ],
    }


def verdicts(dev: Any, held: Any, pop: Any) -> dict[str, dict[str, Any]]:
    return {v["setup"]: v for v in sg.adopt(dev, held, pop)}


GOOD_DEV = (("h001", True, -0.9, -19.0, -3.0), ("a", False, 0.1, 2.0, 2.5))
GOOD_HELD = (("h002", True, -1.2, -3.0, -3.0), ("b", False, 0.2, 4.0, 4.5))


def test_the_adopt_rule_needs_every_line() -> None:
    dev, held = rows_of(*GOOD_DEV), rows_of(*GOOD_HELD)
    got = verdicts(dev, held, population())
    strip3 = sg.label((sg.STRIP_3, sg.line(0.5)))
    assert got[strip3]["passes"] is True and all(got[strip3]["checks"].values())
    assert got[TODAY]["passes"] is False  # today's is what the others are measured against
    assert got[TODAY]["checks"]["steadier"] is False
    assert got[strip3]["sloped_pct"] == {"h001": -3.0, "h002": -3.0}
    # A sloped wall left over 5 % short is not fixed.
    far = rows_of(("h002", True, -1.2, -3.0, -5.5), GOOD_HELD[1])
    assert verdicts(dev, far, population())[strip3]["checks"]["sloped"] is False
    # One sloped wall missing: nothing is shown for it, so nothing passes.
    one = verdicts(dev, rows_of(GOOD_HELD[1]), population())
    assert one[strip3]["checks"]["sloped"] is False and one[strip3]["passes"] is False
    # Another wall 3.5 points worse than under today's rule, in either half.
    bad_dev = rows_of(GOOD_DEV[0], ("a", False, 0.1, 2.0, 5.6))
    assert verdicts(bad_dev, held, population())[strip3]["checks"]["level"] is False
    ok_dev = rows_of(GOOD_DEV[0], ("a", False, 0.1, 2.0, 4.9))
    assert verdicts(ok_dev, held, population())[strip3]["checks"]["level"] is True
    # The held-out other walls a point and a half worse at the mean.
    worse = rows_of(GOOD_HELD[0], ("b", False, 0.2, 4.0, 5.6), ("c", False, 0.2, 4.0, 5.5))
    assert verdicts(dev, worse, population())[strip3]["checks"]["level"] is False
    # No held-out other wall: the level line cannot hold.
    assert verdicts(dev, rows_of(GOOD_HELD[0]), population())[strip3]["checks"]["level"] is False
    # Not steadier than today's between the outlines.
    assert verdicts(dev, held, population(10, 10))[strip3]["checks"]["steadier"] is False
    # Level houses moved, and the time.
    assert verdicts(dev, held, population(level=1.5))[strip3]["checks"]["level_houses"] is False
    assert verdicts(dev, held, population(level=1.0))[strip3]["checks"]["level_houses"] is True
    assert verdicts(dev, held, population(seconds=0.06))[strip3]["checks"]["seconds"] is False


def test_a_line_a_known_wall_only_just_clears_is_refused() -> None:
    held = rows_of(*GOOD_HELD)
    strip3 = sg.label((sg.STRIP_3, sg.line(0.5)))
    # h001's side reads 0.55 m: 0.05 m past the line, less than the outlines' 0.1 m.
    near = rows_of(("h001", True, -0.55, -19.0, -3.0), GOOD_DEV[1])
    got = verdicts(near, held, population())
    assert got[strip3]["checks"]["margin"] is False and got[strip3]["passes"] is False
    assert got[sg.label((sg.STRIP_3, sg.line(0.4)))]["checks"]["margin"] is True
    # A rule with no one line has no knife-edge to clear.
    assert got[sg.label((sg.STRIP_3, sg.ALWAYS))]["checks"]["margin"] is True
    assert got[sg.label((sg.STRIP_3, sg.ramp(0.25, 0.5)))]["checks"]["margin"] is True
    # Another wall's side just short of the line is the same knife-edge from the other side.
    close = rows_of(GOOD_DEV[0], ("a", False, 0.45, 2.0, 2.5))
    assert verdicts(close, held, population())[strip3]["checks"]["margin"] is False
    assert verdicts(close, held, population(p90=0.05))[strip3]["checks"]["margin"] is True
    # A sloped side with no ground read cannot clear anything.
    none = rows_of(GOOD_DEV[0], GOOD_DEV[1])
    none[0]["squared"] = {**none[0]["squared"], "grade_m": dict.fromkeys(sg.READINGS)}
    assert verdicts(none, held, population())[strip3]["checks"]["margin"] is False


def test_the_pick_is_the_passing_setup_nearest_todays() -> None:
    def v(reading: str, rule: str, passes: bool = True) -> dict[str, Any]:
        return {"setup": sg.label((reading, rule)), "reading": reading, "rule": rule,
                "passes": passes}  # fmt: skip

    assert sg.pick([]) is None and sg.pick([v(sg.STRIP, sg.ALWAYS, False)]) is None
    got = sg.pick(
        [v(sg.PLANE, sg.line(0.5)), v(sg.STRIP_3, sg.line(0.3)), v(sg.STRIP_3, sg.line(0.4)),
         v(sg.STRIP_3, sg.ALWAYS), v(sg.STRIP, sg.line(0.6), False)]
    )  # fmt: skip
    assert got == "strip 3 m, line 0.4 m"  # the nearer reading, then the highest line
    assert sg.pick([v(sg.STRIP, sg.ALWAYS), v(sg.STRIP_3, sg.line(0.5))]) == ALWAYS
    assert sg.pick([v(sg.STRIP, sg.ACROSS), v(sg.STRIP, sg.ALWAYS)]) == ALWAYS
    assert sg.pick([v(sg.STRIP, sg.ACROSS), v(sg.STRIP, sg.line(0.2))]) == "strip, line 0.2 m"


# ------------------------------------------------------------------ the stages


def test_two_runs_are_the_same_but_for_their_seconds() -> None:
    a = {"houses": {"h": {"grid": {"seconds": {"today": 1.0}, "eave_main_m": 6.0}}},
         "summary": {"seconds_per_house": {"today": 1.0}, "sides": 3}}  # fmt: skip
    b = json.loads(json.dumps(a))
    b["houses"]["h"]["grid"]["seconds"]["today"] = 9.0
    b["summary"]["seconds_per_house"]["today"] = 9.0
    assert sg.same_run(a, b)
    b["houses"]["h"]["grid"]["eave_main_m"] = 6.01
    assert not sg.same_run(a, b)
    c = json.loads(json.dumps(a))
    c["summary"]["sides"] = 4
    assert not sg.same_run(a, c)


@pytest.fixture
def stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The walls stage over four synthetic houses, two in each half, with no stored data."""
    walls = [
        wall("h001", side="east", truth=5.0),
        wall("h002", side="east", truth=5.0),
        wall("m1", side="north", truth=3.0),
        wall("m2", side="north", truth=3.0),
        wall("m2", "lower", "east", truth=2.0),
    ]
    read_houses: list[str] = []

    def houses_for(mine: Any, points_dir: Path, settings: Settings) -> dict[str, Any]:
        names = sorted({w.house for w in mine})
        read_houses.extend(names)
        return {n: read(house_on(falling_east if n.startswith("h") else level)) for n in names}

    monkeypatch.setattr(se, "truth_walls", lambda run=None: walls)
    monkeypatch.setattr(sg, "_houses_for", houses_for)
    monkeypatch.setattr(sg, "_read_for_test", read_houses, raising=False)
    return tmp_path


def test_the_development_half_is_scored_and_the_held_out_half_waits_for_a_freeze(
    stage: Path,
) -> None:
    root = stage / "v1"
    assert sg.main(["--root", str(root), "walls", "--half", "dev", "--out", str(root / "dev")]) == 0
    doc = json.loads((root / "dev" / "walls.json").read_text())
    assert [r["wall"] for r in doc["rows"]] == ["h001-east-main", "m1-north-main"]
    assert doc["halves"] == {"h001": "dev", "h002": "heldout", "m1": "dev", "m2": "heldout"}
    assert list(doc["houses"]) == ["h001", "m1"]
    assert sg._read_for_test == ["h001", "m1"]  # type: ignore[attr-defined]
    sloped = {t["setup"]: t for t in doc["tables"]["squared"]["sloped"]}
    assert sloped[sg.BUILDING]["mean_abs_pct"] > 30 and sloped[TODAY]["mean_abs_pct"] < 6
    assert "## grid outline, level walls (1)" in (root / "dev" / "walls.md").read_text()
    held = ["--root", str(root), "walls", "--half", "heldout", "--out", str(root / "held")]
    assert sg.main(held) == 2 and not (root / "held").exists()
    root.mkdir(exist_ok=True)
    (root / "frozen.json").write_text(json.dumps({"rule_sha256": "0" * 64}))
    assert sg.main(held) == 2  # a freeze made on another rule does not open it
    (root / "frozen.json").write_text(json.dumps({"rule_sha256": sg.rule_hash()}))
    assert sg.main(held) == 0
    rows = json.loads((root / "held" / "walls.json").read_text())["rows"]
    assert [r["wall"] for r in rows] == ["h002-east-main", "m2-north-main"]  # not the lower wall


def test_a_freeze_is_made_once_on_committed_code_with_the_rule_and_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {"status": " M evals/side_ground.py\n", "rev-parse": "abc123\n"}

    def git(cmd: list[str], **kw: Any) -> Any:
        return type("Done", (), {"stdout": answers[cmd[1]]})()

    monkeypatch.setattr(subprocess, "run", git)
    args = ["--root", str(tmp_path), "freeze"]
    assert sg.main(args) == 2 and not (tmp_path / "frozen.json").exists()  # uncommitted
    answers["status"] = ""
    assert sg.main(args) == 0
    frozen = json.loads((tmp_path / "frozen.json").read_text())
    assert frozen["commit"] == "abc123" and frozen["rule_sha256"] == sg.rule_hash()
    assert frozen["rule"] == json.loads(json.dumps(sg.RULE))
    assert sg.main(args) == 2  # already frozen
    monkeypatch.setitem(sg.RULE["adopt"], "sloped_within_pct", 6.0)
    assert sg.rule_hash() != frozen["rule_sha256"]  # the hash moves with any of its numbers


def test_the_report_applies_the_adopt_rule_to_the_three_runs(stage: Path) -> None:
    root = stage / "v1"
    root.mkdir()
    (root / "frozen.json").write_text(json.dumps({"rule_sha256": sg.rule_hash(), "commit": "abc"}))
    for half in sg.HALVES:
        args = ["--root", str(root), "walls", "--half", half, "--out", str(root / half)]
        assert sg.main(args) == 0
    (root / "pop").mkdir()
    pop = {"summary": population(today=10, other=5)}
    (root / "pop" / "population.json").write_text(json.dumps(pop))
    args = ["--root", str(root), "report", "--out", str(root / "report")]
    args += ["--dev", str(root / "dev"), "--heldout", str(root / "heldout")]
    args += ["--population", str(root / "pop")]
    assert sg.main(args) == 0
    doc = json.loads((root / "report" / "report.json").read_text())
    assert doc["frozen_commit"] == "abc" and len(doc["verdicts"]) == len(sg.setups())
    assert doc["tables"]["squared"]["all"][0]["walls"] == 4
    # Both sloped sides read 1.95 m low: every line is cleared, and the highest line passes.
    assert doc["picked"] == "strip, line 0.6 m"
    assert "Picked: strip, line 0.6 m." in (root / "report" / "report.md").read_text()
    # A changed rule refuses the report.
    (root / "frozen.json").write_text(json.dumps({"rule_sha256": "0" * 64, "commit": "abc"}))
    assert sg.main(args) == 2
    same = ["--root", str(root), "compare", str(root / "dev"), str(root / "dev")]
    assert sg.main(same) == 0
    assert sg.main(["--root", str(root), "compare", str(root / "dev"), str(root / "heldout")]) == 1
