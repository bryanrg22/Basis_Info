"""``python -m evals.wall_height_planes``: would a wall height read from the roof's planes fix
the houses the main eave reads a storey low? (EVAL_REPORT 208).

**The question.** Sections 206 and 207 found the siding draft's wall height (the main eave,
read at the eave edges of the roof's *outline*) a storey low on about one two-storey house in
five in one county, and built two warnings. A warning leaves the number wrong. The roof's
planes see the taller block: a plane's foot (the 5th percentile of its returns' heights) is
where that roof meets its wall. This harness measures candidate rules that read the wall
height from the planes' feet, as a replacement for the main eave and as a correction on the
houses section 206 marks, against the two truths at hand:

* the HABS houses' drawn eave (section 105): metres, on houses with one wall height;
* the county's storeys for the Fairfax houses (section 207): a storey count, not metres.

**The rules** (:data:`RULES`). Sloped planes (:data:`basis.geo.shell.UPPER_ROOF_SLOPE_DEG` or
steeper) are grouped into levels by their feet (a new level where the next foot is
:data:`basis.geo.shell.LEVEL_GAP_M` or more above the last), each level weighing its returns:

* ``main eave``: today's wall height (:func:`basis.geo.shell.main_eave`).
* ``most roof``: the level holding the most returns.
* ``highest quarter`` / ``highest third`` / ``highest half``: the highest level holding that
  share of the sloped returns (the main eave's own idea, counted on the roof instead of on the
  outline's eave length).
* ``main eave, corrected``: today's wall height, except where section 206's share of the roof
  starting a level above is :data:`CORRECT_FROM` or more: there, where that roof starts
  (``upper_roof.height_m``).

A level's height is the median foot by returns.

Reads the run files of :mod:`evals.upper_roof` and :mod:`evals.stories_check` only: no points,
no network, no paid call. Every file it writes goes under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.wall_height_planes --measured RUN/measured --heldout RUN/heldout \\
        --stories RUN/stories --population RUN/population --out RUN/wall_height_planes
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from basis.geo import shell
from evals import record

COMPONENT: Final = "upper_roof"
VERSION: Final = "v1"
#: ``main eave, corrected`` takes the upper roof's start from this share of the roof.
CORRECT_FROM: Final = 0.5
#: A wall height that moves by more than this share of today's counts as changed.
MOVED: Final = 0.10

Plane = Mapping[str, Any]
Rule = Callable[[Mapping[str, Any]], float | None]


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def levels(planes: Sequence[Plane]) -> list[list[Plane]]:
    """The sloped planes grouped by their feet, lowest level first."""
    sloped = sorted(
        (p for p in planes if p["slope_deg"] >= shell.UPPER_ROOF_SLOPE_DEG and p["returns"] > 0),
        key=lambda p: p["foot_m"],
    )
    out: list[list[Plane]] = []
    for plane in sloped:
        if out and plane["foot_m"] - out[-1][-1]["foot_m"] < shell.LEVEL_GAP_M:
            out[-1].append(plane)
        else:
            out.append([plane])
    return out


def returns_of(level: Sequence[Plane]) -> int:
    return sum(int(p["returns"]) for p in level)


def height_of(level: Sequence[Plane]) -> float:
    """The level's median foot by returns."""
    half = returns_of(level) / 2
    seen = 0
    for plane in sorted(level, key=lambda p: p["foot_m"]):
        seen += int(plane["returns"])
        if seen >= half:
            return float(plane["foot_m"])
    raise ValueError("an empty level")


def most_roof(house: Mapping[str, Any]) -> float | None:
    found = levels(house.get("planes") or [])
    return height_of(max(found, key=returns_of)) if found else None


def highest_holding(share: float) -> Rule:
    def rule(house: Mapping[str, Any]) -> float | None:
        found = levels(house.get("planes") or [])
        if not found:
            return None
        total = sum(returns_of(level) for level in found)
        holding = [level for level in found if returns_of(level) >= share * total]
        return height_of(holding[-1] if holding else max(found, key=returns_of))

    return rule


