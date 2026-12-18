"""``evals.tie_untied_views`` (EVAL_REPORT 192): the harness's grading, its threshold choice
and its dry run on made-up walls."""

from __future__ import annotations

from typing import Any

import pytest

from evals import tie_untied_views as tu


def trial(truth: tuple[str, ...] | None, refs: dict[str, int], kind: str = "within") -> tu.Trial:
    probe = tu.Photo("h", "p.jpg", None, truth, "dev")
    return tu.Trial(
        kind,
        probe,
        tuple(
            (
                tu.Photo("h", f"{side}.jpg", side, (side,), "dev"),
                tu.PairScore(n, 0.1, n, n, 0.5, {}),
            )
            for side, n in refs.items()
        ),
    )


@pytest.mark.parametrize(
    ("truth", "scores", "expected"),
    [
        (("left",), {"left": 20, "front": 3}, "right"),
        (("front",), {"left": 20, "front": 3}, "wrong"),
        (("front", "left"), {"left": 20, "front": 3}, "wrong"),  # a corner tied to one side
        ((), {"left": 20}, "wrong"),  # a photo of nothing on the house
        (None, {"left": 20}, "tied_unknown"),
        (("left",), {"left": 20, "front": 18}, "two_sides"),
        (("left",), {"left": 9, "front": 3}, "refused"),
    ],
)
def test_grading(truth: Any, scores: dict[str, int], expected: str) -> None:
    t = trial(truth, scores)
    outcome, side = tu.decide("sift_h", t, 14)
    assert tu.grade(t, outcome, side) == expected


def test_across_houses_every_tie_is_wrong() -> None:
    t = trial(("left",), {"left": 30}, kind="across")
    assert t.truth == () and not t.possible
    assert tu.grade(t, *tu.decide("sift_h", t, 14)) == "wrong"


def test_the_spread_candidate_drops_a_small_cluster() -> None:
    probe = tu.Photo("h", "p.jpg", None, ("left",), "dev")
    ref = tu.Photo("h", "l.jpg", "left", ("left",), "dev")
    small = tu.Trial("within", probe, ((ref, tu.PairScore(30, 0.005, 30, 30, 0.5, {})),))
    assert tu.decide("sift_h", small, 14) == ("tied", "left")
    assert tu.decide("sift_h_spread", small, 14) == ("refused", None)


def test_the_threshold_is_the_middle_of_the_safe_range_with_the_most_right_ties() -> None:
    """A right tie at 18, a corner (wrong when tied) at 12, nothing else: safe and with the
    one right tie from 13 to 18, so 15 (rounded down)."""
    dev = [
        trial(("west",), {"west": 18, "north": 4}),
        trial(("west", "south"), {"west": 12, "north": 5}),
    ]
    chosen = tu.choose("sift_h", dev)
    assert (chosen["safe_from"], chosen["safe_to"], chosen["threshold"]) == (13.0, 18.0, 15.0)
    assert chosen["dev_right"] == 1


def test_a_candidate_wrong_at_every_threshold_has_none() -> None:
    dev = [trial(("west",), {"north": 99})]
    assert tu.choose("sift_h", dev)["threshold"] is None


def test_the_combined_candidate_needs_the_global_side_to_agree() -> None:
    probe = tu.Photo("h", "p.jpg", None, ("left",), "dev")
    left = tu.Photo("h", "l.jpg", "left", ("left",), "dev")
    front = tu.Photo("h", "f.jpg", "front", ("front",), "dev")
    agree = tu.Trial(
        "within",
        probe,
        (
            (left, tu.PairScore(20, 0.1, 20, 20, 0.9, {})),
            (front, tu.PairScore(3, 0.1, 3, 3, 0.5, {})),
        ),
    )
    disagree = tu.Trial(
        "within",
        probe,
        (
            (left, tu.PairScore(20, 0.1, 20, 20, 0.5, {})),
            (front, tu.PairScore(3, 0.1, 3, 3, 0.9, {})),
        ),
    )
    assert tu.decide("combined", agree, 14) == ("tied", "left")
    assert tu.decide("combined", disagree, 14) == ("refused", None)


def test_the_dry_run_ties_the_made_up_photos(capsys: pytest.CaptureFixture[str]) -> None:
    assert tu.main(["--dry-run"]) == 0
    photos, images = tu.synthetic()
    doc = tu.run_corpus(tu.build(photos, images))
    rows = {(r["split"], r["kind"], r["method"]): r for r in doc["table"]}
    dev = rows[("dev", "within", "sift_h_spread")]
    # front1 <-> front2 and the parking photo right, the corner two sides, the shed refused.
    assert (dev["right"], dev["wrong"], dev["two_sides"]) == (3, 0, 1)
    held = rows[("held_out", "within", "sift_h_spread")]
    assert (held["right"], held["wrong"]) == (1, 0)
    assert rows[("held_out", "across", "sift_h_spread")]["wrong"] == 0
    assert "sift_h_spread" in capsys.readouterr().out


def test_without_labels_the_command_asks_for_them(tmp_path: Any) -> None:
    assert tu.main(["--out", str(tmp_path / "run")]) == 2
