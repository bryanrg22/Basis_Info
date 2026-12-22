"""``python -m evals.ruler_gap``: can the gap between a wall photo's own shape and the two known
dimensions it is sized by tell the right wall from a wrong one (EVAL_REPORT 204)? A
measurement; nothing here is in the product, no model is called and nothing is paid.

**The question.** When an engineer gives a wall photo both the wall's length and its height,
the wall is stored as that rectangle, and where the photo's lens is known
:func:`basis.geo.facade.measure` also says how far the photo's own shape is from it
(``ruler_gap_pct``, EVAL_REPORT 152). Nothing is flagged from it. A length that is another
wall's should show there. Would a line on the gap mark those and leave the right walls alone?

**The cases** (:class:`Case`; every one goes through ``basis.geo.facade.measure``):

* ``right``: the photographed wall's own length (the drawing's; for a drawn photograph the
  length it was drawn with) and the lidar's wall height;
* ``right, lidar width``: its own side's width as the lidar shell has it (whole sides only);
* ``wrong``: the length of each **other** side of the same house, from its lidar shell;
* ``whole side for a part``: the wall is a wing or stands behind a porch and the width of the
  whole side it is on is given;
* the right length with the corners placed badly: one end moved in by a share of the wall
  (``end in``), the eave corners placed low by a share of the height (``eave low``), a porch
  post 2 m in front of the wall's end taken for it (``porch post``; drawn photographs only),
  and a lens misread by a tenth (``lens long``, ``lens short``).

**The parts.**

* ``real``: the recorded placings of section 109 (the engineer's clicks, and each model's
  answers) on photos whose file has a lens, of houses with stored lidar. The engineer's are 8
  placings on 4 walls of 2 houses, 7 of them on one house: they cannot be split into two
  halves, and section 152 printed what they give, so all of them are development.
* ``drawn dev`` and ``drawn held``: **synthetic** photographs of real houses' walls: each side
  of a stored lidar shell (EVAL_REPORT 138's houses, private) is a wall of that length and
  height, photographed by a pinhole camera at every lens, turn and pitch of the grid with 3 px
  of noise on each corner. The lidar height given is wrong by an error measured on a drawn or
  street-measured main wall (:data:`HEIGHT_ERRORS_PCT`, EVAL_REPORT 199.4), drawn at random. A
  house is in ``dev`` when the first byte of the SHA-256 of its id is even.

**The rule.** ``fixtures/ruler_gap/frozen_v1.json`` holds the candidate lines on the gap and
what a line must do to pass. It is committed before the held-out part is read:
``--part held`` is refused while the file is missing, changed or not committed.

Usage (from ``backEnd/``)::

    uv run python -m evals.ruler_gap --part dev --out OUT --replay <a recorded M3 run>
    uv run python -m evals.ruler_gap --part held --out OUT
    uv run python -m evals.ruler_gap --part dev --exact-height --out OUT
    uv run python -m evals.ruler_gap --part dev --noise-px 1 --out OUT
    uv run python -m evals.ruler_gap --dry-run --out OUT    # one invented house, no data
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import random
import statistics
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

from basis.domain import measure_drafts as md
from basis.geo import facade as fc
from evals import draft_shape_check as dsc
from evals import measure_facade_rulers as rulers
from evals import measure_facade_truth as ft
from evals import measure_facades as mf
from evals import record
from evals.wall_photo_no_lens import photographed

COMPONENT: Final = "ruler_gap"
VERSION: Final = "v1"
FT_M: Final = 0.3048
FROZEN: Final = Path(__file__).parent / "fixtures" / "ruler_gap" / "frozen_v1.json"

#: The lidar's one wall height against 16 main walls measured another way, in percent
#: (EVAL_REPORT 199.4, the ``building`` column's ``main`` rows, in the table's order).
HEIGHT_ERRORS_PCT: Final = (
    6.9, 6.3, -1.5, -1.4, 0.7, 0.1, -6.1, -1.6,
    -1.2, -1.2, -1.3, -1.2, -2.0, -2.0, -19.2, 0.3,
)  # fmt: skip
#: The lidar side's width against the drawn wall where the wall is a whole side (109.4): two.
WIDTH_ERRORS_PCT: Final = (-4.1, 3.8)
#: The drawn photographs: lenses (35 mm equivalent: a phone's wide, main and 2x), the wall's
#: turn from square-on and the camera's pitch in degrees, and the noise on a corner in pixels.
LENSES_35MM: Final = (13.0, 26.0, 50.0)
TURNS_DEG: Final = (0, 15, 30, 45, 60)
PITCHES_DEG: Final = (0, 8)
NOISE_PX: Final = fc.CORNER_SIGMA_PX
SEED: Final = 204
#: Corners placed badly: the shares, and how far in front of the wall a porch's post stands.
SHARES: Final = (0.05, 0.10, 0.20, 0.30)
POST_M: Final = 2.0
LENS_MISREAD: Final = 0.10
#: A wrong length within this of the wall's own leaves the wall's area within it as well.
SAME_LENGTH_PCT: Final = 10.0

RIGHT: Final = "right"
WRONG: Final = "wrong"


@dataclass(frozen=True, slots=True)
class Case:
    """One length and height given to one photographed wall."""

    part: str  # real, drawn dev, drawn held
    source: str  # who placed the corners
    house: str
    wall: str
    whole_side: bool
    photo: str
    kind: str
    given: str  # which length, or how the corners were moved
    refused: str | None
    gap_pct: float | None = None  # the product's ruler_gap_pct
    length_off_pct: float | None = None  # the length given against the wall's own
    corners_pct: float | None = None  # what 3 px a corner does to the photo's own height
    view_deg: float | None = None


@dataclass(frozen=True, slots=True)
class Placed:
    """One wall as placed on one photo, with what is known about it."""

    part: str
    source: str
    house: str
    wall: str
    photo: str
    whole_side: bool
    camera: fc.Camera
    quad: fc.Quad
    length_ft: float  # the wall's own
    height_ft: float  # the ruler given (the lidar's)
    own_side: str | None
    sides_ft: Mapping[str, float]  # the lidar shell's four sides


# ------------------------------------------------------------------ one case


def put(p: Placed, kind: str, given: str, length_ft: float, *, quad: fc.Quad | None = None,
        camera: fc.Camera | None = None, corners: bool = True) -> Case:  # fmt: skip
    """The product's metrology with both dimensions given, as one case."""
    cam, wall = camera or p.camera, quad or p.quad
    got = fc.measure(cam, wall, length_ft * FT_M, wall_height_m=p.height_ft * FT_M)
    base: dict[str, Any] = {
        "part": p.part, "source": p.source, "house": p.house, "wall": p.wall,
        "whole_side": p.whole_side, "photo": p.photo, "kind": kind, "given": given,
        "length_off_pct": 100.0 * (length_ft - p.length_ft) / p.length_ft,
        "view_deg": got.view_deg,
    }  # fmt: skip
    if got.code is not None:
        return Case(**base, refused=got.code)
    if got.ruler_gap_pct is None:
        return Case(**base, refused="no lens")
    error = None
    if corners:
        alone = fc.measure(cam, wall, length_ft * FT_M)
        error = alone.expected_error_pct.get("height")
    return Case(**base, refused=None, gap_pct=got.ruler_gap_pct, corners_pct=error)


