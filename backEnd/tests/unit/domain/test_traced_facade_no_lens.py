"""A wall photo sized without its lens (EVAL_REPORT 187; ``measurement.facade.no_lens``,
docs/api/OVERRIDES.md 4.1).

A photo with no lens in its file is refused today when it is level and square-on (no vanishing
point: ``BASIS-GEO-024``). With ``no_lens: "v1"`` the wall is sized by the four corners of a known
rectangle (a side the photo shows whole, or a length and height typed), or near square-on by one
known dimension within a bound, and refused past it (``BASIS-GEO-039``). These tests hold that on
synthetic photographed walls whose true size is known: what the record says (how it was sized,
the bound, what sized it with its source and date), the sentence, the flags, the refusals, the
stored body measuring again to the same record, and that a body without ``no_lens`` is what it
always was."""

from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any

import pytest

from basis.domain import traced
from basis.geo import facade as fc

from .test_traced_facade import TRUE_NET_SF, W_M, body, photographed, problems_of
from .test_traced_facade_side import WHOLE, other, side

FT = 1 / 0.3048


def level(yaw: float = 3.0) -> tuple[list[list[float]], list[dict[str, Any]]]:
    """The wall photographed level and nearly square-on (the client's north and south)."""
    return photographed(yaw=yaw, pitch=0.0, distance=14.0, hfov=70.0)


def no_lens_body(
    *, yaw: float = 3.0, the_side: dict[str, Any] | None = None, **facade: Any
) -> dict[str, Any]:
    """The level wall sized by its side, no lens in the file, ``no_lens: v1``."""
    wall, openings = level(yaw)
    out = body()
    f = out["facade"]
    del f["wall_length_ft"], f["wall_length_from"], f["lens"]
    f.update(
        {
            "wall": wall,
            "openings": openings,
            "side": side() if the_side is None else the_side,
            "no_lens": "v1",
        }
    )
    f.update(facade)
    return copy.deepcopy(out)


def test_a_level_square_on_photo_is_refused_today_and_sized_with_no_lens() -> None:
    without = no_lens_body()
    del without["facade"]["no_lens"]
    [problem] = problems_of(without)
    assert "BASIS-GEO-024" in problem
    got = traced.measure(no_lens_body())
    m = got.facade
    assert m is not None
    # The side's width agrees with the square-on length: the whole side, by four corners.
    assert m["ruler"] == "both" and m["side"]["whole_side"] is True
    assert float(got.quantity) == pytest.approx(TRUE_NET_SF, abs=0.05)
    record = m["no_lens"]
    assert record["method"] == "v1" and record["sized"] == "four corners"
    assert Decimal(record["bound_pct"]) < 1
    assert record["max_focal_35mm"] == "50.00" and record["tolerance_pct"] == "5.00"
    # What sized it, with its source and that source's date.
    assert record["sized_by"].startswith("the south side's height and width: the lidar shell")
    assert "lidar flown 2020-04-15 to 2020-05-02" in record["sized_by"]
    sentence = traced.formula(got)
    assert "no lens: sized by the four corners of the known rectangle" in sentence


def test_part_of_a_side_is_sized_square_on_and_flagged() -> None:
    """Planted: the side is 40 % wider than the wall photographed (a wing). The square-on
    length stands with its bound, the width is not used, the row is flagged."""
    got = traced.measure(no_lens_body(the_side=side(width_ft=1.4 * W_M * FT)))
    m = got.facade
    assert m is not None and m["ruler"] == "height"
    assert m["side"]["whole_side"] is False and traced.side_disagrees(got)
    record = m["no_lens"]
    assert record["sized"] == "near square-on"
    assert record["sized_by"].startswith("the south side's height: the lidar shell")
    bound = Decimal(record["bound_pct"])
    # The length is short by cos(3 degrees) at most the bound; the quantity is the true net
    # within the bound.
    assert abs(float(m["length_ft"]) / (W_M * FT) - 1) * 100 <= float(bound) + 1e-6
    assert abs(float(got.quantity) / TRUE_NET_SF - 1) * 100 <= float(bound) + 0.1
    # The bound is counted in the expected error.
    assert got.expected_error_pct is not None and got.expected_error_pct >= bound
    flags = traced.review_flags(
        got, placed_in_service=None, after_service_days=365, error_flag_pct=Decimal(10)
    )
    assert traced.SIDE_DISAGREES in flags
    sentence = traced.formula(got)
    assert f"no lens: sized near square-on, within {record['bound_pct']} % for any lens up to " in (
        sentence
    )
    assert "50 mm (counted in the expected error)" in sentence


