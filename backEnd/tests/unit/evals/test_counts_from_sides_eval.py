"""``evals.counts_from_sides`` (EVAL_REPORT 191): the rules for how one side's photos become
that side's window and door count, checked on a made-up house whose answers are worked out
by hand, and the harness's side max checked against the product's own function."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from basis.domain import opening_sides
from evals import counts_from_sides as h


def scored(rule: str) -> h.Scored:
    readings, truths = h.synthetic()
    got = h.score(readings[0], rule, "window", truths["made_up"])
    assert got is not None
    return got


def test_each_rule_on_the_made_up_house() -> None:
    """Front 4 windows (a close photo showing 2, a whole one 4), left 2, right 2, rear 2 never
    photographed, a parking photo showing 3 of the front's again: 10 in all."""
    every = scored(h.EVERY)
    assert (every.property_count, every.property_error) == (13, 3)  # 2 + 4 + 2 + 2 + 3
    most = scored(h.MAX)
    assert most.sides == {"front": (4, 0), "left": (2, 0), "right": (2, 0), "rear": (None, -2)}
    assert (most.property_count, most.property_error) == (8, -2)  # the rear is not filled
    assert most.multi_photo_sides == ("front",)
    median = scored(h.MEDIAN)
    assert median.sides["front"] == (3, -1) and median.property_count == 7
    union = scored(h.UNION)
    # The close photo's two windows land on two of the whole photo's four: four distinct.
    assert union.sides["front"] == (4, 0) and union.property_count == 8


def test_union_matches_by_position_and_keeps_a_floor_for_an_unplaced_photo() -> None:
    a = h.PhotoRead("a", "front", "front", {"window": 2}, (h.Placed("window", 0.1, 0.5, 0.1),) * 2)
    shifted = h.PhotoRead(
        "b",
        "front",
        "front",
        {"window": 2},
        (h.Placed("window", 0.6, 0.5, 0.1), h.Placed("window", 0.9, 0.5, 0.1)),
    )
    # Two windows at 0.1 (one to one) and two elsewhere: four distinct on a 40 ft wall.
    assert h.union_count([a, shifted], "window", 40.0, 10.0) == 4
    # Within 1.5 ft (0.0375 of 40 ft) is the same window.
    near = h.PhotoRead("c", "front", "front", {"window": 1}, (h.Placed("window", 0.13, 0.5, 0.02),))
    one = h.PhotoRead("d", "front", "front", {"window": 1}, (h.Placed("window", 0.1, 0.5, 0.02),))
    assert h.union_count([one, near], "window", 40.0, 10.0) == 1
    # A photo with no wall placed is a floor, never added.
    loose = h.PhotoRead("e", "front", "front", {"window": 5})
    assert h.union_count([one, loose], "window", 40.0, 10.0) == 5


def test_union_is_not_scored_where_no_wall_was_placed() -> None:
    reading = h.Reading("r", "r", "made_up", (h.PhotoRead("f", "front", "front", {"window": 3}),))
    _, truths = h.synthetic()
    assert h.score(reading, h.UNION, "window", truths["made_up"]) is None
    assert h.score(reading, h.MAX, "window", truths["made_up"]) is not None


def test_a_kind_the_reading_did_not_read_is_not_scored_as_zero() -> None:
    reading = h.Reading(
        "boxes",
        "boxes",
        "made_up",
        (h.PhotoRead("f", "front", "front", {"window": 3}),),
        kinds=frozenset({"window"}),
    )
    _, truths = h.synthetic()
    assert h.score(reading, h.MAX, "door", truths["made_up"]) is None


def test_the_signed_distance_to_a_range() -> None:
    assert [h.off(n, (26, 36)) for n in (20, 26, 30, 36, 45)] == [-6, 0, 0, 0, 9]


def test_the_square_wall_puts_an_opening_where_it_is() -> None:
    """A wall photographed at an angle: its four corners map to the unit square, and an
    opening drawn half way along lands at u 0.5."""
    import numpy as np

    hmat = h._homography(
        [(10, 10), (110, 20), (110, 80), (10, 90)], [(0, 0), (1, 0), (1, 1), (0, 1)]
    )
    for (x, y), (u, v) in zip(
        [(10, 10), (110, 20), (110, 80), (10, 90)], [(0, 0), (1, 0), (1, 1), (0, 1)], strict=True
    ):
        assert np.allclose(h._apply(hmat, x, y), (u, v), atol=1e-9)


