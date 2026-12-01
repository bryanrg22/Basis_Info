"""A component is priced by its material through ``process_assets`` (EVAL_REPORT 117,
docs/api/COST_MATERIALS.md).

The study is the Stage 2 stub's with windows added in five materials and the synthetic cost
table with its window row made a vinyl row (280.00 per EA installed) and a wood row beside
it (350.00): a wood window is priced by the wood row; a vinyl one by the label's own; a
window of no identified material by the label's own and flagged ``cost:MATERIAL_ASSUMED``;
an aluminum one (no row) is left unpriced with ``cost:MATERIAL_ROW_MISSING`` under
``COST_MATERIALS=strict`` (the default), priced on the vinyl row and flagged
``cost:MATERIAL_MISMATCH`` under ``flag``, and priced like every window, silently, under
``label`` (the behaviour before).

Paths: each material under each setting, the trail of each, the engineer's unit price over
a row with a material row, an assumed row and an unpriced one, the material corrected at
the components review, a firm convention serving the classification of a row priced by its
material, and the regression checks: under ``label`` every row is priced exactly as with the
table as it was, and a label the table prices whatever its material is priced the same
under every setting.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fixtures import fixture_path
from lifecycletest_support import SeededStudy, make_deps
from sqlalchemy import select

from basis.activities import Deps
from basis.activities.process_assets import ProcessAssets
from basis.classify.cache import ClassificationCacheRepository, cache_key
from basis.db.enums import ClassificationMethod
from basis.db.models import Asset, Component, CostEstimate, Takeoff
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain.cost_table import load_cost_table

from .conftest import Env
from .test_price_overrides import comparable, reject
from .test_process_assets import analyzed, assert_trail_matches, process, reprice, start_rebuild

__all__ = ["analyzed"]  # the fixture, imported for this module

pytestmark = pytest.mark.integration

D = Decimal
ASSUMED = "cost:MATERIAL_ASSUMED"
ROW_MISSING = "cost:MATERIAL_ROW_MISSING"
MISMATCH = "cost:MATERIAL_MISMATCH"
# (material, count): one window row per material.
WINDOWS: tuple[tuple[str | None, int], ...] = (
    ("wood", 4),
    ("vinyl", 2),
    (None, 3),
    ("unknown", 1),
    ("aluminum", 5),
)
MISSING_SOURCE = (
    "missing: no cost row for 'window' in aluminum: the cost table prices it in vinyl, wood "
    "(window, assuming a vinyl double-hung window); not priced as another material"
)


def by_material_table(tmp_path: Path, assumption: str | None = "a vinyl double-hung window") -> str:
    """The synthetic table with its window row a vinyl row and a wood row beside it;
    ``assumption`` None leaves the window's own row word for word as the fixture has it."""
    doc = json.loads(Path(fixture_path("cost_table.json")).read_text())
    window = doc["rows"]["window"]
    window["materials"] = ["vinyl"]
    if assumption is not None:
        window["assumption"] = assumption
    window["variants"] = [
        {
            "unit": "EA",
            "material": 260,
            "labor": 58,
            "total_incl_op": 350,
            "source_unit": "Ea.",
            "source": "synthetic 08-0003, p. 1",
            "description": "a wood window",
            "assumption": "a wood double-hung window",
            "materials": ["wood"],
        }
    ]
    path = tmp_path / "cost_table_materials.json"
    path.write_text(json.dumps(doc))
    load_cost_table.cache_clear()
    return str(path)


def priced_deps(deps: Deps, table: str, materials: str | None = None) -> Deps:
    update: dict[str, Any] = {"cost_table_path": table, "cost_year": 2020}
    if materials is not None:
        update["cost_materials"] = materials
    settings = deps.settings.model_copy(update=update)
    return make_deps(deps.sessionmaker, deps.storage, settings, chat_provider=None)


async def add_windows(deps: Deps, seeded: SeededStudy) -> None:
    async with session_scope(deps.sessionmaker) as session:
        repo = RoomRepository(session)
        for material, count in WINDOWS:
            await repo.add_component(
                study_id=seeded.study_id,
                revision=1,
                document_id=None,
                room_id=None,
                label="window",
                material=material,
                attachment=None,
                confidence=0.9,
                raw={"source": "vision", "count": count},
            )
        await repo.add_component(
            study_id=seeded.study_id,
            revision=1,
            document_id=None,
            room_id=None,
            label="kitchen_cabinet",
            material="wood",
            attachment=None,
            confidence=0.9,
            raw={"source": "vision", "count": 18},
        )


Row = tuple[Asset, Takeoff, CostEstimate]