def main_eave(house: Mapping[str, Any]) -> float | None:
    eave = house.get("eave_main_m")
    return None if eave is None else float(eave)


def corrected(house: Mapping[str, Any]) -> float | None:
    eave = main_eave(house)
    note = house.get("upper_roof") or {}
    if eave is None or (note.get("share") or 0) < CORRECT_FROM or note.get("height_m") is None:
        return eave
    return float(note["height_m"])


RULES: Final[dict[str, Rule]] = {
    "main eave": main_eave,
    "most roof": most_roof,
    "highest quarter": highest_holding(0.25),
    "highest third": highest_holding(1 / 3),
    "highest half": highest_holding(0.5),
    "main eave, corrected": corrected,
}


def heights(house: Mapping[str, Any]) -> dict[str, float | None]:
    return {name: rule(house) for name, rule in RULES.items()}


def against_drawings(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Each rule's wall height against the drawn eave, on the houses that have both."""
    rows: dict[str, dict[str, Any]] = {}
    for name, house in sorted(houses.items()):
        drawn = house.get("measured_eave_m")
        if drawn is None or house.get("eave_main_m") is None:
            continue
        got = heights(house)
        rows[name] = {
            "drawn_m": drawn,
            "heights_m": got,
            "error_pct": {
                rule: None if h is None else round((h - drawn) / drawn * 100, 1)
                for rule, h in got.items()
            },
        }
    summary: dict[str, dict[str, Any]] = {}
    for rule in RULES:
        errors = [r["error_pct"][rule] for r in rows.values() if r["error_pct"][rule] is not None]
        summary[rule] = {
            "houses": len(errors),
            "mean_abs_pct": round(sum(abs(e) for e in errors) / len(errors), 1) if errors else None,
            "mean_pct": round(sum(errors) / len(errors), 1) if errors else None,
            "worst_pct": max(errors, key=abs) if errors else None,
            "over_10_pct": sum(1 for e in errors if abs(e) > 10),
        }
    return {"rows": rows, "summary": summary}


def against_storeys(
    houses: Mapping[str, Mapping[str, Any]], record_rows: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """Each rule's wall height as storeys (:func:`basis.geo.shell.stories_at`) against the whole
    storeys on record, on the houses that have a wall height and a storey count."""
    rows: dict[str, dict[str, Any]] = {}
    for name, house in sorted(houses.items()):
        on_record = record_rows.get(name) or {}
        whole = on_record.get("whole")
        if whole is None or house.get("eave_main_m") is None:
            continue
        got = heights(house)
        rows[name] = {
            "style": on_record.get("style"),
            "whole": whole,
            "heights_m": got,
            "reads": {rule: None if h is None else shell.stories_at(h) for rule, h in got.items()},
        }
    summary: dict[str, dict[str, Any]] = {}
    for rule in RULES:
        read = {n: r["reads"][rule] for n, r in rows.items() if r["reads"][rule] is not None}
        summary[rule] = {
            "houses": len(read),
            "as_recorded": sum(1 for n, got in read.items() if got == rows[n]["whole"]),
            "under": sorted(n for n, got in read.items() if got < rows[n]["whole"]),
            "over": sorted(n for n, got in read.items() if got > rows[n]["whole"]),
        }
    return {"rows": rows, "summary": summary}


def moved(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """How many houses each rule moves by more than :data:`MOVED` of today's wall height, with
    no truth: what a change of rule would touch."""
    with_eave = {n: h for n, h in houses.items() if h.get("eave_main_m") is not None}
    out: dict[str, Any] = {"houses": len(with_eave), "rules": {}}
    for rule in RULES:
        up: list[str] = []
        down: list[str] = []
        for name, house in sorted(with_eave.items()):
            today, got = float(house["eave_main_m"]), RULES[rule](house)
            if got is None or abs(got - today) <= MOVED * today:
                continue
            (up if got > today else down).append(name)
        out["rules"][rule] = {"up": up, "down": down}
    return out


def _m(value: float | None) -> str:
    return "" if value is None else f"{value:.2f}"


def markdown(doc: Mapping[str, Any]) -> str:
    names = list(RULES)
    lines = ["# A wall height read from the roof's planes", ""]
    if "drawings" in doc:
        part = doc["drawings"]
        lines += [
            "## Against the drawn eave (HABS)",
            "",
            "| House | Drawn (m) | " + " | ".join(names) + " |",
            "|---|---|" + "---|" * len(names),
        ]
        for house, r in part["rows"].items():
            cells = [
                f"{_m(r['heights_m'][n])} ({r['error_pct'][n]:+.1f} %)"
                if r["heights_m"][n] is not None
                else ""
                for n in names
            ]
            lines.append(f"| {house} | {r['drawn_m']:.2f} | " + " | ".join(cells) + " |")
        lines += [
            "",
            "| Rule | Houses | Mean error | Mean, signed | Worst | Over 10 % |",
            "|---|---|---|---|---|---|",
        ]
        for n in names:
            s = part["summary"][n]
            lines.append(
                f"| {n} | {s['houses']} | {s['mean_abs_pct']} % | {s['mean_pct']:+.1f} % "
                f"| {s['worst_pct']:+.1f} % | {s['over_10_pct']} |"
            )
        lines.append("")
    if "storeys" in doc:
        part = doc["storeys"]
        lines += [
            "## Against the storeys on record (county)",
            "",
            "| Rule | Houses | Read as recorded | Read under | Read over |",
            "|---|---|---|---|---|",
        ]
        for n in names:
            s = part["summary"][n]
            lines.append(
                f"| {n} | {s['houses']} | {s['as_recorded']} | {len(s['under'])} {s['under']} "
                f"| {len(s['over'])} {s['over']} |"
            )
        lines += [
            "",
            "| House | On record | " + " | ".join(names) + " |",
            "|---|---|" + "---|" * len(names),
        ]
        for house, r in part["rows"].items():
            lines.append(
                f"| {house} | {r['style']} | "
                + " | ".join(_m(r["heights_m"][n]) for n in names)
                + " |"
            )
        lines.append("")
    for key, title in (
        ("moved_population", "the stored houses"),
        ("moved_county", "the county houses"),
    ):
        if key not in doc:
            continue
        part = doc[key]
        lines += [
            f"## Moved by more than {MOVED * 100:.0f} % of today's wall height: {title} "
            f"({part['houses']} with a wall height)",
            "",
            "| Rule | Up | Down |",
            "|---|---|---|",
        ]
        for n in names:
            got = part["rules"][n]
            lines.append(
                f"| {n} | {len(got['up'])} {got['up']} | {len(got['down'])} {got['down']} |"
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.wall_height_planes", description=__doc__)
    p.add_argument("--measured", type=Path, help="evals.upper_roof's measured run")
    p.add_argument("--heldout", type=Path, help="evals.upper_roof's heldout run")
    p.add_argument("--stories", type=Path, help="evals.stories_check's report folder")
    p.add_argument("--population", type=Path, help="evals.upper_roof's population run")
    p.add_argument("--out", type=Path, required=True)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    doc: dict[str, Any] = {"rules": list(RULES), "correct_from": CORRECT_FROM}
    if args.measured:
        doc["drawings"] = against_drawings(_read(args.measured / "houses.json")["houses"])
        rec.case("drawings", "passed", detail=doc["drawings"]["summary"])
    if args.heldout:
        county = _read(args.heldout / "houses.json")["houses"]
        doc["moved_county"] = moved(county)
        if args.stories:
            rows = _read(args.stories / "stories_check.json")["sets"]["county"]["rows"]
            doc["storeys"] = against_storeys(county, rows)
            rec.case("storeys", "passed", detail=doc["storeys"]["summary"])
    if args.population:
        doc["moved_population"] = moved(_read(args.population / "houses.json")["houses"])
        rec.case("population", "passed", detail=doc["moved_population"]["rules"])
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "wall_height_planes.json").write_text(
        json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8"
    )
    (args.out / "wall_height_planes.md").write_text(markdown(doc), encoding="utf-8")
    print(args.out / "wall_height_planes.md")
    rec.finish({"sets": [k for k in doc if k not in ("rules", "correct_from")]})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
