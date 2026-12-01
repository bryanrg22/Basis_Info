"""The report's lines in an order that is the same in every revision (EVAL_REPORT 118;
``basis.report.model``).

Pure, on the synthetic export with two windows equal in everything printed and the
landscaping seen in three places and read as three materials:

* an export whose rows record their lineage: lines that tie keep the export's order, a line
  that stands for several rows lists them in it and prints the material they state together
  (an engineer's first), and two exports of the same content under other ids give the same
  lines;
* an export whose rows record none (written before the order was): ties by asset id, the
  rows of a shared line by id, the carrying row's material. Exactly what it printed before.
"""

from __future__ import annotations

from typing import Any

from basis.domain.row_order import LINEAGE
from basis.report.model import ItemLine, StudyReport, build_report

from .support import export

ALLOCATED = ("description", "location", "quantity", "rcn", "allocated", "bucket", "also_in")


def tying(
    *,
    stamped: bool,
    windows: tuple[str, str] = ("a7", "a9"),
    carrier: str = "a3",
    materials: tuple[str | None, str | None, str | None] = ("mulch", "grass", "grass"),
) -> dict[str, Any]:
    """The synthetic export with the window split in two equal rows (ids ``windows``, in the
    export's order) and the landscaping carried by ``carrier`` with one material per row."""
    document = export()
    assets = document["assets"]
    window = next(a for a in assets if a["id"] == "a7")
    twin = {**window, "id": "a9", "component_id": "c-a9"}
    rest = [a for a in assets if a["id"] != "a7"]
    by_id = {"a7": window, "a9": twin}
    document["assets"] = [*rest, *(by_id[w] for w in windows)]
    allocation = document["summary"]["basis"]["allocation"]["assets"]
    for row in allocation:
        if row["asset_id"] == "a7":
            row.update(rcn="3250.00", allocated="3100.00")
    allocation.append(
        {
            "asset_id": "a9",
            "bucket": "y27_5",
            "rcn": "3250.00",
            "allocated": "3100.00",
            "concealed": False,
        }
    )
    # The landscaping: one of its three rows carries the quantity and the dollars.
    site = {a["id"]: a for a in document["assets"] if a["label"] == "landscaping"}
    priced = dict(site["a3"])
    for (aid, row), material in zip(sorted(site.items()), materials, strict=True):
        row["material"] = material
        if aid == carrier:
            row.update(quantity=priced["quantity"], unit=priced["unit"], total=priced["total"])
            row["takeoff_inputs"] = {}
        else:
            row.update(quantity="0", total="0.00")
            row["takeoff_inputs"] = {"measured_with_asset": carrier}
    for row in allocation:
        if row["asset_id"] in site:
            is_carrier = row["asset_id"] == carrier
            row.update(
                rcn="3500.00" if is_carrier else "0.00",
                allocated="3000.00" if is_carrier else "0.00",
            )
    if carrier not in {r["asset_id"] for r in allocation}:
        allocation.append(
            {
                "asset_id": carrier,
                "bucket": "y15",
                "rcn": "3500.00",
                "allocated": "3000.00",
                "concealed": False,
            }
        )
    document["components"] = [
        {"id": a["component_id"], "material": a["material"], "material_by": "model"}
        for a in document["assets"]
        if a["component_id"]
    ]
    if stamped:
        for asset in document["assets"]:
            asset["takeoff_inputs"] = {**asset["takeoff_inputs"], LINEAGE: f"root-{asset['id']}"}
    return document


def printed(report: StudyReport) -> list[tuple[Any, ...]]:
    return [tuple(getattr(i, f) for f in ALLOCATED) for i in report.items]


def line(report: StudyReport, *asset_ids: str) -> ItemLine:
    (found,) = [i for i in report.items if set(asset_ids) <= set(i.asset_ids)]
    return found


def test_tied_lines_keep_the_exports_order_when_the_rows_record_their_lineage() -> None:
    for windows in (("a7", "a9"), ("a9", "a7")):
        report = build_report(tying(stamped=True, windows=windows))
        first, second = line(report, windows[0]), line(report, windows[1])
        assert printed(report).count(printed(report)[first.line - 1]) == 2  # equal as printed
        assert second.line == first.line + 1  # in the export's order, whatever the ids


