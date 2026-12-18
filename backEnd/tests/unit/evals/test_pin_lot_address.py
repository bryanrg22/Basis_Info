"""The harness that asks whether a lot's own address would catch a pin on the wrong house
(``evals.pin_lot_address``, EVAL_REPORT 197; no network): how two addresses are compared, which
lots a building stands on, when each candidate flags and when it stays silent, the split, the
freeze, the truth and the counts."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from evals import pin_lot_address as ev

TYPED = "12 Example Road, Springfield, NC 00000"
LAYER = ev.Layer(
    "t-parcels", "https://example.invalid/0", "PID", ("SITE",), (-79.0, 34.0, -77.0, 36.0), True
)
SPLIT = ev.Layer(
    "x-split",
    "https://example.invalid/1",
    "PID",
    ("NUM", "PRE", "ST", "SUF"),
    (-79.0, 34.0, -77.0, 36.0),
    False,
)


def box(west: float, south: float, east: float, north: float) -> list[list[float]]:
    return [[west, south], [east, south], [east, north], [west, north], [west, south]]


def lot(
    site: Any, west: float, south: float, east: float, north: float, pid: str = "p"
) -> dict[str, Any]:
    return {
        "type": "Feature",
        "properties": {"PID": pid, "SITE": site},
        "geometry": {"type": "Polygon", "coordinates": [box(west, south, east, north)]},
    }


#: Two lots side by side, the left one 0..10, the right one 10..20 (in thousandths of a degree).
LEFT = (-78.010, 35.000, -78.000, 35.010)
RIGHT = (-78.000, 35.000, -77.990, 35.010)
FAR = (-77.990, 35.000, -77.980, 35.010)
#: A house wholly on the left lot, and a twin straddling the line between the two.
HOUSE = box(-78.008, 35.002, -78.004, 35.006)[:-1]
TWIN = box(-78.004, 35.002, -77.996, 35.006)[:-1]
ROW = box(-78.009, 35.002, -77.981, 35.006)[:-1]


def centre(ring: list[list[float]]) -> list[float]:
    return [sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)]


# ------------------------------------------------------------------ the split and the freeze


def test_the_half_is_the_parity_of_the_ids_hash_and_never_changes() -> None:
    assert {ev.half(f"h{n:03d}") for n in range(40)} == {"dev", "heldout"}
    assert ev.half("h057") == ev.half("h057")
    # Pinned: the houses section 196.7 read fall where the section says they fall.
    assert (ev.half("h054"), ev.half("h057"), ev.half("h032")) == ("dev", "heldout", "heldout")


def test_the_rule_hash_changes_with_any_member_of_the_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    before = ev.rule_hash()
    assert before == ev.rule_hash()
    monkeypatch.setitem(ev.RULE, "share", 0.2)
    assert ev.rule_hash() != before


def test_the_frozen_rule_names_what_the_code_uses() -> None:
    assert ev.RULE["radius_m"] == ev.RADIUS_M == 100.0
    assert ev.RULE["grid"] == ev.GRID == 15
    assert ev.RULE["share"] == ev.SHARE == 0.10
    assert ev.RULE["candidates"] == list(ev.CANDIDATES)


def args(tmp_path: Path, **kw: Any) -> argparse.Namespace:
    base = {"out": tmp_path, "half": "heldout", "again": False, "note": "", "allow_dirty": True}
    return argparse.Namespace(**{**base, **kw})


def test_the_held_out_half_is_refused_before_a_freeze_on_this_rule(tmp_path: Path) -> None:
    assert asyncio.run(ev.run_run(args(tmp_path))) == 2
    (tmp_path / "frozen.json").write_text(json.dumps({"rule_sha256": "another rule"}))
    assert asyncio.run(ev.run_run(args(tmp_path))) == 2
    assert asyncio.run(ev.run_run(args(tmp_path, half="all"))) == 2


def test_a_freeze_records_the_rule_and_the_commit_and_is_made_once(tmp_path: Path) -> None:
    assert ev.run_freeze(args(tmp_path, note="seen on dev")) == 0
    frozen = json.loads((tmp_path / "frozen.json").read_text())
    assert frozen["rule"] == ev.RULE
    assert frozen["rule_sha256"] == ev.rule_hash()
    assert len(frozen["commit"]) == 40
    assert frozen["note"] == "seen on dev"
    assert ev.run_freeze(args(tmp_path)) == 2


def test_a_freeze_is_refused_on_uncommitted_harness_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Done:
        def __init__(self, stdout: str) -> None:
            self.stdout = stdout

    state = {"status": " M evals/pin_lot_address.py\n"}

    def fake(cmd: list[str], **kw: Any) -> Done:
        return Done(state["status"] if cmd[1] == "status" else "a" * 40 + "\n")

    monkeypatch.setattr(subprocess, "run", fake)
    assert ev.run_freeze(args(tmp_path, allow_dirty=False)) == 2
    assert not (tmp_path / "frozen.json").exists()
    state["status"] = ""
    assert ev.run_freeze(args(tmp_path, allow_dirty=False)) == 0
    assert json.loads((tmp_path / "frozen.json").read_text())["commit"] == "a" * 40


# ------------------------------------------------------------------ comparing addresses


def test_a_site_address_is_one_field_or_its_parts_joined() -> None:
    assert ev.site_line({"SITE": " 12 EXAMPLE RD "}, ("SITE",)) == "12 EXAMPLE RD"
    props = {"NUM": 12.0, "PRE": None, "ST": "EXAMPLE", "SUF": " RD"}
    assert ev.site_line(props, SPLIT.address_fields) == "12 EXAMPLE RD"
    assert ev.site_line({"NUM": None, "ST": ""}, SPLIT.address_fields) == ""
    assert ev.site_line({}, ("SITE",)) == ""


@pytest.mark.parametrize(
    ("site", "cls", "how"),
    [
        ("12 EXAMPLE RD", "same", "exact"),
        ("12 Example Road", "same", "exact"),
        ("12 N EXAMPLE RD", "same", "direction_dropped"),
        ("10-14 EXAMPLE RD", "same", "number_range"),
        ("12 EXAMPEL RD", "same", "close_spelling"),
        ("14 EXAMPLE RD", "other_number", None),
        ("14 EXAMPEL RD", "other_street", None),
        ("12 EXAMPLE ST", "other_street", None),
        ("12 OTHER RD", "other_street", None),
        ("400 MAIN ST", "other_street", None),
        ("", "no_address", None),
        ("EXAMPLE RD", "no_address", None),
        ("0 EXAMPLE RD", "no_address", None),
        ("00 EXAMPLE RD", "no_address", None),
        ("PO BOX 12", "no_address", None),
    ],
)
def test_a_site_address_against_the_typed_line(site: str, cls: str, how: str | None) -> None:
    assert ev.compare(TYPED, site) == {"class": cls, "how": how}


def test_opposite_directions_are_another_place_not_the_same_one() -> None:
    assert ev.compare("12 N Example Road", "12 S EXAMPLE RD")["class"] == "other_direction"
    assert ev.compare("12 N Example Road", "14 S EXAMPLE RD")["class"] == "other_number"


def test_a_short_street_name_is_not_forgiven_a_letter() -> None:
    assert ev.compare("12 Oak Street", "12 OAT ST")["class"] == "other_street"


def test_a_typed_line_without_a_number_is_never_compared() -> None:
    assert ev.compare("Example Farm, Springfield", "12 EXAMPLE RD")["class"] == "typed_unusable"


@pytest.mark.parametrize(
    ("typed", "site", "frozen", "whatif", "how"),
    [
        # The h057 spelling: the roll writes the street without its type.
        ("12 Example Road", "12 EXAMPLE", "other_street", "same", "type_dropped"),
        ("12 Example Road", "10 EXAMPLE", "other_street", "other_number", None),
        ("12 Example", "12 EXAMPLE RD", "other_street", "same", "type_dropped"),
        # Two different types are two streets either way.
        ("12 Example Road", "12 EXAMPLE ST", "other_street", "other_street", None),
        ("12 Example Road", "10 EXAMPLE ST", "other_street", "other_street", None),
        # Neither names a type, or the names differ: nothing is forgiven.
        ("12 Example", "12 SAMPLE", "other_street", "other_street", None),
        ("12 Example Road", "12 EXAMPLE RD SPRINGFIELD", "other_street", "other_street", None),
        ("12 Example Road", "12 OTHER", "other_street", "other_street", None),
        ("12 Example", "12 EXAMPLE SPRINGFIELD", "other_street", "other_street", None),
        # A street named by a type word alone has a name: "Park" is Park Avenue's name.
        ("12 Park Avenue", "12 PARK", "other_street", "same", "type_dropped"),
        # What already matched, or was already classed, is untouched.
        ("12 Example Road", "12 EXAMPLE RD", "same", "same", "exact"),
        ("12 Example Road", "14 EXAMPLE RD", "other_number", "other_number", None),
        ("12 Example Road", "", "no_address", "no_address", None),
    ],
)
def test_the_what_if_forgives_a_dropped_street_type_and_nothing_else(
    typed: str, site: str, frozen: str, whatif: str, how: str | None
) -> None:
    assert ev.compare(typed, site)["class"] == frozen
    assert ev.compare(typed, site, type_dropped=True) == {"class": whatif, "how": how}


def test_the_what_if_is_not_in_the_frozen_rule() -> None:
    assert "type_dropped" not in json.dumps(ev.RULE)
    features = [lot("10 EXAMPLE", *LEFT), lot("12 EXAMPLE", *RIGHT)]
    frozen = ev.reading(features, LAYER, TYPED, centre(HOUSE), HOUSE)
    assert (frozen["under"], frozen["elsewhere"]) == ("other_street", 0)
    assert frozen["flags"] == {**dict.fromkeys(ev.CANDIDATES, False), "differs": True}
    after = ev.reading(features, LAYER, TYPED, centre(HOUSE), HOUSE, type_dropped=True)
    assert (after["under"], after["elsewhere"]) == ("other_number", 1)
    assert all(after["flags"].values())


def test_the_lots_under_a_building_as_one_class() -> None:
    assert ev.lot_class([]) == "no_lot"
    assert ev.lot_class(["no_address", "no_address"]) == "no_address"
    assert ev.lot_class(["other_number", "same"]) == "same"
    assert ev.lot_class(["other_number", "no_address", "other_number"]) == "other_number"
    assert ev.lot_class(["other_number", "other_street"]) == "mixed"


@pytest.mark.parametrize(
    ("under", "elsewhere", "want"),
    [
        ("same", 3, ()),
        ("no_lot", 1, ()),
        ("no_address", 1, ()),
        ("no_layer", 0, ()),
        ("typed_unusable", 1, ()),
        ("other_number", 0, ("differs", "other_number")),
        ("other_number", 1, ev.CANDIDATES),
        ("other_street", 0, ("differs",)),
        ("other_street", 2, ("differs", "elsewhere")),
        ("other_direction", 1, ("differs", "elsewhere")),
        ("mixed", 1, ("differs", "elsewhere")),
    ],
)
def test_when_each_candidate_flags(under: str, elsewhere: int, want: tuple[str, ...]) -> None:
    got = ev.flags(under, elsewhere)
    assert set(got) == set(ev.CANDIDATES)
    assert tuple(c for c in ev.CANDIDATES if got[c]) == tuple(want)


# ------------------------------------------------------------------ which lots a building is on


def test_the_samples_are_the_grid_points_inside_the_outline() -> None:
    got = ev.footprint_samples(HOUSE, centre(HOUSE))
    assert len(got) == ev.GRID * ev.GRID
    assert all(-78.008 < x < -78.004 and 35.002 < y < 35.006 for x, y in got)
    # An L-shaped outline keeps only the points inside the L.
    ell = [[0, 0], [2, 0], [2, 1], [1, 1], [1, 2], [0, 2]]
    inside = ev.footprint_samples(ell, [0.5, 0.5], grid=10)
    assert len(inside) == 75
    assert not any(x > 1 and y > 1 for x, y in inside)


def test_no_outline_is_read_by_the_interior_point_alone() -> None:
    assert ev.footprint_samples(None, [1.0, 2.0]) == [(1.0, 2.0)]
    assert ev.footprint_samples([[0, 0], [1, 1]], [1.0, 2.0]) == [(1.0, 2.0)]
    # A sliver no grid point falls in is still read, by its point.
    sliver = [[0.0, 0.0], [5.0, 3.0], [10.0, 0.0], [10.0, 0.0001], [5.0, 3.0001], [0.0, 0.0001]]
    assert ev.footprint_samples(sliver, [5.0, 3.0]) == [(5.0, 3.0)]


def read(features: list[dict[str, Any]], outline: list[list[float]], **kw: Any) -> dict[str, Any]:
    return ev.reading(features, LAYER, TYPED, centre(outline), outline, **kw)


def test_a_house_on_the_lot_that_records_its_address_is_silent() -> None:
    got = read([lot("12 EXAMPLE RD", *LEFT), lot("14 EXAMPLE RD", *RIGHT)], HOUSE)
    assert (got["under"], got["under_point"], got["under_how"]) == ("same", "same", "exact")
    assert (got["touched_lots"], got["under_lots"], got["elsewhere"]) == (1, 1, 0)
    assert not any(got["flags"].values()) and not any(got["flags_point"].values())


def test_the_neighbours_house_is_flagged_by_every_candidate() -> None:
    # The h057 pattern: the building stands on the lot recorded two numbers lower, and the
    # typed address is recorded on the next lot.
    got = read([lot("10 EXAMPLE RD", *LEFT), lot("12 EXAMPLE RD", *RIGHT)], HOUSE)
    assert (got["under"], got["elsewhere"]) == ("other_number", 1)
    assert all(got["flags"].values())
    assert got["flags"] == got["flags_point"]


def test_another_number_with_the_typed_address_on_no_lot_near_is_not_elsewhere() -> None:
    # One lot, one recorded address, several buildings and addresses on it.
    got = read([lot("10 EXAMPLE RD", *LEFT), lot("16 EXAMPLE RD", *RIGHT)], HOUSE)
    assert got["flags"] == {
        "differs": True,
        "other_number": True,
        "elsewhere": False,
        "other_number_elsewhere": False,
    }


def test_a_corner_lot_recorded_on_its_side_street_is_not_the_other_number_pattern() -> None:
    got = read([lot("400 MAIN ST", *LEFT), lot("12 EXAMPLE RD", *RIGHT)], HOUSE)
    assert got["under"] == "other_street"
    assert got["flags"]["differs"] and got["flags"]["elsewhere"]
    assert not got["flags"]["other_number"] and not got["flags"]["other_number_elsewhere"]


def test_a_twin_on_two_lots_is_silent_by_its_footprint_and_flagged_by_its_point() -> None:
    # One footprint on record over two attached houses: its interior point is on one half.
    outline = box(-78.0045, 35.002, -77.9965, 35.006)[:-1]
    features = [lot("10 EXAMPLE RD", *LEFT), lot("12 EXAMPLE RD", *RIGHT)]
    got = ev.reading(features, LAYER, TYPED, [-78.002, 35.004], outline)
    assert (got["touched_lots"], got["under_lots"]) == (2, 2)
    assert (got["under"], got["elsewhere"]) == ("same", 0)
    assert not any(got["flags"].values())
    assert (got["under_point"], got["elsewhere_point"]) == ("other_number", 1)
    assert all(got["flags_point"].values())


def test_a_row_in_one_footprint_is_silent_when_one_of_its_lots_is_the_typed_one() -> None:
    features = [
        lot("8 EXAMPLE RD", *LEFT),
        lot("10 EXAMPLE RD", *RIGHT),
        lot("12 EXAMPLE RD", *FAR),
    ]
    got = read(features, ROW)
    assert got["touched_lots"] == 3
    assert got["under"] == "same" and not any(got["flags"].values())


def test_a_sliver_on_the_typed_lot_silences_the_flag_but_is_not_under_the_building() -> None:
    # 5 % of the building over the line: below the share, yet touched.
    outline = box(-78.0076, 35.002, -77.9996, 35.006)[:-1]
    got = read([lot("10 EXAMPLE RD", *LEFT), lot("12 EXAMPLE RD", *RIGHT)], outline)
    assert (got["touched_lots"], got["under_lots"]) == (2, 1)
    assert got["under"] == "same" and got["elsewhere"] == 0
    assert not any(got["flags"].values())


def test_a_sliver_on_a_lot_with_another_address_does_not_make_the_class() -> None:
    outline = box(-78.0076, 35.002, -77.9996, 35.006)[:-1]
    got = read([lot("10 EXAMPLE RD", *LEFT), lot("400 MAIN ST", *RIGHT)], outline)
    assert got["under"] == "other_number"


def test_a_missing_record_is_silent() -> None:
    blank = read([lot("", *LEFT), lot("12 EXAMPLE RD", *RIGHT)], HOUSE)
    assert blank["under"] == "no_address" and not any(blank["flags"].values())
    zero = read([lot("0 EXAMPLE RD", *LEFT)], HOUSE)
    assert zero["under"] == "no_address" and zero["with_address"] == 0
    none = read([lot(None, *LEFT)], HOUSE)
    assert none["under"] == "no_address"
    gap = read([lot("14 EXAMPLE RD", *RIGHT)], HOUSE)
    assert gap["under"] == "no_lot" and not any(gap["flags"].values())


def test_a_typed_line_without_a_number_is_silent() -> None:
    got = ev.reading([lot("10 EXAMPLE RD", *LEFT)], LAYER, "Example Farm", centre(HOUSE), HOUSE)
    assert got["under"] == got["under_point"] == "typed_unusable"
    assert not any(got["flags"].values()) and not any(got["flags_point"].values())


def test_one_polygon_returned_twice_is_one_lot() -> None:
    features = [
        lot("10 EXAMPLE RD", *LEFT),
        lot("10 EXAMPLE RD", *LEFT),
        lot("12 EXAMPLE RD", *RIGHT),
    ]
    got = read(features, HOUSE)
    assert (got["lots"], got["touched_lots"], got["elsewhere"]) == (2, 1, 1)


def test_stacked_lots_are_the_typed_address_when_one_of_them_is() -> None:
    # Condominium units: several records over one polygon's ground, slightly different shapes.
    a = lot("12 EXAMPLE RD", *LEFT)
    b = lot("14 EXAMPLE RD", -78.0101, 35.0, -78.0, 35.01)
    got = read([a, b], HOUSE)
    assert got["under_lots"] == 2 and got["under"] == "same"


def test_whether_the_label_is_on_the_buildings_own_lot() -> None:
    features = [lot("10 EXAMPLE RD", *LEFT), lot("12 EXAMPLE RD", *RIGHT)]
    assert read(features, HOUSE, label_at=[-78.002, 35.008])["label_same_lot"] is True
    assert read(features, HOUSE, label_at=[-77.995, 35.005])["label_same_lot"] is False
    assert read(features, HOUSE, label_at=[-77.5, 35.005])["label_same_lot"] is None
    assert read(features, HOUSE)["label_same_lot"] is None


def test_a_split_address_layer_is_read_like_a_one_field_layer() -> None:
    feature = {
        "properties": {"PID": 7, "NUM": 10, "PRE": "", "ST": "EXAMPLE", "SUF": "RD"},
        "geometry": {"type": "Polygon", "coordinates": [box(*LEFT)]},
    }
    got = ev.reading([feature], SPLIT, TYPED, centre(HOUSE), HOUSE)
    assert got["under"] == "other_number" and got["layer"] == "x-split"


def test_a_silent_reading_has_every_member_and_no_flag() -> None:
    got = ev.silent(None, "no_layer")
    live = read([lot("12 EXAMPLE RD", *LEFT)], HOUSE)
    assert set(got) == set(live)
    assert not any(got["flags"].values()) and not any(got["flags_point"].values())
    assert got["under"] == got["under_point"] == "no_layer"


# ------------------------------------------------------------------ the layers and the request


def test_the_request_asks_for_the_lot_id_and_the_site_address_only() -> None:
    q = ev.lot_query(SPLIT, [-78.0, 35.0])
    assert q["outFields"] == "PID,NUM,PRE,ST,SUF"
    assert q["distance"] == "100.0" and q["units"] == "esriSRUnit_Meter"
    assert q["geometry"] == "-78.0,35.0" and q["f"] == "geojson"
    assert "OWNER" not in json.dumps(q).upper()


def test_the_registrys_layers_are_those_the_parcel_tier_asks() -> None:
    from basis.geo import pin_parcel as pp
    from basis.geo import registry

    sources = registry.load()
    got = ev.registry_layers(sources)
    assert got and all(x.registry and len(x.address_fields) == 1 for x in got)
    # At a point in each layer's box the tier would ask the same layers.
    for layer in got:
        lon = (layer.bbox[0] + layer.bbox[2]) / 2
        lat = (layer.bbox[1] + layer.bbox[3]) / 2
        assert layer.id in {s.id for s in pp.layers_for(sources, lon, lat)}
    assert "tx-parcels" not in {x.id for x in got}


def test_a_layer_marked_unavailable_or_without_a_site_address_is_not_asked() -> None:
    from types import SimpleNamespace as NS

    def source(sid: str, **kw: Any) -> NS:
        base = {
            "id": sid,
            "kind": "parcels",
            "status": "available",
            "protocol": "arcgis-feature",
            "url": "u",
            "bbox": (-79.0, 34.0, -77.0, 36.0),
            "fields": NS(id="PID", address="SITE"),
        }
        return NS(**{**base, **kw})

    sources = [
        source("ok"),
        source("down", status="unavailable"),
        source("identify-only", protocol="unsupported"),
        source("no-address", fields=NS(id="PID", address=None)),
        source("no-fields", fields=None),
        source("imagery", kind="imagery"),
    ]
    assert [x.id for x in ev.registry_layers(sources)] == ["ok"]


def test_extra_layers_come_after_the_registrys_and_only_where_they_cover() -> None:
    extra = ev.extra_layers(
        [
            {
                "id": "x-a",
                "url": "u",
                "id_field": "I",
                "address_fields": ["A"],
                "bbox": [-79, 34, -77, 36],
            }
        ]
    )
    assert extra[0].registry is False and extra[0].address_fields == ("A",)
    order = ev.covering([*extra, LAYER], -78.0, 35.0)
    assert [x.id for x in order] == ["t-parcels", "x-a"]
    assert ev.covering([*extra, LAYER], -100.0, 35.0) == []


class _Answer:
    def __init__(self, doc: Any) -> None:
        self.doc = doc

    def json(self) -> Any:
        return self.doc


class FakeClient:
    """Answers by layer url; counts real asks like the harness's remembering client."""

    def __init__(self, answers: dict[str, Any], remembered: bool = False) -> None:
        self.answers = answers
        self.remembered = remembered
        self.asked = 0
        self.urls: list[str] = []

    async def get(self, url: str, params: Any = None) -> _Answer:
        self.urls.append(url)
        got = self.answers[url]
        if isinstance(got, Exception):
            raise got
        if not self.remembered:
            self.asked += 1
        return _Answer(got)


