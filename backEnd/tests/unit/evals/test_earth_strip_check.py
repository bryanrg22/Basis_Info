"""``evals.earth_strip_check`` (EVAL_REPORT 179): the lidar roof draft against the aerial 3D
surface's outline of the same house, one-sided (the share of the draft outside it), on a draft
that fits, one that takes in a neighbour's strip, and section 171's planted mistakes. Synthetic
grids only; no network, nothing paid."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from basis.geo import earth_surface as es
from evals import combine_sources as cs
from evals import earth_strip_check as sc

from ..geo.test_earth_surface import house
from .test_earth_surface_eval import LAT, LON, lidar_shell


def grid() -> dict[str, Any]:
    return {**house("gable", quantum=1.0), "lat": LAT, "lon": LON}


def strip_shell(width: float) -> dict[str, Any]:
    """The lidar draft of the house with a ``width`` m strip of the neighbour's roof on the
    west, the whole north-south extent (section 159's h171)."""
    shell = lidar_shell()
    ring = sc.local(shell["roof_outline"], LON, LAT)
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    w, e, s, n = min(xs) - width, max(xs), min(ys), max(ys)
    grown = [(w, s), (e, s), (e, n), (w, n), (w, s)]
    return {**shell, "roof_outline": sc.lonlat(grown, LON, LAT), "roof_plan_m2": (e - w) * (n - s)}


def score(shell: dict[str, Any], reading: str) -> dict[str, Any]:
    return sc.score_house(
        "h", grid(), {"lat": LAT, "lon": LON}, {"centre": {"shell": shell}}, {"reading": reading}
    )


def test_a_draft_that_fits_lies_inside_the_surfaces_outline() -> None:
    scored = score(lidar_shell(), "fits")
    for name in sc.OUTLINES:
        m = scored["outlines"][name]["reach 2 m"]["draft"]
        assert m is not None and m["outside"] < 0.10, (name, m)
        assert not sc.flagged(m, 0.2)


def test_a_draft_with_the_neighbours_strip_lies_partly_outside() -> None:
    fits = score(lidar_shell(), "fits")["outlines"]["product outline"]
    wrong = score(strip_shell(6.0), "wrong")["outlines"]["product outline"]
    for reach in sc.REACHES:
        key = f"reach {reach:g} m"
        assert wrong[key]["draft"]["outside"] > fits[key]["draft"]["outside"] + 0.15, key
    # The reach can only bring the outlines closer: the share outside never grows with it.
    outs = [wrong[f"reach {r:g} m"]["draft"]["outside"] for r in sc.REACHES]
    assert outs == sorted(outs, reverse=True)
    assert sc.flagged(wrong["reach 0 m"]["draft"], 0.2)


def test_the_planted_mistakes_are_made_on_every_fitting_draft_and_only_there() -> None:
    fits = score(lidar_shell(), "fits")["outlines"]["product outline"]["reach 2 m"]
    assert set(fits["planted"]) == set(cs.BREAKS)
    moved = fits["planted"][cs.BREAKS[2]]  # onto the next lot: almost all outside
    assert moved is not None and moved["outside"] > 0.8
    strip = fits["planted"][cs.BREAKS[0]]
    assert strip is not None and strip["outside"] > fits["draft"]["outside"]
    wrong = score(strip_shell(4.0), "wrong")["outlines"]["product outline"]["reach 2 m"]
    assert wrong["planted"] == {}


def test_no_surface_outline_or_no_draft_is_not_checked() -> None:
    flat = {**house("flat", pitch=0.0, eave=1.0), "lat": LAT, "lon": LON}
    scored = sc.score_house(
        "h",
        flat,
        {"lat": LAT, "lon": LON},
        {"centre": {"shell": lidar_shell()}},
        {"reading": "fits"},
    )
    entry = scored["outlines"]["product outline"]
    assert entry["code"] is not None and "nothing stands" in entry["not_checked"]
    assert entry["reach 2 m"]["draft"] is None and sc.flagged(None, 0.2) is None
    refused = {**lidar_shell(), "code": "BASIS-GEO-001"}
    assert score(refused, "fits")["skipped"] == "no lidar roof draft"


def test_the_rules_table_counts_catches_false_flags_and_planted(tmp_path: Path) -> None:
    inputs = tmp_path / "inputs"
    (inputs / "grids").mkdir(parents=True)
    for h in ("a", "b"):
        (inputs / "grids" / f"{h}.json").write_text(json.dumps(grid()))
    gathers = {
        "a": {"centre": {"shell": lidar_shell()}},
        "b": {"centre": {"shell": strip_shell(6.0)}},
    }
    (inputs / "gathers.json").write_text(json.dumps(gathers))
    (inputs / "pins.json").write_text(json.dumps({h: {"lat": LAT, "lon": LON} for h in gathers}))
    readings = tmp_path / "readings.json"
    readings.write_text(
        json.dumps({"a": {"reading": "fits"}, "b": {"reading": "wrong"}, "c": {"reading": "fits"}})
    )
    out = tmp_path / "out"
    assert sc.main(["--inputs", str(inputs), "--readings", str(readings), "--out", str(out)]) == 0
    doc = json.loads((out / "earth_strip_check.json").read_text())
    assert len(doc["rules"]) == len(sc.OUTLINES) * len(sc.REACHES) * len(sc.LINES)
    rule = next(
        r
        for r in doc["rules"]
        if r["outline"] == "product outline" and r["reach_m"] == 0 and r["line"] == 0.2
    )
    assert rule["wrong_caught"] == ["b"] and rule["wrong_of"] == 1
    assert rule["fits_flagged"] == [] and rule["fits_checked"] == 1 and rule["fits_of"] == 1
    assert rule["planted"][cs.BREAKS[2]] == 1
    assert [h["house"] for h in doc["houses"] if h.get("skipped")] == ["c"]
    assert (
        "| product outline | 0 m | 20% | 1 of 1 (b) |" in (out / "earth_strip_check.md").read_text()
    )
    assert (out / "run.json").exists()
    assert es.derive(grid()).code is None


def test_the_reach_takes_up_a_registration_offset_and_no_more() -> None:
    """A draft that fits but sits 1.5 m east of the surface's outline (the two sources are not
    registered to each other): outside at no reach, inside once moved; the move is recorded."""
    shell = lidar_shell()
    ring = [(x + 1.5, y) for x, y in sc.local(shell["roof_outline"], LON, LAT)]
    moved = {**shell, "roof_outline": sc.lonlat(ring, LON, LAT)}
    entry = score(moved, "fits")["outlines"]["product outline"]
    still, aligned = entry["reach 0 m"]["draft"], entry["reach 2 m"]["draft"]
    assert still["move_m"] == 0.0 and still["outside"] > 0.08
    assert aligned["outside"] < still["outside"] - 0.05
    assert 1.0 <= aligned["move_m"] <= 2.0
