"""``basis.geo.earth_surface``: a house's outside from the aerial 3D surface's heights
(EVAL_REPORT 176).

The grids are synthetic houses seen the way the capture sees them: a straight-down camera
``range`` metres above the target plane, each grid point the surface hit along its ray (a point
``h`` above the plane is seen ``(range - h) / range`` as far from the centre), the height read
in whole metres like the viewer's status bar. Every refusal path is provoked by its own grid.
"""

from __future__ import annotations

import math
import random
from typing import Any

import pytest

from basis.errors.codes import E
from basis.geo import earth_surface as es
from basis.geo import outline as ol

STEP, HALF, RANGE, GROUND = 0.6, 13.0, 120.0, 100.0


def house(
    kind: str = "gable",
    length: float = 14.0,
    span: float = 9.0,
    eave: float = 3.0,
    pitch: float = 30.0,
    *,
    theta: float = 0.0,
    quantum: float = 1.0,
    centre: tuple[float, float] = (0.0, 0.0),
    extra: list[tuple[float, float, float, float, float]] | None = None,
    tilt: tuple[float, float] = (0.0, 0.0),
    wing: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """A grid over one roof (``length`` x ``span`` metres, its eave ``eave`` above the ground,
    turned ``theta``); ``extra`` adds flat blocks ``(x, y, half_x, half_y, height)``; ``tilt``
    the ground's rise per metre east and north (a sloping lot); ``wing`` a second gable
    ``(x, y, length, span)`` running north-south, joined to the first (an L or a T)."""
    n = int(round(HALF / STEP))
    t = math.tan(math.radians(pitch))
    c, s = math.cos(theta), math.sin(theta)

    def roof(x: float, y: float) -> float:
        u = (x - centre[0]) * c + (y - centre[1]) * s
        v = -(x - centre[0]) * s + (y - centre[1]) * c
        du, dv = length / 2 - abs(u), span / 2 - abs(v)
        best = 0.0
        if du >= 0 and dv >= 0:
            d = {"gable": dv, "gable_across": du, "hip": min(du, dv)}.get(kind, 0.0)
            best = eave + t * d
        if wing is not None:
            wx, wy, wl, ws = wing
            dn, de = wl / 2 - abs(y - wy), ws / 2 - abs(x - wx)
            if dn >= 0 and de >= 0:
                best = max(best, eave + t * de)
        if best:
            return best
        for bx, by, hx, hy, bh in extra or []:
            if abs(x - bx) <= hx and abs(y - by) <= hy:
                return bh
        return 0.0

    def height(x: float, y: float) -> float:
        return tilt[0] * x + tilt[1] * y + roof(x, y)

    readings = []
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            h = eave + t * span / 2
            for _ in range(8):  # the ray's hit, by fixed point
                f = (RANGE - h) / RANGE
                h = height(i * STEP * f, j * STEP * f)
            readings.append([i, j, round((GROUND + h) / quantum) * quantum])
    return {
        "lat": 39.0,
        "lon": -94.0,
        "target_alt_m": GROUND,
        "range_m": RANGE,
        "step_m": STEP,
        "readings": readings,
    }


def test_a_gable_house_is_read_within_the_grid_quantum() -> None:
    shell = es.derive(house("gable", quantum=0.01))
    assert shell.code is None and shell.refusals == ()
    assert shell.roof_kind == "gable"
    assert shell.eave_m == pytest.approx(3.0, abs=0.25)
    assert shell.pitch_deg == pytest.approx(30.0, abs=2.0)
    assert shell.roof_plan_m2 == pytest.approx(14 * 9, rel=0.05)
    assert shell.roof_area_m2 == pytest.approx(14 * 9 / math.cos(math.radians(30)), rel=0.07)
    walls = 2 * (14 - 2 * es.OVERHANG_M + 9 - 2 * es.OVERHANG_M)
    assert shell.perimeter_m == pytest.approx(walls, rel=0.03)
    # The gutters run along the two long eaves of a gable.
    assert shell.gutter_m == pytest.approx(2 * 14, rel=0.06)
    assert len(shell.eaves) == 2
    assert shell.ridge_m == pytest.approx(3.0 + math.tan(math.radians(30)) * 4.5, abs=0.4)


def test_a_hip_house_has_gutters_all_round() -> None:
    shell = es.derive(house("hip", quantum=0.01))
    assert shell.code is None
    assert shell.roof_kind == "hip"
    assert shell.gutter_m == pytest.approx(2 * (14 + 9), rel=0.05)
    assert shell.pitch_deg == pytest.approx(30.0, abs=2.5)


def test_whole_metre_readings_still_tell_the_roofs_apart_and_bound_the_errors() -> None:
    """The viewer reads whole metres: on 60 random gable and hip houses the kind is right on
    all but at most two, the plan within 10 % and the pitch within 9 degrees (section 176.4's
    synthetic sweep)."""
    rng = random.Random(1)
    wrong_kind = 0
    for _ in range(60):
        kind = rng.choice(["gable", "hip"])
        length, span = rng.uniform(10, 18), rng.uniform(7, 11)
        eave, pitch = rng.uniform(2.6, 6.5), rng.uniform(18, 40)
        grid = house(
            kind,
            length,
            span,
            eave,
            pitch,
            theta=rng.uniform(0, math.pi),
            centre=(rng.uniform(-1, 1), rng.uniform(-1, 1)),
        )
        shell = es.derive(grid)
        assert shell.code is None
        assert shell.roof_plan_m2 is not None and shell.pitch_deg is not None
        wrong_kind += shell.roof_kind != kind
        assert shell.roof_plan_m2 == pytest.approx(length * span, rel=0.10)
        assert abs(shell.pitch_deg - pitch) <= 9.0
    assert wrong_kind <= 2


def test_a_flat_roof_is_drafted_but_its_gutters_wait() -> None:
    shell = es.derive(house("flat", pitch=0.0, eave=4.0, quantum=0.01))
    assert shell.code is None  # the building was read
    assert shell.roof_kind == "flat"
    assert shell.roof_area_m2 == pytest.approx(shell.roof_plan_m2)
    assert shell.gutter_m is None
    assert [(p, c) for p, c, _ in shell.refusals] == [("gutter", E.AERIAL_ROOF_UNFIT)]


def test_a_turned_house_keeps_its_size() -> None:
    a = es.derive(house("gable", quantum=0.01))
    b = es.derive(house("gable", quantum=0.01, theta=math.radians(33)))
    assert a.roof_plan_m2 is not None and b.roof_plan_m2 is not None
    assert b.roof_plan_m2 == pytest.approx(a.roof_plan_m2, rel=0.06)


def test_the_outline_is_brought_to_the_eave_plane() -> None:
    """A roof 8 m up seen from 120 m: its cells on the target plane are 120 / 112 of its size;
    the outline drawn at the eave is ``(112 / 120)^2`` of the cells' area (planted mistake:
    leaving it on the target plane reads this plan 15 % large), within a cell row a side of the
    roof (the grid's own resolution: the axis-aligned case is its worst)."""
    grid = house("flat", pitch=0.0, eave=8.0, quantum=0.01)
    cells = es.grid_of(grid)
    on_plane = float(((cells.z - GROUND) >= es.RAISED_M).sum()) * STEP * STEP
    tall = es.derive(grid)
    assert tall.roof_plan_m2 == pytest.approx(on_plane * (112 / 120) ** 2, rel=1e-3)
    assert abs(tall.roof_plan_m2 - 14 * 9) <= (14 + 9) * STEP


def test_the_pin_off_the_roof_but_near_it_still_finds_the_house() -> None:
    grid = house("gable", quantum=0.01)
    lat, lon = es.lonlat(39.0, -94.0, 0.0, 6.5)[::-1]  # 2 m beyond the 4.5 m half-span
    assert es.derive(grid, (lat, lon)).code is None


@pytest.mark.parametrize(
    ("grid", "code", "words"),
    [
        (lambda: {**house(), "readings": []}, E.AERIAL_SURFACE_UNREAD, "no camera or no readings"),
        (
            lambda: {
                **house(),
                "readings": [
                    [i, j, None if (i + j) % 5 == 0 else h] for i, j, h in house()["readings"]
                ],
            },
            E.AERIAL_SURFACE_UNREAD,
            "read at",
        ),
        (lambda: house(eave=1.0, pitch=0.0, kind="flat"), E.AERIAL_NO_BUILDING, "nothing stands"),
        (lambda: house(length=40.0, span=9.0), E.AERIAL_CUT, "edge of the area read"),
        (
            lambda: house(length=5.0, span=4.0, pitch=0.0, kind="flat"),
            E.AERIAL_NO_BUILDING,
            "not a house",
        ),
        (lambda: {**house(), "range_m": 0}, E.AERIAL_SURFACE_UNREAD, "positive"),
        (lambda: {**house(), "readings": [[0, 0]]}, E.AERIAL_SURFACE_UNREAD, "not [i, j, metres]"),
    ],
)
def test_each_refusal_has_its_code_and_reason(grid: Any, code: str, words: str) -> None:
    shell = es.derive(grid())
    assert shell.code == code
    assert shell.refusals and shell.refusals[0][0] == "building"
    assert words in shell.refusals[0][2]
    assert shell.roof_area_m2 is None and shell.gutter_m is None and shell.eave_m is None


def test_the_pin_far_from_any_roof_is_refused() -> None:
    grid = house("gable")
    lat, lon = es.lonlat(39.0, -94.0, 0.0, 11.0)[::-1]
    shell = es.derive(grid, (lat, lon))
    assert shell.code == E.AERIAL_NO_BUILDING


def test_a_tree_joined_to_the_roof_to_the_grid_edge_is_cut() -> None:
    grid = house("gable", extra=[(9.0, 0.0, 5.0, 2.0, 6.0)])
    assert es.derive(grid).code == E.AERIAL_CUT


def test_a_roof_no_shape_fits_drafts_nothing_but_the_walls() -> None:
    """Heights scattered over the outline (a tree canopy, a broken mesh): the outline and the
    walls are read, the roof, its eave and its gutters are refused with the code."""
    grid = house("flat", pitch=0.0, eave=4.0, quantum=0.01)
    rng = random.Random(3)
    grid["readings"] = [
        [i, j, h + rng.choice([0.0, 3.0, 6.0]) if h > GROUND + 1 else h]
        for i, j, h in grid["readings"]
    ]
    shell = es.derive(grid)
    assert shell.code is None
    parts = {p: c for p, c, _ in shell.refusals}
    assert parts.get("roof") == E.AERIAL_ROOF_UNFIT
    assert shell.eave_m is None and shell.roof_area_m2 is None and shell.gutter_m is None
    assert shell.perimeter_m is not None and shell.wall_outline


def test_the_fit_picks_each_primitive_on_exact_heights() -> None:
    rect = [(-7.0, -4.5), (7.0, -4.5), (7.0, 4.5), (-7.0, 4.5)]
    xs = [(x / 2, y / 2) for x in range(-13, 14) for y in range(-8, 9)]
    import numpy as np

    xy = np.asarray(xs, dtype=float)
    dv = 4.5 - np.abs(xy[:, 1])
    du = 7.0 - np.abs(xy[:, 0])
    for kind, h in (
        ("flat", np.full(len(xy), 3.0)),
        ("gable", 3.0 + 0.5 * dv),
        ("hip", 3.0 + 0.5 * np.minimum(du, dv)),
    ):
        fit = es.fit_roof(xy, h, rect)
        assert fit is not None and fit.kind == kind
        assert fit.eave_m == pytest.approx(3.0, abs=1e-6)
        assert fit.slope == pytest.approx(0.0 if kind == "flat" else 0.5, abs=1e-6)
    assert es.fit_roof(xy[:3], np.ones(3), rect) is None
    assert es.fit_roof(xy, np.ones(len(xy)), rect[:3]) is None


def test_the_record_is_json_ready_and_the_outlines_are_lonlat() -> None:
    import json

    shell = es.derive(house("hip", quantum=0.01))
    rec = shell.record()
    json.dumps(rec)
    assert rec["method"] == es.METHOD and rec["version"] == es.VERSION
    lon, lat = rec["roof_outline"][0]
    assert -94.001 < lon < -93.999 and 38.999 < lat < 39.001
    ring = [es.offset_m(39.0, -94.0, p[1], p[0]) for p in rec["roof_outline"]]
    assert abs(ol.signed_area(ring)) == pytest.approx(rec["roof_plan_m2"], rel=1e-3)


def test_the_squared_outline_is_kept_as_an_option() -> None:
    a = es.derive(house("gable", quantum=0.01), how="cells")
    b = es.derive(house("gable", quantum=0.01), how="squared")
    assert a.code is None and b.code is None
    assert b.roof_plan_m2 == pytest.approx(a.roof_plan_m2, rel=0.12)


def test_offsets_round_trip() -> None:
    lon, lat = es.lonlat(39.0, -94.0, 12.0, -7.0)
    east, north = es.offset_m(39.0, -94.0, lat, lon)
    assert east == pytest.approx(12.0, abs=1e-6) and north == pytest.approx(-7.0, abs=1e-6)


def test_a_house_on_a_sloping_lot_stands_on_its_own_slope() -> None:
    """Section 176.5 (h010): on a lot falling 15 % one level ground took the high side of the
    lot for a building and ran it to the grid's edge; the ground plane reads the house."""
    grid = house("gable", tilt=(0.15, 0.0))
    level = es.derive(grid, ground="level")
    assert level.code == E.AERIAL_CUT
    shell = es.derive(grid)
    assert shell.code is None and shell.roof_kind == "gable"
    assert shell.ground_slope_pct == pytest.approx(15.0, abs=2.0)
    assert shell.roof_plan_m2 == pytest.approx(14 * 9, rel=0.08)
    assert shell.eave_m == pytest.approx(3.0, abs=0.6)
    assert shell.pitch_deg == pytest.approx(30.0, abs=3.0)
    # Flat ground: the plane is level and the house reads as before, to the last digit.
    assert es.derive(house("gable")).record() == es.derive(
        house("gable"), ground="level"
    ).record() | {"ground_slope_pct": 0.0}


def test_a_lot_steeper_than_one_in_three_is_refused() -> None:
    shell = es.derive(house("gable", tilt=(0.5, 0.0)))
    assert shell.code == E.AERIAL_NO_BUILDING
    assert "falls" in shell.refusals[0][2]


def test_an_l_shaped_house_is_read_as_two_wings() -> None:
    """Section 176.5 (h010): no one gable or hip fits an L, and a flat block over it fits within
    the limit (a wrong roof); cut into its wings, each fits, and the wings win on BIC."""
    grid = house("gable", length=14.0, span=8.0, centre=(0.0, 3.0), wing=(4.0, -3.0, 10.0, 6.0))
    alone = es.derive(grid, compound=False)
    assert alone.roof_kind == "flat" and alone.fit is not None
    assert alone.fit["rms_m"] < es.MAX_FIT_RMS_M
    shell = es.derive(grid)
    assert shell.code is None and shell.refusals == ()
    assert shell.roof_kind == "compound" and shell.fit is not None
    assert [p["kind"] for p in shell.fit["pieces"]] == ["gable", "gable"]
    # The plan: the main wing 14 x 8 (y -1 to 7), the wing's 6 x 7 below it (y -8 to -1).
    plan = 14 * 8 + 6 * 7
    assert shell.roof_plan_m2 == pytest.approx(plan, rel=0.08)
    # Where the wing's roof runs into the main wing's cells (the valley) the main wing reads
    # flatter and its eave higher: a known bias of fitting each wing alone (section 176.5:
    # 26 degrees for 30, the eave 0.46 m high, the roof surface 6 % short on this house).
    assert shell.pitch_deg == pytest.approx(30.0, abs=5.0)
    assert shell.eave_m == pytest.approx(3.0, abs=0.6)
    assert shell.roof_area_m2 == pytest.approx(plan / math.cos(math.radians(30)), rel=0.1)
    # The gutters: the main wing's two long eaves less where the wing joins, the wing's two
    # below the main wing.
    assert shell.gutter_m == pytest.approx(14 + (14 - 6) + 2 * 7, rel=0.15)


def test_the_slabs_cut_an_l_both_ways_and_refuse_a_u() -> None:
    ell = [(0.0, 0.0), (10.0, 0.0), (10.0, 4.0), (4.0, 4.0), (4.0, 9.0), (0.0, 9.0)]
    by_x = es._slabs(ell, 0.0, 0)
    by_y = es._slabs(ell, 0.0, 1)
    area = sorted(round(abs(ol.signed_area(r)), 6) for r in by_x)
    assert area == [24.0, 36.0] and len(by_y) == 2
    assert sum(abs(ol.signed_area(r)) for r in by_y) == pytest.approx(10 * 4 + 4 * 5)
    u = [(0, 0), (9, 0), (9, 6), (6, 6), (6, 2), (3, 2), (3, 6), (0, 6)]
    assert es._slabs([(float(a), float(b)) for a, b in u], 0.0, 1) == []


def test_a_gable_whose_ridge_runs_across_the_house_is_read_that_way() -> None:
    """A ridge along the short sides (a wing's roof carried through, section 176.5): the
    pitch, the ridge and the gutters are those of that roof, not of one along the long axis."""
    shell = es.derive(house("gable_across", quantum=0.01))
    assert shell.code is None and shell.roof_kind == "gable"
    assert shell.fit is not None and shell.fit["ridge_across"] is True
    assert shell.pitch_deg == pytest.approx(30.0, abs=2.0)
    assert shell.ridge_m == pytest.approx(3.0 + math.tan(math.radians(30)) * 7.0, abs=0.4)
    # The gutters run along the two short eaves, 9 m each.
    assert shell.gutter_m == pytest.approx(2 * 9, rel=0.08)
    along = es.derive(house("gable", quantum=0.01))
    assert along.fit is not None and along.fit["ridge_across"] is False


def test_a_porch_at_a_corner_is_not_a_wing() -> None:
    """Section 176.5 (il0491): a low 14 m2 block at a corner, cut off as a flat wing, cost the
    hip's gutters along it; a wing under 25 m2 is not tried, and the house stays one hip."""
    shell = es.derive(house("hip", extra=[(9.0, -2.75, 2.0, 1.75, 2.5)]))
    assert shell.code is None and shell.roof_kind == "hip"
    assert shell.roof_plan_m2 == pytest.approx(14 * 9 + 4 * 3.5, rel=0.08)
    assert shell.gutter_m == pytest.approx(2 * (14 + 9) + 2 * 3.5, rel=0.1)


def footprint_ring(
    grid: dict[str, Any], east: float, north: float, half_e: float, half_n: float
) -> list[list[float]]:
    """A closed [lon, lat] rectangle ``half_e`` x ``half_n`` round (east, north) of the grid."""
    corners = [(-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1)]
    return [
        es.lonlat(grid["lat"], grid["lon"], east + a * half_e, north + b * half_n)
        for a, b in corners
    ]


def test_a_tree_joined_to_the_roof_is_left_out_by_the_footprint_on_record() -> None:
    """Section 176.5 (mo1223): a crown joined to the roof runs to the grid's edge. With the
    footprint on record the capture centred on, the building is kept to it (the lidar's rule,
    EVAL_REPORT 154) and drafted; without one it stays refused."""
    grid = house("gable", quantum=0.01, extra=[(9.0, 0.0, 5.0, 2.0, 6.0)])
    assert es.derive(grid).code == E.AERIAL_CUT
    grid["footprint"] = footprint_ring(grid, 0.0, 0.0, 7.0, 4.5)
    shell = es.derive(grid)
    assert shell.code is None and shell.roof_kind == "gable"
    note = shell.kept_to_footprint
    assert note is not None and note["why"] == "cut" and note["source"] == "the aerial 3D surface"
    assert note["footprint_m2"] == pytest.approx(14 * 9, rel=0.01)
    assert note["margin_m"] == 2.0 and note["moved_m"] == [0.0, 0.0]
    # The crown within the 2 m margin stays (it is the lidar's margin): the plan is the house's
    # and that strip, never the crown to the edge.
    assert 14 * 9 <= shell.roof_plan_m2 <= (14 + 2) * 9 * 1.06
    assert es.derive(grid, keep=False).code == E.AERIAL_CUT
    assert shell.record()["kept_to_footprint"] == note


def test_a_roof_over_half_again_the_footprint_is_kept_and_a_footprint_off_it_is_moved() -> None:
    """A neighbour's low roof joined on (not to the edge) makes the building over 1.5 times the
    footprint: it is kept to it. The footprint drawn 2.4 m off the house is moved onto it
    first, as the lidar's is (``clear``)."""
    grid = house("hip", quantum=0.01, extra=[(0.0, -8.5, 7.0, 4.0, 2.6)])
    grid["footprint"] = footprint_ring(grid, 2.4, 0.0, 7.0, 4.5)
    alone = es.derive(grid, keep=False)
    assert alone.code is None and alone.roof_plan_m2 > 1.5 * 14 * 9
    shell = es.derive(grid)
    assert shell.code is None and shell.kept_to_footprint is not None
    assert shell.kept_to_footprint["why"] == "larger"
    assert shell.kept_to_footprint["moved_m"][0] == pytest.approx(-2.4, abs=0.61)
    # The house and the 2 m of the neighbour's roof the margin keeps, never the whole of it.
    assert 14 * 9 <= shell.roof_plan_m2 <= 14 * (9 + 2) * 1.05 < alone.roof_plan_m2
    assert shell.roof_kind == "hip"


def test_a_building_inside_its_footprint_is_not_touched() -> None:
    grid = house("gable", quantum=0.01)
    plain = es.derive(grid)
    grid["footprint"] = footprint_ring(grid, 0.0, 0.0, 7.0, 4.5)
    shell = es.derive(grid)
    assert shell.kept_to_footprint is None
    assert shell.record() == plain.record()
    for bad in (None, [], "x", [[1.0, 2.0]], [["a", "b"], [1, 2], [3, 4]]):
        assert es.derive({**grid, "footprint": bad}).record() == plain.record(), bad


def test_a_fence_along_the_house_is_not_its_wall() -> None:
    """Section 176.5 (h016): a 1 m wide strip standing 2.5 m (a fence, a hedge) joined to a
    corner ran on as a tail of the outline and added 10 % to the walls. Opened off (and the
    house grown back into its own cells, so a turned house keeps its edges), the walls are the
    house's."""
    plain = es.derive(house("gable", quantum=0.01))
    grid = house("gable", quantum=0.01, extra=[(6.5, -7.0, 0.5, 2.5, 2.5)])
    assert es.derive(grid, open_cells=0).perimeter_m > 1.08 * plain.perimeter_m
    shell = es.derive(grid)
    assert shell.perimeter_m == pytest.approx(plain.perimeter_m, rel=0.02)
    assert shell.roof_plan_m2 == pytest.approx(plain.roof_plan_m2, rel=0.02)
    # A turned house loses nothing to the opening.
    turned = house("hip", quantum=0.01, theta=0.4)
    assert es.derive(turned).record() == es.derive(turned, open_cells=0).record()


# ---------------------------------------------------------------- EVAL_REPORT 179's options


def test_the_defaults_are_the_frozen_method() -> None:
    """Section 179 froze the method before its held-out houses were read: the options at their
    defaults are the derivation section 176 measured, record for record."""
    for grid in (house("gable"), house("hip", quantum=0.01), house("gable", wing=(4, 6, 8, 6))):
        assert (
            es.derive(grid).record()
            == es.derive(
                grid, raised_m=es.RAISED_M, rim_cells=es.RIM_CELLS, eave_from="fit"
            ).record()
        )
    assert es.RAISED_M == 2.0 and es.RIM_CELLS == 1


def test_a_lower_raised_height_takes_in_a_low_shed_the_default_leaves_out() -> None:
    """A 1.7 m flat shed joined to the house's side is ground at the 2 m default and building at
    1.5 m (section 179's candidate)."""
    grid = house("gable", quantum=0.01, extra=[(0.0, -7.5, 4.0, 3.0, 1.7)])
    plain, low = es.derive(grid), es.derive(grid, raised_m=1.5)
    assert plain.roof_plan_m2 == pytest.approx(14 * 9, rel=0.06)
    assert low.roof_plan_m2 is not None and plain.roof_plan_m2 is not None
    assert low.roof_plan_m2 > plain.roof_plan_m2 + 15
    # Nothing at all stands 2 m up: refused at the default, with the height in the words.
    shed = house("flat", pitch=0.0, eave=1.7, quantum=0.01)
    refused = es.derive(shed)
    assert refused.code == E.AERIAL_NO_BUILDING and "2 m above" in refused.refusals[0][2]
    assert es.derive(shed, raised_m=1.5).code is None


def test_a_wider_rim_still_fits_the_roof() -> None:
    shell = es.derive(house("gable", quantum=0.01), rim_cells=2)
    assert shell.code is None and shell.roof_kind == "gable"
    assert shell.eave_m == pytest.approx(3.0, abs=0.3)
    assert shell.pitch_deg == pytest.approx(30.0, abs=2.5)
    plain = es.derive(house("gable")).fit
    assert shell.fit is not None and plain is not None and shell.fit["cells"] < plain["cells"]


def test_the_eave_read_on_the_edge_is_the_eaves_and_never_the_gable_ends() -> None:
    """``eave_from="edge"``: the median of the outermost cells the fitted roof puts at its eave.
    A gable's end cells rise to the ridge and are left out; were they taken in, the eave would
    read 4.7 m on the long house whose ridge runs across it, where the gable ends are the long
    sides. The ridge moves with the eave (the pitch is the fit's)."""
    for kind, length, span in (("gable", 14, 9), ("hip", 14, 9), ("gable_across", 18, 8)):
        grid = house(kind, length, span, quantum=0.01)
        fit, edge = es.derive(grid), es.derive(grid, eave_from="edge")
        assert edge.eave_m == pytest.approx(3.0, abs=0.35), kind
        assert edge.pitch_deg == fit.pitch_deg and edge.roof_plan_m2 == fit.roof_plan_m2
        assert edge.ridge_m is not None and fit.ridge_m is not None and fit.eave_m is not None
        assert edge.ridge_m - edge.eave_m == pytest.approx(fit.ridge_m - fit.eave_m, abs=1e-3)


def test_the_eave_read_on_the_edge_follows_a_mesh_that_rounds_the_edge_down() -> None:
    """The mesh rounds a roof's edge: the outermost ring reads lower than the planes inside it.
    The fit, left out of that ring, keeps the planes' eave; the edge reading follows the ring
    (which is what section 179 measured against the lidar)."""
    grid = house("hip", quantum=0.01)
    raised = {(i, j) for i, j, z in grid["readings"] if z - GROUND >= 2.0}
    rim = {
        (i, j)
        for i, j in raised
        if any((i + a, j + b) not in raised for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)))
    }
    grid["readings"] = [[i, j, z - 0.6 if (i, j) in rim else z] for i, j, z in grid["readings"]]
    fit, edge = es.derive(grid), es.derive(grid, eave_from="edge")
    assert fit.eave_m is not None and edge.eave_m is not None
    assert edge.eave_m < fit.eave_m - 0.3


