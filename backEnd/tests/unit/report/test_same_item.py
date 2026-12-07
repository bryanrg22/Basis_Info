"""One site item seen in several photo groups is one report line that every one of its
photographs names (EVAL_REPORT 119; ``basis.domain.site_items``).

Before: the engineer removed the duplicate rows, and a removed row's photograph named no line
(live run 8: the photograph that shows the driveway best had the title alone). Now the other
rows stay, at no quantity and no dollars, and fold into the line as a second roof row does.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from basis.report.exhibit import caption, line_index
from basis.report.model import build_report, quantity_basis, quantity_sources

from .support import export

ROOMS = {"a3": "room-front", "a4": "room-street", "a5": "room-side"}


def with_item(host: str, by: str, rule: str) -> dict[str, Any]:
    """The takeoff inputs ``process_assets`` writes on a row that is another row's item."""
    return {
        "component": "driveway",
        "count": 1,
        "method": "area",
        "room_area_sf": None,
        "quantity_source": "same_item",
        "measured_with_asset": host,
        "same_item": {
            "role": "with",
            "asset": host,
            "component": f"c-{host}",
            "by": by,
            "rule": rule,
        },
    }


def driveway(removed: tuple[str, ...] = ()) -> dict[str, Any]:
    """The synthetic export with its three site rows as one driveway: the row the engineer
    measured (Front) and the rows of two more photo groups, one folded by Basis's rule and one
    by the engineer's link. ``removed``: rows taken out of the study instead (the old way)."""
    document = export()
    rooms = {"a3": "Front", "a4": "Street", "a5": "Side"}
    kept = []
    for asset in document["assets"]:
        aid = asset["id"]
        if aid in removed:
            continue
        if aid in rooms:
            asset.update(label="driveway", category="Driveway", room_name=rooms[aid])
            asset["room_id"] = ROOMS[aid]
        if aid == "a3":
            asset["takeoff_inputs"] = {
                "quantity_source": "engineer",
                "method": "area",
                "same_item": {"role": "carrier", "components": ["c-a4", "c-a5"], "by": ["basis"]},
            }
        if aid == "a4":
            asset.update(total="0.00", quantity="0.00", unit="SF")
            asset["takeoff_inputs"] = with_item("a3", "basis", "once_per_property")
        if aid == "a5":
            asset.update(total="0.00", quantity="0.00", unit="SF")
            asset["takeoff_inputs"] = with_item("a3", "engineer", "same_item_as")
        kept.append(asset)
    document["assets"] = kept
    rows = document["summary"]["basis"]["allocation"]["assets"]
    rows[:] = [r for r in rows if r["asset_id"] not in removed]
    if "a5" not in removed:  # a folded row is in the allocation at $0.00, as the roof's is
        rows.append(
            {
                "asset_id": "a5",
                "bucket": "y15",
                "rcn": "0.00",
                "allocated": "0.00",
                "concealed": False,
            }
        )
    return document


def test_the_driveway_is_one_line_seen_in_every_photo_group_that_shows_it() -> None:
    report = build_report(driveway())
    [line] = [i for i in report.items if i.category_key == "driveway"]
    assert line.asset_ids == ("a3", "a4", "a5")
    assert (line.location, line.also_in) == ("Whole property", ("Front", "Side", "Street"))
    assert line.allocated == Decimal("3000.00")
    # Nothing is double counted and nothing waits: the totals tie as before.
    assert sum(i.allocated for i in report.items) == report.depreciable_basis
    assert [w.asset_id for w in report.awaiting] == ["a8"]
    assert len(report.items) == 5


def test_every_photograph_of_the_driveway_names_its_line() -> None:
    report = build_report(driveway())
    lines = line_index(report, ROOMS)
    [line] = [i.line for i in report.items if i.category_key == "driveway"]
    for room, title in (("room-front", "F"), ("room-street", "S"), ("room-side", "D")):
        assert caption(title, room, [], lines, ["driveway"]) == (
            f"{title}: shown: driveway (line {line})"
        )


def test_a_removed_duplicate_left_its_photograph_with_no_line() -> None:
    """The path this replaces, kept as the comparison: the rows removed, the line still
    there, and the two photographs that show the driveway from the street and the side name
    nothing."""
    report = build_report(driveway(removed=("a4", "a5")))
    lines = line_index(report, ROOMS)
    [line] = [i for i in report.items if i.category_key == "driveway"]
    assert line.asset_ids == ("a3",) and line.also_in == ()
    assert caption("F", "room-front", [], lines, ["driveway"]).endswith(f"(line {line.line})")
    assert caption("S", "room-street", [], lines, ["driveway"]) == "S"
    assert caption("D", "room-side", [], lines, ["driveway"]) == "D"


def test_the_methodology_table_counts_quantities_not_folded_rows() -> None:
    """A folded row has no quantity of its own: the client's table of where the quantities
    came from does not count it (asked in review before merge), and never prints the code."""
    document = driveway()
    inputs = next(a for a in document["assets"] if a["id"] == "a4")["takeoff_inputs"]
    # Said of the one row, in words, where a row's own source is shown.
    assert quantity_basis(inputs) == "the same item as another line, seen in another photograph"
    text = quantity_sources(document["assets"], document["summary"])
    assert "same item" not in text and "same_item" not in text and "not recorded" not in text
    counted = sum(int(part.split(" ", 1)[0]) for part in text.split("; "))
    with_inputs = [a for a in document["assets"] if a["takeoff_inputs"]]
    assert counted == len(with_inputs) - 2  # the two folded rows are left out
