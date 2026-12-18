"""The lidar roof draft checked for shape and place against the building footprint on record
(EVAL_REPORT 173; ``MEASURE_DRAFTS_SHAPE_CHECK``,
:func:`basis.domain.measure_drafts.shape_verdict`).

**The geometry** (:mod:`basis.geo.polygons`): the overlap once one outline is moved onto the
other by up to a reach (:func:`aligned_iou`), and the farthest one boundary lies from the other
(:func:`hausdorff`), on outlines whose answers are known by hand.

**The measures** (:func:`shape_measures`): the synthetic gable house's drafted roof against a
footprint that is the roof itself, the roof moved a little (the imagery's offset), the roof
moved far away (another lot), one footprint over this building and its neighbour, and a
footprint with nothing usable to compare.

**The check** (:func:`exterior_drafts`): ``off`` leaves every row byte for byte what it was
whatever is stored; ``flag`` drafts the same quantities and marks each row where the outlines
disagree, saying why in words; ``refuse`` drafts none there and each row waits with the reason;
with no footprint the drafts stand and say they were not checked; the size check and a part the
shell refused keep their own reasons.
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.errors.catalogue import code_for_reason
from basis.errors.codes import E
from basis.geo import polygons

from .recorded_settings import DRAFT_SETTINGS
from .test_structures_and_size_check import K_LAT, drafts, house_record

LABELS = {"siding", "roof", "gutter"}


def box(x0: float, y0: float, w: float, h: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)]


def moved(ring: list[list[float]], east_m: float, north_m: float) -> list[list[float]]:
    """A lon/lat ring moved ``east_m`` and ``north_m`` on the ground."""
    lat0 = ring[0][1]
    k = K_LAT * math.cos(math.radians(lat0))
    return [[p[0] + east_m / k, p[1] + north_m / K_LAT] for p in ring]


def widened(ring: list[list[float]], east_m: float) -> list[list[float]]:
    """The ring's bounding box stretched ``east_m`` to the east: one footprint drawn over this
    building and the one beside it."""
    lat0 = ring[0][1]
    k = K_LAT * math.cos(math.radians(lat0))
    w, e = min(p[0] for p in ring), max(p[0] for p in ring) + east_m / k
    s, n = min(p[1] for p in ring), max(p[1] for p in ring)
    return [[w, s], [e, s], [e, n], [w, n], [w, s]]


def footprint(outline: list[list[float]] | None, name: str | None = "USA Structures") -> dict:
    out: dict[str, Any] = {"source": "us-usa-structures", "name": name}
    if outline is not None:
        out["outline"] = outline
        out["area_m2"] = float(md._ring_m2(outline))
    return out


@pytest.fixture(scope="module")
def rec() -> dict[str, Any]:
    return house_record()  # a 17 x 11 m roof


# ------------------------------------------------------------------ the geometry


def test_the_aligned_overlap_moves_one_outline_onto_the_other_within_the_reach() -> None:
    a = box(0, 0, 10, 8)
    assert polygons.aligned_iou(a, a, 4.0) == (1.0, (0.0, 0.0))
    # 2 m east and 1 m north: the move is found to the grid's quarter metre.
    iou, move = polygons.aligned_iou(a, box(2, 1, 10, 8), 4.0)
    assert iou == pytest.approx(1.0) and move == (-2.0, -1.0)
    # 6 m off with a 4 m reach: moved the 4 m allowed, not the whole way.
    iou, move = polygons.aligned_iou(a, box(6, 0, 10, 8), 4.0)
    assert math.hypot(*move) <= 4.0 + 1e-9
    assert iou == pytest.approx(polygons.iou(a, box(2, 0, 10, 8)), abs=0.03)
    assert iou < 0.7
    # Far apart: nothing to share, and no move is made for nothing.
    assert polygons.aligned_iou(a, box(50, 50, 10, 8), 4.0) == (0.0, (0.0, 0.0))
    # Never below the overlap where they lie.
    b = box(1, 0.5, 9, 9)
    assert polygons.aligned_iou(a, b, 4.0)[0] >= polygons.iou(a, b) - 0.02


def test_the_aligned_overlap_prefers_the_shortest_move_among_equals() -> None:
    small = box(2, 2, 4, 4)  # fits anywhere inside the large one: every move inside ties
    iou, move = polygons.aligned_iou(small, box(0, 0, 8, 8), 4.0)
    assert iou == pytest.approx(16 / 64) and move == (0.0, 0.0)


def test_the_hausdorff_distance_is_the_farthest_boundary_point() -> None:
    a, b = box(0, 0, 10, 10), box(0, 0, 13, 10)
    assert polygons.hausdorff(a, b) == pytest.approx(3.0, abs=0.01)
    assert polygons.hausdorff(b, a) == polygons.hausdorff(a, b)  # both ways
    assert polygons.hausdorff(a, a) == pytest.approx(0.0, abs=1e-9)
    assert polygons.hausdorff(a, box(0, 20, 10, 10)) == pytest.approx(20.0, abs=0.01)


# ------------------------------------------------------------------ the measures


def test_a_footprint_that_is_the_roof_agrees_on_every_measure(rec: dict[str, Any]) -> None:
    m = md.shape_measures(rec, footprint(rec["roof_outline"]))
    assert m is not None and m.name == "USA Structures"
    assert m.iou == pytest.approx(1.0, abs=1e-9) and m.aligned_iou == pytest.approx(1.0)
    assert m.centroid_m == pytest.approx(0.0, abs=1e-6) and m.turn_deg == pytest.approx(0.0)
    assert m.hausdorff_m == pytest.approx(0.0, abs=1e-6) and m.aligned_move_m == 0.0
    assert m.footprint_covered == pytest.approx(1.0) and m.roof_inside == pytest.approx(1.0)


def test_a_footprint_drawn_off_the_building_is_moved_back_before_it_is_judged(
    rec: dict[str, Any],
) -> None:
    """The imagery's offset (154.3: 0.7 m at the median, 3 to 4 m on one house in twelve)."""
    m = md.shape_measures(rec, footprint(moved(rec["roof_outline"], 3.0, 0.0)))
    assert m is not None
    assert m.iou < 0.75 and m.centroid_m == pytest.approx(3.0, abs=0.01)
    assert m.aligned_iou > 0.97 and m.aligned_move_m == pytest.approx(3.0, abs=0.3)
    assert md.SHAPE_RULE.problems(m) == ()