def in_plane(quad: fc.Quad, u0: float, u1: float, v1: float) -> fc.Quad:
    """The corners of the part of the wall from ``u0`` to ``u1`` of its length and up to
    ``v1`` of its height, on the photo."""
    g = fc.square_to_quad(quad)

    def at(u: float, v: float) -> tuple[float, float]:
        x, y, w = g @ (u, v, 1.0)
        return float(x / w), float(y / w)

    return fc.Quad(at(u0, 0.0), at(u1, 0.0), at(u1, v1), at(u0, v1))


def cases_of(p: Placed) -> list[Case]:
    """Every case of one placed wall but the porch post (:func:`drawn`)."""
    out = [put(p, RIGHT, "its own length", p.length_ft)]
    for side, width in p.sides_ft.items():
        if side != p.own_side:
            out.append(put(p, WRONG, f"the {side} side's length", width))
        elif p.whole_side:
            out.append(put(p, "right, lidar width", "its own side's lidar width", width))
        else:
            out.append(put(p, "whole side for a part", "the whole side's length", width))
    for share in SHARES:
        moved = in_plane(p.quad, 0.0, 1.0 - share, 1.0)
        out.append(put(p, "end in", f"{share:.0%}", p.length_ft, quad=moved, corners=False))
        low = in_plane(p.quad, 0.0, 1.0, 1.0 - share)
        out.append(put(p, "eave low", f"{share:.0%}", p.length_ft, quad=low, corners=False))
    half = math.tan(math.radians(p.camera.hfov_deg or 0.0) / 2)
    for kind, scale in (("lens long", 1 + LENS_MISREAD), ("lens short", 1 - LENS_MISREAD)):
        fov = 2 * math.degrees(math.atan(half / scale))
        cam = fc.Camera(p.camera.width_px, p.camera.height_px, fov)
        out.append(put(p, kind, f"{LENS_MISREAD:.0%}", p.length_ft, camera=cam, corners=False))
    return out


