"""``python -m evals.earth_surface``: a house's outside measured from Google Earth alone, as if
it had no lidar, against the lidar and the measured drawings (EVAL_REPORT 176).

About 2 % of US addresses have no lidar after the extra sources (sections 130, 155, 163); since
section 169 their roof, siding, gutter and lawn rows wait for the engineer. This harness scores
what the capture's Google Earth data can measure in their place, house by house, on houses
where the truth is known, pretending the lidar is not there:

* **Heights, three readings of the viewer** (every one free, no model):
  1. *the measure tool's elevation profile* across the roof (the capture's ruler,
     ``ruler/terrain.png``, section 129.3): read on the stored screenshot, it is compared with
     the lidar's ground and roof;
  2. *the search's altitude*: where an address search leaves the camera (section 128.1), one
     point of the 3D surface;
  3. *the 3D surface under the pointer* (the status bar's height, hovered over a grid round
     the pin; ``CAPTURE_EARTH_SURFACE``), read by :func:`basis.geo.earth_surface.derive`
     into an outline, a ground, an eave, a pitch.
* **Setups** (:data:`SETUPS`): the product's derivation, and one change at a time: one level
  ground in place of the plane, one roof shape in place of the wings, the raised cells traced
  as the lidar's tracer does (``cells``) or squared as section 172 does (``squared``); beside
  them the building footprint on record at the pin (the placement check's, section 140), the
  record the product already reads.

Truth: the HABS measured drawings where the house has them (``evals.measure_truth``; public),
else the product's own lidar draft of the house (the typed-address run's gather, section 174;
**a reference, not a truth**: its own error against the drawings is section 105's 2 to 11 %).
Quantities: roof plan area, wall perimeter (walls 18 in inside the roof's edge), eave height
(the wall height the siding uses), ridge, pitch, roof surface, gross wall face (perimeter x
eave), gutters, and the outline's overlap with the lidar's (IoU).

Inputs (private: the 30 houses are 10 HABS houses and 20 private homes), under ``--inputs``:
``grids/<house>.json`` (a capture's stored ``surface`` record), ``gathers.json`` (each house's
typed and centre gathers: shell, footprint on record), ``pins.json`` (the pin, the placement
check's building, the capture's terrain and search altitudes). Deterministic; no request, no
model call, nothing paid.

Usage (from ``backEnd/``)::

    uv run python -m evals.earth_surface \\
        --inputs "$BASIS_EVAL_DATA_DIR/verification/earth_surface/v1/inputs" \\
        --out "$BASIS_EVAL_DATA_DIR/verification/earth_surface/v1/<run>"
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from basis.capture import surface as surfaces
from basis.domain import measure_drafts as md
from basis.geo import earth_surface as es
from basis.geo import outline as ol
from basis.geo import polygons
from evals import measure_truth as mt
from evals import record

COMPONENT: Final = "earth_surface"
VERSION: Final = "v1"
FT: Final = 0.3048
#: The setups compared, by plain name: the product's derivation and one change at a time.
#: ``grid``: the area read, simulated on a probe that read wider (``half_m`` 21): ``grown`` is
#: the product's (15 m, then bands where the building is cut, :func:`grown`), a number a fixed
#: reach in metres.
SETUPS: Final[dict[str, dict[str, Any]]] = {
    "product": {},
    "fixed 15 m grid": {"grid": 15.0},
    "fixed 21 m grid": {"grid": 21.0},
    "not kept to the footprint": {"keep": False},
    "level ground": {"ground": "level"},
    "one roof shape": {"compound": False},
    "cells outline": {"how": "cells"},
    "squared outline": {"how": "squared"},
    # EVAL_REPORT 179: the fixes section 176.10 named, one at a time, then together.
    "raised at 1.5 m": {"raised_m": 1.5},
    "rim of two cells left out of the fit": {"rim_cells": 2},
    "eave from the mesh's edge": {"eave_from": "edge"},
    "keep margin 1.2 m": {"keep_margin_m": 1.2},
    "raised 1.5 m and rim of two": {"raised_m": 1.5, "rim_cells": 2},
    # EVAL_REPORT 185: the candidates against a compound roof's wings and trees joined on.
    "wings, cuts within 1.5 m as one": {"snap_m": 1.5},
    "wings, cuts within 2 m as one": {"snap_m": 2.0},
    "rough cells out of the fit (0.6 m)": {"rough_m": 0.6},
    "rough cells out of the fit (0.8 m)": {"rough_m": 0.8},
    "rough cells out of the building (0.6 m)": {"rough_m": 0.6, "rough_use": "mask"},
    "one roof refitted without far cells (80 %)": {"robust_share": 0.8},
    "kept to the footprint always": {"keep_always": True},
    "wings 1.5 m and rough out of the fit": {"snap_m": 1.5, "rough_m": 0.6},
    "wings 1.5 m and refitted": {"snap_m": 1.5, "robust_share": 0.8},
    "wings 1.5 m, rough out, refitted": {"snap_m": 1.5, "rough_m": 0.6, "robust_share": 0.8},
    "wings 1.5 m, rough out, kept to the footprint always": {
        "snap_m": 1.5,
        "rough_m": 0.6,
        "keep_always": True,
    },
    "wings 1.5 m and rough out, on a refusal only": {
        "snap_m": 1.5,
        "rough_m": 0.6,
        "on_refusal": True,
    },
    "wings 1.5 m and refitted, on a refusal only": {
        "snap_m": 1.5,
        "robust_share": 0.8,
        "on_refusal": True,
    },
}
#: The candidates of EVAL_REPORT 185 (wings and trees), compared with the product.
CANDIDATES: Final = tuple(list(SETUPS)[list(SETUPS).index("wings, cuts within 1.5 m as one") :])
#: A draft is wrong when a row it drafts is off its reference by more than twice the error
#: that row carries (:data:`basis.domain.earth_drafts.EARTH_ERROR_PCT`, EVAL_REPORT 181):
#: roof surface 17.4 %, wall face 21.8 %, gutter 39.8 % (EVAL_REPORT 185, fixed before scoring).
WRONG_TIMES: Final = 2.0
ROWS: Final = {"roof_area": "roof", "wall_face": "siding", "gutter": "gutter"}
#: A draft the product already made is worse under a candidate when a row's absolute error
#: grows by more than this many percentage points (EVAL_REPORT 185's noise line).
WORSE_POINTS: Final = 5.0
#: The fixes of EVAL_REPORT 179, compared with the product house by house (paired).
FIXES: Final = (
    "raised at 1.5 m",
    "rim of two cells left out of the fit",
    "eave from the mesh's edge",
    "keep margin 1.2 m",
    "raised 1.5 m and rim of two",
)
#: Bootstrap resamples and seed for the intervals (EVAL_REPORT 179).
BOOT_N: Final = 10_000
BOOT_SEED: Final = 179
PRODUCT: Final = "product"
#: The houses the derivation was changed on, each fix made on its picture (section 176.5);
#: every other house was read after the method was frozen and is held out.
DEVELOPMENT: Final = frozenset({"mo1222", "h010", "il0491", "h007", "mo1223", "h016"})
HOWS: Final = tuple(SETUPS)
#: The quantities scored, with their unit (metres or square metres) and the HABS truth key.
QUANTITIES: Final[dict[str, tuple[str, str | None]]] = {
    "roof_plan": ("m2", "roof_plan_sf"),
    "perimeter": ("m", "perimeter_ft"),
    "eave": ("m", "eave_height_ft"),
    "ridge": ("m", "ridge_height_ft"),
    "roof_area": ("m2", "roof_area_sf"),
    "wall_face": ("m2", "wall_area_gross_sf"),
    "gutter": ("m", "gutter_ft"),
}
#: The shell's drafts as the product's default settings draw them (wall height ``reread``).
WALL_HEIGHT: Final = "reread"
#: Houses the typed-address run's pin put on another building (section 174.1): their lidar is
#: of that building, not of the house, so it is no reference for them.
OTHER_BUILDING: Final = frozenset({"h005", "h015", "mo1857"})


def _f(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def local(ring: Sequence[Sequence[float]], lat: float, lon: float) -> list[tuple[float, float]]:
    """A lon/lat ring in metres east and north of (lat, lon)."""
    return [es.offset_m(lat, lon, float(p[1]), float(p[0])) for p in ring]


def ring_perimeter(ring: Sequence[tuple[float, float]]) -> float:
    return sum(math.dist(ring[k], ring[(k + 1) % len(ring)]) for k in range(len(ring)))


def earth_quantities(shell: es.EarthShell) -> dict[str, float | None]:
    face = (
        shell.perimeter_m * shell.eave_m
        if shell.perimeter_m is not None and shell.eave_m is not None
        else None
    )
    return {
        "roof_plan": shell.roof_plan_m2,
        "perimeter": shell.perimeter_m,
        "eave": shell.eave_m,
        "ridge": shell.ridge_m,
        "pitch": shell.pitch_deg,
        "roof_area": shell.roof_area_m2,
        "wall_face": face,
        "gutter": shell.gutter_m,
    }


def lidar_quantities(shell: Mapping[str, Any]) -> dict[str, float | None]:
    """The lidar shell's quantities as the product drafts them: the wall height the re-reads
    hold (``MEASURE_DRAFTS_WALL_HEIGHT=reread``), else the one read; perimeter of the walls."""
    eave = _f(shell.get("eave_main_m"))
    reread = md.reread_height(shell)
    if reread is not None and reread.steady and reread.median_m is not None:
        eave = float(reread.median_m)
    perimeter = _f(shell.get("perimeter_m"))
    plan, area = _f(shell.get("roof_plan_m2")), _f(shell.get("roof_area_m2"))
    return {
        "roof_plan": plan,
        "perimeter": perimeter,
        "eave": eave,
        "ridge": _f(shell.get("ridge_m")),
        "pitch": _f(shell.get("pitch_deg")),
        "roof_area": area if area is not None and plan is not None and area >= plan else None,
        "wall_face": perimeter * eave if perimeter is not None and eave is not None else None,
        "gutter": _f(shell.get("gutter_m")),
    }


def truth_quantities(house: mt.House) -> dict[str, float | None]:
    t = {k: v.value for k, v in mt.truths(house).items()}
    out: dict[str, float | None] = {}
    for name, (unit, key) in QUANTITIES.items():
        value = t.get(key) if key else None
        if value is None:
            out[name] = None
        elif unit == "m2":
            out[name] = value * FT * FT
        else:
            out[name] = value * FT
    return out


def lidar_reference(gathers: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]] | None:
    """The typed run's shell where it read the building, else the centre run's (section 174)."""
    for kind in ("typed", "centre"):
        g = gathers.get(kind) or {}
        shell = g.get("shell")
        if isinstance(shell, Mapping) and shell.get("roof_outline") and shell.get("code") is None:
            return kind, shell
    return None


def pct(value: float | None, truth: float | None) -> float | None:
    if value is None or truth is None or truth == 0:
        return None
    return 100.0 * (value - truth) / truth


def crop(grid: Mapping[str, Any], half_m: float) -> dict[str, Any] | None:
    """The grid as if read out to ``half_m`` from its centre; None when it was read less far."""
    step = float(grid["step_m"])
    n = int(round(half_m / step))
    readings = grid.get("readings") or []
    if not readings or max(max(abs(r[0]), abs(r[1])) for r in readings) < n:
        return None
    return {**grid, "readings": [r for r in readings if abs(r[0]) <= n and abs(r[1]) <= n]}


def grown(grid: Mapping[str, Any], pin: tuple[float, float]) -> dict[str, Any] | None:
    """The grid as the capture reads it (``basis.capture.runner``): :data:`surfaces.HALF_M`,
    then bands (:func:`basis.capture.surface.band`) where the building is cut, taken from the
    wider probe (a grid read less far than that is the first pass as it is); None when the
    probe did not read a band the capture would have."""
    first = crop(grid, surfaces.HALF_M) or dict(grid)
    have = {(r[0], r[1]): r for r in grid.get("readings") or []}
    read = list(first["readings"])
    while True:
        cells = surfaces.band(
            read, es.cut_sides({**grid, "readings": read}, pin), step_m=float(grid["step_m"])
        )
        if not cells:
            return {**grid, "readings": read}
        if any(c not in have for c in cells):
            return None
        read += [have[c] for c in cells]


def score_house(
    house_id: str,
    grid: Mapping[str, Any],
    pin: Mapping[str, Any],
    gathers: Mapping[str, Any],
    truth: dict[str, float | None] | None,
) -> dict[str, Any]:
    lat, lon = float(pin["lat"]), float(pin["lon"])
    out: dict[str, Any] = {"house": house_id, "habs": truth is not None}
    ref = None if house_id in OTHER_BUILDING else lidar_reference(gathers)
    lidar_q = lidar_quantities(ref[1]) if ref else None
    lidar_ring = local(ref[1]["roof_outline"], lat, lon) if ref else None
    out["lidar"] = {"from": ref[0] if ref else None, "q": lidar_q}
    out["truth"] = truth
    out["grid"] = {
        "points": len(grid.get("readings") or []),
        "read": sum(1 for r in grid.get("readings") or [] if r[2] is not None),
        "seconds": grid.get("seconds"),
    }
    for how in HOWS:
        options = dict(SETUPS[how])
        reach = options.pop("grid", "grown")
        read = grown(grid, (lat, lon)) if reach == "grown" else crop(grid, float(reach))
        if read is None:  # the probe did not read that far
            out[how] = {"code": None, "skipped": "the probe read a smaller area", "q": {}}
            out[how].update({"refusals": [], "kind": None, "fit": None, "vs_lidar": None})
            out[how]["vs_truth"] = None
            out[how]["vs_ref"] = None
            continue
        started = time.perf_counter()
        shell = es.derive(read, (lat, lon), **options)
        took = time.perf_counter() - started
        q = earth_quantities(shell)
        entry: dict[str, Any] = {
            "derive_s": round(took, 4),
            "points": len(read["readings"]),
            "code": shell.code,
            "refusals": [list(r) for r in shell.refusals],
            "q": q,
            "kind": shell.roof_kind,
            "fit": shell.fit,
            "ground_m": shell.ground_m,
        }
        if shell.roof_outline and lidar_ring:
            ring = local(shell.roof_outline, lat, lon)
            entry["iou_lidar"] = round(polygons.iou(ol.ccw(ring), ol.ccw(lidar_ring)), 4)
            best, move = polygons.aligned_iou(ring, lidar_ring, 3.0)
            entry["iou_lidar_aligned"] = round(best, 4)
            entry["shift_to_lidar_m"] = [round(move[0], 2), round(move[1], 2)]
        entry["vs_lidar"] = (
            {k: pct(q.get(k), lidar_q.get(k)) for k in QUANTITIES} if lidar_q else None
        )
        if lidar_q and q.get("pitch") is not None and lidar_q.get("pitch") is not None:
            entry["vs_lidar"]["pitch_deg"] = q["pitch"] - lidar_q["pitch"]  # type: ignore[operator]
        entry["vs_truth"] = {k: pct(q.get(k), truth.get(k)) for k in QUANTITIES} if truth else None
        # The best reference the house has: the drawings, else the lidar (a reference, not a
        # truth: section 176 says how far the lidar itself is from the drawings).
        entry["vs_ref"] = entry["vs_truth"] or entry["vs_lidar"]
        out[how] = entry
    # The footprint on record at the pin (the placement check's building).
    building = (pin.get("placement_check") or {}).get("building") or {}
    structure = (gathers.get("typed") or {}).get("structure") or {}
    fp = building.get("outline") or structure.get("outline")
    if fp:
        ring = local(fp, lat, lon)
        fp_q: dict[str, Any] = {
            "plan": abs(ol.signed_area(ol.ccw(ring))),
            "perimeter": ring_perimeter(ring),
        }
        if lidar_ring:
            fp_q["iou_lidar"] = round(polygons.iou(ol.ccw(ring), ol.ccw(lidar_ring)), 4)
            fp_q["plan_vs_lidar"] = pct(fp_q["plan"], lidar_q.get("roof_plan") if lidar_q else None)
            walls_lidar = lidar_q.get("perimeter") if lidar_q else None
            fp_q["perimeter_vs_lidar"] = pct(fp_q["perimeter"], walls_lidar)
        if truth:
            fp_q["perimeter_vs_truth"] = pct(fp_q["perimeter"], truth.get("perimeter"))
        out["footprint"] = fp_q
    # One point of the 3D surface (the search's altitude) and the ruler's terrain.
    terrain, search = _f(pin.get("terrain_m")), _f(pin.get("search_alt_m"))
    ground = out[PRODUCT].get("ground_m")
    out["viewer"] = {
        "ruler_terrain_m": terrain,
        "search_alt_m": search,
        "search_above_ruler_m": None if terrain is None or search is None else search - terrain,
        "ruler_above_surface_ground_m": None
        if terrain is None or ground is None
        else terrain - ground,
        "search_above_surface_ground_m": None
        if search is None or ground is None
        else search - ground,
    }
    return out


def spread(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "mean_abs": round(statistics.fmean(abs(v) for v in values), 2),
        "interval": boot_interval(values),
        "mean": round(statistics.fmean(values), 2),
        "median_abs": round(statistics.median(abs(v) for v in values), 2),
        "worst": round(float(max(values, key=lambda x: abs(float(x)))), 2),
    }


def boot_interval(
    values: Sequence[float], *, n: int = BOOT_N, seed: int = BOOT_SEED
) -> tuple[float, float] | None:
    """The 95 % percentile bootstrap interval of the mean absolute value (houses resampled
    with replacement), or None under two values."""
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    vals = [abs(float(v)) for v in values]
    k = len(vals)
    means = sorted(statistics.fmean(rng.choices(vals, k=k)) for _ in range(n))
    return round(means[int(0.025 * n)], 2), round(means[int(0.975 * n) - 1], 2)


def boot_difference(
    pairs: Sequence[tuple[float, float]], *, n: int = BOOT_N, seed: int = BOOT_SEED
) -> dict[str, Any]:
    """Paired: the mean of |fix| - |product| over the houses both scored (negative: the fix is
    nearer the reference), its 95 % bootstrap interval, and how many houses each was nearer on."""
    d = [abs(a) - abs(b) for a, b in pairs]
    out: dict[str, Any] = {
        "n": len(d),
        "mean": round(statistics.fmean(d), 2) if d else None,
        "fix_nearer": sum(1 for x in d if x < -1e-9),
        "product_nearer": sum(1 for x in d if x > 1e-9),
        "interval": None,
    }
    if len(d) >= 2:
        rng = random.Random(seed)
        means = sorted(statistics.fmean(rng.choices(d, k=len(d))) for _ in range(n))
        out["interval"] = (round(means[int(0.025 * n)], 2), round(means[int(0.975 * n) - 1], 2))
    return out


def paired(houses: Sequence[Mapping[str, Any]], fix: str) -> dict[str, Any]:
    """Each fix against the product, quantity by quantity, on the houses both drafted and
    the reference scores (:func:`boot_difference`), and the houses each drafted."""
    out: dict[str, Any] = {
        "drafted": {
            "product": sum(1 for h in houses if h[PRODUCT]["q"].get("wall_face") is not None),
            "fix": sum(1 for h in houses if h[fix]["q"].get("wall_face") is not None),
        }
    }
    for name in COMPARED:
        pairs = [
            (h[fix]["vs_ref"][name], h[PRODUCT]["vs_ref"][name])
            for h in houses
            if h[fix].get("vs_ref")
            and h[PRODUCT].get("vs_ref")
            and h[fix]["vs_ref"].get(name) is not None
            and h[PRODUCT]["vs_ref"].get(name) is not None
        ]
        out[name] = boot_difference(pairs)
    return out


def wrong_rows(entry: Mapping[str, Any]) -> list[str]:
    """The drafted rows of one setup's house that are off their reference by more than
    :data:`WRONG_TIMES` the error the row carries (empty: not wrong, or not scored)."""
    from basis.domain.earth_drafts import EARTH_ERROR_PCT

    ref = entry.get("vs_ref") or {}
    out = []
    for quantity, row in ROWS.items():
        err = ref.get(quantity)
        if err is not None and abs(err) > WRONG_TIMES * float(EARTH_ERROR_PCT[row][0]):
            out.append(row)
    return out


def drafted(entry: Mapping[str, Any]) -> bool:
    return entry.get("q", {}).get("wall_face") is not None


def changes(houses: Sequence[Mapping[str, Any]], setup: str) -> dict[str, Any]:
    """What ``setup`` does against the product, house by house: drafted or refused before and
    after, the drafts that are wrong (:func:`wrong_rows`), the product's drafts it makes worse
    by more than :data:`WORSE_POINTS` on a row, and its derivation time."""
    out: dict[str, Any] = {
        "drafted": [],
        "refused": [],
        "newly_drafted": [],
        "newly_refused": [],
        "wrong": {},
        "worse": {},
        "derive_s": None,
    }
    took = []
    for h in houses:
        base, cand = h[PRODUCT], h[setup]
        if cand.get("skipped"):
            continue
        took.append(cand.get("derive_s", 0.0))
        name = h["house"]
        (out["drafted"] if drafted(cand) else out["refused"]).append(name)
        if drafted(cand) and not drafted(base):
            out["newly_drafted"].append(name)
        if drafted(base) and not drafted(cand):
            out["newly_refused"].append(name)
        if drafted(cand) and (rows := wrong_rows(cand)):
            out["wrong"][name] = rows
        if drafted(base) and drafted(cand):
            b, c = base.get("vs_ref") or {}, cand.get("vs_ref") or {}
            worse = {
                row: round(abs(c[q]) - abs(b[q]), 2)
                for q, row in ROWS.items()
                if b.get(q) is not None
                and c.get(q) is not None
                and abs(c[q]) - abs(b[q]) > WORSE_POINTS
            }
            if worse:
                out["worse"][name] = worse
    out["derive_s"] = round(statistics.fmean(took), 4) if took else None
    return out


def changes_table(by: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """One row per setup: drafted, refused, newly drafted and refused against the product,
    wrong drafts, the product's drafts made worse, and the derivation time."""
    lines = [
        "| Setup | Drafted | Refused | Newly drafted | Newly refused | Wrong drafts "
        "| Product's drafts made worse | Derive (s) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for setup, c in by.items():

        def names(items: Any) -> str:
            return ", ".join(sorted(items)) if items else "none"

        wrong = ", ".join(f"{k} ({', '.join(v)})" for k, v in sorted(c["wrong"].items()))
        worse = ", ".join(
            f"{k} ({', '.join(f'{r} +{x}' for r, x in v.items())})"
            for k, v in sorted(c["worse"].items())
        )
        lines.append(
            f"| {setup} | {len(c['drafted'])} | {len(c['refused'])} | "
            f"{names(c['newly_drafted'])} | {names(c['newly_refused'])} | {wrong or 'none'} | "
            f"{worse or 'none'} | {c['derive_s']} |"
        )
    return lines


def common(houses: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The houses every setup was scored on (a probe that read 15 m cannot be cropped to 21)."""
    return [h for h in houses if not any(h[how].get("skipped") for how in HOWS)]


def summary(all_houses: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for how in HOWS:
        houses = [h for h in all_houses if not h[how].get("skipped")]
        by: dict[str, Any] = {
            "houses": len(houses),
            "points": spread([h[how]["points"] for h in houses if "points" in h[how]]),
        }
        for against in ("vs_lidar", "vs_truth", "vs_ref"):
            table: dict[str, Any] = {}
            for name in [*QUANTITIES, "pitch_deg"]:
                vals = [
                    h[how][against][name]
                    for h in houses
                    if h[how].get(against) and h[how][against].get(name) is not None
                ]
                table[name] = spread(vals)
            by[against] = table
        ious = [h[how]["iou_lidar"] for h in houses if "iou_lidar" in h[how]]
        by["iou_lidar"] = spread(ious)
        by["iou_lidar_aligned"] = spread(
            [h[how]["iou_lidar_aligned"] for h in houses if "iou_lidar_aligned" in h[how]]
        )
        codes: dict[str, int] = {}
        for h in houses:
            for _part, code, _why in h[how]["refusals"]:
                codes[code] = codes.get(code, 0) + 1
        by["refusals"] = codes
        took = [h[how]["derive_s"] for h in houses if "derive_s" in h[how]]
        by["derive_s"] = round(statistics.fmean(took), 4) if took else None
        by["drafted"] = {
            name: sum(1 for h in houses if h[how]["q"].get(key) is not None)
            for name, key in (("roof", "roof_area"), ("siding", "wall_face"), ("gutter", "gutter"))
        }
        out[how] = by
    houses = list(all_houses)
    fps = [h["footprint"] for h in houses if "footprint" in h]
    out["footprint"] = {
        "iou_lidar": spread([f["iou_lidar"] for f in fps if "iou_lidar" in f]),
        "plan_vs_lidar": spread(
            [f["plan_vs_lidar"] for f in fps if f.get("plan_vs_lidar") is not None]
        ),
        "perimeter_vs_lidar": spread(
            [f["perimeter_vs_lidar"] for f in fps if f.get("perimeter_vs_lidar") is not None]
        ),
        "perimeter_vs_truth": spread(
            [f["perimeter_vs_truth"] for f in fps if f.get("perimeter_vs_truth") is not None]
        ),
    }
    secs = [h["grid"]["seconds"] for h in houses if h["grid"].get("seconds") is not None]
    out["seconds"] = spread(secs)
    return out


COMPARED: Final = ("roof_plan", "perimeter", "eave", "roof_area", "wall_face", "gutter")


def compare_table(s: Mapping[str, Any]) -> list[str]:
    """One row per setup: houses, drafts, points read and the mean absolute % error of each
    quantity against each house's best reference (n in brackets), pitch in degrees."""
    head = "| Setup | Houses | Points read (mean) | Roof / siding / gutter drafted | "
    head += " | ".join(COMPARED) + " | pitch (deg) | Refusals | Derive (s) |"
    lines = [head, "|" + "---|" * (len(COMPARED) + 7)]
    for how in HOWS:
        by = s[how]
        d = by["drafted"]
        cells = []
        for name in [*COMPARED, "pitch_deg"]:
            x = by["vs_ref"][name]
            cells.append(f"{x['mean_abs']} ({x['n']})" if x.get("n") else "")
        pts = by["points"].get("mean") if by["points"].get("n") else None
        lines.append(
            f"| {how} | {by['houses']} | {'' if pts is None else round(pts)} | "
            f"{d['roof']} / {d['siding']} / {d['gutter']} | "
            + " | ".join(cells)
            + " | "
            + ", ".join(f"{k} x{v}" for k, v in sorted(by["refusals"].items()))
            + f" | {by.get('derive_s') if by.get('derive_s') is not None else ''} |"
        )
    return lines


def interval_table(by: Mapping[str, Any]) -> list[str]:
    """One row per quantity: houses, mean absolute % and its 95 % bootstrap interval, mean %."""
    lines = [
        "| Quantity | Houses | Mean absolute % | 95 % interval | Mean % |",
        "|---|---|---|---|---|",
    ]
    for name in [*COMPARED, "pitch_deg"]:
        x = by["vs_ref"][name]
        if not x.get("n"):
            continue
        ci = x.get("interval")
        band = f"{ci[0]} to {ci[1]}" if ci else ""
        lines.append(f"| {name} | {x['n']} | {x['mean_abs']} | {band} | {x['mean']:+} |")
    return lines


def fixes_table(fixes: Mapping[str, Any]) -> list[str]:
    """One row per fix and quantity: houses both scored, the mean of |fix| - |product| in
    percentage points (negative: the fix is nearer the reference), its 95 % interval, and the
    houses each was nearer on."""
    lines = [
        "| Fix | Siding drafted (product / fix) | Quantity | Houses | Mean change (points) "
        "| 95 % interval | Fix nearer / product nearer |",
        "|---|---|---|---|---|---|---|",
    ]
    for fix, by in fixes.items():
        d = by["drafted"]
        for name in COMPARED:
            x = by[name]
            if not x["n"]:
                continue
            ci = x["interval"]
            band = f"{ci[0]:+} to {ci[1]:+}" if ci else ""
            lines.append(
                f"| {fix} | {d['product']} / {d['fix']} | {name} | {x['n']} | {x['mean']:+} | "
                f"{band} | {x['fix_nearer']} / {x['product_nearer']} |"
            )
    return lines


def markdown(res: Mapping[str, Any]) -> str:
    lines = ["# Google Earth alone: the 3D surface against the lidar and the drawings", ""]
    lines += ["## Every setup, every house it could be scored on", ""]
    lines += compare_table(res["summary"]) + [""]
    if "summary_common" in res:
        lines += ["## Every setup, on the houses all setups were scored on", ""]
        lines += compare_table(res["summary_common"]) + [""]
    if "summary_held_out" in res:
        lines += [
            f"## Held out (read after the method was frozen): {', '.join(res['held_out'])}",
            "",
        ]
        lines += compare_table(res["summary_held_out"]) + [""]
        lines += ["## Held out, on the houses all setups were scored on", ""]
        lines += compare_table(res["summary_held_out_common"]) + [""]
    if "summary_held_out" in res:
        lines += ["## Held out, the product, with 95 % bootstrap intervals", ""]
        lines += interval_table(res["summary_held_out"][PRODUCT]) + [""]
    for scope in ("fixes_held_out", "fixes_all"):
        if scope in res:
            lines += [f"## Each fix against the product, paired ({scope})", ""]
            lines += fixes_table(res[scope]) + [""]
    for scope in ("changes_held_out", "changes_all"):
        if scope in res:
            lines += [f"## Drafted, refused, wrong and worse, against the product ({scope})", ""]
            lines += changes_table(res[scope]) + [""]
    for scope in ("candidates_held_out", "candidates_all"):
        if scope in res:
            lines += [f"## Each candidate against the product, paired ({scope})", ""]
            lines += fixes_table(res[scope]) + [""]
    for how in HOWS:
        s = res["summary"][how]
        lines += [f"## Setup: {how}", ""]
        lines.append(
            f"Drafted: {s['drafted']}; refusals: {s['refusals']}; IoU with the lidar "
            f"outline {s['iou_lidar']}, aligned {s['iou_lidar_aligned']}"
        )
        lines.append("")
        lines.append(
            "| Quantity | vs lidar (n, mean abs %, mean %, worst) "
            "| vs drawings (n, mean abs %, mean %, worst) |"
        )
        lines.append("|---|---|---|")
        for name in [*QUANTITIES, "pitch_deg"]:
            a, b = s["vs_lidar"][name], s["vs_truth"][name]

            def cell(x: Mapping[str, Any]) -> str:
                if not x.get("n"):
                    return "0"
                return f"{x['n']}, {x['mean_abs']}, {x['mean']:+}, {x['worst']:+}"

            lines.append(f"| {name} | {cell(a)} | {cell(b)} |")
        lines.append("")
    lines += [
        "## Per house",
        "",
        "| House | Ref | Code | Kind | IoU | Plan | Perim | Eave | Pitch | Roof | Face | Gutter |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for h in res["houses"]:
        e = h[PRODUCT]
        v = e.get("vs_truth") or e.get("vs_lidar") or {}
        ref = "drawings" if e.get("vs_truth") else ("lidar" if e.get("vs_lidar") else "none")

        def p(k: str, v: Mapping[str, Any] = v) -> str:
            x = v.get(k)
            return "" if x is None else f"{x:+.1f}"

        lines.append(
            f"| {h['house']} | {ref} | {e['code'] or ''} | {e['kind'] or ''} | "
            f"{e.get('iou_lidar', '')} | {p('roof_plan')} | {p('perimeter')} | {p('eave')} | "
            f"{p('pitch_deg')} | {p('roof_area')} | {p('wall_face')} | {p('gutter')} |"
        )
    lines.append("")
    return "\n".join(lines)


def run(args: argparse.Namespace) -> int:
    args.out.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    gathers = json.loads((args.inputs / "gathers.json").read_text(encoding="utf-8"))
    pins = json.loads((args.inputs / "pins.json").read_text(encoding="utf-8"))
    truths = {h.id: truth_quantities(h) for h in mt.load_all(args.habs_truth)}
    houses = []
    for path in sorted((args.inputs / "grids").glob("*.json")):
        hid = path.stem
        grid = json.loads(path.read_text(encoding="utf-8"))
        scored = score_house(hid, grid, pins[hid], gathers.get(hid) or {}, truths.get(hid))
        houses.append(scored)
        rec.case(hid, "passed", detail={"code": scored[PRODUCT]["code"]})
    if args.held_out is not None:
        # EVAL_REPORT 179: the houses read after the method was frozen, named in a file.
        named = set(json.loads(args.held_out.read_text(encoding="utf-8")))
        held = [h for h in houses if h["house"] in named]
    else:
        held = [h for h in houses if h["house"] not in DEVELOPMENT]
    res = {
        "houses": houses,
        "summary": summary(houses),
        "summary_common": summary(common(houses)),
        "summary_held_out": summary(held),
        "summary_held_out_common": summary(common(held)),
        "held_out": [h["house"] for h in held],
        "fixes_held_out": {fix: paired(held, fix) for fix in FIXES},
        "fixes_all": {fix: paired(houses, fix) for fix in FIXES},
        # EVAL_REPORT 185: the candidates against wings and trees.
        "candidates_held_out": {c: paired(held, c) for c in CANDIDATES},
        "candidates_all": {c: paired(houses, c) for c in CANDIDATES},
        "changes_held_out": {c: changes(held, c) for c in (PRODUCT, *CANDIDATES)},
        "changes_all": {c: changes(houses, c) for c in (PRODUCT, *CANDIDATES)},
    }
    (args.out / "earth_surface.json").write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
    text = markdown(res)
    (args.out / "earth_surface.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"houses": len(houses)})
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--inputs", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--habs-truth", type=Path, default=mt.FIXTURES)
    p.add_argument(
        "--held-out",
        type=Path,
        default=None,
        help="a JSON list of the houses read after the method was frozen (EVAL_REPORT 179); "
        "default: every house but section 176's development houses",
    )
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
