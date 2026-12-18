"""evals.combine_sources (EVAL_REPORT 171): the laser setup passes the product's settings, the
overhead outline is the instance under the pin with the mask placed top-left, the street
height uses no lidar and never the road, the rules of the combined setup, the paired
bootstrap, and the footprint check on the 199 houses' readings. Scripted inputs, no network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.config import Settings
from basis.vision.localize import Box, Instance, Rle
from evals import combine_sources as cs


def _inst(mask: np.ndarray, score: float) -> dict[str, Any]:
    return Instance(
        label="roof",
        phrase="roof",
        score=score,
        box=Box(x1=0.0, y1=0.0, x2=1.0, y2=1.0),
        mask=Rle.encode(mask),
        area=float(mask.mean()),
    ).model_dump(mode="json")


def _picture(tmp: Path, groups: dict[str, list[dict[str, Any]]], size: int = 400) -> Path:
    """A stored answer on a 400 px picture at 0.1 m a pixel, the pin at its centre."""
    tmp.mkdir(parents=True, exist_ok=True)
    asks = [{"id": f"phrase:{p}", "name": p, "prompt": {}} for p in groups]
    (tmp / "sam.json").write_text(
        json.dumps({"asks": asks, "instances": list(groups.values())}), encoding="utf-8"
    )
    frame = {"sx": 0.1, "ox": -size * 0.05, "sy": -0.1, "oy": size * 0.05}
    (tmp / "view.json").write_text(
        json.dumps({"frame_prepared": frame, "width": size, "height": size}), encoding="utf-8"
    )
    return tmp


def test_the_laser_setup_passes_the_products_default_settings() -> None:
    f = Settings.model_fields
    # The section was measured on the grid outline; the product draws squared since 194.
    assert f["geo_lidar_outline"].default == "squared"
    assert cs.PRODUCT_HOW == {
        "outline": "grid",
        "pieces": f["geo_shell_pieces"].default,
        "old_classes": f["geo_shell_old_classes"].default,
        "wall_planes": f["geo_shell_wall_planes"].default,
    }
    assert cs.PRODUCT_KEEP == f["geo_shell_keep"].default
    assert cs.PRODUCT_HEIGHT_READS == f["geo_shell_height_reads"].default
    assert cs.PRODUCT_CUT_ROOF == f["measure_drafts_cut_roof"].default
    assert cs.PRODUCT_SIZE_CHECK == f["measure_drafts_size_check"].default
    assert cs.PRODUCT_WALL_HEIGHT == f["measure_drafts_wall_height"].default
    assert f["geo_lidar_datum"].default == "nad83"
    assert cs.product_how(38.85, -77.3)["shift_m"] != (0.0, 0.0)


def test_the_overhead_outline_is_the_instance_under_the_pin(tmp_path: Path) -> None:
    house = np.zeros((400, 400), dtype=bool)
    house[150:250, 160:260] = True  # 10 x 10 m round the pin
    neighbour = np.zeros((400, 400), dtype=bool)
    neighbour[10:90, 10:90] = True
    folder = _picture(tmp_path, {"roof": [_inst(neighbour, 0.99), _inst(house, 0.6)]})
    got = cs.overhead_outline(folder, (0.0, 0.0))
    assert got.index == 1 and got.returned == 2 and not got.why
    area = abs(cs.ol.signed_area(got.ring))
    assert area == pytest.approx(100.0, rel=0.02)
    # Of two instances covering the pin, the higher score.
    bigger = np.zeros((400, 400), dtype=bool)
    bigger[140:260, 150:270] = True
    folder2 = _picture(tmp_path / "two", {"roof": [_inst(house, 0.6), _inst(bigger, 0.7)]})
    assert cs.overhead_outline(folder2, (0.0, 0.0)).index == 1


def test_a_mask_smaller_than_the_picture_is_placed_top_left_not_resized(tmp_path: Path) -> None:
    # A 200 x 200 mask on the 400 px picture: it covers the picture's top-left quarter only.
    small = np.zeros((200, 200), dtype=bool)
    small[150:200, 150:200] = True  # pixels 150-200 of the picture, west and north of the pin
    folder = _picture(tmp_path, {"roof": [_inst(small, 0.9)]})
    got = cs.overhead_outline(folder, (0.0, 0.0))  # the pin is at pixel (200, 200)
    assert got.ring == [] and got.why == "no instance under the pin"
    inside = cs.overhead_outline(folder, (-2.0, 2.0))  # pixel (180, 180)
    assert inside.index == 0
    xs = [p[0] for p in inside.ring]
    assert max(xs) == pytest.approx(0.0, abs=1e-9)  # the mask's right edge at pixel 200


def test_no_answer_where_nothing_was_asked_or_the_roof_is_too_small(tmp_path: Path) -> None:
    tiny = np.zeros((400, 400), dtype=bool)
    tiny[198:202, 198:202] = True
    folder = _picture(tmp_path, {"roof": [_inst(tiny, 0.9)]})
    assert "under" in cs.overhead_outline(folder, (0.0, 0.0)).why
    assert cs.overhead_outline(folder, (0.0, 0.0), "house").why == "no phrase:house asked"


def test_the_street_height_uses_no_lidar_and_never_the_road() -> None:
    both = {"methods": {"depth / depth foot": 3.9, "depth / foot": 4.2, "roof / lidar": 4.1}}
    assert cs.street_height(both) == (3.9, "depth / depth foot")
    foot = {"methods": {"depth / foot": 4.2, "roof / lidar": 4.1, "depth / road": 4.5}}
    assert cs.street_height(foot) == (4.2, "depth / foot")
    road_only = {"methods": {"depth / road": 4.5, "footprint / road": 4.6, "roof / lidar": 4.1}}
    assert cs.street_height(road_only) is None
    assert cs.street_height({"refused": "not labelled"}) is None


SQ = [(0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0)]


def _moved(ring: list[tuple[float, float]], de: float) -> list[tuple[float, float]]:
    return [(x + de, y) for x, y in ring]


def test_the_referee_rule() -> None:
    near = _moved(SQ, 1.0)  # IoU 0.82 with SQ: the two agree
    assert cs.referee(SQ, near, None) == (SQ, "agree")
    assert cs.referee(SQ, [], SQ)[1] == "no overhead outline"
    far = _moved(SQ, 8.0)  # IoU 0.11: they disagree
    assert cs.referee(SQ, far, None)[1].startswith("disagree, no footprint")
    ring, why = cs.referee(SQ, far, _moved(SQ, 7.0))
    assert ring == far and "overhead" in why
    ring, why = cs.referee(SQ, far, _moved(SQ, 1.0))
    assert ring == SQ and "laser" in why


def test_the_paired_bootstrap() -> None:
    a = [10.0, 12.0, 8.0, 15.0]
    b = [9.0, 11.0, 8.0, 16.0]
    got = cs.paired_bootstrap(a, b, n=2000, seed=1)
    assert got["mean"] == pytest.approx(-0.25)
    assert got["low"] <= got["mean"] <= got["high"]
    assert (got["lower_in"], got["higher_in"], got["equal_in"]) == (2, 1, 1)
    assert cs.paired_bootstrap(a, b, n=2000, seed=1) == got
    assert cs.paired_bootstrap([], []) == {"n": 0}


def test_spread_and_scaling() -> None:
    s = cs.spread([-4.0, 2.0, 1.0])
    assert s["n"] == 3 and s["worst"] == -4.0
    assert s["mean_abs"] == pytest.approx(7 / 3) and s["median_abs"] == 2.0
    assert cs.spread([]) == {"n": 0}
    assert cs.scaled_about([(2.0, 0.0)], 0.5, (1.0, 0.0)) == [(1.5, 0.0)]
    assert cs.pct(110.0, 100.0) == pytest.approx(10.0)
    assert cs.pct(None, 100.0) is None


def test_the_footprint_check_on_the_coverage_readings(tmp_path: Path) -> None:
    houses = {
        "h1": {"labels": ["roof"], "overlap": 0.15, "size_ratio": 1.2},  # wrong, flagged
        "h2": {"labels": ["roof"], "overlap": 0.7, "size_ratio": 1.0},  # wrong, not flagged
        "h3": {"labels": ["roof"], "overlap": 0.25, "size_ratio": 0.9},  # a fit, flagged at 0.3
        "h4": {"labels": ["siding"], "overlap": 0.1},  # no roof drafted: not counted
        "h5": {"labels": [], "outcome": "no_lidar"},
    }
    (tmp_path / "run1").mkdir()
    (tmp_path / "run1" / "gathers.json").write_text(json.dumps({"houses": houses}))
    (tmp_path / "readings_summary.json").write_text(
        json.dumps(
            {
                "wrong_by_the_readers": ["h1"],
                "author": {"h1": "wrong: x", "h2": "wrong: y", "h3": "unclear: z"},
            }
        )
    )
    got = cs.coverage(tmp_path)
    assert got["drafted_roofs"] == 3 and got["no_lidar"] == ["h5"]
    by = {f["floor"]: f for f in got["floors"]}
    assert by[0.2]["wrong_by_readers_flagged"] == ["h1"] and by[0.2]["others_flagged"] == 0
    assert by[0.3]["wrong_by_author_flagged"] == ["h1"] and by[0.3]["others_flagged"] == 1
    assert by[0.3]["others"] == 1


def test_a_draft_made_wrong_each_way() -> None:
    house = [(0.0, 0.0), (12.0, 0.0), (12.0, 8.0), (0.0, 8.0)]
    area = 96.0
    strip = cs.broken(house, cs.BREAKS[0])
    assert abs(cs.ol.signed_area(strip)) == pytest.approx(area + cs.STRIP_M * 8.0, rel=0.03)
    assert min(x for x, _ in strip) == pytest.approx(-cs.STRIP_M, abs=0.11)
    third = cs.broken(house, cs.BREAKS[1])  # the long axis is east-west: the east third goes
    assert abs(cs.ol.signed_area(third)) == pytest.approx(area * 2 / 3, rel=0.03)
    assert max(x for x, _ in third) == pytest.approx(8.0, abs=0.11)
    tall = [(0.0, 0.0), (8.0, 0.0), (8.0, 12.0), (0.0, 12.0)]  # long axis north-south
    assert max(y for _, y in cs.broken(tall, cs.BREAKS[1])) == pytest.approx(8.0, abs=0.11)
    moved = cs.broken(house, cs.BREAKS[2])
    assert cs.ring_iou(moved, house) == 0.0
    assert min(x for x, _ in moved) == pytest.approx(15.0)
    with pytest.raises(ValueError):
        cs.broken(house, "something else")


def test_the_size_rule_is_the_products() -> None:
    assert not cs.size_refuses([(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)], 100.0)
    assert cs.size_refuses([(0.0, 0.0), (4.0, 0.0), (4.0, 10.0), (0.0, 10.0)], 100.0)  # 0.4
    assert not cs.size_refuses([(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)], 100.0)
    assert cs.size_refuses([(0.0, 0.0), (21.0, 0.0), (21.0, 10.0), (0.0, 10.0)], 100.0)
    assert cs.SIZE_RANGE == tuple(float(v) for v in cs.md.SIZE_AGREES)


def test_a_ruler_reading_put_on_the_roofs_plane() -> None:
    rows = cs.ruler_scores(
        [{"length": "20.00 m", "range": 80}], 19.0, {"street_eave": 4.0, "laser_eave": None}
    )
    (r,) = rows
    assert r["read_pct"] == pytest.approx(100 / 19)
    assert r["on_street_eave_m"] == pytest.approx(20.0 * 76 / 80)
    assert "on_laser_eave_m" not in r


def test_the_pictures_words_come_from_the_numbers() -> None:
    """The chart's note on the Google side's wall heights is counted from the per-house errors,
    not written by hand; a sheet is the size its panels need."""
    from evals import combine_sources_draw as draw

    res = {
        "habs_table": [
            {
                "quantity": "eave_height_ft",
                "setup": "earth",
                "per_house_pct": {"a": -3.7, "b": 4.9, "c": -36.5, "d": None},
            }
        ]
    }
    assert draw.height_note(res) == "2 of 3 within 5 %; off: c -36 %"
    res["habs_table"][0]["per_house_pct"] = {"a": 1.0}
    assert draw.height_note(res) == "1 of 1 within 5 %"
    from PIL import Image

    panel = Image.new("RGB", (10, 10), "white")
    steps = [draw.Step("t", ["a", "b"], panel) for _ in range(5)]
    img = draw.sheet("title", "subtitle", steps)
    assert img.size == (
        3 * draw.PANEL + 4 * draw.GAP,
        draw.TITLE + 2 * (draw.PANEL + draw.CAPTION) + 3 * draw.GAP,
    )
