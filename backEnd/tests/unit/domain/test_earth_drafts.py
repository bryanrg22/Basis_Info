"""The outside rows drafted from the aerial 3D surface where there is no lidar (EVAL_REPORT 176,
``MEASURE_DRAFTS_EARTH``; :mod:`basis.domain.earth_drafts`).

* The lidar shell's drafts are byte for byte main's (their sha256 pinned from main's module on
  the synthetic gable shell, under three sets of settings): the new ``method`` and ``settings``
  arguments change nothing when they are not passed.
* A surface read drafts the roof, the siding and the gutters, each saying it came from the
  aerial surface (``drawn_by``, the formula, the measurement, the source line, the capture), with
  the setting on its record; a flat roof's gutters and a building it could not read wait with
  the reason.
* The row planner: the setting off, or a lidar shell present, plans exactly as before; only a
  study with no shell and a surface gets the surface's drafts.
* ``measure_source`` names the aerial surface, pending, verified or replaced.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any

import pytest

from basis.activities import draft_inputs
from basis.activities.process_assets import TakeoffPlan
from basis.domain import earth_drafts as ed
from basis.domain import measure_drafts as md
from basis.domain import unmeasured
from basis.errors.codes import E
from basis.geo import earth_surface as es
from basis.geo import shell

from ..activities.test_missing_inputs import house, room, settings
from ..geo.test_earth_surface import house as surface_house
from ..geo.test_shell import cloud, derive

MISSING = {"roof": "roof_area", "siding": "siding_area", "gutter": "gutter_length"}
LIDAR_SHELL = shell.as_record(derive(cloud(), overhang_m=0.5))


def _digest(drafts: dict[str, md.Draft], skipped: dict[str, str]) -> str:
    out = {
        k: {
            "q": str(d.quantity),
            "unit": d.unit,
            "formula": d.formula,
            "inputs": d.inputs,
            "assumptions": d.assumptions,
            "record": d.record,
            "measurement": d.measurement,
            "factor": str(d.factor),
            "flags": d.flags,
        }
        for k, d in drafts.items()
    }
    return hashlib.sha256(
        json.dumps([out, skipped], sort_keys=True, default=str).encode()
    ).hexdigest()


@pytest.mark.parametrize(
    ("kw", "digest"),
    [
        ({}, "1dd6c725a0c73662"),
        (
            {
                "cut_roof": "refuse",
                "size_check": "refuse",
                "wall_height": "reread",
                "shape_check": "flag",
            },
            "ab1dcd90a3a4d8d4",
        ),
        ({"wall_height": "reread"}, "5996307164fc4bf5"),
    ],
)
def test_the_lidar_drafts_are_mains_byte_for_byte(kw: dict[str, Any], digest: str) -> None:
    """The digests were computed with main's ``measure_drafts`` (origin/main 5cf7fcae) on the
    same shell; a change to the lidar's rows changes them."""
    source = md.ShellSource("g1", "P", 2020, LIDAR_SHELL, None, None)
    drafts, skipped = md.exterior_drafts(source, {}, MISSING, **kw)
    assert set(drafts) == {"roof", "siding", "gutter"}
    assert _digest(drafts, skipped)[:16] == digest


def earth_source(kind: str = "gable", **kw: Any) -> ed.EarthSource:
    return ed.EarthSource(
        "c-176", "2026-12-16", es.derive(surface_house(kind, quantum=0.01, **kw)), None
    )


