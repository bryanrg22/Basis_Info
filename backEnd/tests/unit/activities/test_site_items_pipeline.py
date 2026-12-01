"""One site item seen in several photo groups is one row (EVAL_REPORT 119).

Live run 8: the property's one driveway was four rows and its one fence three, one per photo
group that shows it, each unpriced until measured; the engineer measured one and removed the
rest, and a removed row's photograph lost its link to the line. A made-up property here: a
driveway seen from the street, the front and the side, a fence seen from the rear and the side,
two patios, two porches, and the roof, siding, gutter and landscaping of the stub house.

* ``SITE_ITEMS=once`` (the default): the driveway and the fence are one row each, waiting for
  one measurement; the other rows are 0, cost $0.00, and name the row that carries them;
* the engineer's quantity on any row of the item is the one that counts, once, through later
  rejections;
* two real items: ``own_item`` splits a row off, two typed quantities both count, and clearing
  the split folds the row again;
* a patio and a porch are only suggested; ``same_item_as`` merges any two rows (a label the
  cost table has no row for included) and ``own_item`` declines;
* a removal, a rejection at every gate and a reopen keep the item and the engineer's links;
* ``per_group`` is the path before the setting, ``suggest`` folds nothing;
* the roof, siding, gutter and landscaping are written exactly as with the setting off.
"""

from __future__ import annotations

import json
import re
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from lifecycletest_support import SeededStudy
from sqlalchemy import select, update

from basis.activities import Deps
from basis.activities.apply_corrections import ApplyCorrections
from basis.activities.carry_revision import CarryRevision
from basis.activities.process_assets import ProcessAssets
from basis.api.schemas.outputs import CostTrailOut
from basis.db.models import Asset, Component, CostEstimate, Room, Study, Takeoff
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain import cost_trail, site_items
from basis.domain.renovations import StudyRenovations
from basis.workflow.contracts import (
    ApplyCorrectionsInput,
    CarryRevisionInput,
    CorrectionInput,
)
from tests.fixtures import fixture_path

from .conftest import Env
from .test_measure_drafts_pipeline import settings_for
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration

D = Decimal
ZERO = D("0.00")
# The made-up property: photo group -> the site labels its inventory lists.
PROPERTY: dict[str, tuple[str, ...]] = {
    "Street": ("driveway", "landscaping"),
    "Front": ("driveway", "porch", "roof", "siding", "gutter", "landscaping", "patio"),
    "Side": ("driveway", "fence", "roof", "siding", "porch"),
    "Rear": ("fence", "patio", "landscaping"),
}


def site_table(tmp_path: Path) -> Path:
    """The synthetic cost table with a driveway and a sidewalk per SF and a fence per LF (it
    prices a patio per SF and has no row for a porch)."""
    table = json.loads(fixture_path("cost_table.json").read_text())
    patio = table["rows"]["patio"]
    table["rows"]["driveway"] = {**patio, "description": "a driveway"}
    table["rows"]["sidewalk"] = {**patio, "description": "a sidewalk"}
    table["rows"]["fence"] = {
        **patio,
        "unit": "LF",
        "source_unit": "L.F.",
        "description": "a fence",
    }
    table["rows"]["siding"] = {**patio, "description": "siding"}
    table["rows"]["gutter"] = {
        **patio,
        "unit": "LF",
        "source_unit": "L.F.",
        "description": "a gutter",
    }
    table["rows"]["landscaping"] = {**patio, "description": "sod"}
    path = tmp_path / "site_cost_table.json"
    path.write_text(json.dumps(table))
    return path


Row = tuple[Asset, Takeoff, CostEstimate]


