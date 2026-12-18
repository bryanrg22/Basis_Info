"""``python -m evals.counts_from_sides``: window and door counts from the photos of each side of
the building, every candidate rule side by side (EVAL_REPORT 191). No model is called and
nothing is paid: every count is a stored reading.

Today a window or door row's quantity is the room step's count for each outside photo group,
the groups added (``COUNTED_ITEMS=once`` then takes the larger of that sum and the rooms'
count, EVAL_REPORT 123). One wall photographed in two groups is counted twice, and a wall
shown only in a group named for a meter or a parking lot is counted from that group. Section
180 ties an outside group to one side of the building by its name; this harness asks how one
side's photos should become that side's count, and scores each answer against what the
building has.

**The rules** (:data:`RULES`), each applied per reading:

``every photo added``
    Every outside photo's own count added, tied to a side or not: today's sum when every
    photo is its own group (an upload of ``IMG_1234`` files). The upper bound of today.
``today (outside groups added)``
    Recorded runs only: the room step's count of each outside group, every group added (what
    ``COUNTED_ITEMS=once`` sums from outside today, :mod:`evals.outside_views`'s first rule).
``room step per side group``
    Recorded runs only: the same counts, only the groups whose names tie to a side (section
    121's "elevation views only"). One group per side, so it is the room step's own count of
    the side's photos.
``side max``
    Per side, the largest count of any one photo of it; photos tied to no side are left out;
    the sides added. One photo cannot show more of a wall than the wall has, so on a perfect
    reader this is a floor that is exact whenever one photo shows the whole side.
``side median``
    Per side, the median of its photos' counts (half up), the sides added.
``side union by position``
    Per side, each photo's openings placed on the wall made square by its four corners
    (section 187.2: four points of a known rectangle fix the homography; no lens), the same
    opening on two photos matched when their centres are within ``max(1.5 ft, half its
    width)`` (:data:`evals.measure_facades.MATCH_FT`, section 109's opening match), and the
    distinct openings counted. A photo with no placed wall cannot be placed: its count is a
    floor on the side's (the side counts at least that photo's count).

A rule never fills a side that has no photo: such a side is reported as missing, and its
truth is scored as missed (rule (f) of the brief; :mod:`basis.domain.opening_sides`).

**The readings.** The client study (one house, four named sides, 13 outside photos): the
verified per-photo boxes (``detection_boxes_v1.json``), the live run's own per-photo rows,
and stored per-photo answers (``predictions/<run>/photo_counts.json``, every repeat); the
recorded runs' outside groups for the two group rules. The HABS walls with measured drawings
(section 157's set; :mod:`evals.measure_facade_truth`): the engineer's recorded corners and
openings and the models' recorded corner answers (section 109's ``m3_outcomes.json``), one
reading per source and repeat. A HABS placing is one wall's openings on one photo, so a
corner photo of two walls is two placings, each tied to its own wall: the tie is perfect
there by construction.

**The scores.** Per side and per house, against the truth's count (or range, where the truth
is a range: inside it is exact, and the error is the distance to the nearer bound): exact,
mean absolute error, over and under. Dollars: each label's error times its unit price (given
with ``--unit-price``), as a percentage of the truth's window and door dollars.

Run from ``backEnd/``::

    uv run python -m evals.counts_from_sides --dry-run
    uv run python -m evals.counts_from_sides --out DIR --client-truth LABELS \\
        --boxes FILE --photo-rows FILE --predictions NAME=DIR ... \\
        --recorded NAME=EXPORT ... --clicks DIR --replay M3RUN --unit-price window=...
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final

from basis.domain import opening_sides as os_
from basis.domain.takeoffs import takeoff_key
from basis.geo import photo_walls as pw
from basis.vision.rooms import name_hint
from evals import record
from evals.counted_items import counted_rows
from evals.measure_facades import MATCH_FT, Draft

COMPONENT: Final = "counts_from_sides"
VERSION: Final = "v1"

KINDS: Final[tuple[str, ...]] = os_.KINDS
# The labels of a row, by kind (the takeoff key of the label).
KIND_OF: Final[dict[str, str]] = {
    "window": "window",
    "exterior_door": "door",
    "door": "door",
    "garage_door": "garage",
    "garage": "garage",
}

EVERY: Final = "every photo added"
TODAY: Final = "today (outside groups added)"
GROUPS: Final = "room step per side group"
MAX: Final = "side max"
MEDIAN: Final = "side median"
UNION: Final = "side union by position"
PHOTO_RULES: Final[tuple[str, ...]] = (EVERY, MAX, MEDIAN, UNION)
GROUP_RULES: Final[tuple[str, ...]] = (TODAY, GROUPS)
RULES: Final[tuple[str, ...]] = (TODAY, GROUPS, EVERY, MAX, MEDIAN, UNION)


# --------------------------------------------------------------------------- the readings


@dataclass(frozen=True, slots=True)
class Placed:
    """One opening on a wall made square: its kind, its centre and width as fractions of the
    wall's length and height (0 at the left grade corner)."""

    kind: str
    u: float
    v: float
    width: float