def ask(
    client: FakeClient, layers: list[ev.Layer], timing: dict[str, float] | None = None
) -> dict[str, Any]:
    return asyncio.run(
        ev.read_lots(
            client, layers, TYPED, centre(HOUSE), HOUSE, None, {} if timing is None else timing
        )
    )


def collection(*features: dict[str, Any], **top: Any) -> dict[str, Any]:
    return {"type": "FeatureCollection", "features": list(features), **top}


def test_the_first_layer_with_lots_is_read_and_a_layer_with_none_is_passed_over() -> None:
    client = FakeClient(
        {
            f"{LAYER.url}/query": collection(),
            f"{SPLIT.url}/query": collection(
                {
                    "properties": {"PID": 1, "NUM": "10", "ST": "EXAMPLE", "SUF": "RD"},
                    "geometry": {"type": "Polygon", "coordinates": [box(*LEFT)]},
                }
            ),
        }
    )
    got = ask(client, [SPLIT, LAYER])
    assert client.urls == [f"{LAYER.url}/query", f"{SPLIT.url}/query"]
    assert (got["layer"], got["under"], got["truncated"]) == ("x-split", "other_number", False)


def test_no_layer_no_lots_and_a_failed_layer_are_silent_and_named() -> None:
    assert ask(FakeClient({}), [])["under"] == "no_layer"
    none = ask(FakeClient({f"{LAYER.url}/query": collection()}), [LAYER])
    assert (none["under"], none["layer"]) == ("no_lots_in_reach", "t-parcels")
    refusal = {"error": {"code": 400}, "features": [lot("10 EXAMPLE RD", *LEFT)]}
    for bad in (RuntimeError("down"), {"error": {"code": 500}}, {"features": "no"}, ["x"], refusal):
        got = ask(FakeClient({f"{LAYER.url}/query": bad}), [LAYER])
        assert (got["under"], got["layer"]) == ("layer_failed", "t-parcels")
        assert not any(got["flags"].values())


