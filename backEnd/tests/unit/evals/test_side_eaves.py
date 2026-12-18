"""The side-eave harness (:mod:`evals.side_eaves`, EVAL_REPORT 199): each side's own eave under
every candidate, against a wall measured another way. Synthetic clouds whose eaves are known;
no network."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.geo import facade as fc
from basis.geo import lidar, shell
from evals import measure_facade_truth as ft
from evals import side_eaves as se

from ..geo.test_parcels_and_lidar import LAT, LON, box_m
from ..geo.test_shell import points, stack
from .test_lidar_coverage import box_lonlat

NAMED = [("north", 0.0), ("east", 90.0), ("south", 180.0), ("west", 270.0)]
MAIN = (-5.5, 5.5, -5.5, 5.5)
WING = (5.5, 12.0, -4.0, 4.0)
LONG = (5.5, 12.0, -5.5, 5.5)
LEVEL = (-8.5, 8.5, -5.5, 5.5)
Rect = tuple[float, float, float, float]


def block(rect: Rect, eave: float, ridge: str, seed: int) -> list[np.ndarray]:
    """One roof over a rectangle (roof edge to roof edge), 30 degrees, its eave ``eave`` m
    above elevation 100: ``ridge`` ``ew`` puts its eaves north and south, ``ns`` east and
    west."""
    x0, x1, y0, y1 = rect
    rng = np.random.default_rng(seed)
    count = int((x1 - x0) * (y1 - y0) * 8)
    e, n = rng.uniform(x0, x1, count), rng.uniform(y0, y1, count)
    inward = np.minimum(n - y0, y1 - n) if ridge == "ew" else np.minimum(e - x0, x1 - e)
    z = 100.0 + eave + math.tan(math.radians(30.0)) * inward + rng.normal(0, 0.02, count)
    ones = np.ones(count, dtype=np.int64)
    return [e, n, z, ones * lidar.BUILDING, ones, ones]


def ground(*holes: Rect) -> list[np.ndarray]:
    rng = np.random.default_rng(9)
    e, n = rng.uniform(-40, 40, 25600), rng.uniform(-40, 40, 25600)
    keep = np.ones(e.size, dtype=bool)
    for x0, x1, y0, y1 in holes:
        keep &= ~((e >= x0) & (e <= x1) & (n >= y0) & (n <= y1))
    e, n = e[keep], n[keep]
    ones = np.ones(e.size, dtype=np.int64)
    return [e, n, 100.0 + rng.normal(0, 0.02, e.size), ones * lidar.GROUND, ones, ones]


def level_house() -> list[np.ndarray]:
    """One gable roof, eaves north and south at 3 m, gable ends east and west."""
    return stack(block(LEVEL, 3.0, "ew", 4), ground(LEVEL))


def winged_house() -> list[np.ndarray]:
    """A two-storey block (eaves north and south at 6 m) with a one-storey wing on its east
    whose own eave, at 3 m, is the whole east side."""
    return stack(block(MAIN, 6.0, "ew", 4), block(WING, 3.0, "ns", 5), ground(MAIN, WING))


def mixed_house() -> list[np.ndarray]:
    """The same block with a wing as deep as it whose eaves run on along the block's: the
    north and south sides each hold both eaves, 11 m at 6 m and 6.5 m at 3 m."""
    return stack(block(MAIN, 6.0, "ew", 4), block(LONG, 3.0, "ew", 5), ground(MAIN, LONG))


def read(cols: list[np.ndarray], **settings: Any) -> dict[str, Any]:
    use = Settings().model_copy(update={"geo_lidar_outline": "grid", **settings})
    return se.read_house(points(cols), (LON, LAT), box_lonlat(40.0), lidar.NO_SHIFT, None, use)


def own(house: dict[str, Any], side: str) -> dict[str, float | None]:
    got: dict[str, float | None] = next(s for s in house["sides"] if s["side"] == side)["own"]
    return got


def edge(start: tuple[float, float], end: tuple[float, float], **kw: Any) -> shell.Edge:
    length = math.hypot(end[0] - start[0], end[1] - start[1])
    return shell.Edge(start, end, length, kw.get("kind", "eave"), "N", kw.get("height"))


# ------------------------------------------------------------------ sides, levels, the rule


def test_an_edge_belongs_to_the_side_its_normal_faces() -> None:
    # A counter-clockwise square: the bottom edge runs east and faces south.
    bottom, right = edge((0, 0), (10, 0)), edge((10, 0), (10, 10))
    top, left = edge((10, 10), (0, 10)), edge((0, 10), (0, 0))
    assert [round(se.bearing(e)) for e in (bottom, right, top, left)] == [180, 90, 0, 270]
    assert [se.side_of(e, NAMED) for e in (bottom, right, top, left)] == [
        "south",
        "east",
        "north",
        "west",
    ]
    # A house turned 20 degrees: its sides are named by their own normals.
    turned = [("north", 20.0), ("east", 110.0), ("south", 200.0), ("west", 290.0)]
    assert se.side_of(top, turned) == "north" and se.side_of(left, turned) == "west"
    # A diagonal cut corner facing north-east is within 45 degrees of both; the nearer wins,
    # and with only the far sides named it belongs to none.
    cut = edge((10, 8), (8, 10))
    assert round(se.bearing(cut)) == 45
    assert se.side_of(cut, [("south", 180.0), ("west", 270.0)]) is None
    assert se.side_of(cut, []) is None


def test_levels_are_the_shells_a_gap_of_a_level_apart() -> None:
    assert se.levels([]) == []
    got = se.levels([(6.5, 10.0), (3.1, 25.0), (6.6, 10.0), (3.0, 5.0)])
    assert got == [(3.1, 30.0), (6.5, 20.0)]  # lowest first, each its median by length
    # 1.5 m apart is still one level; just over is two (the shell's LEVEL_GAP_M).
    assert len(se.levels([(3.0, 1.0), (4.5, 1.0)])) == 1
    assert len(se.levels([(3.0, 1.0), (4.51, 1.0)])) == 2


def test_a_setup_uses_the_sides_eave_only_past_its_gap_and_keeps_section_153s_ground() -> None:
    assert se.used(None, 6.0, 0.0) == 6.0  # nothing read: the building's
    assert se.used(5.2, 6.0, 0.0) == 5.2
    assert se.used(5.2, 6.0, 1.5) == 6.0  # within a level: the building's
    assert se.used(3.0, 6.0, 1.5) == 3.0 and se.used(7.5, 6.0, 1.5) == 7.5
    values: dict[str, float | None] = dict.fromkeys(se.OWN)
    values.update(edges_long=3.0, strip_low=5.2)
    level = se.side_heights(values, 6.0, 0.2)
    assert level[se.BUILDING] == 6.0 and level["edges_long"] == 3.0
    assert level["strip_low"] == 5.2 and level["strip_low" + se.OTHER_LEVEL] == 6.0
    assert level["edges_main"] == 6.0  # refused: the building's
    sloped = se.side_heights(values, 6.0, -1.0)  # that side's ground is 1 m lower
    assert sloped[se.BUILDING] == pytest.approx(7.0) == fc.side_height_m(6.0, -1.0)
    assert sloped["edges_long"] == pytest.approx(4.0)
    assert set(level) == set(se.setups()) and se.setups()[0] == se.BUILDING


# ------------------------------------------------------------------ the candidates on clouds


def test_on_a_level_house_every_candidate_reads_the_buildings_eave_on_an_eave_side() -> None:
    h = read(level_house())
    assert h["eave_main_m"] == pytest.approx(3.0, abs=0.05) and len(h["levels"]) == 1
    for side in ("north", "south"):
        got = own(h, side)
        for name in ("edges_median", "edges_main", "edges_long", "edges_low", "plane_edge"):
            assert got[name] == pytest.approx(3.0, abs=0.05), name
        assert got["gable_apart"] == got["edges_long"]
        # The strip's low percentile sits a little up the slope, never below the eave.
        assert 3.0 <= got["strip_low"] <= 3.15 and 3.0 <= got["first_pct"] <= 3.15  # type: ignore[operator]


def test_a_gable_end_has_no_eave_and_is_read_at_its_rakes_feet() -> None:
    h = read(level_house())
    for side in ("east", "west"):
        got = own(h, side)
        assert [got[k] for k in ("edges_median", "edges_main", "edges_long", "edges_low")] == [
            None,
            None,
            None,
            None,
        ]
        assert got["gable_apart"] == pytest.approx(3.0, abs=0.05)
        # The plane met along a rake is half way up the gable: not an eave.
        assert got["plane_edge"] > 4.0  # type: ignore[operator]


def test_a_side_wholly_under_a_wing_reads_the_wings_eave() -> None:
    h = read(winged_house())
    assert h["eave_main_m"] == pytest.approx(6.0, abs=0.05)
    assert [round(v) for v, _ in h["levels"]] == [3, 6]
    east = own(h, "east")
    for name in se.OWN:
        assert east[name] == pytest.approx(3.0, abs=0.12), name
    north = own(h, "north")  # the block's eave, the wing's rake beside it
    assert north["edges_long"] == pytest.approx(6.0, abs=0.05)
    assert north["strip_low"] == pytest.approx(3.2, abs=0.2)  # the lowest returns: the wing's


def test_two_eaves_along_one_straight_edge_are_one_height_to_the_shell_and_two_runs() -> None:
    h = read(mixed_house())
    north = own(h, "north")
    side = next(s for s in h["sides"] if s["side"] == "north")
    # The outline's north edge is one straight 17.5 m line: the shell gives it one height.
    assert [(e["kind"], round(e["length_m"], 1)) for e in side["edges"]] == [("eave", 17.5)]
    for name in ("edges_median", "edges_main", "edges_long", "edges_low"):
        assert north[name] == pytest.approx(6.0, abs=0.05), name
    # Read metre by metre it is two runs: 11 m at 6 m and 6.5 m at 3 m.
    assert [round(v) for v, _ in side["run_levels"]] == [3, 6]
    assert [w for _, w in side["run_levels"]] == pytest.approx([6.5, 11.0], abs=1.1)
    assert north["runs_long"] == pytest.approx(6.0, abs=0.05)
    assert north["runs_low"] == pytest.approx(3.0, abs=0.05)  # over a quarter of the side
    assert north["strip_low"] == pytest.approx(3.05, abs=0.1)
    # A gable end has no run: its rakes drain along it, not over it.
    assert next(s for s in h["sides"] if s["side"] == "west")["run_levels"] == []
    assert own(h, "west")["runs_long"] is None


def test_the_lowest_level_must_hold_a_quarter_of_the_length() -> None:
    assert se._low([(3.0, 6.5), (6.0, 11.0)]) == 3.0
    assert se._low([(3.0, 2.0), (6.0, 11.0)]) == 6.0  # a stub of low roof is not the eave
    assert se._low([(3.0, 1.0), (5.0, 1.0), (7.0, 1.0), (9.0, 1.0), (11.0, 1.2)]) == 11.0


def test_first_returns_only_count_off_the_ground_and_first() -> None:
    cols = level_house()
    # Later returns under the north eave (a shrub seen through the gutter line) and a first
    # return at knee height: neither is a first return off the ground.
    e = np.linspace(-8, 8, 60)
    n = np.full(60, 5.2)
    two = np.full(60, 2, dtype=np.int64)
    one = np.ones(60, dtype=np.int64)
    under = [e, n, np.full(60, 102.3), one * 5, two, two]
    knee = [e, n, np.full(60, 100.5), one * 5, one, one]
    with_under = read(stack(cols, under, knee))
    assert own(with_under, "north")["first_pct"] == pytest.approx(
        own(read(cols), "north")["first_pct"], abs=0.02
    )
    # The same shrub as first returns is read: the candidate takes any class.
    seen = read(stack(cols, [e, n, np.full(60, 102.3), one * 5, one, one]))
    assert own(seen, "north")["first_pct"] < 2.6  # type: ignore[operator]
    assert own(seen, "north")["strip_low"] == own(read(cols), "north")["strip_low"]


def test_the_evidence_is_the_shells_own_and_reading_it_leaves_the_shell_alone() -> None:
    pts = points(winged_house())
    seen = shell.Seen()
    s = shell.derive(pts, LON, LAT, box_m(40), seen=seen)
    before = json.dumps(shell.as_record(s), sort_keys=True)
    ev = se.evidence(pts, box_m(40), s, seen, {})
    assert ev is not None and ev.edges == s.edges and ev.eave_main_m == s.eave_main_m
    se.side_values(ev, NAMED)
    assert json.dumps(shell.as_record(s), sort_keys=True) == before  # the siding row's inputs
    # Points that are not the ones the shell worked on are caught, not scored.
    assert seen.building is not None
    other = shell.Seen(seen.east, seen.north, seen.z, seen.cls, building=~seen.building)
    with pytest.raises(RuntimeError, match="do not give its edges"):
        se.evidence(pts, box_m(40), s, other, {})
    # No main eave: nothing to compare with.
    assert se.evidence(pts, box_m(40), shell.Shell("x", None), seen, {}) is None


def test_a_house_is_read_as_the_product_drafts_it_and_a_refusal_says_so() -> None:
    h = read(winged_house(), geo_lidar_outline="squared")
    assert h["outline"] == "squared" and h["code"] is None and not h.get("refused")
    assert [s["side"] for s in h["sides"]] == ["north", "east", "south", "west"]
    assert set(h["seconds"]) == {"derive", "sides"}
    east = next(s for s in h["sides"] if s["side"] == "east")
    assert east["grade_m"] == pytest.approx(0.0, abs=0.05)
    assert {e["kind"] for e in east["edges"]} == {"eave", "rake"}
    empty = read(ground())
    assert empty["refused"] is True and "sides" not in empty and empty["code"] is not None


# ------------------------------------------------------------------ the truth walls


def feet(text: str) -> float:
    """A printed level, as ``7'-6 3/4"``, in feet."""
    whole, _, rest = text.strip().rstrip('"').partition("'-")
    inches = 0.0
    for part in rest.split():
        num, _, den = part.partition("/")
        inches += float(num) / float(den or 1)
    return float(whole) + inches / 12.0