@dataclass(frozen=True, slots=True)
class PhotoRead:
    """One photo's counts in one reading. ``side``: the side its group's name ties to, None
    for a photo tied to none. ``placed``: its openings on the squared wall, None when no wall
    was placed on it."""

    photo: str
    group: str
    side: str | None
    counts: dict[str, int]
    placed: tuple[Placed, ...] | None = None


@dataclass(frozen=True, slots=True)
class Reading:
    """Every outside photo of one house in one reading."""

    name: str  # the reader and repeat
    source: str  # the family of readings it belongs to (for the tables)
    house: str
    photos: tuple[PhotoRead, ...] = ()
    # Recorded runs only: the room step's count of each outside group, and the group's side.
    groups: tuple[tuple[str, str | None, dict[str, int]], ...] = ()
    # The kinds the reading read (None: every kind). The verified boxes read only the labels
    # verified on the photographs: a kind not verified is no reading of 0.
    kinds: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class Truth:
    """What one house has: per side and for the property, per kind, the count's range."""

    house: str
    sides: dict[str, dict[str, tuple[int, int]]]
    property: dict[str, tuple[int, int]]
    # A side length and height in feet for the union rule's tolerance (HABS: the drawing).
    size_ft: dict[str, tuple[float, float]] = field(default_factory=dict)


# --------------------------------------------------------------------------- the rules


def side_counts(
    photos: Sequence[PhotoRead],
    rule: str,
    kind: str,
    size_ft: Mapping[str, tuple[float, float]] | None = None,
) -> dict[str, int]:
    """One kind's count per side under one photo rule (the sides the photos tie to)."""
    by_side: dict[str, list[PhotoRead]] = {}
    for photo in photos:
        if photo.side is not None:
            by_side.setdefault(photo.side, []).append(photo)
    out: dict[str, int] = {}
    for side, shown in by_side.items():
        counts = [p.counts.get(kind, 0) for p in shown]
        if rule == MAX:
            out[side] = os_.side_max(counts)
        elif rule == MEDIAN:
            out[side] = os_.side_median(counts)
        elif rule == UNION:
            length, height = (size_ft or {}).get(side, (0.0, 0.0))
            out[side] = union_count(shown, kind, length, height)
        else:
            raise ValueError(rule)
    return out


def union_count(photos: Sequence[PhotoRead], kind: str, length_ft: float, height_ft: float) -> int:
    """The distinct openings of ``kind`` on one side: each placed photo's openings matched to
    the openings already kept (centres within ``max(MATCH_FT, half the width)``, nearest
    first, one to one per photo), the rest added; a photo with no wall placed counts as a
    floor. With no length known the tolerance is half the opening's width alone."""
    kept: list[Placed] = []
    floor = 0
    for photo in photos:
        if photo.placed is None:
            floor = max(floor, photo.counts.get(kind, 0))
            continue
        mine = [o for o in photo.placed if o.kind == kind]
        pairs: list[tuple[float, int, int]] = []
        for i, o in enumerate(mine):
            for j, k in enumerate(kept):
                dx = (o.u - k.u) * (length_ft or 1.0)
                dy = (o.v - k.v) * (height_ft or 1.0)
                half = max(o.width, k.width) * (length_ft or 1.0) / 2
                tol = max(MATCH_FT, half) if length_ft else half
                d = math.hypot(dx, dy)
                if d <= tol:
                    pairs.append((d, i, j))
        used_i: set[int] = set()
        used_j: set[int] = set()
        for _, i, j in sorted(pairs):
            if i in used_i or j in used_j:
                continue
            used_i.add(i)
            used_j.add(j)
        kept.extend(o for i, o in enumerate(mine) if i not in used_i)
    return max(len(kept), floor)


