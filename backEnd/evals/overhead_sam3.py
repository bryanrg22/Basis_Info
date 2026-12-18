"""``python -m evals.overhead_sam3``: SAM 3's roof outline as the second outline of the lidar
roof draft, against the strips and lobes of a neighbour's roof (EVAL_REPORT 188).

Section 175's overhead check compares the drafted roof with the roof an overhead picture shows
at the pin; with the free Mask2Former it caught no strip house (the 0.6 m pictures blur
touching roofs into one). Section 181's Earth outline caught 2 of the 4 strip houses. This
harness asks SAM 3, a text-prompted instance segmenter, for the roof under the pin on the
pictures already on disk, and scores it with section 175's one-sided measure (the share of the
draft outside the picture's roof after a 2 m slide, :func:`basis.domain.measure_drafts.
overhead_measures`):

* ``pictures`` (free): per coverage house, the public view section 175 fetched
  (``overhead_check/v1/run1/views``) and, where one was captured, Google's close top view
  (sections 174, 176, 177 and 179/181's captures, read from the stacks' storage; no page load).
* ``run`` (paid, SAM 3 on Replicate): one prediction per house and picture on the 80 m square
  round the pin (:func:`basis.geo.overhead.cut_square`, the coarse pictures read too) with three
  prompts side by side: the phrase "roof", the phrase "building" and a point on the pin. Every
  call is a ledger row of the run (``llm_calls.jsonl``); the run stops before a call could take
  the task's total (every ledger under ``--root``) past ``--cap-usd``.
* ``score`` (free): each candidate's outline is the product's
  (:func:`basis.geo.overhead.outline_of_instances`: the instance at the pin, its holes filled,
  traced at 0.3 m); the measures are the product's; the readings are section 173's over
  section 159's; the planted mistakes section 171's. Development houses choose the candidate
  and the line; the held-out houses (section 179's, frozen before this section) are scored once
  with that choice.
* ``repeat`` (free): a second run's masks against the first's, instance by instance.
* ``pictures_of`` / ``founder`` (free): every outline drawn; numbered steps for two houses.

Private homes: every file goes under the private data directory. Usage (from ``backEnd/``)::

    uv run python -m evals.overhead_sam3 pictures
    uv run python -m evals.overhead_sam3 run --out OUT/run_pilot --houses h171,h003 --cap-usd 2
    uv run python -m evals.overhead_sam3 score --runs OUT/run_full --out OUT/score
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import sys
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from basis.domain import measure_drafts as md
from basis.geo import overhead as ov
from evals import combine_sources as cs
from evals import lidar_coverage as lc
from evals import record

COMPONENT: Final = "sam3_strip_check"
VERSION: Final = "v1"
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
ROOT: Final = DATA / "verification" / COMPONENT / VERSION
OVERHEAD_RUN: Final = DATA / "verification" / "overhead_check" / "v1" / "run1"
EARTH: Final = DATA / "verification" / "earth_heldout" / "v1"
EARTH_STRIP: Final = EARTH / "run_2026-12-17" / "strip" / "earth_strip_check.json"
HELD_OUT_FILE: Final = EARTH / "held_out.json"
#: The stacks whose captures hold Google's close top view, newest first (a house captured by
#: two keeps the newest), with the file naming the run's houses.
CAPTURE_RUNS: Final = (
    ("earth_heldout", DATA / "verification/earth_heldout/v1/live/runs.json"),
    ("earth_no_lidar", DATA / "verification/earth_no_lidar/v1/live/runs.json"),
    ("pin_geocoder", DATA / "verification/pin_geocoder/v1/run_2026-12-16/live/runs.json"),
)
TYPED_ADDR_VIEWS: Final = OVERHEAD_RUN.parent / "google_views.json"
#: The prompts of one prediction, side by side (ids as the score names them).
PHRASES: Final = ("roof", "building")
PIN_PROMPT: Final = "point:pin"
#: The instances are asked for down to this score, so the score can sweep the kept score.
ASK_THRESHOLD: Final = 0.3
#: A call costing more than this stops the run (the pilot's measured cost, with room).
MAX_CALL_USD: Final = 0.01
CAP_USD: Final = 2.0
#: The share of the draft outside the picture's roof at which a draft is flagged, swept.
LINES: Final = (0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40)
#: A check that flags more than this share of fitting drafts is too noisy to use as it stands.
NOISE_LIMIT: Final = 0.05
PICTURES: Final = ("public", "public_sharp", "google")
PICTURE_NAMES: Final = {
    "public": "public view, any pixel (section 175's, the 0.6 m federal one included)",
    "public_sharp": "public view, 0.16 m or finer (the product's limit)",
    "google": "Google's close top view (8.4 cm, captures on disk)",
}


@dataclass(frozen=True, slots=True)
class Candidate:
    """One way to read the prediction: which prompts' instances, kept from which score."""

    id: str
    prompts: tuple[str, ...]
    min_score: float
    name: str


CANDIDATES: Final = (
    Candidate("roof", ("roof",), 0.5, 'phrase "roof", score 0.5 (the product\'s)'),
    Candidate("roof_0.3", ("roof",), 0.3, 'phrase "roof", score 0.3'),
    Candidate("building", ("building",), 0.5, 'phrase "building", score 0.5'),
    Candidate("roof_building", ("roof", "building"), 0.5, '"roof" or "building", score 0.5'),
    Candidate("pin", (PIN_PROMPT,), 0.5, "a point on the pin, score 0.5"),
)