def test_this_sections_walls_add_up_from_what_is_printed_on_their_sheets() -> None:
    walls = json.loads(se.WALLS.read_text())["walls"]
    assert len({w["id"] for w in walls}) == len(walls) == 9
    assert {w["part"] for w in walls} == set(se.PARTS)
    by_id = {w["id"]: w for w in walls}
    assert feet("7'-6 3/4\"") == pytest.approx(7.5625) and feet("0'-0\"") == 0.0

    def printed(wall: str) -> list[float]:
        """Every level printed in a wall's text, in feet, in order."""
        words = by_id[wall]["text"].replace(";", " ").split()
        out = []
        for k, word in enumerate(words):
            if "'-" in word:
                tail = words[k + 1] if k + 1 < len(words) and "/" in words[k + 1] else ""
                out.append(feet(f"{word} {tail}"))
        return out

    # An eave above the floor plus the grade below it; the floor's own 0'-0" adds nothing.
    for wall in ("mo1224-north-wing", "mo1224-south-wing", "mo1224-south-main", "mo1224-west-rear"):
        assert sum(printed(wall)) == pytest.approx(by_id[wall]["eave_ft"], abs=0.001), wall
    assert sum(printed("il0491-east-main")) == pytest.approx(22.75)
    # The gable end: the mean of its two corners' eaves over the grade.
    two = printed("mo1224-west-gable")
    assert (two[0] + two[1]) / 2 + two[2] == pytest.approx(
        by_id["mo1224-west-gable"]["eave_ft"], abs=0.001
    )
    for w in walls:
        assert (
            w["how"] in ("printed", "derived", "scaled") and w["passes"]["a"] and w["passes"]["b"]
        )
        assert w["side"] in {n for n, _ in NAMED}
    drawn = se.drawn_walls()
    assert len(drawn) == len(walls) + len(list(ft.load_all(ft.FIXTURES)))
    north = next(w for w in drawn if w.id == "mo1224-north-wing")
    assert north.truth_m == pytest.approx(2.978, abs=0.001) and north.part == "lower"


