"""``python -m evals.keep_left_out``: can a rule tell, from what the keep-to-footprint second
read leaves out, that it left out part of this building's own roof (EVAL_REPORT 202)? A
measurement; nothing here is in the product.

**The question.** Section 154's step (:func:`basis.geo.shell.derive_kept`,
``GEO_SHELL_KEEP=larger``) reads a roof again from the points within 2 m of the footprint on
record when the first roof holds more than 1.5 times that footprint's area. It is meant to
leave out a neighbour's roof or a tree joined to this one. Section 201 found a house (h001)
where it left out a low roof on the house's own side instead, and no check said so. Every
kept row already carries a sentence saying the roof was read again
(:func:`basis.domain.measure_drafts.kept_text`); the question is whether a rule can mark the
kept reads that are wrong and leave the right ones alone.

**What is measured.** :func:`basis.geo.shell.left_out` (the product's own function) on the
first read and the read kept to the footprint: the roof points left out, the planes they lay
on, their height, their extent, how many lie beside the kept roof. :func:`derived` turns that
into the numbers the candidate rules (:data:`CANDIDATES`, :func:`flags`) are put to.

**The answer a rule is scored against** (:func:`label`).

* ``coverage``: section 159's reading of the stored draft. Where that draft was a kept read
  (the stored gather says so), ``wrong`` and ``fits`` are the kept read's. Where the stored
  draft was the first read and the squared outline keeps it today, ``fits`` says the whole
  first roof is this building's, so a kept read that leaves out a material part of it is
  wrong.
* ``fairfax``: a county's own outline of the house. The share of the points left out that lie
  inside it (or within half a metre: the eaves) times the roof cells lost is the roof of this
  building the second read left out.
* ``habs``: the measured houses have drawings, not an outline: recorded, not labelled.

**Forced reads.** The product makes the second read only over the 1.5 line. The harness makes
it on every house with a footprint (``when="always"``) and marks which the product makes
(``fires``): the county's houses under the line are more cases with a known answer, scored
apart. ``planted``: on coverage houses whose first read section 159 read as fitting and the
product does not keep, the footprint on record is cut short from one end (a footprint drawn
before an addition) and the second read forced: everything it leaves out is this building's.

**Splits.** A house is in the development half when the first byte of the SHA-256 of its id
is even, or it was read before this harness existed (:data:`SEEN_BEFORE`); the rest is held
out. ``measure`` and ``planted`` refuse the held-out half until ``freeze`` has written
:data:`RULE` (the candidates, the labels, the line a rule must pass) and the commit.

``product`` puts every measured house through the product's own keep step with
``GEO_SHELL_KEEP_LEFT_OUT`` off and on: off must be the read it was, on the same shell with
these measures and the adopted candidate's mark (:data:`ADOPTED`).

Stages: ``measure``, ``planted``, ``freeze``, ``score``, ``picture``, ``compare``,
``product``. Stored points only: no network, no paid call. The houses are private homes: every
file this writes goes under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.keep_left_out measure --split dev --out OUT
    uv run python -m evals.keep_left_out planted --split dev --out OUT
    uv run python -m evals.keep_left_out freeze
    uv run python -m evals.keep_left_out measure --split held --out OUT
    uv run python -m evals.keep_left_out planted --split held --out OUT
    uv run python -m evals.keep_left_out score --runs RUN [RUN ...] --out OUT
    uv run python -m evals.keep_left_out picture --set coverage --house h001 --out OUT
    uv run python -m evals.keep_left_out product --runs RUN [RUN ...] --out OUT
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np

from basis.config import Settings
from basis.geo import datum, lidar, shell
from basis.geo.geometry import to_mercator
from evals import draft_shape_check as dsc
from evals import footprint_keep as fk
from evals import lidar_coverage as lc
from evals import measure_points, record
from evals import measure_truth as mt
from evals import outline_shape as osh
from evals import site_truth as st

COMPONENT: Final = "keep_left_out"
VERSION: Final = "v1"
DATA: Final = dsc.DATA
ROOT: Final = DATA / "verification" / COMPONENT / VERSION
#: Section 154's run: the footprints on record of the county and the measured houses.
KEEP_RUN: Final = DATA / "lidar_coverage" / "keep_2026-12-15" / "run1"
VIEWS: Final = DATA / "verification" / "overhead_check" / "v1" / "views"
SETS: Final = ("coverage", "fairfax", "habs")
OUTLINE: Final[lidar.OutlineMethod] = "squared"
#: Houses read before this harness existed (section 201: two in full, two by their scores).
SEEN_BEFORE: Final = frozenset({"h001", "h047", "ffx02", "ffx16"})
#: The report stage's own tables, beside the run record's ``report.md``.
TABLES: Final = "keep_left_out.md"
#: A point left out counts as inside the county's outline within this far of it (the eaves).
INSIDE_M: Final = 0.5
#: The fractions of its length a planted footprint is cut short by.
CUTS: Final = (0.25, 0.4)

#: A material part of a roofing row: about 108 SF, a porch roof.
MATERIAL_M2: Final = 10.0

# The candidate rules, as plain data (hashed into the frozen rule). Each is put to a kept read's
# derived measures (:func:`derived`) by :func:`flags`.
CANDIDATES: Final[dict[str, dict[str, Any]]] = {
    "any": {"what": "every kept read (what the sentence on the row already says)"},
    "area": {"what": "the roof cells lost are material", "min_m2": MATERIAL_M2},
    "share": {"what": "a tenth or more of the roof points is left out", "min_share": 0.10},
    "plane_whole": {
        "what": "a plane of material size loses nine in ten of its points or more",
        "min_plane_m2": MATERIAL_M2,
        "min_lost": 0.9,
    },
    "plane_half": {
        "what": "a plane of material size loses half its points or more",
        "min_plane_m2": MATERIAL_M2,
        "min_lost": 0.5,
    },
    "cut": {
        "what": "planes cut through (each losing 10 to 90 % of its points) lose a material area",
        "min_m2": MATERIAL_M2,
    },
    "one_plane": {
        "what": "a material loss, six in ten of the points left out lying on one plane",
        "min_m2": MATERIAL_M2,
        "min_top": 0.6,
    },
    "low": {
        "what": "a material loss on planes, 1.5 m or more below the kept roof at the median",
        "min_m2": MATERIAL_M2,
        "min_on_planes": 0.8,
        "min_drop_m": 1.5,
    },
    "roof_level": {
        "what": "a material loss on planes, within 1.5 m of the kept roof's height",
        "min_m2": MATERIAL_M2,
        "min_on_planes": 0.8,
        "max_drop_m": 1.5,
    },
    "strip": {
        "what": "a material loss on planes, no wider than 5 m across",
        "min_m2": MATERIAL_M2,
        "min_on_planes": 0.8,
        "max_short_m": 5.0,
    },
    "part": {
        "what": "a material loss on planes that is 35 % of the roof points or less",
        "min_m2": MATERIAL_M2,
        "min_on_planes": 0.8,
        "max_share": 0.35,
    },
    "near_line": {
        "what": "a material loss where the first roof was under 1.7 times the footprint",
        "min_m2": MATERIAL_M2,
        "max_ratio": 1.7,
    },
    "part_near_line": {
        "what": "`part` and `near_line` together",
        "min_m2": MATERIAL_M2,
        "min_on_planes": 0.8,
        "max_share": 0.35,
        "max_ratio": 1.7,
    },
}

# The frozen rule. ``freeze`` writes it and the commit before ``measure`` and ``planted`` read
# the held-out half; both refuse it when the hash differs.
RULE: Final[dict[str, Any]] = {
    "question": (
        "does a rule on what the keep-to-footprint second read leaves out mark the kept reads "
        "that left out this building's own roof and leave the others alone"
    ),
    "split": (
        "development: the first byte of the SHA-256 of the house's id is even, or the house "
        "is one of " + ", ".join(sorted(SEEN_BEFORE)) + " (read in section 201); held out: the rest"
    ),
    "seen_before_freeze": (
        "the development half in full: every measure, section 159's readings, the county's "
        "outline, the planted footprints, and the stored overhead picture of the development "
        "coverage houses with the points left out drawn on it; the candidates and their "
        "thresholds were written on it. Of the held-out half: which coverage houses the keep "
        "step fires on (section 201's list) and nothing else"
    ),
    "candidates": CANDIDATES,
    "labels": {
        "coverage": (
            "section 159's reading of the stored draft. Stored draft kept: 'wrong' is wrong, "
            "'fits' is good. Stored draft not kept and kept under the squared outline today: "
            "'fits' with a material loss is wrong, 'fits' with under half a material loss is "
            "good. Anything else has no answer"
        ),
        "fairfax": (
            "the roof cells lost times the share of the points left out inside the county's "
            "outline or within INSIDE_M of it: a material area or more is wrong, under half "
            "of one is good, between has no answer"
        ),
        "material_m2": MATERIAL_M2,
        "inside_m": INSIDE_M,
    },
    # A rule is adopted only if every line holds.
    "adopt": {
        "on": (
            "the houses the product's own step fires on that have an answer, coverage and "
            "county together, the development half and the held-out half each"
        ),
        "min_wrong_flagged": 2 / 3,
        "max_good_flagged": 1 / 3,
        # With fewer of either in a half, that half cannot say, and nothing is adopted.
        "min_wrong": 2,
        "min_good": 2,
    },
    "pick": (
        "of the rules that pass in both halves, the largest share of wrong flagged less share "
        "of good flagged over both halves together; a tie goes to the earlier of CANDIDATES"
    ),
    "none": "if no rule passes, the negative result is recorded and nothing is built",
}


def rule_hash() -> str:
    return hashlib.sha256(json.dumps(RULE, sort_keys=True).encode()).hexdigest()


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def split_of(name: str) -> str:
    """``dev`` or ``held``: a house's half (:data:`RULE` ``split``)."""
    if name in SEEN_BEFORE or hashlib.sha256(name.encode()).digest()[0] % 2 == 0:
        return "dev"
    return "held"


