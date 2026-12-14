"""evals.outline_sam: the free parts of the SAM 3 roof-outline runner, on scripted masks and no
network: the pixel-to-ground frames, the prompts, the pick rules, mask to ring, the shift
search and the mask combinations, the leave-one-out shift, the height correction, the HABS
quantities, and the budget and per-call stops."""

from __future__ import annotations

import io
import json
import math
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from basis.geo.geometry import lonlat_to_pixel, pixel_to_lonlat, to_mercator
from basis.llm.call import CallContext
from basis.llm.provider import Budget, BudgetExceededError
from basis.llm.recorder import MemoryRecorder
from basis.vision.localize import Box, Instance, LocalizeCall, Point, Rle, VisualPrompt
from basis.vision.schemas import ComponentLabel
from evals import outline_eval as oe
from evals import outline_sam as os_
from evals import record
from evals.site_register import Registration

LON, LAT = -77.3, 38.85
SQ = [(0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0)]


def _bbox(half_m: float = 40.0) -> tuple[float, float, float, float]:
    from basis.geo.geometry import to_mercator

    cx, cy = to_mercator(LON, LAT)
    h = half_m / math.cos(math.radians(LAT))
    return (cx - h, cy - h, cx + h, cy + h)


# ------------------------------------------------------------------ frames


def test_mercator_frame_agrees_with_the_shell_mapping() -> None:
    bbox = _bbox()
    frame = os_.mercator_frame(bbox, 800, 800, LON, LAT)
    k = math.cos(math.radians(LAT))
    cx, cy = to_mercator(LON, LAT)
    for x, y in [(0.0, 0.0), (400.0, 400.0), (123.4, 700.2)]:
        lon, lat = pixel_to_lonlat(bbox, 800, 800, x, y)
        mx, my = to_mercator(lon, lat)
        got = frame.to_local(x, y)
        assert got[0] == pytest.approx((mx - cx) * k, abs=1e-6)
        assert got[1] == pytest.approx((my - cy) * k, abs=1e-6)
        assert frame.to_px(*got) == pytest.approx((x, y))
    # 80 m over 800 px: 0.1 m a pixel, the centre on the pin.
    assert frame.pixel_m == pytest.approx(0.1, rel=1e-9)
    assert frame.to_local(400, 400) == pytest.approx((0.0, 0.0), abs=1e-9)


def test_local_to_lonlat_inverts_local_ring() -> None:
    lon, lat = os_.local_to_lonlat(12.5, -7.25, LON, LAT)
    ring = oe.local_ring([(lon, lat), (lon + 1e-5, lat), (lon, lat + 1e-5)], LON, LAT)
    assert (12.5, -7.25) in [pytest.approx(p, abs=1e-6) for p in ring]


def test_google_frame_inverts_the_registration() -> None:
    bbox = _bbox()
    county = os_.mercator_frame(bbox, 977, 977, LON, LAT)
    reg = Registration(k=1.02, score=0.2, f=1.13, x0=-41.0, y0=-17.5, scores=())
    template = (127, 140)
    left, top = 210, 15
    frame = os_.google_frame(county, reg.f, reg.x0, reg.y0, template, left, top)
    for cx, cy in [(300.0, 410.0), (500.5, 620.25)]:
        gx, gy = reg.county_to_google(cx - template[0], cy - template[1])
        assert frame.to_local(gx - left, gy - top) == pytest.approx(county.to_local(cx, cy))


def test_capture_frame_puts_the_centre_on_the_capture_point() -> None:
    view = {"lat": LAT + 1e-4, "lon": LON, "width": 1440, "height": 900, "pixel_size_m": 0.08}
    frame = os_.capture_frame(view, 270, 0, LON, LAT)
    e, n = frame.to_local(720 - 270, 450)
    assert e == pytest.approx(0.0, abs=1e-6)
    assert n == pytest.approx(1e-4 * 111_000, rel=0.01)  # 0.0001 degree north is about 11 m
    assert frame.to_local(721 - 270, 450)[0] - e == pytest.approx(0.08)