def test_a_wall_of_an_unknown_part_is_refused(tmp_path: Path) -> None:
    wall = {"id": "x", "house": "h", "side": "east", "part": "lower", "eave_ft": 9.0, "how": "p"}
    (tmp_path / "facades").mkdir()  # no transcribed facade: only the file's own walls
    (tmp_path / "w.json").write_text(json.dumps({"walls": [wall]}))
    assert [w.part for w in se.drawn_walls(tmp_path / "facades", tmp_path / "w.json")] == ["lower"]
    (tmp_path / "w.json").write_text(json.dumps({"walls": [dict(wall, part="porch")]}))
    with pytest.raises(ValueError, match="x: part 'porch'"):
        se.drawn_walls(tmp_path / "facades", tmp_path / "w.json")


def street_run(root: Path, heights: dict[str, dict[str, float]], facing: float = 85.0) -> Path:
    run = root / "run1"
    run.mkdir(parents=True)
    scores = [{"house": h, "methods": m, "lidar_m": 3.0} for h, m in heights.items()]
    (run / "scores.json").write_text(json.dumps(scores))
    for h in heights:
        (run / h).mkdir()
        (run / h / "case.json").write_text(json.dumps({"house": h, "seen": {"facing_deg": facing}}))
    return run


def test_street_walls_take_a_method_with_no_lidar_ground_and_skip_the_wrong_home(
    tmp_path: Path,
) -> None:
    run = street_run(
        tmp_path,
        {
            "a": {"roof / lidar": 9.0, "depth / foot": 3.1},
            "b": {"roof / lidar": 4.0},  # only a method leaning on the lidar ground
            "h004": {"depth / foot": 3.2},  # section 145: not the home the picture shows
        },
    )
    got = se.street_walls(run)
    assert [(w.id, w.side, w.truth_m, w.facing_deg) for w in got] == [("a-street", None, 3.1, 85.0)]
    assert "depth / foot" in got[0].how
    assert se.street_walls(tmp_path / "nowhere") == []


