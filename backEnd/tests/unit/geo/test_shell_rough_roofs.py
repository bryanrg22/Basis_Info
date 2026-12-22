"""``GEO_SHELL_ROUGH_ROOFS`` (EVAL_REPORT 209): a shell that found no building is read once
more with a looser flatness limit.

Synthetic roofs with a chosen scatter off their planes (random, or two flight lines that
disagree), trees, open ground, and the gather that stores the note. The flatness test is on
each point's ten neighbours, so a roof is lost only once most of its points fail it: the
scatters here are the ones that lose the roof at 0.10 m and keep it at 0.15 m (ROUGH and
LINES), and one past both (WILD)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig
from basis.geo.geometry import from_mercator, to_mercator

from .test_gather import servers, setup, shell_points
from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, points, stack, tree
from .test_shell_keep import footprint_feature

ROUGH = 0.30  # random scatter: about 7 % of the roof's points pass at 0.10 m, 38 % at 0.15 m
LINES = 0.50  # two flight lines this far apart: 6 % and 44 %
WILD = 1.00


def scattered(sigma: float, seed: int = 1, **kw: Any) -> list[np.ndarray]:
    """An unclassified gable house whose roof points lie ``sigma`` metres (standard
    deviation) off their planes."""
    cols = cloud(roof_class=1, seed=seed, **kw)
    roof = cols[3] == 1
    rng = np.random.default_rng(seed + 100)
    cols[2] = np.where(roof, cols[2] + rng.normal(0, sigma, cols[2].size), cols[2])
    return cols


def two_lines(offset: float, **kw: Any) -> list[np.ndarray]:
    """The same house seen from two flight lines whose heights differ by ``offset`` metres:
    every other point is lifted."""
    cols = cloud(roof_class=1, **kw)
    roof = np.nonzero(cols[3] == 1)[0]
    lifted = cols[2].copy()
    lifted[roof[::2]] += offset
    cols[2] = lifted
    return cols


def on_record(half: tuple[float, float] = (8.0, 5.0)) -> dict[str, Any]:
    """A footprint on record at the pin, as the gather stores it: the house's walls."""
    k = math.cos(math.radians(LAT))
    cx, cy = to_mercator(LON, LAT)
    hx, hy = half
    corners = ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy))
    ring = [list(from_mercator(cx + e / k, cy + n / k)) for e, n in corners]
    return {"outline": ring, "area_m2": 4 * hx * hy, "name": "a test footprint"}


def kept(cols: list[np.ndarray], footprint: object = "on record", **kw: Any) -> shell.Kept:
    """The read as the gather makes it, with a footprint on record unless one is passed."""
    record = on_record() if footprint == "on record" else footprint
    return shell.derive_kept(points(cols), LON, LAT, box_m(40), record, **kw)


# ------------------------------------------------------------------ the second read


def test_a_roof_two_flight_lines_disagree_on_is_refused_today_and_read_with_the_setting() -> None:
    cols = two_lines(LINES)
    today = kept(cols)
    assert today.shell.code == E.GEO_SHELL_NO_BUILDING and today.rough is None
    got = kept(cols, rough="retry")
    assert got.shell.code is None and got.shell.classification == "own"
    assert got.shell.roof_plan_m2 == pytest.approx(17 * 11, rel=0.05)
    assert got.rough == {
        "method": "basis.geo.shell.derive_kept (EVAL_REPORT 209)",
        "why": "no building found with the usual flatness limit",
        "planar_std_m": shell.ROUGH_PLANAR_STD_M,
        "usual_m": shell.PLANAR_STD_M,
    }
    # A re-read of this building is made as this one was (the wall-height re-reads).
    assert got.how["planar_std_m"] == shell.ROUGH_PLANAR_STD_M
    again = shell.reread_one(points(cols), LON, LAT, box_m(40), 0, **got.how)
    # (the two lines lie LINES apart, so a re-read may settle on either)
    assert again == pytest.approx(got.shell.eave_main_m, abs=LINES + 0.1)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_a_roof_with_random_scatter_is_refused_today_and_read(seed: int) -> None:
    cols = scattered(ROUGH, seed=seed)
    assert kept(cols).shell.code == E.GEO_SHELL_NO_BUILDING
    got = kept(cols, rough="retry")
    assert got.rough is not None and got.shell.roof_plan_m2 == pytest.approx(17 * 11, rel=0.15)


