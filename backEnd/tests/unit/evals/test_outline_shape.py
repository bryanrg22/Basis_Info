"""``evals.outline_shape`` (EVAL_REPORT 139): the candidates the product can draw are the
product's own rings; the measures have closed-form answers on fabricated rows; and a whole
run on one synthetic house leaves its files and its record."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.geo import datum, lidar, shell
from basis.geo import outline as ol
from basis.geo.geometry import from_mercator
from evals import lidar_setups as ls
from evals import measure_points
from evals import measure_truth as mt
from evals import outline_shape as osh

from ..geo import roofs as R
from ..geo.test_parcels_and_lidar import LAT, LON, box_m

SQUARE = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]


def house_points(roof: R.Roof = R.L_SHAPE, deg: float = 17.0) -> shell.ShellPoints:
    return R.shell_points(*R.scatter(roof, deg=deg))


# ------------------------------------------------------------------ the candidates


def test_the_candidates_are_named_once_and_today_s_is_first() -> None:
    cands = osh.candidates()
    ids = [c.id for c in cands]
    assert ids[0] == osh.BASELINE == "grid" and len(set(ids)) == len(ids)
    assert {c.id: c.product for c in cands if c.product} == {
        "grid": "grid",
        "alpha": "alpha",
        "fitted": "fitted",
        "squared": "squared",
    }
    swept = osh.sweep()
    assert swept[0].id == "fitted" and len({c.id for c in swept}) == len(swept)
    # Every setting changed in the sweep is one the fit takes.
    b = osh.build(house_points(), LON, LAT, box_m(40))
    assert b is not None
    drawn = osh.draw(b, swept)
    assert all(len(ring) >= 3 and seconds >= 0 for ring, seconds in drawn.values())
    assert drawn["fitted"][0] == osh.draw(b, cands)["fitted"][0]


@pytest.mark.parametrize("how", ["grid", "alpha", "fitted"])
def test_a_candidate_the_product_can_draw_is_the_product_s_own_ring(how: str) -> None:
    """What the tables score is what ``GEO_LIDAR_OUTLINE`` draws: the shell, with today's
    settings and the datum shift, has the candidate's ring corner for corner."""
    pts = house_points()
    b = osh.build(pts, LON, LAT, box_m(40))
    assert b is not None
    by = {c.id: c for c in osh.candidates()}
    got = shell.derive(
        pts,
        LON,
        LAT,
        box_m(40),
        outline=how,  # type: ignore[arg-type]
        shift_m=datum.lidar_shift_m(LAT, LON),
        **osh.SETTINGS,
    )
    assert got.outline_method == how
    assert [tuple(p) for p in got.roof_outline_m] == [tuple(p) for p in by[how].run(b)]
    assert osh.SETTINGS == {"pieces": "one", "old_classes": "read"}


def test_the_product_setups_are_today_s_product_under_each_outline() -> None:
    today, new = osh.product_setups()
    base = ls.SETUPS["wall height"]
    assert (today.name, new.name) == ("GEO_LIDAR_OUTLINE=grid", "GEO_LIDAR_OUTLINE=fitted")
    assert today.derive == {**base.derive, "outline": "grid"}
    assert new.derive == {**base.derive, "outline": "fitted"}
    for setup in (today, new):
        assert (setup.cut_roof, setup.size_check, setup.height_reads, setup.wall_height) == (
            base.cut_roof,
            base.size_check,
            9,
            "reread",
        )


