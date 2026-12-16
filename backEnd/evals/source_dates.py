"""``python -m evals.source_dates``: when each outside source of a house was captured, how often
the product knows it, how precisely and how (EVAL_REPORT 178).

Every reading here is the product's own code (:mod:`basis.geo.source_dates` and the readers
that feed it); nothing is re-implemented:

* ``lidar``: each house's lidar read as the gather reads it, :func:`basis.geo.lidar.summarize`
  (the federal index, ``GEO_LIDAR_SUFFIX_YEAR`` on as shipped), else NOAA's surveys
  (:func:`basis.geo.noaa.read_points`), else the USGS work units at the pin (their published
  window only: those tiles are 20 to 385 MB each and are not downloaded here, so their points
  are not dated by this harness). Then the published window: the 3DEP index's work unit
  (:func:`basis.geo.source_dates.work_unit_window`), NOAA's packaged catalogue dates, and the
  year in the name, assembled by :func:`basis.geo.source_dates.lidar_record`.
* ``pictures``: the current public view each coverage house got in section 175's run
  (``verification/overhead_check/v1/run1/views``, ranked as the gather ranks them), dated by
  :func:`basis.geo.imagery.acquired_at`; the footprint on record's picture date as section
  130's run stored it (``house.json``), read by :func:`basis.geo.source_dates.structure_captured`.
* ``earth``: every status strip section 174's thirty captures stored, read by the shipped
  reader before this section (OCR on every strip) and after it
  (:func:`basis.capture.imagery_date.read_status_date`, an empty date slot said so).
* ``quantities``: the proof that the dates change no quantity, on section 159's stored gathers
  (:func:`evals.draft_shape_check.load_houses`): each shell derived again from its stored points
  as the gather derives it, once as stored and once with every point carrying a GPS time (the
  readers now keep it), and each house's drafts written with and without the dates this run
  found; every pair hashed.
* ``score``: the tables (``summary.json``).

The houses: section 130's 199 coverage houses (``lidar_coverage_2026-12-14/houses``) and the
ten HABS houses of ``evals/fixtures/measure_truth`` (at their truth point, 40 m each way as a
gather with no parcel reads). Section 174's twenty private typed addresses are 20 of the 199.
Public data only, nothing paid; every file goes under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.source_dates lidar --out OUT [--houses h000,h001]
    uv run python -m evals.source_dates pictures --out OUT
    uv run python -m evals.source_dates earth --out OUT
    uv run python -m evals.source_dates quantities --out OUT
    uv run python -m evals.source_dates score --out OUT
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import time
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, Final

from basis.geo import imagery, lidar, noaa, registry, source_dates, usgs_tiles
from basis.geo.http import PoliteClient, SourceError
from evals import record

COMPONENT: Final = "source_dates"
VERSION: Final = "v1"
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
COVERAGE: Final = DATA / "lidar_coverage" / "lidar_coverage_2026-12-14" / "houses"
VIEWS_175: Final = DATA / "verification" / "overhead_check" / "v1" / "run1" / "views"
TYPED_174: Final = DATA / "verification" / "typed_address_runs" / "v1" / "run_2026-12-16"
TYPED_STORAGE: Final = DATA / "work" / "typed_addr" / "tmp" / "basis-local-storage"
HABS: Final = Path(__file__).parent / "fixtures" / "measure_truth"
HABS_HALF_M: Final = 40.0
MAX_NODES: Final = 64
FEDERAL: Final = "us-3dep-lidar"


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, default=str) + "\n", encoding="utf-8")


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def houses() -> dict[str, tuple[float, float, tuple[float, float, float, float]]]:
    """Every house: ``id -> (lon, lat, box)``, the coverage houses then HABS."""
    out: dict[str, tuple[float, float, tuple[float, float, float, float]]] = {}
    for folder in sorted(COVERAGE.iterdir()) if COVERAGE.is_dir() else []:
        meta = folder / "house.json"
        if not meta.is_file():
            continue
        h = _read(meta)
        lon, lat = h["pin"]
        out[folder.name] = (float(lon), float(lat), tuple(h["box_lonlat"]))
    for path in sorted(HABS.glob("*.json")):
        loc = _read(path).get("location") or {}
        if "lat" in loc and "lon" in loc:
            lon, lat = float(loc["lon"]), float(loc["lat"])
            out[path.stem] = (lon, lat, lidar.box_around(lon, lat, HABS_HALF_M))
    return out


# ------------------------------------------------------------------ lidar


async def date_lidar(
    client: PoliteClient, lon: float, lat: float, box: tuple[float, float, float, float]
) -> dict[str, Any]:
    """One house's lidar and its dates, as the gather finds them (module doc)."""
    started = time.monotonic()
    out: dict[str, Any] = {}
    summary = await lidar.summarize(client, lon, lat, box, max_nodes=MAX_NODES, suffix_year=True)
    source, unit = FEDERAL, None
    published: source_dates.Captured | None = None
    if summary is not None:
        published, unit = await source_dates.work_unit_window(
            client, lon, lat, summary.project, summary.flown, source
        )
        name_year = lidar.survey_year(summary.project)
    else:
        read = await noaa.read_points(client, lon, lat, box, max_nodes=MAX_NODES)
        if read is not None:
            source = noaa.SOURCE
            summary = await asyncio.to_thread(noaa.summarize, read, lon, lat, box)
            published = source_dates.noaa_captured(source, summary.project)
            name_year = source_dates.title_year(summary.project)
        else:
            units = await usgs_tiles.work_units(client, lon, lat)
            if not units:
                return {"source": None, "seconds": round(time.monotonic() - started, 1)}
            got = units[0]
            source, unit = usgs_tiles.SOURCE, got.name
            published = source_dates.window_captured(
                source,
                source_dates.WorkUnit(
                    got.name,
                    got.project,
                    got.link,
                    source_dates.ms_date(got.collect_start),
                    source_dates.ms_date(got.collect_end),
                ),
                "read",
            )
            named = source_dates.name_captured(source, got.name, lidar.survey_year(got.name))
            out = source_dates.lidar_record(source, None, published, named, unit)
            out["dates"]["points"]["note"] = (
                "not read by this harness: the USGS tiles are 20 to 385 MB each"
            )
            out.update(source=source, project=got.name, points_read=False)
            out["seconds"] = round(time.monotonic() - started, 1)
            return out
    named = source_dates.name_captured(source, summary.project, name_year)
    out = source_dates.lidar_record(source, summary.flown, published, named, unit)
    out.update(
        source=source,
        project=summary.project,
        year=summary.year,
        points=summary.points,
        building=summary.building is not None,
        points_read=True,
        seconds=round(time.monotonic() - started, 1),
    )
    return out


