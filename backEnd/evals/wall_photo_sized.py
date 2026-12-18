"""A wall photo sized by the side of the building it is tied to, against the building's one eave
height (EVAL_REPORT 186). No model is called and nothing is paid: the corners are the
engineer's recorded clicks and, with ``--replay``, the models' recorded answers; the lidar
points are stored.

Section 157 sized every wall photo by the building's one lidar wall height and completed the
building's siding row from the lidar (``measure_facade_building``, the ``eave`` method here).
Section 186 sends the side the photo is tied to instead (``measurement.facade.side``, the
``side`` method): the side's own height (section 153) sizes the wall, the length the photo then
gives is checked against the side's width, and where the two agree within 10 % the wall is
re-measured with both (section 152.3's agreeing-side rule). Both methods go through the
product's own functions end to end: the house's lidar shell stored as the gather stores it (with
its sides' ground), :func:`basis.domain.measure_drafts.building_walls` and
:func:`~basis.domain.measure_drafts.side_rulers`, the tie by the facade's compass name
(:func:`basis.geo.photo_walls.tie`), and :func:`basis.domain.traced.measure` with ``building``.

For each placing and lens: what the row is still wrong by on this wall's account under each
method (section 157's measure: the row's change against the drawing's change), which method is
nearer, and how the width check classed the wall against the walls known to be a whole side
(:data:`evals.measure_facades.WHOLE_SIDE`).

Run from ``backEnd/``::

    uv run python -m evals.wall_photo_sized --out <folder> [--replay <a recorded M3 run>]

``--dry-run`` runs both methods on a synthetic photographed wall (what CI runs).
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

from basis.domain import measure_drafts as md
from basis.domain import traced
from basis.geo import facade as fc
from basis.geo import photo_walls as pw
from basis.geo import shell
from evals import lidar_setups, measure_eval, record
from evals import measure_facade_building as mfb
from evals import measure_facade_rulers as rulers
from evals import measure_facade_truth as ft
from evals import measure_facades as mf
from evals import measure_truth as mt

COMPONENT: Final = "wall_photo_sized"
VERSION: Final = "v1"
METHODS: Final[dict[str, str]] = {
    "eave": "The building's one lidar wall height (section 157)",
    "side": "The tied side: its own height, and its width where the photo agrees (section 186)",
}


@dataclass(frozen=True, slots=True)
class Row:
    """One placing, one lens, one method, through the product."""

    source: str
    facade: str
    house: str
    photo: str
    setup: str  # mfb.SETUPS
    method: str  # METHODS
    whole_side: bool  # the drawn wall is a whole side of the outline (mf.WHOLE_SIDE)
    refused: str | None
    row_sf: float | None = None
    lidar_row_sf: float | None = None
    change_sf: float | None = None
    true_change_sf: float | None = None
    wall_net_sf: float | None = None
    wall_length_ft: float | None = None
    ruler: str | None = None  # height or both
    side: str | None = None
    side_width_ft: float | None = None
    side_height_ft: float | None = None
    gap_pct: float | None = None
    agrees: bool | None = None  # the photo's length within 10 % of the side's width

    @property
    def left_sf(self) -> float | None:
        """What the row is still wrong by on this wall's account (section 157)."""
        if self.change_sf is None or self.true_change_sf is None:
            return None
        return self.change_sf - self.true_change_sf


def _side_word(facade_id: str) -> str:
    return facade_id.rsplit("-", 1)[1]


def stored_shells(geo: Path | None, facades: Sequence[ft.Facade]) -> dict[str, md.ShellSource]:
    """Each house's lidar shell as the gather stores it, with its sides' ground (section 153;
    the gather keeps it under ``GEO_SHELL_SIDE_GRADES``)."""
    known = {h.id: h for h in mt.load_all()}
    out: dict[str, md.ShellSource] = {}
    for house in dict.fromkeys(f.house for f in facades):
        got = None if geo is None else measure_eval.house_points(geo, house)
        if got is None:
            continue
        points, meta = got
        h = known[house]
        s = shell.derive(
            points,
            h.location.lon,
            h.location.lat,
            measure_eval.mercator_box(meta["box_lonlat"]),
            **lidar_setups.SETUPS[rulers.SHELL_SETUP].derive,
        )
        rec = shell.as_record(s)
        walls = tuple(s.wall_outline_m)
        if len(walls) >= 3 and s.eave_main_m is not None:
            named = [(n, a) for n, a, _, _ in fc.sides(walls)]
            grades = shell.side_grades(points, h.location.lon, h.location.lat, s, named)
            rec["side_grades"] = shell.side_grades_record(grades)
        out[house] = md.ShellSource(mfb.GATHER, None, None, rec)
    return out


