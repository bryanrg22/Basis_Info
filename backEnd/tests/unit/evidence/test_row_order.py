"""The result and the export in an order that is the same in every revision (EVAL_REPORT 118;
``ScheduleRow.order``, ``basis.evidence.result.stable_order``, ``assemble_pack``).

Pure, on fabricated rows:

* the depreciation and the allocation each give their last cents to the first of the rows
  that tie: rows that carry an ``order`` take them by it whatever their ids, so two revisions
  whose ids run opposite ways allocate every row the same; rows that carry none are taken in
  asset id order, exactly as before;
* the export lists a revision whose takeoffs record a lineage by room, label and category as
  it always did, then by what the row is in place of its id, and its summary allocates in
  that order; a revision with no lineage recorded is listed and allocated as before.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from decimal import Decimal
from typing import Any

from basis.db.enums import Bucket, ClassificationMethod
from basis.db.models import Asset, Component, CostEstimate, Room, Takeoff
from basis.domain.row_order import LINEAGE, ORDERED_AS
from basis.evidence.pack import assemble_pack
from basis.evidence.result import ScheduleRow, compute_result, stable_order

from .evidencetest_rows import KITCHEN, STUDY, rows
from .test_result import PRODUCED, clean, intake

D = Decimal
CONCEALED = [r for r in PRODUCED if r.concealed and r.rcn is not None]
# Five windows at one cost: depreciated at 25 % each is 2,499.9975, so the depreciation has a
# cent to place among them and the allocation another.
TWINS = 5
HIGH, LOW = (D("2500.00"), D("2424.24")), (D("2499.99"), D("2424.23"))


def revision(ids: list[int], *, ordered: bool) -> list[ScheduleRow]:
    """The house with five equal windows; window ``k`` has asset id ``ids[k]`` and, when
    ``ordered``, the place ``k`` among them."""
    windows = [
        ScheduleRow(
            str(uuid.UUID(int=ids[k])),
            "Window",
            "y39",
            D("3333.33"),
            label="window",
            order=("Kitchen", "window", "Window", f"{k:03d}") if ordered else (),
        )
        for k in range(TWINS)
    ]
    carpet = ScheduleRow(
        str(uuid.UUID(int=1)),
        "Carpet",
        "y5",
        D("20000.00") - TWINS * D("3333.33"),
        label="carpet",
        order=("Bedroom", "carpet", "Carpet") if ordered else (),
    )
    concealed = [
        replace(r, order=("", r.label or "", r.category) if ordered else ()) for r in CONCEALED
    ]
    return [*concealed, *windows, carpet]


def allocated(rows: list[ScheduleRow]) -> dict[str, tuple[D, D]]:
    """``{asset id: (depreciated, allocated)}`` of the windows."""
    result = compute_result(rows, intake(purchase_price="180000.00"), 1, clean())  # type: ignore[arg-type]
    assert result.blockers == [] and result.allocation is not None
    windows = {r.asset_id for r in rows if r.label == "window"}
    return {
        str(a.asset_id): (a.rcnld or D(0), a.allocated)
        for a in result.allocation.assets
        if str(a.asset_id) in windows
    }


def test_the_last_cents_follow_the_rows_order_not_their_ids() -> None:
    up, down = [101, 102, 103, 104, 105], [205, 204, 203, 202, 201]

    def by_window(ids: list[int], *, ordered: bool) -> list[tuple[D, D]]:
        got = allocated(revision(ids, ordered=ordered))
        return [got[str(uuid.UUID(int=i))] for i in ids]

    # With their order: the same windows take the cents in both revisions.
    first = by_window(up, ordered=True)
    assert first == by_window(down, ordered=True)
    assert sorted(set(first)) == [LOW, HIGH]  # there were cents to place among equals
    assert first[0] == HIGH and first[-1] == LOW  # the first in order takes one
    # Without it (a revision built before, a caller that gives none): by asset id, so the
    # revision whose ids run the other way gives them to the other windows. The defect.
    assert by_window(up, ordered=False) == first
    assert by_window(down, ordered=False) == list(reversed(first))


def test_every_list_of_the_result_is_in_that_order() -> None:
    rows = revision([105, 104, 103, 102, 101], ordered=True)
    result = compute_result(rows, intake(purchase_price="180000.00"), 1, clean())  # type: ignore[arg-type]
    assert result.allocation is not None and result.structure is not None
    listed = [str(a.asset_id) for a in result.allocation.assets]
    by_order = [r.asset_id for r in sorted(rows, key=lambda r: r.order)]
    assert listed == by_order and listed != sorted(listed)
    labels = [c.label for c in result.structure.concealed]
    assert labels == sorted(labels)  # the concealed rows by label, not by id
    # No order given: asset id order, as it always was.
    plain = revision([105, 104, 103, 102, 101], ordered=False)
    before = compute_result(plain, intake(purchase_price="180000.00"), 1, clean())  # type: ignore[arg-type]
    assert before.allocation is not None
    ids = [str(a.asset_id) for a in before.allocation.assets]
    assert ids == sorted(ids)
    # The totals do not depend on the order at all.
    assert before.allocation.total == result.allocation.total
    assert before.allocation.rows_sum == result.allocation.rows_sum
    assert [(b.bucket, b.allocated) for b in before.allocation.by_bucket] == [
        (b.bucket, b.allocated) for b in result.allocation.by_bucket
    ]


def test_rows_without_an_order_come_first_by_id_beside_rows_that_have_one() -> None:
    """Never in one revision (``process_assets`` writes all of its rows or none), but a mix is
    still one fixed order."""
    rows = revision([103, 101, 102, 105, 104], ordered=True)
    mixed = [
        replace(r, order=()) if r.label == "window" and n % 2 else r for n, r in enumerate(rows)
    ]
    result = compute_result(mixed, intake(purchase_price="180000.00"), 1, clean())  # type: ignore[arg-type]
    assert result.allocation is not None
    listed = [str(a.asset_id) for a in result.allocation.assets]
    assert listed == [r.asset_id for r in sorted(mixed, key=lambda r: (r.order, r.asset_id))]
    bare = [r.asset_id for r in mixed if not r.order]
    assert listed[: len(bare)] == sorted(bare)


# --------------------------------------------------------------------------- the export


def tied() -> dict[str, Any]:
    """The pack rows plus three identical kitchen windows whose asset ids run against their
    lineage, and a fourth of another material."""
    data = rows()
    lineage = {n: uuid.UUID(int=900 + n) for n in range(4)}
    for n in range(4):
        component = uuid.UUID(int=40 - n)  # ids descending as the lineage ascends
        asset = uuid.UUID(int=60 - n)
        data["components"][component] = Component(
            id=component,
            study_id=STUDY,
            revision=1,
            room_id=KITCHEN,
            label="window",
            material="wood" if n == 3 else "vinyl",
            raw={"count": 1, "seen_in": ["p1"], "photos": ["p1"]},
        )
        data["assets"].append(
            Asset(
                id=asset,
                study_id=STUDY,
                revision=1,
                component_id=component,
                category="Windows",
                bucket=Bucket.Y27_5,
                recovery_period=D("27.5"),
                irs_section="1250",
                method=ClassificationMethod.RULE,
                confidence=0.9,
                needs_review=False,
            )
        )
        data["takeoffs"][asset] = Takeoff(
            asset_id=asset, quantity=D(1), unit="EA", formula="w", inputs={LINEAGE: str(lineage[n])}
        )
        data["costs"][asset] = CostEstimate(asset_id=asset, unit_cost=D("280"), total=D("280.00"))
    for asset_id, takeoff in data["takeoffs"].items():
        if takeoff.inputs is None:
            takeoff.inputs = {LINEAGE: str(asset_id)}
    return data


def test_the_export_lists_tied_rows_by_what_they_are_not_by_id() -> None:
    data = tied()
    pack = assemble_pack(**data)
    windows = [a for a in pack.assets if a.label == "window"]
    # The three vinyl windows in the order of their lineage (their ids run the other way),
    # then the wood one: material before lineage.
    assert [(a.material, a.takeoff_inputs[LINEAGE]) for a in windows] == [
        ("vinyl", str(uuid.UUID(int=900))),
        ("vinyl", str(uuid.UUID(int=901))),
        ("vinyl", str(uuid.UUID(int=902))),
        ("wood", str(uuid.UUID(int=903))),
    ]
    assert [a.id for a in windows[:3]] == sorted((a.id for a in windows[:3]), reverse=True)
    # The leading order is the export's own: room, label, category.
    assert [(a.room_name, a.label) for a in pack.assets] == [
        ("Bathroom", "toilet"),
        ("Kitchen", "carpet"),
        ("Kitchen", "kitchen_cabinet"),
        *[("Kitchen", "window")] * 4,
    ]
    # The lists of ids follow the same order.
    assert pack.summary["assets_without_cost"] == [a.id for a in pack.assets if a.total is None]
    without = pack.summary["assets_without_evidence"]
    assert without == [a.id for a in pack.assets if not a.citations] and len(without) == 5


def test_the_export_and_the_result_order_a_row_by_the_same_key() -> None:
    """``stable_order`` is what both sort by: the pack's order is the order of its keys."""
    data = tied()
    pack = assemble_pack(**data)
    keys = {}
    for asset in data["assets"]:
        component = data["components"][asset.component_id]
        room = data["rooms"][component.room_id]
        keys[str(asset.id)] = stable_order(
            asset, component, room, data["takeoffs"][asset.id].inputs
        )
    assert all(keys.values())
    assert [a.id for a in pack.assets] == sorted(keys, key=lambda i: keys[i])
    # The key: room, label, category, then the component's, the asset id last.
    asset = data["assets"][-1]
    key = keys[str(asset.id)]
    assert key[:3] == ("Kitchen", "window", "Windows") and key[-1] == str(asset.id)
    assert str(uuid.UUID(int=903)) in key  # the recorded lineage, not the component's id


