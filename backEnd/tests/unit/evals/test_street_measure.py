"""The street measurement harness (``evals.street_measure``, EVAL_REPORT 145) on a synthetic
house whose eave height is known: every distance source and vertical reference recovers it,
and each fails the way it should when its assumption does not hold."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from basis.geo import shell
from evals import street_measure as sm
from evals import street_pano as sp

# A house whose front wall runs along y = 15 m (facing south, toward a camera at the origin),
# 10 m wide and 10 m deep; its roof edge 18 in (the shell's overhang prior) out from the walls.
WALL_Y = 15.0
OH = shell.OVERHANG_PRIOR_M
FOOTPRINT = [(-5.0, WALL_Y), (5.0, WALL_Y), (5.0, 25.0), (-5.0, 25.0), (-5.0, WALL_Y)]
ROOF = [(-5 - OH, WALL_Y - OH), (5 + OH, WALL_Y - OH), (5 + OH, 25 + OH), (-5 - OH, 25 + OH)]
ROAD, WALL_GRADE, SHELL_GROUND, CAMERA_H, EAVE_H = 100.0, 100.5, 101.0, 2.2, 3.0
VIEW0 = sp.View(heading=0.0, pitch=8.0, fov_deg=60.0, width=1600, height=1200)
CAM1 = (8.0, 0.0)
VIEW1 = sp.View(heading=-20.0, pitch=8.0, fov_deg=60.0, width=1600, height=1200)


def _px(view: sp.View, cam: tuple[float, float], p: tuple[float, float, float]) -> list[float]:
    rel = np.array([[p[0] - cam[0], p[1] - cam[1], p[2] - (ROAD + CAMERA_H)]])
    xy, front = view.pixel(rel)
    assert front.all()
    return [float(xy[0][0]), float(xy[0][1])]


def _view(v: sp.View, cam: tuple[float, float], camera_m: float | None) -> dict[str, Any]:
    return {
        "heading": v.heading,
        "pitch": v.pitch,
        "fov_deg": v.fov_deg,
        "width": v.width,
        "height": v.height,
        "camera_local_m": list(cam),
        "camera_above_road_m": camera_m,
    }


def _case(camera_m: float | None = CAMERA_H) -> dict[str, Any]:
    eave_rel = WALL_GRADE + EAVE_H - SHELL_GROUND
    return {
        "house": "x",
        "camera_local_m": [0.0, 0.0],
        "camera_ground_m": ROAD,
        "wall_ground_m": WALL_GRADE,
        "footprint_local_m": FOOTPRINT,
        "seen": {"obliquity_deg": 0.0},
        "shell": {
            "ground_m": SHELL_GROUND,
            "eave_main_m": 2.0,
            "roof_outline_m": [*ROOF, ROOF[0]],
            "edges": [
                {"start": ROOF[0], "end": ROOF[1], "kind": "eave", "height_m": eave_rel},
                {"start": ROOF[1], "end": ROOF[2], "kind": "rake", "height_m": None},
            ],
        },
        "views": [_view(VIEW0, (0.0, 0.0), camera_m), _view(VIEW1, CAM1, camera_m)],
    }


def _labels() -> dict[str, Any]:
    top = WALL_GRADE + EAVE_H
    eave = [_px(VIEW0, (0, 0), (x, WALL_Y - OH, top)) for x in (-3.0, 0.0, 3.0)]
    base = [_px(VIEW0, (0, 0), (x, WALL_Y, WALL_GRADE)) for x in (-2.0, 2.0)]
    return {
        "by": "test",
        "eave0": eave,
        "base0": base,
        "eave0_point": _px(VIEW0, (0, 0), (1.0, WALL_Y - OH, top)),
        "eave1_point": _px(VIEW1, CAM1, (1.0, WALL_Y - OH, top)),
    }


def test_every_method_recovers_the_eave_where_its_assumptions_hold() -> None:
    got = sm.score_house(_case(), _labels(), None)
    assert got["lidar_m"] == pytest.approx(EAVE_H - (SHELL_GROUND - WALL_GRADE))
    assert got["lidar_how"] == "lidar edge"
    assert got["lidar_wall_m"] == pytest.approx(EAVE_H)
    assert got["camera_how"] == "depth map"
    assert got["wall_above_road_m"] == pytest.approx(WALL_GRADE - ROAD)
    m = got["methods"]
    for name in ("roof / lidar", "footprint / lidar", "roof / foot", "footprint / foot"):
        assert m[name] == pytest.approx(EAVE_H, abs=0.02), name
    assert m["two / lidar"] == pytest.approx(EAVE_H, abs=0.02)
    # The road reference puts the wall's foot on the road: the lot's rise is added.
    assert m["roof / road"] == pytest.approx(EAVE_H + (WALL_GRADE - ROAD), abs=0.02)


def test_without_a_measured_camera_height_the_published_one_is_used_and_named() -> None:
    got = sm.score_house(_case(camera_m=None), _labels(), None)
    assert (got["camera_m"], got["camera_how"]) == (sm.NOMINAL_CAMERA_M, "2.5 m")
    # the wall-foot reference needs no camera height: unchanged
    assert got["methods"]["roof / foot"] == pytest.approx(EAVE_H, abs=0.02)
    assert got["methods"]["roof / lidar"] == pytest.approx(
        EAVE_H + sm.NOMINAL_CAMERA_M - CAMERA_H, abs=0.02
    )


def test_no_eave_label_is_a_refusal_with_its_reason() -> None:
    got = sm.score_house(_case(), {"by": "test", "visible": "house blurred"}, None)
    assert got == {"house": "x", "by": "test", "refused": "house blurred"}


def test_no_foot_label_and_no_second_view_leave_those_methods_out() -> None:
    labels = _labels()
    del labels["base0"], labels["eave1_point"]
    m = sm.score_house(_case(), labels, None)["methods"]
    assert not any(k.endswith("/ foot") or k.startswith("two") for k in m)


def test_without_lidar_only_the_street_references_remain() -> None:
    case = _case()
    del case["shell"], case["camera_ground_m"], case["wall_ground_m"]
    got = sm.score_house(case, _labels(), None)
    assert got["lidar_m"] is None and "lidar_wall_m" not in got
    assert set(got["methods"]) == {
        "footprint / road",
        "footprint / foot",
        "two / road",
        "two / foot",
    }
    assert got["methods"]["footprint / foot"] == pytest.approx(EAVE_H, abs=0.02)


def test_the_truth_falls_back_to_the_main_eave_on_a_gable_end() -> None:
    case = _case()
    case["shell"]["edges"][0]["kind"] = "rake"
    assert sm.eave_truth(case, 0.0) == (2.0, "lidar main eave")
    case["shell"] = {}
    assert sm.eave_truth(case, 0.0) == (None, "none")


def test_seen_wall_is_the_first_wall_toward_the_centre() -> None:
    seen = sm.seen_wall((0.0, 0.0), FOOTPRINT)
    assert seen is not None
    assert seen.distance_m == pytest.approx(WALL_Y)
    assert seen.facing_deg == pytest.approx(180.0)
    assert seen.obliquity_deg == pytest.approx(0.0, abs=1e-9)
    side = sm.seen_wall((20.0, 20.0), FOOTPRINT)
    assert side is not None and side.facing_deg == pytest.approx(90.0)
    assert side.distance_m == pytest.approx(15.0)
    assert sm.seen_wall((0.0, 0.0), [(1.0, 1.0), (1.0, 1.0), (1.0, 1.0)]) is None


def test_the_grade_in_front_of_the_wall_is_read_from_that_side_only() -> None:
    from basis.geo.geometry import to_mercator

    lat0, lon0 = 39.0, -94.0
    x0, y0 = to_mercator(lon0, lat0)
    k = math.cos(math.radians(lat0))
    rng = np.random.default_rng(1)
    e = rng.uniform(-10, 10, 4000)
    n = rng.uniform(0, 35, 4000)
    z = np.where(n < WALL_Y, WALL_GRADE, 103.0)  # the front yard low, the back yard high
    cls = np.full(e.size, 2)
    pts = shell.ShellPoints(
        x0 + e / k, y0 + n / k, z, cls, np.ones(e.size, np.int64), np.ones(e.size, np.int64)
    )
    seen = sm.seen_wall((0.0, 0.0), FOOTPRINT)
    assert seen is not None
    assert sm.lidar_ground_by_edge(pts, lat0, lon0, seen, (0.0, 0.0)) == pytest.approx(WALL_GRADE)
    assert sm.lidar_ground_at(pts, lat0, lon0, (0.0, 30.0), (0.0, 0.0)) == pytest.approx(103.0)
    # a shift moves the tiles: the band in front of the wall then reads the back yard's level
    assert sm.lidar_ground_by_edge(pts, lat0, lon0, seen, (0.0, -6.0)) == pytest.approx(103.0)
    assert sm.lidar_ground_at(pts, lat0, lon0, (500.0, 0.0), (0.0, 0.0)) is None


@pytest.mark.parametrize(("width", "share"), [(16384, 1.0), (13312, 0.8125), (3328, 0.8125)])
def test_assemble_keeps_an_older_panoramas_own_width(
    tmp_path: Path, width: int, share: float
) -> None:
    zoom = 1
    for x in range(2**zoom):
        Image.new("RGB", (512, 512), (40 * (x + 1), 0, 0)).save(tmp_path / f"{zoom}_{x}_0.jpg")
    got = sm.assemble(tmp_path, width, zoom=zoom)
    assert got.shape == (int(round(1024 * share)) // 2, int(round(1024 * share)), 3)
    assert got[10, 10, 0] == pytest.approx(40, abs=3)


def test_assemble_fills_from_a_coarser_zoom(tmp_path: Path) -> None:
    Image.new("RGB", (512, 512), (0, 200, 0)).save(tmp_path / "0_0_0.jpg")
    got = sm.assemble(tmp_path, 16384, zoom=1)
    assert got.shape == (512, 1024, 3) and got[300, 900, 1] == pytest.approx(200, abs=3)


def test_the_middle_bearing_of_bearings_either_side_of_north_is_north() -> None:
    assert sm.mid_azimuth([352.4, 7.6]) == pytest.approx(0.0, abs=1e-9)
    assert sm.mid_azimuth([350.0, 355.0, 10.0]) == pytest.approx(355.0)
    assert sm.mid_azimuth([170.0, 190.0]) == pytest.approx(180.0)


def _cells(rows: list[tuple[float, float, float]]) -> list[sm.Cell]:
    """(normal z, horizontal distance, height) rows, top to bottom."""
    return [sm.Cell(0.0, i + 1, nz, hd, z) for i, (nz, hd, z) in enumerate(rows)]


def test_the_depth_maps_wall_gives_its_top_and_foot() -> None:
    wall = [(0.0, 22.4, z) for z in (1.2, 0.6, 0.0, -0.6, -1.2, -1.6)]
    ground = [(-1.0, 21.7, -1.8), (-1.0, 19.8, -1.9)]
    assert sm.depth_wall(_cells([(0.0, 60.0, 9.0), *wall, *ground]), 22.9) == (
        1.2,
        pytest.approx(-1.7),
    )


def test_a_car_or_hedge_before_the_wall_leaves_no_foot() -> None:
    wall = [(0.0, 22.4, z) for z in (1.2, 0.0, -0.8)]
    car = [(0.0, 9.0, -1.0), (-1.0, 8.0, -2.4)]
    assert sm.depth_wall(_cells([*wall, *car]), 22.9) is None
    assert sm.depth_wall(_cells([(0.0, 9.0, 0.5), (-1.0, 8.0, -2.4)]), 22.9) is None  # no wall
    assert sm.depth_wall(_cells(wall), 22.9) is None  # nothing below


def test_the_facade_metrology_reads_the_labelled_wall_and_openings() -> None:
    case = _case()
    case["seen"] = {"obliquity_deg": 0.0, "edge": [[-5.0, WALL_Y], [5.0, WALL_Y]]}
    top = WALL_GRADE + EAVE_H

    def q(x0: float, x1: float, z0: float, z1: float) -> dict[str, list[float]]:
        return {
            "bl": _px(VIEW0, (0, 0), (x0, WALL_Y, z0)),
            "br": _px(VIEW0, (0, 0), (x1, WALL_Y, z0)),
            "tr": _px(VIEW0, (0, 0), (x1, WALL_Y, z1)),
            "tl": _px(VIEW0, (0, 0), (x0, WALL_Y, z1)),
        }

    labels = {
        **_labels(),
        "wall0": q(-5.0, 5.0, WALL_GRADE, top),
        "openings0": [{"kind": "window", **q(-3.0, -2.0, WALL_GRADE + 1.0, WALL_GRADE + 2.2)}],
    }
    got = sm.score_house(case, labels, None)["facade"]
    assert got["code"] is None and got["height_m"] == pytest.approx(EAVE_H, rel=0.01)
    assert got["openings_ft2"] == pytest.approx(1.2 * sm.SQFT_PER_M2, rel=0.02)
    assert got["openings_share"] == pytest.approx(1.2 / 30.0, rel=0.02)
    assert (got["windows"], got["doors"]) == (1, 0)