def side_body(
    pair: rulers.Pair, building: md.BuildingWalls, ruler: md.SideRuler, *, lens: bool
) -> dict[str, Any] | str:
    """Section 157's body with the tied side as the ruler in place of the wall height."""
    sent = mfb.body(pair, building, lens=lens)
    if isinstance(sent, str):
        return sent
    facade = sent["facade"]
    del facade["wall_height_ft"], facade["wall_height_from"]
    facade["side"] = {**ruler.body(), "tied_by": "compass word"}
    return sent


def measure(
    pair: rulers.Pair,
    sources: Mapping[str, md.ShellSource],
    drawn: Mapping[str, mfb.Wall],
    *,
    lens: bool,
    method: str,
) -> Row:
    f = pair.facade
    base: dict[str, Any] = {
        "source": pair.source,
        "facade": f.id,
        "house": f.house,
        "photo": pair.photo.id,
        "setup": "file" if lens else "none",
        "method": method,
        "whole_side": f.id in mf.WHOLE_SIDE,
    }
    source = sources.get(f.house)
    if source is None:
        return Row(**base, refused="no lidar points stored for the house")
    building = md.building_walls(source)
    if isinstance(building, str):
        return Row(**base, refused=f"no walls from the shell ({building})")
    tied: dict[str, Any] = {}
    if method == "side":
        found = md.side_rulers(source)
        ring = md.wall_ring_m(source.shell["wall_outline"])
        wall = pw.tie(_side_word(f.id), ring, None)
        if isinstance(found, str) or wall is None or wall.side not in found:
            return Row(**base, refused="the outline has no side by that name")
        ruler = found[wall.side]
        tied = {
            "side": ruler.side,
            "side_width_ft": float(ruler.width_ft),
            "side_height_ft": float(ruler.height_ft),
        }
        sent = side_body(pair, building, ruler, lens=lens)
    else:
        sent = mfb.body(pair, building, lens=lens)
    if isinstance(sent, str):
        return Row(**base, refused=sent, **tied)
    try:
        got = traced.measure(sent)
    except traced.MeasurementError as exc:
        return Row(**base, refused="; ".join(exc.problems)[:300], **tied)
    assert got.facade is not None
    m = got.facade
    whole = m["building"]
    lidar_row = float(whole["gross_sf"]) * (1 - mfb.SHARE)
    length = m.get("length_ft")
    check = m.get("side") or {}
    return Row(
        **base,
        refused=None,
        row_sf=float(got.quantity),
        lidar_row_sf=lidar_row,
        change_sf=float(got.quantity) - lidar_row,
        true_change_sf=drawn[f.id].change_sf,
        wall_net_sf=float(m["net_sf"]),
        wall_length_ft=None if length is None else float(length),
        ruler=m.get("ruler"),
        gap_pct=None if not check else float(check["gap_pct"]),
        agrees=None if not check else bool(check["whole_side"]),
        **tied,
    )


def run_rows(
    pairs_: Sequence[rulers.Pair],
    sources: Mapping[str, md.ShellSource],
    drawn: Sequence[mfb.Wall],
) -> list[Row]:
    by_id = {w.facade: w for w in drawn}
    return [
        measure(p, sources, by_id, lens=lens, method=method)
        for p in pairs_
        for lens in (True, False)
        for method in METHODS
    ]


# ------------------------------------------------------------------ the tables


def _mean(values: Sequence[float]) -> float | None:
    return statistics.fmean(values) if values else None