# ------------------------------------------------------------------ the pictures (free)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def google_views() -> dict[str, dict[str, Any]]:
    """Every coverage house's Google close top view on disk: the file, its centre, its pixel,
    its size, the run it came from and the image date (the newest capture where several)."""
    out: dict[str, dict[str, Any]] = {}
    for run_name, runs_file in CAPTURE_RUNS:
        if not runs_file.is_file():
            continue
        storage = DATA / "work" / run_name / "tmp" / "basis-local-storage" / "basis-local"
        for h, r in lc._read(runs_file).items():
            if not h.startswith("h") or h in out:
                continue
            cap = r.get("capture") or {}
            views = [v for v in cap.get("views") or [] if v.get("label") == "aerial-close"]
            if not views:
                continue
            v = views[0]
            f = storage / "studies" / str(r["study_id"]) / "captures" / str(cap["id"])
            f = f / "aerial-close.png"
            if not f.is_file():
                continue
            if v.get("sha256") and _sha(f) != v["sha256"]:
                continue  # not the picture the record describes
            out[h] = {
                "file": str(f),
                "lat": v["lat"],
                "lon": v["lon"],
                "pixel_size_m": v["pixel_size_m"],
                "width": v["width"],
                "height": v["height"],
                "imagery_date": v.get("imagery_date"),
                "from": run_name,
            }
    if TYPED_ADDR_VIEWS.is_file():
        for h, g in lc._read(TYPED_ADDR_VIEWS).items():
            if h not in out and Path(g["file"]).is_file():
                out[h] = {**g, "from": "typed_addr"}
    return out


def pictures_stage(args: argparse.Namespace) -> int:
    from evals import draft_shape_check as dsc
    from evals import overhead_check as oc

    rec = record.EvalRun.begin(
        args.root / "pictures_run",
        harness=__name__,
        args=args,
        component=COMPONENT,
        version=VERSION,
    )
    houses = dsc.load_houses()
    readings = oc.readings()
    held = set(lc._read(HELD_OUT_FILE))
    google = google_views()
    doc: dict[str, Any] = {}
    for h, house in houses.items():
        shell = house.shell
        drafts, _ = dsc.drafts_of(shell, house.structure) if shell is not None else ({}, {})
        roof = (shell or {}).get("roof_outline")
        pics: dict[str, Any] = {}
        meta = OVERHEAD_RUN / "views" / h / "view.json"
        if meta.is_file():
            v = lc._read(meta)
            pics["public"] = {
                "file": str(meta.parent / v["file"]),
                "bbox": v["bbox"],
                "source": v["source"],
                "pixel_size_m": v["pixel_size_m"],
            }
        if h in google:
            pics["google"] = google[h]
        doc[h] = {
            "pin": list(house.pin),
            "drafted": "roof" in drafts and bool(roof),
            "roof": roof if "roof" in drafts else None,
            "reading": readings.get(h),
            "split": "held_out" if h in held else "development",
            "shape_173_flags": _shape_flags(shell, house.structure),
            "pictures": pics,
        }
        rec.case(h, "passed", detail={"pictures": sorted(pics), "drafted": doc[h]["drafted"]})
    lc._write(args.root / "pictures.json", doc)
    drafted = [h for h, d in doc.items() if d["drafted"]]
    rec.finish(
        {
            "houses": len(doc),
            "drafted": len(drafted),
            "public": sum(1 for h in drafted if "public" in doc[h]["pictures"]),
            "google": sum(1 for h in drafted if "google" in doc[h]["pictures"]),
            "held_out_drafted": sum(1 for h in drafted if doc[h]["split"] == "held_out"),
        }
    )
    return 0


def _shape_flags(shell: Mapping[str, Any] | None, structure: Any) -> bool | None:
    if not shell:
        return None
    v = md.shape_verdict(shell, structure, md.SHAPE_RULE)
    return None if v is None else not v.agrees


def view_of(pic: str, p: Mapping[str, Any]) -> ov.View:
    """The stored picture as the Mercator-boxed view :func:`basis.geo.overhead.cut_square`
    reads (Google's top view centred on its record's point, section 175's frame)."""
    data = Path(p["file"]).read_bytes()
    if pic == "google":
        from evals.overhead_check import centred_view

        return centred_view(
            data, p["lat"], p["lon"], p["pixel_size_m"], p["width"], p["height"], "google"
        )
    xmin, ymin, xmax, ymax = p["bbox"]
    return ov.View(data, xmin, ymin, xmax, ymax, f"current-{p['source']}")


# ------------------------------------------------------------------ the run (paid)


def spent_usd(root: Path) -> float:
    """Every SAM 3 dollar of this task: the ledgers of every run under ``root``."""
    total = 0.0
    for path in root.rglob(record.LEDGER_FILE):
        for row in record.read_ledger(path.parent):
            total += float(row.get("cost_usd") or 0.0)
    return round(total, 6)


def prompts_for(cut: ov.Cut, width: int, height: int) -> list[Any]:
    from basis.vision.localize import Point, VisualPrompt
    from basis.vision.schemas import ComponentLabel

    w0, h0 = cut.image.size
    at = Point(x=min(1.0, (cut.col + 0.5) / w0), y=min(1.0, (cut.row + 0.5) / h0))
    label = ComponentLabel.ROOF
    return [VisualPrompt(label=label, text=p) for p in PHRASES] + [
        VisualPrompt(label=label, points=(at,))
    ]


def prompt_ids() -> list[str]:
    return [*PHRASES, PIN_PROMPT]


async def send_one(
    localizer: Any, view: ov.View, lon: float, lat: float
) -> tuple[dict[str, Any], Any] | str:
    """One prediction on the square round the pin: ``sam.json``'s document and the picture
    as sent, or why nothing was sent."""
    cut = await asyncio.to_thread(ov.cut_square, view, lon, lat, max_pixel_m=10.0)
    if isinstance(cut, str):
        return cut
    image = await asyncio.to_thread(ov._sent, cut)
    prompts = prompts_for(cut, image.width, image.height)
    started = time.monotonic()
    found, call = await localizer.run_prompts(image, prompts, threshold=ASK_THRESHOLD)
    wall = time.monotonic() - started
    doc = {
        "prompts": prompt_ids(),
        "threshold": ASK_THRESHOLD,
        "instances": [[i.model_dump(mode="json") for i in group] for group in found],
        "call": call.model_dump(mode="json"),
        "seconds": round(wall, 3),
        "sent": [image.width, image.height],
        "cut": {
            "x0": cut.x0,
            "y0": cut.y0,
            "merc_px": cut.merc_px,
            "merc_py": cut.merc_py,
            "ground_px": cut.ground_px,
            "row": cut.row,
            "col": cut.col,
            "size": list(cut.image.size),
        },
        "picture": view.label,
    }
    return doc, image


def jobs_of(pictures: Mapping[str, Any], houses: Sequence[str], which: Sequence[str]) -> list[Any]:
    out = []
    for h in houses:
        d = pictures[h]
        if not d["drafted"]:
            continue
        for pic in which:
            if pic in d["pictures"]:
                out.append((h, pic))
    return out