def photo_rule(reading: Reading, rule: str, kind: str, truth: Truth) -> dict[str, int] | int:
    """A photo rule's count: per side, or (``every photo added``) one number."""
    if rule == EVERY:
        return sum(p.counts.get(kind, 0) for p in reading.photos)
    return side_counts(reading.photos, rule, kind, truth.size_ft)


def group_rule(reading: Reading, rule: str, kind: str) -> dict[str, int] | int:
    """A group rule's count on a recorded run: every outside group added, or per side."""
    if rule == TODAY:
        return sum(c.get(kind, 0) for _, _, c in reading.groups)
    out: dict[str, int] = {}
    for _, side, counts in reading.groups:
        if side is not None:
            out[side] = out.get(side, 0) + counts.get(kind, 0)
    return out


# --------------------------------------------------------------------------- scoring


def off(count: int, bounds: tuple[int, int]) -> int:
    """Signed distance from a range (0 inside it)."""
    low, high = bounds
    return count - high if count > high else count - low if count < low else 0


@dataclass(frozen=True, slots=True)
class Scored:
    """One reading, one rule, one kind: every side's and the property's error."""

    reading: str
    source: str
    house: str
    rule: str
    kind: str
    sides: dict[str, tuple[int | None, int]]  # side: (count or None when missing, error)
    property_count: int
    property_error: int
    multi_photo_sides: tuple[str, ...]  # sides with two or more photos in the reading
    # The property's count against the sides' ranges added (None when the truth has no side
    # ranges for the kind): on the client the two truths are one labeller's two counts, and
    # they disagree (26 to 36 for the property, 32 to 36 for the sides added).
    sides_total_error: int | None = None


def score(reading: Reading, rule: str, kind: str, truth: Truth) -> Scored | None:
    """One reading under one rule for one kind, or None when the rule does not apply to the
    reading (a group rule on per-photo readings and the reverse) or the kind is not one the
    reading read."""
    if reading.kinds is not None and kind not in reading.kinds:
        return None
    if rule in GROUP_RULES:
        if not reading.groups:
            return None
        got = group_rule(reading, rule, kind)
    else:
        if not reading.photos:
            return None
        if rule == UNION and not any(p.placed is not None for p in reading.photos):
            # No wall placed on any photo: the rule has nothing to place (its floor would
            # repeat the side max), so it is not scored on this reading.
            return None
        got = photo_rule(reading, rule, kind, truth)
    sides: dict[str, tuple[int | None, int]] = {}
    if isinstance(got, dict):
        for side, bounds in truth.sides.items():
            if kind not in bounds:
                continue
            count = got.get(side)
            # A side no photo shows: nothing counted, never a filled number (rule (f)).
            sides[side] = (count, off(count or 0, bounds[kind]))
        total = sum(got.values())
    else:
        total = got
    prop = truth.property.get(kind)
    side_bounds = [b[kind] for b in truth.sides.values() if kind in b]
    sides_total = (
        (sum(lo for lo, _ in side_bounds), sum(hi for _, hi in side_bounds))
        if side_bounds
        else None
    )
    multi = tuple(
        sorted(
            s
            for s in {p.side for p in reading.photos if p.side is not None}
            if sum(1 for p in reading.photos if p.side == s) > 1
        )
    )
    return Scored(
        reading.name,
        reading.source,
        reading.house,
        rule,
        kind,
        sides,
        total,
        off(total, prop) if prop is not None else 0,
        multi,
        off(total, sides_total) if sides_total is not None else None,
    )