def test_a_failed_layer_does_not_stop_the_next_one() -> None:
    client = FakeClient(
        {
            f"{LAYER.url}/query": RuntimeError("down"),
            f"{SPLIT.url}/query": collection(
                {
                    "properties": {"PID": 1, "NUM": "12", "ST": "EXAMPLE", "SUF": "RD"},
                    "geometry": {"type": "Polygon", "coordinates": [box(*LEFT)]},
                }
            ),
        }
    )
    assert ask(client, [LAYER, SPLIT])["under"] == "same"


def test_a_cut_answer_is_marked() -> None:
    one = lot("12 EXAMPLE RD", *LEFT)
    for top in ({"exceededTransferLimit": True}, {"properties": {"exceededTransferLimit": True}}):
        got = ask(FakeClient({f"{LAYER.url}/query": collection(one, **top)}), [LAYER])
        assert got["truncated"] is True


def test_time_is_recorded_for_a_real_request_and_not_for_a_remembered_one() -> None:
    answers = {f"{LAYER.url}/query": collection(lot("12 EXAMPLE RD", *LEFT))}
    timing: dict[str, float] = {}
    ask(FakeClient(answers), [LAYER], timing)
    assert list(timing) == [f"t-parcels|{centre(HOUSE)[0]},{centre(HOUSE)[1]}"]
    again: dict[str, float] = {}
    ask(FakeClient(answers, remembered=True), [LAYER], again)
    assert again == {}


