"""The cost table's rows by material (EVAL_REPORT 117, docs/api/COST_MATERIALS.md).

A label's row lists the materials its cost line is for and the label may carry a row per
other material; :meth:`CostTable.choose` picks the row for a component and says how it
matched, and :func:`estimate_cost` prices by it (``materials``: ``label`` looks at no
material, ``strict`` refuses another material's price, ``flag`` uses it and says so).

The numbers and the row wording are invented (the synthetic fixture plus rows written here);
the engineer's table is licensed and never in the repository.

Paths: a material with a row, the label's own material, a material that was not identified
(none, ``unknown``, ``other``, any case, and free text outside the vocabulary, which an older
revision may hold), an identified material with no row under each
setting, a label priced whatever its material, a label with no row, the row found by the
takeoff's component, a row in another unit, the trail of each; every schema break; and the
regression checks that a table without the new members parses as before and that a caller
passing no material prices exactly as before.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fixtures import fixture_path

from basis.api.schemas.outputs import CostTrailOut
from basis.domain.cost_table import (
    MATERIALS,
    CostTable,
    CostTableError,
    normalize_material,
    outside_vocabulary,
    parse_cost_table,
)
from basis.domain.cost_trail import TrailContext, check, priced_trail, quantity_block
from basis.domain.costs import (
    DEFAULT_MATERIAL_PRICING,
    MATERIAL_PRICINGS,
    CostEstimate,
    MaterialNotPriced,
    MissingCostRow,
    NeedsQuantity,
    estimate_cost,
)
from basis.domain.measurements import CostIndex
from basis.domain.takeoffs import Takeoff
from basis.vision.schemas import Material

D = Decimal
ASPHALT: dict[str, Any] = {
    "unit": "SF",
    "factor": 1,
    "material": 0.6,
    "labor": 0.3,
    "equipment": 0.1,
    "total_incl_op": 1.25,
    "source_unit": "S.F.",
    "source": "synthetic 32-0002, p. 6",
    "description": "an invented asphalt surface",
    "assumption": "an invented asphalt surface",
    "materials": ["asphalt"],
}
PAVERS: dict[str, Any] = {
    "unit": "SF",
    "material": 3,
    "labor": 8,
    "total_incl_op": 12,
    "source": "synthetic 32-0003, p. 6",
    "materials": ["Brick", " stone "],  # as a person types them: compared lower case
}


def doc() -> dict[str, Any]:
    """The synthetic table with its patio priced by material: the row itself is 4-inch
    concrete (4.50 per SF installed), asphalt is 1.25 and brick or stone pavers 12."""
    data: dict[str, Any] = json.loads(Path(fixture_path("cost_table.json")).read_text())
    patio = data["rows"]["patio"]
    patio["assumption"] = "4-inch concrete"
    patio["materials"] = ["concrete"]
    patio["variants"] = [dict(ASPHALT), dict(PAVERS)]
    return data


def table() -> CostTable:
    return parse_cost_table(doc())


def patio(quantity: str = "200", unit: str = "SF") -> Takeoff:
    return Takeoff(component="patio", quantity=D(quantity), unit=unit, formula="measured")


def price(material: str | None, materials: str = "strict", **kwargs: Any) -> CostEstimate:
    return estimate_cost(
        patio(),
        2020,
        "1",
        table=table(),
        label="patio",
        material=material,
        materials=materials,  # type: ignore[arg-type]
        **kwargs,
    )


# --------------------------------------------------------------------------- the table


def test_a_row_lists_its_materials_and_a_label_carries_a_row_per_other_material() -> None:
    found = table()
    own = found.rows["patio"]
    assert (own.key, own.materials, own.total_incl_op) == ("patio", ("concrete",), D("4.5"))
    asphalt, pavers = found.variants["patio"]
    assert (asphalt.key, asphalt.label, asphalt.materials) == (
        "patio@asphalt",
        "patio",
        ("asphalt",),
    )
    assert (asphalt.total, asphalt.total_incl_op) == (D("1.0"), D("1.25"))
    assert asphalt.assumption == "an invented asphalt surface"
    # Listed lower case and trimmed; the key takes the first material listed.
    assert (pavers.key, pavers.materials) == ("patio@brick", ("brick", "stone"))
    assert found.priced_materials("patio") == ("concrete", "asphalt", "brick", "stone")
    assert found.priced_materials("window") == () and found.priced_materials("nothing") == ()
    assert found.row("patio") is own  # the label's own row, whatever the material


@pytest.mark.parametrize(
    ("material", "key", "match", "compared"),
    [
        ("asphalt", "patio@asphalt", "material", "asphalt"),
        ("Asphalt ", "patio@asphalt", "material", "asphalt"),
        ("stone", "patio@brick", "material", "stone"),
        ("concrete", "patio", "material", "concrete"),
        (None, "patio", "assumed", None),
        ("", "patio", "assumed", None),
        ("unknown", "patio", "assumed", None),
        ("OTHER", "patio", "assumed", None),
        ("wood", "patio", "other", "wood"),
        # Free text is not a material the vocabulary names: not identified, never "no row".
        ("asphalt paving", "patio", "assumed", None),
        ("Asphalt shingle", "patio", "assumed", None),
        ("timber", "patio", "assumed", None),
        ("concrete pavers", "patio", "assumed", None),
    ],
)
def test_the_row_chosen_for_a_material(
    material: str | None, key: str, match: str, compared: str | None
) -> None:
    choice = table().choose("patio", material)
    assert choice is not None
    assert (choice.row.key, choice.match, choice.material) == (key, match, compared)


@pytest.mark.parametrize("material", [None, "wood", "vinyl", "unknown", "glass"])
def test_a_label_with_no_materials_is_priced_whatever_it_is_made_of(material: str | None) -> None:
    choice = table().choose("window", material)
    assert choice is not None and (choice.row.key, choice.match) == ("window", "label")


def test_a_label_the_table_does_not_have_has_no_choice() -> None:
    assert table().choose("driveway", "asphalt") is None
    assert table().choose(None, "asphalt") is None


def test_a_material_that_names_nothing_is_not_identified() -> None:
    assert [normalize_material(m) for m in (None, "", " ", "unknown", "Other", 3)] == [None] * 6
    assert normalize_material(" Wood ") == "wood"
    # A word outside the vocabulary is not identified either, and is kept as written for the
    # text that tells the engineer why; a vocabulary value or an empty one has nothing to say.
    assert [normalize_material(m) for m in ("oak", "Asphalt shingle", "wood siding")] == [None] * 3
    assert outside_vocabulary(" Asphalt shingle ") == "Asphalt shingle"
    assert [outside_vocabulary(m) for m in (None, "", "unknown", "Other", "Wood", 3)] == [None] * 6
    assert MATERIALS == {m.value for m in Material} - {"unknown", "other"}


def test_a_table_without_the_new_members_parses_as_before() -> None:
    """Regression: the synthetic fixture (and any table written before section 117) has no
    ``materials`` and no ``variants``; every row is its label's, for any material."""
    data = json.loads(Path(fixture_path("cost_table.json")).read_text())
    found = parse_cost_table(data)
    assert found.variants == {}
    for label, row in found.rows.items():
        assert (row.key, row.materials) == (label, ())
        choice = found.choose(label, "asphalt")
        assert choice is not None and (choice.row, choice.match) == (row, "label")