def test_wall_planes_is_the_product_s_on_the_command_line_and_reaches_the_shell_and_the_drafts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``GEO_SHELL_WALL_PLANES`` (EVAL_REPORT 150) came after section 139's recorded run: a
    function's default is that run (keep), the command line's is the product's setting."""
    from basis.config import Settings
    from evals import outline_eval as oe

    assert osh._wall_planes == "keep"
    args = osh.parse_args(["shape", "--out", "x"])
    assert args.wall_planes == Settings.model_fields["geo_shell_wall_planes"].default == "drop"
    assert osh.parse_args(["shape", "--out", "x", "--wall-planes", "keep"]).wall_planes == "keep"

    seen: list[object] = []
    rebuild = oe.rebuild

    def spy(*a: Any, **kw: Any) -> Any:
        seen.append(kw["wall_planes"])
        return rebuild(*a, **kw)

    monkeypatch.setattr(oe, "rebuild", spy)
    pts = house_points()
    kept = osh.build(pts, LON, LAT, box_m(40))
    monkeypatch.setattr(osh, "_wall_planes", "drop")
    dropped = osh.build(pts, LON, LAT, box_m(40))
    assert seen == ["keep", "drop"]
    # A roof with no wall plane: the same building either way, and the same fitted ring.
    assert kept is not None and dropped is not None and kept.shell == dropped.shell
    today, new = osh.product_setups()
    base = ls.SETUPS["wall planes"]
    assert base.derive["wall_planes"] == "drop"
    assert (today.name, new.name) == ("GEO_LIDAR_OUTLINE=grid", "GEO_LIDAR_OUTLINE=fitted")
    assert today.derive == {**base.derive, "outline": "grid"}
    assert new.derive == {**base.derive, "outline": "fitted"}
    assert (new.height_reads, new.wall_height) == (9, "reread")


# ------------------------------------------------------------------ the measures


def test_edge_offset_is_signed_outside_the_truth() -> None:
    assert osh.edge_offset(ol.grow(SQUARE, 0.5), SQUARE) == pytest.approx(0.5, abs=0.02)
    assert osh.edge_offset(ol.grow(SQUARE, -0.5), SQUARE) == pytest.approx(-0.5, abs=0.02)
    assert osh.edge_offset(SQUARE, SQUARE) == pytest.approx(0.0, abs=1e-9)
    # A porch the candidate takes in moves a mean, not the median of the whole boundary.
    porch = [(0.0, 0.0), (10.0, 0.0), (10.0, 4.0), (12.0, 4.0), (12.0, 6.0), (10.0, 6.0)]
    porch += [(10.0, 10.0), (0.0, 10.0)]
    assert osh.edge_offset(porch, SQUARE) == pytest.approx(0.0, abs=0.02)


def test_the_look_of_a_ring() -> None:
    assert osh.right_angles(SQUARE) == 1.0
    assert osh.right_angles([(0.0, 0.0), (4.0, 0.0), (0.0, 3.0)]) == pytest.approx(1 / 3)
    assert osh.right_angles([(0.0, 0.0), (1.0, 0.0)]) == 0.0
    stepped = [(0.0, 0.0), (10.0, 0.0), (10.0, 9.5), (9.5, 9.5), (9.5, 10.0), (0.0, 10.0)]
    assert osh.look(stepped) == {
        "corners": 6.0,
        "right_angle_share": 1.0,
        "shortest_edge_m": 0.5,
        "edges_under_1m": 2.0,
    }
    assert osh.turned(1.0, 91.0) == pytest.approx(0.0) and osh.turned(44.0, -44.0) == 2.0
    assert osh.between(SQUARE, ol.grow(SQUARE, 0.25)) == pytest.approx(0.25, abs=0.02)


def test_the_copies_are_section_135_s() -> None:
    """1 % of the points left out by seed 1000 to 1004, as ``shell.reread_wall_height``
    leaves them out (the same generator and seeds: the two sections read the same copies)."""
    pts = house_points()
    assert osh.DROP == 0.01 and osh.COPY_SEEDS == (1000, 1001, 1002, 1003, 1004)
    copy = osh.subset(pts, 1000)
    keep = np.random.default_rng(1000).random(pts.x.size) >= 0.01
    assert copy.x.size == int(keep.sum()) and (copy.z == pts.z[keep]).all()
    assert 0.985 * pts.x.size < copy.x.size < 0.995 * pts.x.size
    assert (osh.subset(pts, 1000).x == copy.x).all()
    assert osh.subset(pts, 1001).x.size != 0 and copy.project == pts.project


