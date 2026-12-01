"""One site item seen in several photo groups is one row (EVAL_REPORT 119).

Live run 8: the property's one driveway was four rows and its one fence three, one per photo
group that shows it, each unpriced until measured; the engineer measured one and removed the
rest, and a removed row's photograph lost its link to the line. A made-up property here: a
driveway seen from the street, the front and the side, a fence seen from the rear and the side,
two patios, two porches, and the roof, siding, gutter and landscaping of the stub house.

* ``SITE_ITEMS=suggest`` (the default): nothing is folded; a second row of a site label is
  flagged and names the first, and every row's quantity and dollars are what ``per_group``
  writes;
* ``once``: the driveway and the fence are one row each, waiting for one measurement; the
  other rows are 0, cost $0.00, and name the row that carries them; every fold is flagged on
  both rows, so a second fence nobody measured is never a silent $0.00;
* a row holding anything an engineer set (a quantity, a unit price, a class, an age) is never
  folded: it carries its item, and two such rows both stand (found in review before merge: a
  folded row's unit price was dropped with its dollars);
* two real items: ``own_item`` splits a row off, two typed quantities both count, and clearing
  the split folds the row again;
* a patio and a porch are only suggested; ``same_item_as`` merges any two rows (a label the
  cost table has no row for included) and ``own_item`` declines; a rules-table alias (a gate,
  a walkway) is not in the rule;
* a removal, a rejection at every gate, a reopen and a restore of an older revision keep the
  item and the engineer's links;
* ``per_group`` is the path before the setting;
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
from basis.activities.process_assets import MATERIAL_NOT_PRICED, ProcessAssets
from basis.api.schemas.outputs import CostTrailOut
from basis.db.enums import DocumentKind
from basis.db.models import (
    Asset,
    Component,
    Correction,
    CostEstimate,
    Room,
    Study,
    Takeoff,
)
from basis.db.repositories.document import DocumentRepository
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain import cost_trail, site_items
from basis.domain.costs import ENGINEER_MATERIAL_NOT_PRICED_REASON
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
        # Most of this file is about the fold, so ``once`` unless a test says otherwise;
        # ``site_items=None`` leaves the setting at its default (``suggest``).
        mode = settings.pop("site_items", "once")
        if mode is not None:
            settings["site_items"] = mode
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
                # A photograph of its own, as every real photo group has: a room with none
                # is not copied by a rejection, and a fold's flag names the room.
                photo = uuid.uuid4()
                await DocumentRepository(session).create(
                    study_id=self.seeded.study_id,
                    kind=DocumentKind.PHOTO,
                    filename=f"{name}.jpg",
                    content_type="image/jpeg",
                    size_bytes=10,
                    sha256=uuid.uuid4().hex * 2,
                    gcs_uri=f"gs://basis-local/studies/{self.seeded.study_id}/{photo}/file",
                    uploaded_by=None,
                    document_id=photo,
                )
                await repo.assign_photo(
                    study_id=self.seeded.study_id, document_id=photo, room_id=room.id, revision=1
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
        async with session_scope(self.base.sessionmaker) as session:
            # The rows the decision route stores: whether a row's material is an engineer's
            # is read from them (``ProvenanceResolver.material_set_by_engineer``).
            for correction in corrections:
                session.add(
                    Correction(
                        study_id=self.seeded.study_id,
                        entity_type=correction.entity_type,
                        entity_id=uuid.UUID(correction.entity_id),
                        revision=self.revision,
                        after=correction.after,
                        reason=correction.reason,
                        reviewer_id=self.seeded.owner_id,
                    )
                )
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

    async def restore(self, revision: int, through: str = "components_review") -> None:
        """Restore ``revision`` (an older one) as the next revision, through ``through``."""
        latest = self.revision
        self.env.with_info(activity_id=f"carry_revision:restore:r{revision}:{latest}")
        await self.env.run(
            CarryRevision(self.deps).run,
            CarryRevisionInput(
                study_id=str(self.seeded.study_id),
                from_revision=revision,
                to_revision=latest + 1,
                through=through,  # type: ignore[arg-type]
                reason="restore",
                idempotency_key=f"k-restore-{revision}-{latest}",
            ),
        )
        self.revision = latest + 1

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
        # No fold is silent: the folded row is flagged and names the row that carries it.
        assert asset.needs_review
        assert f"site:SAME_ITEM_FOLDED:{carrier_group}" in (asset.review_reason or "").split("; ")
    (flag,) = [r for r in (carrier.review_reason or "").split("; ") if r.startswith("site:")]
    assert flag.startswith("site:SAME_ITEM_CARRIER:")
    assert sorted(flag.split(":", 2)[2].split(", ")) == sorted(followers)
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


# ------------------------------------------------------------------ nothing silent


async def test_the_default_suggests_and_changes_no_row_or_dollar(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The same components under ``per_group`` (revision 1) and under the default (revision 2):
    every row's quantity, unit, formula and dollars are the same; the only difference is the
    flag and the name of the row each second row is probably the same item as."""
    assert deps.settings.site_items == "suggest"
    site = Site(deps, analyzed, activity_env, tmp_path, site_items="per_group")
    before = await site.first()
    site.deps = site.with_settings()  # the default
    after = await site.correct()

    def figures(rows: dict[str, Row]) -> list[tuple[Any, ...]]:
        """By label, not by photo group: which of two equal rows carries a once-measured
        quantity (the landscaping) follows the rows' order (EVAL_REPORT 116.4)."""
        return sorted(
            (key.split("@")[0], t.quantity, t.unit, c.unit_cost, c.total, c.trail["kind"], a.bucket)
            for key, (a, t, c) in rows.items()
        )

    assert figures(after) == figures(before)
    for label, labelled in (("driveway", 2), ("fence", 1), ("patio", 1), ("porch", 1)):
        named = [
            (a, t)
            for a, t, _ in of(after, label).values()
            if site_items.SUGGESTED_INPUT in t.inputs
        ]
        assert len(named) == labelled, label
        for asset, takeoff in named:
            assert site_items.SUGGESTED_REASON in (asset.review_reason or "").split("; ")
            assert "measured_with_asset" not in takeoff.inputs
            assert site_items.ITEM_INPUT not in takeoff.inputs
    assert await site.waiting() == 3 + 2 + 2 + 2  # every row still waits, as before


