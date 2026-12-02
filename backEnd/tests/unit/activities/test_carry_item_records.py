"""A copied revision's item records name the copied rows (EVAL_REPORT 119, 119.9).

A reopen or a restore at the assets review copies every asset with its takeoff and cost
(``carry_revision._carry_assets``). The row a quantity is carried by is renamed wherever it is
quoted (EVAL_REPORT 118). The records of an item several rows show name other rows too, by
asset and by component: each must name the copy, in the takeoff inputs, in the copy of them
the cost trail keeps, in a ``same_item`` trail's ``item`` and in the pricing an engineer's
price replaced. A record that names a row of an earlier revision is left as it is.
"""

from __future__ import annotations

from basis.activities.carry_revision import ITEM_RECORDS, _copied_trail, _repointed
from basis.domain import site_items

OLD_HOST, NEW_HOST = "asset-old-host", "asset-new-host"
OLD_ROW, NEW_ROW = "component-old-row", "component-new-row"
OLD_OTHER, NEW_OTHER = "component-old-other", "component-new-other"
POINTERS = {OLD_HOST: NEW_HOST, OLD_ROW: NEW_ROW, OLD_OTHER: NEW_OTHER}


def test_the_three_item_records_are_the_ones_repointed() -> None:
    assert set(ITEM_RECORDS) == {
        site_items.ITEM_INPUT,
        site_items.SUGGESTED_INPUT,
        site_items.LINK_INPUT,
    }


def test_each_item_record_names_the_copies_and_nothing_else_is_touched() -> None:
    inputs = {
        site_items.ITEM_INPUT: {
            "role": "carrier",
            "components": [OLD_ROW, OLD_OTHER, "a-row-that-was-not-copied"],
            "by": ["basis", "engineer"],
        },
        site_items.SUGGESTED_INPUT: {"asset": OLD_HOST, "component": OLD_ROW},
        site_items.LINK_INPUT: {
            "same_as_component": OLD_OTHER,
            "from_asset_id": "an-asset-of-an-earlier-revision",
            "revision": 3,
        },
        # An asset correction names the asset it corrected, of an earlier revision.
        "asset_correction": {"from_asset_id": OLD_HOST, "after": {"note": OLD_ROW}},
        "note": OLD_HOST,
    }
    assert _repointed(inputs, POINTERS) == {
        site_items.ITEM_INPUT: {
            "role": "carrier",
            "components": [NEW_ROW, NEW_OTHER, "a-row-that-was-not-copied"],
            "by": ["basis", "engineer"],
        },
        site_items.SUGGESTED_INPUT: {"asset": NEW_HOST, "component": NEW_ROW},
        site_items.LINK_INPUT: {
            "same_as_component": NEW_OTHER,
            "from_asset_id": "an-asset-of-an-earlier-revision",
            "revision": 3,
        },
        "asset_correction": {"from_asset_id": OLD_HOST, "after": {"note": OLD_ROW}},
        "note": OLD_HOST,
    }
    assert _repointed(None, POINTERS) is None
    assert _repointed({"count": 1}, POINTERS) == {"count": 1}


def test_a_folded_rows_trail_names_the_copy_of_the_row_that_carries_it() -> None:
    with_item = {"role": "with", "asset": OLD_HOST, "component": OLD_ROW, "by": "engineer"}
    trail = {
        "kind": "same_item",
        "total": "0.00",
        "item": {"asset": OLD_HOST, "component": OLD_ROW, "by": "engineer", "rule": "x"},
        "quantity": {
            "formula": f"the same item, set by the engineer: see asset {OLD_HOST}",
            "inputs": {"measured_with_asset": OLD_HOST, site_items.ITEM_INPUT: with_item},
        },
    }
    copied = _copied_trail(trail, (OLD_HOST, NEW_HOST), None, POINTERS)
    assert copied["item"] == {
        "asset": NEW_HOST,
        "component": NEW_ROW,
        "by": "engineer",
        "rule": "x",
    }
    assert copied["quantity"]["formula"].endswith(f"see asset {NEW_HOST}")
    assert copied["quantity"]["inputs"] == {
        "measured_with_asset": NEW_HOST,
        site_items.ITEM_INPUT: {**with_item, "asset": NEW_HOST, "component": NEW_ROW},
    }
    assert copied["total"] == "0.00" and trail["item"]["asset"] == OLD_HOST  # the source is kept


def test_a_carrying_row_under_an_engineers_price_is_repointed_in_the_pricing_it_replaced() -> None:
    """The row that carries an item holds an engineer's unit price: its trail keeps the
    table's pricing as ``replaced``, with the takeoff inputs a second time."""
    carrier = {"role": "carrier", "components": [OLD_ROW], "by": ["basis"]}
    quantity = {"formula": "count", "inputs": {site_items.ITEM_INPUT: carrier}}
    trail = {
        "kind": "engineer_price",
        "quantity": quantity,
        "replaced": {"kind": "unpriced", "quantity": quantity, "replaced": None},
    }
    copied = _copied_trail(trail, None, None, POINTERS)
    now = {"role": "carrier", "components": [NEW_ROW], "by": ["basis"]}
    assert copied["quantity"]["inputs"][site_items.ITEM_INPUT] == now
    assert copied["replaced"]["quantity"]["inputs"][site_items.ITEM_INPUT] == now
    # Without the pointers (main's call before this change) the records are left as stored.
    assert _copied_trail(trail, None, None) == trail
