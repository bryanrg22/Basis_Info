"""A wall measured on a photo, completed with the rest of the building (EVAL_REPORT 157;
``measurement.facade.building``, :func:`basis.domain.measure_drafts.building_walls`).

A facade is one wall and the siding row is the whole building's. With ``building`` the quantity
is the wall's net face as measured plus the other walls' face (the building's wall face less
this wall's gross face, less the 15 % of openings today's formula assumes). These tests hold the
arithmetic against numbers worked out here, the refusals (a wall that cannot be a side of that
building), the expected error and its flags, the sentence, that a body without ``building`` is
exactly what it was, and that the building's walls offered from a stored lidar shell are the
siding draft's own: the same length, the same height, refused wherever that draft is."""

from __future__ import annotations

import copy
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from basis.domain import measure_drafts as md
from basis.domain import traced
from basis.domain.measurements import WALL_OPENINGS_SHARE
from basis.geo import shell

from .test_shell import cloud, derive

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "domain"))
from test_traced_facade import (  # noqa: E402
    H_M,
    TRUE_NET_SF,
    TRUE_OPENINGS_M2,
    W_M,
    problems_of,
)
from test_traced_facade import body as facade_body  # noqa: E402

FT = 1 / 0.3048
SF = FT * FT
GATHER = str(uuid.UUID(int=42))
# A building 52 m round (the synthetic house's 16 x 10 m walls), its walls as high as the
# photographed wall: the wall on the photo (12 m) is one of its sides.
WALLS_FT, HEIGHT_FT = 52.0 * FT, H_M * FT
WHOLE = {"walls_ft": WALLS_FT, "height_ft": HEIGHT_FT, "from": "the lidar shell's walls (2020)"}


def with_building(building: Any = None, **facade: Any) -> dict[str, Any]:
    value = facade_body(facade={"building": WHOLE if building is None else building, **facade})
    return copy.deepcopy(value)


def expected_total_sf(wall_gross_sf: float, wall_net_sf: float) -> float:
    return wall_net_sf + (WALLS_FT * HEIGHT_FT - wall_gross_sf) * 0.85


def test_the_quantity_is_the_wall_as_measured_plus_the_other_walls_less_15_percent() -> None:
    alone = traced.measure(facade_body())
    got = traced.measure(with_building())
    assert alone.facade is not None and got.facade is not None
    whole = got.facade["building"]
    # The wall itself is measured exactly as it is without the building.
    assert got.facade["net_sf"] == alone.facade["net_sf"] == whole["wall_net_sf"]
    assert got.facade["gross_sf"] == alone.facade["gross_sf"] == whole["wall_gross_sf"]
    assert float(whole["wall_net_sf"]) == pytest.approx(TRUE_NET_SF, rel=0.002)
    # Worked here from the true wall: 0.85 x the building + 0.15 x the wall - its openings.
    true_total = (0.85 * 52.0 * H_M + 0.15 * W_M * H_M - TRUE_OPENINGS_M2) * SF
    assert float(got.quantity) == pytest.approx(true_total, rel=0.002)
    assert float(got.quantity) == pytest.approx(
        expected_total_sf(float(whole["wall_gross_sf"]), float(whole["wall_net_sf"])), abs=0.02
    )
    assert got.area_sf == got.quantity and whole["net_sf"] == format(got.quantity, "f")
    assert float(whole["gross_sf"]) == pytest.approx(WALLS_FT * HEIGHT_FT, abs=0.01)
    assert float(whole["rest_gross_sf"]) == pytest.approx(
        float(whole["gross_sf"]) - float(whole["wall_gross_sf"]), abs=0.02
    )
    assert float(whole["rest_net_sf"]) == pytest.approx(
        float(whole["rest_gross_sf"]) * 0.85, abs=0.02
    )
    assert whole["rest_openings_share"] == "0.15"
    assert float(whole["measured_pct"]) == pytest.approx(100 * W_M / 52.0, rel=0.002)
    assert (whole["walls_ft"], whole["height_ft"]) == (
        format(Decimal(str(WALLS_FT)).quantize(Decimal("0.01")), "f"),
        format(Decimal(str(HEIGHT_FT)).quantize(Decimal("0.01")), "f"),
    )


