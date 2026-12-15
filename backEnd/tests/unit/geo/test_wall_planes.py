"""``GEO_SHELL_WALL_PLANES`` (EVAL_REPORT 150): a fitted plane steeper than a wall's angle is
not a roof plane, so it no longer multiplies the roof row. Synthetic clouds whose roof surface
is known; no network."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig

from .test_gather import servers, setup, shell_points
from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, derive, points, stack

#: The default house of :func:`cloud`: 16 m by 10 m walls, a 0.5 m overhang, a 30 degree gable.
PLAN_M2 = 17 * 11
SURFACE_M2 = PLAN_M2 / math.cos(math.radians(30))


def wall(
    at: float,
    *,
    along: tuple[float, float] = (-8.0, 8.0),
    z: tuple[float, float] = (100.4, 103.0),
    faces: str = "south",
    count: int = 500,
    seed: int = 5,
) -> list[np.ndarray]:
    """A wall's face as building-class points: a vertical sheet ``at`` metres north (a wall
    that ``faces`` south or north) or east (east or west) of the house's centre."""
    rng = np.random.default_rng(seed)
    run = rng.uniform(along[0], along[1], count)
    off = at + rng.normal(0, 0.02, count)
    e, n = (run, off) if faces in ("south", "north") else (off, run)
    ones = np.ones(count, dtype=np.int64)
    return [e, n, rng.uniform(z[0], z[1], count), ones * lidar.BUILDING, ones, ones]


def plane(slope_deg: float, toward_deg: float = 0.0) -> tuple[np.ndarray, float]:
    s, t = math.radians(slope_deg), math.radians(toward_deg)
    return np.array([math.sin(s) * math.cos(t), math.sin(s) * math.sin(t), math.cos(s)]), 1.0


# ------------------------------------------------------------------ the rule


@pytest.mark.parametrize(
    ("normal", "want"),
    [((0, 0, 1), 0.0), ((1, 0, 0), 90.0), ((0, 0, -1), 0.0), ((0, 0.5, math.sqrt(0.75)), 30.0)],
)
def test_a_planes_slope_is_its_normals_angle_from_the_vertical(normal: Any, want: float) -> None:
    assert shell.plane_slope_deg(np.array(normal, dtype=float)) == pytest.approx(want)
    assert shell.plane_slope_deg(normal) == pytest.approx(want)


def test_the_angle_is_roofers_and_under_it_a_normals_vertical_part_is_over_three_tenths() -> None:
    # 3D BAG's roofer: wall_angle_threshold 72.542397 degrees, which is acos(0.3).
    assert shell.WALL_ANGLE_DEG == pytest.approx(math.degrees(math.acos(0.3)), abs=0.05)
    assert shell.WALL_ANGLE_DEG > 60.0  # above the code's line: a mansard's lower slope is roof


def test_a_wall_plane_is_left_out_and_its_points_belong_to_no_plane() -> None:
    planes = [plane(30), plane(89), plane(0), plane(75, 90)]
    label = np.array([0, 1, 1, 2, -1, 3, 0, 2], dtype=np.int64)
    kept, relabelled = shell.drop_wall_planes(planes, label)
    assert [shell.plane_slope_deg(n) for n, _ in kept] == pytest.approx([30.0, 0.0])
    assert relabelled.tolist() == [0, -1, -1, 1, -1, -1, 0, 1]
    assert label.tolist() == [0, 1, 1, 2, -1, 3, 0, 2]  # the labels given are not written to
    assert kept[0] is planes[0] and kept[1] is planes[2]


def test_with_no_wall_plane_the_planes_come_back_as_they_are() -> None:
    planes = [plane(30), plane(45), plane(72.4)]
    label = np.array([0, 1, 2, -1], dtype=np.int64)
    kept, same = shell.drop_wall_planes(planes, label)
    assert kept is planes and same is label
    none, empty = shell.drop_wall_planes([], np.full(3, -1, dtype=np.int64))
    assert none == [] and empty.tolist() == [-1, -1, -1]


@pytest.mark.parametrize(("slope", "kept"), [(72.4, 1), (72.5, 1), (72.6, 0), (90.0, 0)])
def test_the_line_is_at_the_angle_and_a_plane_on_it_is_roof(slope: float, kept: int) -> None:
    planes, label = shell.drop_wall_planes([plane(slope)], np.zeros(4, dtype=np.int64))
    assert len(planes) == kept and label.tolist() == [kept - 1] * 4


