"""One counted item is priced once: openings seen from both sides, equipment seen twice
(EVAL_REPORT 123).

Seven recorded runs of the client property priced its one garage door twice (a row in the
garage, a row outside), its windows once from the rooms and again from the facades, and its
one air conditioner in two outside photo groups. A made-up property here: ten windows on two
outside groups and three seen again from two rooms, a garage door seen from both sides, an
entry whose two doors are seen from inside and one from outside, a condenser and a panel each
in two outside groups, four porch lights and a sign.

* ``COUNTED_ITEMS=once`` (the default): each opening is one row carrying the count of the
  side that counts more, flagged when that is a sum of several groups; every other row is 0,
  cost $0.00, naming it; the condenser and the panel are priced as they stood and suggested;
* the engineer's quantity on the carrying row is the property's count through later
  revisions, and on another row makes that row the one that carries;
* ``own_item`` counts a row apart, ``same_item_as`` confirms a suggestion;
* a removal, a rejection at every gate and a reopen keep the count and the rows' links;
* ``per_group`` is the path before the setting, ``suggest`` folds nothing;
* every row that is not an opening is written exactly as with the setting off.
"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from lifecycletest_support import SeededStudy, _document
from sqlalchemy import select

from basis.activities import Deps
from basis.activities.carry_revision import CarryRevision
from basis.activities.process_assets import ProcessAssets
from basis.api.schemas.outputs import CostTrailOut
from basis.db.enums import DocumentKind
from basis.db.models import Asset, Takeoff
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain import cost_trail, site_items
from basis.domain import counted_items as ci
from basis.workflow.contracts import CarryRevisionInput, CorrectionInput
from tests.fixtures import fixture_path

from .conftest import Env
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture
from .test_site_items_pipeline import (
    Row,
    Site,
    asset_correction,
    carriers,
    folded_on,
    of,
    removal,
    snapshot,
    typed,
)

pytestmark = pytest.mark.integration

D = Decimal
ZERO = D("0.00")
OPENINGS = ("window", "exterior_door", "garage_door")
COUNTED_LABELS = (*OPENINGS, "ac_condenser", "electrical_panel", "outdoor_lighting", "signage")
# The made-up property: photo group -> (room type, the counted labels its inventory lists).
PROPERTY: dict[str, tuple[str, dict[str, int]]] = {
    "Front": (
        "exterior",
        {"window": 6, "exterior_door": 1, "garage_door": 1, "outdoor_lighting": 4, "signage": 1},
    ),
    "Side": ("exterior", {"window": 4, "ac_condenser": 1, "electrical_panel": 1}),
    "Meter": ("exterior", {"ac_condenser": 1, "electrical_panel": 1}),
    "Bed": ("bedroom", {"window": 2}),
    "Entry": ("hallway", {"window": 1, "exterior_door": 2}),
    "Garage": ("garage", {"garage_door": 1}),
}


class Counted(Site):
    """The property and its revisions, with a room type per photo group and a count per row."""

    def __init__(self, deps: Deps, seeded: SeededStudy, env: Env, tmp_path: Path, **kw: Any):
        super().__init__(deps, seeded, env, tmp_path, **kw)
        table = json.loads(fixture_path("cost_table.json").read_text())
        window = table["rows"]["window"]
        for label in ("exterior_door", "garage_door", "ac_condenser", "electrical_panel"):
            table["rows"][label] = {**window, "description": label.replace("_", " ")}
        for label in ("outdoor_lighting", "signage"):
            table["rows"][label] = {**window, "description": label.replace("_", " ")}
        self.table = tmp_path / "counted_cost_table.json"
        self.table.write_text(json.dumps(table))
        self.deps = self.with_settings(**kw)

    async def counted(
        self,
        groups: dict[str, tuple[str, dict[str, int]]] | None = None,
        materials: dict[str, str] | None = None,
    ) -> dict[str, Row]:
        """The property's first revision. ``materials``: ``"<label>@<group>"`` -> the material
        the photographs read on that row (none otherwise)."""
        await seed_extraction(self.base, self.seeded, MEASURED_FIELDS)
        async with session_scope(self.base.sessionmaker) as session:
            repo = RoomRepository(session)
            for name, (room_type, labels) in (groups or PROPERTY).items():
                room, _ = await repo.get_or_create(
                    study_id=self.seeded.study_id,
                    revision=1,
                    name=name,
                    room_type=room_type,
                    source="stub",
                )
                # A photograph of its own, so that a rejection copies the room (a room with
                # none is dropped, and its rows would be rows of no room).
                photo, _ = await _document(
                    session,
                    self.seeded.study_id,
                    self.seeded.owner_id,
                    DocumentKind.PHOTO,
                    f"{name}.jpg",
                )
                await repo.assign_photo(
                    study_id=self.seeded.study_id, document_id=photo, room_id=room.id, revision=1
                )
                for label, count in labels.items():
                    await repo.add_component(
                        study_id=self.seeded.study_id,
                        revision=1,
                        document_id=None,
                        room_id=room.id,
                        label=label,
                        material=(materials or {}).get(f"{label}@{name}"),
                        attachment=None,
                        confidence=0.9,
                        raw={"source": "vision", "count": count, "group": name},
                    )
        await self.env.run(ProcessAssets(self.deps).run, process(self.seeded))
        return await self.rows()

    async def at_components(self, *corrections: CorrectionInput) -> dict[str, Row]:
        """A rejection at the components review with ``corrections`` (a row's count or
        material: the assets review does not take them), then the next revision's rows."""
        await self.reject(*corrections, stage="components_review")
        return await self.build()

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


def quantities(rows: dict[str, Row], label: str) -> dict[str, Decimal]:
    return {g: t.quantity for g, (_, t, _) in of(rows, label).items()}


def dollars(rows: dict[str, Row], label: str) -> Decimal:
    return sum((c.total or ZERO for _, _, c in of(rows, label).values()), ZERO)


FOLD_FLAGS = (site_items.FOLDED_REASON, site_items.CARRIER_REASON)


def reasons(row: Row) -> list[str]:
    """The row's ``site:`` review reasons other than the two every fold puts on its rows
    (:func:`folds` reads those)."""
    return [
        r
        for r in (row[0].review_reason or "").split("; ")
        if r.startswith("site:") and not r.startswith(FOLD_FLAGS)
    ]


def folds(row: Row) -> list[str]:
    """The fold flags on a row (section 119's, used for an opening's folds too)."""
    return [r for r in (row[0].review_reason or "").split("; ") if r.startswith(FOLD_FLAGS)]


async def unit_price(site: Counted) -> Decimal:
    """What one window costs in this study (every counted label here is priced as one)."""
    (_, takeoff, cost) = of(await site.rows(), "outdoor_lighting")["Front"]
    assert cost.total is not None
    return cost.total / takeoff.quantity


# ------------------------------------------------------------------ counted once


