"""One counted item is priced once: openings seen from both sides, equipment seen twice
(EVAL_REPORT 120).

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
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from lifecycletest_support import SeededStudy, _document

from basis.activities import Deps
from basis.activities.process_assets import ProcessAssets
from basis.api.schemas.outputs import CostTrailOut
from basis.db.enums import DocumentKind
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain import cost_trail, site_items
from basis.domain import counted_items as ci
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
        self, groups: dict[str, tuple[str, dict[str, int]]] | None = None
    ) -> dict[str, Row]:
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
                        material=None,
                        attachment=None,
                        confidence=0.9,
                        raw={"source": "vision", "count": count, "group": name},
                    )
        await self.env.run(ProcessAssets(self.deps).run, process(self.seeded))
        return await self.rows()


def quantities(rows: dict[str, Row], label: str) -> dict[str, Decimal]:
    return {g: t.quantity for g, (_, t, _) in of(rows, label).items()}


def dollars(rows: dict[str, Row], label: str) -> Decimal:
    return sum((c.total or ZERO for _, _, c in of(rows, label).values()), ZERO)


def reasons(row: Row) -> list[str]:
    return [r for r in (row[0].review_reason or "").split("; ") if r.startswith("site:")]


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
        assert ci.COUNTED_INPUT not in front[1].inputs and reasons(front) == []
        assert dollars(rows, "window") == (8 * unit).quantize(D("0.01"))
        rows = await site.correct()
    # Reset: the row is Basis's again, with the sum and its flag.
    rows = await site.correct(asset_correction(of(rows, "window")["Front"], {"reset": True}))
    assert quantities(rows, "window")["Front"] == D("10.00")
    assert reasons(of(rows, "window")["Front"]) == [ci.SUMMED_REASON]


async def test_a_quantity_typed_on_another_row_makes_that_row_carry_the_count(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """Section 119's rule for a shared item: whichever row the engineer measured carries it."""
    site = Counted(deps, analyzed, activity_env, tmp_path)
    rows = await site.counted()
    rows = await site.correct(asset_correction(of(rows, "window")["Bed"], typed(9, "EA")))
    for _ in range(2):
        assert carriers(rows, "window") == ["Bed"]
        assert quantities(rows, "window") == {
            "Front": ZERO,
            "Side": ZERO,
            "Bed": D("9.00"),
            "Entry": ZERO,
        }
        assert folded_on(rows, "window", "Front").id == of(rows, "window")["Bed"][0].id
        rows = await site.correct()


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
