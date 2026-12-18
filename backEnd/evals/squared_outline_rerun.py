"""``python -m evals.squared_outline_rerun``: the 199 coverage houses read again under today's
``main`` with ``GEO_LIDAR_OUTLINE`` ``grid`` and ``squared``, and the surveyed houses with both
(EVAL_REPORT 193).

Section 172.10 recommends switching the roof outline to ``squared``; section 173.6 counted 170
drafted houses under ``grid`` against 161 under ``squared``. This harness asks whether that gap
is the outline's or the harness's, house by house, on the product's own code and today's
defaults (every shell fix, ``MEASURE_DRAFTS_CUT_ROOF=refuse``, ``MEASURE_DRAFTS_SIZE_CHECK=refuse``,
``MEASURE_DRAFTS_WALL_HEIGHT=reread``, the shape and overhead checks off):

* **Every house's points.** Section 173 re-read only the houses whose points the first coverage
  run had kept for the very survey and area the gather read (182). Here the points come from
  wherever they are stored: the coverage run (and its newer survey, 154.8), the second source's
  run (NOAA, section 137), the third source's run (the 3DEP tiles, section 165, for the house
  the re-run's gather found no lidar for and today's default ``GEO_LIDAR_FALLBACK=noaa+usgs``
  reads), and, for the houses whose gather read a larger area than any stored points
  (``GEO_LIDAR_AREA=footprint``), the points fetched again through the product's reader
  (``fetch``: public 3DEP point clouds, free).
* **The shell** under each outline is :func:`evals.draft_shape_check.derive_record` (the
  gather's own ``derive_kept``, the nine wall-height re-reads, the datum shift); the grid read is
  checked against the shell the gather stored, corner for corner.
* **The rows** are :func:`basis.domain.measure_drafts.exterior_drafts` under every
  ``MEASURE_DRAFTS_*`` setting :class:`basis.config.Settings` holds today, as ``process_assets``
  passes them.
* **Readings** (fits, wrong, unclear) are section 159's and 173's (by picture), a squared roof
  carrying the grid roof's reading only where the two overlap at least
  :data:`evals.draft_shape_check.SAME_ROOF`; this section's own looks (``--looks``) replace them.
* **Truth**: the county's surveyed roof outlines (Fairfax, section 128) and the HABS drawings
  (sections 105 and 151), through the same pipeline.

Stages: ``fetch`` (network, free), ``derive`` (``--part k/n``), ``score``, ``truth``, ``same``
(two runs compared file by file), ``pictures`` and ``founder`` (private pictures). The houses
are private homes: every file this writes goes under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.squared_outline_rerun fetch --points DIR
    uv run python -m evals.squared_outline_rerun derive --out RUN --points DIR --part 0/4
    uv run python -m evals.squared_outline_rerun score --out RUN --points DIR [--looks LOOKS]
    uv run python -m evals.squared_outline_rerun truth --out RUN
    uv run python -m evals.squared_outline_rerun same --out RUN --other RUN2
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import re
import statistics
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.geo import datum, lidar, polygons, shell, structures
from basis.geo.geometry import to_mercator
from basis.geo.http import PoliteClient
from evals import draft_shape_check as dsc
from evals import lidar_coverage as lc
from evals import measure_points, record
from evals import measure_truth as mt
from evals import outline_eval as oe
from evals import site_truth as st
from evals.outline_points import buildings_of, house_outline, interior_point

COMPONENT: Final = "squared_outline_rerun"
VERSION: Final = "v1"
OUTLINES: Final = dsc.OUTLINES
DATA: Final = dsc.DATA
#: Section 137's second-source run: the NOAA points of the houses the federal index lacks.
SECOND: Final = DATA / "lidar_coverage" / "fallback_2026-12-15" / "run1" / "houses"
#: Section 165's third-source run: the 3DEP tiles' points (h044 among the coverage houses).
THIRD: Final = DATA / "lidar_coverage" / "usgs_tiles_2026-12-15" / "run4" / "read" / "houses"
#: Section 173's run: its readings and looks (the labels), and its squared roofs.
RUN_173: Final = DATA / "verification" / "draft_shape_check" / "v1" / "run1"
FAIRFAX_POINTS: Final = DATA / "site_truth" / "lidar"
FAIRFAX_FOOTPRINTS: Final = (
    DATA / "lidar_coverage" / "keep_2026-12-15" / "run1" / "structures_fairfax.json"
)
HABS_POINTS: Final = DATA / "measure_truth" / "geo"
#: Two reads of a row differ when they are more than this far apart (the brief's line).
APART_PCT: Final = 5.0
SQM_TO_SF: Final = 1 / (0.3048 * 0.3048)
M_TO_FT: Final = 1 / 0.3048

Ring = list[tuple[float, float]]


# ------------------------------------------------------------------ one house's inputs


@dataclass(frozen=True, slots=True)
class Case:
    """One coverage house as today's gather would read it."""

    name: str
    pin: tuple[float, float]
    box_lonlat: tuple[float, ...] | None
    project: str | None
    year: int | None
    source_name: str | None
    shift: tuple[float, float]
    structure: Mapping[str, Any] | None
    #: The shell the re-run's gather stored (grid), or None.
    stored: Mapping[str, Any] | None
    points: Path | None
    #: Where the points came from (:func:`locate`), or why there are none.
    origin: str


def _matches(folder: Path, project: str | None, box: Sequence[float] | None) -> bool:
    meta = folder / "points.json"
    if not meta.is_file() or not (folder / "points.npz").is_file():
        return False
    m = lc._read(meta)
    return bool(m.get("project") == project and list(m.get("box_lonlat") or []) == list(box or []))


def locate(
    h: str, project: str | None, box: Sequence[float] | None, fetched: Path | None
) -> tuple[Path | None, str]:
    """The stored points of this survey over this area, and where they are kept: the coverage
    run, its newer survey, the second source's run, or this run's own fetch."""
    places = [
        (dsc.POINTS / "houses" / h, "coverage run"),
        (dsc.POINTS / "houses" / h / "newer", "coverage run, newer survey"),
        (SECOND / h, "second source (NOAA)"),
    ]
    if fetched is not None:
        places.append((fetched / h, "fetched again"))
    for folder, origin in places:
        if _matches(folder, project, box):
            return folder, origin
    return None, "no stored points for this survey and area"