# ------------------------------------------------------------------ truth


def check_row(hid: str, result: str, outline: Any = None) -> dict[str, Any]:
    return {
        "id": hid,
        "shipped": {
            "check": {"status": "moved", "outline": HOUSE if outline is None else outline},
            "judged": {"result": result},
        },
    }


def test_a_verdict_stands_beside_the_label_only_on_the_building_it_is_about() -> None:
    verdicts = {"h1": "check is on the house", "h2": "label is on the house", "h3": "cannot say"}
    rings = {"h1": HOUSE, "h2": HOUSE, "h3": HOUSE}
    got = ev.truth_of(check_row("h1", ev.OTHER), verdicts, rings)
    assert got == {
        "judged": ev.OTHER,
        "verdict": "check is on the house",
        "with_verdicts": ev.HOUSE,
    }
    assert ev.truth_of(check_row("h2", ev.OTHER), verdicts, rings)["with_verdicts"] == ev.OTHER
    assert ev.truth_of(check_row("h3", ev.OTHER), verdicts, rings)["with_verdicts"] == ev.UNSETTLED
    # Another building named at the same house keeps its own label.
    other = ev.truth_of(check_row("h1", ev.OTHER, TWIN), verdicts, rings)
    assert other == {"judged": ev.OTHER, "verdict": None, "with_verdicts": ev.OTHER}
    # A house with no verdict, and no verdicts at all.
    assert ev.truth_of(check_row("h9", ev.HOUSE), verdicts, rings)["verdict"] is None
    assert ev.truth_of(check_row("h1", ev.HOUSE), {}, {})["with_verdicts"] == ev.HOUSE


