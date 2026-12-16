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
) -> dict[str, Any]:
    """A grid over one roof (``length`` x ``span`` metres, its eave ``eave`` above the ground,
    turned ``theta``); ``extra`` adds flat blocks ``(x, y, half_x, half_y, height)``."""
    n = int(round(HALF / STEP))
    t = math.tan(math.radians(pitch))
    c, s = math.cos(theta), math.sin(theta)

    def height(x: float, y: float) -> float:
        u = (x - centre[0]) * c + (y - centre[1]) * s
        v = -(x - centre[0]) * s + (y - centre[1]) * c
        du, dv = length / 2 - abs(u), span / 2 - abs(v)
        if du >= 0 and dv >= 0:
            d = dv if kind == "gable" else min(du, dv) if kind == "hip" else 0.0
            return eave + t * d
        for bx, by, hx, hy, bh in extra or []:
            if abs(x - bx) <= hx and abs(y - by) <= hy:
                return bh
        return 0.0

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