# ------------------------------------------------------------------ prompts and picks


def _frame() -> os_.Frame:
    # 0.1 m a pixel, the pin at pixel (500, 500).
    return os_.Frame(sx=0.1, ox=-50.0, sy=-0.1, oy=50.0)


def test_build_asks_with_lidar() -> None:
    asks = os_.build_asks(SQ, _frame(), 1000, 1000, {"parcel": (5.0, 4.0)})
    ids = [a.id for a in asks]
    assert ids == [
        "phrase:roof",
        "phrase:house",
        "phrase:building",
        "phrase:rooftop",
        "box+1m",
        "box+3m",
        "point:lidar",
        "roof+box+1m",
        "roof+box+3m",
        "point:parcel",
    ]
    by = {a.id: a for a in asks}
    box = by["box+1m"].prompt.boxes[0]
    # The square spans east 0..10, north 0..8: pixels x 500..600, y 420..500; plus 10 px.
    assert (box.x1, box.y1, box.x2, box.y2) == pytest.approx((0.49, 0.41, 0.61, 0.51))
    box3 = by["roof+box+3m"].prompt.boxes[0]
    assert (box3.x1, box3.x2) == pytest.approx((0.47, 0.63))
    assert by["roof+box+3m"].prompt.text == "roof"
    point = by["point:lidar"].prompt.points[0]
    assert (point.x, point.y) == pytest.approx((0.55, 0.46))  # the centroid (5, 4)
    assert by["phrase:roof"].prompt.boxes == () and not by["phrase:roof"].lidar
    assert by["box+1m"].lidar and not by["point:parcel"].lidar


def test_build_asks_without_lidar_and_off_the_picture() -> None:
    asks = os_.build_asks(None, _frame(), 1000, 1000, {"address": (900.0, 0.0)})
    assert [a.id for a in asks] == [
        "phrase:roof",
        "phrase:house",
        "phrase:building",
        "phrase:rooftop",
    ]
    assert not os_.inside_picture([(0, 0), (60, 0), (60, 5)], _frame(), 1000, 1000)
    assert os_.inside_picture(SQ, _frame(), 1000, 1000)


def test_inner_point_of_an_l_whose_centroid_is_outside() -> None:
    ring = [(0.0, 0.0), (10.0, 0.0), (10.0, 1.0), (1.0, 1.0), (1.0, 10.0), (0.0, 10.0)]
    c = oe.centroid(ring)
    assert not oe.points_in(np.asarray([c]), np.asarray(ring))[0]
    e, n = os_.inner_point(ring)
    assert oe.points_in(np.asarray([(e, n)]), np.asarray(ring))[0]


def _inst(x1: int, y1: int, x2: int, y2: int, score: float = 0.9, size: int = 100) -> Instance:
    m = np.zeros((size, size), dtype=bool)
    m[y1:y2, x1:x2] = True
    return Instance(
        label=ComponentLabel.ROOF,
        phrase="roof",
        score=score,
        box=Box.from_pixels(x1, y1, x2, y2, size, size),
        mask=Rle.encode(m),
        area=float(m.mean()),
    )


def _ask(prompt: VisualPrompt) -> dict[str, Any]:
    return {"id": "x", "prompt": prompt.model_dump(mode="json")}


