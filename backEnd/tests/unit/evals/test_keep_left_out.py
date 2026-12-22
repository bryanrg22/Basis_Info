"""The left-out harness (:mod:`evals.keep_left_out`, EVAL_REPORT 202): whether a rule on what
the keep-to-footprint second read leaves out marks the kept reads that left out the building's
own roof. Synthetic clouds whose roofs are known; no network."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.geo import shell
from evals import draft_shape_check as dsc
from evals import keep_left_out as klo

from ..geo.test_parcels_and_lidar import LAT, LON, box_m
from ..geo.test_shell import points
from ..geo.test_shell_keep import alone, joined, on_record
from ..geo.test_shell_left_out import lean_to

PIN = (LON, LAT)
NO_SHIFT = (0.0, 0.0)


def reads(cols: Any, record: Any) -> klo.Reads | None:
    return klo.read_twice(points(cols), PIN, box_m(40), NO_SHIFT, record, Settings())


def left(**kw: Any) -> dict[str, Any]:
    """A :func:`basis.geo.shell.left_out` record: 40 of 400 points and 30 m2 of cells lost on
    planes, a metre below the kept roof, 4 m across."""
    base: dict[str, Any] = {
        "points_first": 400,
        "points_lost": 40,
        "plan_first_m2": 230.0,
        "plan_kept_m2": 200.0,
        "planes": [{"slope_deg": 20.0, "plan_m2": 60.0, "points": 100, "points_lost": 40}],
        "on_planes": 1.0,
        "height_lost_m": 3.0,
        "height_kept_m": 4.0,
        "long_m": 12.0,
        "short_m": 4.0,
        "beside": 0.3,
    }
    return {**base, **kw}


def row(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "set": "coverage",
        "split": "dev",
        "fires": True,
        "same_as_product": True,
        "ratio": 1.6,
        "kept": {"code": None},
        "left_out": left(),
        "truth": {"reading": "fits", "stored_kept": True},
    }
    return {**base, **kw}


# ------------------------------------------------------------------ the halves and the rule


def test_a_house_is_in_one_half_by_its_id_and_the_houses_read_before_are_development() -> None:
    for name in ("h001", "h047", "ffx02", "ffx16"):
        assert klo.split_of(name) == "dev"
    for name in ("h002", "h100", "ffx09", "va1914"):
        even = hashlib.sha256(name.encode()).digest()[0] % 2 == 0
        assert klo.split_of(name) == ("dev" if even else "held")
    names = [f"h{k:03d}" for k in range(1, 183)]
    dev = sum(klo.split_of(n) == "dev" for n in names)
    assert 60 < dev < 122  # about half


def test_a_house_read_before_is_development_whatever_its_id_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert hashlib.sha256(b"h005").digest()[0] % 2 == 1 and klo.split_of("h005") == "held"
    monkeypatch.setattr(klo, "SEEN_BEFORE", frozenset({"h005"}))
    assert klo.split_of("h005") == "dev"


def test_the_rule_hash_moves_with_a_threshold_a_label_or_the_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = klo.rule_hash()
    assert klo.rule_hash() == before and len(before) == 64
    monkeypatch.setitem(klo.CANDIDATES["strip"], "max_short_m", 6.0)
    assert klo.rule_hash() != before
    monkeypatch.undo()
    monkeypatch.setitem(klo.RULE["adopt"], "max_good_flagged", 0.5)
    assert klo.rule_hash() != before
    monkeypatch.undo()
    monkeypatch.setitem(klo.RULE["labels"], "material_m2", 20.0)
    assert klo.rule_hash() != before


def test_the_rule_says_what_it_scores_on_and_what_happens_when_nothing_passes() -> None:
    assert klo.RULE["candidates"] is klo.CANDIDATES and next(iter(klo.CANDIDATES)) == "any"
    assert klo.RULE["labels"]["material_m2"] == klo.MATERIAL_M2 == 10.0
    assert klo.RULE["labels"]["inside_m"] == klo.INSIDE_M == 0.5
    assert klo.RULE["adopt"]["min_wrong_flagged"] == pytest.approx(2 / 3)
    assert klo.RULE["adopt"]["max_good_flagged"] == pytest.approx(1 / 3)
    assert "nothing is built" in klo.RULE["none"]
    # The harness measures the outline the product draws and the keep step as shipped.
    assert Settings().geo_lidar_outline == klo.OUTLINE
    assert Settings().geo_shell_keep == "larger" and Settings().geo_shell_keep_by == "outline"
    # The run's own tables do not take the record's file name.
    assert str(klo.TABLES) != "report.md"


# ------------------------------------------------------------------ the derived measures


def test_the_derived_measures_are_the_records_numbers() -> None:
    d = klo.derived(
        left(
            planes=[
                {"slope_deg": 20.0, "plan_m2": 60.0, "points": 100, "points_lost": 40},
                {"slope_deg": 7.0, "plan_m2": 12.0, "points": 20, "points_lost": 19},
                {"slope_deg": 30.0, "plan_m2": 50.0, "points": 100, "points_lost": 5},
                {"slope_deg": 30.0, "plan_m2": 30.0, "points": 50, "points_lost": 25},
            ],
            points_lost=89,
        )
    )
    assert d is not None
    assert d["share"] == pytest.approx(89 / 400) and d["lost_m2"] == pytest.approx(30.0)
    # Cut through: 40 % of 60 and half of 30; 95 % is a plane gone, 5 % a plane grazed.
    assert d["cut_planes"] == 2 and d["cut_m2"] == pytest.approx(0.4 * 60 + 0.5 * 30)
    assert d["plane_half_m2"] == 30.0 and d["plane_whole_m2"] == 12.0
    assert d["top"] == pytest.approx(40 / 89)
    assert d["drop_m"] == pytest.approx(1.0) and d["short_m"] == 4.0 and d["on_planes"] == 1.0


def test_a_record_with_nothing_lost_derives_to_nothing_lost_and_no_record_to_none() -> None:
    d = klo.derived(
        {"points_first": 300, "points_lost": 0, "plan_first_m2": 187.0, "plan_kept_m2": 187.0}
    )
    assert d is not None and d["share"] == 0.0 and d["lost_m2"] == 0.0 and d["top"] is None
    assert d["cut_m2"] == 0 and d["plane_half_m2"] == 0.0 and d["drop_m"] is None
    assert klo.derived(None) is None and klo.derived("kept") is None  # type: ignore[arg-type]
    # A roof with no cells on either side has no area lost, and no rule on area marks it.
    bare = klo.derived({"points_first": 10, "points_lost": 5, "plan_kept_m2": 9.0})
    assert bare is not None and bare["lost_m2"] is None and not klo.flags("area", bare, 1.6)


# ------------------------------------------------------------------ the candidates


def hit(name: str, ratio: float | None = 1.6, **kw: Any) -> bool:
    return klo.flags(name, klo.derived(left(**kw)), ratio)


def test_any_marks_every_kept_read_and_no_other_rule_marks_one_without_measures() -> None:
    assert klo.flags("any", None, None)
    for name in klo.CANDIDATES:
        if name != "any":
            assert not klo.flags(name, None, 1.6), name


def test_area_and_share_turn_on_their_lines() -> None:
    assert hit("area") and hit("area", plan_kept_m2=220.0) and not hit("area", plan_kept_m2=220.1)
    assert hit("share") and not hit("share", points_lost=39)


def test_the_plane_rules_need_a_plane_of_material_size_that_lost_enough() -> None:
    def planes(lost: int, plan: float = 60.0) -> list[dict[str, Any]]:
        return [{"slope_deg": 7.0, "plan_m2": plan, "points": 100, "points_lost": lost}]

    assert not hit("plane_half", planes=planes(49)) and hit("plane_half", planes=planes(50))
    assert not hit("plane_whole", planes=planes(89)) and hit("plane_whole", planes=planes(90))
    assert not hit("plane_half", planes=planes(100, 9.9)) and hit(
        "plane_half", planes=planes(100, 10.0)
    )
    # Cut through: 10 to 90 % of a plane, and the area cut off is the plane's share lost.
    assert hit("cut", planes=planes(40)) and not hit("cut", planes=planes(16))
    assert not hit("cut", planes=planes(95)) and not hit("cut", planes=planes(10))


def test_one_plane_needs_most_of_the_points_left_out_on_a_single_plane() -> None:
    two = [
        {"slope_deg": 7.0, "plan_m2": 30.0, "points": 50, "points_lost": 23},
        {"slope_deg": 9.0, "plan_m2": 30.0, "points": 50, "points_lost": 17},
    ]
    assert not hit("one_plane", planes=two)  # 23 of 40
    two[0]["points_lost"], two[1]["points_lost"] = 24, 16
    assert hit("one_plane", planes=two)
    assert not hit("one_plane", planes=two, plan_kept_m2=225.0)  # not material


def test_low_and_roof_level_split_a_planar_loss_at_a_metre_and_a_half_below_the_roof() -> None:
    assert hit("roof_level") and not hit("low")  # a metre below
    assert hit("low", height_lost_m=2.5) and not hit("roof_level", height_lost_m=2.5)
    assert not hit("low", height_lost_m=2.5, on_planes=0.79)
    assert not hit("roof_level", on_planes=0.79) and hit("roof_level", on_planes=0.8)
    # Without a height neither says anything.
    assert not hit("low", height_lost_m=None) and not hit("roof_level", height_lost_m=None)


def test_strip_is_a_material_planar_loss_no_wider_than_five_metres() -> None:
    assert hit("strip") and hit("strip", short_m=5.0) and not hit("strip", short_m=5.01)
    assert not hit("strip", on_planes=0.5) and not hit("strip", plan_kept_m2=225.0)
    assert not hit("strip", short_m=None)


def test_part_and_near_line_and_the_two_together() -> None:
    assert hit("part") and hit("part", points_lost=140) and not hit("part", points_lost=141)
    assert hit("near_line") and hit("near_line", 1.69) and not hit("near_line", 1.7)
    assert not hit("near_line", None)
    assert hit("part_near_line") and not hit("part_near_line", 1.7)
    assert not hit("part_near_line", points_lost=141) and not hit("part_near_line", on_planes=0.7)


# ------------------------------------------------------------------ the answers


def test_a_stored_kept_draft_is_labelled_by_its_reading() -> None:
    assert klo.label(row()) == "good"
    assert klo.label(row(truth={"reading": "wrong", "stored_kept": True})) == "wrong"
    assert klo.label(row(truth={"reading": "unclear", "stored_kept": True})) == "unknown"
    assert klo.label(row(truth={"reading": None, "stored_kept": True})) == "unknown"


def test_a_first_read_that_fitted_makes_a_material_loss_wrong() -> None:
    fitted = {"reading": "fits", "stored_kept": False}
    assert klo.label(row(truth=fitted)) == "wrong"  # 30 m2 of a roof that was all the house's
    assert klo.label(row(truth=fitted, left_out=left(plan_kept_m2=220.0))) == "wrong"
    assert klo.label(row(truth=fitted, left_out=left(plan_kept_m2=222.0))) == "unknown"
    assert klo.label(row(truth=fitted, left_out=left(plan_kept_m2=225.1))) == "good"
    # A first read that was read wrong or unclear says nothing of the kept one.
    for reading in ("wrong", "unclear", None):
        assert klo.label(row(truth={"reading": reading, "stored_kept": False})) == "unknown"


def test_a_county_house_is_labelled_by_the_roof_of_its_own_left_out() -> None:
    def county(real: float | None) -> dict[str, Any]:
        return row(set="fairfax", truth={"real_m2": real})

    assert klo.label(county(10.0)) == "wrong" and klo.label(county(42.0)) == "wrong"
    assert klo.label(county(9.99)) == "unknown" and klo.label(county(5.0)) == "unknown"
    assert klo.label(county(4.99)) == "good" and klo.label(county(0.0)) == "good"
    assert klo.label(county(None)) == "unknown"
    assert klo.label(row(set="habs", truth={"first": {}, "kept": {}})) == "unknown"


def test_a_planted_footprint_is_wrong_when_the_loss_is_material() -> None:
    assert klo.label(row(planted=0.25)) == "wrong"
    assert klo.label(row(planted=0.25, left_out=left(plan_kept_m2=225.0))) == "unknown"


def test_inside_share_counts_the_eaves_with_the_house() -> None:
    square = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    xy = np.array([[5.0, 5.0], [10.4, 5.0], [10.6, 5.0], [-0.5, -0.3], [20.0, 20.0]])
    assert klo.distance_to_ring(xy, np.asarray(square)) == pytest.approx(
        [5.0, 0.4, 0.6, np.hypot(0.5, 0.3), np.hypot(10.0, 10.0)]
    )
    assert klo.inside_share(xy, square) == pytest.approx(2 / 5)
    assert klo.inside_share(xy[:2], square) == 1.0
    assert klo.inside_share(np.empty((0, 2)), square) is None
    assert klo.inside_share(xy, square[:2]) is None


# ------------------------------------------------------------------ the two reads


def test_a_house_alone_is_not_kept_by_the_product_and_the_forced_read_leaves_nothing_out() -> None:
    got = reads(alone(), on_record())
    assert got is not None and not got.fires and got.same_as_product
    out = klo.house_row(got)
    assert out["ratio"] == pytest.approx(190.2 / 160.0, abs=0.02) and out["footprint_m2"] == 160.0
    assert out["left_out"]["points_lost"] == 0 and out["kept"]["kept"] and not out["first"]["kept"]
    assert klo.derived(out["left_out"])["lost_m2"] == pytest.approx(0.0, abs=1.0)  # type: ignore[index]


def test_a_product_that_decides_otherwise_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    real = shell.derive_kept

    def never_kept(*args: Any, **kw: Any) -> shell.Kept:
        # The forced read as it is; the product's own read as if the setting were off.
        return real(*args, **{**kw, "when": "always" if kw["when"] == "always" else "off"})

    monkeypatch.setattr(shell, "derive_kept", never_kept)
    got = reads(joined(), on_record())
    assert got is not None and not got.fires and got.same_as_product  # says so: not kept
    monkeypatch.undo()

    def kept_wider(*args: Any, **kw: Any) -> shell.Kept:
        return real(*args, **({**kw, "margin_m": 12.0} if kw["when"] != "always" else kw))

    monkeypatch.setattr(shell, "derive_kept", kept_wider)
    got = reads(joined(), on_record())
    assert got is not None and got.fires and not got.same_as_product


def test_joined_roofs_are_kept_by_the_product_and_the_neighbours_half_is_left_out() -> None:
    got = reads(joined(), on_record())
    assert got is not None and got.fires and got.same_as_product
    out = klo.house_row(got)
    assert out["ratio"] > 2.0
    d = klo.derived(out["left_out"])
    assert d is not None and d["share"] == pytest.approx(0.44, abs=0.05)
    assert d["lost_m2"] == pytest.approx(187.0 - 2 * 17.0 + 17.0, abs=12.0)
    assert int(got.lost.sum()) == out["left_out"]["points_lost"]
    # A neighbour's half is no strip and not a small part: those rules leave it alone.
    assert not klo.flags("strip", d, out["ratio"]) and not klo.flags("part", d, out["ratio"])
    assert klo.flags("area", d, out["ratio"]) and klo.flags("cut", d, out["ratio"])


def test_a_lean_to_past_the_footprint_is_a_strip_the_forced_read_leaves_out() -> None:
    got = reads(lean_to(), on_record())
    assert got is not None and not got.fires  # 1.4 times the footprint: under the line
    out = klo.house_row(got)
    d = klo.derived(out["left_out"])
    assert d is not None and klo.flags("strip", d, out["ratio"])
    assert d["drop_m"] is not None and d["drop_m"] > 1.5 and klo.flags("low", d, out["ratio"])


def test_no_kept_read_without_a_footprint_and_the_row_says_so() -> None:
    assert reads(alone(), None) is None
    assert reads(alone(), {"outline": [], "area_m2": 0}) is None
    assert klo.house_row(None) == {"kept": None}
    assert klo.group_of({"set": "coverage", "split": "dev", **klo.house_row(None)}) is None


def test_against_a_countys_outline_the_roof_left_out_is_split_into_the_houses_and_not() -> None:
    got = reads(joined(), on_record())
    assert got is not None
    # The county draws this house alone: nothing left out is its own.
    mine = [(-8.0, -5.0), (8.0, -5.0), (8.0, 5.0), (-8.0, 5.0)]
    out = klo.house_row(got, mine)
    assert out["truth"]["inside_share"] == pytest.approx(0.0, abs=0.01)
    assert out["truth"]["real_m2"] == pytest.approx(0.0, abs=1.0)
    assert out["truth"]["kept"]["iou"] > out["truth"]["first"]["iou"]
    assert klo.label({"set": "fairfax", **out}) == "good"
    # The county draws both halves as one house: everything left out is its own.
    both = [(-8.0, -5.0), (25.0, -5.0), (25.0, 5.0), (-8.0, 5.0)]
    out = klo.house_row(got, both)
    assert out["truth"]["inside_share"] == pytest.approx(1.0, abs=0.01)
    lost = klo.derived(out["left_out"])["lost_m2"]  # type: ignore[index]
    assert out["truth"]["real_m2"] == pytest.approx(lost, rel=0.01)
    assert out["truth"]["kept"]["iou"] < out["truth"]["first"]["iou"]
    assert klo.label({"set": "fairfax", **out}) == "wrong"


# ------------------------------------------------------------------ planted footprints


def test_a_footprint_cut_short_loses_that_share_of_its_length_from_one_end() -> None:
    record = on_record()
    short = klo.cut_short(record, PIN, 0.25)
    assert short["area_m2"] == pytest.approx(120.0, rel=0.01)
    ring = dsc.local(short["outline"], LON, LAT)
    east = [x for x, _ in ring]
    assert max(east) - min(east) == pytest.approx(12.0, abs=0.05)
    assert sorted({round(y) for _, y in ring}) == [-5, 5]
    assert record["area_m2"] == 160.0 and len(record["outline"]) == 4  # the record is not touched
    assert klo.cut_short(record, PIN, 0.4)["area_m2"] == pytest.approx(96.0, rel=0.01)
    # A footprint stored clockwise is cut the same and keeps a positive area.
    clockwise = {**record, "outline": record["outline"][::-1]}
    assert klo.cut_short(clockwise, PIN, 0.25)["area_m2"] == pytest.approx(120.0, rel=0.01)
    assert shell.ring_area(dsc.local(clockwise["outline"], LON, LAT)) < 0


def test_cut_short_and_the_house_alone_leaves_out_the_end_the_footprint_lost() -> None:
    got = reads(alone(), klo.cut_short(on_record(), PIN, 0.4))
    assert got is not None and got.fires  # 190 m2 against 96: over the line
    out = klo.house_row(got)
    d = klo.derived(out["left_out"])
    assert d is not None and d["lost_m2"] > klo.MATERIAL_M2
    assert klo.label({"set": "coverage", "split": "dev", "planted": 0.4, **out}) == "wrong"


def test_only_a_fitting_first_read_the_product_does_not_keep_is_planted_on() -> None:
    case = klo.Case("coverage", "h900", points(alone()), PIN, box_m(40), NO_SHIFT, on_record())
    fits = {"reading": "fits", "stored_kept": False}
    plain = {"kept": {"code": None}, "fires": False, "truth": fits}
    assert klo.plantable(case, plain)
    assert not klo.plantable(case, {**plain, "fires": True})
    assert not klo.plantable(case, {**plain, "kept": None})
    assert not klo.plantable(case, {**plain, "truth": {**fits, "reading": "wrong"}})
    assert not klo.plantable(case, {**plain, "truth": {**fits, "stored_kept": True}})
    county = klo.Case("fairfax", "ffx90", case.points, PIN, case.box, NO_SHIFT, on_record())
    assert not klo.plantable(county, plain)


# ------------------------------------------------------------------ the tally and the line


def rows_for(dev: list[tuple[str, bool]], held: list[tuple[str, bool]]) -> dict[str, Any]:
    """Fired coverage houses: each an answer and whether its loss is a strip."""
    out: dict[str, Any] = {}
    for half, cases in (("dev", dev), ("held", held)):
        for k, (answer, strip) in enumerate(cases):
            truth = {"reading": {"good": "fits"}.get(answer, answer), "stored_kept": True}
            out[f"{half}{k}"] = row(
                split=half, truth=truth, left_out=left(short_m=4.0 if strip else 9.0)
            )
    return out


def test_a_house_is_counted_in_one_group_or_none() -> None:
    assert klo.group_of(row()) == "fired dev" and klo.group_of(row(split="held")) == "fired held"
    assert klo.group_of(row(set="fairfax", fires=False)) == "forced county dev"
    assert klo.group_of(row(set="fairfax")) == "fired dev"
    assert klo.group_of(row(fires=False)) is None  # a forced coverage read has no answer
    assert (
        klo.group_of(row(set="habs")) is None and klo.group_of(row(set="habs", fires=False)) is None
    )
    assert klo.group_of(row(planted=0.25, fires=False, split="held")) == "planted held"
    assert klo.group_of(row(kept=None)) is None
    assert set(klo.GROUPS) >= {"fired dev", "fired held", "planted dev", "forced county held"}


def test_the_tally_names_every_house_once_under_its_answer() -> None:
    rows = rows_for([("wrong", True), ("good", False), ("unclear", True)], [("good", True)])
    t = klo.tally(rows, "strip")
    assert t["fired dev"]["wrong flagged"] == ["dev0"] and t["fired dev"]["good not"] == ["dev1"]
    assert t["fired dev"]["unknown flagged"] == ["dev2"]
    assert t["fired held"]["good flagged"] == ["held0"]
    assert sum(len(v) for g in t.values() for v in g.values()) == 4
    every = klo.tally(rows, "any")
    assert every["fired dev"]["good flagged"] == ["dev1"] and not every["fired dev"]["good not"]


def test_a_rule_passes_only_when_both_halves_hold_the_line() -> None:
    good_half = (
        [("wrong", True), ("wrong", True), ("wrong", False)]
        + [("good", False)] * 2
        + [("good", True)]
    )
    rows = rows_for(good_half, good_half)
    v = klo.verdict(klo.tally(rows, "strip"))
    assert v["passes"] and v["halves"]["dev"]["wrong"] == [2, 3]
    assert v["halves"]["held"]["good"] == [1, 3] and v["margin"] == pytest.approx(1 / 3)
    # One more good house flagged in the held-out half: over a third, and the rule fails.
    rows = rows_for(good_half, [*good_half[:3], ("good", False), ("good", True), ("good", True)])
    v = klo.verdict(klo.tally(rows, "strip"))
    assert v["halves"]["dev"]["passes"] and not v["halves"]["held"]["passes"] and not v["passes"]
    # One fewer wrong house caught: under two in three.
    rows = rows_for(
        good_half, [("wrong", True), ("wrong", False), ("wrong", False), *good_half[3:]]
    )
    assert not klo.verdict(klo.tally(rows, "strip"))["passes"]
    # The line is two in three and one in three, not a half: three of five wrong caught fails,
    # and so does two of five good flagged.
    wrong, good = [("wrong", True)] * 3 + [("wrong", False)] * 2, [("good", False)] * 5
    v = klo.verdict(klo.tally(rows_for(good_half, wrong + good), "strip"))
    assert v["halves"]["held"]["wrong"] == [3, 5] and not v["halves"]["held"]["passes"]
    wrong, good = [("wrong", True)] * 5, [("good", True)] * 2 + [("good", False)] * 3
    v = klo.verdict(klo.tally(rows_for(good_half, wrong + good), "strip"))
    assert v["halves"]["held"]["good"] == [2, 5] and not v["halves"]["held"]["passes"]
    # At the line itself a half passes: four of six wrong, two of six good.
    wrong, good = [("wrong", True)] * 4 + [("wrong", False)] * 2, [("good", True)] * 2
    v = klo.verdict(klo.tally(rows_for(good_half, wrong + good + [("good", False)] * 4), "strip"))
    assert v["halves"]["held"]["passes"]


def test_a_half_with_too_few_answers_cannot_pass() -> None:
    rows = rows_for(
        [("wrong", True), ("wrong", True), ("good", False), ("good", False)],
        [
            ("wrong", True),
            ("good", False),
            ("good", False),
        ],
    )
    v = klo.verdict(klo.tally(rows, "strip"))
    assert v["halves"]["dev"]["passes"] and not v["halves"]["held"]["enough"] and not v["passes"]
    none = klo.verdict(klo.tally({}, "strip"))
    assert not none["passes"] and none["margin"] is None


def test_the_pick_is_the_widest_margin_of_the_rules_that_pass_and_never_any() -> None:
    def v(passes: bool, margin: float | None) -> dict[str, Any]:
        return {"passes": passes, "margin": margin}

    base = {name: v(False, 0.0) for name in klo.CANDIDATES}
    assert klo.pick(base) is None
    assert klo.pick({**base, "any": v(True, 1.0)}) is None
    assert klo.pick({**base, "strip": v(True, 0.4), "part": v(True, 0.5)}) == "part"
    # A tie goes to the earlier candidate.
    assert klo.pick({**base, "strip": v(True, 0.5), "part": v(True, 0.5)}) == "strip"
    assert klo.pick({**base, "strip": v(False, 0.9), "part": v(True, 0.1)}) == "part"


def test_nothing_is_adopted_on_one_half_alone() -> None:
    half = [("wrong", True), ("wrong", True), ("good", False), ("good", False)]
    rows = rows_for(half, half)
    assert klo.score_rows(rows, ["dev", "held"])["adopted"] == "strip"
    assert klo.score_rows(rows, ["dev"])["adopted"] is None
    doc = klo.score_rows(rows, ["dev", "held"])
    assert doc["labels"]["dev0"] == "wrong" and doc["groups"]["held3"] == "fired held"
    assert doc["derived"]["dev0"]["short_m"] == 4.0 and doc["derived"]["dev0"]["ratio"] == 1.6


def test_the_tables_name_the_houses_and_say_what_was_adopted() -> None:
    half = [("wrong", True), ("wrong", False), ("good", False), ("good", True)]
    text = klo.markdown(klo.score_rows(rows_for(half, half), ["dev", "held"]))
    assert "| `strip` | 1 of 2 | 1 of 2 | 0 of 0 |" in text
    assert (
        "* `strip` dev: wrong flagged dev0; wrong missed dev1; good flagged dev3; good left "
        "alone dev2" in text
    )
    assert "Adopted: none." in text and "| `any` | 2 of 2 | 2 of 2 |" in text
    assert "wrong 1/2, good 1/2" in text


# ------------------------------------------------------------------ the stages' refusals


@pytest.fixture(autouse=True)
def no_tree_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stage run from a test files nothing in a developer's verification tree."""
    monkeypatch.delenv("BASIS_EVAL_DATA_DIR", raising=False)