def test_the_angle_can_be_given() -> None:
    planes = [plane(50), plane(65), plane(78)]
    label = np.array([0, 1, 2], dtype=np.int64)
    assert len(shell.drop_wall_planes(planes, label, 60.0)[0]) == 1
    assert len(shell.drop_wall_planes(planes, label, 80.0)[0]) == 3
    assert shell.drop_wall_planes(planes, label, 60.0)[1].tolist() == [0, -1, -1]


# ------------------------------------------------------------------ the shell


@pytest.mark.parametrize(
    "walls",
    [
        [wall(-5.0)],  # the wall under the south eave
        [wall(8.0, along=(-5.0, 5.0), z=(100.4, 105.5), faces="east")],  # a gable end
        [wall(-5.0), wall(8.0, along=(-5.0, 5.0), z=(100.4, 105.5), faces="east", seed=6)],
    ],
)
def test_wall_points_multiply_the_roof_row_today_and_do_not_with_the_setting(
    walls: list[list[np.ndarray]],
) -> None:
    cols = stack(cloud(), *walls)
    kept, dropped = derive(cols), derive(cols, wall_planes="drop")
    assert kept.code is None and dropped.code is None
    assert kept.roof_area_m2 is not None and dropped.roof_area_m2 is not None
    # Today: the wall's cells are divided by the cosine of nearly 90 degrees.
    assert max(p.slope_deg for p in kept.planes) > 85.0
    assert kept.roof_area_m2 > 10 * SURFACE_M2
    # With the setting: the roof's surface, as the roof alone reads.
    assert max(p.slope_deg for p in dropped.planes) <= shell.WALL_ANGLE_DEG
    # (Within 3 %, not exactly: under the south eave a small plane fitted across the wall's
    # top and the roof's edge lies at 70 degrees, under the angle, and stays.)
    assert dropped.roof_area_m2 == pytest.approx(SURFACE_M2, rel=0.03)
    assert dropped.roof_area_m2 == pytest.approx(derive(cloud()).roof_area_m2, rel=0.035)
    # The outline, the plan area and the wall height are read before the planes: unchanged.
    assert dropped.roof_plan_m2 == kept.roof_plan_m2 == PLAN_M2
    assert dropped.roof_outline_m == kept.roof_outline_m
    assert dropped.wall_outline_m == kept.wall_outline_m
    assert dropped.eave_main_m == pytest.approx(kept.eave_main_m, abs=0.05)
    # The gutter is the two eaves of a gable, whatever the wall's points said.
    assert dropped.gutter_m == pytest.approx(2 * 17, rel=0.02)


def test_a_wall_plane_can_turn_a_rake_into_an_eave_today() -> None:
    cols = stack(
        cloud(),
        wall(-5.0),
        wall(8.0, along=(-5.0, 5.0), z=(100.4, 105.5), faces="east", seed=6),
    )
    kept, dropped = derive(cols), derive(cols, wall_planes="drop")
    assert kept.gutter_m == pytest.approx(2 * 17 + 11, rel=0.02)  # the gable end counted
    assert dropped.gutter_m == pytest.approx(2 * 17, rel=0.02)


@pytest.mark.parametrize(
    "kw",
    [
        {},
        {"roof": "hip"},
        {"roof": "flat"},
        {"pitch_deg": 45.0},
        {"walls": (22.0, 9.0)},
        {"roof_class": 1},
        {"walls": (16.0, 5.0), "pitch_deg": 60.0, "density": 30.0},  # an A-frame
        {"walls": (16.0, 5.0), "pitch_deg": 70.0, "density": 30.0},  # a mansard's lower slope
    ],
)
def test_a_roof_with_no_wall_plane_is_the_same_shell_either_way(kw: dict[str, Any]) -> None:
    cols = cloud(**kw)
    plain = derive(cols)
    assert plain.code is None
    assert derive(cols, wall_planes="drop") == plain
    assert derive(cols, wall_planes="keep") == plain


