"""Which known dimension should size a wall photo (EVAL_REPORT 152).

EVAL_REPORT 109 measured a facade on a ground photo with the wall's length as the ruler, and
left open where that length comes from when nobody says which wall of the building the photo
shows. This harness measures the corners that section recorded (an engineer's clicks, and each
vision model's recorded answers: **no model is called**) again under every ruler the product
can have, side by side:

* the wall's length from the drawing (section 109's setup, the baseline);
* the eave height from the lidar shell, the same for every wall of a building, so the photo
  needs no wall picked: the photo then measures the wall's length;
* the lidar eave, then the side of the lidar outline that length agrees with
  (:func:`basis.geo.facade.matching_sides`): both dimensions known, no lens needed;
* each of them with the lens read from the photo's file and with no lens at all (the client's
  photos carry none).

``python -m evals.measure_facade_rulers --out <dir> --points <measure_truth/geo>
--replay <a recorded M3 run>`` writes ``rulers.json`` and ``rulers.md`` and the run's record.
Free: the lidar points are the stored ones, the corners are recorded.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final

from basis.geo import facade as fc
from basis.geo import shell
from evals import lidar_setups, measure_eval, record
from evals import measure_facade_truth as ft
from evals import measure_facades as mf
from evals import measure_truth as mt

COMPONENT: Final = "measure_facade_rulers"
VERSION: Final = "v1"
# The shell as the product derives it today (EVAL_REPORT 150's setup).
SHELL_SETUP: Final = "wall planes"
QUANTITIES: Final = ("length_ft", "eave_height_ft", "openings_sf", "net_sf", "trim_lf")
QUANTITY_NAMES: Final = {
    "length_ft": "Wall length",
    "eave_height_ft": "Wall height",
    "openings_sf": "Openings area",
    "net_sf": "Siding (net face)",
    "trim_lf": "Opening trim",
}
RULERS: Final[dict[str, str]] = {
    "length": "The drawing's wall length; the lens from the photo's file where it has one",
    "length.nolens": "The drawing's wall length; no lens (solved from the wall's own lines)",
    "eave.drawing": "The drawing's eave height; the lens from the file",
    "eave": "The lidar eave height; the lens from the file",
    "eave.nolens": "The lidar eave height; no lens",
    "eave.side": "The lidar eave height, then the outline side its length agrees with "
    "(both known); the lens from the file",
    "eave.side.nolens": "The lidar eave height, then the outline side its length agrees with; "
    "no lens",
    "both": "The drawing's length and the lidar eave together; no lens",
}
# Which rulers a deployment could run with nothing typed by anyone (no drawing).
NO_DRAWING: Final = ("eave", "eave.nolens", "eave.side", "eave.side.nolens")


@dataclass(frozen=True, slots=True)
class House:
    """What the lidar shell gives a house's photos: the main eave and the wall outline."""

    eave_ft: float | None
    walls: tuple[tuple[float, float], ...]
    sides: tuple[tuple[str, float, float, int], ...]  # side, azimuth, width m, edges
    note: str = ""


@dataclass(frozen=True, slots=True)
class Pair:
    """One placing of one facade's corners on one photo."""

    source: str  # who placed the corners
    facade: ft.Facade
    photo: ft.Photo
    draft: mf.Draft


@dataclass(frozen=True, slots=True)
class Row:
    source: str
    ruler: str
    facade: str
    house: str
    photo: str
    lens_in_file: bool
    refused: str | None
    pct: dict[str, float] = field(default_factory=dict)  # signed, against the drawing
    length_ft: float | None = None
    photo_length_ft: float | None = None  # by the eave alone, before any side is taken
    nearest_side: str | None = None  # the outline side nearest that length, agreed or not
    nearest_gap_pct: float | None = None  # the photo's length against it, signed
    matched: str | None = None  # the outline side the length agreed with
    matched_width_ft: float | None = None
    match_gap_pct: float | None = None
    ruler_gap_pct: float | None = None
    focal_from: str | None = None
    view_deg: float | None = None


# ------------------------------------------------------------------ the inputs