def compare(rows: Sequence[Row], drawn: Sequence[mfb.Wall]) -> list[dict[str, Any]]:
    """Per whose corners, lens and method: the row's error on the wall's account, on the
    placings both methods measured (so the two are scored on the same walls), and how the side
    method's row compares with the eave method's placing by placing."""
    by_id = {w.facade: w for w in drawn}
    out: list[dict[str, Any]] = []
    for who in dict.fromkeys("engineer" if r.source == "engineer" else "model" for r in rows):
        for setup in mfb.SETUPS:
            mine = [
                r
                for r in rows
                if ("engineer" if r.source == "engineer" else "model") == who and r.setup == setup
            ]
            keyed: dict[tuple[str, str, str], dict[str, Row]] = {}
            for r in mine:
                keyed.setdefault((r.source, r.facade, r.photo), {})[r.method] = r
            both = [
                v for v in keyed.values() if all(m in v and v[m].refused is None for m in METHODS)
            ]
            line: dict[str, Any] = {
                "who": who,
                "setup": setup,
                "placings": len(keyed),
                "measured": {
                    m: sum(1 for v in keyed.values() if v[m].refused is None) for m in METHODS
                },
                "common": len(both),
                "walls": len({v["eave"].facade for v in both}),
                "today_sf": _mean([abs(v["eave"].true_change_sf or 0.0) for v in both]),
            }
            for m in METHODS:
                left = [abs(v[m].left_sf or 0.0) for v in both]
                net = [by_id[v[m].facade].gross_sf - by_id[v[m].facade].openings_sf for v in both]
                wall_err = [
                    100 * abs((v[m].wall_net_sf or 0.0) - n) / n
                    for v, n in zip(both, net, strict=True)
                ]
                line[m] = {
                    "wall_net_err_pct": _mean(wall_err),
                    "left_sf": _mean(left),
                    "left_pct_of_wall": _mean(
                        [100 * a / n for a, n in zip(left, net, strict=True)]
                    ),
                    "nearer_than_today": sum(
                        1
                        for v in both
                        if abs(v[m].left_sf or 0.0) < abs(v[m].true_change_sf or 0.0)
                    ),
                    "farther_than_today": sum(
                        1
                        for v in both
                        if abs(v[m].left_sf or 0.0) > abs(v[m].true_change_sf or 0.0)
                    ),
                }
            line["side_nearer"] = sum(
                1
                for v in both
                if abs(v["side"].left_sf or 0.0) < abs(v["eave"].left_sf or 0.0) - 0.05
            )
            line["side_farther"] = sum(
                1
                for v in both
                if abs(v["side"].left_sf or 0.0) > abs(v["eave"].left_sf or 0.0) + 0.05
            )
            line["same"] = len(both) - line["side_nearer"] - line["side_farther"]
            out.append(line)
    return out


def per_side(rows: Sequence[Row], drawn: Sequence[mfb.Wall]) -> list[dict[str, Any]]:
    """Per drawn wall (one side of a house), the engineer's placings with the file's lens:
    each method's row error on the wall's account and the width check's class."""
    out: list[dict[str, Any]] = []
    for w in drawn:
        for setup in mfb.SETUPS:
            mine = [
                r
                for r in rows
                if r.source == "engineer" and r.facade == w.facade and r.setup == setup
            ]
            if not mine:
                continue
            line: dict[str, Any] = {
                "facade": w.facade,
                "setup": setup,
                "whole_side": w.facade in mf.WHOLE_SIDE,
                "drawn_change_sf": w.change_sf,
            }
            for m in METHODS:
                done = [r for r in mine if r.method == m and r.refused is None]
                line[m] = {
                    "placings": len([r for r in mine if r.method == m]),
                    "measured": len(done),
                    "left_sf": _mean([abs(r.left_sf or 0.0) for r in done]),
                    "length_ft": _mean([r.wall_length_ft for r in done if r.wall_length_ft]),
                }
            sided = [r for r in mine if r.method == "side" and r.refused is None]
            line["side_check"] = {
                "side": sided[0].side if sided else None,
                "width_ft": sided[0].side_width_ft if sided else None,
                "height_ft": sided[0].side_height_ft if sided else None,
                "gaps_pct": [round(r.gap_pct or 0.0, 1) for r in sided],
                "agrees": sum(1 for r in sided if r.agrees),
            }
            out.append(line)
    return out


