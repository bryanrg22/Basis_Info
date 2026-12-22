"""``evals.ruler_gap`` (EVAL_REPORT 204): the harness that asks whether the gap between a wall
photo's own shape and the two dimensions given tells a right wall from a wrong one, on walls
whose answer is worked out by hand. No stored house, no photo, no model."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from pathlib import Path
from typing import Any

import pytest

from basis.geo import facade as fc
from evals import ruler_gap as rg
from evals.wall_photo_no_lens import photographed

FT = rg.FT_M
SIDES = {"north": 40.0, "east": 25.0, "south": 40.0, "west": 25.0}


@pytest.fixture(autouse=True)
def _no_verification_tree_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test's run leaves no link in a developer's private verification tree."""
    monkeypatch.delenv("BASIS_EVAL_DATA_DIR", raising=False)


def placed(turn: float = 0.0, *, height_ft: float = 10.0, **over: Any) -> rg.Placed:
    """A 40 x 10 ft wall photographed with no noise; ``height_ft`` is the height given."""
    L, H = 40.0 * FT, 10.0 * FT
    at, camera = photographed(L, H, turn, 4.0, 26.0)
    fields: dict[str, Any] = {
        "part": "drawn dev",
        "source": "drawn",
        "house": "a",
        "wall": "a-north",
        "photo": f"26 mm, turn {turn:g}, pitch 4",
        "whole_side": True,
        "camera": camera,
        "quad": fc.Quad(at(0, 0), at(L, 0), at(L, H), at(0, H)),
        "length_ft": 40.0,
        "height_ft": height_ft,
        "own_side": "north",
        "sides_ft": SIDES,
    }
    return rg.Placed(**(fields | over))


def by_kind(cases: list[rg.Case]) -> dict[tuple[str, str], rg.Case]:
    return {(c.kind, c.given): c for c in cases}


@pytest.mark.parametrize("turn", [0, 20, 50])
def test_the_gap_of_each_case_is_the_one_worked_out_by_hand(turn: float) -> None:
    """The gap is (length given / own length) x (own height / height given) - 1."""
    got = by_kind(rg.cases_of(placed(turn)))
    assert got[("right", "its own length")].gap_pct == pytest.approx(0.0, abs=1e-6)
    assert got[("wrong", "the south side's length")].gap_pct == pytest.approx(0.0, abs=1e-6)
    for side in ("east", "west"):
        wrong = got[("wrong", f"the {side} side's length")]
        assert wrong.gap_pct == pytest.approx(-37.5, abs=1e-6)
        assert wrong.length_off_pct == pytest.approx(-37.5)
    assert ("wrong", "the north side's length") not in got
    assert got[("right, lidar width", "its own side's lidar width")].gap_pct == pytest.approx(0.0)
    # One end moved in by a fifth: the photo's wall is 32 ft long, so 40 ft is a quarter long.
    assert got[("end in", "20%")].gap_pct == pytest.approx(25.0, abs=1e-6)
    assert got[("end in", "5%")].gap_pct == pytest.approx(100 / 0.95 - 100, abs=1e-6)
    # The eave taken a fifth low: the photo's own height for 40 ft is 8 ft.
    assert got[("eave low", "20%")].gap_pct == pytest.approx(-20.0, abs=1e-6)


def test_a_height_given_wrong_moves_the_gap_the_other_way() -> None:
    got = by_kind(rg.cases_of(placed(30, height_ft=12.5)))
    assert got[("right", "its own length")].gap_pct == pytest.approx(-20.0, abs=1e-6)


