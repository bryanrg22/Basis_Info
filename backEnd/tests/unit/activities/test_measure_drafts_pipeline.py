"""``process_assets`` with AI-drafted measurements (EVAL_REPORT 110).

The measured house of ``test_process_assets`` (GLA 2,400 SF, two stories, a 440 SF garage), its
exterior rows (two roof rows, siding, gutter) and its kitchen and bathroom, with a confirmed pin
and a gather that stored the synthetic gable house's shell (``tests/unit/geo/test_shell.py``):

* **off** (the default): the rows are byte for byte today's (the values main writes, pinned in
  ``test_process_assets``) even with a shell and room drafts available;
* **exterior on**: the roof, siding and gutter rows are the shell's drafts (the measurement
  record, its factor, its review flag, its exposure); the footprint-based rows are untouched;
  an unconfirmed pin, a pin moved since the gather and no shell each leave today's row with the
  reason;
* **interior on**: a kitchen's draft sizes its floor, wall, countertop and cabinet rows (the
  cabinet run no longer an ``input:cabinet_run`` blocker), a room whose photos changed and a
  failed draft keep today's rows, and a later revision carries the drafts it priced on;
* **pricing rule (a)**: a pending draft above the threshold is the result's
  ``measure:draft_unverified`` blocker and the allocation is withheld; verifying it (the stored
  measurement sent back ``verified: true``) clears it at the same quantity; an engineer's edit
  replaces it, keeping the draft as the measurement's ``original`` and on the draft record; a
  typed quantity replaces it too.
"""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from fixtures import fixture_path
from lifecycletest_support import SeededStudy, make_deps
from sqlalchemy import delete, select

from basis.activities import Deps
from basis.activities.process_assets import ProcessAssets
from basis.db.models import (
    Asset,
    Citation,
    ClientError,
    Component,
    CostEstimate,
    GeoGather,
    PropertyPin,
    Room,
    Takeoff,
)
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain import measure_drafts as md
from basis.domain import traced
from basis.errors.codes import E
from basis.evidence.result import compute_result, load_schedule
from basis.geo import shell
from basis.workflow.contracts import CorrectionInput, RoomDraftOut

from ..geo.test_parcels_and_lidar import LAT, LON
from ..geo.test_shell import cloud, derive
from .conftest import Env
from .test_process_assets import (
    MEASURED_FIELDS,
    process,
    seed_extraction,
    start_revision_two,
)
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration

D = Decimal
SHELL = shell.as_record(derive(cloud(), overhang_m=0.5))
KITCHEN_ANSWER = {
    "floor_area_sf": 180.0,
    "length_ft": 15.0,
    "width_ft": 12.0,
    "ceiling_height_ft": 8.0,
    "perimeter_ft": 54.0,
    "wall_area_sf": 432.0,
    "countertop_sf": 28.0,
    "cabinet_lf": 16.0,
}


def settings_for(deps: Deps, **update: Any) -> Deps:
    """The synthetic cost table, and the formulas from the appraisal on for the rows no draft
    sizes (``MEASURE_FORMULA_FALLBACK``, EVAL_REPORT 169): the tests that use this are about the
    drafts, the row order and the site items, written when "today's row" was the formula; with
    the default (off) such a row waits for the engineer, which
    ``test_no_formula_fallback_pipeline.py`` tests by passing ``measure_formula_fallback``."""
    settings = deps.settings.model_copy(
        update={
            "cost_table_path": str(fixture_path("cost_table.json")),
            "cost_year": 2026,
            "measure_formula_fallback": True,
            **update,
        }
    )
    return make_deps(deps.sessionmaker, deps.storage, settings)


async def add_exterior(deps: Deps, seeded: SeededStudy) -> None:
    async with session_scope(deps.sessionmaker) as session:
        repo = RoomRepository(session)
        exterior, _ = await repo.get_or_create(
            study_id=seeded.study_id, revision=1, name="Front", room_type="exterior", source="stub"
        )
        for label in ("roof", "roof", "siding", "gutter"):
            await repo.add_component(
                study_id=seeded.study_id,
                revision=1,
                document_id=None,
                room_id=exterior.id,
                label=label,
                material=None,
                attachment=None,
                confidence=0.9,
                raw={"source": "vision", "count": 1},
            )


async def add_kitchen_rows(deps: Deps, seeded: SeededStudy) -> Room:
    """A countertop, a cabinet run and a wall finish in the kitchen (priced by the synthetic
    table except the cabinet run), beside the stub's cabinetry and flooring."""
    async with session_scope(deps.sessionmaker) as session:
        room = (
            await session.scalars(
                select(Room).where(Room.study_id == seeded.study_id, Room.name == "Kitchen")
            )
        ).one()
        repo = RoomRepository(session)
        for label in ("countertop", "cabinet", "wall_finish"):
            await repo.add_component(
                study_id=seeded.study_id,
                revision=1,
                document_id=None,
                room_id=room.id,
                label=label,
                material=None,
                attachment=None,
                confidence=0.9,
                raw={"source": "vision", "count": 1},
            )
        return room


async def seed_shell(
    deps: Deps,
    seeded: SeededStudy,
    *,
    confirmed: bool = True,
    moved: bool = False,
    record: dict[str, Any] | None = None,
    structure: dict[str, Any] | None = None,
    lidar: dict[str, Any] | None = None,
) -> uuid.UUID:
    gather_id = uuid.uuid4()
    async with session_scope(deps.sessionmaker) as session:
        session.add(
            PropertyPin(
                study_id=seeded.study_id,
                lat=LAT + (0.001 if moved else 0.0),
                lon=LON,
                source="engineer",
                confirmed=confirmed,
                version=1,
            )
        )
        session.add(
            GeoGather(
                id=gather_id,
                study_id=seeded.study_id,
                status="succeeded",
                pin_version=1,
                lat=LAT,
                lon=LON,
                lidar=(lidar or {"project": "IA_Test_2020", "year": 2020})
                | ({} if record == {} else {"shell": record or SHELL})
                | ({} if structure is None else {"structure": structure}),
                finished_at=datetime.now(UTC),
            )
        )
    return gather_id