def test_the_share_taken_off_the_other_walls_is_the_formulas_own() -> None:
    assert traced.REST_OPENINGS_SHARE is WALL_OPENINGS_SHARE == Decimal("0.15")


def test_a_wall_whose_openings_are_the_assumed_share_leaves_the_lidar_row_as_it_was() -> None:
    """The check on the arithmetic's meaning: measure a wall whose openings are exactly 15 % of
    it and the building's siding is what the lidar row alone gives, 0.85 of the wall face."""
    value = with_building()
    value["facade"]["openings"] = []
    bare = traced.measure(value)
    assert bare.facade is not None
    gross = float(bare.facade["gross_sf"])
    # No opening: the total is the lidar row plus the 15 % it wrongly took off this wall.
    assert float(bare.quantity) == pytest.approx(
        0.85 * WALLS_FT * HEIGHT_FT + 0.15 * gross, abs=0.02
    )
    got = traced.measure(with_building())
    assert got.facade is not None
    openings = float(got.facade["openings_sf"])
    assert float(got.quantity) - 0.85 * WALLS_FT * HEIGHT_FT == pytest.approx(
        0.15 * gross - openings, abs=0.03
    )


def test_without_the_building_a_facade_is_exactly_what_it_was() -> None:
    plain = traced.measure(facade_body())
    null = traced.measure(facade_body(facade={"building": None}))
    assert null.record() == plain.record() and null.quantity == plain.quantity
    assert plain.facade is not None and "building" not in plain.facade
    assert "building" not in plain.stored["facade"]
    assert traced.formula(null) == traced.formula(plain)
    assert "other walls" not in traced.formula(plain)


def test_square_yards_and_both_rulers() -> None:
    sf = traced.measure(with_building())
    sy = traced.measure({**with_building(), "unit": "SY"})
    assert float(sy.quantity) == pytest.approx(float(sf.quantity) / 9, abs=0.01)
    both = with_building(wall_height_ft=HEIGHT_FT, wall_height_from="the lidar shell's eave (2020)")
    del both["facade"]["lens"]
    got = traced.measure(both)
    assert got.facade is not None and got.facade["ruler"] == "both"
    # With both given the wall is the rectangle given: its gross is exact.
    assert float(got.facade["gross_sf"]) == pytest.approx(W_M * H_M * SF, abs=0.01)
    assert float(got.quantity) == pytest.approx(
        expected_total_sf(float(got.facade["gross_sf"]), float(got.facade["net_sf"])), abs=0.02
    )


def test_the_stored_body_is_kept_and_measures_back_to_the_same_quantity() -> None:
    given = {**WHOLE, "gather_id": GATHER.upper(), "error_pct": 6.4, "from": "  the shell  "}
    got = traced.measure(with_building(given))
    kept = got.stored["facade"]["building"]
    assert kept == {
        "walls_ft": WALLS_FT,
        "height_ft": HEIGHT_FT,
        "from": "the shell",
        "gather_id": GATHER,
        "error_pct": 6.4,
    }
    again = traced.measure(got.stored)
    assert again.quantity == got.quantity and again.record() == got.record()
    assert got.record()["facade_measured"]["building"]["net_sf"] == format(got.quantity, "f")
    plain = traced.measure(with_building())
    assert set(plain.stored["facade"]["building"]) == {"walls_ft", "height_ft", "from"}