@pytest.mark.parametrize("pitch", [60.0, 68.0, 70.0])
def test_a_steep_roof_is_read_at_the_angle_chosen_and_not_at_the_codes_60(pitch: float) -> None:
    cols = cloud(walls=(16.0, 5.0), pitch_deg=pitch, density=30.0)
    true = 17 * 6 / math.cos(math.radians(pitch))
    got = derive(cols, wall_planes="drop")
    assert got.roof_area_m2 == pytest.approx(true, rel=0.01) and got.gutter_m == 34.0
    at_60 = derive(cols, wall_planes="drop", wall_angle_deg=60.0)
    assert at_60.roof_area_m2 is None or at_60.roof_area_m2 < 0.95 * true  # its slopes dropped


def test_a_roof_steeper_than_the_angle_is_read_short_the_rules_known_cost() -> None:
    cols = cloud(walls=(16.0, 5.0), pitch_deg=75.0, density=30.0)
    true = 17 * 6 / math.cos(math.radians(75.0))
    assert derive(cols).roof_area_m2 == pytest.approx(true, rel=0.01)
    got = derive(cols, wall_planes="drop")
    assert got.roof_area_m2 is not None and got.roof_area_m2 < 0.7 * true
    assert got.roof_plan_m2 == 17 * 6


def test_a_roof_whose_every_plane_is_a_wall_has_no_planes() -> None:
    cols = cloud(walls=(16.0, 5.0), pitch_deg=68.0, density=30.0)
    got = derive(cols, wall_planes="drop", wall_angle_deg=60.0)
    assert got.planes == () and got.roof_area_m2 is None
    assert got.code == E.GEO_SHELL_NO_PLANES  # as a roof no plane was fitted to


def test_the_wall_height_is_read_again_with_the_same_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    real = shell.derive

    def spy(*a: Any, **kw: Any) -> shell.Shell:
        seen.append(kw)
        return real(*a, **kw)

    monkeypatch.setattr(shell, "derive", spy)
    shell.reread_wall_height(points(cloud()), LON, LAT, box_m(40), reads=3, wall_planes="drop")
    assert len(seen) == 3 and all(kw["wall_planes"] == "drop" for kw in seen)


# ------------------------------------------------------------------ the gather and settings


async def test_the_gather_passes_the_setting_and_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    real = shell.derive

    def spy(*a: Any, **kw: Any) -> shell.Shell:
        seen.append(kw)
        return real(*a, **kw)

    async def found(*_a: Any, **_kw: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> shell.PointsRead:
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)
    monkeypatch.setattr(shell, "derive", spy)
    base = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)

    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**base))  # type: ignore[arg-type]
    assert await gatherer.run(gid) == "succeeded"
    plain = store.finished[gid]["lidar"]["shell"]
    assert seen[-1]["wall_planes"] == "keep" and "wall_planes" not in plain

    on = GatherConfig(**base, shell_wall_planes="drop", shell_height_reads=3)  # type: ignore[arg-type]
    seen.clear()
    store, gatherer, gid, _ = setup(tmp_path, servers(), on)
    assert await gatherer.run(gid) == "succeeded"
    got = store.finished[gid]["lidar"]["shell"]
    assert got["wall_planes"] == "drop"
    assert len(seen) == 4 and all(kw["wall_planes"] == "drop" for kw in seen)  # and the re-reads
    drop = {"wall_planes", "seconds", "wall_height"}
    assert {k: v for k, v in got.items() if k not in drop} == {
        k: v for k, v in plain.items() if k not in drop
    }  # a roof with no wall plane: the same record
    from basis.api.routes.property_public import _lidar_out

    out = _lidar_out(store.finished[gid]["lidar"])
    assert out is not None and out.shell is not None


def test_the_setting_and_its_default() -> None:
    from basis.config import Settings

    plain = Settings(_env_file=None, env="test")
    assert plain.geo_shell_wall_planes == "drop"
    assert GatherConfig.of(plain).shell_wall_planes == "drop"
    assert GatherConfig().shell_wall_planes == "keep"  # the gatherer alone: the shell as it was
    other = Settings(_env_file=None, env="test", geo_shell_wall_planes="keep")
    assert GatherConfig.of(other).shell_wall_planes == "keep"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_shell_wall_planes="walls")  # type: ignore[arg-type]
    text = (Path(__file__).resolve().parents[3] / ".env.example").read_text()
    assert "\nGEO_SHELL_WALL_PLANES=\n" in text