async def rows(deps: Deps, sid: uuid.UUID, revision: int) -> dict[tuple[str, str | None], Row]:
    """``{(label, material): (asset, takeoff, cost)}`` of the rows these tests add."""
    async with session_scope(deps.sessionmaker) as session:
        found = (
            await session.execute(
                select(Component.label, Component.material, Asset, Takeoff, CostEstimate)
                .join(Component, Component.id == Asset.component_id)
                .join(Takeoff, Takeoff.asset_id == Asset.id)
                .join(CostEstimate, CostEstimate.asset_id == Asset.id)
                .where(
                    Asset.study_id == sid,
                    Asset.revision == revision,
                    Component.label.in_(("window", "kitchen_cabinet")),
                )
            )
        ).all()
    return {
        (label, material): (asset, takeoff, cost) for label, material, asset, takeoff, cost in found
    }


async def every_cost(
    deps: Deps, sid: uuid.UUID, revision: int
) -> dict[tuple[Any, ...], CostEstimate]:
    """Every itemized cost row of the revision by what its component is across revisions:
    its label, material, count and photo (a later revision copies the rows with new ids)."""
    async with session_scope(deps.sessionmaker) as session:
        found = (
            await session.execute(
                select(Component, CostEstimate)
                .join(Asset, Asset.component_id == Component.id)
                .join(CostEstimate, CostEstimate.asset_id == Asset.id)
                .where(Asset.study_id == sid, Asset.revision == revision)
            )
        ).all()
    out: dict[tuple[Any, ...], CostEstimate] = {}
    for component, cost in found:
        key = (
            component.label,
            component.material,
            component.raw.get("count"),
            component.document_id,
        )
        assert key not in out, key
        out[key] = cost
    return out


def reasons(asset: Asset) -> list[str]:
    return [r for r in (asset.review_reason or "").split("; ") if r]


# --------------------------------------------------------------------------- strict


async def test_each_window_is_priced_by_the_row_for_its_material(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, tmp_path: Path
) -> None:
    priced = priced_deps(deps, by_material_table(tmp_path))
    assert priced.settings.cost_materials == "strict"  # the default
    await add_windows(deps, analyzed)
    await activity_env.run(ProcessAssets(priced).run, process(analyzed))
    found = await rows(deps, analyzed.study_id, 1)

    # A wood window: the wood row, and nothing to review about its price.
    asset, takeoff, cost = found[("window", "wood")]
    assert (cost.unit_cost, cost.total) == (D("350.00"), D("1400.00"))
    assert cost.source_row.startswith("synthetic_2020[window@wood] synthetic 08-0003, p. 1 per EA")
    base = assert_trail_matches(cost, takeoff)["base"]
    assert (base["row"], base["materials"], base["material"], base["material_match"]) == (
        "window@wood",
        ["wood"],
        "wood",
        "material",
    )
    assert base["assumption"] == "a wood double-hung window"
    assert not [r for r in reasons(asset) if r.startswith("cost:")]

    # A vinyl window: the label's own row, the material it lists.
    asset, takeoff, cost = found[("window", "vinyl")]
    assert (cost.unit_cost, cost.total) == (D("280.00"), D("560.00"))
    base = assert_trail_matches(cost, takeoff)["base"]
    assert (base["row"], base["material"], base["material_match"]) == (
        "window",
        "vinyl",
        "material",
    )
    assert not [r for r in reasons(asset) if r.startswith("cost:")]

    # No material, or one that names none: the label's row, flagged with what it assumes.
    for material, total in ((None, D("840.00")), ("unknown", D("280.00"))):
        asset, takeoff, cost = found[("window", material)]
        assert (cost.unit_cost, cost.total) == (D("280.00"), total), material
        assert asset.needs_review and reasons(asset).count(ASSUMED) == 1
        assert "priced as vinyl: the material was not identified" in cost.source_row
        base = assert_trail_matches(cost, takeoff)["base"]
        assert (base["row"], base["materials"], base["material"], base["material_match"]) == (
            "window",
            ["vinyl"],
            None,
            "assumed",
        )
        assert base["assumption"] == "a vinyl double-hung window"

    # Aluminum: the table has no row for it and another material's price is not used.
    asset, takeoff, cost = found[("window", "aluminum")]
    assert (cost.unit_cost, cost.total) == (None, None)
    assert cost.source_row == MISSING_SOURCE
    assert asset.needs_review and reasons(asset).count(ROW_MISSING) == 1
    assert "cross:COST_ROW_MISSING" not in reasons(asset)  # the label has a row
    trail = assert_trail_matches(cost, takeoff)
    assert (trail["kind"], trail["base"], trail["missing"]) == ("unpriced", None, MISSING_SOURCE)
    assert takeoff.quantity == D("5")  # the quantity stands; only the price is missing

    # Regression: a label the table prices whatever its material.
    asset, takeoff, cost = found[("kitchen_cabinet", "wood")]
    assert (cost.unit_cost, cost.total) == (D("480.00"), D("8640.00"))
    base = assert_trail_matches(cost, takeoff)["base"]
    assert (base["row"], base["materials"], base["material_match"]) == (
        "kitchen_cabinet",
        [],
        "label",
    )
    assert not [r for r in reasons(asset) if r.startswith("cost:")]


