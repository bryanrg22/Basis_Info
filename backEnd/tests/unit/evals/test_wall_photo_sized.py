"""evals.wall_photo_sized (EVAL_REPORT 186): a wall photo sized by the side it is tied to, against
the building's one eave. The dry run must size a whole side by both rulers and leave a wall that
is part of no side sized by the height alone and flagged; the width check's summary must count a
whole side that agrees and a part that does not apart; and the comparison must score both methods
on the same placings only. No photo file, no model, no lidar file."""

from __future__ import annotations

from decimal import Decimal

from evals import measure_facade_building as mfb
from evals import wall_photo_sized as wps


def test_dry_run_sizes_a_whole_side_by_both_rulers() -> None:
    out = wps.dry_run()
    south = out["south"]["side"]
    assert south["side"] == "south"
    assert south["whole_side"] is True
    assert abs(Decimal(south["gap_pct"])) <= 1
    # The building's row: this wall (no openings) at the side's width x height, plus the
    # other walls of the 16 x 10 m outline at the same height less 15 % openings.
    width, height = Decimal(south["width_ft"]), Decimal(south["height_ft"])
    walls_ft = 2 * (Decimal(16) + Decimal(10)) / Decimal("0.3048")
    expected = width * height + (walls_ft * height - width * height) * Decimal("0.85")
    # Within 0.5 %: the dry run lays its ring out with round metres-per-degree figures, the
    # product measures it on its own plane.
    assert abs(Decimal(out["south"]["quantity"]) - expected) / expected < Decimal("0.005")


def test_dry_run_flags_a_wall_that_is_not_its_side() -> None:
    east = wps.dry_run()["east"]["side"]
    assert east["side"] == "east"
    assert east["whole_side"] is False
    # The 16 m wall sent as the 10 m east side: 60 % longer than the side.
    assert Decimal(east["gap_pct"]) > wps.fc.SIDE_MATCH_PCT


def test_main_dry_run_returns_zero(capsys) -> None:  # type: ignore[no-untyped-def]
    assert wps.main(["--dry-run"]) == 0
    assert '"south"' in capsys.readouterr().out


def _row(method: str, *, whole: bool, agrees: bool | None, refused: str | None = None) -> wps.Row:
    return wps.Row(
        source="engineer",
        facade="f1",
        house="h1",
        photo="p1",
        setup="file",
        method=method,
        whole_side=whole,
        refused=refused,
        agrees=agrees,
    )


def test_check_summary_counts_whole_and_part_apart() -> None:
    rows = [
        _row("side", whole=True, agrees=True),
        _row("side", whole=True, agrees=False),
        _row("side", whole=False, agrees=False),
        _row("side", whole=False, agrees=True),
        _row("side", whole=False, agrees=None, refused="BASIS-GEO-024"),  # not measured
        _row("eave", whole=True, agrees=None),  # the other method is not counted
    ]
    got = wps.check_summary(rows)
    assert got == {
        "whole_side": 2,
        "whole_side_agree": 1,
        "part": 2,
        "part_agree": 1,
        "part_agree_facades": ["f1"],
    }


def test_compare_scores_only_placings_both_methods_measured() -> None:
    wall = mfb.Wall(facade="f1", house="h1", gross_sf=400.0, openings_sf=100.0)
    both = dict(change_sf=25.0, true_change_sf=20.0, wall_net_sf=310.0)
    rows = [
        wps.Row("engineer", "f1", "h1", "p1", "file", "eave", True, None, **both),
        wps.Row(
            "engineer",
            "f1",
            "h1",
            "p1",
            "file",
            "side",
            True,
            None,
            change_sf=21.0,
            true_change_sf=20.0,
            wall_net_sf=302.0,
        ),
        # A placing the side method refused is left out of both methods' scores.
        wps.Row("engineer", "f1", "h1", "p2", "file", "eave", True, None, **both),
        wps.Row("engineer", "f1", "h1", "p2", "file", "side", True, "BASIS-GEO-024"),
    ]
    line = next(c for c in wps.compare(rows, [wall]) if c["setup"] == "file")
    assert line["placings"] == 2
    assert line["common"] == 1
    assert line["measured"] == {"eave": 2, "side": 1}
    assert line["eave"]["left_sf"] == 5.0
    assert line["side"]["left_sf"] == 1.0
    assert line["side_nearer"] == 1 and line["side_farther"] == 0
    assert round(line["side"]["wall_net_err_pct"], 3) == round(100 * 2 / 300, 3)
