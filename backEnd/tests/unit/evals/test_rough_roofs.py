"""The harness for ``GEO_SHELL_ROUGH_ROOFS`` (:mod:`evals.rough_roofs`, EVAL_REPORT 209):
the labels taken off, the tree spots, one read through the product's own reader, and the
tables, on made-up points whose answers are known."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo.geometry import from_mercator, to_mercator
from evals import rough_roofs as rr

LON, LAT = -93.6, 41.6
K = math.cos(math.radians(LAT))
CX, CY = to_mercator(LON, LAT)
BOX = (CX - 40 / K, CY - 40 / K, CX + 40 / K, CY + 40 / K)
BOX_LONLAT = (*from_mercator(BOX[0], BOX[1]), *from_mercator(BOX[2], BOX[3]))


def cols(e: Any, n: Any, z: Any, cls: int, returns: int = 1) -> list[np.ndarray]:
    e = np.asarray(e, dtype=float)
    full = np.full(e.size, cls, dtype=np.int64)
    nr = np.full(e.size, returns, dtype=np.int64)
    return [e, np.asarray(n, dtype=float), np.asarray(z, dtype=float), full, np.ones_like(nr), nr]


def ground(rng: np.random.Generator) -> list[np.ndarray]:
    e, n = rng.uniform(-40, 40, 20000), rng.uniform(-40, 40, 20000)
    return cols(e, n, 100.0 + rng.normal(0, 0.02, e.size), lidar.GROUND)


def roof(
    rng: np.random.Generator, at: tuple[float, float], cls: int, lift: float = 0.0
) -> list[np.ndarray]:
    e, n = rng.uniform(-8, 8, 1500), rng.uniform(-5, 5, 1500)
    z = 103.5 + 0.5 * (5 - np.abs(n))
    z[::2] += lift
    return cols(e + at[0], n + at[1], z, cls)


def crown(rng: np.random.Generator, at: tuple[float, float], cls: int = 5) -> list[np.ndarray]:
    e, n = rng.uniform(-4.5, 4.5, 600), rng.uniform(-4.5, 4.5, 600)
    return cols(e + at[0], n + at[1], 100.0 + rng.uniform(4, 9, 600), cls, returns=3)


def points(*parts: list[np.ndarray]) -> shell.ShellPoints:
    e, n, z, cls, rn, nr = (np.concatenate([p[i] for p in parts]) for i in range(6))
    return shell.ShellPoints(CX + e / K, CY + n / K, z, cls, rn, nr)


def footprint() -> dict[str, Any]:
    corners = ((-8, -5), (8, -5), (8, 5), (-8, 5))
    ring = [list(from_mercator(CX + e / K, CY + n / K)) for e, n in corners]
    return {"name": "a test footprint", "area_m2": 160.0, "outline": ring}


def test_the_labels_come_off_and_ground_and_noise_stay() -> None:
    rng = np.random.default_rng(1)
    pts = points(ground(rng), roof(rng, (0, 0), 6), crown(rng, (20, 20)), crown(rng, (0, 25), 7))
    got = rr.bare(pts)
    assert set(np.unique(pts.cls)) == {2, 5, 6, 7} and set(np.unique(got.cls)) == {1, 2, 7}
    assert int((got.cls == 1).sum()) == int(np.isin(pts.cls, rr.LABELS).sum())
    assert got.x is pts.x and np.array_equal(pts.cls == 2, got.cls == 2)  # nothing else moved


def test_a_tree_spot_is_dense_tall_clear_of_buildings_and_inside_the_area() -> None:
    rng = np.random.default_rng(2)
    spots = {"clear": (-20, 20), "by the house": (15, 0), "at the edge": (35, -30)}
    pts = points(
        ground(rng),
        roof(rng, (0, 0), 6),
        *(crown(rng, at, cls=1) for at in spots.values()),  # unlabelled, as most projects are
    )
    tall = rr.tall_points(pts, BOX, K)
    assert tall[pts.cls == lidar.BUILDING].all() and not tall[pts.cls == lidar.GROUND].any()
    got = rr.tree_pins(pts.x, pts.y, tall, pts.cls == lidar.BUILDING, BOX, K)
    assert len(got) == 1
    e, n = (got[0][0] - CX) * K, (got[0][1] - CY) * K
    assert math.hypot(e - spots["clear"][0], n - spots["clear"][1]) <= rr.TREE_CELL_M
    # Nothing tall, or an area smaller than a cell: no spot.
    none = np.zeros(pts.x.size, dtype=bool)
    assert rr.tree_pins(pts.x, pts.y, none, none, BOX, K) == []
    small = (CX, CY, CX + 5 / K, CY + 5 / K)
    assert rr.tree_pins(pts.x, pts.y, tall, none, small, K) == []


def test_spots_are_kept_apart_and_capped() -> None:
    rng = np.random.default_rng(3)
    at = [(-22, -22), (-22, 22), (22, -22), (22, 22), (-14, -22)]
    pts = points(ground(rng), *(crown(rng, a, cls=1) for a in at))
    tall = rr.tall_points(pts, BOX, K)
    got = rr.tree_pins(pts.x, pts.y, tall, np.zeros(pts.x.size, dtype=bool), BOX, K)
    assert len(got) == rr.TREE_PINS
    metres = [((x - CX) * K, (y - CY) * K) for x, y in got]
    for i, a in enumerate(metres):
        for b in metres[i + 1 :]:
            assert math.hypot(a[0] - b[0], a[1] - b[1]) >= rr.TREE_APART_M


def test_the_made_up_footprint_is_a_square_of_the_stated_area_on_the_spot() -> None:
    from basis.domain import measure_drafts as md

    record = rr.made_up_footprint(CX, CY, K)
    ring = [(lon, lat) for lon, lat in record["outline"]]
    assert float(md._ring_m2(ring)) == pytest.approx(rr.TREE_FOOTPRINT_M2, rel=0.01)
    assert shell._footprint_ring(record) is not None  # the product takes it as a footprint


def test_a_read_goes_through_the_products_reader_with_the_limit_asked_for() -> None:
    rng = np.random.default_rng(4)
    settings = Settings(_env_file=None, env="test")
    rough = points(ground(rng), roof(rng, (0, 0), 1, lift=0.5))
    args = (rough, (LON, LAT), BOX_LONLAT, lidar.NO_SHIFT, footprint(), settings)
    today = rr.read(*args, None)
    assert today == {"code": E.GEO_SHELL_NO_BUILDING, "drafted": False} and rr.no_building(today)
    got = rr.read(*args, shell.ROUGH_PLANAR_STD_M, rereads=True)
    assert got["drafted"] and got["rough"] and got["classification"] == "own"
    assert got["size"]["agrees"] and got["shape"]["agrees"]
    assert len(got["wall_height"]["heights_m"]) == settings.geo_shell_height_reads
    both = rr.retries(*args)
    assert both["today"] == today and set(both["retry"]) == {f"{v:g}" for v in rr.LIMITS}
    # A house that is read today is not read again, and says how it was read.
    smooth = points(ground(rng), roof(rng, (0, 0), 6))
    plain = rr.retries(smooth, *args[1:])
    assert "retry" not in plain and plain["today"]["classification"] == "lidar"
    assert plain["today"]["rough"] is False and not rr.no_building(plain["today"])
    # With no footprint on record the product reads nothing again.
    alone = rr.read(rough, (LON, LAT), BOX_LONLAT, lidar.NO_SHIFT, None, settings, 0.15)
    assert alone == today


def drafted(
    size: bool | None = True, shape: bool | None = True, code: str | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {"code": code, "drafted": True, "roof_m2": 150.0, "eave_main_m": 3.0}
    if size is not None:
        out["size"] = {"ratio": 1.1 if size else 2.6, "agrees": size}
    if shape is not None:
        out["shape"] = {"agrees": shape, "aligned_iou": 0.8 if shape else 0.3}
    return out


REFUSED = {"code": E.GEO_SHELL_NO_BUILDING, "drafted": False}


def row(*by_limit: dict[str, Any]) -> dict[str, Any]:
    keys = [f"{v:g}" for v in rr.LIMITS]
    return {"today": REFUSED, "retry": dict(zip(keys, by_limit, strict=True))}


def test_the_house_table_counts_each_limit_and_the_records_that_differ() -> None:
    houses = {
        "h1": {"today": drafted(), "same_record": True},
        "h2": {"today": drafted(), "same_record": False},
        "h3": row(REFUSED, drafted(), drafted(shape=False)),
        "h4": row(drafted(size=False), drafted(size=None, shape=None), REFUSED),
    }
    s = rr.summarize_houses(houses)
    assert (s["houses"], s["drafted_today"], s["no_building_today"]) == (4, 2, ["h3", "h4"])
    assert s["same"] == {"checked": 2, "differ": ["h2"]}
    low, mid, high = (s["limits"][f"{v:g}"] for v in rr.LIMITS)
    assert tuple(low) == rr.COUNTS and len(rr.LIMIT_HEAD) == len(rr.COUNTS) + 1
    assert (low["read_again"], low["drafted"], low["size_refuses"]) == (2, 1, 1)
    assert (low["unmarked"], mid["unmarked"], high["unmarked"]) == (0, 1, 0)
    assert (mid["drafted"], mid["size_agrees"], mid["no_footprint"]) == (2, 1, 1)
    assert (high["drafted"], high["shape_flags"], high["shape_agrees"]) == (1, 1, 0)


def test_the_control_table_keeps_houses_and_tree_spots_apart() -> None:
    controls: dict[str, dict[str, Any]] = {
        "h1": {
            "labelled": {"roof_m2": 100.0},
            "house": row(REFUSED, drafted() | {"roof_m2": 90.0}, drafted() | {"roof_m2": 130.0}),
            "trees": [row(REFUSED, REFUSED, drafted()), {"today": drafted()}],
        },
        "h2": {"labelled": {"roof_m2": 200.0}, "house": {"today": drafted()}, "trees": []},
    }
    s = rr.summarize_controls(controls)
    assert (s["houses"], s["house_drafted_today"], s["house_no_building_today"]) == (2, 1, 1)
    assert s["house_roof_over_labelled"] == {"0.12": [], "0.15": [0.9], "0.2": [1.3]}
    assert (s["tree_spots"], s["tree_drafted_today"], s["tree_no_building_today"]) == (2, 1, 1)
    assert [s["tree_limits"][f"{v:g}"]["drafted"] for v in rr.LIMITS] == [0, 0, 1]


def test_a_roof_the_shell_refuses_is_found_and_not_a_draft() -> None:
    cut = drafted(code=E.GEO_LIDAR_FOOTPRINT_UNCERTAIN)
    assert not rr.is_draft(cut) and not rr.is_draft(REFUSED) and rr.is_draft(drafted())
    controls: dict[str, dict[str, Any]] = {
        "h1": {
            "labelled": {},
            "house": {"today": drafted()},
            "trees": [row(cut, cut, drafted(shape=False)), {"today": cut}, {"today": drafted()}],
        }
    }
    s = rr.summarize_controls(controls)
    assert (s["tree_drafted_today"], s["tree_refused_today"]) == (1, 1)
    assert s["tree_unmarked_today"] == 1 and s["tree_no_building_today"] == 1
    low, _, high = (s["tree_limits"][f"{v:g}"] for v in rr.LIMITS)
    assert (low["found"], low["refused"], low["drafted"], low["size_agrees"]) == (1, 1, 0, 0)
    assert (high["found"], high["refused"], high["drafted"], high["shape_flags"]) == (1, 0, 1, 1)
    houses = {"h1": {"today": cut}, "h2": {"today": drafted()}}
    assert rr.summarize_houses(houses)["refused_otherwise_today"] == ["h1"]
    assert rr._cell(cut).startswith("refused (")


def test_the_report_names_no_house_by_more_than_its_label_and_reads_as_tables() -> None:
    houses = {"h3": row(REFUSED, drafted(), drafted(size=False, shape=False))}
    houses["h3"]["retry"]["0.15"]["wall_height"] = {"heights_m": [3.0, 3.1], "steady": True}
    doc = {
        "houses": {"summary": rr.summarize_houses(houses), "rows": houses},
        "controls": {"summary": rr.summarize_controls({}), "rows": {}},
    }
    text = rr.markdown(doc)
    assert "| h3 | refused (018) | 150 m2, eave 3.0, x1.1 of the footprint, shape agrees |" in text
    assert "x2.6 of the footprint (refused), shape differs (0.3)" in text
    assert "| h3 | 0.15 | 3.0 | 2 of 2 | 3.00 to 3.10 | yes |" in text and "Tree spots: 0" in text
    assert rr.markdown({}).startswith("# A second read")  # a report of nothing still renders