async def _lidar_all(out: Path, wanted: Sequence[str] | None, rec: Any) -> None:
    client = PoliteClient()
    try:
        for h, (lon, lat, box) in houses().items():
            if wanted and h not in wanted:
                continue
            path = out / "lidar" / f"{h}.json"
            if path.is_file():
                continue
            try:
                got = await date_lidar(client, lon, lat, box)
            except SourceError as exc:
                got = {"source": None, "failed": exc.code, "detail": exc.detail[:200]}
            _write(path, {"house": h, **got})
            rec.case(h, "passed" if got.get("captured") else "failed")
            print(h, got.get("source"), (got.get("captured") or {}).get("start"), flush=True)
    finally:
        await client.aclose()


def run_lidar(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out / "logs" / "lidar",
        harness=__name__,
        args=args,
        component=COMPONENT,
        version=VERSION,
    )
    wanted = args.houses.split(",") if args.houses else None
    asyncio.run(_lidar_all(args.out, wanted, rec))
    rec.finish({"houses": len(list((args.out / "lidar").glob("*.json")))})
    return 0


# ------------------------------------------------------------------ pictures


async def _pictures_all(out: Path) -> dict[str, Any]:
    by_id = {s.id: s for s in registry.load()}
    client = PoliteClient()
    got: dict[str, Any] = {}
    try:
        for h, (lon, lat, _box) in houses().items():
            entry: dict[str, Any] = {}
            meta = VIEWS_175 / h / "view.json"
            if meta.is_file():
                view = _read(meta)
                source = by_id.get(view["source"])
                if source is not None:
                    taken = await imagery.acquired_at(client, source, lat, lon, view.get("year"))
                    entry["overhead"] = {**taken.record(), "year_175": view.get("year")}
            house = COVERAGE / h / "house.json"
            if house.is_file():
                raw = _read(house).get("image_date")
                on = source_dates.ms_date(raw)
                entry["footprint"] = source_dates.structure_captured(
                    "us-usa-structures", None if on is None else on.isoformat()
                ).record()
            got[h] = entry
    finally:
        await client.aclose()
    return got