# ------------------------------------------------------------------ the parts


def split_of(house: str) -> str:
    """``dev`` or ``held``: a house's half."""
    return "dev" if hashlib.sha256(house.encode()).digest()[0] % 2 == 0 else "held"


def real(replay: Path | None, clicks: Path, points: Path) -> list[Placed]:
    """The recorded placings on photos with a lens, of houses with a lidar height and sides."""
    facades = ft.load_all(ft.FIXTURES)
    outcomes = (
        []
        if replay is None
        else json.loads((replay / mf.OUTCOMES_FILE).read_text(encoding="utf-8"))
    )
    shells = rulers.houses(points, facades)
    out = []
    for pair in rulers.pairs(facades, clicks, outcomes):
        f, photo, house = pair.facade, pair.photo, shells[pair.facade.house]
        if pair.draft.wall is None or photo.hfov_deg is None or house.eave_ft is None:
            continue
        own = f.id.rsplit("-", 1)[-1]
        sides = {name: width / FT_M for name, _, width, _ in house.sides}
        if own not in sides:
            raise ValueError(f"{f.id}: its side is not one of the shell's")
        out.append(
            Placed(
                part="real",
                source=pair.source,
                house=f.house,
                wall=f.id,
                photo=photo.id,
                whole_side=f.id in mf.WHOLE_SIDE,
                camera=fc.Camera(photo.width_px, photo.height_px, photo.hfov_deg),
                quad=pair.draft.wall,
                length_ft=f.length.ft,
                height_ft=house.eave_ft,
                own_side=own,
                sides_ft=sides,
            )
        )
    return out


def shell_sides(split: str) -> dict[str, dict[str, tuple[float, float]]]:
    """Each stored house of ``split`` with a drafted shell: its sides' width and height in
    feet, by the product's own rulers (:func:`basis.domain.measure_drafts.side_rulers`). A
    side whose ground reads above the eave has no height to give (the API refuses it) and is
    left out."""
    out = {}
    for name, h in dsc.load_houses().items():
        if split_of(name) != split or not h.shell:
            continue
        got = md.side_rulers(md.ShellSource(name, None, None, h.shell, h.structure))
        if not isinstance(got, str):
            out[name] = {s: (float(r.width_ft), float(r.height_ft)) for s, r in got.items()
                         if r.height_ft > 0}  # fmt: skip
    return out