def test_a_misread_lens_shows_only_on_a_turned_wall() -> None:
    at, camera = photographed(40 * FT, 10 * FT, 0, 0, 26.0)
    quad = fc.Quad(at(0, 0), at(40 * FT, 0), at(40 * FT, 10 * FT), at(0, 10 * FT))
    flat = by_kind(rg.cases_of(placed(camera=camera, quad=quad)))
    turned = by_kind(rg.cases_of(placed(50)))
    for kind in ("lens long", "lens short"):
        assert flat[(kind, "10%")].gap_pct == pytest.approx(0.0, abs=1e-6)
        assert abs(turned[(kind, "10%")].gap_pct or 0.0) > 2
    # A longer lens than the true one flattens the turn away: the length reads short.
    assert (turned[("lens long", "10%")].gap_pct or 0) * (
        turned[("lens short", "10%")].gap_pct or 0
    ) < 0


def test_the_misread_lens_is_a_tenth_longer_and_shorter() -> None:
    seen: list[float] = []
    p = placed(50)
    real = fc.measure

    def spy(camera: fc.Camera, *a: Any, **k: Any) -> fc.Facade:
        seen.append(fc.focal_from_fov(camera) or 0.0)
        return real(camera, *a, **k)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(rg.fc, "measure", spy)
        rg.cases_of(p)
    true = fc.focal_from_fov(p.camera) or 0.0
    assert sorted({round(f / true, 6) for f in seen}) == [0.9, 1.0, 1.1]


def test_a_wall_that_is_part_of_its_side_is_wrong_for_every_side() -> None:
    p = placed(whole_side=False, sides_ft=SIDES | {"north": 60.0})
    got = by_kind(rg.cases_of(p))
    part = got[("whole side for a part", "the whole side's length")]
    assert part.gap_pct == pytest.approx(50.0, abs=1e-6)
    assert not any(kind == "right, lidar width" for kind, _ in got)
    assert sum(kind == "wrong" for kind, _ in got) == 3


def test_the_corners_error_is_the_photos_own_height_under_three_pixels() -> None:
    p = placed(20)
    want = fc.measure(p.camera, p.quad, 40 * FT).expected_error_pct["height"]
    got = by_kind(rg.cases_of(p))
    assert got[("right", "its own length")].corners_pct == pytest.approx(want)
    assert want > 0


def test_no_lens_and_a_refusal_are_not_known_gaps() -> None:
    p = placed(20)
    blind = rg.put(
        p, "right", "x", 40.0, camera=fc.Camera(p.camera.width_px, p.camera.height_px, None)
    )
    assert blind.gap_pct is None and blind.refused == "no lens"
    tiny = fc.Quad((0, 100), (50, 100), (50, 50), (0, 50))
    refused = rg.put(p, "right", "x", 40.0, quad=tiny)
    assert refused.gap_pct is None and refused.refused == "BASIS-GEO-023"
    assert rg.flags({"over_pct": 5}, blind) is None
    assert rg.tally({"over_pct": 5}, [blind, refused]) == (0, 0)


def case(kind: str, gap: float | None, **over: Any) -> rg.Case:
    fields: dict[str, Any] = {
        "part": "drawn dev", "source": "drawn", "house": "a", "wall": "a-north",
        "whole_side": True, "photo": "26 mm, turn 0, pitch 0", "kind": kind, "given": "x",
        "refused": None, "gap_pct": gap, "length_off_pct": gap, "corners_pct": 1.0,
    }  # fmt: skip
    return rg.Case(**(fields | over))


def test_a_line_marks_over_it_on_either_side_and_not_at_it() -> None:
    line = {"over_pct": 10}
    marked = [rg.flags(line, case("right", g)) for g in (10.0, 10.01, -10.0, -10.01, 0.0)]
    assert marked == [False, True, False, True, False]
    wide = {"over_pct": 10, "or_corners_times": 2}
    assert rg.flags(wide, case("right", 14.0, corners_pct=7.0)) is False
    assert rg.flags(wide, case("right", 14.1, corners_pct=7.0)) is True
    assert rg.flags(wide, case("right", 10.5, corners_pct=1.0)) is True


RULE: dict[str, Any] = {
    "candidates": {"10 %": {"over_pct": 10}},
    "pass": {"right_marked_at_most": 0.1, "wrong_marked_at_least": 2 / 3},
}


