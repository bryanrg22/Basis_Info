"""A wall photo sized by the side of the building it shows (EVAL_REPORT 186;
``measurement.facade.side`` and ``facade.other_walls``, docs/api/OVERRIDES.md 4.1).

The side gives the wall's height; the photo then gives its length, which is checked against
the side's width. Where the two agree the wall is the whole side and is sized by both (the
agreeing-side rule of EVAL_REPORT 152.3); where they do not, the height alone stands and the
row is flagged. These tests hold that rule on a synthetic photographed wall (whose true size is
known), the planted mistakes it must catch (a side wider than the wall, a porch's eave given
for a two-storey wall), the refusals, the sentence, the stored body measuring again to the same
record, and several walls on several photos completing one building's row."""

from __future__ import annotations

import copy
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from basis.domain import traced
from basis.geo import facade as fc
from basis.geo import source_dates

from .test_traced_facade import (
    DOC,
    H_M,
    TRUE_NET_SF,
    TRUE_OPENINGS_M2,
    W_M,
    photographed,
    problems_of,
)
from .test_traced_facade import body as facade_body

FT = 1 / 0.3048
SF = FT * FT
GATHER = str(uuid.UUID(int=42))
OTHER_DOC = str(uuid.UUID(int=8))
FLOWN = source_dates.span(
    "USGS 3DEP lidar",
    source_dates.LIDAR,
    date(2020, 4, 15),
    date(2020, 5, 2),
    "data",
    "the points' GPS time",
)


def side(**over: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "side": "south",
        "width_ft": W_M * FT,
        "height_ft": H_M * FT,
        "from": "the lidar shell's south side (the building's wall height), USGS 3DEP lidar",
        "gather_id": GATHER,
        "tied_by": "street side",
        "captured": FLOWN.record(),
    }
    out.update(over)
    return out


def sided(the_side: dict[str, Any] | None = None, **facade: Any) -> dict[str, Any]:
    """The photographed wall sized by a side instead of a typed length."""
    out = facade_body()
    del out["facade"]["wall_length_ft"], out["facade"]["wall_length_from"]
    out["facade"]["side"] = side() if the_side is None else the_side
    out["facade"].update(facade)
    return copy.deepcopy(out)


# ------------------------------------------------------------------ one wall, one side


def test_a_side_as_wide_as_the_wall_sizes_it_by_both_and_says_so() -> None:
    got = traced.measure(sided())
    m = got.facade
    assert m is not None
    assert float(got.quantity) == pytest.approx(TRUE_NET_SF, abs=0.01)
    assert m["ruler"] == "both"  # re-measured with the side's width: the whole side
    check = m["side"]
    assert check["whole_side"] is True and check["side"] == "south"
    assert check["tied_by"] == "street side" and check["tolerance_pct"] == "10.00"
    assert abs(float(check["gap_pct"])) < 0.1
    assert float(check["photo_length_ft"]) == pytest.approx(W_M * FT, abs=0.02)
    assert traced.side_checks(got) == [check] and not traced.side_disagrees(got)
    flags = traced.review_flags(
        got, placed_in_service=None, after_service_days=365, error_flag_pct=Decimal(10)
    )
    assert traced.SIDE_DISAGREES not in flags
    sentence = traced.formula(got)
    assert "39.3701 ft long (the south side's width; the photo's own length" in sentence
    assert "10.4987 ft high (the south side's own height: the lidar shell's south side" in sentence
    assert "lidar flown 2020-04-15 to 2020-05-02; tied by street side" in sentence


def test_the_side_gives_the_height_when_it_is_not_this_whole_wall() -> None:
    """Planted: the side is 40 % wider than the wall on the photo (a wing, a porch in front).
    The height still sizes the wall correctly; the width is not used, the gap is kept and the
    row is flagged."""
    got = traced.measure(sided(side(width_ft=1.4 * W_M * FT)))
    m = got.facade
    assert m is not None and m["ruler"] == "height"
    assert float(got.quantity) == pytest.approx(TRUE_NET_SF, abs=0.01)
    check = m["side"]
    assert check["whole_side"] is False
    assert float(check["gap_pct"]) == pytest.approx(100 * (1 / 1.4 - 1), abs=0.05)
    assert traced.side_disagrees(got)
    flags = traced.review_flags(
        got, placed_in_service=None, after_service_days=365, error_flag_pct=Decimal(10)
    )
    assert flags[-1] == traced.SIDE_DISAGREES
    sentence = traced.formula(got)
    assert "measured on the photo: -28.57 % from the south side's" in sentence
    assert "so the photo shows part of that side" in sentence


def test_a_porch_eave_given_for_a_two_storey_wall_is_caught_by_the_width() -> None:
    """Planted: the shell's one eave is a porch's, half the wall's height. Sized by it the
    wall reads half as long; the side's width catches it, and the row is flagged rather than
    sized by both (which would hide the mistake behind the right length)."""
    got = traced.measure(sided(side(height_ft=0.5 * H_M * FT)))
    m = got.facade
    assert m is not None and m["ruler"] == "height"
    assert float(m["side"]["gap_pct"]) == pytest.approx(-50.0, abs=0.05)
    assert m["side"]["whole_side"] is False
    assert float(got.quantity) == pytest.approx(
        (0.25 * W_M * H_M - 0.25 * TRUE_OPENINGS_M2) * SF, abs=0.05
    )
    assert traced.side_disagrees(got)


