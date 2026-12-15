"""A wall measured on a photo and the rest of the building from the lidar: what it does to the
building's siding row (EVAL_REPORT 157).

A facade measurement is one wall. The siding row is the whole building's, and today's lidar
draft takes a flat share of openings off every wall (15 %). ``measurement.facade.building``
puts the two together: the wall on the photo as measured, the other walls from the lidar shell
at the assumed share. This harness scores that on the walls with a measured drawing
(:mod:`evals.measure_facade_truth`), with no model call and nothing spent: the corners are the
engineer's recorded clicks and, with ``--replay``, the models' recorded answers.

Three questions, three tables:

* **The assumed share against the drawings.** Each drawn wall's openings as a share of its
  face, and what 15 % does to that wall's net face.
* **Does one wall's share tell another's?** For houses with two or more drawn walls: a wall's
  share predicted by another wall of the same house, against 15 %. (It decides whether a
  measured wall's share should be spread over the walls nobody measured.)
* **The building's row with one wall measured.** For every placing, the product's own
  functions end to end: the house's lidar shell stored as the gather stores it, its walls
  (:func:`basis.domain.measure_drafts.building_walls`), the placing as a facade measurement
  with the lidar's wall height as its ruler and ``building`` (:func:`basis.domain.traced.
  measure`). The change to the row is ``0.15 x the wall's gross - its openings``; the change
  the drawing calls for is the same expression on the drawn wall. Their difference is what
  the row is still wrong by on this wall's account; the drawing's change alone is what the
  lidar row is wrong by today.

Run from ``backEnd/``::

    uv run python -m evals.measure_facade_building --out <folder> \
        [--replay <a recorded M3 run>]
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
from basis.geo import shell
from basis.vision.camera import FRAME_35MM_DIAGONAL_MM
from evals import lidar_setups, measure_eval, record
from evals import measure_facade_rulers as rulers
from evals import measure_facade_truth as ft
from evals import measure_facades as mf
from evals import measure_truth as mt

COMPONENT: Final = "measure_facade_building"
VERSION: Final = "v1"
SHARE: Final = float(traced.REST_OPENINGS_SHARE)
SETUPS: Final = {
    "file": "The lens from the photo's file where it has one",
    "none": "No lens (solved from the wall's own lines)",
}
GATHER: Final = "00000000-0000-4000-8000-000000000157"  # the harness's stand-in gather id
PHOTO: Final = "00000000-0000-4000-8000-000000000001"


@dataclass(frozen=True, slots=True)
class Wall:
    """A drawn wall: its face, its openings and the share they are of it."""

    facade: str
    house: str
    gross_sf: float
    openings_sf: float

    @property
    def share(self) -> float:
        return self.openings_sf / self.gross_sf

    @property
    def assumed_net_pct(self) -> float:
        """The wall's net face under the assumed share, against its drawn net, signed %."""
        return 100.0 * ((1 - SHARE) / (1 - self.share) - 1)

    @property
    def change_sf(self) -> float:
        """What measuring this wall should change the building's row by."""
        return SHARE * self.gross_sf - self.openings_sf


@dataclass(frozen=True, slots=True)
class Row:
    """One placing through the product: the wall on the photo and the building it completes."""

    source: str
    facade: str
    house: str
    photo: str
    setup: str  # which lens the placing was given: SETUPS
    lens: bool  # whether a lens was used (a photo with none in its file has none to give)
    refused: str | None
    building_sf: float | None = None  # the lidar's wall face of the whole building
    lidar_row_sf: float | None = None  # today's lidar siding row: the face less the share
    row_sf: float | None = None  # the row with this wall measured
    wall_gross_sf: float | None = None
    wall_openings_sf: float | None = None
    change_sf: float | None = None  # row - lidar row
    true_change_sf: float | None = None
    expected_error_pct: float | None = None

    @property
    def left_sf(self) -> float | None:
        """What the row is still wrong by on this wall's account."""
        if self.change_sf is None or self.true_change_sf is None:
            return None
        return self.change_sf - self.true_change_sf


def walls(facades: Sequence[ft.Facade]) -> list[Wall]:
    return [
        Wall(
            f.id,
            f.house,
            f.length.ft * f.eave.ft,
            sum(o.width_ft * o.height_ft for o in f.openings),
        )
        for f in facades
    ]