@pytest.mark.parametrize("sigma", [0.02, 0.10, 0.14, 0.18])
def test_a_roof_the_usual_limit_reads_is_never_read_again(sigma: float) -> None:
    # Scatter the usual read still finds a roof in, whole or in part: the first read stands.
    cols = scattered(sigma)
    plain = kept(cols)
    assert plain.shell.roof_plan_m2 is not None
    got = kept(cols, rough="retry")
    assert got.rough is None and got.shell == plain.shell


def test_the_height_is_the_height_of_the_smooth_roof() -> None:
    smooth = kept(cloud(roof_class=1)).shell
    rough = kept(two_lines(LINES), rough="retry").shell
    assert smooth.eave_main_m is not None and rough.eave_main_m is not None
    assert rough.eave_main_m == pytest.approx(smooth.eave_main_m + LINES / 2, abs=0.3)


def test_with_no_footprint_on_record_nothing_is_read_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Nothing would weigh what a looser read found: the refusal stands.
    cols = two_lines(LINES)
    calls: list[dict[str, Any]] = []
    real = shell.derive

    def spy(*a: Any, **k: Any) -> shell.Shell:
        calls.append(k)
        return real(*a, **k)

    monkeypatch.setattr(shell, "derive", spy)
    for footprint in (None, {}, {"outline": [], "area_m2": 0}, "not a record"):
        calls.clear()
        got = kept(cols, footprint, rough="retry")
        assert got.shell.code == E.GEO_SHELL_NO_BUILDING and got.rough is None
        assert len(calls) == 1
    # The footprint is asked for whether or not the roof would be kept to it.
    calls.clear()
    assert kept(cols, rough="retry", when="off").rough is not None and len(calls) == 2


# ------------------------------------------------------------------ what it must not change