def houses(geo: Path | None, facades: Sequence[ft.Facade]) -> dict[str, House]:
    """The lidar shell of each facade's house from the stored points, as the product derives
    it. A house with no stored points has no eave and no outline."""
    known = {h.id: h for h in mt.load_all()}
    out: dict[str, House] = {}
    for house in dict.fromkeys(f.house for f in facades):
        got = None if geo is None else measure_eval.house_points(geo, house)
        if got is None:
            out[house] = House(None, (), (), "no lidar points")
            continue
        points, meta = got
        h = known[house]
        s = shell.derive(
            points,
            h.location.lon,
            h.location.lat,
            measure_eval.mercator_box(meta["box_lonlat"]),
            **lidar_setups.SETUPS[SHELL_SETUP].derive,
        )
        walls = tuple(s.wall_outline_m)
        out[house] = House(
            s.eave_main_m * mf.M_FT if s.eave_main_m else None,
            walls,
            tuple(fc.sides(walls)),
            s.code or "",
        )
    return out


def pairs(
    facades: Sequence[ft.Facade], clicks: Path | None, outcomes: Sequence[Mapping[str, Any]]
) -> list[Pair]:
    """The engineer's clicks, and each recorded ``corners`` answer of each model and repeat."""
    out: list[Pair] = []
    by_id = {f.id: f for f in facades}
    for f in facades:
        for photo in f.photos:
            path = None if clicks is None else clicks / f"{f.id}__{photo.id}.json"
            if path is not None and path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                out.append(Pair("engineer", f, photo, mf.draft_from_clicks(data)))
    for o in outcomes:
        if not str(o["setup"]).endswith(".corners") or o.get("answer") is None:
            continue
        found = by_id.get(str(o["facade"]))
        if found is None:
            continue
        shown = next((p for p in found.photos if p.id == o["photo"]), None)
        if shown is None:
            continue
        model = ", ".join(o.get("models") or []) or str(o["setup"])
        source = f"{model}, repeat {o['repeat']}"
        draft = mf.draft_from_clicks(o["answer"], float(o.get("scale") or 1.0))
        out.append(Pair(source, found, shown, draft))
    return out


# ------------------------------------------------------------------ measuring


def _measure(
    pair: Pair, *, length_ft: float | None, eave_ft: float | None, lens: bool
) -> fc.Facade | str:
    if pair.draft.wall is None:
        return "the wall could not be placed on this photo"
    camera = fc.Camera(
        pair.photo.width_px, pair.photo.height_px, pair.photo.hfov_deg if lens else None
    )
    return fc.measure(
        camera,
        pair.draft.wall,
        None if length_ft is None else length_ft * mf.FT_M,
        pair.draft.openings,
        wall_height_m=None if eave_ft is None else eave_ft * mf.FT_M,
        occluded_share=pair.draft.occluded_share,
    )