def test_pick_rules() -> None:
    house = _inst(40, 40, 60, 60, score=0.8)
    neighbour = _inst(5, 5, 25, 25, score=0.95)
    big = Box.from_pixels(30, 30, 70, 70, 100, 100)  # box IoU with the house 0.25
    tight = Box.from_pixels(39, 39, 61, 61, 100, 100)
    at = Point(x=0.5, y=0.5)
    label = ComponentLabel.ROOF
    # A tight box: production's box match.
    k, rule = os_.pick(_ask(VisualPrompt(label=label, boxes=(tight,))), [neighbour, house], at)
    assert (k, rule) == (1, "box IoU")
    # A loose box: no box match, the instance under the pick point.
    k, rule = os_.pick(_ask(VisualPrompt(label=label, boxes=(big,))), [neighbour, house], at)
    assert (k, rule) == (1, "under the pick point")
    k, rule = os_.pick(_ask(VisualPrompt(label=label, boxes=(big,))), [neighbour, house], None)
    assert k is None
    # A phrase: the instance under the pick point, not the highest score.
    k, _ = os_.pick(_ask(VisualPrompt(label=label, text="roof")), [neighbour, house], at)
    assert k == 1
    # A point: the instance under it; none under it -> no answer (no fallback).
    off = Point(x=0.9, y=0.9)
    k, rule = os_.pick(_ask(VisualPrompt(label=label, points=(off,))), [neighbour, house], at)
    assert k is None and rule == "none under the point"
    assert os_.pick(_ask(VisualPrompt(label=label, text="roof")), [], at) == (None, "none returned")


def _sam_doc(instances: list[Instance], asks: list[os_.Ask], pick: Point | None) -> dict[str, Any]:
    return {
        "asks": [
            {
                "id": a.id,
                "mode": a.mode,
                "lidar": a.lidar,
                "name": a.name,
                "prompt": a.prompt.model_dump(mode="json"),
            }
            for a in asks
        ],
        "pick_point": pick.model_dump() if pick else None,
        "instances": [[i.model_dump(mode="json") for i in instances] for _ in asks],
        "call": {"prompts": [], "predict_seconds": 1.0, "cost_usd": 0.001, "status": "succeeded"},
        "seconds": 2.0,
    }


def test_answers_turn_the_mask_into_a_ring_in_metres() -> None:
    # 100 px picture at 0.5 m a pixel: a 20 x 16 px roof is 10 x 8 m; a 4 x 4 px shed is 4 m2.
    frame = os_.Frame(sx=0.5, ox=-25.0, sy=-0.5, oy=25.0)
    view = {"frame_prepared": {"sx": 0.5, "ox": -25.0, "sy": -0.5, "oy": 25.0}}
    asks = [
        os_.Ask(
            "phrase:roof",
            "phrase",
            False,
            VisualPrompt(label=ComponentLabel.ROOF, text="roof"),
            "roof",
        ),
        os_.Ask(
            "point:shed",
            "point",
            False,
            VisualPrompt(label=ComponentLabel.ROOF, points=(Point(x=0.12, y=0.12),)),
            "shed",
        ),
    ]
    roof = _inst(50, 34, 70, 50)
    shed = _inst(10, 10, 14, 14)
    got = os_.answers(_sam_doc([roof, shed], asks, Point(x=0.6, y=0.42)), view)
    assert got[0].index == 0 and got[0].ring
    assert abs(oe.ol.signed_area(got[0].ring)) == pytest.approx(80.0)
    assert oe.centroid(got[0].ring) == pytest.approx(frame.to_local(60, 42))
    assert got[1].index is None and not got[1].ring and "under 20 m2" in got[1].rule


# ------------------------------------------------------------------ shifts and combinations


def test_best_shift_recovers_a_known_translation() -> None:
    moved = oe.shifted(SQ, 1.3, -0.7)
    de, dn, iou = os_.ring_shift(SQ, moved)
    assert (de, dn) == pytest.approx((-1.3, 0.7), abs=1e-9)
    assert iou == pytest.approx(1.0)
    # Out of reach: the best within reach, not the true one.
    far = oe.shifted(SQ, 30.0, 0.0)
    de, _, iou = os_.ring_shift(SQ, far)
    assert iou == 0.0 or abs(de) <= os_.REACH_M