def third_source_case(h: str, pin: tuple[float, float], folder: Path) -> Case:
    """A house the re-run's gather found no lidar for, read from the 3DEP tiles' stored points
    (``GEO_LIDAR_FALLBACK=noaa+usgs``, section 165), with the footprint on record that run kept
    picked as the gather picks it (:func:`basis.geo.structures.pick`)."""
    meta = lc._read(folder / "points.json")
    house = lc._read(folder / "house.json")
    ring = house.get("ring") or []
    feature = {"geometry": {"type": "Polygon", "coordinates": [ring]}, "properties": {}}
    found = structures.pick([feature], pin) if len(ring) >= 3 else None
    project = str(meta.get("project") or "") or None
    result = lc._read(folder / "result.json") if (folder / "result.json").is_file() else {}
    year = result.get("year")
    return Case(
        h,
        pin,
        tuple(float(v) for v in meta["box_lonlat"]),
        project,
        int(year) if isinstance(year, int) else None,
        "USGS 3DEP lidar work-unit tiles",
        datum.lidar_shift_m(pin[1], pin[0]),
        None if found is None else structures.as_record(found),
        None,
        folder,
        "third source (3DEP tiles)",
    )


def load_cases(fetched: Path | None = None) -> dict[str, Case]:
    out: dict[str, Case] = {}
    for h, house in dsc.load_houses().items():
        lid = house.lidar
        box = lid.get("box_lonlat")
        if box:
            folder, origin = locate(h, lid.get("project"), box, fetched)
            year = lid.get("year")
            out[h] = Case(
                h,
                house.pin,
                tuple(float(v) for v in box),
                lid.get("project"),
                int(year) if isinstance(year, int) else None,
                lid.get("source_name"),
                house.shift,
                house.structure,
                house.shell,
                folder,
                origin,
            )
        elif (THIRD / h / "points.npz").is_file():
            out[h] = third_source_case(h, house.pin, THIRD / h)
        else:
            out[h] = Case(h, house.pin, None, None, None, None, lidar.NO_SHIFT, None, None, None,
                          "no lidar from any source")  # fmt: skip
    return out


# ------------------------------------------------------------------ fetch


async def fetch_points(
    cases: Sequence[Case], to: Path, *, interval_s: float = 1.0
) -> list[dict[str, Any]]:
    """The points of each house's gathered survey over the gathered area, through the product's
    reader (:func:`basis.geo.shell.read_points`, the gather's node limit and ranking). Public
    3DEP point clouds; nothing paid. A read of another survey is kept apart and said."""
    s = Settings()
    client = PoliteClient(host_interval_s=interval_s)
    done = []
    try:
        for c in cases:
            assert c.box_lonlat is not None
            folder = to / c.name
            if _matches(folder, c.project, c.box_lonlat):
                continue
            started, before = time.monotonic(), client.requests
            b = c.box_lonlat
            read = await shell.read_points(
                client,
                c.pin[0],
                c.pin[1],
                (b[0], b[1], b[2], b[3]),
                max_nodes=s.geo_lidar_max_nodes,
                suffix_year=s.geo_lidar_suffix_year,
            )
            row: dict[str, Any] = {"house": c.name, "asked": c.project}
            if read is None:
                row["got"] = None
            else:
                folder.mkdir(parents=True, exist_ok=True)
                measure_points.save_points(folder, read)
                lc._write(
                    folder / "points.json",
                    {
                        "project": read.project,
                        "ept_url": read.ept_url,
                        "nodes": read.nodes,
                        "bytes": read.bytes,
                        "skipped": list(read.skipped),
                        "points": int(read.points.x.size),
                        "box_lonlat": list(b),
                        "seconds": round(time.monotonic() - started, 2),
                        "requests": client.requests - before,
                    },
                )
                row.update(got=read.project, points=int(read.points.x.size), bytes=read.bytes)
            print(row, flush=True)
            done.append(row)
    finally:
        await client.aclose()
    return done


