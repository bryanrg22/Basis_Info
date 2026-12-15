"""``python -m evals.measure_commercial``: the lidar shell scored against measured drawings of
buildings that are not houses (EVAL_REPORT 156).

Sections 103 and 105 scored the shell (:mod:`basis.geo.shell`) on six HABS houses. This harness
does the same for stores, banks, schools, mills and the like, from the Historic American
Buildings Survey's measured drawings (Library of Congress, public domain). The truths are
``evals/fixtures/measure_truth_commercial/<id>.json`` in the houses' own format
(:mod:`evals.measure_truth`, ``measure_truth/v1``), with one convention of their own for a roof
behind a parapet (``roof_shape`` names a parapet):

* ``heights.eave`` is the grade to the **roof deck** at the wall (where a flat roof's edge
  would be, and what the shell's flat-roof eave reads: the roof plane where it meets the edge);
* ``heights.ridge`` is the grade to the **top of the parapet** (the coping): the top of the
  outside wall, and the highest point of the roof's edge as the lidar flies it;
* ``roof.overhang`` is zero (the wall face is the roof's edge) and ``roof.eaves`` is not set:
  such a roof drains through scuppers or inside drains, so there is no gutter truth.

From those, :func:`truths` gives for a parapet roof: the plan quantities (perimeter, long side,
footprint) as the houses have them; ``deck_height_ft`` and ``parapet_height_ft``; two wall
faces, ``wall_area_deck_sf`` (perimeter x deck) and ``wall_area_parapet_sf`` (perimeter x
parapet top, the outside wall face an estimator takes off, the parapet's outside included);
``roof_plan_sf`` the outside wall outline (no overhang); and no roof surface or gutter. A
building with a pitched roof keeps the houses' truths unchanged.

Stages:

``gather``  (network, free) the product's own gather (:func:`evals.lidar_gathers.gather_one`)
            at each building's centre, with the settings ``basis.config.Settings`` has today
            and the shell and footprint switches on, kept as ``<geo>/<id>/gather.json``.
``points``  (network, free) the points of the area that gather read, through the product's
            reader (:func:`basis.geo.shell.read_points`, the same ranking), kept as
            ``<geo>/<id>/points.npz`` and ``points.json``.
``score``   (no network) each building's shell drafted again from its kept points with the
            gather's own settings (:func:`read_product`), checked equal to the gather's stored
            shell, scored against the truth and beside today's formula (M0), and the rows a study
            would get (:func:`basis.domain.measure_drafts.exterior_drafts`). Writes
            ``measure_commercial.json`` and ``.md`` into ``--out`` and records the run.
``pictures`` one picture a building: the points by height, the shell's roof and wall outlines,
            the footprint on record.

Run from ``backEnd/``::

    uv run python -m evals.measure_commercial gather --geo DIR
    uv run python -m evals.measure_commercial points --geo DIR
    uv run python -m evals.measure_commercial score --geo DIR --out RUN
    uv run python -m evals.measure_commercial pictures --geo DIR --out RUN
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import numpy as np

from basis.activities.draft_inputs import shell_source
from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.geo import shell
from basis.geo.geometry import to_mercator
from basis.geo.http import PoliteClient
from evals import lidar_coverage as lc
from evals import lidar_gathers as lg
from evals import measure_eval as me
from evals import measure_points, record
from evals import measure_truth as mt

COMPONENT: Final = "measure_commercial"
VERSION: Final = "v1"
FIXTURES: Final = Path(__file__).parent / "fixtures" / "measure_truth_commercial"
M_TO_FT: Final = 1 / 0.3048
SQM_TO_SF: Final = M_TO_FT * M_TO_FT

#: Each shell quantity and the truth it is compared with (the truth's name, the factor from
#: the shell's unit to the truth's).
PAIRS: Final[dict[str, tuple[str, str, float]]] = {
    "perimeter": ("perimeter_m", "perimeter_ft", M_TO_FT),
    "long side": ("long_side_m", "long_side_ft", M_TO_FT),
    "footprint": ("footprint_m2", "footprint_sf", SQM_TO_SF),
    "wall height, against the roof deck": ("wall_height_m", "deck_height_ft", M_TO_FT),
    "wall height, against the parapet top": ("wall_height_m", "parapet_height_ft", M_TO_FT),
    "wall height, against the eave": ("wall_height_m", "eave_height_ft", M_TO_FT),
    "wall face, against the wall to the deck": ("wall_face_m2", "wall_area_deck_sf", SQM_TO_SF),
    "wall face, against the wall to the parapet top": (
        "wall_face_m2",
        "wall_area_parapet_sf",
        SQM_TO_SF,
    ),
    "wall face, against the wall to the eave": ("wall_face_m2", "wall_area_eave_sf", SQM_TO_SF),
    "roof plan": ("roof_outline_m2", "roof_plan_sf", SQM_TO_SF),
    "roof surface": ("roof_area_m2", "roof_area_sf", SQM_TO_SF),
    "gutter": ("gutter_m", "gutter_ft", M_TO_FT),
}
#: The houses' numbers the commercial ones are set beside (EVAL_REPORT 105.1 and 154.5: the six
#: measured houses standing unchanged, the shell with the product's settings; mean absolute %).
HOUSES_105: Final[dict[str, float]] = {
    "perimeter": 5.8,
    "long side": 13.7,
    "footprint": 20.8,
    "wall height, against the eave": 2.3,
    "wall face, against the wall to the eave": 6.4,
    "roof plan": 8.6,
    "roof surface": 10.4,
    "gutter": 6.2,
}
#: M0's quantities and the truths they are compared with (the same pairing as the houses).
M0_PAIRS: Final[dict[str, str]] = {
    "perimeter": "perimeter_ft",
    "long side": "long_side_ft",
    "footprint": "footprint_sf",
    "wall height, against the roof deck": "deck_height_ft",
    "wall height, against the parapet top": "parapet_height_ft",
    "wall height, against the eave": "eave_height_ft",
    "wall face, against the wall to the deck": "wall_area_deck_sf",
    "wall face, against the wall to the parapet top": "wall_area_parapet_sf",
    "wall face, against the wall to the eave": "wall_area_eave_sf",
    "roof plan": "roof_plan_sf",
    "roof surface": "roof_area_sf",
    "gutter": "gutter_ft",
}
M0_KEYS: Final[dict[str, str]] = {
    "perimeter": "perimeter_ft",
    "long side": "long_side_ft",
    "footprint": "footprint_sf",
    "wall height, against the roof deck": "eave_height_ft",
    "wall height, against the parapet top": "eave_height_ft",
    "wall height, against the eave": "eave_height_ft",
    "wall face, against the wall to the deck": "wall_area_gross_sf",
    "wall face, against the wall to the parapet top": "wall_area_gross_sf",
    "wall face, against the wall to the eave": "wall_area_gross_sf",
    "roof plan": "roof_plan_sf",
    "roof surface": "roof_area_sf",
    "gutter": "gutter_ft",
}


# ------------------------------------------------------------------ truths


def has_parapet(house: mt.House) -> bool:
    return "parapet" in house.roof_shape.lower()


def truths(house: mt.House) -> dict[str, float]:
    """The true values a shell is scored on (module docstring). Feet and square feet."""
    base = mt.truths(house)
    out: dict[str, float] = {
        k: base[k].value for k in ("perimeter_ft", "long_side_ft", "footprint_sf", "gla_sf")
    }
    perimeter = out["perimeter_ft"]
    eave, ridge = house.heights.eave, house.heights.ridge
    if has_parapet(house):
        if eave is not None:
            out["deck_height_ft"] = eave.above_grade_ft
            out["wall_area_deck_sf"] = perimeter * eave.above_grade_ft
        if ridge is not None:
            out["parapet_height_ft"] = ridge.above_grade_ft
            out["wall_area_parapet_sf"] = perimeter * ridge.above_grade_ft
        out["roof_plan_sf"] = out["footprint_sf"]
        return out
    for key, name in (
        ("eave_height_ft", "eave_height_ft"),
        ("wall_area_gross_sf", "wall_area_eave_sf"),
        ("roof_plan_sf", "roof_plan_sf"),
        ("roof_area_sf", "roof_area_sf"),
        ("gutter_ft", "gutter_ft"),
    ):
        if key in base:
            out[name] = base[key].value
    return out


def tiers(house: mt.House) -> dict[str, str]:
    """How firm each truth is: the plan's tier for the plan quantities, each height's own."""
    plan = mt.truths(house)["perimeter_ft"].tier
    out: dict[str, str] = {"plan": plan}
    for name, h in (("eave", house.heights.eave), ("ridge", house.heights.ridge)):
        if h is not None:
            out[name] = h.how
    return out


# ------------------------------------------------------------------ the product's read


def product_config() -> Any:
    """The gather as the product's settings make it today, with its two switches on."""
    return lg.product_config(Settings(_env_file=None))


