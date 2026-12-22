"""A wall photo sized without its lens (EVAL_REPORT 187). No model is called and nothing is
paid: the corners are the engineer's recorded clicks and, with ``--replay``, the models'
recorded answers; the lidar points are stored; the oblique views are drawn by a pinhole camera.

Section 186 refused three of the client's four sides: two because their photos are level and
square-on and their files carry no lens (``E.GEO_FACADE_NO_FOCAL``: the focal length is solved from
the wall's vanishing points, and such a photo has none). This harness scores, on the HABS houses
with drawings (section 157's set) **with their lens data removed**, every way of sizing a wall the
product has, side by side on the same placings:

* ``lens``: the drawing's wall height and the lens from the photo's file (sections 109, 152;
  the reference, on photos whose file has one);
* ``vanishing``: the drawing's height, no lens: the focal length solved from the wall's lines
  (today's path without a lens);
* ``square_on``: the drawing's height, no lens, sized near square-on within the bound
  (:func:`basis.geo.facade.measure` with ``no_lens``);
* ``four_corners``: the drawing's length and height, no lens: the four corners of a known
  rectangle (the gross face is given; the openings and the net face are measured);
* ``typed_length``: the drawing's length as the engineer would type it, no lens, square-on
  (the height is measured);
* ``refusals_only``: ``vanishing`` where it measures and ``square_on`` where it refuses.

Using the drawing's own dimensions as the rulers isolates each method's error from the lidar's.
The same placings are then sent through the product end to end with the lidar side as the ruler
(section 186's ``side`` method), lens from the file, no lens, and no lens with ``no_lens``:
:func:`run_product`. And the methods are swept over obliqueness on the drawn walls themselves
(:func:`sweep`): a pinhole camera turned 0 to 40 degrees from square and pitched 0 to 10, with
3 px of noise on every corner.

Run from ``backEnd/``::

    uv run python -m evals.wall_photo_no_lens --out <folder> [--replay <a recorded M3 run>]

``--dry-run`` runs every method on one synthetic photographed wall (what CI runs).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final

from basis.domain import measure_drafts as md
from basis.domain import traced
from basis.geo import facade as fc
from evals import measure_facade_building as mfb
from evals import measure_facade_rulers as rulers
from evals import measure_facade_truth as ft
from evals import measure_facades as mf
from evals import record
from evals import wall_photo_sized as wps

COMPONENT: Final = "wall_photo_no_lens"
VERSION: Final = "v1"
FT_M: Final = 0.3048
METHODS: Final[dict[str, str]] = {
    "lens": "Lens from the photo's file, the wall's height known",
    "vanishing": "No lens: focal length solved from the wall's own lines, height known",
    "square_on": "No lens: near square-on within the bound, height known",
    "four_corners": "No lens: four corners of a known rectangle, length and height known",
    "typed_length": "No lens: near square-on within the bound, length typed",
    "refusals_only": "No lens: the wall's own lines where they give a lens, else square-on",
}
QUANTITIES: Final = ("length_ft", "eave_height_ft", "openings_sf", "net_sf")
# The sweep: turn of the wall from square-on (degrees), pitch of the camera, the lens (35 mm
# equivalent: a phone's main camera, and the longest the bound allows), corner noise, repeats.
SWEEP_YAW: Final = (0, 2, 5, 8, 10, 15, 20, 30, 40)
SWEEP_PITCH: Final = (0, 5, 10)
SWEEP_LENS_35MM: Final = (26.0, 50.0)
SWEEP_NOISE_PX: Final = 3.0
SWEEP_REPEATS: Final = 20
SWEEP_FRAME: Final = (1024, 768)


@dataclass(frozen=True, slots=True)
class Row:
    """One placing, one method: the wall's quantities against its drawing."""

    source: str
    facade: str
    photo: str
    method: str
    lens_in_file: bool
    refused: str | None
    pct: dict[str, float] = field(default_factory=dict)  # signed, against the drawing
    bound_pct: float | None = None
    view_deg: float | None = None  # with the file's lens: how far from square-on
    seconds: float | None = None


def _camera(photo: ft.Photo, *, lens: bool) -> fc.Camera:
    return fc.Camera(photo.width_px, photo.height_px, photo.hfov_deg if lens else None)


