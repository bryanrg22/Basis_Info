"""evals.measure_facade_rulers (EVAL_REPORT 152): the rulers a wall photo can be sized by,
compared on recorded corners. A synthetic facade photographed by a pinhole camera must score
zero under every ruler that is right, a ruler that is off must show its own error and no
more, a wall that is no whole side of the outline must match none, and the tables must count
only what was measured. No photo, no model, no lidar file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from basis.errors.codes import E
from basis.geo import facade as fc
from evals import measure_facade_rulers as mr
from evals import measure_facades as mf

from .test_measure_m3 import FT, facade, photographed

LENGTH_FT, EAVE_FT = 40.0, 10.0  # the synthetic facade of test_measure_m3


def house(
    eave_ft: float | None = EAVE_FT, long_ft: float = LENGTH_FT, short_ft: float = 25.0
) -> mr.House:
    walls = (
        (0.0, 0.0),
        (long_ft * FT, 0.0),
        (long_ft * FT, short_ft * FT),
        (0.0, short_ft * FT),
    )
    return mr.House(eave_ft, walls, tuple(fc.sides(walls)))


def pair(clicks: dict[str, Any] | None = None, **photo: Any) -> mr.Pair:
    f, drawn = photographed()
    if photo:
        f = facade(photos=[{**f.photos[0].model_dump(), **photo}])
    return mr.Pair("engineer", f, f.photos[0], mf.draft_from_clicks(clicks or drawn))


def rows_of(p: mr.Pair, h: mr.House) -> dict[str, mr.Row]:
    return {r.ruler: r for r in mr.run_rows([p], {p.facade.house: h})}


# ------------------------------------------------------------------ one placing, every ruler


def test_every_right_ruler_gives_the_drawing_back() -> None:
    got = rows_of(pair(), house())
    assert set(got) == set(mr.RULERS)
    # The synthetic photo is turned, not tilted: with no lens one ruler cannot measure it.
    refused = {"length.nolens", "eave.nolens", "eave.side.nolens"}
    for ruler, row in got.items():
        if ruler in refused:
            assert row.refused is not None and E.GEO_FACADE_NO_FOCAL in row.refused, ruler
            continue
        assert row.refused is None, (ruler, row.refused)
        assert set(row.pct) == {*mr.QUANTITIES, "gross_sf"}
        assert all(abs(v) < 1e-4 for v in row.pct.values()), (ruler, row.pct)
        assert row.length_ft == pytest.approx(LENGTH_FT, rel=1e-6)
    assert got["both"].refused is None  # the two rulers need no lens
    side = got["eave.side"]
    assert side.matched in ("north", "south")
    assert side.matched_width_ft == pytest.approx(LENGTH_FT)
    assert side.photo_length_ft == pytest.approx(LENGTH_FT, rel=1e-6)
    assert side.match_gap_pct == pytest.approx(0.0, abs=1e-4)
    assert side.nearest_gap_pct == pytest.approx(0.0, abs=1e-4)
    assert got["eave"].matched is None and got["eave"].photo_length_ft is None


def test_a_lidar_eave_that_is_off_shows_as_its_own_error() -> None:
    got = rows_of(pair(), house(eave_ft=EAVE_FT * 1.05))
    eave = got["eave"]
    assert eave.pct["eave_height_ft"] == pytest.approx(5.0, abs=1e-4)
    assert eave.pct["length_ft"] == pytest.approx(5.0, abs=1e-4)  # the photo's shape is kept
    assert eave.pct["openings_sf"] == pytest.approx(10.25, abs=1e-3)
    assert eave.pct["trim_lf"] == pytest.approx(5.0, abs=1e-4)
    # The side it agrees with (5 % away, inside the tolerance) brings the length back.
    side = got["eave.side"]
    assert side.matched is not None and side.match_gap_pct == pytest.approx(5.0, abs=1e-4)
    assert side.photo_length_ft == pytest.approx(LENGTH_FT * 1.05, rel=1e-6)
    assert side.pct["length_ft"] == pytest.approx(0.0, abs=1e-4)
    assert side.pct["openings_sf"] == pytest.approx(5.0, abs=1e-3)
    # With the lens, the photo says how far its shape is from the two rulers.
    assert side.ruler_gap_pct == pytest.approx(-100 * (1 - 1 / 1.05), abs=1e-3)
    # The drawing's rulers are untouched by the lidar.
    assert all(abs(v) < 1e-4 for v in got["length"].pct.values())
    assert all(abs(v) < 1e-4 for v in got["eave.drawing"].pct.values())


def test_a_wall_that_is_no_whole_side_matches_none() -> None:
    got = rows_of(pair(), house(long_ft=80.0))
    side = got["eave.side"]
    assert side.refused is None and side.matched is None and side.matched_width_ft is None
    assert side.nearest_gap_pct == pytest.approx(-50.0, abs=1e-3)
    # It stands on the eave alone, the same as the plain eave ruler.
    assert side.pct == pytest.approx(got["eave"].pct)
    # A side 12 % away is outside the tolerance, 8 % inside.
    assert rows_of(pair(), house(long_ft=LENGTH_FT / 0.88))["eave.side"].matched is None
    assert rows_of(pair(), house(long_ft=LENGTH_FT / 0.92))["eave.side"].matched is not None


def test_no_lidar_refuses_the_lidar_rulers_only() -> None:
    got = rows_of(pair(), mr.House(None, (), (), "no lidar points"))
    for ruler in ("eave", "eave.nolens", "eave.side", "eave.side.nolens", "both"):
        assert got[ruler].refused == "no lidar eave (no lidar points)", ruler
    assert got["length"].refused is None and got["eave.drawing"].refused is None


def test_a_wall_not_placed_is_refused_under_every_ruler() -> None:
    got = rows_of(pair({"visible": False}), house())
    assert {r.refused for r in got.values()} == {"the wall could not be placed on this photo"}
    assert all(r.pct == {} and r.length_ft is None for r in got.values())


def test_a_photo_with_no_lens_in_its_file_is_measured_as_one() -> None:
    """The lens is the file's or none: the rulers named for the file's lens fall back to the
    wall's own lines, and only the two rulers together still measure this photo."""
    got = rows_of(pair(hfov_deg=None), house())
    assert not got["length"].lens_in_file
    for ruler in ("length", "eave.drawing", "eave", "eave.side"):
        assert got[ruler].refused is not None and E.GEO_FACADE_NO_FOCAL in got[ruler].refused
    assert got["both"].refused is None and got["both"].focal_from == "the two rulers"