async def rows_by_label(
    deps: Deps, study_id: uuid.UUID, revision: int
) -> dict[str, list[tuple[Asset, Takeoff]]]:
    out: dict[str, list[tuple[Asset, Takeoff]]] = {}
    async with session_scope(deps.sessionmaker) as session:
        result = await session.execute(
            select(Component.label, Asset, Takeoff)
            .join(Asset, Asset.component_id == Component.id)
            .join(Takeoff, Takeoff.asset_id == Asset.id)
            .where(Asset.study_id == study_id, Asset.revision == revision)
        )
        for label, asset, takeoff in result.tuples():
            out.setdefault(label, []).append((asset, takeoff))
    for rows in out.values():
        rows.sort(key=lambda r: -r[1].quantity)
    return out


async def snapshot(deps: Deps, study_id: uuid.UUID, revision: int) -> list[tuple[Any, ...]]:
    """Every row's quantity, unit, formula, inputs, review reason and price, by label."""
    out = []
    for label, rows in sorted((await rows_by_label(deps, study_id, revision)).items()):
        for asset, takeoff in rows:
            # A second row of a quantity names the first by its asset id, new on each run.
            inputs = {k: v for k, v in takeoff.inputs.items() if k != "measured_with_asset"}
            formula = "once" if takeoff.formula.startswith("measured once") else takeoff.formula
            out.append(
                (label, takeoff.quantity, takeoff.unit, formula, inputs, asset.review_reason)
            )
    return sorted(out, key=repr)


# --------------------------------------------------------------------------- off: today's path