@pytest.mark.parametrize(
    ("building", "said"),
    [
        ("the shell", "facade.building must be an object with walls_ft, height_ft and from"),
        ([WALLS_FT, HEIGHT_FT], "facade.building must be an object"),
        ({"walls_ft": WALLS_FT}, "facade.building.height_ft must be a number"),
        ({"walls_ft": WALLS_FT, "height_ft": HEIGHT_FT}, "facade.building.from must be text"),
        ({**WHOLE, "walls_ft": 0}, "facade.building.walls_ft must be above 0"),
        ({**WHOLE, "walls_ft": True}, "facade.building.walls_ft must be a number"),
        ({**WHOLE, "walls_ft": 1e9}, "facade.building.walls_ft must be above 0 and at most"),
        ({**WHOLE, "height_ft": -3}, "facade.building.height_ft must be above 0"),
        ({**WHOLE, "height_ft": 1001}, "facade.building.height_ft must be above 0 and at most"),
        ({**WHOLE, "from": " "}, "facade.building.from must be text of 1 to 200 characters"),
        ({**WHOLE, "from": "x" * 201}, "facade.building.from must be text"),
        ({**WHOLE, "gather_id": "the newest"}, "facade.building.gather_id must be a public"),
        ({**WHOLE, "gather_id": 7}, "facade.building.gather_id must be a public records"),
        ({**WHOLE, "error_pct": -1}, "facade.building.error_pct must be from 0 to 100"),
        ({**WHOLE, "error_pct": 100.5}, "facade.building.error_pct must be from 0 to 100"),
        ({**WHOLE, "error_pct": "6.4"}, "facade.building.error_pct must be a number"),
        ({**WHOLE, "openings_share": 0.1}, "facade.building has unknown keys: openings_share"),
    ],
)
def test_a_building_that_is_not_one_is_refused_by_name(building: Any, said: str) -> None:
    problems = problems_of(with_building(building))
    assert any(said in p for p in problems), problems


def test_a_wall_that_cannot_be_a_side_of_that_building_is_refused() -> None:
    # One side of a closed outline is shorter than half its perimeter: 12 m of 24 m is not.
    half = problems_of(with_building({**WHOLE, "walls_ft": 2 * W_M * FT}))
    assert len(half) == 1 and "shorter than half of all its walls together" in half[0]
    assert "measurement.facade.building.walls_ft" in half[0]
    just = traced.measure(with_building({**WHOLE, "walls_ft": 2 * W_M * FT * 1.01}))
    assert just.quantity > 0
    # Long enough, but so low that the one wall has more face than the whole building.
    low = problems_of(with_building({**WHOLE, "height_ft": 2.0}))
    assert len(low) == 1 and "the two do not describe one building" in low[0]
    assert "measurement.facade.building has" in low[0]


def test_the_expected_error_counts_the_buildings_walls_when_their_error_is_given() -> None:
    alone = traced.measure(facade_body())
    unknown = traced.measure(with_building())
    assert alone.expected_error_pct is not None and unknown.expected_error_pct is None
    assert traced.review_flags(
        unknown, placed_in_service=None, after_service_days=365, error_flag_pct=Decimal(10)
    ) == [traced.UNDATED, traced.ERROR_UNKNOWN]
    known = traced.measure(with_building({**WHOLE, "error_pct": 6.4}))
    assert known.facade is not None and known.expected_error_pct is not None
    corners = float(known.facade["building"]["corners_error_sf"])
    assert 0 < corners < 0.02 * float(known.quantity)
    by_hand = 100 * (corners + 0.064 * 0.85 * WALLS_FT * HEIGHT_FT) / float(known.quantity)
    assert float(known.expected_error_pct) == pytest.approx(by_hand, abs=0.011)
    # The whole building at the lidar's 6.4 % is under the 10 % flag; at 12 % it is over.
    flags = traced.review_flags(
        known, placed_in_service=None, after_service_days=365, error_flag_pct=Decimal(10)
    )
    assert flags == [traced.UNDATED]
    coarse = traced.measure(with_building({**WHOLE, "error_pct": 12}))
    assert traced.COARSE in traced.review_flags(
        coarse, placed_in_service=None, after_service_days=365, error_flag_pct=Decimal(10)
    )
    exact = traced.measure(with_building({**WHOLE, "error_pct": 0}))
    assert exact.expected_error_pct is not None
    assert float(exact.expected_error_pct) == pytest.approx(
        100 * corners / float(exact.quantity), abs=0.011
    )