def test_the_verdict_words_are_the_three_section_196_7_wrote() -> None:
    assert ev.VERDICTS == {
        "check is on the house": ev.HOUSE,
        "label is on the house": ev.OTHER,
        "cannot say": ev.UNSETTLED,
    }


# ------------------------------------------------------------------ the counts


def row(
    hid: str,
    judged: str,
    lot_: dict[str, Any] | None,
    *,
    verdict: str | None = None,
    half: str = "dev",
) -> dict[str, Any]:
    with_verdicts = judged if verdict is None else ev.VERDICTS[verdict]
    return {
        "id": hid,
        "set": "s140",
        "start": "census",
        "section": "195",
        "half": half,
        "state": "NC",
        "status": "moved" if lot_ is not None else "refused",
        "by": "address_point",
        "truth": None
        if lot_ is None
        else {"judged": judged, "verdict": verdict, "with_verdicts": with_verdicts},
        "lot": lot_,
    }


def sample_rows() -> dict[str, dict[str, Any]]:
    same = read([lot("12 EXAMPLE RD", *LEFT)], HOUSE)
    neighbour = read([lot("10 EXAMPLE RD", *LEFT), lot("12 EXAMPLE RD", *RIGHT)], HOUSE)
    lone = read([lot("10 EXAMPLE RD", *LEFT)], HOUSE)
    blank = read([lot("", *LEFT)], HOUSE)
    twin = ev.reading(
        [lot("10 EXAMPLE RD", *LEFT), lot("12 EXAMPLE RD", *RIGHT)],
        LAYER,
        TYPED,
        [-78.002, 35.004],
        box(-78.0045, 35.002, -77.9965, 35.006)[:-1],
    )
    return {
        "a": row("h1", ev.HOUSE, same),
        "b": row("h2", ev.OTHER, neighbour, verdict="label is on the house", half="heldout"),
        "c": row("h3", ev.HOUSE, lone),
        "d": row("h4", ev.HOUSE, blank),
        "e": row("h5", ev.HOUSE, ev.silent(None, "no_layer")),
        "f": row("h6", "refused", None),
        "g": row("h7", ev.OTHER, same, verdict="check is on the house"),
        "h": row("h8", ev.HOUSE, twin, half="heldout"),
        "i": row("h9", ev.OTHER, lone, verdict="cannot say", half="heldout"),
    }


