"""An opening counted once for the property is one report line that every photograph of it
names, inside and outside (EVAL_REPORT 123; ``basis.domain.counted_items``).

The rows of the other photo groups stay, at no quantity and no dollars, and fold into the
line as a second driveway row does (section 119): nothing in the report builder changed but
the words for the carrying row's quantity.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from basis.report.exhibit import caption, line_index
from basis.report.model import build_report, quantity_basis, quantity_sources

from .support import export

ROOMS = {"a3": "room-front", "a4": "room-side", "a5": "room-bed"}
NAMES = {"a3": "Front", "a4": "Side", "a5": "Bed"}


def windows() -> dict[str, Any]:
    """The synthetic export with three of its rows as the property's windows: the outside
    row that carries the count (Front, 10) and the rows of another outside group and of a
    bedroom, folded by ``COUNTED_ITEMS=once``."""
    document = export()
    for asset in document["assets"]:
        aid = asset["id"]
        if aid not in ROOMS:
            continue
        asset.update(label="window", category="Windows", room_name=NAMES[aid], unit="EA")
        asset["room_id"] = ROOMS[aid]
        if aid == "a3":
            asset["quantity"] = "10.00"
            asset["takeoff_inputs"] = {
                "component": "window",
                "method": "count",
                "count": 10,
                "own_count": 6,
                "quantity_source": "counted_once",
                "counted_once": {
                    "rule": "opening_counted_once",
                    "count": 10,
                    "counted_on": "outside",
                    "outside": 10,
                    "inside": 2,
                    "outside_rows": 2,
                    "inside_rows": 1,
                },
                "same_item": {"role": "carrier", "components": ["c-a4", "c-a5"], "by": ["basis"]},
            }
        else:
            asset.update(total="0.00", quantity="0.00")
            asset["takeoff_inputs"] = {
                "component": "window",
                "method": "count",
                "count": 4 if aid == "a4" else 2,
                "quantity_source": "same_item",
                "measured_with_asset": "a3",
                "same_item": {
                    "role": "with",
                    "asset": "a3",
                    "component": "c-a3",
                    "by": "basis",
                    "rule": "opening_counted_once",
                },
            }
    rows = document["summary"]["basis"]["allocation"]["assets"]
    if not any(r["asset_id"] == "a5" for r in rows):
        rows.append(
            {
                "asset_id": "a5",
                "bucket": "y39",
                "rcn": "0.00",
                "allocated": "0.00",
                "concealed": False,
            }
        )
    for r in rows:
        if r["asset_id"] in ("a4", "a5"):
            r.update(rcn="0.00", allocated="0.00")
    return document


def test_the_windows_are_one_line_seen_in_every_group_inside_and_outside() -> None:
    report = build_report(windows())
    [line] = [i for i in report.items if "a3" in i.asset_ids]
    assert line.category_key == "window"
    assert line.asset_ids == ("a3", "a4", "a5")
    assert (line.location, line.also_in) == ("Whole property", ("Bed", "Front", "Side"))
    assert line.quantity.startswith("10")
    assert line.allocated > Decimal("0.00")
    assert sum(i.allocated for i in report.items) == report.depreciable_basis
    assert not [w for w in report.awaiting if w.asset_id in ROOMS]


def test_every_photograph_of_a_window_names_the_line_from_either_side() -> None:
    report = build_report(windows())
    lines = line_index(report, ROOMS)
    [line] = [i.line for i in report.items if "a3" in i.asset_ids]
    for room, title in (("room-front", "F"), ("room-side", "S"), ("room-bed", "B")):
        assert caption(title, room, [], lines, ["window"]) == (
            f"{title}: shown: window (line {line})"
        )


def test_the_methodology_table_says_how_the_carrying_row_was_counted() -> None:
    document = windows()
    carrier = next(a for a in document["assets"] if a["id"] == "a3")["takeoff_inputs"]
    assert quantity_basis(carrier) == "counted in the photographs, once for the property"
    text = quantity_sources(document["assets"], document["summary"])
    assert "1 counted in the photographs, once for the property" in text
    # A folded row has no quantity of its own: it is no quantity the table counts (119.8).
    assert "the same item as another line" not in text
    assert "counted_once" not in text and "not recorded" not in text


def with_a_row_apart() -> dict[str, Any]:
    """:func:`windows` with the bedroom's row (a5) standing apart: the engineer priced its two
    windows, so the carrying row holds the other 8 of the 10 and names it, as
    ``process_assets`` writes them (EVAL_REPORT 123)."""
    document = windows()
    by_id = {a["id"]: a for a in document["assets"]}
    for asset in by_id.values():
        if asset["id"] in ROOMS:
            asset["room_type"] = "bedroom" if asset["id"] == "a5" else "exterior"
    carrier = by_id["a3"]
    carrier["quantity"] = "8.00"
    carrier["takeoff_inputs"]["counted_once"]["apart"] = [
        {"component": "c-a5", "count": 2, "by": "photographs", "why": ["unit price"]}
    ]
    carrier["takeoff_inputs"]["counted_once"]["carried"] = 8
    carrier["takeoff_inputs"]["same_item"]["components"] = ["c-a4"]
    bed = by_id["a5"]
    bed.update(quantity="2.00", total="1800.00", unit_cost="900.00")
    bed["takeoff_inputs"] = {"component": "window", "method": "count", "count": 2}
    rows = document["summary"]["basis"]["allocation"]["assets"]
    host = next(r for r in rows if r["asset_id"] == "a3")
    moved = (Decimal(host["allocated"]) / 5).quantize(Decimal("0.01"))
    host["allocated"] = str(Decimal(host["allocated"]) - moved)
    next(r for r in rows if r["asset_id"] == "a5").update(rcn="1800.00", allocated=str(moved))
    return document


def test_a_row_set_apart_is_its_own_line_and_the_carrying_line_names_it() -> None:
    report = build_report(with_a_row_apart())
    [bed] = [i for i in report.items if i.asset_ids == ("a5",)]
    [line] = [i for i in report.items if "a3" in i.asset_ids]
    assert line.asset_ids == ("a3", "a4") and line.quantity.startswith("8")
    # No longer the whole property's windows: the line says which line holds the others.
    assert line.location == f"Whole property, other than line {bed.line}"
    assert line.also_in == ("Front", "Side")
    assert bed.location == "Bed" and bed.quantity.startswith("2")
    assert sum(i.allocated for i in report.items) == report.depreciable_basis


def test_an_outside_photograph_names_the_line_set_apart_too() -> None:
    """The rule's premise: the bedroom's windows are among the ten counted from outside, so
    an outside photograph shows them; the bedroom's own photograph shows only its line."""
    report = build_report(with_a_row_apart())
    lines = line_index(report, ROOMS)
    [bed] = [i.line for i in report.items if i.asset_ids == ("a5",)]
    [line] = [i.line for i in report.items if "a3" in i.asset_ids]
    for room, title in (("room-front", "F"), ("room-side", "S")):
        assert caption(title, room, [], lines, ["window"]) == (
            f"{title}: shown: window (lines {min(bed, line)}, {max(bed, line)})"
        )
    assert caption("B", "room-bed", [], lines, ["window"]) == f"B: shown: window (line {bed})"
    # Without a row apart nothing changes: every photograph names the one line.
    plain = build_report(windows())
    assert all(not i.apart and not i.shows_apart for i in plain.items)