def measure_pair(ruler: str, pair: Pair, house: House) -> Row:
    """One placing under one ruler, scored against the drawing."""
    f, photo = pair.facade, pair.photo
    lens = not ruler.endswith(".nolens") and ruler != "both"
    base: dict[str, Any] = {
        "source": pair.source,
        "ruler": ruler,
        "facade": f.id,
        "house": f.house,
        "photo": photo.id,
        "lens_in_file": photo.hfov_deg is not None,
    }
    kind = ruler.removesuffix(".nolens")
    needs_lidar = kind in ("eave", "eave.side", "both")
    if needs_lidar and house.eave_ft is None:
        return Row(**base, refused=f"no lidar eave ({house.note or 'no shell'})")
    matched: tuple[str, float, float, float] | None = None
    seen: dict[str, Any] = {}
    if kind == "length":
        got = _measure(pair, length_ft=f.length.ft, eave_ft=None, lens=lens)
    elif kind == "eave.drawing":
        got = _measure(pair, length_ft=None, eave_ft=f.eave.ft, lens=lens)
    elif kind == "both":
        got = _measure(pair, length_ft=f.length.ft, eave_ft=house.eave_ft, lens=lens)
    else:
        got = _measure(pair, length_ft=None, eave_ft=house.eave_ft, lens=lens)
        if kind == "eave.side" and not isinstance(got, str) and got.code is None:
            assert got.wall_length_m is not None
            seen["photo_length_ft"] = got.wall_length_m * mf.M_FT
            near = fc.matching_sides(got.wall_length_m, house.walls, tolerance_pct=math.inf)
            if near:
                seen |= {"nearest_side": near[0][0], "nearest_gap_pct": near[0][3]}
            found = fc.matching_sides(got.wall_length_m, house.walls)
            if found:
                matched = found[0]
                got = _measure(
                    pair, length_ft=matched[2] * mf.M_FT, eave_ft=house.eave_ft, lens=lens
                )
    if isinstance(got, str):
        return Row(**base, refused=got)
    measured = mf.from_facade(got)
    extra: dict[str, Any] = seen | {
        "focal_from": got.focal_from,
        "view_deg": got.view_deg,
        "ruler_gap_pct": got.ruler_gap_pct,
    }
    if matched is not None:
        extra |= {
            "matched": matched[0],
            "matched_width_ft": matched[2] * mf.M_FT,
            "match_gap_pct": matched[3],
        }
    if measured.refused is not None or got.wall_length_m is None:
        return Row(**base, refused=measured.refused or "refused", **extra)
    scores, _ = mf.score(ruler, f, photo.id, measured)
    pct = {s.quantity: s.signed_pct for s in scores}
    length_ft = got.wall_length_m * mf.M_FT
    pct["length_ft"] = 100.0 * (length_ft - f.length.ft) / f.length.ft
    return Row(**base, refused=None, pct=pct, length_ft=length_ft, **extra)


def run_rows(pairs_: Sequence[Pair], houses_: Mapping[str, House]) -> list[Row]:
    return [measure_pair(r, p, houses_[p.facade.house]) for p in pairs_ for r in RULERS]


# ------------------------------------------------------------------ the tables


def _stat(rows: Sequence[Row], quantity: str) -> dict[str, Any] | None:
    values = [r.pct[quantity] for r in rows if quantity in r.pct]
    if not values:
        return None
    return {
        "n": len(values),
        "mean_abs_pct": statistics.fmean(abs(v) for v in values),
        "mean_signed_pct": statistics.fmean(values),
        "worst_abs_pct": max(abs(v) for v in values),
    }