def test_a_surface_drafts_the_roof_siding_and_gutters_and_says_where_from() -> None:
    source = earth_source()
    drafts, skipped, in_force = ed.earth_drafts(source, {}, MISSING, mode="no_lidar")
    assert set(drafts) == {"roof", "siding", "gutter"} and skipped == {}
    assert in_force == {
        "MEASURE_DRAFTS_CUT_ROOF": "refuse",
        "MEASURE_DRAFTS_SIZE_CHECK": "off",
        "MEASURE_DRAFTS_WALL_HEIGHT": "eave",
        "MEASURE_DRAFTS_EARTH": "no_lidar",
    }
    for label, d in drafts.items():
        assert d.record["drawn_by"] == ed.DRAWN_BY == d.inputs["drawn_by"]
        assert d.measurement is not None and d.measurement["drawn_by"] == ed.DRAWN_BY
        assert d.record["source"] == "aerial 3D surface (2026-12-16), property capture c-176"
        assert d.record["settings"]["MEASURE_DRAFTS_EARTH"] == "no_lidar"
        assert d.inputs["capture_id"] == "c-176" and "gather_id" not in d.inputs
        assert "from the aerial 3D surface" in d.formula and "lidar" not in d.formula
        assert all("lidar" not in a for a in d.assumptions)
        assert d.record["error_source"].startswith("EVAL_REPORT 181")
        assert d.record["expected_error_pct"] == format(ed.EARTH_ERROR_PCT[label][0], "f")
        assert d.record["replaces"] == {"missing_input": MISSING[label]}
        assert d.inputs["quantity_source"] == md.QUANTITY_SOURCE
    shell_ = source.shell
    assert shell_.roof_area_m2 is not None and shell_.roof_plan_m2 is not None
    assert drafts["roof"].quantity == pytest.approx(
        Decimal(str(shell_.roof_area_m2)) * md.SF_PER_M2, rel=Decimal("0.01")
    )
    assert shell_.gutter_m is not None
    assert drafts["gutter"].quantity == pytest.approx(
        Decimal(str(shell_.gutter_m)) * md.FT_PER_M, rel=Decimal("0.01")
    )
    assert shell_.perimeter_m is not None and shell_.eave_m is not None
    face = Decimal(str(shell_.perimeter_m * shell_.eave_m)) * md.SF_PER_M2
    assert drafts["siding"].quantity == pytest.approx(
        face * (1 - md.WALL_OPENINGS_SHARE), rel=Decimal("0.02")
    )


def test_a_flat_roofs_gutters_wait_with_the_reason() -> None:
    drafts, skipped, _ = ed.earth_drafts(
        earth_source("flat", pitch=0.0, eave=4.0), {}, MISSING, mode="no_lidar"
    )
    assert set(drafts) == {"roof", "siding"}
    assert set(skipped) == {"gutter"} and "no eave edge" in skipped["gutter"]


def test_a_building_the_surface_could_not_read_drafts_nothing() -> None:
    refused = ed.EarthSource("c-1", None, es.derive({"readings": []}), None)
    assert refused.shell.code == E.AERIAL_SURFACE_UNREAD
    drafts, skipped, _ = ed.earth_drafts(refused, {}, MISSING, mode="no_lidar")
    assert drafts == {}
    assert set(skipped) == {"roof", "siding", "gutter"}
    assert all(E.AERIAL_SURFACE_UNREAD in why for why in skipped.values())


def test_a_roof_no_shape_fits_drafts_no_roof_no_siding_no_gutter() -> None:
    import random

    grid = surface_house("flat", pitch=0.0, eave=4.0, quantum=0.01)
    rng = random.Random(3)
    grid["readings"] = [
        [i, j, h + rng.choice([0.0, 3.0, 6.0]) if h > 101 else h] for i, j, h in grid["readings"]
    ]
    source = ed.EarthSource("c-2", None, es.derive(grid), None)
    drafts, skipped, _ = ed.earth_drafts(source, {}, MISSING, mode="no_shell")
    assert drafts == {}
    assert E.AERIAL_ROOF_UNFIT in skipped["roof"]
    assert "no main eave height" in skipped["siding"]