def drafting() -> dict[str, Any]:
    return lg.draft_settings(Settings(_env_file=None))


def how_of(gather: Mapping[str, Any]) -> dict[str, Any]:
    """:func:`basis.geo.shell.derive`'s keywords as the gather that read the building had them
    (its config and the datum shift it stored)."""
    config = gather["config"]
    lidar = gather.get("lidar") or {}
    shift = lidar.get("datum_shift_m") or [0.0, 0.0]
    return {
        "shift_m": (float(shift[0]), float(shift[1])),
        "outline": config["lidar_outline"],
        "pieces": config["shell_pieces"],
        "old_classes": config["shell_old_classes"],
        "wall_planes": config["shell_wall_planes"],
    }


def read_product(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box_lonlat: Sequence[float],
    structure: Mapping[str, Any] | None,
    how: Mapping[str, Any],
    *,
    keep: shell.KeepWhen = "larger",
    reads: int = shell.REREADS,
) -> tuple[shell.Shell, dict[str, Any]]:
    """The shell as the gather drafts it (:meth:`basis.geo.gather.Gatherer._shell`): the read
    kept to the footprint where the first roof is over 1.5 times it, then the wall height read
    ``reads`` more times. Returns the shell and the record the gather stores. Pure."""
    box = lc.mercator_box(box_lonlat)
    kept = shell.derive_kept(points, pin[0], pin[1], box, structure, when=keep, **how)
    got = kept.shell
    stored = shell.as_record(got)
    if kept.note is not None:
        stored["kept_to_footprint"] = kept.note
    if reads > 1 and got.eave_main_m is not None:
        heights = [
            shell.reread_one(points, pin[0], pin[1], box, k, **kept.how) for k in range(reads)
        ]
        stored["wall_height"] = shell.wall_height_record(shell.weigh_rereads(heights))
    return got, stored