def test_the_split_is_by_house_from_the_truth_files_alone() -> None:
    def wall(house: str, part: str = "main", side: str | None = "north") -> se.Wall:
        return se.Wall(f"{house}-{part}", house, side, part, 3.0, "drawn")

    walls = [
        wall("m2", "lower"), wall("m2"), wall("m1", "gable"), wall("a"), wall("c"), wall("b"),
        wall("d"), wall("b", side=None),
    ]  # fmt: skip
    got = se.half(walls)
    # The houses with a lower or gable wall are dealt apart from the rest, each in id order.
    assert got == {
        "m1": "dev",
        "m2": "heldout",
        "a": "dev",
        "b": "heldout",
        "c": "dev",
        "d": "heldout",
    }
    assert se.half(list(reversed(walls))) == got  # whatever the order they are given in
    real = se.half(se.drawn_walls())
    assert real["mo1224"] == "dev" and real["va1914"] == "heldout"
    assert sorted(real.values()).count("dev") - sorted(real.values()).count("heldout") in (0, 1, 2)


# ------------------------------------------------------------------ scoring


def house(**sides: dict[str, Any]) -> dict[str, Any]:
    """A read house of 6 m main eave whose sides hold what the test gives."""
    at = dict(NAMED)
    out = []
    for name, given in sides.items():
        values: dict[str, float | None] = dict.fromkeys(se.OWN)
        values.update(given.get("own", {}))
        out.append(
            {
                "side": name,
                "azimuth_deg": at[name],
                "width_m": 10.0,
                "grade_m": given.get("grade"),
                "levels": given.get("levels", []),
                "run_levels": given.get("runs", []),
                "own": values,
            }
        )
    return {
        "eave_main_m": 6.0,
        "levels": [[6.0, 20.0]],
        "sides": out,
        "seconds": {"derive": 1.0, "sides": 0.1},
    }