def test_best_shift_is_zero_when_aligned_and_empty_masks() -> None:
    assert os_.ring_shift(SQ, SQ)[:2] == (0.0, 0.0)
    z = np.zeros((10, 10), dtype=bool)
    assert os_.best_shift(z, z, 0.1) == (0.0, 0.0, 0.0)


def _house(**kw: Any) -> os_.House:
    base: dict[str, Any] = {
        "set": "fairfax",
        "id": "h1",
        "lon": LON,
        "lat": LAT,
        "today": SQ,
        "alpha": SQ,
        "cells": SQ,
        "eave_m": 3.0,
        "eave_main_m": 3.2,
        "truth": SQ,
    }
    base.update(kw)
    return os_.House(**base)


def test_candidates_for_combinations() -> None:
    sam_ring = oe.shifted(SQ, 0.0, 1.0)  # SAM 3 sits 1 m north of the lidar
    ans = os_.Answer(
        {"id": "box+1m", "name": "lidar box +1 m"}, 0, "box IoU", 1, sam_ring, sam_ring
    )
    rings, info = os_.candidates_for(_house(), [ans])
    area = lambda r: abs(oe.ol.signed_area(r))  # noqa: E731
    assert rings["box+1m"] == sam_ring
    assert info["box+1m"]["today_shift"][:2] == pytest.approx([0.0, 1.0])
    assert oe.centroid(rings["box+1m@today"]) == pytest.approx(oe.centroid(sam_ring))
    assert area(rings["box+1m&cells"]) == pytest.approx(70.0, abs=0.5)
    assert area(rings["box+1m|cells"]) == pytest.approx(90.0, abs=0.5)
    assert area(rings["box+1m&cells@"]) == pytest.approx(80.0, abs=0.5)
    assert rings["box+1m/else-today"] == sam_ring
    assert len(rings["box+1m+sq"]) == 4
    # No answer: the SAM 3 candidates are missing and the fallback is today's lidar.
    miss = os_.Answer({"id": "point:lidar", "name": "p"}, None, "none", 0, [], [])
    rings, _ = os_.candidates_for(_house(), [miss])
    assert rings["point:lidar"] is None and rings["point:lidar/else-today"] == SQ


def test_loo_shifts_leave_the_house_out() -> None:
    per = {"a": (1.0, 0.0), "b": (2.0, 1.0), "c": (9.0, 5.0)}
    got = os_.loo_shifts(per)
    assert got["a"] == (5.5, 3.0)
    assert got["c"] == (1.5, 0.5)
    assert os_.loo_shifts({"only": (1.0, 1.0)}) == {}


def test_candidate_names_are_plain() -> None:
    names = {"box+1m": "lidar box +1 m"}
    assert os_.candidate_name("box+1m", names) == "SAM 3, lidar box +1 m"
    assert os_.candidate_name("box+1m&cells@", names).startswith("SAM 3 (lidar box +1 m) AND")
    assert (
        os_.candidate_name("box+1m/else-today", names)
        == "SAM 3 (lidar box +1 m), else today's lidar"
    )


# ------------------------------------------------------------------ height correction, HABS


def test_height_factor() -> None:
    # No gap and no height: no correction.
    assert os_.height_factor(165.0, 300.0, 300.0, 0.0) == 1.0
    # A roof at the address's plane: no correction either.
    assert os_.height_factor(165.0, 304.0, 300.0, 4.0) == pytest.approx(1.0)
    # The ground (h = 0) with the address 3.57 m above the terrain reads short by 2.2 %.
    assert 1 / os_.height_factor(165.33, 313.98, 310.41, 0.0) == pytest.approx(1 - 0.0211, abs=1e-3)
    # mo1222's eave (4.09 m): a little long.
    assert os_.height_factor(165.33, 313.98, 310.41, 4.09) == pytest.approx(0.9969, abs=1e-4)


