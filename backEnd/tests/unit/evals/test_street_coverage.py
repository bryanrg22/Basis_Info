"""The street coverage summary (``evals.street_coverage``, EVAL_REPORT 145.1) and the panorama
lookup's key handling (``evals.street_metadata``): shares with their intervals, the age, the
distance and angle to the house, which panorama is the service's own, and a key that never
reaches a written answer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals import street_coverage as sc
from evals import street_metadata as smd


def test_wilson_interval() -> None:
    lo, hi = sc.wilson(0, 10)
    assert lo == 0.0 and hi == pytest.approx(0.2775, abs=1e-4)
    lo, hi = sc.wilson(165, 199)
    assert (lo, hi) == (pytest.approx(0.7709, abs=1e-3), pytest.approx(0.8750, abs=1e-3))
    assert sc.wilson(0, 0) == (0.0, 1.0)


def test_age_in_years() -> None:
    assert sc.age_years("2024-06", (2026, 12)) == pytest.approx(2.5)
    assert sc.age_years(None, (2026, 12)) is None
    assert sc.age_years("unknown", (2026, 12)) is None


def test_distance_to_the_nearest_point_of_the_footprint() -> None:
    ring = [(0.0, 10.0), (10.0, 10.0), (10.0, 20.0), (0.0, 20.0), (0.0, 10.0)]
    assert sc.nearest_distance((5.0, 0.0), ring) == pytest.approx(10.0)
    assert sc.nearest_distance((-3.0, 6.0), ring) == pytest.approx(5.0)


def _ok(pano: str, copyright_line: str = "© 2025 Google") -> dict[str, object]:
    return {"status": "OK", "pano": pano, "copyright": copyright_line, "lat": 39.0, "lng": -94.0}


def test_the_services_own_panorama_is_taken_within_50_m_first() -> None:
    row = {"google_50": _ok("A" * 22), "google_100": _ok("B" * 22)}
    got = sc.official(row)
    assert got is not None and got["pano"] == "A" * 22 and got["within"] == 50
    row = {"google_50": {"status": "ZERO_RESULTS"}, "google_100": _ok("B" * 22)}
    got = sc.official(row)
    assert got is not None and got["within"] == 100
    assert sc.official({"google_50": {"status": "ZERO_RESULTS"}}) is None


def test_a_visitors_photo_sphere_is_the_nearest_when_it_is_not_the_services() -> None:
    own = _ok("A" * 22)
    visitor = _ok("CAoS" + "x" * 32, "© A visitor")
    assert sc.visitors({"google_50": own, "default_50": visitor}) is True
    assert sc.visitors({"google_50": own, "default_50": own}) is False
    assert sc.visitors({"google_50": {"status": "ZERO_RESULTS"}}) is None


def test_summary_counts_and_house_rows(tmp_path: Path) -> None:
    (tmp_path / "h1").mkdir()
    ring = [[-94.0, 39.0002], [-93.9999, 39.0002], [-93.9999, 39.0003], [-94.0, 39.0003]]
    (tmp_path / "h1" / "house.json").write_text(json.dumps({"ring": [*ring, ring[0]]}))
    (tmp_path / "h1" / "result.json").write_text(
        json.dumps({"year": 2020, "outcome": "refused", "state": "MO"})
    )
    row = {
        "id": "h1",
        "lat": 39.0,
        "lon": -94.0,
        "google_50": {**_ok("A" * 22), "imageDate": "2014-06"},
        "default_50": _ok("A" * 22),
    }
    one = sc.house_row(row, tmp_path, (2026, 12))
    assert one["within_m"] == 50 and one["age_years"] == pytest.approx(12.5)
    assert one["older_than_lidar"] is True and one["to_footprint_m"] == pytest.approx(22.2, abs=0.2)
    none = sc.house_row({"id": "h2", "lat": 39.0, "lon": -94.0}, tmp_path, (2026, 12))
    summary = sc.summarise([one, none])
    assert summary["within_50"]["k"] == 1 and summary["none"]["k"] == 1
    assert summary["older_than_10"] == {**summary["older_than_10"], "k": 1, "n": 1}
    assert summary["no_lidar_draft_and_panorama"]["k"] == 1


def test_the_key_is_read_from_its_line_and_never_written(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nSTREET_VIEW_BROWSER_KEY=not-a-key-not-a-key-not-a-key\n")
    key = smd.read_key(env)
    assert key == "not-a-key-not-a-key-not-a-key"
    answer = {"a": [f"x{key}y", {"b": key}], "n": 3}
    assert key not in json.dumps(smd.strip(answer, key))
    env.write_text("OTHER=1\n")
    with pytest.raises(SystemExit):
        smd.read_key(env)


def test_the_rise_summary_counts_only_houses_with_both_grounds() -> None:
    rows = [
        {"rise_m": 0.1, "camera_ground_m": 1.0, "wall_ground_m": 1.1},
        {"rise_m": -0.6, "camera_ground_m": 1.0, "wall_ground_m": 0.4},
        {"rise_m": 1.5, "camera_ground_m": 1.0, "wall_ground_m": 2.5},
        {"rise_m": None, "camera_ground_m": None, "wall_ground_m": 2.0},
    ]
    got = sc.summarise_rise(rows)
    assert (got["houses"], got["with_both_grounds"], got["no_ground_under_camera"]) == (4, 3, 1)
    assert got["abs_rise_m"]["median"] == pytest.approx(0.6)
    assert (got["over_0.5_m"]["k"], got["over_1.0_m"]["k"], got["over_2.0_m"]["k"]) == (2, 1, 0)
    assert sc.summarise_rise([])["with_both_grounds"] == 0