def test_a_footprint_on_the_next_lot_shares_nothing(rec: dict[str, Any]) -> None:
    m = md.shape_measures(rec, footprint(moved(rec["roof_outline"], 30.0, 0.0)))
    assert m is not None
    assert (m.iou, m.aligned_iou, m.footprint_covered, m.roof_inside) == (0.0, 0.0, 0.0, 0.0)
    assert m.centroid_m == pytest.approx(30.0, abs=0.01)
    (problem,) = md.SHAPE_RULE.problems(m)
    assert "moved onto the drafted roof by up to 4 m, the footprint shares 0.00" in problem


def test_one_footprint_over_two_buildings_is_found(rec: dict[str, Any]) -> None:
    """The footprint takes in this building and the one beside it: the roof is half of it,
    inside the size check's range, and the shape check marks it."""
    wide = footprint(widened(rec["roof_outline"], 17.0))
    size = md.size_verdict(rec, wide)
    assert size is not None and size.agrees  # 0.5 times: the size check lets it through
    m = md.shape_measures(rec, wide)
    assert m is not None
    assert m.roof_inside == pytest.approx(1.0, abs=0.01)
    assert m.footprint_covered == pytest.approx(0.5, abs=0.03)
    assert m.aligned_iou < 0.6 and md.SHAPE_RULE.problems(m)


