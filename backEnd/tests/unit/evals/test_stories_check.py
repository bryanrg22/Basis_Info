"""The harness that sets the lidar wall height against the storeys on record
(:mod:`evals.stories_check`, EVAL_REPORT 207): the county's record read through a scripted
fetch (no network), the styles it compares, and its counts and tables on made-up houses."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import pytest

from basis.geo import shell
from evals import stories_check as sc

D = Decimal


class County:
    """A scripted county: one answer a layer, and every query kept."""

    def __init__(self, **answers: Any) -> None:
        self.answers = answers
        self.asked: list[tuple[str, Mapping[str, Any]]] = []

    def __call__(self, service: str, params: Mapping[str, Any]) -> dict[str, Any]:
        self.asked.append((service, dict(params)))
        return {"features": [{"attributes": a} for a in self.answers.get(service, [])]}


def test_a_house_on_one_parcel_is_read_by_its_parcel_number() -> None:
    county = County(
        **{
            sc.PARCELS: [{"PIN": "0123 45 0067"}],
            sc.DWELLINGS: [{"PARID": "0123 45 0067", "STYLE_DESC": "2 Story"}],
            sc.ADDITIONS: [{"FIRST_DESC": "Open Porch or Portico"}],
            sc.BUILDINGS: [{"BLDG_HEIGHT": 30.0}],
        }
    )
    got = sc.county_record(-77.1, 38.8, county)
    assert got["parcels"] == 1 and got["dwellings"][0]["STYLE_DESC"] == "2 Story"
    assert [s for s, _ in county.asked] == [sc.PARCELS, sc.DWELLINGS, sc.ADDITIONS, sc.BUILDINGS]
    assert county.asked[0][1]["geometry"] == "-77.1,38.8"
    assert county.asked[1][1]["where"] == "PARID='0123 45 0067'"
    assert sc.storeys_on_record(got) == (D(2), "2 Story")


@pytest.mark.parametrize("parcels", [[], [{"PIN": "a"}, {"PIN": "b"}]])
def test_a_point_on_no_parcel_or_on_two_asks_nothing_more(parcels: list[dict[str, Any]]) -> None:
    county = County(**{sc.PARCELS: parcels})
    got = sc.county_record(-77.1, 38.8, county)
    assert got == {"parcels": len(parcels)} and len(county.asked) == 1
    assert sc.storeys_on_record(got) == (None, None)


def test_a_quote_in_a_parcel_number_does_not_reach_the_query() -> None:
    county = County(**{sc.PARCELS: [{"PIN": "1' OR '1'='1"}]})
    sc.county_record(0.0, 0.0, county)
    assert county.asked[1][1]["where"] == "PARID='1 OR 1=1'"


@pytest.mark.parametrize(
    ("style", "storeys"),
    [
        ("1 Story", D(1)),
        ("1 1/2 Story", D("1.5")),
        ("2 Story", D(2)),
        ("3 Story", D(3)),
        ("Split Level 2-Levels", None),
        ("Split Foyer", None),
        (None, None),
    ],
)
def test_a_style_is_storeys_only_where_it_names_them(
    style: str | None, storeys: Decimal | None
) -> None:
    assert sc.storeys_on_record({"dwellings": [{"STYLE_DESC": style}]}) == (storeys, style)


def test_two_dwellings_on_a_parcel_are_not_compared() -> None:
    row = {"dwellings": [{"STYLE_DESC": "2 Story"}, {"STYLE_DESC": "1 Story"}]}
    assert sc.storeys_on_record(row) == (None, None)


def house(eave: float | None, marked: bool = False) -> dict[str, Any]:
    return {"eave_main_m": eave, "upper_roof": {"marked": marked, "share": 0.5 if marked else 0.0}}


LIDAR = {
    "low_marked": house(3.3, True),
    "low_plain": house(3.7),
    "tall": house(6.5),
    "tall_marked": house(5.3, True),
    "one": house(3.0),
    "half": house(5.4),
    "split": house(2.8, True),
    "refused": {"eave_main_m": None, "upper_roof": None},
}
RECORD = {
    "low_marked": (D(2), "2 Story"),
    "low_plain": (D(2), "2 Story"),
    "tall": (D(2), "2 Story"),
    "tall_marked": (D(2), "2 Story"),
    "one": (D(1), "1 Story"),
    "half": (D("1.5"), "1 1/2 Story"),
    "split": (None, "Split Level 2-Levels"),
    "refused": (D(2), "2 Story"),
}


def test_each_house_is_judged_by_the_product_s_own_verdict() -> None:
    rows = sc.compare(LIDAR, RECORD)
    assert rows["low_marked"]["under"] is True and rows["low_marked"]["reads"] == 1
    assert rows["tall"]["under"] is False and rows["tall"]["over"] is False
    assert rows["half"]["over"] is True and rows["half"]["under"] is False
    assert "under" not in rows["split"] and "under" not in rows["refused"]
    assert rows["split"]["upper_roof_marked"] is True and rows["split"]["storeys"] is None


def test_the_summary_counts_and_crosses_the_two_checks() -> None:
    s = sc.summarize(sc.compare(LIDAR, RECORD))
    assert (s["houses"], s["compared"]) == (8, 6)
    assert s["no_wall_height"] == ["refused"] and s["no_storeys"] == ["split"]
    assert s["under"] == ["low_marked", "low_plain"] and s["over"] == ["half"]
    assert s["by_storeys"]["2"] == {"houses": 4, "under": 2, "heights": [3.3, 3.7, 5.3, 6.5]}
    assert s["cross"] == {
        "both": ["low_marked"],
        "storeys_only": ["low_plain"],
        "planes_only": ["tall_marked"],
        "neither": ["half", "one", "tall"],
    }


def test_a_line_counts_only_the_two_storey_houses_under_it() -> None:
    rows = sc.compare(LIDAR, RECORD)
    assert sc.under_line(rows, 3.5) == ["low_marked"]
    assert sc.under_line(rows, 5.0) == ["low_marked", "low_plain"]
    assert sc.under_line(rows, 5.31) == ["low_marked", "low_plain", "tall_marked"]
    assert sc.under_line(rows, 9.0, whole=1) == ["half", "one"]
    assert shell.STOREY_EAVE_M[0] in sc.LINES  # the product's line is one of the candidates


def test_the_tables_name_the_houses_and_the_product_s_line() -> None:
    rows = sc.compare(LIDAR, RECORD)
    text = sc.markdown({"sets": {"county": {"rows": rows, "summary": sc.summarize(rows)}}})
    assert "8 houses; 6 compared (no wall height: 1; a style with no storey count: 1)" in text
    assert "| low_marked | 2 Story | 2 | 3.3 | 1 | yes | yes | 50 % |" in text
    assert "| split | Split Level 2-Levels |  | 2.8 |  |  | yes |" in text
    assert "| 5 (the product's) | 2 ['low_marked', 'low_plain'] |" in text
    assert "The storeys check alone: ['low_plain']. The roof planes alone: ['tall_marked']" in text


def test_the_measured_houses_bring_their_drawings_storeys() -> None:
    got = sc.measured_storeys()
    assert got and all(count is not None and count >= 1 for count, _ in got.values())
