"""The report says where a figure came from in words, not in the export's codes
(``basis.report.model``: ``plain_readings``, ``quantity_basis``, ``quantity_sources``,
``check_name``, ``plain_finding``; EVAL_REPORT 115).

Live run 8's signed report printed ``cost_approach.depreciation_physical (llm) /
cost_approach.total_cost_new (azure)`` as the source of the depreciation rate (a field path,
and the name of the service that read the field), ``square_foot_model``, ``28 default 150 sf``
for 28 counted lights, doors and windows, and ``land_hierarchy`` as a check's name.
"""

from __future__ import annotations

import json
import re

import pytest

from basis.report.model import (
    COUNTED,
    build_report,
    check_name,
    plain_finding,
    plain_readings,
    quantity_basis,
    quantity_sources,
)
from basis.report.render import view

from .support import export

# Nothing of these may reach the report: reader names, field paths, source and check codes.
INTERNAL = re.compile(
    r"\(llm\)|\(azure\)|azure|cost_approach\.|improvements\.|square_foot_model|default_150_sf"
    r"|gla_share|basement_share|appraisal_derived|structure_model|land_hierarchy"
    r"|land_flat_percentage|depreciation_uniform|flat_percentage|appraisal_site_value"
)


def fact(report, label: str):  # type: ignore[no-untyped-def]
    [found] = [m for m in report.methodology if m.label == label]
    return found


# ---------------------------------------------------------------- readings


@pytest.mark.parametrize(
    ("recorded", "words"),
    [
        (
            "cost_approach.depreciation_physical (llm) / cost_approach.total_cost_new (azure)",
            "the appraisal's physical depreciation / the appraisal's total cost new",
        ),
        (
            "cost_approach.total_cost_new (azure, page 3)",
            "the appraisal's total cost new (page 3)",
        ),
        (
            "improvements.effective_age_years (manual)",
            "the appraisal's effective age, entered by the engineer",
        ),
        # A field with no wording of its own reads by its name.
        ("cost_approach.garage_sqft (llm)", "the appraisal's garage sqft"),
        # Text that is not a reading is kept: a formula's own brackets, a plain source.
        ("15 / (15 + 55) years", "15 / (15 + 55) years"),
        ("appraisal", "appraisal"),
        ("", ""),
    ],
)
def test_a_reading_is_said_in_words_and_its_reader_is_never_named(
    recorded: str, words: str
) -> None:
    assert plain_readings(recorded) == words
    assert not INTERNAL.search(plain_readings(recorded))


def test_the_depreciation_source_in_the_report_names_no_field_and_no_reader() -> None:
    document = export()
    document["summary"]["basis"]["depreciation"]["source"] = (
        "cost_approach.depreciation_physical (llm) / cost_approach.total_cost_new (azure)"
    )
    report = build_report(document)
    assert fact(report, "Physical depreciation").source == (
        "the appraisal's physical depreciation / the appraisal's total cost new"
    )
    assert fact(report, "Building systems").source == "the cost source's square-foot model"


def test_an_unknown_building_source_is_shown_without_underscores_not_dropped() -> None:
    document = export()
    document["summary"]["basis"]["structure"]["building_rcn"]["source"] = "some_new_source"
    assert fact(build_report(document), "Building systems").source == "some new source"


# ---------------------------------------------------------------- quantities


@pytest.mark.parametrize(
    ("inputs", "words"),
    [
        # A counted row is a count whatever its room's area came from (28 rows in run 8).
        ({"method": "count", "room_area_source": "default_150_sf"}, COUNTED),
        ({"method": "count", "room_area_source": "gla_share"}, COUNTED),
        (
            {"method": "area", "room_area_source": "gla_share"},
            "from the room's share of the gross living area",
        ),
        (
            {"method": "perimeter", "room_area_source": "basement_share"},
            "from the room's share of the basement area",
        ),
        ({"method": "area", "room_area_source": "garage_area"}, "from the garage area"),
        # The row's own source comes first: the engineer's figure on a row in any room.
        (
            {"method": "area", "quantity_source": "engineer", "room_area_source": "default_150_sf"},
            "measured, entered or verified by the engineer",
        ),
        (
            {"method": "area", "quantity_source": "draft", "room_area_source": "room_photos_draft"},
            "drafted by Basis from the photographs and public records",
        ),
        (
            {"method": "area", "quantity_source": "appraisal_derived"},
            "from the appraisal's dimensions",
        ),
        # The building model's rows, counted ones included.
        (
            {"method": "count", "quantity_source": "structure_model"},
            "from the cost source's building model",
        ),
        # A code this table does not know is shown, not hidden.
        ({"method": "area", "room_area_source": "new_source"}, "new source"),
        ({"method": "area", "quantity_source": "lidar_scan"}, "lidar scan"),
        ({}, "not recorded"),
    ],
)
def test_where_a_rows_quantity_came_from(inputs: dict[str, str], words: str) -> None:
    assert quantity_basis(inputs) == words