def share_pairs(drawn: Sequence[Wall]) -> list[dict[str, Any]]:
    """Every ordered pair of drawn walls of one house: the second's share told by the first's
    and by the assumed share, in points of share."""
    out: list[dict[str, Any]] = []
    for a in drawn:
        for b in drawn:
            if a.house == b.house and a.facade != b.facade:
                out.append(
                    {
                        "house": a.house,
                        "from": a.facade,
                        "to": b.facade,
                        "by_wall_points": 100 * abs(a.share - b.share),
                        "by_assumed_points": 100 * abs(SHARE - b.share),
                    }
                )
    return out


def focal35(hfov_deg: float, width: float, height: float) -> float:
    """The 35 mm equivalent on the diagonal that gives this horizontal field of view (the
    inverse of :func:`basis.geo.facade.hfov_deg`)."""
    return (
        width
        / math.hypot(width, height)
        * FRAME_35MM_DIAGONAL_MM
        / 2
        / math.tan(math.radians(hfov_deg) / 2)
    )


def stored_shells(geo: Path | None, facades: Sequence[ft.Facade]) -> dict[str, md.ShellSource]:
    """Each house's lidar shell from the stored points, stored as the gather stores it."""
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
        out[house] = md.ShellSource(GATHER, None, None, shell.as_record(s))
    return out


def body(pair: rulers.Pair, building: md.BuildingWalls, *, lens: bool) -> dict[str, Any] | str:
    """The placing as the facade measurement an engineer would send: the wall's and the
    openings' corners, the lidar's wall height as the ruler, the building from the lidar."""
    draft, photo = pair.draft, pair.photo
    if draft.wall is None:
        return "the wall could not be placed on this photo"
    facade: dict[str, Any] = {
        "wall": [list(p) for p in draft.wall.points()],
        "openings": [
            {"kind": o.kind, "corners": [list(p) for p in o.quad.points()]} for o in draft.openings
        ],
        "wall_height_ft": float(building.height_ft),
        "wall_height_from": "the lidar shell's wall height",
        "building": building.body(),
    }
    if lens and photo.hfov_deg is not None:
        facade["lens"] = {
            "focal_length_35mm": focal35(photo.hfov_deg, photo.width_px, photo.height_px),
            "from": "photo",
        }
    return {
        "unit": "SF",
        "space": "facade",
        "facade": facade,
        "image": {"source": f"Photo {photo.id}", "document_id": PHOTO},
        "view": {
            "kind": "document",
            "id": PHOTO,
            "width": photo.width_px,
            "height": photo.height_px,
        },
    }


def measure_pair(
    pair: rulers.Pair, sources: Mapping[str, md.ShellSource], drawn: Mapping[str, Wall], lens: bool
) -> Row:
    f = pair.facade
    base: dict[str, Any] = {
        "source": pair.source,
        "facade": f.id,
        "house": f.house,
        "photo": pair.photo.id,
        "setup": "file" if lens else "none",
        "lens": lens and pair.photo.hfov_deg is not None,
    }
    source = sources.get(f.house)
    if source is None:
        return Row(**base, refused="no lidar points stored for the house")
    building = md.building_walls(source)
    if isinstance(building, str):
        return Row(**base, refused=f"no walls from the shell ({building})")
    sent = body(pair, building, lens=lens)
    if isinstance(sent, str):
        return Row(**base, refused=sent)
    try:
        got = traced.measure(sent)
    except traced.MeasurementError as exc:
        return Row(**base, refused="; ".join(exc.problems)[:300])
    assert got.facade is not None
    whole = got.facade["building"]
    lidar_row = float(whole["gross_sf"]) * (1 - SHARE)
    return Row(
        **base,
        refused=None,
        building_sf=float(whole["gross_sf"]),
        lidar_row_sf=lidar_row,
        row_sf=float(got.quantity),
        wall_gross_sf=float(whole["wall_gross_sf"]),
        wall_openings_sf=float(got.facade["openings_sf"]),
        change_sf=float(got.quantity) - lidar_row,
        true_change_sf=drawn[f.id].change_sf,
        expected_error_pct=None
        if got.expected_error_pct is None
        else float(got.expected_error_pct),
    )


