"""Windows and doors counted by side of the building (EVAL_REPORT 191, ``COUNTED_SIDES``).

A made-up house through ``ProcessAssets``: a front photographed twice (a close view of 3
windows, a whole view of 4), a left side of 2 windows and the garage door, a right side of 3,
no photo of the rear, a gas-meter photo showing 1 of the right side's windows again, and a
bedroom of 3 windows. The room step's rows count the front 7 (both photos added), so today's
rule prices 13 windows from outside.

* ``COUNTED_SIDES=max``: the windows are priced at 9 (4 + 2 + 3) on one row, whose formula and
  record name every side's photos (document, file, count, no date taken, the upload day), the
  rear as not photographed and the gas meter as tied to no side, each flagged;
* ``off`` (the default): today's rule, with no by-side record anywhere;
* the side rule stands aside where no group is named for a side, and under ``suggest`` and
  ``per_group``;
* every row that is not an opening is written as with the setting off.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from lifecycletest_support import SeededStudy, _document

from basis.activities import Deps
from basis.activities.process_assets import ProcessAssets
from basis.db.enums import DocumentKind
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain import counted_items as ci
from basis.domain import opening_sides
from basis.vision.rooms import ROOM_INVENTORY_SOURCE

from .conftest import Env
from .test_counted_items_pipeline import Counted, dollars, quantities, reasons
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture
from .test_site_items_pipeline import Row, carriers, of, snapshot

pytestmark = pytest.mark.integration

D = Decimal
ZERO = D("0.00")
OPENINGS = ("window", "exterior_door", "garage_door")
# group -> (room type, {photo file: its own counts}, the room step's counts)
Groups = dict[str, tuple[str, dict[str, dict[str, int]], dict[str, int]]]
HOUSE: Groups = {
    "Property Front": (
        "exterior",
        {
            "04_Property Front.jpg": {"window": 3, "exterior_door": 1},
            "05_Property Front.jpg": {"window": 4, "exterior_door": 1, "outdoor_lighting": 2},
        },
        {"window": 7, "exterior_door": 1, "outdoor_lighting": 2},
    ),
    "Property Left Side": (
        "exterior",
        {"06_Property Left Side.jpg": {"window": 2, "garage_door": 1}},
        {"window": 2, "garage_door": 1},
    ),
    "Property Right Side": (
        "exterior",
        {"07_Property Right Side.jpg": {"window": 3}},
        {"window": 3},
    ),
    "Gas Meter": ("exterior", {"12_Gas Meter.jpg": {"window": 1}}, {"window": 1}),
    "Bed": ("bedroom", {"20_Bed.jpg": {"window": 3}}, {"window": 3}),
    "Garage": ("garage", {"30_Garage.jpg": {"garage_door": 1}}, {"garage_door": 1}),
}


class Sides(Counted):
    """The made-up house: every photo's own rows and each group's room-step rows."""

    async def sided(self, groups: Groups | None = None) -> dict[str, Row]:
        await seed_extraction(self.base, self.seeded, MEASURED_FIELDS)
        async with session_scope(self.base.sessionmaker) as session:
            repo = RoomRepository(session)
            for name, (room_type, photos, inventory) in (groups or HOUSE).items():
                room, _ = await repo.get_or_create(
                    study_id=self.seeded.study_id,
                    revision=1,
                    name=name,
                    room_type=room_type,
                    source="stub",
                )
                for file, counts in photos.items():
                    photo, _ = await _document(
                        session,
                        self.seeded.study_id,
                        self.seeded.owner_id,
                        DocumentKind.PHOTO,
                        file,
                    )
                    await repo.assign_photo(
                        study_id=self.seeded.study_id,
                        document_id=photo,
                        room_id=room.id,
                        revision=1,
                    )
                    for label, n in counts.items():
                        await repo.add_component(
                            study_id=self.seeded.study_id,
                            revision=1,
                            document_id=photo,
                            room_id=room.id,
                            label=label,
                            material=None,
                            attachment=None,
                            confidence=0.9,
                            raw={"source": "vision", "count": n},
                        )
                for label, n in inventory.items():
                    await repo.add_component(
                        study_id=self.seeded.study_id,
                        revision=1,
                        document_id=None,
                        room_id=room.id,
                        label=label,
                        material=None,
                        attachment=None,
                        confidence=0.9,
                        raw={"source": ROOM_INVENTORY_SOURCE, "count": n, "group": name},
                    )
        await self.env.run(ProcessAssets(self.deps).run, process(self.seeded))
        return await self.rows()


async def unit_price(site: Sides) -> Decimal:
    """What one window costs in this study (every counted label here is priced as one)."""
    (_, takeoff, cost) = of(await site.rows(), "outdoor_lighting")["Property Front"]
    assert cost.total is not None
    return cost.total / takeoff.quantity


def by_side_records(rows: dict[str, Row]) -> list[Any]:
    return [
        t.inputs[ci.COUNTED_INPUT]["by_side"]
        for _, t, _ in rows.values()
        if ci.COUNTED_INPUT in (t.inputs or {}) and "by_side" in t.inputs[ci.COUNTED_INPUT]
    ]


async def test_windows_are_counted_by_side_on_one_row(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Sides(deps, analyzed, activity_env, tmp_path, counted_sides="max")
    rows = await site.sided()
    unit = await unit_price(site)
    windows = of(rows, "window")
    assert carriers(rows, "window") == ["Property Front"]
    assert quantities(rows, "window") == {
        "Property Front": D("9.00"),
        "Property Left Side": ZERO,
        "Property Right Side": ZERO,
        "Gas Meter": ZERO,
        "Bed": ZERO,
    }
    _, takeoff, cost = windows["Property Front"]
    assert cost.total == (9 * unit).quantize(D("0.01")) and dollars(rows, "window") == cost.total
    record = takeoff.inputs[ci.COUNTED_INPUT]
    assert (record["count"], record["counted_on"], record["outside"], record["inside"]) == (
        9,
        "outside",
        9,
        3,
    )
    sides = record["by_side"]
    assert sides["rule"] == opening_sides.RULE and sides["count"] == 9
    assert [(s["side"], s["count"]) for s in sides["sides"]] == [
        ("front", 4),
        ("left", 2),
        ("right", 3),
    ]
    front = sides["sides"][0]["photos"]
    assert [(p["file"], p["count"], p["group"]) for p in front] == [
        ("04_Property Front.jpg", 3, "Property Front"),
        ("05_Property Front.jpg", 4, "Property Front"),
    ]
    # The source date: none in the file; the upload day is said where the document has one.
    assert all(p["taken"] is None and "uploaded" in p for p in front)
    assert sides["missing"] == ["rear"]
    assert sides["untied"] == [{"group": "Gas Meter", "count": 1}]
    assert "front 4 (the largest of 2 photos)" in (takeoff.formula or "")
    assert "no photo of the rear: not counted" in (takeoff.formula or "")
    # Not a sum of groups any more; the missing side and the untied group are flagged.
    assert reasons(windows["Property Front"]) == ["site:COUNT_UNTIED_VIEWS:Gas Meter"]
    assert "measure:SIDE_NOT_PHOTOGRAPHED:rear" in (
        windows["Property Front"][0].review_reason or ""
    )
    # The door: seen in both front photos, once; the garage door: the left side's one,
    # the garage's row folded onto it.
    assert sum(quantities(rows, "exterior_door").values()) == D("1.00")
    assert sum(quantities(rows, "garage_door").values()) == D("1.00")


async def test_off_is_todays_rule_with_no_by_side_record(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    site = Sides(deps, analyzed, activity_env, tmp_path)
    assert site.deps.settings.counted_sides == "off"
    rows = await site.sided()
    windows = of(rows, "window")
    # Today: the four outside groups added, 13, flagged as a sum.
    assert sum(quantities(rows, "window").values()) == D("13.00")
    (carrier,) = carriers(rows, "window")
    assert reasons(windows[carrier]) == [ci.SUMMED_REASON]
    assert by_side_records(rows) == []
    assert "SIDE_NOT_PHOTOGRAPHED" not in " ".join(
        a.review_reason or "" for a, _, _ in rows.values()
    )


@pytest.mark.parametrize("mode", ["suggest", "per_group"])
async def test_the_side_rule_needs_counted_items_once(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
    mode: str,
) -> None:
    site = Sides(deps, analyzed, activity_env, tmp_path, counted_items=mode, counted_sides="max")
    rows = await site.sided()
    assert by_side_records(rows) == []
    assert "window@Property Front" in rows


async def test_no_group_named_for_a_side_stands_aside(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    unnamed: Groups = {
        "Outside 1": ("exterior", {"a.jpg": {"window": 4}}, {"window": 4}),
        "Outside 2": ("exterior", {"b.jpg": {"window": 3}}, {"window": 3}),
        "Bed": ("bedroom", {"c.jpg": {"window": 2}}, {"window": 2}),
    }
    site = Sides(deps, analyzed, activity_env, tmp_path, counted_sides="max")
    rows = await site.sided(unnamed)
    # Today's count (4 + 3 from outside), the reason the side rule stood aside recorded.
    assert sum(quantities(rows, "window").values()) == D("7.00")
    (record,) = by_side_records(rows)
    assert "no outside photo group is named for a side" in record["stood_aside"]


async def test_the_rows_that_are_not_openings_are_unchanged_and_a_rejection_keeps_it(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    tmp_path: Path,  # noqa: F811
) -> None:
    """The same components with the setting off (revision 1) and on (revision 2, after a
    rejection at the assets review, which carries every photo's own rows): every row that is
    not a window or a door is the same to the formula, the inputs and the cent, and the
    windows go from 13 to 9."""
    site = Sides(deps, analyzed, activity_env, tmp_path)
    rows = await site.sided()
    labels = tuple(sorted({k.split("@")[0] for k in rows} - set(OPENINGS)))
    assert "outdoor_lighting" in labels
    before = snapshot(rows, labels)
    assert sum(quantities(rows, "window").values()) == D("13.00")
    site.deps = site.with_settings(counted_sides="max")
    rows = await site.correct()
    assert site.revision == 2
    assert snapshot(rows, labels) == before
    assert sum(quantities(rows, "window").values()) == D("9.00")
    (record,) = [r for r in by_side_records(rows) if r.get("count") == 9]
    assert [s["side"] for s in record["sides"]] == ["front", "left", "right"]