def test_a_wall_is_scored_on_its_side_under_every_setup() -> None:
    h = house(
        east={"own": {"edges_long": 3.0, "strip_low": 5.4}, "levels": [[3.0, 8.0], [6.0, 4.0]]},
        north={"own": {"edges_long": 6.0}, "grade": -1.0},
    )
    wing = se.Wall("w", "h", "east", "lower", 3.2, "drawn (printed)")
    row = se.wall_row(wing, h)
    assert row is not None and row["side"] == "east" and row["part"] == "lower"
    assert row["pct"][se.BUILDING] == pytest.approx(87.5)
    assert row["pct"]["edges_long"] == pytest.approx(-6.25)
    assert row["pct"]["strip_low"] == pytest.approx(68.75)
    assert row["pct"]["strip_low" + se.OTHER_LEVEL] == pytest.approx(87.5)  # within a level
    assert row["pct"]["edges_main"] == pytest.approx(87.5) and "edges_main" in row["refused"]
    assert "edges_long" not in row["refused"]
    assert row["nearest_level_pct"] == pytest.approx(-6.25)  # the 3 m level, not a candidate
    # A sloped side: every setup stands on that side's own ground.
    downhill = se.wall_row(se.Wall("n", "h", "north", "main", 7.0, "drawn"), h)
    assert downhill is not None and downhill["pct"][se.BUILDING] == pytest.approx(0.0)
    assert se.wall_row(se.Wall("s", "h", "south", "main", 6.0, "drawn"), h) is None
    assert se.wall_row(wing, {"refused": True, "code": "x"}) is None