def frozen_ok(root: Path) -> bool:
    path = root / "frozen.json"
    return path.is_file() and _read(path).get("rule_sha256") == rule_hash()


# ------------------------------------------------------------------ the measures and rules


def derived(left: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The numbers the candidate rules read, from :func:`basis.geo.shell.left_out`'s record.
    ``None`` where there is none."""
    if not isinstance(left, Mapping):
        return None
    first, lost = int(left.get("points_first") or 0), int(left.get("points_lost") or 0)
    a, b = left.get("plan_first_m2"), left.get("plan_kept_m2")
    planes = [
        (float(p["plan_m2"]), int(p["points_lost"]) / int(p["points"]), int(p["points_lost"]))
        for p in left.get("planes") or []
        if int(p.get("points") or 0) > 0
    ]
    cut = [(plan, share) for plan, share, _ in planes if 0.1 < share < 0.9]
    high, low = left.get("height_kept_m"), left.get("height_lost_m")
    return {
        "points_lost": lost,
        "share": lost / first if first else None,
        "lost_m2": None if a is None or b is None else float(a) - float(b),
        "cut_m2": sum(plan * share for plan, share in cut),
        "cut_planes": len(cut),
        # The largest plane that lost at least this share of its points, by the cells it covered.
        "plane_half_m2": max((plan for plan, share, _ in planes if share >= 0.5), default=0.0),
        "plane_whole_m2": max((plan for plan, share, _ in planes if share >= 0.9), default=0.0),
        "top": max((n for _, _, n in planes), default=0) / lost if lost else None,
        "on_planes": left.get("on_planes"),
        "drop_m": None if high is None or low is None else float(high) - float(low),
        "long_m": left.get("long_m"),
        "short_m": left.get("short_m"),
        "beside": left.get("beside"),
    }


def _at_least(value: Any, line: float) -> bool:
    return value is not None and float(value) >= line


def _under(value: Any, line: float) -> bool:
    return value is not None and float(value) < line


def flags(name: str, d: Mapping[str, Any] | None, ratio: float | None) -> bool:
    """Whether candidate ``name`` marks a kept read with the derived measures ``d`` whose
    first roof was ``ratio`` times the footprint. A read with no measures is never marked,
    except by ``any``."""
    rule = CANDIDATES[name]
    if name == "any":
        return True
    if d is None:
        return False
    if name == "share":
        return _at_least(d["share"], rule["min_share"])
    if name in ("plane_whole", "plane_half"):
        return _at_least(d[f"{name}_m2"], rule["min_plane_m2"])
    if name == "cut":
        return _at_least(d["cut_m2"], rule["min_m2"])
    if not _at_least(d["lost_m2"], rule["min_m2"]):
        return False
    if "min_on_planes" in rule and not _at_least(d["on_planes"], rule["min_on_planes"]):
        return False
    if "min_top" in rule and not _at_least(d["top"], rule["min_top"]):
        return False
    if "min_drop_m" in rule and not _at_least(d["drop_m"], rule["min_drop_m"]):
        return False
    if "max_drop_m" in rule and not _under(d["drop_m"], rule["max_drop_m"]):
        return False
    if "max_short_m" in rule and not (
        d["short_m"] is not None and float(d["short_m"]) <= rule["max_short_m"]
    ):
        return False
    if "max_share" in rule and not (
        d["share"] is not None and float(d["share"]) <= rule["max_share"]
    ):
        return False
    return "max_ratio" not in rule or _under(ratio, rule["max_ratio"])


def label(row: Mapping[str, Any]) -> str:
    """``wrong`` (the kept read left out this building's roof), ``good`` or ``unknown``
    (:data:`RULE` ``labels``)."""
    truth = row.get("truth") or {}
    d = derived(row.get("left_out"))
    lost = None if d is None else d["lost_m2"]
    if row.get("planted"):
        return "wrong" if _at_least(lost, MATERIAL_M2) else "unknown"
    if row["set"] == "fairfax":
        real = truth.get("real_m2")
        if real is None:
            return "unknown"
        if real >= MATERIAL_M2:
            return "wrong"
        return "good" if real < MATERIAL_M2 / 2 else "unknown"
    if row["set"] == "coverage":
        reading = truth.get("reading")
        if truth.get("stored_kept"):
            return {"wrong": "wrong", "fits": "good"}.get(str(reading), "unknown")
        if reading == "fits" and lost is not None:
            if lost >= MATERIAL_M2:
                return "wrong"
            return "good" if lost < MATERIAL_M2 / 2 else "unknown"
    return "unknown"


# ------------------------------------------------------------------ one house


def _lite(s: shell.Shell) -> dict[str, Any]:
    d = fk.describe(s)
    return {
        k: d[k] for k in ("code", "ring_m2", "roof_plan_m2", "roof_area_m2", "eave_main_m", "kept")
    }


def distance_to_ring(xy: np.ndarray, ring: np.ndarray) -> np.ndarray:
    """Each point's distance to the nearest side of ``ring`` (m)."""
    a, b = ring, np.roll(ring, -1, axis=0)
    ab = b - a
    length = (ab * ab).sum(axis=1)
    length[length == 0] = 1.0
    t = np.clip(((xy[:, None, :] - a[None]) * ab[None]).sum(axis=2) / length[None], 0.0, 1.0)
    nearest = a[None] + t[..., None] * ab[None]
    return np.asarray(np.sqrt(((xy[:, None, :] - nearest) ** 2).sum(axis=2)).min(axis=1))


def inside_share(xy: np.ndarray, truth: Sequence[Sequence[float]]) -> float | None:
    """The share of ``xy`` inside ``truth`` or within :data:`INSIDE_M` of it."""
    ring = np.asarray(truth, dtype=np.float64)
    if len(ring) < 3 or len(xy) == 0:
        return None
    inside = shell.points_in_ring(xy, ring) | (distance_to_ring(xy, ring) <= INSIDE_M)
    return float(inside.mean())


@dataclass(frozen=True, slots=True)
class Reads:
    """The two reads of one house and what each worked on."""

    first: shell.Shell
    kept: shell.Shell
    first_seen: shell.Seen
    kept_seen: shell.Seen
    note: Mapping[str, Any]
    fires: bool
    same_as_product: bool

    @property
    def lost(self) -> np.ndarray:
        a, b = self.first_seen.building, self.kept_seen.building
        assert a is not None and b is not None
        return np.asarray(a & ~b)


def read_twice(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
) -> Reads | None:
    """The first read and the read kept to the footprint on record, made whether or not the
    product would make it, under the shell's settings as shipped. ``None`` where no kept read
    can be made (no footprint, or it finds no building). ``box`` in Mercator."""
    how = {"shift_m": shift, **dsc.product_how(settings, OUTLINE)}
    first_seen, kept_seen = shell.Seen(), shell.Seen()
    first = shell.derive(points, pin[0], pin[1], box, seen=first_seen, **how)
    forced = shell.derive_kept(
        points, pin[0], pin[1], box, structure, when="always", seen=kept_seen, **how
    )
    if forced.note is None or first_seen.building is None or kept_seen.building is None:
        return None
    product = shell.derive_kept(
        points,
        pin[0],
        pin[1],
        box,
        structure,
        when=settings.geo_shell_keep,
        by=settings.geo_shell_keep_by,
        **how,
    )
    fires = product.note is not None
    same = fk.describe(product.shell) == fk.describe(forced.shell if fires else first)
    return Reads(first, forced.shell, first_seen, kept_seen, forced.note, fires, same)


def house_row(
    reads: Reads | None, truth: Sequence[Sequence[float]] | None = None
) -> dict[str, Any]:
    """What ``measure`` keeps of one house: both reads in short, whether the product keeps
    it, :func:`basis.geo.shell.left_out`, and against a county's outline (``truth``, east and
    north of the pin) the share of the points left out that are the house's."""
    if reads is None:
        return {"kept": None}
    before, footprint = reads.note.get("roof_before_m2"), reads.note.get("footprint_m2")
    left = shell.left_out(reads.first, reads.first_seen, reads.kept, reads.kept_seen)
    out: dict[str, Any] = {
        "fires": reads.fires,
        "same_as_product": reads.same_as_product,
        "footprint_m2": footprint,
        "ratio": None if not before or not footprint else float(before) / float(footprint),
        "moved_m": list(reads.note.get("moved_m") or []),
        "first": _lite(reads.first),
        "kept": _lite(reads.kept),
        "left_out": left,
    }
    if truth is not None:
        ring = [(float(x), float(y)) for x, y in truth]
        lost = reads.lost
        east, north = reads.first_seen.east, reads.first_seen.north
        assert east is not None and north is not None
        share = inside_share(np.column_stack([east[lost], north[lost]]), ring)
        d = derived(left)
        cells = None if d is None else d["lost_m2"]
        out["truth"] = {
            "inside_share": share,
            "real_m2": 0.0
            if share is None and cells is not None
            else (None if share is None or cells is None else max(cells, 0.0) * share),
            "first": fk.against_truth(fk.describe(reads.first), ring),
            "kept": fk.against_truth(fk.describe(reads.kept), ring),
        }
    return out


# ------------------------------------------------------------------ the sets


@dataclass(frozen=True, slots=True)
class Case:
    """One stored house of a set, ready to read."""

    set: str
    name: str
    points: shell.ShellPoints
    pin: tuple[float, float]
    box: tuple[float, float, float, float]  # Mercator
    shift: tuple[float, float]
    structure: Mapping[str, Any] | None
    truth: Sequence[Sequence[float]] | None = None  # a county's outline
    drawings: Mapping[str, float] | None = None
    stored_kept: bool | None = None  # coverage: the stored draft was a kept read


def cases(which: str, args: argparse.Namespace, split: str) -> Iterator[Case]:
    """The stored houses of ``which`` in ``split`` (``dev``, ``held`` or ``all``)."""

    def wanted(name: str) -> bool:
        return split == "all" or split_of(name) == split

    if which == "coverage":
        for name, h in dsc.load_houses().items():
            if not wanted(name) or h.points is None:
                continue
            box = lc.mercator_box(h.lidar["box_lonlat"])
            yield Case(
                which,
                name,
                measure_points.load_points(h.points),
                h.pin,
                (box[0], box[1], box[2], box[3]),
                h.shift,
                h.structure,
                stored_kept=bool((h.shell or {}).get("kept_to_footprint")),
            )
        return
    structures = _read(args.keep_run / f"structures_{which}.json")
    if which == "fairfax":
        found = osh.fairfax_houses(args.fairfax, args.fairfax_truth)
    elif which == "habs":
        found = osh.habs_houses(args.habs, args.habs_truth)
    else:
        raise ValueError(f"unknown set {which!r}")
    for t in found:
        if not wanted(t.id):
            continue
        yield Case(
            which,
            t.id,
            t.points,
            (t.lon, t.lat),
            t.box,
            datum.lidar_shift_m(t.lat, t.lon),
            structures.get(t.id),
            truth=list(t.reference) if which == "fairfax" else None,
            drawings=dict(t.truths) if which == "habs" else None,
        )


def measure_case(c: Case, settings: Settings, readings: Mapping[str, str]) -> dict[str, Any]:
    reads = read_twice(c.points, c.pin, c.box, c.shift, c.structure, settings)
    row = {"set": c.set, "split": split_of(c.name), **house_row(reads, c.truth)}
    if reads is None:
        return row
    if c.set == "coverage":
        row["truth"] = {"reading": readings.get(c.name), "stored_kept": c.stored_kept}
    if c.drawings is not None:
        row["truth"] = {
            "first": fk.against_drawings(fk.describe(reads.first), c.drawings),
            "kept": fk.against_drawings(fk.describe(reads.kept), c.drawings),
        }
    return row


def run_measure(args: argparse.Namespace) -> int:
    if args.split != "dev" and not frozen_ok(args.root):
        print("refused: the held-out half is read only after `freeze`")
        return 2
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    readings = dsc.readings_159()
    houses: dict[str, Any] = {}
    for which in args.sets:
        for c in cases(which, args, args.split):
            row = measure_case(c, settings, readings)
            houses[c.name] = row
            ok = row.get("kept") is None or row["same_as_product"]
            rec.case(
                f"{which} {c.name}",
                "passed" if ok else "failed",
                detail={
                    "fires": row.get("fires"),
                    "label": None if row.get("kept") is None else label(row),
                },
            )
            print(f"{which} {c.name}: {'no kept read' if row.get('kept') is None else label(row)}")
    doc = {
        "rule_sha256": rule_hash(),
        "split": args.split,
        "sets": list(args.sets),
        "houses": houses,
        "same_as_product": all(
            r["same_as_product"] for r in houses.values() if r.get("kept") is not None
        ),
    }
    _write(args.out / "houses.json", doc)
    rec.finish(
        {
            "houses": len(houses),
            "kept_read": sum(1 for r in houses.values() if r.get("kept") is not None),
            "fires": sum(1 for r in houses.values() if r.get("fires")),
        }
    )
    return 0


# ------------------------------------------------------------------ planted footprints


def cut_short(structure: Mapping[str, Any], pin: tuple[float, float], by: float) -> dict[str, Any]:
    """``structure`` with its outline cut short by ``by`` of its length from one end of its
    long direction (the end with the larger coordinate along it), and its area to match: a
    footprint drawn before that end was built."""
    lon, lat = pin
    ring = np.asarray(dsc.local(structure["outline"], lon, lat), dtype=np.float64)
    centred = ring - ring.mean(axis=0)
    _, _, axes = np.linalg.svd(centred, full_matrices=False)
    along = centred @ axes[0]
    line = float(along.max() - by * (along.max() - along.min()))
    kept: list[tuple[float, float]] = []
    for k in range(len(ring)):
        p, q = ring[k], ring[(k + 1) % len(ring)]
        a, b = float(along[k]), float(along[(k + 1) % len(ring)])
        if a <= line:
            kept.append((float(p[0]), float(p[1])))
        if (a <= line) != (b <= line):
            t = (line - a) / (b - a)
            cross = p + t * (q - p)
            kept.append((float(cross[0]), float(cross[1])))
    return {
        **structure,
        "outline": dsc.lonlat(kept, lon, lat),
        # A ring drawn clockwise has a negative signed area.
        "area_m2": abs(shell.ring_area(kept)),
    }


def plantable(c: Case, row: Mapping[str, Any]) -> bool:
    """A coverage house whose first read section 159 read as fitting and the product does not
    keep: all of its first roof is its own."""
    truth = row.get("truth") or {}
    return (
        c.set == "coverage"
        and row.get("kept") is not None
        and not row["fires"]
        and truth.get("reading") == "fits"
        and truth.get("stored_kept") is False
    )


def run_planted(args: argparse.Namespace) -> int:
    if args.split != "dev" and not frozen_ok(args.root):
        print("refused: the held-out half is read only after `freeze`")
        return 2
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    readings = dsc.readings_159()
    houses: dict[str, Any] = {}
    for c in cases("coverage", args, args.split):
        plain = measure_case(c, settings, readings)
        if not plantable(c, plain) or c.structure is None:
            continue
        for by in CUTS:
            short = cut_short(c.structure, c.pin, by)
            reads = read_twice(c.points, c.pin, c.box, c.shift, short, settings)
            row = {
                "set": "coverage",
                "split": split_of(c.name),
                "planted": by,
                **house_row(reads),
                "truth": plain["truth"],
            }
            houses[f"{c.name}@{by:g}"] = row
            rec.case(
                f"planted {c.name} cut {by:g}",
                "passed" if row.get("kept") is not None else "failed",
                detail={"fires": row.get("fires")},
            )
        print(f"planted {c.name}")
    _write(
        args.out / "houses.json",
        {"rule_sha256": rule_hash(), "split": args.split, "planted": list(CUTS), "houses": houses},
    )
    rec.finish({"planted": len(houses)})
    return 0


# ------------------------------------------------------------------ freeze


def run_freeze(args: argparse.Namespace) -> int:
    path = args.root / "frozen.json"
    if path.is_file():
        print(f"already frozen: {path}")
        return 2
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "evals/keep_left_out.py", "basis/geo/shell.py"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if dirty:
        print("refused: commit evals/keep_left_out.py and basis/geo/shell.py before freezing")
        return 2
    _write(path, {"rule": RULE, "rule_sha256": rule_hash(), "commit": sha})
    print(f"frozen at {sha[:8]}: {path}")
    return 0


# ------------------------------------------------------------------ score

#: The groups a rule is counted over: a name and the rows it holds.
GROUPS: Final = (
    "fired dev",
    "fired held",
    "forced county dev",
    "forced county held",
    "planted dev",
    "planted held",
)


def group_of(row: Mapping[str, Any]) -> str | None:
    if row.get("kept") is None:
        return None
    if row.get("planted"):
        return f"planted {row['split']}"
    if row["fires"]:
        return f"fired {row['split']}" if row["set"] in ("coverage", "fairfax") else None
    if row["set"] == "fairfax":
        return f"forced county {row['split']}"
    return None


def tally(rows: Mapping[str, Mapping[str, Any]], name: str) -> dict[str, dict[str, list[str]]]:
    """Per group, the houses candidate ``name`` flags and does not flag, by their answer."""
    out: dict[str, dict[str, list[str]]] = {
        g: {f"{a} {b}": [] for a in ("wrong", "good", "unknown") for b in ("flagged", "not")}
        for g in GROUPS
    }
    for house, row in sorted(rows.items()):
        group = group_of(row)
        if group is None:
            continue
        hit = flags(name, derived(row.get("left_out")), row.get("ratio"))
        out[group][f"{label(row)} {'flagged' if hit else 'not'}"].append(house)
    return out


def _share(a: int, b: int) -> float | None:
    return a / b if b else None


def verdict(counts: Mapping[str, Mapping[str, Sequence[str]]]) -> dict[str, Any]:
    """Whether a rule passes :data:`RULE` ``adopt`` in each half, and its margin overall."""
    line = RULE["adopt"]
    halves: dict[str, Any] = {}
    wrong_hit = wrong_all = good_hit = good_all = 0
    for half in ("dev", "held"):
        c = counts[f"fired {half}"]
        wf, wn = len(c["wrong flagged"]), len(c["wrong not"])
        gf, gn = len(c["good flagged"]), len(c["good not"])
        enough = wf + wn >= line["min_wrong"] and gf + gn >= line["min_good"]
        caught, alarm = _share(wf, wf + wn), _share(gf, gf + gn)
        halves[half] = {
            "wrong": [wf, wf + wn],
            "good": [gf, gf + gn],
            "enough": enough,
            "passes": bool(
                enough
                and caught is not None
                and alarm is not None
                and caught >= line["min_wrong_flagged"]
                and alarm <= line["max_good_flagged"]
            ),
        }
        wrong_hit, wrong_all = wrong_hit + wf, wrong_all + wf + wn
        good_hit, good_all = good_hit + gf, good_all + gf + gn
    caught, alarm = _share(wrong_hit, wrong_all), _share(good_hit, good_all)
    return {
        "halves": halves,
        "passes": all(h["passes"] for h in halves.values()),
        "margin": None if caught is None or alarm is None else caught - alarm,
    }


def pick(verdicts: Mapping[str, Mapping[str, Any]]) -> str | None:
    """The rule :data:`RULE` ``pick`` adopts, or ``None``."""
    best: str | None = None
    for name in CANDIDATES:
        v = verdicts[name]
        if name == "any" or not v["passes"] or v["margin"] is None:
            continue
        if best is None or v["margin"] > verdicts[best]["margin"]:
            best = name
    return best


def _names(houses: Sequence[str]) -> str:
    return ", ".join(houses) if houses else "none"


def _cell(c: Mapping[str, Sequence[str]], answer: str) -> str:
    hit, total = len(c[f"{answer} flagged"]), len(c[f"{answer} flagged"]) + len(c[f"{answer} not"])
    return f"{hit} of {total}"


def markdown(doc: Mapping[str, Any]) -> str:
    lines = [f"# {COMPONENT} {VERSION}: what the kept read leaves out", ""]
    lines += [
        f"Frozen rule {doc['rule_sha256'][:12]}; halves read: {', '.join(doc['halves'])}.",
        "",
    ]
    for group in GROUPS:
        lines += [f"## {group}", "", "| rule | wrong flagged | good flagged | no answer flagged |"]
        lines += ["|---|---|---|---|"]
        for name in CANDIDATES:
            c = doc["tally"][name][group]
            lines.append(
                f"| `{name}` | {_cell(c, 'wrong')} | {_cell(c, 'good')} | {_cell(c, 'unknown')} |"
            )
        lines.append("")
    lines += ["## the houses, rule by rule (fired)", ""]
    for name in CANDIDATES:
        for half in ("dev", "held"):
            c = doc["tally"][name][f"fired {half}"]
            lines.append(
                f"* `{name}` {half}: wrong flagged {_names(c['wrong flagged'])}; wrong missed "
                f"{_names(c['wrong not'])}; good flagged {_names(c['good flagged'])}; good left "
                f"alone {_names(c['good not'])}"
            )
    lines += [
        "",
        "## the line",
        "",
        "| rule | dev | held | passes | margin |",
        "|---|---|---|---|---|",
    ]
    for name in CANDIDATES:
        v = doc["verdicts"][name]
        cells = []
        for half in ("dev", "held"):
            h = v["halves"][half]
            cells.append(
                f"wrong {h['wrong'][0]}/{h['wrong'][1]}, good {h['good'][0]}/{h['good'][1]}"
                + ("" if h["enough"] else " (too few)")
            )
        margin = "n/a" if v["margin"] is None else f"{v['margin']:+.2f}"
        lines.append(
            f"| `{name}` | {cells[0]} | {cells[1]} | {'yes' if v['passes'] else 'no'} | {margin} |"
        )
    lines += ["", f"Adopted: {doc['adopted'] or 'none'}.", ""]
    return "\n".join(lines)


def score_rows(rows: Mapping[str, Mapping[str, Any]], halves: Sequence[str]) -> dict[str, Any]:
    counts = {name: tally(rows, name) for name in CANDIDATES}
    verdicts = {name: verdict(counts[name]) for name in CANDIDATES}
    return {
        "rule_sha256": rule_hash(),
        "halves": sorted(halves),
        "tally": counts,
        "verdicts": verdicts,
        # Nothing is adopted on one half alone.
        "adopted": pick(verdicts) if set(halves) == {"dev", "held"} else None,
        "labels": {house: label(row) for house, row in sorted(rows.items()) if group_of(row)},
        "groups": {house: group_of(row) for house, row in sorted(rows.items()) if group_of(row)},
        "derived": {
            house: {"ratio": row.get("ratio"), **(derived(row.get("left_out")) or {})}
            for house, row in sorted(rows.items())
            if group_of(row)
        },
    }


def run_score(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rows: dict[str, Any] = {}
    halves: set[str] = set()
    for run in args.runs:
        doc = _read(Path(run) / "houses.json")
        rec.input(Path(run).name, Path(run) / "houses.json")
        if doc["rule_sha256"] != rule_hash():
            print(f"refused: {run} was measured under another rule")
            rec.finish({"refused": str(run)})
            return 2
        if doc["split"] != "dev" and not frozen_ok(args.root):
            print("refused: the held-out half is scored only after `freeze`")
            rec.finish({"refused": str(run)})
            return 2
        halves.update(("dev", "held") if doc["split"] == "all" else (doc["split"],))
        clash = set(rows) & set(doc["houses"])
        if clash:
            print(f"refused: {sorted(clash)[:3]} are in two runs")
            rec.finish({"refused": str(run)})
            return 2
        rows.update(doc["houses"])
    out = score_rows(rows, sorted(halves))
    _write(args.out / "score.json", out)
    (args.out / TABLES).write_text(markdown(out), encoding="utf-8")
    for name in CANDIDATES:
        rec.case(name, "passed" if out["verdicts"][name]["passes"] else "failed")
    rec.finish({"adopted": out["adopted"], "houses": len(out["labels"])})
    print(f"adopted: {out['adopted'] or 'none'}")
    return 0


# ------------------------------------------------------------------ a picture


def picture(c: Case, reads: Reads, out: Path) -> Path:
    """The house's stored overhead picture where there is one (left), and the same with the
    roof points the kept read keeps (blue) and leaves out (red), the footprint on record
    (yellow), the kept read's outline (white) and a county's outline (green). North up."""
    from PIL import Image, ImageDraw

    lon, lat = c.pin
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    seen_a, seen_b = reads.first_seen, reads.kept_seen
    assert seen_a.east is not None and seen_a.north is not None
    assert seen_a.building is not None and seen_b.building is not None
    lost, stays = reads.lost, seen_b.building
    both = seen_a.building | stays
    pad = 12.0
    west, east = float(seen_a.east[both].min() - pad), float(seen_a.east[both].max() + pad)
    south, north = float(seen_a.north[both].min() - pad), float(seen_a.north[both].max() + pad)
    span = max(east - west, north - south)
    side = 760
    scale = side / span
    meta = VIEWS / c.name / "view.json"
    if c.set == "coverage" and meta.is_file():
        view = _read(meta)
        xmin, ymin, xmax, ymax = view["bbox"]
        img = Image.open(VIEWS / c.name / view["file"]).convert("RGB")
        px = img.size[0] / (xmax - xmin), img.size[1] / (ymax - ymin)
        left = (cx + west / k - xmin) * px[0]
        top = (ymax - (cy + (south + span) / k)) * px[1]
        crop = img.crop(
            (int(left), int(top), int(left + span / k * px[0]) + 1, int(top + span / k * px[1]) + 1)
        )
        back = crop.resize((side, side), Image.Resampling.BICUBIC)
        source = str(view.get("source"))
    else:
        back = Image.new("RGB", (side, side), (0, 0, 0))
        source = "none stored"
    sheet = Image.new("RGB", (side * 2 + 10, side + 44), (0, 0, 0))
    sheet.paste(back, (0, 0))
    sheet.paste(back, (side + 10, 0))
    pen = ImageDraw.Draw(sheet)

    def at(x: float, y: float, off: float) -> tuple[float, float]:
        return ((x - west) * scale + off, (south + span - y) * scale)

    for i in np.nonzero(stays)[0]:
        x, y = at(float(seen_a.east[i]), float(seen_a.north[i]), side + 10)
        pen.ellipse([x - 2, y - 2, x + 2, y + 2], fill=(60, 200, 255))
    for i in np.nonzero(lost)[0]:
        x, y = at(float(seen_a.east[i]), float(seen_a.north[i]), side + 10)
        pen.ellipse([x - 3, y - 3, x + 3, y + 3], fill=(255, 40, 40))

    def line(ring: Sequence[Sequence[float]], colour: str) -> None:
        if len(ring) >= 3:
            for off in (0.0, side + 10.0):
                closed = [*ring, ring[0]]
                pen.line([at(float(x), float(y), off) for x, y in closed], fill=colour, width=2)

    foot = (c.structure or {}).get("outline") or []
    line(dsc.local(foot, lon, lat) if len(foot) >= 3 else [], "yellow")
    line(list(reads.kept.roof_outline_m), "white")
    line(list(c.truth or []), "lime")
    words = (
        f"{c.name}: left the overhead picture ({source}); right the roof points kept (blue) and "
        f"left out (red, {int(lost.sum())}); yellow the footprint on record; white the kept "
        "outline; green a county's outline; north up"
    )
    pen.text((8, side + 8), words, fill="white")
    path = out / "pictures" / f"{c.name}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)
    return path


def run_picture(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    made = 0
    for which in args.sets:
        for c in cases(which, args, "all"):
            if c.name not in args.house:
                continue
            if split_of(c.name) != "dev" and not frozen_ok(args.root):
                print(f"refused: {c.name} is held out until `freeze`")
                continue
            reads = read_twice(c.points, c.pin, c.box, c.shift, c.structure, settings)
            if reads is None:
                rec.case(c.name, "failed", detail={"why": "no kept read"})
                continue
            path = picture(c, reads, args.out)
            rec.case(c.name, "passed", detail={"picture": path.name})
            made += 1
            print(path)
    rec.finish({"pictures": made})
    return 0


# ------------------------------------------------------------------ compare


def run_compare(args: argparse.Namespace) -> int:
    a, b = (_read(Path(p) / args.file) for p in args.runs)
    same = a == b
    print(
        f"{args.file}: {'the same' if same else 'DIFFERENT'} in {args.runs[0]} and {args.runs[1]}"
    )
    return 0 if same else 1


# ------------------------------------------------------------------ the product's mark

#: The candidate the frozen rule adopted (EVAL_REPORT 202.7): the product's mark
#: (``GEO_SHELL_KEEP_LEFT_OUT=flag``, :func:`basis.geo.shell.left_out_marked`) must be it.
ADOPTED: Final = "part"


def _without_left_out(note: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return None if note is None else {k: v for k, v in note.items() if k != "left_out"}


def product_case(c: Case, settings: Settings, row: Mapping[str, Any]) -> dict[str, Any]:
    """One house through the product's own keep step with ``GEO_SHELL_KEEP_LEFT_OUT`` off and
    on, against ``row`` (what ``measure`` stored of it): off must be the read it was, on must
    be the same shell with the harness's measures and the adopted candidate's mark."""
    how = {"shift_m": c.shift, **dsc.product_how(settings, OUTLINE)}

    def keep(left: shell.KeepLeftOut) -> shell.Kept:
        return shell.derive_kept(
            c.points,
            c.pin[0],
            c.pin[1],
            c.box,
            c.structure,
            when=settings.geo_shell_keep,
            by=settings.geo_shell_keep_by,
            left=left,
            **how,
        )

    off, on = keep("off"), keep("flag")
    out: dict[str, Any] = {
        "fires": on.note is not None,
        "fires_as_measured": (on.note is not None) == bool(row.get("fires")),
        "off_has_no_member": off.note is None or "left_out" not in off.note,
        "same_shell": shell.as_record(off.shell) == shell.as_record(on.shell),
        "same_note_but_for_it": _without_left_out(on.note) == off.note,
    }
    if on.note is not None:
        left = on.note.get("left_out")
        measures = (
            {k: v for k, v in left.items() if k not in ("marked", "rule")}
            if isinstance(left, Mapping)
            else None
        )
        out["same_measures"] = measures == row.get("left_out")
        out["marked"] = None if not isinstance(left, Mapping) else left.get("marked")
        out["rule_marks"] = flags(ADOPTED, derived(row.get("left_out")), row.get("ratio"))
    out["ok"] = (
        out["fires_as_measured"]
        and out["off_has_no_member"]
        and out["same_shell"]
        and out["same_note_but_for_it"]
        and (
            on.note is None
            or (out["same_measures"] and out["marked"] is not None)
            and out["marked"] == out["rule_marks"]
        )
    )
    return out


def run_product(args: argparse.Namespace) -> int:
    """Every measured house through the product's keep step with the setting off and on."""
    rows: dict[str, Any] = {}
    for run in args.runs:
        doc = _read(Path(run) / "houses.json")
        if doc["rule_sha256"] != rule_hash():
            print(f"refused: {run} was measured under another rule")
            return 2
        if doc["split"] != "dev" and not frozen_ok(args.root):
            print("refused: the held-out half is read only after `freeze`")
            return 2
        rows.update({k: v for k, v in doc["houses"].items() if not v.get("planted")})
    if not rows:
        print("product needs --runs: the measure runs to check against")
        return 2
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    houses: dict[str, Any] = {}
    for which in args.sets:
        for c in cases(which, args, "all"):
            if c.name not in rows:
                continue
            got = product_case(c, settings, rows[c.name])
            houses[c.name] = got
            rec.case(f"{which} {c.name}", "passed" if got["ok"] else "failed", detail=got)
            print(f"{which} {c.name}: {'ok' if got['ok'] else 'DIFFERENT'}")
    missing = sorted(set(rows) - set(houses))
    doc = {
        "rule_sha256": rule_hash(),
        "adopted": ADOPTED,
        "product_rule": dict(shell.LEFT_OUT_PART),
        "houses": houses,
        "not_read": missing,
        "all_ok": not missing and all(h["ok"] for h in houses.values()),
        "fires": sorted(k for k, h in houses.items() if h["fires"]),
        "marked": sorted(k for k, h in houses.items() if h.get("marked")),
    }
    _write(args.out / "product.json", doc)
    rec.finish(
        {
            "houses": len(houses),
            "fires": len(doc["fires"]),
            "marked": len(doc["marked"]),
            "all_ok": doc["all_ok"],
        }
    )
    print(
        f"{len(houses)} houses, {len(doc['fires'])} kept, {len(doc['marked'])} marked; "
        f"the product is the harness on every house: {doc['all_ok']}"
    )
    return 0 if doc["all_ok"] else 1


# ------------------------------------------------------------------ the command


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument(
        "stage",
        choices=("measure", "planted", "freeze", "score", "picture", "compare", "product"),
    )
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--root", type=Path, default=ROOT, help="where frozen.json is kept")
    p.add_argument("--split", choices=("dev", "held", "all"), default="dev")
    p.add_argument("--sets", nargs="+", choices=SETS, default=list(SETS))
    p.add_argument("--runs", nargs="+", default=[], help="score, compare: run folders")
    p.add_argument("--house", nargs="+", default=[], help="picture: the houses")
    p.add_argument("--file", default="houses.json", help="compare: the file compared")
    p.add_argument("--keep-run", type=Path, default=KEEP_RUN, help="section 154's footprints")
    p.add_argument("--fairfax", type=Path, default=DATA / "site_truth" / "lidar")
    p.add_argument("--fairfax-truth", type=Path, default=st.FIXTURES)
    p.add_argument("--habs", type=Path, default=DATA / "measure_truth" / "geo")
    p.add_argument("--habs-truth", type=Path, default=mt.FIXTURES)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "freeze":
        return run_freeze(args)
    if args.stage == "compare":
        if len(args.runs) != 2:
            print("compare takes two run folders")
            return 2
        return run_compare(args)
    if args.out is None:
        print(f"{args.stage} needs --out")
        return 2
    try:
        if args.stage == "measure":
            return run_measure(args)
        if args.stage == "planted":
            return run_planted(args)
        if args.stage == "score":
            return run_score(args)
        if args.stage == "product":
            return run_product(args)
        return run_picture(args)
    except BaseException as exc:
        record.finish_pending(args, exit_code=None, error=exc)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