def test_nothing_to_compare_is_no_measure(rec: dict[str, Any]) -> None:
    for structure in (
        None,
        {"source": "us-usa-structures", "code": E.GEO_NO_STRUCTURE},
        {"area_m2": 170.0},  # an area and no outline: the size check's input only
        {"outline": "a string"},
        {"outline": [[0.0, 0.0], [1.0, 1.0]]},  # not a ring
        {"outline": [[0, 0], [0, 0], [0, 0], [0, 0]]},  # no area
    ):
        assert md.shape_measures(rec, structure) is None, structure  # type: ignore[arg-type]
        assert md.shape_verdict(rec, structure, md.SHAPE_RULE) is None  # type: ignore[arg-type]
    assert md.shape_measures({}, footprint(rec["roof_outline"])) is None  # no roof outline


def test_each_rule_names_what_fails_in_words() -> None:
    m = md.ShapeMeasures(0.2, 7.5, 20.0, 9.1, 0.3, 0.4, 0.25, 4.0, "USA Structures")
    rule = md.ShapeRule(
        iou_min=0.5,
        centroid_max_m=3.0,
        turn_max_deg=10.0,
        hausdorff_max_m=6.0,
        covered_min=0.6,
        inside_min=0.5,
        aligned_iou_min=0.6,
    )
    assert rule.problems(m) == (
        "the drafted roof and the footprint share 0.20 of the area they cover together "
        "(at least 0.5 expected)",
        "their centres are 7.5 m apart (at most 3 m expected)",
        "their walls run 20 degrees apart (at most 10 expected)",
        "an edge of one lies 9.1 m from the other (at most 6 m expected)",
        "the drafted roof covers 30% of the footprint (at least 60% expected)",
        "40% of the drafted roof lies on the footprint (at least 50% expected)",
        "moved onto the drafted roof by up to 4 m, the footprint shares 0.25 of the area "
        "the two cover together (at least 0.6 expected)",
    )
    assert md.ShapeRule().problems(m) == ()  # no line, nothing fails
    # A line is a floor or a ceiling: the value on it passes.
    edge = md.ShapeMeasures(0.5, 3.0, 10.0, 6.0, 0.6, 0.5, 0.6, 0.0, "x")
    assert rule.problems(edge) == ()


def test_the_rule_in_force_is_the_one_section_173_chose() -> None:
    assert md.SHAPE_RULE == md.ShapeRule(aligned_iou_min=0.6)


# ------------------------------------------------------------------ the check on the drafts


def far(rec: dict[str, Any]) -> dict[str, Any]:
    return footprint(moved(rec["roof_outline"], 30.0, 0.0))


def test_off_the_drafts_are_what_they_were_whatever_is_stored(rec: dict[str, Any]) -> None:
    plain = drafts(rec, None)
    for structure in (None, footprint(rec["roof_outline"]), far(rec)):
        for kw in ({}, {"shape_check": "off"}):
            got = drafts(rec, structure, size_check="refuse", **kw)
            assert got[1] == plain[1] == {}
            for label, draft in plain[0].items():
                other = got[0][label]
                assert other.flags == () and "shape_check" not in other.inputs
                assert "MEASURE_DRAFTS_SHAPE_CHECK" not in other.inputs
                assert set(other.record[md.SETTINGS]) == set(DRAFT_SETTINGS)
                assert (other.quantity, other.formula, other.measurement) == (
                    draft.quantity,
                    draft.formula,
                    draft.measurement,
                )
    # The settings record off is the three settings of section 161, as before.
    assert md.draft_settings("refuse", "refuse", "reread") == md.draft_settings(
        "refuse", "refuse", "reread", "off"
    )