def test_a_street_wall_takes_the_side_it_faces_and_its_part_from_the_drawings() -> None:
    h = house(east={"own": {"edges_long": 3.0}}, north={})
    seen = se.Wall("h-street", "h", None, "main", 3.1, "street (depth / foot)", 100.0)
    drawn = [se.Wall("h-east-wing", "h", "east", "lower", 3.2, "drawn")]
    row = se.wall_row(seen, h, drawn)
    assert row is not None and (row["side"], row["part"]) == ("east", "lower")
    assert se.wall_row(seen, h) is not None and se.wall_row(seen, h)["part"] == "main"  # type: ignore[index]
    # Two drawn walls of different parts on the side do not say which the picture shows.
    both = [*drawn, se.Wall("h-east-main", "h", "east", "main", 6.0, "drawn")]
    assert se.street_part(both, "h", "east") == "main"
    assert se.street_part(drawn, "h", "north") == "main"
    assert se.street_part(drawn, "other", "east") == "main"


def rows_of(*given: tuple[str, float, float]) -> list[dict[str, Any]]:
    """Rows of (part, the building's %, every other setup's %)."""
    return [
        {"part": part, "pct": {name: (b if name == se.BUILDING else o) for name in se.setups()}}
        for part, b, o in given
    ]


def test_the_tables_are_by_part_and_keep_the_sign() -> None:
    rows = rows_of(("main", 4.0, -2.0), ("main", -8.0, 12.0), ("lower", 90.0, 6.0))
    got = se.tables(rows)
    assert [t["setup"] for t in got["all"]] == se.setups()
    main = {t["setup"]: t for t in got["main"]}
    assert main[se.BUILDING]["n"] == 2 and main[se.BUILDING]["mean_abs_pct"] == pytest.approx(6.0)
    assert main[se.BUILDING]["mean_pct"] == pytest.approx(-2.0)
    assert main[se.BUILDING]["worst_pct"] == -8.0
    assert (main[se.BUILDING]["within_5"], main[se.BUILDING]["within_10"]) == (1, 2)
    assert (main["edges_long"]["within_5"], main["edges_long"]["within_10"]) == (1, 1)
    assert got["lower"][0]["n"] == 1 and got["gable"] == []
    assert "| building | 2 |" in "\n".join(se._table_md(got["main"]))


def test_the_population_counts_sides_read_refused_and_moved_and_the_one_level_houses() -> None:
    one = house(north={"own": {"edges_long": 6.1}}, east={"own": {"edges_long": 3.0}}, south={})
    two = house(north={"own": {"edges_long": 6.4}}, east={"own": {"edges_long": 7.6}})
    two["levels"] = [[3.0, 5.0], [6.0, 20.0]]
    got = se.population_summary(
        {"a": one, "b": two, "c": {"refused": True, "code": "x", "seconds": {}}}
    )
    assert (got["houses"], got["drafted"], got["refused"], got["one_level_houses"]) == (3, 2, 1, 1)
    assert got["sides"] == 5
    c = got["candidates"]["edges_long"]
    assert (c["read"], c["refused"]) == (4, 1)
    assert (c["apart_half_m"], c["other_level"], c["lower"], c["higher"]) == (2, 2, 1, 1)
    assert c["houses_with_other_level"] == 2
    assert (c["one_level_read"], c["one_level_same"], c["one_level_other"]) == (2, 1, 1)
    assert c["one_level_worst_m"] == pytest.approx(3.0)
    assert got["candidates"]["strip_low"]["read"] == 0
    assert got["seconds_derive"] == {"median": 1.0, "p95": 1.0, "max": 1.0}
    assert "| edges_long | 4 | 1 |" in se.population_markdown({"summary": got})


