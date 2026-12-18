"""SAM 3 as the overhead check's segmenter (EVAL_REPORT 188; :func:`basis.geo.overhead.
outline_at_sam3`, ``MEASURE_DRAFTS_OVERHEAD_SEGMENTER``).

With scripted SAM 3 answers (instances whose masks are drawn by hand on the picture as sent):

* **the instance at the pin** is the roof: a neighbour's roof that touches it is its own
  instance and stays out (the class mask of section 175 takes it in); a pin just off the roof
  takes the nearest instance within 3 m and none farther; of two instances holding the pin the
  higher score; holes filled; masks at a smaller size than the cut are placed by the cut's own
  scale;
* **every call is on the ledger**, the failed one too; a call that fails, a budget that refuses
  it, or no roof at the pin is no outline with the reason, and the check then leaves the draft
  unflagged and says why;
* **the record** carries the segmenter's name, the call's cost and seconds, and the product's
  measures read on it flag a neighbour's strip.
"""

from __future__ import annotations

import io
import math
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import overhead as ov
from basis.geo.gather import GatherConfig
from basis.geo.geometry import to_mercator
from basis.llm.provider import BudgetExceededError
from basis.llm.recorder import MemoryRecorder
from basis.vision.localize import Box, Instance, LocalizeCall, LocalizerBadResponse, Rle
from basis.vision.schemas import ComponentLabel

from .test_gather import servers, setup
from .test_structures_and_size_check import lidar_stubs

PIN = (-93.6, 41.6)


def picture(pixel_m: float = 0.1, side_px: int = 1000) -> ov.View:
    img = Image.new("RGB", (side_px, side_px), (120, 120, 120))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    k = math.cos(math.radians(PIN[1]))
    cx, cy = to_mercator(*PIN)
    half = side_px * pixel_m / 2 / k
    return ov.View(buf.getvalue(), cx - half, cy - half, cx + half, cy + half, "current-test")


def rect(c0: int, c1: int, r0: int, r1: int) -> Any:
    return lambda c, r: (c >= c0) & (c < c1) & (r >= r0) & (r < r1)


def ground(ring: list[list[float]]) -> list[tuple[float, float]]:
    k = math.cos(math.radians(PIN[1]))
    cx, cy = to_mercator(*PIN)
    out = []
    for lon, lat in ring:
        x, y = to_mercator(lon, lat)
        out.append(((x - cx) * k, (y - cy) * k))
    return out


def area(ring: list[tuple[float, float]]) -> float:
    return abs(
        sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, [*ring[1:], ring[0]], strict=True)) / 2
    )


def call(cost: float = 0.0005, status: str = "succeeded") -> LocalizeCall:
    return LocalizeCall(
        prompts=("roof",), predict_seconds=cost / 0.000975, cost_usd=cost, status=status
    )


