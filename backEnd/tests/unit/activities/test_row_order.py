"""Two revisions with the same content have the same rows in the same order (EVAL_REPORT 118;
``basis.domain.row_order``, ``ROW_ORDER``).

Found on live run 8: revisions 8 and 9 were signed with nothing changed between them and 19
rows differed, because every revision copies its components under new, random ids and a tie
in a sort was broken by the id. A house built to tie (three roofs and three wall finishes that
share one quantity, pairs of rows with equal prices, lines equal but for their quantity) goes
through every way a revision is carried forward with no change:

* an assets rejection with no corrections, a components rejection with no corrections, a
  reopen at the components review and a reopen at the assets review each give, row by row
  through the lineage, the same quantity, unit, price and carrying row, the same order in the
  export and the allocation, and the same cents;
* ``build_report`` on the two exports gives equal lines apart from the asset ids;
* an engineer's typed quantity on another row still takes the carry, and keeps it;
* the material printed for a quantity several rows share is the rows', an engineer's first;
* a first revision is priced the same in either order, and ``ROW_ORDER=id`` records nothing
  and orders as before.

Ids are random, so a test that only ran the pipeline twice would pass by luck half the time on
the old code. Here each new revision's component ids are rewritten before its assets are
built so that id order is the exact reverse of the revision before
(:func:`reverse_ids`): by id, every tie falls the other way, every time.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fixtures import fixture_path
from lifecycletest_support import SeededStudy, intake_document, seed_run, seed_study, set_intake
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basis.activities import Deps
from basis.activities.apply_corrections import ApplyCorrections
from basis.activities.carry_revision import CarryRevision
from basis.activities.export_report import build_export
from basis.activities.process_assets import (
    CARRIED_CLASSIFICATION,
    MATERIAL_NOT_PRICED,
    PRICING_REASON_PREFIXES,
    ProcessAssets,
)
from basis.db.models import Asset, Component, Correction, CostEstimate, Room, Takeoff
from basis.db.repositories.asset import AssetRepository
from basis.db.repositories.lineage import component_roots, room_roots
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain import row_order
from basis.domain.costs import ENGINEER_MATERIAL_NOT_PRICED_REASON as NOT_PRICED
from basis.evidence.result import compute_result, load_result_inputs, load_schedule
from basis.report.model import ReportError, StudyReport, build_report
from basis.storage import LocalStorage
from basis.vision.rooms import ROOM_INVENTORY_SOURCE
from basis.workflow.contracts import (
    ApplyCorrectionsInput,
    CarryRevisionInput,
    CorrectionInput,
    ProcessAssetsInput,
)

from .conftest import Env
from .test_measure_drafts_pipeline import settings_for
from .test_process_assets import (
    MEASURED_FIELDS,
    STRUCTURE_FIELDS,
    process,
    reprice,
    seed_extraction,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def seeded(
    sessionmaker: async_sessionmaker[AsyncSession], storage: LocalStorage
) -> SeededStudy:
    """The activity tests' study, with the tying house's eight photographs."""
    study = await seed_study(sessionmaker, photos=PHOTOS, storage=storage)
    await seed_run(sessionmaker, study.study_id)
    return study


@pytest.fixture
def table(tmp_path: Path) -> Path:
    """The synthetic cost table with a row for each small system the structure model writes,
    so every row of the house is priced and its report is produced."""
    document = json.loads(fixture_path("cost_table.json").read_text())
    rows = document["rows"]
    for label, unit in (
        ("fire_alarm_system", "EA"),
        ("data_cabling", "EA"),
        ("access_control", "EA"),
        ("site_utilities", "LF"),
    ):
        rows[label] = {
            **rows["light_fixture"],
            "unit": unit,
            "source_unit": unit,
            "source": f"synthetic 28-{len(rows):04d}, p. 7",
            "description": label.replace("_", " "),
        }
    path = tmp_path / "cost_table.json"
    path.write_text(json.dumps(document))
    return path


MakeHouse = Callable[..., "House"]


@pytest.fixture
def make_house(deps: Deps, seeded: SeededStudy, activity_env: Env, table: Path) -> MakeHouse:
    def make(study: SeededStudy | None = None, **settings: Any) -> House:
        return House(deps, study or seeded, activity_env, table, **settings)

    return make


D = Decimal
# One photograph or two per room: a room with none is not carried into the next revision.
PHOTOS = (
    "Kitchen photo 1.jpg",
    "Kitchen photo 2.jpg",
    "Bathroom photo 1.jpg",
    "Bedroom photo 1.jpg",
    "Bedroom photo 2.jpg",
    "Front photo 1.jpg",
    "Rear photo 1.jpg",
    "Side photo 1.jpg",
)
# The Front, Rear and Side roof rows' materials unless a test says otherwise.
ROOFS = ("asphalt_shingle", "metal", "asphalt_shingle")
# What a row is, whatever its ids: compared between a row and the row it was copied from.
SAME = ("label", "material", "room", "quantity", "unit", "formula", "unit_cost", "total", "bucket")


class House:
    """The tying house and its revisions."""

    def __init__(
        self, deps: Deps, seeded: SeededStudy, env: Env, table: Path, **settings: Any
    ) -> None:
        self.base, self.seeded, self.env = deps, seeded, env
        self.deps = settings_for(deps, **{"cost_table_path": str(table), **settings})
        self.sid = seeded.study_id
        self.revision = 1
        # A price the structure model reconciles to (the appraisal's cost new less its
        # depreciation, plus the land), and a cost year the released book has: the report is
        # produced, with the last cents of the allocation to place.
        self.intake = intake_document(
            purchase_price="330000.00", placed_in_service_date="2020-05-01"
        )

    async def first(
        self, *, against_the_key: bool = False, roofs: tuple[str, str, str] = ROOFS
    ) -> list[dict[str, Any]]:
        """Revision 1, with the Front, Rear and Side roof rows read as ``roofs``."""
        await self.seed(against_the_key=against_the_key, roofs=roofs)
        await self.env.run(ProcessAssets(self.deps).run, self.process())
        return await self.rows()

    async def seed(
        self, *, against_the_key: bool = False, roofs: tuple[str, str, str] = ROOFS
    ) -> None:
        """Everything revision 1's assets are built from, and no asset."""
        await seed_extraction(self.base, self.seeded, {**MEASURED_FIELDS, **STRUCTURE_FIELDS})
        await set_intake(self.base.sessionmaker, self.sid, self.intake)
        await build_rows(self.base, self.seeded, roofs)
        if against_the_key:
            await ids_against_the_key(self.base, self.sid)

    def set(self, **settings: Any) -> None:
        """Change the settings from the next revision on (a deploy between two revisions)."""
        table = self.deps.settings.cost_table_path
        self.deps = settings_for(self.deps, cost_table_path=table, **settings)

    def process(self, *corrections: CorrectionInput) -> ProcessAssetsInput:
        return process(
            self.seeded,
            revision=self.revision,
            corrections=corrections,
            key=f"k-assets-{self.sid}-{self.revision}",
        )

    async def reject(
        self, stage: str, *corrections: CorrectionInput, reverse: bool = True
    ) -> list[dict[str, Any]]:
        """A rejection at ``stage`` with ``corrections`` (none: nothing changed)."""
        self.env.with_info(activity_id=f"apply_corrections:{stage}:r{self.revision}")
        async with session_scope(self.base.sessionmaker) as session:
            # The rows the decision route stores: what the provenance of a row is read from.
            for correction in corrections:
                session.add(
                    Correction(
                        study_id=self.sid,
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
                study_id=str(self.sid),
                stage=stage,  # type: ignore[arg-type]
                from_revision=self.revision,
                to_revision=self.revision + 1,
                corrections=corrections,
            ),
        )
        self.revision += 1
        if reverse:
            await reverse_ids(self.base, self.sid, self.revision)
        asset_corrections = corrections if stage == "assets_review" else ()
        await self.env.run(ProcessAssets(self.deps).run, self.process(*asset_corrections))
        return await self.rows()

    async def reopen(self, through: str) -> list[dict[str, Any]]:
        """A reopen at the gate ``through``: the rows are carried, the assets too at the
        assets review and built again below it."""
        self.env.with_info(activity_id=f"carry_revision:r{self.revision}")
        await self.env.run(
            CarryRevision(self.deps).run,
            CarryRevisionInput(
                study_id=str(self.sid),
                from_revision=self.revision,
                to_revision=self.revision + 1,
                through=through,  # type: ignore[arg-type]
                reason="reopen",
                idempotency_key=f"k-carry-{self.revision}",
            ),
        )
        self.revision += 1
        if through != "assets_review":
            await reverse_ids(self.base, self.sid, self.revision)
            await self.env.run(ProcessAssets(self.deps).run, self.process())
        return await self.rows()

    async def reprice(self) -> list[dict[str, Any]]:
        """A reprice (``POST .../assets/reprice``): the next revision's rows are copies and
        every asset the engineer did not correct keeps its classification from this one."""
        self.env.with_info(activity_id=f"apply_corrections:reprice:r{self.revision}")
        await self.env.run(
            ApplyCorrections(self.deps).run,
            ApplyCorrectionsInput(
                study_id=str(self.sid),
                stage="assets_review",
                from_revision=self.revision,
                to_revision=self.revision + 1,
                corrections=(),
            ),
        )
        self.revision += 1
        await reverse_ids(self.base, self.sid, self.revision)
        await self.env.run(ProcessAssets(self.deps).run, self.process(reprice(self.sid)))
        return await self.rows()

    async def restore(self, revision: int) -> list[dict[str, Any]]:
        """Restore ``revision`` as the next one, through the components gate as the API's
        restore of a revision that got that far does: its rows are copied and its assets
        built again."""
        self.env.with_info(activity_id=f"carry_revision:restore:r{self.revision}")
        await self.env.run(
            CarryRevision(self.deps).run,
            CarryRevisionInput(
                study_id=str(self.sid),
                from_revision=revision,
                to_revision=self.revision + 1,
                through="components_review",
                reason="restore",
                idempotency_key=f"k-restore-{revision}-to-{self.revision + 1}",
            ),
        )
        self.revision += 1
        await reverse_ids(self.base, self.sid, self.revision)
        await self.env.run(ProcessAssets(self.deps).run, self.process())
        return await self.rows()

    async def rows(self, revision: int | None = None) -> list[dict[str, Any]]:
        return await rows_of(self.base, self.sid, revision or self.revision)

    async def export(self, revision: int | None = None) -> dict[str, Any]:
        async with session_scope(self.base.sessionmaker) as session:
            files = await build_export(
                session, self.sid, revision or self.revision, settings=self.deps.settings
            )
        document: dict[str, Any] = json.loads(files.json)
        return document

    async def allocation(self, revision: int | None = None) -> dict[str, tuple[D, int]]:
        """``{asset id: (allocated, rounding cents)}`` as ``GET .../result`` computes it."""
        at = revision or self.revision
        async with session_scope(self.base.sessionmaker) as session:
            schedule = await load_schedule(session, self.sid, at)
            structure, pricing = await load_result_inputs(
                session, self.sid, at, self.intake, 1, self.deps.settings
            )
        result = compute_result(schedule, self.intake, at, structure, pricing)
        assert result.blockers == [], [b.code for b in result.blockers]
        assert result.allocation is not None, result.missing
        return {str(a.asset_id): (a.allocated, a.rounding_cents) for a in result.allocation.assets}