async def run_jobs(
    args: argparse.Namespace, rec: record.EvalRun, localizer: Any, jobs: Sequence[Any]
) -> tuple[int, str | None]:
    from basis.llm.call import CallContext
    from basis.llm.provider import BudgetExceededError
    from basis.vision.localize import LocalizeCall, LocalizerError
    from evals import site_draft_run as sdr

    pictures = lc._read(args.root / "pictures.json")
    ctx = CallContext(
        study_id=uuid.uuid4(),
        run_id=None,
        activity="evals.overhead_sam3",
        budget=localizer.budget,
        recorder=rec.recorder,
    )
    calls, stopped = 0, None
    for h, pic in jobs:
        folder = args.out / h / pic
        if (folder / "sam.json").is_file():
            continue
        spent = spent_usd(args.root)
        if spent + MAX_CALL_USD > args.cap_usd:
            stopped = f"the cap: ${spent:.4f} spent, a call could pass ${args.cap_usd}"
            break
        d = pictures[h]
        lon, lat = d["pin"]
        what = f"{h}/{pic}"
        try:
            got = await send_one(localizer, view_of(pic, d["pictures"][pic]), lon, lat)
        except BudgetExceededError as exc:
            stopped = f"budget: {exc}"
            break
        except LocalizerError as exc:
            if getattr(exc, "call", None) is not None:
                await sdr.ledger_sam(ctx, exc.call, args.version, what)  # type: ignore[attr-defined]
            rec.case(what, "test_error", detail={"error": str(exc)[:300]})
            print(json.dumps({"job": what, "error": str(exc)[:300]}), flush=True)
            continue
        if isinstance(got, str):
            folder.mkdir(parents=True, exist_ok=True)
            lc._write(folder / "none.json", {"why": got})
            rec.case(what, "passed", detail={"sent": False, "why": got})
            continue
        doc, image = got
        call = LocalizeCall(**doc["call"])
        await sdr.ledger_sam(ctx, call, args.version, what)
        calls += 1
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "sent.jpg").write_bytes(image.jpeg)
        (folder / "sam.json").write_text(json.dumps(doc) + "\n", encoding="utf-8")
        rec.case(what, "passed", detail={"returned": [len(g) for g in doc["instances"]]})
        print(
            json.dumps(
                {
                    "job": what,
                    "returned": [len(g) for g in doc["instances"]],
                    "cost_usd": call.cost_usd,
                    "predict_s": call.predict_seconds,
                    "wall_s": doc["seconds"],
                    "task_spent_usd": spent_usd(args.root),
                }
            ),
            flush=True,
        )
        if call.cost_usd > MAX_CALL_USD:
            stopped = f"{what} cost ${call.cost_usd:.4f}, over ${MAX_CALL_USD} a call"
            break
    return calls, stopped


def run_stage(args: argparse.Namespace) -> int:
    from basis.config import load_settings
    from basis.llm.provider import Budget
    from basis.vision.localize import build_replicate_localizer

    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    spent = spent_usd(args.root)
    budget = Budget(remaining_usd=max(0.0, args.cap_usd - spent))
    settings = load_settings(args.env_file)
    secret = settings.replicate_api_token
    token = secret.get_secret_value().strip() if secret else ""
    if not token:
        rec.finish(None, status=record.STATUS_FAILED, exit_code=2, error="no token")
        return 2
    localizer = build_replicate_localizer(token, args.version, concurrency=1, budget=budget)
    pictures = lc._read(args.root / "pictures.json")
    houses = sorted(pictures) if args.houses == "all" else args.houses.split(",")
    jobs = jobs_of(pictures, houses, args.pictures.split(","))
    rec.note(jobs=len(jobs), task_spent_before_usd=spent, cap_usd=args.cap_usd)
    print(json.dumps({"jobs": len(jobs), "task_spent_usd": spent}), flush=True)

    async def go() -> tuple[int, str | None]:
        try:
            return await run_jobs(args, rec, localizer, jobs)
        finally:
            await localizer.client.aclose()

    calls, stopped = asyncio.run(go())
    rec.finish(
        {
            "calls": calls,
            "jobs": len(jobs),
            "run_spent_usd": round(budget.spent_usd, 6),
            "task_spent_usd": spent_usd(args.root),
            "cap_usd": args.cap_usd,
            "stopped": stopped,
        }
    )
    return 0 if stopped is None else 3


# ------------------------------------------------------------------ scoring (free)


def load_cut(doc: Mapping[str, Any], sent_bytes: bytes | None = None) -> ov.Cut:
    """The stored cut's georeference (the image is a blank of the cut's size: the outline is
    read from the masks, not the pixels)."""
    from PIL import Image

    c = doc["cut"]
    w, h = c["size"]
    return ov.Cut(
        Image.new("RGB", (w, h)),
        c["x0"],
        c["y0"],
        c["merc_px"],
        c["merc_py"],
        c["ground_px"],
        c["row"],
        c["col"],
    )


def instances_of(doc: Mapping[str, Any], cand: Candidate) -> list[tuple[float, Any]]:
    from basis.vision.localize import Instance

    out = []
    for pid, group in zip(doc["prompts"], doc["instances"], strict=True):
        if pid not in cand.prompts:
            continue
        for raw in group:
            i = Instance.model_validate(raw)
            if i.mask is not None and i.score >= cand.min_score:
                out.append((float(i.score), i.mask.decode().astype(bool)))
    return out


def outline_record(doc: Mapping[str, Any], cand: Candidate) -> dict[str, Any]:
    t0 = time.perf_counter()
    base = {"picture": doc["picture"], "segmenter": f"sam3:{cand.id}"}
    got = ov.outline_of_instances(load_cut(doc), instances_of(doc, cand), base, t0)
    got["pixel_size_m"] = round(doc["cut"]["ground_px"], 4)
    got["local_seconds"] = round(time.perf_counter() - t0, 3)
    return got


def outside(roof: Sequence[Sequence[float]], rec: Mapping[str, Any]) -> float | None:
    m = md.overhead_measures({"roof_outline": [list(p) for p in roof]}, rec)
    return None if m is None else round(m.draft_outside, 4)


