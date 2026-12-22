"""``python -m evals.draft_shape_check``: a lidar roof draft checked for shape and place against
the building footprint on record, candidate rules side by side (EVAL_REPORT 173).

Section 159 gathered the 199 coverage houses again through the product's own gather with every
lidar fix on and opened every drafted roof: 3 to 5 of 170 read wrong, all inside the size
check's 0.5 to 2 times (section 133). This harness scores checks of the draft's *shape and
place* against the footprint on the same houses:

* **grid** (today's ``GEO_LIDAR_OUTLINE``): the shells and footprints the re-run's gathers stored
  (``houses/<h>/gather.json``), exactly as ``process_assets`` reads them. ``derive`` also re-reads
  every house whose points are stored under the same survey and area, so the offline read is
  checked against the stored one roof by roof.
* **squared** (``GEO_LIDAR_OUTLINE=squared``, section 172): the same houses' stored points read
  again through :func:`basis.geo.shell.derive_kept` with the product's settings and the
  gather's datum shift, as :meth:`basis.geo.gather.Gather._shell_read` calls it.

Every measure is the product's own (:func:`basis.domain.measure_drafts.shape_measures`), every
rule the product's (:class:`basis.domain.measure_drafts.ShapeRule`), every draft
:func:`basis.domain.measure_drafts.exterior_drafts` under the product's settings.

**Readings.** Which drafts are wrong comes from looking at pictures (section 159's readers and
author, and this section's own looks at every house the candidates disagree on), never from a
measure. A squared roof carries the grid roof's reading only while the two overlap at
:data:`SAME_ROOF` or more; otherwise it is ``changed`` until opened.

**Planted mistakes.** Each drafted roof read as fitting is made wrong on purpose in section
171's three ways (:func:`evals.combine_sources.broken`: a 3.5 m strip of a neighbour's roof, a
third of the roof left out, the outline moved onto the next lot) and scored by every rule.

Stages: ``derive`` (``--part k/n``: the re-reads, kept per house), ``score`` (the tables),
``pictures`` (``--houses``: the points moved by the gather's datum shift, the footprint, both
drafts and the numbers). Public data only, nothing paid. The houses are private homes: every
file this writes goes under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.draft_shape_check derive --out OUT --part 0/4
    uv run python -m evals.draft_shape_check score --out OUT --looks LOOKS.json
    uv run python -m evals.draft_shape_check pictures --out OUT --houses h171,h188
"""

from __future__ import annotations

import argparse
import math
import os
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.geo import datum, lidar, polygons, shell
from basis.geo.geometry import to_mercator
from evals import combine_sources as cs
from evals import lidar_coverage as lc
from evals import measure_points, record

COMPONENT: Final = "draft_shape_check"
VERSION: Final = "v1"
OUTLINES: Final = ("grid", "squared")
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
GATHERS: Final = DATA / "lidar_coverage" / "rerun_keep_2026-12-15"
POINTS: Final = DATA / "lidar_coverage" / "lidar_coverage_2026-12-14"
#: A squared roof that overlaps the grid roof read on a picture at least this much is the same
#: roof re-drawn, and keeps its reading (section 172.8: the median roof moved 1.2 %).
SAME_ROOF: Final = 0.8
READINGS: Final = ("wrong", "fits", "unclear")
WRONG_LOOKS: Final = "looks 173"

Ring = list[tuple[float, float]]


# ------------------------------------------------------------------ the candidate rules


@dataclass(frozen=True, slots=True)
class Candidate:
    family: str
    rule: md.ShapeRule

    @property
    def name(self) -> str:
        parts = []
        r = self.rule
        if r.iou_min is not None:
            parts.append(f"overlap >= {r.iou_min:g}")
        if r.centroid_max_m is not None:
            parts.append(f"centres <= {r.centroid_max_m:g} m")
        if r.turn_max_deg is not None:
            parts.append(f"turn <= {r.turn_max_deg:g} deg")
        if r.hausdorff_max_m is not None:
            parts.append(f"Hausdorff <= {r.hausdorff_max_m:g} m")
        if r.covered_min is not None:
            parts.append(f"footprint covered >= {r.covered_min:g}")
        if r.inside_min is not None:
            parts.append(f"roof on footprint >= {r.inside_min:g}")
        if r.aligned_iou_min is not None:
            parts.append(f"aligned overlap >= {r.aligned_iou_min:g}")
        return ", ".join(parts)