@pytest.mark.parametrize("mode", ["once", None], ids=["once", "the default"])
async def test_a_second_fence_nobody_measured_is_never_a_silent_zero(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    mode: str | None,  # noqa: F811
) -> None:
    """The front fence measured at 60 LF; the rear fence is another fence, not measured.
    Before the setting the rear row was unpriced and held the report. Under ``once`` it is
    folded at $0.00, so both rows say so in the needs-review list; under the default it still
    waits, flagged as probably the same fence."""
    site = Site(deps, analyzed, activity_env, tmp_path, site_items=mode)
    rows = await site.first()
    front, rear = sorted(of(rows, "fence"))
    rows = await site.correct(asset_correction(of(rows, "fence")[front], typed(60, "LF")))
    measured, measured_t, measured_c = of(rows, "fence")[front]
    other, other_t, other_c = of(rows, "fence")[rear]
    assert (measured_t.quantity, measured_t.unit) == (D("60.00"), "LF")
    assert measured_c.total is not None and measured_c.total > 0
    reasons = (other.review_reason or "").split("; ")
    if mode == "once":
        assert (other_t.quantity, other_c.total) == (ZERO, ZERO)
        assert other.needs_review and f"site:SAME_ITEM_FOLDED:{front}" in reasons
        assert f"site:SAME_ITEM_CARRIER:{rear}" in (measured.review_reason or "").split("; ")
        assert measured.needs_review
    else:
        assert (other_t.quantity, other_t.unit, other_c.total) == (D("1.00"), "EA", None)
        assert other.needs_review and site_items.SUGGESTED_REASON in reasons
        assert other_t.inputs[site_items.SUGGESTED_INPUT]["asset"] == str(measured.id)
        assert not [r for r in (measured.review_reason or "").split("; ") if r.startswith("site:")]