def test_height_factor_matches_a_pinhole_camera() -> None:
    # A camera D above the terrain sees a roof edge of true length L at height h as
    # L * f / (D - h) on the sensor; the recorded pixel is p = range / f on the address plane.
    d_cam, h, true_len, rng = 170.0, 5.0, 12.0, 165.0
    f = 1000.0
    pixels = true_len * f / (d_cam - h)
    recorded = rng / f
    alt_minus_terrain = d_cam - rng
    got = pixels * recorded * os_.height_factor(rng, 100.0 + alt_minus_terrain, 100.0, h)
    assert got == pytest.approx(true_len)


def test_quantities_of_a_rectangle() -> None:
    q = os_.quantities(SQ)
    assert q["roof_plan_sf"] == pytest.approx(80.0 * os_.SQM_TO_SF)
    assert q["roof_perimeter_ft"] == pytest.approx(36.0 * os_.M_TO_FT)
    d = oe.shell.OVERHANG_PRIOR_M
    assert q["long_side_ft"] == pytest.approx((10 - 2 * d) * os_.M_TO_FT)
    assert q["perimeter_ft"] == pytest.approx((36 - 8 * d) * os_.M_TO_FT)
    half = os_.quantities(SQ, 0.5)
    assert half["roof_plan_sf"] == pytest.approx(20.0 * os_.SQM_TO_SF)


def test_terrain_reads_the_median_of_the_shots(tmp_path: Path) -> None:
    rows = [
        {"job": "a", "elevation": "Min: 1 m, Median: 110.5 m, Max: 112 m"},
        {"job": "a", "elevation": "Min: 1 m, Median: 111.5 m, Max: 112 m"},
        {"job": "b", "elevation": None},
    ]
    p = tmp_path / "e2.json"
    p.write_text(json.dumps(rows))
    assert os_.terrain_m(p) == {"a": 111.0}
    assert os_.terrain_m(tmp_path / "missing.json") == {}


# ------------------------------------------------------------------ the paid loop's stops


def _png(size: int = 200) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (size, size), (120, 120, 120)).save(buf, format="PNG")
    return buf.getvalue()


class _Closable:
    async def aclose(self) -> None:
        return None


class _Scripted:
    """Returns the same scripted instance for every prompt at a fixed cost; reserves against
    the budget first, as the real localizer does."""

    def __init__(self, cost: float, budget: Budget) -> None:
        self.cost = cost
        self.budget = budget
        self.calls = 0
        self.client = _Closable()

    async def run_prompts(
        self, image: Any, prompts: Any, *, threshold: float = 0.5
    ) -> tuple[list[list[Instance]], LocalizeCall]:
        self.budget.reserve(self.cost)
        self.calls += 1
        self.budget.charge(self.cost)
        call = LocalizeCall(prompts=(), predict_seconds=1.0, cost_usd=self.cost, status="succeeded")
        return [[_inst(48, 68, 152, 152, size=image.width)] for _ in prompts], call


def _jobs(n: int) -> list[os_.Job]:
    frame = os_.Frame(sx=0.1, ox=-5.0, sy=-0.1, oy=15.0)  # the square at x 50-150, y 70-150
    return [
        os_.Job(_house(id=f"h{k}"), "county", _png(), 200, 200, frame, "test", {}) for k in range(n)
    ]


async def _send(tmp_path: Path, cost: float, budget_usd: float, max_call: float) -> Any:
    budget = Budget(remaining_usd=budget_usd)
    loc = _Scripted(cost, budget)
    rec = record.EvalRun.begin(tmp_path / "run", harness="test", log=False, tree=tmp_path / "tree")
    ctx = CallContext(
        study_id=uuid.uuid4(), run_id=None, activity="t", budget=budget, recorder=MemoryRecorder()
    )
    calls, stopped = await os_.send_jobs(
        _jobs(4), loc, tmp_path / "out", ctx, rec, version="v", max_call_usd=max_call
    )
    rec.finish({})
    return loc, calls, stopped