def wall_height_m(stored: Mapping[str, Any]) -> float | None:
    """The height a siding draft uses: the re-reads' median where they hold, else none (the
    row is refused); the one read where there were no re-reads."""
    again = stored.get("wall_height")
    if isinstance(again, Mapping):
        median = again.get("median_m")
        return float(median) if again.get("steady") and median is not None else None
    eave = stored.get("eave_main_m")
    return None if eave is None else float(eave)


def shell_quantities(got: shell.Shell, stored: Mapping[str, Any]) -> dict[str, float | None]:
    """The quantities the shell hands a study, in metres and square metres. The wall face is
    the wall perimeter times the height the siding draft uses (:func:`wall_height_m`)."""
    height = wall_height_m(stored)
    ring = got.roof_outline_m
    return {
        "perimeter_m": got.perimeter_m,
        "long_side_m": got.long_side_m,
        "footprint_m2": got.footprint_m2,
        "wall_height_m": height,
        "one_read_eave_m": got.eave_main_m,
        "wall_face_m2": None
        if height is None or got.perimeter_m is None
        else got.perimeter_m * height,
        "roof_outline_m2": shell.ring_area(ring) if len(ring) >= 3 else None,
        "roof_plan_m2": got.roof_plan_m2,
        "roof_area_m2": got.roof_area_m2,
        "gutter_m": got.gutter_m,
        "ridge_m": got.ridge_m,
        "overhang_m": got.overhang_m,
    }