def summary(
    scored: Sequence[Scored],
    unit: Mapping[str, float],
    truths: Mapping[str, Truth],
    only_multi: bool = False,
) -> dict[str, Any]:
    """Pooled scores of a set of (reading, kind) results under one rule."""
    side_errors: list[int] = []
    missing = 0
    for s in scored:
        for side, (count, error) in s.sides.items():
            if only_multi and side not in s.multi_photo_sides:
                continue
            side_errors.append(error)
            missing += count is None
    houses = [s.property_error for s in scored if s.kind in truths[s.house].property]
    dollars: dict[tuple[str, str], list[float]] = {}
    for s in scored:
        if s.kind not in truths[s.house].property or s.kind not in unit:
            continue
        dollars.setdefault((s.reading, s.house), []).append(abs(s.property_error) * unit[s.kind])
    bases: dict[tuple[str, str], float] = {}
    for reading, house in dollars:
        prop = truths[house].property
        bases[(reading, house)] = sum(
            (prop[k][0] + prop[k][1]) / 2 * unit[k] for k in prop if k in unit
        )
    dollar_pct = [sum(v) / bases[key] * 100 for key, v in dollars.items() if bases.get(key, 0) > 0]
    added = [s.sides_total_error for s in scored if s.sides_total_error is not None]
    return {
        "sides": len(side_errors),
        "sides_exact": sum(1 for e in side_errors if e == 0),
        "sides_mae": round(statistics.fmean(abs(e) for e in side_errors), 2)
        if side_errors
        else None,
        "sides_over": sum(1 for e in side_errors if e > 0),
        "sides_under": sum(1 for e in side_errors if e < 0),
        "sides_missing": missing,
        "houses": len(houses),
        "houses_exact": sum(1 for e in houses if e == 0),
        "houses_mae": round(statistics.fmean(abs(e) for e in houses), 2) if houses else None,
        "houses_over": sum(1 for e in houses if e > 0),
        "houses_under": sum(1 for e in houses if e < 0),
        "dollar_error_pct": round(statistics.fmean(dollar_pct), 1) if dollar_pct else None,
        "sides_added": len(added),
        "sides_added_exact": sum(1 for e in added if e == 0),
        "sides_added_mae": round(statistics.fmean(abs(e) for e in added), 2) if added else None,
        "sides_added_over": sum(1 for e in added if e > 0),
        "sides_added_under": sum(1 for e in added if e < 0),
    }


def disagreements(scored: Sequence[Scored]) -> list[dict[str, Any]]:
    """Every (reading, kind, side) where the photo rules give different counts."""
    by: dict[tuple[str, str, str], dict[str, int | None]] = {}
    for s in scored:
        if s.rule not in (MAX, MEDIAN, UNION, GROUPS):
            continue
        for side, (count, _) in s.sides.items():
            by.setdefault((s.reading, s.kind, side), {})[s.rule] = count
    out = []
    for (reading, kind, side), counts in sorted(by.items()):
        values = {v for r, v in counts.items() if r in (MAX, MEDIAN, UNION)}
        if len(values) > 1:
            out.append({"reading": reading, "kind": kind, "side": side, "counts": counts})
    return out


# --------------------------------------------------------------------------- loading


def _homography(src: Sequence[tuple[float, float]], dst: Sequence[tuple[float, float]]) -> Any:
    """The 3 x 3 homography taking four image points to four plane points (the DLT)."""
    import numpy as np

    rows = []
    for (x, y), (u, v) in zip(src, dst, strict=True):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y, -u])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y, -v])
    _, _, vt = np.linalg.svd(np.asarray(rows, dtype=float))
    return vt[-1].reshape(3, 3)


def _apply(h: Any, x: float, y: float) -> tuple[float, float]:
    px, py, pw_ = h @ [x, y, 1.0]
    return float(px / pw_), float(py / pw_)