def _set(path: list[Any], value: Any) -> Any:
    def change(data: dict[str, Any]) -> None:
        target: Any = data["rows"]["patio"]
        for step in path[:-1]:
            target = target[step]
        target[path[-1]] = value

    return change


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_set(["materials"], "concrete"), "materials must be a list"),
        (_set(["materials"], ["concrete", 7]), "materials must be a list"),
        (_set(["materials"], ["concrete", "unknown"]), "'unknown' names no material"),
        (_set(["materials"], ["other"]), "'other' names no material"),
        # A misspelt or free-text material would match no component (EVAL_REPORT 117).
        (_set(["materials"], ["concret"]), "'concret' is not a material of the component"),
        (_set(["variants", 0, "materials"], ["asphalt shingle"]), "'asphalt shingle' is not a"),
        (_set(["variants", 1, "materials"], ["brick", "pavers"]), "'pavers' is not a material"),
        (_set(["materials"], ["concrete", "Concrete"]), "a material is listed twice"),
        (_set(["materials"], None), "lists the materials its own line is for"),
        (_set(["materials"], []), "lists the materials its own line is for"),
        (_set(["variants"], []), "variants must be a non-empty list"),
        (_set(["variants"], {"asphalt": ASPHALT}), "variants must be a non-empty list"),
        (_set(["variants", 0], "asphalt"), "variant 1 is not an object"),
        (_set(["variants", 0, "materials"], []), "a variant lists the materials it prices"),
        (_set(["variants", 0, "materials"], None), "a variant lists the materials it prices"),
        (_set(["variants", 0, "unit"], "EA"), "is not the label's takeoff unit SF"),
        (_set(["variants", 0, "unit"], "M2"), "unit 'M2' is not one of"),
        (_set(["variants", 0, "source"], ""), "variant 1 needs a source"),
        (_set(["variants", 0, "material"], -1), "must be a finite non-negative number"),
        (_set(["variants", 0, "materials"], ["concrete"]), "['concrete'] already has a row"),
        (_set(["variants", 1, "materials"], ["stone", "asphalt"]), "['asphalt'] already has a row"),
        (_set(["variants", 0, "variants"], [PAVERS]), "a variant has no variants of its own"),
    ],
)
def test_a_material_row_that_breaks_the_schema_is_refused(change: Any, message: str) -> None:
    data = doc()
    change(data)
    with pytest.raises(CostTableError, match=message.replace("[", r"\[").replace("]", r"\]")):
        parse_cost_table(data)


