"""``python -m evals.earth_strip_check``: does the aerial 3D surface's building outline catch a
lidar roof draft that takes in a strip of a neighbour's roof or a lobe into a tree
(EVAL_REPORT 179)?

Section 159 read four lidar roof drafts on the coverage houses as taking in what is not the
house's roof: h171 (a 3 to 4 m strip of the neighbour's roof), h090 and h120 (lobes into
crowns) and h188 (a quarter of the roof under the footprint left out). Section 173's check on
the footprint on record misses all four; section 175's overhead picture cannot read them (0.6 m
public pictures only). Every study with a pin also has a property capture, and with
``CAPTURE_EARTH_SURFACE`` that capture reads the surface's heights round the pin
(:mod:`basis.capture.surface`), from which :func:`basis.geo.earth_surface.derive` traces the
building under the pin: a free second outline of the roof, from another source.

The measure is one-sided, as section 175's: the share of the lidar draft that lies outside the
surface's outline once that outline is moved onto the draft by up to a reach
(:func:`basis.domain.measure_drafts.overhead_measures`), so a surface outline larger than the
draft (its 2 m threshold, a crown joined on) does not count against a draft that fits. Beside
it the other side, the surface's outline the draft leaves out (h188's kind).

Candidates, all on the same reads: two surface outlines (the product's, kept to the footprint
on record, and the raised area not kept to it), reaches of 0, 1 and 2 m, and lines from 10 to
30 % outside. Scored on the four strip houses, the fitting roofs (section 173's readings, and
section 174's roof read as the house's), and section 171's three planted mistakes on every
fitting roof (:func:`evals.combine_sources.broken`).

Inputs (private), under ``--inputs`` as ``evals.earth_surface`` reads them: ``grids/``,
``pins.json``, ``gathers.json``; and ``--readings``, a JSON object of house to ``fits`` or
``wrong`` (the lidar draft as read on its picture), naming which gather's shell was read
(``draft``: ``centre`` or ``typed``). Deterministic; no request, nothing paid.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from basis.domain import measure_drafts as md
from basis.geo import earth_surface as es
from evals import combine_sources as cs
from evals import record

COMPONENT: Final = "earth_strip_check"
VERSION: Final = "v1"
#: The surface's outlines compared: the product's (kept to the footprint on record where the
#: raised area runs past it) and the raised area under the pin as read (not kept).
OUTLINES: Final[dict[str, dict[str, Any]]] = {
    "product outline": {},
    "raised area, not kept": {"keep": False},
}
REACHES: Final = (0.0, 1.0, 2.0)
LINES: Final = (0.10, 0.15, 0.20, 0.25, 0.30)


def local(ring: Sequence[Sequence[float]], lon: float, lat: float) -> list[tuple[float, float]]:
    """A lon/lat ring in metres east and north of (lon, lat)."""
    return [es.offset_m(lat, lon, float(p[1]), float(p[0])) for p in ring]


def lonlat(ring: Sequence[tuple[float, float]], lon: float, lat: float) -> list[list[float]]:
    return [es.lonlat(lat, lon, x, y) for x, y in ring]


def planted(roof: Sequence[Sequence[float]], lon: float, lat: float) -> dict[str, Any]:
    """Section 171's three mistakes made on a fitting draft (lon/lat rings)."""
    ring = local(roof, lon, lat)
    return {kind: lonlat(cs.broken(ring, kind), lon, lat) for kind in cs.BREAKS}


def measure(
    roof: Sequence[Sequence[float]], outline: Sequence[Sequence[float]] | None, reach: float
) -> dict[str, float] | None:
    """The draft against the surface's outline: outside, left out, aligned overlap, move."""
    if not outline:
        return None
    m = md.overhead_measures(
        {"roof_outline": [list(p) for p in roof]},
        {"outline": [list(p) for p in outline], "picture": "the aerial 3D surface"},
        reach,
    )
    if m is None:
        return None
    return {
        "outside": round(m.draft_outside, 4),
        "missed": round(m.picture_missed, 4),
        "aligned_iou": round(m.aligned_iou, 4),
        "move_m": round(m.move_m, 2),
    }


def draft_of(gathers: Mapping[str, Any], which: str) -> Mapping[str, Any] | None:
    """The lidar shell the reading is of (``centre`` or ``typed``), when it drafted a roof."""
    shell = ((gathers.get(which) or {}).get("shell")) or {}
    if shell.get("roof_outline") and shell.get("code") is None:
        return shell
    return None


def score_house(
    house: str,
    grid: Mapping[str, Any],
    pin: Mapping[str, Any],
    gathers: Mapping[str, Any],
    reading: Mapping[str, Any],
) -> dict[str, Any]:
    lat, lon = float(pin["lat"]), float(pin["lon"])
    shell = draft_of(gathers, str(reading.get("draft", "centre")))
    out: dict[str, Any] = {
        "house": house,
        "reading": reading.get("reading"),
        "draft": reading.get("draft", "centre"),
        "why": reading.get("why"),
        "outlines": {},
    }
    if shell is None:
        out["skipped"] = "no lidar roof draft"
        return out
    roof = shell["roof_outline"]
    out["draft_m2"] = shell.get("roof_plan_m2")
    broken = planted(roof, lon, lat) if reading.get("reading") == "fits" else {}
    for name, options in OUTLINES.items():
        t0 = time.perf_counter()
        surface = es.derive(grid, (lat, lon), **options)
        took = time.perf_counter() - t0
        entry: dict[str, Any] = {
            "code": surface.code,
            "outline_m2": surface.roof_plan_m2,
            "derive_s": round(took, 3),
            "kept": surface.kept_to_footprint is not None,
        }
        ring = surface.roof_outline if surface.code is None else None
        if ring is None:
            entry["not_checked"] = (
                surface.refusals[0][2] if surface.refusals else "no outline from the surface"
            )
        for reach in REACHES:
            entry[f"reach {reach:g} m"] = {
                "draft": measure(roof, ring, reach),
                "planted": {k: measure(r, ring, reach) for k, r in broken.items()},
            }
        out["outlines"][name] = entry
    return out