class Site:
    """The property and its revisions."""

    def __init__(
        self, deps: Deps, seeded: SeededStudy, env: Env, tmp_path: Path, **settings: Any
    ) -> None:
        self.base, self.seeded, self.env = deps, seeded, env
        self.table = site_table(tmp_path)
        self.deps = self.with_settings(**settings)
        self.revision = 1

    def with_settings(self, **settings: Any) -> Deps:
        return settings_for(self.base, cost_table_path=str(self.table), **settings)

    async def first(self, groups: dict[str, tuple[str, ...]] | None = None) -> dict[str, Row]:
        await seed_extraction(self.base, self.seeded, MEASURED_FIELDS)
        async with session_scope(self.base.sessionmaker) as session:
            repo = RoomRepository(session)
            for name, labels in (groups or PROPERTY).items():
                room, _ = await repo.get_or_create(
                    study_id=self.seeded.study_id,
                    revision=1,
                    name=name,
                    room_type="exterior",
                    source="stub",
                )
                for label in labels:
                    await repo.add_component(
                        study_id=self.seeded.study_id,
                        revision=1,
                        document_id=None,
                        room_id=room.id,
                        label=label,
                        material=None,
                        attachment=None,
                        confidence=0.9,
                        # The photo group rides on the row: a room with no photographs is
                        # not copied by a rejection, and the row's place is what is checked.
                        raw={"source": "vision", "count": 1, "group": name},
                    )
        await self.env.run(ProcessAssets(self.deps).run, process(self.seeded))
        return await self.rows()

    async def rows(self) -> dict[str, Row]:
        """``"<label>@<photo group>" -> (asset, takeoff, cost)`` of the current revision."""
        out: dict[str, Row] = {}
        async with session_scope(self.base.sessionmaker) as session:
            found = await session.execute(
                select(Component, Room.name, Asset, Takeoff, CostEstimate)
                .join(Asset, Asset.component_id == Component.id)
                .outerjoin(Room, Room.id == Component.room_id)
                .join(Takeoff, Takeoff.asset_id == Asset.id)
                .join(CostEstimate, CostEstimate.asset_id == Asset.id)
                .where(Asset.study_id == self.seeded.study_id, Asset.revision == self.revision)
            )
            for component, room, asset, takeoff, cost in found.tuples():
                group = (component.raw or {}).get("group") or room
                key = f"{component.label}@{group}"
                while key in out:  # the stub kitchen's floor is two rows of one room
                    key += "+"
                out[key] = (asset, takeoff, cost)
        return out

    async def reject(self, *corrections: CorrectionInput, stage: str = "assets_review") -> None:
        """A rejection at ``stage``: the next revision's components (no assets yet)."""
        self.env.with_info(activity_id=f"apply_corrections:{stage}:r{self.revision}")
        await self.env.run(
            ApplyCorrections(self.deps).run,
            ApplyCorrectionsInput(
                study_id=str(self.seeded.study_id),
                stage=stage,  # type: ignore[arg-type]
                from_revision=self.revision,
                to_revision=self.revision + 1,
                corrections=corrections,
            ),
        )
        self.revision += 1

    async def reopen(self, through: str = "components_review") -> None:
        """A reopen of the current revision at the gate ``through`` (``carry_revision``)."""
        self.env.with_info(activity_id=f"carry_revision:r{self.revision}")
        await self.env.run(
            CarryRevision(self.deps).run,
            CarryRevisionInput(
                study_id=str(self.seeded.study_id),
                from_revision=self.revision,
                to_revision=self.revision + 1,
                through=through,  # type: ignore[arg-type]
                reason="reopen",
                idempotency_key=f"k-carry-{self.revision}",
            ),
        )
        self.revision += 1

    async def build(self, *corrections: CorrectionInput) -> dict[str, Row]:
        await self.env.run(
            ProcessAssets(self.deps).run,
            process(self.seeded, revision=self.revision, corrections=corrections),
        )
        return await self.rows()

    async def correct(self, *corrections: CorrectionInput) -> dict[str, Row]:
        """An assets rejection with ``corrections``: the next revision's rows."""
        await self.reject(*corrections)
        return await self.build(*corrections)

    async def waiting(self) -> int:
        """How many site rows have no dollars: each is a row the report is withheld for (the
        result's ``unpriced`` blocker counts the rows whose cost has no total)."""
        return sum(
            c.total is None
            for key, (_, _, c) in (await self.rows()).items()
            if key.split("@")[0] in site_items.SITE_LABELS
        )


def asset_correction(row: Row, after: dict[str, Any], reason: str | None = None) -> CorrectionInput:
    return CorrectionInput(
        entity_type="asset", entity_id=str(row[0].id), after=after, reason=reason
    )


def removal(row: Row) -> CorrectionInput:
    return CorrectionInput(
        entity_type="component_remove",
        entity_id=str(row[0].component_id),
        after={},
        reason="Not part of the study.",
    )


def typed(quantity: float, unit: str) -> dict[str, Any]:
    return {"quantity": quantity, "quantity_unit": unit, "quantity_source": "tape, 2026-11-30"}


def of(rows: dict[str, Row], label: str) -> dict[str, Row]:
    return {k.split("@")[1]: v for k, v in rows.items() if k.startswith(f"{label}@")}


def carriers(rows: dict[str, Row], label: str) -> list[str]:
    """The photo groups whose row of ``label`` stands on its own (is no other row's item)."""
    return sorted(
        group
        for group, (_, takeoff, _) in of(rows, label).items()
        if "measured_with_asset" not in takeoff.inputs
    )


