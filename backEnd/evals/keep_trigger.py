"""``python -m evals.keep_trigger``: which area the keep-to-footprint step compares with the
footprint on record, under the grid and the squared roof outline (EVAL_REPORT 201). A
measurement; nothing here is in the product.

**The question.** Section 200 saw one coverage house (h001) whose drafted roof is 18 % smaller
under the squared roof outline than under the grid one, the only such house of 165, and left
the reason open. The roof's area is read from the building's cells and planes, not from the
outline (:func:`basis.geo.shell.derive`), so the outline cannot change it by itself. What can
is section 154's step (:func:`basis.geo.shell.derive_kept`, ``GEO_SHELL_KEEP=larger``): where
the first read's *outline* holds more than 1.5 times the footprint on record's area, the roof
is read again with its points kept to the footprint and 2 m round it. That line was measured
on the grid outline. The squared outline (section 172, the default since section 194) draws
the same cells with other corners, so its area differs from the cells' by more, and a house
near the line can be kept under one outline and not under the other.

**The triggers** (:data:`TRIGGERS`): the area compared with 1.5 times the footprint.

* ``outline`` (today): the drawn outline's (:func:`basis.geo.shell.derive_kept`).
* ``grid ring``: the cells' own outline's, whatever outline is drawn: the area section 154
  measured the line on. Under the grid outline it is today's.
* ``cells``: the cells' area (``roof_plan_m2``), which no outline moves.

**The sets.** ``coverage``: the coverage run's stored houses, each under both outlines and
every trigger (what fires, what the roof and the outline come to, the readers' verdict on the
first read where one exists). ``fairfax``: a county's houses with the county's own roof
outline. ``habs``: the measured houses with their drawings. The last two are the held-out
part: ``sets`` refuses them until ``freeze`` has written :data:`RULE` and the commit.

Stages: ``house`` (one house in full: both reads under both outlines, the points the keep
step leaves out, the product's checks on each draft, a picture), ``population``, ``freeze``,
``sets``, ``report``, ``compare``. Stored points only: no network, no paid call. The houses
are private homes: every file this writes goes under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.keep_trigger house --house h001 --out OUT
    uv run python -m evals.keep_trigger population --out OUT
    uv run python -m evals.keep_trigger freeze
    uv run python -m evals.keep_trigger sets --out OUT
    uv run python -m evals.keep_trigger report --population P --sets S --house H --out OUT
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import numpy as np

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.geo import datum, lidar, shell
from basis.geo.geometry import to_mercator
from evals import draft_shape_check as dsc
from evals import footprint_keep as fk
from evals import lidar_coverage as lc
from evals import measure_points, record
from evals import measure_truth as mt
from evals import outline_shape as osh
from evals import site_truth as st

COMPONENT: Final = "keep_trigger"
VERSION: Final = "v1"
DATA: Final = dsc.DATA
ROOT: Final = DATA / "verification" / COMPONENT / VERSION
#: Section 154's run: the footprints on record of the county and the measured houses.
KEEP_RUN: Final = DATA / "lidar_coverage" / "keep_2026-12-15" / "run1"
OUTLINES: Final[tuple[lidar.OutlineMethod, ...]] = ("grid", "squared")
TODAY_OUTLINE: Final = "squared"

OUTLINE: Final = "outline"
GRID: Final = "grid ring"
CELLS: Final = "cells"
TRIGGERS: Final = (OUTLINE, GRID, CELLS)
TODAY: Final = OUTLINE
#: The report stage's own tables, beside the run record's ``report.md``.
TABLES: Final = "keep_trigger.md"
#: ``GEO_SHELL_KEEP_BY``'s values and the trigger each is (the cells trigger has no setting).
SETTING: Final[dict[shell.KeepBy, str]] = {"outline": OUTLINE, "grid": GRID}
HELD_OUT: Final = ("fairfax", "habs")
#: A coverage house counts as differing between the outlines past this (section 200's 1 %).
DIFFERS: Final = 0.01
#: The trigger ratios listed as near the line (the footprint's own area is 13 % off at the mean).
NEAR_LINE: Final = (1.3, 1.7)

# The frozen rule (:func:`adopt`). ``freeze`` writes it and the commit before ``sets`` reads
# the county's and the measured houses; ``sets`` refuses them when the hash differs.
RULE: Final[dict[str, Any]] = {
    "question": (
        "under the squared outline with every other shell setting as shipped, is a trigger "
        "other than today's (the drawn outline's area) the better one for the keep step"
    ),
    "seen_before_freeze": (
        "the coverage houses under both outlines: which fire under each trigger, every "
        "ratio near the line, the readings of the four houses a trigger decides differently "
        "(h001, h013 and h047 'fits', h162 'unclear'), h001 and h047 in full and the stored "
        "overhead picture of h001; so the readings and steady lines were known for both "
        "candidates when the rule was frozen, and the county and the drawings decide"
    ),
    "held_out": list(HELD_OUT),
    # A candidate is adopted only if every line holds.
    "county": {
        "what": (
            "over the county houses whose final read differs from today's: the candidate's "
            "outline is nearer the county's by area on at least as many as it is farther"
        ),
        # Over all county houses the mean absolute area error may be this much above today's.
        "mean_area_slack_points": 0.5,
        # No county house's area error may get worse by more than this.
        "worst_house_points": 10.0,
    },
    "drawings": {
        "what": "the measured houses' mean absolute perimeter error is not above today's by more",
        "perimeter_slack_points": 0.5,
    },
    "readings": {
        "what": (
            "on coverage houses where the candidate and today decide differently and the "
            "first read was read from a picture: 'fits' means not keeping is right, 'wrong' "
            "means keeping is right; the candidate is right on more than today and wrong on "
            "no more"
        ),
    },
    "steady": {
        "what": (
            "fewer coverage houses decided differently under the grid and the squared "
            "outline than under today's trigger"
        ),
    },
    "pick": (
        "of the candidates that pass, the one whose decisions under the squared outline "
        "differ on the fewest coverage houses from section 154's rule as measured (the grid "
        "outline's area under the grid outline); a tie goes to the earlier of TRIGGERS"
    ),
}


def rule_hash() -> str:
    return hashlib.sha256(json.dumps(RULE, sort_keys=True).encode()).hexdigest()


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ the triggers


def outline_area(s: shell.Shell) -> float | None:
    """The area :func:`basis.geo.shell.derive_kept` compares: the drawn outline's, or the
    cells' where no outline was drawn."""
    if len(s.roof_outline_m) >= 3:
        return float(shell.ring_area(s.roof_outline_m))
    return s.roof_plan_m2