def _score(f: ft.Facade, got: fc.Facade) -> dict[str, float]:
    measured = mf.from_facade(got)
    truth = ft.truths(f)
    out: dict[str, float] = {}
    if got.wall_length_m is not None:
        out["length_ft"] = 100.0 * (got.wall_length_m / FT_M - f.length.ft) / f.length.ft
    for q in ("eave_height_ft", "openings_sf", "net_sf"):
        v = measured.quantities.get(q)
        if v is not None and q in truth and truth[q].value > 0:
            out[q] = 100.0 * (v - truth[q].value) / truth[q].value
    return out


def _call(fn: Callable[[], fc.Facade]) -> tuple[fc.Facade, float]:
    start = time.perf_counter()
    got = fn()
    return got, time.perf_counter() - start


def measure_placing(pair: rulers.Pair, view_deg: float | None) -> list[Row]:
    """Every method on one placing (module doc)."""
    f, photo, draft = pair.facade, pair.photo, pair.draft
    base: dict[str, Any] = {
        "source": pair.source,
        "facade": f.id,
        "photo": photo.id,
        "lens_in_file": photo.hfov_deg is not None,
    }
    if draft.wall is None:
        return [Row(**base, method=m, refused="the wall could not be placed") for m in METHODS]
    wall, openings, occ = draft.wall, draft.openings, draft.occluded_share
    height_m, length_m = f.eave.ft * FT_M, f.length.ft * FT_M
    none = _camera(photo, lens=False)
    runs: dict[str, Callable[[], fc.Facade] | None] = {
        "lens": None
        if photo.hfov_deg is None
        else lambda: fc.measure(
            _camera(photo, lens=True), wall, None, openings,
            wall_height_m=height_m, occluded_share=occ,
        ),
        "vanishing": lambda: fc.measure(
            none, wall, None, openings, wall_height_m=height_m, occluded_share=occ
        ),
        "square_on": lambda: fc.measure(
            none, wall, None, openings, wall_height_m=height_m, occluded_share=occ, no_lens=True
        ),
        "four_corners": lambda: fc.measure(
            none, wall, length_m, openings, wall_height_m=height_m, occluded_share=occ
        ),
        "typed_length": lambda: fc.measure(
            none, wall, length_m, openings, occluded_share=occ, no_lens=True
        ),
    }  # fmt: skip
    out: list[Row] = []
    done: dict[str, Row] = {}
    for method, fn in runs.items():
        if fn is None:
            row = Row(**base, method=method, refused="no lens in the photo's file")
        else:
            got, seconds = _call(fn)
            if got.code is not None or got.height_m is None:
                why = "; ".join(f"{c}: {w}" for _, c, w in got.refusals) or "refused"
                row = Row(
                    **base, method=method, refused=why, bound_pct=got.no_lens_bound_pct,
                    seconds=seconds,
                )  # fmt: skip
            else:
                row = Row(
                    **base,
                    method=method,
                    refused=None,
                    pct=_score(f, got),
                    bound_pct=got.no_lens_bound_pct,
                    view_deg=view_deg,
                    seconds=seconds,
                )
        done[method] = row
        out.append(row)
    vp = done["vanishing"]
    pick = vp if vp.refused is None else done["square_on"]
    out.append(
        Row(
            **{**asdict(pick), "method": "refusals_only", "pct": dict(pick.pct)},
        )
    )
    return out


def view_of(pair: rulers.Pair) -> float | None:
    """How far the photo is from square-on, by the file's lens (None without one)."""
    if pair.draft.wall is None or pair.photo.hfov_deg is None:
        return None
    got = fc.measure(
        _camera(pair.photo, lens=True), pair.draft.wall, None,
        wall_height_m=pair.facade.eave.ft * FT_M,
    )  # fmt: skip
    return got.view_deg


def run_rows(pairs_: Sequence[rulers.Pair]) -> list[Row]:
    return [r for p in pairs_ for r in measure_placing(p, view_of(p))]


# ------------------------------------------------------------------ through the product


@dataclass(frozen=True, slots=True)
class ProductRow:
    source: str
    facade: str
    photo: str
    setup: str  # file, none, no_lens
    whole_side: bool
    refused: str | None
    left_sf: float | None = None
    wall_net_pct: float | None = None
    agrees: bool | None = None
    sized: str | None = None  # no_lens: four corners or near square-on