def run_rows(
    pairs_: Sequence[rulers.Pair], sources: Mapping[str, md.ShellSource], drawn: Sequence[Wall]
) -> list[Row]:
    by_id = {w.facade: w for w in drawn}
    return [measure_pair(p, sources, by_id, lens) for p in pairs_ for lens in (True, False)]


# ------------------------------------------------------------------ the tables


def _mean(values: Sequence[float]) -> float | None:
    return statistics.fmean(values) if values else None


def tally(rows: Sequence[Row], drawn: Sequence[Wall]) -> dict[str, Any]:
    """The measured rows: what the row is wrong by today and after, on the wall's account."""
    by_id = {w.facade: w for w in drawn}
    done = [r for r in rows if r.refused is None and r.left_sf is not None]
    today = [abs(r.true_change_sf or 0.0) for r in done]
    after = [abs(r.left_sf or 0.0) for r in done]
    net = [by_id[r.facade].gross_sf - by_id[r.facade].openings_sf for r in done]
    return {
        "placings": len(rows),
        "measured": len(done),
        "refused": len(rows) - len(done),
        "walls": len({r.facade for r in done}),
        "houses": len({r.house for r in done}),
        "today_sf": _mean(today),
        "after_sf": _mean(after),
        "today_pct_of_wall": _mean([100 * t / n for t, n in zip(today, net, strict=True)]),
        "after_pct_of_wall": _mean([100 * a / n for a, n in zip(after, net, strict=True)]),
        "today_pct_of_row": _mean(
            [100 * t / (r.lidar_row_sf or 1.0) for t, r in zip(today, done, strict=True)]
        ),
        "after_pct_of_row": _mean(
            [100 * a / (r.lidar_row_sf or 1.0) for a, r in zip(after, done, strict=True)]
        ),
        "nearer": sum(1 for t, a in zip(today, after, strict=True) if a < t),
        "farther": sum(1 for t, a in zip(today, after, strict=True) if a > t),
        "row_moved_pct": _mean(
            [100 * abs(r.change_sf or 0.0) / (r.lidar_row_sf or 1.0) for r in done]
        ),
        "expected_error_pct": _mean(
            [r.expected_error_pct for r in done if r.expected_error_pct is not None]
        ),
    }


def summarize(rows: Sequence[Row], drawn: Sequence[Wall]) -> list[dict[str, Any]]:
    """One line per whose corners and which lens: the engineer first."""
    groups: dict[tuple[str, str], list[Row]] = {}
    for r in rows:
        who = "the engineer" if r.source == "engineer" else "a model's recorded corners"
        groups.setdefault((who, r.setup), []).append(r)
    order = sorted(groups, key=lambda k: (k[0] != "the engineer", list(SETUPS).index(k[1])))
    return [
        {"who": who, "setup": setup, **tally(groups[who, setup], drawn)} for who, setup in order
    ]