def candidates() -> list[Candidate]:
    """The candidates, set before any picture of this section was opened: the three families
    the brief names (overlap; overlap and centres; overlap and direction) at several lines,
    and for comparison each other measure alone and the benchmarks' completeness and
    correctness (ISPRS: Rutzinger et al. 2009)."""
    out = [Candidate("overlap", md.ShapeRule(iou_min=t)) for t in (0.3, 0.4, 0.5, 0.6, 0.7)]
    out += [
        Candidate("overlap and centres", md.ShapeRule(iou_min=t, centroid_max_m=c))
        for t in (0.4, 0.5, 0.6)
        for c in (2.0, 3.0, 4.0)
    ]
    out += [
        Candidate("overlap and direction", md.ShapeRule(iou_min=t, turn_max_deg=d))
        for t in (0.4, 0.5, 0.6)
        for d in (5.0, 10.0, 15.0)
    ]
    # Added after the first look at the grid table (EVAL_REPORT 173.3 says so): the overlap
    # once the footprint is moved onto the roof by up to 4 m, as section 154 moves it.
    out += [
        Candidate("overlap after aligning", md.ShapeRule(aligned_iou_min=t))
        for t in (0.6, 0.65, 0.7, 0.75)
    ]
    out += [Candidate("centres", md.ShapeRule(centroid_max_m=c)) for c in (2.0, 3.0, 4.0)]
    out += [Candidate("direction", md.ShapeRule(turn_max_deg=d)) for d in (5.0, 10.0, 15.0)]
    out += [Candidate("Hausdorff", md.ShapeRule(hausdorff_max_m=h)) for h in (4.0, 6.0, 8.0)]
    out += [Candidate("completeness", md.ShapeRule(covered_min=f)) for f in (0.6, 0.7, 0.8)]
    out += [Candidate("correctness", md.ShapeRule(inside_min=f)) for f in (0.5, 0.6, 0.7)]
    return out


# ------------------------------------------------------------------ one house's inputs


@dataclass(frozen=True, slots=True)
class House:
    name: str
    gather: Mapping[str, Any]
    points: Path | None  # the stored points of the survey and area the gather read, if any

    @property
    def lidar(self) -> Mapping[str, Any]:
        out = self.gather.get("lidar")
        return out if isinstance(out, Mapping) else {}

    @property
    def shell(self) -> Mapping[str, Any] | None:
        out = self.lidar.get("shell")
        return out if isinstance(out, Mapping) and out else None

    @property
    def structure(self) -> Mapping[str, Any] | None:
        out = self.lidar.get("structure")
        return out if isinstance(out, Mapping) and out.get("outline") else None

    @property
    def pin(self) -> tuple[float, float]:
        lon, lat = self.gather["pin"]
        return float(lon), float(lat)

    @property
    def shift(self) -> tuple[float, float]:
        """The datum move the gather made (``GEO_LIDAR_DATUM=nad83``: the record keeps it to a
        millimetre, the gather moved by the unrounded value), or none."""
        if not self.lidar.get("datum_shift_m"):
            return lidar.NO_SHIFT
        lon, lat = self.pin
        return datum.lidar_shift_m(lat, lon)


def points_folder(h: str, project: str | None, box: Sequence[float] | None) -> Path | None:
    """The coverage run's stored points read from this survey over this area (first project,
    or the newer one section 154.8 kept), or None."""
    for sub in (POINTS / "houses" / h, POINTS / "houses" / h / "newer"):
        meta = sub / "points.json"
        if not meta.is_file() or not (sub / "points.npz").is_file():
            continue
        m = lc._read(meta)
        if m.get("project") == project and list(m.get("box_lonlat") or []) == list(box or []):
            return sub
    return None


def load_houses(gathers: Path = GATHERS) -> dict[str, House]:
    out = {}
    for path in sorted((gathers / "run1" / "houses").glob("h*/gather.json")):
        g = lc._read(path)
        lid = g.get("lidar") or {}
        h = path.parent.name
        out[h] = House(h, g, points_folder(h, lid.get("project"), lid.get("box_lonlat")))
    return out


# ------------------------------------------------------------------ the re-read