def summarize(rows: Sequence[Row], rulers: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """Per corner source and ruler: how many placings were measured, and each quantity's error
    against the drawing, on every measured placing and on the placings every one of
    ``rulers`` (default all) measured for that source."""
    wanted = list(rulers or RULERS)
    out = []
    for source in dict.fromkeys(r.source for r in rows):
        mine = [r for r in rows if r.source == source and r.ruler in wanted]
        keys = {(r.facade, r.photo) for r in mine}
        common = {
            k
            for k in keys
            if all(
                any(
                    r.ruler == ruler and (r.facade, r.photo) == k and r.refused is None
                    for r in mine
                )
                for ruler in wanted
            )
        }
        for ruler in wanted:
            chosen = [r for r in mine if r.ruler == ruler]
            ok = [r for r in chosen if r.refused is None]
            shared = [r for r in ok if (r.facade, r.photo) in common]
            out.append(
                {
                    "source": source,
                    "ruler": ruler,
                    "placings": len(chosen),
                    "measured": len(ok),
                    "facades": len({r.facade for r in ok}),
                    "houses": len({r.house for r in ok}),
                    "all": {q: _stat(ok, q) for q in QUANTITIES},
                    "common_placings": len(shared),
                    "common": {q: _stat(shared, q) for q in QUANTITIES},
                }
            )
    return out


def side_matches(rows: Sequence[Row], whole_side: frozenset[str]) -> dict[str, Any]:
    """The lidar eave's wall length against the outline's sides: of the placings whose wall is
    a whole side of its house, how many agreed with a side; of the others (a wing, a block, a
    wall behind porches), how many agreed with one anyway."""
    out: dict[str, Any] = {}
    for ruler in ("eave.side", "eave.side.nolens"):
        for source in dict.fromkeys(r.source for r in rows):
            ok = [r for r in rows if r.ruler == ruler and r.source == source and r.refused is None]
            whole = [r for r in ok if r.facade in whole_side]
            part = [r for r in ok if r.facade not in whole_side]
            out[f"{ruler} | {source}"] = {
                "whole_side": len(whole),
                "whole_side_matched": sum(1 for r in whole if r.matched),
                "not_whole_side": len(part),
                "not_whole_side_matched": sum(1 for r in part if r.matched),
            }
    return out


TOLERANCES: Final = (5.0, 10.0, 15.0, 20.0, 30.0)


def tolerance_sweep(rows: Sequence[Row], whole_side: frozenset[str]) -> list[dict[str, Any]]:
    """What each tolerance would have agreed with, from the nearest side's gap: the whole-side
    placings it keeps (right) and the others it takes for a side (wrong), per corner source."""
    out = []
    for ruler in ("eave.side", "eave.side.nolens"):
        for source in dict.fromkeys(r.source for r in rows):
            ok = [
                r
                for r in rows
                if r.ruler == ruler and r.source == source and r.nearest_gap_pct is not None
            ]
            whole = [abs(r.nearest_gap_pct or 0.0) for r in ok if r.facade in whole_side]
            part = [abs(r.nearest_gap_pct or 0.0) for r in ok if r.facade not in whole_side]
            out.append(
                {
                    "ruler": ruler,
                    "source": source,
                    "whole_side": len(whole),
                    "whole_side_gaps_pct": sorted(round(g, 1) for g in whole),
                    "others": len(part),
                    "others_nearest_gaps_pct": sorted(round(g, 1) for g in part),
                    "kept": {str(t): sum(1 for g in whole if g <= t) for t in TOLERANCES},
                    "wrong": {str(t): sum(1 for g in part if g <= t) for t in TOLERANCES},
                }
            )
    return out


def _cell(stat: Mapping[str, Any] | None) -> str:
    if stat is None:
        return "-"
    signed = float(stat["mean_signed_pct"])
    signed = 0.0 if abs(signed) < 0.05 else signed  # never "-0.0"
    return f"{stat['mean_abs_pct']:.1f} ({signed:+.1f})"


def _table(summary: Sequence[Mapping[str, Any]], which: str) -> list[str]:
    head = ["Corners placed by", "Ruler", "Measured"] + [QUANTITY_NAMES[q] for q in QUANTITIES]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for s in summary:
        count = (
            f"{s['measured']} of {s['placings']}" if which == "all" else str(s["common_placings"])
        )
        cells = [s["source"], RULERS[s["ruler"]], count] + [_cell(s[which][q]) for q in QUANTITIES]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def markdown(
    rows: Sequence[Row],
    houses_: Mapping[str, House],
    whole_side: frozenset[str],
    facades: Sequence[ft.Facade],
) -> str:
    summary = summarize(rows)
    free = summarize(rows, NO_DRAWING)
    lines = [
        "# Which known dimension sizes a wall photo",
        "",
        "How to read the tables: each cell is the mean error against the measured drawing in "
        "percent, with the mean signed error in brackets (plus is too large). *Measured* is "
        "how many placings of a wall's corners the ruler could measure. *Wall length* is 0 "
        "where the length is the ruler, *wall height* where the height is.",
        "",
        "## Every placing each ruler measured",
        "",
        *_table(summary, "all"),
        "",
        "## Only the placings every ruler measured (the same photos in every row)",
        "",
        *_table(summary, "common"),
        "",
        "## The rulers that need no drawing, on the placings all four measured",
        "",
        *_table(free, "common"),
        "",
        "## The lidar eave's wall length against the outline's sides",
        "",
        "How to read it: *whole side* walls are the ones the outline's side width is the "
        "length of; a match there is two sources agreeing. A match on any other wall is a "
        "false agreement (the wall is a wing or stands behind porches).",
        "",
        "| Ruler | Corners placed by | Whole-side placings | Agreed with a side | "
        "Other placings | "
        "Agreed with a side anyway |",
        "|---|---|---|---|---|---|",
    ]
    for key, m in side_matches(rows, whole_side).items():
        lines.append(
            f"| {key} | {m['whole_side']} | {m['whole_side_matched']} | "
            f"{m['not_whole_side']} | {m['not_whole_side_matched']} |"
        )
    lines += [
        "",
        "## How near is near enough",
        "",
        "How to read it: the photo's length against the nearest outline side, in percent, for "
        "the walls that are a whole side (they should agree) and for the others (they should "
        "not); then how many of each a tolerance takes.",
        "",
        "| Ruler | Corners placed by | Whole side: gaps % | Others: nearest gaps % | "
        + " | ".join(f"Within {t:g} %: right / wrong" for t in TOLERANCES)
        + " |",
        "|---|---|---|---|" + "---|" * len(TOLERANCES),
    ]
    for t in tolerance_sweep(rows, whole_side):
        cells = " | ".join(
            f"{t['kept'][str(x)]} of {t['whole_side']} / {t['wrong'][str(x)]} of {t['others']}"
            for x in TOLERANCES
        )
        lines.append(
            f"| {t['ruler']} | {t['source']} | {t['whole_side_gaps_pct']} | "
            f"{t['others_nearest_gaps_pct']} | {cells} |"
        )
    lines += [
        "",
        "## Each facade: the photo's length by the lidar eave, and the outline's sides",
        "",
        "| Facade | True length ft | True eave ft | Lidar eave ft | Outline sides ft | "
        "Engineer's corners: length ft by the lidar eave (side agreed with) |",
        "|---|---|---|---|---|---|",
    ]
    for f in facades:
        h = houses_[f.house]
        sides = ", ".join(f"{n} {w * mf.M_FT:.1f}" for n, _, w, _ in h.sides) or "-"
        got = [
            f"{r.photo_length_ft:.1f} ({r.matched or 'none'})"
            for r in rows
            if r.source == "engineer"
            and r.ruler == "eave.side"
            and r.facade == f.id
            and r.photo_length_ft is not None
        ]
        eave = "-" if h.eave_ft is None else f"{h.eave_ft:.2f}"
        mark = " (whole side)" if f.id in whole_side else ""
        lines.append(
            f"| {f.id}{mark} | {f.length.ft:.2f} | {f.eave.ft:.2f} | {eave} | {sides} | "
            f"{'; '.join(got) or '-'} |"
        )
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ the run


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    root = mf.data_root() / "measure_truth"
    parser.add_argument("--out", type=Path, required=True, help="a new folder for the record")
    parser.add_argument("--truth", type=Path, default=ft.FIXTURES)
    parser.add_argument("--clicks", type=Path, default=root / "clicks" / "engineer")
    parser.add_argument("--points", type=Path, default=root / "geo", help="stored lidar points")
    parser.add_argument("--replay", type=Path, help="a recorded M3 run (its m3_outcomes.json)")
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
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
    shells = houses(args.points, facades)
    placed = pairs(facades, args.clicks, outcomes)
    rows = run_rows(placed, shells)
    for r in rows:
        rec.case(
            f"{r.source}/{r.ruler}/{r.facade}/{r.photo}",
            "passed" if r.refused is None else "failed",
            detail={"refused": r.refused, "pct": r.pct, "matched": r.matched},
        )
    doc = {
        "rulers": RULERS,
        "summary": summarize(rows),
        "no_drawing": summarize(rows, NO_DRAWING),
        "side_matches": side_matches(rows, mf.WHOLE_SIDE),
        "tolerance_sweep": tolerance_sweep(rows, mf.WHOLE_SIDE),
        "houses": {k: asdict(v) for k, v in shells.items()},
        "rows": [asdict(r) for r in rows],
    }
    (args.out / "rulers.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    text = markdown(rows, shells, mf.WHOLE_SIDE, facades)
    (args.out / "rulers.md").write_text(text, encoding="utf-8")
    print(f"{len(placed)} placings, {len(rows)} rows: {args.out / 'rulers.md'}")
    rec.finish({"placings": len(placed), "rows": len(rows)})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