def measures(roof: Sequence[Sequence[float]], rec: Mapping[str, Any]) -> dict[str, float] | None:
    m = md.overhead_measures({"roof_outline": [list(p) for p in roof]}, rec)
    if m is None:
        return None
    return {
        "draft_outside": round(m.draft_outside, 4),
        "picture_missed": round(m.picture_missed, 4),
        "aligned_iou": round(m.aligned_iou, 4),
        "move_m": round(m.move_m, 3),
    }


def planted_of(roof: Sequence[Sequence[float]], lon: float, lat: float) -> dict[str, Any]:
    from evals.overhead_check import planted_rings

    return {k: v for k, v in planted_rings(roof, lon, lat).items() if k in cs.BREAKS}


def first_file(runs: Sequence[Path], h: str, pic: str, name: str) -> Path | None:
    """The first run's file for the house and picture (a later run fills only what is missing)."""
    return next((r / h / pic / name for r in runs if (r / h / pic / name).is_file()), None)


def score_rows(runs: Sequence[Path], pictures: Mapping[str, Any]) -> dict[str, Any]:
    """Per drafted house, picture and candidate: the outline's code or area and the draft's
    and the planted mistakes' measures."""
    rows: dict[str, Any] = {}
    for h, d in pictures.items():
        if not d["drafted"]:
            continue
        lon, lat = d["pin"]
        roof = d["roof"]
        planted = planted_of(roof, lon, lat)
        row: dict[str, Any] = {"pictures": {}}
        for pic in ("public", "google"):
            sam = first_file(runs, h, pic, "sam.json")
            none = first_file(runs, h, pic, "none.json")
            if sam is None:
                why = (
                    lc._read(none)["why"]
                    if none
                    else ("no picture" if pic not in d["pictures"] else "not sent")
                )
                row["pictures"][pic] = {"why": why}
                continue
            doc = lc._read(sam)
            entry: dict[str, Any] = {
                "pixel_size_m": round(doc["cut"]["ground_px"], 4),
                "cost_usd": doc["call"]["cost_usd"],
                "predict_seconds": doc["call"]["predict_seconds"],
                "wall_seconds": doc["seconds"],
                "returned": [len(g) for g in doc["instances"]],
                "candidates": {},
            }
            for cand in CANDIDATES:
                rec = outline_record(doc, cand)
                c: dict[str, Any] = {
                    "code": rec.get("code"),
                    "why": rec.get("why"),
                    "area_m2": rec.get("area_m2"),
                    "local_seconds": rec.get("local_seconds"),
                }
                if rec.get("outline"):
                    c["outline"] = rec["outline"]
                    c["measures"] = measures(roof, rec)
                    c["planted"] = {k: outside(r, rec) for k, r in planted.items()}
                entry["candidates"][cand.id] = c
            row["pictures"][pic] = entry
        rows[h] = row
    return rows


def picture_entry(row: Mapping[str, Any], pic: str) -> Mapping[str, Any] | None:
    """The row's entry for a picture of the table (``public_sharp``: the public one at 0.16 m
    or finer, the product's limit)."""
    if pic == "public_sharp":
        e = row["pictures"].get("public")
        if not e or e.get("pixel_size_m") is None or e["pixel_size_m"] > ov.MAX_PIXEL_M:
            return None
        sharp: Mapping[str, Any] = e
        return sharp
    got: Mapping[str, Any] | None = row["pictures"].get(pic)
    return got


def value(row: Mapping[str, Any], pic: str, cand: str) -> float | None:
    e = picture_entry(row, pic)
    if not e or "candidates" not in e:
        return None
    m = e["candidates"][cand].get("measures")
    return None if m is None else float(m["draft_outside"])


def sweep(
    rows: Mapping[str, Any],
    pictures: Mapping[str, Any],
    split: str | None,
    pic: str,
    cand: str,
) -> list[dict[str, Any]]:
    """One line per flag line: wrong caught (named), fitting and unclear flagged, planted
    mistakes caught on fitting drafts, the houses compared."""
    hs = [h for h in rows if split is None or pictures[h]["split"] == split]
    out = []
    for line in LINES:
        wrong, fits, unclear = [], [], []
        n_wrong = n_fits = n_unclear = 0
        planted = {k: [0, 0] for k in cs.BREAKS}
        for h in hs:
            v = value(rows[h], pic, cand)
            if v is None:
                continue
            reading = pictures[h]["reading"]
            flagged = v > line
            if reading == "wrong":
                n_wrong += 1
                if flagged:
                    wrong.append(h)
            elif reading == "fits":
                n_fits += 1
                if flagged:
                    fits.append(h)
                e = picture_entry(rows[h], pic)
                assert e is not None
                for k, pv in (e["candidates"][cand].get("planted") or {}).items():
                    if pv is not None:
                        planted[k][1] += 1
                        planted[k][0] += int(pv > line)
            else:
                n_unclear += 1
                if flagged:
                    unclear.append(h)
        out.append(
            {
                "line": line,
                "wrong": wrong,
                "n_wrong": n_wrong,
                "fits": fits,
                "n_fits": n_fits,
                "unclear": unclear,
                "n_unclear": n_unclear,
                "planted": {k: v for k, v in planted.items()},
            }
        )
    return out


