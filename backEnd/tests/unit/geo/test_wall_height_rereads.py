"""``GEO_SHELL_HEIGHT_READS`` and ``MEASURE_DRAFTS_WALL_HEIGHT`` (EVAL_REPORT 135): the wall
height read again from the same points, the re-reads' verdict, and the siding drafted on their
median or not at all. Synthetic clouds and stored records; no network."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.geo import lidar, shell
from basis.geo.gather import GatherConfig
from evals import lidar_setups as ls

from .recorded_settings import draft_differs_only_in, inputs_without_settings
from .test_gather import servers, setup, shell_points
from .test_parcels_and_lidar import LAT, LON, box_m
from .test_shell import cloud, derive, points, stack

FT = Decimal("3.280839895")

# ------------------------------------------------------------------ the verdict


def test_the_verdict_is_the_median_and_how_many_reads_are_near_it() -> None:
    w = shell.weigh_rereads([3.0, 3.02, 2.98, 3.01, 3.0, 2.99, 3.0, 3.03, 3.0])
    assert w.median_m == 3.0 and w.agree == 9 and w.steady
    assert w.heights_m == (3.0, 3.02, 2.98, 3.01, 3.0, 2.99, 3.0, 3.03, 3.0)
    # Section 135's worst measured house: one read of nine falls to the porch.
    one_off = shell.weigh_rereads([7.25, 7.22, 4.39, 7.27, 7.26, 6.74, 7.25, 7.07, 6.71])
    assert one_off.median_m == 7.22 and one_off.agree == 8 and one_off.steady


def test_eight_of_nine_is_steady_and_seven_is_not() -> None:
    eight = shell.weigh_rereads([6.0] * 8 + [3.0])
    assert eight.median_m == 6.0 and eight.agree == 8 and eight.steady
    seven = shell.weigh_rereads([6.0] * 7 + [3.0] * 2)
    assert seven.median_m == 6.0 and seven.agree == 7 and not seven.steady
    # Section 135's house whose siding moved 24 % when two points were left out: a third of
    # its re-reads are a storey lower.
    assert not shell.weigh_rereads([7.0, 7.0, 7.0, 5.6, 7.0, 5.6, 5.6, 7.0, 7.0]).steady
    assert (
        shell.weigh_rereads([3.0] * 5).steady and not shell.weigh_rereads([3.0] * 4 + [9.0]).steady
    )
    # The edge of agreement is 10 % of the median, inclusive.
    assert shell.weigh_rereads([5.0, 5.0, 5.5]).agree == 3
    assert shell.weigh_rereads([5.0, 5.0, 5.51]).agree == 2


def test_a_read_that_found_no_eave_agrees_with_nothing() -> None:
    w = shell.weigh_rereads([3.0, None, 3.0, 3.0, 3.0, 3.0, 3.0, 3.0, 3.0])
    assert w.median_m == 3.0 and w.agree == 8 and w.steady and w.heights_m[1] is None
    w = shell.weigh_rereads([3.0, None, 3.0, None, 3.0, 3.0, 3.0, 3.0, 3.0])
    assert w.agree == 7 and not w.steady  # seven of the nine, not seven of the seven that found one
    none = shell.weigh_rereads([None, None, None])
    assert none.median_m is None and none.agree == 0 and not none.steady
    assert shell.weigh_rereads([0.0, -1.0]).median_m is None  # not heights
    even = shell.weigh_rereads([3.0, 4.0])
    assert even.median_m == 3.5 and not even.steady  # both are over 10 % from 3.5


# ------------------------------------------------------------------ the re-reads


def test_a_plain_house_reads_the_same_height_every_time() -> None:
    pts = points(cloud())
    one = shell.derive(pts, LON, LAT, box_m(40))
    w = shell.reread_wall_height(pts, LON, LAT, box_m(40))
    assert len(w.heights_m) == shell.REREADS == 9 and w.steady and w.agree == 9
    assert all(h == pytest.approx(3.0, abs=0.05) for h in w.heights_m)  # type: ignore[arg-type]
    assert w.median_m == pytest.approx(one.eave_main_m, abs=0.02)  # type: ignore[arg-type]
    assert w == shell.reread_wall_height(pts, LON, LAT, box_m(40))  # the seeds are fixed
    three = shell.reread_wall_height(pts, LON, LAT, box_m(40), reads=3)
    assert three.heights_m == w.heights_m[:3]
    with pytest.raises(ValueError):
        shell.reread_wall_height(pts, LON, LAT, box_m(40), reads=0)


def test_each_reread_leaves_out_its_own_hundredth_and_fits_with_its_own_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pts = points(cloud())
    seen: list[tuple[int, int, dict[str, Any]]] = []
    real = shell.derive

    def spy(p: shell.ShellPoints, *a: Any, **kw: Any) -> shell.Shell:
        seen.append((int(p.x.size), int(p.x[:50].sum() * 1000), kw))
        return real(p, *a, **kw)

    monkeypatch.setattr(shell, "derive", spy)
    shell.reread_wall_height(pts, LON, LAT, box_m(40), reads=4, pieces="one", old_classes="read")
    total = int(pts.x.size)
    assert all(0.985 * total < size < 0.995 * total for size, _, _ in seen)
    assert len({first for _, first, _ in seen}) == 4  # four different draws
    assert [kw["plane_seed"] for _, _, kw in seen] == [106, 107, 108, 109]
    assert all(kw["pieces"] == "one" and kw["old_classes"] == "read" for _, _, kw in seen)


@pytest.mark.parametrize("kw", [{}, {"roof": "hip"}, {"roof_class": 1}, {"walls": (22.0, 9.0)}])
def test_the_shell_is_the_shell_it_was_at_the_default_seed(kw: dict[str, Any]) -> None:
    cols = cloud(**kw)
    assert derive(cols) == derive(cols, plane_seed=shell.RANSAC_SEED)
    other = derive(cols, plane_seed=7)
    assert other.eave_main_m == pytest.approx(derive(cols).eave_main_m, abs=0.03)  # type: ignore[arg-type]
    assert other.roof_plan_m2 == derive(cols).roof_plan_m2  # the outline does not use the fit


def test_a_roof_with_no_plane_in_it_gets_a_height_from_one_read_and_none_from_nine() -> None:
    # Class-6 points scattered over 8 m of height: one read finds a plane by chance and an
    # eave on it, and the siding was drafted on that. Read again, most reads find no eave and
    # the ones that do are metres apart.
    cols = cloud(roof="rough")
    one = derive(cols)
    assert one.code is None and one.eave_main_m is not None  # the draft as it was
    w = shell.reread_wall_height(points(cols), LON, LAT, box_m(40))
    found = [h for h in w.heights_m if h is not None]
    assert len(found) < 6 and max(found) - min(found) > 2.0
    assert not w.steady
    rec = shell.as_record(one)
    rec["wall_height"] = shell.wall_height_record(w)
    source = md.ShellSource("g-1", "IA_Test_2020", 2020, rec, None)
    assert "siding" in md.exterior_drafts(source, {}, {})[0]
    got, skipped = md.exterior_drafts(source, {}, {}, wall_height="reread")
    assert "siding" not in got and "did not hold" in skipped["siding"]


def test_two_roofs_of_two_heights_on_one_house_still_read_one_main_height() -> None:
    # A two-storey block with a low wing: the main level is the high one in every re-read.
    cols = stack(
        cloud(walls=(12.0, 10.0), eave=6.0, centre=(-2.0, 0.0)),
        cloud(walls=(4.0, 6.0), eave=3.0, centre=(6.5, 0.0), ground=False),
    )
    one = derive(cols)
    w = shell.reread_wall_height(points(cols), LON, LAT, box_m(40))
    assert one.eave_main_m == pytest.approx(6.0, abs=0.2)
    assert w.steady and w.median_m == pytest.approx(6.0, abs=0.2)


def test_the_record_is_what_the_drafts_read() -> None:
    w = shell.weigh_rereads([3.0, 3.1, None, 3.0, 3.1, 3.0, 3.1, 3.0, 3.1, 3.05, 3.05, 3.05])
    rec = shell.wall_height_record(w)
    assert rec == {
        "method": "basis.geo.shell.reread_wall_height (EVAL_REPORT 135)",
        "reads": 12,
        "heights_m": [3.0, 3.1, None, 3.0, 3.1, 3.0, 3.1, 3.0, 3.1, 3.05, 3.05, 3.05],
        "median_m": 3.05,
        "agree": 11,
        "steady": True,
    }
    got = md.reread_height({"wall_height": rec, "eave_main_m": 3.0})
    assert got is not None and got.steady and got.median_m == Decimal("3.05")
    assert (got.reads, got.agree) == (12, 11)


# ------------------------------------------------------------------ the siding draft


def house_record(heights: list[float | None] | None = None) -> dict[str, Any]:
    rec = shell.as_record(derive(cloud(), overhang_m=0.5))
    if heights is not None:
        rec["wall_height"] = shell.wall_height_record(shell.weigh_rereads(heights))
    return rec


def drafts(rec: dict[str, Any], **kw: Any) -> tuple[dict[str, md.Draft], dict[str, str]]:
    source = md.ShellSource("g-1", "IA_Test_2020", 2020, rec, None)
    return md.exterior_drafts(source, {}, {}, **kw)


def test_the_siding_is_drafted_on_the_median_of_the_rereads() -> None:
    plain = drafts(house_record())
    one_read = Decimal(str(house_record()["eave_main_m"]))
    got, skipped = drafts(house_record([3.3] * 8 + [2.0]), wall_height="reread")
    assert skipped == {} and set(got) == {"siding", "roof", "gutter"}
    siding = got["siding"]
    # the same walls, 3.3 m high instead of the one read's 3.0
    ratio = siding.quantity / plain[0]["siding"].quantity
    assert float(ratio) == pytest.approx(3.3 / float(one_read), rel=0.005)
    assert "main eave (the median of 9 reads)" in siding.formula
    assert siding.inputs["wall_height"] == (
        "read 9 times, each leaving out 1 % of the points: 8 within 10 % of their median "
        "3.30 m (2.00 to 3.30 m); one read of all the points: "
        f"{one_read.quantize(Decimal('0.01'))} m"
    )
    assert siding.measurement["image"]["source"].endswith(
        "walls 18 in inside the roof's edge, main eave (the median of 9 reads) height"
    )
    assert siding.measurement["height_ft"] == pytest.approx(3.3 * 3.28084, abs=0.01)
    # the roof and the gutter do not use the height: the rows they were
    for label in ("roof", "gutter"):
        assert "wall_height" not in got[label].inputs
        # but for the setting each says it was drafted under (EVAL_REPORT 161)
        draft_differs_only_in(
            plain[0][label], got[label], measure_drafts_wall_height=("eave", "reread")
        )


def test_rereads_that_disagree_draft_no_siding_and_say_why() -> None:
    got, skipped = drafts(house_record([6.0] * 5 + [3.0] * 4), wall_height="reread")
    assert set(got) == {"roof", "gutter"}
    assert skipped == {
        "siding": (
            "the wall height did not hold when the points were read again: read 9 times, each "
            "leaving out 1 % of the points: 5 within 10 % of their median 6.00 m (3.00 to "
            "6.00 m); one read of all the points: "
            f"{Decimal(str(house_record()['eave_main_m'])).quantize(Decimal('0.01'))} m"
        )
    }


def test_no_reread_found_an_eave_drafts_no_siding() -> None:
    got, skipped = drafts(house_record([None] * 9), wall_height="reread")
    assert "siding" not in got
    assert skipped["siding"].endswith("none of 9 reads found an eave")


def test_a_shell_stored_without_rereads_drafts_on_its_one_read_and_says_so() -> None:
    plain = drafts(house_record())
    for rec in (
        house_record(),
        {**house_record(), "wall_height": "nine"},
        {**house_record(), "wall_height": {"reads": 9, "heights_m": [3.0], "agree": 1}},
        {**house_record(), "wall_height": {"reads": True, "heights_m": [3.0], "agree": 1}},
        {**house_record(), "wall_height": {"reads": 0, "heights_m": [], "agree": 0}},
    ):
        got, skipped = drafts(rec, wall_height="reread")
        assert skipped == {}
        assert got["siding"].quantity == plain[0]["siding"].quantity
        assert got["siding"].formula == plain[0]["siding"].formula
        assert got["siding"].inputs["wall_height"] == md.WALL_HEIGHT_NOT_REREAD
        mine = inputs_without_settings(got["siding"].inputs)
        assert {k: v for k, v in mine.items() if k != "wall_height"} == inputs_without_settings(
            plain[0]["siding"].inputs
        )
        assert got["siding"].inputs["MEASURE_DRAFTS_WALL_HEIGHT"] == "reread"
        assert plain[0]["siding"].inputs["MEASURE_DRAFTS_WALL_HEIGHT"] == "eave"


def test_a_record_that_calls_itself_steady_without_a_median_is_not() -> None:
    rec = house_record([3.0] * 9)
    rec["wall_height"]["median_m"] = None
    got = md.reread_height(rec)
    assert got is not None and not got.steady
    assert "siding" not in drafts(rec, wall_height="reread")[0]


def test_on_the_one_read_the_drafts_are_what_they_were_whatever_is_stored() -> None:
    plain = drafts(house_record())
    for heights in (None, [3.3] * 9, [6.0] * 5 + [3.0] * 4, [None] * 9):
        for kw in ({}, {"wall_height": "eave"}):
            got = drafts(house_record(heights), **kw)
            assert got[1] == plain[1] == {}
            for label, draft in plain[0].items():
                other = got[0][label]
                assert "wall_height" not in other.inputs
                assert (other.quantity, other.formula, other.inputs, other.record) == (
                    draft.quantity,
                    draft.formula,
                    draft.inputs,
                    draft.record,
                )


def test_walls_the_shell_refused_keep_their_own_reason() -> None:
    rec = house_record([6.0] * 5 + [3.0] * 4)
    rec["wall_outline"] = None
    rec["refusals"] = [{"part": "walls", "code": "X"}]
    _, skipped = drafts(rec, wall_height="reread")
    assert skipped["siding"] == "no walls drafted (X)"


# ------------------------------------------------------------------ the gather


def lidar_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def found(*_a: Any, **_kw: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> shell.PointsRead:
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)


BASE: dict[str, Any] = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)


async def test_the_gather_stores_the_rereads_beside_the_shell_it_stored_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)
    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**BASE))
    assert await gatherer.run(gid) == "succeeded"
    plain = store.finished[gid]["lidar"]["shell"]
    assert "wall_height" not in plain

    on = GatherConfig(**BASE, shell_pieces="one", shell_old_classes="read", shell_height_reads=5)
    store, gatherer, gid, _ = setup(tmp_path, servers(), on)
    calls: list[dict[str, Any]] = []
    real = shell.reread_one

    def spy(*a: Any, **kw: Any) -> float | None:
        calls.append({**kw, "k": a[4]})
        return real(*a, **kw)

    monkeypatch.setattr(shell, "reread_one", spy)
    assert await gatherer.run(gid) == "succeeded"
    got = store.finished[gid]["lidar"]["shell"]
    stored = got["wall_height"]
    assert stored["reads"] == 5 and len(stored["heights_m"]) == 5 and stored["steady"] is True
    assert stored["median_m"] == pytest.approx(got["eave_main_m"], abs=0.05)
    assert [c["k"] for c in calls] == [0, 1, 2, 3, 4]  # one call a re-read (section 136)
    assert all((c["pieces"], c["old_classes"]) == ("one", "read") for c in calls)  # as the shell's
    drop = {"wall_height", "seconds", "pieces", "old_classes"}
    assert {k: v for k, v in got.items() if k not in drop} == {
        k: v for k, v in plain.items() if k not in drop
    }
    from basis.api.routes.property_public import _lidar_out

    out = _lidar_out(store.finished[gid]["lidar"])
    assert out is not None and out.shell is not None


async def test_a_shell_with_no_eave_is_not_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)

    async def nothing(_c: Any, lon: float, lat: float, box: Any, **_kw: Any) -> shell.PointsRead:
        p = shell_points(lon, lat)
        ground = shell.ShellPoints(
            p.x,
            p.y,
            np.full(p.x.size, 100.0),
            np.full(p.x.size, 2),
            p.return_number,
            p.number_of_returns,
        )
        return shell.PointsRead(ground, "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(shell, "read_points", nothing)

    def never(*_a: Any, **_kw: Any) -> float | None:
        raise AssertionError("a refused shell is not read again")

    monkeypatch.setattr(shell, "reread_one", never)
    store, gatherer, gid, _ = setup(tmp_path, servers(), GatherConfig(**BASE, shell_height_reads=9))
    assert await gatherer.run(gid) == "succeeded"
    assert "wall_height" not in store.finished[gid]["lidar"]["shell"]


def test_the_settings_and_their_defaults() -> None:
    plain = Settings(_env_file=None, env="test")
    assert (plain.geo_shell_height_reads, plain.measure_drafts_wall_height) == (9, "reread")
    assert GatherConfig.of(plain).shell_height_reads == 9
    assert GatherConfig().shell_height_reads == 1  # the gather as it was
    one = Settings(
        _env_file=None, env="test", geo_shell_height_reads=1, measure_drafts_wall_height="eave"
    )
    assert GatherConfig.of(one).shell_height_reads == 1
    for bad in ({"geo_shell_height_reads": 0}, {"geo_shell_height_reads": 26}):
        with pytest.raises(ValueError):
            Settings(_env_file=None, env="test", **bad)
    with pytest.raises(ValueError):
        Settings(_env_file=None, env="test", measure_drafts_wall_height="median")  # type: ignore[arg-type]
    text = (Path(__file__).resolve().parents[3] / ".env.example").read_text()
    assert "\nGEO_SHELL_HEIGHT_READS=\n" in text and "\nMEASURE_DRAFTS_WALL_HEIGHT=\n" in text


# ------------------------------------------------------------------ the harness


def test_the_harness_scores_the_setup_as_the_product_runs_it() -> None:
    from ..evals.test_lidar_coverage import box_lonlat

    setup_ = ls.SETUPS["wall height"]
    assert (setup_.height_reads, setup_.wall_height) == (9, "reread")
    assert dict(setup_.derive) == dict(ls.SETUPS["old classes"].derive)
    assert (ls.SETUPS["old classes"].height_reads, ls.SETUPS["old classes"].wall_height) == (
        1,
        "eave",
    )
    got = ls.score(
        points(cloud()),
        (LON, LAT),
        box_lonlat(),
        [ls.SETUPS["old classes"], ls.SETUPS["wall height"]],
    )
    old, new = got["old classes"], got["wall height"]
    assert "wall_height" not in old and new["wall_height"]["steady"] is True
    assert new["labels"] == old["labels"] == ["siding", "roof", "gutter"]
    assert new["quantities"]["roof"] == old["quantities"]["roof"]
    a, b = (float(r["quantities"]["siding"].split()[0]) for r in (old, new))
    assert b == pytest.approx(a, rel=0.01)