def population(same: int, read_: int, other: int = 0) -> dict[str, Any]:
    c = {"one_level_same": same, "one_level_read": read_, "one_level_other": other}
    return {"candidates": dict.fromkeys(se.OWN, c)}


def test_the_adopt_rule_needs_the_lower_walls_fixed_the_main_walls_kept_and_level_houses_left() -> (
    None
):
    good = rows_of(("lower", 90.0, 6.0), ("main", 4.0, 4.5), ("main", -3.0, -3.5))
    got = se.adopt(good, good, population(96, 100))
    assert got["choice"] == se.setups()[1]
    assert all(v["passes"] for v in got["setups"].values())
    # A lower wall left over 10 % is not fixed, however much closer it is.
    far = rows_of(("lower", 90.0, 11.0), ("main", 4.0, 4.0))
    assert se.adopt(good, far, population(96, 100))["choice"] is None
    # A lower wall no closer than the building's is not fixed either.
    worse = rows_of(("lower", 5.0, 6.0), ("main", 4.0, 4.0))
    assert se.adopt(good, worse, population(96, 100))["choice"] is None
    # One main wall 3 points worse fails; so does a mean a point worse.
    one_bad = rows_of(("lower", 90.0, 6.0), ("main", 4.0, 7.5), ("main", 4.0, 0.0))
    assert se.adopt(good, one_bad, population(96, 100))["setups"]["edges_long"]["main"] is False
    all_worse = rows_of(("lower", 90.0, 6.0), ("main", 4.0, 5.5), ("main", 4.0, 5.5))
    assert se.adopt(good, all_worse, population(96, 100))["setups"]["edges_long"]["main"] is False
    # The development half failing fails the setup though the held-out half passes.
    assert se.adopt(far, good, population(96, 100))["choice"] is None
    # No lower wall held out: nothing is shown, so nothing is adopted.
    none = se.adopt(good, rows_of(("main", 4.0, 4.0)), population(96, 100))
    assert none["choice"] is None and none["setups"]["edges_long"]["lower"] is None
    # Level houses: always-on needs 95 % of their sides the same; the rule setup only changes
    # the sides it reads a level apart.
    moved = se.adopt(good, good, population(90, 100, other=2))
    assert moved["setups"]["edges_long"]["level_houses"] is False
    assert moved["setups"]["edges_long" + se.OTHER_LEVEL]["level_houses"] is True
    assert moved["choice"] == "edges_median" + se.OTHER_LEVEL
    assert se.adopt(good, good, population(90, 100, other=6))["choice"] is None


# ------------------------------------------------------------------ the stages


def test_two_runs_are_the_same_but_for_their_seconds() -> None:
    a = {"houses": {"h": {"seconds": {"derive": 1.0}, "eave_main_m": 6.0}}, "rows": [1, 2],
         "summary": {"seconds_derive": {"median": 1.0}, "drafted": 3}}  # fmt: skip
    b = json.loads(json.dumps(a))
    b["houses"]["h"]["seconds"]["derive"] = 9.0
    b["summary"]["seconds_derive"]["median"] = 9.0
    assert se.same_run(a, b)
    b["houses"]["h"]["eave_main_m"] = 6.01
    assert not se.same_run(a, b)
    c = json.loads(json.dumps(a))
    c["summary"]["drafted"] = 4
    assert not se.same_run(a, c)


