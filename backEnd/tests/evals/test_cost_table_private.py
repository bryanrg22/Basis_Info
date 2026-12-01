"""The engineer's private cost table, with the rows section 117 added (EVAL_REPORT 117).

Runs only where ``BASIS_EVAL_DATA_DIR`` holds ``costs/unit_costs_rsmeans_2020.json`` (licensed
RSMeans lines: never in the repository, never in CI); skipped with the reason otherwise and
marked ``eval_data``. Checks the file against the code and the component vocabulary, and the
shape of what section 117 added: no price is quoted here, only orderings the cost book prints.
The table is a private file that later work extends (more labels read for material), so the
checks hold for the 15 labels of section 117 and for any label declared since.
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
    # when section 117 was written).
    others = set(found.rows) - declared
    assert others and len(others) <= 57
    for label in others:
        for material in ("wood", "Asphalt shingle", None):
            choice = found.choose(label, material)
            assert choice is not None and (choice.match, choice.row.key) == ("label", label)
