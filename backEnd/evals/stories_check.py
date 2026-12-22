"""``python -m evals.stories_check``: the lidar wall height against a storey count on record
(EVAL_REPORT 207).

**The question.** The siding draft hangs on one wall height, the shell's main eave. Section 206
found it reads the lower of two levels on a house whose taller block has no eave on the roof's
outline, and built a warning from the roof planes. That warning was checked by one reader's
eye. This harness checks it, and the wall height itself, against a second source that does
not come from the lidar: the storeys a public record prints for the house. In the product the
second source is the appraisal's ``improvements.stories``
(:func:`basis.domain.measure_drafts.stories_verdict`, ``MEASURE_DRAFTS_STORIES_CHECK``).

**The houses.**

* ``county``: the Fairfax houses of section 128 (``site_truth/lidar``). The county's open
  data gives each dwelling a style ("2 Story", "1 1/2 Story", "Split Level ...": the Tax
  Administration's dwelling table, read by the parcel at the house's pin). The ``county``
  stage reads it: one parcel query and three table queries a house, free, no key.
* ``measured``: the HABS houses (section 105), whose drawings give the storeys and the eave.

The lidar side is read from runs of :mod:`evals.upper_roof` (``heldout`` and ``measured``): the
wall height as the product drafts it, and section 206's mark.

**The candidates** (:data:`LINES`): the wall height under which a house on record as two
storeys is read as one. The product's line is the shell's own (:data:`basis.geo.shell.
STOREY_EAVE_M`, 5 m).

Every file this writes goes under the private data directory: the county's records name
parcels.

Usage (from ``backEnd/``)::

    uv run python -m evals.stories_check county --out RUN/county
    uv run python -m evals.stories_check report --county RUN/county \\
        --heldout RUN/heldout --measured RUN/measured --out RUN/stories
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from basis.domain import measure_drafts as md
from basis.geo import shell
from evals import measure_truth as mt
from evals import record

COMPONENT: Final = "upper_roof"
VERSION: Final = "v1"
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
FAIRFAX: Final = DATA / "site_truth" / "lidar"
#: Fairfax County's open data (ArcGIS Online, the county's own organisation).
COUNTY: Final = "https://services1.arcgis.com/ioennV6PpG5Xodq0/ArcGIS/rest/services"
PARCELS: Final = "Parcels"
DWELLINGS: Final = "Tax_Administration_Real_Estate_Dwelling_Data"
ADDITIONS: Final = "Tax_Administration_Real_Estate_Dwelling_Addition_Data"
BUILDINGS: Final = "Buildings"
#: The county's style, as storeys. A style not here (a split level, a split foyer) has no
#: storey count an appraisal would print one way, and is not compared.
STYLES: Final[dict[str, Decimal]] = {
    "1 Story": Decimal(1),
    "1 1/2 Story": Decimal("1.5"),
    "2 Story": Decimal(2),
    "2 1/2 Story": Decimal("2.5"),
    "3 Story": Decimal(3),
}
#: Candidate lines (metres) under which a two-storey house is read as one storey: a storey and
#: a half at 2.5, 2.75 (9 ft), 3.0, 3.25 and 3.5 m a storey, the product's 5 m, and 5.5 and 6.
LINES: Final = (3.75, 4.125, 4.5, 4.875, shell.STOREY_EAVE_M[0], 5.25, 5.5, 6.0)

Fetch = Callable[[str, Mapping[str, Any]], dict[str, Any]]


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")


def county_get(service: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """One query of a county layer. No key, no account; a generic client name."""
    query = urllib.parse.urlencode({"f": "json", **params})
    url = f"{COUNTY}/{service}/FeatureServer/0/query?{query}"
    request = urllib.request.Request(url, headers={"User-Agent": "research-client"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
        got: dict[str, Any] = json.loads(response.read())
    return got


def _rows(answer: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [f["attributes"] for f in answer.get("features") or [] if "attributes" in f]


def county_record(lon: float, lat: float, fetch: Fetch = county_get) -> dict[str, Any]:
    """The county's record of the house at a point: the parcel, then its dwelling rows, its
    additions and the building outline's own height. A point on no parcel or on several is
    recorded as that and nothing more is asked."""
    at = {
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "returnGeometry": "false",
    }
    parcels = _rows(fetch(PARCELS, {**at, "outFields": "PIN,PARCEL_TYPE"}))
    out: dict[str, Any] = {"parcels": len(parcels)}
    if len(parcels) != 1:
        return out
    pin = str(parcels[0]["PIN"]).replace("'", "")
    where = {"where": f"PARID='{pin}'", "outFields": "*"}
    out["dwellings"] = _rows(fetch(DWELLINGS, where))
    out["additions"] = _rows(fetch(ADDITIONS, where))
    out["buildings"] = _rows(
        fetch(BUILDINGS, {**at, "outFields": "TYPE,BLDG_HEIGHT,TOP_ELEV,GROUND_ELEV,SOURCE"})
    )
    return out


def storeys_on_record(row: Mapping[str, Any]) -> tuple[Decimal | None, str | None]:
    """``(storeys, the county's style)`` of a county record with exactly one dwelling; a style
    with no storey count (or no single dwelling) gives None."""
    dwellings = row.get("dwellings") or []
    if len(dwellings) != 1:
        return None, None
    style = dwellings[0].get("STYLE_DESC")
    return (STYLES.get(style) if isinstance(style, str) else None), style


def compare(
    lidar: Mapping[str, Mapping[str, Any]], storeys: Mapping[str, tuple[Decimal | None, str | None]]
) -> dict[str, dict[str, Any]]:
    """One row a house: the storeys on record, the wall height the product drafts on, the
    product's verdict (:func:`basis.domain.measure_drafts.stories_verdict`) and section 206's
    mark."""
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(lidar):
        house = lidar[name]
        count, style = storeys.get(name, (None, None))
        eave = house.get("eave_main_m")
        note = house.get("upper_roof") or {}
        row: dict[str, Any] = {
            "style": style,
            "storeys": None if count is None else float(count),
            "wall_height_m": eave,
            "upper_roof_marked": note.get("marked") is True,
            "upper_roof_share": note.get("share"),
            "upper_roof_starts_m": note.get("height_m"),
        }
        told = md.stories_verdict(None if eave is None else Decimal(str(eave)), count)
        if told is not None:
            row |= {"reads": told.reads, "whole": told.whole, "under": not told.agrees}
            row["over"] = told.reads > told.whole
        out[name] = row
    return out


def under_line(rows: Mapping[str, Mapping[str, Any]], line_m: float, whole: int = 2) -> list[str]:
    """The houses on record at ``whole`` storeys whose wall height is under ``line_m``."""
    return [
        name
        for name, r in sorted(rows.items())
        if r.get("whole") == whole
        and r["wall_height_m"] is not None
        and r["wall_height_m"] < line_m
    ]


def cross(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    """The storeys check against section 206's mark, on the houses both could be asked of."""
    out: dict[str, list[str]] = {"both": [], "storeys_only": [], "planes_only": [], "neither": []}
    for name, r in sorted(rows.items()):
        if "under" not in r:
            continue
        key = (
            "both"
            if r["under"] and r["upper_roof_marked"]
            else "storeys_only"
            if r["under"]
            else "planes_only"
            if r["upper_roof_marked"]
            else "neither"
        )
        out[key].append(name)
    return out


def summarize(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    compared = {n: r for n, r in rows.items() if "under" in r}
    by_storeys: dict[str, dict[str, Any]] = {}
    for r in compared.values():
        got = by_storeys.setdefault(f"{r['storeys']:g}", {"houses": 0, "under": 0, "heights": []})
        got["houses"] += 1
        got["under"] += int(r["under"])
        got["heights"].append(r["wall_height_m"])
    for got in by_storeys.values():
        got["heights"] = sorted(got["heights"])
    return {
        "houses": len(rows),
        "no_wall_height": sorted(n for n, r in rows.items() if r["wall_height_m"] is None),
        "no_storeys": sorted(n for n, r in rows.items() if r["storeys"] is None),
        "compared": len(compared),
        "under": sorted(n for n, r in compared.items() if r["under"]),
        "over": sorted(n for n, r in compared.items() if r["over"]),
        "by_storeys": by_storeys,
        "lines": {f"{line:g}": under_line(rows, line) for line in LINES},
        "cross": cross(rows),
    }


def markdown(doc: Mapping[str, Any]) -> str:
    lines = ["# The wall height against the storeys on record", ""]
    for name, part in doc["sets"].items():
        s = part["summary"]
        lines += [
            f"## {name}",
            "",
            f"{s['houses']} houses; {s['compared']} compared (no wall height: "
            f"{len(s['no_wall_height'])}; a style with no storey count: {len(s['no_storeys'])}). "
            f"Read under the storeys on record: {len(s['under'])} {s['under']}. Read over: "
            f"{len(s['over'])} {s['over']}.",
            "",
            "| House | On record | Storeys | Wall height (m) | Reads as | Under | Section 206 "
            "mark | Roof starting above | Starts at (m) |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for house, r in part["rows"].items():
            share = r["upper_roof_share"]
            height = r["wall_height_m"]
            lines.append(
                f"| {house} | {r['style'] or ''} "
                f"| {'' if r['storeys'] is None else format(r['storeys'], 'g')} "
                f"| {'' if height is None else round(height, 2)} "
                f"| {r.get('reads', '')} | {'yes' if r.get('under') else ''} "
                f"| {'yes' if r['upper_roof_marked'] else ''} "
                f"| {'' if share is None else f'{share * 100:.0f} %'} "
                f"| {r['upper_roof_starts_m'] or ''} |"
            )
        lines += [
            "",
            "| Line for two storeys (m) | Two-storey houses read under it |",
            "|---|---|",
        ]
        for line, names in s["lines"].items():
            mark = " (the product's)" if float(line) == shell.STOREY_EAVE_M[0] else ""
            lines.append(f"| {line}{mark} | {len(names)} {names} |")
        c = s["cross"]
        lines += [
            "",
            f"Both checks: {c['both']}. The storeys check alone: {c['storeys_only']}. The roof "
            f"planes alone: {c['planes_only']}. Neither: {len(c['neither'])} houses.",
            "",
        ]
    return "\n".join(lines) + "\n"


def measured_storeys() -> dict[str, tuple[Decimal | None, str | None]]:
    """The HABS houses' storeys as their drawings give them."""
    return {h.id: (Decimal(str(h.stories)), f"{h.stories:g} (drawing)") for h in mt.load_all()}


def run_county(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    out: dict[str, Any] = {}
    for sub in sorted(p for p in args.houses.iterdir() if (p / "points.json").is_file()):
        pin = _read(sub / "points.json")["pin"]
        try:
            row = county_record(float(pin[0]), float(pin[1]))
        except OSError as error:  # recorded on the house, not hidden
            row = {"error": f"{type(error).__name__}: {error}"}
        out[sub.name] = row
        count, style = storeys_on_record(row)
        rec.case(
            sub.name,
            "failed" if "error" in row else "passed",
            detail={"parcels": row.get("parcels"), "style": style},
        )
        time.sleep(args.pause)
    _write(args.out / "county.json", out)
    with_one = sum(1 for r in out.values() if len(r.get("dwellings") or []) == 1)
    print(f"{len(out)} houses; {with_one} with one dwelling on record")
    rec.finish({"houses": len(out), "one_dwelling": with_one})
    return 0


def run_report(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    sets: dict[str, dict[str, Any]] = {}
    if args.county and args.heldout:
        county = _read(args.county / "county.json")
        storeys = {name: storeys_on_record(row) for name, row in county.items()}
        rows = compare(_read(args.heldout / "houses.json")["houses"], storeys)
        sets["county"] = {"rows": rows, "summary": summarize(rows)}
    if args.measured:
        rows = compare(_read(args.measured / "houses.json")["houses"], measured_storeys())
        sets["measured"] = {"rows": rows, "summary": summarize(rows)}
    doc = {"line_m": shell.STOREY_EAVE_M[0], "sets": sets}
    _write(args.out / "stories_check.json", doc)
    (args.out / "stories_check.md").write_text(markdown(doc), encoding="utf-8")
    for name, part in sets.items():
        s = part["summary"]
        rec.case(name, "passed", detail={"compared": s["compared"], "under": len(s["under"])})
    print(args.out / "stories_check.md")
    rec.finish({name: len(part["summary"]["under"]) for name, part in sets.items()})
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.stories_check", description=__doc__)
    sub = p.add_subparsers(dest="stage", required=True)
    c = sub.add_parser("county", help="read the county's dwelling record of each house")
    c.add_argument("--houses", type=Path, default=FAIRFAX)
    c.add_argument("--pause", type=float, default=0.5, help="seconds between houses")
    c.add_argument("--out", type=Path, required=True)
    r = sub.add_parser("report", help="the tables")
    r.add_argument("--county", type=Path, help="a county stage's folder")
    r.add_argument("--heldout", type=Path, help="evals.upper_roof's heldout run")
    r.add_argument("--measured", type=Path, help="evals.upper_roof's measured run")
    r.add_argument("--out", type=Path, required=True)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    return run_county(args) if args.stage == "county" else run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