def steady_row(own: float, copies: list[float | None], plans: list[float | None]) -> dict:
    values = lambda v: None if v is None else dict.fromkeys(osh.STEADY_KEYS, v)  # noqa: E731
    return {
        "plan_m2": 100.0,
        "copies_plan_m2": plans,
        "own": {"grid": values(100.0), "x": values(own)},
        "copies": {"grid": [values(100.0)] * len(copies), "x": [values(c) for c in copies]},
        "ring_moved_m": {"grid": [0.0] * len(copies), "x": [0.1] * len(copies)},
        "cpu_s": {"grid": 0.0, "x": 0.01},
        "look": {"grid": osh.look(SQUARE), "x": osh.look(SQUARE)},
    }


def test_how_far_a_quantity_moves_is_the_worst_copy_of_the_same_building() -> None:
    row = steady_row(100.0, [101.0, 97.0, 130.0], [100.0, 104.0, 120.0])
    key = "roof_perimeter_m"
    assert osh.moves(row, "x", key, same_building=False) == pytest.approx(0.30)
    # The third copy's cells are another building's (20 % more plan): not the outline's doing.
    assert osh.moves(row, "x", key, same_building=True) == pytest.approx(0.03)
    assert osh.moves(row, "grid", key, same_building=True) == 0.0
    gone = steady_row(100.0, [None], [None])
    assert osh.moves(gone, "x", key, same_building=True) is None
    lost = steady_row(100.0, [100.0], [100.0])
    lost["copies"]["x"][0][key] = None  # the quantity is not drafted on the copy
    assert osh.moves(lost, "x", key, same_building=True) == 1.0


def test_the_steadiness_table_counts_houses_and_compares_with_today_s() -> None:
    houses = {
        "a": steady_row(100.0, [100.5, 99.9], [100.0, 100.0]),  # 0.5 %
        "b": steady_row(100.0, [103.0, 100.0], [100.0, 100.0]),  # 3 %
        "c": steady_row(100.0, [112.0, 100.0], [100.0, 100.0]),  # 12 %
    }
    cands = [c for c in osh.candidates() if c.id == "grid"] + [
        osh.Candidate("x", "a candidate", lambda b: [])
    ]
    grid, x = osh.steady_table(houses, cands, same_building=True)
    got = x["roof_perimeter_m"]
    assert (got["n"], got["over_2"], got["over_5"], got["over_10"]) == (3, 2, 1, 1)
    assert got["median_pct"] == pytest.approx(3.0)
    assert grid["roof_perimeter_m"]["over_2"] == 0
    against = x["against_today"]
    assert against["only_this_over_5"] == ["c"] and against["both_over_5"] == []
    assert (against["steadier"], against["less_steady"]) == (0, 3)
    assert against["mean_pct"] == pytest.approx((0.5 + 3 + 12) / 3)
    assert against["difference"]["mean"] == pytest.approx((0.5 + 3 + 12) / 3)
    text = osh.render_steady([grid, x])
    assert "`x` a candidate" in text and "1 / 0 / 0" in text


def test_the_median_of_nine_re_reads_is_the_product_s_re_reads_median() -> None:
    """The re-reads are ``shell.reread_wall_height``'s (seed 2000 on, 1 % left out), so the
    product has a shell for each already; a quantity is the median of the nine."""
    pts = house_points()
    house = osh.House("h", pts, LON, LAT, box_m(40), [], {}, {})
    cands = [c for c in osh.candidates() if c.id in ("grid", "fitted")]
    got = osh.read_median(pts, house, cands)
    assert got is not None
    each = []
    for k in range(shell.REREADS):
        keep = np.random.default_rng(shell.REREAD_SEED + k).random(pts.x.size) >= shell.REREAD_DROP
        part = R.shell_points(
            R.K * (pts.x[keep] - R.CX), R.K * (pts.y[keep] - R.CY), pts.z[keep], pts.cls[keep]
        )
        b = osh.build(part, LON, LAT, box_m(40))
        assert b is not None
        each.append(R.perimeter(osh.draw(b, cands)["fitted"][0]))
    assert (shell.REREADS, shell.REREAD_SEED, shell.REREAD_DROP) == (9, 2000, 0.01)
    assert got["values"]["fitted"]["roof_perimeter_m"] == pytest.approx(sorted(each)[4], rel=1e-9)
    assert got["values"]["fitted"]["roof_perimeter_m"] == pytest.approx(52.0, rel=0.04)
    assert set(got["values"]) == {"grid", "fitted"} and got["plan_m2"] == pytest.approx(
        120, rel=0.1
    )
    # No building in over half the re-reads: nothing to take a median of.
    ground = R.shell_points(*(a[:0] for a in R.scatter(R.L_SHAPE)))
    assert osh.read_median(ground, house, cands) is None
    row = osh.reads_steadiness(house, cands)
    assert row is not None and len(row["copies"]["fitted"]) == len(osh.COPY_SEEDS)
    assert row["own"] == got["values"] and row["ring_moved_m"]["grid"] == [None] * 5
    (grid, fitted) = osh.steady_table({"h": row}, cands, same_building=True)
    assert fitted["roof_perimeter_m"]["n"] == 1 and fitted["roof_perimeter_m"]["median_pct"] < 1.0