def test_without_a_lineage_ties_go_by_asset_id_as_before() -> None:
    for windows in (("a7", "a9"), ("a9", "a7")):
        report = build_report(tying(stamped=False, windows=windows))
        assert line(report, "a9").line == line(report, "a7").line + 1


def test_a_shared_line_lists_its_rows_in_the_exports_order() -> None:
    stamped = build_report(tying(stamped=True, carrier="a5"))
    assert line(stamped, "a5").asset_ids == ("a5", "a3", "a4")  # the carrying row, then the rest
    assert line(stamped, "a5").also_in == ("Front", "Rear", "Side")
    before = build_report(tying(stamped=False, carrier="a5"))
    assert line(before, "a5").asset_ids == ("a5", "a3", "a4")
    # By id before, and still for an export without lineage: the same here, so reorder.
    document = tying(stamped=True, carrier="a5")
    site = [a for a in document["assets"] if a["label"] == "landscaping"]
    others = [a for a in document["assets"] if a["label"] != "landscaping"]
    document["assets"] = [*others, *reversed(site)]
    assert line(build_report(document), "a5").asset_ids == ("a5", "a4", "a3")
    for asset in document["assets"]:
        asset["takeoff_inputs"].pop(LINEAGE)
    assert line(build_report(document), "a5").asset_ids == ("a5", "a3", "a4")


def test_a_shared_lines_material_is_the_rows_not_the_carrying_rows() -> None:
    # Front reads mulch, Rear and Side grass: grass, whichever of the three carries it.
    for carrier in ("a3", "a4", "a5"):
        report = build_report(tying(stamped=True, carrier=carrier))
        assert line(report, carrier).description == "Landscaping (grass)", carrier
    # Before, and for an export without lineage: the carrying row's.
    said = {
        carrier: line(build_report(tying(stamped=False, carrier=carrier)), carrier).description
        for carrier in ("a3", "a4", "a5")
    }
    assert said == {
        "a3": "Landscaping (mulch)",
        "a4": "Landscaping (grass)",
        "a5": "Landscaping (grass)",
    }


def test_an_engineers_material_is_the_shared_lines() -> None:
    document = tying(stamped=True, carrier="a4")
    for component in document["components"]:
        if component["id"] == "c-a3":
            component["material_by"] = "engineer"
    assert line(build_report(document), "a4").description == "Landscaping (mulch)"
    # A line of one row prints its own material, an engineer's or not.
    document = tying(stamped=True, materials=("mulch", None, None))
    assert line(build_report(document), "a3").description == "Landscaping (mulch)"
    # No row says what it is: no material is printed.
    nothing = tying(stamped=True, materials=(None, "other", None))
    assert line(build_report(nothing), "a3").description == "Landscaping"
    # An export without the components section (a hand-built one): nobody is the engineer.
    document = tying(stamped=True, carrier="a4")
    del document["components"]
    assert line(build_report(document), "a4").description == "Landscaping (grass)"


def test_two_exports_of_one_content_under_other_ids_print_the_same_lines() -> None:
    """What live run 8's revisions 8 and 9 did not do: every id changed, the windows' ids the
    other way round, another row carrying the landscaping, and the same schedule."""
    one = tying(stamped=True, windows=("a7", "a9"), carrier="a3")
    two = tying(stamped=True, windows=("a9", "a7"), carrier="a3")
    assert printed(build_report(one)) == printed(build_report(two))
    # Unstamped, the same pair differs only where the old rules looked at an id or at the
    # carrying row: never in a total.
    before, after = build_report(tying(stamped=False)), build_report(tying(stamped=True))
    assert before.depreciable_basis == after.depreciable_basis
    assert [(c.bucket, c.allocated, c.items) for c in before.classes] == [
        (c.bucket, c.allocated, c.items) for c in after.classes
    ]
    assert [(c.key, c.allocated, c.rcn) for c in before.categories] == [
        (c.key, c.allocated, c.rcn) for c in after.categories
    ]