def run_product(
    pairs_: Sequence[rulers.Pair],
    sources: Mapping[str, md.ShellSource],
    drawn: Sequence[mfb.Wall],
) -> list[ProductRow]:
    """Section 186's ``side`` method through :func:`basis.domain.traced.measure`, with the
    file's lens, with none, and with none and ``no_lens``."""
    by_id = {w.facade: w for w in drawn}
    out: list[ProductRow] = []
    for p in pairs_:
        for setup in ("file", "none", "no_lens"):
            row = wps.measure(p, sources, by_id, lens=setup == "file", method="side")
            sized: str | None = None
            if setup == "no_lens" and row.refused != "no lidar points stored for the house":
                row, sized = _no_lens_side(p, sources, by_id)
            drawn_wall = by_id[p.facade.id]
            net = drawn_wall.gross_sf - drawn_wall.openings_sf
            out.append(
                ProductRow(
                    source=p.source,
                    facade=p.facade.id,
                    photo=p.photo.id,
                    setup=setup,
                    whole_side=row.whole_side,
                    refused=row.refused,
                    left_sf=row.left_sf,
                    wall_net_pct=None
                    if row.wall_net_sf is None
                    else 100.0 * (row.wall_net_sf - net) / net,
                    agrees=row.agrees,
                    sized=sized,
                )
            )
    return out


def _no_lens_side(
    pair: rulers.Pair, sources: Mapping[str, md.ShellSource], by_id: Mapping[str, mfb.Wall]
) -> tuple[wps.Row, str | None]:
    """:func:`evals.wall_photo_sized.measure`'s side method with ``no_lens: v1`` on the wall."""
    f = pair.facade
    source = sources[f.house]
    building = md.building_walls(source)
    found = md.side_rulers(source)
    base = wps.measure(pair, sources, by_id, lens=False, method="side")
    if isinstance(building, str) or isinstance(found, str) or base.side not in found:
        return base, None
    sent = wps.side_body(pair, building, found[base.side], lens=False)
    if isinstance(sent, str):
        return base, None
    sent["facade"]["no_lens"] = "v1"
    fields = {
        k: getattr(base, k)
        for k in ("source", "facade", "house", "photo", "setup", "method", "whole_side")
    }
    try:
        got = traced.measure(sent)
    except traced.MeasurementError as exc:
        return wps.Row(**fields, refused="; ".join(exc.problems)[:300]), None
    assert got.facade is not None
    m = got.facade
    lidar_row = float(m["building"]["gross_sf"]) * (1 - mfb.SHARE)
    check = m.get("side") or {}
    return (
        wps.Row(
            **fields,
            refused=None,
            row_sf=float(got.quantity),
            lidar_row_sf=lidar_row,
            change_sf=float(got.quantity) - lidar_row,
            true_change_sf=by_id[f.id].change_sf,
            wall_net_sf=float(m["net_sf"]),
            gap_pct=None if not check else float(check["gap_pct"]),
            agrees=None if not check else bool(check["whole_side"]),
        ),
        m["no_lens"]["sized"],
    )


# ------------------------------------------------------------------ the obliqueness sweep