def errors(
    quantities: Mapping[str, float | None], truth: Mapping[str, float]
) -> dict[str, dict[str, float]]:
    """Signed percent error of each pair in :data:`PAIRS` that has both a value and a truth."""
    out: dict[str, dict[str, float]] = {}
    for name, (key, truth_key, factor) in PAIRS.items():
        got, true = quantities.get(key), truth.get(truth_key)
        if got is None or not true:
            continue
        value = float(got) * factor
        out[name] = {
            "value": round(value, 2),
            "truth": round(true, 2),
            "signed_pct": round(me.error_pct(value, true), 2),
        }
    return out


def m0_applies(house: mt.House) -> bool:
    """Whether the truth file holds a floor for every storey, so its floor area is the
    building's (the formula's input)."""
    return sum(1 for f in house.floors if f.finished) >= house.stories


def m0_errors(house: mt.House, truth: Mapping[str, float]) -> dict[str, dict[str, float]]:
    """Today's formula (EVAL_REPORT 103.3) from the drawings' floor area and storeys, against
    the same truths. Run only where every storey's floor was transcribed (:func:`m0_applies`):
    a floor area short of storeys would score the transcription, not the formula."""
    if not m0_applies(house):
        return {}
    got = me.run_m0(house).quantities
    out: dict[str, dict[str, float]] = {}
    for name, truth_key in M0_PAIRS.items():
        value, true = got.get(M0_KEYS[name]), truth.get(truth_key)
        if value is None or not true or not math.isfinite(value):
            continue
        out[name] = {
            "value": round(value, 2),
            "truth": round(true, 2),
            "signed_pct": round(me.error_pct(value, true), 2),
        }
    return out


def drafts_of(
    gather: Mapping[str, Any], stored: Mapping[str, Any], settings: Mapping[str, Any]
) -> dict[str, Any]:
    """The rows a study gets from the shell record, through the activity's own source and the
    draft rules: each row's quantity, or why it was not drafted."""
    lidar = dict(gather.get("lidar") or {})
    source = shell_source("measure_commercial", lidar, stored)
    rows, skipped = md.exterior_drafts(source, {}, {}, **settings)
    out: dict[str, Any] = {"rows": {}, "refused": {}}
    for label in lc.LABELS:
        if label in rows:
            out["rows"][label] = f"{rows[label].record['quantity']} {rows[label].record['unit']}"
        elif label in skipped:
            out["refused"][label] = skipped[label]
    verdict = md.size_verdict(stored, source.structure)
    if verdict is not None:
        out["size_ratio"] = float(verdict.ratio)
    return out


SAME_KEYS: Final = (
    "code",
    "roof_plan_m2",
    "perimeter_m",
    "eave_main_m",
    "roof_area_m2",
    "gutter_m",
    "wall_face_m2",
    "footprint_m2",
)


def same_as_gather(stored: Mapping[str, Any], gathered: Mapping[str, Any] | None) -> bool | None:
    """Whether the shell read again from the kept points is the one the gather stored (the
    quantities, the re-reads' median and agreement, and the kept note, floats to 1e-9);
    ``None`` where the gather stored none."""
    if not isinstance(gathered, Mapping) or "method" not in gathered:
        return None
    for key in SAME_KEYS:
        a, b = stored.get(key), gathered.get(key)
        if isinstance(a, float) and isinstance(b, float):
            if not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9):
                return False
        elif a != b:
            return False
    again_a, again_b = stored.get("wall_height") or {}, gathered.get("wall_height") or {}
    for key in ("reads", "agree", "steady"):
        if again_a.get(key) != again_b.get(key):
            return False
    a, b = again_a.get("median_m"), again_b.get("median_m")
    if a is None or b is None:
        if a is not b:
            return False
    elif not math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9):
        return False
    return bool(stored.get("kept_to_footprint") == gathered.get("kept_to_footprint"))