def trigger_areas(first: shell.Shell, grid_first: shell.Shell) -> dict[str, float | None]:
    """Each trigger's area for a first read; ``grid_first`` is the same points read under the
    grid outline (the same cells: only the outline drawn differs)."""
    return {OUTLINE: outline_area(first), GRID: outline_area(grid_first), CELLS: first.roof_plan_m2}


def fires(area: float | None, footprint_m2: float | None, over: float = shell.KEEP_OVER) -> bool:
    """Whether the keep step reads again: the area is over ``over`` times the footprint's."""
    return area is not None and footprint_m2 is not None and area > over * footprint_m2


def describe(s: shell.Shell) -> dict[str, Any]:
    """:func:`evals.footprint_keep.describe`, and how the outline was drawn."""
    return {**fk.describe(s), "corners": len(s.roof_outline_m), "outline_method": s.outline_method}


# ------------------------------------------------------------------ one house


def read_outline(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
    outline: lidar.OutlineMethod,
    grid_first: shell.Shell | None = None,
) -> tuple[dict[str, Any], shell.Shell]:
    """One house under one outline: the first read, the read kept to the footprint (where one
    can be made), each trigger's area and decision and the read it ends on, and whether the
    harness's choice under today's trigger is the product's own. Also returns the first read
    (the grid one is the other outline's ``grid_first``). ``box`` in Mercator."""
    how = {"shift_m": shift, **dsc.product_how(settings, outline)}
    first = shell.derive(points, pin[0], pin[1], box, **how)
    on_record = shell._footprint_ring(structure)
    kept: shell.Shell | None = None
    if on_record is not None:
        again = shell.derive(
            points,
            pin[0],
            pin[1],
            box,
            **how,
            keep_to=on_record[0],
            keep_margin_m=shell.KEEP_MARGIN_M,
            keep_align=shell.KEEP_ALIGN,
        )
        if again.roof_plan_m2 is not None and again.kept_to_footprint:
            kept = again
    footprint_m2 = None if on_record is None else on_record[1]
    areas = trigger_areas(first, first if grid_first is None else grid_first)
    rows = {"first": describe(first), "kept": None if kept is None else describe(kept)}
    decided: dict[str, Any] = {}
    for trigger in TRIGGERS:
        fired = fires(areas[trigger], footprint_m2) and kept is not None
        decided[trigger] = {
            "area_m2": areas[trigger],
            "ratio": _ratio(areas[trigger], footprint_m2),
            "fires": fired,
            "final": "kept" if fired else "first",
        }
    same: dict[str, bool] = {}
    fired_by: dict[str, bool] = {}
    for by, trigger in SETTING.items():
        product = shell.derive_kept(
            points, pin[0], pin[1], box, structure, when=settings.geo_shell_keep, by=by, **how
        )
        fired_by[trigger] = product.note is not None
        same[trigger] = (
            describe(product.shell) == _plain(rows[decided[trigger]["final"]])
            and fired_by[trigger] is decided[trigger]["fires"]
            # The note says which area it compared, and only when it is not the outline's.
            and (product.note or {}).get("by")
            == (None if by == "outline" or not fired_by[trigger] else by)
        )
    out = {
        "footprint_m2": footprint_m2,
        "reads": rows,
        "triggers": decided,
        "product_fired": fired_by[TODAY],
        "same_as_product": same[TODAY],
        "same_as_setting": same[GRID],
    }
    return out, first


def _as_product(house: Mapping[str, Any]) -> bool:
    return all(house[o]["same_as_product"] and house[o]["same_as_setting"] for o in OUTLINES)


def _plain(row: Mapping[str, Any] | None) -> dict[str, Any]:
    return {} if row is None else {k: v for k, v in row.items() if k != "seconds"}


def read_house(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
) -> dict[str, Any]:
    """One house under both outlines, from the same points."""
    grid, grid_first = read_outline(points, pin, box, shift, structure, settings, "grid")
    squared, _ = read_outline(points, pin, box, shift, structure, settings, "squared", grid_first)
    return {"grid": grid, "squared": squared}


def final(house: Mapping[str, Any], outline: str, trigger: str = TODAY) -> dict[str, Any]:
    """The read a house ends on under ``outline`` and ``trigger``."""
    got = house[outline]
    return dict(got["reads"][got["triggers"][trigger]["final"]])


def drafted(row: Mapping[str, Any]) -> bool:
    """A read all three outside rows can be drafted from (as section 200 counted)."""
    return (
        row.get("code") is None
        and row.get("roof_area_m2") is not None
        and row.get("eave_main_m") is not None
        and row.get("perimeter_m") is not None
    )


# ------------------------------------------------------------------ the population


def _quantiles(values: Sequence[float]) -> dict[str, float | None]:
    v = sorted(values)
    if not v:
        return {k: None for k in ("min", "p10", "p25", "median", "p75", "p90", "max")}

    def at(q: float) -> float:
        return v[min(len(v) - 1, int(round(q * (len(v) - 1))))]

    return {
        "min": v[0],
        "p10": at(0.10),
        "p25": at(0.25),
        "median": statistics.median(v),
        "p75": at(0.75),
        "p90": at(0.90),
        "max": v[-1],
    }