# ------------------------------------------------------------------ the corners' sources


def test_pairs_come_from_the_clicks_and_the_recorded_corner_answers(tmp_path: Path) -> None:
    f, drawn = photographed()
    clicks = tmp_path / "clicks"
    clicks.mkdir()
    (clicks / f"{f.id}__p1.json").write_text(json.dumps(drawn))
    half = {
        "wall_visible": True,
        "wall": {k: {"x": x / 2, "y": y / 2} for k, (x, y) in drawn["wall"].items()},
        "openings": [],
    }
    base = {"facade": f.id, "photo": "p1", "models": ["gpt-6.1-sol"], "scale": 2.0}
    outcomes = [
        {**base, "setup": "M3.sol.corners", "repeat": 2, "answer": half},
        {**base, "setup": "M3.sol.direct", "repeat": 1, "answer": {"eave_height_ft": 10}},
        {**base, "setup": "M3.sol.corners", "repeat": 1, "answer": None},
        {**base, "setup": "M3.sol.corners", "repeat": 1, "answer": half, "facade": "other"},
        {**base, "setup": "M3.sol.corners", "repeat": 1, "answer": half, "photo": "p9"},
    ]
    got = mr.pairs([f], clicks, outcomes)
    assert [p.source for p in got] == ["engineer", "gpt-6.1-sol, repeat 2"]
    assert got[1].draft.wall == got[0].draft.wall  # scaled back to the stored pixels
    assert mr.pairs([f], None, []) == []
    assert mr.pairs([f], tmp_path / "none", []) == []


# ------------------------------------------------------------------ the tables


def row(ruler: str, photo: str, pct: float | None, **over: Any) -> mr.Row:
    base: dict[str, Any] = {
        "source": "engineer",
        "ruler": ruler,
        "facade": "zz0001-west",
        "house": "zz0001",
        "photo": photo,
        "lens_in_file": True,
        "refused": None if pct is not None else "refused",
        "pct": {} if pct is None else {"length_ft": pct, "openings_sf": -2 * pct},
    }
    return mr.Row(**(base | over))


def test_the_summary_counts_what_was_measured_and_the_shared_placings() -> None:
    rows = [
        row("eave", "a", 2.0),
        row("eave", "b", -4.0),
        row("eave", "c", 9.0),
        row("eave.nolens", "a", 6.0),
        row("eave.nolens", "b", None),
        row("eave.nolens", "c", 3.0),
    ]
    got = {s["ruler"]: s for s in mr.summarize(rows, ["eave", "eave.nolens"])}
    eave, blind = got["eave"], got["eave.nolens"]
    assert (eave["placings"], eave["measured"], eave["common_placings"]) == (3, 3, 2)
    assert (blind["placings"], blind["measured"], blind["common_placings"]) == (3, 2, 2)
    assert eave["all"]["length_ft"] == {
        "n": 3,
        "mean_abs_pct": pytest.approx(5.0),
        "mean_signed_pct": pytest.approx(7 / 3),
        "worst_abs_pct": 9.0,
    }
    # On the shared placings (a and c) the two rulers are compared on the same photos.
    assert eave["common"]["length_ft"]["mean_abs_pct"] == pytest.approx(5.5)
    assert blind["common"]["length_ft"]["mean_abs_pct"] == pytest.approx(4.5)
    assert eave["common"]["openings_sf"]["mean_signed_pct"] == pytest.approx(-11.0)
    assert eave["all"]["trim_lf"] is None
    # A ruler outside the ones asked for is neither listed nor counted against the others.
    assert {s["ruler"] for s in mr.summarize([*rows, row("both", "a", 0.0)], ["eave"])} == {"eave"}