def choose(dev: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The rule written before any score was read (research.md): among the lines that flag at
    most :data:`NOISE_LIMIT` of the development fitting drafts, the one catching the most
    planted strips; on a tie the higher line (fewer flags). None when every line is noisier."""
    strip = cs.BREAKS[0]
    quiet = [s for s in dev if s["n_fits"] and len(s["fits"]) / s["n_fits"] <= NOISE_LIMIT]
    if not quiet:
        return None
    return max(quiet, key=lambda s: (s["planted"][strip][0], s["line"]))


def score_stage(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    pictures = lc._read(args.root / "pictures.json")
    runs = [Path(r) for r in args.runs.split(",")]
    for r in runs:
        rec.input(f"run:{r.name}", r / "manifest.json")
    rows = score_rows(runs, pictures)
    lc._write(args.out / "rows.json", rows)
    tables: dict[str, Any] = {}
    for pic in PICTURES:
        for cand in CANDIDATES:
            for split in ("development", "held_out", None):
                key = f"{pic}|{cand.id}|{split or 'all'}"
                tables[key] = sweep(rows, pictures, split, pic, cand.id)
    chosen: dict[str, Any] = {}
    for pic in PICTURES:
        best = None
        for cand in CANDIDATES:
            got = choose(tables[f"{pic}|{cand.id}|development"])
            strip = cs.BREAKS[0]
            if got is not None and (
                best is None or got["planted"][strip][0] > best[1]["planted"][strip][0]
            ):
                best = (cand.id, got)
        chosen[pic] = None if best is None else {"candidate": best[0], "line": best[1]["line"]}
    lc._write(args.out / "score.json", {"tables": tables, "chosen": chosen})
    lc._write(args.out / "compare.json", side_by_side(rows, pictures, chosen))
    for h, row in rows.items():
        rec.case(h, "passed", detail={p: sorted(e) for p, e in row["pictures"].items()})
    rec.finish({"houses": len(rows), "chosen": chosen})
    return 0


# ------------------------------------------------------------------ side by side (free)

Value = tuple[float | None, dict[str, float | None]]


def sam3_values(rows: Mapping[str, Any], pic: str, cand: str) -> dict[str, Value]:
    out: dict[str, Value] = {}
    for h, row in rows.items():
        e = picture_entry(row, pic)
        if not e or "candidates" not in e:
            continue
        c = e["candidates"][cand]
        if c.get("measures"):
            out[h] = (c["measures"]["draft_outside"], dict(c.get("planted") or {}))
    return out


def m2f_values(pic: str) -> dict[str, Value]:
    """Section 175's Mask2Former measures (stored, ``overhead_check/v1/run1/score.json``)."""
    out: dict[str, Value] = {}
    for h, row in lc._read(OVERHEAD_RUN / "score.json")["coverage"].items():
        e = (row.get("pictures") or {}).get(pic) or {}
        m = e.get("measures")
        if m:
            planted = {
                k: (v or {}).get("draft_outside") for k, v in (e.get("planted") or {}).items()
            }
            out[h] = (m["draft_outside"], planted)
    return out


def earth_values(reach: str) -> dict[str, Value]:
    """Section 181's Earth outline measures (stored, ``earth_strip_check.json``)."""
    out: dict[str, Value] = {}
    if not EARTH_STRIP.is_file():
        return out
    for x in lc._read(EARTH_STRIP)["houses"]:
        r = ((x.get("outlines") or {}).get("product outline") or {}).get(f"reach {reach}") or {}
        if r.get("draft"):
            planted = {k: (v or {}).get("outside") for k, v in (r.get("planted") or {}).items()}
            out[x["house"]] = (r["draft"]["outside"], planted)
    return out


def judged(
    values: Mapping[str, Value], houses: Iterable[str], pictures: Mapping[str, Any], line: float
) -> dict[str, Any]:
    """Wrong drafts caught, fitting and unclear drafts flagged and planted mistakes caught on
    the fitting drafts, at ``line``, over ``houses``."""
    out: dict[str, Any] = {
        "line": line,
        "houses": 0,
        "wrong": [],
        "n_wrong": 0,
        "fits": [],
        "n_fits": 0,
        "unclear": [],
        "n_unclear": 0,
        "planted": {k: [0, 0] for k in cs.BREAKS},
    }
    for h in sorted(houses):
        if h not in values or values[h][0] is None:
            continue
        v, planted = values[h]
        assert v is not None
        out["houses"] += 1
        reading = pictures[h]["reading"]
        kind = reading if reading in ("wrong", "fits") else "unclear"
        out[f"n_{kind}"] += 1
        if v > line:
            out[kind].append(h)
        if kind == "fits":
            for k in cs.BREAKS:
                pv = planted.get(k)
                if pv is not None:
                    out["planted"][k][1] += 1
                    out["planted"][k][0] += int(pv > line)
    return out


#: The methods side by side: (id, name, values, its own line).
def methods(
    rows: Mapping[str, Any], chosen: Mapping[str, Any]
) -> list[tuple[str, str, Any, float]]:
    pub = chosen.get("public") or {"candidate": "building", "line": 0.3}
    goo = chosen.get("google") or {"candidate": "building", "line": 0.2}
    return [
        (
            "m2f_public",
            "Mask2Former, public 0.16 m or finer (section 175)",
            m2f_values("public"),
            0.2,
        ),
        (
            "sam3_public",
            f"SAM 3 {pub['candidate']!r}, public any pixel",
            sam3_values(rows, "public", pub["candidate"]),
            pub["line"],
        ),
        (
            "sam3_public_sharp",
            f"SAM 3 {pub['candidate']!r}, public 0.16 m or finer",
            sam3_values(rows, "public_sharp", pub["candidate"]),
            pub["line"],
        ),
        (
            "sam3_google",
            f"SAM 3 {goo['candidate']!r}, Google top view",
            sam3_values(rows, "google", goo["candidate"]),
            goo["line"],
        ),
        ("earth_1m", "Earth 3D outline, reach 1 m (section 181)", earth_values("1 m"), 0.2),
        ("earth_2m", "Earth 3D outline, reach 2 m (section 181)", earth_values("2 m"), 0.2),
    ]


def side_by_side(
    rows: Mapping[str, Any], pictures: Mapping[str, Any], chosen: Mapping[str, Any]
) -> dict[str, Any]:
    """Each method on its own houses at its own line and at 20 %, and each pair on the houses
    both compared (the same houses)."""
    ms = methods(rows, chosen)
    own = {
        mid: {
            "name": name,
            "own_line": judged(vals, vals, pictures, line),
            "at_20": judged(vals, vals, pictures, 0.2),
        }
        for mid, name, vals, line in ms
    }
    pairs = [
        ("m2f_public", "sam3_public_sharp"),
        ("m2f_public", "sam3_public"),
        ("earth_1m", "sam3_google"),
        ("earth_2m", "sam3_google"),
        ("sam3_public", "sam3_google"),
    ]
    by = {mid: (vals, line) for mid, _, vals, line in ms}
    same: dict[str, Any] = {}
    for a, b in pairs:
        houses = set(by[a][0]) & set(by[b][0])
        same[f"{a}|{b}"] = {
            "houses": sorted(houses),
            a: {
                "own_line": judged(by[a][0], houses, pictures, by[a][1]),
                "at_20": judged(by[a][0], houses, pictures, 0.2),
            },
            b: {
                "own_line": judged(by[b][0], houses, pictures, by[b][1]),
                "at_20": judged(by[b][0], houses, pictures, 0.2),
            },
        }
    return {"own": own, "same_houses": same}


# ------------------------------------------------------------------ the product path (paid)


def product_stage(args: argparse.Namespace) -> int:
    """The product's own function (:func:`basis.geo.overhead.outline_at_sam3`: one phrase, the
    product's score) on a few houses and pictures, every call on the ledger, its outline set
    against the harness's for the same candidate (the share of the draft outside, the ring's
    overlap)."""
    from basis.config import load_settings
    from basis.geo import polygons
    from basis.llm.call import CallContext
    from basis.llm.provider import Budget
    from basis.vision.localize import build_replicate_localizer
    from evals import site_draft_run as sdr

    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    spent = spent_usd(args.root)
    budget = Budget(remaining_usd=max(0.0, args.cap_usd - spent))
    settings = load_settings(args.env_file)
    secret = settings.replicate_api_token
    token = secret.get_secret_value().strip() if secret else ""
    if not token:
        rec.finish(None, status=record.STATUS_FAILED, exit_code=2, error="no token")
        return 2
    localizer = build_replicate_localizer(token, args.version, concurrency=1, budget=budget)
    pictures = lc._read(args.root / "pictures.json")
    rows = lc._read(Path(args.score) / "rows.json")
    ctx = CallContext(
        study_id=uuid.uuid4(),
        run_id=None,
        activity="evals.overhead_sam3.product",
        budget=budget,
        recorder=rec.recorder,
    )
    out: list[dict[str, Any]] = []

    async def go() -> None:
        try:
            for job in args.jobs.split(","):
                h, pic = job.split("/")
                if spent_usd(args.root) + MAX_CALL_USD > args.cap_usd:
                    break
                d = pictures[h]
                lon, lat = d["pin"]

                async def ledger(c: Any, what: str = job) -> None:
                    await sdr.ledger_sam(ctx, c, args.version, f"product:{what}")

                got = await ov.outline_at_sam3(
                    view_of(pic, d["pictures"][pic]), lon, lat, localizer, ledger=ledger
                )
                harness = rows[h]["pictures"][pic]["candidates"]["building"]
                row: dict[str, Any] = {
                    "job": job,
                    "product_code": got.get("code"),
                    "product_why": got.get("why"),
                    "harness_code": harness.get("code"),
                    "cost_usd": got.get("cost_usd"),
                    "seconds": got.get("seconds"),
                }
                if got.get("outline") and harness.get("outline"):
                    lon0, lat0 = d["pin"]
                    from evals.overhead_check import local

                    a = local(got["outline"], lon0, lat0)
                    b = local(harness["outline"], lon0, lat0)
                    row["ring_iou"] = round(polygons.iou(a, b), 4)
                    row["product_outside"] = outside(d["roof"], got)
                    row["harness_outside"] = harness["measures"]["draft_outside"]
                out.append(row)
                rec.case(job, "passed", detail=row)
                print(json.dumps(row), flush=True)
        finally:
            await localizer.client.aclose()

    asyncio.run(go())
    lc._write(args.out / "product.json", {"rows": out})
    rec.finish({"jobs": len(out), "task_spent_usd": spent_usd(args.root)})
    return 0


# ------------------------------------------------------------------ repeat (free)


def repeat_stage(args: argparse.Namespace) -> int:
    """The second run's instances against the first's: per house and picture and prompt, the
    count, and the mask IoU of each instance with the first run's best match."""
    from basis.vision.localize import Instance, mask_iou

    a, b = Path(args.first), Path(args.second)
    out: list[dict[str, Any]] = []
    for sam_b in sorted(b.glob("*/*/sam.json")):
        rel = sam_b.relative_to(b)
        sam_a = a / rel
        if not sam_a.is_file():
            continue
        da, db = lc._read(sam_a), lc._read(sam_b)
        for pid, ga, gb in zip(da["prompts"], da["instances"], db["instances"], strict=True):
            ia = [Instance.model_validate(x) for x in ga]
            ib = [Instance.model_validate(x) for x in gb]
            ious = []
            for x in ib:
                if x.mask is None:
                    continue
                best = max(
                    (mask_iou(x.mask.decode(), y.mask.decode()) for y in ia if y.mask is not None),
                    default=0.0,
                )
                ious.append(round(best, 4))
            out.append(
                {
                    "job": str(rel.parent),
                    "prompt": pid,
                    "first": len(ia),
                    "second": len(ib),
                    "min_iou": min(ious) if ious else None,
                    "scores_first": [round(i.score, 4) for i in ia],
                    "scores_second": [round(i.score, 4) for i in ib],
                }
            )
    lc._write(Path(args.out), {"rows": out})
    same = sum(1 for r in out if r["first"] == r["second"] and (r["min_iou"] in (None, 1.0)))
    print(json.dumps({"prompt_rows": len(out), "identical": same}))
    return 0


# ------------------------------------------------------------------ every outline drawn (free)

COLOURS: Final = {
    "draft": (230, 40, 40),
    "roof": (0, 220, 255),
    "building": (255, 220, 0),
    "pin": (255, 0, 255),
    "m2f": (60, 255, 60),
}


def to_sent_px(
    doc: Mapping[str, Any], ring: Sequence[Sequence[float]]
) -> list[tuple[float, float]]:
    """A lon/lat ring on the picture as sent (pixels)."""
    from basis.geo.geometry import to_mercator

    c = doc["cut"]
    w, h = c["size"]
    sw, sh = doc["sent"]
    fx, fy = sw / w, sh / h
    out = []
    for lon, lat in ring:
        x, y = to_mercator(float(lon), float(lat))
        out.append(((x - c["x0"]) / c["merc_px"] * fx, (c["y0"] - y) / c["merc_py"] * fy))
    return out


def draw(
    folder: Path,
    roof: Sequence[Sequence[float]] | None,
    outlines: Mapping[str, Sequence[Sequence[float]] | None],
    lines: Sequence[str],
    to: Path,
    scale: int = 1,
) -> None:
    """The picture as sent with the draft (red) and each outline drawn, captioned."""
    from PIL import Image, ImageDraw

    doc = lc._read(folder / "sam.json")
    with Image.open(folder / "sent.jpg") as im:
        img = im.convert("RGB")
    if img.width < 600:
        scale = max(scale, math.ceil(600 / img.width))
    img = img.resize((img.width * scale, img.height * scale), Image.Resampling.NEAREST)
    d = ImageDraw.Draw(img)
    width = max(2, img.width // 300)

    def poly(ring: Sequence[Sequence[float]], colour: tuple[int, int, int]) -> None:
        pts = [(x * scale, y * scale) for x, y in to_sent_px(doc, ring)]
        if len(pts) >= 3:
            d.line([*pts, pts[0]], fill=colour, width=width)

    for name, ring in outlines.items():
        if ring:
            poly(ring, COLOURS.get(name, (255, 255, 255)))
    if roof:
        poly(roof, COLOURS["draft"])
    c = doc["cut"]
    sw, sh = doc["sent"]
    px = (c["col"] + 0.5) * sw / c["size"][0] * scale
    py = (c["row"] + 0.5) * sh / c["size"][1] * scale
    d.ellipse((px - 5, py - 5, px + 5, py + 5), outline=(255, 255, 255), width=2)
    band = 16 * (len(lines) + 1)
    out = Image.new("RGB", (img.width, img.height + band), (255, 255, 255))
    out.paste(img, (0, 0))
    dd = ImageDraw.Draw(out)
    for i, text in enumerate(lines):
        dd.text((6, img.height + 4 + 16 * i), text, fill=(0, 0, 0))
    to.parent.mkdir(parents=True, exist_ok=True)
    out.save(to, quality=88)


def draw_stage(args: argparse.Namespace) -> int:
    """Every house and picture of the score's rows: the draft, SAM 3's "roof", "building" and
    pin outlines, with the shares outside."""
    pictures = lc._read(args.root / "pictures.json")
    rows = lc._read(Path(args.score) / "rows.json")
    runs = [Path(r) for r in args.runs.split(",")]
    wanted = None if args.houses == "all" else set(args.houses.split(","))
    n = 0
    for h, row in rows.items():
        if wanted is not None and h not in wanted:
            continue
        for pic, e in row["pictures"].items():
            folder = first_file(runs, h, pic, "sam.json")
            if folder is None or "candidates" not in e:
                continue
            outlines = {k: e["candidates"][k].get("outline") for k in ("roof", "building", "pin")}
            lines = [f"{h} {pic} ({pictures[h]['reading']}, {pictures[h]['split']})"]
            for k in ("roof", "building", "pin"):
                cc = e["candidates"][k]
                m = cc.get("measures")
                lines.append(
                    f"{k}: "
                    + (
                        f"draft outside {m['draft_outside']:.0%}, picture missed "
                        f"{m['picture_missed']:.0%}, moved {m['move_m']:.1f} m"
                        if m
                        else f"no outline ({cc.get('why')})"
                    )
                )
            draw(
                folder.parent,
                pictures[h]["roof"],
                outlines,
                lines,
                Path(args.out) / f"{h}_{pic}.jpg",
            )
            n += 1
    print(json.dumps({"pictures": n}))
    return 0


# ------------------------------------------------------------------ founder pictures (free)


def founder_stage(args: argparse.Namespace) -> int:
    """Numbered steps for one house and picture, from the picture at the pin to the sentence
    the engineer reads: the draft, SAM 3's "building" instances and the one at the pin, the
    part of the draft outside it after the slide, the verdict at the line."""
    import numpy as np
    from PIL import Image, ImageDraw

    from basis.geo import polygons

    pictures = lc._read(args.root / "pictures.json")
    runs = [Path(r) for r in args.runs.split(",")]
    h, pic = args.house.split("/")
    folder = first_file(runs, h, pic, "sam.json")
    assert folder is not None
    folder = folder.parent
    d = lc._read(folder / "sam.json")
    roof = pictures[h]["roof"]
    cand = next(c for c in CANDIDATES if c.id == args.candidate)
    rec = outline_record(d, cand)
    rule = md.OverheadRule(outside_max=args.line)
    verdict = md.overhead_verdict({"roof_outline": roof}, rec, rule)
    assert verdict is not None
    out = Path(args.out) / f"{h}_{pic}"
    out.mkdir(parents=True, exist_ok=True)
    with Image.open(folder / "sent.jpg") as im:
        base = im.convert("RGB")
    scale = max(1, math.ceil(900 / base.width))
    base = base.resize((base.width * scale, base.height * scale), Image.Resampling.LANCZOS)
    w = max(3, base.width // 250)

    def px(ring: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
        return [(x * scale, y * scale) for x, y in to_sent_px(d, ring)]

    def caption(img: Any, lines: Sequence[str], name: str) -> None:
        band = 22 * len(lines) + 12
        c = Image.new("RGB", (img.width, img.height + band), (255, 255, 255))
        c.paste(img, (0, 0))
        dd = ImageDraw.Draw(c)
        for i, t in enumerate(lines):
            dd.text((10, img.height + 6 + 22 * i), t, fill=(0, 0, 0), font_size=17)
        c.save(out / name, quality=90)

    c = d["cut"]
    sw, sh = d["sent"]
    pin = (
        (c["col"] + 0.5) * sw / c["size"][0] * scale,
        (c["row"] + 0.5) * sh / c["size"][1] * scale,
    )

    def with_pin(img: Any) -> Any:
        dd = ImageDraw.Draw(img)
        dd.ellipse(
            (pin[0] - 7, pin[1] - 7, pin[0] + 7, pin[1] + 7), outline=(255, 255, 255), width=3
        )
        return img

    where = "Google's straight-down view (8.4 cm)" if pic == "google" else "the public aerial photo"
    caption(
        with_pin(base.copy()),
        [
            f"1. {h}: {where}, 80 m round the pin (the white circle).",
            f"   Reading: the lidar draft {pictures[h]['reading']}.",
        ],
        "1_picture.jpg",
    )
    img = with_pin(base.copy())
    ImageDraw.Draw(img).line([*px(roof), px(roof)[0]], fill=COLOURS["draft"], width=w)
    caption(
        img, ["2. The lidar roof draft (red): what Basis would price the roof from."], "2_draft.jpg"
    )
    img = with_pin(base.copy())
    from basis.vision.localize import Instance

    k = d["prompts"].index("building")
    for raw in d["instances"][k]:
        i = Instance.model_validate(raw)
        if i.mask is None or i.score < cand.min_score:
            continue
        m = np.asarray(i.mask.decode(), dtype=bool)
        mm = Image.fromarray((m * 90).astype("uint8")).resize(img.size, Image.Resampling.NEAREST)
        tint = Image.new("RGBA", img.size, (255, 220, 0, 0))
        tint.putalpha(mm)
        img = Image.alpha_composite(img.convert("RGBA"), tint).convert("RGB")
    if rec.get("outline"):
        dd = ImageDraw.Draw(img)
        dd.line([*px(rec["outline"]), px(rec["outline"])[0]], fill=COLOURS["building"], width=w)
    caption(
        img,
        [
            '3. SAM 3 asked for "building": each building it found is tinted yellow;',
            "   the one at the pin is outlined. A neighbour's roof is its own building.",
        ],
        "3_sam3.jpg",
    )
    # 4: the part of the draft outside SAM 3's building after the slide.
    lon0, lat0 = roof[0]
    g = md._local_m(roof, lon0, lat0)
    p = md._local_m(rec["outline"], lon0, lat0)
    _, (de, dn) = polygons.aligned_iou(g, p, md.OVERHEAD_REACH_M)
    kk = 6_371_008.8 * math.cos(math.radians(lat0))
    moved = [
        [lon0 + math.degrees((e + de) / kk), lat0 + math.degrees((n + dn) / 6_371_008.8)]
        for e, n in p
    ]
    a = Image.new("L", img.size, 0)
    ImageDraw.Draw(a).polygon(px(roof), fill=255)
    b = Image.new("L", img.size, 0)
    ImageDraw.Draw(b).polygon(px(moved), fill=255)
    outside_mask = (np.asarray(a) > 0) & ~(np.asarray(b) > 0)
    img = with_pin(base.copy())
    shade = Image.new("RGBA", img.size, (230, 40, 40, 0))
    shade.putalpha(Image.fromarray((outside_mask * 150).astype("uint8")))
    img = Image.alpha_composite(img.convert("RGBA"), shade).convert("RGB")
    dd = ImageDraw.Draw(img)
    dd.line([*px(moved), px(moved)[0]], fill=COLOURS["building"], width=w)
    dd.line([*px(roof), px(roof)[0]], fill=COLOURS["draft"], width=max(2, w // 2))
    share = verdict.measures.draft_outside
    caption(
        img,
        [
            f"4. SAM 3's building slid onto the draft by {math.hypot(de, dn):.1f} m "
            "(registration),",
            f"   the draft outside it shaded red: {share:.0%} of the drafted roof.",
        ],
        "4_outside.jpg",
    )
    said = verdict.text
    lines = (
        [
            f"5. {share:.0%} is over the {args.line:.0%} line: "
            "the roof row is flagged for the engineer."
        ]
        if verdict.problems
        else [f"5. {share:.0%} is under the {args.line:.0%} line: the roof passes this check."]
    )
    words = said.split()
    chunk: list[str] = []
    for word in words:
        if len(" ".join([*chunk, word])) > 90:
            lines.append("   " + " ".join(chunk))
            chunk = []
        chunk.append(word)
    if chunk:
        lines.append("   " + " ".join(chunk))
    caption(img, lines, "5_verdict.jpg")
    lc._write(
        out / "numbers.json",
        {
            "house": h,
            "picture": pic,
            "candidate": cand.id,
            "line": args.line,
            "draft_outside": round(share, 4),
            "move_m": round(math.hypot(de, dn), 3),
            "flagged": bool(verdict.problems),
            "text": said,
        },
    )
    print(json.dumps({"house": h, "outside": round(share, 4), "flagged": bool(verdict.problems)}))
    return 0


# ------------------------------------------------------------------ cli


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="evals.overhead_sam3")
    p.add_argument("--root", type=Path, default=ROOT)
    sub = p.add_subparsers(dest="stage", required=True)
    sub.add_parser("pictures")
    r = sub.add_parser("run")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--houses", default="all")
    r.add_argument("--pictures", default="public,google")
    r.add_argument("--cap-usd", type=float, default=CAP_USD)
    r.add_argument("--env-file", default=None)
    r.add_argument("--version", default=None)
    s = sub.add_parser("score")
    s.add_argument("--runs", required=True)
    s.add_argument("--out", type=Path, required=True)
    dr = sub.add_parser("draw")
    dr.add_argument("--runs", required=True)
    dr.add_argument("--score", required=True)
    dr.add_argument("--out", required=True)
    dr.add_argument("--houses", default="all")
    pr = sub.add_parser("product")
    pr.add_argument("--out", type=Path, required=True)
    pr.add_argument("--score", required=True)
    pr.add_argument("--jobs", required=True)
    pr.add_argument("--cap-usd", type=float, default=CAP_USD)
    pr.add_argument("--env-file", default=None)
    pr.add_argument("--version", default=None)
    fo = sub.add_parser("founder")
    fo.add_argument("--runs", required=True)
    fo.add_argument("--out", required=True)
    fo.add_argument("--house", required=True)
    fo.add_argument("--candidate", default="building")
    fo.add_argument("--line", type=float, default=0.2)
    q = sub.add_parser("repeat")
    q.add_argument("--first", required=True)
    q.add_argument("--second", required=True)
    q.add_argument("--out", required=True)
    args = p.parse_args(argv)
    if args.stage in ("run", "product") and args.version is None:
        from basis.config import Settings

        args.version = Settings().sam3_replicate_version
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    stage = {
        "pictures": pictures_stage,
        "run": run_stage,
        "score": score_stage,
        "repeat": repeat_stage,
        "draw": draw_stage,
        "product": product_stage,
        "founder": founder_stage,
    }[args.stage]
    return stage(args)


if __name__ == "__main__":
    sys.exit(main())


__all__ = [
    "CANDIDATES",
    "LINES",
    "Candidate",
    "choose",
    "google_views",
    "instances_of",
    "outline_record",
    "spent_usd",
    "sweep",
]