def args_for(tmp_path: Path, stage: str, *extra: str) -> argparse.Namespace:
    return klo.parse_args(
        [stage, "--root", str(tmp_path / "root"), "--out", str(tmp_path / "out"), *extra]
    )


def write_run(folder: Path, split: str, rows: dict[str, Any], sha: str | None = None) -> Path:
    folder.mkdir(parents=True)
    doc = {"rule_sha256": sha or klo.rule_hash(), "split": split, "houses": rows}
    (folder / "houses.json").write_text(json.dumps(doc), encoding="utf-8")
    return folder


def freeze(tmp_path: Path, sha: str | None = None) -> None:
    (tmp_path / "root").mkdir(exist_ok=True)
    doc = {"rule_sha256": sha or klo.rule_hash(), "commit": "0" * 40}
    (tmp_path / "root" / "frozen.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.mark.parametrize("stage", ["measure", "planted"])
def test_the_held_out_half_is_not_read_before_the_freeze(
    tmp_path: Path, stage: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        klo.main([stage, "--split", "held", "--root", str(tmp_path), "--out", str(tmp_path / "o")])
        == 2
    )
    assert "only after `freeze`" in capsys.readouterr().out and not (tmp_path / "o").exists()
    # A freeze of another rule does not open it either.
    (tmp_path / "frozen.json").write_text(json.dumps({"rule_sha256": "0" * 64}), encoding="utf-8")
    assert (
        klo.main([stage, "--split", "all", "--root", str(tmp_path), "--out", str(tmp_path / "o")])
        == 2
    )
    assert not klo.frozen_ok(tmp_path)


def test_score_refuses_a_held_out_run_before_the_freeze_and_reads_it_after(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    half = [("wrong", True), ("wrong", True), ("good", False), ("good", False)]
    rows = rows_for(half, half)
    dev = write_run(tmp_path / "dev", "dev", {k: v for k, v in rows.items() if k.startswith("dev")})
    held = write_run(
        tmp_path / "held", "held", {k: v for k, v in rows.items() if k.startswith("held")}
    )
    args = args_for(tmp_path, "score", "--runs", str(dev), str(held))
    assert klo.run_score(args) == 2
    assert "only after `freeze`" in capsys.readouterr().out
    freeze(tmp_path)
    args = args_for(tmp_path, "score", "--runs", str(dev), str(held))
    assert klo.run_score(args) == 0
    doc = json.loads((tmp_path / "out" / "score.json").read_text(encoding="utf-8"))
    assert doc["adopted"] == "strip" and doc["halves"] == ["dev", "held"]
    assert (tmp_path / "out" / klo.TABLES).read_text(encoding="utf-8").startswith("# keep_left_out")
    # The run record's own report is a different file and both are there.
    assert (tmp_path / "out" / "report.md").is_file()


def test_score_alone_on_the_development_half_adopts_nothing(tmp_path: Path) -> None:
    half = [("wrong", True), ("wrong", True), ("good", False), ("good", False)]
    dev = write_run(tmp_path / "dev", "dev", rows_for(half, []))
    assert klo.run_score(args_for(tmp_path, "score", "--runs", str(dev))) == 0
    doc = json.loads((tmp_path / "out" / "score.json").read_text(encoding="utf-8"))
    assert doc["adopted"] is None and doc["verdicts"]["strip"]["halves"]["dev"]["passes"]


def test_score_refuses_a_run_under_another_rule_and_a_house_in_two_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = rows_for([("wrong", True)], [])
    other = write_run(tmp_path / "other", "dev", rows, sha="1" * 64)
    assert klo.run_score(args_for(tmp_path, "score", "--runs", str(other))) == 2
    assert "another rule" in capsys.readouterr().out
    a, b = write_run(tmp_path / "a", "dev", rows), write_run(tmp_path / "b", "dev", rows)
    assert klo.run_score(args_for(tmp_path, "score", "--runs", str(a), str(b))) == 2
    assert "in two runs" in capsys.readouterr().out


def test_freeze_writes_once_and_only_from_committed_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []
    dirty = {"value": " M evals/keep_left_out.py"}

    def run(cmd: list[str], **_: Any) -> Any:
        calls.append(cmd)
        out = "a" * 40 + "\n" if cmd[1] == "rev-parse" else dirty["value"]
        return argparse.Namespace(stdout=out)

    monkeypatch.setattr(subprocess, "run", run)
    args = klo.parse_args(["freeze", "--root", str(tmp_path)])
    assert klo.run_freeze(args) == 2 and not (tmp_path / "frozen.json").exists()
    assert "commit" in capsys.readouterr().out
    # The check covers the harness and the product function it measures.
    assert calls[-1][-2:] == ["evals/keep_left_out.py", "basis/geo/shell.py"]
    dirty["value"] = ""
    assert klo.run_freeze(args) == 0
    doc = json.loads((tmp_path / "frozen.json").read_text(encoding="utf-8"))
    assert doc["commit"] == "a" * 40 and doc["rule_sha256"] == klo.rule_hash()
    assert doc["rule"]["candidates"]["strip"]["max_short_m"] == 5.0 and klo.frozen_ok(tmp_path)
    assert klo.run_freeze(args) == 2 and "already frozen" in capsys.readouterr().out


def test_compare_says_whether_two_runs_wrote_the_same_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = rows_for([("wrong", True)], [])
    a, b = write_run(tmp_path / "a", "dev", rows), write_run(tmp_path / "b", "dev", rows)
    assert klo.main(["compare", "--runs", str(a), str(b)]) == 0
    assert "the same" in capsys.readouterr().out
    c = write_run(tmp_path / "c", "dev", {**rows, "dev9": row()})
    assert klo.main(["compare", "--runs", str(a), str(c)]) == 1
    assert "DIFFERENT" in capsys.readouterr().out
    assert klo.main(["compare", "--runs", str(a)]) == 2
    assert klo.main(["score"]) == 2 and "needs --out" in capsys.readouterr().out


# ------------------------------------------------------------------ a picture


def test_the_picture_draws_what_is_kept_and_what_is_left_out(tmp_path: Path) -> None:
    from PIL import Image

    case = klo.Case(
        "fairfax",
        "ffx90",
        points(joined()),
        PIN,
        box_m(40),
        NO_SHIFT,
        on_record(),
        truth=[(-8.0, -5.0), (8.0, -5.0), (8.0, 5.0), (-8.0, 5.0)],
    )
    got = klo.read_twice(case.points, PIN, case.box, NO_SHIFT, case.structure, Settings())
    assert got is not None
    path = klo.picture(case, got, tmp_path)
    assert path == tmp_path / "pictures" / "ffx90.png"
    img = np.asarray(Image.open(path).convert("RGB")).astype(int)
    right = img[:760, 770:]
    red = (right[..., 0] > 240) & (right[..., 1] < 60) & (right[..., 2] < 60)
    blue = (right[..., 0] < 80) & (right[..., 1] > 180) & (right[..., 2] > 240)
    green = (right[..., 0] < 20) & (right[..., 1] > 240) & (right[..., 2] < 20)
    assert red.sum() > 500 and blue.sum() > 500 and green.sum() > 100
    # The neighbour's half lies east: what is left out is drawn right of what is kept.
    assert np.nonzero(red)[1].mean() > np.nonzero(blue)[1].mean() + 100
    # The left panel carries no points.
    left_panel = img[:760, :760]
    assert not (
        (left_panel[..., 0] > 240) & (left_panel[..., 1] < 60) & (left_panel[..., 2] < 60)
    ).any()


# ------------------------------------------------------------------ the product's mark


def test_the_products_rule_is_the_candidate_the_frozen_rule_adopted() -> None:
    rule = klo.CANDIDATES[klo.ADOPTED]
    assert klo.ADOPTED == "part" and set(rule) == {"what", *shell.LEFT_OUT_PART}
    assert {k: rule[k] for k in shell.LEFT_OUT_PART} == dict(shell.LEFT_OUT_PART)
    # And the two say the same of every record round each of the three lines.
    marks = set()
    for lost_m2 in (9.9, 10.0, 50.0):
        for on in (0.79, 0.8, 1.0):
            for lost in (10, 140, 141, 300):
                rec = left(points_lost=lost, plan_kept_m2=230.0 - lost_m2, on_planes=on)
                mark = shell.left_out_marked(rec)
                assert klo.flags(klo.ADOPTED, klo.derived(rec), 1.6) is mark
                marks.add(mark)
    assert marks == {True, False}


def case_of(cols: Any, record: Any) -> klo.Case:
    return klo.Case("coverage", "t001", points(cols), PIN, box_m(40), NO_SHIFT, record)


#: The default house with a footprint on record 6 m short at the east end: a part of this
#: building the footprint does not show.
SHORT = (-8.0, -5.0, 2.0, 5.0)


@pytest.mark.parametrize(
    ("cols", "record", "fires", "marked"),
    [
        (joined, on_record(), True, False),  # a neighbour's roof: too much of the roof
        (alone, on_record(), False, None),  # not read again: no note to carry a mark
        (alone, on_record(*SHORT), True, True),  # a part of this building
    ],
)
def test_the_product_with_the_setting_on_is_the_harness_and_off_is_the_read_it_was(
    cols: Any, record: Any, fires: bool, marked: bool | None
) -> None:
    measured = klo.house_row(reads(cols(), record))
    got = klo.product_case(case_of(cols(), record), Settings(), measured)
    assert got["ok"] and got["fires"] is fires and got.get("marked") is marked
    assert got["off_has_no_member"] and got["same_shell"] and got["same_note_but_for_it"]
    if fires:
        assert got["same_measures"] and got["rule_marks"] is marked


def test_a_product_that_differs_from_the_harness_is_not_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    measured = klo.house_row(reads(alone(), on_record(*SHORT)))
    case = case_of(alone(), on_record(*SHORT))
    # Other measures than the harness stored.
    other = {**measured, "left_out": {**measured["left_out"], "points_lost": 1}}
    got = klo.product_case(case, Settings(), other)
    assert not got["same_measures"] and not got["ok"]
    # A house the harness measured as not kept.
    got = klo.product_case(case, Settings(), {**measured, "fires": False})
    assert not got["fires_as_measured"] and not got["ok"]
    # A product whose mark is not the adopted candidate's.
    monkeypatch.setattr(shell, "left_out_marked", lambda _left: False)
    got = klo.product_case(case, Settings(), measured)
    assert got["marked"] is False and got["rule_marks"] is True and not got["ok"]
    monkeypatch.undo()
    # A product that writes the member with the setting off, or reads another shell with it on.
    real = shell.derive_kept

    def always_says(*args: Any, **kw: Any) -> shell.Kept:
        return real(*args, **{**kw, "left": "flag"})

    monkeypatch.setattr(shell, "derive_kept", always_says)
    got = klo.product_case(case, Settings(), measured)
    assert not got["off_has_no_member"] and not got["ok"]
    monkeypatch.undo()

    def wider_when_on(*args: Any, **kw: Any) -> shell.Kept:
        return real(*args, **({**kw, "margin_m": 3.0} if kw["left"] == "flag" else kw))

    monkeypatch.setattr(shell, "derive_kept", wider_when_on)
    got = klo.product_case(case, Settings(), measured)
    assert not got["same_shell"] and not got["same_note_but_for_it"] and not got["ok"]


def test_the_product_stage_needs_runs_of_this_rule_and_the_freeze(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["product", "--root", str(tmp_path / "root"), "--out", str(tmp_path / "o")]
    assert klo.main(base) == 2 and "needs --runs" in capsys.readouterr().out
    other = write_run(tmp_path / "other", "dev", {}, sha="0" * 64)
    assert klo.main([*base, "--runs", str(other)]) == 2
    assert "another rule" in capsys.readouterr().out
    held = write_run(tmp_path / "held", "held", {"h005": row()})
    assert klo.main([*base, "--runs", str(held)]) == 2
    assert "only after `freeze`" in capsys.readouterr().out and not (tmp_path / "o").exists()
