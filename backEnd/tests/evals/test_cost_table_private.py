"""The engineer's private cost table, as sections 117 and 120 left it (EVAL_REPORT 117, 120).

Runs only where ``BASIS_EVAL_DATA_DIR`` holds ``costs/unit_costs_rsmeans_2020.json`` (licensed
RSMeans lines: never in the repository, never in CI); skipped with the reason otherwise and
marked ``eval_data``. Checks the file against the code and the component vocabulary, and the
shape of what sections 117 and 120 added: no price is quoted here, only orderings the cost book
prints.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

import pytest

from basis.domain.cost_table import UNIDENTIFIED, CostRow, CostTable, parse_cost_table
from basis.vision.schemas import ComponentLabel, Material
from evals.datasets import ENV_VAR

FILE: Final = "costs/unit_costs_rsmeans_2020.json"
# The labels priced by material: each one's own line names a material and the book prints the
# item in another material of the vocabulary. Section 117 examined 15 labels and declared all
# of them; section 120 examined the other 57 and declared the 11 of DECLARED_120.
DECLARED_120: Final = frozenset(
    {
        "baseboard",
        "bathroom_accessory",
        "blinds",
        "built_in_shelving",
        "ceiling_finish",
        "closet_shelving",
        "railing",
        "retaining_wall",
        "stairs",
        "tile",
        "wainscoting",
    }
)
# The labels section 120 declared and gave no row in another material: every identified
# material but their own is unpriced under ``strict``.
NO_OTHER_ROW_120: Final = frozenset({"built_in_shelving", "railing", "tile"})
BY_MATERIAL: Final = DECLARED_120 | frozenset(
    {
        "bathtub",
        "countertop",
        "driveway",
        "exterior_door",
        "fence",
        "garage_door",
        "gutter",
        "parking_lot",
        "patio",
        "roof",
        "sidewalk",
        "siding",
        "sink",
        "wall_finish",
        "window",
    }
)


def _path() -> Path | None:
    value = os.environ.get(ENV_VAR)
    return Path(value).expanduser() / FILE if value else None


def _skip_reason() -> str | None:
    path = _path()
    if path is None:
        return f"{ENV_VAR} is not set (private eval data; this test never runs in CI)"
    if not path.is_file():
        return f"no {FILE} under {ENV_VAR}"
    return None


SKIP_REASON: Final = _skip_reason()
pytestmark = [
    pytest.mark.eval_data,
    pytest.mark.skipif(SKIP_REASON is not None, reason=SKIP_REASON or ""),
]


def table() -> CostTable:
    import json

    path = _path()
    assert path is not None
    return parse_cost_table(json.loads(path.read_text(encoding="utf-8")))


def test_the_table_loads_and_every_material_is_one_of_the_vocabulary() -> None:
    found = table()
    vocabulary = {m.value for m in Material} - UNIDENTIFIED
    labels = {c.value for c in ComponentLabel}
    assert {label for label, row in found.rows.items() if row.materials} == BY_MATERIAL
    assert set(found.variants) == BY_MATERIAL - NO_OTHER_ROW_120 - {"parking_lot"}
    for label in BY_MATERIAL:
        assert label in labels
        assert set(found.priced_materials(label)) <= vocabulary, label
        for row in (found.rows[label], *found.variants.get(label, ())):
            # Every row cites the book, the line and the printed page, as the others do.
            assert row.source.startswith("RSMeans ") and ", p. " in row.source, row.key
            assert row.total_incl_op is not None and row.total > 0, row.key


def test_the_rows_section_117_added_order_as_the_book_prints_them() -> None:
    found = table()

    def of(label: str, material: str) -> CostRow:
        choice = found.choose(label, material)
        assert choice is not None and choice.match == "material", (label, material)
        return choice.row

    def cheaper(a: CostRow, b: CostRow) -> bool:
        assert a.total_incl_op is not None and b.total_incl_op is not None
        return a.total_incl_op < b.total_incl_op

    # The finding (EVAL_REPORT 116.4): the asphalt line is about a third of the concrete one.
    asphalt, concrete = of("driveway", "asphalt"), of("driveway", "concrete")
    assert asphalt.key == "driveway@asphalt" and concrete.key == "driveway"
    assert asphalt.total_incl_op is not None and concrete.total_incl_op is not None
    assert 0.2 < asphalt.total_incl_op / concrete.total_incl_op < 0.4
    assert of("sidewalk", "asphalt").source == of("patio", "asphalt").source == asphalt.source
    assert cheaper(of("siding", "vinyl"), of("siding", "composite"))
    assert cheaper(of("siding", "composite"), of("siding", "wood"))
    assert cheaper(of("roof", "asphalt"), of("roof", "metal"))
    assert cheaper(of("roof", "metal"), of("roof", "wood"))
    assert cheaper(of("fence", "metal"), of("fence", "wood"))
    assert cheaper(of("fence", "wood"), of("fence", "vinyl"))
    assert cheaper(of("window", "vinyl"), of("window", "wood"))
    assert cheaper(of("countertop", "laminate"), of("countertop", "stone"))
    assert cheaper(of("sink", "porcelain"), of("sink", "steel"))
    assert cheaper(of("wall_finish", "drywall"), of("wall_finish", "ceramic"))
    # The vocabulary's generic words go to the row the table names for them.
    assert of("gutter", "metal").key == "gutter" and of("fence", "steel").key == "fence@metal"
    assert of("siding", "plastic").key == "siding" and of("roof", "aluminum").key == "roof@metal"


def test_the_rows_section_120_added_order_as_the_book_prints_them() -> None:
    found = table()

    def of(label: str, material: str) -> CostRow:
        choice = found.choose(label, material)
        assert choice is not None and choice.match == "material", (label, material)
        return choice.row

    def ratio(label: str, material: str) -> float:
        own, other = found.rows[label], of(label, material)
        assert own.total_incl_op is not None and other.total_incl_op is not None
        return float(other.total_incl_op / own.total_incl_op)

    # A label's own material still takes the label's row.
    for label in DECLARED_120:
        own = found.rows[label]
        assert of(label, own.materials[0]) is own, label
    # The steel pan stair is several times the wood flight; a carpeted stair (pine treads)
    # is below the oak one. Both are per-riser lines taken as a 14-riser flight.
    assert of("stairs", "metal").key == of("stairs", "steel").key == "stairs@metal"
    assert of("stairs", "fabric").key == "stairs@fabric"
    assert 4 < ratio("stairs", "metal") < 6
    assert 0.5 < ratio("stairs", "fabric") < 0.8
    # The stone wall's line includes its excavation and footing; the segmental one does not.
    assert of("retaining_wall", "stone").key == "retaining_wall@stone"
    assert 4 < ratio("retaining_wall", "stone") < 7
    assert of("closet_shelving", "metal").key == "closet_shelving@metal"
    assert 1 < ratio("closet_shelving", "metal") < 2
    assert of("ceiling_finish", "wood").key == "ceiling_finish@wood"
    assert 2 < ratio("ceiling_finish", "wood") < 5
    assert of("ceiling_finish", "painted_masonry").key == "ceiling_finish"
    assert of("blinds", "plastic").key == "blinds@vinyl" and of("blinds", "metal").key == "blinds"
    # The book's vinyl blinds heading prints its lines as composite slats: both reach the row.
    assert of("blinds", "composite").key == "blinds@vinyl"
    assert 0.4 < ratio("blinds", "vinyl") < 0.8
    assert of("baseboard", "plastic").key == "baseboard@vinyl"
    assert 0.8 < ratio("baseboard", "vinyl") < 1 < 3 < ratio("baseboard", "ceramic") < 5
    assert of("bathroom_accessory", "porcelain").key == "bathroom_accessory@ceramic"
    assert 0.2 < ratio("bathroom_accessory", "ceramic") < 0.5
    # A tile wainscot is the wall tile's line: one book line, two labels.
    assert of("wainscoting", "ceramic").key == "wainscoting@ceramic"
    assert of("wainscoting", "ceramic").source == of("wall_finish", "ceramic").source
    assert 0.3 < ratio("wainscoting", "ceramic") < 0.5
    assert of("tile", "porcelain").key == "tile"


def test_what_section_120_leaves_unpriced_and_what_it_left_alone() -> None:
    found = table()
    # The pairs the recorded exports carry that no row of the label lists (EVAL_REPORT 120.4):
    # under ``strict`` each is unpriced until the engineer prices it or corrects the material.
    for label, material in (
        ("built_in_shelving", "glass"),
        ("tile", "fiberglass"),
        ("tile", "drywall"),
        ("wainscoting", "wallpaper"),
        ("wainscoting", "painted_masonry"),
        ("blinds", "fabric"),
        ("railing", "metal"),
        ("stairs", "concrete"),
        ("tile", "stone"),
    ):
        choice = found.choose(label, material)
        assert choice is not None and choice.match == "other", (label, material)
    # Left undeclared with the book open (section 120.3): their recorded materials describe a
    # part (a wood mantel, a glass shower door), or the book prints the item in one material.
    for label, material in (
        ("fireplace", "wood"),
        ("shower", "glass"),
        ("kitchen_cabinet", "laminate"),
        ("toilet", "plastic"),
        ("light_fixture", "glass"),
        ("carpet", "fabric"),
        ("shed", "metal"),
    ):
        choice = found.choose(label, material)
        assert choice is not None and (choice.match, choice.row.key) == ("label", label)


def test_a_material_with_no_row_and_one_not_identified() -> None:
    found = table()
    for label, material in (
        ("driveway", "brick"),
        ("window", "aluminum"),
        ("countertop", "quartz"),
    ):
        choice = found.choose(label, material)
        assert choice is not None and choice.match == "other", (label, material)
    for label in BY_MATERIAL:
        choice = found.choose(label, None)
        assert choice is not None and (choice.match, choice.row.key) == ("assumed", label)
    # Regression: the 46 other labels are priced whatever the component is made of.
    others = set(found.rows) - BY_MATERIAL
    assert len(found.rows) == 72 and len(BY_MATERIAL) == 26 and len(others) == 46
    assert sum(len(rows) for rows in found.variants.values()) == 35
    for label in others:
        choice = found.choose(label, "wood")
        assert choice is not None and (choice.match, choice.row.key) == ("label", label)