def test_the_sentence_says_what_was_measured_and_what_was_assumed() -> None:
    got = traced.measure(with_building({**WHOLE, "error_pct": 6.4, "gather_id": GATHER}))
    assert got.facade is not None
    whole = got.facade["building"]
    said = traced.formula(got)
    assert said.startswith(f"{got.quantity:,} SF net siding: ")
    for part in (
        f"{Decimal(whole['wall_net_sf']):,} SF measured by the engineer on Photo front.jpg",
        f"plus the building's other walls, {Decimal(whole['rest_net_sf']):,} SF: ",
        f"{whole['walls_ft']} ft of wall x {whole['height_ft']} ft (the lidar shell's walls "
        f"(2020)) = {Decimal(whole['gross_sf']):,} SF",
        f"less this wall's {Decimal(whole['wall_gross_sf']):,} SF, less 15 % openings (assumed",
        "nobody measured those walls' openings",
        f"expected error up to {got.expected_error_pct} % (the building's walls at the 6.4 % "
        "measured for their source; the assumed openings share and the wall's length not counted)",
    ):
        assert part in said, part
    unknown = traced.formula(traced.measure(with_building()))
    assert "expected error unknown (the building's walls as given, their error not stated)" in (
        unknown
    )
    drafted = with_building()
    drafted |= {"drawn_by": "model:sam3@facade-v1", "verified": False}
    assert "SF drafted by Basis on Photo front.jpg" in traced.formula(traced.measure(drafted))
    assert traced.formula(traced.measure(drafted)).endswith("; not verified")


def test_an_edit_keeps_the_wall_it_replaced() -> None:
    value = with_building()
    value["original"] = facade_body(drawn_by="model:sam3@facade-v1", verified=False)
    value |= {"drawn_by": "engineer", "verified": True}
    got = traced.measure(value)
    assert got.original is not None and got.original.quantity < got.quantity
    assert f"replaces {got.original.quantity:,} SF drafted by Basis" in traced.formula(got)


# ------------------------------------------------------------ the walls from a stored shell


def record(**kw: Any) -> dict[str, Any]:
    return shell.as_record(derive(cloud(), overhang_m=0.5, **kw))


def source(rec: dict[str, Any], **kw: Any) -> md.ShellSource:
    return md.ShellSource(GATHER, kw.pop("project", "IA_Test_2020"), 2020, rec, **kw)


def test_the_buildings_walls_are_the_siding_drafts_own() -> None:
    rec = record()
    walls = md.building_walls(source(rec))
    assert isinstance(walls, md.BuildingWalls)
    drafts, skipped = md.exterior_drafts(source(rec), {}, {})
    siding = drafts["siding"]
    assert skipped == {} and siding.shape is not None
    assert walls.walls_ft == siding.shape.length_ft
    assert float(walls.walls_ft) / FT == pytest.approx(52, rel=0.01)
    assert float(walls.height_ft) == siding.shape.height_ft
    assert float(walls.height_ft) / FT == pytest.approx(3.0, abs=0.1)
    # The face is the two as offered (to the cent) multiplied, which is what a measurement
    # computes from them: within a few cents of the draft's own unrounded product.
    assert walls.gross_sf == (walls.walls_ft * walls.height_ft).quantize(Decimal("0.01"))
    assert abs(walls.gross_sf - siding.shape.quantity) <= Decimal("0.05")
    # So the lidar row is 0.85 of what the photo's wall is completed with.
    assert abs(siding.quantity - walls.gross_sf * Decimal("0.85")) <= Decimal("0.05")
    assert walls.error_pct == md.EXTERIOR_ERROR_PCT["siding"][0] == Decimal("6.4")
    assert walls.gather_id == GATHER
    assert (
        walls.source
        == "the lidar shell's walls and wall height, USGS 3DEP lidar IA_Test_2020 (2020)"
    )
    assert walls.body() == {
        "walls_ft": float(walls.walls_ft),
        "height_ft": float(walls.height_ft),
        "from": walls.source,
        "gather_id": GATHER,
        "error_pct": 6.4,
    }