@pytest.fixture
def stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The walls stage over two synthetic houses, one in each half, with no stored data."""
    walls = [
        se.Wall("m1-east-wing", "m1", "east", "lower", 3.1, "drawn (printed)"),
        se.Wall("m1-north", "m1", "north", "main", 6.1, "drawn (printed)"),
        se.Wall("m2-east-wing", "m2", "east", "lower", 3.1, "drawn (printed)"),
        se.Wall("m2-north", "m2", "north", "main", 6.1, "drawn (printed)"),
    ]
    read_houses: list[str] = []

    def houses_for(mine: Any, points_dir: Path, settings: Settings) -> dict[str, Any]:
        names = sorted({w.house for w in mine})
        read_houses.extend(names)
        return {name: read(winged_house()) for name in names}

    monkeypatch.setattr(se, "truth_walls", lambda run=None: walls)
    monkeypatch.setattr(se, "_houses_for", houses_for)
    monkeypatch.setattr(se, "_read_for_test", read_houses, raising=False)
    return tmp_path


def test_the_development_half_is_scored_and_the_held_out_half_waits_for_a_freeze(
    stage: Path,
) -> None:
    root = stage / "v1"
    assert se.main(["walls", "--half", "dev", "--root", str(root), "--out", str(root / "dev")]) == 0
    doc = json.loads((root / "dev" / "walls.json").read_text())
    assert [r["wall"] for r in doc["rows"]] == ["m1-east-wing", "m1-north"]
    assert doc["halves"] == {"m1": "dev", "m2": "heldout"} and list(doc["houses"]) == ["m1"]
    assert se._read_for_test == ["m1"]  # type: ignore[attr-defined]  # the other house was not read
    lower = {t["setup"]: t for t in doc["tables"]["lower"]}
    assert lower[se.BUILDING]["mean_abs_pct"] > 80 and lower["edges_long"]["mean_abs_pct"] < 6
    assert "## Walls under a lower eave" in (root / "dev" / "walls.md").read_text()
    held = ["walls", "--half", "heldout", "--root", str(root), "--out", str(root / "held")]
    assert se.main(held) == 2 and not (root / "held").exists()
    # A freeze made on another rule does not open it.
    root.mkdir(exist_ok=True)
    (root / "frozen.json").write_text(json.dumps({"rule_sha256": "0" * 64}))
    assert se.main(held) == 2
    (root / "frozen.json").write_text(json.dumps({"rule_sha256": se.rule_hash()}))
    assert se.main(held) == 0
    rows = json.loads((root / "held" / "walls.json").read_text())["rows"]
    assert [r["wall"] for r in rows] == ["m2-east-wing", "m2-north"]


def test_a_freeze_is_made_once_on_committed_code_with_the_rule_and_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {"status": " M evals/side_eaves.py\n", "rev-parse": "abc123\n"}

    def git(cmd: list[str], **kw: Any) -> Any:
        return type("Done", (), {"stdout": answers[cmd[1]]})()

    monkeypatch.setattr(subprocess, "run", git)
    args = ["freeze", "--root", str(tmp_path), "--note", "seen before"]
    assert se.main(args) == 2 and not (tmp_path / "frozen.json").exists()  # uncommitted
    answers["status"] = ""
    assert se.main(args) == 0
    frozen = json.loads((tmp_path / "frozen.json").read_text())
    assert frozen["commit"] == "abc123" and frozen["rule_sha256"] == se.rule_hash()
    assert frozen["rule"] == json.loads(json.dumps(se.RULE)) and frozen["note"] == "seen before"
    assert len(frozen["walls_sha256"]) == 64
    assert se.main(args) == 2  # already frozen
    # The rule's hash moves with any of its numbers.
    monkeypatch.setitem(se.RULE, "first_pct", 11.0)
    assert se.rule_hash() != frozen["rule_sha256"]


def test_the_report_applies_the_adopt_rule_to_the_three_runs(stage: Path) -> None:
    root = stage / "v1"
    root.mkdir()
    (root / "frozen.json").write_text(json.dumps({"rule_sha256": se.rule_hash()}))
    for half in se.HALVES:
        assert (
            se.main(["walls", "--half", half, "--root", str(root), "--out", str(root / half)]) == 0
        )
    pop = {"summary": population(99, 100)}
    (root / "pop").mkdir()
    (root / "pop" / "population.json").write_text(json.dumps(pop))
    args = ["report", "--root", str(root), "--out", str(root / "report")]
    args += ["--dev", str(root / "dev"), "--heldout", str(root / "heldout")]
    args += ["--population", str(root / "pop")]
    assert se.main(args) == 0
    doc = json.loads((root / "report" / "report.json").read_text())
    assert set(doc["tables"]) == {"dev", "heldout", "both"}
    assert doc["tables"]["both"]["all"][0]["n"] == 4
    # On this house the wing's eave is the whole east side: the first candidate fixes it.
    assert doc["adopt"]["choice"] == "edges_median"
    assert se.main(["compare", "--out", str(root / "dev"), "--other", str(root / "dev")]) == 0
    assert se.main(["compare", "--out", str(root / "dev"), "--other", str(root / "heldout")]) == 1