def _f(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def markdown(drawn: Sequence[Wall], pairs_: Sequence[dict[str, Any]], rows: Sequence[Row]) -> str:
    lines = ["# A wall on a photo and the rest of the building from the lidar", ""]
    lines += [
        "## The assumed share against the drawings",
        "",
        f"The lidar siding row takes {100 * SHARE:.0f} % off every wall for openings.",
        "",
        "| Wall | Face, SF | Openings, SF | Share | Net face under the assumed share |",
        "|---|---|---|---|---|",
    ]
    for w in drawn:
        lines.append(
            f"| {w.facade} | {w.gross_sf:,.1f} | {w.openings_sf:,.1f} | {100 * w.share:.1f} % "
            f"| {w.assumed_net_pct:+.1f} % |"
        )
    gross, openings = sum(w.gross_sf for w in drawn), sum(w.openings_sf for w in drawn)
    mean_abs = statistics.fmean(abs(w.assumed_net_pct) for w in drawn)
    lines += [
        "",
        f"{len(drawn)} walls of {len({w.house for w in drawn})} houses: openings are "
        f"{100 * openings / gross:.1f} % of the face together "
        f"({100 * min(w.share for w in drawn):.1f} to {100 * max(w.share for w in drawn):.1f} %). "
        f"The assumed share puts a wall's net face {mean_abs:.1f} % off on average, "
        f"{max(w.assumed_net_pct for w in drawn):+.1f} % at worst.",
        "",
        "## Does one wall's share tell another's?",
        "",
    ]
    if pairs_:
        by_wall = statistics.fmean(p["by_wall_points"] for p in pairs_)
        by_assumed = statistics.fmean(p["by_assumed_points"] for p in pairs_)
        nearer = sum(1 for p in pairs_ if p["by_wall_points"] < p["by_assumed_points"])
        lines.append(
            f"{len(pairs_)} ordered pairs of walls in {len({p['house'] for p in pairs_})} houses: "
            f"another wall of the same house is {by_wall:.2f} points of share off, the assumed "
            f"share {by_assumed:.2f}; the other wall was the nearer in {nearer} of {len(pairs_)}."
        )
    else:
        lines.append("No house has two drawn walls.")
    lines += [
        "",
        "## The building's row with one wall measured",
        "",
        "Each placing through `traced.measure` with `building` from the house's lidar shell.",
        "",
        "| Whose corners | Lens | Placings | Measured | Walls | Houses | Row wrong on this "
        "wall's account, today | With the wall measured | Nearer | Farther | The row moves |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in summarize(rows, drawn):
        lines.append(
            f"| {s['who']} | {SETUPS[s['setup']]} | {s['placings']} | "
            f"{s['measured']} | {s['walls']} | {s['houses']} | {_f(s['today_sf'])} SF "
            f"({_f(s['today_pct_of_wall'])} % of the wall, {_f(s['today_pct_of_row'], 2)} % of "
            f"the row) | {_f(s['after_sf'])} SF ({_f(s['after_pct_of_wall'])} %, "
            f"{_f(s['after_pct_of_row'], 2)} %) | {s['nearer']} | {s['farther']} | "
            f"{_f(s['row_moved_pct'], 2)} % |"
        )
    lines += ["", "### The engineer's placings", ""]
    lines += [
        "| Wall | Photo | Lens | Building face, SF | Lidar row, SF | Row with the wall, SF | "
        "Change | The drawing's change | Left |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        if r.source != "engineer":
            continue
        lens = "yes" if r.lens else "no"
        if r.refused is not None:
            lines.append(
                f"| {r.facade} | {r.photo[:10]} | {lens} | refused: {r.refused[:90]} | | | | | |"
            )
            continue
        lines.append(
            f"| {r.facade} | {r.photo[:10]} | {lens} | {r.building_sf:,.1f} | "
            f"{r.lidar_row_sf:,.1f} | {r.row_sf:,.1f} | {r.change_sf:+.1f} | "
            f"{r.true_change_sf:+.1f} | {r.left_sf:+.1f} |"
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
    drawn = walls(facades)
    sources = stored_shells(args.points, facades)
    placed = rulers.pairs(facades, args.clicks, outcomes)
    rows = run_rows(placed, sources, drawn)
    for r in rows:
        rec.case(
            f"{r.source}/{'lens' if r.lens else 'nolens'}/{r.facade}/{r.photo}",
            "passed" if r.refused is None else "failed",
            detail={"refused": r.refused, "change_sf": r.change_sf, "left_sf": r.left_sf},
        )
    pairs_ = share_pairs(drawn)
    doc = {
        "assumed_share": SHARE,
        "walls": [
            {**asdict(w), "share": w.share, "assumed_net_pct": w.assumed_net_pct} for w in drawn
        ],
        "share_pairs": pairs_,
        "summary": summarize(rows, drawn),
        "rows": [{**asdict(r), "left_sf": r.left_sf} for r in rows],
    }
    (args.out / "building.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    (args.out / "building.md").write_text(markdown(drawn, pairs_, rows), encoding="utf-8")
    measured = sum(1 for r in rows if r.refused is None)
    print(
        f"{len(placed)} placings, {len(rows)} rows, {measured} measured: {args.out / 'building.md'}"
    )
    rec.finish({"placings": len(placed), "rows": len(rows), "measured": measured})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