def squared(draft: Draft) -> tuple[Placed, ...] | None:
    """A draft's openings on its wall made square (fractions of the wall), or None when no
    wall was placed."""
    if draft.wall is None:
        return None
    h = _homography(draft.wall.points(), [(0, 0), (1, 0), (1, 1), (0, 1)])
    out = []
    for o in draft.openings:
        pts = [_apply(h, x, y) for x, y in o.quad.points()]
        u = sum(p[0] for p in pts) / 4
        v = sum(p[1] for p in pts) / 4
        width = ((pts[1][0] - pts[0][0]) + (pts[2][0] - pts[3][0])) / 2
        out.append(Placed(KIND_OF.get(o.kind, o.kind), u, v, abs(width)))
    return tuple(out)


def draft_counts(draft: Draft) -> dict[str, int]:
    out: dict[str, int] = {}
    for o in draft.openings:
        kind = KIND_OF.get(o.kind, o.kind)
        out[kind] = out.get(kind, 0) + 1
    return out


def habs_readings(
    clicks: Path | None, outcomes: Sequence[Mapping[str, Any]], truth_dir: Path | None = None
) -> tuple[list[Reading], dict[str, Truth]]:
    """The HABS walls: one reading per source (the engineer; each model and repeat) per house,
    each placing a photo tied to its wall, and the drawings' counts as truth."""
    from evals import measure_facade_rulers as rulers
    from evals import measure_facade_truth as ft

    facades = ft.load_all(truth_dir) if truth_dir is not None else ft.load_all()
    truths: dict[str, Truth] = {}
    for f in facades:
        t = ft.truths(f)
        counts = {
            "window": sum(1 for o in f.openings if o.kind == "window"),
            "door": sum(1 for o in f.openings if o.kind == "door"),
            "garage": sum(1 for o in f.openings if o.kind == "garage"),
        }
        entry = truths.setdefault(f.house, Truth(f.house, {}, {}, {}))
        entry.sides[f.id] = {k: (n, n) for k, n in counts.items()}
        entry.size_ft[f.id] = (f.length.ft, t["eave_height_ft"].value)
    for entry in truths.values():
        for kind in KINDS:
            n = sum(s[kind][0] for s in entry.sides.values())
            entry.property[kind] = (n, n)
    grouped: dict[tuple[str, str], list[PhotoRead]] = {}
    families: dict[str, str] = {}
    for pair in rulers.pairs(facades, clicks, outcomes):
        src = "engineer" if pair.source == "engineer" else pair.source
        family = "engineer" if src == "engineer" else src.split(",")[0]
        read = PhotoRead(
            photo=pair.photo.id,
            group=pair.facade.id,
            side=pair.facade.id,
            counts=draft_counts(pair.draft),
            placed=squared(pair.draft),
        )
        grouped.setdefault((src, pair.facade.house), []).append(read)
        families[src] = family
    readings = [
        Reading(src, families[src], house, tuple(photos))
        for (src, house), photos in sorted(grouped.items())
    ]
    return readings, truths


def _side(group: str) -> str | None:
    view = pw.view_of(group)
    return None if view is None else str(view)