async def test_off_every_row_is_todays_even_with_a_shell_and_room_drafts(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    """The regression line: the roof is main's 2,018.36 SF (test_process_assets), and the run
    with a stored shell and room drafts given writes exactly what a run without either writes."""
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    kitchen = await add_kitchen_rows(deps, analyzed)
    plain = settings_for(deps)
    await activity_env.run(ProcessAssets(plain).run, process(analyzed))
    before = await snapshot(deps, analyzed.study_id, 1)
    roofs = (await rows_by_label(deps, analyzed.study_id, 1))["roof"]
    assert [t.quantity for _, t in roofs] == [D("2018.36"), D("0.00")]  # main's value
    async with session_scope(deps.sessionmaker) as session:
        for table in (Citation, CostEstimate, Takeoff, Asset):
            await session.execute(delete(table))
    await seed_shell(deps, analyzed)
    given = process(analyzed, key="k-again").model_copy(
        update={"room_drafts": (kitchen_draft(kitchen, analyzed),)}
    )
    # Set to false for the run with the shell: left unset, a study with a gather is drafted
    # (EVAL_REPORT 162; the first run, unset and with no gather, is main's rows), and the room
    # drafts are on by default since EVAL_REPORT 194.
    off = settings_for(deps, measure_drafts_exterior=False, measure_drafts_interior=False)
    await activity_env.run(ProcessAssets(off).run, given)
    after = await snapshot(deps, analyzed.study_id, 1)
    assert after == before
    for row in after:
        assert not ({md.DRAFT, "draft_not_used", traced.MEASUREMENT} & set(row[4]))


def kitchen_draft(room: Room, seeded: SeededStudy, **over: Any) -> RoomDraftOut:
    return RoomDraftOut(
        room_id=str(room.id),
        room_type="kitchen",
        photos=tuple(str(p) for p in seeded.photo_ids[:2]),
        status="drafted",
        quantities=KITCHEN_ANSWER,
        model="claude-sonnet-5-5",
        prompt_version="measure_interior_reference/v1",
        confidence="medium",
        room_fully_seen=False,
        notes="measured against the door",
        **over,
    )


# --------------------------------------------------------------------------- exterior


async def test_exterior_on_the_shell_drafts_roof_siding_and_gutter(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    gather_id = await seed_shell(deps, analyzed)
    on = settings_for(deps, measure_drafts_exterior=True, measure_draft_verify_usd=1.0)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    expected, _ = md.exterior_drafts(
        md.ShellSource(str(gather_id), "IA_Test_2020", 2020, SHELL), {}, {}
    )

    (roof, roof_t), (second, second_t) = rows["roof"]
    assert roof_t.quantity == expected["roof"].quantity and roof_t.unit == "SF"
    assert second_t.quantity == 0 and md.DRAFT not in second_t.inputs  # measured once
    assert roof_t.inputs["quantity_source"] == "draft"
    assert roof_t.inputs["replaced_quantity"] == "2018.36 SF"  # today's, kept
    draft = roof_t.inputs[md.DRAFT]
    assert draft["drawn_by"] == "model:lidar-shell@v1" and draft["verified"] is False
    assert draft["replaces"]["quantity"] == "2018.36 SF"
    measurement = roof_t.inputs[traced.MEASUREMENT]
    assert measurement["drawn_by"] == "model:lidar-shell@v1" and measurement["verified"] is False
    assert md.DRAFT_UNVERIFIED in (roof.review_reason or "") and roof.needs_review
    # Priced: exposure = 10.4 % of the total; above the $1 threshold, so it holds the report.
    async with session_scope(deps.sessionmaker) as session:
        cost = (
            await session.scalars(select(CostEstimate).where(CostEstimate.asset_id == roof.id))
        ).one()
    assert cost.total is not None
    assert D(draft["exposure_usd"]) == (cost.total * D("10.4") / 100).quantize(D("0.01"))
    assert draft["blocks"] is True and draft["verify_above_usd"] == "1.0"

    ((siding, siding_t),) = rows["siding"]
    assert siding_t.quantity == expected["siding"].quantity
    assert siding_t.inputs[md.DRAFT]["factor"] == "0.85"
    # The synthetic table has no siding row: unpriced, so it moves no dollars and holds nothing.
    assert siding_t.inputs[md.DRAFT]["exposure_usd"] is None
    assert siding_t.inputs[md.DRAFT]["blocks"] is False
    ((_, gutter_t),) = rows["gutter"]
    assert gutter_t.quantity == expected["gutter"].quantity

    async with session_scope(deps.sessionmaker) as session:
        schedule = await load_schedule(session, analyzed.study_id, 1)
    result = compute_result(schedule, None, 1)
    draft_blockers = [b for b in result.blockers if b.code == md.BLOCKER]
    assert len(draft_blockers) == 1 and draft_blockers[0].assets == 1
    assert draft_blockers[0].fix == "verify or edit this measurement in the measure tool"
    # Verifying is the engineer's ordinary step: not an issue recorded for the operators.
    async with session_scope(deps.sessionmaker) as session:
        recorded = (
            await session.scalars(
                select(ClientError.error_type).where(ClientError.study_id == analyzed.study_id)
            )
        ).all()
    assert md.BLOCKER not in recorded


@pytest.mark.parametrize(
    ("how", "reason"),
    [
        ("unconfirmed", "the pin is not confirmed (nothing is measured before it)"),
        ("moved", "the newest shell was gathered around an earlier pin"),
        ("nopin", "the study has no pin on the building"),
        # Until EVAL_REPORT 161 this read "no public records gather stored a building shell
        # (GEO_SHELL)", the same sentence as a gather that found no lidar at all.
        (
            "noshell",
            "the newest public records gather read the lidar but stored no building shell "
            "(GEO_SHELL is off)",
        ),
    ],
)
async def test_exterior_on_without_a_usable_shell_keeps_todays_rows_with_the_reason(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, how: str, reason: str
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    if how != "nopin":
        await seed_shell(
            deps,
            analyzed,
            confirmed=how != "unconfirmed",
            moved=how == "moved",
            record={} if how == "noshell" else None,
        )
    on = settings_for(deps, measure_drafts_exterior=True)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    roof_t = rows["roof"][0][1]
    assert roof_t.quantity == D("2018.36")  # today's
    assert roof_t.inputs["draft_not_used"] == reason
    assert roof_t.inputs["draft_not_used_code"] == E.MEASURE_EXTERIOR_NOT_DRAFTED
    assert md.DRAFT not in roof_t.inputs and traced.MEASUREMENT not in roof_t.inputs


async def test_a_shell_part_refused_keeps_that_row_today_and_drafts_the_rest(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    record = copy.deepcopy(SHELL)
    del record["roof_outline"]  # a shell stored before the outline was kept
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, record=record)
    on = settings_for(deps, measure_drafts_exterior=True)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    assert rows["roof"][0][1].quantity == D("2018.36")
    assert rows["roof"][0][1].inputs["draft_not_used"] == "no roof outline stored with the shell"
    assert rows["siding"][0][1].inputs["quantity_source"] == "draft"


@pytest.mark.parametrize("cut_roof", ["draft", "refuse", None])
async def test_a_roof_cut_by_the_area_read_is_drafted_or_keeps_todays_row_by_the_setting(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, cut_roof: str | None
) -> None:
    """MEASURE_DRAFTS_CUT_ROOF (EVAL_REPORT 131.2): the gable house read in a 16 m square,
    which cuts its 17 m roof. ``draft`` is the path as it was: the roof and the gutters are
    drafted from the piece read; ``refuse`` keeps today's rows with the reason, and is what a
    deployment gets with the setting unset (None here; the default since section 132)."""
    from ..geo.test_parcels_and_lidar import box_m
    from ..geo.test_shell import points

    cut = shell.as_record(shell.derive(points(cloud()), LON, LAT, box_m(8.0), overhang_m=0.5))
    assert cut["reaches_box_edge"] is True
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    gather_id = await seed_shell(deps, analyzed, record=cut)
    extra = {} if cut_roof is None else {"measure_drafts_cut_roof": cut_roof}
    on = settings_for(deps, measure_drafts_exterior=True, **extra)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    roof_t, siding_t, gutter_t = (rows[k][0][1] for k in ("roof", "siding", "gutter"))
    # The walls were never drafted from a roof at the edge.
    assert E.GEO_LIDAR_FOOTPRINT_UNCERTAIN in siding_t.inputs["draft_not_used"]
    if cut_roof == "draft":
        source = md.ShellSource(str(gather_id), "IA_Test_2020", 2020, cut)
        expected, _ = md.exterior_drafts(source, {}, {})
        whole, _ = md.exterior_drafts(md.ShellSource("g", "IA_Test_2020", 2020, SHELL), {}, {})
        assert roof_t.inputs["quantity_source"] == "draft"
        assert roof_t.quantity == expected["roof"].quantity < whole["roof"].quantity
        assert gutter_t.quantity == expected["gutter"].quantity
        return
    reason = f"{md.CUT_ROOF_REASON} ({E.GEO_LIDAR_FOOTPRINT_UNCERTAIN})"
    assert roof_t.quantity == D("2018.36")  # today's
    for takeoff in (roof_t, gutter_t):
        assert takeoff.inputs["draft_not_used"] == reason
        assert takeoff.inputs["draft_not_used_code"] == E.MEASURE_EXTERIOR_NOT_DRAFTED
        assert md.DRAFT not in takeoff.inputs and traced.MEASUREMENT not in takeoff.inputs


@pytest.mark.parametrize(
    ("area_m2", "setting", "drafted"),
    [
        (170.0, None, True),  # the roof is 1.1 times the footprint on record
        (20.0, None, False),  # 9 times: not this building's roof
        (20.0, "off", True),  # the check off: drafted as before
        (None, None, True),  # nothing on record: the drafts stand, unchecked
    ],
)
async def test_the_size_check_reads_the_footprint_the_gather_stored(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    area_m2: float | None,
    setting: str | None,
    drafted: bool,
) -> None:
    """MEASURE_DRAFTS_SIZE_CHECK (EVAL_REPORT 133) through ``process_assets``: the footprint
    stored beside the shell (``lidar.structure``) reaches the drafts; unset, the check is on."""
    structure = (
        None
        if area_m2 is None
        else {"source": "us-usa-structures", "name": "USA Structures", "area_m2": area_m2}
    )
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, structure=structure)
    extra = {} if setting is None else {"measure_drafts_size_check": setting}
    on = settings_for(deps, measure_drafts_exterior=True, **extra)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    takeoffs = [rows[k][0][1] for k in ("roof", "siding", "gutter")]
    verdict = md.size_verdict(SHELL, structure)
    if not drafted:
        assert verdict is not None and not verdict.agrees
        assert rows["roof"][0][1].quantity == D("2018.36")  # today's
        for takeoff in takeoffs:
            assert takeoff.inputs["draft_not_used"] == (
                f"{verdict.text}: it may not be this building's roof"
            )
            assert takeoff.inputs["draft_not_used_code"] == E.MEASURE_EXTERIOR_NOT_DRAFTED
            assert md.DRAFT not in takeoff.inputs and "size_check" not in takeoff.inputs
        return
    for takeoff in takeoffs:
        assert takeoff.inputs["quantity_source"] == "draft"
        if setting == "off":
            assert "size_check" not in takeoff.inputs
        elif verdict is None:
            assert takeoff.inputs["size_check"] == md.SIZE_UNCHECKED
        else:
            assert verdict.agrees and takeoff.inputs["size_check"] == verdict.text


@pytest.mark.parametrize(
    ("heights", "setting", "drafted"),
    [
        ([3.3] * 9, None, True),  # the re-reads agree: the siding on their median
        ([6.0] * 5 + [3.0] * 4, None, False),  # they do not: no siding from the shell
        ([6.0] * 5 + [3.0] * 4, "eave", True),  # the one read, as before
        (None, None, True),  # a shell stored without re-reads: its one read, and it says so
    ],
)
async def test_the_siding_is_drafted_on_the_wall_height_the_gather_read_again(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    heights: list[float] | None,
    setting: str | None,
    drafted: bool,
) -> None:
    """MEASURE_DRAFTS_WALL_HEIGHT (EVAL_REPORT 135) through ``process_assets``: the re-reads
    stored with the shell (``shell.wall_height``) reach the siding row; unset, it is on."""
    from basis.geo import shell as geo_shell

    record = dict(SHELL)
    if heights is not None:
        record["wall_height"] = geo_shell.wall_height_record(geo_shell.weigh_rereads(heights))
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, record=record)
    extra = {} if setting is None else {"measure_drafts_wall_height": setting}
    on = settings_for(deps, measure_drafts_exterior=True, **extra)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    siding, roof = rows["siding"][0][1], rows["roof"][0][1]
    one_read, _ = md.exterior_drafts(md.ShellSource("g", "IA_Test_2020", 2020, SHELL), {}, {})
    assert roof.inputs["quantity_source"] == "draft" and "wall_height" not in roof.inputs
    assert roof.quantity == one_read["roof"].quantity
    if not drafted:
        assert siding.inputs["draft_not_used"].startswith(
            "the wall height did not hold when the points were read again: read 9 times"
        )
        assert siding.inputs["draft_not_used_code"] == E.MEASURE_EXTERIOR_NOT_DRAFTED
        assert md.DRAFT not in siding.inputs and siding.inputs["quantity_source"] != "draft"
        return
    assert siding.inputs["quantity_source"] == "draft"
    if setting == "eave":
        assert "wall_height" not in siding.inputs
        assert siding.quantity == one_read["siding"].quantity
    elif heights is None:
        assert siding.inputs["wall_height"] == md.WALL_HEIGHT_NOT_REREAD
        assert siding.quantity == one_read["siding"].quantity
    else:
        assert siding.inputs["wall_height"].startswith("read 9 times")
        ratio = float(siding.quantity / one_read["siding"].quantity)
        assert ratio == pytest.approx(3.3 / float(SHELL["eave_main_m"]), rel=0.005)


def _far_footprint() -> dict[str, Any]:
    """The footprint of the shell's own roof drawn 30 m east: on the next lot, the same size
    (the size check lets it through)."""
    import math

    ring = SHELL["roof_outline"]
    k = 6_371_008.8 * math.pi / 180 * math.cos(math.radians(ring[0][1]))
    outline = [[p[0] + 30.0 / k, p[1]] for p in ring]
    return {
        "source": "us-usa-structures",
        "name": "USA Structures",
        "outline": outline,
        "area_m2": float(md._ring_m2(outline)),
    }


@pytest.mark.parametrize("setting", [None, "off", "flag", "refuse"])
async def test_the_shape_check_marks_or_holds_the_rows_by_the_setting(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, setting: str | None
) -> None:
    """MEASURE_DRAFTS_SHAPE_CHECK (EVAL_REPORT 173) through ``process_assets``: the footprint
    outline stored beside the shell reaches the check. Off, the rows are the drafts as
    before (no reason, no sentence); flag (and unset, since EVAL_REPORT 194) drafts the same
    quantities and adds ``measure:DRAFT_SHAPE_DIFFERS`` to each row's review reasons; refuse
    drafts none and each row waits for the engineer with the reason."""
    structure = _far_footprint()
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, structure=structure)
    extra = {} if setting is None else {"measure_drafts_shape_check": setting}
    on = settings_for(deps, measure_drafts_exterior=True, **extra)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    plain, _ = md.exterior_drafts(md.ShellSource("g", "IA_Test_2020", 2020, SHELL), {}, {})
    verdict = md.shape_verdict(SHELL, structure, md.SHAPE_RULE)
    assert verdict is not None and not verdict.agrees
    for label in ("roof", "siding", "gutter"):
        asset, takeoff = rows[label][0]
        reasons = asset.review_reason or ""
        if setting == "refuse":
            assert takeoff.inputs["draft_not_used"] == verdict.text
            assert takeoff.inputs["draft_not_used_code"] == E.MEASURE_EXTERIOR_NOT_DRAFTED
            assert md.DRAFT not in takeoff.inputs and takeoff.inputs["quantity_source"] != "draft"
            assert md.SHAPE_FLAG not in reasons
            continue
        assert takeoff.inputs["quantity_source"] == "draft"
        assert takeoff.quantity == plain[label].quantity  # nothing in dollars changes
        assert md.DRAFT_UNVERIFIED in reasons and asset.needs_review
        if setting in (None, "flag"):
            assert md.SHAPE_FLAG in reasons
            assert takeoff.inputs["shape_check"] == verdict.text
            assert takeoff.inputs["MEASURE_DRAFTS_SHAPE_CHECK"] == "flag"
        else:
            assert md.SHAPE_FLAG not in reasons and "shape_check" not in takeoff.inputs
            assert "MEASURE_DRAFTS_SHAPE_CHECK" not in takeoff.inputs