def test_the_direction_s_turn_between_copies() -> None:
    def house(own: float, copies: list[float | None]) -> dict[str, Any]:
        return {
            "plan_m2": 100.0,
            "copies_plan_m2": [100.0] * len(copies),
            "directions_deg": {"an estimate": own},
            "copies_directions_deg": [None if c is None else {"an estimate": c} for c in copies],
        }

    rows = osh.turn_table(
        {"a": house(10.0, [10.5, 99.0]), "b": house(0.0, [6.0, None]), "c": house(45.0, [58.0])}
    )
    (row,) = rows
    assert row["n"] == 3 and row["median_deg"] == pytest.approx(6.0)  # 1 (99 is 9), 6, 13
    assert (row["over_2"], row["over_5"], row["over_10"]) == (2, 2, 1)
    assert "an estimate" in osh.render_turns(rows)


def product_house(today: dict[str, str], new: dict[str, str], why: str = "") -> dict[str, Any]:
    names = [s.name for s in osh.product_setups()]
    out = {}
    for name, q in zip(names, (today, new), strict=True):
        out[name] = {
            "labels": list(q),
            "quantities": q,
            "skipped": {k: why for k in ("siding", "roof", "gutter") if k not in q},
        }
    return out


def test_the_product_s_drafts_are_compared_row_by_row() -> None:
    houses = {
        "a": product_house({"siding": "1000 SF", "roof": "2000 SF"}, {"siding": "970 SF"}, "why"),
        "b": product_house({"siding": "1000 SF"}, {"siding": "1250 SF", "gutter": "100 LF"}),
        "c": product_house({"siding": "500 SF"}, {"siding": "500 SF"}),
    }
    siding, roof, gutter = osh.product_table(houses)
    assert (siding["today"], siding["new"], siding["both"]) == (3, 3, 3)
    assert siding["median_pct"] == pytest.approx(0.0) and siding["mean_pct"] == pytest.approx(
        22 / 3
    )
    assert (siding["over_5"], siding["over_10"], siding["over_20"]) == (1, 1, ["b"])
    assert siding["unchanged"] == 1
    assert roof["lost"] == ["a"] and roof["lost_why"] == {"a": "why"} and roof["both"] == 0
    assert gutter["gained"] == ["b"] and gutter["median_pct"] is None
    assert "| roof | 1 | 0 | a |" in osh.render_product([siding, roof, gutter])


def test_the_product_s_drafts_against_the_drawings() -> None:
    names = [s.name for s in osh.product_setups()]
    houses = {
        "m1": {
            "truths": {"wall_area_gross_sf": 1000.0, "gutter_ft": 100.0},
            "rows": product_house({"siding": "900 SF", "gutter": "90 LF"}, {"siding": "950 SF"}),
        },
        "m2": {
            "truths": {"wall_area_gross_sf": 2000.0},
            "rows": product_house({"siding": "2200 SF"}, {"siding": "2100 SF"}),
        },
    }
    rows = osh.product_habs_table(houses)
    by = {(r["label"], r["setup"]): r for r in rows}
    today, new = by[("siding", names[0])], by[("siding", names[1])]
    assert today["n"] == new["n"] == 2
    assert today["mean_pct"] == pytest.approx(0.0) and today["mean_abs_pct"] == pytest.approx(10.0)
    assert new["mean_abs_pct"] == pytest.approx(5.0) and new["worst_abs_pct"] == pytest.approx(5.0)
    assert new["abs_vs_today"]["mean"] == pytest.approx(-5.0)
    # The gutter is drafted under one outline only: no house has both, nothing is compared.
    assert by[("gutter", names[0])]["n"] == 0 and by[("gutter", names[0])]["drafted"] == 1
    assert by[("roof", names[1])]["mean_pct"] is None
    assert "siding (wall_area_gross_sf)" in osh.render_product_habs(rows)