def drawn(
    houses: Mapping[str, Mapping[str, tuple[float, float]]],
    part: str,
    errors: Sequence[float] = HEIGHT_ERRORS_PCT,
    noise_px: float = NOISE_PX,
) -> Iterable[tuple[Placed, Case]]:
    """Each side of each house photographed at every lens, turn and pitch (module doc), with
    its porch-post case. The noise and the height's error depend on the house, the side and
    the view alone, so a part reads the same whatever else is run."""
    for house, sides in houses.items():
        widths = {s: w for s, (w, _) in sides.items()}
        for side, (width_ft, height_ft) in sides.items():
            for lens in LENSES_35MM:
                for turn in TURNS_DEG:
                    for pitch in PITCHES_DEG:
                        photo = f"{lens:g} mm, turn {turn}, pitch {pitch}"
                        rng = random.Random(f"{SEED}/{house}/{side}/{photo}")
                        error = rng.choice(errors)
                        true_ft = height_ft / (1 + error / 100)
                        project, camera = photographed(
                            width_ft * FT_M, true_ft * FT_M, turn, pitch, lens
                        )

                        def corner(
                            x: float,
                            y: float,
                            at: Any = project,
                            rng: random.Random = rng,
                        ) -> tuple[float, float]:
                            px, py = at(x, y)
                            return px + rng.gauss(0, noise_px), py + rng.gauss(0, noise_px)

                        L, H = width_ft * FT_M, true_ft * FT_M
                        quad = fc.Quad(corner(0, 0), corner(L, 0), corner(L, H), corner(0, H))
                        p = Placed(
                            part=part, source="drawn", house=house, wall=f"{house}-{side}",
                            photo=photo, whole_side=True, camera=camera, quad=quad,
                            length_ft=width_ft, height_ft=height_ft, own_side=side,
                            sides_ft=widths,
                        )  # fmt: skip
                        # A porch post 2 m in front of the wall's end, taken for the end: the
                        # corners go where the post stands against the wall, at grade and eave.
                        true = fc.Quad(project(0, 0), project(L, 0), project(L, H), project(0, H))
                        u, _ = fc.to_wall(fc.square_to_quad(true), project(L, H / 2, POST_M))
                        post = fc.Quad(quad.bl, corner(u * L, 0), corner(u * L, H), quad.tl)
                        yield (
                            p,
                            put(
                                p, "porch post", f"{POST_M:g} m in front", width_ft, quad=post,
                                corners=False,
                            ),
                        )  # fmt: skip


def drawn_cases(
    houses: Mapping[str, Mapping[str, tuple[float, float]]],
    part: str,
    errors: Sequence[float] = HEIGHT_ERRORS_PCT,
    noise_px: float = NOISE_PX,
) -> list[Case]:
    out: list[Case] = []
    for p, post in drawn(houses, part, errors, noise_px):
        rows = cases_of(p)
        # The side's own lidar width is the length the wall was drawn with; give it the error
        # such a width has (109.4) instead.
        rng = random.Random(f"{SEED}/width/{p.wall}/{p.photo}")
        width = p.length_ft * (1 + rng.choice(WIDTH_ERRORS_PCT) / 100)
        out += [
            put(p, r.kind, r.given, width) if r.kind == "right, lidar width" else r for r in rows
        ]
        out.append(post)
    return out


# ------------------------------------------------------------------ the rule


def load_rule(path: Path = FROZEN) -> dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)
    return doc


def frozen_ok(path: Path = FROZEN) -> bool:
    """The rule file is committed and unchanged since."""
    if not path.is_file():
        return False

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(path.parent), *args], capture_output=True, text=True, check=False
        )
        return done.stdout.strip() if done.returncode == 0 else "?"

    tracked = git("ls-files", "--", path.name)
    return tracked == path.name and git("status", "--porcelain", "--", path.name) == ""


def flags(candidate: Mapping[str, Any], case: Case) -> bool | None:
    """Whether a candidate marks a case; ``None`` where the gap is not known."""
    if case.gap_pct is None:
        return None
    line = float(candidate["over_pct"])
    times = candidate.get("or_corners_times")
    if times is not None:
        line = max(line, float(times) * (case.corners_pct or 0.0))
    return abs(case.gap_pct) > line


def tally(candidate: Mapping[str, Any], cases: Iterable[Case]) -> tuple[int, int]:
    """``(marked, known)``."""
    got = [f for f in (flags(candidate, c) for c in cases) if f is not None]
    return sum(got), len(got)