def test_flag_drafts_the_same_rows_and_marks_each_with_the_reason(rec: dict[str, Any]) -> None:
    plain, _ = drafts(rec, None)
    got, skipped = drafts(rec, far(rec), shape_check="flag")
    verdict = md.shape_verdict(rec, far(rec), md.SHAPE_RULE)
    assert verdict is not None and not verdict.agrees
    assert skipped == {} and set(got) == LABELS
    for label, draft in got.items():
        assert draft.flags == (md.SHAPE_FLAG,)
        assert draft.quantity == plain[label].quantity  # nothing in dollars changes
        assert draft.measurement == plain[label].measurement
        assert draft.inputs["shape_check"] == verdict.text
        assert draft.inputs["MEASURE_DRAFTS_SHAPE_CHECK"] == "flag"
        assert draft.record[md.SETTINGS]["MEASURE_DRAFTS_SHAPE_CHECK"] == "flag"
        assert draft.takeoff("area").inputs["shape_check"] == verdict.text
    text = verdict.text
    assert text.startswith(
        "the drafted roof does not match the building footprint on record at the pin "
        "(USA Structures) in shape or place: moved onto the drafted roof by up to 4 m"
    )
    assert text.endswith("check the outline on the picture")
    for word in ("basis.", "iou", "IoU", "Hausdorff", "BASIS-", "lidar"):
        assert word not in text


def test_flag_on_a_roof_that_agrees_marks_nothing_and_says_it_agrees(rec: dict[str, Any]) -> None:
    near = footprint(moved(rec["roof_outline"], 1.0, -0.5))
    got, skipped = drafts(rec, near, shape_check="flag")
    verdict = md.shape_verdict(rec, near, md.SHAPE_RULE)
    assert verdict is not None and verdict.agrees and skipped == {}
    assert {d.flags for d in got.values()} == {()}
    assert {d.inputs["shape_check"] for d in got.values()} == {verdict.text}
    assert verdict.text.startswith(
        "the drafted roof agrees in shape and place with the building footprint on record"
    )


def test_refuse_drafts_nothing_where_they_disagree_and_each_row_says_why(
    rec: dict[str, Any],
) -> None:
    got, skipped = drafts(rec, far(rec), shape_check="refuse")
    verdict = md.shape_verdict(rec, far(rec), md.SHAPE_RULE)
    assert verdict is not None
    assert got == {} and skipped == dict.fromkeys(LABELS, verdict.text)
    # Where they agree, refuse drafts exactly what flag drafts.
    near = footprint(rec["roof_outline"])
    a, b = drafts(rec, near, shape_check="refuse"), drafts(rec, near, shape_check="flag")
    assert a[1] == b[1] == {}
    for label in LABELS:
        assert a[0][label].quantity == b[0][label].quantity and a[0][label].flags == ()
        assert a[0][label].inputs["shape_check"] == b[0][label].inputs["shape_check"]


def test_two_buildings_under_one_footprint_are_marked(rec: dict[str, Any]) -> None:
    wide = footprint(widened(rec["roof_outline"], 17.0))
    got, _ = drafts(rec, wide, size_check="refuse", shape_check="flag")
    assert set(got) == LABELS and {d.flags for d in got.values()} == {(md.SHAPE_FLAG,)}
    for d in got.values():
        assert d.inputs["size_check"].startswith("the drafted roof is 0.5")  # size let it by


@pytest.mark.parametrize("check", ["flag", "refuse"])
def test_with_no_footprint_outline_the_drafts_stand_and_say_so(
    rec: dict[str, Any], check: str
) -> None:
    plain, _ = drafts(rec, None)
    for structure in (
        None,
        {"source": "us-usa-structures", "code": E.GEO_NO_STRUCTURE},
        {"source": "us-usa-structures", "name": "USA Structures", "area_m2": 170.0},
    ):
        got, skipped = drafts(rec, structure, shape_check=check)
        assert skipped == {} and set(got) == LABELS
        for label, d in got.items():
            assert d.flags == () and d.quantity == plain[label].quantity
            assert d.inputs["shape_check"] == md.SHAPE_UNCHECKED