async def test_flag_prices_the_window_with_no_row_on_the_labels_row(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, tmp_path: Path
) -> None:
    priced = priced_deps(deps, by_material_table(tmp_path), "flag")
    await add_windows(deps, analyzed)
    await activity_env.run(ProcessAssets(priced).run, process(analyzed))
    found = await rows(deps, analyzed.study_id, 1)
    asset, takeoff, cost = found[("window", "aluminum")]
    assert (cost.unit_cost, cost.total) == (D("280.00"), D("1400.00"))
    assert asset.needs_review and reasons(asset).count(MISMATCH) == 1
    assert ROW_MISSING not in reasons(asset)
    assert "priced as vinyl: the cost table has no row in aluminum" in cost.source_row
    base = assert_trail_matches(cost, takeoff)["base"]
    assert (base["row"], base["materials"], base["material"], base["material_match"]) == (
        "window",
        ["vinyl"],
        "aluminum",
        "other",
    )
    # The other materials are priced as under strict.
    assert found[("window", "wood")][2].total == D("1400.00")
    assert reasons(found[("window", None)][0]).count(ASSUMED) == 1


async def test_label_prices_every_row_as_the_table_did_before(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, tmp_path: Path
) -> None:
    """Regression. Revision 1 is priced with the synthetic table as it was (no row lists a
    material) under the default ``strict``; revision 2, a reprice, with the by-material table
    under ``label``. Every row of the study has the same dollars and the same source; no row
    is flagged for its material; and under ``strict`` the table without materials already
    priced every row as ``label`` does."""
    plain = priced_deps(deps, str(fixture_path("cost_table.json")))
    await add_windows(deps, analyzed)
    await activity_env.run(ProcessAssets(plain).run, process(analyzed))
    before = await every_cost(deps, analyzed.study_id, 1)
    assert len(before) >= 12
    for cost in before.values():
        if cost.trail["kind"] == "unit_price":
            assert cost.trail["base"]["material_match"] == "label"
            assert cost.trail["base"]["materials"] == []

    labelled = priced_deps(deps, by_material_table(tmp_path, assumption=None), "label")
    await start_rebuild(labelled, analyzed, activity_env, reprice(analyzed.study_id))
    await activity_env.run(
        ProcessAssets(labelled).run,
        process(analyzed, revision=2, corrections=(reprice(analyzed.study_id),)),
    )
    after = await every_cost(deps, analyzed.study_id, 2)
    assert after.keys() == before.keys()
    for key, cost in after.items():
        assert comparable(cost) == comparable(before[key]), key
        if cost.trail["kind"] == "unit_price":
            assert cost.trail["base"]["material_match"] is None, key
            assert cost.trail["base"]["material"] is None, key
    found = await rows(deps, analyzed.study_id, 2)
    for material, count in WINDOWS:
        asset, _, cost = found[("window", material)]
        assert (cost.unit_cost, cost.total) == (D("280.00"), D(280) * count), material
        assert not [r for r in reasons(asset) if "MATERIAL" in r], material


# --------------------------------------------------------------------------- the engineer


async def test_the_engineers_price_stands_over_each_kind_of_row(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, tmp_path: Path
) -> None:
    priced = priced_deps(deps, by_material_table(tmp_path))
    await add_windows(deps, analyzed)
    await activity_env.run(ProcessAssets(priced).run, process(analyzed))
    before = await rows(deps, analyzed.study_id, 1)
    price = {"unit_cost": 410, "unit_cost_source": "Cost book, the aluminum window line"}
    await reject(
        priced,
        analyzed,
        activity_env,
        "assets_review",
        1,
        ("asset", before[("window", "aluminum")][0].id, price, "aluminum, not vinyl"),
        (
            "asset",
            before[("window", None)][0].id,
            {"unit_cost": 300, "unit_cost_source": "Bid"},
            "bid on file",
        ),
        (
            "asset",
            before[("window", "wood")][0].id,
            {"unit_cost": 365, "unit_cost_source": "Bid"},
            "bid on file",
        ),
    )
    after = await rows(deps, analyzed.study_id, 2)

    # The unpriced row is priced by the engineer: its blocker goes, the table's refusal is kept.
    asset, takeoff, cost = after[("window", "aluminum")]
    assert (cost.unit_cost, cost.total) == (D("410.00"), D("2050.00"))
    trail = assert_trail_matches(cost, takeoff)
    assert (trail["kind"], trail["replaced"]["kind"]) == ("engineer_price", "unpriced")
    assert trail["replaced"]["missing"] == MISSING_SOURCE
    assert cost.source_row.endswith(f"replaces: {MISSING_SOURCE}")
    assert not [r for r in reasons(asset) if r.startswith("cost:")]

    # The assumed row: the engineer's price stands on no assumption, so the flag goes; the
    # table's own pricing (and what it assumed) is kept.
    asset, takeoff, cost = after[("window", None)]
    assert (cost.unit_cost, cost.total) == (D("300.00"), D("900.00"))
    replaced = assert_trail_matches(cost, takeoff)["replaced"]
    assert (replaced["base"]["row"], replaced["base"]["material_match"]) == ("window", "assumed")
    assert replaced["total"] == "840.00" and ASSUMED not in reasons(asset)

    # The row a material row priced: replaced names that row.
    asset, takeoff, cost = after[("window", "wood")]
    assert (cost.unit_cost, cost.total) == (D("365.00"), D("1460.00"))
    replaced = assert_trail_matches(cost, takeoff)["replaced"]
    assert (replaced["base"]["row"], replaced["total"]) == ("window@wood", "1400.00")

    # The rows nobody priced are as they were.
    for key in (("window", "vinyl"), ("window", "unknown"), ("kitchen_cabinet", "wood")):
        assert comparable(after[key][2]) == comparable(before[key][2]), key
    assert reasons(after[("window", "unknown")][0]).count(ASSUMED) == 1


