"""evals.measure_facade_building (EVAL_REPORT 157): what a wall measured on a photo does to the
building's siding row once the lidar gives the other walls. A synthetic wall photographed by a
pinhole camera, on a building whose walls are known, must change the row by exactly what its
drawing calls for; a wall whose corners are off must show as what is left; the tables count
only what was measured; and a house with no lidar is refused, not guessed. No photo file, no
model, no lidar file."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from basis.domain import measure_drafts as md
from basis.domain import traced
from basis.errors.codes import E
from basis.geo.geometry import from_mercator, to_mercator
from basis.vision.camera import hfov_deg
from evals import measure_facade_building as mb
from evals import measure_facade_rulers as mr
from evals import measure_facades as mf

from .test_measure_m3 import FT, facade, photographed

LAT, LON = 41.6, -93.6
LENGTH_FT, EAVE_FT = 40.0, 10.0  # the synthetic facade of test_measure_m3
OPENINGS_SF = 3 * 5 + 3 * 5 + 3.5 * 7
WALLS_FT = 2 * (40.0 + 25.0)  # a 40 x 25 ft building


def source(
    eave_ft: float = EAVE_FT, long_ft: float = 40.0, short_ft: float = 25.0
) -> md.ShellSource:
    """The stored shell of a 40 x 25 ft building at this eave, as the gather stores it."""
    k = math.cos(math.radians(LAT))
    cx, cy = to_mercator(LON, LAT)
    w, d = long_ft * FT / 2, short_ft * FT / 2
    ring = [
        list(from_mercator(cx + e / k, cy + n / k)) for e, n in ((-w, -d), (w, -d), (w, d), (-w, d))
    ]
    shell = {"wall_outline": ring, "eave_main_m": eave_ft * FT}
    return md.ShellSource(mb.GATHER, None, None, shell)


def as_shown(clicks: dict[str, Any]) -> dict[str, Any]:
    """The synthetic camera of test_measure_m3 sees the wall mirrored (its left end on the
    photo's right), which the metrology does not mind and a measurement's corner order does:
    name each corner by where the photo shows it."""

    def flip(q: dict[str, Any]) -> dict[str, Any]:
        return {**q, "bl": q["br"], "br": q["bl"], "tl": q["tr"], "tr": q["tl"]}

    out = json.loads(json.dumps(clicks))
    if out.get("wall"):
        out["wall"] = flip(out["wall"])
    out["openings"] = [flip(o) for o in out.get("openings") or []]
    return out


def shot() -> tuple[Any, dict[str, Any]]:
    f, drawn = photographed()
    return f, as_shown(drawn)


def pair(clicks: dict[str, Any] | None = None, **photo: Any) -> mr.Pair:
    f, drawn = shot()
    if photo:
        f = facade(photos=[{**f.photos[0].model_dump(), **photo}])
    return mr.Pair("engineer", f, f.photos[0], mf.draft_from_clicks(clicks or drawn))


def one(p: mr.Pair, src: md.ShellSource | None, *, lens: bool = True) -> mb.Row:
    drawn = {w.facade: w for w in mb.walls([p.facade])}
    return mb.measure_pair(p, {} if src is None else {p.facade.house: src}, drawn, lens)


def test_a_drawn_walls_share_and_what_measuring_it_should_change() -> None:
    [wall] = mb.walls([facade()])
    assert (wall.gross_sf, wall.openings_sf) == (LENGTH_FT * EAVE_FT, OPENINGS_SF)
    assert wall.share == pytest.approx(OPENINGS_SF / 400)
    # 15 % of 400 SF is 60; the drawing has 54.5: the lidar row is 5.5 SF short for this wall.
    assert wall.change_sf == pytest.approx(0.15 * 400 - OPENINGS_SF) == pytest.approx(5.5)
    assert wall.assumed_net_pct == pytest.approx(100 * (0.85 * 400 / (400 - OPENINGS_SF) - 1))
    assert mb.SHARE == 0.15


def test_the_lens_conversion_is_the_metrologys_inverse() -> None:
    for hfov, size in ((65.0, (1024, 768)), (40.0, (4032, 3024)), (90.0, (800, 1200))):
        assert hfov_deg(mb.focal35(hfov, *size), *size) == pytest.approx(hfov, abs=1e-9)


def test_a_right_placing_changes_the_row_by_what_the_drawing_calls_for() -> None:
    row = one(pair(), source())
    assert row.refused is None and row.lens and row.setup == "file"
    assert row.building_sf == pytest.approx(WALLS_FT * EAVE_FT, rel=0.004)
    assert row.lidar_row_sf == pytest.approx(0.85 * row.building_sf)
    assert row.wall_gross_sf == pytest.approx(400, rel=0.004)
    assert row.wall_openings_sf == pytest.approx(OPENINGS_SF, rel=0.004)
    assert row.true_change_sf == pytest.approx(5.5)
    assert row.change_sf == pytest.approx(5.5, abs=0.4) and row.left_sf == pytest.approx(0, abs=0.4)
    assert row.row_sf == pytest.approx(row.lidar_row_sf + row.change_sf)
    # The building's error is the lidar draft's own 6.4 %, plus the corners' part.
    assert row.expected_error_pct is not None and 6.4 < row.expected_error_pct < 7.5
    # This camera is level, so the wall's own lines give no lens: the product's refusal.
    no_lens = one(pair(), source(), lens=False)
    assert no_lens.setup == "none" and not no_lens.lens
    assert no_lens.refused is not None and f"[{E.GEO_FACADE_NO_FOCAL}]" in no_lens.refused


def test_an_opening_placed_too_large_shows_as_what_is_left() -> None:
    f, drawn = shot()
    big = json.loads(json.dumps(drawn))
    door = next(o for o in big["openings"] if o.get("kind") == "door")
    for corner in ("tl", "tr"):  # the door's head 20 px too high on the photo
        door[corner][1] -= 20
    right, off = one(pair(), source()), one(pair(big), source())
    assert off.refused is None and off.wall_openings_sf > right.wall_openings_sf
    assert off.left_sf == pytest.approx(right.wall_openings_sf - off.wall_openings_sf, abs=0.05)
    assert off.left_sf < -1


def test_a_lidar_wall_height_that_is_off_moves_the_wall_and_the_building_together() -> None:
    low = one(pair(), source(EAVE_FT * 0.9))
    assert low.refused is None
    # The ruler is 10 % low: the wall's gross and openings are 19 % low, and so is the change.
    assert low.wall_gross_sf == pytest.approx(400 * 0.81, rel=0.01)
    assert low.change_sf == pytest.approx(5.5 * 0.81, abs=0.4)


def test_no_lidar_no_walls_and_no_placing_are_refused_not_guessed() -> None:
    assert one(pair(), None).refused == "no lidar points stored for the house"
    flat = md.ShellSource(mb.GATHER, None, None, {"wall_outline": None, "eave_main_m": 3.0})
    refused = one(pair(), flat).refused
    assert refused is not None and refused.startswith("no walls from the shell (no walls drafted")
    hidden = one(pair({"visible": False, "wall": None, "openings": []}), source())
    assert hidden.refused == "the wall could not be placed on this photo"
    assert hidden.left_sf is None and hidden.row_sf is None
    # A photo with no lens in its file is measured without one under both setups.
    bare = pair(hfov_deg=None)
    assert not one(bare, source()).lens and one(bare, source()).setup == "file"
    # A building whose walls together are under twice this wall is the product's own refusal.
    refused = one(pair(), source(long_ft=20.0, short_ft=15.0)).refused
    assert refused is not None and "shorter than half of all its walls together" in refused


def test_the_body_is_the_measurement_an_engineer_would_send() -> None:
    walls = md.building_walls(source())
    assert isinstance(walls, md.BuildingWalls)
    sent = mb.body(pair(), walls, lens=True)
    assert isinstance(sent, dict)
    assert sent["facade"]["building"] == walls.body()
    assert sent["facade"]["wall_height_ft"] == float(walls.height_ft)
    assert "wall_length_ft" not in sent["facade"] and len(sent["facade"]["openings"]) == 3
    assert sent["facade"]["lens"]["from"] == "photo"
    assert "lens" not in mb.body(pair(), walls, lens=False)["facade"]  # type: ignore[index]
    assert traced.measure(sent).quantity > 0


def test_one_walls_share_against_another_wall_of_the_same_house() -> None:
    a = mb.Wall("zz0001-west", "zz0001", 400, 40)  # 10 %
    b = mb.Wall("zz0001-east", "zz0001", 400, 80)  # 20 %
    c = mb.Wall("yy0002-north", "yy0002", 400, 60)
    pairs = mb.share_pairs([a, b, c])
    assert [(p["from"], p["to"]) for p in pairs] == [
        ("zz0001-west", "zz0001-east"),
        ("zz0001-east", "zz0001-west"),
    ]
    assert pairs[0]["by_wall_points"] == pytest.approx(10)
    assert pairs[0]["by_assumed_points"] == pytest.approx(5)
    assert pairs[1]["by_assumed_points"] == pytest.approx(5)
    assert mb.share_pairs([c]) == []


def row(setup: str, change: float | None, true: float = 10.0, **over: Any) -> mb.Row:
    base: dict[str, Any] = {
        "source": "engineer",
        "facade": "zz0001-west",
        "house": "zz0001",
        "photo": "p1",
        "setup": setup,
        "lens": setup == "file",
        "refused": None if change is not None else "refused",
    }
    if change is not None:
        base |= {
            "building_sf": 2000.0,
            "lidar_row_sf": 1700.0,
            "row_sf": 1700.0 + change,
            "wall_gross_sf": 400.0,
            "wall_openings_sf": 54.5,
            "change_sf": change,
            "true_change_sf": true,
            "expected_error_pct": 6.5,
        }
    return mb.Row(**{**base, **over})


def test_the_tally_counts_only_what_was_measured() -> None:
    drawn = mb.walls([facade()])  # the wall's net face is 345.5 SF
    rows = [
        row("file", 8.0),  # left -2: nearer than today's 10
        row("file", 25.0),  # left +15: farther
        row("file", None),
        row("none", 10.0),  # left 0
        row("file", 9.0, source="gpt-6.1-sol, repeat 1"),
    ]
    got = mb.tally([r for r in rows if r.source == "engineer" and r.setup == "file"], drawn)
    assert (got["placings"], got["measured"], got["refused"]) == (3, 2, 1)
    assert (got["walls"], got["houses"], got["nearer"], got["farther"]) == (1, 1, 1, 1)
    assert got["today_sf"] == pytest.approx(10) and got["after_sf"] == pytest.approx(8.5)
    assert got["today_pct_of_wall"] == pytest.approx(100 * 10 / 345.5)
    assert got["after_pct_of_row"] == pytest.approx(100 * 8.5 / 1700)
    assert got["row_moved_pct"] == pytest.approx(100 * 16.5 / 1700)
    assert got["expected_error_pct"] == pytest.approx(6.5)
    summary = mb.summarize(rows, drawn)
    assert [(s["who"], s["setup"]) for s in summary] == [
        ("the engineer", "file"),
        ("the engineer", "none"),
        ("a model's recorded corners", "file"),
    ]
    assert summary[1]["after_sf"] == pytest.approx(0) and summary[2]["measured"] == 1
    empty = mb.tally([row("file", None)], drawn)
    assert empty["measured"] == 0 and empty["today_sf"] is None and empty["after_sf"] is None


def test_the_markdown_has_the_three_tables_and_names_the_refusals() -> None:
    drawn = mb.walls([facade()])
    rows = [row("file", 8.0), row("none", None)]
    text = mb.markdown(drawn, [], rows)
    assert "## The assumed share against the drawings" in text
    assert "| zz0001-west | 400.0 | 54.5 | 13.6 % | -1.6 % |" in text
    assert "No house has two drawn walls." in text
    assert "| the engineer | The lens from the photo's file where it has one | 1 | 1 |" in text
    assert "| zz0001-west | p1 | yes | 2,000.0 | 1,700.0 | 1,708.0 | +8.0 | +10.0 | -2.0 |" in text
    assert "| zz0001-west | p1 | no | refused: refused |" in text
    pairs = mb.share_pairs([mb.Wall("a-n", "a", 400, 40), mb.Wall("a-s", "a", 400, 80)])
    assert "2 ordered pairs of walls in 1 houses" in mb.markdown(drawn, pairs, rows)


def test_a_run_writes_its_tables_and_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BASIS_EVAL_DATA_DIR", raising=False)  # no verification-tree link
    f, drawn = shot()
    truth, clicks, out = tmp_path / "truth", tmp_path / "clicks", tmp_path / "out"
    truth.mkdir()
    clicks.mkdir()
    (truth / f"{f.id}.json").write_text(json.dumps(f.model_dump(by_alias=True, mode="json")))
    (clicks / f"{f.id}__p1.json").write_text(json.dumps(drawn))
    monkeypatch.setattr(mb, "stored_shells", lambda geo, facades: {f.house: source()})
    argv = ["--out", str(out), "--truth", str(truth), "--clicks", str(clicks)]
    assert mb.main([*argv, "--points", str(tmp_path / "geo")]) == 0
    doc = json.loads((out / "building.json").read_text())
    assert doc["assumed_share"] == 0.15 and len(doc["walls"]) == 1
    assert [r["setup"] for r in doc["rows"]] == ["file", "none"]
    with_lens, without = doc["rows"]
    assert with_lens["refused"] is None and abs(with_lens["left_sf"]) < 0.4
    assert without["refused"] is not None and without["left_sf"] is None  # a level camera
    assert [s["measured"] for s in doc["summary"]] == [1, 0]
    assert "## The building's row with one wall measured" in (out / "building.md").read_text()
    assert json.loads((out / "run.json").read_text()) == {"placings": 1, "rows": 2, "measured": 1}


def test_with_no_stored_points_every_placing_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BASIS_EVAL_DATA_DIR", raising=False)
    f, drawn = shot()
    truth, clicks, out = tmp_path / "truth", tmp_path / "clicks", tmp_path / "out"
    truth.mkdir()
    clicks.mkdir()
    (truth / f"{f.id}.json").write_text(json.dumps(f.model_dump(by_alias=True, mode="json")))
    (clicks / f"{f.id}__p1.json").write_text(json.dumps(drawn))
    assert mb.stored_shells(None, [f]) == {}
    argv = ["--out", str(out), "--truth", str(truth), "--clicks", str(clicks)]
    assert mb.main([*argv, "--points", str(tmp_path / "none")]) == 0
    doc = json.loads((out / "building.json").read_text())
    assert {r["refused"] for r in doc["rows"]} == {"no lidar points stored for the house"}