def flagged(m: Mapping[str, float] | None, line: float) -> bool | None:
    return None if m is None else m["outside"] > line


def table(houses: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every rule (outline, reach, line): the wrong drafts caught, the fitting roofs flagged,
    the planted mistakes caught, the houses not checked."""
    rows = []
    scored = [h for h in houses if "skipped" not in h]
    wrong = [h for h in scored if h["reading"] == "wrong"]
    fits = [h for h in scored if h["reading"] == "fits"]
    for name in OUTLINES:
        for reach in REACHES:
            key = f"reach {reach:g} m"
            for line in LINES:

                def f(h: Mapping[str, Any], name: str = name, key: str = key) -> Any:
                    return h["outlines"][name][key]

                caught = [h["house"] for h in wrong if flagged(f(h)["draft"], line)]
                missed = [h["house"] for h in wrong if flagged(f(h)["draft"], line) is False]
                fits_flagged = [h["house"] for h in fits if flagged(f(h)["draft"], line)]
                fits_checked = [h for h in fits if f(h)["draft"] is not None]
                planted_caught = {
                    kind: sum(1 for h in fits_checked if flagged(f(h)["planted"].get(kind), line))
                    for kind in cs.BREAKS
                }
                rows.append(
                    {
                        "outline": name,
                        "reach_m": reach,
                        "line": line,
                        "wrong_caught": caught,
                        "wrong_missed": missed,
                        "wrong_not_checked": [h["house"] for h in wrong if f(h)["draft"] is None],
                        "wrong_of": len(wrong),
                        "fits_flagged": fits_flagged,
                        "fits_checked": len(fits_checked),
                        "fits_of": len(fits),
                        "planted": planted_caught,
                    }
                )
    return rows


def markdown(doc: Mapping[str, Any]) -> str:
    lines = ["# The aerial 3D surface's outline as a check on the lidar roof draft", ""]
    lines += [
        "| Surface outline | Reach | Flag when outside over | Wrong caught | Fitting flagged "
        "(of checked) | Planted strip / third out / next lot | Not checked (wrong, fits) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in doc["rules"]:
        p = r["planted"]
        lines.append(
            f"| {r['outline']} | {r['reach_m']:g} m | {r['line']:.0%} | "
            f"{len(r['wrong_caught'])} of {r['wrong_of']} ({', '.join(r['wrong_caught'])}) | "
            f"{len(r['fits_flagged'])} of {r['fits_checked']} | "
            f"{' / '.join(str(p[k]) for k in cs.BREAKS)} of {r['fits_checked']} | "
            f"{len(r['wrong_not_checked'])}, {r['fits_of'] - r['fits_checked']} |"
        )
    lines += ["", "## Per house (reach 2 m)", ""]
    lines += [
        "| House | Reading | Draft m2 | Outline | Code | Outline m2 | Outside | Left out "
        "| Aligned IoU | Move m |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for h in doc["houses"]:
        if "skipped" in h:
            lines.append(f"| {h['house']} | {h['reading']} | {h['skipped']} |  |  |  |  |  |  |  |")
            continue
        for name, e in h["outlines"].items():
            m = e["reach 2 m"]["draft"] or {}
            lines.append(
                f"| {h['house']} | {h['reading']} | {h.get('draft_m2')} | {name} | "
                f"{e['code'] or ''} | {e['outline_m2']} | {m.get('outside', '')} | "
                f"{m.get('missed', '')} | {m.get('aligned_iou', '')} | {m.get('move_m', '')} |"
            )
    lines.append("")
    secs = doc.get("derive_s")
    if secs:
        lines.append(f"Derivation: {secs} s a house at the median; the measures under 0.1 s.")
    return "\n".join(lines) + "\n"


def run(args: argparse.Namespace) -> int:
    args.out.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    gathers = json.loads((args.inputs / "gathers.json").read_text(encoding="utf-8"))
    pins = json.loads((args.inputs / "pins.json").read_text(encoding="utf-8"))
    readings = json.loads(args.readings.read_text(encoding="utf-8"))
    houses = []
    for h, reading in sorted(readings.items()):
        path = args.inputs / "grids" / f"{h}.json"
        if not path.is_file() or h not in pins:
            houses.append({"house": h, "reading": reading.get("reading"), "skipped": "not read"})
            rec.case(h, "passed", detail={"skipped": "no surface read"})
            continue
        grid = json.loads(path.read_text(encoding="utf-8"))
        scored = score_house(h, grid, pins[h], gathers.get(h) or {}, reading)
        houses.append(scored)
        rec.case(h, "passed", detail={"reading": reading.get("reading")})
    took = [e["derive_s"] for h in houses if "outlines" in h for e in h["outlines"].values()]
    doc = {
        "houses": houses,
        "rules": table(houses),
        "derive_s": round(statistics.median(took), 3) if took else None,
    }
    (args.out / "earth_strip_check.json").write_text(
        json.dumps(doc, indent=1) + "\n", encoding="utf-8"
    )
    text = markdown(doc)
    (args.out / "earth_strip_check.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"houses": len(houses)})
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--inputs", type=Path, required=True)
    p.add_argument("--readings", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
