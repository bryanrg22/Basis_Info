"""The typed-address run harness (:mod:`evals.typed_address_runs`, EVAL_REPORT 174): the parts
that decide what a row says, on synthetic records (no network, no stack).

* The typed line is the record's address as a person types it: the parenthesised other names
  and the county dropped, nothing added (no number the record does not give).
* A HABS point that is itself a map search's pin is marked as no check on the search.
* The drafts outcome reads the gather as the product does (``draft_inputs.exterior_choice``):
  no gather, a failed or unfinished one, the lidar not asked, none at the address, a read that
  failed, a shell not read; and drafts at the shipped draft settings.
* Seconds add up per step; the pictures' geometry puts a point where the view shows it; a
  caption line is broken to fit; the parcel judgement names the house only by its footprint.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from basis.config import Settings
from basis.errors.codes import E
from basis.geo import pin_parcel
from basis.geo.pin_check import Footprint
from evals import typed_address_runs as tar

LON, LAT = -78.78, 35.78
K = 6_371_008.8 * math.pi / 180


def at(east_m: float, north_m: float) -> tuple[float, float]:
    return (LON + east_m / (K * math.cos(math.radians(LAT))), LAT + north_m / K)


def square(east_m: float, north_m: float, side_m: float) -> list[list[float]]:
    return [
        list(at(east_m, north_m)),
        list(at(east_m + side_m, north_m)),
        list(at(east_m + side_m, north_m + side_m)),
        list(at(east_m, north_m + side_m)),
    ]


@pytest.mark.parametrize(
    ("record", "typed"),
    [
        (
            "Old Plains Highway (Lebanon Cemetery Road), Plains (Archery), Sumter County, GA",
            "Old Plains Highway, Plains, GA",
        ),
        ("6025 Arden Street, Shreveport, Caddo Parish, LA", "6025 Arden Street, Shreveport, LA"),
        (
            "601 West Truman Road, Independence, Jackson County, MO",
            "601 West Truman Road, Independence, MO",
        ),
        ("12 Main St (rear) , Town ,  VA", "12 Main St, Town, VA"),
    ],
)
def test_the_typed_line_drops_other_names_and_the_county(record: str, typed: str) -> None:
    assert tar.habs_line(record) == typed


def test_every_habs_house_is_typed_and_search_pins_are_marked() -> None:
    rows = tar.habs_addresses()
    assert len(rows) == 10 and all(r["kind"] == "habs" for r in rows)
    assert all("County" not in r["line"] and "(" not in r["line"] for r in rows)
    marked = {r["id"] for r in rows if r["truth"]["from_search"]}
    assert "la0726" in marked and "mo1222" not in marked  # la0726's point is Google's pin
    la = next(r for r in rows if r["id"] == "la0726")
    assert tar.place_habs(tuple(la["truth"]["point"]), la["truth"]) == {
        "to_truth_m": 0.0,
        "independent": False,
    }
    mo = next(r for r in rows if r["id"] == "mo1222")
    assert "independent" not in (tar.place_habs((-94.4226, 39.0938), mo["truth"]) or {})
    assert tar.place_habs(None, mo["truth"]) is None


# ------------------------------------------------------------------ the gather's outcome


def lidar_source(status: str, code: str | None = None) -> dict[str, Any]:
    return {"kind": "lidar", "status": status, "code": code, "source": "us-3dep-lidar"}


@pytest.mark.parametrize(
    ("gather", "outcome"),
    [
        (None, "no_gather"),
        ({"status": "failed", "code": E.GEO_UNAVAILABLE}, "gather_failed"),
        ({"status": "queued"}, "not_finished"),
        ({"status": "running"}, "not_finished"),
        ({"status": "succeeded", "sources": [], "lidar": None}, "lidar_off"),
        (
            {
                "status": "succeeded",
                "sources": [lidar_source("none", E.GEO_NO_LIDAR)],
                "lidar": None,
            },
            "no_lidar",
        ),
        (
            {
                "status": "succeeded",
                "sources": [lidar_source("failed", E.GEO_LIDAR_UNREADABLE)],
                "lidar": None,
            },
            "lidar_failed",
        ),
        (
            {
                "status": "succeeded",
                "sources": [lidar_source("ok")],
                "lidar": {
                    "project": "P",
                    "shell": {"method": None, "code": E.GEO_SHELL_NO_BUILDING},
                },
            },
            "refused",
        ),
        (
            {"status": "succeeded", "sources": [lidar_source("ok")], "lidar": {"project": "P"}},
            "refused",
        ),
    ],
)
def test_the_drafts_outcome_reads_the_gather_as_the_product_does(
    gather: dict[str, Any] | None, outcome: str
) -> None:
    got = tar.drafts_of(gather)
    assert got["outcome"] == outcome
    if outcome == "gather_failed":
        assert got["code"] == E.GEO_UNAVAILABLE
    if outcome == "no_lidar":
        assert got["code"] == E.GEO_NO_LIDAR


def test_the_drafts_stand_on_the_shipped_draft_settings() -> None:
    for name in tar.DRAFT_SETTINGS:
        assert name in Settings.model_fields


def test_seconds_add_up_per_step_and_skip_unknown_ones() -> None:
    steps: list[dict[str, Any]] = [
        {"kind": "capture", "step": "views", "seconds": 10.0},
        {"kind": "capture", "step": "views", "seconds": 5.25},
        {"kind": "geo", "step": "lidar", "seconds": None},
        {"kind": "geo", "step": "parcels", "seconds": 1.04},
    ]
    assert tar.seconds_by_step(steps) == {"capture:views": 15.2, "geo:parcels": 1.0}


# ------------------------------------------------------------------ the pictures


def test_a_point_lands_where_the_view_shows_it() -> None:
    view = {"lon": LON, "lat": LAT, "width": 1440, "height": 900, "pixel_size_m": 0.25}
    assert tar.to_pixel([LON, LAT], view) == pytest.approx((720, 450))
    x, y = tar.to_pixel(at(10, 5), view)
    assert x == pytest.approx(720 + 40, abs=0.01) and y == pytest.approx(450 - 20, abs=0.01)


def test_a_stored_uri_is_found_in_the_local_storage(tmp_path: Path) -> None:
    got = tar.stored_path(tmp_path, "gs://basis-local/studies/s/captures/c/aerial-close.png")
    assert got == tmp_path / "basis-local/studies/s/captures/c/aerial-close.png"


def test_a_long_caption_line_is_broken_to_fit() -> None:
    from basis.pictures.draw import font

    line = " ".join(["measured"] * 60)
    out = tar.wrapped([line, "short"], 400)
    assert len(out) > 3 and out[-1] == "short"
    assert " ".join(out[:-1]) == line
    assert all(font(19).getlength(row) <= 400 for row in out)
    assert tar.wrapped(["x" * 300], 100) == ["x" * 300]  # one word is never cut


# ------------------------------------------------------------------ the parcel judgement


def fp(ring: list[list[float]], area: float) -> Footprint:
    return Footprint(tuple((p[0], p[1]) for p in ring), area)


def test_the_parcel_tie_is_judged_by_the_houses_footprint() -> None:
    house, shed = square(0, 0, 12), square(20, 0, 6)
    tied = pin_parcel.ParcelTie(fp(house, 144), "s", "A1", 1, 1, None, (fp(house, 144),))
    assert tar.judge_tie(tied, house)["strict"] == "house"
    wrong = pin_parcel.ParcelTie(fp(shed, 36), "s", "A1", 1, 1, None, (fp(shed, 36),))
    got = tar.judge_tie(wrong, house)
    assert got["strict"] == "other" and got["house_on_lot"] is False
    two = pin_parcel.ParcelTie(None, "s", "A1", 1, 2, "2 buildings", (fp(house, 144), fp(shed, 36)))
    got = tar.judge_tie(two, house)
    assert got["strict"] == "refused" and got["largest"] == "house" and got["house_on_lot"]


def test_section_159s_quantities_are_read_without_their_units() -> None:
    row = {"id": "h001", "kind": "private", "truth": {"ring": square(0, 0, 10), "centre": at(5, 5)}}
    got: dict[str, Any] = {"pin": {}, "gather": None, "pictures": [], "steps": []}
    before = {"outcome": "drafted", "quantities": {"siding": "2818.35 SF", "gutter": "226.7 LF"}}
    scored = tar.score_one(row, {}, got, None, before)
    assert scored["section_159"]["quantities"] == {"siding": 2818.35, "gutter": 226.7}
    assert tar._quantity_gap({"siding": 3100.185}, scored["section_159"]["quantities"]) == {
        "siding": 10.0,
        "roof": None,
        "gutter": None,
    }