def check_summary(rows: Sequence[Row]) -> dict[str, Any]:
    """The width check against the truth: a whole side should agree; a wall that is part of a
    side should not (section 180.5)."""
    sided = [r for r in rows if r.method == "side" and r.refused is None]
    whole = [r for r in sided if r.whole_side]
    part = [r for r in sided if not r.whole_side]
    return {
        "whole_side": len(whole),
        "whole_side_agree": sum(1 for r in whole if r.agrees),
        "part": len(part),
        "part_agree": sum(1 for r in part if r.agrees),
        "part_agree_facades": sorted({r.facade for r in part if r.agrees}),
    }


def _f(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def markdown(rows: Sequence[Row], drawn: Sequence[mfb.Wall]) -> str:
    lines = ["# A wall photo sized by its side (EVAL_REPORT 186)", ""]
    lines += [
        "## The row on the wall's account, both methods on the same placings",
        "",
        "| Whose corners | Lens | Placings | Measured (eave / side) | Both | Walls | Today | "
        "Eave method | Side method | Side nearer | Side farther | Same | Wall's own net face, "
        "eave / side |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in compare(rows, drawn):
        e, d = s["eave"], s["side"]
        lines.append(
            f"| {s['who']} | {mfb.SETUPS[s['setup']]} | {s['placings']} | "
            f"{s['measured']['eave']} / {s['measured']['side']} | {s['common']} | {s['walls']} | "
            f"{_f(s['today_sf'])} SF | {_f(e['left_sf'])} SF ({_f(e['left_pct_of_wall'])} %) | "
            f"{_f(d['left_sf'])} SF ({_f(d['left_pct_of_wall'])} %) | {s['side_nearer']} | "
            f"{s['side_farther']} | {s['same']} | {_f(e['wall_net_err_pct'])} % / "
            f"{_f(d['wall_net_err_pct'])} % |"
        )
    lines += [
        "",
        "## Per side, the engineer's corners",
        "",
        "| Wall | Lens | A whole side | Eave: measured, left | Side: measured, left | "
        "Side width, ft | Gaps, % | Agree |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in per_side(rows, drawn):
        e, d, c = s["eave"], s["side"], s["side_check"]
        lines.append(
            f"| {s['facade']} | {s['setup']} | {'yes' if s['whole_side'] else 'no'} | "
            f"{e['measured']}/{e['placings']}, {_f(e['left_sf'])} SF | "
            f"{d['measured']}/{d['placings']}, {_f(d['left_sf'])} SF | {_f(c['width_ft'])} | "
            f"{', '.join(f'{g:+.1f}' for g in c['gaps_pct']) or '-'} | {c['agrees']} |"
        )
    c = check_summary(rows)
    lines += [
        "",
        f"Width check: {c['whole_side_agree']} of {c['whole_side']} whole-side placings agree; "
        f"{c['part_agree']} of {c['part']} placings of part of a side agree "
        f"({', '.join(c['part_agree_facades']) or 'none'}).",
    ]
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
    parser.add_argument("--dry-run", action="store_true", help="synthetic inputs (CI)")
    args = parser.parse_args(argv)
    if args.out is None and not args.dry_run:
        parser.error("--out is required (except with --dry-run)")
    return args


def _photographed(width_m: float, height_m: float) -> tuple[list[list[float]], float]:
    """A ``width_m`` x ``height_m`` wall photographed 25 degrees off square, pitched up 8
    degrees, from 14 m with a 70 degree lens on a 1024 x 768 photo: its four corners (bottom
    left, bottom right, top right, top left) and the lens's 35 mm equivalent."""
    w, h, hfov = 1024, 768, 70.0
    f = w / 2 / math.tan(math.radians(hfov) / 2)
    yaw, pitch = math.radians(25.0), math.radians(8.0)
    target = (width_m / 2, height_m / 2, 0.0)
    eye = (
        target[0] + 14 * math.sin(yaw) * math.cos(pitch),
        target[1] - 14 * math.sin(pitch),
        target[2] + 14 * math.cos(yaw) * math.cos(pitch),
    )
    fwd = [t - e for t, e in zip(target, eye, strict=True)]
    n = math.sqrt(sum(c * c for c in fwd))
    fwd = [c / n for c in fwd]
    right = [fwd[1] * 0 - fwd[2] * 1, fwd[2] * 0 - fwd[0] * 0, fwd[0] * 1 - fwd[1] * 0]
    n = math.sqrt(sum(c * c for c in right))
    right = [c / n for c in right]
    down = [
        fwd[1] * right[2] - fwd[2] * right[1],
        fwd[2] * right[0] - fwd[0] * right[2],
        fwd[0] * right[1] - fwd[1] * right[0],
    ]
    out = []
    for x, y in ((0.0, 0.0), (width_m, 0.0), (width_m, height_m), (0.0, height_m)):
        d = [x - eye[0], y - eye[1], 0.0 - eye[2]]
        px, py, pz = (
            sum(a * b for a, b in zip(axis, d, strict=True)) for axis in (right, down, fwd)
        )
        out.append([f * px / pz + w / 2, f * py / pz + h / 2])
    f35 = w / math.hypot(w, h) * 43.2666 / 2 / math.tan(math.radians(hfov) / 2)
    return out, f35


def dry_run() -> dict[str, Any]:
    """Both rulers on a synthetic house: a 16 x 10 m shell with a 3.2 m eave stored as the
    gather stores it, and its 16 m south wall photographed (a whole side, so the side method
    agrees and re-measures by both) and sent as the 10 m east wall (part of no side: refused
    nothing, flagged)."""
    lat, lon = 41.6, -93.6
    k = math.cos(math.radians(lat))
    ring = [
        [lon + e / k / 111_320.0, lat + n / 110_540.0]
        for e, n in ((-8, -5), (8, -5), (8, 5), (-8, 5))
    ]
    rec = {
        "method": "dry",
        "code": None,
        "wall_outline": ring,
        "overhang_m": 0.0,
        "eave_main_m": 3.2,
    }
    source = md.ShellSource(mfb.GATHER, "Dry_2020", 2020, rec)
    building = md.building_walls(source)
    found = md.side_rulers(source)
    assert not isinstance(building, str) and not isinstance(found, str)
    corners, f35 = _photographed(float(found["south"].width_ft) * 0.3048, 3.2)
    out: dict[str, Any] = {}
    for name in ("south", "east"):
        sent = {
            "unit": "SF",
            "space": "facade",
            "facade": {
                "wall": corners,
                "openings": [],
                "lens": {"focal_length_35mm": f35, "from": "photo"},
                "side": {**found[name].body(), "tied_by": "compass word"},
                "building": building.body(),
            },
            "image": {"source": "a synthetic photo", "document_id": mfb.PHOTO},
            "view": {"kind": "document", "id": mfb.PHOTO, "width": 1024, "height": 768},
        }
        got = traced.measure(sent)
        assert got.facade is not None
        out[name] = {"quantity": str(got.quantity), "side": got.facade["side"]}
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
    drawn = mfb.walls(facades)
    sources = stored_shells(args.points, facades)
    placed = rulers.pairs(facades, args.clicks, outcomes)
    rows = run_rows(placed, sources, drawn)
    for r in rows:
        rec.case(
            f"{r.source}/{r.setup}/{r.method}/{r.facade}/{r.photo}",
            "passed" if r.refused is None else "failed",
            detail={"refused": r.refused, "left_sf": r.left_sf, "gap_pct": r.gap_pct},
        )
    doc = {
        "methods": METHODS,
        "compare": compare(rows, drawn),
        "per_side": per_side(rows, drawn),
        "check": check_summary(rows),
        "rows": [{**asdict(r), "left_sf": r.left_sf} for r in rows],
    }
    out = args.out / "wall_photo_sized.json"
    out.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    (args.out / "wall_photo_sized.md").write_text(markdown(rows, drawn), encoding="utf-8")
    measured = sum(1 for r in rows if r.refused is None)
    print(f"{len(placed)} placings, {len(rows)} rows, {measured} measured: {out}")
    rec.finish({"placings": len(placed), "rows": len(rows), "measured": measured})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