@pytest.mark.parametrize(
    ("right_marked", "wrong_marked", "passes"),
    [(1, 20, True), (2, 20, False), (1, 19, False), (0, 30, True)],
)
def test_the_pass_line(right_marked: int, wrong_marked: int, passes: bool) -> None:
    """At most 1 in 10 right walls and at least 2 in 3 wrong ones, both met at the line."""
    cases = [case("right", 20.0 if i < right_marked else 1.0) for i in range(10)]
    cases += [case("wrong", 20.0 if i < wrong_marked else 1.0) for i in range(30)]
    got = rg.verdict(RULE, RULE["candidates"]["10 %"], cases)
    assert got == {"right": (right_marked, 10), "wrong": (wrong_marked, 30), "passes": passes}


def test_nothing_passes_with_no_right_or_no_wrong_case() -> None:
    line = RULE["candidates"]["10 %"]
    assert rg.verdict(RULE, line, [case("wrong", 20.0)])["passes"] is False
    assert rg.verdict(RULE, line, [case("right", 1.0)])["passes"] is False


def test_the_score_keeps_the_parts_apart_and_counts_the_kinds() -> None:
    cases = [
        case("right", 1.0),
        case("wrong", -50.0),
        case("wrong", 3.0, length_off_pct=-4.0),
        case("wrong", 9.0, length_off_pct=12.0, whole_side=False),
        case("end in", 11.0, given="5%"),
        case("right", 2.0, part="real", source="engineer", house="b", wall="b-east"),
        case("right", 30.0, part="real", source="m, repeat 1", house="b", wall="b-east"),
        case("right", None, part="real", source="m, repeat 2", house="b", wall="b-east",
             refused="BASIS-GEO-025"),
    ]  # fmt: skip
    got = rg.score(RULE, cases)
    assert list(got) == ["drawn dev", "real, engineer", "real, m"]
    drawn = got["drawn dev"]["candidates"]["10 %"]
    assert drawn["right"] == (0, 1) and drawn["wrong"] == (1, 3)
    assert drawn["kinds"]["wrong, length over 10 % off"] == (1, 2)
    assert drawn["kinds"]["wrong, length within 10 %"] == (0, 1)
    assert drawn["kinds"]["wrong, wall is a part"] == (0, 1)
    assert drawn["kinds"]["end in 5%"] == (1, 1)
    assert drawn["missed_wrong_length_off_pct"] == {"median": 8.0, "p90": 12.0, "worst": 12.0}
    model = got["real, m"]
    assert model["placings"] == 2 and model["refused"] == 1 and model["houses"] == 1
    assert model["candidates"]["10 %"]["right"] == (1, 1)


def test_the_frontier_is_the_best_line_that_marks_few_enough_right_walls() -> None:
    right = [case("right", float(g)) for g in range(1, 11)]  # 1 to 10 %
    wrong = [case("wrong", float(g)) for g in (3, 9, 9.4, 20, 30)]
    got = rg.frontier([*right, *wrong], 0.1)
    # At 9 % one right wall in ten is over the line; the wrong ones over it are 9.4, 20, 30.
    assert got == {"over_pct": 9.0, "or_corners_times": 0.0, "right": 0.1, "wrong": 0.6}
    # Noisy right walls: a multiple of the corners' error tells them from the wrong ones.
    noisy = [case("right", 12.0, corners_pct=6.0) for _ in range(5)]
    sharp = [case("wrong", 8.0, corners_pct=1.0) for _ in range(5)]
    best = rg.frontier([*noisy, *sharp], 0.0)
    assert best is not None and best["wrong"] == 1.0 and best["or_corners_times"] == 2.0
    assert rg.frontier(right, 0.1) is None