def share(marked: int, known: int) -> float | None:
    return marked / known if known else None


def verdict(
    rule: Mapping[str, Any], candidate: Mapping[str, Any], cases: Sequence[Case]
) -> dict[str, Any]:
    """A candidate on one part's right and wrong cases against the pass line."""
    right = tally(candidate, [c for c in cases if c.kind == RIGHT])
    wrong = tally(candidate, [c for c in cases if c.kind == WRONG])
    r, w = share(*right), share(*wrong)
    line = rule["pass"]
    return {
        "right": right,
        "wrong": wrong,
        "passes": r is not None
        and w is not None
        and r <= float(line["right_marked_at_most"])
        and w >= float(line["wrong_marked_at_least"]),
    }


def groups(cases: Sequence[Case]) -> dict[str, list[Case]]:
    """The parts a table row is counted over: the engineer's placings, the models', and the
    drawn photographs."""
    out: dict[str, list[Case]] = {}
    for c in cases:
        name = c.part if c.part != "real" else f"real, {c.source.split(', repeat')[0]}"
        out.setdefault(name, []).append(c)
    return out


def frontier(cases: Sequence[Case], right_at_most: float) -> dict[str, Any] | None:
    """The most wrong walls any line on the gap marks while it marks at most ``right_at_most``
    of the right ones: every flat line from 2 to 40 % by half points, alone and with every
    multiple of the corners' own error from 0.25 to 4. Not a candidate (it is chosen on the
    cases it is counted on): it says how far the candidates are from the best there is."""
    known = [c for c in cases if c.kind in (RIGHT, WRONG) and c.gap_pct is not None]
    right = [(abs(c.gap_pct or 0.0), c.corners_pct or 0.0) for c in known if c.kind == RIGHT]
    wrong = [(abs(c.gap_pct or 0.0), c.corners_pct or 0.0) for c in known if c.kind == WRONG]
    if not right or not wrong:
        return None
    best: dict[str, Any] | None = None
    for times in [k / 4 for k in range(17)]:
        # A case is marked when its gap is over the flat line and over times its corners' error.
        r = sorted(g for g, e in right if g > times * e)
        w = sorted(g for g, e in wrong if g > times * e)
        for half in range(4, 81):
            over = half / 2
            r_share = (len(r) - bisect.bisect_right(r, over)) / len(right)
            if r_share > right_at_most:
                continue
            w_share = (len(w) - bisect.bisect_right(w, over)) / len(wrong)
            if best is None or w_share > best["wrong"]:
                best = {"over_pct": over, "or_corners_times": times,
                        "right": r_share, "wrong": w_share}  # fmt: skip
            break  # a higher line marks fewer of both
    return best


def house_range(
    candidate: Mapping[str, Any], cases: Sequence[Case], kind: str, *, draws: int = 1000
) -> tuple[float, float] | None:
    """The middle 95 % of a marked share when the houses are drawn again with replacement
    (a house's photographs are not independent). ``None`` under 10 houses."""
    per: dict[str, list[Case]] = {}
    for c in cases:
        if c.kind == kind:
            per.setdefault(c.house, []).append(c)
    if len(per) < 10:
        return None
    counts = [tally(candidate, v) for v in per.values()]
    rng = random.Random(SEED)
    got = []
    for _ in range(draws):
        picked = rng.choices(counts, k=len(counts))
        known = sum(n for _, n in picked)
        if known:
            got.append(sum(m for m, _ in picked) / known)
    got.sort()
    return got[int(0.025 * len(got))], got[int(0.975 * len(got)) - 1]


def quantiles(values: Sequence[float]) -> dict[str, float] | None:
    if not values:
        return None
    s = sorted(values)

    def at(q: float) -> float:
        return s[min(len(s) - 1, math.ceil(q * len(s)) - 1 if q > 0 else 0)]

    return {"median": statistics.median(s), "p90": at(0.9), "worst": s[-1]}


