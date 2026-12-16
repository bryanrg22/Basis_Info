"""The three draft settings on every row a shell drafted (EVAL_REPORT 161;
``basis.domain.measure_drafts.draft_settings``).

Before section 161 a row said what a rule found only when the rule was on (``size_check``,
``wall_height``) and never said ``MEASURE_DRAFTS_CUT_ROOF``: a row drafted with a rule off read
the same as one the rule let through. Now each drafted row names the three settings, on its
inputs and on its record, whatever their values; the record's copy stays when the engineer
verifies or replaces the draft. The quantities are what they were."""

from __future__ import annotations

import itertools
from decimal import Decimal
from typing import Any

import pytest

from basis.config import Settings
from basis.domain import measure_drafts as md

from .recorded_settings import DRAFT_SETTINGS, inputs_without_settings, record_without_settings
from .test_structures_and_size_check import footprint
from .test_wall_height_rereads import house_record

NAMES = ("MEASURE_DRAFTS_CUT_ROOF", "MEASURE_DRAFTS_SIZE_CHECK", "MEASURE_DRAFTS_WALL_HEIGHT")
EVERY = list(itertools.product(("draft", "refuse"), ("off", "refuse"), ("eave", "reread")))


def drafts(**kw: Any) -> tuple[dict[str, md.Draft], dict[str, str]]:
    source = md.ShellSource("g-1", "IA_Test_2020", 2020, house_record([3.0] * 9), footprint(170.0))
    return md.exterior_drafts(source, {}, {}, **kw)


def test_the_names_are_the_settings_own() -> None:
    assert DRAFT_SETTINGS == NAMES
    assert all(name.lower() in Settings.model_fields for name in NAMES)
    assert md.draft_settings("refuse", "off", "reread") == dict(
        zip(NAMES, ("refuse", "off", "reread"), strict=True)
    )


@pytest.mark.parametrize(("cut_roof", "size_check", "wall_height"), EVERY)
def test_every_drafted_row_names_the_three_settings_whatever_their_values(
    cut_roof: str, size_check: str, wall_height: str
) -> None:
    got, skipped = drafts(cut_roof=cut_roof, size_check=size_check, wall_height=wall_height)
    assert skipped == {} and set(got) == {"siding", "roof", "gutter"}
    expected = dict(zip(NAMES, (cut_roof, size_check, wall_height), strict=True))
    for draft in got.values():
        assert {name: draft.inputs[name] for name in NAMES} == expected
        assert draft.record[md.SETTINGS] == expected
        # the takeoff written from the draft carries them too
        assert {name: draft.takeoff("area").inputs[name] for name in NAMES} == expected


def test_the_defaults_are_named_too_and_change_nothing_else() -> None:
    """The call with no settings is the call with the old defaults, and says so."""
    plain, _ = drafts()
    named, _ = drafts(cut_roof="draft", size_check="off", wall_height="eave")
    for label, draft in plain.items():
        assert draft.inputs == named[label].inputs and draft.record == named[label].record
        assert draft.record[md.SETTINGS] == md.draft_settings("draft", "off", "eave")
        # what a row held before section 161, to the key
        assert set(inputs_without_settings(draft.inputs)) == {
            "component",
            "room_area_sf",
            "quantity_source",
            "drawn_by",
            "shape_quantity",
            "draft_factor",
            "draft_expected_error_pct",
            "gather_id",
        }
        assert set(record_without_settings(draft.record)) >= {
            "drawn_by",
            "verified",
            "quantity",
            "unit",
            "expected_error_pct",
            "error_source",
            "source",
            "replaces",
        }


def test_the_settings_stay_on_the_record_when_the_engineer_acts() -> None:
    got, _ = drafts(cut_roof="refuse", size_check="refuse", wall_height="reread")
    record = md.priced(got["roof"].record, None, Decimal("250"))
    expected = md.draft_settings("refuse", "refuse", "reread")
    for after in (
        md.resolved(record, verified=True, by="engineer", quantity="1 SF"),
        md.resolved(record, verified=False, by="engineer", quantity="1 SF"),
    ):
        assert after[md.SETTINGS] == expected


def test_the_buildings_walls_are_the_siding_drafts_under_the_same_settings() -> None:
    """``building_walls`` reads the draft's shape, not its inputs: unchanged by the names."""
    source = md.ShellSource("g-1", "IA_Test_2020", 2020, house_record([3.0] * 9), footprint(170.0))
    for cut_roof, size_check, wall_height in EVERY:
        kw: dict[str, Any] = dict(cut_roof=cut_roof, size_check=size_check, wall_height=wall_height)
        walls = md.building_walls(source, **kw)
        siding = md.exterior_drafts(source, {}, {}, **kw)[0]["siding"]
        assert isinstance(walls, md.BuildingWalls) and siding.shape is not None
        assert walls.walls_ft == siding.shape.length_ft