def test_the_range_by_house_needs_ten_houses_and_holds_the_share() -> None:
    line = {"over_pct": 10}
    few = [case("right", 20.0, house=str(i)) for i in range(9)]
    assert rg.house_range(line, few, "right") is None
    many = [case("right", 20.0 if i % 2 else 1.0, house=str(i)) for i in range(40)]
    found = rg.house_range(line, many, "right")
    assert found is not None and 0.3 < found[0] < 0.5 < found[1] < 0.7
    same = [case("right", 20.0, house=str(i)) for i in range(12)]
    assert rg.house_range(line, same, "right") == (1.0, 1.0)


def test_the_drawn_photographs_cover_the_grid_and_repeat() -> None:
    a = rg.drawn_cases(rg.DRY_HOUSE, "drawn dev")
    assert a == rg.drawn_cases(rg.DRY_HOUSE, "drawn dev")
    views = len(rg.LENSES_35MM) * len(rg.TURNS_DEG) * len(rg.PITCHES_DEG)
    kinds: dict[str, int] = {}
    for c in a:
        kinds[c.kind] = kinds.get(c.kind, 0) + 1
    assert kinds["right"] == kinds["porch post"] == 4 * views
    assert kinds["wrong"] == 3 * 4 * views
    assert kinds["end in"] == kinds["eave low"] == len(rg.SHARES) * 4 * views
    widths = {round(c.length_off_pct or 0, 1) for c in a if c.kind == "right, lidar width"}
    assert widths == set(rg.WIDTH_ERRORS_PCT)


def test_the_height_given_is_wrong_by_the_measured_errors() -> None:
    """Nearly square on, the right wall's gap is the height's own error turned round, give or
    take the corners' noise; with no error it is the noise alone."""

    def flat(errors: tuple[float, ...]) -> list[float]:
        return [
            c.gap_pct or 0.0
            for c in rg.drawn_cases(rg.DRY_HOUSE, "drawn dev", errors)
            if c.kind == "right" and c.photo.startswith("26 mm, turn 0,")
        ]

    assert max(abs(g) for g in flat((0.0,))) < 6
    low = flat((-19.2,))  # the height given is 19.2 % under the wall's
    assert all(abs(g - (100 / 0.808 - 100)) < 7 for g in low)


def test_the_post_is_taken_where_it_stands_against_the_wall() -> None:
    """Worked out by hand for a level camera: the sight line past a post 2 m in front of the
    wall's end meets the wall ``2 x (eye - end) / (eye's distance - 2)`` short of the end."""
    got = {
        c.photo: c
        for c in rg.drawn_cases(rg.DRY_HOUSE, "drawn dev", (0.0,), 0.0)
        if c.kind == "porch post" and c.wall == "invented-north"
    }
    L, w, h = 40 * FT, 1024, 768
    for lens, turn in ((26, 0), (26, 45), (50, 60)):
        c = got[f"{lens} mm, turn {turn}, pitch 0"]
        f = w / 2 / math.tan(math.atan(w / math.hypot(w, h) * math.hypot(36, 24) / 2 / lens))
        far = L / 0.7 * f / w
        x, z = L / 2 + far * math.sin(math.radians(turn)), far * math.cos(math.radians(turn))
        seen = L - rg.POST_M * (x - L) / (z - rg.POST_M)
        assert c.gap_pct == pytest.approx(100 * (L / seen - 1), abs=0.01), (lens, turn)


def test_photographed_puts_a_nearer_point_farther_from_the_centre() -> None:
    at, camera = photographed(12.0, 3.0, 0, 0, 26.0)
    wall, near = at(12.0, 3.0), at(12.0, 3.0, 2.0)
    assert near[0] > wall[0] > camera.width_px / 2 and near[1] < wall[1]
    assert at(6.0, 1.5, 2.0) == pytest.approx(at(6.0, 1.5))


def test_the_heights_errors_are_section_199s_main_walls() -> None:
    assert len(rg.HEIGHT_ERRORS_PCT) == 16
    report = Path(__file__).parents[4] / "docs/review_2026-10-15/EVAL_REPORT.md"
    text = report.read_text(encoding="utf-8")
    table = text.split("### 199.4 Wall by wall", 1)[1].split("\n\n* ", 1)[0]
    rows = [r.split("|") for r in table.splitlines() if "| main |" in r]
    assert [float(r[7]) for r in rows] == list(rg.HEIGHT_ERRORS_PCT)