def fetch(args: argparse.Namespace) -> int:
    cases = load_cases(args.points)
    need = [c for c in cases.values() if c.box_lonlat is not None and c.points is None]
    # The fetch is a run of its own in the verification tree, so the registry lists it.
    rec = record.EvalRun.begin(
        args.points, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rows = asyncio.run(fetch_points(need, args.points))
    for row in rows:
        ok = row.get("got") is not None and row["got"] == row["asked"]
        rec.case(row["house"], "passed" if ok else "failed", detail=row)
    rec.finish({"fetched": len(rows)})
    return 0


# ------------------------------------------------------------------ derive


def derive(args: argparse.Namespace) -> int:
    out: Path = args.out
    folder = out / "derived"
    folder.mkdir(parents=True, exist_ok=True)
    k, n = (int(v) for v in args.part.split("/"))
    rec = record.EvalRun.begin(
        out / "logs" / f"derive_{k}of{n}", harness=__name__, args=args, component=COMPONENT,
        version=VERSION,
    )  # fmt: skip
    settings = Settings()
    cases = [c for c in load_cases(args.points).values() if c.points is not None]
    mine = cases[k::n]
    for c in mine:
        path = folder / f"{c.name}.json"
        if path.is_file():
            continue
        assert c.points is not None and c.box_lonlat is not None
        pts = measure_points.load_points(c.points)
        doc: dict[str, Any] = {"origin": c.origin}
        for outline in OUTLINES:
            t0 = time.perf_counter()
            doc[outline] = dsc.derive_record(
                pts, c.pin, c.box_lonlat, c.shift, c.structure, outline, settings
            )
            doc[f"{outline}_seconds"] = round(time.perf_counter() - t0, 2)
        lc._write(path, doc)
        same = dsc.same_as_stored(c.stored, doc["grid"]) if c.stored is not None else None
        rec.case(c.name, "passed" if same is None or same["same_roof"] else "failed", detail=same)
    rec.finish({"houses": len(mine)})
    return 0


# ------------------------------------------------------------------ one house's rows


REASON_KINDS: Final = (
    ("size check", re.compile(r"times the building footprint on record")),
    ("cut roof", re.compile(r"comes within 1 m of the edge of the area read")),
    ("wall height", re.compile(r"wall height did not hold")),
    ("shell refused", re.compile(r"the shell was refused")),
    ("no walls", re.compile(r"no walls drafted")),
    ("no roof planes", re.compile(r"no roof planes")),
    ("no eave edge", re.compile(r"no eave edge")),
    ("invalid measurement", re.compile(r"do(es)? not make a valid measurement")),
)
CODE: Final = re.compile(r"BASIS-[A-Z]+-\d{3}")


def reason_kind(text: str) -> str:
    """A short name for why a row was not drafted, with the error code the reason carries."""
    kind = next((name for name, pattern in REASON_KINDS if pattern.search(text)), "other")
    code = CODE.search(text)
    return f"{kind} ({code.group(0)})" if code else kind


def drafts(
    shell_rec: Mapping[str, Any], case: Case, settings: Settings
) -> tuple[dict[str, md.Draft], dict[str, str]]:
    """The rows ``process_assets`` drafts from this shell under today's settings."""
    source = md.ShellSource(
        "rerun", case.project, case.year, shell_rec, case.structure, source_name=case.source_name
    )
    return md.exterior_drafts(
        source,
        {},
        {},
        cut_roof=settings.measure_drafts_cut_roof,
        size_check=settings.measure_drafts_size_check,
        wall_height=settings.measure_drafts_wall_height,
        shape_check=settings.measure_drafts_shape_check,
        overhead_check=settings.measure_drafts_overhead_check,
    )


def row_of(shell_rec: Mapping[str, Any] | None, case: Case, settings: Settings) -> dict[str, Any]:
    """One house under one outline: the rows drafted (quantity as written, and the shape's own
    measure: the roof's plan area, the walls' gross face, the gutter's length), why each other
    row was not, the shell's code, how the outline was drawn, the size ratio."""
    if shell_rec is None:
        return {"outcome": "no shell", "labels": [], "why": case.origin}
    got, skipped = drafts(shell_rec, case, settings)
    labels = [label for label in lc.LABELS if label in got]
    size = md.size_verdict(shell_rec, case.structure)
    rows = {}
    for label in labels:
        d = got[label]
        assert d.shape is not None
        rows[label] = {
            "quantity": float(d.quantity),
            "unit": d.unit,
            # Before the row's factor: the roof's plan area, the walls' gross face, the length.
            "measure": round(float(d.shape.quantity), 2),
            "factor": float(d.factor),
        }
    return {
        "outcome": lc.outcome_of(labels),
        "labels": labels,
        "rows": rows,
        "skipped": {label: skipped[label] for label in lc.LABELS if label in skipped},
        "skipped_kind": {
            label: reason_kind(skipped[label]) for label in lc.LABELS if label in skipped
        },
        "shell_code": shell_rec.get("code"),
        "outline_method": shell_rec.get("outline_method", "grid"),
        "reaches_box_edge": shell_rec.get("reaches_box_edge"),
        "roof_plan_m2": shell_rec.get("roof_plan_m2"),
        "kept_to_footprint": "kept_to_footprint" in shell_rec,
        "size_ratio": None if size is None else round(float(size.ratio), 3),
        "corners": corners(shell_rec.get("roof_outline") or []),
    }


def corners(ring: Sequence[Sequence[float]]) -> int:
    """A stored ring's corners (a ring that repeats its first corner at the end counts it once)."""
    n = len(ring)
    return n - 1 if n > 1 and list(ring[0]) == list(ring[-1]) else n


def roof_iou(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> float | None:
    """The overlap of two shells' roof outlines on the ground (None where either has none)."""
    ra, rb = (a or {}).get("roof_outline"), (b or {}).get("roof_outline")
    if not ra or not rb or len(ra) < 3 or len(rb) < 3:
        return None
    lon0, lat0 = ra[0]
    return round(polygons.iou(dsc.local(ra, lon0, lat0), dsc.local(rb, lon0, lat0)), 4)


def apart(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, float]:
    """Each row drafted under both outlines whose quantities differ by more than
    :data:`APART_PCT` (the squared one's change, in %)."""
    out = {}
    for label in lc.LABELS:
        x, y = (a.get("rows") or {}).get(label), (b.get("rows") or {}).get(label)
        if x and y and x["quantity"] > 0:
            change = 100 * (y["quantity"] - x["quantity"]) / x["quantity"]
            if abs(change) > APART_PCT:
                out[label] = round(change, 2)
    return out


# ------------------------------------------------------------------ the readings


def readings(
    rows: Mapping[str, Mapping[str, Mapping[str, Any]]],
    derived: Mapping[str, Mapping[str, Any]],
    looks: Mapping[str, Mapping[str, Any]],
    run_173: Path = RUN_173,
) -> dict[str, dict[str, dict[str, str]]]:
    """Each drafted roof's reading under each outline, and where it comes from: section 173's
    (159's, and 173's own looks), carried to a roof only where it is the roof that was read
    (overlap at least :data:`dsc.SAME_ROOF` with it), and this section's looks over both."""
    old = lc._read(run_173 / "score.json")
    before = old["readings"]
    out: dict[str, dict[str, dict[str, str]]] = {o: {} for o in OUTLINES}
    for outline in OUTLINES:
        for h, row in rows[outline].items():
            if "roof" not in row.get("labels", []):
                continue
            mine = (looks.get(outline) or {}).get(h)
            if mine is not None:
                out[outline][h] = {"reading": str(mine["reading"]), "from": "looks 193"}
                continue
            this = (derived.get(h) or {}).get(outline)
            earlier: Mapping[str, Any] | None = None
            if outline == "squared":
                path = run_173 / "derived" / f"{h}.json"
                earlier = lc._read(path)["squared"] if path.is_file() else None
            got = None
            if earlier is not None and h in before["squared"]:
                same = roof_iou(this, earlier)
                if same is not None and same >= dsc.SAME_ROOF:
                    got = {"reading": before["squared"][h], "from": "173 (squared)"}
            if got is None and h in before["grid"]:
                grid = (derived.get(h) or {}).get("grid")
                same = 1.0 if outline == "grid" else roof_iou(this, grid)
                if same is not None and same >= dsc.SAME_ROOF:
                    got = {
                        "reading": before["grid"][h],
                        "from": "173 (grid)" if outline == "grid" else "173 (grid, carried)",
                    }
            out[outline][h] = got or {"reading": "unread", "from": "none"}
    return out


# ------------------------------------------------------------------ score


def comparison(
    rows: Mapping[str, Mapping[str, Mapping[str, Any]]],
    reads: Mapping[str, Mapping[str, Mapping[str, str]]],
) -> dict[str, Any]:
    """The table the settings review reads: per outline, the houses drafted, the rows, the
    readings of the drafted roofs, and the good and wrong drafts each loses or keeps."""
    out: dict[str, Any] = {}
    for outline in OUTLINES:
        by = rows[outline]
        read = reads[outline]
        roofs = {h for h, r in by.items() if "roof" in r.get("labels", [])}
        any_row = {h for h, r in by.items() if r.get("labels")}
        out[outline] = {
            "houses": len(by),
            "with_shell": sum(1 for r in by.values() if r["outcome"] != "no shell"),
            "drafted_any": len(any_row),
            "drafted_all_three": sum(1 for r in by.values() if r["outcome"] == "drafted"),
            "rows": {
                label: sum(label in r.get("labels", []) for r in by.values()) for label in lc.LABELS
            },  # fmt: skip
            "roof_readings": {
                v: sorted(h for h in roofs if read[h]["reading"] == v)
                for v in ("fits", "unclear", "wrong", "unread")
            },
            "refused": sorted(h for h, r in by.items() if r["outcome"] == "refused"),
        }
    g, s = rows["grid"], rows["squared"]
    gr, sr = reads["grid"], reads["squared"]
    roof_g = {h for h, r in g.items() if "roof" in r.get("labels", [])}
    roof_s = {h for h, r in s.items() if "roof" in r.get("labels", [])}
    out["roof_lost"] = sorted(roof_g - roof_s)
    out["roof_gained"] = sorted(roof_s - roof_g)
    out["good_lost"] = sorted(h for h in roof_g - roof_s if gr[h]["reading"] == "fits")
    out["wrong_dropped"] = sorted(h for h in roof_g - roof_s if gr[h]["reading"] == "wrong")
    out["row_lost"] = {
        label: sorted(h for h in g if label in g[h].get("labels", [])
                      and label not in s.get(h, {}).get("labels", []))
        for label in lc.LABELS
    }  # fmt: skip
    out["row_gained"] = {
        label: sorted(h for h in s if label in s[h].get("labels", [])
                      and label not in g.get(h, {}).get("labels", []))
        for label in lc.LABELS
    }  # fmt: skip
    out["reading_changed"] = sorted(
        h for h in roof_g & roof_s if gr[h]["reading"] != sr[h]["reading"]
    )
    return out


def disagreements(
    rows: Mapping[str, Mapping[str, Mapping[str, Any]]],
    reads: Mapping[str, Mapping[str, Mapping[str, str]]],
    derived: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Every house where the two outlines draft different rows or a row differs by more than
    :data:`APART_PCT`, with each side's reasons and whether the squaring itself was refused."""
    out = {}
    for h in sorted(rows["grid"]):
        g, s = rows["grid"][h], rows["squared"][h]
        moved = apart(g, s)
        if g.get("labels") == s.get("labels") and not moved:
            continue
        out[h] = {
            "grid": g.get("labels"),
            "squared": s.get("labels"),
            "grid_why": g.get("skipped_kind", {}),
            "squared_why": s.get("skipped_kind", {}),
            "apart_pct": moved,
            "squaring_refused": s.get("outline_method") == "grid" and s["outcome"] != "no shell",
            "roof_overlap": roof_iou(
                (derived.get(h) or {}).get("grid"), (derived.get(h) or {}).get("squared")
            ),  # fmt: skip
            "reading_grid": (reads["grid"].get(h) or {}).get("reading"),
            "reading_squared": (reads["squared"].get(h) or {}).get("reading"),
        }
    return out


def score(args: argparse.Namespace) -> int:
    out: Path = args.out
    # The run's own record (the registry lists a run by the manifest in its folder); the
    # derive parts and the truth stage keep theirs in sub-folders.
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    cases = load_cases(args.points)
    looks = lc._read(Path(args.looks)) if args.looks else {}
    rows: dict[str, dict[str, Any]] = {o: {} for o in OUTLINES}
    derived: dict[str, dict[str, Any]] = {}
    reproduced: dict[str, Any] = {}
    origins: dict[str, str] = {}
    for h, c in cases.items():
        origins[h] = c.origin
        path = out / "derived" / f"{h}.json"
        doc = lc._read(path) if path.is_file() else None
        if doc is not None:
            derived[h] = doc
            if c.stored is not None:
                reproduced[h] = dsc.same_as_stored(c.stored, doc["grid"])
        for outline in OUTLINES:
            rows[outline][h] = row_of(None if doc is None else doc[outline], c, settings)
        rec.case(h, "passed" if doc is not None or c.points is None else "failed")
    reads = readings(rows, derived, looks)
    doc_out = {
        "settings": {
            k: getattr(settings, k)
            for k in sorted(type(settings).model_fields)
            if k.startswith(("geo_", "measure_drafts_"))
        },
        "origins": origins,
        "reproduced": reproduced,
        "rows": rows,
        "readings": reads,
        "comparison": comparison(rows, reads),
        "disagreements": disagreements(rows, reads, derived),
        "seconds": {
            o: sorted(float(d[f"{o}_seconds"]) for d in derived.values()) for o in OUTLINES
        },
    }
    lc._write(out / "score.json", doc_out)
    text = markdown(doc_out)
    (out / "score.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish(
        {
            "houses": len(cases),
            "re_read": len(derived),
            "reproduced": sum(v["same_roof"] for v in reproduced.values()),
            "of": len(reproduced),
        }
    )
    return 0


def _names(hs: Sequence[str]) -> str:
    return ", ".join(hs) if hs else "none"


def markdown(doc: Mapping[str, Any]) -> str:
    rep = doc["reproduced"]
    lines = [
        "# The 199 coverage houses under grid and squared (today's main)",
        "",
        f"Offline grid read equals the gather's stored roof on "
        f"{sum(v['same_roof'] for v in rep.values())} of {len(rep)}.",
        "",
    ]
    comp = doc["comparison"]
    head = ["", *OUTLINES]
    body = []
    for key, name in (
        ("with_shell", "houses with a shell"),
        ("drafted_any", "houses with any row drafted"),
        ("drafted_all_three", "houses with all three rows"),
    ):
        body.append([name, *(str(comp[o][key]) for o in OUTLINES)])
    for label in lc.LABELS:
        body.append([f"{label} rows", *(str(comp[o]["rows"][label]) for o in OUTLINES)])
    for v in ("fits", "unclear", "wrong", "unread"):
        body.append(
            [f"drafted roofs read {v}", *(str(len(comp[o]["roof_readings"][v])) for o in OUTLINES)]
        )
    lines += lc._table(head, body)
    lines += [
        f"Roof drafted under grid only: {_names(comp['roof_lost'])}; under squared only: "
        f"{_names(comp['roof_gained'])}. Good roofs lost: {_names(comp['good_lost'])}.",
        "",
        "Rows lost with squared: "
        + "; ".join(f"{k} {_names(v)}" for k, v in comp["row_lost"].items()),
        "",
        "Rows gained with squared: "
        + "; ".join(f"{k} {_names(v)}" for k, v in comp["row_gained"].items()),
        "",
        f"Wrong roofs drafted: grid {_names(comp['grid']['roof_readings']['wrong'])}; squared "
        f"{_names(comp['squared']['roof_readings']['wrong'])}.",
        "",
        "## Houses that disagree",
        "",
    ]
    body = []
    for h, d in doc["disagreements"].items():
        body.append(
            [
                h,
                ",".join(d["grid"]) or "none",
                ",".join(d["squared"]) or "none",
                "; ".join(f"{k}: {v}" for k, v in d["grid_why"].items()) or "",
                "; ".join(f"{k}: {v}" for k, v in d["squared_why"].items()) or "",
                ", ".join(f"{k} {v:+.1f} %" for k, v in d["apart_pct"].items()) or "",
                str(d["squaring_refused"]),
                "" if d["roof_overlap"] is None else f"{d['roof_overlap']:.2f}",
                f"{d['reading_grid']} / {d['reading_squared']}",
            ]
        )
    lines += lc._table(
        [
            "House",
            "grid rows",
            "squared rows",
            "grid: why not",
            "squared: why not",
            "apart over 5 %",
            "squaring refused",
            "roof overlap",
            "reading grid / squared",
        ],
        body,
    )
    return "\n".join(lines) + "\n"


def outcome_words(row: Mapping[str, Any]) -> str:
    """A house's outcome under one outline: drafted, or what waits and why."""
    if row["outcome"] == "no shell":
        return f"no shell ({row.get('why')})"
    if row["outcome"] == "drafted":
        return "drafted"
    kinds = sorted(set(row.get("skipped_kind", {}).values()))
    waits = ",".join(label for label in lc.LABELS if label in row.get("skipped_kind", {}))
    return f"{row['outcome']}: {waits} wait ({'; '.join(kinds)})"


def per_house(doc: Mapping[str, Any]) -> str:
    """Every house: its outcome under each outline with the reason, the three rows' quantities
    under each, and the drafted roof's reading under each."""
    head = ["House", "points from"]
    for o in OUTLINES:
        head += [f"{o}: outcome", f"{o}: roof SF", f"{o}: siding SF", f"{o}: gutter LF"]
    head += ["reading grid / squared"]
    body = []
    for h in sorted(doc["rows"]["grid"]):
        line = [h, doc["origins"][h]]
        for o in OUTLINES:
            r = doc["rows"][o][h]
            line.append(outcome_words(r))
            for label in lc.LABELS:
                got = (r.get("rows") or {}).get(label)
                line.append(f"{got['quantity']:,.0f}" if got else "")
        reads = [(doc["readings"][o].get(h) or {}).get("reading", "") for o in OUTLINES]
        line.append(" / ".join(reads) if any(reads) else "")
        body.append(line)
    return "\n".join(["# Every house, grid and squared", "", *lc._table(head, body)])


def houses(args: argparse.Namespace) -> int:
    doc = lc._read(args.out / "score.json")
    (args.out / "per_house.md").write_text(per_house(doc), encoding="utf-8")
    print(args.out / "per_house.md")
    return 0


# ------------------------------------------------------------------ truth


@dataclass(frozen=True, slots=True)
class Surveyed:
    """A surveyed house: its points, pin, area, footprint on record and the truths."""

    id: str
    kind: str  # fairfax | habs
    points: Path
    pin: tuple[float, float]
    box_lonlat: tuple[float, ...]
    structure: Mapping[str, Any] | None
    truth_ring: Ring  # the county's outline in ground metres east and north of the pin
    truths: Mapping[str, float]


def fairfax(points: Path = FAIRFAX_POINTS, footprints: Path = FAIRFAX_FOOTPRINTS) -> list[Surveyed]:
    """The county's houses with stored points, the county's outline of each (the house and every
    outline joined to it, as :mod:`evals.outline_shape` reads it), and section 154's footprint."""
    fps = lc._read(footprints) if footprints.is_file() else {}
    out = []
    for parcel in st.load_all(st.FIXTURES):
        sub = points / parcel.id
        if not (sub / "points.npz").is_file():
            continue
        found = house_outline(parcel, sub)
        if found is None:
            continue
        meta = lc._read(sub / "points.json")
        lon, lat = interior_point(found[1])
        rings = [oe.local_ring(r, lon, lat) for r in buildings_of(parcel, sub)]
        parts = oe.house_parts(rings, found[0])
        truth = rings[found[0]] if len(parts) == 1 else oe.union_ring([rings[k] for k in parts])
        fp = fps.get(parcel.id)
        out.append(
            Surveyed(
                parcel.id,
                "fairfax",
                sub,
                (lon, lat),
                tuple(float(v) for v in meta["box_lonlat"]),
                fp if isinstance(fp, dict) and fp.get("outline") else None,
                [(float(x), float(y)) for x, y in truth],
                {},
            )
        )
    return out


def habs(points: Path = HABS_POINTS) -> list[Surveyed]:
    """The measured houses still standing unchanged with stored points, and the footprint on
    record where its layer was kept (:func:`basis.geo.structures.pick`)."""
    out = []
    for house in mt.load_all(mt.FIXTURES):
        sub = points / house.id
        if house.standing.status != "unchanged" or not (sub / "points.npz").is_file():
            continue
        meta = lc._read(sub / "points.json")
        pin = (house.location.lon, house.location.lat)
        fp = None
        if (sub / "structures.json").is_file():
            feats = lc._read(sub / "structures.json").get("features") or []
            found = structures.pick(feats, pin)
            fp = None if found is None else structures.as_record(found)
        out.append(
            Surveyed(
                house.id,
                "habs",
                sub,
                pin,
                tuple(float(v) for v in meta["box_lonlat"]),
                fp,
                [],
                {k: v.value for k, v in mt.truths(house).items()},
            )
        )
    return out


#: The drafted row and the truth it is scored against on the drawings: the roof row as written
#: (surface), the walls' gross face (the row before its 15 % openings), the gutter as written.
HABS_ROWS: Final = {
    "roof": ("roof_area_sf", "quantity"),
    "siding": ("wall_area_gross_sf", "measure"),
    "gutter": ("gutter_ft", "measure"),
}


def surveyed_row(h: Surveyed, outline: lidar.OutlineMethod, settings: Settings) -> dict[str, Any]:
    """One surveyed house under one outline, through the gather's derive and today's drafts,
    scored against its truth."""
    shift = datum.lidar_shift_m(h.pin[1], h.pin[0])
    pts = measure_points.load_points(h.points)
    rec = dsc.derive_record(pts, h.pin, h.box_lonlat, shift, h.structure, outline, settings)
    case = Case(h.id, h.pin, h.box_lonlat, pts.project or None, None, None, shift, h.structure,
                None, h.points, h.kind)  # fmt: skip
    row = row_of(rec, case, settings)
    errors: dict[str, float] = {}
    ring = rec.get("roof_outline") or []
    if h.kind == "fairfax" and len(ring) >= 3 and "roof" in row["labels"]:
        mine = dsc.local(ring, h.pin[0], h.pin[1])
        truth_area = shell.ring_area(h.truth_ring)
        errors["roof plan area"] = 100 * (shell.ring_area(mine) - truth_area) / truth_area
        tp = oe.perimeter(h.truth_ring)
        errors["roof outline perimeter"] = 100 * (oe.perimeter(mine) - tp) / tp
        row["iou"] = round(polygons.iou(mine, h.truth_ring), 4)
        both = polygons.intersection_area(mine, h.truth_ring)
        row["corresponds"] = bool(both >= 0.5 * truth_area and both >= 0.5 * shell.ring_area(mine))
    if h.kind == "habs":
        for label, (truth, which) in HABS_ROWS.items():
            want = h.truths.get(truth)
            got = (row.get("rows") or {}).get(label)
            if want and got is not None and got[which] is not None:
                errors[label] = 100 * (got[which] - want) / want
    row["errors_pct"] = {k: round(v, 3) for k, v in errors.items()}
    return row


def corresponds(row: Mapping[str, Any]) -> bool:
    """Today's (grid) outline and the county's correspond (each covers half the other; the ISPRS
    benchmark's rule, as sections 128, 139 and 172 scored): only those houses are scored."""
    return bool(row.get("corresponds"))


def spread(values: Sequence[float]) -> dict[str, float | int | None]:
    """Mean, standard deviation, mean absolute and worst absolute of a list of errors (%)."""
    if not values:
        return {"n": 0, "mean": None, "sd": None, "mean_abs": None, "worst_abs": None}
    return {
        "n": len(values),
        "mean": round(statistics.fmean(values), 2),
        "sd": round(statistics.stdev(values), 2) if len(values) > 1 else None,
        "mean_abs": round(statistics.fmean(abs(v) for v in values), 2),
        "worst_abs": round(max(abs(v) for v in values), 2),
    }


def truth_table(houses: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> dict[str, Any]:
    """Per measure: each outline's errors on the houses both draft it on, and the paired
    difference of the absolute errors (squared less grid, 95 %)."""
    measures = sorted({k for by in houses.values() for r in by.values() for k in r["errors_pct"]})
    out: dict[str, Any] = {}
    for m in measures:
        both = sorted(
            h for h, by in houses.items() if all(m in by[o]["errors_pct"] for o in OUTLINES)
        )
        entry: dict[str, Any] = {"houses": both}
        for o in OUTLINES:
            entry[o] = spread([houses[h][o]["errors_pct"][m] for h in both])
        if len(both) > 1:
            entry["abs_squared_less_grid"] = oe.paired(
                [abs(houses[h]["grid"]["errors_pct"][m]) for h in both],
                [abs(houses[h]["squared"]["errors_pct"][m]) for h in both],
            )
        out[m] = entry
    iou = sorted(h for h, by in houses.items() if all("iou" in by[o] for o in OUTLINES))
    if iou:
        out["outline overlap (IoU)"] = {
            "houses": iou,
            **{o: spread([houses[h][o]["iou"] for h in iou]) for o in OUTLINES},
            "squared_less_grid": oe.paired(
                [houses[h]["grid"]["iou"] for h in iou],
                [houses[h]["squared"]["iou"] for h in iou],
            ),
        }
    return out


def truth(args: argparse.Namespace) -> int:
    out: Path = args.out / "truth"
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    doc: dict[str, Any] = {"fairfax": {}, "habs": {}, "left_out": {}}
    for h in [*fairfax(), *habs()]:
        rows = {o: surveyed_row(h, o, settings) for o in OUTLINES}
        if h.kind == "fairfax" and not corresponds(rows["grid"]):
            doc["left_out"][h.id] = {
                "why": "grid roof not drafted or not the county's house",
                "grid": rows["grid"].get("labels"),
                "iou": rows["grid"].get("iou"),
                "skipped": rows["grid"].get("skipped_kind"),
            }
            rec.case(h.id, "passed", detail="left out")
            continue
        doc[h.kind][h.id] = rows
        rec.case(h.id, "passed")
    doc["tables"] = {kind: truth_table(doc[kind]) for kind in ("fairfax", "habs")}
    doc["drafted"] = {
        kind: {o: {label: sum(label in r[o]["labels"] for r in doc[kind].values())
                   for label in lc.LABELS} for o in OUTLINES}
        for kind in ("fairfax", "habs")
    }  # fmt: skip
    lc._write(out / "truth.json", doc)
    print(json.dumps(doc["tables"], indent=1))
    print(json.dumps(doc["drafted"]), "left out:", sorted(doc["left_out"]))
    rec.finish({k: len(doc[k]) for k in ("fairfax", "habs", "left_out")})
    return 0


# ------------------------------------------------------------------ the same twice


def digest(path: Path) -> str:
    """The sha256 of a derived file's shells: everything but the seconds each read took."""
    doc = {k: v for k, v in lc._read(path).items() if not k.endswith("_seconds")}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


def same(args: argparse.Namespace) -> int:
    """Two runs compared house by house: every derived shell (not its timing), the scored rows,
    readings and tables, and the surveyed houses' rows and errors."""
    a, b = args.out, args.other
    names = sorted(p.name for p in (a / "derived").glob("*.json"))
    other = sorted(p.name for p in (b / "derived").glob("*.json"))
    differ = [n for n in names if n not in other or digest(a / "derived" / n) != digest(
        b / "derived" / n)]  # fmt: skip
    keys = ("rows", "readings", "comparison", "disagreements")
    sa, sb = lc._read(a / "score.json"), lc._read(b / "score.json")
    score_differs = [k for k in keys if sa[k] != sb[k]]
    ta, tb = (lc._read(r / "truth" / "truth.json") for r in (a, b))
    truth_differs = [k for k in ("fairfax", "habs", "tables") if ta[k] != tb[k]]
    doc = {
        "derived": len(names),
        "derived_differ": differ,
        "missing": sorted(set(names) ^ set(other)),
        "score_differs": score_differs,
        "truth_differs": truth_differs,
    }
    lc._write(a / f"same_as_{b.name}.json", doc)
    print(json.dumps(doc, indent=1))
    return 0 if not (differ or score_differs or truth_differs or doc["missing"]) else 1


# ------------------------------------------------------------------ pictures


def picture_house(case: Case, run: Path) -> dsc.House:
    """The house as :func:`evals.draft_shape_check.picture` draws it: this run's grid shell in
    the gather's place, this run's points."""
    doc = lc._read(run / "derived" / f"{case.name}.json")
    lid = {"shell": doc["grid"], "structure": case.structure,
           "datum_shift_m": list(case.shift) if case.shift != lidar.NO_SHIFT else None}  # fmt: skip
    return dsc.House(case.name, {"pin": list(case.pin), "lidar": lid}, case.points)


def pictures(args: argparse.Namespace) -> int:
    run: Path = args.out
    cases = load_cases(args.points)
    doc = lc._read(run / "score.json")
    rows = {
        o: {
            h: {
                **r,
                "measures": dsc.measures_dict(
                    md.shape_measures(
                        lc._read(run / "derived" / f"{h}.json")[o], cases[h].structure
                    )
                ),
            }
            for h, r in doc["rows"][o].items()
            if h in args.houses.split(",")
        }
        for o in OUTLINES
    }
    for h in args.houses.split(","):
        got = dsc.picture(picture_house(cases[h], run), rows, run)
        print(h, got)
    return 0


class Canvas:
    """One house's points from above in ground metres round the pin, moved by the datum shift
    as the outlines were (section 159.3), framed on the rings given."""

    def __init__(self, case: Case, rings: Sequence[Ring], side_px: int = 700) -> None:
        assert case.points is not None
        pts = measure_points.load_points(case.points)
        lon, lat = case.pin
        self.k = math.cos(math.radians(lat))
        self.cx, self.cy = to_mercator(lon, lat)
        flat = np.asarray([p for r in rings for p in r] or [(0.0, 0.0)])
        pad = 8.0
        self.x0, x1 = float(flat[:, 0].min()) - pad, float(flat[:, 0].max()) + pad
        y0, self.y1 = float(flat[:, 1].min()) - pad, float(flat[:, 1].max()) + pad
        self.scale = side_px / max(x1 - self.x0, self.y1 - y0)
        self.w = int((x1 - self.x0) * self.scale) + 1
        self.h = int((self.y1 - y0) * self.scale) + 1
        de, dn = case.shift
        east = (pts.x - self.cx) * self.k + de
        north = (pts.y - self.cy) * self.k + dn
        g = pts.cls == 2
        ground = float(np.median(pts.z[g])) if g.any() else float(pts.z.min())
        tall = (pts.z - ground > 1.5) & (east > self.x0) & (east < x1)
        tall &= (north > y0) & (north < self.y1)
        self.px = ((east[tall] - self.x0) * self.scale).astype(int)
        self.py = ((self.y1 - north[tall]) * self.scale).astype(int)
        self.level = np.clip((pts.z[tall] - ground) / 10.0, 0, 1)

    def local(self, ring: Any) -> Ring:
        out = []
        for p in ring or []:
            x, y = to_mercator(float(p[0]), float(p[1]))
            out.append(((x - self.cx) * self.k, (y - self.cy) * self.k))
        return out

    def base(self) -> Any:
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (self.w, self.h + 60), (20, 20, 20))
        pen = ImageDraw.Draw(img)
        for x, y, v in zip(self.px, self.py, self.level, strict=True):
            c = (int(60 + 195 * v), int(200 - 60 * v), int(90 - 60 * v))
            pen.rectangle([x - 1, y - 1, x + 1, y + 1], fill=c)
        pen.line([(12, self.h + 10), (12 + 10 * self.scale, self.h + 10)], fill="white", width=4)
        return img

    def line(self, img: Any, ring: Ring, colour: str, width: int) -> None:
        from PIL import ImageDraw

        if len(ring) >= 3:
            ImageDraw.Draw(img).line(
                [
                    ((x - self.x0) * self.scale, (self.y1 - y) * self.scale)
                    for x, y in [*ring, ring[0]]
                ],
                fill=colour,
                width=width,
            )

    def text(self, img: Any, lines: Sequence[str]) -> None:
        from PIL import ImageDraw

        for n, words in enumerate(lines):
            ImageDraw.Draw(img).text((12, self.h + 22 + 16 * n), words, fill="white")


def in_words(row: Mapping[str, Any]) -> str:
    """The rows one outline drafts, and what waits, in a line."""
    got = [f"{label} {r['quantity']:,.0f} {r['unit']}" for label, r in row["rows"].items()]
    why = [f"{label} waits ({v})" for label, v in row.get("skipped_kind", {}).items()]
    return "; ".join(got + why) or "nothing drafted"


def founder(args: argparse.Namespace) -> int:
    """Numbered steps for each house named (private): 1 the points from above, 2 today's grid
    roof over them and the rows it drafts, 3 the squared roof and its rows, 4 both."""
    run: Path = args.out
    cases = load_cases(args.points)
    doc = lc._read(run / "score.json")
    for h in args.houses.split(","):
        case = cases[h]
        derived = lc._read(run / "derived" / f"{h}.json")
        frame = Canvas(case, [])
        rings = {o: frame.local(derived[o].get("roof_outline")) for o in OUTLINES}
        foot = frame.local((case.structure or {}).get("outline"))
        c = Canvas(case, [*rings.values(), foot])
        folder = run / "founder" / h
        folder.mkdir(parents=True, exist_ok=True)
        img = c.base()
        c.text(img, ["1. The laser points from above, coloured by height; the bar is 10 m"])
        img.save(folder / "01.png")
        for n, o, colour in ((2, "grid", "cyan"), (3, "squared", "magenta")):
            img = c.base()
            c.line(img, foot, "yellow", 2)
            c.line(img, rings[o], colour, 3)
            r = doc["rows"][o][h]
            c.text(
                img,
                [
                    f"{n}. The {o} roof outline ({colour}; the footprint on record yellow): "
                    f"{r['corners']} corners",
                    in_words(r),
                ],
            )
            img.save(folder / f"{n:02d}.png")
        img = c.base()
        c.line(img, foot, "yellow", 2)
        c.line(img, rings["grid"], "cyan", 3)
        c.line(img, rings["squared"], "magenta", 2)
        c.text(img, ["4. Both: grid cyan, squared magenta"])
        img.save(folder / "04.png")
        heights(derived).save(folder / "05.png")
        print(h, folder)
    return 0


def heights(derived: Mapping[str, Any]) -> Any:
    """Step 5: the nine reads of the wall height under each outline, the band within 10 % of
    their median, and whether eight of nine fall in it (the siding is drafted only then)."""
    from PIL import Image, ImageDraw

    w, h, left = 760, 300, 120
    img = Image.new("RGB", (w, h), (20, 20, 20))
    pen = ImageDraw.Draw(img)
    reads = {o: (derived[o].get("wall_height") or {}) for o in OUTLINES}
    found = [v for r in reads.values() for v in r.get("heights_m") or [] if v]
    if not found:
        pen.text((12, 12), "5. No wall height was read", fill="white")
        return img
    lo, hi = float(min(found)) * 0.85, float(max(found)) * 1.15

    def x(v: float) -> float:
        return left + (v - lo) / (hi - lo) * (w - left - 20)

    for n, (o, colour) in enumerate((("grid", "cyan"), ("squared", "magenta"))):
        y = 90 + 90 * n
        r = reads[o]
        median = r.get("median_m")
        if median:
            pen.rectangle([x(median * 0.9), y - 18, x(median * 1.1), y + 18], outline="white")
        for v in r.get("heights_m") or []:
            if v:
                pen.ellipse([x(v) - 5, y - 5, x(v) + 5, y + 5], fill=colour)
        verdict = "steady: siding drafted" if r.get("steady") else "not steady: siding waits"
        pen.text((12, y - 6), o, fill="white")
        pen.text((left, y + 22), f"{r.get('agree')} of 9 inside the box; {verdict}", fill="white")
    for v in (lo, (lo + hi) / 2, hi):
        pen.text((x(v) - 12, h - 30), f"{v:.1f} m", fill="white")
    pen.text(
        (12, 12),
        "5. The wall height read nine times, each leaving out 1 % of the points; the box is "
        "10 % either side of the median",
        fill="white",
    )
    return img


# ------------------------------------------------------------------ main


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.squared_outline_rerun")
    sub = parser.add_subparsers(dest="stage", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--points", type=Path, required=True)
    h = sub.add_parser("houses")
    h.add_argument("--out", type=Path, required=True)
    for name in ("derive", "score", "pictures", "founder"):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--points", type=Path, default=None, help="the fetched points")
        if name == "derive":
            p.add_argument("--part", default="0/1")
        if name == "score":
            p.add_argument("--looks", help="this section's own readings, by outline and house")
        if name in ("pictures", "founder"):
            p.add_argument("--houses", required=True)
    t = sub.add_parser("truth")
    t.add_argument("--out", type=Path, required=True)
    s = sub.add_parser("same")
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--other", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    stages = {
        "fetch": fetch,
        "derive": derive,
        "score": score,
        "truth": truth,
        "same": same,
        "houses": houses,
        "pictures": pictures,
        "founder": founder,
    }
    return stages[args.stage](args)


if __name__ == "__main__":
    raise SystemExit(main())