# ------------------------------------------------------------------ a whole run


def write_points(folder: Path, pts: shell.ShellPoints) -> None:
    folder.mkdir(parents=True)

    class Read:
        points = pts

    measure_points.save_points(folder, Read())  # type: ignore[arg-type]
    x0, y0, x1, y1 = box_m(40)
    w, s = from_mercator(x0, y0)
    e, n = from_mercator(x1, y1)
    (folder / "points.json").write_text(
        json.dumps({"project": "synthetic_2019", "box_lonlat": [w, s, e, n]})
    )


def test_a_run_on_synthetic_houses_leaves_its_tables_pictures_and_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every stage through ``main`` on a coverage run of one L-shaped house and one measured
    house (a fixture's drawings over a synthetic roof), then the report: the files, the
    tables, the eval-run record and its place in the verification tree."""
    monkeypatch.setenv("BASIS_EVAL_DATA_DIR", str(tmp_path / "data"))
    pts = house_points()
    run = tmp_path / "coverage"
    write_points(run / "houses" / "h000", pts)
    footprint = [list(from_mercator(R.CX + e / R.K, R.CY + n / R.K)) for e, n in SQUARE]
    (run / "houses" / "h000" / "house.json").write_text(
        json.dumps({"pin": [LON, LAT], "ring": footprint, "state": "VA"})
    )
    truth_dir = tmp_path / "truth"
    truth_dir.mkdir()
    src = next(p for p in sorted(mt.FIXTURES.glob("*.json")) if '"unchanged"' in p.read_text())
    house = json.loads(src.read_text())
    house["location"]["lon"], house["location"]["lat"] = LON, LAT
    (truth_dir / src.name).write_text(json.dumps(house))
    write_points(tmp_path / "geo" / house["id"], pts)
    empty = tmp_path / "none"
    empty.mkdir()
    out = tmp_path / "out"
    common = [
        "--out",
        str(out),
        "--fairfax",
        str(empty),
        "--fairfax-truth",
        str(empty),
        "--habs",
        str(tmp_path / "geo"),
        "--habs-truth",
        str(truth_dir),
    ]
    only = ["--only", "alpha,fitted"]
    assert osh.main(["shape", *common, *only]) == 0
    shape = json.loads((out / "shape.json").read_text())
    assert [c["id"] for c in shape["candidates"]] == ["grid", "alpha", "fitted"]
    assert shape["fairfax"] == {} and list(shape["habs"]) == [house["id"]]
    assert {r["candidate"] for r in shape["habs_table"]} == {"grid", "alpha", "fitted"}
    assert "Measured houses (1)" in (out / "shape.md").read_text()

    assert osh.main(["steady", *common, *only, "--from", str(run)]) == 0
    steady = json.loads((out / "steady.json").read_text())["h000"]
    assert len(steady["copies"]["fitted"]) == 5 and len(steady["copies_directions_deg"]) == 5
    assert steady["own"]["fitted"]["roof_perimeter_m"] == pytest.approx(52.0, rel=0.04)
    assert abs(math.remainder(steady["directions_deg"][osh.BUILT] - 17.0, 90.0)) < 1.0

    assert osh.main(["reads", *common, "--only", "fitted", "--from", str(run)]) == 0
    reads = json.loads((out / "reads.json").read_text())["h000"]
    assert set(reads["own"]) == {"grid", "fitted"} and len(reads["copies"]["fitted"]) == 5

    assert osh.main(["drafts", *common, *only, "--from", str(run), "--part", "0/1"]) == 0
    drafts = json.loads((out / "drafts_0of1.json").read_text())["h000"]
    assert drafts["look"]["fitted"]["corners"] == 6.0 and drafts["overlap"]["fitted"] is not None

    assert osh.main(["product", *common, "--from", str(run)]) == 0
    product = json.loads((out / "product.json").read_text())
    names = [s.name for s in osh.product_setups()]
    assert list(product["coverage"]) == ["h000"] and list(product["habs"]) == [house["id"]]
    for name in names:
        row = product["coverage"]["h000"][name]
        assert row["labels"] == ["siding", "roof", "gutter"] and "wall_height" in row

    assert osh.main(["pictures", *common, *only, "--from", str(run)]) == 0
    assert osh.main(["pictures", *common, *only, "--set", "habs"]) == 0
    assert (out / "pictures" / "coverage" / "h000.png").stat().st_size > 1000
    assert (out / "pictures" / "habs" / f"{house['id']}.png").is_file()

    assert osh.run(["report", "--out", str(out)]) == 0
    summary = json.loads((out / "summary.json").read_text())
    assert summary["steady_houses"] == summary["drafts_houses"] == summary["product_houses"] == 1
    assert {r["candidate"] for r in summary["steady_same_building"]} == {"grid", "alpha", "fitted"}
    assert {r["label"] for r in summary["product"]} == {"siding", "roof", "gutter"}
    assert summary["reads_houses"] == 1
    assert {r["candidate"] for r in summary["reads_steady"]} == {"grid", "fitted"}
    assert summary["turns"] and summary["product_habs"]
    text = (out / "summary.md").read_text()
    for heading in (
        "## Steadiness, 1 houses, every copy",
        "## The building's direction between copies",
        "## Steadiness of the median of 9 re-reads, 1 houses",
        "## Drafted quantities against today's outline's, 1 houses",
        "## The product's drafts with the fitted outline against today's, 1 houses",
        "## The product's drafts against the measured drawings, 1 houses",
    ):
        assert heading in text, heading
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["harness"]["module"] == "evals.outline_shape"
    assert manifest["summary"] == {
        "steady_houses": 1,
        "reads_houses": 1,
        "drafts_houses": 1,
        "product_houses": 1,
    }
    assert manifest["calls"]["count"] == 0  # nothing paid: the points are public and cached
    tree = manifest["tree"]
    assert (tree["component"], tree["version"]) == (osh.COMPONENT, osh.VERSION)
    assert (tree["component"], tree["version"], tree["path"]) == (
        "outline_shape",
        "v1",
        "outline_shape/v1/out",
    )
    assert (tmp_path / "data" / "verification" / tree["path"] / "summary.md").is_file()


def test_the_houses_asked_for_and_the_parts(tmp_path: Path) -> None:
    setups = tmp_path / "setups.json"
    setups.write_text(
        json.dumps(
            {
                "houses": {
                    "h001": {"old classes": {"labels": ["roof"]}},
                    "h002": {"old classes": {"labels": []}},
                    "h003": {"old classes": {"labels": ["siding"]}, "other": {"labels": []}},
                }
            }
        )
    )
    base = ["steady", "--out", str(tmp_path)]
    assert osh._names(osh.parse_args(base)) is None
    assert osh._names(osh.parse_args([*base, "--houses", "h9, h8"])) == ["h9", "h8"]
    assert osh._names(osh.parse_args([*base, "--drafted", str(setups)])) == ["h001", "h003"]
    args = osh.parse_args([*base, "--drafted", str(setups), "--label", "other"])
    assert osh._names(args) is None  # nothing drafted under that setup
    args = osh.parse_args([*base, "--drafted", str(setups), "--houses", "h003"])
    assert osh._names(args) == ["h003"]
    part = osh.parse_args([*base, "--part", "1/2"])
    assert osh._part(part, ["a", "b", "c", "d"]) == ["b", "d"]  # type: ignore[list-item]
    with pytest.raises(SystemExit):
        osh._chosen(osh.parse_args([*base, "--only", "nope"]), osh.candidates())
    assert [c.id for c in osh._chosen(osh.parse_args(base), osh.candidates())][0] == "grid"
    assert lidar.CELL_M == 0.5