@pytest.mark.parametrize("kw", [{}, {"roof_class": 1}, {"roof": "hip"}, {"walls": (22.0, 9.0)}])
def test_a_house_that_is_read_today_is_read_once_and_the_same(
    kw: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    cols = cloud(**kw)
    plain = kept(cols)
    calls: list[dict[str, Any]] = []
    real = shell.derive

    def spy(*a: Any, **k: Any) -> shell.Shell:
        calls.append(k)
        return real(*a, **k)

    monkeypatch.setattr(shell, "derive", spy)
    got = kept(cols, rough="retry")
    assert len(calls) == 1 and "planar_std_m" not in calls[0]
    assert got.shell == plain.shell and got.how == plain.how and got.rough is None


def test_a_tree_is_not_a_roof_under_either_limit() -> None:
    rng = np.random.default_rng(5)
    ground = cloud(roof_class=1, centre=(200.0, 0.0))  # only its ground is in the area read
    cols = stack([c[ground[3] == 2] for c in ground], tree(rng, (0.0, 0.0), 6.0))
    for limit in (shell.ROUGH_PLANAR_STD_M, 0.20, 0.50):
        got = kept(cols, rough="retry", rough_std_m=limit)
        assert got.shell.code == E.GEO_SHELL_NO_BUILDING and got.rough is None
        assert "planar_std_m" not in got.how  # the refusal is the first read's


def test_a_single_return_canopy_with_no_plane_in_it_is_not_a_roof() -> None:
    # Harder than a real tree: every pulse came back once, so only flatness is left to refuse it.
    rng = np.random.default_rng(6)
    count = 2500
    blob = [
        rng.uniform(-6, 6, count),
        rng.uniform(-6, 6, count),
        100.0 + rng.uniform(4.0, 9.0, count),
        np.ones(count, dtype=np.int64),
        np.ones(count, dtype=np.int64),
        np.ones(count, dtype=np.int64),
    ]
    ground = cloud(roof_class=1, centre=(200.0, 0.0))
    cols = stack([c[ground[3] == 2] for c in ground], blob)
    got = kept(cols, rough="retry")
    assert got.shell.code == E.GEO_SHELL_NO_BUILDING and got.rough is None


def test_a_roof_scattered_past_the_looser_limit_stays_refused() -> None:
    got = kept(scattered(WILD), rough="retry")
    assert got.shell.code == E.GEO_SHELL_NO_BUILDING and got.rough is None


def test_open_ground_and_an_empty_area_stay_refused() -> None:
    ground = cloud(roof_class=1, centre=(200.0, 0.0))
    only = [c[ground[3] == 2] for c in ground]
    assert kept(only, rough="retry").shell.code == E.GEO_SHELL_NO_BUILDING
    empty = [np.zeros(0) for _ in range(3)] + [np.zeros(0, dtype=np.int64) for _ in range(3)]
    got = kept(empty, rough="retry")
    assert got.shell.code == E.GEO_SHELL_NO_BUILDING and got.rough is None


def test_no_ground_class_is_its_own_refusal_and_is_not_read_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cols = two_lines(LINES, ground=False)
    calls: list[dict[str, Any]] = []
    real = shell.derive

    def spy(*a: Any, **k: Any) -> shell.Shell:
        calls.append(k)
        return real(*a, **k)

    monkeypatch.setattr(shell, "derive", spy)
    got = kept(cols, rough="retry")
    assert got.shell.code == E.GEO_SHELL_NO_GROUND and len(calls) == 1 and got.rough is None


def test_class_6_only_is_not_read_again() -> None:
    # A caller that asked for the project's building class alone gets that answer.
    got = kept(two_lines(LINES), rough="retry", classification="lidar")
    assert got.shell.code == E.GEO_SHELL_NO_BUILDING and got.rough is None


def test_a_limit_no_looser_than_the_one_in_force_reads_nothing_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cols = two_lines(LINES)
    calls: list[dict[str, Any]] = []
    real = shell.derive

    def spy(*a: Any, **k: Any) -> shell.Shell:
        calls.append(k)
        return real(*a, **k)

    monkeypatch.setattr(shell, "derive", spy)
    assert kept(cols, rough="retry", rough_std_m=shell.PLANAR_STD_M).rough is None
    assert len(calls) == 1
    # A caller already reading at 0.2 m is not read again at 0.15 m.
    rng = np.random.default_rng(5)
    ground = cloud(roof_class=1, centre=(200.0, 0.0))
    trees = stack([c[ground[3] == 2] for c in ground], tree(rng, (0.0, 0.0), 6.0))
    got = kept(trees, rough="retry", planar_std_m=0.20)
    assert got.shell.code == E.GEO_SHELL_NO_BUILDING and got.rough is None and len(calls) == 2
    # Nor is a read told to use only the project's building class: the flatness limit is
    # not part of that read, so a second one would be the same read.
    calls.clear()
    only = kept(cols, rough="retry", classification="lidar")
    assert only.shell.code == E.GEO_SHELL_NO_BUILDING and only.rough is None and len(calls) == 1


def test_the_projects_own_building_class_is_still_used_first() -> None:
    cols = stack(cloud(), two_lines(LINES, centre=(25.0, 0.0), ground=False))
    got = kept(cols, rough="retry")
    assert got.shell.classification == "lidar" and got.rough is None
    assert got.shell == kept(cols).shell


# ------------------------------------------------------------------ with the other steps


def test_the_footprint_keep_works_on_the_second_read() -> None:
    cols = two_lines(LINES)
    got = shell.derive_kept(
        points(cols), LON, LAT, box_m(40), on_record(), when="always", rough="retry"
    )
    assert got.rough is not None and got.note is not None
    assert got.shell.kept_to_footprint and got.shell.code is None
    assert got.how["planar_std_m"] == shell.ROUGH_PLANAR_STD_M and "keep_to" in got.how
    # With the setting off the keep has nothing to keep: the refusal stands.
    off = shell.derive_kept(points(cols), LON, LAT, box_m(40), on_record(), when="always")
    assert off.shell.code == E.GEO_SHELL_NO_BUILDING and off.note is None and off.rough is None


def test_seen_is_what_the_second_read_worked_on() -> None:
    cols = two_lines(LINES)
    seen = shell.Seen()
    got = kept(cols, rough="retry", seen=seen)
    assert got.rough is not None and seen.classification == "own"
    assert seen.building is not None and int(seen.building.sum()) == got.shell.building_points
    off = shell.Seen()
    kept(cols, seen=off)
    # The first read found no roof of that size.
    assert off.building is None or int(off.building.sum()) < got.shell.building_points // 4


def test_the_upper_roof_note_reads_the_second_read() -> None:
    cols = two_lines(LINES)
    seen = shell.Seen()
    got = kept(cols, rough="retry", seen=seen)
    note = shell.upper_roof(got.shell, seen, got.how)
    assert note is not None and not shell.upper_roof_record(note)["marked"]


# ------------------------------------------------------------------ the gather and the setting


async def test_the_gather_passes_the_setting_and_stores_the_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def found(*_a: Any, **_kw: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    def rough_points(lon: float, lat: float) -> shell.ShellPoints:
        pts = shell_points(lon, lat)
        roof = np.nonzero(pts.cls == lidar.BUILDING)[0]
        z = pts.z.copy()
        z[roof[::2]] += LINES
        cls = np.where(pts.cls == lidar.BUILDING, 1, pts.cls).astype(np.int64)
        return shell.ShellPoints(pts.x, pts.y, z, cls, pts.return_number, pts.number_of_returns)

    async def read(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> shell.PointsRead:
        return shell.PointsRead(rough_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)
    base: dict[str, Any] = dict(
        extent_m=9.6, max_px=64, history=False, lidar=True, shell=True, structure=True
    )

    async def gathered(footprint: dict[str, Any], **config: Any) -> dict[str, Any]:
        router = servers()
        router.on("USA_Structures_View", footprint)
        store, gatherer, gid, _ = setup(tmp_path, router, GatherConfig(**base, **config))
        assert await gatherer.run(gid) == "succeeded"
        got: dict[str, Any] = store.finished[gid]["lidar"]
        return got

    here = {"features": [footprint_feature()]}
    plain = await gathered(here)
    assert plain["shell"]["code"] == E.GEO_SHELL_NO_BUILDING and "rough_roof" not in plain["shell"]
    assert "GEO_SHELL_ROUGH_ROOFS" not in plain["settings"]

    stored = await gathered(here, shell_rough_roofs="retry", shell_height_reads=3)
    assert stored["settings"]["GEO_SHELL_ROUGH_ROOFS"] == "retry"
    got = stored["shell"]
    assert got["code"] is None and got["classification"] == "own"
    assert got["rough_roof"]["planar_std_m"] == shell.ROUGH_PLANAR_STD_M
    assert got["rough_roof"]["usual_m"] == shell.PLANAR_STD_M
    # The wall height was read again on the same roof: every re-read found it.
    again = got["wall_height"]
    assert again["reads"] == 3 and all(h is not None for h in again["heights_m"])
    # The draft step's size check has the footprint to weigh the roof with, and it agrees.
    verdict = md.size_verdict(got, stored["structure"])
    assert verdict is not None and verdict.agrees
    assert md.rough_text(got) is not None
    from basis.api.routes.property_public import _lidar_out

    out = _lidar_out(stored)
    assert out is not None and out.shell is not None

    # No footprint on record at the pin: the setting reads nothing again.
    none = await gathered({"features": []}, shell_rough_roofs="retry")
    assert none["shell"]["code"] == E.GEO_SHELL_NO_BUILDING and "rough_roof" not in none["shell"]


def test_a_drafted_row_says_the_roof_came_from_the_second_read() -> None:
    note = {"planar_std_m": 0.15, "usual_m": 0.1, "method": "m", "why": "w"}
    said = md.rough_text({"rough_roof": note})
    assert said == (
        "the lidar's usual read found no building at the pin: this survey's roof points are "
        "rougher than its flatness limit allows (0.1 m off a flat roof surface), so the roof "
        "was read again with the limit at 0.15 m. A rougher roof is harder to tell from a "
        "tree: check the outline on the picture"
    )
    nothing: tuple[dict[str, Any], ...] = (
        {},
        {"rough_roof": None},
        {"rough_roof": "retry"},
        {"rough_roof": {}},
        {"rough_roof": {"planar_std_m": 0.1, "usual_m": 0.1}},  # not looser: not a second read
        {"rough_roof": {"planar_std_m": float("nan"), "usual_m": 0.1}},
        {"rough_roof": {"planar_std_m": True, "usual_m": 0.1}},
    )
    for record in nothing:
        assert md.rough_text(record) is None


def test_the_setting_and_its_default() -> None:
    from basis.config import Settings

    plain = Settings(_env_file=None, env="test")
    assert plain.geo_shell_rough_roofs == "off"
    assert GatherConfig.of(plain).shell_rough_roofs == "off"
    assert GatherConfig().shell_rough_roofs == "off"
    on = Settings(_env_file=None, env="test", geo_shell_rough_roofs="retry")
    assert GatherConfig.of(on).shell_rough_roofs == "retry"
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_shell_rough_roofs="always")  # type: ignore[arg-type]
    text = (Path(__file__).resolve().parents[3] / ".env.example").read_text()
    assert "\nGEO_SHELL_ROUGH_ROOFS=\n" in text
    # The looser limit is looser, and inside what lasclassify's documentation tries.
    assert shell.PLANAR_STD_M < shell.ROUGH_PLANAR_STD_M <= 0.20