def test_the_harness_side_max_is_the_products() -> None:
    """The rule measured is the rule built: on the made-up house the product's
    ``opening_sides.by_side`` gives the harness's side counts and leaves the rear unfilled."""
    readings, _ = h.synthetic()
    names = {"front": "Property Front", "left": "Left side", "right": "Right side"}
    photos = [
        opening_sides.SidePhoto(uuid.uuid4(), p.photo, names.get(p.group, "Parking Lot"), p.counts)
        for p in readings[0].photos
    ]
    built = opening_sides.by_side(photos, ["window"]).counts["window"]
    measured = h.side_counts(readings[0].photos, h.MAX, "window")
    assert {s.side: s.count for s in built.sides} == measured
    assert built.missing == ("rear",) and built.untied == (("Parking Lot", 3),)


def test_summary_and_tables_on_the_made_up_house() -> None:
    readings, truths = h.synthetic()
    doc = h.tables(readings, truths, {"window": 100.0})
    pooled = {r["rule"]: r for r in doc["pooled"]}
    assert pooled[h.MAX]["sides_exact"] == 3 and pooled[h.MAX]["sides_missing"] == 1
    # Two windows of ten missed: 20 % of the windows' dollars.
    assert pooled[h.MAX]["dollar_error_pct"] == 20.0
    assert pooled[h.EVERY]["dollar_error_pct"] == 30.0
    assert pooled[h.MAX]["multi"]["sides"] == 1 and pooled[h.MAX]["multi"]["sides_exact"] == 1
    # Against the sides' ranges added (4 + 2 + 2 + 2): the rear is missing, 2 under.
    assert (pooled[h.MAX]["sides_added_mae"], pooled[h.MAX]["sides_added_under"]) == (2.0, 1)
    assert pooled[h.EVERY]["sides_added_over"] == 1
    assert {d["side"] for d in doc["disagreements"]} == {"front"}
    assert "side max" in h.markdown_pooled(doc, "made up")


def test_dry_run_prints_the_made_up_house(capsys: pytest.CaptureFixture[str]) -> None:
    assert h.main(["--dry-run"]) == 0
    assert "side max" in capsys.readouterr().out


def test_a_run_needs_somewhere_to_write() -> None:
    assert h.main([]) == 2


def test_a_run_on_a_made_up_client_leaves_a_record(tmp_path: Path) -> None:
    """The client's inputs in miniature: a truth file, the verified boxes and one per-photo
    reading, with group names from the file names."""
    truth = {
        "house": "made_up",
        "sides": {"front": {"window": [4, 4]}, "rear": {"window": [2, 2]}},
        "property": {"window": [6, 6], "door": [1, 1]},
    }
    boxes = {
        "images": [
            {
                "file": "01_Property Front.JPG",
                "verified": ["window"],
                "boxes": [{"label": "window"}] * 3,
            },
            {
                "file": "02_Property Front.JPG",
                "verified": ["window"],
                "boxes": [{"label": "window"}] * 4,
            },
            {
                "file": "03_Property Rear.JPG",
                "verified": ["window"],
                "boxes": [{"label": "window"}] * 2,
            },
        ]
    }
    (tmp_path / "truth.json").write_text(json.dumps(truth))
    (tmp_path / "boxes.json").write_text(json.dumps(boxes))
    out = tmp_path / "run"
    code = h.main(
        [
            "--out",
            str(out),
            "--client-truth",
            str(tmp_path / "truth.json"),
            "--boxes",
            str(tmp_path / "boxes.json"),
            "--client-files",
            "01-03",
            "--unit-price",
            "window=1",
        ]
    )
    assert code == 0
    doc = json.loads((out / "counts_from_sides.json").read_text())
    pooled = {(r["kind"], r["rule"]): r for r in doc["client"]["pooled"]}
    assert pooled[("window", h.MAX)]["houses_exact"] == 1
    assert pooled[("window", h.EVERY)]["houses_mae"] == 3.0  # 9 against 6
    assert (out / "counts_from_sides.md").exists()