def test_the_tally_counts_coverage_false_flags_and_catches() -> None:
    rows = list(sample_rows().values())
    got = ev.tally(rows, "judged")
    assert (got["checks"], got["named"], got["layer"], got["lots_read"]) == (9, 8, 7, 7)
    assert got["readable"] == 6
    assert (got["house"], got["other"], got["unsettled"]) == (5, 3, 0)
    assert (got["readable_house"], got["readable_other"]) == (3, 3)
    assert got["under"] == {"no_address": 1, "no_layer": 1, "other_number": 3, "same": 3}
    differs = got["candidates"]["differs"]
    assert (differs["flagged"], differs["false_flags"], differs["catches"]) == (3, 1, 2)
    assert differs["false_flag_houses"] == ["h3"] and differs["catch_houses"] == ["h2", "h9"]
    elsewhere = got["candidates"]["other_number_elsewhere"]
    assert (elsewhere["flagged"], elsewhere["false_flags"], elsewhere["catches"]) == (1, 0, 1)


def test_the_verdicts_move_a_check_between_the_columns_and_set_one_apart() -> None:
    rows = list(sample_rows().values())
    got = ev.tally(rows, "with_verdicts")
    assert (got["house"], got["other"], got["unsettled"]) == (6, 1, 1)
    differs = got["candidates"]["differs"]
    assert (differs["false_flags"], differs["catches"], differs["unsettled"]) == (1, 1, 1)


def test_the_point_reading_is_tallied_apart_from_the_footprint_one() -> None:
    rows = list(sample_rows().values())
    footprint = ev.tally(rows, "judged", "footprint")["candidates"]["other_number_elsewhere"]
    point = ev.tally(rows, "judged", "point")["candidates"]["other_number_elsewhere"]
    assert (footprint["flagged"], footprint["false_flags"]) == (1, 0)
    assert (point["flagged"], point["false_flags"]) == (2, 1)
    assert point["false_flag_houses"] == ["h8"]