def test_the_quantities_line_counts_the_rows_most_first() -> None:
    assets = (
        [{"takeoff_inputs": {"method": "count", "room_area_source": "default_150_sf"}}] * 3
        + [{"takeoff_inputs": {"method": "area", "room_area_source": "gla_share"}}] * 2
        + [{"takeoff_inputs": {"method": "area", "quantity_source": "engineer"}}] * 2
        + [{"takeoff_inputs": {}}, {"takeoff_inputs": None}, {}]  # no takeoff: not counted
    )
    line = quantity_sources(assets, {"area_sources": {"default_150_sf": 3}})
    assert line == (
        "3 counted in the photographs; 2 from the room's share of the gross living area; "
        "2 measured, entered or verified by the engineer"
    )
    assert not INTERNAL.search(line)


def test_an_export_without_takeoff_inputs_uses_the_summarys_counts_in_words() -> None:
    summary = {"area_sources": {"gla_share": 3, "appraisal_derived": 1, "odd_code": 2}}
    assert quantity_sources([{"id": "a1"}], summary) == (
        "3 from the room's share of the gross living area; 2 odd code; "
        "1 from the appraisal's dimensions"
    )
    assert quantity_sources([], {}) == ""


def test_the_reports_quantities_line_comes_from_the_rows() -> None:
    document = export()
    for n, asset in enumerate(document["assets"]):
        asset["takeoff_inputs"] = (
            {"method": "count", "room_area_source": "default_150_sf"}
            if n % 2
            else {"method": "area", "room_area_source": "gla_share"}
        )
    quantities = fact(build_report(document), "Quantities")
    total = sum(int(part.split()[0]) for part in quantities.value.split("; "))
    assert total == len(document["assets"])
    assert COUNTED in quantities.value and not INTERNAL.search(quantities.value)
    assert quantities.source == "the schedule's rows"


# ---------------------------------------------------------------- open review items


def test_a_check_is_named_in_words_and_an_unknown_one_by_its_code() -> None:
    assert check_name("land_hierarchy") == "Land value: source used"
    assert check_name("depreciation_uniform") == "Physical depreciation: one rate"
    assert check_name("a_new_check") == "A new check"


def test_every_check_the_domain_writes_has_a_name() -> None:
    # The codes in basis/domain/basis.py and structure.py: a new one needs its words here.
    from pathlib import Path

    import basis.domain.basis as basis_module
    import basis.domain.structure as structure_module
    from basis.report.model import _CHECK_NAMES

    codes: set[str] = set()
    for module in (basis_module, structure_module):
        source = Path(module.__file__ or "").read_text(encoding="utf-8")
        codes |= set(re.findall(r'(?:_check|Check)\(\s*"([a-z_]+)"', source))
    assert codes and codes <= set(_CHECK_NAMES), sorted(codes - set(_CHECK_NAMES))


def test_a_finding_names_the_land_method_not_its_code() -> None:
    message = (
        "appraisal_site_value is available and preferred over flat_percentage "
        "(ATG p.37, p.64); record why it was not used"
    )
    assert plain_finding(message) == (
        "the appraisal's site value is available and preferred over a flat percentage "
        "(ATG p.37, p.64); record why it was not used"
    )
    assert plain_finding("land_appraisal is the best available source") == (
        "a land appraisal is the best available source"
    )
    assert plain_finding("a flat percentage has no date") == "a flat percentage has no date"


def test_the_rendered_reports_open_items_carry_names_and_no_codes() -> None:
    document = export()
    document["summary"]["basis"]["worksheet"]["checks"] = [
        {
            "code": "land_hierarchy",
            "severity": "warning",
            "message": "appraisal_site_value is available and preferred over flat_percentage",
        },
        {"code": "land_share_of_price", "severity": "ok", "message": "fine"},
    ]
    document["summary"]["basis"]["depreciation"]["source"] = (
        "cost_approach.depreciation_physical (llm) / cost_approach.total_cost_new (azure)"
    )
    report = build_report(document)
    [flag] = report.flags  # an ok check is not an open item
    assert (flag.code, flag.name) == ("land_hierarchy", "Land value: source used")
    data = view(report, ())
    assert data["flags"] == [
        {
            "severity": "warning",
            "code": "land_hierarchy",
            "name": "Land value: source used",
            "message": (
                "the appraisal's site value is available and preferred over a flat percentage"
            ),
        }
    ]
    # The whole of what the template is given, less the flag's own code (kept for the record,
    # not printed): no reader, field path or source code anywhere.
    for item in data["flags"]:
        item.pop("code")
    found = INTERNAL.findall(json.dumps(data, default=str))
    assert not found, found


def test_an_acquisition_costs_authority_carries_no_instruction_to_the_engineer() -> None:
    from basis.domain.basis import CAPITALIZED, NOT_CAPITALIZED

    # No authority the worksheet writes ends with words meant for the person filling it in.
    for table in (CAPITALIZED, NOT_CAPITALIZED):
        assert all("describe it" not in text for text in table.values())
    # A worksheet recorded earlier still has them; the report leaves them out.
    document = export()
    document["summary"]["basis"]["worksheet"]["acquisition_costs"] = [
        {
            "category": "other_facilitative",
            "description": "closing costs per the worksheet",
            "amount": "0.00",
            "authority": "Reg. 1.263(a)-2(f)(1): an amount paid to facilitate the acquisition "
            "(describe it)",
        }
    ]
    report = build_report(document)
    [line] = [b for b in report.basis_lines if b.label.startswith("Acquisition cost")]
    assert line.source == "Reg. 1.263(a)-2(f)(1): an amount paid to facilitate the acquisition"