def test_side_matches_and_the_tolerance_sweep_count_right_and_wrong() -> None:
    whole = frozenset({"zz0001-west"})
    rows = [
        row("eave.side", "a", 1.0, matched="west", nearest_gap_pct=3.0),
        row("eave.side", "b", 1.0, nearest_gap_pct=-12.0),
        row("eave.side", "c", 1.0, facade="zz0001-north", nearest_gap_pct=48.0),
        row("eave.side", "d", 1.0, facade="zz0001-north", matched="east", nearest_gap_pct=7.0),
        row("eave.side", "e", None, facade="zz0001-north"),
    ]
    got = mr.side_matches(rows, whole)["eave.side | engineer"]
    assert got == {
        "whole_side": 2,
        "whole_side_matched": 1,
        "not_whole_side": 2,
        "not_whole_side_matched": 1,
    }
    sweep = next(t for t in mr.tolerance_sweep(rows, whole) if t["ruler"] == "eave.side")
    assert sweep["whole_side_gaps_pct"] == [3.0, 12.0]
    assert sweep["others_nearest_gaps_pct"] == [7.0, 48.0]
    assert sweep["kept"] == {"5.0": 1, "10.0": 1, "15.0": 2, "20.0": 2, "30.0": 2}
    assert sweep["wrong"] == {"5.0": 0, "10.0": 1, "15.0": 1, "20.0": 1, "30.0": 1}


def test_the_markdown_names_every_ruler_and_explains_its_columns() -> None:
    p = pair()
    h = house()
    rows = mr.run_rows([p], {p.facade.house: h})
    text = mr.markdown(rows, {p.facade.house: h}, frozenset({p.facade.id}), [p.facade])
    for name in mr.RULERS.values():
        assert name in text
    assert "How to read the tables" in text and "## How near is near enough" in text
    assert "| zz0001-west (whole side) | 40.00 | 10.00 | 10.00 |" in text
    assert "40.0 (north)" in text or "40.0 (south)" in text
    assert "None" not in text and "nan" not in text


# ------------------------------------------------------------------ the run


def test_a_run_writes_its_tables_and_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BASIS_EVAL_DATA_DIR", raising=False)  # no verification-tree link
    f, drawn = photographed()
    truth, clicks, out = tmp_path / "truth", tmp_path / "clicks", tmp_path / "out"
    truth.mkdir()
    clicks.mkdir()
    (truth / f"{f.id}.json").write_text(json.dumps(f.model_dump(by_alias=True, mode="json")))
    (clicks / f"{f.id}__p1.json").write_text(json.dumps(drawn))
    replay = tmp_path / "replay"
    replay.mkdir()
    answer = {**drawn, "wall_visible": True}
    (replay / mf.OUTCOMES_FILE).write_text(
        json.dumps(
            [
                {
                    "setup": "M3.sol.corners",
                    "facade": f.id,
                    "photo": "p1",
                    "repeat": 1,
                    "answer": answer,
                    "scale": 1.0,
                    "models": ["gpt-6.1-sol"],
                }
            ]
        )
    )
    argv = ["--out", str(out), "--truth", str(truth), "--clicks", str(clicks)]
    argv += ["--points", str(tmp_path / "geo"), "--replay", str(replay)]
    assert mr.main(argv) == 0
    doc = json.loads((out / "rulers.json").read_text())
    assert len(doc["rows"]) == 2 * len(mr.RULERS)
    assert {r["source"] for r in doc["rows"]} == {"engineer", "gpt-6.1-sol, repeat 1"}
    # No stored lidar for this house: the drawing's rulers are measured, the lidar's refused.
    by = {(r["source"], r["ruler"]): r for r in doc["rows"]}
    assert by["engineer", "length"]["refused"] is None
    assert abs(by["engineer", "length"]["pct"]["openings_sf"]) < 1e-4
    assert by["engineer", "eave"]["refused"] == "no lidar eave (no lidar points)"
    assert doc["houses"] == {
        "zz0001": {"eave_ft": None, "walls": [], "sides": [], "note": "no lidar points"}
    }
    text = (out / "rulers.md").read_text()
    assert "## Every placing each ruler measured" in text
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["harness"]["module"] == "evals.measure_facade_rulers"