def test_the_halves_are_by_house() -> None:
    names = [f"h{i:03d}" for i in range(1, 200)]
    halves = [rg.split_of(n) for n in names]
    assert set(halves) == {"dev", "held"} and 70 < halves.count("dev") < 130
    assert all(
        (rg.split_of(n) == "dev") == (int(hashlib.sha256(n.encode()).hexdigest()[:2], 16) % 2 == 0)
        for n in names
    )


def test_a_side_with_no_height_above_its_ground_is_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Ruler:
        def __init__(self, width: float, height: float) -> None:
            self.width_ft, self.height_ft = width, height

    class House:
        shell = {"any": 1}
        structure = None

    class Empty(House):
        shell = None

    dev = [n for n in (f"h{i:03d}" for i in range(50)) if rg.split_of(n) == "dev"]
    held = next(n for n in (f"h{i:03d}" for i in range(50)) if rg.split_of(n) == "held")
    monkeypatch.setattr(
        rg.dsc, "load_houses",
        lambda: {dev[0]: House(), dev[1]: Empty(), dev[2]: House(), held: House()},
    )  # fmt: skip
    monkeypatch.setattr(
        rg.md, "side_rulers",
        lambda source: "refused"
        if source.gather_id == dev[2]
        else {"north": Ruler(40, 10), "south": Ruler(40, -0.8), "east": Ruler(25, 0)},
    )  # fmt: skip
    assert rg.shell_sides("dev") == {dev[0]: {"north": (40.0, 10.0)}}
    assert list(rg.shell_sides("held")) == [held]


def _repo(tmp_path: Path) -> Path:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=tmp_path, check=True, capture_output=True,
        )  # fmt: skip

    path = tmp_path / "rule.json"
    git("init")
    path.write_text(rg.FROZEN.read_text(encoding="utf-8"), encoding="utf-8")
    assert rg.frozen_ok(path) is False  # written, not committed
    (tmp_path / ".gitignore").write_text("rule.json\n", encoding="utf-8")
    assert rg.frozen_ok(path) is False  # ignored, so git status says nothing of it
    (tmp_path / ".gitignore").unlink()
    git("add", "rule.json")
    assert rg.frozen_ok(path) is False  # staged, not committed
    git("commit", "-m", "rule")
    return path


def test_the_held_out_part_waits_for_the_committed_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(rg, "shell_sides", lambda split: pytest.fail("the houses were read"))
    path = _repo(tmp_path)
    assert rg.frozen_ok(path) is True
    path.write_text(path.read_text(encoding="utf-8").replace("0.1", "0.2"), encoding="utf-8")
    assert rg.frozen_ok(path) is False
    args = ["--part", "held", "--out", str(tmp_path / "out"), "--rule", str(path)]
    assert rg.main(args) == 2
    assert "refused" in capsys.readouterr().out and not (tmp_path / "out").exists()
    assert rg.frozen_ok(tmp_path / "missing.json") is False


def test_the_frozen_rule_is_the_one_the_report_states() -> None:
    rule = rg.load_rule()
    assert rule["pass"] == {
        "right_marked_at_most": 0.1,
        "wrong_marked_at_least": pytest.approx(2 / 3),
    }
    assert rule["candidates"]["10 %"] == {"over_pct": 10}
    assert len(rule["candidates"]) == 8