def test_coverage_by_layer() -> None:
    got = ev.by_layer(list(sample_rows().values()))
    assert set(got) == {"None", "t-parcels"}
    assert got["None"] == {
        "checks": 1,
        "houses": 1,
        "lots_read": 0,
        "lot_under": 0,
        "readable": 0,
        "no_address": 0,
        "truncated": 0,
    }
    assert got["t-parcels"]["checks"] == 7
    assert (got["t-parcels"]["readable"], got["t-parcels"]["no_address"]) == (6, 1)


def test_the_other_building_checks_are_listed_with_what_the_lots_say() -> None:
    got = ev.other_checks(sample_rows())
    assert [o["key"] for o in got] == ["b", "g", "i"]
    assert got[0]["flags"] == list(ev.CANDIDATES) and got[0]["elsewhere"] == 1
    assert got[1]["flags"] == [] and got[1]["verdict"] == "check is on the house"
    assert got[2]["flags"] == ["differs", "other_number"]


def test_the_summary_splits_the_halves_and_keeps_the_registrys_layers_apart() -> None:
    rows = sample_rows()
    rows["x"] = row(
        "h10", ev.HOUSE, {**read([lot("10 EXAMPLE RD", *LEFT)], HOUSE), "layer": "x-co"}
    )
    got = ev.summarize(rows, {"a": 1.0, "b": 3.0, "c": 2.0})
    assert got["rule_sha256"] == ev.rule_hash()
    tables = got["tables"]
    assert tables["dev"]["judged:footprint"]["checks"] == 7
    assert tables["heldout"]["judged:footprint"]["checks"] == 3
    assert tables["all"]["judged:footprint"]["checks"] == 10
    only = tables["registry layers only"]["judged:footprint"]
    assert only["checks"] == 9 and only["candidates"]["differs"]["flagged"] == 3
    assert tables["all"]["judged:footprint"]["candidates"]["differs"]["flagged"] == 4
    assert set(tables["all"]) == {
        "judged:footprint",
        "judged:point",
        "with_verdicts:footprint",
        "with_verdicts:point",
    }
    assert got["timing"] == {
        "requests": 3,
        "total_s": 6.0,
        "median_s": 2.0,
        "p90_s": 3.0,
        "max_s": 3.0,
    }
    assert sorted(got["verdict_houses"]) == ["b", "g", "i"]


def test_two_runs_differ_by_any_member() -> None:
    a = sample_rows()
    b = json.loads(json.dumps(a))
    assert ev.differing(a, b) == []
    b["c"]["lot"]["elsewhere"] = 5
    del b["a"]
    assert ev.differing(a, b) == ["a", "c"]


# ------------------------------------------------------------------ the run


def test_the_buildings_point_is_inside_its_outline_else_the_checks_own() -> None:
    ell = [[0.0, 0.0], [2.0, 0.0], [2.0, 1.0], [1.0, 1.0], [1.0, 2.0], [0.0, 2.0]]
    at = ev.building_point({"outline": ell, "point": [9.0, 9.0]})
    assert at is not None and not (at[0] > 1 and at[1] > 1) and 0 < at[0] < 2 and 0 < at[1] < 2
    assert ev.building_point({"outline": None, "point": [9, 8]}) == [9.0, 8.0]
    assert ev.building_point({"outline": None, "point": None}) is None


def stored(tmp_path: Path) -> argparse.Namespace:
    """Two stored sections: 195 with a named and a refused check, 196 with a named one."""
    cases195 = [
        {
            "id": "h1",
            "set": "s140",
            "line": TYPED,
            "state": "NC",
            "truth": {"ring": HOUSE, "point": None, "from_search": False},
        },
        {
            "id": "h2",
            "set": "s140",
            "line": TYPED,
            "state": "NC",
            "truth": {"ring": None, "point": [-78.002, 35.008], "from_search": False},
        },
    ]
    cases196 = [
        {
            "id": "h3",
            "set": "typed_more",
            "line": TYPED,
            "state": "TX",
            "truth": {"ring": None, "point": [-78.0, 35.0], "from_search": True},
        },
    ]

    def named(hid: str, set_: str, start: str, result: str) -> dict[str, Any]:
        check = {"status": "moved", "by": "address_point", "outline": HOUSE, "point": centre(HOUSE)}
        return {
            "id": hid,
            "set": set_,
            "start": start,
            "shipped": {"check": check, "judged": {"result": result}},
        }

    refused = {
        "id": "h2",
        "set": "s140",
        "start": "census",
        "shipped": {
            "check": {"status": "refused", "by": None, "outline": None, "point": None},
            "judged": {"result": "refused"},
        },
    }
    files = {
        "checks195.json": {
            "s140:h1:census": named("h1", "s140", "census", ev.HOUSE),
            "s140:h2:census": refused,
        },
        "cases195.json": cases195,
        "checks196.json": {"typed_more:h3:earth": named("h3", "typed_more", "earth", ev.OTHER)},
        "cases196.json": cases196,
        "verdicts.json": {
            "houses": {
                "h3": {"verdict": "label is on the house"},
                "h1": {"verdict": "cannot say"},
            }
        },
    }
    for name, doc in files.items():
        (tmp_path / name).write_text(json.dumps(doc))
    return argparse.Namespace(
        out=tmp_path / "out",
        half="all",
        again=False,
        checks195=tmp_path / "checks195.json",
        cases195=tmp_path / "cases195.json",
        checks196=tmp_path / "checks196.json",
        cases196=tmp_path / "cases196.json",
        verdicts=tmp_path / "verdicts.json",
        extra_sources=None,
        answers=tmp_path / "answers.json",
    )


