"""evals.draft_shape_check (EVAL_REPORT 173): the candidates are the product's rules under
plain names, a house is scored on the product's own drafts and measures, the planted mistakes
are made on the footprint's plane and put back, the table counts each reading once and only on
the roofs the product drafts, the chosen rule's flag and refuse are measured on the rows, and
a re-read is "the same" only to the corner. Scripted inputs: the synthetic gable house of
``tests/unit/geo``, no stored points, no network."""

from __future__ import annotations

import math
from typing import Any

import pytest

from basis.domain import measure_drafts as md
from basis.geo import polygons, shell
from evals import combine_sources as cs
from evals import draft_shape_check as dsc

from ..geo.test_shell import cloud, derive
from ..geo.test_structures_and_size_check import K_LAT

REC = shell.as_record(derive(cloud(), overhang_m=0.5))


def moved(ring: list[list[float]], east_m: float) -> list[list[float]]:
    k = K_LAT * math.cos(math.radians(ring[0][1]))
    return [[p[0] + east_m / k, p[1]] for p in ring]


def foot(ring: list[list[float]]) -> dict[str, Any]:
    return {"name": "USA Structures", "outline": ring, "area_m2": float(md._ring_m2(ring))}


def test_the_candidates_are_named_by_their_lines_and_cover_the_brief() -> None:
    names = [c.name for c in dsc.candidates()]
    assert len(names) == len(set(names))
    for name in (
        "overlap >= 0.5",
        "overlap >= 0.5, centres <= 3 m",
        "overlap >= 0.5, turn <= 10 deg",
        "aligned overlap >= 0.6",
        "Hausdorff <= 6 m",
        "footprint covered >= 0.7",
        "roof on footprint >= 0.6",
    ):
        assert name in names
    chosen = [c for c in dsc.candidates() if c.rule == md.SHAPE_RULE]
    assert [c.name for c in chosen] == ["aligned overlap >= 0.6"]


def test_flags_is_the_rule_on_the_stored_measures() -> None:
    m = md.shape_measures(REC, foot(moved(REC["roof_outline"], 30.0)))
    stored = dsc.measures_dict(m)
    assert stored is not None and "name" not in stored
    assert dsc.flags(md.ShapeRule(iou_min=0.5), stored) is True
    assert dsc.flags(md.ShapeRule(), stored) is False
    assert dsc.flags(md.ShapeRule(iou_min=0.5), None) is None


def test_a_house_is_scored_on_the_products_drafts_and_measures() -> None:
    row = dsc.score_house(REC, foot(REC["roof_outline"]))
    assert row["labels"] == ["siding", "roof", "gutter"] and row["size_agrees"] is True
    assert row["measures"]["iou"] == pytest.approx(1.0)
    assert set(row["planted"]) == set(cs.BREAKS)
    other = row["planted"]["another building"]["measures"]
    # Moved its own width and 3 m: apart where it lies, a sliver once the 4 m move is allowed.
    assert other["iou"] == 0.0 and 0.0 < other["aligned_iou"] < 0.1
    strip = row["planted"]["a strip of the neighbour's roof"]["measures"]
    assert 0.6 < strip["iou"] < 1.0
    # The product's rows under the chosen rule: the roof is the footprint, nothing marked.
    assert row["product"]["flag"]["flagged"] == [] and row["product"]["refuse"]["waiting"] == []
    assert row["product"]["flag"]["same_quantities"] is True
    # No shell; no footprint: nothing measured, nothing planted.
    assert dsc.score_house(None, None) == {"labels": [], "why": "no shell"}
    bare = dsc.score_house(REC, None)
    assert bare["measures"] is None and "planted" not in bare
    assert bare["product"]["unchecked"] is True


def test_a_planted_mistake_moves_only_the_roof_outline() -> None:
    f = foot(REC["roof_outline"])
    lon0, lat0 = f["outline"][0]
    for kind in cs.BREAKS:
        bad = dsc.planted(REC, f, kind)
        assert {k: v for k, v in bad.items() if k != "roof_outline"} == {
            k: v for k, v in REC.items() if k != "roof_outline"
        }
        want = cs.broken(dsc.local(REC["roof_outline"], lon0, lat0), kind)
        got = dsc.local(bad["roof_outline"], lon0, lat0)
        assert polygons.iou(got, want) == pytest.approx(1.0, abs=1e-6)
    # The plane round trip is exact to well under a millimetre.
    back = dsc.lonlat(dsc.local(REC["roof_outline"], lon0, lat0), lon0, lat0)
    for p, q in zip(back, REC["roof_outline"], strict=True):
        assert p == pytest.approx(q, abs=1e-10)