def test_the_size_check_and_the_shell_keep_their_own_reasons(rec: dict[str, Any]) -> None:
    small = far(rec)
    small["area_m2"] = 20.0  # nine times smaller than the roof, and far away
    got, skipped = drafts(rec, small, size_check="refuse", shape_check="refuse")
    assert got == {}
    assert all("times the building footprint on record" in v for v in skipped.values())
    # A part the shell refused keeps its own reason under the shape check too.
    from basis.geo import shell

    from .test_parcels_and_lidar import LAT, LON, box_m
    from .test_shell import cloud, points

    cut = shell.as_record(shell.derive(points(cloud()), LON, LAT, box_m(8.0), overhang_m=0.5))
    got, skipped = drafts(cut, far(cut), cut_roof="refuse", shape_check="refuse")
    assert got == {}
    assert E.GEO_LIDAR_FOOTPRINT_UNCERTAIN in skipped["siding"]
    assert skipped["roof"].startswith(md.CUT_ROOF_REASON)


def test_the_buildings_walls_follow_the_shape_check(rec: dict[str, Any]) -> None:
    source = md.ShellSource("g-1", "IA_Test_2020", 2020, rec, far(rec))
    walls = md.building_walls(source, shape_check="flag")
    assert isinstance(walls, md.BuildingWalls)
    assert walls == md.building_walls(source)
    refused = md.building_walls(source, shape_check="refuse")
    verdict = md.shape_verdict(rec, far(rec), md.SHAPE_RULE)
    assert verdict is not None and refused == verdict.text


def test_the_setting_its_flag_and_its_code() -> None:
    plain = Settings(_env_file=None, env="test")
    assert plain.measure_drafts_shape_check == "flag"  # EVAL_REPORT 194
    for value in ("flag", "refuse", "off"):
        got = Settings(_env_file=None, env="test", measure_drafts_shape_check=value)  # type: ignore[arg-type]
        assert got.measure_drafts_shape_check == value
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", measure_drafts_shape_check="warn")  # type: ignore[arg-type]
    from pathlib import Path

    text = (Path(__file__).parents[3] / ".env.example").read_text(encoding="utf-8")
    assert "\nMEASURE_DRAFTS_SHAPE_CHECK=\n" in text
    assert code_for_reason(md.SHAPE_FLAG) == E.MEASURE_DRAFT_SHAPE_DIFFERS
    assert code_for_reason(md.DRAFT_UNVERIFIED) == E.MEASURE_DRAFT_UNVERIFIED


def test_a_ring_that_repeats_a_corner_measures_as_the_plain_ring() -> None:
    """A GeoJSON ring repeats its first corner at the end, and a source may repeat one in a
    row: a zero-length edge, which divided by zero before ``closed`` dropped it."""
    plain, wide = box(0, 0, 10, 8), box(0, 0, 20, 8)
    for a in (
        [*plain, plain[0]],
        [plain[0], plain[0], *plain[1:]],
        [*plain[:2], plain[1], *plain[2:], plain[0], plain[0]],
    ):
        assert polygons.iou(a, wide) == pytest.approx(0.5)
        assert polygons.intersection_area(wide, a) == pytest.approx(80.0)
        assert polygons.centroid(a) == pytest.approx((5.0, 4.0))
        assert polygons.hausdorff(a, wide) == pytest.approx(10.0, abs=0.01)
        assert polygons.aligned_iou(a, wide, 4.0)[0] == pytest.approx(0.5)
    assert polygons.closed([*plain, plain[0]]).tolist() == [list(p) for p in plain]


def test_an_empty_overlap_is_never_negative_zero_in_the_reason() -> None:
    """CI on Linux printed "shares -0.00": the FFT's tiny negative overlap, rounded. Every
    aligned overlap is at least 0, and its sign bit is clear."""
    import math

    from basis.geo.polygons import aligned_iou

    a = [(0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0)]
    for dx in (30.0, 31.3, 47.9, 100.0):
        b = [(x + dx, y + 0.7) for x, y in a]
        iou, _ = aligned_iou(a, b, 4.0)
        assert iou >= 0.0 and math.copysign(1.0, iou) == 1.0, (dx, iou)
