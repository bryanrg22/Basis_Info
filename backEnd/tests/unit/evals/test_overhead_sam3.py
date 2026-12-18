"""evals.overhead_sam3 (EVAL_REPORT 188): the task's spend is every ledger under the root and
the run stops before a call could pass the cap; each candidate keeps only its prompts'
instances at its score; the outline is the product's; the sweep counts a reading once, the
planted mistakes only on fitting drafts, and a house with no outline as not compared; the
choosing rule keeps only lines quiet enough on development houses and takes the most planted
strips, the higher line on a tie; the side-by-side counts each method on the same houses."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from basis.geo import overhead as ov
from basis.geo.geometry import from_mercator, to_mercator
from basis.llm.provider import Budget
from basis.vision.localize import Box, Instance, LocalizeCall, Rle
from basis.vision.schemas import ComponentLabel
from evals import combine_sources as cs
from evals import overhead_sam3 as os3
from evals import record

PIN = (-93.6, 41.6)
STRIP, THIRD, OTHER = cs.BREAKS


def inst(score: float, mask: Any, phrase: str = "roof") -> dict[str, Any]:
    m = np.asarray(mask, dtype=bool)
    return Instance(
        label=ComponentLabel.ROOF,
        phrase=phrase,
        score=score,
        box=Box(x1=0, y1=0, x2=1, y2=1),
        mask=Rle.encode(m),
        area=float(m.mean()),
    ).model_dump(mode="json")


def doc(
    instances: list[list[dict[str, Any]]], size: int = 100, ground: float = 0.1
) -> dict[str, Any]:
    k = math.cos(math.radians(PIN[1]))
    cx, cy = to_mercator(*PIN)
    half = size * ground / 2 / k
    return {
        "prompts": os3.prompt_ids(),
        "instances": instances,
        "picture": "p",
        "sent": [size, size],
        "cut": {
            "x0": cx - half,
            "y0": cy + half,
            "merc_px": ground / k,
            "merc_py": ground / k,
            "ground_px": ground,
            "row": size // 2,
            "col": size // 2,
            "size": [size, size],
        },
        "call": {"cost_usd": 0.0004, "predict_seconds": 0.4},
        "seconds": 1.0,
    }


def square(r0: int, r1: int, c0: int, c1: int, size: int = 100) -> Any:
    m = np.zeros((size, size), dtype=bool)
    m[r0:r1, c0:c1] = True
    return m


def test_each_candidate_keeps_only_its_prompts_at_its_score() -> None:
    house = square(25, 75, 25, 75)  # 5 x 5 m at 0.1 m round the pin
    wide = square(15, 85, 15, 85)
    d = doc([[inst(0.4, house)], [inst(0.9, wide, "building")], []])
    by = {c.id: c for c in os3.CANDIDATES}
    assert os3.instances_of(d, by["roof"]) == []  # 0.4 is under 0.5
    assert len(os3.instances_of(d, by["roof_0.3"])) == 1
    assert len(os3.instances_of(d, by["building"])) == 1
    assert os3.instances_of(d, by["pin"]) == []
    got = os3.outline_record(d, by["roof_0.3"])
    assert got["code"] is None and got["area_m2"] == pytest.approx(25.0, rel=0.01)
    assert os3.outline_record(d, by["building"])["area_m2"] == pytest.approx(49.0, rel=0.01)
    assert os3.outline_record(d, by["roof"])["why"] == "no roof in the picture"


def test_the_outline_is_the_products() -> None:
    house = square(25, 75, 25, 75)
    d = doc([[inst(0.9, house)], [], []])
    got = os3.outline_record(d, os3.CANDIDATES[0])
    cut = os3.load_cut(d)
    product = ov.outline_of_instances(cut, [(0.9, house)], {"picture": "p", "segmenter": "x"}, 0.0)
    assert got["outline"] == product["outline"]


def ring(e0: float, e1: float, n0: float, n1: float) -> list[list[float]]:
    k = math.cos(math.radians(PIN[1]))
    cx, cy = to_mercator(*PIN)
    return [
        list(from_mercator(cx + e / k, cy + n / k))
        for e, n in ((e0, n0), (e1, n0), (e1, n1), (e0, n1))
    ]


def row(outside: float | None, planted: dict[str, float] | None = None) -> dict[str, Any]:
    c = {"measures": None if outside is None else {"draft_outside": outside}, "planted": planted}
    return {
        "pictures": {
            "public": {
                "pixel_size_m": 0.6,
                "candidates": {cand.id: c for cand in os3.CANDIDATES},
            }
        }
    }


def pics(**readings: tuple[str | None, str]) -> dict[str, Any]:
    return {h: {"reading": r, "split": s} for h, (r, s) in readings.items()}


def test_the_sweep_counts_each_reading_once_and_planted_mistakes_on_fits_only() -> None:
    rows = {
        "w1": row(0.26),
        "w2": row(0.12),
        "f1": row(0.05, {STRIP: 0.3, THIRD: 0.1, OTHER: 1.0}),
        "f2": row(0.22, {STRIP: 0.4, THIRD: 0.25, OTHER: 1.0}),
        "u1": row(0.5, {STRIP: 0.9, THIRD: 0.9, OTHER: 1.0}),  # unclear: no planted count
        "n1": row(0.9, {STRIP: 0.9, THIRD: 0.9, OTHER: 1.0}),  # no reading: unclear
        "x1": row(None),  # no outline: not compared
    }
    p = pics(
        w1=("wrong", "d"),
        w2=("wrong", "d"),
        f1=("fits", "d"),
        f2=("fits", "d"),
        u1=("unclear", "d"),
        n1=(None, "d"),
        x1=("fits", "d"),
    )
    by = {s["line"]: s for s in os3.sweep(rows, p, None, "public", "building")}
    s = by[0.2]
    assert s["wrong"] == ["w1"] and s["n_wrong"] == 2
    assert s["fits"] == ["f2"] and s["n_fits"] == 2
    assert s["unclear"] == ["u1", "n1"] and s["n_unclear"] == 2
    assert s["planted"][STRIP] == [2, 2] and s["planted"][THIRD] == [1, 2]
    assert by[0.3]["planted"][STRIP] == [1, 2] and by[0.3]["wrong"] == []
    # The 0.6 m picture is not one of the sharp ones.
    assert os3.sweep(rows, p, None, "public_sharp", "building")[0]["n_fits"] == 0
    # A split keeps its own houses.
    assert os3.sweep(rows, p, "held_out", "public", "building")[0]["n_wrong"] == 0


def line(at: float, fits: int, n: int, strips: int) -> dict[str, Any]:
    return {
        "line": at,
        "fits": ["f"] * fits,
        "n_fits": n,
        "planted": {STRIP: [strips, n], THIRD: [0, n], OTHER: [n, n]},
    }


def test_the_choice_keeps_quiet_lines_and_takes_the_most_strips_then_the_higher_line() -> None:
    dev = [line(0.2, 7, 77, 57), line(0.25, 6, 77, 48), line(0.3, 3, 77, 27), line(0.35, 3, 77, 27)]
    assert os3.choose(dev)["line"] == 0.35  # 0.3 and 0.35 tie on strips: the higher line
    dev[3]["planted"][STRIP][0] = 12
    assert os3.choose(dev)["line"] == 0.3
    assert os3.choose([line(0.2, 7, 77, 57)]) is None  # 9 % of fits: too noisy
    assert os3.choose([line(0.2, 4, 80, 50)])["line"] == 0.2  # 5 %: on the limit, kept


def test_judged_counts_each_method_on_the_given_houses_only() -> None:
    p = pics(a=("wrong", "d"), b=("fits", "d"), c=("fits", "d"), d=("unclear", "d"))
    vals = {
        "a": (0.25, {}),
        "b": (0.05, {STRIP: 0.4}),
        "c": (0.21, {STRIP: 0.1}),
        "d": (None, {}),
    }
    j = os3.judged(vals, ["a", "b", "c", "d"], p, 0.2)
    assert j["houses"] == 3 and j["wrong"] == ["a"] and j["fits"] == ["c"]
    assert j["planted"][STRIP] == [1, 2]
    j = os3.judged(vals, ["b"], p, 0.2)
    assert j["houses"] == 1 and j["n_wrong"] == 0


# ------------------------------------------------------------------ the spend and the cap


def ledger_row(dir_: Path, cost: float) -> None:
    dir_.mkdir(parents=True, exist_ok=True)
    with (dir_ / record.LEDGER_FILE).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"cost_usd": cost}) + "\n")


def test_the_spend_is_every_ledger_under_the_root(tmp_path: Path) -> None:
    ledger_row(tmp_path / "run_pilot", 0.003)
    ledger_row(tmp_path / "run_full", 0.07)
    ledger_row(tmp_path / "run_full", 0.002)
    ledger_row(tmp_path / "deep" / "product", 0.001)
    assert os3.spent_usd(tmp_path) == pytest.approx(0.076)


class Fake:
    def __init__(self, cost: float = 0.0005) -> None:
        self.cost = cost
        self.calls = 0
        self.budget = Budget(remaining_usd=10.0)
        self.client: Any = None

    async def run_prompts(self, image: Any, prompts: Any, *, threshold: float) -> Any:
        self.calls += 1
        call = LocalizeCall(
            prompts=tuple(p.name for p in prompts),
            predict_seconds=self.cost / 0.000975,
            cost_usd=self.cost,
            status="succeeded",
        )
        return [[] for _ in prompts], call


def setup_run(tmp_path: Path, n: int) -> argparse.Namespace:
    tmp_path.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (300, 300), (100, 100, 100))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    (tmp_path / "v.png").write_bytes(buf.getvalue())
    k = math.cos(math.radians(PIN[1]))
    cx, cy = to_mercator(*PIN)
    half = 300 * 0.3 / 2 / k
    pic = {
        "file": str(tmp_path / "v.png"),
        "bbox": [cx - half, cy - half, cx + half, cy + half],
        "source": "test",
        "pixel_size_m": 0.3,
    }
    pictures = {
        f"h{i:03d}": {
            "pin": list(PIN),
            "drafted": True,
            "roof": ring(-4, 4, -3, 3),
            "pictures": {"public": pic},
        }
        for i in range(n)
    }
    (tmp_path / "pictures.json").write_text(json.dumps(pictures))
    return argparse.Namespace(
        root=tmp_path, out=tmp_path / "run", cap_usd=2.0, version="v9", pictures="public"
    )


def test_the_run_stops_before_a_call_could_pass_the_cap(tmp_path: Path) -> None:
    args = setup_run(tmp_path, 5)
    ledger_row(tmp_path / "earlier", 1.995)  # a call could take it past $2 after one more
    rec = record.EvalRun.begin(args.out, harness="t", args=args, component="c", version="v")
    fake = Fake(cost=0.004)
    jobs = os3.jobs_of(
        json.loads((tmp_path / "pictures.json").read_text()), ["h000", "h001", "h002"], ["public"]
    )
    calls, stopped = asyncio.run(os3.run_jobs(args, rec, fake, jobs))
    rec.finish({})
    assert calls == 0 and fake.calls == 0 and stopped and stopped.startswith("the cap")
    # With room, every job is one call and one ledger row; a second run sends nothing again.
    args2 = setup_run(tmp_path / "b", 3)
    rec = record.EvalRun.begin(args2.out, harness="t", args=args2, component="c", version="v")
    fake = Fake()
    jobs = os3.jobs_of(
        json.loads((args2.root / "pictures.json").read_text()), ["h000", "h001", "h002"], ["public"]
    )
    calls, stopped = asyncio.run(os3.run_jobs(args2, rec, fake, jobs))
    rec.finish({})
    assert (calls, stopped, fake.calls) == (3, None, 3)
    assert len(record.read_ledger(args2.out)) == 3
    assert os3.spent_usd(args2.root) == pytest.approx(0.0015)
    rec = record.EvalRun.begin(
        args2.out / "again", harness="t", args=args2, component="c", version="v"
    )
    assert asyncio.run(os3.run_jobs(args2, rec, fake, jobs)) == (0, None) and fake.calls == 3
    rec.finish({})


def test_a_call_dearer_than_the_limit_stops_the_run(tmp_path: Path) -> None:
    args = setup_run(tmp_path, 3)
    rec = record.EvalRun.begin(args.out, harness="t", args=args, component="c", version="v")
    fake = Fake(cost=0.02)
    jobs = os3.jobs_of(
        json.loads((tmp_path / "pictures.json").read_text()), ["h000", "h001"], ["public"]
    )
    calls, stopped = asyncio.run(os3.run_jobs(args, rec, fake, jobs))
    rec.finish({})
    assert calls == 1 and stopped and "over $0.01 a call" in stopped
