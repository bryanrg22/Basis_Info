"""The engineer's private cost table, with the rows of EVAL_REPORT 117 and 122.

Runs only where ``BASIS_EVAL_DATA_DIR`` holds ``costs/unit_costs_rsmeans_2020.json`` (licensed
RSMeans lines: never in the repository, never in CI); skipped with the reason otherwise and
marked ``eval_data``. Checks the file against the code and the component vocabulary, and the
shape of what sections 117 and 122 added: no price is quoted here, only orderings and ratio
bands the cost book prints. The table is a private file that later work extends (more labels
read for material) and that every branch's checkout reads, so nothing here pins a total: the
checks hold for the 15 labels of section 117, the 11 of section 122 and any label declared
since, and they fail only when something those sections decided is taken away.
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
# The labels section 117 examined in the cost book: each one's own line names a material and
# the book prints the item in others.
BY_MATERIAL: Final = frozenset(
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
    declared = {label for label, row in found.rows.items() if row.materials}
    assert declared >= BY_MATERIAL and set(found.variants) <= declared
    for label in declared:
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


# The labels section 122 declared when it read the other 57 against the cost book.
DECLARED_122: Final = frozenset(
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


def test_the_rows_section_122_added_stand_to_their_label_as_the_book_prints_them() -> None:
    found = table()
    assert {label for label, row in found.rows.items() if row.materials} >= DECLARED_122

    def of(label: str, material: str) -> CostRow:
        choice = found.choose(label, material)
        assert choice is not None and choice.match == "material", (label, material)
        return choice.row

    def ratio(label: str, material: str) -> float:
        own, other = found.rows[label], of(label, material)
        assert own.total_incl_op is not None and other.total_incl_op is not None
        return float(other.total_incl_op / own.total_incl_op)

    # A label's own material still takes the label's row.
    for label in DECLARED_122:
        own = found.rows[label]
        assert of(label, own.materials[0]) is own, label
    # A carpeted stair (pine treads) is below the oak flight: a per-riser line taken as a
    # 14-riser flight.
    assert of("stairs", "fabric").key == "stairs@fabric"
    assert 0.5 < ratio("stairs", "fabric") < 0.8
    # The stone wall's line includes its excavation and footing; the segmental one does not.
    assert of("retaining_wall", "stone").key == "retaining_wall@stone"
    assert 4 < ratio("retaining_wall", "stone") < 7
    assert of("closet_shelving", "metal").key == "closet_shelving@metal"
    assert 1 < ratio("closet_shelving", "metal") < 2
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


def test_what_section_122_leaves_unpriced() -> None:
    found = table()
    # The pairs the recorded exports carry that no row of the label lists (EVAL_REPORT 122.5):
    # under ``strict`` each is unpriced until the engineer prices it or corrects the material.
    for label, material in (
        ("built_in_shelving", "glass"),
        ("tile", "fiberglass"),
        ("tile", "drywall"),
        ("wainscoting", "wallpaper"),
        ("wainscoting", "painted_masonry"),
        ("blinds", "fabric"),
    ):
        choice = found.choose(label, material)
        assert choice is not None and choice.match == "other", (label, material)
    # Removed on 2026-12-01 (EVAL_REPORT 122.9): the steel pan stair row and the wood ceiling
    # row priced, at 4.87 and 3.36 times their label's own row and with no flag, a painted
    # wood stair and open joists the photo analysis had recorded as metal and wood (122.7).
    # A stair recorded metal or steel and a ceiling recorded wood are unpriced until the
    # engineer corrects the material or sets a price; neither row may come back unseen.
    for label, material in (
        ("stairs", "metal"),
        ("stairs", "steel"),
        ("ceiling_finish", "wood"),
    ):
        choice = found.choose(label, material)
        assert choice is not None and choice.match == "other", (label, material)
    assert {row.key for row in found.variants.get("stairs", ())} == {"stairs@fabric"}
    assert not found.variants.get("ceiling_finish")
    # A material that was not identified is assumed on the label's row, never unpriced.
    for label in DECLARED_122:
        choice = found.choose(label, None)
        assert choice is not None and (choice.match, choice.row.key) == ("assumed", label)


def test_a_material_with_no_row_and_one_not_identified() -> None:
    found = table()
    for label, material in (
        ("driveway", "brick"),
        ("window", "aluminum"),
        ("countertop", "quartz"),
    ):
        choice = found.choose(label, material)
        assert choice is not None and choice.match == "other", (label, material)
    declared = {label for label, row in found.rows.items() if row.materials}
    for label in declared:
        for material in (None, "unknown", "Asphalt shingle"):  # free text is not identified
            choice = found.choose(label, material)
            assert choice is not None and (choice.match, choice.row.key) == ("assumed", label)
    # Regression: every other label is priced whatever the component is made of (57 of them
    # when section 117 was written, 46 after section 122).
    others = set(found.rows) - declared
    assert others and len(others) <= 57
    for label in others:
        for material in ("wood", "Asphalt shingle", None):
            choice = found.choose(label, material)
            assert choice is not None and (choice.match, choice.row.key) == ("label", label)