# --------------------------------------------------------------------------- the estimate


def test_strict_is_the_production_setting() -> None:
    assert DEFAULT_MATERIAL_PRICING == "strict"
    assert MATERIAL_PRICINGS == ("label", "flag", "strict")


def test_a_material_with_a_row_is_priced_by_its_row() -> None:
    cost = price("asphalt")
    assert (cost.base_unit_cost, cost.unit_cost, cost.total) == (D("1.25"), D("1.25"), D("250.00"))
    assert cost.source_row.startswith("synthetic_2020[patio@asphalt] synthetic 32-0002, p. 6")
    assert "assumes an invented asphalt surface" in cost.source_row
    row = cost.row
    assert row is not None
    assert (row.key, row.materials, row.material, row.material_match) == (
        "patio@asphalt",
        ("asphalt",),
        "asphalt",
        "material",
    )
    assert (row.source, row.assumption) == (
        "synthetic 32-0002, p. 6",
        "an invented asphalt surface",
    )
    # The bare basis reads the variant's own material, labor and equipment.
    assert price("asphalt", basis="bare").base_unit_cost == D("1.00")
    assert price("stone").unit_cost == D("12.00")


def test_the_labels_own_material_is_priced_by_the_labels_row() -> None:
    cost = price("concrete")
    assert (cost.unit_cost, cost.total) == (D("4.50"), D("900.00"))
    assert cost.row is not None
    assert (cost.row.key, cost.row.material, cost.row.material_match) == (
        "patio",
        "concrete",
        "material",
    )
    assert "priced as" not in cost.source_row


@pytest.mark.parametrize("material", [None, "unknown", "other"])
@pytest.mark.parametrize("materials", ["strict", "flag"])
def test_a_material_that_was_not_identified_takes_the_labels_row_and_says_so(
    material: str | None, materials: str
) -> None:
    cost = price(material, materials)
    assert (cost.unit_cost, cost.total) == (D("4.50"), D("900.00"))
    assert cost.row is not None
    assert (cost.row.key, cost.row.material, cost.row.material_match) == ("patio", None, "assumed")
    assert cost.row.materials == ("concrete",)
    assert cost.source_row.count("; priced as concrete: the material was not identified") == 1