@pytest.mark.parametrize(
    ("mode", "cause", "allowed"),
    [
        ("off", "no_lidar", False),
        ("off", "no_shell", False),
        ("no_lidar", "no_lidar", True),
        ("no_lidar", "no_shell", False),
        ("no_shell", "no_lidar", True),
        ("no_shell", "no_shell", True),
        ("no_shell", None, False),  # a shell, or a cause the surface does not stand in for
        ("no_lidar", None, False),
    ],
)
def test_which_causes_the_setting_stands_in_for(
    mode: str, cause: str | None, allowed: bool
) -> None:
    assert draft_inputs.earth_allowed(mode, cause) is allowed


def _plan(earth_mode: str, *, shell_: md.ShellSource | None, earth: ed.EarthSource | None) -> Any:
    return TakeoffPlan.build(
        settings(measure_drafts_exterior=True, measure_drafts_earth=earth_mode),
        house(),
        [room("kitchen")],
        exterior_on=True,
        exterior=shell_,
        exterior_reason="the newest public records gather found no lidar at this address "
        "(BASIS-GEO-006)",
        exterior_code="BASIS-GEO-006",
        earth=earth,
    )


def _plan_digest(plan: Any) -> str:
    return _digest(plan.drafts, plan.drafts_not_used) + json.dumps(
        [plan.draft_settings, plan.drafts_not_used_code, sorted(plan.property_missing.items())],
        default=str,
    )


def test_the_planner_with_the_setting_off_plans_as_before_even_with_a_surface() -> None:
    before = _plan("off", shell_=None, earth=None)
    with_surface = _plan("off", shell_=None, earth=earth_source())
    assert _plan_digest(with_surface) == _plan_digest(before)
    assert before.drafts == {}


def test_a_lidar_shell_always_wins() -> None:
    lidar = md.ShellSource("g1", "P", 2020, LIDAR_SHELL, None, None)
    off = _plan("off", shell_=lidar, earth=None)
    on = _plan("no_shell", shell_=lidar, earth=earth_source())
    assert _plan_digest(on) == _plan_digest(off)
    assert all(d.record["drawn_by"] == md.SHELL_DRAWN_BY for d in on.drafts.values())


def test_no_shell_and_a_surface_gives_the_surfaces_drafts() -> None:
    plan = _plan("no_lidar", shell_=None, earth=earth_source())
    assert set(plan.drafts) == {"roof", "siding", "gutter"}
    assert all(d.record["drawn_by"] == ed.DRAWN_BY for d in plan.drafts.values())
    assert plan.draft_settings["MEASURE_DRAFTS_EARTH"] == "no_lidar"
    assert not set(plan.drafts) & set(plan.property_missing)


def test_a_row_the_surface_did_not_draft_says_both_reasons() -> None:
    plan = _plan("no_lidar", shell_=None, earth=earth_source("flat", pitch=0.0, eave=4.0))
    assert set(plan.drafts) == {"roof", "siding"}
    why = plan.drafts_not_used["gutter"]
    assert why.startswith("the newest public records gather found no lidar at this address")
    assert "; the aerial 3D surface: no eave edge" in why
    assert plan.drafts_not_used_code == "BASIS-GEO-006"
    assert plan.property_missing["gutter"] == "gutter_length"


def test_measure_source_names_the_aerial_surface() -> None:
    record = {"drawn_by": ed.DRAWN_BY, "verified": False}
    pending = {md.DRAFT: record, "quantity_source": md.QUANTITY_SOURCE}
    assert unmeasured.source_of(pending) == (
        "earth_draft",
        "drafted by Basis from the aerial 3D surface, not verified",
    )
    verified = {md.DRAFT: {**record, "verified": True}, "quantity_source": "engineer"}
    assert unmeasured.source_of(verified) == (
        "earth_draft",
        "drafted by Basis from the aerial 3D surface, verified by the engineer",
    )
    replaced = {md.DRAFT: record, "quantity_source": "engineer"}
    assert unmeasured.source_of(replaced) == (
        "engineer",
        "entered by the engineer in place of Basis's aerial surface draft",
    )
    # The lidar's words are unchanged.
    lidar = {md.DRAFT: {"drawn_by": md.SHELL_DRAWN_BY}, "quantity_source": md.QUANTITY_SOURCE}
    assert unmeasured.source_of(lidar) == (
        "lidar_draft",
        "drafted by Basis from the lidar, not verified",
    )