class Scripted:
    """SAM 3 with answers drawn by hand: each instance a score and a mask drawn by a function
    of the sent picture's pixel grid measured from the pin's pixel (the centre)."""

    def __init__(
        self, *instances: tuple[float, Any], fail: Exception | None = None, cost: float = 0.0005
    ) -> None:
        self.instances = instances
        self.fail = fail
        self.cost = cost
        self.sent: list[tuple[int, int]] = []
        self.prompts: list[Any] = []
        self.thresholds: list[float] = []

    async def run_prompts(
        self, image: Any, prompts: Any, *, threshold: float
    ) -> tuple[list[list[Instance]], LocalizeCall]:
        self.sent.append((image.width, image.height))
        self.prompts.append(list(prompts))
        self.thresholds.append(threshold)
        if self.fail is not None:
            raise self.fail
        w, h = image.width, image.height
        cols, rows = np.meshgrid(np.arange(w), np.arange(h))
        out = []
        for score, draw in self.instances:
            m = np.asarray(draw(cols - w // 2, rows - h // 2), dtype=bool)
            out.append(
                Instance(
                    label=ComponentLabel.ROOF,
                    phrase="roof",
                    score=score,
                    box=Box(x1=0, y1=0, x2=1, y2=1),
                    mask=Rle.encode(m),
                    area=float(m.mean()),
                )
            )
        return [out], call(self.cost)


class Ledger:
    def __init__(self) -> None:
        self.calls: list[LocalizeCall] = []

    async def __call__(self, c: LocalizeCall) -> None:
        self.calls.append(c)


async def test_the_roof_at_the_pin_is_one_instance_and_a_touching_neighbour_stays_out() -> None:
    # The house 12 x 8 m; the neighbour's roof touches its west side (one ADE20K "building"
    # segment for Mask2Former), here its own instance. The sent picture is the 80 m square at
    # 0.1 m shrunk to 1,024 px a side at most: pixels of 80/1024 m.
    house = rect(-40, 80, -50, 30)
    neighbour = rect(-120, -40, -50, 30)
    sam, ledger = Scripted((0.9, house), (0.95, neighbour)), Ledger()
    got = await ov.outline_at_sam3(picture(), *PIN, sam, ledger=ledger)
    assert got["code"] is None and got["segmenter"] == "sam3"
    ring = ground(got["outline"])
    px = 80 / sam.sent[0][0]
    assert area(ring) == pytest.approx(120 * 80 * px * px, rel=0.02)
    assert min(p[0] for p in ring) == pytest.approx(-40 * px, abs=0.1)
    assert got["cost_usd"] == 0.0005 and got["predict_seconds"] > 0
    assert len(ledger.calls) == 1 and ledger.calls[0].cost_usd == 0.0005
    # One phrase, the product's, at the product's score.
    (prompts,) = sam.prompts
    assert [p.text for p in prompts] == [ov.SAM3_PHRASE] and sam.thresholds == [0.5]
    # The class mask of section 175 takes the neighbour in.
    cls = ov.outline_at(
        picture(), *PIN, _Painted(building=lambda c, r: house(c, r) | neighbour(c, r))
    )
    assert area(ground(cls["outline"])) > 1.5 * area(ring)


class _Painted:
    name = "test:painted"

    def __init__(self, **classes: Any) -> None:
        self.classes = classes

    def segments_sync(self, image: Any) -> list[tuple[str, Any]]:
        w, h = image.size
        cols, rows = np.meshgrid(np.arange(w), np.arange(h))
        return [
            (n, np.asarray(f(cols - w // 2, rows - h // 2), dtype=bool))
            for n, f in self.classes.items()
        ]


async def test_a_pin_just_off_the_roof_takes_the_nearest_instance_within_reach_only() -> None:
    px = 80 / 1000  # the sent picture: 1,000 px for 80 m (under 1,024, not shrunk)
    near = rect(int(2 / px), int(14 / px), -50, 30)  # 2 m east of the pin
    far = rect(int(4 / px), int(16 / px), -50, 30)  # 4 m east: beyond the 3 m reach
    got = await ov.outline_at_sam3(picture(0.08), *PIN, Scripted((0.9, near)))
    assert got["code"] is None and got["pin_to_roof_m"] == pytest.approx(2.0, abs=0.1)
    got = await ov.outline_at_sam3(picture(0.08), *PIN, Scripted((0.9, far)))
    assert got["code"] == E.GEO_NO_OVERHEAD_OUTLINE
    assert got["why"] == "no roof in the picture within 3 m of the pin"


def test_of_two_instances_at_the_pin_the_higher_score_and_the_nearer_first() -> None:
    a = np.zeros((50, 50), dtype=bool)
    a[10:40, 10:40] = True
    b = np.zeros((50, 50), dtype=bool)
    b[20:30, 20:30] = True
    c = np.zeros((50, 50), dtype=bool)
    c[25:45, 28:45] = True  # holds no pin at (25, 25)
    assert ov.instance_at([(0.6, a), (0.9, b)], 25, 25, 3)[2] == 1  # type: ignore[index]
    assert ov.instance_at([(0.9, a), (0.6, b)], 25, 25, 3)[2] == 0  # type: ignore[index]
    assert ov.instance_at([(0.99, c), (0.5, b)], 25, 25, 5)[2] == 1  # type: ignore[index]
    # A hole (a skylight, a tree crown) is filled.
    a[20:25, 20:25] = False
    part, dist, k = ov.instance_at([(0.9, a)], 25, 25, 3)  # type: ignore[misc]
    assert k == 0 and dist == 0 and part.sum() == 900
    assert ov.instance_at([], 25, 25, 3) is None


def test_masks_at_another_size_than_the_cut_are_placed_by_its_scale() -> None:
    # 80 m at 0.05 m: about 1,600 px, sent at 1,024 a side.
    cut = ov.cut_square(picture(0.05, 2000), *PIN)
    assert isinstance(cut, ov.Cut) and 1600 <= cut.image.size[0] <= 1602
    side = cut.image.size[0]
    m = np.zeros((1024, 1024), dtype=bool)
    r, c = int(cut.row * 1024 / side), int(cut.col * 1024 / side)
    m[r - 64 : r + 64, c - 64 : c + 64] = True
    got = ov.outline_of_instances(cut, [(0.9, m)], {"picture": "p", "segmenter": "sam3"}, 0.0)
    px = 0.05 * side / 1024
    assert got["code"] is None and got["pin_to_roof_m"] == 0.0
    assert got["area_m2"] == pytest.approx((128 * px) ** 2, rel=0.01)  # a 10 m square
    ring = ground(got["outline"])
    assert min(p[0] for p in ring) == pytest.approx(-64 * px, abs=0.15)
    assert max(p[1] for p in ring) == pytest.approx(64 * px, abs=0.15)


@pytest.mark.parametrize(
    ("fail", "ledgered", "why"),
    [
        (
            LocalizerBadResponse("prediction p1 failed: CUDA", call=call(0.0003, "failed")),
            1,
            "the segmenter failed: LocalizerBadResponse: prediction p1 failed: CUDA",
        ),
        (
            BudgetExceededError("call would cost about $0.0293 but $0.0100 remains"),
            0,
            "the segmenter failed: BudgetExceededError: call would cost about $0.0293 but "
            "$0.0100 remains",
        ),
        (
            RuntimeError("connection reset"),
            0,
            "the segmenter failed: RuntimeError: connection reset",
        ),
    ],
)
async def test_a_failed_call_is_no_outline_with_the_reason_and_the_billed_one_is_ledgered(
    fail: Exception, ledgered: int, why: str
) -> None:
    ledger = Ledger()
    got = await ov.outline_at_sam3(picture(), *PIN, Scripted(fail=fail), ledger=ledger)
    assert got["code"] == E.GEO_NO_OVERHEAD_OUTLINE and got["why"] == why
    assert "outline" not in got and len(ledger.calls) == ledgered
    # The drafts then stand unchecked and say why.
    assert md.overhead_measures({"roof_outline": [[0, 0], [1, 0], [1, 1]]}, got) is None
    assert md.overhead_unchecked(got) == f"not checked: {why}"


async def test_no_roof_a_small_roof_a_coarse_picture_say_why_and_a_failing_ledger_is_survived() -> (
    None
):
    ledger = Ledger()
    got = await ov.outline_at_sam3(picture(), *PIN, Scripted(), ledger=ledger)
    assert got["why"] == "no roof in the picture" and len(ledger.calls) == 1
    got = await ov.outline_at_sam3(picture(), *PIN, Scripted((0.9, rect(-20, 20, -20, 20))))
    assert got["why"].startswith("the roof at the pin is") and got["why"].endswith("under 20 m2")
    sam = Scripted((0.9, rect(-40, 80, -50, 30)))
    # The federal 0.6 m picture is read (EVAL_REPORT 188); a coarser one is not, and no call made.
    got = await ov.outline_at_sam3(picture(0.6, 300), *PIN, Scripted((0.9, rect(-8, 14, -9, 5))))
    assert got["code"] is None and got["pixel_size_m"] == pytest.approx(0.6)
    sam = Scripted((0.9, rect(-40, 80, -50, 30)))
    got = await ov.outline_at_sam3(picture(1.0, 200), *PIN, sam)
    assert got["why"].startswith("the picture is 1.00 m a pixel") and sam.sent == []

    async def broken(c: LocalizeCall) -> None:
        raise ConnectionError("database down")

    got = await ov.outline_at_sam3(
        picture(), *PIN, Scripted((0.9, rect(-40, 80, -50, 30))), ledger=broken
    )
    assert got["code"] is None


async def test_a_neighbours_strip_on_the_draft_is_flagged_against_the_sam3_roof() -> None:
    # The house 6 x 8 m on the 0.08 m picture (75 x 100 px, from 2 m west of the pin).
    got = await ov.outline_at_sam3(picture(0.08), *PIN, Scripted((0.9, rect(-25, 50, -50, 50))))
    assert got["code"] is None
    k = math.cos(math.radians(PIN[1]))
    cx, cy = to_mercator(*PIN)

    def ring(west: float) -> list[list[float]]:
        from basis.geo.geometry import from_mercator

        pts = [(west, -4.0), (4.0, -4.0), (4.0, 4.0), (west, 4.0)]
        return [list(from_mercator(cx + e / k, cy + n / k)) for e, n in pts]

    def judged(west: float, rule: md.OverheadRule) -> tuple[float, bool]:
        v = md.overhead_verdict({"roof_outline": ring(west)}, got, rule)
        assert v is not None
        return v.measures.draft_outside, bool(v.problems)

    rule = md.overhead_rule_for(got)
    # The house alone agrees; a 3.5 m strip of the neighbour's roof (37 % of the draft, past
    # the 2 m slide) is flagged; a 2.5 m strip (about 26 %, h171's share) is flagged by
    # section 175's 20 % line but not by SAM 3's 30 % line.
    assert judged(-2.0, rule) == (pytest.approx(0.0, abs=0.02), False)
    share, flagged = judged(-5.5, rule)
    assert share > 0.3 and flagged
    share, flagged = judged(-4.5, rule)
    assert 0.2 < share < 0.3 and not flagged
    assert judged(-4.5, md.OVERHEAD_RULE)[1]


def test_the_rule_follows_the_segmenter_the_record_names() -> None:
    assert md.overhead_rule_for({"segmenter": "sam3"}) is md.OVERHEAD_RULE_SAM3
    assert md.OVERHEAD_RULE_SAM3.outside_max == 0.3
    for rec in ({"segmenter": "mask2former-ade20k"}, {}, None):
        assert md.overhead_rule_for(rec) is md.OVERHEAD_RULE  # type: ignore[arg-type]


# ------------------------------------------------------------------ the outliner and the gather


class Spending(MemoryRecorder):
    def __init__(self, spent: float) -> None:
        super().__init__()
        self._spent = spent

    async def spent_usd(self, study_id: Any) -> Decimal:
        return Decimal(str(self._spent))


async def test_the_outliner_ledgers_the_call_on_the_study_and_checks_its_budget() -> None:
    study = uuid.uuid4()
    rec = MemoryRecorder()
    sam = Scripted((0.9, rect(-40, 80, -50, 30)), cost=0.0007)
    sam.provider, sam.model, sam.version, sam.usd_per_second = (
        "replicate",
        "vufinder/sam3",
        "v9",
        0.000975,
    )  # type: ignore[attr-defined]
    got = await ov.Sam3Outliner(sam, rec, 25.0).outline(picture(), *PIN, study)
    assert got["code"] is None and got["cost_usd"] == 0.0007
    (row,) = rec.records
    e = row.entry
    assert e.study_id == study and e.activity == ov.SAM3_ACTIVITY and e.kind == "localization"
    assert e.provider == "replicate" and e.model == "vufinder/sam3@v9" and e.status == "ok"
    assert float(row.cost_usd) == pytest.approx(0.0007) and e.latency_ms is not None
    # A study whose budget is spent makes no call and says why.
    sam2 = Scripted((0.9, rect(-40, 80, -50, 30)))
    sam2.usd_per_second = 0.000975  # type: ignore[attr-defined]
    got = await ov.Sam3Outliner(sam2, Spending(24.99), 25.0).outline(picture(), *PIN, study)
    assert got["code"] == E.GEO_NO_OVERHEAD_OUTLINE and sam2.sent == []
    assert got["why"].startswith("the segmenter failed: BudgetExceededError")
    # No SAM 3 in the worker.
    got = await ov.Sam3Outliner(None, rec, 25.0).outline(picture(), *PIN, study)
    assert got["why"].startswith("SAM 3 is not set up in this worker")
    # A failed prediction is a row with its status, and no outline.
    bad = Scripted(
        fail=LocalizerBadResponse("prediction p2 failed: x", call=call(0.0002, "failed"))
    )
    rec2 = MemoryRecorder()
    got = await ov.Sam3Outliner(bad, rec2, 25.0).outline(picture(), *PIN, study)
    assert got["code"] == E.GEO_NO_OVERHEAD_OUTLINE
    (row,) = rec2.records
    assert row.entry.status == "error" and row.entry.error == "prediction failed"


BASE: dict[str, Any] = dict(extent_m=9.6, max_px=64, history=False, lidar=True, shell=True)


async def test_on_with_sam3_the_gather_outlines_with_it_and_records_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)
    config = GatherConfig(**BASE, overhead=True, overhead_segmenter="sam3")
    store, gatherer, gid, _ = setup(tmp_path, servers(), config)
    rec = MemoryRecorder()
    sam = Scripted((0.9, rect(-20, 20, -15, 15)))  # 6 x 4.5 m at the view's 0.15 m
    gatherer._outliner = ov.Sam3Outliner(sam, rec, 25.0)
    gatherer._segmenter = _Painted(building=lambda c, r: c > -1000)  # never asked
    assert await gatherer.run(gid) == "succeeded"
    stored = store.finished[gid]["lidar"]
    got = stored["overhead"]
    assert got["code"] is None and got["segmenter"] == "sam3"
    assert got["area_m2"] == pytest.approx(27.0, abs=1.5)
    assert stored["settings"]["MEASURE_DRAFTS_OVERHEAD_SEGMENTER"] == "sam3"
    assert sam.sent == [(64, 64)] and len(rec.records) == 1
    assert rec.records[0].entry.study_id == store.gathers[gid].study_id


async def test_the_default_segmenter_leaves_the_gathers_record_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lidar_stubs(monkeypatch)
    records = []
    for config in (
        GatherConfig(**BASE, overhead=True),
        GatherConfig(**BASE, overhead=True, overhead_segmenter="mask2former"),
        GatherConfig(**BASE, overhead=False, overhead_segmenter="sam3"),
        GatherConfig(**BASE),
    ):
        store, gatherer, gid, _ = setup(tmp_path, servers(), config)
        gatherer._segmenter = _Painted(building=rect(-20, 20, -15, 15))
        assert await gatherer.run(gid) == "succeeded"
        stored = store.finished[gid]["lidar"]
        stored["shell"].pop("seconds")
        stored.get("overhead", {}).pop("seconds", None)
        assert "MEASURE_DRAFTS_OVERHEAD_SEGMENTER" not in stored["settings"]
        records.append(stored)
    assert records[0] == records[1]
    assert records[2] == records[3] and "overhead" not in records[2]
    assert records[0]["overhead"]["segmenter"] == "test:painted"
    assert GatherConfig.of(Settings(BASIS_ENV="test")).overhead_segmenter == "mask2former"
    assert Settings(BASIS_ENV="test").measure_drafts_overhead_segmenter == "mask2former"


async def test_of_two_answers_holding_the_pin_the_product_keeps_the_higher_score() -> None:
    # A low-scored instance taking in the drive first, the house second with the higher score.
    wide, house = rect(-60, 100, -60, 40), rect(-40, 80, -50, 30)
    got = await ov.outline_at_sam3(picture(0.08), *PIN, Scripted((0.55, wide), (0.92, house)))
    assert got["area_m2"] == pytest.approx(120 * 80 * 0.08 * 0.08, rel=0.02)