def rereads_off(stored: Mapping[str, Any], gathered: Mapping[str, Any] | None) -> list[int]:
    """The re-reads (by number) whose height differs by more than a millimetre between the
    shell read again from the kept points and the gather's: :func:`same_as_gather` compares
    what the record hands a study (the median, the count that agree), this says whether a
    single re-read moved underneath it."""
    if not isinstance(gathered, Mapping):
        return []
    a = (stored.get("wall_height") or {}).get("heights_m") or []
    b = (gathered.get("wall_height") or {}).get("heights_m") or []
    if len(a) != len(b):
        return list(range(max(len(a), len(b))))
    return [k for k, (x, y) in enumerate(zip(a, b, strict=True)) if abs(x - y) > 1e-3]


# ------------------------------------------------------------------ one building


def load_gather(folder: Path) -> dict[str, Any] | None:
    path = folder / "gather.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def score_building(house: mt.House, folder: Path, settings: Mapping[str, Any]) -> dict[str, Any]:
    """One building: the truth, today's formula, and, where its points are kept, the product's
    shell against the truth and the rows a study gets."""
    truth = truths(house)
    row: dict[str, Any] = {
        "id": house.id,
        "name": house.name,
        "survey_number": house.survey_number,
        "stories": house.stories,
        "roof_shape": house.roof_shape,
        "parapet": has_parapet(house),
        "standing": house.standing.status,
        "tiers": tiers(house),
        "truth": {k: round(v, 2) for k, v in truth.items()},
        "m0": m0_errors(house, truth),
    }
    gather = load_gather(folder)
    if gather is None or not (folder / "points.npz").is_file():
        row["outcome"] = "no points kept"
        return row
    lidar = gather.get("lidar") or {}
    meta = json.loads((folder / "points.json").read_text(encoding="utf-8"))
    points = measure_points.load_points(folder)
    pin = (float(gather["lon"]), float(gather["lat"]))
    structure = lidar.get("structure")
    structure = structure if isinstance(structure, Mapping) and "outline" in structure else None
    started = time.process_time()
    got, stored = read_product(points, pin, meta["box_lonlat"], structure, how_of(gather))
    row["cpu_s"] = round(time.process_time() - started, 2)
    quantities = shell_quantities(got, stored)
    row.update(
        outcome="read",
        project=meta.get("project"),
        points=meta.get("points"),
        area=lidar.get("area", "fixed"),
        shell_code=got.code,
        refusals=[list(r) for r in got.refusals],
        classification=got.classification,
        kept_to_footprint=stored.get("kept_to_footprint"),
        wall_height=stored.get("wall_height"),
        quantities={k: None if v is None else round(float(v), 3) for k, v in quantities.items()},
        edges={kind: sum(1 for e in got.edges if e.kind == kind) for kind in ("eave", "rake")},
        pitch_deg=got.pitch_deg,
        errors=errors(quantities, truth),
        drafts=drafts_of(gather, stored, settings),
        same_as_gather=same_as_gather(stored, lidar.get("shell")),
        rereads_off=rereads_off(stored, lidar.get("shell")),
    )
    footprint = (structure or {}).get("area_m2")
    if footprint:
        row["footprint_on_record_m2"] = footprint
    return row


# ------------------------------------------------------------------ the tables


def _mean(values: Sequence[float]) -> float | None:
    return round(statistics.fmean(values), 2) if values else None


def summary(rows: Sequence[Mapping[str, Any]], which: str) -> list[dict[str, Any]]:
    """Per quantity: n, mean signed, SD, mean absolute, worst, for the shell (``errors``) or
    today's formula (``m0``)."""
    out: list[dict[str, Any]] = []
    for name in PAIRS:
        got = [(r["id"], r[which][name]["signed_pct"]) for r in rows if name in r.get(which, {})]
        if not got:
            continue
        signed = [s for _, s in got]
        worst = max(got, key=lambda p: abs(p[1]))
        out.append(
            {
                "quantity": name,
                "n": len(got),
                "mean_signed_pct": _mean(signed),
                "sd_signed_pct": round(statistics.stdev(signed), 2) if len(signed) > 1 else None,
                "mean_abs_pct": _mean([abs(s) for s in signed]),
                "worst_abs_pct": round(abs(worst[1]), 2),
                "worst": worst[0],
                "houses_105_abs_pct": HOUSES_105.get(name),
            }
        )
    return out