@pytest.mark.parametrize("rough", [False, True])
async def test_a_roof_from_the_second_read_says_so_on_every_row_and_changes_no_quantity(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, rough: bool
) -> None:
    """GEO_SHELL_ROUGH_ROOFS (EVAL_REPORT 209): a shell the gather found on the second read,
    with the looser flatness limit, drafts the rows it would draft anyway and each says how
    the roof was found. A shell without the note says nothing."""
    note = {"method": "m", "why": "w", "planar_std_m": 0.15, "usual_m": 0.1}
    record = {**SHELL, "rough_roof": note} if rough else dict(SHELL)
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, record=record)
    on = settings_for(deps, measure_drafts_exterior=True, measure_drafts_shape_check="off")
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    plain, _ = md.exterior_drafts(md.ShellSource("g", "IA_Test_2020", 2020, SHELL), {}, {})
    for label in ("roof", "siding", "gutter"):
        asset, takeoff = rows[label][0]
        assert takeoff.inputs["quantity_source"] == "draft"
        assert takeoff.quantity == plain[label].quantity  # nothing in dollars changes
        assert md.DRAFT_UNVERIFIED in (asset.review_reason or "")
        if rough:
            assert str(takeoff.inputs["rough_roof"]).startswith(
                "the lidar's usual read found no building at the pin"
            )
            assert "limit at 0.15 m" in str(takeoff.inputs["rough_roof"])
        else:
            assert "rough_roof" not in takeoff.inputs