def run_pictures(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out / "logs" / "pictures",
        harness=__name__,
        args=args,
        component=COMPONENT,
        version=VERSION,
    )
    got = asyncio.run(_pictures_all(args.out))
    _write(args.out / "pictures.json", got)
    for h, e in got.items():
        rec.case(h, "passed" if e else "skipped")
    rec.finish({"houses": len(got)})
    return 0


# ------------------------------------------------------------------ Google Earth


def run_earth(args: argparse.Namespace) -> int:
    """Every stored status strip of section 174, read before and after (module doc)."""
    from basis.capture import imagery_date as idt

    rec = record.EvalRun.begin(
        args.out / "logs" / "earth",
        harness=__name__,
        args=args,
        component=COMPONENT,
        version=VERSION,
    )
    tess = idt.tesseract_path(None)
    collected = _read(TYPED_174 / "collected.json")
    rows: list[dict[str, Any]] = []
    for h, got in collected.items():
        for view in got.get("views") or []:
            stored = TYPED_STORAGE / view["uri"][len("gs://") :]
            strip = stored.with_name(stored.stem + ".status.png")
            if not strip.is_file():
                continue
            data = strip.read_bytes()
            # Before: the reader as it shipped (OCR on every strip).
            text = idt.ocr_line(idt._prepared(data), tess) if tess else ""
            found = idt.parse_status_text(text, latest_year=2027)
            after = idt.read_status_date(data, tess, latest_year=2027)
            rows.append(
                {
                    "house": h,
                    "label": view["label"],
                    "before": None if found is None else found[1].isoformat(),
                    "before_text": text,
                    "after": None if after.on is None else after.on.isoformat(),
                    "after_note": after.note,
                    "shows_text": idt.shows_text(data),
                }
            )
            rec.case(f"{h}/{view['label']}", "passed" if after.on else "failed")
    _write(args.out / "earth.json", rows)
    rec.finish({"views": len(rows)})
    return 0


# ------------------------------------------------------------------ quantities


def _hash(doc: Any) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()


def _drafted(lidar_rec: Mapping[str, Any], shell_rec: Mapping[str, Any]) -> dict[str, Any]:
    """Each drafted row's quantity, inputs and record, the dates' own keys left out."""
    from basis.activities.draft_inputs import shell_source
    from basis.config import Settings
    from basis.domain import measure_drafts as md

    s = Settings()
    got, skipped = md.exterior_drafts(
        shell_source("g", lidar_rec, shell_rec),
        {},
        {},
        cut_roof=s.measure_drafts_cut_roof,
        size_check=s.measure_drafts_size_check,
        wall_height=s.measure_drafts_wall_height,
    )
    dates = ("source_dates", "source_dates_text")
    return {
        "skipped": skipped,
        "rows": {
            label: {
                "quantity": str(d.quantity),
                "inputs": {k: v for k, v in d.inputs.items() if k not in dates},
                "record": {k: v for k, v in d.record.items() if k not in dates},
            }
            for label, d in got.items()
        },
        "dated": sorted(label for label, d in got.items() if "source_dates" in d.inputs),
    }


def run_quantities(args: argparse.Namespace) -> int:
    from dataclasses import replace

    import numpy as np

    from basis.config import Settings
    from evals import draft_shape_check as dsc
    from evals import measure_points

    out: Path = args.out
    rec = record.EvalRun.begin(
        out / "logs" / "quantities",
        harness=__name__,
        args=args,
        component=COMPONENT,
        version=VERSION,
    )
    settings = Settings()
    pictures = _read(out / "pictures.json") if (out / "pictures.json").is_file() else {}
    rows: dict[str, Any] = {}
    path = out / "quantities.json"
    if path.is_file():
        rows = _read(path)
    for house in dsc.load_houses().values():
        if house.name in rows or house.shell is None:
            continue
        doc: dict[str, Any] = {}
        if house.points is not None:
            pts = measure_points.load_points(house.points)
            timed = replace(pts, t=np.linspace(3e8, 3e8 + 600, pts.x.size))
            a, b = (
                dsc.derive_record(
                    p,
                    house.pin,
                    house.lidar["box_lonlat"],
                    house.shift,
                    house.structure,
                    "grid",
                    settings,
                )
                for p in (pts, timed)
            )
            doc["shell_same"] = _hash(a) == _hash(b)
        dated = dict(house.lidar)
        mine = out / "lidar" / f"{house.name}.json"
        if mine.is_file() and _read(mine).get("captured"):
            dated["captured"] = _read(mine)["captured"]
        footprint = (pictures.get(house.name) or {}).get("footprint")
        if footprint and isinstance(dated.get("structure"), dict):
            dated["structure"] = {**dated["structure"], "captured": footprint}
        plain, with_dates = _drafted(house.lidar, house.shell), _drafted(dated, house.shell)
        doc["drafts_same"] = _hash({**plain, "dated": []}) == _hash({**with_dates, "dated": []})
        doc["rows"] = len(plain["rows"])
        doc["rows_dated"] = len(with_dates["dated"])
        doc["hash"] = _hash(plain)
        rows[house.name] = doc
        _write(path, rows)
        ok = doc["drafts_same"] and doc.get("shell_same", True)
        rec.case(house.name, "passed" if ok else "failed", detail=doc)
    rec.finish(
        {
            "houses": len(rows),
            "shells_compared": sum(1 for d in rows.values() if "shell_same" in d),
            "shells_same": sum(1 for d in rows.values() if d.get("shell_same")),
            "drafts_same": sum(1 for d in rows.values() if d["drafts_same"]),
            "rows": sum(d["rows"] for d in rows.values()),
            "rows_dated": sum(d["rows_dated"] for d in rows.values()),
        }
    )
    return 0