def folded_on(rows: dict[str, Row], label: str, group: str) -> Asset:
    """The row the ``label`` row of ``group`` is counted with."""
    _, takeoff, _ = of(rows, label)[group]
    host = takeoff.inputs["measured_with_asset"]
    return next(a for a, _, _ in rows.values() if str(a.id) == host)


# ------------------------------------------------------------------ one item, several groups


async def test_one_driveway_in_three_groups_is_one_row_waiting_for_one_measurement(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    drive = of(rows, "driveway")
    assert len(drive) == 3
    (carrier_group,) = carriers(rows, "driveway")
    carrier, carrier_t, carrier_c = drive[carrier_group]
    # The row that carries it is what a driveway row always was: a count, waiting.
    assert (carrier_t.quantity, carrier_t.unit) == (D("1.00"), "EA")
    assert "needs_measurement" in carrier_t.inputs and carrier_c.total is None
    assert carrier_c.trail["kind"] == "unpriced" and carrier_c.trail["priced_per"] == "SF"
    record = carrier_t.inputs[site_items.ITEM_INPUT]
    assert record["role"] == "carrier" and record["by"] == ["basis"]
    followers = {g: r for g, r in drive.items() if g != carrier_group}
    assert sorted(record["components"]) == sorted(
        str(a.component_id) for a, _, _ in followers.values()
    )
    for group, (asset, takeoff, cost) in followers.items():
        assert (takeoff.quantity, takeoff.unit) == (ZERO, "EA"), group
        assert takeoff.inputs["measured_with_asset"] == str(carrier.id)
        assert takeoff.formula == f"counted once per property: see asset {carrier.id}"
        assert takeoff.inputs[site_items.ITEM_INPUT] == {
            "role": "with",
            "asset": str(carrier.id),
            "component": str(carrier.component_id),
            "by": "basis",
            "rule": "once_per_property",
        }
        # No dollars of its own, and no question about them.
        assert (cost.total, cost.unit_cost) == (ZERO, None)
        assert cost.source_row == f"same item as asset {carrier.id}: its dollars are on that row"
        assert cost.trail["kind"] == "same_item" and cost.trail["total"] == "0.00"
        assert cost.trail["item"]["by"] == "basis"
        assert "cross:" not in (asset.review_reason or "")
        assert "needs_measurement" not in takeoff.inputs
    # The fence the same, on its own row; and every trail is one the API can serve.
    assert len(carriers(rows, "fence")) == 1 and len(of(rows, "fence")) == 2
    for _, _, cost in rows.values():
        CostTrailOut.model_validate(cost.trail)
        assert cost_trail.check(cost.trail) == []
    # Two rows wait for the engineer's tape (the driveway and the fence) and two for a price
    # (the porches: no cost row), not the seven that stood before.
    assert await site.waiting() == 2 + 2 + len(carriers(rows, "patio"))


@pytest.mark.parametrize("which", ["carrier", "another row"])
async def test_the_engineers_quantity_on_any_row_of_the_item_counts_once(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    which: str,  # noqa: F811
) -> None:
    """Whichever row the engineer measured, the driveway is that quantity, once, and stays so
    through later rejections (the invariant of the roof's two rows, EVAL_REPORT 110.6.1)."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (carrier_group,) = carriers(rows, "driveway")
    group = (
        carrier_group
        if which == "carrier"
        else next(g for g in of(rows, "driveway") if g != carrier_group)
    )
    rows = await site.correct(asset_correction(of(rows, "driveway")[group], typed(1200, "SF")))
    for _ in range(3):
        drive = of(rows, "driveway")
        assert carriers(rows, "driveway") == [group], f"revision {site.revision}"
        assert sorted(t.quantity for _, t, _ in drive.values()) == [ZERO, ZERO, D("1200.00")]
        assert {t.unit for _, t, _ in drive.values()} == {"SF"}
        _, measured, cost = drive[group]
        assert measured.inputs["quantity_source"] == "engineer" and cost.total is not None
        assert sum(c.total or ZERO for _, _, c in drive.values()) == cost.total
        assert sum("asset_correction" in t.inputs for _, t, _ in drive.values()) == 1
        # The other rows are the same driveway: no price per foot of their own to multiply.
        for other, (_, _, folded) in drive.items():
            if other != group:
                assert (folded.unit_cost, folded.total) == (None, ZERO), other
                assert folded.trail["kind"] == "same_item" and folded.trail["base"] is None
        rows = await site.correct()


# ------------------------------------------------------------------ two real items


async def test_own_item_splits_a_row_off_and_clearing_it_folds_the_row_again(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """A front and a back fence: the engineer says the second row is its own item."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (kept,) = carriers(rows, "fence")
    (other,) = [g for g in of(rows, "fence") if g != kept]
    rows = await site.correct(
        asset_correction(of(rows, "fence")[other], {"own_item": True}, "the back fence")
    )
    assert carriers(rows, "fence") == sorted([kept, other])
    _, split_t, split_c = of(rows, "fence")[other]
    assert (split_t.quantity, split_t.unit, split_c.total) == (D("1.00"), "EA", None)
    link = split_t.inputs[site_items.LINK_INPUT]
    assert link["own"] is True and link["reason"] == "the back fence" and link["revision"] == 2
    assert site_items.ITEM_INPUT not in split_t.inputs
    # It stands (a rejection that says nothing about it), each fence takes its own length...
    rows = await site.correct()
    assert carriers(rows, "fence") == sorted([kept, other])
    rows = await site.correct(
        asset_correction(of(rows, "fence")[kept], typed(60, "LF")),
        asset_correction(of(rows, "fence")[other], typed(58, "LF")),
    )
    assert sorted(t.quantity for _, t, _ in of(rows, "fence").values()) == [D("58.00"), D("60.00")]
    assert all(c.total is not None and c.total > 0 for _, _, c in of(rows, "fence").values())
    # ...and the split is the engineer's to undo: reset the row and it is Basis's again.
    rows = await site.correct(asset_correction(of(rows, "fence")[other], {"reset": True}))
    assert carriers(rows, "fence") == [kept]
    assert folded_on(rows, "fence", other).id == of(rows, "fence")[kept][0].id
    assert site_items.LINK_INPUT not in of(rows, "fence")[other][1].inputs


@pytest.mark.parametrize("clear", [{"own_item": False}, {"own_item": None}, {"same_item_as": None}])
async def test_a_split_cleared_before_it_was_measured_folds_again(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    clear: dict[str, Any],  # noqa: F811
) -> None:
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (kept,) = carriers(rows, "fence")
    (other,) = [g for g in of(rows, "fence") if g != kept]
    rows = await site.correct(asset_correction(of(rows, "fence")[other], {"own_item": True}))
    assert len(carriers(rows, "fence")) == 2
    rows = await site.correct(asset_correction(of(rows, "fence")[other], clear))
    # One fence again (which of two unmeasured rows carries it is the rows' order).
    assert len(carriers(rows, "fence")) == 1 and len(of(rows, "fence")) == 2
    for _, takeoff, _ in of(rows, "fence").values():
        assert site_items.LINK_INPUT not in takeoff.inputs


async def test_two_rows_the_engineer_measured_both_count_with_no_split_said(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Measuring two rows is how an engineer says two: neither quantity is dropped."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    drive = of(rows, "driveway")
    first, second, third = sorted(drive)
    rows = await site.correct(
        asset_correction(drive[first], typed(900, "SF")),
        asset_correction(drive[second], typed(400, "SF")),
    )
    for _ in range(2):
        got = {g: t.quantity for g, (_, t, _) in of(rows, "driveway").items()}
        assert got == {first: D("900.00"), second: D("400.00"), third: ZERO}
        assert carriers(rows, "driveway") == sorted([first, second])
        rows = await site.correct()


# ------------------------------------------------------------------ suggested, linked


async def test_a_patio_and_a_porch_are_suggested_never_folded(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    for label in ("patio", "porch"):
        found = of(rows, label)
        assert carriers(rows, label) == sorted(found), label
        named = [
            (g, t.inputs[site_items.SUGGESTED_INPUT], a)
            for g, (a, t, _) in found.items()
            if site_items.SUGGESTED_INPUT in t.inputs
        ]
        assert len(named) == 1, label
        group, suggestion, asset = named[0]
        (first,) = [a for g, (a, _, _) in found.items() if g != group]
        assert suggestion == {"asset": str(first.id), "component": str(first.component_id)}
        assert site_items.SUGGESTED_REASON in (asset.review_reason or "")
        assert site_items.SUGGESTED_REASON not in (first.review_reason or "")


async def test_the_engineer_confirms_a_suggestion_and_declines_another(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """One porch seen twice (no cost row: only a link can fold it), and two real patios."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()

    def suggested(label: str) -> tuple[str, Row]:
        return next(
            (g, r) for g, r in of(rows, label).items() if site_items.SUGGESTED_INPUT in r[1].inputs
        )

    porch_group, porch = suggested("porch")
    patio_group, patio = suggested("patio")
    waiting = await site.waiting()
    rows = await site.correct(
        asset_correction(
            porch, {"same_item_as": porch[1].inputs[site_items.SUGGESTED_INPUT]["asset"]}
        ),
        asset_correction(patio, {"own_item": True}),
    )
    for _ in range(2):
        (porch_kept,) = carriers(rows, "porch")
        host, host_t, host_c = of(rows, "porch")[porch_kept]
        asset, takeoff, cost = of(rows, "porch")[porch_group]
        assert takeoff.inputs["measured_with_asset"] == str(host.id)
        assert takeoff.formula == f"the same item, set by the engineer: see asset {host.id}"
        assert takeoff.inputs[site_items.ITEM_INPUT]["by"] == "engineer"
        assert takeoff.inputs[site_items.LINK_INPUT]["same_as_component"] == str(host.component_id)
        assert host_t.inputs[site_items.ITEM_INPUT]["by"] == ["engineer"]
        # The cost table has no porch row: the linked row is $0.00 and waits for nothing; the
        # row that carries the porch still waits for its price.
        assert (cost.total, cost.trail["kind"], host_c.total) == (ZERO, "same_item", None)
        assert site_items.SUGGESTED_REASON not in (asset.review_reason or "")
        # The patios are two: nothing is suggested any more, and both still wait.
        assert len(carriers(rows, "patio")) == 2
        for _, patio_t, _ in of(rows, "patio").values():
            assert site_items.SUGGESTED_INPUT not in patio_t.inputs
        assert of(rows, "patio")[patio_group][1].inputs[site_items.LINK_INPUT]["own"] is True
        assert await site.waiting() == waiting - 1  # the folded porch row
        rows = await site.correct()


async def test_a_link_sets_a_standing_quantity_aside_and_clearing_it_brings_it_back(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Two patios measured, then the engineer says the second is the first."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    first, second = sorted(of(rows, "patio"))
    rows = await site.correct(
        asset_correction(of(rows, "patio")[first], typed(200, "SF")),
        asset_correction(of(rows, "patio")[second], typed(150, "SF")),
    )
    assert sorted(t.quantity for _, t, _ in of(rows, "patio").values()) == [
        D("150.00"),
        D("200.00"),
    ]
    target = str(of(rows, "patio")[first][0].id)
    rows = await site.correct(asset_correction(of(rows, "patio")[second], {"same_item_as": target}))
    got = {g: t.quantity for g, (_, t, _) in of(rows, "patio").items()}
    assert got == {first: D("200.00"), second: ZERO}
    assert of(rows, "patio")[second][1].inputs[site_items.ITEM_INPUT]["quantity_set_aside"] is True
    rows = await site.correct(asset_correction(of(rows, "patio")[second], {"same_item_as": None}))
    got = {g: t.quantity for g, (_, t, _) in of(rows, "patio").items()}
    assert got == {first: D("200.00"), second: D("150.00")}


async def test_two_rows_of_any_label_can_be_linked_whatever_the_setting(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The second roof row of the stub house linked by hand under ``per_group``: the link is
    the engineer's, not the setting's."""
    site = Site(deps, analyzed, activity_env, tmp_path, site_items="per_group")
    rows = await site.first()
    drive = of(rows, "driveway")
    assert carriers(rows, "driveway") == sorted(drive)
    first, second, third = sorted(drive)
    rows = await site.correct(
        asset_correction(drive[second], {"same_item_as": str(drive[first][0].id)}),
        asset_correction(drive[third], {"same_item_as": str(drive[second][0].id)}),  # a chain
    )
    assert carriers(rows, "driveway") == [first]
    assert folded_on(rows, "driveway", third).id == of(rows, "driveway")[first][0].id


# ------------------------------------------------------------------ the settings


async def test_per_group_writes_every_row_as_before_the_setting(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Site(deps, analyzed, activity_env, tmp_path, site_items="per_group")
    rows = await site.first()
    for label in ("driveway", "fence", "patio", "porch"):
        for group, (asset, takeoff, cost) in of(rows, label).items():
            assert (takeoff.quantity, takeoff.unit, cost.total) == (D("1.00"), "EA", None), group
            assert not {
                "measured_with_asset",
                site_items.ITEM_INPUT,
                site_items.SUGGESTED_INPUT,
                site_items.LINK_INPUT,
            } & set(takeoff.inputs)
            assert site_items.SUGGESTED_REASON not in (asset.review_reason or "")
    assert await site.waiting() == 3 + 2 + 2 + 2


async def test_suggest_folds_nothing_and_names_the_first_row_on_the_others(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Site(deps, analyzed, activity_env, tmp_path, site_items="suggest")
    rows = await site.first()
    assert await site.waiting() == 3 + 2 + 2 + 2
    drive = of(rows, "driveway")
    assert carriers(rows, "driveway") == sorted(drive)
    named = {
        g: t.inputs[site_items.SUGGESTED_INPUT]["asset"]
        for g, (_, t, _) in drive.items()
        if site_items.SUGGESTED_INPUT in t.inputs
    }
    assert len(named) == 2 and len(set(named.values())) == 1
    (first,) = set(drive) - set(named)
    assert set(named.values()) == {str(drive[first][0].id)}


# ------------------------------------------------------------------ removal, gates, reopen


async def test_removing_a_folded_row_changes_nothing_else_and_removing_the_carrier_passes_it_on(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Which of the unmeasured rows carries the item follows the rows' order, which is not
    fixed between revisions (EVAL_REPORT 116.4): what is fixed is that there is one."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (kept,) = carriers(rows, "driveway")
    gone = next(g for g in sorted(of(rows, "driveway")) if g != kept)
    rows = await site.correct(removal(of(rows, "driveway")[gone]))
    assert len(of(rows, "driveway")) == 2 and gone not in of(rows, "driveway")
    (kept,) = carriers(rows, "driveway")
    (last,) = [g for g in of(rows, "driveway") if g != kept]
    assert folded_on(rows, "driveway", last).id == of(rows, "driveway")[kept][0].id
    # The carrier removed: the item is still one row, the one that is left.
    rows = await site.correct(removal(of(rows, "driveway")[kept]))
    assert list(of(rows, "driveway")) == [last] and carriers(rows, "driveway") == [last]
    _, takeoff, cost = of(rows, "driveway")[last]
    assert (takeoff.quantity, takeoff.unit, cost.total) == (D("1.00"), "EA", None)
    assert site_items.ITEM_INPUT not in takeoff.inputs


async def test_removing_the_measured_row_takes_its_measurement_and_the_item_waits_again(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """A removed row leaves nothing standing (EVAL_REPORT 114): the fence is not priced on a
    number whose row is gone, and it is never left out silently: it waits."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (kept,) = carriers(rows, "fence")
    (other,) = [g for g in of(rows, "fence") if g != kept]
    rows = await site.correct(asset_correction(of(rows, "fence")[kept], typed(118, "LF")))
    waiting = await site.waiting()
    rows = await site.correct(removal(of(rows, "fence")[kept]))
    _, takeoff, cost = of(rows, "fence")[other]
    assert list(of(rows, "fence")) == [other]
    assert (takeoff.quantity, takeoff.unit, cost.total) == (D("1.00"), "EA", None)
    assert await site.waiting() == waiting + 1


async def test_a_link_to_a_row_that_was_removed_goes_with_it(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    first, second = sorted(of(rows, "porch"))
    rows = await site.correct(
        asset_correction(
            of(rows, "porch")[second], {"same_item_as": str(of(rows, "porch")[first][0].id)}
        )
    )
    assert carriers(rows, "porch") == [first]
    rows = await site.correct(removal(of(rows, "porch")[first]))
    _, takeoff, cost = of(rows, "porch")[second]
    assert list(of(rows, "porch")) == [second]
    assert (takeoff.quantity, cost.total) == (D("1.00"), None)  # its own row again, waiting
    assert site_items.LINK_INPUT not in takeoff.inputs


async def settle(site: Site, rows: dict[str, Row]) -> dict[str, Row]:
    """The engineer's decisions on the property: the driveway measured on a row that was not
    the carrier, the fences split and measured, the porches linked."""
    (drive_kept,) = carriers(rows, "driveway")
    measured = next(g for g in sorted(of(rows, "driveway")) if g != drive_kept)
    (fence_kept,) = carriers(rows, "fence")
    (fence_other,) = [g for g in of(rows, "fence") if g != fence_kept]
    porch_first, porch_second = sorted(of(rows, "porch"))
    return await site.correct(
        asset_correction(of(rows, "driveway")[measured], typed(1200, "SF")),
        asset_correction(of(rows, "fence")[fence_kept], typed(60, "LF")),
        asset_correction(
            of(rows, "fence")[fence_other], {"own_item": True, **typed(58, "LF")}, "the back fence"
        ),
        asset_correction(
            of(rows, "porch")[porch_second],
            {"same_item_as": str(of(rows, "porch")[porch_first][0].id)},
        ),
    )


def state(rows: dict[str, Row], *, dollars: bool = True) -> dict[str, Any]:
    """What must not change between revisions: each site row's quantity, unit, dollars and
    whether it is another row's item (by photo group, not by id: ids are new every revision).
    Every pointer a row carries must name a row of the same revision."""
    by_id = {str(a.id): key for key, (a, _, _) in rows.items()}
    by_component = {str(a.component_id): key for key, (a, _, _) in rows.items()}
    out: dict[str, Any] = {}
    for key, (_, takeoff, cost) in sorted(rows.items()):
        inputs = takeoff.inputs
        host = inputs.get("measured_with_asset")
        if host is not None:
            assert host in by_id, f"{key} is counted with an asset of another revision"
            assert str(host) in takeoff.formula, key
        if key.split("@")[0] not in site_items.SITE_LABELS:
            continue
        item = inputs.get(site_items.ITEM_INPUT) or {}
        link = inputs.get(site_items.LINK_INPUT) or {}
        if item.get("role") == "with":
            assert by_id[item["asset"]] == by_component[item["component"]] == by_id[host], key
            assert cost.trail["item"]["asset"] == host and host in cost.source_row, key
            assert cost.trail["quantity"]["inputs"]["measured_with_asset"] == host, key
        if item.get("role") == "carrier":
            assert all(c in by_component for c in item["components"]), key
        if "same_as_component" in link:
            assert link["same_as_component"] in by_component, key
        out[key] = (
            takeoff.quantity,
            takeoff.unit,
            (cost.total if dollars else cost.total is None),
            by_id.get(str(host)),
            item.get("by"),
            by_component.get(link.get("same_as_component")),
            link.get("own"),
        )
    return out


@pytest.mark.parametrize("stage", ["components_review", "rooms_review", "appraisal_review"])
async def test_a_rejection_at_an_earlier_gate_keeps_the_items_and_the_links(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    stage: str,  # noqa: F811
) -> None:
    site = Site(deps, analyzed, activity_env, tmp_path)
    # An appraisal rejection reads the appraisal again (this test seeds no second reading), so
    # the prices move with the location factor; the quantities and the items must not.
    dollars = stage != "appraisal_review"
    before = state(await settle(site, await site.first()), dollars=dollars)
    assert sum(v[0] for k, v in before.items() if k.startswith("driveway@")) == D("1200.00")
    fences = sorted(v[0] for k, v in before.items() if k.startswith("fence@"))
    assert fences == [D("58.00"), D("60.00")]
    assert [v[4] for k, v in before.items() if k.startswith("porch@")].count("engineer") == 1
    await site.reject(stage=stage)
    await site.reject(stage=stage)  # twice: the rows are two copies back, no assets between
    assert state(await site.build(), dollars=dollars) == before
    assert state(await site.correct(), dollars=dollars) == before  # an assets rejection after


@pytest.mark.parametrize("through", ["components_review", "assets_review"])
async def test_a_reopen_keeps_the_items_and_the_links(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    through: str,  # noqa: F811
) -> None:
    site = Site(deps, analyzed, activity_env, tmp_path)
    before = state(await settle(site, await site.first()))
    await site.reopen(through)
    # At the assets gate the rows are copies (no asset is built again): each copy that is
    # counted with another row must name the copied row, not the old revision's.
    after = await site.rows() if through == "assets_review" else await site.build()
    assert state(after) == before
    assert state(await site.correct()) == before
    await site.reopen("assets_review")  # and a second reopen, of the rebuilt revision
    assert state(await site.rows()) == before


# ------------------------------------------------------------------ the regression


def snapshot(rows: dict[str, Row], labels: tuple[str, ...]) -> list[str]:
    """The rows of ``labels``, in full, as sorted texts. An asset id in a formula or a record
    is replaced by the label of the row it names (ids are new every revision, and which of two
    equal rows carries a shared quantity follows the rows' order: EVAL_REPORT 116.4)."""
    by_id = {str(a.id): key.split("@")[0] for key, (a, _, _) in rows.items()}

    def named(text: Any) -> Any:
        if not isinstance(text, str):
            return text
        return re.sub(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            lambda m: by_id.get(m.group(0), "?"),
            text,
        )

    out = []
    for key, (asset, takeoff, cost) in rows.items():
        label = key.split("@")[0]
        if label not in labels:
            continue
        inputs = {
            k: named(v)
            for k, v in sorted(takeoff.inputs.items())
            if k not in ("asset_correction", "carried_classification")
        }
        out.append(
            repr(
                (
                    label,
                    takeoff.quantity,
                    takeoff.unit,
                    named(takeoff.formula),
                    inputs,
                    cost.unit_cost,
                    cost.total,
                    named(cost.source_row),
                    cost.trail["kind"],
                    asset.bucket,
                    asset.review_reason,
                )
            )
        )
    return sorted(out)


async def test_the_roof_siding_gutter_and_landscaping_are_written_as_with_the_setting_off(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The same components built under ``per_group`` (revision 1) and under ``once`` and
    ``suggest`` (revisions 2 and 3, rejections that say nothing): the four labels that were
    already measured once per property are the same rows, to the formula and the cent, and so
    is every other row that is not a site label."""
    labels = ("roof", "siding", "gutter", "landscaping")
    site = Site(deps, analyzed, activity_env, tmp_path, site_items="per_group")
    rows = await site.first()
    before = snapshot(rows, labels)
    assert len(before) == 8 and {k.split("@")[0] for k in rows} >= set(labels)
    assert sorted(t.quantity for _, t, _ in of(rows, "roof").values())[0] == ZERO  # as today
    others = tuple(sorted({k.split("@")[0] for k in rows} - site_items.SITE_LABELS - set(labels)))
    rest = snapshot(rows, others)
    for mode in ("once", "suggest"):
        site.deps = site.with_settings(site_items=mode)
        rows = await site.correct()
        assert snapshot(rows, labels) == before, mode
        assert snapshot(rows, others) == rest, mode


async def test_a_property_with_one_row_per_site_label_is_untouched_by_the_default(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first({"Front": ("driveway", "fence", "patio", "porch", "sidewalk")})
    for _, takeoff, cost in rows.values():
        assert not {site_items.ITEM_INPUT, site_items.SUGGESTED_INPUT} & set(takeoff.inputs)
        assert cost.trail["kind"] != "same_item"


async def test_a_renovation_projects_driveway_is_not_the_acquisitions(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """A driveway in a photograph tagged after a project is the project's new driveway
    (EVAL_REPORT 102): Basis's rule folds neither it onto the acquisition's nor the
    acquisition's onto it."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    sid = analyzed.study_id
    async with session_scope(deps.sessionmaker) as session:
        photo, room = (
            await session.execute(
                select(Component.document_id, Component.room_id).where(
                    Component.study_id == sid,
                    Component.revision == 1,
                    Component.document_id.is_not(None),
                )
            )
        ).first()  # type: ignore[misc]
        await RoomRepository(session).add_component(
            study_id=sid,
            revision=1,
            document_id=photo,
            room_id=room,
            label="driveway",
            material=None,
            attachment=None,
            confidence=0.9,
            raw={"source": "vision", "count": 1, "group": "Project"},
        )
        doc = StudyRenovations.model_validate(
            {
                "projects": [
                    {
                        "key": "drive-2025",
                        "kind": "after_service",
                        "scope": "New driveway",
                        "work_start_date": "2025-03-03",
                        "placed_in_service_date": "2025-05-30",
                        "invoice_total": "1000.00",
                        "after_photos": [str(photo)],
                    }
                ]
            }
        )
        await session.execute(
            update(Study).where(Study.id == sid).values(renovations=doc, renovations_version=1)
        )
    rows = await site.first()
    drive = of(rows, "driveway")
    assert len(drive) == 4
    project, project_t, _ = drive["Project"]
    assert project_t.inputs["renovation_project"] == "drive-2025"
    assert not {"measured_with_asset", site_items.ITEM_INPUT} & set(project_t.inputs)
    assert (project_t.quantity, project_t.unit) == (D("1.00"), "EA")
    (kept,) = [g for g in carriers(rows, "driveway") if g != "Project"]
    for group in set(drive) - {"Project", kept}:
        assert folded_on(rows, "driveway", group).id == drive[kept][0].id != project.id


def test_a_same_item_trail_is_served_and_is_never_recomputed_as_a_price() -> None:
    trail = {
        "version": 1,
        "kind": "same_item",
        "quantity": {
            "value": "0.00",
            "unit": "SF",
            "formula": "counted once per property: see asset x",
            "method": "area",
            "inputs": {},
            "assumptions": [],
        },
        "base": None,
        "year": None,
        "location": None,
        "structure": None,
        "intake_version": None,
        "property_class": "residential_rental",
        "method": None,
        "cost_year": 2026,
        "location_factor": "1.000",
        "unit_cost": None,
        "total": "0.00",
        "rounding": cost_trail.SAME_ITEM_ROUNDING,
        "priced_per": None,
        "missing": None,
        "item": {
            "asset": str(uuid.uuid4()),
            "component": str(uuid.uuid4()),
            "by": "engineer",
            "rule": "same_item_as",
        },
    }
    out = CostTrailOut.model_validate(trail)
    assert out.item is not None and out.item.by == "engineer" and out.total == ZERO
    assert cost_trail.check(trail) == []