def score(rule: Mapping[str, Any], cases: Sequence[Case]) -> dict[str, Any]:
    """Every candidate on every group, and every kind of case beside the pass line's two."""
    out: dict[str, Any] = {}
    for name, mine in groups(cases).items():
        kinds: dict[str, list[Case]] = {}
        for c in mine:
            key = f"{c.kind} {c.given}" if c.kind in ("end in", "eave low") else c.kind
            kinds.setdefault(key, []).append(c)
            if c.kind == WRONG:
                assert c.length_off_pct is not None
                far = abs(c.length_off_pct) > SAME_LENGTH_PCT
                kinds.setdefault(
                    "wrong, length over 10 % off" if far else "wrong, length within 10 %", []
                ).append(c)
                kinds.setdefault(
                    "wrong, wall is a whole side" if c.whole_side else "wrong, wall is a part", []
                ).append(c)
        rows = {}
        for label, cand in rule["candidates"].items():
            missed = [
                abs(c.length_off_pct)
                for c in mine
                if c.kind == WRONG and flags(cand, c) is False and c.length_off_pct is not None
            ]
            rows[label] = {
                **verdict(rule, cand, mine),
                "kinds": {k: tally(cand, v) for k, v in kinds.items()},
                "missed_wrong_length_off_pct": quantiles(missed),
                "right_range": house_range(cand, mine, RIGHT),
                "wrong_range": house_range(cand, mine, WRONG),
            }
        out[name] = {
            "houses": len({c.house for c in mine}),
            "walls": len({c.wall for c in mine}),
            "placings": len({(c.source, c.wall, c.photo) for c in mine}),
            "refused": sum(1 for c in mine if c.kind == RIGHT and c.refused),
            "right_gap_abs_pct": quantiles(
                [abs(c.gap_pct) for c in mine if c.kind == RIGHT and c.gap_pct is not None]
            ),
            "frontier": frontier(mine, float(rule["pass"]["right_marked_at_most"])),
            "candidates": rows,
        }
    return out


def by_view(rule: Mapping[str, Any], cases: Sequence[Case]) -> dict[str, dict[str, Any]]:
    """The right and wrong cases of the drawn photographs by lens and turn."""
    out: dict[str, dict[str, Any]] = {}
    for c in cases:
        if c.source == "drawn" and c.kind in (RIGHT, WRONG):
            out.setdefault(c.photo.rsplit(", pitch", 1)[0], {}).setdefault(c.kind, []).append(c)
    return {
        view: {
            label: {k: tally(cand, v) for k, v in kinds.items()}
            for label, cand in rule["candidates"].items()
        }
        for view, kinds in out.items()
    }


def _cell(pair: Sequence[int]) -> str:
    marked, known = pair
    return "-" if not known else f"{marked} of {known} ({100 * marked / known:.1f} %)"


def _range(found: Sequence[float] | None) -> str:
    return "" if found is None else f", {100 * found[0]:.1f} to {100 * found[1]:.1f} by house"


def markdown(rule: Mapping[str, Any], scored: Mapping[str, Any], views: Mapping[str, Any]) -> str:
    lines = [
        "# The two rulers' gap: right walls and wrong ones",
        "",
        "How to read it: each cell is how many cases a line marks of those whose gap is known. "
        "*Right* is the wall's own length, *wrong* another side's of the same house.",
    ]
    for name, g in scored.items():
        lines += [
            "",
            f"## {name}: {g['placings']} placings, {g['walls']} walls, {g['houses']} houses, "
            f"{g['refused']} refused",
            "",
            f"Right walls' gap, absolute: {g['right_gap_abs_pct']}",
            "",
            f"The best any line does with that few right walls marked: {g['frontier']}",
            "",
            "| Line | Right marked | Wrong marked | Passes | Wrong walls missed: how far off "
            "the length was |",
            "|---|---|---|---|---|",
        ]
        for label, c in g["candidates"].items():
            m = c["missed_wrong_length_off_pct"]
            far = "-" if m is None else f"median {m['median']:.1f} %, worst {m['worst']:.1f} %"
            lines.append(
                f"| {label} | {_cell(c['right'])}{_range(c['right_range'])} | "
                f"{_cell(c['wrong'])}{_range(c['wrong_range'])} | "
                f"{'yes' if c['passes'] else 'no'} | {far} |"
            )
        kinds = list(next(iter(g["candidates"].values()))["kinds"])
        lines += ["", "| Case | " + " | ".join(g["candidates"]) + " |"]
        lines.append("|---|" + "---|" * len(g["candidates"]))
        for k in kinds:
            cells = " | ".join(_cell(c["kinds"][k]) for c in g["candidates"].values())
            lines.append(f"| {k} | {cells} |")
    if views:
        labels = list(rule["candidates"])
        lines += ["", "## By lens and turn (right marked / wrong marked)", ""]
        lines += ["| View | " + " | ".join(labels) + " |", "|---|" + "---|" * len(labels)]
        for view, row in views.items():
            cells = " | ".join(
                f"{_cell(row[x].get(RIGHT, (0, 0)))} / {_cell(row[x].get(WRONG, (0, 0)))}"
                for x in labels
            )
            lines.append(f"| {view} | {cells} |")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ the run