def _ratio(a: float | None, b: float | None) -> float | None:
    return None if a is None or not b else float(a) / float(b)


def roof_row_m2(row: Mapping[str, Any]) -> float | None:
    """The roof row the product drafts from a read (:mod:`basis.domain.measure_drafts`): the
    outline's plan area times the planes' slope factor (the cells' roof area over their plan
    area). So the row moves with the outline drawn, where the shell's own ``roof_area_m2``
    (the cells alone) does not."""
    area, plan = row.get("roof_area_m2"), row.get("roof_plan_m2")
    ring = row.get("ring_m2") or plan
    if area is None or not plan or ring is None:
        return None
    return float(ring) * float(area) / float(plan)


def house_row(name: str, house: Mapping[str, Any]) -> dict[str, Any]:
    """One coverage house's two final reads under today's trigger, side by side: the cells'
    roof area (``cells_roof``, what section 200 compared), the outline's area and the roof
    row as drafted."""
    g, s = final(house, "grid"), final(house, "squared")
    foot = house["squared"]["footprint_m2"]
    return {
        "house": name,
        "footprint_m2": foot,
        "cells_roof_m2": {"grid": g.get("roof_area_m2"), "squared": s.get("roof_area_m2")},
        "cells_roof_ratio": _ratio(s.get("roof_area_m2"), g.get("roof_area_m2")),
        "outline_m2": {"grid": g.get("ring_m2"), "squared": s.get("ring_m2")},
        "outline_ratio": _ratio(s.get("ring_m2"), g.get("ring_m2")),
        "roof_row_m2": {"grid": roof_row_m2(g), "squared": roof_row_m2(s)},
        "roof_row_ratio": _ratio(roof_row_m2(s), roof_row_m2(g)),
        "outline_over_footprint": {
            "grid": _ratio(g.get("ring_m2"), foot),
            "squared": _ratio(s.get("ring_m2"), foot),
        },
        "kept": {o: house[o]["triggers"][TODAY]["fires"] for o in OUTLINES},
    }


def decisions(houses: Mapping[str, Mapping[str, Any]], outline: str, trigger: str) -> set[str]:
    return {h for h, r in houses.items() if r[outline]["triggers"][trigger]["fires"]}