@pytest.mark.parametrize("materials", ["strict", "flag"])
@pytest.mark.parametrize("material", ["asphalt paving", "Asphalt shingle", "oak"])
def test_free_text_is_priced_as_not_identified_and_the_source_says_why(
    material: str, materials: str
) -> None:
    """EVAL_REPORT 117, the review's must-fix: a stored material outside the vocabulary (an
    engineer's free text, an older revision's value) never leaves the row unpriced; it takes
    the label's row with the flag, and the source names the word that was not understood."""
    cost = price(material, materials)
    assert (cost.unit_cost, cost.total) == (D("4.50"), D("900.00"))
    assert cost.row is not None
    assert (cost.row.key, cost.row.material, cost.row.material_match) == ("patio", None, "assumed")
    assert (
        cost.source_row.count(
            f"; priced as concrete: the material {material!r} is not one of the material list's"
        )
        == 1
    )
    assert "was not identified" not in cost.source_row


def test_strict_does_not_price_a_material_the_table_has_no_row_for() -> None:
    with pytest.raises(MaterialNotPriced) as raised:
        price("wood")
    exc = raised.value
    assert isinstance(exc, MissingCostRow)  # a caller that knows only a missing row leaves it
    assert (exc.label, exc.material, exc.row) == ("patio", "wood", "patio")
    assert exc.priced == ("concrete", "asphalt", "brick", "stone")
    assert exc.assumption == "4-inch concrete"
    assert str(exc) == (
        "no cost row for 'patio' in wood: the cost table prices it in concrete, asphalt, "
        "brick, stone"
    )


def test_flag_prices_it_on_the_labels_row_and_records_both_materials() -> None:
    cost = price("wood", "flag")
    assert (cost.unit_cost, cost.total) == (D("4.50"), D("900.00"))
    assert cost.row is not None
    assert (cost.row.key, cost.row.material, cost.row.material_match) == ("patio", "wood", "other")
    assert cost.source_row.count("; priced as concrete: the cost table has no row in wood") == 1


@pytest.mark.parametrize("material", [None, "asphalt", "concrete", "wood", "unknown"])
def test_label_looks_at_no_material(material: str | None) -> None:
    """Regression: ``materials="label"`` (the function's default, what every caller that
    passes no material gets) prices every material on the label's own row, as before
    section 117, and claims nothing about the material."""
    before = estimate_cost(patio(), 2020, "1", table=table(), label="patio")
    cost = price(material, "label")
    assert cost == before
    assert (cost.unit_cost, cost.total) == (D("4.50"), D("900.00"))
    assert cost.row is not None
    assert (cost.row.key, cost.row.material, cost.row.material_match) == ("patio", None, None)
    assert cost.row.materials == ("concrete",)  # what the row is for is the table's to say
    assert "priced as" not in cost.source_row


@pytest.mark.parametrize("materials", MATERIAL_PRICINGS)
@pytest.mark.parametrize("material", [None, "wood", "vinyl", "glass", "unknown"])
def test_a_label_priced_whatever_its_material_is_unchanged(
    material: str | None, materials: str
) -> None:
    """Regression: a label whose row lists no materials is priced the same under every
    setting and for every material; only ``material_match`` says the material was looked at."""
    window = Takeoff(component="window", quantity=D(4), unit="EA", formula="count")
    before = estimate_cost(window, 2020, "1", table=table(), label="window")
    cost = estimate_cost(
        window,
        2020,
        "1",
        table=table(),
        label="window",
        material=material,
        materials=materials,  # type: ignore[arg-type]
    )
    assert (cost.unit_cost, cost.total, cost.source_row) == (
        before.unit_cost,
        before.total,
        before.source_row,
    )
    assert (cost.unit_cost, cost.total) == (D("280.00"), D("1120.00"))
    assert cost.row is not None and cost.row.materials == ()
    assert cost.row.material_match == (None if materials == "label" else "label")


def test_a_label_with_no_row_is_a_missing_row_whatever_the_material() -> None:
    drive = Takeoff(component="driveway", quantity=D(100), unit="SF", formula="measured")
    for materials in MATERIAL_PRICINGS:
        with pytest.raises(MissingCostRow) as raised:
            estimate_cost(
                drive,
                2020,
                "1",
                table=table(),
                label="driveway",
                material="asphalt",
                materials=materials,
            )
        assert not isinstance(raised.value, MaterialNotPriced)