@pytest.mark.parametrize("marked", [None, False, True])
async def test_a_kept_roof_the_gather_marked_marks_the_rows_and_changes_no_quantity(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, marked: bool | None
) -> None:
    """GEO_SHELL_KEEP_LEFT_OUT (EVAL_REPORT 202) through ``process_assets``: a stored shell
    whose kept read's note marks what was left out puts ``measure:DRAFT_KEPT_LEFT_OUT`` and a
    sentence on the three drafted rows, at the quantities drafted without the mark; a note
    that is not marked, or has no such member (every record made with the setting off),
    drafts the rows as before."""
    note: dict[str, Any] = {
        "method": "basis.geo.shell.derive_kept (EVAL_REPORT 154)",
        "why": "larger",
        "roof_before_m2": 300.0,
        "footprint_m2": 170.0,
        "over": 1.5,
        "margin_m": 2.0,
        "align": "clear",
        "moved_m": [0.0, 0.0],
    }
    if marked is not None:
        note["left_out"] = {
            "points_first": 1000,
            "points_lost": 180,
            "plan_first_m2": 230.0,
            "plan_kept_m2": 190.0,
            "planes": [],
            "on_planes": 0.95,
            "marked": marked,
        }
    record = {**SHELL, "kept_to_footprint": note}
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, record=record)
    on = settings_for(deps, measure_drafts_exterior=True, measure_drafts_shape_check="off")
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    plain, _ = md.exterior_drafts(md.ShellSource("g", "IA_Test_2020", 2020, SHELL), {}, {})
    for label in ("roof", "siding", "gutter"):
        asset, takeoff = rows[label][0]
        reasons = asset.review_reason or ""
        assert takeoff.inputs["quantity_source"] == "draft"
        assert takeoff.quantity == plain[label].quantity  # nothing in dollars changes
        assert md.DRAFT_UNVERIFIED in reasons and "kept_to_footprint" in takeoff.inputs
        if marked:
            assert md.KEPT_LEFT_OUT_FLAG in reasons
            assert str(takeoff.inputs["kept_left_out"]).startswith(
                "the second read left out about 40.0 m2 of roof (180 of 1000 roof points, 18 %)"
            )
        else:
            assert md.KEPT_LEFT_OUT_FLAG not in reasons and "kept_left_out" not in takeoff.inputs


@pytest.mark.parametrize("marked", [None, False, True])
async def test_a_roof_that_starts_a_level_up_marks_the_siding_row_and_changes_no_quantity(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, marked: bool | None
) -> None:
    """GEO_SHELL_UPPER_ROOF (EVAL_REPORT 206) through ``process_assets``: a stored shell whose
    upper-roof note is marked puts ``measure:DRAFT_UPPER_ROOF`` and a sentence on the siding
    row alone, at the quantity drafted without the mark; a note that is not marked, or no note
    (every record made with the setting off), drafts the rows as before."""
    record: dict[str, Any] = dict(SHELL)
    if marked is not None:
        record["upper_roof"] = {
            "method": "basis.geo.shell.upper_roof (EVAL_REPORT 206)",
            "share": 0.2833,
            "height_m": float(SHELL["eave_main_m"]) + 3.0,
            "planes": 6,
            "returns": 797,
            "marked": marked,
        }
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, record=record)
    on = settings_for(deps, measure_drafts_exterior=True, measure_drafts_shape_check="off")
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    plain, _ = md.exterior_drafts(md.ShellSource("g", "IA_Test_2020", 2020, SHELL), {}, {})
    for label in ("roof", "siding", "gutter"):
        asset, takeoff = rows[label][0]
        reasons = asset.review_reason or ""
        assert takeoff.inputs["quantity_source"] == "draft"
        assert takeoff.quantity == plain[label].quantity  # nothing in dollars changes
        assert md.DRAFT_UNVERIFIED in reasons
        if marked and label == "siding":
            assert md.UPPER_ROOF_FLAG in reasons
            assert str(takeoff.inputs["upper_roof"]).startswith("about 28 % of the roof starts")
        else:
            assert md.UPPER_ROOF_FLAG not in reasons and "upper_roof" not in takeoff.inputs