async def build_rows(deps: Deps, seeded: SeededStudy, roofs: tuple[str, str, str] = ROOFS) -> None:
    """Rooms and inventory rows that tie in every way live run 8 did, every one priced by the
    synthetic cost table:

    * three ``roof`` rows, one per exterior room, sharing the property's one roof area, read
      as ``roofs`` (two as asphalt shingle and one as metal unless a test says otherwise);
    * three identical ``wall_finish`` rows in the kitchen sharing the room's one wall area
      (equal in everything: only their lineage tells them apart);
    * two ``window`` rows in the kitchen equal but for their count (5 and 2);
    * pairs of rows with one price: an ``interior_door`` twice in the kitchen, a
      ``light_fixture`` in each of four rooms, a ``kitchen_cabinet`` in each bedroom;
    * two rooms named Bedroom, on floors 1 and 2.
    """
    k1, k2, b1, upstairs, downstairs, front, rear, side = (str(p) for p in seeded.photo_ids)
    names = {str(p): name for p, name in zip(seeded.photo_ids, PHOTOS, strict=True)}
    async with session_scope(deps.sessionmaker) as session:
        repo = RoomRepository(session)

        async def room(name: str, room_type: str, floor: str | None, photos: list[str]) -> Room:
            made = await repo.create(
                study_id=seeded.study_id,
                revision=1,
                name=name,
                room_type=room_type,
                floor=floor,
                source="stub",
            )
            for photo in photos:
                await repo.assign_photo(
                    study_id=seeded.study_id,
                    document_id=uuid.UUID(photo),
                    room_id=made.id,
                    revision=1,
                )
            return made

        async def row(
            where: Room, label: str, count: int, material: str | None, photos: list[str]
        ) -> None:
            await repo.add_component(
                study_id=seeded.study_id,
                revision=1,
                document_id=None,
                room_id=where.id,
                label=label,
                material=material,
                attachment="permanent",
                confidence=0.9,
                # As ``reconcile_rooms`` writes them: the room's photographs by document id,
                # the photographs the object was seen in by file name.
                raw={
                    "source": ROOM_INVENTORY_SOURCE,
                    "count": count,
                    "photos": photos,
                    "seen_in": [names[p] for p in photos[:1]],
                },
            )

        kitchen = await room("Kitchen", "kitchen", "1", [k1, k2])
        bath = await room("Bath", "bathroom", "1", [b1])
        upper = await room("Bedroom", "bedroom", "2", [upstairs])
        lower = await room("Bedroom", "bedroom", "1", [downstairs])
        outside = [
            (await room(name, "exterior", None, [photo]), photo)
            for name, photo in (("Front", front), ("Rear", rear), ("Side", side))
        ]
        for (where, photo), material in zip(outside, roofs, strict=True):
            await row(where, "roof", 1, material, [photo])
        for _ in range(3):
            await row(kitchen, "wall_finish", 1, "paint", [k1, k2])
        await row(kitchen, "window", 5, "vinyl", [k1, k2])
        await row(kitchen, "window", 2, "vinyl", [k1, k2])
        for _ in range(2):
            await row(kitchen, "interior_door", 1, "wood", [k1, k2])
        for where, photos in (
            (kitchen, [k1, k2]),
            (bath, [b1]),
            (upper, [upstairs]),
            (lower, [downstairs]),
        ):
            await row(where, "light_fixture", 3, None, photos)
        for where, photo in ((upper, upstairs), (lower, downstairs)):
            await row(where, "kitchen_cabinet", 1, "wood", [photo])
        await row(bath, "wall_finish", 1, "paint", [b1])


async def rows_of(deps: Deps, study_id: uuid.UUID, revision: int) -> list[dict[str, Any]]:
    """Every asset of the revision as what it is (``SAME``), with its ids, its component's
    parent and root, and the asset it was measured with."""
    async with session_scope(deps.sessionmaker) as session:
        result = await session.execute(
            select(Asset, Component, Room, Takeoff, CostEstimate)
            .join(Component, Component.id == Asset.component_id)
            .join(Room, Room.id == Component.room_id)
            .join(Takeoff, Takeoff.asset_id == Asset.id)
            .join(CostEstimate, CostEstimate.asset_id == Asset.id)
            .where(Asset.study_id == study_id, Asset.revision == revision)
        )
        found = list(result.tuples())
        roots = await component_roots(session, study_id, [c for _, c, _, _, _ in found])
    out = []
    for asset, component, room, takeoff, cost in found:
        formula = takeoff.formula
        host = takeoff.inputs.get("measured_with_asset")
        if host:
            formula = formula.replace(str(host), "<carrying row>")
        out.append(
            {
                "id": str(asset.id),
                "component": component.id,
                "parent": (component.raw or {}).get("carried_from"),
                "root": roots[component.id],
                "host": host,
                "lineage": takeoff.inputs.get(row_order.LINEAGE),
                "reasons": [r for r in (asset.review_reason or "").split("; ") if r],
                "needs_review": asset.needs_review,
                "note": takeoff.inputs.get(MATERIAL_NOT_PRICED),
                "trail_note": ((cost.trail or {}).get("quantity") or {})
                .get("inputs", {})
                .get(MATERIAL_NOT_PRICED),
                "carried_classification": CARRIED_CLASSIFICATION in takeoff.inputs,
                "label": component.label,
                "material": component.material,
                "room": f"{room.name}/{room.floor}",
                "quantity": takeoff.quantity,
                "unit": takeoff.unit,
                "formula": formula,
                "unit_cost": cost.unit_cost,
                "total": cost.total,
                "bucket": asset.bucket.value,
            }
        )
    return out