def population_summary(
    houses: Mapping[str, Mapping[str, Any]], readings: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """What the two outlines come to on every stored house: how the roof row and the outline
    differ, where the keep step fires under each trigger, and where triggers disagree."""
    readings = readings or {}
    both = {h: r for h, r in houses.items() if all(drafted(final(r, o)) for o in OUTLINES)}
    rows = [house_row(h, r) for h, r in sorted(both.items())]
    cells = [r["cells_roof_ratio"] for r in rows if r["cells_roof_ratio"] is not None]
    drafted_row = [r["roof_row_ratio"] for r in rows if r["roof_row_ratio"] is not None]
    ring = [(r["house"], r["outline_ratio"]) for r in rows if r["outline_ratio"] is not None]
    by_ring = sorted(ring, key=lambda kv: kv[1])
    by_name = {r["house"]: r for r in rows}
    first_ring = {
        o: [
            _ratio(
                r[o]["reads"]["first"].get("ring_m2"), r[o]["reads"]["first"].get("roof_plan_m2")
            )
            for r in houses.values()
            if r[o]["reads"]["first"].get("ring_m2")
            and (o == "grid" or r[o]["reads"]["first"]["outline_method"] == "squared")
        ]
        for o in OUTLINES
    }
    fired = {t: {o: sorted(decisions(houses, o, t)) for o in OUTLINES} for t in TRIGGERS}
    measured = decisions(houses, "grid", GRID)  # section 154's rule as it was measured
    across = {t: sorted(set(fired[t]["grid"]) ^ set(fired[t]["squared"])) for t in TRIGGERS}
    from_today = {
        t: sorted(set(fired[t][TODAY_OUTLINE]) ^ set(fired[TODAY][TODAY_OUTLINE])) for t in TRIGGERS
    }
    from_measured = {t: sorted(set(fired[t][TODAY_OUTLINE]) ^ measured) for t in TRIGGERS}
    near = []
    for h, r in sorted(houses.items()):
        ratios = {f"{t} / {o}": r[o]["triggers"][t]["ratio"] for o in OUTLINES for t in TRIGGERS}
        seen = [v for v in ratios.values() if v is not None]
        if seen and any(NEAR_LINE[0] <= v <= NEAR_LINE[1] for v in seen):
            near.append({"house": h, "ratios": ratios, "reading": readings.get(h)})
    return {
        "houses": len(houses),
        "drafted_both": len(both),
        "squared_drawn": sum(
            r["squared"]["reads"]["first"]["outline_method"] == "squared" for r in houses.values()
        ),
        "same_as_product": all(r[o]["same_as_product"] for r in houses.values() for o in OUTLINES),
        "same_as_setting": all(r[o]["same_as_setting"] for r in houses.values() for o in OUTLINES),
        "cells_roof_ratio": _quantiles(cells),
        "cells_roof_differs": {
            "over_1_pct": sorted(
                h for h, r in by_name.items() if _far(r["cells_roof_ratio"], DIFFERS)
            ),
            "over_0.1_pct": sorted(
                h for h, r in by_name.items() if _far(r["cells_roof_ratio"], 0.001)
            ),
            "identical": sum(1 for v in cells if v == 1.0),
        },
        "roof_row_ratio": _quantiles(drafted_row),
        "roof_row_within": {
            "1_pct": sum(1 for v in drafted_row if abs(v - 1.0) <= 0.01),
            "5_pct": sum(1 for v in drafted_row if abs(v - 1.0) <= 0.05),
            "10_pct": sum(1 for v in drafted_row if abs(v - 1.0) <= 0.10),
            "of": len(drafted_row),
        },
        "outline_ratio": _quantiles([v for _, v in ring]),
        "outline_within_5_pct": sum(1 for _, v in ring if abs(v - 1.0) <= 0.05),
        "largest_shrinks": [by_name[h] for h, _ in by_ring[:5]],
        "largest_growths": [by_name[h] for h, _ in reversed(by_ring[-5:])],
        "first_outline_over_cells": {
            o: _quantiles([v for v in first_ring[o] if v]) for o in OUTLINES
        },
        "fires": {t: {o: len(fired[t][o]) for o in OUTLINES} for t in TRIGGERS},
        "fired_houses": fired,
        "differs_between_outlines": across,
        "differs_from_today": from_today,
        "differs_from_measured_rule": from_measured,
        "near_line": near,
        "readings": {
            h: readings.get(h)
            for h in sorted({x for v in (*across.values(), *from_today.values()) for x in v})
        },
    }


def _far(value: float | None, by: float) -> bool:
    return value is not None and abs(value - 1.0) > by


# ------------------------------------------------------------------ the held-out sets


def set_houses(which: str, args: argparse.Namespace) -> list[osh.House]:
    if which == "fairfax":
        return list(osh.fairfax_houses(args.fairfax, args.fairfax_truth))
    if which == "habs":
        return list(osh.habs_houses(args.habs, args.habs_truth))
    raise ValueError(f"unknown set {which!r}")


def score_set_house(which: str, h: osh.House, house: Mapping[str, Any]) -> dict[str, Any]:
    """Every trigger's final read of a truth house under each outline, against its truth:
    the county's outline (``fairfax``) or the drawings (``habs``)."""
    out: dict[str, Any] = {}
    for outline in OUTLINES:
        per = {}
        for trigger in TRIGGERS:
            row = final(house, outline, trigger)
            if which == "fairfax":
                truth = [(float(x), float(y)) for x, y in h.reference]
                scored: Any = fk.against_truth(row, truth)
            else:
                scored = fk.against_drawings(row, h.truths)
            per[trigger] = {"fires": house[outline]["triggers"][trigger]["fires"], "scored": scored}
        out[outline] = per
    return out


def _mean_abs(values: Sequence[float | None]) -> float | None:
    v = [abs(x) for x in values if x is not None]
    return None if not v else sum(v) / len(v)


def set_table(
    which: str, scores: Mapping[str, Mapping[str, Any]], outline: str
) -> list[dict[str, Any]]:
    """Each trigger over a truth set under ``outline``: how many it keeps, the mean absolute
    errors, and against today's trigger house by house."""
    key = "area_pct" if which == "fairfax" else "perimeter_m"
    keys = (
        ("area_pct", "perimeter_pct")
        if which == "fairfax"
        else (
            "perimeter_m",
            "wall_face_m2",
            "roof_plan_drawn_m2",
            "gutter_m",
            "eave_main_m",
        )
    )
    table = []
    for trigger in TRIGGERS:
        got = {h: s[outline][trigger] for h, s in scores.items()}
        base = {h: s[outline][TODAY] for h, s in scores.items()}
        differ = sorted(h for h in got if got[h]["fires"] != base[h]["fires"])
        nearer = farther = 0
        worst = 0.0
        moved = {}
        for h in differ:
            a = (got[h]["scored"] or {}).get(key)
            b = (base[h]["scored"] or {}).get(key)
            if a is None or b is None:
                continue
            moved[h] = {"today": b, "candidate": a}
            nearer += abs(a) < abs(b)
            farther += abs(a) > abs(b)
            worst = max(worst, abs(a) - abs(b))
        table.append(
            {
                "trigger": trigger,
                "houses": len(got),
                "kept": sum(1 for v in got.values() if v["fires"]),
                "mean_abs": {
                    k: _mean_abs([(v["scored"] or {}).get(k) for v in got.values()]) for k in keys
                },
                "iou": None
                if which != "fairfax"
                else _mean([(v["scored"] or {}).get("iou") for v in got.values()]),
                "differs_from_today": differ,
                "nearer": nearer,
                "farther": farther,
                "worst_house_points": worst,
                "moved": moved,
            }
        )
    return table


def _mean(values: Sequence[float | None]) -> float | None:
    v = [x for x in values if x is not None]
    return None if not v else sum(v) / len(v)


# ------------------------------------------------------------------ the frozen rule


def adopt(
    trigger: str,
    population: Mapping[str, Any],
    county: Sequence[Mapping[str, Any]],
    drawings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """:data:`RULE` on one candidate trigger: every line with its numbers and whether it holds
    (``county`` and ``drawings`` are :func:`set_table` under :data:`TODAY_OUTLINE`)."""
    c = {r["trigger"]: r for r in county}
    d = {r["trigger"]: r for r in drawings}
    area, base_area = c[trigger]["mean_abs"]["area_pct"], c[TODAY]["mean_abs"]["area_pct"]
    per, base_per = d[trigger]["mean_abs"]["perimeter_m"], d[TODAY]["mean_abs"]["perimeter_m"]
    rule_c, rule_d = RULE["county"], RULE["drawings"]
    county_ok = (
        c[trigger]["nearer"] >= c[trigger]["farther"]
        and area is not None
        and base_area is not None
        and area <= base_area + rule_c["mean_area_slack_points"]
        and c[trigger]["worst_house_points"] <= rule_c["worst_house_points"]
    )
    drawings_ok = (
        per is not None
        and base_per is not None
        and per <= base_per + rule_d["perimeter_slack_points"]
    )
    fired = population["fired_houses"]
    mine, today = set(fired[trigger][TODAY_OUTLINE]), set(fired[TODAY][TODAY_OUTLINE])
    right = {"candidate": 0, "today": 0}
    judged = {}
    for h in sorted(mine ^ today):
        reading = (population.get("readings") or {}).get(h)
        if reading not in ("fits", "wrong"):
            judged[h] = {"reading": reading, "right": None}
            continue
        keep_is_right = reading == "wrong"
        who = "candidate" if (h in mine) is keep_is_right else "today"
        right[who] += 1
        judged[h] = {"reading": reading, "right": who}
    readings_ok = right["candidate"] > right["today"]
    across = population["differs_between_outlines"]
    steady_ok = len(across[trigger]) < len(across[TODAY])
    lines = {
        "county": {
            "holds": county_ok,
            "differs": c[trigger]["differs_from_today"],
            "nearer": c[trigger]["nearer"],
            "farther": c[trigger]["farther"],
            "mean_abs_area_pct": [base_area, area],
            "worst_house_points": c[trigger]["worst_house_points"],
            "no_house_differs": not c[trigger]["differs_from_today"],
        },
        "drawings": {
            "holds": drawings_ok,
            "differs": d[trigger]["differs_from_today"],
            "mean_abs_perimeter_pct": [base_per, per],
            "no_house_differs": not d[trigger]["differs_from_today"],
        },
        "readings": {"holds": readings_ok, "right": right, "houses": judged},
        "steady": {
            "holds": steady_ok,
            "differs_between_outlines": [len(across[TODAY]), len(across[trigger])],
        },
    }
    return {
        "trigger": trigger,
        "passes": all(v["holds"] for v in lines.values()),
        "from_measured_rule": len(population["differs_from_measured_rule"][trigger]),
        "lines": lines,
    }


def pick(verdicts: Sequence[Mapping[str, Any]]) -> str | None:
    """:data:`RULE`'s pick among the candidates that pass (``None``: none does)."""
    passing = [v for v in verdicts if v["passes"]]
    if not passing:
        return None
    order = {t: k for k, t in enumerate(TRIGGERS)}
    best = min(passing, key=lambda v: (v["from_measured_rule"], order[v["trigger"]]))
    return str(best["trigger"])


# ------------------------------------------------------------------ one house in full


def lost_points(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
    outline: lidar.OutlineMethod = TODAY_OUTLINE,
) -> dict[str, Any] | None:
    """What the keep step leaves out of a house's roof under ``outline``: the roof points of
    the first read that the kept read drops, their heights above the first read's ground, and
    the arrays a picture draws. ``None`` where no kept read can be made."""
    how = {"shift_m": shift, **dsc.product_how(settings, outline)}
    seen_first, seen_kept = shell.Seen(), shell.Seen()
    first = shell.derive(points, pin[0], pin[1], box, seen=seen_first, **how)
    kept = shell.derive_kept(
        points, pin[0], pin[1], box, structure, when="always", seen=seen_kept, **how
    )
    if kept.note is None or seen_first.building is None or seen_kept.building is None:
        return None
    if first.ground_elevation_m is None or seen_first.z is None:
        return None
    lost = seen_first.building & ~seen_kept.building
    above = seen_first.z - first.ground_elevation_m
    heights = above[lost]
    stays = above[seen_kept.building]
    return {
        "first": first,
        "kept": kept.shell,
        "seen": seen_first,
        "lost": lost,
        "summary": {
            "points_first": int(seen_first.building.sum()),
            "points_lost": int(lost.sum()),
            "lost_height_m": _spread(heights),
            "kept_height_m": _spread(stays),
            "cells_lost_m2": None
            if first.roof_plan_m2 is None or kept.shell.roof_plan_m2 is None
            else first.roof_plan_m2 - kept.shell.roof_plan_m2,
            "eave_main_m": [first.eave_main_m, kept.shell.eave_main_m],
            "planes_first": [
                {"slope_deg": round(p.slope_deg, 1), "plan_m2": round(p.plan_m2, 1)}
                for p in first.planes
            ],
            "planes_kept": [
                {"slope_deg": round(p.slope_deg, 1), "plan_m2": round(p.plan_m2, 1)}
                for p in kept.shell.planes
            ],
        },
    }


def _spread(values: Any) -> dict[str, float] | None:
    v = np.asarray(values, dtype=np.float64)
    if v.size == 0:
        return None
    return {
        "p10": float(np.percentile(v, 10)),
        "median": float(np.median(v)),
        "p90": float(np.percentile(v, 90)),
    }


def checks(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box_lonlat: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
    outline: lidar.OutlineMethod,
    keep: str,
    by: shell.KeepBy = "outline",
) -> dict[str, Any]:
    """What the product's own checks say of the draft from one read (``keep``: the
    ``GEO_SHELL_KEEP`` value it is read under, ``by`` the ``GEO_SHELL_KEEP_BY`` one): the
    size check, the shape flag, the flags on each drafted row and what a row says of the keep
    step."""
    use = settings.model_copy(update={"geo_shell_keep": keep, "geo_shell_keep_by": by})
    rec = dsc.derive_record(points, pin, box_lonlat, shift, structure, outline, use)
    size = md.size_verdict(rec, structure)
    measures = md.shape_measures(rec, structure)
    drafts, skipped = dsc.drafts_of(rec, structure, shape_check=settings.measure_drafts_shape_check)
    return {
        "kept_to_footprint": rec.get("kept_to_footprint"),
        "size_ratio": None if size is None else float(size.ratio),
        "size_agrees": None if size is None else size.agrees,
        "shape_measures": dsc.measures_dict(measures),
        "rows": {
            label: {
                "quantity": float(d.quantity),
                "flags": sorted(d.flags),
                "says_kept": "kept_to_footprint" in d.inputs,
            }
            for label, d in sorted(drafts.items())
        },
        "skipped": dict(sorted(skipped.items())),
        "shape_flagged": sorted(k for k, d in drafts.items() if md.SHAPE_FLAG in d.flags),
    }


def picture(house: dsc.House, got: Mapping[str, Any], grid: shell.Shell, out: Path) -> Path:
    """The house's stored points moved by the gather's datum shift (as the outlines were),
    the footprint on record (yellow), the grid outline (cyan), the squared outline before the
    keep step (magenta) and after it (white), and in red the roof points the keep step leaves
    out. North up."""
    from PIL import Image, ImageDraw

    first, kept, seen, lost = got["first"], got["kept"], got["seen"], got["lost"]
    lon, lat = house.pin
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)

    def loc(ring: Any) -> list[tuple[float, float]]:
        res = []
        for p in ring or []:
            x, y = to_mercator(float(p[0]), float(p[1]))
            res.append(((x - cx) * k, (y - cy) * k))
        return res

    foot = loc((house.structure or {}).get("outline"))
    rings = [foot, list(grid.roof_outline_m), list(first.roof_outline_m), list(kept.roof_outline_m)]
    flat = np.asarray([p for r in rings for p in r])
    pad = 9.0
    x0, x1 = float(flat[:, 0].min() - pad), float(flat[:, 0].max() + pad)
    y0, y1 = float(flat[:, 1].min() - pad), float(flat[:, 1].max() + pad)
    scale = 1000.0 / max(x1 - x0, y1 - y0)
    width, height = int((x1 - x0) * scale) + 1, int((y1 - y0) * scale) + 1
    img = Image.new("RGB", (width, height + 110), (0, 0, 0))
    pen = ImageDraw.Draw(img)

    def at(x: float, y: float) -> tuple[float, float]:
        return ((x - x0) * scale, (y1 - y) * scale)

    east, north, z = seen.east, seen.north, seen.z
    ground = float(first.ground_elevation_m)
    inside = (east > x0) & (east < x1) & (north > y0) & (north < y1)
    for i in np.nonzero(inside)[0]:
        above = float(z[i] - ground)
        if seen.cls[i] == lidar.GROUND:
            colour = (70, 70, 70)
        elif above > 1.5:
            v = min(max(above / 10.0, 0.0), 1.0)
            colour = (int(60 + 195 * v), int(200 - 60 * v), int(90 - 60 * v))
        else:
            continue
        x, y = at(float(east[i]), float(north[i]))
        pen.ellipse([x - 2, y - 2, x + 2, y + 2], fill=colour)
    for i in np.nonzero(lost)[0]:
        x, y = at(float(east[i]), float(north[i]))
        pen.ellipse([x - 3, y - 3, x + 3, y + 3], fill=(255, 40, 40))

    def line(ring: Sequence[tuple[float, float]], colour: str, w: int) -> None:
        if len(ring) >= 3:
            pen.line([at(x, y) for x, y in [*ring, ring[0]]], fill=colour, width=w)

    line(foot, "yellow", 4)
    line(rings[1], "cyan", 3)
    line(rings[2], "magenta", 3)
    line(rings[3], "white", 3)
    ox, oy = at(0.0, 0.0)
    pen.line([(ox - 9, oy), (ox + 9, oy)], fill="red", width=3)
    pen.line([(ox, oy - 9), (ox, oy + 9)], fill="red", width=3)
    pen.line([(12, height - 14), (12 + 10 * scale, height - 14)], fill="white", width=4)
    s = got["summary"]
    foot_m2 = (house.structure or {}).get("area_m2")
    text = [
        f"{house.name}: lidar points by height (grey: ground); bar 10 m; red cross: the pin; "
        "north up",
        f"yellow: footprint on record, {foot_m2:.1f} m2. cyan: grid outline, "
        f"{shell.ring_area(grid.roof_outline_m):.1f} m2. magenta: squared outline, "
        f"{shell.ring_area(first.roof_outline_m):.1f} m2",
        f"white: squared outline after the keep step, {shell.ring_area(kept.roof_outline_m):.1f} "
        f"m2. red: the {s['points_lost']} roof points the keep step leaves out",
        f"those points stand {s['lost_height_m']['median']:.2f} m above the ground at the "
        f"median; the roof points kept, {s['kept_height_m']['median']:.2f} m",
    ]
    for j, words in enumerate(text):
        pen.text((12, height + 8 + 24 * j), words, fill="white")
    path = out / "pictures" / f"{house.name}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path


# ------------------------------------------------------------------ the stages


def coverage_house(h: dsc.House, settings: Settings) -> dict[str, Any] | None:
    """A coverage-run house from the points its gather read."""
    box = h.lidar.get("box_lonlat")
    if h.points is None or not box:
        return None
    return read_house(
        measure_points.load_points(h.points),
        h.pin,
        lc.mercator_box(box),
        h.shift,
        h.structure,
        settings,
    )


def run_house(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    h = dsc.load_houses()[args.house]
    box_lonlat = h.lidar.get("box_lonlat")
    if h.points is None or not box_lonlat:
        print(f"{args.house}: no stored points")
        return 2
    points = measure_points.load_points(h.points)
    box = lc.mercator_box(box_lonlat)
    house = read_house(points, h.pin, box, h.shift, h.structure, settings)
    doc: dict[str, Any] = {"house": args.house, "read": house, "row": house_row(args.house, house)}
    got = lost_points(points, h.pin, box, h.shift, h.structure, settings)
    if got is not None:
        doc["lost"] = got["summary"]
        grid = shell.derive(
            points, h.pin[0], h.pin[1], box, shift_m=h.shift, **dsc.product_how(settings, "grid")
        )
        doc["picture"] = str(picture(h, got, grid, args.out))
    doc["checks"] = {
        f"{outline}, keep {keep}": checks(
            points, h.pin, box_lonlat, h.shift, h.structure, settings, outline, keep
        )
        for outline in OUTLINES
        for keep in ("larger", "off")
    }
    for outline in OUTLINES:
        doc["checks"][f"{outline}, keep larger by grid"] = checks(
            points, h.pin, box_lonlat, h.shift, h.structure, settings, outline, "larger", "grid"
        )
    doc["reading_159"] = dsc.readings_159().get(args.house)
    _write(args.out / "house.json", doc)
    for outline in OUTLINES:
        rec.case(f"{args.house} {outline}", "passed", detail=house[outline]["triggers"])
    print(f"{args.house}: {args.out / 'house.json'}")
    rec.finish({"house": args.house, "picture": doc.get("picture")})
    return 0


def run_population(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    houses: dict[str, dict[str, Any]] = {}
    for name, h in sorted(dsc.load_houses().items()):
        if args.limit is not None and len(houses) >= args.limit:
            break
        got = coverage_house(h, settings)
        if got is None:
            continue
        houses[name] = got
        rec.case(
            name,
            "passed" if _as_product(got) else "failed",
            detail={o: got[o]["triggers"][TODAY]["fires"] for o in OUTLINES},
        )
    summary = population_summary(houses, dsc.readings_159())
    _write(args.out / "population.json", {"summary": summary, "houses": houses})
    print(
        f"{summary['drafted_both']} of {summary['houses']} drafted under both outlines; "
        f"same as the product: {summary['same_as_product']}; as the product with "
        f"GEO_SHELL_KEEP_BY=grid: {summary['same_as_setting']}"
    )
    rec.finish({"houses": summary["houses"], "drafted_both": summary["drafted_both"]})
    return 0 if summary["same_as_product"] and summary["same_as_setting"] else 1


def run_freeze(args: argparse.Namespace) -> int:
    path = args.root / "frozen.json"
    if path.is_file():
        print(f"already frozen: {path}")
        return 2
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "evals/keep_trigger.py"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if dirty:
        print("refused: commit evals/keep_trigger.py before freezing")
        return 2
    _write(path, {"rule": RULE, "rule_sha256": rule_hash(), "commit": sha})
    print(f"frozen at {sha[:8]}: {path}")
    return 0


def run_sets(args: argparse.Namespace) -> int:
    frozen = args.root / "frozen.json"
    if not frozen.is_file() or _read(frozen)["rule_sha256"] != rule_hash():
        print("refused: the county's and the measured houses are read only after `freeze`")
        return 2
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    doc: dict[str, Any] = {"rule_sha256": rule_hash(), "sets": {}}
    for which in HELD_OUT:
        structures = _read(args.keep_run / f"structures_{which}.json")
        rec.input(f"structures_{which}", args.keep_run / f"structures_{which}.json")
        houses, scores = {}, {}
        for h in set_houses(which, args):
            house = read_house(
                h.points,
                (h.lon, h.lat),
                h.box,
                datum.lidar_shift_m(h.lat, h.lon),
                structures.get(h.id),
                settings,
            )
            houses[h.id] = house
            scores[h.id] = score_set_house(which, h, house)
            rec.case(
                f"{which} {h.id}",
                "passed" if _as_product(house) else "failed",
                detail={o: house[o]["triggers"][TODAY]["fires"] for o in OUTLINES},
            )
        doc["sets"][which] = {
            "houses": houses,
            "scores": scores,
            "tables": {o: set_table(which, scores, o) for o in OUTLINES},
            "same_as_product": all(
                r[o]["same_as_product"] for r in houses.values() for o in OUTLINES
            ),
            "same_as_setting": all(
                r[o]["same_as_setting"] for r in houses.values() for o in OUTLINES
            ),
        }
        print(f"{which}: {len(houses)} houses")
    _write(args.out / "sets.json", doc)
    rec.finish({w: len(doc["sets"][w]["houses"]) for w in HELD_OUT})
    return 0


def _f(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def report_markdown(doc: Mapping[str, Any]) -> str:
    p = doc["population"]
    lines = [
        "# The keep step's trigger under the grid and the squared outline",
        "",
        f"Houses read: {p['houses']}; drafted under both outlines: {p['drafted_both']}; the "
        f"squared outline drawn on {p['squared_drawn']}. The harness's choice is the "
        f"product's on every house: {p['same_as_product']}; its grid-ring choice is the "
        f"product's with GEO_SHELL_KEEP_BY=grid on every house: {p.get('same_as_setting')}.",
        "",
        "## The roof row and the outline, squared over grid",
        "",
        "| | min | p10 | median | p90 | max |",
        "|---|---|---|---|---|---|",
    ]
    for name, key, digits in (
        ("The cells' roof area (the shell's own)", "cells_roof_ratio", 4),
        ("Outline area", "outline_ratio", 3),
        ("Roof row as drafted (outline x slope factor)", "roof_row_ratio", 3),
    ):
        q = p[key]
        lines.append(
            f"| {name} | {_f(q['min'], digits)} | {_f(q['p10'], digits)} | "
            f"{_f(q['median'], digits)} | {_f(q['p90'], digits)} | {_f(q['max'], digits)} |"
        )
    differs, within = p["cells_roof_differs"], p["roof_row_within"]
    lines += [
        "",
        "The cells' roof area differs by more than 1 %: "
        f"{', '.join(differs['over_1_pct']) or 'none'}; by more than 0.1 %: "
        f"{', '.join(differs['over_0.1_pct']) or 'none'}; identical on {differs['identical']}. "
        f"The roof row as drafted is within 1 % on {within['1_pct']} of {within['of']} houses, "
        f"within 5 % on {within['5_pct']} and within 10 % on {within['10_pct']}.",
        "",
        "| House | Outline, squared over grid | Roof row, squared over grid | Outline over "
        "footprint, grid / squared | Kept, grid / squared |",
        "|---|---|---|---|---|",
    ]
    for r in [*p["largest_shrinks"], *p["largest_growths"]]:
        o = r["outline_over_footprint"]
        lines.append(
            f"| {r['house']} | {_f(r['outline_ratio'], 3)} | {_f(r['roof_row_ratio'], 3)} | "
            f"{_f(o['grid'], 2)} / {_f(o['squared'], 2)} | "
            f"{'yes' if r['kept']['grid'] else 'no'} / {'yes' if r['kept']['squared'] else 'no'} |"
        )
    lines += [
        "",
        "## Where the keep step fires",
        "",
        "| Trigger | Fires, grid outline | Fires, squared outline | Decided differently "
        "between the outlines | Differs from today under squared | Differs from section 154's "
        "rule as measured |",
        "|---|---|---|---|---|---|",
    ]
    for t in TRIGGERS:
        lines.append(
            f"| {t} | {p['fires'][t]['grid']} | {p['fires'][t]['squared']} | "
            f"{', '.join(p['differs_between_outlines'][t]) or 'none'} | "
            f"{', '.join(p['differs_from_today'][t]) or 'none'} | "
            f"{', '.join(p['differs_from_measured_rule'][t]) or 'none'} |"
        )
    for which in HELD_OUT:
        if which not in doc.get("sets", {}):
            continue
        lines += ["", f"## {which}, under the squared outline", ""]
        for r in doc["sets"][which]:
            errors = ", ".join(f"{k} {_f(v, 2)}" for k, v in r["mean_abs"].items())
            lines.append(
                f"- {r['trigger']}: kept {r['kept']} of {r['houses']}; mean absolute error: "
                f"{errors}; differs from today on {', '.join(r['differs_from_today']) or 'none'} "
                f"(nearer {r['nearer']}, farther {r['farther']})"
            )
    if "verdicts" in doc:
        lines += ["", "## The frozen rule", ""]
        for v in doc["verdicts"]:
            held = ", ".join(
                f"{k} {'holds' if x['holds'] else 'fails'}" for k, x in v["lines"].items()
            )
            lines.append(
                f"- {v['trigger']}: {'passes' if v['passes'] else 'does not pass'} ({held})"
            )
        lines.append(f"- picked: {doc['picked'] or 'none'}")
    return "\n".join(lines) + "\n"


def run_report(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    population = _read(args.population / "population.json")["summary"]
    rec.input("population", args.population / "population.json")
    doc: dict[str, Any] = {"rule_sha256": rule_hash(), "population": population}
    if args.sets is not None:
        sets = _read(args.sets / "sets.json")
        rec.input("sets", args.sets / "sets.json")
        if sets["rule_sha256"] != rule_hash():
            print("refused: the sets were read under another rule")
            return 2
        doc["sets"] = {w: sets["sets"][w]["tables"][TODAY_OUTLINE] for w in HELD_OUT}
        doc["sets_grid"] = {w: sets["sets"][w]["tables"]["grid"] for w in HELD_OUT}
        doc["verdicts"] = [
            adopt(t, population, doc["sets"]["fairfax"], doc["sets"]["habs"])
            for t in TRIGGERS
            if t != TODAY
        ]
        doc["picked"] = pick(doc["verdicts"])
    if args.house is not None:
        doc["house"] = _read(args.house / "house.json")
        rec.input("house", args.house / "house.json")
    _write(args.out / "report.json", doc)
    # Not report.md: the run record writes its own file of that name when it finishes.
    (args.out / TABLES).write_text(report_markdown(doc), encoding="utf-8")
    for v in doc.get("verdicts", []):
        rec.case(v["trigger"], "passed", detail={"adopted": v["passes"]})
    print(f"picked: {doc.get('picked')}: {args.out / TABLES}")
    rec.finish({"picked": doc.get("picked")})
    return 0


def _steady(value: Any) -> Any:
    """A document without the seconds a read took (they differ from run to run)."""
    if isinstance(value, Mapping):
        return {k: _steady(v) for k, v in value.items() if k != "seconds"}
    if isinstance(value, list):
        return [_steady(v) for v in value]
    return value


def same_run(a: Any, b: Any) -> bool:
    return bool(_steady(a) == _steady(b))


def run_compare(args: argparse.Namespace) -> int:
    a, b = (_read(Path(p) / args.file) for p in args.runs)
    same = same_run(a, b)
    print(
        f"{args.file}: {'the same' if same else 'DIFFERENT'} in {args.runs[0]} and {args.runs[1]}"
    )
    return 0 if same else 1


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("stage", choices=("house", "population", "freeze", "sets", "report", "compare"))
    p.add_argument("runs", nargs="*", help="compare: two run folders")
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--root", type=Path, default=ROOT, help="where frozen.json is kept")
    p.add_argument("--house", default=None, help="house: a coverage house; report: its run")
    p.add_argument("--population", type=Path, default=None, help="report: a population run")
    p.add_argument("--sets", type=Path, default=None, help="report: a sets run")
    p.add_argument("--limit", type=int, default=None, help="population: the first n houses")
    p.add_argument("--file", default="population.json", help="compare: the file compared")
    p.add_argument("--keep-run", type=Path, default=KEEP_RUN, help="section 154's footprints")
    p.add_argument("--fairfax", type=Path, default=DATA / "site_truth" / "lidar")
    p.add_argument("--fairfax-truth", type=Path, default=st.FIXTURES)
    p.add_argument("--habs", type=Path, default=DATA / "measure_truth" / "geo")
    p.add_argument("--habs-truth", type=Path, default=mt.FIXTURES)
    args = p.parse_args(argv)
    if args.stage == "report" and args.house is not None:
        args.house = Path(args.house)
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "compare":
        if len(args.runs) != 2:
            print("compare takes two run folders")
            return 2
        return run_compare(args)
    if args.stage == "freeze":
        return run_freeze(args)
    if args.out is None:
        print(f"{args.stage} needs --out")
        return 2
    try:
        if args.stage == "house":
            return run_house(args)
        if args.stage == "population":
            return run_population(args)
        if args.stage == "sets":
            return run_sets(args)
        return run_report(args)
    except BaseException as exc:
        record.finish_pending(args, exit_code=None, error=exc)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