def test_an_oblique_photo_without_a_lens_is_refused_with_the_new_code() -> None:
    [problem] = problems_of(no_lens_body(yaw=30.0))
    assert "measurement.facade.wall cannot be measured" in problem
    assert "BASIS-GEO-039" in problem
    assert "too far from square-on to size without its lens" in problem


def test_a_typed_height_says_what_sized_it() -> None:
    sent = no_lens_body()
    del sent["facade"]["side"]
    sent["facade"] |= {"wall_height_ft": 3.2 * FT, "wall_height_from": "typed by the engineer"}
    got = traced.measure(sent)
    m = got.facade
    assert m is not None and m["ruler"] == "height"
    assert m["no_lens"]["sized"] == "near square-on"
    assert m["no_lens"]["sized_by"] == "the wall's height: typed by the engineer"


def test_a_typed_length_says_what_sized_it() -> None:
    sent = no_lens_body()
    del sent["facade"]["side"]
    sent["facade"] |= {"wall_length_ft": W_M * FT, "wall_length_from": "typed by the engineer"}
    got = traced.measure(sent)
    m = got.facade
    # Sized by the length alone: the record keeps the shape it always had (no ruler member).
    assert m is not None and "ruler" not in m
    assert m["no_lens"]["sized_by"] == "the wall's length: typed by the engineer"
    assert float(m["height_ft"]) == pytest.approx(3.2 * FT, rel=0.01)


def test_both_typed_are_four_corners_with_nothing_assumed() -> None:
    sent = no_lens_body(yaw=35.0)  # oblique: four corners need no square-on view
    del sent["facade"]["side"]
    sent["facade"] |= {
        "wall_length_ft": W_M * FT,
        "wall_length_from": "typed by the engineer",
        "wall_height_ft": 3.2 * FT,
        "wall_height_from": "typed by the engineer",
    }
    got = traced.measure(sent)
    m = got.facade
    assert m is not None
    assert m["no_lens"] == {
        "method": "v1",
        "sized": "four corners",
        "sized_by": "the wall's length: typed by the engineer; the wall's height: typed by the "
        "engineer",
    }
    assert float(got.quantity) == pytest.approx(TRUE_NET_SF, abs=0.05)
    # Regression: the same body without no_lens measures the same quantity, and its record
    # differs only by the no_lens members.
    plain = copy.deepcopy(sent)
    del plain["facade"]["no_lens"]
    before = traced.measure(plain)
    assert before.quantity == got.quantity
    assert before.expected_error_pct == got.expected_error_pct
    assert {k: v for k, v in m.items() if k != "no_lens"} == before.facade
    assert {k: v for k, v in got.stored["facade"].items() if k != "no_lens"} == before.stored[
        "facade"
    ]


def test_a_stored_body_measures_again_to_the_same_record() -> None:
    got = traced.measure(no_lens_body(the_side=side(width_ft=1.4 * W_M * FT)))
    assert got.stored["facade"]["no_lens"] == "v1"
    again = traced.measure(got.stored)
    assert again.facade == got.facade and again.quantity == got.quantity
    assert again.record() == got.record()
    assert list(got.stored["facade"]) == ["wall", "openings", "no_lens", "side"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("v2", "measurement.facade.no_lens must be v1"),
        (True, "measurement.facade.no_lens must be v1"),
    ],
)
def test_an_unknown_method_is_refused(value: Any, expected: str) -> None:
    found = problems_of(no_lens_body(no_lens=value))
    assert any(p.startswith(expected) for p in found)


def test_no_lens_does_not_go_with_a_lens() -> None:
    sent = no_lens_body(lens={"focal_length_35mm": 26.0, "from": "photo"})
    found = problems_of(sent)
    assert any(p.startswith("measurement.facade.no_lens does not go with lens") for p in found)