async def reverse_ids(deps: Deps, study_id: uuid.UUID, revision: int) -> None:
    """Rewrite the revision's component ids (before it has assets) so that their id order is
    the reverse of their roots': the first revision's ids are the roots, so by id every group
    of tied rows is now in the opposite order to the revision before."""
    async with session_scope(deps.sessionmaker) as session:
        components = await RoomRepository(session).components(study_id, revision)
        roots = await component_roots(session, study_id, components)
        ranked = sorted(components, key=lambda c: str(roots[c.id]))
        for rank, component in enumerate(ranked):
            new = uuid.UUID(f"{0xFFFFFFFF - rank:08x}-{revision:04x}-4000-8000-{rank:012x}")
            await session.execute(
                text("UPDATE components SET id = :new WHERE id = :old"),
                {"new": new, "old": component.id},
            )


async def ids_against_the_key(deps: Deps, study_id: uuid.UUID) -> list[uuid.UUID]:
    """Rewrite revision 1's component ids (before it has assets) so that id order is the
    reverse of the stable order: by id the last row of a group comes first. Returns the new
    ids in the stable order."""
    async with session_scope(deps.sessionmaker) as session:
        repo = RoomRepository(session)
        rooms = {r.id: r for r in await repo.list_for_revision(study_id, 1)}
        components = await repo.components(study_id, 1)
        # Rows equal in everything have no order of their own: give them one, by label.
        ranked = sorted(
            components,
            key=lambda c: (row_order.component_key(c, rooms.get(c.room_id))[:-2], c.label),
        )
        out = []
        for rank, component in enumerate(ranked):
            new = uuid.UUID(f"{0xFFFFFFFF - rank:08x}-0001-4000-8000-{rank:012x}")
            await session.execute(
                text("UPDATE components SET id = :new WHERE id = :old"),
                {"new": new, "old": component.id},
            )
            out.append(new)
        return out


def asset_correction(
    row: dict[str, Any], reason: str | None = None, **after: Any
) -> CorrectionInput:
    return CorrectionInput(entity_type="asset", entity_id=row["id"], after=after, reason=reason)


def roofs_of(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r["label"] == "roof"]


def carrying_roof(rows: list[dict[str, Any]]) -> dict[str, Any]:
    (row,) = [r for r in roofs_of(rows) if r["quantity"] > 0]
    assert row["root"] == carriers(rows)[("roof", "property")]
    return row


def by_root(rows: list[dict[str, Any]]) -> dict[uuid.UUID, dict[str, Any]]:
    out = {r["root"]: r for r in rows}
    assert len(out) == len(rows)
    return out


def carriers(rows: list[dict[str, Any]]) -> dict[tuple[str, str], uuid.UUID]:
    """For each quantity several rows share, the root of the row that carries it."""
    ids = {r["id"]: r for r in rows}
    out: dict[tuple[str, str], uuid.UUID] = {}
    for r in rows:
        if r["host"]:
            host = ids[r["host"]]
            scope = "property" if r["label"] == "roof" else r["room"]
            out[(r["label"], scope)] = host["root"]
    return out