def photographed(
    length_m: float,
    height_m: float,
    yaw_deg: float,
    pitch_deg: float,
    focal_35mm: float,
    frame: tuple[int, int] = SWEEP_FRAME,
) -> tuple[Callable[..., tuple[float, float]], fc.Camera]:
    """A pinhole camera aimed at the middle of a ``length_m`` x ``height_m`` wall, turned
    ``yaw_deg`` from its normal and pitched up ``pitch_deg``, far enough back that the wall
    fills about 70 % of the frame's width: the function taking a point of the wall (metres from
    its bottom-left corner, and ``z`` metres in front of it: a porch post, EVAL_REPORT 204) to
    the photo's pixels, and the camera with its field of view."""
    w, h = frame
    hfov = 2 * math.degrees(
        math.atan(w / math.hypot(w, h) * fc.FRAME_35MM_DIAGONAL_MM / 2 / focal_35mm)
    )
    f = w / 2 / math.tan(math.radians(hfov) / 2)
    distance = max(length_m / 0.7, height_m / 0.7 * w / h) * f / w
    yaw, pitch = math.radians(yaw_deg), math.radians(pitch_deg)
    centre = (length_m / 2, height_m / 2, 0.0)
    eye = (
        centre[0] + distance * math.sin(yaw) * math.cos(pitch),
        centre[1] - distance * math.sin(pitch),
        centre[2] + distance * math.cos(yaw) * math.cos(pitch),
    )
    fwd = [c - e for c, e in zip(centre, eye, strict=True)]
    n = math.sqrt(sum(c * c for c in fwd))
    fwd = [c / n for c in fwd]
    right = [-fwd[2], 0.0, fwd[0]]  # fwd x up, with up = (0, 1, 0)
    n = math.hypot(right[0], right[2])
    right = [c / n for c in right]
    down = [
        fwd[1] * right[2] - fwd[2] * right[1],
        fwd[2] * right[0] - fwd[0] * right[2],
        fwd[0] * right[1] - fwd[1] * right[0],
    ]

    def project(x: float, y: float, z: float = 0.0) -> tuple[float, float]:
        d = (x - eye[0], y - eye[1], z - eye[2])
        px, py, pz = (
            sum(a * b for a, b in zip(axis, d, strict=True)) for axis in (right, down, fwd)
        )
        return f * px / pz + w / 2, f * py / pz + h / 2

    return project, fc.Camera(w, h, hfov)


@dataclass(frozen=True, slots=True)
class SweepCell:
    lens_35mm: float
    yaw: int
    pitch: int
    method: str
    tries: int
    measured: int
    dim_abs_pct: float | None  # the dimension the photo gives (length; height for typed_length)
    net_abs_pct: float | None
    bound_pct: float | None  # the mean bound, square-on methods


def sweep(
    facades: Sequence[ft.Facade], *, repeats: int = SWEEP_REPEATS, seed: int = 187
) -> list[SweepCell]:
    """Every method on every drawn wall photographed at every turn and pitch, with
    :data:`SWEEP_NOISE_PX` of Gaussian noise on each corner (module doc)."""
    rng = random.Random(seed)
    cells: list[SweepCell] = []
    for lens in SWEEP_LENS_35MM:
        for yaw in SWEEP_YAW:
            for pitch in SWEEP_PITCH:
                found: dict[str, list[tuple[float | None, float | None, float | None]]] = {
                    m: [] for m in METHODS if m != "refusals_only"
                }
                found["refusals_only"] = []
                for f in facades:
                    L, H = f.length.ft * FT_M, f.eave.ft * FT_M
                    project, camera = photographed(L, H, yaw, pitch, lens)

                    def quad(
                        x0: float,
                        y0: float,
                        x1: float,
                        y1: float,
                        at: Callable[[float, float], tuple[float, float]] = project,
                    ) -> fc.Quad:
                        pts = [at(x0, y0), at(x1, y0), at(x1, y1), at(x0, y1)]
                        return fc.Quad(
                            *(
                                (x + rng.gauss(0, SWEEP_NOISE_PX), y + rng.gauss(0, SWEEP_NOISE_PX))
                                for x, y in pts
                            )
                        )

                    for _ in range(repeats):
                        wall = quad(0.0, 0.0, L, H)
                        openings = [
                            fc.Opening(
                                o.kind,
                                quad(
                                    o.left_ft * FT_M,
                                    o.sill_ft * FT_M,
                                    (o.left_ft + o.width_ft) * FT_M,
                                    (o.sill_ft + o.height_ft) * FT_M,
                                ),
                            )
                            for o in f.openings
                        ]
                        none = fc.Camera(camera.width_px, camera.height_px, None)
                        got = {
                            "lens": fc.measure(camera, wall, None, openings, wall_height_m=H),
                            "vanishing": fc.measure(none, wall, None, openings, wall_height_m=H),
                            "square_on": fc.measure(
                                none, wall, None, openings, wall_height_m=H, no_lens=True
                            ),
                            "four_corners": fc.measure(none, wall, L, openings, wall_height_m=H),
                            "typed_length": fc.measure(none, wall, L, openings, no_lens=True),
                        }
                        got["refusals_only"] = (
                            got["vanishing"] if got["vanishing"].code is None else got["square_on"]
                        )
                        net = L * H - sum(o.width_ft * o.height_ft for o in f.openings) * FT_M**2
                        for m, g in got.items():
                            if g.code is not None or g.wall_length_m is None or g.height_m is None:
                                found[m].append((None, None, g.no_lens_bound_pct))
                                continue
                            dim = (
                                (g.height_m - H) / H
                                if m == "typed_length"
                                else (g.wall_length_m - L) / L
                            )
                            assert g.net_m2 is not None
                            found[m].append(
                                (
                                    100 * abs(dim),
                                    100 * abs(g.net_m2 - net) / net,
                                    g.no_lens_bound_pct,
                                )
                            )
                for m, values in found.items():
                    ok = [v for v in values if v[0] is not None]
                    bounds = [v[2] for v in values if v[2] is not None]
                    cells.append(
                        SweepCell(
                            lens,
                            yaw,
                            pitch,
                            m,
                            len(values),
                            len(ok),
                            statistics.fmean(v[0] for v in ok if v[0] is not None) if ok else None,
                            statistics.fmean(v[1] for v in ok if v[1] is not None) if ok else None,
                            statistics.fmean(bounds) if bounds else None,
                        )
                    )
    return cells