# The gap is the photo's length against the side's width: 10 % of the width either way.
@pytest.mark.parametrize("ratio", [0.915, 1.095])
def test_within_ten_percent_is_the_whole_side(ratio: float) -> None:
    got = traced.measure(sided(side(width_ft=ratio * W_M * FT)))
    assert got.facade is not None and got.facade["side"]["whole_side"] is True
    assert got.facade["ruler"] == "both"
    # Sized by both: the face is the side's width times its height, less the openings.
    expected_gross = ratio * W_M * H_M * SF
    assert float(got.facade["gross_sf"]) == pytest.approx(expected_gross, rel=0.002)


@pytest.mark.parametrize("ratio", [0.89, 1.12])
def test_beyond_ten_percent_is_not(ratio: float) -> None:
    got = traced.measure(sided(side(width_ft=ratio * W_M * FT)))
    assert got.facade is not None and got.facade["side"]["whole_side"] is False
    assert got.facade["ruler"] == "height"


def test_the_tolerance_is_the_tie_checks_own() -> None:
    assert fc.SIDE_MATCH_PCT == 10.0


def test_a_stored_body_with_a_side_measures_again_to_the_same_record() -> None:
    first = traced.measure(sided() | {"drawn_by": "engineer", "verified": True})
    again = traced.measure(first.stored)
    assert again.record() == first.record()
    stored = first.stored["facade"]
    assert list(stored) == ["wall", "openings", "lens", "side"]
    assert stored["side"]["captured"] == FLOWN.record()


def test_a_side_without_a_gather_or_date_is_the_engineers_own_and_says_so() -> None:
    mine = side(tied_by="engineer", **{"from": "a tape on site"})
    del mine["gather_id"], mine["captured"]
    got = traced.measure(sided(mine))
    assert "gather_id" not in got.stored["facade"]["side"]
    assert "lidar's date not given; tied by engineer" in traced.formula(got)


def test_without_a_side_the_record_is_what_it_was() -> None:
    """The regression check: a body with no side stores and records exactly what it did."""
    got = traced.measure(facade_body())
    assert got.facade is not None and "side" not in got.facade
    assert "other_walls" not in got.facade
    assert traced.side_checks(got) == [] and not traced.side_disagrees(got)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"side": "up"}, "measurement.facade.side.side must be north, east, south or west"),
        ({"width_ft": 0}, "measurement.facade.side.width_ft must be"),
        ({"height_ft": True}, "measurement.facade.side.height_ft must be"),
        ({"from": " "}, "measurement.facade.side.from"),
        ({"tied_by": "guess"}, "measurement.facade.side.tied_by must be street side"),
        ({"gather_id": "x"}, "measurement.facade.side.gather_id must be a public records"),
        ({"captured": {"start": "2020"}}, "measurement.facade.side.captured must be a date"),
        ({"extra": 1}, "measurement.facade.side"),
    ],
)
def test_a_malformed_side_is_refused_in_plain_words(change: dict[str, Any], expected: str) -> None:
    found = problems_of(sided(side(**change)))
    assert any(p.startswith(expected) for p in found), found


def test_a_side_is_an_object() -> None:
    found = problems_of(sided("south"))  # type: ignore[arg-type]
    assert any(p.startswith("measurement.facade.side must be an object") for p in found)


@pytest.mark.parametrize("key", ["wall_length_ft", "wall_height_ft"])
def test_a_side_does_not_go_with_a_typed_ruler(key: str) -> None:
    found = problems_of(sided(**{key: 30.0}))
    assert any(p.startswith(f"measurement.facade.{key} does not go with side") for p in found)


def test_the_metrologys_refusals_stand_with_a_side() -> None:
    wall, openings = photographed(pitch=0.0)  # level, no lens: nothing to size the length by
    value = sided(wall=wall, openings=openings)
    del value["facade"]["lens"]
    found = problems_of(value)
    assert len(found) == 1 and "BASIS-GEO-024" in found[0]
    assert "give the lens, or the wall's length and height" in found[0]
    # Another refusal gets no lens hint: a wall too narrow in the photo needs a closer photo.
    narrow = sided(wall=[[100, 500], [200, 500], [200, 300], [100, 300]], openings=[])
    [problem] = problems_of(narrow)
    assert "BASIS-GEO-023" in problem and "give the lens" not in problem


# ------------------------------------------------------------------ several walls


WALLS_FT, HEIGHT_FT = 52.0 * FT, H_M * FT
WHOLE = {"walls_ft": WALLS_FT, "height_ft": HEIGHT_FT, "from": "the lidar shell's walls (2020)"}


