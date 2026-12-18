"""evals.overhead_sam3_two_sided (EVAL_REPORT 189), on scripted SAM 3 answers: with nothing
joined the outline is section 188's; an instance touching or overlapping the pin's joins, one
across a clear gap does not, and nothing is chained; the shared edge, the score, the footprint
and the lidar seam gate a join; the verdict reads both sides; the tally counts planted
mistakes on fitting drafts only; the choice keeps quiet line pairs and takes the most strips,
then the most "third left out", then the higher lines; the held-out houses are scored once."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.geo.geometry import from_mercator, to_mercator
from basis.geo.shell import ShellPoints
from evals import combine_sources as cs
from evals import overhead_sam3 as os3
from evals import overhead_sam3_two_sided as ts
from tests.unit.evals.test_overhead_sam3 import PIN, doc, inst, square

STRIP, THIRD, OTHER = cs.BREAKS
BY = {c.id: c for c in ts.CANDIDATES}


def building(*masks: tuple[float, Any]) -> dict[str, Any]:
    """A scripted prediction: nothing for "roof" and the pin, these for "building" (0.2 m a
    pixel, 100 x 100, the pin at the centre)."""
    return doc([[], [inst(s, m, "building") for s, m in masks], []], ground=0.2)


HOUSE = square(30, 70, 30, 60)  # 8 x 6 m round the pin (row 50, col 50)


def joined_ids(rec: dict[str, Any]) -> list[int]:
    return [j["index"] for j in rec["joined"] if j["joined"]]


# ------------------------------------------------------------------ the outline, joined


def test_with_nothing_joined_the_outline_is_section_188s() -> None:
    wing = square(30, 50, 60, 80)
    d = building((0.9, HOUSE), (0.8, wing))
    got = ts.outline_joined(d, ts.Merge(None))
    old = os3.outline_record(d, os3.CANDIDATES[2])  # "building" at 0.5
    assert got["outline"] == old["outline"] and got["area_m2"] == old["area_m2"]
    assert got["joined"] == []


def test_a_touching_wing_joins_and_a_neighbour_across_a_gap_does_not() -> None:
    wing = square(30, 50, 60, 80)  # touches the house's east wall
    far = np.zeros_like(HOUSE)
    far[30:70, 5:15] = True  # 3 m west of the house's west wall (cols 15..29 between)
    d = building((0.9, HOUSE), (0.8, wing), (0.8, far))
    got = ts.outline_joined(d, BY["merge_1"].merge)
    assert joined_ids(got) == [1]
    assert got["area_m2"] == pytest.approx(48.0 + 16.0, rel=0.02)
    looked = {j["index"]: j for j in got["joined"]}
    assert 2 not in looked  # beyond the 1 m reach: not even looked at
    assert looked[1]["gap_m"] == 0.0


def test_the_gap_is_measured_edge_to_edge() -> None:
    near = np.zeros_like(HOUSE)
    near[30:70, 62:70] = True  # cols 62..69; the house ends at col 59: a gap of 2 pixels
    d = building((0.9, HOUSE), (0.8, near))
    o = ts.outline_joined(d, BY["merge_1"].merge)["joined"][0]
    assert o["gap_m"] == pytest.approx(0.4, abs=0.01)
    assert ts.outline_joined(d, BY["merge_0.5"].merge)["joined"][0]["joined"]
    assert ts.outline_joined(d, BY["merge_0"].merge)["joined"] == []  # outside 0 m reach
    # Joined across the gap, the outline is one piece over both and the gap between.
    got = ts.outline_joined(d, BY["merge_0.5"].merge)
    assert got["area_m2"] == pytest.approx(64.0, rel=0.03)  # 8 x 8 m with the gap


def test_an_overlapping_instance_joins_at_gap_zero() -> None:
    whole = square(30, 70, 30, 80)  # the whole house over the pin's section and a wing
    d = building((0.9, HOUSE), (0.6, whole))
    got = ts.outline_joined(d, BY["merge_0"].merge)
    assert joined_ids(got) == [1] and got["joined"][0]["gap_m"] == 0.0
    assert got["area_m2"] == pytest.approx(80.0, rel=0.02)


def test_nothing_is_chained_through_a_joined_instance() -> None:
    wing = square(30, 50, 60, 80)
    beyond = square(30, 50, 80, 95)  # touches the wing, 4 m from the house
    d = building((0.9, HOUSE), (0.8, wing), (0.8, beyond))
    got = ts.outline_joined(d, BY["merge_1"].merge)
    assert joined_ids(got) == [1]
    assert got["area_m2"] == pytest.approx(48.0 + 16.0, rel=0.02)  # the house and wing only


def test_a_corner_touch_is_not_a_shared_edge() -> None:
    corner = square(70, 80, 60, 70)  # meets the house at its south-east corner only
    side = square(30, 70, 60, 70)  # shares the house's whole east wall (8 m)
    d = building((0.9, HOUSE), (0.8, corner), (0.8, side))
    got = ts.outline_joined(d, BY["merge_1_edge3"].merge)
    looked = {j["index"]: j for j in got["joined"]}
    assert looked[1]["contact_m"] < 3.0 and not looked[1]["joined"]
    assert looked[2]["contact_m"] >= 3.0 and looked[2]["joined"]
    assert sorted(joined_ids(ts.outline_joined(d, BY["merge_1"].merge))) == [1, 2]


def test_a_low_score_instance_joins_only_when_scores_to_0_3_are_read() -> None:
    wing = square(30, 50, 60, 80)
    d = building((0.9, HOUSE), (0.4, wing))
    assert ts.outline_joined(d, BY["merge_1"].merge)["joined"] == []
    got = ts.outline_joined(d, BY["merge_1_s0.3"].merge)
    assert joined_ids(got) == [1]
    # A low-score instance is never the pin's own: the pin's is read at 0.5, as in 188.
    alone = building((0.4, HOUSE))
    assert ts.outline_joined(alone, BY["merge_1_s0.3"].merge)["why"] == "no roof in the picture"


def test_joined_bridges_the_gap_and_fills_holes() -> None:
    a = square(10, 30, 10, 30, size=60)
    b = square(10, 30, 33, 50, size=60)  # a 3 pixel gap
    got = ts.joined(a, [b], 3.0)
    assert got[20, 31] and got[20, 32]  # the gap bridged
    assert got.sum() >= a.sum() + b.sum() + 2 * 20
    ring = square(0, 20, 0, 20, size=20)
    ring[5:15, 5:15] = False
    assert ts.joined(ring, [], 0.0)[10, 10]  # the hole filled


# ------------------------------------------------------------------ the gates


def lonlat_ring(rows: tuple[int, int], cols: tuple[int, int], d: dict[str, Any]) -> list[Any]:
    """Pixel rows and columns of the scripted picture as a lon/lat ring."""
    c = d["cut"]
    out = []
    for r, q in ((rows[0], cols[0]), (rows[0], cols[1]), (rows[1], cols[1]), (rows[1], cols[0])):
        out.append(list(from_mercator(c["x0"] + q * c["merc_px"], c["y0"] - r * c["merc_py"])))
    return out


def test_the_footprint_gate_joins_only_an_instance_on_the_footprint() -> None:
    wing = square(30, 50, 60, 80)
    other = square(30, 70, 10, 30)  # touching the west wall, off the footprint
    d = building((0.9, HOUSE), (0.8, wing), (0.8, other))
    footprint = lonlat_ring((30, 70), (30, 80), d)  # the house and its wing
    gate = ts.footprint_gate(d, footprint)
    assert gate is not None
    got = ts.outline_joined(d, BY["merge_1_footprint"].merge, gate)
    looked = {j["index"]: j for j in got["joined"]}
    assert looked[1]["joined"] and looked[1]["footprint_share"] == pytest.approx(1.0)
    assert not looked[2]["joined"] and looked[2]["footprint_share"] < 0.5
    assert ts.footprint_gate(d, None) is None


def points_on(d: dict[str, Any], cells: list[tuple[int, int]], cls: int) -> ShellPoints:
    """Lidar points at the centres of the given pixels of the scripted picture."""
    c = d["cut"]
    x = np.array([c["x0"] + (q + 0.5) * c["merc_px"] for _, q in cells])
    y = np.array([c["y0"] - (r + 0.5) * c["merc_py"] for r, _ in cells])
    n = len(cells)
    ones = np.ones(n, dtype=np.int64)
    return ShellPoints(x, y, np.full(n, 5.0), np.full(n, cls, dtype=np.int64), ones, ones)


def test_the_lidar_gate_reads_roof_or_ground_on_the_seam() -> None:
    near = np.zeros_like(HOUSE)
    near[30:70, 62:72] = True  # 0.4 m east of the house
    d = building((0.9, HOUSE), (0.8, near))
    seam = [(r, q) for r in range(32, 68, 2) for q in range(59, 63)]
    part = ts._pin_part(d)
    for cls, joins in ((6, True), (ts.GROUND_CLASS, False)):
        gate = ts.lidar_gate(d, lambda: part, points_on(d, seam, cls), (0.0, 0.0), (0.0, 0.0))
        assert gate is not None
        o = ts.outline_joined(d, BY["merge_1_lidar"].merge, gate)["joined"][0]
        assert o["joined"] is joins and o["seam_points"] >= ts.SEAM_MIN_POINTS
    # Ground in the yard at either end of the seam is not the seam.
    # (the yard just past each end of the seam, three returns a pixel: more ground than roof)
    yard = [(r, q) for r in (26, 27, 28, 29, 70, 71, 72, 73) for q in range(59, 63)] * 3
    pts = points_on(d, seam + yard, 6)
    pts.cls[len(seam) :] = ts.GROUND_CLASS
    gate = ts.lidar_gate(d, lambda: part, pts, (0.0, 0.0), (0.0, 0.0))
    assert gate is not None
    assert ts.outline_joined(d, BY["merge_1_lidar"].merge, gate)["joined"][0]["joined"]
    # Too few points: the lidar cannot say, and nothing joins.
    gate = ts.lidar_gate(d, lambda: part, points_on(d, seam[:2], 6), (0.0, 0.0), (0.0, 0.0))
    assert gate is not None
    assert not ts.outline_joined(d, BY["merge_1_lidar"].merge, gate)["joined"][0]["joined"]


def test_the_lidar_gate_moves_the_points_by_the_shift_less_the_slide() -> None:
    near = np.zeros_like(HOUSE)
    near[30:70, 62:72] = True
    d = building((0.9, HOUSE), (0.8, near))
    seam = [(r, q) for r in range(32, 68, 2) for q in range(59, 63)]
    part = ts._pin_part(d)
    ground = points_on(d, seam, ts.GROUND_CLASS)
    # Moved 3 m east by the datum shift with no slide, the ground points leave the seam.
    gate = ts.lidar_gate(d, lambda: part, ground, (3.0, 0.0), (0.0, 0.0))
    assert gate is not None
    o = ts.outline_joined(d, BY["merge_1_lidar"].merge, gate)["joined"][0]
    assert o["seam_points"] < len(seam)
    # A slide equal to the shift puts them back.
    gate = ts.lidar_gate(d, lambda: part, ground, (3.0, 0.0), (3.0, 0.0))
    assert gate is not None
    o = ts.outline_joined(d, BY["merge_1_lidar"].merge, gate)["joined"][0]
    assert o["seam_points"] == len(seam) and not o["joined"]


# ------------------------------------------------------------------ judging


def test_the_verdict_reads_both_sides() -> None:
    m = {"outside": 0.1, "missed": 0.4}
    assert ts.flagged(m, 0.2, None) is False
    assert ts.flagged(m, 0.2, 0.35) is True
    assert ts.flagged(m, 0.05, None) is True
    assert ts.flagged({"outside": 0.2, "missed": 0.35}, 0.2, 0.35) is False  # over, not at
    assert ts.flagged(None, 0.2, 0.3) is None


def row(m: dict[str, float] | None, planted: dict[str, Any] | None = None) -> dict[str, Any]:
    c = {"measures": m, "planted": planted or {}}
    return {"public": {"pixel_size_m": 0.6, "candidates": {x.id: c for x in ts.CANDIDATES}}}


def mm(o: float, mi: float) -> dict[str, float]:
    return {"outside": o, "missed": mi}


def pics(**readings: tuple[str | None, str]) -> dict[str, Any]:
    return {h: {"reading": r, "split": s} for h, (r, s) in readings.items()}


def test_the_tally_counts_planted_mistakes_on_fitting_drafts_only() -> None:
    planted = {STRIP: mm(0.3, 0.0), THIRD: mm(0.0, 0.4), OTHER: mm(1.0, 1.0)}
    rows = {
        "w": row(mm(0.05, 0.5)),
        "f": row(mm(0.05, 0.1), planted),
        "u": row(mm(0.05, 0.1), planted),
        "x": row(None),
    }
    p = pics(w=("wrong", "d"), f=("fits", "d"), u=("unclear", "d"), x=("fits", "d"))
    t = ts.tally(rows, p, rows, "public", "building", 0.2, 0.3)
    assert t["wrong"] == ["w"] and t["n_fits"] == 1 and t["fits"] == []
    assert t["n_unclear"] == 1
    assert t["planted"][STRIP] == [1, 1] and t["planted"][THIRD] == [1, 1]
    t = ts.tally(rows, p, rows, "public", "building", 0.2, None)
    assert t["wrong"] == [] and t["planted"][THIRD] == [0, 1]
    assert ts.tally(rows, p, rows, "public_sharp", "building", 0.2, None)["n_fits"] == 0


def dev_rows(n: int, flag_fits: int, strip: float, third: float) -> tuple[Any, Any]:
    rows, readings = {}, {}
    for i in range(n):
        o = 0.27 if i < flag_fits else 0.05
        rows[f"f{i}"] = row(mm(o, 0.1), {STRIP: mm(strip, 0.0), THIRD: mm(0.0, third)})
        readings[f"f{i}"] = ("fits", "development")
    rows["h"] = row(mm(0.9, 0.9))
    readings["h"] = ("wrong", "held_out")
    return rows, pics(**readings)


def test_the_choice_takes_the_most_strips_then_thirds_then_the_higher_lines() -> None:
    rows, p = dev_rows(40, 2, 0.32, 0.42)
    got = ts.choose(rows, p, "public")
    assert got is not None
    # 2 of 40 fits flagged at 25 %: 5 %, on the limit, kept. Strips (32 %) are caught up to the
    # 30 % line; the thirds (42 % left out) by a missed line up to 40 %; then the higher lines.
    assert got["out_line"] == 0.3 and got["miss_line"] == 0.4
    assert got["planted"][STRIP][0] == 40 and got["planted"][THIRD][0] == 40
    assert got["candidate"] == "building"  # every candidate ties: the earlier one
    # The held-out house is never read by the choice.
    assert got["n_wrong"] == 0
    # 3 of 40 at 25 %: the 25 % line is too noisy; 30 % still quiet.
    rows, p = dev_rows(40, 3, 0.32, 0.42)
    assert ts.choose(rows, p, "public")["out_line"] == 0.3  # type: ignore[index]
    # Every pair noisier than 1 in 20: no choice.
    rows, p = dev_rows(10, 10, 0.32, 0.42)
    for h in rows:
        if h != "h":
            rows[h]["public"]["candidates"] = {
                c.id: {"measures": mm(0.9, 0.9), "planted": {}} for c in ts.CANDIDATES
            }
    assert ts.choose(rows, p, "public") is None


# ------------------------------------------------------------------ the held-out houses, once


def test_the_held_out_houses_are_scored_once_and_on_the_rows_chosen_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, p = dev_rows(20, 0, 0.32, 0.42)
    tmp_path = tmp_path / "score"
    tmp_path.mkdir()
    (tmp_path / "rows.json").write_text(json.dumps(rows))
    monkeypatch.setattr(ts, "_pictures", lambda: p)
    monkeypatch.setattr(os3, "m2f_values", lambda pic: {})
    monkeypatch.setattr(os3, "earth_values", lambda reach: {})
    args = argparse.Namespace(score=str(tmp_path), stage="choose")
    assert ts.choose_stage(args) == 0
    args = argparse.Namespace(score=str(tmp_path), stage="heldout")
    assert ts.heldout_stage(args) == 0
    assert (tmp_path.parent / "heldout_run" / "manifest.json").is_file()
    got = json.loads((tmp_path / "heldout.json").read_text())
    assert got["held_out"]["public"]["two_sided"]["wrong"] == ["h"]
    assert ts.heldout_stage(args) == 2  # a second scoring is refused
    (tmp_path / "heldout.json").unlink()
    rows["f0"]["public"]["candidates"]["building"]["measures"] = mm(0.5, 0.5)
    (tmp_path / "rows.json").write_text(json.dumps(rows))
    assert ts.heldout_stage(args) == 2  # the rows changed after the choice


def test_to_px_and_back_are_inverse() -> None:
    d = building((0.9, HOUSE))
    r = lonlat_ring((30, 70), (30, 60), d)
    px = os3.to_sent_px(d, r)
    assert px[0] == pytest.approx((30.0, 30.0), abs=1e-6)
    assert px[2] == pytest.approx((60.0, 70.0), abs=1e-6)
    cx, cy = to_mercator(*PIN)
    assert cx and cy
