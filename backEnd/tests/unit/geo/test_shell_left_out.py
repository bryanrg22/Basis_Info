"""What a read kept to the footprint leaves out of the first read's roof
(:func:`basis.geo.shell.left_out`, EVAL_REPORT 202), and the plane each point lay on
(``Seen.plane``). Synthetic clouds whose roofs are known; no network."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.errors.catalogue import code_for_reason
from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig

from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, points, stack
from .test_shell_keep import (
    alone,
    drafts_of,
    footprint_feature,
    gathered,
    ground,
    joined,
    joined_at,
    on_record,
)

#: The lean-to: 10 m along the south eave, from it 3.5 m out, rising 7 degrees to the house.
LEAN = (-5.0, -9.0, 5.0, -5.5)


def lean_to(seed: int = 4) -> list[np.ndarray]:
    """The default house with a low roof against its south side that the footprint on record
    does not show: 2.2 m above the ground at its outer edge, 7 degrees."""
    rng = np.random.default_rng(seed)
    west, south, east, north = LEAN
    count = int((east - west) * (north - south) * 8)
    e, n = rng.uniform(west, east, count), rng.uniform(south, north, count)
    z = 100.0 + 2.2 + math.tan(math.radians(7.0)) * (n - south) + rng.normal(0, 0.02, count)
    ones = np.ones(count, dtype=np.int64)
    low = [e, n, z, ones * lidar.BUILDING, ones, ones]
    return stack(cloud(ground=False), low, ground((-8.5, -9.0, 8.5, 5.5)))


def rough_neighbour() -> list[np.ndarray]:
    """The default house and, touching its east eave, building-class points with no plane in
    them (a tree a survey classed as building)."""
    return stack(
        cloud(ground=False),
        cloud(ground=False, roof="rough", centre=(17.0, 0.0), seed=2),
        ground((-8.5, -5.5, 25.5, 5.5)),
    )


def two(
    cols: list[np.ndarray], footprint: Any = None
) -> tuple[shell.Shell, shell.Seen, shell.Shell, shell.Seen]:
    """The first read and the read kept to ``footprint`` (the default house's walls), each
    with what it worked on."""
    a, b = shell.Seen(), shell.Seen()
    pts = points(cols)
    first = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5, seen=a)
    kept = shell.derive_kept(
        pts,
        LON,
        LAT,
        box_m(40),
        footprint if footprint is not None else on_record(),
        when="always",
        overhang_m=0.5,
        seen=b,
    )
    assert kept.note is not None
    return first, a, kept.shell, b


# ------------------------------------------------------------------ the plane of each point


def test_a_read_says_which_plane_each_of_the_buildings_points_lay_on() -> None:
    seen = shell.Seen()
    s = shell.derive(points(alone()), LON, LAT, box_m(40), overhang_m=0.5, seen=seen)
    assert seen.plane is not None and seen.building is not None and seen.east is not None
    assert seen.plane.shape == seen.east.shape and seen.plane.dtype == np.int64
    assert len(s.planes) >= 2 and set(np.unique(seen.plane)) <= {-1, *range(len(s.planes))}
    for q, p in enumerate(s.planes):
        assert int((seen.plane == q).sum()) == p.points
    # No point outside the building is on one of its planes.
    assert (seen.plane[~seen.building] == -1).all()
    assert (seen.plane[seen.building] >= 0).mean() > 0.95


def test_asking_what_a_read_worked_on_does_not_change_the_read() -> None:
    pts = points(lean_to())
    plain = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5)
    watched = shell.derive(pts, LON, LAT, box_m(40), overhang_m=0.5, seen=shell.Seen())
    assert shell.as_record(plain) == shell.as_record(watched)


def test_a_read_that_finds_no_building_names_no_planes() -> None:
    seen = shell.Seen()
    s = shell.derive(points(ground()), LON, LAT, box_m(40), seen=seen)
    assert s.code is not None and seen.plane is None


# ------------------------------------------------------------------ what is left out


def test_nothing_is_left_out_of_a_house_whose_footprint_shows_all_of_it() -> None:
    out = shell.left_out(*two(alone()))
    assert out is not None and out["points_lost"] == 0 and out["planes"] == []
    assert out["points_first"] > 1000
    assert out["plan_first_m2"] == out["plan_kept_m2"] == pytest.approx(187.0, rel=0.03)
    # With nothing lost there is nothing to describe.
    assert set(out) == {"points_first", "points_lost", "plan_first_m2", "plan_kept_m2", "planes"}


def test_a_neighbours_roof_left_out_is_counted_plane_by_plane() -> None:
    first, a, kept, b = two(joined())
    out = shell.left_out(first, a, kept, b)
    assert out is not None and a.building is not None and b.building is not None
    assert out["points_first"] == int(a.building.sum()) == first.building_points
    assert out["points_lost"] == int((a.building & ~b.building).sum())
    assert out["points_lost"] / out["points_first"] == pytest.approx(0.44, abs=0.05)
    assert out["plan_first_m2"] == pytest.approx(2 * 187.0, rel=0.03)
    # The kept roof ends 2 m past the walls: 16.5 + 2 m of the 11 m deep roof.
    assert out["plan_kept_m2"] == pytest.approx(18.5 * 11.0, rel=0.05)
    # The two gables share their slopes: each of the two planes is cut through, not dropped.
    # (The fit also lays a sliver of a plane along the ridge.)
    slopes = [p for p in out["planes"] if p["plan_m2"] > 20.0]
    assert len(slopes) == 2 and len(out["planes"]) <= 3
    for p in slopes:
        assert p["slope_deg"] == pytest.approx(30.0, abs=1.0)
        assert 0.35 < p["points_lost"] / p["points"] < 0.55
        assert p["plan_m2"] == pytest.approx(187.0, rel=0.06)
    assert sum(p["points_lost"] for p in out["planes"]) <= out["points_lost"]
    assert out["on_planes"] > 0.95
    # The same roof at the same height, a block as deep as the house, away from the kept roof.
    assert out["height_lost_m"] == pytest.approx(out["height_kept_m"], abs=0.3)
    assert out["long_m"] == pytest.approx(0.9 * 15.0, abs=1.5)
    assert out["short_m"] == pytest.approx(0.9 * 11.0, abs=1.0)
    assert out["beside"] < 0.15


def test_a_low_roof_past_the_footprint_is_a_strip_below_the_kept_roof() -> None:
    first, a, kept, b = two(lean_to())
    out = shell.left_out(first, a, kept, b)
    assert out is not None
    # The lean-to runs 3.5 m out from the eave; the margin keeps 1.5 m of it (to 2 m past the
    # walls): 2 m by 10 m is left out.
    assert out["plan_first_m2"] - out["plan_kept_m2"] == pytest.approx(20.0, abs=4.0)
    assert out["long_m"] == pytest.approx(9.0, abs=0.8) and out["short_m"] == pytest.approx(
        1.8, abs=0.4
    )
    low = [p for p in out["planes"] if p["slope_deg"] < 12.0]
    assert len(low) == 1 and low[0]["slope_deg"] == pytest.approx(7.0, abs=1.0)
    assert low[0]["plan_m2"] == pytest.approx(35.0, abs=5.0)
    assert low[0]["points_lost"] / low[0]["points"] == pytest.approx(2.0 / 3.5, abs=0.1)
    # No plane of the house itself loses a point.
    assert all(p["slope_deg"] < 12.0 for p in out["planes"])
    assert out["on_planes"] > 0.95
    assert out["height_lost_m"] == pytest.approx(2.3, abs=0.15)
    assert out["height_kept_m"] > out["height_lost_m"] + 1.5
    # Its inner edge lies against what was kept.
    assert 0.3 < out["beside"] < 0.8


def test_points_with_no_plane_in_them_are_not_on_planes() -> None:
    out = shell.left_out(*two(rough_neighbour()))
    assert out is not None and out["points_lost"] > 500
    assert out["on_planes"] < 0.3


def test_the_record_is_plain_numbers_rounded_for_storing() -> None:
    out = shell.left_out(*two(lean_to()))
    assert out is not None
    again = json.loads(json.dumps(out))
    assert again == out
    for key in ("plan_first_m2", "plan_kept_m2", "height_lost_m", "height_kept_m", "long_m"):
        assert round(out[key], 2) == out[key], key
    assert round(out["on_planes"], 3) == out["on_planes"]
    assert round(out["beside"], 3) == out["beside"]
    assert all(
        isinstance(p["points"], int) and isinstance(p["points_lost"], int) for p in out["planes"]
    )
    assert shell.LEFT_OUT_BESIDE_M == 1.0


def test_the_same_reads_give_the_same_record() -> None:
    assert shell.left_out(*two(lean_to())) == shell.left_out(*two(lean_to()))


@pytest.mark.parametrize("missing", ["building", "plane", "east", "north", "z"])
def test_without_what_a_read_worked_on_there_is_no_record(missing: str) -> None:
    first, a, kept, b = two(joined())
    setattr(a, missing, None)
    assert shell.left_out(first, a, kept, b) is None


def test_reads_of_different_points_are_not_compared() -> None:
    first, a, kept, b = two(joined())
    assert b.building is not None
    b.building = b.building[:-1]
    assert shell.left_out(first, a, kept, b) is None
    first, a, kept, b = two(joined())
    b.building = None
    assert shell.left_out(first, a, kept, b) is None


def test_heights_are_above_the_kept_reads_ground_and_fall_back_to_the_first_reads() -> None:
    first, a, kept, b = two(lean_to())
    level = kept.ground_elevation_m
    assert level is not None and level == pytest.approx(100.0, abs=0.05)
    out = shell.left_out(first, a, kept, b)
    assert out is not None and a.z is not None and a.building is not None and b.building is not None
    lost = a.building & ~b.building
    assert out["height_lost_m"] == round(float(np.median(a.z[lost])) - level, 2)
    # The kept read's ground, not the first read's: a kept read whose ground is a metre higher
    # puts both heights a metre lower.
    higher = shell.left_out(first, a, replace(kept, ground_elevation_m=level + 1.0), b)
    assert higher is not None
    assert higher["height_lost_m"] == pytest.approx(out["height_lost_m"] - 1.0, abs=0.011)
    assert higher["height_kept_m"] == pytest.approx(out["height_kept_m"] - 1.0, abs=0.011)
    # A kept read that could not find its ground: the first read's is used.
    no_ground = replace(kept, ground_elevation_m=None)
    assert shell.left_out(first, a, no_ground, b) == out
    neither = shell.left_out(replace(first, ground_elevation_m=None), a, no_ground, b)
    assert neither is not None and "height_lost_m" not in neither and "long_m" in neither


def test_the_kept_read_is_the_product_s_read_whether_or_not_it_is_watched() -> None:
    pts = points(joined())
    plain = shell.derive_kept(pts, LON, LAT, box_m(40), on_record(), overhang_m=0.5)
    seen = shell.Seen()
    watched = shell.derive_kept(pts, LON, LAT, box_m(40), on_record(), overhang_m=0.5, seen=seen)
    assert plain.note == watched.note and plain.note is not None
    assert shell.as_record(plain.shell) == shell.as_record(watched.shell)
    assert seen.plane is not None and "left_out" not in plain.note


# ------------------------------------------------------------------ the mark


def measures(**over: Any) -> dict[str, Any]:
    """A kept read's ``left_out`` that the rule marks: 40 m2 of 220, 18 % of the points, on
    planes."""
    return {
        "points_first": 1000,
        "points_lost": 180,
        "plan_first_m2": 220.0,
        "plan_kept_m2": 180.0,
        "planes": [{"slope_deg": 7.0, "plan_m2": 36.0, "points": 200, "points_lost": 170}],
        "on_planes": 0.95,
        **over,
    }


def test_the_rule_is_the_one_section_202_froze() -> None:
    assert shell.LEFT_OUT_PART == {"min_m2": 10.0, "min_on_planes": 0.8, "max_share": 0.35}
    assert shell.left_out_marked(measures())


@pytest.mark.parametrize(
    ("over", "marked"),
    [
        ({"plan_kept_m2": 210.0}, True),  # 10 m2: at the line
        ({"plan_kept_m2": 210.1}, False),
        ({"on_planes": 0.8}, True),
        ({"on_planes": 0.799}, False),  # a tree's points lie on no plane
        ({"points_lost": 350}, True),  # 35 % of the roof's points: at the line
        ({"points_lost": 351}, False),  # a neighbour's roof joined on is more of it
        ({"points_lost": 0}, False),
        ({"points_first": 0}, False),
        ({"plan_first_m2": None}, False),
        ({"plan_kept_m2": None}, False),
        ({"on_planes": None}, False),
        ({"plan_first_m2": 180.0, "plan_kept_m2": 220.0}, False),  # the kept read is larger
    ],
)
def test_the_mark_holds_each_line_of_the_rule(over: dict[str, Any], marked: bool) -> None:
    assert shell.left_out_marked(measures(**over)) is marked


@pytest.mark.parametrize("left", [None, "left out", {}, [], {"points_first": 10}])
def test_a_record_that_cannot_be_read_is_not_marked(left: Any) -> None:
    assert shell.left_out_marked(left) is False


def kept(cols: list[np.ndarray], **kw: Any) -> shell.Kept:
    return shell.derive_kept(points(cols), LON, LAT, box_m(40), on_record(), overhang_m=0.5, **kw)


def test_off_the_kept_reads_note_is_the_note_it_was() -> None:
    plain, off = kept(joined()), kept(joined(), left="off")
    assert plain.note is not None and plain.note == off.note and "left_out" not in plain.note
    flagged = kept(joined(), left="flag")
    assert flagged.note is not None and set(flagged.note) == {*plain.note, "left_out"}
    assert {k: v for k, v in flagged.note.items() if k != "left_out"} == plain.note
    # The shell, and what a re-read of it is told, are the same shell either way.
    assert shell.as_record(flagged.shell) == shell.as_record(plain.shell)
    assert flagged.how == plain.how


def test_a_low_roof_the_footprint_does_not_show_is_measured_and_marked() -> None:
    # The lean-to takes the roof to 1.39 times the footprint: kept here at a line of 1.3.
    got = kept(lean_to(), over=1.3, left="flag")
    assert got.note is not None and got.note["why"] == "larger"
    left = got.note["left_out"]
    assert left["marked"] is True
    assert left["rule"] == {"method": "EVAL_REPORT 202", **shell.LEFT_OUT_PART}
    # The measures are the ones the function gives for the two reads.
    alone_measures = shell.left_out(*two(lean_to()))
    assert alone_measures is not None
    assert {k: v for k, v in left.items() if k not in ("marked", "rule")} == alone_measures
    assert left["plan_first_m2"] - left["plan_kept_m2"] == pytest.approx(20.0, abs=6.0)
    assert 0.05 < left["points_lost"] / left["points_first"] < 0.35 and left["on_planes"] > 0.9
    json.dumps(got.note)  # the gather stores it as it is


def test_a_neighbours_roof_and_a_tree_are_measured_and_not_marked() -> None:
    roof = kept(joined(), left="flag")
    assert roof.note is not None
    left = roof.note["left_out"]
    # On planes, and too much of the roof to be a part of this building.
    assert left["on_planes"] > 0.9 and left["points_lost"] / left["points_first"] > 0.35
    assert left["marked"] is False
    tree = shell.derive_kept(
        points(rough_neighbour()),
        LON,
        LAT,
        box_m(40),
        on_record(),
        when="always",
        overhang_m=0.5,
        left="flag",
    )
    assert tree.note is not None
    left = tree.note["left_out"]
    assert left["points_lost"] > 100 and left["on_planes"] < 0.8 and left["marked"] is False


def test_a_roof_that_is_not_read_again_has_no_note_to_carry_it() -> None:
    assert kept(alone(), left="flag").note is None
    assert kept(lean_to(), left="flag").note is None  # 1.39 times: under the 1.5 line
    assert kept(joined(), when="off", left="flag").note is None
    everything = kept(alone(), when="always", left="flag")
    assert everything.note is not None and everything.note["left_out"]["points_lost"] == 0
    assert everything.note["left_out"]["marked"] is False


def test_the_note_is_the_same_whether_or_not_the_caller_watches_the_read() -> None:
    seen = shell.Seen()
    watched = kept(lean_to(), over=1.3, left="flag", seen=seen)
    assert watched.note == kept(lean_to(), over=1.3, left="flag").note
    assert seen.building is not None  # and the caller still gets the kept read's points
    unwatched = shell.Seen()
    plain = kept(lean_to(), over=1.3, seen=unwatched)
    assert unwatched.building is not None and (seen.building == unwatched.building).all()
    assert shell.as_record(plain.shell) == shell.as_record(watched.shell)


# ------------------------------------------------------------------ the gather


async def test_the_gather_stores_what_was_left_out_only_with_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored: dict[str, dict[str, Any]] = {}
    reads: dict[str, int] = {}
    for name, config in (
        ("default", {}),
        ("off", {"shell_keep_left_out": "off"}),
        ("flag", {"shell_keep_left_out": "flag"}),
    ):
        got, calls, _, _ = await gathered(
            tmp_path,
            monkeypatch,
            joined_at,
            {"features": [footprint_feature()]},
            shell_keep="larger",
            shell_height_reads=3,
            **config,
        )
        got["shell"].pop("seconds")
        stored[name], reads[name] = got, len(calls)
        monkeypatch.undo()
    # Named or not, off is the gather it was, to the member.
    assert stored["off"] == stored["default"]
    assert "left_out" not in stored["default"]["shell"]["kept_to_footprint"]
    assert "GEO_SHELL_KEEP_LEFT_OUT" not in stored["default"]["settings"]
    # With flag: no read more, the same shell, and the note and the settings say so.
    assert reads["flag"] == reads["default"] == 2 + 3
    note = stored["flag"]["shell"]["kept_to_footprint"]
    assert note["left_out"]["marked"] is False and note["left_out"]["points_lost"] > 100
    assert stored["flag"]["settings"]["GEO_SHELL_KEEP_LEFT_OUT"] == "flag"
    without = json.loads(json.dumps(stored["flag"]))
    without["shell"]["kept_to_footprint"].pop("left_out")
    without["settings"].pop("GEO_SHELL_KEEP_LEFT_OUT")
    assert without == json.loads(json.dumps(stored["default"]))


def test_the_setting_ships_off_reaches_the_gather_and_is_in_the_example_file() -> None:
    plain = Settings(_env_file=None, env="test")
    assert plain.geo_shell_keep_left_out == "off"
    assert GatherConfig.of(plain).shell_keep_left_out == "off"
    assert GatherConfig().shell_keep_left_out == "off"
    assert "GEO_SHELL_KEEP_LEFT_OUT" not in GatherConfig.of(plain).lidar_settings()
    on = Settings(_env_file=None, env="test", geo_shell_keep_left_out="flag")
    assert GatherConfig.of(on).shell_keep_left_out == "flag"
    assert GatherConfig.of(on).lidar_settings()["GEO_SHELL_KEEP_LEFT_OUT"] == "flag"
    with pytest.raises(ValueError):
        Settings(
            _env_file=None,
            env="test",
            geo_shell_keep_left_out="refuse",  # type: ignore[arg-type]
        )
    text = (Path(__file__).parents[3] / ".env.example").read_text(encoding="utf-8")
    assert "\nGEO_SHELL_KEEP_LEFT_OUT=\n" in text


# ------------------------------------------------------------------ the rows


def rows_of(note: dict[str, Any] | None) -> dict[str, md.Draft]:
    """The rows drafted from the lean-to house's kept shell stored with ``note``."""
    structure = {"source": "us-usa-structures", "name": "USA Structures", **on_record()}
    got = kept(lean_to(), over=1.3)
    stored = shell.as_record(got.shell)
    if note is not None:
        stored["kept_to_footprint"] = note
    return drafts_of(stored, structure)


def test_a_marked_record_marks_every_drafted_row_and_changes_no_quantity() -> None:
    plain_note = kept(lean_to(), over=1.3).note
    flag_note = kept(lean_to(), over=1.3, left="flag").note
    assert plain_note is not None and flag_note is not None
    plain, marked = rows_of(plain_note), rows_of(flag_note)
    assert set(plain) == set(marked) == {"roof", "siding", "gutter"}
    for label, row in marked.items():
        before = plain[label]
        assert before.flags == () and "kept_left_out" not in before.inputs
        assert row.flags == (md.KEPT_LEFT_OUT_FLAG,)
        # The row is the row it was, with one sentence more.
        assert (row.quantity, row.unit, row.formula) == (
            before.quantity,
            before.unit,
            before.formula,
        )
        assert (row.record, row.measurement, row.factor) == (
            before.record,
            before.measurement,
            before.factor,
        )
        assert {k: v for k, v in row.inputs.items() if k != "kept_left_out"} == before.inputs
    (text,) = {str(row.inputs["kept_left_out"]) for row in marked.values()}
    left = flag_note["left_out"]
    area = left["plan_first_m2"] - left["plan_kept_m2"]
    assert text.startswith(f"the second read left out about {area:.1f} m2 of roof (")
    assert f"{left['points_lost']} of {left['points_first']} roof points" in text
    assert "a porch roof, a lean-to, an attached garage, an addition" in text
    assert "drafted without it and is not changed" in text
    assert "EVAL" not in text and "left_out" not in text  # nothing internal reaches a row
    assert code_for_reason(md.KEPT_LEFT_OUT_FLAG) == E.MEASURE_DRAFT_KEPT_LEFT_OUT


def test_a_record_that_is_not_marked_or_was_made_without_the_setting_drafts_as_before() -> None:
    plain_note = kept(lean_to(), over=1.3).note
    flag_note = kept(lean_to(), over=1.3, left="flag").note
    assert plain_note is not None and flag_note is not None
    plain = rows_of(plain_note)
    unmarked = {**flag_note, "left_out": {**flag_note["left_out"], "marked": False}}
    for note in (unmarked, {**plain_note, "left_out": None}, {**plain_note, "left_out": "yes"}):
        rows = rows_of(note)
        assert {k: (r.flags, r.inputs, r.quantity) for k, r in rows.items()} == {
            k: (r.flags, r.inputs, r.quantity) for k, r in plain.items()
        }
    # A first read (no note at all) carries no mark whatever else the record says.
    assert all(row.flags == () for row in rows_of(None).values())


def test_the_mark_stands_beside_the_other_checks_flags_and_needs_a_readable_kept_note() -> None:
    structure = {"source": "us-usa-structures", "name": "USA Structures", **on_record()}
    got = kept(lean_to(), over=1.3, left="flag")
    assert got.note is not None
    stored = {**shell.as_record(got.shell), "kept_to_footprint": got.note}
    # A footprint 30 m away fails the shape check; the two flags stand together, in order.
    far = {**structure, "outline": [[x + 30.0 / 78_000.0, y] for x, y in structure["outline"]]}
    source = md.ShellSource("g-1", "IA_Test_2020", 2020, stored, far)
    rows, _ = md.exterior_drafts(source, {}, {}, shape_check="flag")
    assert {row.flags for row in rows.values()} == {(md.SHAPE_FLAG, md.KEPT_LEFT_OUT_FLAG)}
    # A kept note the row cannot put in words carries no second sentence about it either.
    broken = {k: v for k, v in got.note.items() if k != "margin_m"}
    rows = drafts_of({**stored, "kept_to_footprint": broken}, structure)
    assert all(row.flags == () and "kept_left_out" not in row.inputs for row in rows.values())
    assert all("kept_to_footprint" not in row.inputs for row in rows.values())


@pytest.mark.parametrize(
    "left",
    [
        None,
        {"marked": True},
        {"marked": "true", "plan_first_m2": 220.0, "plan_kept_m2": 180.0},
        measures(marked=True, points_lost=0),
        measures(marked=True, plan_kept_m2=None),
        measures(marked=True, points_first="1000"),
        measures(marked=1),
    ],
)
def test_a_mark_that_cannot_be_put_in_words_is_not_put_on_a_row(left: Any) -> None:
    assert md.left_out_text({"kept_to_footprint": {"left_out": left}}) is None
    assert md.left_out_text({}) is None and md.left_out_text({"kept_to_footprint": "kept"}) is None


def test_the_sentence_rounds_as_a_row_reads() -> None:
    text = md.left_out_text({"kept_to_footprint": {"left_out": measures(marked=True)}})
    assert text is not None
    assert text.startswith(
        "the second read left out about 40.0 m2 of roof (180 of 1000 roof points, 18 %) that "
        "lies on roof planes: it may be a part of this building"
    )
