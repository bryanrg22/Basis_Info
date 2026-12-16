"""The source-dates harness (``evals.source_dates``, EVAL_REPORT 178): the tables are counted
from the files the run wrote, a house with no lidar is counted as such, the name's year is
compared with the points' and the published window's years, and the Earth reads before and
after are compared view by view. Files written here; no network."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from basis.geo import source_dates
from evals import source_dates as sd


def lidar_file(
    out: Path, h: str, flown: tuple[str, str] | None, window: tuple[str, str], name_year: int
) -> None:
    pts = (
        source_dates.span(
            "us-3dep-lidar",
            "lidar survey",
            date.fromisoformat(flown[0]),
            date.fromisoformat(flown[1]),
            "data",
            "gps",
        )
        if flown
        else source_dates.unknown("us-3dep-lidar", "lidar survey", "no GPS time")
    )
    pub = source_dates.span(
        "us-3dep-lidar",
        "lidar survey",
        date.fromisoformat(window[0]),
        date.fromisoformat(window[1]),
        "published",
        "the collection dates USGS publishes for work unit W (named as the survey; WESM)",
    )
    named = source_dates.year("us-3dep-lidar", "lidar survey", name_year, "name", "n")
    doc: dict[str, Any] = {
        "house": h,
        "source": "us-3dep-lidar",
        "project": f"P_{name_year}",
        **source_dates.lidar_record("us-3dep-lidar", None, pub, named, "W"),
    }
    doc["dates"]["points"] = pts.record()
    doc["captured"] = source_dates.best(pts, pub, named).record()  # type: ignore[union-attr]
    (out / "lidar").mkdir(parents=True, exist_ok=True)
    (out / "lidar" / f"{h}.json").write_text(json.dumps(doc), encoding="utf-8")


def test_the_tables_are_counted_from_the_runs_files(tmp_path: Path) -> None:
    lidar_file(tmp_path, "h1", ("2017-04-01", "2017-04-01"), ("2017-03-01", "2017-05-01"), 2017)
    lidar_file(tmp_path, "h2", ("2015-12-19", "2015-12-19"), ("2015-12-03", "2016-01-13"), 2017)
    lidar_file(tmp_path, "h3", None, ("2019-01-01", "2019-02-01"), 2019)
    (tmp_path / "lidar" / "h4.json").write_text(json.dumps({"house": "h4", "source": None}))
    pictures = {
        "h1": {
            "overhead": source_dates.registry_year("s", 2020, None).record(),
            "footprint": source_dates.structure_captured("f", "2017-06-01").record(),
        },
        "h2": {"footprint": source_dates.structure_captured("f", "2023-06-01").record()},
    }
    (tmp_path / "pictures.json").write_text(json.dumps(pictures))
    earth = [
        {"house": "h1", "label": "aerial-close", "before": "2022-01-02", "after": "2022-01-02",
         "after_note": "status-bar"},
        {"house": "h1", "label": "aerial-wide", "before": None, "after": None,
         "after_note": "the viewer showed no imagery date on this view (its date slot is empty)"},
    ]  # fmt: skip
    (tmp_path / "earth.json").write_text(json.dumps(earth))

    got = sd.score(tmp_path)
    assert got["houses"] == 4
    assert got["lidar_best_how"] == {"data": 2, "published": 1, "no lidar": 1}
    assert (got["points_dated"], got["points_single_day"], got["published_found"]) == (2, 0, 3)
    # name 2017 against points 2015: two years late; h1 and h3 agree with their window
    assert got["name_vs_points_years"] == {"0": 1, "2": 1}
    assert got["name_vs_window_years"] == {"0": 2, "1": 1}
    assert got["points_in_window"] == {"True": 2, "None": 1}
    assert got["work_unit_matched_by"] == {"name": 3}
    # h1: lidar 2017, footprint 2017, picture 2020; h2: lidar 2015, footprint 2023
    assert got["sources_years_apart"] == {"3-5 years": 1, "6+ years": 1}
    assert got["footprint_precision"] == {"day / published": 2}
    assert got["overhead_precision"] == {"year / published": 1}
    assert (got["earth_views"], got["earth_before_read"], got["earth_after_read"]) == (2, 1, 1)
    assert got["earth_no_date_shown"] == 1 and got["earth_same_dates"] is True
    assert got["earth_by_label"] == {"aerial-close": [1, 1], "aerial-wide": [0, 1]}
    assert json.loads((tmp_path / "summary.json").read_text())["houses"] == 4


def test_every_house_has_a_point_and_an_area(tmp_path: Path) -> None:
    houses = sd.houses()
    if not houses:  # the private coverage run is not on this machine: HABS alone
        return
    for lon, lat, box in houses.values():
        assert box[0] < lon < box[2] and box[1] < lat < box[3]