def product_how(settings: Settings, outline: lidar.OutlineMethod) -> dict[str, Any]:
    """The keywords the gather passes :func:`basis.geo.shell.derive_kept` (less the shift)."""
    return {
        "outline": outline,
        "pieces": settings.geo_shell_pieces,
        "old_classes": settings.geo_shell_old_classes,
        "wall_planes": settings.geo_shell_wall_planes,
    }


def derive_record(
    pts: shell.ShellPoints,
    pin: tuple[float, float],
    box_lonlat: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    outline: lidar.OutlineMethod,
    settings: Settings,
) -> dict[str, Any]:
    """The shell record the gather stores for these points under ``outline``
    (:meth:`basis.geo.gather.Gather._shell_read`: the kept read, the nine wall-height
    re-reads, the datum shift). Pure."""
    box = lc.mercator_box(box_lonlat)
    how = {"shift_m": shift, **product_how(settings, outline)}
    kept = shell.derive_kept(
        pts,
        pin[0],
        pin[1],
        box,
        structure,
        when=settings.geo_shell_keep,
        by=settings.geo_shell_keep_by,
        left=settings.geo_shell_keep_left_out,
        rough=settings.geo_shell_rough_roofs,
        **how,
    )
    got, how = kept.shell, kept.how
    rec = shell.as_record(got)
    if kept.note is not None:
        rec["kept_to_footprint"] = kept.note
    if kept.rough is not None:
        rec["rough_roof"] = kept.rough
    if settings.geo_shell_height_reads > 1 and got.eave_main_m is not None:
        heights = [
            shell.reread_one(pts, pin[0], pin[1], box, k, **how)
            for k in range(settings.geo_shell_height_reads)
        ]
        rec["wall_height"] = shell.wall_height_record(shell.weigh_rereads(heights))
    if outline != "grid":
        rec["outline_method"] = got.outline_method
    if shift != lidar.NO_SHIFT:
        rec["datum_shift_m"] = [round(shift[0], 3), round(shift[1], 3)]
    return rec


def derive(args: argparse.Namespace) -> int:
    out: Path = args.out
    folder = out / "derived"
    folder.mkdir(parents=True, exist_ok=True)
    k, n = (int(v) for v in args.part.split("/"))
    rec = record.EvalRun.begin(
        out / "logs" / f"derive_{k}of{n}",
        harness=__name__,
        args=args,
        component=COMPONENT,
        version=VERSION,
    )
    settings = Settings()
    houses = [h for h in load_houses().values() if h.points is not None and h.shell is not None]
    mine = houses[k::n]
    for house in mine:
        path = folder / f"{house.name}.json"
        if path.is_file():
            continue
        assert house.points is not None
        pts = measure_points.load_points(house.points)
        doc: dict[str, Any] = {}
        for outline in OUTLINES:
            t0 = time.perf_counter()
            doc[outline] = derive_record(
                pts,
                house.pin,
                house.lidar["box_lonlat"],
                house.shift,
                house.structure,
                outline,
                settings,
            )
            doc[f"{outline}_seconds"] = round(time.perf_counter() - t0, 2)
        lc._write(path, doc)
        same = same_as_stored(house.shell or {}, doc["grid"])
        rec.case(house.name, "passed" if same["same_roof"] else "failed", detail=same)
    rec.finish({"houses": len(mine)})
    return 0


def same_as_stored(stored: Mapping[str, Any], again: Mapping[str, Any]) -> dict[str, Any]:
    """Whether the offline grid read is the gather's: the roof outline corner for corner (to
    a millimetre), the plan area, the wall height's re-reads."""

    def ring(r: Any) -> list[tuple[float, float]]:
        return [(round(p[0], 8), round(p[1], 8)) for p in r or []]

    a, b = ring(stored.get("roof_outline")), ring(again.get("roof_outline"))
    return {
        "same_roof": a == b and stored.get("roof_plan_m2") == again.get("roof_plan_m2"),
        "same_code": stored.get("code") == again.get("code"),
        "same_wall_height": (stored.get("wall_height") or {}).get("median_m")
        == (again.get("wall_height") or {}).get("median_m"),
        "same_kept": stored.get("kept_to_footprint") == again.get("kept_to_footprint"),
    }


# ------------------------------------------------------------------ scoring


