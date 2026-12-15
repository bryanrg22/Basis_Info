"""The typed-address harness (:mod:`evals.address_pins`, EVAL_REPORT 140): the parts that decide
what a row says, on synthetic records (no network).

* The label: one address point inside the footprint is the label (``nad+structures`` when the
  footprint layer agrees, ``structures_drops_direction`` when it differs only by a direction);
  several are a building with several addresses; none falls back to the footprint layer's own
  address; neither leaves the house unlabelled.
* The typed line is what a person types (``EXAMPLE Place`` -> ``Example Place``, ordinals in
  lower case); each variant changes one thing (suffix form, one swapped letter, no direction, a
  unit, no ZIP) and the box and route lines have no house number.
* A check is judged by the building it named (the house's footprint or not), not by whether it
  moved the pin; the edge cases are read from the stored parcel and footprints, the house's own
  footprint and the layer's repeats never counting as a second building.
* The fixes' pins on another building become the product stage's extra pins.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from basis.geo import pin_check as pc
from evals import address_pins as ap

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


def nad_point(number: str, street: str, unit: str | None = None) -> dict[str, Any]:
    return {
        "number": number,
        "street": street,
        "city": "Springfield",
        "state": "NC",
        "zip": "00000",
        "unit": unit,
        "line": ap.typed_line(number, street, "Springfield", "NC", "00000"),
        "key": pc.address_key(number, street),
    }


def test_one_address_point_inside_is_the_label_and_the_footprint_layer_is_compared() -> None:
    one = ap.choose_label([nad_point("12", "Example Dr")], nad_point("12", "EXAMPLE DR"))
    assert one["source"] == "nad+structures" and one["key"] == "12|EXAMPLE DR"
    alone = ap.choose_label([nad_point("12", "Example Dr")], None)
    assert alone["source"] == "nad" and alone["structures_agrees"] is None
    dropped = ap.choose_label([nad_point("12", "West Example Dr")], nad_point("12", "Example Dr"))
    assert dropped["source"] == "nad" and "structures_drops_direction" in dropped["tags"]


def test_units_several_addresses_the_fallback_and_nothing() -> None:
    units = ap.choose_label(
        [
            nad_point("12", "Example Dr", "1"),
            nad_point("12", "Example Dr"),
            nad_point("12", "Example Dr", "2"),
        ],
        None,
    )
    assert units["unit"] is None and "units" in units["tags"]
    duplex = ap.choose_label(
        [
            nad_point("12", "Example Dr"),
            nad_point("14", "Example Dr"),
            nad_point("14", "Example Dr"),
        ],
        nad_point("12", "Example Dr"),
    )
    assert "several_addresses" in duplex["tags"] and duplex["number"] == "12"
    most = ap.choose_label(
        [
            nad_point("12", "Example Dr"),
            nad_point("14", "Example Dr"),
            nad_point("14", "Example Dr"),
        ],
        None,
    )
    assert most["number"] == "14"
    fallback = ap.choose_label([], nad_point("9", "Sample St"))
    assert fallback["source"] == "structures"
    assert ap.choose_label([], None)["source"] is None


def test_the_typed_line_and_its_variants() -> None:
    assert (
        ap.nice("EXAMPLE Place") == "Example Place"
        and ap.nice("West 26TH Street") == "West 26th Street"
    )
    label = {
        "number": "12",
        "street": "WEST EXAMPLE Place",
        "city": "SPRINGFIELD",
        "state": "NC",
        "zip": "00000",
    }
    assert ap.typed(label) == "12 West Example Place, Springfield, NC 00000"
    v = ap.variants_of(label)
    assert v["suffix_other_form"] == "12 West Example Pl, Springfield, NC 00000"
    assert v["no_direction"] == "12 Example Place, Springfield, NC 00000"
    assert v["no_zip"] == "12 West Example Place, Springfield, NC"
    assert v["unit_added"].startswith("12 West Example Place Apt 2,")
    assert v["misspelled"] != v["as_recorded"] and len(v["misspelled"]) == len(v["as_recorded"])
    assert pc.split_line(v["po_box"]) is None and pc.split_line(v["rural_route"]) is None
    assert pc.split_line(v["unit_added"]) == ("12", "WEST EXAMPLE PLACE")
    assert ap.abbreviate("Example Pl") == "Example Place" and ap.abbreviate("Example") is None
    assert ap.drop_direction("Example Dr") is None and ap.misspell("Elm St") is None


def test_a_check_is_judged_by_the_building_it_named() -> None:
    house = square(0, 0, 12)
    other = square(30, 0, 12)
    assert ap.judge_check({"status": "moved", "building": {"outline": house}}, house) == "house"
    assert (
        ap.judge_check({"status": "on_building", "building": {"outline": other}}, house) == "other"
    )
    assert ap.judge_check({"status": "refused", "building": None}, house) == "refused"
    assert ap.judge_check({"status": "unchecked", "building": None}, house) == "unchecked"


def test_the_edge_cases_read_from_the_parcel_and_footprints() -> None:
    house = square(0, 0, 12)
    lot = [square(-20, -20, 60) + [square(-20, -20, 60)[0]]]
    doc: dict[str, Any] = {
        "label": {"street": "West Example Dr", "tags": []},
        "parcel": {"area_m2": 3600.0, "geometry": {"type": "Polygon", "coordinates": lot}},
        # The house itself and a repeat of it: neither is a second building.
        "neighbours": [
            {"ring": house, "area_m2": 144.0},
            {"ring": house, "area_m2": 144.0},
            {"ring": square(100, 0, 10), "area_m2": 100.0},
        ],
    }
    assert ap.edge_tags(doc, house) == ["directional_street"]
    doc["neighbours"].append({"ring": square(20, 20, 8), "area_m2": 64.0})  # a barn on the lot
    doc["parcel"]["area_m2"] = 9000.0
    assert ap.edge_tags(doc, house) == [
        "directional_street",
        "large_lot",
        "several_buildings_on_parcel",
    ]
    across = square(-30, 0, 20)  # two thirds of it outside the lot
    assert "across_parcels" in ap.edge_tags(doc, across)
    doc["neighbours"].append({"ring": square(-10, -10, 5), "area_m2": 25.0})  # a shed: not counted
    no_lot = {**doc, "parcel": None, "label": {"street": "Example Dr", "tags": ["units"]}}
    assert ap.edge_tags(no_lot, house) == ["units"]


def test_the_fixes_pins_on_another_building_become_the_products_extra_pins(tmp_path: Path) -> None:
    fixes = {
        "h001": {
            "census": {
                "snap_10_3": {"result": "other", "pin": list(at(30, 0))},
                "nad_point": {"result": "house", "pin": list(at(1, 1))},
                "parcel": {"result": "refused"},
            }
        }
    }
    (tmp_path / "fixes.json").write_text(json.dumps(fixes))
    assert ap.fix_pins(tmp_path) == {"h001": {"fix:census:snap_10_3": at(30, 0)}}
    assert ap.fix_pins(tmp_path / "missing") == {}


def test_the_building_named_is_judged_against_the_county_parcel() -> None:
    lot = square(-20, -20, 60)
    doc = {"parcel": {"geometry": {"type": "Polygon", "coordinates": [lot + [lot[0]]]}}}
    assert ap.on_house_parcel(doc, {"outline": square(0, 0, 12)}) is True
    assert ap.on_house_parcel(doc, {"outline": square(50, 0, 12)}) is False
    assert ap.on_house_parcel(doc, {"outline": None}) is None
    assert ap.on_house_parcel({"parcel": None}, {"outline": square(0, 0, 12)}) is None


def test_a_stored_check_is_asked_again_only_when_told() -> None:
    import argparse

    plain = argparse.Namespace(again=False, again_unmatched=False)
    unmatched = argparse.Namespace(again=False, again_unmatched=True)
    every = argparse.Namespace(again=True, again_unmatched=False)
    found = {"address_point": {"found": True}}
    missed = {"address_point": {"found": False}}
    refused_early: dict[str, Any] = {"address_point": None}
    assert ap.ask_again(None, plain) and not ap.ask_again(found, plain)
    assert not ap.ask_again(missed, plain)
    assert ap.ask_again(missed, unmatched) and ap.ask_again(refused_early, unmatched)
    assert not ap.ask_again(found, unmatched)
    assert ap.ask_again(found, every)