def _f(value: Any, digits: int = 1) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:,.{digits}f}"
    return str(value)


def markdown(doc: Mapping[str, Any]) -> str:
    rows = doc["buildings"]
    lines = [
        "# The lidar shell against measured drawings of buildings that are not houses",
        "",
        f"{len(rows)} buildings; settings: {doc['settings']}",
        "",
        "## Mean errors, the shell and today's formula",
        "",
        "| Quantity | n | Shell mean signed % | SD | Shell mean abs % | Worst (building) "
        "| Houses (105) mean abs % | n M0 | M0 mean signed % | M0 mean abs % |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    m0 = {r["quantity"]: r for r in doc["m0_summary"]}
    for r in doc["summary"]:
        z = m0.get(r["quantity"], {})
        lines.append(
            f"| {r['quantity']} | {r['n']} | {_f(r['mean_signed_pct'])} | "
            f"{_f(r['sd_signed_pct'])} | {_f(r['mean_abs_pct'])} | "
            f"{_f(r['worst_abs_pct'])} ({r['worst']}) | {_f(r['houses_105_abs_pct'])} | "
            f"{_f(z.get('n'))} | {_f(z.get('mean_signed_pct'))} | {_f(z.get('mean_abs_pct'))} |"
        )
    lines += [
        "",
        "## Per building, signed % (value against truth)",
        "",
        "| Building | Roof | Quantity | Shell | M0 |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        for name in PAIRS:
            s, z = r.get("errors", {}).get(name), r.get("m0", {}).get(name)
            if s is None and z is None:
                continue
            cell = (
                ""
                if s is None
                else f"{s['signed_pct']:+.1f} ({s['value']:,.1f} vs {s['truth']:,.1f})"
            )
            zcell = "" if z is None else f"{z['signed_pct']:+.1f} ({z['value']:,.1f})"
            roof = "parapet" if r["parapet"] else "pitched"
            lines.append(f"| {r['id']} | {roof} | {name} | {cell} | {zcell} |")
    lines += [
        "",
        "## What a study gets",
        "",
        "| Building | Outcome | Rows drafted | Refused (why) | Size ratio | Same as the gather |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        d = r.get("drafts") or {}
        drafted = ", ".join(f"{k} {v}" for k, v in (d.get("rows") or {}).items())
        refused = "; ".join(f"{k}: {v}" for k, v in (d.get("refused") or {}).items())
        lines.append(
            f"| {r['id']} | {r['outcome']} | {drafted} | {refused} | "
            f"{_f(d.get('size_ratio'), 2)} | {_f(r.get('same_as_gather'))} |"
        )
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ pictures


def picture(points: shell.ShellPoints, row: Mapping[str, Any], gather: Mapping[str, Any]) -> Any:
    """The points more than 1.5 m above the ground (green low to orange high), the shell's roof
    outline in magenta, its walls in cyan, the footprint on record in yellow, the pin a red
    cross. North is up; the white bar is 10 m."""
    from PIL import Image, ImageDraw

    lon, lat = float(gather["lon"]), float(gather["lat"])
    lidar = gather.get("lidar") or {}
    stored = lidar.get("shell") or {}
    structure = lidar.get("structure") or {}
    k = float(np.cos(np.radians(lat)))
    cx, cy = to_mercator(lon, lat)

    def local(ring: Any) -> list[tuple[float, float]]:
        out = []
        for p in ring or []:
            x, y = to_mercator(float(p[0]), float(p[1]))
            out.append(((x - cx) * k, (y - cy) * k))
        return out

    roof, walls, foot = (
        local(stored.get("roof_outline")),
        local(stored.get("wall_outline")),
        local(structure.get("outline")),
    )
    east, north = (points.x - cx) * k, (points.y - cy) * k
    ground_pts = points.cls == 2
    ground = float(np.median(points.z[ground_pts])) if ground_pts.any() else float(points.z.min())
    every = [*roof, *foot] or [(0.0, 0.0)]
    pad = 12.0
    x0, x1 = min(p[0] for p in every) - pad, max(p[0] for p in every) + pad
    y0, y1 = min(p[1] for p in every) - pad, max(p[1] for p in every) + pad
    size = 900
    scale = size / max(x1 - x0, y1 - y0)
    w, h = int((x1 - x0) * scale) + 1, int((y1 - y0) * scale) + 1
    shade = np.zeros((h, w), dtype=np.float64)
    top = max(float(row.get("truth", {}).get("parapet_height_ft") or 0) * 0.3048, 10.0)
    tall = (points.z - ground > 1.5) & (east > x0) & (east < x1) & (north > y0) & (north < y1)
    px = ((east[tall] - x0) * scale).astype(np.int64)
    py = ((y1 - north[tall]) * scale).astype(np.int64)
    level = np.clip((points.z[tall] - ground) / top, 0.0, 1.0)
    np.maximum.at(shade, (np.clip(py, 0, h - 1), np.clip(px, 0, w - 1)), 0.35 + 0.65 * level)
    lit = shade > 0
    t = np.where(lit, (shade - 0.35) / 0.65, 0.0)
    rgb = np.stack(
        [
            np.where(lit, 60 + 195 * t, 0).astype(np.uint8),
            np.where(lit, 200 - 60 * t, 0).astype(np.uint8),
            np.where(lit, 90 - 60 * t, 0).astype(np.uint8),
        ],
        axis=-1,
    )
    image = Image.fromarray(rgb, "RGB")
    pen = ImageDraw.Draw(image)

    def line(ring: list[tuple[float, float]], colour: str, width: int) -> None:
        if len(ring) >= 3:
            pen.line(
                [((x - x0) * scale, (y1 - y) * scale) for x, y in [*ring, ring[0]]],
                fill=colour,
                width=width,
            )

    line(foot, "yellow", 3)
    line(roof, "magenta", 2)
    line(walls, "cyan", 1)
    ox, oy = (0 - x0) * scale, (y1 - 0) * scale
    pen.line([(ox - 9, oy), (ox + 9, oy)], fill="red", width=3)
    pen.line([(ox, oy - 9), (ox, oy + 9)], fill="red", width=3)
    pen.line([(12, h - 14), (12 + 10 * scale, h - 14)], fill="white", width=4)
    pen.text(
        (12, 8),
        f"{row['id']}: yellow footprint on record, magenta roof, cyan walls; height scale "
        f"0 to {top:.1f} m",
        fill="white",
    )
    return image


# ------------------------------------------------------------------ stages


def buildings(args: argparse.Namespace) -> list[mt.House]:
    found = mt.load_all(args.truth)
    wanted = set(args.only.split(",")) if args.only else None
    return [h for h in found if wanted is None or h.id in wanted]


def pins(args: argparse.Namespace) -> list[tuple[str, float, float]]:
    """``(id, lon, lat)``: the ``--point`` specs (``id:lat,lon``, for a candidate screened before
    its truth file is written), else every truth file's building centre."""
    if args.point:
        out = []
        for spec in args.point:
            name, _, where = spec.partition(":")
            lat, _, lon = where.partition(",")
            out.append((name, float(lon), float(lat)))
        return out
    return [(h.id, h.location.lon, h.location.lat) for h in buildings(args)]


async def run_gather(args: argparse.Namespace) -> int:
    config = product_config()
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        for name, lon, lat in pins(args):
            folder = args.geo / name
            if (folder / "gather.json").is_file() and not args.refresh:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            pin = (lon, lat)
            kept = await lg.gather_one(client, pin, config)
            kept.update(
                house=name,
                lon=pin[0],
                lat=pin[1],
                config={k: getattr(config, k) for k in config.__dataclass_fields__},
                at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
            lc._write(folder / "gather.json", kept)
            lidar = kept.get("lidar") or {}
            print(name, kept["status"], lidar.get("project"), lidar.get("area"), flush=True)
    finally:
        await client.aclose()
    return 0


async def run_points(args: argparse.Namespace) -> int:
    config = product_config()
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        for name, lon, lat in pins(args):
            folder = args.geo / name
            gather = load_gather(folder)
            lidar = (gather or {}).get("lidar") or {}
            if not lidar.get("box_lonlat") or (folder / "points.npz").is_file():
                continue
            started, before = time.monotonic(), client.requests
            box = [float(v) for v in lidar["box_lonlat"]]
            read = await shell.read_points(
                client,
                lon,
                lat,
                (box[0], box[1], box[2], box[3]),
                max_nodes=config.lidar_max_nodes,
                suffix_year=config.lidar_suffix_year,
            )
            if read is None:
                print(name, "no points", flush=True)
                continue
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
                    "box_lonlat": box,
                    "seconds": round(time.monotonic() - started, 2),
                    "requests": client.requests - before,
                },
            )
            print(name, read.project, int(read.points.x.size), flush=True)
    finally:
        await client.aclose()
    return 0


def run_score(args: argparse.Namespace) -> int:
    args.out.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = drafting()
    rows = []
    for house in buildings(args):
        row = score_building(house, args.geo / house.id, settings)
        rows.append(row)
        ok = row.get("outcome") == "read" and row.get("same_as_gather") is not False
        rec.case(house.id, "passed" if ok else "failed", detail=row.get("outcome"))
    scored = [r for r in rows if r.get("outcome") == "read"]
    config = product_config()
    doc = {
        "settings": {
            "gather": {k: getattr(config, k) for k in config.__dataclass_fields__},
            "drafts": settings,
        },
        "buildings": rows,
        "summary": summary(scored, "errors"),
        "summary_parapet": summary([r for r in scored if r["parapet"]], "errors"),
        "m0_summary": summary(scored, "m0"),
    }
    (args.out / "measure_commercial.json").write_text(
        json.dumps(doc, indent=1, default=str) + "\n", encoding="utf-8"
    )
    (args.out / "measure_commercial.md").write_text(markdown(doc), encoding="utf-8")
    print(f"{len(scored)} of {len(rows)} scored: {args.out / 'measure_commercial.md'}")
    rec.finish({"buildings": len(rows), "scored": len(scored)})
    return 0


def run_pictures(args: argparse.Namespace) -> int:
    out = args.out / "pictures"
    out.mkdir(parents=True, exist_ok=True)
    doc = json.loads((args.out / "measure_commercial.json").read_text(encoding="utf-8"))
    for row in doc["buildings"]:
        folder = args.geo / row["id"]
        gather = load_gather(folder)
        if gather is None or not (folder / "points.npz").is_file():
            continue
        picture(measure_points.load_points(folder), row, gather).save(out / f"{row['id']}.png")
        print(out / f"{row['id']}.png")
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    data = Path(os.environ.get("BASIS_EVAL_DATA_DIR", str(Path.home() / "basis-eval-data")))
    parser = argparse.ArgumentParser(prog="python -m evals.measure_commercial", description=__doc__)
    parser.add_argument("stage", choices=("gather", "points", "score", "pictures"))
    parser.add_argument(
        "--geo", type=Path, default=data / "measure_truth" / "geo_commercial", help="kept reads"
    )
    parser.add_argument("--truth", type=Path, default=FIXTURES)
    parser.add_argument("--out", type=Path, default=None, help="score and pictures: the run")
    parser.add_argument("--only", default="", help="comma-separated building ids")
    parser.add_argument("--refresh", action="store_true", help="gather: ask again")
    parser.add_argument(
        "--point", action="append", default=[], help="gather, points: id:lat,lon instead"
    )
    parser.add_argument("--interval-s", type=float, default=1.0)
    args = parser.parse_args(argv)
    if args.stage in ("score", "pictures") and args.out is None:
        parser.error("score and pictures need --out")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "gather":
        return asyncio.run(run_gather(args))
    if args.stage == "points":
        return asyncio.run(run_points(args))
    if args.stage == "score":
        return run_score(args)
    return run_pictures(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