def test_the_row_found_by_the_takeoffs_component_is_chosen_by_material_too() -> None:
    cost = estimate_cost(
        patio(), 2020, "1", table=table(), label="terrace", material="asphalt", materials="strict"
    )
    assert cost.row is not None and cost.row.key == "patio@asphalt"


def test_a_material_row_in_another_unit_than_the_takeoff_still_needs_a_quantity() -> None:
    counted = Takeoff(component="patio", quantity=D(1), unit="EA", formula="count")
    for material in ("asphalt", "concrete", None):
        with pytest.raises(NeedsQuantity) as raised:
            estimate_cost(
                counted,
                2020,
                "1",
                table=table(),
                label="patio",
                material=material,
                materials="strict",
            )
        assert raised.value.unit == "SF"
    # A material with no row is refused before the unit is looked at: the row is not priced
    # for the material however it is measured.
    with pytest.raises(MaterialNotPriced):
        estimate_cost(
            counted, 2020, "1", table=table(), label="patio", material="wood", materials="strict"
        )


def test_the_year_location_and_markup_apply_to_the_material_row() -> None:
    from basis.domain.costs import Markup

    cost = estimate_cost(
        patio(),
        2018,
        "1.1",
        table=table(),
        label="patio",
        material="asphalt",
        materials="strict",
        markup=Markup(D("0.2"), "model overhead"),
    )
    # 1.25 x 1.2 x 0.9322 (2018: HCI 222.9 / 239.1) x 1.1 = 1.5381 -> 1.54
    assert (cost.unit_cost, cost.total) == (D("1.54"), D("308.00"))


# --------------------------------------------------------------------------- the trail


def index() -> CostIndex:
    return CostIndex(
        cost_year=2020, location_factor=D("1.000"), year_source=None, location_source=None
    )


def trail_of(material: str | None, materials: str = "strict") -> dict[str, Any]:
    takeoff = patio()
    cost = price(material, materials)
    trail = priced_trail(
        quantity_block(takeoff, {}),
        cost,
        index(),
        context=TrailContext(intake_version=1, property_class="residential_rental"),
    )
    assert check(trail) == []
    stored = json.loads(json.dumps(trail))
    sent = CostTrailOut.model_validate(stored).model_dump(mode="json", by_alias=True)
    # ``item`` is the member a ``same_item`` trail carries (EVAL_REPORT 119): null here.
    assert sent == {"override": None, "replaced": None, "item": None, **stored}
    return trail


def test_the_trail_names_the_row_what_it_is_for_and_how_it_was_chosen() -> None:
    base = trail_of("asphalt")["base"]
    assert (base["row"], base["unit_cost"], base["source"]) == (
        "patio@asphalt",
        "1.25",
        "synthetic 32-0002, p. 6",
    )
    assert (base["materials"], base["material"], base["material_match"]) == (
        ["asphalt"],
        "asphalt",
        "material",
    )
    assert base["assumption"] == "an invented asphalt surface"
    assumed = trail_of(None)["base"]
    assert (assumed["row"], assumed["materials"], assumed["material"]) == (
        "patio",
        ["concrete"],
        None,
    )
    assert (assumed["material_match"], assumed["assumption"]) == ("assumed", "4-inch concrete")
    other = trail_of("wood", "flag")["base"]
    assert (other["materials"], other["material"], other["material_match"]) == (
        ["concrete"],
        "wood",
        "other",
    )
    before = trail_of("wood", "label")["base"]
    assert (before["materials"], before["material"], before["material_match"]) == (
        ["concrete"],
        None,
        None,
    )


def test_a_trail_written_before_material_pricing_still_reads() -> None:
    """Regression: a stored trail has none of the three members; the API reads it with an
    empty list and nulls."""
    stored = json.loads(json.dumps(trail_of("asphalt")))
    for key in ("materials", "material", "material_match"):
        del stored["base"][key]
    base = CostTrailOut.model_validate(stored).model_dump(mode="json", by_alias=True)["base"]
    assert (base["materials"], base["material"], base["material_match"]) == ([], None, None)