def drafts_of(
    shell_rec: Mapping[str, Any], structure: Mapping[str, Any] | None, **check: Any
) -> tuple[dict[str, md.Draft], dict[str, str]]:
    """The product's drafts of one stored shell under the product's settings, and ``check``
    (``shape_check``, ``shape_rule``) on top."""
    s = Settings()
    source = md.ShellSource("coverage", None, None, shell_rec, structure)
    return md.exterior_drafts(
        source,
        {},
        {},
        cut_roof=s.measure_drafts_cut_roof,
        size_check=s.measure_drafts_size_check,
        wall_height=s.measure_drafts_wall_height,
        **check,
    )


def readings_159() -> dict[str, str]:
    """Section 159's reading of each drafted grid roof: the earlier sections' (same roof), the
    two passes on corrected pictures, and the author's own of the five read wrong by anyone."""
    run = GATHERS / "run1"
    by = lc._read(run / "gathers.json")["summary"]["roofs_by_reading"]
    out = {h: "fits" for h in by["fits"]}
    out.update({h: "unclear" for h in by["unclear"]})
    for name in (
        "picture_readings_reader_shifted.json",
        "picture_readings_not_opened_shifted.json",
    ):
        out.update({h: str(v["reading"]) for h, v in lc._read(run / name)["houses"].items()})
    author = lc._read(GATHERS / "readings_summary.json")["author"]
    out.update({h: str(v).split(":", 1)[0] for h, v in author.items()})
    return out


def local(ring: Sequence[Sequence[float]], lon0: float, lat0: float) -> Ring:
    return md._local_m(ring, lon0, lat0)


def lonlat(ring: Sequence[tuple[float, float]], lon0: float, lat0: float) -> list[list[float]]:
    r = 6_371_008.8
    k = r * math.cos(math.radians(lat0))
    return [[lon0 + math.degrees(x / k), lat0 + math.degrees(y / r)] for x, y in ring]


def planted(
    shell_rec: Mapping[str, Any], structure: Mapping[str, Any], kind: str
) -> dict[str, Any]:
    """The shell with its roof outline made wrong on purpose (:func:`cs.broken`, in metres on
    the footprint's plane); the rest of the record as it was."""
    lon0, lat0 = structure["outline"][0]
    ring = local(shell_rec["roof_outline"], lon0, lat0)
    bad = cs.broken(ring, kind)
    return {**shell_rec, "roof_outline": lonlat(bad, lon0, lat0)}


def measures_dict(m: md.ShapeMeasures | None) -> dict[str, float] | None:
    if m is None:
        return None
    return {k: round(v, 4) for k, v in asdict(m).items() if isinstance(v, float)}


def score_house(
    shell_rec: Mapping[str, Any] | None, structure: Mapping[str, Any] | None
) -> dict[str, Any]:
    """One house under one outline: the rows drafted with the shape check off, the size
    verdict, the shape measures, and the planted mistakes' measures."""
    if shell_rec is None:
        return {"labels": [], "why": "no shell"}
    drafts, skipped = drafts_of(shell_rec, structure)
    size = md.size_verdict(shell_rec, structure)
    m = md.shape_measures(shell_rec, structure)
    row: dict[str, Any] = {
        "labels": [label for label in lc.LABELS if label in drafts],
        "skipped": skipped,
        "size_ratio": None if size is None else float(size.ratio),
        "size_agrees": None if size is None else size.agrees,
        "measures": measures_dict(m),
        "roof_m2": None if size is None else float(size.roof_m2),
    }
    if drafts:
        row["product"] = product_rows(shell_rec, structure, drafts, skipped)
    if m is not None and structure is not None and "roof" in drafts:
        row["planted"] = {}
        for kind in cs.BREAKS:
            bad = planted(shell_rec, structure, kind)
            bm = md.shape_measures(bad, structure)
            bs = md.size_verdict(bad, structure)
            row["planted"][kind] = {
                "measures": measures_dict(bm),
                "size_agrees": None if bs is None else bs.agrees,
            }
    return row