def _row(iou: float, *, labels: bool = True, planted: float | None = None) -> dict[str, Any]:
    m = {
        "iou": iou,
        "centroid_m": 0.0,
        "turn_deg": 0.0,
        "hausdorff_m": 0.0,
        "footprint_covered": 1.0,
        "roof_inside": 1.0,
        "aligned_iou": iou,
        "aligned_move_m": 0.0,
    }
    row: dict[str, Any] = {"labels": ["roof"] if labels else [], "measures": m}
    if planted is not None:
        row["planted"] = {
            k: {"measures": {**m, "iou": planted}, "size_agrees": True} for k in cs.BREAKS
        }
    return row


def test_the_table_counts_each_reading_once_and_only_drafted_roofs() -> None:
    rows = {
        "h1": _row(0.2, planted=0.1),  # fits, flagged
        "h2": _row(0.9, planted=0.4),  # fits
        "h3": _row(0.3),  # wrong by two sets, caught
        "h4": _row(0.9),  # wrong, missed
        "h5": _row(0.1, labels=False),  # refused by the size check: not counted
        "h6": {"labels": ["roof"], "measures": None},  # no footprint
    }
    readings = {"h1": "fits", "h2": "fits", "h3": "unclear", "h4": "fits", "h5": "wrong"}
    sets = {"a": {"h3", "h4", "h5"}, "b": {"h3"}}
    (entry,) = dsc.table(
        rows, readings, [dsc.Candidate("overlap", md.ShapeRule(iou_min=0.5))], sets
    )
    assert entry["flagged"] == 2 and entry["no_footprint"] == 1
    assert (entry["wrong_caught[a]"], entry["wrong_of[a]"]) == (["h3"], 2)
    assert (entry["wrong_caught[b]"], entry["wrong_of[b]"]) == (["h3"], 1)
    # A roof read wrong by any set is not also counted as fitting or unclear.
    assert (entry["fits_flagged"], entry["fits_of"]) == (["h1"], 2)
    assert (entry["unclear_flagged"], entry["unclear_of"]) == ([], 0)
    assert (entry["unread_flagged"], entry["unread_of"]) == ([], 1)  # h6
    # Planted: on the roofs read as fitting that have them (h1, h2).
    assert entry["planted_of"] == 2
    assert all(entry[f"planted[{k}]"] == 2 for k in cs.BREAKS)


def test_the_product_table_counts_rows_flagged_and_waiting() -> None:
    far = foot(moved(REC["roof_outline"], 30.0))
    rows = {
        "h1": dsc.score_house(REC, far),
        "h2": dsc.score_house(REC, foot(REC["roof_outline"])),
        "h3": dsc.score_house(REC, None),
    }
    got = dsc.product_table(rows)
    assert got["houses_drafted"] == 3 and got["rows_drafted"] == 9
    assert got["flag_houses"] == ["h1"] and got["flag_rows"] == 3
    assert got["refuse_houses"] == ["h1"] and got["refuse_rows"] == 3
    assert got["flag_quantities_unchanged"] is True and got["unchecked"] == ["h3"]


def test_the_same_re_read_is_the_same_to_the_corner() -> None:
    again = dict(REC)
    assert dsc.same_as_stored(REC, again)["same_roof"] is True
    nudged = dict(REC, roof_outline=[[p[0] + 1e-7, p[1]] for p in REC["roof_outline"]])
    assert dsc.same_as_stored(REC, nudged)["same_roof"] is False  # about a centimetre
    tiny = dict(REC, roof_outline=[[p[0] + 1e-10, p[1]] for p in REC["roof_outline"]])
    assert dsc.same_as_stored(REC, tiny)["same_roof"] is True  # under the record's rounding


def test_the_markdown_has_one_table_per_outline_and_the_chosen_rule() -> None:
    far = foot(moved(REC["roof_outline"], 30.0))
    rows = {"grid": {"h1": dsc.score_house(REC, far)}, "squared": {"h1": dsc.score_house(REC, far)}}
    readings = {"h1": "wrong"}
    doc = {
        "reproduced": {"h1": {"same_roof": True}},
        "tables": {
            o: dsc.table(
                rows[o],
                readings,
                dsc.candidates(),
                {"readers 159": set(), "author 159": set(), dsc.WRONG_LOOKS: {"h1"}},
            )
            for o in dsc.OUTLINES
        },
        "size_check": dsc.size_table(rows),
        "product": {o: dsc.product_table(rows[o]) for o in dsc.OUTLINES},
    }
    text = dsc.markdown(doc)
    assert text.count("| Rule |") == 2 and "## grid" in text and "## squared" in text
    assert "| aligned overlap >= 0.6 | 1 | 0/0 | 0/0 | 1/1 |" in text
    assert "Chosen rule, grid: 1 houses drafted (3 rows). flag marks 3 rows on 1 houses" in text