def test_measure_sources_counts_the_surfaces_rows_apart() -> None:
    from basis.db.repositories.measure_sources import exterior_rows

    rows = exterior_rows(
        [
            {md.DRAFT: {"drawn_by": md.SHELL_DRAWN_BY, "verified": False}},
            {md.DRAFT: {"drawn_by": ed.DRAWN_BY, "verified": False}},
            {md.DRAFT: {"drawn_by": ed.DRAWN_BY, "verified": True}},
            {"draft_not_used": "no lidar"},
        ]
    )
    assert (rows.rows, rows.from_lidar_draft, rows.from_earth_draft, rows.not_drafted) == (
        4,
        1,
        2,
        1,
    )


def test_a_building_kept_to_the_footprint_says_so_in_the_surfaces_words() -> None:
    """Section 176.5: a crown joined to the roof, left out by the footprint on record. Every
    drafted row says the aerial surface first gave the larger roof, as a lidar row says the
    lidar did (EVAL_REPORT 154); the lidar's sentence is unchanged (its digests above)."""
    from ..geo.test_earth_surface import footprint_ring

    grid = surface_house("gable", quantum=0.01, extra=[(9.0, 0.0, 5.0, 2.0, 6.0)])
    grid["footprint"] = footprint_ring(grid, 0.0, 0.0, 7.0, 4.5)
    source = ed.EarthSource("c-176", "2026-12-16", es.derive(grid), None)
    drafts, skipped, _ = ed.earth_drafts(source, {}, MISSING, mode="no_lidar")
    assert set(drafts) == {"roof", "siding", "gutter"} and skipped == {}
    for d in drafts.values():
        said = d.inputs["kept_to_footprint"]
        assert said.startswith("the roof the aerial 3D surface first gave was ")
        assert "lidar" not in said and "within 2 m of that footprint" in said
    lidar_note = {"roof_before_m2": 300.0, "footprint_m2": 150.0, "margin_m": 2.0}
    assert md.kept_text({"kept_to_footprint": lidar_note}, None).startswith(  # type: ignore[union-attr]
        "the roof the lidar first gave was 2.00 times"
    )


def test_every_surface_row_says_when_its_imagery_was_taken() -> None:
    """EVAL_REPORT 178 on the surface's rows: the imagery date the capture's views show (and
    the footprint on record's, where dated) is written on every drafted row as on a lidar
    row, and nothing else changes; a source without dates gives rows as before."""
    from datetime import date

    from basis.geo import source_dates as sd

    shown = sd.earth_captured(
        "google-earth-web", [(date(2023, 5, 2), None), (date(2023, 5, 2), None)]
    )
    footprint = sd.structure_captured("us-usa-structures", "2019-08-14")
    plain = earth_source()
    dated = ed.EarthSource(
        plain.capture_id, plain.captured_on, plain.shell, None, (shown, footprint)
    )
    before, _, _ = ed.earth_drafts(plain, {}, MISSING, mode="no_lidar")
    drafts, skipped, _ = ed.earth_drafts(dated, {}, MISSING, mode="no_lidar")
    assert set(drafts) == {"roof", "siding", "gutter"} and skipped == {}
    for label, d in drafts.items():
        text = d.inputs["source_dates"]
        assert isinstance(text, str) and text.startswith("Google Earth imagery 2023-05-02")
        assert "footprint on record 2019-08-14" in text and "captured 4 years apart" in text.lower()
        assert [c["start"] for c in d.record["source_dates"]] == ["2023-05-02", "2019-08-14"]
        assert {k: v for k, v in d.inputs.items() if k != "source_dates"} == before[label].inputs
        assert "source_dates" not in before[label].inputs
        assert "source_dates" not in before[label].record
