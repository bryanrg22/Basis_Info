"""The harness that counts the houses whose roof starts a level above the wall height
(:mod:`evals.upper_roof`, EVAL_REPORT 206): its candidates, its counts and its tables, on
made-up rows and on a synthetic house read through the product's own function."""

from __future__ import annotations

from typing import Any

import pytest

from basis.config import Settings
from basis.geo import shell
from basis.geo.geometry import from_mercator
from evals import upper_roof as ur

from ..geo.test_parcels_and_lidar import LAT, LON, box_m
from ..geo.test_shell import points
from ..geo.test_shell_keep import alone
from ..geo.test_shell_upper_roof import block_between_wings


def row(
    eave: float, planes: list[tuple[int, float, float]], marked: bool = False
) -> dict[str, Any]:
    return {
        "code": None,
        "eave_main_m": eave,
        "ridge_m": 8.0,
        "eave_above_share": 0.0,
        "seconds": {"derive": 0.1, "upper_roof": 0.05},
        "planes": [{"returns": n, "foot_m": f, "slope_deg": s} for n, f, s in planes],
        "upper_roof": {
            "share": 0.3 if marked else 0.0,
            "height_m": 6.0 if marked else None,
            "marked": marked,
        },
    }


REFUSED: dict[str, Any] = {"code": "BASIS-GEO-999", "refused": True, "seconds": {"derive": 0.1}}


def test_the_product_s_rule_is_one_of_the_candidates() -> None:
    assert ur.PRODUCT == (shell.UPPER_ROOF_SLOPE_DEG, shell.LEVEL_GAP_M, shell.UPPER_ROOF_SHARE)
    assert ur.PRODUCT[0] in ur.SLOPES and ur.PRODUCT[1] in ur.GAPS and ur.PRODUCT[2] in ur.SHARES
    got = ur.candidates({"a": {}})
    assert len(got) == len(ur.SLOPES) * len(ur.GAPS) * len(ur.SHARES)
    assert sum(1 for c in got if c["product"]) == 1


def test_a_candidate_s_share_is_the_returns_on_planes_that_pass_both_lines() -> None:
    r = row(3.0, [(300, 3.0, 25.0), (100, 6.0, 30.0), (100, 6.0, 5.0)])
    assert ur.share_under(r, 10.0, 1.5) == pytest.approx(0.2)
    assert ur.share_under(r, 0.0, 1.5) == pytest.approx(0.4)  # the flat plane too
    assert ur.share_under(r, 10.0, 3.5) == 0.0  # no plane starts that high
    assert ur.marked_by(r, 10.0, 1.5, 0.20) and not ur.marked_by(r, 10.0, 1.5, 0.25)


def test_a_house_with_no_main_eave_has_no_share_and_is_never_marked() -> None:
    assert ur.share_under(REFUSED, 0.0, 1.0) is None
    assert ur.share_under(row(3.0, []), 0.0, 1.0) is None
    assert not ur.marked_by(REFUSED, 0.0, 1.0, 0.1)


def test_the_candidates_name_the_houses_each_marks_set_by_set() -> None:
    sets = {
        "measured": {"m1": row(6.0, [(400, 6.0, 30.0)])},
        "population": {
            "h1": row(3.0, [(300, 3.0, 25.0), (200, 6.0, 30.0)]),
            "h2": row(3.0, [(450, 3.0, 25.0), (50, 6.0, 30.0)]),
            "h3": REFUSED,
        },
    }
    got = {(c["slope_deg"], c["gap_m"], c["share"]): c for c in ur.candidates(sets)}
    assert (
        got[(10.0, 1.5, 0.20)]["population"] == ["h1"] and got[(10.0, 1.5, 0.20)]["measured"] == []
    )
    assert got[(10.0, 1.5, 0.10)]["population"] == ["h1", "h2"]
    assert got[(10.0, 1.5, 0.20)]["product"] is True and got[(0.0, 1.5, 0.20)]["product"] is False


def test_the_summary_counts_the_product_s_marks_and_leaves_refused_houses_out() -> None:
    houses = {
        "a": row(3.0, [(1, 3.0, 20.0)], marked=True),
        "b": row(3.0, [(1, 3.0, 20.0)]),
        "c": REFUSED,
    }
    got = ur.summarize(houses)
    assert (got["houses"], got["with_main_eave"], got["marked"]) == (3, 2, ["a"])
    assert got["rows"]["a"]["share"] == 0.3 and got["rows"]["a"]["upper_m"] == 6.0
    assert got["seconds_median"] == 0.05 and got["seconds_max"] == 0.05
    empty = ur.summarize({"c": REFUSED})
    assert (empty["with_main_eave"], empty["marked"], empty["seconds_median"]) == (0, [], None)


def test_a_marked_house_is_counted_under_its_reading_or_as_not_read() -> None:
    readings = {
        "a": {"read": "taller"},
        "b": {"read": "unclear"},
        "c": {"read": "nonsense"},
        "d": "x",
    }
    got = ur.read_counts(["a", "b", "c", "d", "e"], readings)
    assert got == {"taller": 1, "unclear": 1, "not taller": 0, "not read": 3}
    assert sum(ur.read_counts([], readings).values()) == 0


def test_the_tables_say_how_many_each_set_marks_and_which_rule_is_the_product_s() -> None:
    sets = {"population": {"h1": row(3.0, [(300, 3.0, 25.0), (200, 6.0, 30.0)], marked=True)}}
    doc = {
        "sets": {n: ur.summarize(h) for n, h in sets.items()},
        "candidates": ur.candidates(sets),
        "readings": {"population": ur.read_counts(["h1"], {"h1": {"read": "taller"}})},
    }
    text = ur.markdown(doc)
    assert "1 of 1 houses have a main eave; the product's rule marks 1" in text
    assert "| h1 | 3.0 | 8.0 | 30 % | 6.0 |" in text
    assert text.count("| product |") == 1


def read(cols: Any) -> dict[str, Any]:
    x0, y0, x1, y1 = box_m(40)
    box = [*from_mercator(x0, y0), *from_mercator(x1, y1)]
    settings = Settings(_env_file=None, env="test")
    return ur.read_house(points(cols), (LON, LAT), box, (0.0, 0.0), None, settings)


def test_a_house_is_read_as_the_product_reads_it_and_its_planes_give_the_same_share() -> None:
    got = read(block_between_wings())
    assert got["code"] is None and "refused" not in got
    assert got["eave_main_m"] == pytest.approx(3.0, abs=0.3)
    note = got["upper_roof"]
    assert note["marked"] is True
    # the candidate at the product's constants is the product's own share, from the same planes
    assert ur.share_under(got, *ur.PRODUCT[:2]) == pytest.approx(note["share"], abs=1e-4)
    assert ur.marked_by(got, *ur.PRODUCT)
    assert sum(p["returns"] for p in got["planes"]) == note["returns"]
    plain = read(alone())
    assert plain["upper_roof"]["marked"] is False and not ur.marked_by(plain, *ur.PRODUCT)