def test_the_walls_complete_a_photo_and_come_back_as_the_shells() -> None:
    walls = md.building_walls(source(record()))
    assert isinstance(walls, md.BuildingWalls)
    got = traced.measure(with_building(walls.body()))
    assert got.facade is not None
    assert walls.differs(got.stored["facade"]["building"]) is None
    assert got.facade["building"]["gross_sf"] == format(walls.gross_sf, "f")
    assert got.expected_error_pct is not None and Decimal(6) < got.expected_error_pct < Decimal(7)


@pytest.mark.parametrize("key", ["walls_ft", "height_ft", "error_pct"])
def test_a_building_that_is_not_the_shells_is_named(key: str) -> None:
    walls = md.building_walls(source(record()))
    assert isinstance(walls, md.BuildingWalls)
    mine = walls.body()
    assert walls.differs(mine) is None
    assert walls.differs({**mine, key: mine[key] + 0.004}) is None  # the cent's rounding
    off = walls.differs({**mine, key: mine[key] + 0.02})
    assert off is not None and off.startswith(f"{key} must be ") and "the shell's own" in off
    gone = walls.differs({k: v for k, v in mine.items() if k != key})
    assert gone is not None and gone.startswith(f"{key} must be ")
    assert walls.differs({**mine, key: True}) is not None


def test_the_source_names_a_second_lidar_source_and_stays_short() -> None:
    rec = record()
    named = md.building_walls(source(rec, source_name="NOAA Digital Coast lidar"))
    assert isinstance(named, md.BuildingWalls)
    assert named.source == (
        "the lidar shell's walls and wall height, NOAA Digital Coast lidar IA_Test_2020 (2020)"
    )
    long = md.building_walls(source(rec, project="USGS_LPC_" + "X" * 141))
    assert isinstance(long, md.BuildingWalls)
    assert long.source == "the lidar shell's walls and wall height, USGS 3DEP lidar (2020)"
    assert len(long.source) <= traced.MAX_VIEW_TEXT
    assert traced.measure(with_building(long.body())).quantity > 0


def test_no_walls_where_the_siding_draft_is_refused() -> None:
    rec = record()
    # The walls the shell refused: no siding, the draft's own reason.
    no_walls = {**rec, "wall_outline": None}
    _, skipped = md.exterior_drafts(source(no_walls), {}, {})
    assert md.building_walls(source(no_walls)) == skipped["siding"]
    # No eave height.
    flat = {**rec, "eave_main_m": None}
    assert md.building_walls(source(flat)) == "no main eave height (no roof plane)"
    # Re-reads that disagree, under the product's wall-height rule.
    shaky = {
        **rec,
        "wall_height": {
            "reads": 9,
            "agree": 5,
            "steady": False,
            "median_m": 3.0,
            "heights_m": [3.0, 3.0, 3.0, 3.0, 3.0, 4.2, 4.3, 4.4, 4.5],
        },
    }
    refused = md.building_walls(source(shaky), wall_height="reread")
    assert isinstance(refused, str) and "did not hold when the points were read again" in refused
    assert isinstance(md.building_walls(source(shaky)), md.BuildingWalls)  # on the one read
    # A roof far from the footprint on record, under the size check.
    structure = {"area_m2": 20.0, "name": "a footprint on record", "outline": []}
    small = md.building_walls(source(rec, structure=structure), size_check="refuse")
    assert isinstance(small, str) and "it may not be this building's roof" in small


def test_the_reread_median_is_the_height_offered() -> None:
    rec = record()
    steady = {
        **rec,
        "wall_height": {
            "reads": 9,
            "agree": 9,
            "steady": True,
            "median_m": 3.3,
            "heights_m": [3.3] * 9,
        },
    }
    walls = md.building_walls(source(steady), wall_height="reread")
    assert isinstance(walls, md.BuildingWalls)
    assert float(walls.height_ft) == pytest.approx(3.3 * FT, abs=0.005)
    one = md.building_walls(source(steady))
    assert isinstance(one, md.BuildingWalls) and one.height_ft < walls.height_ft