def test_every_check_of_both_sections_is_loaded_with_its_half_and_its_label() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        a = stored(Path(d))
        checks = ev.load_checks(a)
        assert [c["key"] for c in checks] == [
            "195:s140:h1:census",
            "195:s140:h2:census",
            "196:typed_more:h3:earth",
        ]
        assert [c["half"] for c in checks] == [ev.half("h1"), ev.half("h2"), ev.half("h3")]
        # A labelled outline gives a point inside it; a measured point is used as it is; a
        # point that came from the search itself is no label.
        at = checks[0]["label_at"]
        assert -78.008 < at[0] < -78.004 and 35.002 < at[1] < 35.006
        assert checks[1]["label_at"] == [-78.002, 35.008]
        assert checks[2]["label_at"] is None
        verdicts, rings = ev.load_verdicts(a, checks)
        assert verdicts == {"h3": "label is on the house", "h1": "cannot say"}
        # The outline a verdict is about is section 196's check's; a house that section did
        # not check has none, so its verdict is applied to no check.
        assert rings == {"h3": HOUSE}
        a.verdicts = None
        assert ev.load_verdicts(a, checks) == ({}, {})


def test_a_run_reads_named_checks_only_resumes_and_adds_up_its_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evals import pin_dwelling as pd

    a = stored(tmp_path)
    a.out.mkdir()
    (a.out / "frozen.json").write_text(json.dumps({"rule_sha256": ev.rule_hash()}))
    answers = {
        f"{LAYER.url}/query": collection(lot("10 EXAMPLE RD", *LEFT), lot("12 EXAMPLE RD", *RIGHT))
    }

    class Client(FakeClient):
        seconds = 1.5

        async def aclose(self) -> None:
            return None

    clients: list[Client] = []

    def disk_client(path: Path) -> Client:
        clients.append(Client(answers))
        return clients[-1]

    monkeypatch.setattr(pd, "disk_client", disk_client)
    monkeypatch.setattr(ev, "load_layers", lambda args: [LAYER])
    assert asyncio.run(ev.run_run(a)) == 0
    rows = json.loads((a.out / "rows_all.json").read_text())
    assert set(rows) == {"195:s140:h1:census", "195:s140:h2:census", "196:typed_more:h3:earth"}
    assert rows["195:s140:h2:census"]["lot"] is None and rows["195:s140:h2:census"]["truth"] is None
    one = rows["195:s140:h1:census"]
    assert one["lot"]["under"] == "other_number" and one["lot"]["label_same_lot"] is True
    assert one["truth"] == {"judged": ev.HOUSE, "verdict": None, "with_verdicts": ev.HOUSE}
    three = rows["196:typed_more:h3:earth"]
    assert three["truth"]["verdict"] == "label is on the house"
    assert all(three["lot"]["flags"].values())
    assert clients[0].asked == 2
    meta = json.loads((a.out / "run_meta.json").read_text())
    assert meta["all"] == {"asked": 2, "seconds": 1.5, "checks": 3}
    # Run again: every row is kept, nothing is asked, the count stands.
    assert asyncio.run(ev.run_run(a)) == 0
    assert clients[1].asked == 0
    assert json.loads((a.out / "run_meta.json").read_text())["all"]["asked"] == 2
    assert json.loads((a.out / "rows_all.json").read_text()) == rows


def test_a_what_if_is_read_only_after_both_halves_and_kept_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evals import pin_dwelling as pd

    a = stored(tmp_path)
    a.whatif = "type_dropped"
    a.out.mkdir()
    (a.out / "frozen.json").write_text(json.dumps({"rule_sha256": ev.rule_hash()}))
    answers = {
        f"{LAYER.url}/query": collection(lot("10 EXAMPLE", *LEFT), lot("12 EXAMPLE", *RIGHT))
    }

    class Client(FakeClient):
        seconds = 0.0

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(pd, "disk_client", lambda path: Client(answers))
    monkeypatch.setattr(ev, "load_layers", lambda args: [LAYER])
    assert asyncio.run(ev.run_run(a)) == 2
    (a.out / "rows_dev.json").write_text("{}")
    assert asyncio.run(ev.run_run(a)) == 2
    (a.out / "rows_heldout.json").write_text("{}")
    assert asyncio.run(ev.run_run(a)) == 0
    assert json.loads((a.out / "rows_dev.json").read_text()) == {}
    assert not (a.out / "rows_all.json").exists()
    rows = json.loads((a.out / "rows_whatif_type_dropped.json").read_text())
    assert len(rows) == 3
    assert rows["195:s140:h1:census"]["lot"]["under"] == "other_number"
    assert rows["195:s140:h1:census"]["lot"]["elsewhere"] == 1
    assert set(json.loads((a.out / "run_meta.json").read_text())) == {"whatif_type_dropped"}


def test_the_two_halves_together_are_held_against_the_repeat(tmp_path: Path) -> None:
    rows = sample_rows()
    out, other = tmp_path / "a", tmp_path / "b"
    out.mkdir()
    other.mkdir()
    (out / "rows_dev.json").write_text(
        json.dumps({k: v for k, v in rows.items() if v["half"] == "dev"})
    )
    (out / "rows_heldout.json").write_text(
        json.dumps({k: v for k, v in rows.items() if v["half"] != "dev"})
    )
    (other / "rows_all.json").write_text(json.dumps(rows))
    assert ev.run_compare(argparse.Namespace(out=out, other=other)) == 0
    rows["b"]["lot"]["flags"]["elsewhere"] = False
    (other / "rows_all.json").write_text(json.dumps(rows))
    assert ev.run_compare(argparse.Namespace(out=out, other=other)) == 1
