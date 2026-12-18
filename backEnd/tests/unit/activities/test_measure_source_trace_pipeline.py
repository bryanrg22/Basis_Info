"""What ``process_assets`` records about where an outside quantity came from (EVAL_REPORT 161),
on the measured house of ``test_measure_drafts_pipeline`` (Postgres):

* a study whose newest gather found no lidar keeps today's rows with that reason and its code
  (``draft_not_used_code`` ``BASIS-GEO-010``), even with an older gather's shell in the table:
  the defect section 161 fixed, through the whole activity;
* every row a shell drafted names the three draft settings in force, on its inputs and on its
  record, with the deployment's defaults and with each turned the other way; the record's copy
  is still there after the engineer verifies the draft;
* a row a stored shell refused names them too (the rules ran), with the catalogue's
  ``BASIS-MEASURE-004``; a row with no shell to read names none (no rule ran);
* with ``MEASURE_DRAFTS_EXTERIOR`` set to false no row carries any of it.
"""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from lifecycletest_support import SeededStudy

from basis.activities import Deps
from basis.activities.process_assets import ProcessAssets
from basis.db.models import GeoGather
from basis.db.session import session_scope
from basis.domain import measure_drafts as md
from basis.domain import traced
from basis.errors.codes import E
from basis.geo import trace

from ..geo.test_parcels_and_lidar import LAT, LON
from .conftest import Env
from .test_measure_drafts_pipeline import (
    SHELL,
    D,
    add_exterior,
    exterior_revision_two,
    rows_by_label,
    seed_shell,
    settings_for,
    verified,
)
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration

NAMES = tuple(md.draft_settings("draft", "off", "eave"))
LABELS = ("roof", "siding", "gutter")


async def add_gather(
    deps: Deps, seeded: SeededStudy, *, sources: list[dict[str, Any]], lidar: Any
) -> uuid.UUID:
    """A gather of the same pin that finished an hour after ``seed_shell``'s."""
    gather_id = uuid.uuid4()
    async with session_scope(deps.sessionmaker) as session:
        session.add(
            GeoGather(
                id=gather_id,
                study_id=seeded.study_id,
                status="succeeded",
                pin_version=1,
                lat=LAT,
                lon=LON,
                sources=sources,
                lidar=lidar,
                finished_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    return gather_id


def lidar_outcome(status: str, code: str) -> list[dict[str, Any]]:
    return [{"source": trace.FEDERAL_LIDAR_SOURCE, "kind": "lidar", "status": status, "code": code}]


@pytest.mark.regression
@pytest.mark.parametrize(
    ("status", "code", "reason"),
    [
        (
            "none",
            E.GEO_NO_LIDAR,
            "the newest public records gather found no lidar at this address (BASIS-GEO-010)",
        ),
        (
            "failed",
            E.GEO_LIDAR_UNREADABLE,
            "the lidar could not be read at the newest public records gather "
            f"({E.GEO_LIDAR_UNREADABLE})",
        ),
    ],
)
async def test_a_newer_gather_without_lidar_keeps_todays_rows_and_says_why_with_its_code(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, status: str, code: str, reason: str
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed)  # an older gather's shell: drafted from until section 161
    await add_gather(deps, analyzed, sources=lidar_outcome(status, code), lidar=None)
    on = settings_for(deps, measure_drafts_exterior=True)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    assert rows["roof"][0][1].quantity == D("2018.36")  # today's formula
    for label in LABELS:
        inputs = rows[label][0][1].inputs
        assert inputs["draft_not_used"] == reason
        assert inputs["draft_not_used_code"] == code
        assert md.DRAFT not in inputs and traced.MEASUREMENT not in inputs
        assert inputs["quantity_source"] != "draft"
        # no shell was read, so no draft rule ran: none is named
        assert not set(NAMES) & set(inputs)


@pytest.mark.parametrize(
    "over",
    [
        {},  # the deployment's defaults: refuse, refuse, reread
        {
            "measure_drafts_cut_roof": "draft",
            "measure_drafts_size_check": "off",
            "measure_drafts_wall_height": "eave",
        },
    ],
)
async def test_every_drafted_row_names_the_draft_settings_in_force(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, over: dict[str, str]
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed)
    on = settings_for(deps, measure_drafts_exterior=True, **over)
    expected = md.draft_settings(
        on.settings.measure_drafts_cut_roof,
        on.settings.measure_drafts_size_check,
        on.settings.measure_drafts_wall_height,
        on.settings.measure_drafts_shape_check,
    )
    # The shape check is named on the row while it is on: flag by default (EVAL_REPORT 194).
    assert expected == {
        **(
            dict(zip(NAMES, ("draft", "off", "eave"), strict=True))
            if over
            else dict(zip(NAMES, ("refuse", "refuse", "reread"), strict=True))
        ),
        "MEASURE_DRAFTS_SHAPE_CHECK": "flag",
    }
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    for label in LABELS:
        inputs = rows[label][0][1].inputs
        assert inputs["quantity_source"] == "draft"
        assert {name: inputs[name] for name in expected} == expected
        assert inputs[md.DRAFT][md.SETTINGS] == expected
    # The quantities are the shell's, as before the names were written.
    drafts, _ = md.exterior_drafts(
        md.ShellSource("g", "IA_Test_2020", 2020, SHELL),
        {},
        {},
        cut_roof=on.settings.measure_drafts_cut_roof,
        size_check=on.settings.measure_drafts_size_check,
        wall_height=on.settings.measure_drafts_wall_height,
    )
    assert {k: rows[k][0][1].quantity for k in LABELS} == {k: drafts[k].quantity for k in LABELS}


async def test_a_row_the_stored_shell_refused_names_the_settings_and_the_catalogues_code(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    record = copy.deepcopy(SHELL)
    del record["roof_outline"]  # a shell stored before the outline was kept: no roof drafted
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, record=record)
    on = settings_for(deps, measure_drafts_exterior=True)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    roof = rows["roof"][0][1].inputs
    assert roof["draft_not_used"] == "no roof outline stored with the shell"
    assert roof["draft_not_used_code"] == E.MEASURE_EXTERIOR_NOT_DRAFTED
    expected = dict(zip(NAMES, ("refuse", "refuse", "reread"), strict=True))
    assert {name: roof[name] for name in NAMES} == expected
    assert rows["siding"][0][1].inputs["quantity_source"] == "draft"


async def test_the_settings_stay_on_the_record_after_the_engineer_verifies(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    roof_t, _, _ = await exterior_revision_two(deps, analyzed, activity_env, verified)
    assert roof_t.inputs["quantity_source"] == "engineer"
    record = roof_t.inputs[md.DRAFT]
    assert record["verified"] is True
    assert record[md.SETTINGS] == {
        **dict(zip(NAMES, ("refuse", "refuse", "reread"), strict=True)),
        "MEASURE_DRAFTS_SHAPE_CHECK": "flag",  # on by default since EVAL_REPORT 194
    }


async def test_with_the_exterior_drafts_off_no_row_carries_any_of_it(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed)
    await add_gather(deps, analyzed, sources=lidar_outcome("none", E.GEO_NO_LIDAR), lidar=None)
    # Set to false: left unset, a study with a gather is drafted (EVAL_REPORT 162).
    off = settings_for(deps, measure_drafts_exterior=False)
    await activity_env.run(ProcessAssets(off).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    assert rows["roof"][0][1].quantity == D("2018.36")  # main's value
    for found in rows.values():
        for _, takeoff in found:
            assert not {*NAMES, "draft_not_used", "draft_not_used_code", md.DRAFT} & set(
                takeoff.inputs
            )
