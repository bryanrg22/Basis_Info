"""``GEO_SHELL_OLD_CLASSES`` and ``GEO_LIDAR_SUFFIX_YEAR`` (EVAL_REPORT 134): the point classes
an old lidar project keeps real returns in, and the year of a project named by its work unit.
Synthetic clouds and a scripted index; no network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig
from evals import lidar_coverage as lc

from .test_gather import servers, setup, shell_points
from .test_parcels_and_lidar import LAT, LON, rect
from .test_shell import cloud, derive, points, stack

# ------------------------------------------------------------------ which classes are old


def classes(**counts: int) -> tuple[np.ndarray, np.ndarray]:
    """A class column with ``c<class>=count`` points of each, and heights of 5 m for all."""
    cls = np.concatenate([np.full(n, int(k[1:]), dtype=np.int64) for k, n in counts.items()])
    return cls, np.full(cls.size, 5.0)


def test_class_17_at_one_point_in_a_hundred_marks_an_old_project() -> None:
    cls, hag = classes(c1=9_900, c17=100)
    assert shell.old_scheme_classes(cls, hag) == {17, 18}
    cls, hag = classes(c1=9_901, c17=99)
    assert shell.old_scheme_classes(cls, hag) == frozenset()


def test_class_18_alone_is_noise_however_much_there_is() -> None:
    # A modern tile of sky noise is all class 18 (EVAL_REPORT 134.1: 4 of 149 modern tiles).
    cls, hag = classes(c1=100, c2=100, c18=9_800)
    assert shell.old_scheme_classes(cls, hag) == frozenset()


def test_a_bridge_deck_in_a_modern_area_is_not_an_old_project() -> None:
    cls, hag = classes(c1=5_000, c2=4_960, c17=40)
    assert shell.old_scheme_classes(cls, hag) == frozenset()


@pytest.mark.parametrize(
    ("seven", "below", "want"),
    [
        (1_000, 0, {7}),  # a tenth of the area, none below the ground
        (999, 0, set()),  # under a tenth: noise
        (1_000, 20, {7}),  # 2 % of it below the ground: still a surface
        (1_000, 21, set()),  # more: noise
        (4_000, 480, set()),  # a modern tile of noise (12 % below the ground)
    ],
)
def test_class_7_is_real_returns_only_in_bulk_and_above_the_ground(
    seven: int, below: int, want: set[int]
) -> None:
    cls, hag = classes(c1=10_000 - seven, c7=seven)
    hag[np.nonzero(cls == 7)[0][:below]] = -3.0
    assert shell.old_scheme_classes(cls, hag) == want


def test_both_at_once_and_an_empty_area() -> None:
    cls, hag = classes(c1=5_000, c7=2_000, c17=2_000, c18=1_000)
    assert shell.old_scheme_classes(cls, hag) == {7, 17, 18}
    assert shell.old_scheme_classes(np.zeros(0, dtype=np.int64), np.zeros(0)) == frozenset()


def test_the_classes_never_leave_the_list_of_what_is_not_roof() -> None:
    assert shell.OLD_CLASSES | {shell.OLD_NOISE_CLASS} <= shell.NOT_ROOF
    assert {2, 3, 4, 5, 9} <= shell.NOT_ROOF  # ground, vegetation and water never come back


# ------------------------------------------------------------------ the shell


def test_a_roof_classed_as_overlap_is_refused_today_and_read_with_the_setting() -> None:
    cols = cloud(roof_class=17)
    assert derive(cols).code == E.GEO_SHELL_NO_BUILDING
    got = derive(cols, old_classes="read")
    plain = derive(cloud(roof_class=1))
    assert got.code is None and got.classification == "own"
    assert got == plain  # the same roof as the same points classed 1


def test_a_roof_half_in_the_overlap_is_half_a_roof_today() -> None:
    cols = cloud(roof_class=1)
    east = cols[0] > 0  # the swath's edge runs through the house: its east half is overlap
    cols[3] = np.where((cols[3] == 1) & east, 17, cols[3])
    half, whole = derive(cols), derive(cols, old_classes="read")
    assert half.code is None and whole.code is None
    assert half.roof_plan_m2 == pytest.approx(whole.roof_plan_m2 / 2, rel=0.1)  # type: ignore[operator]
    assert whole.roof_plan_m2 == pytest.approx(17 * 11, rel=0.02)


def test_a_florida_roof_in_class_7_is_read() -> None:
    cols = cloud(roof_class=7, density=40.0)  # class 7 a tenth of the area's points
    assert (cols[3] == 7).mean() >= shell.OLD_NOISE_SHARE
    assert derive(cols).code == E.GEO_SHELL_NO_BUILDING
    got = derive(cols, old_classes="read")
    assert got.code is None and got.roof_plan_m2 == pytest.approx(17 * 11, rel=0.02)


def test_a_few_class_7_or_18_points_stay_noise_with_the_setting() -> None:
    # A modern roof with a level sheet of noise beside it, planar and at roof height: the sheet
    # is under a tenth of the area and there is no class 17, so it is never roof.
    rng = np.random.default_rng(3)
    for noise in (7, 18):
        count = 600
        sheet = [
            rng.uniform(12, 22, count),
            rng.uniform(-5, 5, count),
            np.full(count, 104.0),
            np.full(count, noise, dtype=np.int64),
            np.ones(count, dtype=np.int64),
            np.ones(count, dtype=np.int64),
        ]
        cols = stack(cloud(roof_class=1), sheet)
        assert derive(cols, old_classes="read") == derive(cols) == derive(cloud(roof_class=1))


@pytest.mark.parametrize("kw", [{}, {"roof_class": 1}, {"roof": "hip"}, {"walls": (22.0, 9.0)}])
def test_a_house_with_none_of_the_classes_is_the_same_shell_either_way(kw: dict[str, Any]) -> None:
    cols = cloud(**kw)
    assert derive(cols, old_classes="read") == derive(cols)


def test_the_projects_own_building_class_is_still_used_first() -> None:
    # Class 6 finds the building: the own classification, and so the setting, is not reached.
    cols = stack(cloud(), cloud(roof_class=17, centre=(25.0, 0.0), ground=False))
    got = derive(cols, old_classes="read")
    assert got.classification == "lidar" and got == derive(cols)


def test_overlap_ground_and_overlap_trees_are_not_roof() -> None:
    cols = cloud(roof_class=17)
    ground = cols[3] == 2
    cols[3] = np.where(ground & (cols[0] < 0), 18, cols[3])  # the west half's ground is overlap
    got = derive(cols, old_classes="read")
    assert got.code is None and got.roof_plan_m2 == pytest.approx(17 * 11, rel=0.02)
    own = shell.own_roof_points(
        *(np.asarray(c, dtype=float) for c in cols[:3]),
        cols[3],
        cols[4],
        cols[5],
        west=-40.0,
        south=-40.0,
        width=80.0,
        height=80.0,
        old_classes="read",
    )
    assert own is not None and not own.above[cols[3] == 18].any()  # at the ground: never above


# ------------------------------------------------------------------ the gather


async def test_the_gather_passes_the_setting_and_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    asked: list[dict[str, Any]] = []
    real = shell.derive

    def spy(*a: Any, **kw: Any) -> shell.Shell:
        seen.append(kw)
        return real(*a, **kw)

    async def found(*_a: Any, **kw: Any) -> lidar.LidarSummary:
        asked.append(kw)
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read(_c: Any, lon: float, lat: float, box: Any, **kw: Any) -> shell.PointsRead:
        asked.append(kw)
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)
    monkeypatch.setattr(shell, "derive", spy)
    base = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)

    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**base))  # type: ignore[arg-type]
    assert await gatherer.run(gid) == "succeeded"
    plain = store.finished[gid]["lidar"]["shell"]
    assert seen[-1]["old_classes"] == "off" and "old_classes" not in plain
    assert all("suffix_year" not in kw for kw in asked)  # both readers called as before

    asked.clear()
    on = GatherConfig(**base, shell_old_classes="read", lidar_suffix_year=True)  # type: ignore[arg-type]
    store, gatherer, gid, _ = setup(tmp_path, servers(), on)
    assert await gatherer.run(gid) == "succeeded"
    got = store.finished[gid]["lidar"]["shell"]
    assert seen[-1]["old_classes"] == "read" and got["old_classes"] == "read"
    assert [kw["suffix_year"] for kw in asked] == [True, True]  # the summary and the shell
    drop = {"old_classes", "seconds"}
    assert {k: v for k, v in got.items() if k not in drop} == {
        k: v for k, v in plain.items() if k not in drop
    }
    from basis.api.routes.property_public import _lidar_out

    out = _lidar_out(store.finished[gid]["lidar"])
    assert out is not None and out.shell is not None


def test_the_settings_and_their_defaults() -> None:
    from basis.config import Settings

    plain = Settings(_env_file=None, env="test")
    # The newer project first since section 154.8 (it was off after section 134.2).
    assert (plain.geo_shell_old_classes, plain.geo_lidar_suffix_year) == ("read", True)
    config = GatherConfig.of(plain)
    assert (config.shell_old_classes, config.lidar_suffix_year) == ("read", True)
    assert (GatherConfig().shell_old_classes, GatherConfig().lidar_suffix_year) == ("off", False)
    other = Settings(
        _env_file=None, env="test", geo_shell_old_classes="off", geo_lidar_suffix_year=False
    )
    config = GatherConfig.of(other)
    assert (config.shell_old_classes, config.lidar_suffix_year) == ("off", False)
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", geo_shell_old_classes="all")  # type: ignore[arg-type]
    text = (Path(__file__).resolve().parents[3] / ".env.example").read_text()
    assert "\nGEO_SHELL_OLD_CLASSES=\n" in text and "\nGEO_LIDAR_SUFFIX_YEAR=\n" in text


# ------------------------------------------------------------------ the year of a project


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("AL_SWCentral_1_B22", 2022),
        ("CA_SolanoCounty_1_A23", 2023),
        ("OH_StatewideP3_5_B21", 2021),
        ("USGS_LPC_WI_Statewide_2019_2020_A20", 2020),  # a four-digit year wins
        ("XX_Example_2018", 2018),
        ("MN_FullState", None),
        ("NY_NewYorkCity", None),
        ("XX_Lot_B2", None),  # one digit is a lot, not a year
        ("XX_b22", None),
        ("XX_B22_extra", None),  # only at the end of the name
    ],
)
def test_the_year_of_a_project_named_by_its_work_unit(name: str, want: int | None) -> None:
    assert lidar.survey_year(name) == want
    assert lidar.survey_year(name) == lc.suffix_year(name)  # the rule section 130 measured
    if lidar.project_year(name) is not None:
        assert lidar.survey_year(name) == lidar.project_year(name)


def proj(name: str, count: int) -> dict[str, Any]:
    return {
        "properties": {"name": name, "count": count, "url": f"https://x.test/{name}/ept.json"},
        "geometry": rect(LON - 0.1, LAT - 0.1, 30_000, 30_000),
    }


def test_ranking_by_the_suffix_reads_the_newest_survey_first() -> None:
    feats = [proj("MN_FullState", 900), proj("XX_2015", 1), proj("YY_B22", 50), proj("ZZ_2015", 7)]

    def names(**kw: Any) -> list[str]:
        return [f["properties"]["name"] for f in lidar.rank_projects(feats, LON, LAT, **kw)]

    assert names() == ["ZZ_2015", "XX_2015", "MN_FullState", "YY_B22"]  # as before
    assert names(suffix_year=False) == names()
    assert names(suffix_year=True) == ["YY_B22", "ZZ_2015", "XX_2015", "MN_FullState"]
    # A dated project newer than the work unit still comes first.
    feats.append(proj("QQ_2024", 3))
    assert names(suffix_year=True)[:2] == ["QQ_2024", "YY_B22"]


async def test_both_readers_rank_by_the_suffix_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    feats = [proj("XX_2015", 10), proj("YY_B22", 5)]
    read: list[str] = []

    async def index(_client: Any) -> list[dict[str, Any]]:
        return feats

    async def one(_client: Any, project: dict[str, Any], *_a: Any) -> lidar.LidarSummary:
        name = project["properties"]["name"]
        read.append(name)
        return lidar.LidarSummary(
            name, lidar.project_year(name), "u", 10, 100.0, 0.1, 9, 10, None, 1, 5
        )

    monkeypatch.setattr(lidar, "load_index", index)
    monkeypatch.setattr(lidar, "_read_project", one)
    box = (LON - 0.001, LAT - 0.001, LON + 0.001, LAT + 0.001)
    before = await lidar.summarize(None, LON, LAT, box, max_nodes=4)  # type: ignore[arg-type]
    assert before is not None and (before.project, before.year) == ("XX_2015", 2015)
    after = await lidar.summarize(None, LON, LAT, box, max_nodes=4, suffix_year=True)  # type: ignore[arg-type]
    assert after is not None and (after.project, after.year) == ("YY_B22", 2022)
    assert read == ["XX_2015", "YY_B22"]

    class Stop(Exception):
        pass

    class Client:
        async def get(self, url: str, *_a: Any, **_kw: Any) -> Any:
            raise Stop(url)

    for kw, first in (({}, "XX_2015"), ({"suffix_year": True}, "YY_B22")):
        with pytest.raises(Stop, match=first):
            await shell.read_points(Client(), LON, LAT, box, max_nodes=4, **kw)  # type: ignore[arg-type]


def test_the_cloud_helper_puts_points_where_the_tests_say() -> None:
    got = points(cloud(roof_class=17))
    assert (got.cls == 17).sum() > 1000 and (got.cls == 2).sum() > 10_000
