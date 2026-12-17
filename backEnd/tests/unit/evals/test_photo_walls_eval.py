"""evals.photo_walls (EVAL_REPORT 180): the street side, the client tie and the tied side as a
ruler, scored on synthetic inputs. A labelled side right is right, a wrong label is wrong, a
corner is refused; a model's elevation of the main house ties its photos and another building's
ties none; a synthetic wall photographed by a pinhole camera measures back to its drawing under
the tied side's own height. No photo, no model, no lidar file."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from evals import photo_walls as ev

from .test_measure_facade_rulers import EAVE_FT, LENGTH_FT, pair
from .test_measure_m3 import FT

HOUSE = [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)]


def case(camera: list[float] | None, facing: float | None = 180.0) -> dict[str, object]:
    return {
        "house": "zz",
        "camera_local_m": camera,
        "seen": {"facing_deg": facing},
        "shell": {"roof_outline_m": HOUSE},
    }


def test_every_method_right_on_a_camera_square_on() -> None:
    rows = {r.method: r for r in ev.street_rows(case([10.0, -25.0]), {"side": "south"})}
    assert set(rows) == set(ev.STREET_METHODS)
    assert rows["none"].outcome == "refused"
    assert all(rows[m].outcome == "right" for m in ("centre", "pin", "ray"))


def test_a_wrong_label_scores_wrong_and_no_label_is_not_scored() -> None:
    rows = {r.method: r for r in ev.street_rows(case([10.0, -25.0]), {"side": "north"})}
    assert rows["centre"].outcome == "wrong"
    rows = {r.method: r for r in ev.street_rows(case([10.0, -25.0]), None)}
    assert rows["centre"].outcome == "tied, no truth" and rows["none"].outcome == "no truth"
    summary = {s["method"]: s for s in ev.street_summary(list(rows.values()))}
    assert summary["centre"]["labelled"] == 0 and summary["centre"]["tied_unlabelled"] == 1


def test_a_corner_camera_is_refused_and_a_missing_one_counts_as_refused() -> None:
    rows = {r.method: r for r in ev.street_rows(case([35.0, -20.0]), {"side": "south"})}
    assert rows["centre"].outcome == "refused" and rows["centre"].code is not None
    rows = {r.method: r for r in ev.street_rows(case(None, None), {"side": "south"})}
    assert all(r.outcome == "refused" for r in rows.values())


def test_the_file_names_tie_with_the_front_and_none_without() -> None:
    photos = {"04_Property Front.JPG": "south", "06_Property Left Side.JPG": "west",
              "09_AC Condenser.JPG": None}  # fmt: skip
    got = ev.run_client({"client": {"front": "south", "photos": photos}}, HOUSE, None)
    summary = {s["reader"]: s for s in got["summary"]}
    today = summary["file names, no street picture (the product today)"]
    assert (today["right"], today["untied"], today["untied (right)"]) == (0, 2, 1)
    assert (summary["file names"]["right"], summary["file names"]["untied (right)"]) == (2, 1)


def test_a_models_elevations_tie_the_main_house_only() -> None:
    photos = {"a.jpg": "south", "b.jpg": "west", "c.jpg": "north", "d.jpg": None}
    front = ev.pw.StreetSide("south", 180.0, 180.0, 0.0, 25.0)
    answer = {
        "repeat": 2,
        "files": list(photos),
        "elevations": [
            {"building": "Main House", "side": "front", "image_indices": [1, 2]},
            {"building": "main house", "side": "left", "image_indices": [2]},
            {"building": "garage wing", "side": "rear", "image_indices": [3]},
            {"building": "main house", "side": "other", "image_indices": [4]},
            {"building": "main house", "side": "rear", "image_indices": [9]},  # no such image
        ],
    }
    ties = {t.photo: t for t in ev.elevation_ties("m", answer, HOUSE, photos, front, "main house")}
    assert ties["a.jpg"].outcome == "right" and ties["a.jpg"].repeat == 2
    assert ties["b.jpg"].sides == ("south", "west") and ties["b.jpg"].outcome == "corner"
    assert ties["c.jpg"].outcome == "untied"  # the garage wing's rear is not the house's
    assert ties["d.jpg"].outcome == "untied (right)"


@pytest.mark.parametrize(
    ("sides", "truth", "outcome"),
    [
        ((), None, "untied (right)"),
        (("east",), None, "tied a detail view"),
        ((), "east", "untied"),
        (("east",), "east", "right"),
        (("east", "north"), "east", "corner"),
        (("west",), "east", "wrong"),
    ],
)
def test_every_photo_outcome(sides: tuple[str, ...], truth: str | None, outcome: str) -> None:
    assert ev._photo_outcome(sides, truth) == outcome


def tied_house(eave_ft: float = EAVE_FT, grade_m: float | None = None) -> ev.TiedHouse:
    # The synthetic facade is the west wall, 40 ft: a house 25 ft east-west by 40 north-south.
    walls = ((0.0, 0.0), (25.0 * FT, 0.0), (25.0 * FT, LENGTH_FT * FT), (0.0, LENGTH_FT * FT))
    return ev.TiedHouse(eave_ft * FT, walls, {"west": grade_m})


def test_the_tied_sides_height_measures_the_drawing_back_and_the_width_agrees() -> None:
    rows = {r.ruler: r for r in ev.ruler_rows([pair()], {"zz0001": tied_house()})}
    assert set(rows) == set(ev.RULERS)
    height = rows["tied.height"]
    assert height.refused is None and height.tied_side == "west"
    assert height.tied_width_ft == pytest.approx(LENGTH_FT)
    assert all(abs(v) < 1e-4 for v in height.pct.values()), height.pct
    assert height.agrees is True and height.gap_pct == pytest.approx(0.0, abs=1e-4)
    assert set(height.matched_sides) == {"east", "west"}  # a rectangle's opposite sides
    assert rows["tied.width"].refused is None
    assert abs(rows["tied.width"].pct["eave_height_ft"]) < 1e-4
    assert rows["eave"].pct == pytest.approx(height.pct)


def test_a_side_on_lower_ground_sizes_the_photo_by_its_own_height() -> None:
    # The west side's ground 0.6 m below the building's: its wall is taller than the eave by it.
    rows = {r.ruler: r for r in ev.ruler_rows([pair()], {"zz0001": tied_house(grade_m=-0.6)})}
    assert rows["tied.height"].tied_height_ft == pytest.approx(EAVE_FT + 0.6 / FT)
    grown = (EAVE_FT + 0.6 / FT) / EAVE_FT * 100 - 100
    assert rows["tied.height"].pct["eave_height_ft"] == pytest.approx(grown, abs=1e-3)
    assert abs(rows["eave"].pct["eave_height_ft"]) < 1e-4  # the building's eave is the drawing


def test_no_lidar_refuses_every_ruler() -> None:
    rows = ev.ruler_rows([pair()], {"zz0001": ev.TiedHouse(None, (), note="no lidar points")})
    assert all(r.refused is not None and "no lidar" in r.refused for r in rows)
    assert all(s["measured"] == 0 for s in ev.ruler_summary(rows))


def test_the_dry_run_writes_its_record(tmp_path: Path) -> None:
    out = tmp_path / "run"
    assert ev.main(["--dry-run", "--out", str(out)]) == 0
    doc = json.loads((out / "photo_walls.json").read_text(encoding="utf-8"))
    centre = next(s for s in doc["street"]["summary"] if s["method"] == "centre")
    assert centre["right"] == 1
    assert "The side facing the street" in (out / "photo_walls.md").read_text(encoding="utf-8")
    assert (out / "manifest.json").is_file()


def test_a_camera_moved_square_on_stays_right_and_near_a_corner_turns_refused() -> None:
    far = ev.street_shift(case([10.0, -25.0]), {"side": "south"})
    assert [(r["shift_m"], r["right"], r["refused"], r["wrong"]) for r in far] == [
        (3.0, 8, 0, 0),
        (6.0, 8, 0, 0),
    ]
    # 30 degrees off the south side: a 6 m move toward the corner passes the 35 degree line.
    t = math.radians(210.0)
    near = ev.street_shift(
        case([10.0 + 25 * math.sin(t), 5.0 + 25 * math.cos(t)]), {"side": "south"}
    )
    assert near[0]["wrong"] == 0 and near[1]["refused"] > 0 and near[1]["wrong"] == 0
    assert ev.street_shift(case([10.0, -25.0]), None) == []