@pytest.mark.parametrize(
    ("setting", "stories", "marked"),
    [
        (None, 2, False),
        ("off", 2, False),
        ("flag", 2, True),
        ("flag", 1, False),
        ("flag", None, False),
    ],
)
async def test_a_wall_height_under_the_appraisal_s_storeys_marks_the_siding_row(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    setting: str | None,
    stories: int | None,
    marked: bool,
) -> None:
    """MEASURE_DRAFTS_STORIES_CHECK (EVAL_REPORT 207) through ``process_assets``: the stored
    shell's wall height is one storey (3 m). With ``flag`` and an appraisal that prints two
    storeys the siding row carries ``measure:DRAFT_UNDER_STORIES`` and the comparison, at the
    quantity drafted without the check; one storey, or none printed, is said and not marked;
    off (the default) writes nothing."""
    fields = {k: v for k, v in MEASURED_FIELDS.items() if k != "improvements.stories"}
    if stories is not None:
        fields["improvements.stories"] = stories
    await seed_extraction(deps, analyzed, fields)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, record=dict(SHELL))
    update: dict[str, Any] = {"measure_drafts_exterior": True, "measure_drafts_shape_check": "off"}
    if setting is not None:
        update["measure_drafts_stories_check"] = setting
    await activity_env.run(ProcessAssets(settings_for(deps, **update)).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    plain, _ = md.exterior_drafts(md.ShellSource("g", "IA_Test_2020", 2020, SHELL), {}, {})
    on = setting == "flag"
    for label in ("roof", "siding", "gutter"):
        asset, takeoff = rows[label][0]
        reasons = asset.review_reason or ""
        assert takeoff.inputs["quantity_source"] == "draft"
        assert takeoff.quantity == plain[label].quantity  # nothing in dollars changes
        assert md.DRAFT_UNVERIFIED in reasons
        assert (takeoff.inputs.get("MEASURE_DRAFTS_STORIES_CHECK") == "flag") is on
        assert (md.STORIES_FLAG in reasons) is (marked and label == "siding")
        if on and label == "siding":
            said = str(takeoff.inputs["stories_check"])
            if stories is None:
                assert said == md.STORIES_UNCHECKED
            elif marked:
                assert said.startswith("the appraisal gives 2 storeys, and the wall height read is")
            else:
                assert said.endswith("the appraisal gives 1 storey")
        else:
            assert "stories_check" not in takeoff.inputs


@pytest.mark.parametrize("setting", [None, "flag"])
async def test_a_row_the_shell_refused_says_whether_the_storeys_check_was_in_force(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, setting: str | None
) -> None:
    """A row a stored shell could not draft carries the settings it was read under, as a
    drafted row does (EVAL_REPORT 161); MEASURE_DRAFTS_STORIES_CHECK is one of them when on,
    and absent when off. The row gets no comparison: there is no wall to compare."""
    record = copy.deepcopy(SHELL)
    del record["roof_outline"]  # a shell stored before the outline was kept: no roof drafted
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, record=record)
    update: dict[str, Any] = {"measure_drafts_exterior": True}
    if setting is not None:
        update["measure_drafts_stories_check"] = setting
    await activity_env.run(ProcessAssets(settings_for(deps, **update)).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    roof = rows["roof"][0][1]
    assert roof.inputs["draft_not_used"] == "no roof outline stored with the shell"
    assert roof.inputs.get("MEASURE_DRAFTS_STORIES_CHECK") == setting
    assert "stories_check" not in roof.inputs
    assert rows["siding"][0][1].inputs["quantity_source"] == "draft"


def _strip_overhead() -> dict[str, Any]:
    """The overhead picture's roof outline: the shell's own roof cut 7 m short on the east, so
    that 7 m of the drafted roof lies where the picture shows no roof (a neighbour's strip)."""
    import math

    ring = SHELL["roof_outline"]
    k = 6_371_008.8 * math.pi / 180 * math.cos(math.radians(ring[0][1]))
    east = max(p[0] for p in ring) - 7.0 / k
    return {
        "picture": "current-test",
        "segmenter": "test",
        "code": None,
        "outline": [[min(p[0], east), p[1]] for p in ring],
    }


@pytest.mark.parametrize("setting", [None, "off", "flag", "refuse"])
async def test_the_overhead_check_marks_or_holds_the_rows_by_the_setting(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, setting: str | None
) -> None:
    """MEASURE_DRAFTS_OVERHEAD_CHECK (EVAL_REPORT 175) through ``process_assets``: the overhead
    outline stored beside the shell reaches the check. Unset or off, the rows are the drafts
    as before (no reason, no sentence); flag drafts the same quantities and adds
    ``measure:DRAFT_OVERHEAD_DIFFERS``; refuse drafts none and each row waits with the reason."""
    overhead = _strip_overhead()
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(
        deps, analyzed, lidar={"project": "IA_Test_2020", "year": 2020, "overhead": overhead}
    )
    extra = {} if setting is None else {"measure_drafts_overhead_check": setting}
    on = settings_for(deps, measure_drafts_exterior=True, **extra)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    plain, _ = md.exterior_drafts(md.ShellSource("g", "IA_Test_2020", 2020, SHELL), {}, {})
    verdict = md.overhead_verdict(SHELL, overhead, md.OVERHEAD_RULE)
    assert verdict is not None and not verdict.agrees
    for label in ("roof", "siding", "gutter"):
        asset, takeoff = rows[label][0]
        reasons = asset.review_reason or ""
        if setting == "refuse":
            assert takeoff.inputs["draft_not_used"] == verdict.text
            assert takeoff.inputs["draft_not_used_code"] == E.MEASURE_EXTERIOR_NOT_DRAFTED
            assert md.DRAFT not in takeoff.inputs and takeoff.inputs["quantity_source"] != "draft"
            assert md.OVERHEAD_FLAG not in reasons
            continue
        assert takeoff.inputs["quantity_source"] == "draft"
        assert takeoff.quantity == plain[label].quantity  # nothing in dollars changes
        assert md.DRAFT_UNVERIFIED in reasons and asset.needs_review
        if setting == "flag":
            assert md.OVERHEAD_FLAG in reasons
            assert takeoff.inputs["overhead_check"] == verdict.text
            assert takeoff.inputs["MEASURE_DRAFTS_OVERHEAD_CHECK"] == "flag"
        else:
            assert md.OVERHEAD_FLAG not in reasons and "overhead_check" not in takeoff.inputs
            assert "MEASURE_DRAFTS_OVERHEAD_CHECK" not in takeoff.inputs


async def exterior_revision_two(
    deps: Deps, seeded: SeededStudy, activity_env: Env, after: Any
) -> tuple[Takeoff, Asset, Any]:
    """Revision 1 drafted (threshold $1), then an assets rejection correcting the roof with
    ``after`` (None: no correction); revision 2's roof row and the result's blockers."""
    await seed_extraction(deps, seeded, MEASURED_FIELDS)
    await add_exterior(deps, seeded)
    await seed_shell(deps, seeded)
    on = settings_for(deps, measure_drafts_exterior=True, measure_draft_verify_usd=1.0)
    await activity_env.run(ProcessAssets(on).run, process(seeded))
    roof, roof_t = (await rows_by_label(deps, seeded.study_id, 1))["roof"][0]
    await start_revision_two(deps, seeded, activity_env)
    corrections: tuple[CorrectionInput, ...] = ()
    if after is not None:
        body = after(roof_t.inputs[traced.MEASUREMENT]) if callable(after) else after
        corrections = (CorrectionInput(entity_type="asset", entity_id=str(roof.id), after=body),)
    await activity_env.run(
        ProcessAssets(on).run, process(seeded, revision=2, corrections=corrections)
    )
    new, new_t = (await rows_by_label(deps, seeded.study_id, 2))["roof"][0]
    async with session_scope(deps.sessionmaker) as session:
        schedule = await load_schedule(session, seeded.study_id, 2)
    return new_t, new, compute_result(schedule, None, 2).blockers


def body_of(record: dict[str, Any]) -> dict[str, Any]:
    keep = {"unit", "space", "shapes", "scale", "image", "height_ft", "drawn_by", "verified"}
    return {k: copy.deepcopy(v) for k, v in record.items() if k in keep}


def verified(record: dict[str, Any]) -> dict[str, Any]:
    return {traced.MEASUREMENT: {**body_of(record), "verified": True}}


def edited(record: dict[str, Any]) -> dict[str, Any]:
    """The engineer drags the outline's first corner 2 m out (the tool sends the draft as the
    original)."""
    body = body_of(record)
    ring = body["shapes"][0]["ring"]
    ring[0] = [ring[0][0] - 0.00002, ring[0][1] - 0.00002]
    return {
        traced.MEASUREMENT: {
            **body,
            "drawn_by": "engineer",
            "verified": True,
            "original": body_of(record),
        }
    }


async def test_a_pending_draft_holds_the_report_on_the_next_revision_too(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    roof_t, roof, blockers = await exterior_revision_two(deps, analyzed, activity_env, None)
    assert roof_t.inputs[md.DRAFT]["blocks"] is True
    assert [b.code for b in blockers].count(md.BLOCKER) == 1


async def test_verifying_the_draft_clears_the_blocker_at_the_same_quantity(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    roof_t, roof, blockers = await exterior_revision_two(deps, analyzed, activity_env, verified)
    first = (await rows_by_label(deps, analyzed.study_id, 1))["roof"][0][1]
    assert roof_t.quantity == first.quantity  # the shape x the slope factor, unchanged
    assert roof_t.inputs["quantity_source"] == "engineer"
    assert roof_t.inputs[md.DRAFT]["verified"] is True and "blocks" not in roof_t.inputs[md.DRAFT]
    assert roof_t.inputs[traced.MEASUREMENT]["verified"] is True
    assert "kept from Basis's draft" in roof_t.formula
    assert md.DRAFT_UNVERIFIED not in (roof.review_reason or "")
    assert md.BLOCKER not in [b.code for b in blockers]


async def test_an_edit_replaces_the_draft_and_keeps_it_as_the_original(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    roof_t, roof, blockers = await exterior_revision_two(deps, analyzed, activity_env, edited)
    first = (await rows_by_label(deps, analyzed.study_id, 1))["roof"][0][1]
    assert roof_t.quantity > first.quantity  # the corner moved out
    measurement = roof_t.inputs[traced.MEASUREMENT]
    assert measurement["drawn_by"] == "engineer"
    assert measurement["original"]["drawn_by"] == "model:lidar-shell@v1"
    assert measurement["original"]["quantity"] == first.inputs[traced.MEASUREMENT]["quantity"]
    record = roof_t.inputs[md.DRAFT]
    assert record["replaced_by"] == "engineer" and D(record["quantity"]) == first.quantity
    assert record["engineer_quantity"] == f"{roof_t.quantity.quantize(D('0.01'))} SF"
    # The slope stays the draft's: the engineer checked the outline.
    shape = D(measurement["quantity"])
    assert roof_t.quantity == (shape * D(record["factor"])).quantize(D("0.01"))
    assert md.BLOCKER not in [b.code for b in blockers]


async def test_a_typed_quantity_replaces_the_draft_and_keeps_its_shape_on_the_record(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    typed = {"quantity": "2500", "quantity_unit": "SF", "quantity_source": "roofer's report"}
    roof_t, roof, blockers = await exterior_revision_two(deps, analyzed, activity_env, typed)
    assert roof_t.quantity == D("2500.00") and roof_t.inputs["quantity_source"] == "engineer"
    assert traced.MEASUREMENT not in roof_t.inputs
    record = roof_t.inputs[md.DRAFT]
    assert record["replaced_by"] == "engineer" and record["measurement"]["drawn_by"] == (
        "model:lidar-shell@v1"
    )
    assert md.DRAFT_UNVERIFIED not in (roof.review_reason or "")
    assert md.BLOCKER not in [b.code for b in blockers]


async def test_the_draft_sent_back_unverified_stays_the_draft(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    roof_t, roof, blockers = await exterior_revision_two(
        deps, analyzed, activity_env, lambda r: {traced.MEASUREMENT: body_of(r)}
    )
    assert roof_t.inputs["quantity_source"] == "draft"
    assert roof_t.inputs[md.DRAFT]["blocks"] is True
    assert md.BLOCKER in [b.code for b in blockers]


# --------------------------------------------------------------------------- interior


async def interior_run(
    deps: Deps, seeded: SeededStudy, activity_env: Env, draft: RoomDraftOut | None = None
) -> dict[str, list[tuple[Asset, Takeoff]]]:
    await seed_extraction(deps, seeded, MEASURED_FIELDS)
    kitchen = await add_kitchen_rows(deps, seeded)
    on = settings_for(deps, measure_drafts_interior=True, measure_draft_verify_usd=1000.0)
    given = process(seeded).model_copy(
        update={"room_drafts": (draft or kitchen_draft(kitchen, seeded),)}
    )
    await activity_env.run(ProcessAssets(on).run, given)
    return await rows_by_label(deps, seeded.study_id, 1)


async def test_interior_on_the_kitchens_draft_sizes_its_rows(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    rows = await interior_run(deps, analyzed, activity_env)
    ((counter, counter_t),) = rows["countertop"]
    assert (counter_t.quantity, counter_t.unit) == (D("28.00"), "SF")
    assert counter_t.inputs["replaced_missing_input"] == "cabinet_run"
    record = counter_t.inputs[md.DRAFT]
    assert record["drawn_by"] == "model:claude-sonnet-5-5@measure_interior_reference-v1"
    assert record["photos"] == [str(p) for p in analyzed.photo_ids[:2]]
    assert record["exposure_usd"] is not None and record["blocks"] is False  # under $1,000
    assert md.DRAFT_UNVERIFIED in (counter.review_reason or "")
    assert "input:cabinet_run" not in (counter.review_reason or "")
    # A "cabinet" is a kitchen cabinet unit (the rules' alias), counted and priced per unit
    # (EVAL_REPORT 27): the draft's cabinet run does not touch it.
    ((_, cabinet_t),) = rows["cabinet"]
    assert (cabinet_t.quantity, cabinet_t.unit) == (D("1.00"), "EA")
    assert md.DRAFT not in cabinet_t.inputs
    ((wall, wall_t),) = rows["wall_finish"]
    assert wall_t.quantity == D("432.00")
    assert "x 3.5" in wall_t.inputs["replaced_formula"]  # today's 3.5 x the GLA share
    # Two flooring rows (one per kitchen photo): measured once, 180 SF.
    floors = rows["flooring"]
    assert [t.quantity for _, t in floors] == [D("180.00"), D("0.00")]
    # The bathroom has no draft: today's tile.
    ((_, tile_t),) = rows["tile_flooring"]
    assert tile_t.inputs["room_area_source"] == "gla_share"
    assert md.DRAFT not in tile_t.inputs


async def test_a_failed_draft_or_changed_photos_keep_todays_rows(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    async with session_scope(deps.sessionmaker) as session:
        kitchen = (
            await session.scalars(
                select(Room).where(Room.study_id == analyzed.study_id, Room.name == "Kitchen")
            )
        ).one()
    failed = kitchen_draft(kitchen, analyzed).model_copy(
        update={"status": "failed", "quantities": {}, "code": E.MEASURE_ROOM_NOT_DRAFTED}
    )
    rows = await interior_run(deps, analyzed, activity_env, failed)
    ((counter, counter_t),) = rows["countertop"]
    assert counter_t.quantity == D("0.00") and "input:cabinet_run" in (counter.review_reason or "")
    assert md.DRAFT not in counter_t.inputs


async def test_a_draft_of_other_photos_is_not_used(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    async with session_scope(deps.sessionmaker) as session:
        kitchen = (
            await session.scalars(
                select(Room).where(Room.study_id == analyzed.study_id, Room.name == "Kitchen")
            )
        ).one()
    other = kitchen_draft(kitchen, analyzed).model_copy(
        update={"photos": (str(analyzed.photo_ids[0]),)}
    )
    rows = await interior_run(deps, analyzed, activity_env, other)
    assert md.DRAFT not in rows["countertop"][0][1].inputs


async def test_the_next_revision_carries_the_drafts_it_priced_on(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    """A reprice or a reopened execution passes no drafts: the rejected revision's rows give
    them (followed along rooms.carried_from)."""
    await interior_run(deps, analyzed, activity_env)
    await start_revision_two(deps, analyzed, activity_env)
    on = settings_for(deps, measure_drafts_interior=True, measure_draft_verify_usd=1000.0)
    await activity_env.run(ProcessAssets(on).run, process(analyzed, revision=2))
    rows = await rows_by_label(deps, analyzed.study_id, 2)
    ((_, counter_t),) = rows["countertop"]
    assert counter_t.quantity == D("28.00") and counter_t.inputs[md.DRAFT]["verified"] is False
    assert rows["flooring"][0][1].quantity == D("180.00")


async def test_interior_drafts_given_with_the_setting_off_are_ignored(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    kitchen = await add_kitchen_rows(deps, analyzed)
    given = process(analyzed).model_copy(
        update={"room_drafts": (kitchen_draft(kitchen, analyzed),)}
    )
    off = settings_for(deps, measure_drafts_interior=False)  # on by default (EVAL_REPORT 194)
    await activity_env.run(ProcessAssets(off).run, given)
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    assert md.DRAFT not in rows["countertop"][0][1].inputs
    assert "input:cabinet_run" in (rows["countertop"][0][0].review_reason or "")


# ------------------------------------------------------- the corrected row first, always


@pytest.mark.regression
async def test_a_typed_roof_on_the_second_row_is_not_counted_twice_with_drafts_off(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    """EVAL_REPORT 110.6.1, made deterministic: a quantity measured once per property is carried
    by the first row of its kind, and the rows are ordered by (document, label, id) with ids new
    on every revision. Correcting the roof row that revision 2 orders SECOND priced today's
    formula on the first row and the engineer's quantity on the second (2,018 + 2,500 SF in 2 of
    6 runs). The corrected row now goes first with both draft settings off too: the property's
    roof is the engineer's 2,500 SF once."""
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    off = settings_for(deps)
    await activity_env.run(ProcessAssets(off).run, process(analyzed))
    await start_revision_two(deps, analyzed, activity_env)
    async with session_scope(deps.sessionmaker) as session:
        roofs = list(
            await session.scalars(
                select(Component)
                .where(
                    Component.study_id == analyzed.study_id,
                    Component.revision == 2,
                    Component.label == "roof",
                )
                .order_by(Component.document_id, Component.label, Component.id)
            )
        )
        assert len(roofs) == 2
        second_origin = roofs[1].raw["carried_from"]  # the row today's order processes second
        target = await session.scalar(
            select(Asset).where(
                Asset.study_id == analyzed.study_id,
                Asset.revision == 1,
                Asset.component_id == uuid.UUID(str(second_origin)),
            )
        )
    assert target is not None
    typed = {"quantity": "2500", "quantity_unit": "SF", "quantity_source": "roofer's report"}
    correction = CorrectionInput(entity_type="asset", entity_id=str(target.id), after=typed)
    await activity_env.run(
        ProcessAssets(off).run, process(analyzed, revision=2, corrections=(correction,))
    )
    rows = (await rows_by_label(deps, analyzed.study_id, 2))["roof"]
    quantities = sorted(t.quantity for _, t in rows)
    assert quantities == [D("0"), D("2500.00")], quantities  # not formula + 2,500


async def test_a_shell_from_the_second_lidar_source_names_that_source_on_its_drafts(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    """``GEO_LIDAR_FALLBACK`` (EVAL_REPORT 137): the drafted row says whose points it is from.
    The quantities are the shell's, whichever source read it."""
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    survey = "NOAA 6209: 2015 NCFMP Lidar: Statewide North Carolina (Phase 3)"
    record = {
        "project": survey,
        "year": 2015,
        "source": "us-noaa-digital-coast-lidar",
        "source_name": "NOAA Digital Coast lidar",
    }
    gather_id = await seed_shell(deps, analyzed, lidar=record)
    on = settings_for(deps, measure_drafts_exterior=True)
    await activity_env.run(ProcessAssets(on).run, process(analyzed))
    rows = await rows_by_label(deps, analyzed.study_id, 1)
    (_, roof_t), _ = rows["roof"]
    named = f"NOAA Digital Coast lidar, {survey} (2015), public records gather {gather_id}"
    assert roof_t.inputs[md.DRAFT]["source"] == named
    assert roof_t.inputs[traced.MEASUREMENT]["image"]["source"].startswith(f"{named}: ")
    assert "USGS" not in str(roof_t.inputs)
    federal_source = md.ShellSource(str(gather_id), "IA_Test_2020", 2020, SHELL)
    federal, _ = md.exterior_drafts(federal_source, {}, {})
    assert roof_t.quantity == federal["roof"].quantity
    assert federal_source.text == (
        f"USGS 3DEP lidar IA_Test_2020 (2020), public records gather {gather_id}"
    )
    # a source with no survey name still names the source
    bare = md.ShellSource("g", None, None, SHELL, None, "NOAA Digital Coast lidar")
    assert bare.text == "NOAA Digital Coast lidar, public records gather g"