#: ``--dry-run``: an invented house, 40 x 25 ft and 10 ft to the eave.
DRY_HOUSE: Final = {
    "invented": {"north": (40.0, 10.0), "east": (25.0, 10.0),
                 "south": (40.0, 10.0), "west": (25.0, 10.0)}
}  # fmt: skip


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    root = mf.data_root() / "measure_truth"
    parser.add_argument("--part", choices=("dev", "held"), default="dev")
    parser.add_argument("--out", type=Path, required=True, help="a new folder for the record")
    parser.add_argument("--clicks", type=Path, default=root / "clicks" / "engineer")
    parser.add_argument("--points", type=Path, default=root / "geo", help="stored lidar points")
    parser.add_argument("--replay", type=Path, help="a recorded M3 run (its m3_outcomes.json)")
    parser.add_argument("--rule", type=Path, default=FROZEN)
    parser.add_argument(
        "--exact-height",
        action="store_true",
        help="the drawn photographs only, the wall's height given without the lidar's error",
    )
    parser.add_argument(
        "--noise-px", type=float, default=NOISE_PX, help="the drawn photographs' corner noise"
    )
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    if args.part == "held" and not args.dry_run and not frozen_ok(args.rule):
        print(f"refused: the held-out part is read only once {args.rule} is committed")
        return 2
    rule = load_rule(args.rule)
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rec.dataset(args.rule, name="ruler_gap/frozen")
    errors = (0.0,) if args.exact_height else HEIGHT_ERRORS_PCT
    if args.dry_run:
        cases = drawn_cases(DRY_HOUSE, f"drawn {args.part}", errors, args.noise_px)
    else:
        cases = drawn_cases(shell_sides(args.part), f"drawn {args.part}", errors, args.noise_px)
        if args.part == "dev" and not args.exact_height:
            if args.replay is not None:
                rec.input("m3_replay", args.replay / mf.OUTCOMES_FILE)
            rec.input("clicks", args.clicks)
            placed = real(args.replay, args.clicks, args.points)
            cases = [c for p in placed for c in cases_of(p)] + cases
    scored = score(rule, cases)
    views = by_view(rule, cases)
    doc = {
        "part": args.part,
        "rule": rule,
        "rule_sha256": hashlib.sha256(args.rule.read_bytes()).hexdigest(),
        "scored": scored,
        "by_view": views,
        "cases_sha256": hashlib.sha256(
            json.dumps([asdict(c) for c in cases], sort_keys=True).encode()
        ).hexdigest(),
        "real_cases": [asdict(c) for c in cases if c.part == "real"],
    }
    (args.out / "ruler_gap.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    (args.out / "ruler_gap.md").write_text(markdown(rule, scored, views), encoding="utf-8")
    for name, g in scored.items():
        rec.case(name, "passed", detail={"placings": g["placings"], "houses": g["houses"]})
    rec.finish({"cases": len(cases), "groups": len(scored)})
    print(f"{len(cases)} cases: {args.out / 'ruler_gap.md'}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