def product_rows(
    shell_rec: Mapping[str, Any],
    structure: Mapping[str, Any] | None,
    off: Mapping[str, md.Draft],
    off_skipped: Mapping[str, str],
) -> dict[str, Any]:
    """What the product does with this house's rows under the chosen rule
    (:data:`basis.domain.measure_drafts.SHAPE_RULE`): ``flag`` (the labels marked
    ``SHAPE_FLAG``, and whether every quantity is the one drafted with the check off) and
    ``refuse`` (the labels drafted, and those that wait with the shape check's reason)."""
    flagged, _ = drafts_of(shell_rec, structure, shape_check="flag")
    refused, why = drafts_of(shell_rec, structure, shape_check="refuse")
    return {
        "flag": {
            "flagged": sorted(k for k, d in flagged.items() if md.SHAPE_FLAG in d.flags),
            "same_quantities": sorted(flagged) == sorted(off)
            and all(flagged[k].quantity == off[k].quantity for k in off),
        },
        "refuse": {
            "drafted": sorted(refused),
            "waiting": sorted(k for k in why if k in off and k not in refused),
        },
        "unchecked": md.shape_measures(shell_rec, structure) is None,
        "off_skipped": sorted(off_skipped),
    }


def product_table(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The chosen rule's effect on the rows under ``flag`` and under ``refuse``."""
    drafted = {h: r for h, r in rows.items() if "product" in r}
    flagged = sorted(h for h, r in drafted.items() if r["product"]["flag"]["flagged"])
    waiting = sorted(h for h, r in drafted.items() if r["product"]["refuse"]["waiting"])
    return {
        "houses_drafted": len(drafted),
        "rows_drafted": sum(len(r["labels"]) for r in drafted.values()),
        "flag_houses": flagged,
        "flag_rows": sum(len(drafted[h]["product"]["flag"]["flagged"]) for h in flagged),
        "flag_quantities_unchanged": all(
            r["product"]["flag"]["same_quantities"] for r in drafted.values()
        ),
        "refuse_houses": waiting,
        "refuse_rows": sum(len(drafted[h]["product"]["refuse"]["waiting"]) for h in waiting),
        "unchecked": sorted(h for h, r in drafted.items() if r["product"]["unchecked"]),
    }


def flags(rule: md.ShapeRule, measures: Mapping[str, float] | None) -> bool | None:
    """Whether ``rule`` flags a roof with these measures (None: nothing to compare)."""
    if measures is None:
        return None
    m = md.ShapeMeasures(**measures, name="")
    return bool(rule.problems(m))


def table(
    rows: Mapping[str, Mapping[str, Any]],
    readings: Mapping[str, str],
    rules: Sequence[Candidate],
    wrong_sets: Mapping[str, set[str]],
) -> list[dict[str, Any]]:
    """Per candidate, on the roofs the product drafts (the size check passed): the wrong ones
    caught (by each set of wrong readings), the fitting and unclear ones flagged, the roofs
    with no footprint, and the planted mistakes caught."""
    drafted = {h: r for h, r in rows.items() if "roof" in r["labels"]}
    nofoot = sorted(h for h, r in drafted.items() if r["measures"] is None)
    out = []
    for c in rules:
        flagged = {h for h, r in drafted.items() if flags(c.rule, r["measures"])}
        entry: dict[str, Any] = {
            "family": c.family,
            "rule": c.name,
            "flagged": len(flagged),
            "no_footprint": len(nofoot),
        }
        for name, wrong in wrong_sets.items():
            here = wrong & set(drafted)
            entry[f"wrong_caught[{name}]"] = sorted(flagged & here)
            entry[f"wrong_of[{name}]"] = len(here)
        everything_wrong = set().union(*wrong_sets.values())
        for reading in ("fits", "unclear", "changed", "unread"):
            those = {h for h in drafted if readings.get(h, "unread") == reading} - everything_wrong
            entry[f"{reading}_flagged"] = sorted(flagged & those)
            entry[f"{reading}_of"] = len(those)
        for kind in cs.BREAKS:
            planted_rows = [
                r["planted"][kind]
                for h, r in drafted.items()
                if readings.get(h) == "fits" and "planted" in r
            ]
            entry[f"planted[{kind}]"] = sum(
                1 for p in planted_rows if flags(c.rule, p["measures"]) or p["size_agrees"] is False
            )
            entry[f"planted_size_only[{kind}]"] = sum(
                1 for p in planted_rows if p["size_agrees"] is False
            )
            entry["planted_of"] = len(planted_rows)
        out.append(entry)
    return out


def score(args: argparse.Namespace) -> int:
    out: Path = args.out
    rec = record.EvalRun.begin(
        out / "score", harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    houses = load_houses()
    base = readings_159()
    looks: dict[str, Any] = lc._read(Path(args.looks)) if args.looks else {}
    rows: dict[str, dict[str, Any]] = {o: {} for o in OUTLINES}
    reproduced: dict[str, Any] = {}
    for h, house in houses.items():
        rows["grid"][h] = score_house(house.shell, house.structure)
        path = out / "derived" / f"{h}.json"
        if path.is_file():
            again = lc._read(path)
            reproduced[h] = same_as_stored(house.shell or {}, again["grid"])
            rows["squared"][h] = score_house(again["squared"], house.structure)
            sq = again["squared"].get("roof_outline")
            gr = (house.shell or {}).get("roof_outline")
            if sq and gr and house.structure is not None:
                lon0, lat0 = house.structure["outline"][0]
                rows["squared"][h]["iou_with_grid"] = round(
                    polygons.iou(local(sq, lon0, lat0), local(gr, lon0, lat0)), 4
                )
        else:
            rows["squared"][h] = {"labels": [], "why": "no stored points for this survey and area"}
        rec.case(h, "passed")
    readings: dict[str, dict[str, str]] = {"grid": dict(base), "squared": {}}
    for h, r in rows["squared"].items():
        if h in base and r.get("iou_with_grid", 0) >= SAME_ROOF:
            readings["squared"][h] = base[h]
        elif "roof" in r["labels"]:
            readings["squared"][h] = "changed"
    for outline in OUTLINES:  # this section's own looks replace the readings they cover
        readings[outline].update({h: v["reading"] for h, v in looks.get(outline, {}).items()})
    rules = candidates()
    doc: dict[str, Any] = {"rows": rows, "readings": readings, "reproduced": reproduced}
    wrong_sets = {
        "readers 159": {"h171", "h188", "h090"},
        "author 159": {"h171", "h188", "h096", "h120"},
    }
    doc["tables"] = {}
    for outline in OUTLINES:
        mine = {h for h, v in readings[outline].items() if v == "wrong"}
        sets = {**wrong_sets, WRONG_LOOKS: mine}
        doc["tables"][outline] = table(rows[outline], readings[outline], rules, sets)
    doc["size_check"] = size_table(rows)
    doc["product"] = {outline: product_table(rows[outline]) for outline in OUTLINES}
    lc._write(out / "score.json", doc)
    text = markdown(doc)
    (out / "score.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish(
        {
            "houses": len(houses),
            "reproduced": sum(v["same_roof"] for v in reproduced.values()),
            "re_read": len(reproduced),
        }
    )
    return 0


def size_table(rows: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> dict[str, Any]:
    """The size check's own refusals per outline, with each refused roof's shape measures, and
    the size check's 0.5 and 2 limits moved (on the roofs that have a ratio)."""
    out: dict[str, Any] = {}
    for outline, by in rows.items():
        refused = {
            h: {"ratio": r["size_ratio"], "measures": r["measures"]}
            for h, r in by.items()
            if r.get("size_agrees") is False and not r.get("labels")
        }
        ratios = {h: r["size_ratio"] for h, r in by.items() if r.get("size_ratio") is not None}
        ranges = []
        for lo, hi in ((0.5, 2.0), (0.4, 2.5), (0.6, 1.67), (0.67, 1.5), (0.5, 1.5), (0.75, 1.33)):
            ranges.append(
                {
                    "range": [lo, hi],
                    "outside": sorted(h for h, v in ratios.items() if not lo <= v <= hi),
                }
            )
        out[outline] = {"refused": refused, "ranges": ranges}
    return out


def _names(hs: Iterable[str]) -> str:
    hs = list(hs)
    return ", ".join(hs) if hs else "none"


def markdown(doc: Mapping[str, Any]) -> str:
    lines = ["# Draft shape check: candidates side by side", ""]
    rep = doc["reproduced"]
    same = sum(v["same_roof"] for v in rep.values())
    lines.append(f"Offline grid re-read equals the gather's stored roof on {same} of {len(rep)}.")
    lines.append("")
    for outline, tab in doc["tables"].items():
        lines += [f"## {outline}", ""]
        head = [
            "Rule",
            "flagged",
            "wrong (readers 159)",
            "wrong (author 159)",
            "wrong (looks)",
            "fits flagged",
            "unclear flagged",
            "changed flagged",
            "no footprint",
            "strip",
            "third",
            "other building",
        ]
        body = []
        looks = WRONG_LOOKS
        for e in tab:
            body.append(
                [
                    e["rule"],
                    str(e["flagged"]),
                    f"{len(e['wrong_caught[readers 159]'])}/{e['wrong_of[readers 159]']}",
                    f"{len(e['wrong_caught[author 159]'])}/{e['wrong_of[author 159]']}",
                    f"{len(e[f'wrong_caught[{looks}]'])}/{e[f'wrong_of[{looks}]']}",
                    f"{len(e['fits_flagged'])}/{e['fits_of']}",
                    f"{len(e['unclear_flagged'])}/{e['unclear_of']}",
                    f"{len(e['changed_flagged'])}/{e['changed_of']}",
                    str(e["no_footprint"]),
                    *(f"{e[f'planted[{k}]']}/{e['planted_of']}" for k in cs.BREAKS),
                ]
            )
        lines += lc._table(head, body)
    for outline, s in doc["size_check"].items():
        lines += [f"Size check, {outline}: refused {_names(s['refused'])}", ""]
    for outline, p in doc.get("product", {}).items():
        lines += [
            f"Chosen rule, {outline}: {p['houses_drafted']} houses drafted ({p['rows_drafted']} "
            f"rows). flag marks {p['flag_rows']} rows on {len(p['flag_houses'])} houses "
            f"({_names(p['flag_houses'])}), quantities unchanged: "
            f"{p['flag_quantities_unchanged']}. refuse holds {p['refuse_rows']} rows on "
            f"{len(p['refuse_houses'])} houses. Not checked (no footprint): "
            f"{_names(p['unchecked'])}.",
            "",
        ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ pictures


def picture(house: House, rows: Mapping[str, Any], out: Path) -> Path | None:
    """The house's stored points moved by the gather's datum shift (as the outline was), the
    footprint on record (yellow), the grid roof (cyan), the squared roof (magenta), and the
    numbers (no verdict: the picture is read before the rules are). The points are moved
    by the gather's datum shift, as the outlines were: section 159.3."""
    from PIL import Image, ImageDraw

    folder = house.points
    if folder is None:
        sub = POINTS / "houses" / house.name
        folder = sub if (sub / "points.npz").is_file() else None
    if folder is None:
        return None
    pts = measure_points.load_points(folder)
    lon, lat = house.pin
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)

    def loc(ring: Any) -> Ring:
        res = []
        for p in ring or []:
            x, y = to_mercator(float(p[0]), float(p[1]))
            res.append(((x - cx) * k, (y - cy) * k))
        return res

    foot = loc((house.structure or {}).get("outline"))
    grid = loc((house.shell or {}).get("roof_outline"))
    derived = out / "derived" / f"{house.name}.json"
    squared = loc(lc._read(derived)["squared"].get("roof_outline")) if derived.is_file() else []
    flat = np.asarray([p for r in (foot, grid, squared) for p in r] or [(0.0, 0.0)])
    pad, px_max = 10.0, 900
    x0, x1 = flat[:, 0].min() - pad, flat[:, 0].max() + pad
    y0, y1 = flat[:, 1].min() - pad, flat[:, 1].max() + pad
    scale = px_max / max(x1 - x0, y1 - y0)
    w, hh = int((x1 - x0) * scale) + 1, int((y1 - y0) * scale) + 1 + 70
    de, dn = house.shift
    east, north = (pts.x - cx) * k + de, (pts.y - cy) * k + dn
    g = pts.cls == 2
    ground = float(np.median(pts.z[g])) if g.any() else float(pts.z.min())
    tall = (pts.z - ground > 1.5) & (east > x0) & (east < x1) & (north > y0) & (north < y1)
    px = ((east[tall] - x0) * scale).astype(int)
    py = ((y1 - north[tall]) * scale).astype(int)
    level = np.clip((pts.z[tall] - ground) / 10.0, 0, 1)
    shade = np.zeros((hh, w))
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            np.maximum.at(
                shade,
                (np.clip(py + dy, 0, hh - 71), np.clip(px + dx, 0, w - 1)),
                0.35 + 0.65 * level,
            )
    lit = shade > 0
    lv = np.where(lit, (shade - 0.35) / 0.65, 0)
    rgb = np.stack(
        [
            np.where(lit, 60 + 195 * lv, 0),
            np.where(lit, 200 - 60 * lv, 0),
            np.where(lit, 90 - 60 * lv, 0),
        ],
        -1,
    ).astype(np.uint8)
    img = Image.fromarray(rgb, "RGB")
    pen = ImageDraw.Draw(img)

    def line(ring: Ring, colour: str, width: int) -> None:
        if len(ring) >= 3:
            pen.line(
                [((x - x0) * scale, (y1 - y) * scale) for x, y in [*ring, ring[0]]],
                fill=colour,
                width=width,
            )

    line(foot, "yellow", 4)
    line(squared, "magenta", 2)
    line(grid, "cyan", 3)
    ox, oy = (0 - x0) * scale, (y1 - 0) * scale
    pen.line([(ox - 9, oy), (ox + 9, oy)], fill="red", width=3)
    pen.line([(ox, oy - 9), (ox, oy + 9)], fill="red", width=3)
    pen.line([(12, hh - 84), (12 + 10 * scale, hh - 84)], fill="white", width=4)
    pen.text(
        (12, 8),
        f"{house.name}: points by height above ground; yellow footprint on record, cyan grid "
        "roof, magenta squared roof; bar 10 m; red cross the pin",
        fill="white",
    )
    y = hh - 64
    for outline in OUTLINES:
        r = rows.get(outline, {}).get(house.name) or {}
        m = r.get("measures")
        if m is None:
            why = r.get("why", "no footprint or roof")
            pen.text((12, y), f"{outline}: no comparison ({why})", fill="white")
        else:
            pen.text(
                (12, y),
                f"{outline}: overlap {m['iou']:.2f} (aligned {m['aligned_iou']:.2f}, moved "
                f"{m['aligned_move_m']:.1f} m), centres {m['centroid_m']:.1f} m, turn "
                f"{m['turn_deg']:.0f} deg, Hausdorff {m['hausdorff_m']:.1f} m, covered "
                f"{m['footprint_covered']:.2f}, on footprint {m['roof_inside']:.2f}, size "
                f"{r.get('size_ratio')}; rows {','.join(r.get('labels') or []) or 'none'}",
                fill="white",
            )
        y += 28
    path = out / "pictures" / f"{house.name}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path


#: The band at the foot of a picture that holds the numbers (left off a contact sheet).
NUMBERS_PX: Final = 70


def sheet(paths: Sequence[Path], to: Path, side: int = 480) -> None:
    """Up to four pictures on one 2 x 2 sheet without their numbers, each fitted in ``side``
    pixels and named: what is read first, before any number."""
    from PIL import Image, ImageDraw

    canvas = Image.new("RGB", (2 * side, 2 * side), "black")
    pen = ImageDraw.Draw(canvas)
    for k, path in enumerate(paths[:4]):
        opened = Image.open(path)
        img = opened.crop((0, 0, opened.width, opened.height - NUMBERS_PX))
        img.thumbnail((side - 4, side - 4))
        x, y = (k % 2) * side, (k // 2) * side
        canvas.paste(img, (x + 2, y + 2))
        pen.rectangle([x + 2, y + side - 22, x + 80, y + side - 4], fill="black")
        pen.text((x + 6, y + side - 20), path.stem, fill="white")
    canvas.save(to)


def pictures(args: argparse.Namespace) -> int:
    out: Path = args.out
    houses = load_houses()
    doc = lc._read(out / "score.json")
    made = []
    for h in (s.strip() for s in args.houses.split(",") if s.strip()):
        got = picture(houses[h], doc["rows"], out)
        print(h, got or "no stored points")
        if got is not None:
            made.append(got)
    if args.sheets:
        folder = out / "pictures" / "sheets"
        folder.mkdir(parents=True, exist_ok=True)
        for k in range(0, len(made), 4):
            sheet(made[k : k + 4], folder / f"{args.sheets}_{k // 4 + 1:02d}.png")
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.draft_shape_check")
    sub = parser.add_subparsers(dest="stage", required=True)
    d = sub.add_parser("derive")
    d.add_argument("--out", type=Path, required=True)
    d.add_argument("--part", default="0/1")
    s = sub.add_parser("score")
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--looks", help="this section's own readings, by outline and house")
    p = sub.add_parser("pictures")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--houses", required=True)
    p.add_argument("--sheets", help="also lay the pictures four to a sheet, named with this")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    return {"derive": derive, "score": score, "pictures": pictures}[args.stage](args)


if __name__ == "__main__":
    raise SystemExit(main())