async def test_correcting_the_material_prices_the_row_for_it(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, tmp_path: Path
) -> None:
    priced = priced_deps(deps, by_material_table(tmp_path))
    await add_windows(deps, analyzed)
    await activity_env.run(ProcessAssets(priced).run, process(analyzed))
    before = await rows(deps, analyzed.study_id, 1)
    await reject(
        priced,
        analyzed,
        activity_env,
        "components_review",
        1,
        ("component", before[("window", "aluminum")][0].component_id, {"material": "wood"}, "wood"),
        ("component", before[("window", None)][0].component_id, {"material": "vinyl"}, "vinyl"),
    )
    async with session_scope(deps.sessionmaker) as session:
        found = (
            await session.execute(
                select(Component.raw, Component.material, Asset, CostEstimate)
                .join(Asset, Asset.component_id == Component.id)
                .join(CostEstimate, CostEstimate.asset_id == Asset.id)
                .where(Asset.study_id == analyzed.study_id, Asset.revision == 2)
                .where(Component.label == "window")
            )
        ).all()
    by_count = {raw["count"]: (material, asset, cost) for raw, material, asset, cost in found}
    material, asset, cost = by_count[5]  # was aluminum: unpriced
    assert material == "wood" and (cost.unit_cost, cost.total) == (D("350.00"), D("1750.00"))
    assert cost.trail["base"]["row"] == "window@wood" and ROW_MISSING not in reasons(asset)
    material, asset, cost = by_count[3]  # had no material: assumed
    assert material == "vinyl" and (cost.unit_cost, cost.total) == (D("280.00"), D("840.00"))
    assert cost.trail["base"]["material_match"] == "material" and ASSUMED not in reasons(asset)


# --------------------------------------------------------------------------- a firm convention


async def test_a_firm_conventions_row_is_priced_by_its_material(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, tmp_path: Path
) -> None:
    """A convention decides the class of the firm's windows whatever they are made of (its
    key is the label's: CLASSIFICATION_CONVENTIONS.md section 9); the price still follows the
    component's material."""
    priced = priced_deps(deps, by_material_table(tmp_path))
    await add_windows(deps, analyzed)
    async with session_scope(deps.sessionmaker) as session:
        await ClassificationCacheRepository(session).put(
            analyzed.org_id,
            cache_key("window", None, None, "residential_rental", None),
            {"bucket": "y27_5", "category": "Windows", "section": "1250", "method": "manual"},
            source="approved_asset:test",
            study_id=analyzed.study_id,
            reviewer_id=analyzed.owner_id,
            approved_at=datetime(2026, 11, 30, tzinfo=UTC),
            rule_key="window",
            agrees_with_rules=True,
        )
    await activity_env.run(ProcessAssets(priced).run, process(analyzed))
    found = await rows(deps, analyzed.study_id, 1)
    for material, _ in WINDOWS:
        asset = found[("window", material)][0]
        assert asset.method is ClassificationMethod.CACHE and asset.convention is not None, material
    assert found[("window", "wood")][2].total == D("1400.00")
    assert found[("window", "wood")][2].trail["base"]["row"] == "window@wood"
    assert found[("window", "vinyl")][2].total == D("560.00")
    assert reasons(found[("window", None)][0]).count(ASSUMED) == 1
    assert found[("window", "aluminum")][2].total is None
    assert reasons(found[("window", "aluminum")][0]).count(ROW_MISSING) == 1