async def test_a_gate_and_a_walkway_are_not_the_fence_and_the_sidewalk(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The rules table classes a gate as a fence and a walkway as a sidewalk. The rule reads
    the row's own label: a counted gate is not a run of fence, and no photograph's row of the
    measurement carried either label (they come from an engineer's added row)."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first(
        {"Front": ("fence", "sidewalk"), "Rear": ("gate", "walkway", "fence", "sidewalk")}
    )
    assert len(carriers(rows, "fence")) == 1 and len(carriers(rows, "sidewalk")) == 1
    for label in ("gate", "walkway"):
        ((asset, takeoff, cost),) = of(rows, label).values()
        assert not {
            "measured_with_asset",
            site_items.ITEM_INPUT,
            site_items.SUGGESTED_INPUT,
        } & set(takeoff.inputs), label
        assert takeoff.quantity == D("1.00") and cost.trail["kind"] != "same_item"
        assert "site:" not in (asset.review_reason or "")


# ------------------------------------------------------------------ what an engineer set stands

PRICE = {"unit_cost": 8500, "unit_cost_source": "Paving contractor's invoice 1142"}


async def test_two_driveway_rows_the_engineer_priced_keep_their_dollars_when_the_rule_comes_on(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Found in review before merge. A study built under ``per_group``: two of three driveway
    rows priced by the engineer as lump sums (a unit price on the count of 1), 8,500.00 each.
    Its next revision under ``once`` wrote both at 0.00 (the rule protected only a quantity)
    and the driveway's dollars went from 17,000.00 to 0."""
    site = Site(deps, analyzed, activity_env, tmp_path, site_items="per_group")
    rows = await site.first()
    first, second, third = sorted(of(rows, "driveway"))
    rows = await site.correct(
        asset_correction(of(rows, "driveway")[first], PRICE, "priced from the invoice"),
        asset_correction(of(rows, "driveway")[second], PRICE, "priced from the invoice"),
    )

    def dollars(rows: dict[str, Row]) -> dict[str, Any]:
        return {g: c.total for g, (_, _, c) in of(rows, "driveway").items()}

    assert dollars(rows) == {first: D("8500.00"), second: D("8500.00"), third: None}
    for mode in ("once", "suggest", "once"):
        site.deps = site.with_settings(site_items=mode)
        rows = await site.correct()
        got = dollars(rows)
        assert (got[first], got[second]) == (D("8500.00"), D("8500.00")), mode
        assert sum(v or ZERO for v in got.values()) == D("17000.00"), mode
        for group in (first, second):
            _, takeoff, cost = of(rows, "driveway")[group]
            assert cost.trail["kind"] == "engineer_price" and takeoff.quantity == D("1.00")
            assert "measured_with_asset" not in takeoff.inputs
        # The row nobody touched is the one that folds (once) or is suggested (suggest).
        _, untouched, _ = of(rows, "driveway")[third]
        assert ("measured_with_asset" in untouched.inputs) == (mode == "once")


async def test_a_unit_price_put_on_a_folded_row_is_kept_and_the_row_carries(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Found in review before merge: under ``once`` a unit price on a folded driveway row was
    ignored on the next revision with no word, and when the carrier was measured it was priced
    at the cost table's rate. The priced row now carries the item, and its price is the one a
    later measurement of it is multiplied by."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (carrier,) = carriers(rows, "driveway")
    folded = next(g for g in sorted(of(rows, "driveway")) if g != carrier)
    price = {"unit_cost": 3.25, "unit_cost_source": "Asphalt, the cost book's line"}
    rows = await site.correct(asset_correction(of(rows, "driveway")[folded], price, "asphalt"))
    assert carriers(rows, "driveway") == [folded]
    _, takeoff, cost = of(rows, "driveway")[folded]
    assert (takeoff.quantity, cost.unit_cost, cost.total) == (D("1.00"), D("3.25"), D("3.25"))
    assert cost.trail["kind"] == "engineer_price"
    rows = await site.correct(asset_correction(of(rows, "driveway")[folded], typed(1200, "SF")))
    for _ in range(2):
        assert carriers(rows, "driveway") == [folded]
        _, takeoff, cost = of(rows, "driveway")[folded]
        assert (takeoff.quantity, cost.unit_cost) == (D("1200.00"), D("3.25"))
        assert cost.total == D("3900.00") and cost.trail["kind"] == "engineer_price"
        totals = [c.total for _, _, c in of(rows, "driveway").values()]
        assert sorted(totals) == [ZERO, ZERO, D("3900.00")]
        rows = await site.correct()


async def test_a_price_on_one_row_and_a_measurement_on_another_both_stand(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Two rows of one label each hold something an engineer set: neither is written at 0
    until the engineer says they are one item."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    first, second, third = sorted(of(rows, "driveway"))
    rows = await site.correct(
        asset_correction(of(rows, "driveway")[first], PRICE, "the apron, by invoice"),
        asset_correction(of(rows, "driveway")[second], typed(1200, "SF")),
    )
    for _ in range(2):
        drive = of(rows, "driveway")
        assert drive[first][2].total == D("8500.00")
        assert drive[second][1].quantity == D("1200.00") and drive[second][2].total > 0
        assert carriers(rows, "driveway") == sorted([first, second])
        assert folded_on(rows, "driveway", third).id in (drive[first][0].id, drive[second][0].id)
        rows = await site.correct()
    # The engineer says so: the priced row is the measured row's item. Its price is set
    # aside, on record, and comes back when the link is cleared.
    target = str(of(rows, "driveway")[second][0].id)
    rows = await site.correct(
        asset_correction(of(rows, "driveway")[first], {"same_item_as": target})
    )
    _, linked, cost = of(rows, "driveway")[first]
    assert (linked.quantity, cost.total) == (ZERO, ZERO)
    assert linked.inputs[site_items.ITEM_INPUT]["unit_price_set_aside"] is True
    assert (cost.unit_cost, cost.trail["kind"]) == (None, "same_item")  # not 8,500 x 0
    rows = await site.correct(asset_correction(of(rows, "driveway")[first], {"same_item_as": None}))
    assert of(rows, "driveway")[first][2].total == D("8500.00")


AGE = {
    "effective_age": 2,
    "economic_life": 20,
    "age_source": "engineer_inspection",
    "age_source_detail": "repaved in 2023, the owner's receipt",
}


@pytest.mark.parametrize(
    ("after", "reason"),
    [({"category": "Site paving (the engineer's)"}, None), (AGE, "repaved in 2023")],
    ids=["a class", "an age"],
)
async def test_a_class_or_an_age_on_a_folded_row_is_never_folded_away(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    after: dict[str, Any],
    reason: str | None,  # noqa: F811
) -> None:
    """The measured driveway carries the item; the engineer then corrects a folded row. That
    row is the engineer's now: it stands on its own (and waits for its measurement) and the
    measured row keeps its quantity."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (carrier,) = carriers(rows, "driveway")
    rows = await site.correct(asset_correction(of(rows, "driveway")[carrier], typed(1200, "SF")))
    corrected = next(g for g in sorted(of(rows, "driveway")) if g != carrier)
    assert "measured_with_asset" in of(rows, "driveway")[corrected][1].inputs
    rows = await site.correct(asset_correction(of(rows, "driveway")[corrected], after, reason))
    for _ in range(2):
        asset, takeoff, cost = of(rows, "driveway")[corrected]
        assert "measured_with_asset" not in takeoff.inputs
        assert (takeoff.quantity, takeoff.unit, cost.total) == (D("1.00"), "EA", None)
        if "category" in after:
            assert asset.category == after["category"]
        else:
            assert takeoff.inputs["component_age"]["effective_age"] == "2"
        assert of(rows, "driveway")[carrier][1].quantity == D("1200.00")
        assert carriers(rows, "driveway") == sorted([carrier, corrected])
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


@pytest.mark.parametrize("through", ["components_review", "assets_review"])
async def test_a_restore_of_an_older_revision_keeps_the_links_it_had(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    through: str,  # noqa: F811
) -> None:
    """Found in review before merge. Revision 2 splits the back fence off and links the
    porches; revision 3 undoes both. Restoring revision 2 starts revision 4 from revision 2's
    rows: its links are revision 2's, not revision 3's and not none. Read from the latest
    earlier revision with assets (3), the restored rows' lineage found nothing and every link
    was lost, the back fence folded at $0."""

    def linked(rows: dict[str, Row]) -> dict[str, Any]:
        """Every site row: the linked fence and porch rows, and the unmeasured driveway,
        whose carrying row is revision 2's too (the row that carried keeps the carry, read
        from the revision restored: EVAL_REPORT 118.11)."""
        return state(rows)

    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (fence_kept,) = carriers(rows, "fence")
    (fence_other,) = [g for g in of(rows, "fence") if g != fence_kept]
    porch_first, porch_second = sorted(of(rows, "porch"))
    rows = await site.correct(
        asset_correction(of(rows, "fence")[fence_other], {"own_item": True}, "the back fence"),
        asset_correction(
            of(rows, "porch")[porch_second],
            {"same_item_as": str(of(rows, "porch")[porch_first][0].id)},
        ),
    )
    second = linked(rows)
    assert carriers(rows, "fence") == sorted([fence_kept, fence_other])
    assert carriers(rows, "porch") == [porch_first]
    rows = await site.correct(
        asset_correction(of(rows, "fence")[fence_other], {"own_item": False}),
        asset_correction(of(rows, "porch")[porch_second], {"same_item_as": None}),
    )
    assert site.revision == 3 and len(carriers(rows, "fence")) == 1
    assert len(carriers(rows, "porch")) == 2
    await site.restore(2, through)
    assert site.revision == 4
    rows = await site.rows() if through == "assets_review" else await site.build()
    assert linked(rows) == second
    assert linked(await site.correct()) == second  # and it stands from there


async def test_a_link_between_a_projects_row_and_the_acquisitions_is_not_applied(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The decision route refuses it; reaching the activity (a photograph tagged after the
    link was set), it is no link: the project's driveway stays on the project's schedule."""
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
    rows = await site.first()
    (kept,) = carriers(rows, "driveway")
    target = str(of(rows, "driveway")[kept][0].id)
    async with session_scope(deps.sessionmaker) as session:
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
    rows = await site.correct(
        asset_correction(of(rows, "driveway")["Project"], {"same_item_as": target})
    )
    _, takeoff, _ = of(rows, "driveway")["Project"]
    assert takeoff.inputs["renovation_project"] == "drive-2025"
    assert not {"measured_with_asset", site_items.ITEM_INPUT} & set(takeoff.inputs)
    assert takeoff.quantity == D("1.00")


async def test_a_reprice_decides_the_folds_and_their_flags_again(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """A reprice carries every classification with its review reasons. A fold's flag is not a
    classification's: carried as written, a row that is no longer folded would still say it
    is. The reprice here runs with the setting changed to ``per_group``."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    flagged = [a for a, _, _ in of(rows, "driveway").values() if "site:" in (a.review_reason or "")]
    assert len(flagged) == 3  # the carrier and the two rows folded onto it
    site.deps = site.with_settings(site_items="per_group")
    again = CorrectionInput(
        entity_type="reprice", entity_id=str(analyzed.study_id), after={"fingerprint": "f" * 64}
    )
    rows = await site.correct(again)
    for label in ("driveway", "fence", "patio", "porch"):
        for group, (asset, takeoff, _) in of(rows, label).items():
            assert "site:" not in (asset.review_reason or ""), (label, group)
            assert "measured_with_asset" not in takeoff.inputs
            assert "carried_classification" in takeoff.inputs  # it was a reprice
    site.deps = site.with_settings(site_items="once")
    rows = await site.correct(again)
    flags = [
        r
        for a, _, _ in of(rows, "driveway").values()
        for r in (a.review_reason or "").split("; ")
        if r.startswith("site:")
    ]
    assert len(flags) == 3 and len(set(flags)) >= 2  # decided again, once each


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


# ------------------------------------------------- with the carry order (EVAL_REPORT 118)
#
# Main's carry order decides which row carries a quantity several rows share (the roof): a
# row the engineer decided something about, then the row that carried before, then the stable
# order. The same order picks the row that carries a site item, the engineer's link outranks
# it, and a row linked to a row that carries nothing lands on the row that does.


def material(row: Row, value: str | None) -> CorrectionInput:
    """A ``component`` correction of the row's material, as the components review sends it."""
    return CorrectionInput(
        entity_type="component", entity_id=str(row[0].component_id), after={"material": value}
    )


async def test_the_row_that_carries_a_site_item_is_the_same_in_every_revision(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Nothing of the engineer's on any driveway row: before the stable order the row that
    carried followed the ids, new in every revision (EVAL_REPORT 116.4). Now the row that
    carried keeps the carry through an assets rejection, a components rejection and a reopen;
    and an engineer's class on a folded row takes the carry from a row they said nothing
    about, and keeps it."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (carrier,) = carriers(rows, "driveway")
    before = state(rows)
    assert state(await site.correct()) == before
    await site.reject(stage="components_review")
    assert state(await site.build()) == before
    await site.reopen("components_review")
    rows = await site.build()
    assert state(rows) == before
    other = next(g for g in sorted(of(rows, "driveway")) if g != carrier)
    category = "Site paving (the engineer's)"
    rows = await site.correct(asset_correction(of(rows, "driveway")[other], {"category": category}))
    for _ in range(2):
        assert carriers(rows, "driveway") == [other]
        assert of(rows, "driveway")[other][0].category == category
        assert folded_on(rows, "driveway", carrier).id == of(rows, "driveway")[other][0].id
        rows = await site.correct()


async def test_a_link_to_a_row_another_row_carries_lands_on_the_carrying_row(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Both rules on one row. The roof is one quantity two rows share: one carries it, the
    other is 0 and names it. The engineer says a third row is the same item as the row that
    carries nothing. A row naming a row at 0 would print as a line of its own at $0.00, so
    the linked row names the row that carries, which lists it; the named row is unchanged."""
    site = Site(deps, analyzed, activity_env, tmp_path, site_items=None)
    rows = await site.first()
    (kept,) = carriers(rows, "roof")
    (shared,) = [g for g in of(rows, "roof") if g != kept]
    roof_total = of(rows, "roof")[kept][2].total
    assert roof_total is not None and roof_total > 0
    link = asset_correction(
        of(rows, "porch")["Side"], {"same_item_as": str(of(rows, "roof")[shared][0].id)}
    )
    rows = await site.correct(link)
    for step in ("built", "rejected again", "reopened at the assets review"):
        carrying, carrying_t, carrying_c = of(rows, "roof")[kept]
        _, named_t, named_c = of(rows, "roof")[shared]
        linked, linked_t, linked_c = of(rows, "porch")["Side"]
        host = str(carrying.id)
        assert linked_t.inputs["measured_with_asset"] == host, step
        assert linked_t.inputs[site_items.ITEM_INPUT] == {
            "role": "with",
            "asset": host,
            "component": str(carrying.component_id),
            "by": "engineer",
            "rule": site_items.RULE_LINK,
        }, step
        assert (linked_t.quantity, linked_c.total, linked_c.trail["kind"]) == (
            ZERO,
            ZERO,
            "same_item",
        ), step
        assert linked_c.trail["item"]["asset"] == host and host in linked_c.source_row, step
        # The row named is the second roof row it was: 0, naming the row that carries.
        assert named_t.inputs["measured_with_asset"] == host, step
        assert site_items.ITEM_INPUT not in named_t.inputs and named_c.total == ZERO, step
        # The row that carries the roof says which row was folded into it, and its dollars
        # are the roof's, unchanged.
        record = {
            "role": "carrier",
            "components": [str(linked.component_id)],
            "by": ["engineer"],
        }
        assert carrying_t.inputs[site_items.ITEM_INPUT] == record, step
        assert carrying_c.trail["quantity"]["inputs"][site_items.ITEM_INPUT] == record, step
        assert carrying_c.total == roof_total, step
        if step == "built":
            rows = await site.correct()
        elif step == "rejected again":
            await site.reopen("assets_review")
            rows = await site.rows()


async def test_the_engineers_link_outranks_the_carry_order(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The row that carries the roof is linked to the other roof row: the engineer said it
    is that row's item, so the other row carries the roof (its quantity and its dollars, once)
    though the first carried before. Cleared, the roof is still one row's."""
    site = Site(deps, analyzed, activity_env, tmp_path, site_items=None)
    rows = await site.first()
    (kept,) = carriers(rows, "roof")
    (other,) = [g for g in of(rows, "roof") if g != kept]
    _, roof_t, roof_c = of(rows, "roof")[kept]
    rows = await site.correct(
        asset_correction(
            of(rows, "roof")[kept], {"same_item_as": str(of(rows, "roof")[other][0].id)}
        )
    )
    for _ in range(2):
        assert carriers(rows, "roof") == [other]
        _, now_t, now_c = of(rows, "roof")[other]
        assert (now_t.quantity, now_t.unit, now_c.total) == (
            roof_t.quantity,
            roof_t.unit,
            roof_c.total,
        )
        _, folded_t, folded_c = of(rows, "roof")[kept]
        assert (folded_t.quantity, folded_c.total, folded_c.unit_cost) == (ZERO, ZERO, None)
        assert folded_t.inputs[site_items.ITEM_INPUT]["by"] == "engineer"
        assert folded_c.trail["kind"] == "same_item"
        rows = await site.correct()  # and it stands, with nothing more said
    rows = await site.correct(asset_correction(of(rows, "roof")[kept], {"same_item_as": None}))
    # Cleared: the roof is a shared quantity again, on the row that carried it last.
    assert carriers(rows, "roof") == [other]
    assert of(rows, "roof")[other][2].total == roof_c.total
    _, cleared_t, cleared_c = of(rows, "roof")[kept]
    assert site_items.ITEM_INPUT not in cleared_t.inputs and cleared_c.trail["kind"] != "same_item"
    assert (cleared_t.quantity, cleared_c.total) == (ZERO, ZERO)


async def test_an_engineers_material_brings_the_carry_of_a_site_item(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The cost table prices a row by its material (EVAL_REPORT 117), so an engineer's
    material is a decision about the item's dollars, as it is for a shared quantity (118.9):
    the row carries the driveway, the others fold onto it, and nothing is flagged. A second
    row with an engineer's material stands beside it (Basis folds no row an engineer decided
    something about); the row that carried still carries the row nobody touched."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (first,) = carriers(rows, "driveway")
    said, untouched = (g for g in sorted(of(rows, "driveway")) if g != first)
    await site.reject(material(of(rows, "driveway")[said], "concrete"), stage="components_review")
    rows = await site.build()
    assert carriers(rows, "driveway") == [said]
    for group in (first, untouched):
        assert folded_on(rows, "driveway", group).id == of(rows, "driveway")[said][0].id
    for asset, takeoff, _ in of(rows, "driveway").values():
        assert ENGINEER_MATERIAL_NOT_PRICED_REASON not in (asset.review_reason or "")
        assert MATERIAL_NOT_PRICED not in takeoff.inputs
    await site.reject(material(of(rows, "driveway")[first], "asphalt"), stage="components_review")
    rows = await site.build()
    assert carriers(rows, "driveway") == sorted([first, said])
    assert folded_on(rows, "driveway", untouched).id == of(rows, "driveway")[said][0].id
    for asset, _, _ in of(rows, "driveway").values():
        assert ENGINEER_MATERIAL_NOT_PRICED_REASON not in (asset.review_reason or "")


async def test_an_engineers_material_on_a_row_they_fold_is_flagged_on_both_rows(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Two driveway rows hold an engineer's material, concrete and asphalt; the engineer
    then says the asphalt row is the concrete row's item. The driveway is priced and printed
    as the carrying row's material, so the asphalt the engineer set is not the one priced:
    both rows are flagged and each names the other (BASIS-COST-010), as for a shared
    quantity. The flag goes when the materials agree."""
    site = Site(deps, analyzed, activity_env, tmp_path)
    rows = await site.first()
    (first,) = carriers(rows, "driveway")
    said = next(g for g in sorted(of(rows, "driveway")) if g != first)
    await site.reject(
        material(of(rows, "driveway")[said], "concrete"),
        material(of(rows, "driveway")[first], "asphalt"),
        stage="components_review",
    )
    rows = await site.build()
    assert carriers(rows, "driveway") == sorted([first, said])
    rows = await site.correct(
        asset_correction(
            of(rows, "driveway")[first], {"same_item_as": str(of(rows, "driveway")[said][0].id)}
        )
    )
    for _ in range(2):
        folded, folded_t, folded_c = of(rows, "driveway")[first]
        carrying, carrying_t, carrying_c = of(rows, "driveway")[said]
        assert folded_t.inputs["measured_with_asset"] == str(carrying.id)
        assert folded_t.inputs[site_items.ITEM_INPUT]["by"] == "engineer"
        assert (folded_c.total, folded_c.trail["kind"]) == (ZERO, "same_item")
        for asset in (folded, carrying):
            assert ENGINEER_MATERIAL_NOT_PRICED_REASON in (asset.review_reason or "").split("; ")
            assert asset.needs_review
        assert folded_t.inputs[MATERIAL_NOT_PRICED] == (
            "An engineer set this row's material to asphalt. The item's quantity is carried "
            f'by the row in "{said}", so the item is priced and printed as concrete, that '
            "row's material."
        )
        assert carrying_t.inputs[MATERIAL_NOT_PRICED] == (
            f'An engineer set this item\'s material to asphalt on the row in "{first}". The '
            "quantity is carried by this row, so the item is priced and printed as concrete, "
            "this row's material."
        )
        words = carrying_c.trail["quantity"]["inputs"]
        assert words[MATERIAL_NOT_PRICED] == carrying_t.inputs[MATERIAL_NOT_PRICED]
        assert words[site_items.ITEM_INPUT] == carrying_t.inputs[site_items.ITEM_INPUT]
        rows = await site.correct()
    await site.reject(material(of(rows, "driveway")[first], "concrete"), stage="components_review")
    rows = await site.build()
    for asset, takeoff, _ in of(rows, "driveway").values():
        assert ENGINEER_MATERIAL_NOT_PRICED_REASON not in (asset.review_reason or "")
        assert MATERIAL_NOT_PRICED not in takeoff.inputs
    assert carriers(rows, "driveway") == [said]


async def test_row_order_id_reads_no_engineers_material_so_the_row_folds_unflagged(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """``ROW_ORDER=id`` is the order before the carry order and reads no engineer's material
    (for a shared quantity either, EVAL_REPORT 118): under it and ``once`` a row whose
    material the engineer set is folded as any other, with the fold's own flags and no
    material flag. Pinned so the two settings together are a known path, not a surprise."""
    site = Site(deps, analyzed, activity_env, tmp_path, row_order="id")
    rows = await site.first()
    (first,) = carriers(rows, "driveway")
    said = next(g for g in sorted(of(rows, "driveway")) if g != first)
    await site.reject(material(of(rows, "driveway")[said], "concrete"), stage="components_review")
    rows = await site.build()
    assert len(carriers(rows, "driveway")) == 1
    for asset, takeoff, _ in of(rows, "driveway").values():
        assert ENGINEER_MATERIAL_NOT_PRICED_REASON not in (asset.review_reason or "")
        folded = "measured_with_asset" in takeoff.inputs
        assert (site_items.FOLDED_REASON in (asset.review_reason or "")) is folded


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