def other(name: str = "east", **over: Any) -> dict[str, Any]:
    wall, openings = photographed(yaw=-20.0)
    out: dict[str, Any] = {
        "wall": wall,
        "openings": openings,
        "lens": {
            "focal_length_35mm": facade_body()["facade"]["lens"]["focal_length_35mm"],
            "from": "photo",
        },
        "side": side(side=name),
        "image": {"source": "Photo side.jpg uploaded to the study", "document_id": OTHER_DOC},
        "view": {"kind": "document", "id": OTHER_DOC, "width": 1024, "height": 768},
    }
    out.update(over)
    return out


def test_walls_on_other_photos_complete_the_buildings_row() -> None:
    one = traced.measure(sided(building=WHOLE))
    two = traced.measure(sided(building=WHOLE, other_walls=[other()]))
    m1, m2 = one.facade, two.facade
    assert m1 is not None and m2 is not None
    # Each wall is measured as it is alone; the building's rest is what the two leave.
    assert m2["net_sf"] == m1["net_sf"]
    second = m2["other_walls"][0]
    assert second["document_id"] == OTHER_DOC and second["side"]["side"] == "east"
    walls_net = float(m2["net_sf"]) + float(second["net_sf"])
    walls_gross = float(m2["gross_sf"]) + float(second["gross_sf"])
    expected = walls_net + (WALLS_FT * HEIGHT_FT - walls_gross) * 0.85
    assert float(two.quantity) == pytest.approx(expected, abs=0.02)
    whole = m2["building"]
    assert whole["walls_measured"] == 2
    assert float(whole["wall_gross_sf"]) == pytest.approx(walls_gross, abs=0.02)
    assert float(whole["wall_net_sf"]) == pytest.approx(walls_net, abs=0.02)
    # A second measured wall replaces 15 % of its face assumed with its own openings.
    true_second = (0.85 * 52.0 * H_M + 0.15 * 2 * W_M * H_M - 2 * TRUE_OPENINGS_M2) * SF
    assert float(two.quantity) == pytest.approx(true_second, rel=0.003)
    assert float(whole["corners_error_sf"]) > float(one.facade["building"]["corners_error_sf"])  # type: ignore[index]
    assert two.shape_count == 2 + 8 and two.cutout_count == 8
    sentence = traced.formula(two)
    assert "on 2 walls." in sentence and "on Photo side.jpg uploaded to the study" in sentence
    assert "less these walls'" in sentence
    again = traced.measure(two.stored)
    assert again.record() == two.record()
    # One wall with a building records no count of measured walls: the record it always was.
    assert "walls_measured" not in m1["building"] and "other_walls" not in m1


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            lambda: sided(other_walls=[other()]),
            "measurement.facade.other_walls goes with building",
        ),
        (
            lambda: (
                lambda v: (
                    (
                        v["facade"].pop("side"),
                        v["facade"].update(wall_height_ft=10.5, wall_height_from="the eave"),
                    )
                    and v
                )
            )(sided(building=WHOLE, other_walls=[other()])),
            "measurement.facade.side is required with other_walls",
        ),
        (
            lambda: sided(building=WHOLE, other_walls=[other("south")]),
            "measurement.facade.other_walls[0].side names the south side",
        ),
        (
            lambda: sided(
                building=WHOLE, other_walls=[{k: v for k, v in other().items() if k != "side"}]
            ),
            "measurement.facade.other_walls[0].side is required for another wall",
        ),
        (
            lambda: sided(building=WHOLE, other_walls=[other(image={"source": "x"})]),
            "measurement.facade.other_walls[0].image.document_id must be",
        ),
        (
            lambda: sided(building=WHOLE, other_walls=[other(view={"kind": "lonlat"})]),
            "measurement.facade.other_walls[0].view.kind must be document",
        ),
        (
            lambda: sided(building=WHOLE, other_walls=[]),
            "measurement.facade.other_walls must be a list of 1 to 11",
        ),
        (
            lambda: sided(
                building={**WHOLE, "walls_ft": 2.5 * W_M * FT},
                other_walls=[other(), other("west")],
            ),
            "measurement.facade.other_walls with the first wall come to",
        ),
    ],
)
def test_more_walls_are_refused_in_plain_words(value: Any, expected: str) -> None:
    found = problems_of(value())
    assert any(p.startswith(expected) for p in found), found


def test_an_other_wall_with_a_typed_ruler_instead_of_its_side_is_refused() -> None:
    wall = other(wall_length_ft=30.0, wall_length_from="typed")
    found = problems_of(sided(building=WHOLE, other_walls=[wall]))
    assert any("other_walls[0].wall_length_ft does not go with side" in p for p in found), found


def test_one_other_wall_disagreeing_flags_the_row() -> None:
    wall = other(side=side(side="east", width_ft=2.0 * W_M * FT))
    got = traced.measure(sided(building=WHOLE, other_walls=[wall]))
    assert [c["whole_side"] for c in traced.side_checks(got)] == [True, False]
    assert traced.side_disagrees(got)


def test_the_route_reads_every_photo_a_measurement_names() -> None:
    """``other_walls`` photos are checked as documents of the study by the route; the parser
    keeps each one's document id."""
    got = traced.measure(sided(building=WHOLE, other_walls=[other()]))
    assert got.stored["facade"]["other_walls"][0]["image"]["document_id"] == OTHER_DOC
    assert got.stored["image"]["document_id"] == DOC
