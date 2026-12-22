"""The harness that reads a wall height from the roof's planes (:mod:`evals.wall_height_planes`,
EVAL_REPORT 208): the levels, each rule's height, and the three comparisons, on made-up
houses whose answers are known."""

from __future__ import annotations

from typing import Any

import pytest

from basis.geo import shell
from evals import wall_height_planes as wp


def plane(foot: float, returns: int, slope: float = 30.0) -> dict[str, Any]:
    return {"foot_m": foot, "returns": returns, "slope_deg": slope}


def house(eave: float | None, planes: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    return {"eave_main_m": eave, "planes": planes, **more}


# A two-storey block (700 returns from 6.0 m) behind a porch and a garage (300 from 3.0 m),
# read today at the porch's 3.0 m; section 206's note says 70 % of the roof starts at 6.1 m.
TWO_LEVEL = house(
    3.0,
    [plane(3.0, 200), plane(3.2, 100), plane(6.0, 400), plane(6.2, 300), plane(8.9, 50, 2.0)],
    upper_roof={"share": 0.7, "height_m": 6.1, "marked": True},
)
PLAIN = house(6.0, [plane(6.1, 500), plane(6.3, 500)], upper_roof={"share": 0.0, "height_m": None})


def test_sloped_planes_are_grouped_into_levels_by_their_feet() -> None:
    found = wp.levels(TWO_LEVEL["planes"])
    assert [[p["foot_m"] for p in level] for level in found] == [[3.0, 3.2], [6.0, 6.2]]
    assert [wp.returns_of(level) for level in found] == [300, 700]  # the flat strip is left out
    gap = shell.LEVEL_GAP_M
    assert len(wp.levels([plane(3.0, 10), plane(3.0 + gap - 0.01, 10)])) == 1
    assert len(wp.levels([plane(3.0, 10), plane(3.0 + gap, 10)])) == 2
    assert wp.levels([plane(3.0, 10, shell.UPPER_ROOF_SLOPE_DEG - 0.1), plane(4.0, 0)]) == []


def test_a_level_s_height_is_its_median_foot_by_returns() -> None:
    assert wp.height_of([plane(3.0, 200), plane(3.2, 100)]) == 3.0
    assert wp.height_of([plane(6.0, 300), plane(6.2, 400)]) == 6.2
    assert wp.height_of([plane(5.0, 1)]) == 5.0
    with pytest.raises(ValueError):
        wp.height_of([])


def test_each_rule_on_a_two_level_house() -> None:
    assert wp.heights(TWO_LEVEL) == {
        "main eave": 3.0,
        "most roof": 6.0,
        "highest quarter": 6.0,
        "highest third": 6.0,
        "highest half": 6.0,
        "main eave, corrected": 6.1,
    }
    assert set(wp.heights(PLAIN).values()) == {6.0, 6.1}
    assert wp.heights(PLAIN)["main eave, corrected"] == 6.0


def test_the_highest_level_holding_a_share_falls_back_to_the_most_roof() -> None:
    small_top = house(3.0, [plane(3.0, 800), plane(6.0, 200)])
    assert wp.highest_holding(0.25)(small_top) == 3.0  # the top level holds a fifth
    assert wp.highest_holding(0.2)(small_top) == 6.0
    three = house(3.0, [plane(3.0, 40), plane(6.0, 30), plane(9.0, 30)])
    assert wp.highest_holding(0.5)(three) == 3.0  # no level holds half: the most roof
    assert wp.most_roof(house(3.0, [])) is None and wp.highest_holding(0.5)(house(3.0, [])) is None


@pytest.mark.parametrize(
    ("note", "height"),
    [
        ({"share": 0.7, "height_m": 6.1}, 6.1),
        ({"share": wp.CORRECT_FROM, "height_m": 6.1}, 6.1),
        ({"share": wp.CORRECT_FROM - 0.01, "height_m": 6.1}, 3.0),  # under half: today's height
        ({"share": 0.7, "height_m": None}, 3.0),
        (None, 3.0),
    ],
)
def test_the_corrected_height_moves_only_where_half_the_roof_starts_above(
    note: dict[str, Any] | None, height: float
) -> None:
    assert wp.corrected(house(3.0, [], upper_roof=note)) == height
    assert wp.corrected(house(None, [], upper_roof=note)) is None  # no wall height: none made


def test_against_drawings_gives_each_rule_s_error() -> None:
    houses = {
        "low": {**TWO_LEVEL, "measured_eave_m": 6.0},
        "plain": {**PLAIN, "measured_eave_m": 6.25},
        "no_drawing": PLAIN,
        "refused": house(None, [], measured_eave_m=3.0),
    }
    got = wp.against_drawings(houses)
    assert sorted(got["rows"]) == ["low", "plain"]
    assert got["rows"]["low"]["error_pct"]["main eave"] == -50.0
    assert got["rows"]["low"]["error_pct"]["main eave, corrected"] == 1.7
    assert got["summary"]["main eave"] == {
        "houses": 2,
        "mean_abs_pct": 27.0,
        "mean_pct": -27.0,
        "worst_pct": -50.0,
        "over_10_pct": 1,
    }
    assert got["summary"]["main eave, corrected"]["over_10_pct"] == 0


def test_against_storeys_counts_under_and_over_the_record() -> None:
    houses = {"low": TWO_LEVEL, "plain": PLAIN, "one": house(6.0, [plane(6.0, 10)]), "none": PLAIN}
    on_record = {
        "low": {"whole": 2, "style": "2 Story"},
        "plain": {"whole": 2, "style": "2 Story"},
        "one": {"whole": 1, "style": "1 Story"},
        "none": {"style": "Split Level"},
    }
    got = wp.against_storeys(houses, on_record)
    assert sorted(got["rows"]) == ["low", "one", "plain"]
    assert got["summary"]["main eave"] == {
        "houses": 3,
        "as_recorded": 1,
        "under": ["low"],
        "over": ["one"],
    }
    assert got["summary"]["main eave, corrected"]["under"] == []
    assert got["rows"]["low"]["reads"]["most roof"] == 2


def test_moved_names_the_houses_a_rule_would_change() -> None:
    houses = {
        "low": TWO_LEVEL,
        "plain": PLAIN,  # 6.0 to 6.1: within a tenth
        "down": house(6.0, [plane(3.0, 900), plane(6.0, 100)]),
        "refused": house(None, [plane(3.0, 10)]),
    }
    got = wp.moved(houses)
    assert got["houses"] == 3
    assert got["rules"]["main eave"] == {"up": [], "down": []}
    assert got["rules"]["most roof"] == {"up": ["low"], "down": ["down"]}
    assert got["rules"]["main eave, corrected"] == {"up": ["low"], "down": []}


def test_the_tables_name_every_rule() -> None:
    houses = {"low": {**TWO_LEVEL, "measured_eave_m": 6.0}}
    doc = {
        "drawings": wp.against_drawings(houses),
        "storeys": wp.against_storeys(houses, {"low": {"whole": 2, "style": "2 Story"}}),
        "moved_county": wp.moved(houses),
    }
    text = wp.markdown(doc)
    for rule in wp.RULES:
        assert f"| {rule} |" in text
    assert "| low | 6.00 | 3.00 (-50.0 %) | 6.00 (+0.0 %) |" in text
    assert "| main eave | 1 | 0 | 1 ['low'] | 0 [] |" in text
    assert "| main eave, corrected | 1 ['low'] | 0 [] |" in text