async def test_send_jobs_writes_the_raw_output_and_ledgers_each_call(tmp_path: Path) -> None:
    loc, calls, stopped = await _send(tmp_path, 0.001, 1.0, 0.01)
    assert (calls, stopped, loc.calls) == (4, None, 4)
    sam = json.loads((tmp_path / "out/fairfax/h0/county/sam.json").read_text())
    assert [a["id"] for a in sam["asks"]][:4] == [
        "phrase:roof",
        "phrase:house",
        "phrase:building",
        "phrase:rooftop",
    ]
    view = json.loads((tmp_path / "out/fairfax/h0/county/view.json").read_text())
    got = os_.answers(sam, view)
    assert got[0].ring  # the scripted roof under the lidar point (pixel 100, 110)
    # A second pass skips what is answered: no call.
    loc2, calls2, _ = await _send(tmp_path, 0.001, 1.0, 0.01)
    assert (calls2, loc2.calls) == (0, 0)


async def test_send_jobs_stops_at_the_budget(tmp_path: Path) -> None:
    loc, calls, stopped = await _send(tmp_path, 0.004, 0.01, 1.0)
    assert loc.calls == 2 and calls == 2
    assert stopped is not None and stopped.startswith("budget")


async def test_send_jobs_stops_after_a_dear_call(tmp_path: Path) -> None:
    loc, calls, stopped = await _send(tmp_path, 0.05, 1.0, 0.01)
    assert loc.calls == 1 and calls == 1
    assert stopped is not None and stopped.startswith("call too dear")


def test_budget_error_is_the_providers() -> None:
    with pytest.raises(BudgetExceededError):
        Budget(remaining_usd=0.001).reserve(0.01)


def test_mercator_frame_round_trips_through_lonlat_to_pixel() -> None:
    bbox = _bbox()
    frame = os_.mercator_frame(bbox, 500, 500, LON, LAT)
    e, n = 7.0, -3.0
    lon, lat = os_.local_to_lonlat(e, n, LON, LAT)
    assert lonlat_to_pixel(bbox, 500, 500, lon, lat) == pytest.approx(frame.to_px(e, n))


class _Down(_Scripted):
    """Every call fails as an outage does."""

    async def run_prompts(
        self, image: Any, prompts: Any, *, threshold: float = 0.5
    ) -> tuple[list[list[Instance]], LocalizeCall]:
        from basis.vision.localize import LocalizerError

        self.calls += 1
        raise LocalizerError("timed out (after 6 attempts)")


async def test_send_jobs_stops_after_the_allowed_failures(tmp_path: Path) -> None:
    budget = Budget(remaining_usd=1.0)
    loc = _Down(0.001, budget)
    rec = record.EvalRun.begin(tmp_path / "run", harness="test", log=False, tree=tmp_path / "tree")
    ctx = CallContext(
        study_id=uuid.uuid4(), run_id=None, activity="t", budget=budget, recorder=MemoryRecorder()
    )
    calls, stopped = await os_.send_jobs(
        _jobs(4), loc, tmp_path / "out", ctx, rec, version="v", max_failures=2
    )
    rec.finish({})
    assert (calls, loc.calls) == (0, 2)
    assert stopped is not None and stopped.startswith("2 jobs failed")
    assert not (tmp_path / "out/fairfax/h0/county/sam.json").exists()


def test_a_lidar_outline_off_the_picture_gives_no_lidar_prompt() -> None:
    off = [(60.0, 0.0), (70.0, 0.0), (70.0, 8.0), (60.0, 8.0)]  # east of a 100 m picture
    asks = os_.build_asks(off, _frame(), 1000, 1000, {"address": (0.0, 0.0)})
    assert [a.id for a in asks] == [
        "phrase:roof",
        "phrase:house",
        "phrase:building",
        "phrase:rooftop",
        "point:address",
    ]