# ------------------------------------------------------------------ the tables


def _mean(values: Sequence[float]) -> float | None:
    return statistics.fmean(values) if values else None


def compare(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """Per whose corners: each method on the placings every no-lens method and the lens method
    could be tried on, and separately on the placings all of them measured."""
    out: list[dict[str, Any]] = []
    for who in ("engineer", "model"):
        mine = [r for r in rows if ("engineer" if r.source == "engineer" else "model") == who]
        keyed: dict[tuple[str, str, str], dict[str, Row]] = {}
        for r in mine:
            keyed.setdefault((r.source, r.facade, r.photo), {})[r.method] = r
        for scope in ("all placings", "with a lens in the file"):
            groups = [
                v for v in keyed.values() if scope == "all placings" or v["lens"].lens_in_file
            ]
            for m in METHODS:
                done = [v[m] for v in groups if v[m].refused is None]
                line: dict[str, Any] = {
                    "who": who,
                    "scope": scope,
                    "method": m,
                    "placings": len(groups),
                    "measured": len(done),
                    "seconds_median": None
                    if not [r.seconds for r in done if r.seconds is not None]
                    else statistics.median(r.seconds for r in done if r.seconds is not None),
                }
                for q in QUANTITIES:
                    line[q] = _mean([abs(r.pct[q]) for r in done if q in r.pct])
                out.append(line)
    return out


def head_to_head(rows: Sequence[Row], a: str, b: str) -> dict[str, Any]:
    """Two methods on the placings both measured: the net face's mean absolute error."""
    keyed: dict[tuple[str, str, str], dict[str, Row]] = {}
    for r in rows:
        keyed.setdefault((r.source, r.facade, r.photo), {})[r.method] = r
    both = [
        v
        for v in keyed.values()
        if v[a].refused is None and v[b].refused is None
        and "net_sf" in v[a].pct and "net_sf" in v[b].pct
    ]  # fmt: skip
    return {
        "a": a,
        "b": b,
        "placings": len(both),
        "a_net_pct": _mean([abs(v[a].pct["net_sf"]) for v in both]),
        "b_net_pct": _mean([abs(v[b].pct["net_sf"]) for v in both]),
        "a_dim_pct": _mean(
            [abs(v[a].pct.get("length_ft", v[a].pct.get("eave_height_ft", 0.0))) for v in both]
        ),
        "b_dim_pct": _mean(
            [abs(v[b].pct.get("length_ft", v[b].pct.get("eave_height_ft", 0.0))) for v in both]
        ),
    }


def per_wall(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """The engineer's corners, per drawn wall and photo: each method's length (or height) and
    net-face errors, and the square-on bound."""
    out: list[dict[str, Any]] = []
    keyed: dict[tuple[str, str], dict[str, Row]] = {}
    for r in rows:
        if r.source == "engineer":
            keyed.setdefault((r.facade, r.photo), {})[r.method] = r
    for (facade, photo), v in keyed.items():
        line: dict[str, Any] = {
            "facade": facade,
            "photo": photo,
            "lens_in_file": v["lens"].lens_in_file,
            "view_deg": v["square_on"].view_deg or v["lens"].view_deg,
            "bound_pct": v["square_on"].bound_pct,
        }
        for m in METHODS:
            r = v[m]
            dim = "eave_height_ft" if m == "typed_length" else "length_ft"
            line[m] = (
                {"refused": (r.refused or "")[:90]}
                if r.refused is not None
                else {"dim_pct": r.pct.get(dim), "net_pct": r.pct.get("net_sf")}
            )
        out.append(line)
    return out


def by_view(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """The placings whose file has a lens, by how far from square-on they are: how many each
    no-lens method measured, and its length error."""
    bins = ((0, 10), (10, 20), (20, 35), (35, 90))
    out: list[dict[str, Any]] = []
    for lo, hi in bins:
        for m in ("lens", "vanishing", "square_on", "typed_length", "four_corners"):
            chosen = [
                r
                for r in rows
                if r.method == m and r.lens_in_file
                and _view_for(rows, r) is not None and lo <= (_view_for(rows, r) or 0) < hi
            ]  # fmt: skip
            done = [r for r in chosen if r.refused is None]
            dim = "eave_height_ft" if m == "typed_length" else "length_ft"
            out.append(
                {
                    "view": f"{lo} to {hi}",
                    "method": m,
                    "placings": len(chosen),
                    "measured": len(done),
                    "dim_pct": _mean([abs(r.pct[dim]) for r in done if dim in r.pct]),
                    "net_pct": _mean([abs(r.pct["net_sf"]) for r in done if "net_sf" in r.pct]),
                }
            )
    return out


_VIEWS: dict[tuple[str, str, str], float | None] = {}


def _view_for(rows: Sequence[Row], r: Row) -> float | None:
    key = (r.source, r.facade, r.photo)
    if key not in _VIEWS:
        lens = next(
            (x for x in rows if x.method == "lens" and (x.source, x.facade, x.photo) == key), None
        )
        _VIEWS[key] = None if lens is None else lens.view_deg
    return _VIEWS[key]


def product_summary(rows: Sequence[ProductRow]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for who in ("engineer", "model"):
        for setup in ("file", "none", "no_lens"):
            mine = [
                r
                for r in rows
                if ("engineer" if r.source == "engineer" else "model") == who and r.setup == setup
                and r.refused != "no lidar points stored for the house"
            ]  # fmt: skip
            done = [r for r in mine if r.refused is None]
            whole = [r for r in done if r.whole_side]
            part = [r for r in done if not r.whole_side]
            out.append(
                {
                    "who": who,
                    "setup": setup,
                    "placings": len(mine),
                    "measured": len(done),
                    "left_sf": _mean([abs(r.left_sf) for r in done if r.left_sf is not None]),
                    "wall_net_pct": _mean(
                        [abs(r.wall_net_pct) for r in done if r.wall_net_pct is not None]
                    ),
                    "whole_side_agree": f"{sum(1 for r in whole if r.agrees)} of {len(whole)}",
                    "part_agree": f"{sum(1 for r in part if r.agrees)} of {len(part)}",
                    "four_corners": sum(1 for r in done if r.sized == "four corners"),
                }
            )
    return out


def _f(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def markdown(
    rows: Sequence[Row],
    product: Sequence[ProductRow],
    cells: Sequence[SweepCell],
    repeats: int = SWEEP_REPEATS,
) -> str:
    lines = ["# A wall photo sized without its lens (EVAL_REPORT 187)", ""]
    lines += [
        "## Each method on the HABS placings, the drawing's dimensions as the rulers",
        "",
        "Mean absolute error against the drawing, on the placings each method measured.",
        "",
        "| Whose corners | Placings | Method | Measured | Length | Height | Openings | Net face "
        "| ms a wall |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in compare(rows):
        lines.append(
            f"| {s['who']} | {s['scope']} ({s['placings']}) | {METHODS[s['method']]} | "
            f"{s['measured']} | {_f(s['length_ft'])} % | {_f(s['eave_height_ft'])} % | "
            f"{_f(s['openings_sf'])} % | {_f(s['net_sf'])} % | "
            f"{_f(None if s['seconds_median'] is None else 1000 * s['seconds_median'], 2)} |"
        )
    lines += ["", "## Head to head, same placings (net face, the dimension the photo gave)", ""]
    for a, b in (
        ("lens", "square_on"),
        ("lens", "vanishing"),
        ("vanishing", "square_on"),
        ("lens", "four_corners"),
        ("lens", "typed_length"),
    ):
        h = head_to_head(rows, a, b)
        lines.append(
            f"* {METHODS[a]} against {METHODS[b]}: {h['placings']} placings, net "
            f"{_f(h['a_net_pct'])} % / {_f(h['b_net_pct'])} %, dimension {_f(h['a_dim_pct'])} % / "
            f"{_f(h['b_dim_pct'])} %"
        )
    lines += [
        "",
        "## Per wall, the engineer's corners",
        "",
        "| Wall | Photo | Lens in file | View, deg | Bound, % | " + " | ".join(METHODS) + " |",
        "|---|---|---|---|---|" + "---|" * len(METHODS),
    ]
    for w in per_wall(rows):
        cells_ = []
        for m in METHODS:
            v = w[m]
            cells_.append(
                v["refused"][:40]
                if "refused" in v
                else f"{_f(v['dim_pct'], 1)} / {_f(v['net_pct'], 1)}"
            )
        lines.append(
            f"| {w['facade']} | {w['photo']} | {'yes' if w['lens_in_file'] else 'no'} | "
            f"{_f(w['view_deg'], 0)} | {_f(w['bound_pct'], 1)} | " + " | ".join(cells_) + " |"
        )
    lines += [
        "",
        "## By how far from square-on (photos with a lens in the file, the lens's view angle)",
        "",
        "| View, deg | Method | Placings | Measured | Dimension | Net face |",
        "|---|---|---|---|---|---|",
    ]
    for v in by_view(rows):
        lines.append(
            f"| {v['view']} | {v['method']} | {v['placings']} | {v['measured']} | "
            f"{_f(v['dim_pct'])} % | {_f(v['net_pct'])} % |"
        )
    lines += [
        "",
        "## Through the product, the lidar side as the ruler (section 186's side method)",
        "",
        "| Whose corners | Lens | Placings | Measured | Row left, SF | Wall's own net | "
        "Whole side agree | Part agree | By four corners |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in product_summary(product):
        lines.append(
            f"| {s['who']} | {s['setup']} | {s['placings']} | {s['measured']} | "
            f"{_f(s['left_sf'])} | {_f(s['wall_net_pct'])} % | {s['whole_side_agree']} | "
            f"{s['part_agree']} | {s['four_corners']} |"
        )
    lines += [
        "",
        f"## The obliqueness sweep ({repeats} repeats of each drawn wall, {SWEEP_NOISE_PX:g} px "
        f"corner noise)",
        "",
        "Measured share, then the mean absolute error of the dimension the photo gives "
        "(length; height for the typed length) and of the net face.",
        "",
        "| Lens, mm | Turn, deg | Pitch, deg | "
        + " | ".join(m for m in METHODS)
        + " | Square-on bound |",
        "|---|---|---|" + "---|" * (len(METHODS) + 1),
    ]
    keyed: dict[tuple[float, int, int], dict[str, SweepCell]] = {}
    for c in cells:
        keyed.setdefault((c.lens_35mm, c.yaw, c.pitch), {})[c.method] = c
    for (lens, yaw, pitch), v in keyed.items():
        parts = []
        for m in METHODS:
            c = v[m]
            parts.append(
                f"{100 * c.measured / c.tries:.0f} %: {_f(c.dim_abs_pct)} / {_f(c.net_abs_pct)}"
            )
        lines.append(
            f"| {lens:g} | {yaw} | {pitch} | " + " | ".join(parts)
            + f" | {_f(v['square_on'].bound_pct)} % |"
        )  # fmt: skip
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ the run


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    root = mf.data_root() / "measure_truth"
    parser.add_argument("--out", type=Path, help="a new folder for the record (not with --dry-run)")
    parser.add_argument("--truth", type=Path, default=ft.FIXTURES)
    parser.add_argument("--clicks", type=Path, default=root / "clicks" / "engineer")
    parser.add_argument("--points", type=Path, default=root / "geo", help="stored lidar points")
    parser.add_argument("--replay", type=Path, help="a recorded M3 run (its m3_outcomes.json)")
    parser.add_argument("--repeats", type=int, default=SWEEP_REPEATS)
    parser.add_argument("--dry-run", action="store_true", help="synthetic inputs (CI)")
    args = parser.parse_args(argv)
    if args.out is None and not args.dry_run:
        parser.error("--out is required (except with --dry-run)")
    return args


def dry_run() -> dict[str, Any]:
    """Every method on one synthetic 12 x 6 m wall with a 1.2 x 1.5 m window, photographed
    square-on and 30 degrees turned with a 26 mm lens: what each measured or why it refused."""
    out: dict[str, Any] = {}
    for yaw in (0, 30):
        project, camera = photographed(12.0, 6.0, yaw, 0, 26.0)
        wall = fc.Quad(project(0, 0), project(12, 0), project(12, 6), project(0, 6))
        window = fc.Opening(
            "window", fc.Quad(project(3, 1), project(4.2, 1), project(4.2, 2.5), project(3, 2.5))
        )
        none = fc.Camera(camera.width_px, camera.height_px, None)
        got = {
            "lens": fc.measure(camera, wall, None, [window], wall_height_m=6.0),
            "vanishing": fc.measure(none, wall, None, [window], wall_height_m=6.0),
            "square_on": fc.measure(none, wall, None, [window], wall_height_m=6.0, no_lens=True),
            "four_corners": fc.measure(none, wall, 12.0, [window], wall_height_m=6.0),
            "typed_length": fc.measure(none, wall, 12.0, [window], no_lens=True),
        }
        out[f"turned {yaw}"] = {
            m: {
                "code": g.code,
                "length_m": None if g.wall_length_m is None else round(g.wall_length_m, 3),
                "height_m": None if g.height_m is None else round(g.height_m, 3),
                "openings_m2": None if g.openings_m2 is None else round(g.openings_m2, 3),
                "bound_pct": None if g.no_lens_bound_pct is None else round(g.no_lens_bound_pct, 2),
            }
            for m, g in got.items()
        }
    return out


def run(args: argparse.Namespace) -> int:
    if args.dry_run:
        print(json.dumps(dry_run(), indent=1))
        return 0
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    facades = ft.load_all(args.truth)
    for path in sorted(args.truth.glob("*.json")):
        rec.dataset(path, name=f"measure_facades/{path.stem}")
    outcomes: list[dict[str, Any]] = []
    if args.replay is not None:
        path = args.replay / mf.OUTCOMES_FILE
        outcomes = json.loads(path.read_text(encoding="utf-8"))
        rec.input("m3_replay", path)
    rec.input("clicks", args.clicks)
    placed = rulers.pairs(facades, args.clicks, outcomes)
    rows = run_rows(placed)
    drawn = mfb.walls(facades)
    sources = wps.stored_shells(args.points, facades)
    product = run_product(placed, sources, drawn)
    cells = sweep(facades, repeats=args.repeats)
    for r in rows:
        rec.case(
            f"{r.source}/{r.method}/{r.facade}/{r.photo}",
            "passed" if r.refused is None else "failed",
            detail={"refused": r.refused, "pct": r.pct, "bound_pct": r.bound_pct},
        )
    doc = {
        "methods": METHODS,
        "constants": {
            "max_focal_35mm": fc.NO_LENS_MAX_FOCAL_35MM,
            "tolerance_pct": fc.NO_LENS_TOLERANCE_PCT,
        },
        "compare": compare(rows),
        "per_wall": per_wall(rows),
        "by_view": by_view(rows),
        "product": product_summary(product),
        "sweep": [asdict(c) for c in cells],
        "rows": [asdict(r) for r in rows],
        "product_rows": [asdict(r) for r in product],
    }
    out = args.out / "wall_photo_no_lens.json"
    out.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    (args.out / "wall_photo_no_lens.md").write_text(
        markdown(rows, product, cells, args.repeats), encoding="utf-8"
    )
    measured = sum(1 for r in rows if r.refused is None)
    print(f"{len(placed)} placings, {len(rows)} rows, {measured} measured: {out}")
    rec.finish({"placings": len(placed), "rows": len(rows), "measured": measured})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