def assert_same_rows(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> None:
    """Row by row through the lineage: what each row is, and the row it is measured with."""
    old, new = by_root(before), by_root(after)
    assert set(old) == set(new)
    for root, row in new.items():
        was = old[root]
        assert {k: row[k] for k in SAME} == {k: was[k] for k in SAME}, row["label"]
        assert row["lineage"] == str(root) == was["lineage"]
    assert carriers(after) == carriers(before)
    assert len(carriers(after)) == 2  # the roof and the kitchen's wall finish


def by_lineage(document: dict[str, Any]) -> list[str]:
    return [a["takeoff_inputs"][row_order.LINEAGE] for a in document["assets"]]


def lines(report: StudyReport, document: dict[str, Any]) -> list[tuple[Any, ...]]:
    """The schedule's lines as printed, their asset ids replaced by the rows' lineage."""
    lineage = {a["id"]: a["takeoff_inputs"][row_order.LINEAGE] for a in document["assets"]}
    return [
        (
            i.line,
            i.description,
            i.category,
            i.location,
            i.quantity,
            i.masterformat,
            i.rcn,
            i.allocated,
            i.bucket,
            i.asset_class,
            i.also_in,
            tuple(lineage[a] for a in i.asset_ids),
        )
        for i in report.items
    ]


async def assert_same_study(house: House, before: int, after: int) -> None:
    """The export, the result and the report of two revisions, equal apart from ids."""
    one, two = await house.export(before), await house.export(after)
    assert by_lineage(one) == by_lineage(two)  # the export's assets, in order
    lineage_one = {a["id"]: a["takeoff_inputs"][row_order.LINEAGE] for a in one["assets"]}
    lineage_two = {a["id"]: a["takeoff_inputs"][row_order.LINEAGE] for a in two["assets"]}

    def allocated(document: dict[str, Any], lineage: dict[str, str]) -> list[tuple[Any, ...]]:
        return [
            (lineage[a["asset_id"]], a["rcn"], a["allocated"], a["rounding_cents"], a["bucket"])
            for a in document["summary"]["basis"]["allocation"]["assets"]
        ]

    # The allocation: the same rows in the same order with the same cents.
    assert allocated(one, lineage_one) == allocated(two, lineage_two)
    # ``GET .../result`` agrees with the export to the cent.
    for document, revision in ((one, before), (two, after)):
        live = await house.allocation(revision)
        assert live == {
            a["asset_id"]: (D(a["allocated"]), a["rounding_cents"])
            for a in document["summary"]["basis"]["allocation"]["assets"]
        }
    # The export's rooms and components, as what they are.
    rooms_one = {r["id"]: r for r in one["rooms"]}
    rooms_two = {r["id"]: r for r in two["rooms"]}

    def listed(document: dict[str, Any], rooms: dict[str, Any]) -> list[tuple[Any, ...]]:
        return [
            (
                c["document_id"],
                c["label"],
                c["material"],
                rooms[c["room_id"]]["name"],
                rooms[c["room_id"]]["floor"],
            )
            for c in document["components"]
        ]

    assert listed(one, rooms_one) == listed(two, rooms_two)
    assert [(r["name"], r["floor"]) for r in one["rooms"]] == [
        (r["name"], r["floor"]) for r in two["rooms"]
    ]
    assert lines(build_report(one), one) == lines(build_report(two), two)


async def test_an_assets_rejection_with_no_corrections_changes_no_row(
    make_house: MakeHouse,
) -> None:
    house = make_house()
    first = await house.first()
    assert len(first) == 17
    assert all(r["total"] is not None for r in first)
    second = await house.reject("assets_review")
    # The ids really are in the opposite order now: by id every tie would have flipped.
    old, new = by_root(first), by_root(second)
    roofs = sorted((r for r in first if r["label"] == "roof"), key=lambda r: str(r["component"]))
    again = sorted(roofs, key=lambda r: str(new[r["root"]]["component"]))
    assert [r["root"] for r in again] == [r["root"] for r in reversed(roofs)]
    assert set(old) == set(new)
    assert_same_rows(first, second)
    await assert_same_study(house, 1, 2)
    # There were last cents to place, and rows with equal remainders to place them on.
    allocation = (await house.export(1))["summary"]["basis"]["allocation"]
    assert allocation["residual_cents"] > 0
    third = await house.reject("assets_review")
    assert_same_rows(second, third)
    await assert_same_study(house, 2, 3)


async def test_a_components_rejection_with_no_corrections_changes_no_row(
    make_house: MakeHouse,
) -> None:
    house = make_house()
    first = await house.first()
    second = await house.reject("components_review")
    assert_same_rows(first, second)
    await assert_same_study(house, 1, 2)


async def test_a_reopen_at_the_components_review_changes_no_row(
    make_house: MakeHouse,
) -> None:
    house = make_house()
    first = await house.first()
    second = await house.reopen("components_review")
    assert_same_rows(first, second)
    await assert_same_study(house, 1, 2)
    third = await house.reject("assets_review")  # and a rejection after the reopen
    assert_same_rows(first, third)
    await assert_same_study(house, 1, 3)


async def test_a_reopen_at_the_assets_review_copies_the_rows_and_who_carries(
    make_house: MakeHouse,
) -> None:
    """The assets are copied, not built: a row measured with another must name that row's
    copy. It named the asset of the revision before, which the report could not find, so
    every row but the carrying one became a line of its own at $0."""
    house = make_house()
    first = await house.first()
    second = await house.reopen("assets_review")
    ids = {r["id"] for r in second}
    assert all(r["host"] in ids for r in second if r["host"])
    # The cost trail keeps the takeoff's inputs: its copy names the same row.
    async with session_scope(house.base.sessionmaker) as session:
        result = await session.execute(
            select(Takeoff, CostEstimate)
            .join(CostEstimate, CostEstimate.asset_id == Takeoff.asset_id)
            .join(Asset, Asset.id == Takeoff.asset_id)
            .where(Asset.study_id == house.sid, Asset.revision == 2)
        )
        pairs = list(result.tuples())
    assert len(pairs) == 31 and sum("measured_with_asset" in t.inputs for t, _ in pairs) == 4
    for takeoff, cost in pairs:
        assert cost.trail["quantity"]["inputs"] == takeoff.inputs
    assert_same_rows(first, second)
    await assert_same_study(house, 1, 2)
    report = build_report(await house.export(2))
    (roof,) = [i for i in report.items if i.also_in == ("Front", "Rear", "Side")]
    assert len(roof.asset_ids) == 3 and roof.location == "Whole property"
    assert not [i for i in report.items if i.allocated == 0]


async def test_an_engineers_quantity_still_takes_the_carry_and_keeps_it(
    make_house: MakeHouse,
) -> None:
    house = make_house()
    first = await house.first()
    carrying = carriers(first)[("roof", "property")]
    other = next(r for r in first if r["label"] == "roof" and r["root"] != carrying)
    typed = CorrectionInput(
        entity_type="asset",
        entity_id=other["id"],
        after={"quantity": 2000, "quantity_unit": "SF", "quantity_source": "tape, 2026-11-30"},
    )
    second = await house.reject("assets_review", typed)
    assert carriers(second)[("roof", "property")] == other["root"]
    roofs = [r for r in second if r["label"] == "roof"]
    assert sorted(r["quantity"] for r in roofs) == [D("0.00"), D("0.00"), D("2000.00")]
    # Nothing said about it afterwards: it stands (EVAL_REPORT 114), in the same place.
    third = await house.reject("assets_review")
    assert_same_rows(second, third)
    await assert_same_study(house, 2, 3)
    fourth = await house.reopen("components_review")
    assert_same_rows(second, fourth)
    # Every other shared quantity stayed with the row that had it.
    kitchen = ("wall_finish", "Kitchen/1")
    assert carriers(fourth)[kitchen] == carriers(first)[kitchen]


async def test_a_first_revision_is_priced_the_same_in_either_order(
    deps: Deps, activity_env: Env, make_house: MakeHouse
) -> None:
    """The regression check: the stable order moves no dollar and no quantity of a first
    revision. Only which of several tied rows carries a shared quantity or a last cent can
    differ from the id order, and the id order was never the same twice."""
    house = make_house(row_order="id")
    by_id = await house.first()
    assert all(r["lineage"] is None for r in by_id)  # ROW_ORDER=id records nothing
    old_export = await house.export()
    old_report = build_report(old_export)
    # ... and reads as before: the export by (room, label, category, asset id), the result by
    # asset id.
    assert [a["id"] for a in old_export["assets"]] == [
        a["id"]
        for a in sorted(
            old_export["assets"],
            key=lambda a: (a["room_name"] or "", a["label"] or "", a["category"], a["id"]),
        )
    ]
    listed = [a["asset_id"] for a in old_export["summary"]["basis"]["allocation"]["assets"]]
    assert listed == sorted(listed)
    # The same house again, as another study, built in the stable order.
    again = await seed_study(deps.sessionmaker, photos=PHOTOS, storage=deps.storage)
    await seed_run(deps.sessionmaker, again.study_id, workflow_id="again", run_id="again-run")
    activity_env.with_info(workflow_id="again", workflow_run_id="again-run")
    stable = make_house(again)
    await stable.first()
    in_order = await stable.rows()
    assert all(r["lineage"] == str(r["root"]) for r in in_order)

    def priced(rows: list[dict[str, Any]], *keys: str) -> list[tuple[str, ...]]:
        return sorted(tuple(str(r[k]) for k in keys) for r in rows)

    def shared(row: dict[str, Any]) -> bool:
        return row["label"] == "roof" or (row["label"], row["room"]) == ("wall_finish", "Kitchen/1")

    # Every row that shares no quantity is exactly what it was, room and formula included.
    alone_new = [r for r in in_order if not shared(r)]
    alone_old = [r for r in by_id if not shared(r)]
    assert len(alone_new) == 11 and priced(alone_new, *SAME) == priced(alone_old, *SAME)
    # The roof and the kitchen's wall finish are each still one quantity at one price, on one
    # of their three rows: which row is the only thing the order decides.
    money = ("label", "quantity", "unit", "unit_cost", "total", "bucket")
    assert priced(in_order, *money) == priced(by_id, *money)
    new_report = build_report(await stable.export())
    # Every total is what it was, and every category's and class's cost new and row count.
    assert new_report.depreciable_basis == old_report.depreciable_basis
    assert sum(i.allocated for i in new_report.items) == sum(i.allocated for i in old_report.items)
    assert [(c.bucket, c.items) for c in new_report.classes] == [
        (c.bucket, c.items) for c in old_report.classes
    ]
    assert [(c.key, c.bucket, c.items, c.rcn) for c in new_report.categories] == [
        (c.key, c.bucket, c.items, c.rcn) for c in old_report.categories
    ]

    # The lines, but for the material of the two shared ones (by id that was the carrying
    # row's, whichever it happened to be), each allocated what it was to within two cents.
    # The depreciation and the allocation are each rounded to the cent so that they sum, and
    # each gives its last cents to the first of the rows whose remainders tie: one cent a
    # pass, by row order, before this change as after it.
    def printed(report: StudyReport) -> list[tuple[Any, ...]]:
        return sorted(
            (i.category, i.location, i.quantity, i.rcn, i.allocated) for i in report.items
        )

    for now, was in zip(printed(new_report), printed(old_report), strict=True):
        assert now[:4] == was[:4]
        assert abs(now[4] - was[4]) <= D("0.02"), now


async def test_row_order_id_is_the_order_before(
    make_house: MakeHouse,
) -> None:
    """``ROW_ORDER=id``: the next revision's ties fall by id again, the defect as it was."""
    house = make_house(row_order="id")
    first = await house.first()
    second = await house.reject("assets_review")
    assert all(r["lineage"] is None for r in second)
    # By id the reversed ids give every shared quantity to another row.
    assert carriers(second)[("roof", "property")] != carriers(first)[("roof", "property")]
    kitchen = ("wall_finish", "Kitchen/1")
    assert carriers(second)[kitchen] != carriers(first)[kitchen]
    # And no total moved for it, as section 116.4 recorded.
    assert sorted(str(r["total"]) for r in second) == sorted(str(r["total"]) for r in first)


async def test_roots_follow_the_chain_to_its_first_row(deps: Deps, make_house: MakeHouse) -> None:
    house = make_house()
    first = await house.first()
    await house.reject("assets_review")
    third = await house.reopen("components_review")
    originals = {r["component"] for r in first}
    assert {r["root"] for r in third} == originals  # three revisions on, the first rows
    async with session_scope(deps.sessionmaker) as session:
        repo = RoomRepository(session)
        rooms = await repo.list_for_revision(house.sid, 3)
        first_rooms = {r.id for r in await repo.list_for_revision(house.sid, 1)}
        assert set((await room_roots(session, house.sid, rooms)).values()) == first_rooms
        # A row whose parent is gone ends its chain at the last row found; a row that names
        # no parent is its own root.
        components = await repo.components(house.sid, 3)
        await session.execute(
            text("UPDATE components SET raw = raw - 'carried_from' WHERE revision = 2")
        )
        roots = await component_roots(session, house.sid, components)
        second = {c.id for c in await repo.components(house.sid, 2)}
        assert set(roots.values()) == second
        assert await component_roots(session, house.sid, []) == {}


# --------------------------------------------------------------- who carries (EVAL_REPORT 118.8)
#
# The row that carries a shared quantity is the row whose class and price the dollars take.
# So the carry is the engineer's first, then the row's that had it, and only then the order.

AGE = {
    "effective_age": 2,
    "economic_life": 20,
    "age_source": "engineer_inspection",
    "age_source_detail": "re-roofed in 2023, the receipt",
}


async def room_named(house: House, name: str, floor: str | None = None) -> Room:
    async with session_scope(house.base.sessionmaker) as session:
        rooms = await RoomRepository(session).list_for_revision(house.sid, house.revision)
    (room,) = [r for r in rooms if r.name == name and (floor is None or r.floor == floor)]
    return room


async def test_a_first_revision_gives_the_carry_to_the_first_row_by_what_it_is(
    make_house: MakeHouse,
) -> None:
    """With ids made to run against the stable order, the row that carries is still the
    first by the photograph it was seen in, not the first by id."""
    house = make_house()
    first = await house.first(against_the_key=True)
    carrying = carrying_roof(first)
    assert carrying["component"] == max(r["component"] for r in roofs_of(first))  # last by id


async def test_the_row_that_carried_keeps_the_carry_when_the_order_is_first_applied(
    make_house: MakeHouse,
) -> None:
    """A study in progress: revision 1 built by id (here the last row of each group by the
    stable order carries), revision 2 built in the stable order. Nothing was said about any
    row, so every shared quantity stays with the row that had it."""
    house = make_house(row_order="id")
    first = await house.first(against_the_key=True)
    assert carrying_roof(first)["component"] == min(r["component"] for r in roofs_of(first))
    house.set(row_order="stable")
    second = await house.reject("assets_review", reverse=False)
    assert all(r["lineage"] == str(r["root"]) for r in second)
    assert carriers(second) == carriers(first) and len(carriers(second)) == 2
    old, new = by_root(first), by_root(second)
    for root, row in new.items():
        assert {k: row[k] for k in SAME} == {k: old[root][k] for k in SAME}, row["label"]
    third = await house.reject("assets_review")
    assert_same_rows(second, third)


async def test_an_engineers_class_on_the_carrying_row_keeps_its_dollars(
    make_house: MakeHouse,
) -> None:
    """The review's first case: built by id, the engineer reclasses the roof row that carries
    to 15 years; the next revision is the first in the stable order, which alone would give
    the roof to another row and leave the reclassed row at $0.00."""
    house = make_house(row_order="id")
    first = await house.first(against_the_key=True)
    carrying = carrying_roof(first)
    assert carrying["bucket"] == "y27_5"
    house.set(row_order="stable")
    for corrections in ((asset_correction(carrying, bucket="y15"),), (), ()):
        rows = await house.reject("assets_review", *corrections)
        now = carrying_roof(rows)
        assert now["root"] == carrying["root"], house.revision
        assert (now["bucket"], now["quantity"], now["total"]) == (
            "y15",
            carrying["quantity"],
            carrying["total"],
        )
        assert [r["total"] for r in roofs_of(rows) if r["root"] != now["root"]] == [D("0.00")] * 2
    assert house.revision == 4


async def test_a_row_added_later_does_not_take_the_carry_from_the_engineers_row(
    make_house: MakeHouse,
) -> None:
    """The review's second case: the engineer reclasses the carrying roof row, then adds a
    roof row in another room at the components review. The added row has no photograph and
    is first in its label's order; it must not carry at the old class."""
    house = make_house()
    first = await house.first()
    carrying = carrying_roof(first)
    second = await house.reject("assets_review", asset_correction(carrying, bucket="y15"))
    assert carrying_roof(second)["bucket"] == "y15"
    bath = await room_named(house, "Bath")
    added = CorrectionInput(
        entity_type="room_component",
        entity_id=str(bath.id),
        after={"label": "roof", "count": 1},
    )
    third = await house.reject("components_review", added)
    assert len(roofs_of(third)) == 4
    now = carrying_roof(third)
    assert now["root"] == carrying["root"]
    assert (now["bucket"], now["total"]) == ("y15", carrying["total"])
    new_row = next(r for r in roofs_of(third) if r["room"] == "Bath/1")
    assert (new_row["quantity"], new_row["total"], new_row["host"]) == (
        D("0"),
        D("0.00"),
        now["id"],
    )
    # Without the engineer's class the row that carried still keeps it from an added row.
    plain = carriers(third)[("wall_finish", "Kitchen/1")]
    assert plain == carriers(first)[("wall_finish", "Kitchen/1")]


@pytest.mark.parametrize(
    "decision",
    [
        pytest.param({"bucket": "y15"}, id="a class"),
        pytest.param({"unit_cost": 3.5, "unit_cost_source": "roofer's bid B-4"}, id="a unit price"),
        pytest.param(AGE, id="an age"),
        pytest.param(
            {"removed_by_project": "roof-2025", "disposition_date": "2025-03-03"}, id="a removal"
        ),
    ],
)
async def test_the_engineers_row_takes_the_carry_from_a_row_they_said_nothing_about(
    make_house: MakeHouse, decision: dict[str, Any]
) -> None:
    """Whatever the engineer decided on one of the rows that share a quantity (a class, a
    unit price, an age, a removal), that row carries it, so the decision has dollars."""
    house = make_house()
    first = await house.first()
    carrying = carrying_roof(first)
    other = next(r for r in roofs_of(first) if r["root"] != carrying["root"])
    second = await house.reject(
        "assets_review", asset_correction(other, reason="site visit 2026-11-30", **decision)
    )
    now = carrying_roof(second)
    assert now["root"] == other["root"]
    assert now["quantity"] == carrying["quantity"]
    if "unit_cost" in decision:
        assert now["unit_cost"] == D("3.50") and now["total"] == now["quantity"] * D("3.5")
    else:
        assert now["total"] == carrying["total"]
    assert now["bucket"] == decision.get("bucket", "y27_5")
    # And it keeps it afterwards, with nothing more said.
    third = await house.reject("assets_review")
    assert carrying_roof(third)["root"] == other["root"]
    assert carrying_roof(third)["total"] == now["total"]


async def test_a_restored_revision_keeps_the_row_that_carried_in_it(
    make_house: MakeHouse,
) -> None:
    """Found in review. Revision 1 is built by id, so the last roof row by the key (Side)
    carries; revision 2 is the first in the stable order and Side keeps the roof. In revision
    3 the engineer types the roof's area on the Rear row, which takes the carry. Revision 2 is
    then restored as revision 4: its rows are copies of revision 2's, and revision 3's are
    their cousins, not their ancestors. The row that carried in revision 2 carries in 4.

    Before, "the revision before" was the latest earlier revision with assets (3): none of its
    rows is an ancestor of revision 4's, the row that carried was forgotten without a word,
    and the roof went to the first row by the key (Front)."""
    house = make_house(row_order="id")
    first = await house.first(against_the_key=True)
    house.set(row_order="stable")
    second = await house.reject("assets_review", reverse=False)
    side = carrying_roof(second)
    assert side["room"] == "Side/None" and carriers(second) == carriers(first)
    rear = next(r for r in roofs_of(second) if r["room"] == "Rear/None")
    typed = asset_correction(rear, quantity=2000, quantity_unit="SF", quantity_source="tape")
    third = await house.reject("assets_review", typed)
    assert carrying_roof(third)["root"] == rear["root"]
    fourth = await house.restore(2)
    assert house.revision == 4
    assert carrying_roof(fourth)["root"] == side["root"]
    assert_same_rows(second, fourth)  # revision 2 again: every row, and who carries
    # And the revision after the restore reads revision 4, as any other.
    assert_same_rows(fourth, await house.reject("assets_review"))


async def test_a_reopen_at_the_assets_review_of_a_revision_built_before_is_that_revision(
    make_house: MakeHouse,
) -> None:
    """The path every study that exists takes: signed, reopened with nothing changed, signed
    again. Its rows record no lineage and are ordered by asset id; the copies have other ids,
    so each is ordered as the asset it copies and the copy is the revision, to the cent."""
    house = make_house(row_order="id")
    first = await house.first(against_the_key=True)
    house.set(row_order="stable")
    one = await house.export(1)
    for revision in (2, 3):  # a reopen, and a reopen of the reopened revision
        rows = await house.reopen("assets_review")
        assert all(r["lineage"] is None for r in rows) and carriers(rows) == carriers(first)
        two = await house.export(revision)
        copy_of = {a["id"]: a["takeoff_inputs"][row_order.ORDERED_AS] for a in two["assets"]}
        assert set(copy_of.values()) == {a["id"] for a in one["assets"]}
        # The export's assets and the allocation: the same rows in the same places, the same
        # cents.
        assert [copy_of[a["id"]] for a in two["assets"]] == [a["id"] for a in one["assets"]]
        allocated_one = one["summary"]["basis"]["allocation"]["assets"]
        allocated_two = two["summary"]["basis"]["allocation"]["assets"]
        assert [
            (copy_of[a["asset_id"]], a["rcn"], a["allocated"], a["rounding_cents"])
            for a in allocated_two
        ] == [(a["asset_id"], a["rcn"], a["allocated"], a["rounding_cents"]) for a in allocated_one]
        assert await house.allocation(revision) == {
            a["asset_id"]: (D(a["allocated"]), a["rounding_cents"]) for a in allocated_two
        }
        # And the report's lines, each standing for the same rows.
        report_one, report_two = build_report(one), build_report(two)
        printed = ("description", "location", "quantity", "rcn", "allocated", "bucket", "also_in")
        assert [
            (*(getattr(i, f) for f in printed), tuple(copy_of[x] for x in i.asset_ids))
            for i in report_two.items
        ] == [(*(getattr(i, f) for f in printed), i.asset_ids) for i in report_one.items]
        for takeoff_inputs, trail in [
            (a["takeoff_inputs"], a["cost_trail"]) for a in two["assets"] if a["cost_trail"]
        ]:
            assert trail["quantity"]["inputs"] == takeoff_inputs
    # The next revision whose assets are built takes the stable order, and every shared
    # quantity stays where it was.
    built = await house.reject("assets_review")
    assert all(r["lineage"] == str(r["root"]) for r in built)
    assert carriers(built) == carriers(first)


# The cost table prices a row by its material (EVAL_REPORT 117), so the row that carries a
# shared quantity decides its dollars by its material too. In each of the three cases the
# carry distinguishes, the material priced is the carrying row's and the schedule prints it.

ASPHALT, METAL = D("2.0000"), D("5.0000")  # the two roof rows, per SF installed


@pytest.fixture
def roofs_by_material(table: Path) -> str:
    """The house's cost table with its roof row an asphalt row and a metal row beside it at
    two and a half times the price."""
    document = json.loads(table.read_text())
    roof = document["rows"]["roof"]
    roof["materials"] = ["asphalt"]
    roof["variants"] = [
        {**roof, "total_incl_op": 500, "material": 300, "description": "metal roofing"}
        | {"materials": ["metal"], "source": "synthetic 07-0002, p. 4"}
    ]
    path = table.with_name("cost_table_roofs.json")
    path.write_text(json.dumps(document))
    return str(path)


def roof_line(document: dict[str, Any]) -> dict[str, Any]:
    """The roof's line of the schedule: the row that carries it (by its root), the material
    the cost table priced it on, the cost row, and what the report prints."""
    by_id = {a["id"]: a for a in document["assets"]}
    report = build_report(document)
    (line,) = [i for i in report.items if by_id[i.asset_ids[0]]["label"] == "roof"]
    carrying = by_id[line.asset_ids[0]]
    base = carrying["cost_trail"]["base"]
    quantity, total = D(carrying["quantity"]), D(carrying["total"])
    assert all(D(by_id[other]["total"]) == 0 for other in line.asset_ids[1:])
    return {
        "root": uuid.UUID(carrying["takeoff_inputs"][row_order.LINEAGE]),
        "material": carrying["material"],
        "priced_as": base["material"],
        "cost_row": base["row"],
        "per_sf": D(base["unit_cost"]),
        "total": total,
        "quantity": quantity,
        "printed": line.description,
        "rows": len(line.asset_ids),
    }


def assert_priced_as_printed(line: dict[str, Any], material: str) -> None:
    """The carrying row's material is the one priced and the one printed."""
    row, per_sf = {"asphalt": ("roof", ASPHALT), "metal": ("roof@metal", METAL)}[material]
    assert (line["material"], line["priced_as"], line["cost_row"], line["per_sf"]) == (
        material,
        material,
        row,
        per_sf,
    )
    assert line["printed"].endswith(f"({material})"), line["printed"]


@pytest.mark.parametrize(
    "roofs",
    [("asphalt", "metal", "metal"), ("metal", "asphalt", "asphalt")],
    ids=["asphalt first", "metal first"],
)
async def test_neither_the_first_row_by_the_key_prices_and_prints_its_material(
    make_house: MakeHouse, roofs_by_material: str, roofs: tuple[str, str, str]
) -> None:
    """Nobody decided anything and no row carried before: the Front row carries (first by
    the photograph it was seen in), whatever the other two rows read and whatever the ids."""
    house = make_house(cost_table_path=roofs_by_material)
    first = await house.first(against_the_key=True, roofs=roofs)
    front = next(r for r in roofs_of(first) if r["room"] == "Front/None")
    line = roof_line(await house.export())
    assert (line["root"], line["rows"]) == (front["root"], 3)
    assert_priced_as_printed(line, roofs[0])
    for stage in ("assets_review", "components_review"):
        await house.reject(stage)
        assert roof_line(await house.export()) == line, stage


async def test_the_row_that_carried_keeps_its_material_priced_and_printed(
    make_house: MakeHouse, roofs_by_material: str
) -> None:
    """A study in progress: built by id, the Side row (metal) carried the roof; by the key
    the Front row (asphalt) would. The first build in the stable order leaves the roof with
    the Side row, so its price and its printed material do not change."""
    house = make_house(cost_table_path=roofs_by_material, row_order="id")
    first = await house.first(against_the_key=True, roofs=("asphalt", "asphalt", "metal"))
    side = next(r for r in roofs_of(first) if r["room"] == "Side/None")
    assert carrying_roof(first)["root"] == side["root"]
    before = build_report(await house.export())
    house.set(row_order="stable")
    for _ in range(2):
        await house.reject("assets_review")
        line = roof_line(await house.export())
        assert line["root"] == side["root"]
        assert_priced_as_printed(line, "metal")
        assert (line["total"], line["quantity"]) == (side["total"], side["quantity"])
    (was,) = [i for i in before.items if i.description == line["printed"]]
    assert was.rcn == line["total"]  # the line printed before, to the cent


async def test_the_engineers_row_prices_and_prints_its_material(
    make_house: MakeHouse, roofs_by_material: str
) -> None:
    """The engineer reclasses the Rear row (metal) while the Front row (asphalt) carries:
    the Rear row carries from then on, at the metal row's price, and the line says metal."""
    house = make_house(cost_table_path=roofs_by_material)
    first = await house.first(roofs=("asphalt", "metal", "asphalt"))
    asphalt = roof_line(await house.export())
    assert_priced_as_printed(asphalt, "asphalt")
    rear = next(r for r in roofs_of(first) if r["room"] == "Rear/None")
    await house.reject("assets_review", asset_correction(rear, bucket="y15"))
    for _ in range(2):
        line = roof_line(await house.export())
        assert line["root"] == rear["root"]
        assert_priced_as_printed(line, "metal")
        # The same area at the metal row's price (the base price two and a half times the
        # asphalt row's; the overhead share on top moves with the building's total).
        assert line["quantity"] == asphalt["quantity"]
        assert line["total"] > asphalt["total"] * 2
        await house.reject("assets_review")


async def test_an_engineers_material_brings_the_carry_and_is_priced_and_printed(
    make_house: MakeHouse, roofs_by_material: str
) -> None:
    """The engineer says what the roof is on a row that does not carry it. That is a decision
    about its dollars (the material picks the cost row), so the row carries: priced on the
    engineer's material and printed as it, and it stays so with nothing more said and after
    a later correction of another field of the row."""
    house = make_house(cost_table_path=roofs_by_material)
    first = await house.first(roofs=("asphalt", "asphalt", "asphalt"))
    assert_priced_as_printed(roof_line(await house.export()), "asphalt")
    side = next(r for r in roofs_of(first) if r["room"] == "Side/None")
    assert carrying_roof(first)["root"] != side["root"]
    said = CorrectionInput(
        entity_type="component", entity_id=str(side["component"]), after={"material": "metal"}
    )
    second = await house.reject("components_review", said)
    line = roof_line(await house.export())
    assert line["root"] == side["root"] == carrying_roof(second)["root"]
    assert_priced_as_printed(line, "metal")
    third = await house.reject("assets_review")
    assert roof_line(await house.export()) == line
    # A later correction of the row that says nothing of its material (the row's provenance
    # then names only that correction) does not undo it.
    now = next(r for r in third if r["root"] == side["root"])
    counted = CorrectionInput(
        entity_type="component", entity_id=str(now["component"]), after={"count": 2}
    )
    await house.reject("components_review", counted)
    document = await house.export()
    assert roof_line(document) == line
    by = sorted(c["material_by"] for c in document["components"] if c["label"] == "roof")
    assert by == ["engineer", "model", "model"]


async def test_two_engineers_rows_the_one_that_carried_keeps_it_and_is_what_prints(
    make_house: MakeHouse, roofs_by_material: str
) -> None:
    """The engineer reclassed the carrying row (asphalt) and later says another row is metal.
    Both are the engineer's rows, so the row that carried keeps the carry; the line is priced
    and printed as that row's material, never one row's dollars under the other's name."""
    house = make_house(cost_table_path=roofs_by_material)
    first = await house.first(roofs=("asphalt", "asphalt", "asphalt"))
    carrying = carrying_roof(first)
    second = await house.reject("assets_review", asset_correction(carrying, bucket="y15"))
    other = next(r for r in roofs_of(second) if r["root"] != carrying["root"])
    said = CorrectionInput(
        entity_type="component", entity_id=str(other["component"]), after={"material": "metal"}
    )
    third = await house.reject("components_review", said)
    line = roof_line(await house.export())
    assert line["root"] == carrying["root"] == carrying_roof(third)["root"]
    assert_priced_as_printed(line, "asphalt")
    assert carrying_roof(third)["bucket"] == "y15"


@pytest.mark.parametrize(("material", "takes"), [("metal", True), (None, False)])
async def test_a_row_the_engineer_adds_carries_only_when_it_says_what_the_item_is(
    make_house: MakeHouse, roofs_by_material: str, material: str | None, takes: bool
) -> None:
    """An engineer adds a roof row to another room. With a material it is the only word an
    engineer gave on what the roof is, so it carries and prices; with none it says nothing
    and the row that carried keeps the roof."""
    house = make_house(cost_table_path=roofs_by_material)
    first = await house.first(roofs=("asphalt", "asphalt", "asphalt"))
    carrying = carrying_roof(first)
    bath = await room_named(house, "Bath")
    after = {"label": "roof", "count": 1} | ({"material": material} if material else {})
    added = CorrectionInput(entity_type="room_component", entity_id=str(bath.id), after=after)
    second = await house.reject("components_review", added)
    line = roof_line(await house.export())
    new_row = next(r for r in roofs_of(second) if r["room"] == "Bath/1")
    assert line["rows"] == 4
    assert (line["root"] == new_row["root"]) is takes
    assert (line["root"] == carrying["root"]) is not takes
    assert_priced_as_printed(line, "metal" if takes else "asphalt")
    await house.reject("assets_review")
    assert roof_line(await house.export()) == line


async def test_a_carrying_row_whose_material_has_no_cost_row_is_fixed_from_any_of_its_rows(
    make_house: MakeHouse, roofs_by_material: str
) -> None:
    """The Front row reads concrete, which the table has no roof row for: the roof is left
    unpriced and the report is withheld (EVAL_REPORT 117), not priced on another row's
    material. The engineer corrects the material on the Side row; that row carries and the
    roof is priced and printed as what the engineer said. The Front row, which now carries
    nothing, is not held for a price of its own: a row with no quantity has no dollars."""
    house = make_house(cost_table_path=roofs_by_material)
    first = await house.first(roofs=("concrete", "asphalt", "asphalt"))
    front = next(r for r in roofs_of(first) if r["room"] == "Front/None")
    assert carriers(first)[("roof", "property")] == front["root"]
    assert [r["total"] for r in roofs_of(first) if r["root"] != front["root"]] == [D("0.00")] * 2
    assert (front["total"], front["unit_cost"]) == (None, None)
    with pytest.raises(ReportError, match="in other materials than theirs.*1 assets"):
        build_report(await house.export())
    side = next(r for r in roofs_of(first) if r["room"] == "Side/None")
    said = CorrectionInput(
        entity_type="component", entity_id=str(side["component"]), after={"material": "metal"}
    )
    second = await house.reject("components_review", said)
    line = roof_line(await house.export())
    assert line["root"] == side["root"]
    assert_priced_as_printed(line, "metal")
    now = next(r for r in roofs_of(second) if r["root"] == front["root"])
    assert (now["material"], now["quantity"], now["total"]) == ("concrete", D("0"), D("0.00"))
    assert await house.allocation()  # no blocker: the report is produced


@pytest.mark.parametrize("materials", ["strict", "flag"])
async def test_a_row_that_carries_nothing_is_never_flagged_for_its_own_material(
    make_house: MakeHouse, roofs_by_material: str, materials: str
) -> None:
    """Rows that share the roof and read a material the table has no row for (concrete) or
    none at all, while the asphalt row carries: they have no quantity, so the table is not
    asked about their material. No row is left unpriced, and none carries a material flag."""
    house = make_house(cost_table_path=roofs_by_material, cost_materials=materials)
    first = await house.first(roofs=("asphalt", "concrete", "unknown"))
    assert_priced_as_printed(roof_line(await house.export()), "asphalt")
    async with session_scope(house.base.sessionmaker) as session:
        reasons = (
            await session.scalars(
                select(Asset.review_reason)
                .join(Component, Component.id == Asset.component_id)
                .where(Asset.study_id == house.sid, Component.label == "roof")
            )
        ).all()
    assert len(reasons) == 3 and len(roofs_of(first)) == 3
    assert not any("cost:MATERIAL" in (reason or "") for reason in reasons), reasons


# Two rows of one item each hold an engineer's decision, and the one that does not carry has
# an engineer's material that is not the carrying row's: that material changes neither the
# price nor the line, so both rows say so (EVAL_REPORT 118.10). Who carries does not change.


def material(row: dict[str, Any], value: str | None) -> CorrectionInput:
    return CorrectionInput(
        entity_type="component", entity_id=str(row["component"]), after={"material": value}
    )


def flagged(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The roof rows that carry the flag, by room."""
    return {r["room"].split("/")[0]: r for r in roofs_of(rows) if NOT_PRICED in r["reasons"]}


def the(rows: list[dict[str, Any]], room: str) -> dict[str, Any]:
    (row,) = [r for r in roofs_of(rows) if r["room"] == f"{room}/None"]
    return row


async def two_engineers_rows(
    make_house: MakeHouse, table: str, decision: dict[str, Any]
) -> tuple[House, list[dict[str, Any]]]:
    """Three asphalt roof rows; the engineer decides ``decision`` on the Front row, which
    carries, and then says the Side row is metal."""
    house = make_house(cost_table_path=table)
    first = await house.first(roofs=("asphalt", "asphalt", "asphalt"))
    assert carrying_roof(first)["room"] == "Front/None"
    second = await house.reject(
        "assets_review", asset_correction(the(first, "Front"), reason="site visit", **decision)
    )
    assert flagged(second) == {}
    return house, await house.reject("components_review", material(the(second, "Side"), "metal"))


def test_the_flag_is_one_every_build_writes_again() -> None:
    """A classification carried from the revision before keeps its own reasons and drops the
    pricing's, which are written again by every build: the flag is one of those."""
    assert NOT_PRICED.startswith(PRICING_REASON_PREFIXES)


@pytest.mark.parametrize(
    "decision",
    [
        pytest.param({"bucket": "y15"}, id="a class on the carrying row"),
        pytest.param(
            {"quantity": 2000, "quantity_unit": "SF", "quantity_source": "tape"},
            id="a quantity on the carrying row",
        ),
    ],
)
async def test_an_engineers_material_that_is_not_the_one_priced_is_flagged_on_both_rows(
    make_house: MakeHouse, roofs_by_material: str, decision: dict[str, Any]
) -> None:
    house, third = await two_engineers_rows(make_house, roofs_by_material, decision)
    for rows in (third, await house.reject("assets_review")):  # and it stays, nothing said
        front, side = the(rows, "Front"), the(rows, "Side")
        assert carrying_roof(rows)["root"] == front["root"]  # who carries is not changed
        assert set(flagged(rows)) == {"Front", "Side"}
        assert front["needs_review"] and side["needs_review"]
        # Each names the other's photo group and the two materials, in words.
        assert front["note"] == (
            'An engineer set this item\'s material to metal on the row in "Side". The quantity '
            "is carried by this row, so the item is priced and printed as asphalt, this row's "
            "material."
        )
        assert side["note"] == (
            "An engineer set this row's material to metal. The item's quantity is carried by "
            'the row in "Front", so the item is priced and printed as asphalt, that row\'s '
            "material."
        )
        assert front["trail_note"] == front["note"] and side["trail_note"] == side["note"]
        rear = the(rows, "Rear")
        assert (rear["note"], rear["trail_note"]) == (None, None)
        assert_priced_as_printed(roof_line(await house.export()), "asphalt")


@pytest.mark.parametrize(
    ("room", "value", "priced"),
    [
        pytest.param("Side", "asphalt", "asphalt", id="the other row is made to match"),
        pytest.param("Side", None, "asphalt", id="the other row's material is cleared"),
        pytest.param("Front", "metal", "metal", id="the carrying row is made to match"),
    ],
)
async def test_the_flag_goes_when_the_engineer_clears_or_matches_the_material(
    make_house: MakeHouse, roofs_by_material: str, room: str, value: str | None, priced: str
) -> None:
    house, third = await two_engineers_rows(make_house, roofs_by_material, {"bucket": "y15"})
    assert set(flagged(third)) == {"Front", "Side"}
    fourth = await house.reject("components_review", material(the(third, room), value))
    for rows in (fourth, await house.reject("assets_review")):
        assert flagged(rows) == {}
        assert [(r["note"], r["trail_note"]) for r in roofs_of(rows)] == [(None, None)] * 3
        front = the(rows, "Front")
        assert carrying_roof(rows)["root"] == front["root"] and front["bucket"] == "y15"
        line = roof_line(await house.export())
        if value is not None or room == "Front":
            assert_priced_as_printed(line, priced)


async def test_no_flag_when_the_materials_agree_or_the_other_reading_is_basiss(
    make_house: MakeHouse, roofs_by_material: str
) -> None:
    """The Side row reads metal by the photo analysis while the engineer's Front row carries
    as asphalt: nothing an engineer said is unpriced, so no flag (the rows of an item reading
    different materials is 118.7's open point, not this one). Then the engineer says the Rear
    row is asphalt, which is what the carrying row is: no flag either."""
    house = make_house(cost_table_path=roofs_by_material)
    first = await house.first(roofs=("asphalt", "asphalt", "metal"))
    second = await house.reject(
        "assets_review", asset_correction(the(first, "Front"), bucket="y15")
    )
    assert carrying_roof(second)["room"] == "Front/None" and flagged(second) == {}
    third = await house.reject("components_review", material(the(second, "Rear"), "asphalt"))
    assert carrying_roof(third)["room"] == "Front/None" and flagged(third) == {}
    assert_priced_as_printed(roof_line(await house.export()), "asphalt")
    assert not any(NOT_PRICED in r["reasons"] for r in third)


async def test_a_carried_classification_keeps_no_stale_flag(
    make_house: MakeHouse, roofs_by_material: str
) -> None:
    """A reprice carries each asset's classification, with its reasons, from the revision
    before. The flag is the pricing's, so it is written again by the build and never copied:
    present once while the case holds, and gone from a carried row when it no longer does
    (here the carry rules are switched off between the two revisions, ``ROW_ORDER=id``)."""
    house, third = await two_engineers_rows(make_house, roofs_by_material, {"bucket": "y15"})
    assert set(flagged(third)) == {"Front", "Side"}
    fourth = await house.reprice()
    side = the(fourth, "Side")
    assert side["carried_classification"] and set(flagged(fourth)) == {"Front", "Side"}
    assert [r["reasons"].count(NOT_PRICED) for r in (side, the(fourth, "Front"))] == [1, 1]
    house.set(row_order="id")
    fifth = await house.reprice()
    assert the(fifth, "Side")["carried_classification"]
    assert flagged(fifth) == {}
    assert [(r["note"], r["trail_note"]) for r in roofs_of(fifth)] == [(None, None)] * 3


# The rows are built in one loop and their takeoff and cost rows written after it (118.10:
# the carrying row of a flagged item names rows built after it, and a cost row is never
# updated). One transaction, as before.


async def written_rows(house: House) -> tuple[int, int, int]:
    """How many assets, takeoffs and cost rows the study has."""
    async with session_scope(house.base.sessionmaker) as session:
        counts = [
            len((await session.scalars(select(model.id).where(model.study_id == house.sid))).all())
            for model in (Asset, Takeoff, CostEstimate)
        ]
    return counts[0], counts[1], counts[2]


async def test_a_failure_while_the_rows_are_written_leaves_nothing_and_a_retry_writes_them(
    make_house: MakeHouse, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fifth cost row fails to write, after every asset and four rows' takeoffs and costs
    were sent to the database. The transaction is rolled back whole: no asset is left for a
    retry to mistake for a finished revision. The retry (the same key) writes every row, and
    they are the rows a build that never failed writes."""
    house = make_house()
    await house.seed()
    real = AssetRepository.add_cost_estimate
    calls = 0

    async def failing(self: AssetRepository, **kwargs: Any) -> CostEstimate:
        nonlocal calls
        calls += 1
        if calls == 5:
            raise RuntimeError("the database went away")
        return await real(self, **kwargs)

    monkeypatch.setattr(AssetRepository, "add_cost_estimate", failing)
    with pytest.raises(RuntimeError, match="the database went away"):
        await house.env.run(ProcessAssets(house.deps).run, house.process())
    assert calls == 5 and await written_rows(house) == (0, 0, 0)
    monkeypatch.setattr(AssetRepository, "add_cost_estimate", real)
    out = await house.env.run(ProcessAssets(house.deps).run, house.process())
    first = await house.rows()
    assets, takeoffs, costs = await written_rows(house)
    assert assets == takeoffs == costs == out.assets + out.concealed and len(first) == out.assets
    # A third execution with the key returns what was stored and writes nothing.
    again = await house.env.run(ProcessAssets(house.deps).run, house.process())
    assert again == out and await written_rows(house) == (assets, takeoffs, costs)
    # The retried build is the build of a revision that never failed.
    assert_same_rows(first, await house.reject("assets_review"))


async def test_the_activity_heartbeats_while_it_builds_and_while_it_writes(
    make_house: MakeHouse,
) -> None:
    house = make_house()
    await house.seed()
    house.env.heartbeats.clear()
    out = await house.env.run(ProcessAssets(house.deps).run, house.process())
    rows = await house.rows()
    components = {str(r["component"]) for r in rows}
    beats = house.env.heartbeats
    wrote = [h[0] for h in beats if h[1:] == ("written",)]
    assert len(wrote) == out.assets == len(components) and set(wrote) == components
    # The loop that builds the rows heartbeats once a row, as it always did, and is over
    # before the first row is written: the beats just before it are the rows, in the order
    # they are then written.
    start = beats.index((wrote[0], "written"))
    assert beats[start - len(wrote) : start] == [(component,) for component in wrote]
    assert beats[start : start + len(wrote)] == [(component, "written") for component in wrote]