def test_a_revision_with_no_lineage_recorded_is_listed_as_before() -> None:
    data = tied()
    for takeoff in data["takeoffs"].values():
        takeoff.inputs = {k: v for k, v in (takeoff.inputs or {}).items() if k != LINEAGE}
    pack = assemble_pack(**data)
    assert [a.id for a in pack.assets] == [
        a.id
        for a in sorted(
            pack.assets, key=lambda a: (a.room_name or "", a.label or "", a.category, a.id)
        )
    ]
    windows = [a.id for a in pack.assets if a.label == "window"]
    assert windows == sorted(windows)  # by asset id, vinyl and wood alike
    assert pack.summary["assets_without_cost"] == sorted(pack.summary["assets_without_cost"])
    without = pack.summary["assets_without_evidence"]
    assert without == sorted(without)
    for asset in data["assets"]:
        assert stable_order(asset, None, None, data["takeoffs"][asset.id].inputs) == ()
    room = Room(id=KITCHEN, study_id=STUDY, revision=1, name="Kitchen", room_type="kitchen")
    assert stable_order(data["assets"][0], None, room, None) == ()


def test_a_copy_of_a_revision_with_no_lineage_is_listed_and_allocated_as_that_revision() -> None:
    """A reopen at the assets review of a revision built before: each copy has a new id and
    records the asset it copies (``ordered_as``). The export keeps its leading order with
    that id in place of the copy's own, and the result is taken in that id's order."""
    data = tied()
    originals = {}
    for n, asset in enumerate(sorted(data["assets"], key=lambda a: str(a.id))):
        # The copies' own ids run opposite to the ids of the assets they copy.
        originals[asset.id] = str(uuid.UUID(int=5000 - n))
    for asset_id, takeoff in data["takeoffs"].items():
        takeoff.inputs = {
            **{k: v for k, v in (takeoff.inputs or {}).items() if k != LINEAGE},
            ORDERED_AS: originals[asset_id],
        }
    pack = assemble_pack(**data)
    copied = [a.takeoff_inputs[ORDERED_AS] for a in pack.assets]
    assert [(a.room_name, a.label) for a in pack.assets][:3] == [
        ("Bathroom", "toilet"),
        ("Kitchen", "carpet"),
        ("Kitchen", "kitchen_cabinet"),
    ]
    windows = [a for a in pack.assets if a.label == "window"]
    assert [a.takeoff_inputs[ORDERED_AS] for a in windows] == sorted(
        a.takeoff_inputs[ORDERED_AS] for a in windows
    )
    assert [a.id for a in windows] == sorted((a.id for a in windows), reverse=True)
    without = pack.summary["assets_without_evidence"]
    by_id = {a.id: a.takeoff_inputs[ORDERED_AS] for a in pack.assets}
    assert [by_id[i] for i in without] == sorted(by_id[i] for i in without)
    for asset in data["assets"]:
        inputs = data["takeoffs"][asset.id].inputs
        assert stable_order(asset, None, None, inputs) == (originals[asset.id],)
    assert len(set(copied)) == len(copied)
    # The result: rows in the order of the assets they copy, whatever their own ids.
    rows = [
        replace(r, order=(f"{9 - n:03d}",) if r.label == "window" else ())
        for n, r in enumerate(revision([101, 102, 103, 104, 105], ordered=False))
    ]
    got = allocated(rows)
    windows_in_order = sorted((r for r in rows if r.label == "window"), key=lambda r: r.order)
    assert got[windows_in_order[0].asset_id] == HIGH and got[windows_in_order[-1].asset_id] == LOW