def test_other_walls_may_be_sized_without_their_lens() -> None:
    wall, openings = level(-3.0)
    lensless = other(wall=wall, openings=openings, no_lens="v1")
    del lensless["lens"]
    got = traced.measure(no_lens_body(building=WHOLE, other_walls=[lensless]))
    m = got.facade
    assert m is not None
    [second] = m["other_walls"]
    assert second["no_lens"]["sized"] == "four corners"
    assert "the east side's height and width" in second["no_lens"]["sized_by"]
    assert got.stored["facade"]["other_walls"][0]["no_lens"] == "v1"
    # Without no_lens, the same other wall is refused as today.
    del lensless["no_lens"]
    found = problems_of(no_lens_body(building=WHOLE, other_walls=[lensless]))
    assert any(
        "other_walls[0].wall cannot be measured" in p and "BASIS-GEO-024" in p for p in found
    )


def test_the_bound_constants_are_the_ones_measured() -> None:
    # EVAL_REPORT 187: a lens up to 50 mm, 5 % (a change to either needs that section again).
    assert fc.NO_LENS_MAX_FOCAL_35MM == 50.0
    assert fc.NO_LENS_TOLERANCE_PCT == 5.0
    assert traced.NO_LENS_METHODS == ("v1",)


# ------------------------------------------------------------------ the route's setting


def _item(after: dict[str, Any]) -> Any:
    import uuid

    from basis.api.schemas.reviews import CorrectionIn

    return CorrectionIn(entity_type="asset", entity_id=uuid.uuid4(), after=after)


def _route_errors(after: dict[str, Any], **kw: bool) -> list[dict[str, Any]]:
    from fastapi.exceptions import RequestValidationError

    from basis.api.routes.decisions import check_correction_values

    with pytest.raises(RequestValidationError) as caught:
        check_correction_values([_item(after)], facade_measure=True, **kw)
    return list(caught.value.errors())


OFF = (
    "sizing a wall photo without its lens is turned off on this deployment (GET "
    "/v1/capabilities facade_no_lens)"
)


def test_the_route_refuses_no_lens_while_the_setting_is_off() -> None:
    [found] = _route_errors({"measurement": no_lens_body()})
    assert (found["loc"], found["type"], found["msg"]) == (
        ("body", "corrections", 0, "after"),
        "correction_value",
        OFF,
    )
    # On another wall, or in the original an edit keeps, it is refused the same way.
    wall, openings = level(-3.0)
    lensless = other(wall=wall, openings=openings, no_lens="v1")
    del lensless["lens"]
    plain = no_lens_body()
    del plain["facade"]["no_lens"]
    plain["facade"]["lens"] = {"focal_length_35mm": 26.0, "from": "photo"}
    [found] = _route_errors(
        {"measurement": {**plain, "facade": {**plain["facade"], "building": WHOLE,
                                              "other_walls": [lensless]}}}
    )  # fmt: skip
    assert found["msg"] == OFF
    [found] = _route_errors({"measurement": {**plain, "original": no_lens_body()}})
    assert found["msg"] == OFF


def test_the_route_accepts_no_lens_with_the_setting_on() -> None:
    from basis.api.routes.decisions import check_correction_values

    check_correction_values(
        [_item({"measurement": no_lens_body()})], facade_measure=True, facade_no_lens=True
    )
    # Its own refusals still come through.
    [found] = _route_errors({"measurement": no_lens_body(yaw=30.0)}, facade_no_lens=True)
    assert "BASIS-GEO-039" in found["msg"]


def test_a_body_without_no_lens_is_unaffected_by_the_setting() -> None:
    from fastapi.exceptions import RequestValidationError

    from basis.api.routes.decisions import check_correction_values

    sent = body()
    for on in (False, True):
        check_correction_values(
            [_item({"measurement": sent})], facade_measure=True, facade_no_lens=on
        )
    # Facades turned off still say so first.
    with pytest.raises(RequestValidationError) as caught:
        check_correction_values(
            [_item({"measurement": no_lens_body()})], facade_measure=False, facade_no_lens=True
        )
    [found] = caught.value.errors()
    assert found["msg"].startswith("facade measurements are turned off")