def _kind_counts(counts: Mapping[str, Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for label, n in counts.items():
        kind = KIND_OF.get(takeoff_key(str(label)))
        if kind is not None and isinstance(n, int) and not isinstance(n, bool):
            out[kind] = out.get(kind, 0) + n
    return out


def client_photo_readings(
    house: str,
    files: Iterable[str],
    boxes: Mapping[str, Any] | None,
    photo_rows: Mapping[str, Mapping[str, int]] | None,
    predictions: Mapping[str, Path],
) -> list[Reading]:
    """The client's outside photos in every per-photo reading."""
    wanted = list(files)

    def photo(file: str, counts: Mapping[str, Any]) -> PhotoRead:
        group = name_hint(file).room_id
        return PhotoRead(file, group, _side(group), _kind_counts(counts))

    out: list[Reading] = []
    if boxes is not None:
        by_file = {str(i.get("file")): i for i in boxes.get("images") or []}
        reads = []
        read_kinds: set[str] | None = None
        for file in wanted:
            image = by_file.get(file) or {}
            verified = {takeoff_key(str(v)) for v in image.get("verified") or []}
            mine = {KIND_OF[k] for k in verified if k in KIND_OF}
            read_kinds = mine if read_kinds is None else read_kinds & mine
            counts: dict[str, int] = {}
            for box in image.get("boxes") or []:
                key = takeoff_key(str(box.get("label")))
                if key in verified:
                    counts[key] = counts.get(key, 0) + 1
            reads.append(photo(file, counts))
        out.append(
            Reading(
                "verified boxes",
                "verified boxes",
                house,
                tuple(reads),
                kinds=frozenset(read_kinds or ()),
            )
        )
    if photo_rows is not None:
        out.append(
            Reading(
                "live run, per-photo rows",
                "live run, per-photo rows",
                house,
                tuple(photo(f, photo_rows.get(f) or {}) for f in wanted),
            )
        )
    for name, directory in predictions.items():
        doc = json.loads((directory / "photo_counts.json").read_text(encoding="utf-8"))
        per_file = {f: doc.get(f) or {} for f in wanted}
        repeats = max((len(v["repeats"]) for v in per_file.values() if "repeats" in v), default=1)
        for r in range(repeats):
            reads = []
            for f in wanted:
                value = per_file[f]
                reps: list[Any] = list(value["repeats"]) if "repeats" in value else [value]
                reads.append(photo(f, reps[r] if r < len(reps) else {}))
            label = name if repeats == 1 else f"{name}, repeat {r + 1}"
            out.append(Reading(label, name, house, tuple(reads)))
    return out


def recorded_readings(house: str, runs: Mapping[str, Path]) -> list[Reading]:
    """Each recorded run's outside groups (the room step's counts), tied to sides by name."""
    keys = frozenset({"window", "exterior_door", "garage_door"})
    out = []
    for name, path in runs.items():
        rows = counted_rows(json.loads(path.read_text(encoding="utf-8")), keys)
        groups: dict[str, dict[str, int]] = {}
        for row in rows:
            if row.side != "outside":
                continue
            kind = KIND_OF[row.key]
            g = groups.setdefault(row.group, {})
            g[kind] = g.get(kind, 0) + row.count
        out.append(
            Reading(
                name,
                "recorded runs",
                house,
                groups=tuple((g, _side(g), c) for g, c in sorted(groups.items())),
            )
        )
    return out


def client_truth(path: Path) -> Truth:
    """``labels/opening_sides_v<n>.json``: per side and property, per kind, ``[low, high]``."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    return Truth(
        str(doc["house"]),
        {
            side: {k: (int(v[0]), int(v[1])) for k, v in kinds.items()}
            for side, kinds in (doc.get("sides") or {}).items()
        },
        {k: (int(v[0]), int(v[1])) for k, v in (doc.get("property") or {}).items()},
    )


# --------------------------------------------------------------------------- tables


def tables(
    readings: Sequence[Reading], truths: Mapping[str, Truth], unit: Mapping[str, float]
) -> dict[str, Any]:
    scored = [
        s
        for reading in readings
        for rule in RULES
        for kind in KINDS
        if (s := score(reading, rule, kind, truths[reading.house])) is not None
    ]
    rows = []
    for source in dict.fromkeys(r.source for r in readings):
        for rule in RULES:
            for kind in KINDS:
                chosen = [
                    s for s in scored if s.source == source and s.rule == rule and s.kind == kind
                ]
                if not chosen or not any(
                    s.sides or s.kind in truths[s.house].property for s in chosen
                ):
                    continue
                rows.append(
                    {
                        "source": source,
                        "rule": rule,
                        "kind": kind,
                        "readings": len({s.reading for s in chosen}),
                        **summary(chosen, unit, truths),
                        "multi": summary(chosen, unit, truths, only_multi=True),
                    }
                )
    pooled = []
    for kind in KINDS:
        for rule in RULES:
            chosen = [s for s in scored if s.rule == rule and s.kind == kind]
            if chosen and any(s.sides or kind in truths[s.house].property for s in chosen):
                pooled.append(
                    {
                        "rule": rule,
                        "kind": kind,
                        "readings": len({s.reading for s in chosen}),
                        **summary(chosen, unit, truths),
                        "multi": summary(chosen, unit, truths, only_multi=True),
                    }
                )
    return {
        "rows": rows,
        "pooled": pooled,
        "disagreements": disagreements(scored),
        "scored": [asdict(s) for s in scored],
    }


def markdown_pooled(doc: Mapping[str, Any], title: str) -> str:
    """Every reading of a part pooled, one row per kind and rule."""
    out = [f"### {title}: every reading pooled", ""]
    out.append(
        "| Kind | Rule | Readings | Sides exact | Side MAE | Over / under | Sides with 2+ photos "
        "exact | Houses exact | House MAE | Over / under | $ error % | Against the sides added: "
        "exact / MAE / over / under |"
    )
    out.append("|" + "---|" * 12)
    for r in doc["pooled"]:
        m = r["multi"]
        sides = f"{r['sides_exact']} of {r['sides']}" if r["sides"] else "no per-side truth"
        multi = f"{m['sides_exact']} of {m['sides']}" if m["sides"] else ""
        added = (
            f"{r['sides_added_exact']} of {r['sides_added']} / {r['sides_added_mae']} / "
            f"{r['sides_added_over']} / {r['sides_added_under']}"
            if r["sides_added"]
            else ""
        )
        out.append(
            f"| {r['kind']} | {r['rule']} | {r['readings']} | {sides} | {r['sides_mae'] or ''} "
            f"| {r['sides_over']} / {r['sides_under']} | {multi} "
            f"| {r['houses_exact']} of {r['houses']} | {r['houses_mae']} "
            f"| {r['houses_over']} / {r['houses_under']} | {r['dollar_error_pct']} "
            f"| {added} |"
        )
    return "\n".join(out)


def markdown(doc: Mapping[str, Any], title: str) -> str:
    out = [f"### {title}", ""]
    out.append(
        "| From | Rule | Kind | Readings | Sides | Exact | MAE | Over | Under | Missing "
        "| Sides with 2+ photos: exact / MAE | Houses | Exact | MAE | Over | Under | $ error % |"
    )
    out.append("|" + "---|" * 17)
    for r in doc["rows"]:
        m = r["multi"]
        multi = f"{m['sides_exact']} of {m['sides']} / {m['sides_mae']}" if m["sides"] else "none"
        out.append(
            f"| {r['source']} | {r['rule']} | {r['kind']} | {r['readings']} | {r['sides']} "
            f"| {r['sides_exact']} | {r['sides_mae']} | {r['sides_over']} | {r['sides_under']} "
            f"| {r['sides_missing']} | {multi} | {r['houses']} | {r['houses_exact']} "
            f"| {r['houses_mae']} | {r['houses_over']} | {r['houses_under']} "
            f"| {r['dollar_error_pct']} |"
        )
    return "\n".join(out)


# --------------------------------------------------------------------------- command


def synthetic() -> tuple[list[Reading], dict[str, Truth]]:
    """A made-up house worked out by hand: a front of 4 windows photographed twice (a close
    view showing 2, a whole view showing 4), sides of 2 each, a parking photo showing 3 of the
    front's windows again, and a rear never photographed (2 windows)."""
    front_close = PhotoRead(
        "f1",
        "front",
        "front",
        {"window": 2},
        (Placed("window", 0.125, 0.5, 0.1), Placed("window", 0.375, 0.5, 0.1)),
    )
    front_whole = PhotoRead(
        "f2",
        "front",
        "front",
        {"window": 4},
        tuple(Placed("window", 0.125 + 0.25 * i, 0.5, 0.1) for i in range(4)),
    )
    reads = (
        front_close,
        front_whole,
        PhotoRead("l1", "left", "left", {"window": 2}),
        PhotoRead("r1", "right", "right", {"window": 2}),
        PhotoRead("p1", "parking", None, {"window": 3}),
    )
    truth = Truth(
        "made_up",
        {s: {"window": (n, n)} for s, n in {"front": 4, "left": 2, "right": 2, "rear": 2}.items()},
        {"window": (10, 10)},
        {"front": (40.0, 10.0)},
    )
    return [Reading("made up", "made up", "made_up", reads)], {"made_up": truth}


def _pairs(specs: Sequence[str]) -> dict[str, Path]:
    out = {}
    for spec in specs:
        name, _, path = spec.partition("=")
        out[name] = Path(path)
    return out


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.counts_from_sides", description=__doc__)
    p.add_argument("--out", type=Path)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--client-truth", type=Path, help="labels/opening_sides_v<n>.json")
    p.add_argument("--client-files", default="01-13", help="the client's outside photo files")
    p.add_argument("--boxes", type=Path)
    p.add_argument("--photo-rows", type=Path, help="the live run's per-photo counts (JSON)")
    p.add_argument("--predictions", action="append", default=[], help="NAME=DIR")
    p.add_argument("--recorded", action="append", default=[], help="NAME=EXPORT")
    p.add_argument("--clicks", type=Path, help="the engineer's HABS clicks")
    p.add_argument("--replay", type=Path, help="a recorded M3 run (m3_outcomes.json)")
    p.add_argument("--unit-price", action="append", default=[], help="KIND=DOLLARS")
    return p.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    unit = {k: float(v) for k, _, v in (s.partition("=") for s in args.unit_price)}
    if args.dry_run:
        readings, truths = synthetic()
        doc = tables(readings, truths, unit or {"window": 1.0})
        print(markdown(doc, "made-up house"))
        return 0
    if args.out is None:
        print("give --out, or --dry-run", file=sys.stderr)
        return 2
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    docs: dict[str, Any] = {}
    md: list[str] = []
    if args.client_truth is not None:
        from evals.outside_views import files_in_range

        truth = client_truth(args.client_truth)
        rec.dataset(args.client_truth)
        boxes = None
        files: list[str] = []
        if args.boxes is not None:
            rec.dataset(args.boxes)
            boxes = json.loads(args.boxes.read_text(encoding="utf-8"))
            files = [str(i.get("file") or "") for i in boxes.get("images") or []]
        wanted = sorted(files_in_range(files, args.client_files))
        rows = None
        if args.photo_rows is not None:
            rec.input("photo_rows", args.photo_rows)
            rows = json.loads(args.photo_rows.read_text(encoding="utf-8"))
        predictions = _pairs(args.predictions)
        for name, directory in predictions.items():
            rec.input(f"predictions:{name}", directory / "photo_counts.json")
        recorded = _pairs(args.recorded)
        for name, path in recorded.items():
            rec.input(f"recorded:{name}", path)
        readings = recorded_readings(truth.house, recorded) + client_photo_readings(
            truth.house, wanted, boxes, rows, predictions
        )
        docs["client"] = tables(readings, {truth.house: truth}, unit)
        docs["client"]["photos"] = {
            r.name: [asdict(p) for p in r.photos] for r in readings if r.photos
        }
        docs["client"]["groups"] = {r.name: r.groups for r in readings if r.groups}
        md.append(markdown_pooled(docs["client"], "The client study"))
        md.append(markdown(docs["client"], "The client study"))
    if args.clicks is not None or args.replay is not None:
        outcomes: list[dict[str, Any]] = []
        if args.replay is not None:
            path = args.replay / "m3_outcomes.json"
            rec.input("m3_replay", path)
            outcomes = json.loads(path.read_text(encoding="utf-8"))
        if args.clicks is not None:
            rec.input("clicks", args.clicks)
        readings, truths = habs_readings(args.clicks, outcomes)
        docs["habs"] = tables(readings, truths, unit)
        docs["habs"]["photos"] = {
            f"{r.name} / {r.house}": [asdict(p) for p in r.photos] for r in readings
        }
        md.append(markdown_pooled(docs["habs"], "The HABS walls"))
        md.append(markdown(docs["habs"], "The HABS walls"))
    for part, doc in docs.items():
        for row in doc["rows"]:
            rec.case(
                f"{part}/{row['source']}/{row['rule']}/{row['kind']}",
                "passed",
                kind="rule",
                detail={k: row[k] for k in ("sides", "sides_exact", "sides_mae", "houses_mae")},
            )
    (args.out / "counts_from_sides.json").write_text(
        json.dumps(docs, indent=1, default=list) + "\n", encoding="utf-8"
    )
    (args.out / "counts_from_sides.md").write_text("\n\n".join(md) + "\n", encoding="utf-8")
    print("\n\n".join(md))
    rec.finish({part: len(doc["rows"]) for part, doc in docs.items()})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