def test_a_smaller_keep_margin_keeps_less_of_a_joined_crown() -> None:
    grid = house("gable", quantum=0.01, extra=[(9.0, 0.0, 5.0, 2.0, 6.0)])
    grid["footprint"] = footprint_ring(grid, 0.0, 0.0, 7.0, 4.5)
    wide, narrow = es.derive(grid), es.derive(grid, keep_margin_m=1.2)
    assert narrow.kept_to_footprint is not None and narrow.kept_to_footprint["margin_m"] == 1.2
    assert wide.roof_plan_m2 is not None and narrow.roof_plan_m2 is not None
    assert 14 * 9 * 0.97 <= narrow.roof_plan_m2 < wide.roof_plan_m2


@pytest.mark.parametrize("eave_from", ["fit", "edge"])
def test_points_not_read_inside_the_roof_are_the_buildings_but_have_no_height(
    eave_from: str,
) -> None:
    """Section 179's live run: the reader missed points inside the roof (the capture keeps a
    grid read at 90 % or more); the building's holes are filled, so those cells joined it with
    no height and the derivation crashed on NaN, losing the capture. They stay in the outline
    and are left out of every height."""
    whole = es.derive(house("gable", quantum=1.0), eave_from=eave_from)  # type: ignore[arg-type]
    rng = random.Random(3)
    grid = house("gable", quantum=1.0)
    grid["readings"] = [
        [i, j, None if abs(i) < 11 and abs(j) < 7 and rng.random() < 0.05 else z]
        for i, j, z in grid["readings"]
    ]
    assert any(r[2] is None for r in grid["readings"])
    shell = es.derive(grid, eave_from=eave_from)  # type: ignore[arg-type]
    assert shell.code is None and shell.roof_kind == "gable"
    assert shell.roof_plan_m2 == pytest.approx(whole.roof_plan_m2, rel=0.03)
    assert shell.eave_m is not None and whole.eave_m is not None
    assert shell.eave_m == pytest.approx(whole.eave_m, abs=0.3)
    assert math.isfinite(shell.pitch_deg or math.nan)
    # The capture's own use of it, to find the sides the building is cut on.
    assert es.cut_sides(grid, None) == ()