async def test_windows_seen_inside_and_outside_are_one_row_with_the_outside_count(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    windows = of(rows, "window")
    assert carriers(rows, "window") == ["Front"]
    assert quantities(rows, "window") == {
        "Front": D("10.00"),
        "Side": ZERO,
        "Bed": ZERO,
        "Entry": ZERO,
    }
    carrier, takeoff, cost = windows["Front"]
    # Ten windows at one price each: not the thirteen the four rows add up to.
    assert cost.total == (10 * unit).quantize(D("0.01")) and dollars(rows, "window") == cost.total
    assert (takeoff.unit, takeoff.inputs["method"]) == ("EA", "count")
    assert takeoff.inputs["count"] == 10 and takeoff.inputs["own_count"] == 6
    assert takeoff.inputs["quantity_source"] == "counted_once"
    assert takeoff.inputs[ci.COUNTED_INPUT] == {
        "rule": "opening_counted_once",
        "count": 10,
        "counted_on": "outside",
        "outside": 10,
        "inside": 3,
        "outside_rows": 2,
        "inside_rows": 2,
    }
    assert takeoff.formula == (
        "counted once per property: 10 from outside (2 rows); the 3 counted from inside "
        "(2 rows) are the same openings seen from the other side"
    )
    # A sum of two outside groups whose views may overlap: said on the one row to correct.
    assert reasons(windows["Front"]) == [ci.SUMMED_REASON]
    # No fold is silent: the carrying row names every group folded into it and the two counts
    # the photographs give, and each folded row names the carrying row's group.
    (carrier_flag,) = folds(windows["Front"])
    assert carrier_flag.startswith(f"{site_items.CARRIER_REASON}:")
    named, _, counts = carrier_flag.removeprefix(f"{site_items.CARRIER_REASON}:").partition(" (")
    assert sorted(named.split(", ")) == ["Bed", "Entry", "Side"]
    assert counts == "the photographs count 10 from outside and 3 from inside)"
    assert cost.trail["kind"] == "unit_price"
    assert cost.trail["quantity"]["inputs"][ci.COUNTED_INPUT]["count"] == 10
    record = takeoff.inputs[site_items.ITEM_INPUT]
    assert record["role"] == "carrier" and record["by"] == ["basis"]
    assert sorted(record["components"]) == sorted(
        str(a.component_id) for g, (a, _, _) in windows.items() if g != "Front"
    )
    for group in ("Side", "Bed", "Entry"):
        asset, folded, zero = windows[group]
        assert folded.inputs["measured_with_asset"] == str(carrier.id), group
        assert folded.formula == f"counted once per property: see asset {carrier.id}"
        assert folded.inputs[site_items.ITEM_INPUT] == {
            "role": "with",
            "asset": str(carrier.id),
            "component": str(carrier.component_id),
            "by": "basis",
            "rule": "opening_counted_once",
        }
        assert folded.inputs["quantity_source"] == "same_item"
        # Its own count is kept on the row: nothing the photographs said is lost.
        assert folded.inputs["count"] == PROPERTY[group][1]["window"]
        assert (zero.total, zero.unit_cost) == (ZERO, None)
        assert zero.trail["kind"] == "same_item" and zero.trail["item"]["rule"] == ci.RULE_OPENING
        assert reasons(windows[group]) == [] and "cross:" not in (asset.review_reason or "")
        assert folds(windows[group]) == [f"{site_items.FOLDED_REASON}:Front"]
        assert asset.needs_review
    for _, _, c in rows.values():
        CostTrailOut.model_validate(c.trail)
        assert cost_trail.check(c.trail) == []


async def test_a_garage_door_is_one_door_and_an_entry_is_counted_from_inside_when_that_is_more(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    # One door seen from both sides: counted outside (a tie), and one row is not a sum.
    assert quantities(rows, "garage_door") == {"Front": D("1.00"), "Garage": ZERO}
    assert dollars(rows, "garage_door") == unit.quantize(D("0.01"))
    garage = of(rows, "garage_door")["Front"]
    assert garage[1].inputs[ci.COUNTED_INPUT]["counted_on"] == "outside"
    assert reasons(garage) == []
    assert folded_on(rows, "garage_door", "Garage").id == garage[0].id
    # One row, one fold: still said on both, with the two sides' counts (one each). Where the
    # sides photograph different openings this is the case that would hide an undercount.
    assert folds(garage) == [
        f"{site_items.CARRIER_REASON}:Garage (the photographs count 1 from outside and 1 "
        "from inside)"
    ]
    assert folds(of(rows, "garage_door")["Garage"]) == [f"{site_items.FOLDED_REASON}:Front"]
    # The entry door and its storm door, seen from inside; one of them seen from outside.
    assert quantities(rows, "exterior_door") == {"Front": ZERO, "Entry": D("2.00")}
    entry = of(rows, "exterior_door")["Entry"]
    assert entry[1].inputs[ci.COUNTED_INPUT] == {
        "rule": "opening_counted_once",
        "count": 2,
        "counted_on": "inside",
        "outside": 1,
        "inside": 2,
        "outside_rows": 1,
        "inside_rows": 1,
    }
    assert entry[1].inputs["own_count"] == 2 and reasons(entry) == []
    assert dollars(rows, "exterior_door") == (2 * unit).quantize(D("0.01"))


async def test_equipment_in_two_outside_groups_is_priced_as_it_stood_and_suggested(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    for label in ("ac_condenser", "electrical_panel"):
        both = of(rows, label)
        assert quantities(rows, label) == {"Side": D("1.00"), "Meter": D("1.00")}, label
        assert dollars(rows, label) == (2 * unit).quantize(D("0.01")), label
        suggested = [g for g, r in both.items() if reasons(r) == [site_items.SUGGESTED_REASON]]
        assert len(suggested) == 1, label
        (named,) = [g for g in both if g not in suggested]
        said = both[suggested[0]][1].inputs[site_items.SUGGESTED_INPUT]
        assert said == {
            "asset": str(both[named][0].id),
            "component": str(both[named][0].component_id),
        }
        assert reasons(both[named]) == []
        assert not any(site_items.ITEM_INPUT in t.inputs for _, t, _ in both.values())
    # Lights and a sign seen in one group each: nothing to say.
    for label in ("outdoor_lighting", "signage"):
        (row,) = of(rows, label).values()
        assert reasons(row) == [] and site_items.SUGGESTED_INPUT not in row[1].inputs


# ------------------------------------------------------------------ the engineer


async def test_the_engineers_count_on_the_carrying_row_is_the_propertys_through_revisions(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The outside views overlap: the engineer types the real count once, where it is."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    rows = await site.correct(asset_correction(of(rows, "window")["Front"], typed(8, "EA")))
    for _ in range(3):
        assert carriers(rows, "window") == ["Front"], f"revision {site.revision}"
        assert quantities(rows, "window") == {
            "Front": D("8.00"),
            "Side": ZERO,
            "Bed": ZERO,
            "Entry": ZERO,
        }
        front = of(rows, "window")["Front"]
        assert front[1].inputs["quantity_source"] == "engineer"
        # The photographs' two counts stay on the row beside the engineer's number, and the
        # formula says whose number is priced.
        record = front[1].inputs[ci.COUNTED_INPUT]
        assert (record["outside"], record["inside"], record["count"]) == (10, 3, 10)
        assert record["engineer_count"] == 8
        assert "the engineer's count" in front[1].formula
        assert reasons(front) == []  # 8 is not below the 3 counted from inside
        assert dollars(rows, "window") == (8 * unit).quantize(D("0.01"))
        rows = await site.correct()
    # Reset: the row is Basis's again, with the sum and its flag.
    rows = await site.correct(asset_correction(of(rows, "window")["Front"], {"reset": True}))
    assert quantities(rows, "window")["Front"] == D("10.00")
    assert reasons(of(rows, "window")["Front"]) == [ci.SUMMED_REASON]


# What the engineer sets on a row that does not carry (found in review before merge, EVAL_REPORT
# 123.7). A typed 2 on the bedroom's row made the property's ten windows two, and a unit price
# on it was dropped without a word. A row the engineer decided anything about now stands apart
# with its own count, exactly as typed, and the carrying row holds the rest.


def apart(rows: dict[str, Row], label: str, carrier: str) -> list[dict[str, Any]]:
    """The rows the carrying row's record says stand apart from it."""
    return list(of(rows, label)[carrier][1].inputs[ci.COUNTED_INPUT].get("apart", []))


@pytest.mark.parametrize("count", [2, 1], ids=["2 of 2", "1 of 2"])
async def test_a_count_typed_on_a_rooms_row_is_that_rooms_count_never_the_propertys(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    count: int,  # noqa: F811
) -> None:
    """The bedroom has two windows, which is what its row showed. Typed there, 2 is the
    bedroom's: the property keeps its ten, the bedroom's row holds 2 and the carrying row the
    other 8. Through three revisions, and a reset gives the row back to Basis."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    rows = await site.correct(asset_correction(of(rows, "window")["Bed"], typed(count, "EA")))
    for _ in range(3):
        assert carriers(rows, "window") == ["Bed", "Front"], f"revision {site.revision}"
        assert quantities(rows, "window") == {
            "Front": D(10 - count),
            "Side": ZERO,
            "Bed": D(count),
            "Entry": ZERO,
        }
        front, bed = of(rows, "window")["Front"], of(rows, "window")["Bed"]
        assert bed[1].inputs["quantity_source"] == "engineer"
        # The row's count is the number typed (what the structure model and the replay read
        # for an opening), the photographs' kept beside it when it differs.
        assert bed[1].inputs["count"] == count
        assert bed[1].inputs.get("own_count", 2) == 2
        assert ci.COUNTED_INPUT not in bed[1].inputs
        record = front[1].inputs[ci.COUNTED_INPUT]
        # The engineer's number is the bedroom's count in the inside sum; outside still counts
        # more, so the property's count is the ten seen from outside.
        assert (record["count"], record["outside"], record["inside"]) == (10, 10, count + 1)
        assert record["carried"] == 10 - count
        assert apart(rows, "window", "Front") == [
            {
                "component": str(bed[0].component_id),
                "count": count,
                "by": "engineer",
                "why": ["quantity"],
            }
        ]
        assert f"{count} on the row in" in front[1].formula and "Bed" in front[1].formula
        assert dollars(rows, "window") == (10 * unit).quantize(D("0.01"))
        assert folded_on(rows, "window", "Side").id == front[0].id
        # The subtraction across the wall is said on both rows, each naming the other.
        assert f"{ci.ROW_APART_REASON}:Bed" in reasons(front)
        assert reasons(bed) == [f"{ci.ROW_APART_REASON}:Front"]
        assert "taken to be among the 10" in front[1].formula
        rows = await site.correct()
    rows = await site.correct(asset_correction(of(rows, "window")["Bed"], {"reset": True}))
    assert carriers(rows, "window") == ["Front"]
    assert quantities(rows, "window")["Front"] == D("10.00")
    assert "apart" not in of(rows, "window")["Front"][1].inputs[ci.COUNTED_INPUT]


async def test_a_count_on_the_carrying_row_and_a_count_on_a_rooms_row_both_stand_as_typed(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    rows = await site.correct(
        asset_correction(of(rows, "window")["Front"], typed(7, "EA")),
        asset_correction(of(rows, "window")["Bed"], typed(2, "EA")),
    )
    for _ in range(3):
        assert quantities(rows, "window") == {
            "Front": D("7.00"),
            "Side": ZERO,
            "Bed": D("2.00"),
            "Entry": ZERO,
        }, f"revision {site.revision}"
        record = of(rows, "window")["Front"][1].inputs[ci.COUNTED_INPUT]
        assert (record["engineer_count"], record["count"]) == (7, 10)
        assert [a["count"] for a in apart(rows, "window", "Front")] == [2]
        assert dollars(rows, "window") == (9 * unit).quantize(D("0.01"))
        rows = await site.correct()


async def test_a_propertys_count_typed_below_what_the_other_side_shows_is_flagged(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Two windows for the property where the rooms' photographs alone show three."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.correct(asset_correction(of(rows, "window")["Front"], typed(2, "EA")))
    front = of(rows, "window")["Front"]
    assert front[1].quantity == D("2.00")
    assert reasons(front) == [ci.BELOW_REASON]
    rows = await site.correct(asset_correction(of(rows, "window")["Front"], typed(3, "EA")))
    assert reasons(of(rows, "window")["Front"]) == []


AGE = {
    "effective_age": 2,
    "economic_life": 20,
    "age_source": "engineer_inspection",
    "age_source_detail": "replaced in 2023, the owner's receipt",
}
DECISIONS: dict[str, dict[str, Any]] = {
    "a unit price": {"unit_cost": 900, "unit_cost_source": "Window quote 2024-31"},
    "a class": {"category": "Windows (the engineer's)"},
    "an age": AGE,
    "a removal": {"removed_by_project": "windows-2025", "disposition_date": "2025-03-03"},
}


WHY = {"a unit price": "unit price", "a class": "class", "an age": "age", "a removal": "removal"}


def decided(row: Row, decision: str) -> None:
    """The engineer's decision is on the row and in its dollars."""
    asset, takeoff, cost = row
    if decision == "a unit price":
        assert cost.unit_cost == D("900.00") and cost.total == 900 * takeoff.quantity
        assert cost.trail["kind"] == "engineer_price"
    elif decision == "a class":
        assert asset.category == DECISIONS[decision]["category"]
    elif decision == "an age":
        assert takeoff.inputs["component_age"]["effective_age"] == "2"
    elif decision == "a removal":
        assert takeoff.inputs["removal"]["project"] == "windows-2025"


@pytest.mark.parametrize("decision", list(DECISIONS))
async def test_what_the_engineer_decides_on_a_rooms_row_is_kept_on_that_rooms_windows(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    decision: str,  # noqa: F811
) -> None:
    """Found in review before merge: a unit price on the bedroom's window row came back as
    quantity 0, no price, $0.00 and no word. The row now stands apart with the bedroom's two
    windows and the engineer's decision; the carrying row holds the other eight at its own."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    rows = await site.correct(
        asset_correction(of(rows, "window")["Bed"], DECISIONS[decision], "the bedroom's")
    )
    for _ in range(3):
        assert carriers(rows, "window") == ["Bed", "Front"], f"revision {site.revision}"
        assert quantities(rows, "window") == {
            "Front": D("8.00"),
            "Side": ZERO,
            "Bed": D("2.00"),
            "Entry": ZERO,
        }
        front, bed = of(rows, "window")["Front"], of(rows, "window")["Bed"]
        decided(bed, decision)
        assert front[2].total == (8 * unit).quantize(D("0.01"))
        assert apart(rows, "window", "Front") == [
            {
                "component": str(bed[0].component_id),
                "count": 2,
                "by": "photographs",
                "why": [WHY[decision]],
            }
        ]
        assert front[1].inputs[ci.COUNTED_INPUT]["carried"] == 8
        rows = await site.correct()


async def test_an_engineers_material_on_a_rooms_row_is_kept_on_that_rooms_windows(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The cost table prices a row by its material (EVAL_REPORT 117), so a material the
    engineer set is a decision about the row's dollars like a price."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    bed = of(rows, "window")["Bed"]
    rows = await site.at_components(
        CorrectionInput(
            entity_type="component",
            entity_id=str(bed[0].component_id),
            after={"material": "wood"},
            reason="wood sashes, the bedroom only",
        )
    )
    for _ in range(2):
        assert carriers(rows, "window") == ["Bed", "Front"], f"revision {site.revision}"
        assert quantities(rows, "window")["Bed"] == D("2.00")
        assert quantities(rows, "window")["Front"] == D("8.00")
        record = of(rows, "window")["Front"][1].inputs[ci.COUNTED_INPUT]
        assert [a["why"] for a in record["apart"]] == [["material"]]
        rows = await site.correct()


async def test_an_engineers_material_on_the_carrying_row_is_the_lines(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The sixth decision on the carrying row: its material is the opening's, the row keeps
    the ten and the carry, and no row stands apart."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    front = of(rows, "window")["Front"]
    rows = await site.at_components(
        CorrectionInput(
            entity_type="component",
            entity_id=str(front[0].component_id),
            after={"material": "vinyl"},
            reason="vinyl throughout, the invoice",
        )
    )
    for _ in range(2):
        assert carriers(rows, "window") == ["Front"], f"revision {site.revision}"
        assert quantities(rows, "window")["Front"] == D("10.00")
        assert "apart" not in of(rows, "window")["Front"][1].inputs[ci.COUNTED_INPUT]
        rows = await site.correct()


async def test_a_folded_row_that_reads_another_material_is_said_on_both_rows(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The bedroom's window read as wood from inside, the facade's as vinyl from outside:
    the same window, most likely. Nobody decided either, so the bedroom's row folds and the
    opening is priced as the carrying row reads it; the difference is said on both rows."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted(materials={"window@Front": "vinyl", "window@Bed": "wood"})
    bed, front = of(rows, "window")["Bed"], of(rows, "window")["Front"]
    assert quantities(rows, "window")["Bed"] == ZERO
    assert bed[1].inputs[ci.DIFFERS_INPUT] == {
        "material": {"this_row": "wood", "priced_as": "vinyl"}
    }
    assert reasons(bed) == [f"{ci.DIFFERS_REASON}:Front"]
    assert f"{ci.DIFFERS_REASON}:Bed" in reasons(front)
    # Rows that read the same material, or none, are not flagged.
    for group in ("Side", "Entry"):
        assert ci.DIFFERS_INPUT not in of(rows, "window")[group][1].inputs
        assert reasons(of(rows, "window")[group]) == []


async def test_what_the_engineer_decides_on_the_carrying_row_is_the_lines(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """A price on the row that carries the count prices the property's count, and a price on
    a room's row beside it prices that room's: neither takes the other's."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.correct(
        asset_correction(of(rows, "window")["Front"], DECISIONS["a unit price"], "all of them")
    )
    front = of(rows, "window")["Front"]
    assert (front[1].quantity, front[2].unit_cost, front[2].total) == (
        D("10.00"),
        D("900.00"),
        D("9000.00"),
    )
    rows = await site.correct(
        asset_correction(
            of(rows, "window")["Bed"],
            {"unit_cost": 400, "unit_cost_source": "Bedroom sashes, invoice 12"},
            "cheaper sashes",
        )
    )
    for _ in range(2):
        front, bed = of(rows, "window")["Front"], of(rows, "window")["Bed"]
        assert (front[1].quantity, front[2].total) == (D("8.00"), D("7200.00"))
        assert (bed[1].quantity, bed[2].total) == (D("2.00"), D("800.00"))
        rows = await site.correct()


async def test_rows_the_engineer_decided_that_count_more_than_the_property_are_flagged(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Built under ``per_group``, where every window row got an engineer's class; then the
    rule comes on. No row carried before and none is left that nobody decided: each stands
    with its own count, thirteen in all where the photographs' larger side counts ten.
    Nothing the engineer set is touched, and each row says the rows may show the same
    openings."""
    site = Counted(deps, analyzed, activity_env, tmp_path, counted_items="per_group")
    rows = await site.counted()
    rows = await site.correct(
        *(asset_correction(row, DECISIONS["a class"]) for row in of(rows, "window").values())
    )
    assert all(reasons(row) == [] for row in of(rows, "window").values())
    site.deps = site.with_settings(counted_items="once")
    for _ in range(2):
        rows = await site.correct()
        assert quantities(rows, "window") == {
            "Front": D("6.00"),
            "Side": D("4.00"),
            "Bed": D("2.00"),
            "Entry": D("1.00"),
        }
        for row in of(rows, "window").values():
            assert reasons(row) == [ci.OVER_REASON]
            assert ci.COUNTED_INPUT not in row[1].inputs


async def test_when_every_row_is_decided_the_row_that_carried_holds_what_is_left(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The same classes set with the rule on: the front's row carried, so its class is the
    line's and it holds what the three rows apart leave of the ten: three."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    rows = await site.correct(
        *(asset_correction(row, DECISIONS["a class"]) for row in of(rows, "window").values())
    )
    for _ in range(2):
        assert quantities(rows, "window") == {
            "Front": D("3.00"),
            "Side": D("4.00"),
            "Bed": D("2.00"),
            "Entry": D("1.00"),
        }
        assert dollars(rows, "window") == (10 * unit).quantize(D("0.01"))
        assert all(ci.OVER_REASON not in reasons(row) for row in of(rows, "window").values())
        assert sorted(a["count"] for a in apart(rows, "window", "Front")) == [1, 2, 4]
        rows = await site.correct()


async def test_a_study_corrected_row_by_row_before_the_setting_keeps_every_typed_row(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Built and corrected under ``per_group`` (the front's windows typed as 5, the bedroom's
    as 2), then rebuilt under ``once``. The typed rows keep their quantities and dollars; only
    the rows nobody touched fold, and the count is nine: 5 and 4 from outside."""
    site = Counted(deps, analyzed, activity_env, tmp_path, counted_items="per_group")
    rows = await site.counted()
    unit = await unit_price(site)
    rows = await site.correct(
        asset_correction(of(rows, "window")["Front"], typed(5, "EA")),
        asset_correction(of(rows, "window")["Bed"], typed(2, "EA")),
    )
    assert dollars(rows, "window") == (12 * unit).quantize(D("0.01"))
    site.deps = site.with_settings(counted_items="once")
    for _ in range(3):
        rows = await site.correct()
        assert quantities(rows, "window") == {
            "Front": D("5.00"),
            "Side": D("2.00"),
            "Bed": D("2.00"),
            "Entry": ZERO,
        }, f"revision {site.revision}"
        side = of(rows, "window")["Side"][1].inputs[ci.COUNTED_INPUT]
        assert (side["count"], side["outside"], side["inside"], side["carried"]) == (9, 9, 3, 2)
        assert sorted(a["count"] for a in apart(rows, "window", "Side")) == [2, 5]
        assert dollars(rows, "window") == (9 * unit).quantize(D("0.01"))


@pytest.mark.parametrize("decision", ["a class", "an age", "a removal"])
async def test_a_class_an_age_or_a_removal_on_the_carrying_row_is_the_lines(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    decision: str,  # noqa: F811
) -> None:
    """On the row that carries, the decision is about the property's count: the row keeps
    the ten, the carry and every folded row, through three revisions."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    rows = await site.correct(
        asset_correction(of(rows, "window")["Front"], DECISIONS[decision], "every window")
    )
    for _ in range(3):
        assert carriers(rows, "window") == ["Front"], f"revision {site.revision}"
        front = of(rows, "window")["Front"]
        assert front[1].quantity == D("10.00")
        decided(front, decision)
        assert "apart" not in front[1].inputs[ci.COUNTED_INPUT]
        assert dollars(rows, "window") == (10 * unit).quantize(D("0.01"))
        rows = await site.correct()


async def test_a_unit_price_on_the_folded_garage_row_prices_the_one_door(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The second reader's case: the invoice's price was sent on the garage's row, which was
    folded onto the outside row, and the door stayed at the table's price. Then, in review: the
    garage's row standing apart held the door and the outside row, carrying, held none, a line
    of 0 on the report. The garage's row now holds the one door at the invoice's price and the
    outside row is folded into it, keeping its record, so when the price is taken off
    (``unit_cost: null``) the outside row carries again."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.correct(
        asset_correction(
            of(rows, "garage_door")["Garage"],
            {"unit_cost": 2400, "unit_cost_source": "Door contractor's invoice 77"},
            "priced from the invoice",
        )
    )
    for _ in range(3):
        assert quantities(rows, "garage_door") == {"Front": ZERO, "Garage": D("1.00")}
        assert dollars(rows, "garage_door") == D("2400.00"), f"revision {site.revision}"
        front, garage = of(rows, "garage_door")["Front"], of(rows, "garage_door")["Garage"]
        # The outside row: folded into the garage's, at 0 and $0.00, naming it.
        assert carriers(rows, "garage_door") == ["Garage"]
        assert folded_on(rows, "garage_door", "Front").id == garage[0].id
        assert front[2].total == ZERO and front[2].trail["kind"] == "same_item"
        record = front[1].inputs[ci.COUNTED_INPUT]
        assert (record["carried"], record["folded_into"]) == (0, str(garage[0].component_id))
        assert folds(front) == [f"{site_items.FOLDED_REASON}:Garage"]
        assert folds(garage) == [f"{site_items.CARRIER_REASON}:Front"]
        assert reasons(garage) == [f"{ci.ROW_APART_REASON}:Front"]
        assert garage[2].trail["kind"] == "engineer_price"
        rows = await site.correct()
    # The price taken off: the outside row carries the door again (its record), the garage's
    # row folds into it, and the door is priced at the table's price, as before it was set.
    rows = await site.correct(
        asset_correction(of(rows, "garage_door")["Garage"], {"unit_cost": None}, "the table's")
    )
    assert quantities(rows, "garage_door") == {"Front": D("1.00"), "Garage": ZERO}
    assert carriers(rows, "garage_door") == ["Front"]
    assert dollars(rows, "garage_door") == (await unit_price(site)).quantize(D("0.01"))


async def test_rows_priced_and_classed_before_the_setting_keep_their_dollars_when_it_comes_on(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The second reader's case: under ``per_group`` the bedroom's windows were priced by the
    engineer and the entry's reclassified; under ``once`` the bedroom's dollars went to
    $0.00. Both rows keep what the engineer set, and the row nobody touched holds the rest."""
    site = Counted(deps, analyzed, activity_env, tmp_path, counted_items="per_group")
    rows = await site.counted()
    unit = await unit_price(site)
    rows = await site.correct(
        asset_correction(of(rows, "window")["Bed"], DECISIONS["a unit price"], "quote"),
        asset_correction(of(rows, "window")["Entry"], DECISIONS["a class"]),
    )
    site.deps = site.with_settings(counted_items="once")
    for _ in range(3):
        rows = await site.correct()
        windows = of(rows, "window")
        assert quantities(rows, "window") == {
            "Front": D("7.00"),
            "Side": ZERO,
            "Bed": D("2.00"),
            "Entry": D("1.00"),
        }, f"revision {site.revision}"
        assert windows["Bed"][2].total == D("1800.00")
        assert windows["Entry"][0].category == DECISIONS["a class"]["category"]
        assert windows["Entry"][2].total == unit.quantize(D("0.01"))
        assert windows["Front"][2].total == (7 * unit).quantize(D("0.01"))


async def test_a_quantity_that_is_not_a_count_takes_the_row_out_of_the_rule(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Forty square feet of glass typed on the bedroom's row: not a number of windows. The
    row stands as the engineer measured it and is no part of the count on either side; and
    since nothing could be taken out of the ten for it, both rows say so."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.correct(asset_correction(of(rows, "window")["Bed"], typed(40, "SF")))
    for _ in range(2):
        bed, front = of(rows, "window")["Bed"], of(rows, "window")["Front"]
        assert (bed[1].quantity, bed[1].unit) == (D("40.00"), "SF")
        record = front[1].inputs[ci.COUNTED_INPUT]
        assert (record["count"], record["inside"], record["inside_rows"]) == (10, 1, 1)
        assert front[1].quantity == D("10.00") and "apart" not in record
        assert record["not_subtracted"] == [
            {
                "component": str(bed[0].component_id),
                "why": "the engineer's quantity is not a count",
            }
        ]
        assert 'the row in "Bed" holds an engineer\'s quantity' in front[1].formula
        assert reasons(bed) == [ci.NOT_SUBTRACTED_REASON]
        assert reasons(front) == [ci.SUMMED_REASON, ci.NOT_SUBTRACTED_REASON]
        rows = await site.correct()
    rows = await site.correct(asset_correction(of(rows, "window")["Bed"], {"reset": True}))
    assert quantities(rows, "window")["Bed"] == ZERO
    assert reasons(of(rows, "window")["Front"]) == [ci.SUMMED_REASON]


async def test_the_row_apart_is_not_made_the_carrying_row_when_the_carrying_row_is_removed(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The bedroom's row stands apart with a typed 2; then the row that carried is removed.
    The bedroom's 2 stays the bedroom's (it is not reread as the property's count): the
    side's row takes the carry and holds the rest of its four."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.correct(asset_correction(of(rows, "window")["Bed"], typed(2, "EA")))
    rows = await site.correct(removal(of(rows, "window")["Front"]))
    for _ in range(3):
        assert quantities(rows, "window") == {
            "Side": D("2.00"),
            "Bed": D("2.00"),
            "Entry": ZERO,
        }, f"revision {site.revision}"
        side = of(rows, "window")["Side"][1].inputs[ci.COUNTED_INPUT]
        assert (side["count"], side["carried"], side.get("engineer_count")) == (4, 2, None)
        rows = await site.correct()


# ------------------------------------------------------------------ what reads the count


async def locksets(site: Counted) -> tuple[Decimal, str]:
    """The structure model's access-control row: one keyed lockset per exterior door found."""
    async with session_scope(site.base.sessionmaker) as session:
        found = (
            await session.execute(
                select(Takeoff)
                .join(Asset, Takeoff.asset_id == Asset.id)
                .where(
                    Asset.study_id == site.seeded.study_id,
                    Asset.revision == site.revision,
                    Asset.component_id.is_(None),
                )
            )
        ).scalars()
        rows = {t.inputs.get("label"): (t.quantity, t.formula) for t in found}
    return rows["access_control"]


DOORS: dict[str, tuple[str, dict[str, int]]] = {
    "Front": ("exterior", {"exterior_door": 1, "outdoor_lighting": 4}),
    "Rear": ("exterior", {"exterior_door": 1}),
    "Entry": ("hallway", {"exterior_door": 1}),
}


async def test_the_locksets_are_one_per_exterior_door_on_the_schedule(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Found in review: two doors outside and one seen again from the hall. ``per_group``
    priced three doors and three locksets; ``once`` priced two doors and one lockset, the
    carrying row's own photograph count. The locksets follow the doors priced."""
    site = Counted(deps, analyzed, activity_env, tmp_path, counted_items="per_group")
    rows = await site.counted(DOORS)
    assert sum(quantities(rows, "exterior_door").values()) == 3
    assert (await locksets(site))[0] == 3
    site.deps = site.with_settings(counted_items="once")
    rows = await site.correct()
    assert sum(quantities(rows, "exterior_door").values()) == 2
    quantity, formula = await locksets(site)
    assert quantity == 2 and formula.startswith("2 exterior doors")
    # The engineer's count on the carrying row, and a row apart: still the doors priced.
    (carrier,) = carriers(rows, "exterior_door")
    rows = await site.correct(asset_correction(of(rows, "exterior_door")[carrier], typed(3, "EA")))
    assert (await locksets(site))[0] == 3 == sum(quantities(rows, "exterior_door").values())
    rows = await site.correct(
        asset_correction(of(rows, "exterior_door")[carrier], {"reset": True}),
        asset_correction(
            of(rows, "exterior_door")["Entry"], DECISIONS["a unit price"], "the entry's quote"
        ),
    )
    assert quantities(rows, "exterior_door")["Entry"] == D("1.00")
    assert (await locksets(site))[0] == 2 == sum(quantities(rows, "exterior_door").values())


# ------------------------------------------------------------------ sides and links


async def test_a_group_whose_type_does_not_say_its_side_is_left_alone(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Found in review: an ``other`` group (what any unknown room type becomes) that is
    really a facade was summed with the rooms. Its windows are now counted on their own, in
    neither sum, and suggested to be the property's (the furnace room's window is very
    likely one of those counted outside); and a condenser in a ``mechanical`` group is one
    an outside group may show again, while a panel there is the furnace room's."""
    groups = {
        "Front": ("exterior", {"window": 6, "ac_condenser": 1, "electrical_panel": 1}),
        "Bed": ("bedroom", {"window": 2}),
        "Unplaced": ("other", {"window": 5}),
        "Unsure": ("ambiguous", {"window": 3}),
        "Equipment": ("mechanical", {"ac_condenser": 1, "electrical_panel": 1, "window": 1}),
    }
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted(groups)
    assert quantities(rows, "window") == {
        "Front": D("6.00"),
        "Bed": ZERO,
        "Unplaced": D("5.00"),
        "Unsure": D("3.00"),
        "Equipment": D("1.00"),
    }
    record = of(rows, "window")["Front"][1].inputs[ci.COUNTED_INPUT]
    assert (record["outside"], record["inside"], record["inside_rows"]) == (6, 2, 1)
    front = of(rows, "window")["Front"][0]
    for group in ("Unplaced", "Unsure", "Equipment"):
        _, takeoff, cost = of(rows, "window")[group]
        assert reasons(of(rows, "window")[group]) == [site_items.SUGGESTED_REASON]
        assert takeoff.inputs[site_items.SUGGESTED_INPUT]["asset"] == str(front.id)
        assert site_items.ITEM_INPUT not in takeoff.inputs and (cost.total or ZERO) > 0
    # The engineer answers: the furnace room's window is one of the six, the others are not.
    rows = await site.correct(
        asset_correction(of(rows, "window")["Equipment"], {"same_item_as": str(front.id)}),
        asset_correction(of(rows, "window")["Unplaced"], {"own_item": True}),
    )
    assert quantities(rows, "window")["Equipment"] == ZERO
    assert quantities(rows, "window")["Unplaced"] == D("5.00")
    assert reasons(of(rows, "window")["Unplaced"]) == []
    condensers = of(rows, "ac_condenser")
    assert sum(reasons(r) == [site_items.SUGGESTED_REASON] for r in condensers.values()) == 1
    assert all(reasons(r) == [] for r in of(rows, "electrical_panel").values())


async def test_a_row_the_engineer_linked_across_the_wall_still_counts_on_its_side(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Found in review: two windows outside, five and one inside. With the one linked to the
    outside row by the engineer the property counted five. It counts six: the link says
    which line the row is on, and the hall still has its window."""
    groups = {
        "Front": ("exterior", {"window": 2, "outdoor_lighting": 4}),
        "Bed": ("bedroom", {"window": 5}),
        "Entry": ("hallway", {"window": 1}),
    }
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted(groups)
    assert carriers(rows, "window") == ["Bed"] and quantities(rows, "window")["Bed"] == D("6.00")
    rows = await site.correct(
        asset_correction(
            of(rows, "window")["Entry"], {"same_item_as": str(of(rows, "window")["Front"][0].id)}
        )
    )
    for _ in range(2):
        assert quantities(rows, "window") == {"Front": ZERO, "Bed": D("6.00"), "Entry": ZERO}
        record = of(rows, "window")["Bed"][1].inputs[ci.COUNTED_INPUT]
        assert (record["count"], record["inside"], record["inside_rows"]) == (6, 6, 2)
        entry = of(rows, "window")["Entry"][1].inputs[site_items.ITEM_INPUT]
        assert (entry["by"], entry["rule"]) == ("engineer", "same_item_as")
        assert folded_on(rows, "window", "Entry").id == of(rows, "window")["Bed"][0].id
        rows = await site.correct()


# ------------------------------------------------------------------ which row carries


def count_correction(row: Row, count: int) -> CorrectionInput:
    return CorrectionInput(
        entity_type="component",
        entity_id=str(row[0].component_id),
        after={"count": count},
        reason="counted again on the photographs",
    )


async def test_the_row_that_carried_keeps_the_carry_when_another_rows_count_overtakes_it(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The side's four windows become seven: more than the front's six. The front's row
    carried and still does (its dollars, its flag and every folded row's pointer stay where
    they were); the count is thirteen."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    assert carriers(rows, "window") == ["Front"]
    rows = await site.at_components(count_correction(of(rows, "window")["Side"], 7))
    for _ in range(3):
        assert carriers(rows, "window") == ["Front"], f"revision {site.revision}"
        assert quantities(rows, "window")["Front"] == D("13.00")
        assert of(rows, "window")["Side"][1].inputs["count"] == 7
        rows = await site.correct()


async def test_two_rows_of_equal_count_keep_one_carrying_row_through_every_revision(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Five windows on each of two outside groups: whichever row carried first carries in
    every later revision, a rejection at each gate and a reopen included (component ids are
    new in every revision, so the rows' order by id is not)."""
    groups = {
        "Front": ("exterior", {"window": 5}),
        "Side": ("exterior", {"window": 5}),
        "Bed": ("bedroom", {"window": 2}),
    }
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted(groups)
    (first,) = carriers(rows, "window")
    for step in range(8):
        if step % 4 == 1:
            await site.reject(stage="components_review")
            rows = await site.build()
        elif step % 4 == 3:
            await site.reopen("components_review")
            rows = await site.build()
        else:
            rows = await site.correct()
        assert carriers(rows, "window") == [first], f"revision {site.revision}"
        assert quantities(rows, "window")[first] == D("10.00")


async def test_a_price_and_a_class_on_the_carrying_row_of_a_tie_hold_through_ten_revisions(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Found in review: five windows on each of two outside groups, and the engineer's price
    and class on the row that carried. With nothing sent after, the window dollars alternated
    between the engineer's 9,000.00 and the table's price as the other row took the carry."""
    groups = {
        "Front": ("exterior", {"window": 5, "outdoor_lighting": 4}),
        "Side": ("exterior", {"window": 5}),
        "Bed": ("bedroom", {"window": 2}),
    }
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted(groups)
    (first,) = carriers(rows, "window")
    rows = await site.correct(
        asset_correction(
            of(rows, "window")[first],
            {**DECISIONS["a unit price"], **DECISIONS["a class"]},
            "quote",
        )
    )
    for _ in range(10):
        assert carriers(rows, "window") == [first], f"revision {site.revision}"
        asset, takeoff, cost = of(rows, "window")[first]
        assert (takeoff.quantity, cost.unit_cost) == (D("10.00"), D("900.00"))
        assert asset.category == DECISIONS["a class"]["category"]
        assert dollars(rows, "window") == D("9000.00"), f"revision {site.revision}"
        rows = await site.correct()


async def test_an_own_item_and_a_typed_count_are_what_a_restore_brings_back(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The second reader's case: revision 2 marks the bedroom's row its own and types eight
    on the carrying row; restored after revision 3, the rows came back as ten and none."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.correct(
        asset_correction(of(rows, "window")["Bed"], {"own_item": True}, "the rear addition"),
        asset_correction(of(rows, "window")["Front"], typed(8, "EA")),
    )
    second = quantities(rows, "window")
    assert (second["Front"], second["Bed"]) == (D("8.00"), D("2.00"))
    rows = await site.correct(
        asset_correction(of(rows, "window")["Bed"], {"own_item": False}),
        asset_correction(of(rows, "window")["Front"], {"reset": True}),
    )
    assert quantities(rows, "window")["Front"] == D("10.00")
    await site.restore(2)
    assert quantities(await site.build(), "window") == second
    assert quantities(await site.correct(), "window") == second


@pytest.mark.parametrize(
    "through",
    [
        "components_review",
        "assets_review",
    ],
)
async def test_a_restored_revision_keeps_the_row_that_carried_and_the_links_it_had(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    through: str,  # noqa: F811
) -> None:
    """Revision 2: the side's count becomes seven (the front still carries). Revision 3: the
    bedroom's row is its own item. Revision 4 removes the front's row, so the side carries,
    and clears the bedroom's link. Revision 5 restores 3: its rows are revision 3's, so the
    front carries and the bedroom is its own, as in 3 and not as in 4 (read from revision 4,
    the restored rows have no ancestor there: no row carried before, the larger count takes
    the carry, and the link is gone)."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.at_components(count_correction(of(rows, "window")["Side"], 7))
    rows = await site.correct(
        asset_correction(of(rows, "window")["Bed"], {"own_item": True}, "the rear addition"),
    )
    third = {k: v for k, v in state(rows).items() if k.startswith("window@")}
    assert carriers(rows, "window") == ["Bed", "Front"]
    assert quantities(rows, "window")["Front"] == D("13.00")
    rows = await site.correct(
        removal(of(rows, "window")["Front"]),
        asset_correction(of(rows, "window")["Bed"], {"own_item": False}),
    )
    assert site.revision == 4 and carriers(rows, "window") == ["Side"]
    await site.restore(3, through)
    assert site.revision == 5
    rows = await site.rows() if through == "assets_review" else await site.build()
    assert {k: v for k, v in state(rows).items() if k.startswith("window@")} == third
    rows = await site.correct()  # and it stands from there
    assert {k: v for k, v in state(rows).items() if k.startswith("window@")} == third


async def test_own_item_counts_a_row_apart_and_clearing_it_folds_the_row_again(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """A bedroom whose windows no outside photograph shows: the engineer says so."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)
    rows = await site.correct(
        asset_correction(of(rows, "window")["Bed"], {"own_item": True}, "the rear addition")
    )
    assert carriers(rows, "window") == ["Bed", "Front"]
    assert quantities(rows, "window") == {
        "Front": D("10.00"),
        "Side": ZERO,
        "Bed": D("2.00"),
        "Entry": ZERO,
    }
    front = of(rows, "window")["Front"][1].inputs[ci.COUNTED_INPUT]
    assert (front["outside"], front["inside"], front["inside_rows"]) == (10, 1, 1)
    bed = of(rows, "window")["Bed"][1]
    assert bed.inputs[site_items.LINK_INPUT]["own"] is True
    assert ci.COUNTED_INPUT not in bed.inputs and site_items.ITEM_INPUT not in bed.inputs
    assert dollars(rows, "window") == (12 * unit).quantize(D("0.01"))
    rows = await site.correct()  # it stands
    assert quantities(rows, "window")["Bed"] == D("2.00")
    rows = await site.correct(asset_correction(of(rows, "window")["Bed"], {"own_item": False}))
    assert carriers(rows, "window") == ["Front"]
    assert quantities(rows, "window")["Bed"] == ZERO
    assert dollars(rows, "window") == (10 * unit).quantize(D("0.01"))


async def test_own_item_on_the_only_row_of_a_side_leaves_the_opening_with_one_side(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """A second garage door inside a garage nobody photographed from outside: both count."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.correct(
        asset_correction(of(rows, "garage_door")["Garage"], {"own_item": True})
    )
    assert quantities(rows, "garage_door") == {"Front": D("1.00"), "Garage": D("1.00")}
    for _, takeoff, _ in of(rows, "garage_door").values():
        assert ci.COUNTED_INPUT not in takeoff.inputs
        assert site_items.ITEM_INPUT not in takeoff.inputs


async def test_the_engineer_confirms_one_suggestion_and_declines_the_other(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """One condenser seen from two places; a panel and a disconnect that are two things."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    unit = await unit_price(site)

    def suggested(label: str) -> tuple[str, str]:
        both = of(rows, label)
        (second,) = [g for g, r in both.items() if reasons(r)]
        (first,) = [g for g in both if g != second]
        return first, second

    unit_first, unit_second = suggested("ac_condenser")
    _, panel_second = suggested("electrical_panel")
    rows = await site.correct(
        asset_correction(
            of(rows, "ac_condenser")[unit_second],
            {"same_item_as": str(of(rows, "ac_condenser")[unit_first][0].id)},
        ),
        asset_correction(of(rows, "electrical_panel")[panel_second], {"own_item": True}),
    )
    for _ in range(2):
        assert quantities(rows, "ac_condenser") == {unit_first: D("1.00"), unit_second: ZERO}
        assert dollars(rows, "ac_condenser") == unit.quantize(D("0.01"))
        folded = of(rows, "ac_condenser")[unit_second]
        assert folded[1].inputs[site_items.ITEM_INPUT]["by"] == "engineer"
        assert folded[2].trail["kind"] == "same_item"
        assert quantities(rows, "electrical_panel") == {"Side": D("1.00"), "Meter": D("1.00")}
        assert dollars(rows, "electrical_panel") == (2 * unit).quantize(D("0.01"))
        # Neither is suggested again.
        for label in ("ac_condenser", "electrical_panel"):
            assert all(reasons(r) == [] for r in of(rows, label).values()), label
        rows = await site.correct()


# ------------------------------------------------------------------ the other settings


async def test_per_group_prices_every_row_on_its_own_count_as_before_the_setting(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path, counted_items="per_group")
    rows = await site.counted()
    unit = await unit_price(site)
    assert quantities(rows, "window") == {
        "Front": D("6.00"),
        "Side": D("4.00"),
        "Bed": D("2.00"),
        "Entry": D("1.00"),
    }
    assert dollars(rows, "window") == (13 * unit).quantize(D("0.01"))
    assert dollars(rows, "garage_door") == (2 * unit).quantize(D("0.01"))
    for row in rows.values():
        assert reasons(row) == []
        assert not {ci.COUNTED_INPUT, site_items.ITEM_INPUT, site_items.SUGGESTED_INPUT} & set(
            row[1].inputs
        )
        assert "own_count" not in row[1].inputs


async def test_suggest_folds_nothing_and_names_the_counted_side_on_the_other_sides_rows(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path, counted_items="suggest")
    rows = await site.counted()
    unit = await unit_price(site)
    assert dollars(rows, "window") == (13 * unit).quantize(D("0.01"))
    windows = of(rows, "window")
    front = windows["Front"][0]
    for group in ("Bed", "Entry"):
        assert reasons(windows[group]) == [site_items.SUGGESTED_REASON]
        assert windows[group][1].inputs[site_items.SUGGESTED_INPUT]["asset"] == str(front.id)
    for group in ("Front", "Side"):
        assert reasons(windows[group]) == []
    assert reasons(of(rows, "exterior_door")["Front"]) == [site_items.SUGGESTED_REASON]
    assert reasons(of(rows, "garage_door")["Garage"]) == [site_items.SUGGESTED_REASON]
    assert not any(ci.COUNTED_INPUT in t.inputs for _, t, _ in rows.values())
    # Confirmed, a suggested row is the engineer's fold and the counted side stands as it was.
    rows = await site.correct(
        asset_correction(windows["Bed"], {"same_item_as": str(front.id)}),
    )
    assert quantities(rows, "window")["Bed"] == ZERO
    assert quantities(rows, "window")["Front"] == D("6.00")
    assert dollars(rows, "window") == (11 * unit).quantize(D("0.01"))


async def test_each_setting_is_its_own(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """``SITE_ITEMS=per_group`` does not turn the counted rule off, nor the reverse."""
    groups = {
        **PROPERTY,
        "Front": ("exterior", {**PROPERTY["Front"][1], "driveway": 1}),
        "Side": ("exterior", {**PROPERTY["Side"][1], "driveway": 1}),
    }
    site = Counted(deps, analyzed, activity_env, tmp_path, site_items="per_group")
    rows = await site.counted(groups)
    assert len(carriers(rows, "driveway")) == 2 and carriers(rows, "window") == ["Front"]
    site.deps = site.with_settings(site_items="once", counted_items="per_group")
    rows = await site.correct()
    assert len(carriers(rows, "driveway")) == 1 and len(carriers(rows, "window")) == 4


# ------------------------------------------------------------------ removals, gates, reopens


async def test_removing_the_carrying_row_passes_the_count_on_and_a_side_removed_ends_the_rule(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.correct(removal(of(rows, "window")["Front"]))
    # The other outside group is all that counts outside now: 4 against the 3 inside.
    assert quantities(rows, "window") == {"Side": D("4.00"), "Bed": ZERO, "Entry": ZERO}
    side = of(rows, "window")["Side"]
    assert side[1].inputs[ci.COUNTED_INPUT]["outside_rows"] == 1 and reasons(side) == []
    rows = await site.correct(removal(side))
    # No outside row is left: the rooms' windows are counted as rooms' windows always were.
    assert quantities(rows, "window") == {"Bed": D("2.00"), "Entry": D("1.00")}
    for _, takeoff, _ in of(rows, "window").values():
        assert ci.COUNTED_INPUT not in takeoff.inputs
        assert "measured_with_asset" not in takeoff.inputs


def state(rows: dict[str, Row]) -> dict[str, Any]:
    """What must not change between revisions, by photo group: each counted row's quantity,
    dollars, the row it is counted with and its flags. Every pointer names a row of the same
    revision."""
    by_id = {str(a.id): key for key, (a, _, _) in rows.items()}
    out: dict[str, Any] = {}
    for key, (asset, takeoff, cost) in sorted(rows.items()):
        host = takeoff.inputs.get("measured_with_asset")
        if key.split("@")[0] not in COUNTED_LABELS:
            continue  # the stub house's own rows (which of two floor rows is first: 116.4)
        if host is not None:
            assert host in by_id, f"{key} is counted with an asset of another revision"
        if (takeoff.inputs.get(site_items.ITEM_INPUT) or {}).get("role") == "with":
            assert cost.trail["item"]["asset"] == host
        named = (takeoff.inputs.get(site_items.SUGGESTED_INPUT) or {}).get("asset")
        if named is not None:
            assert named in by_id, f"{key} names an asset of another revision"
        out[key] = (
            takeoff.quantity,
            cost.total,
            by_id.get(str(host)),
            by_id.get(str(named)),
            takeoff.inputs.get(ci.COUNTED_INPUT),
            sorted(reasons((asset, takeoff, cost))),
        )
    return out


async def settle(site: Counted, rows: dict[str, Row]) -> dict[str, Row]:
    """The engineer's decisions: the garage's row its own, one condenser, two panels, the
    entry counted. (Which of two equal rows Basis names first follows the rows' order, which
    is not fixed between revisions before section 118: every such pair is decided here.)"""
    both = of(rows, "ac_condenser")
    (second,) = [g for g, r in both.items() if reasons(r)]
    (first,) = [g for g in both if g != second]
    (panel,) = [g for g, r in of(rows, "electrical_panel").items() if reasons(r)]
    return await site.correct(
        asset_correction(of(rows, "garage_door")["Garage"], {"own_item": True}),
        asset_correction(both[second], {"same_item_as": str(both[first][0].id)}),
        asset_correction(of(rows, "electrical_panel")[panel], {"own_item": True}),
        asset_correction(of(rows, "exterior_door")["Entry"], typed(3, "EA")),
    )


@pytest.mark.parametrize("stage", ["components_review", "rooms_review"])
async def test_a_rejection_at_an_earlier_gate_keeps_the_counts_and_the_links(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    stage: str,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path)
    before = state(await settle(site, await site.counted()))
    assert before["window@Front"][0] == D("10.00") and before["exterior_door@Entry"][0] == D("3.00")
    await site.reject(stage=stage)
    await site.reject(stage=stage)
    assert state(await site.build()) == before
    assert state(await site.correct()) == before


@pytest.mark.parametrize("through", ["components_review", "assets_review"])
async def test_a_reopen_keeps_the_counts_and_the_links(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,
    through: str,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path)
    before = state(await settle(site, await site.counted()))
    await site.reopen(through)
    after = await site.rows() if through == "assets_review" else await site.build()
    assert state(after) == before
    assert state(await site.correct()) == before
    await site.reopen("assets_review")
    assert state(await site.rows()) == before


# ------------------------------------------------------------------ the regression


async def test_every_row_that_is_not_an_opening_is_written_as_with_the_setting_off(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The same components under ``per_group`` (revision 1) and under ``once`` (revision 2):
    every row that is not a window or a door is the same to the formula, the inputs and the
    cent, apart from the suggestion on a second condenser or panel; and the counted side's
    dollars add up to what its rows were priced at before."""
    site = Counted(deps, analyzed, activity_env, tmp_path, counted_items="per_group")
    rows = await site.counted()
    unit = await unit_price(site)
    others = tuple(
        sorted(
            {k.split("@")[0] for k in rows} - set(OPENINGS) - {"ac_condenser", "electrical_panel"}
        )
    )
    assert {"outdoor_lighting", "signage", "cabinetry", "flooring"} <= set(others)
    before = snapshot(rows, others)
    equipment = {
        label: (quantities(rows, label), dollars(rows, label))
        for label in ("ac_condenser", "electrical_panel")
    }
    site.deps = site.with_settings(counted_items="once")
    rows = await site.correct()
    assert snapshot(rows, others) == before
    for label, was in equipment.items():
        assert (quantities(rows, label), dollars(rows, label)) == was
    assert dollars(rows, "window") == (10 * unit).quantize(D("0.01"))


async def test_a_property_with_each_opening_on_one_side_is_untouched_by_the_default(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted(
        {
            "Front": ("exterior", {"garage_door": 1, "ac_condenser": 2}),
            "Rear": ("exterior", {"exterior_door": 1}),
            "Bed": ("bedroom", {"window": 2}),
            "Office": ("office", {"window": 1}),
        }
    )
    for row in rows.values():
        assert reasons(row) == []
        assert not {ci.COUNTED_INPUT, site_items.ITEM_INPUT, site_items.SUGGESTED_INPUT} & set(
            row[1].inputs
        )
    assert quantities(rows, "window") == {"Bed": D("2.00"), "Office": D("1.00")}


def test_a_folded_row_of_another_class_is_said_and_a_row_with_no_reading_is_not() -> None:
    """The class half of the comparison, on the helper itself: two readings that disagree are
    said, a row with no reading contradicts nothing, and only an opening's fold is compared."""
    from types import SimpleNamespace

    from basis.activities.process_assets import _folded_differs
    from basis.db.enums import Bucket

    def row(material: str | None, bucket: Bucket | None) -> Any:
        return SimpleNamespace(material=material), SimpleNamespace(bucket=bucket)

    opening = site_items.Membership(uuid.uuid4(), "basis", ci.RULE_OPENING)
    carrier_component, carrier_asset = row("vinyl", Bucket.Y39)
    host = SimpleNamespace(component=carrier_component, asset=carrier_asset)
    component, asset = row("vinyl", Bucket.Y5)
    assert _folded_differs(component, asset, opening, host) == {  # type: ignore[arg-type]
        "class": {"this_row": Bucket.Y5.value, "priced_as": Bucket.Y39.value}
    }
    component, asset = row(None, None)
    assert _folded_differs(component, asset, opening, host) == {}  # type: ignore[arg-type]
    site_fold = site_items.Membership(uuid.uuid4(), "basis", site_items.RULE_ONCE)
    component, asset = row("wood", Bucket.Y5)
    assert _folded_differs(component, asset, site_fold, host) == {}  # type: ignore[arg-type]