def test_the_dry_run_writes_its_tables(tmp_path: Path) -> None:
    out = tmp_path / "run"
    assert rg.main(["--dry-run", "--out", str(out)]) == 0
    doc = json.loads((out / "ruler_gap.json").read_text(encoding="utf-8"))
    ten = doc["scored"]["drawn dev"]["candidates"]["10 %"]
    # A rectangle: of a wall's three other sides one is its own length again.
    assert ten["wrong"][0] / ten["wrong"][1] == pytest.approx(2 / 3, abs=0.08)
    assert (
        ten["kinds"]["wrong, length over 10 % off"][0]
        >= 0.97 * (ten["kinds"]["wrong, length over 10 % off"][1])
    )
    text = (out / "ruler_gap.md").read_text(encoding="utf-8")
    assert "| 10 % |" in text and "26 mm, turn 45" in text
    assert not math.isnan(doc["scored"]["drawn dev"]["right_gap_abs_pct"]["worst"])


def test_the_command_passes_on_the_noise_and_the_height_it_is_given(tmp_path: Path) -> None:
    def worst(*more: str) -> float:
        out = tmp_path / ("run" + "".join(more))
        assert rg.main(["--dry-run", "--out", str(out), *more]) == 0
        doc = json.loads((out / "ruler_gap.json").read_text(encoding="utf-8"))
        return float(doc["scored"]["drawn dev"]["right_gap_abs_pct"]["worst"])

    assert worst("--exact-height", "--noise-px", "0") == pytest.approx(0.0, abs=1e-6)
    assert worst("--noise-px", "0") == pytest.approx(100 / 0.808 - 100, abs=1e-6)
    assert worst("--exact-height") > 1


def test_the_held_out_run_reads_the_held_out_houses_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(rg, "frozen_ok", lambda _: True)
    monkeypatch.setattr(rg, "real", lambda *_: pytest.fail("the real placings are development"))
    monkeypatch.setattr(rg, "shell_sides", lambda split: asked.append(split) or rg.DRY_HOUSE)
    out = tmp_path / "held"
    args = ["--part", "held", "--exact-height", "--noise-px", "0", "--out", str(out)]
    assert rg.main(args) == 0 and asked == ["held"]
    scored = json.loads((out / "ruler_gap.json").read_text(encoding="utf-8"))["scored"]
    assert list(scored) == ["drawn held"]
    assert scored["drawn held"]["right_gap_abs_pct"]["worst"] == pytest.approx(0.0, abs=1e-6)


def test_a_real_placing_needs_a_lens_a_wall_and_a_lidar_height(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace as NS

    quad = placed().quad
    facade = NS(id="hx-north", house="hx", length=NS(ft=16.0))
    lost = NS(id="hy-north", house="hy", length=NS(ft=16.0))
    lens = NS(id="p1", width_px=1000, height_px=800, hfov_deg=60.0)
    blind = NS(id="p2", width_px=1000, height_px=800, hfov_deg=None)
    draft, none = NS(wall=quad), NS(wall=None)
    pairs = [
        NS(source="engineer", facade=facade, photo=lens, draft=draft),
        NS(source="engineer", facade=facade, photo=blind, draft=draft),
        NS(source="engineer", facade=facade, photo=lens, draft=none),
        NS(source="engineer", facade=lost, photo=lens, draft=draft),
    ]
    monkeypatch.setattr(rg.ft, "load_all", lambda _: [facade, lost])
    monkeypatch.setattr(rg.rulers, "pairs", lambda *_: pairs)
    monkeypatch.setattr(
        rg.rulers, "houses",
        lambda *_: {
            "hx": NS(eave_ft=10.0, sides=[("north", 0.0, 12.192, 1), ("east", 90.0, 7.62, 1)]),
            "hy": NS(eave_ft=None, sides=[]),
        },
    )  # fmt: skip
    got = rg.real(None, tmp_path, tmp_path)
    assert len(got) == 1
    (p,) = got
    assert (p.wall, p.photo, p.own_side, p.whole_side) == ("hx-north", "p1", "north", False)
    assert p.sides_ft == {"north": pytest.approx(40.0), "east": pytest.approx(25.0)}
    assert (p.length_ft, p.height_ft, p.camera.hfov_deg) == (16.0, 10.0, 60.0)