# ------------------------------------------------------------------ score


def _counter_table(counter: Mapping[Any, int], total: int) -> list[list[Any]]:
    return [[k, v, f"{100 * v / total:.0f} %"] for k, v in sorted(counter.items(), key=str)]


def score(out: Path) -> dict[str, Any]:
    """The tables of EVAL_REPORT 178 from the files the other commands wrote."""
    lidar_rows = {p.stem: _read(p) for p in sorted((out / "lidar").glob("*.json"))}
    summary: dict[str, Any] = {"houses": len(lidar_rows)}
    # How each house's lidar date was known, and how precisely.
    best: collections.Counter[str] = collections.Counter()
    precision: collections.Counter[str] = collections.Counter()
    by_source: collections.Counter[Any] = collections.Counter()
    points_found = published_found = name_found = 0
    single_day = multi_day = 0
    week: collections.Counter[Any] = collections.Counter()
    compare: list[dict[str, Any]] = []
    disagree: list[dict[str, Any]] = []
    for h, row in lidar_rows.items():
        cap = row.get("captured")
        if not cap:
            best["no lidar"] += 1
            continue
        by_source[row.get("source")] += 1
        best[cap["how"]] += 1
        precision[cap["precision"]] += 1
        dates = row["dates"]
        pts, pub, nm = dates["points"], dates["published"], dates["name"]
        flown = pts.get("flown") or {}
        week[flown.get("time")] += 1
        if pts["precision"] != "unknown":
            points_found += 1
            n_days = len(flown.get("days") or [])
            single_day += n_days == 1
            multi_day += n_days > 1
        if pub and pub["precision"] != "unknown":
            published_found += 1
        if nm["precision"] != "unknown":
            name_found += 1
        if dates.get("disagrees"):
            disagree.append({"house": h, "project": row.get("project"), **dates})
        name_year = int(nm["start"][:4]) if nm["precision"] != "unknown" else None
        p_years = (
            (int(pts["start"][:4]), int(pts["end"][:4])) if pts["precision"] != "unknown" else None
        )
        w_years = (
            (int(pub["start"][:4]), int(pub["end"][:4]))
            if pub and pub["precision"] != "unknown"
            else None
        )
        inside = None
        if pts["precision"] != "unknown" and w_years and pub:
            inside = pub["start"] <= pts["start"] and pts["end"] <= pub["end"]
        compare.append(
            {
                "house": h,
                "source": row.get("source"),
                "project": row.get("project"),
                "name_year": name_year,
                "points_years": p_years,
                "window_years": w_years,
                "points_in_window": inside,
                "matched_by": ""
                if not pub or pub["precision"] == "unknown"
                else pub.get("note", ""),
            }
        )
    summary["lidar_best_how"] = dict(best)
    summary["lidar_best_precision"] = dict(precision)
    summary["lidar_by_source"] = dict(by_source)
    summary["points_dated"] = points_found
    summary["points_single_day"] = single_day
    summary["points_several_days"] = multi_day
    summary["points_time_kind"] = {str(k): v for k, v in week.items()}
    summary["published_found"] = published_found
    summary["name_year_found"] = name_found
    summary["disagreements"] = disagree

    def off_by(name_year: int | None, years: Any) -> int | None:
        if name_year is None or not years:
            return None
        first, last = years
        return (
            0
            if first <= name_year <= last
            else (name_year - last if name_year > last else name_year - first)
        )

    gaps_points = collections.Counter(
        off_by(c["name_year"], c["points_years"]) for c in compare if c["points_years"]
    )
    gaps_window = collections.Counter(
        off_by(c["name_year"], c["window_years"]) for c in compare if c["window_years"]
    )
    summary["name_vs_points_years"] = {str(k): v for k, v in sorted(gaps_points.items(), key=str)}
    summary["name_vs_window_years"] = {str(k): v for k, v in sorted(gaps_window.items(), key=str)}
    summary["points_in_window"] = dict(
        collections.Counter(str(c["points_in_window"]) for c in compare)
    )
    summary["work_unit_matched_by"] = dict(
        collections.Counter(
            "name"
            if "named as the survey" in c["matched_by"]
            else "date"
            if "holds the days" in c["matched_by"]
            else "read"
            if "tiles were read" in c["matched_by"]
            else "NOAA catalogue"
            if "NOAA's catalogue" in c["matched_by"]
            else "none"
            for c in compare
        )
    )
    summary["compare"] = compare
    # Pictures.
    pictures_path = out / "pictures.json"
    if pictures_path.is_file():
        pictures = _read(pictures_path)
        for part in ("overhead", "footprint"):
            rows = [e[part] for e in pictures.values() if part in e]
            summary[f"{part}_precision"] = dict(
                collections.Counter(f"{r['precision']} / {r['how']}" for r in rows).most_common()
            )
            summary[f"{part}_houses"] = len(rows)
        notes = collections.Counter(
            e["overhead"]["note"].split(" (")[0] for e in pictures.values() if "overhead" in e
        )
        summary["overhead_notes"] = dict(notes.most_common())
        picture_sources: dict[str, collections.Counter[str]] = {}
        for e in pictures.values():
            if "overhead" in e:
                o = e["overhead"]
                picture_sources.setdefault(o["source"], collections.Counter())[o["precision"]] += 1
        summary["overhead_picture_sources"] = {
            k: dict(v) for k, v in sorted(picture_sources.items())
        }
        # The years apart, per house, of the sources the drafts stand on.
        apart: collections.Counter[str] = collections.Counter()
        for h, e in pictures.items():
            dates = []
            row = lidar_rows.get(h)
            for raw in (
                (row or {}).get("captured"),
                e.get("footprint"),
                e.get("overhead"),
            ):
                got = source_dates.from_record(raw)
                if got is not None:
                    dates.append(got)
            known = [d for d in dates if d.years is not None]
            if len(known) < 2:
                apart["fewer than two dated"] += 1
                continue
            gap = max(d.years[0] for d in known if d.years) - min(
                d.years[1] for d in known if d.years
            )
            apart[
                "same year"
                if gap <= 0
                else "1-2 years"
                if gap <= 2
                else "3-5 years"
                if gap <= 5
                else "6+ years"
            ] += 1
        summary["sources_years_apart"] = dict(apart)
    earth_path = out / "earth.json"
    if earth_path.is_file():
        rows = _read(earth_path)
        summary["earth_views"] = len(rows)
        summary["earth_before_read"] = sum(1 for r in rows if r["before"])
        summary["earth_after_read"] = sum(1 for r in rows if r["after"])
        summary["earth_no_date_shown"] = sum(
            1 for r in rows if r["after_note"].startswith("the viewer showed no")
        )
        summary["earth_same_dates"] = all(r["before"] == r["after"] for r in rows)
        summary["earth_by_label"] = {
            label: [
                sum(1 for r in rows if r["label"] == label and r["after"]),
                sum(1 for r in rows if r["label"] == label),
            ]
            for label in sorted({r["label"] for r in rows})
        }
    _write(out / "summary.json", summary)
    return summary


def run_score(args: argparse.Namespace) -> int:
    got = score(args.out)
    print(
        json.dumps(
            {k: v for k, v in got.items() if k not in ("compare", "disagreements")}, indent=1
        )
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.source_dates")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("lidar", "pictures", "earth", "quantities", "score"):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, required=True)
        if name == "lidar":
            p.add_argument("--houses", default=None)
    args = parser.parse_args(argv)
    return {
        "lidar": run_lidar,
        "pictures": run_pictures,
        "earth": run_earth,
        "quantities": run_quantities,
        "score": run_score,
    }[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["date", "houses", "main", "score"]
