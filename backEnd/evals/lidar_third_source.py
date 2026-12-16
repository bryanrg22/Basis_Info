"""``python -m evals.lidar_third_source``: what the USGS work-unit tiles give at houses neither
the federal index nor NOAA has lidar for (EVAL_REPORT 155; ``GEO_LIDAR_FALLBACK=noaa+usgs``).

Three stages over one directory, every one free (public sources, no key, no model):

``collect``
    The houses of a second-source run (:mod:`evals.lidar_second_source`) that NOAA had no
    lidar for, in the order of their ids. At each, the product's 80 m area read through
    :func:`basis.geo.usgs_tiles.read_points` and cached as the other harnesses cache their
    houses. Tiles are downloaded once into ``--tiles`` (a disk cache in front of the client:
    :class:`CachingTransport`), each download's bytes and seconds logged, and no new download
    is started past ``--budget-mb`` in all.

``score``
    Each cached read through the product's own shell and drafts with the defaults, exactly as
    :func:`evals.lidar_second_source.score_house` scores the NOAA reads. ``--readings`` adds one
    reader's ``fits`` / ``wrong`` / ``unclear`` per drafted house, tallied and never scored.

``positions``
    Whether the reader puts points where they are: houses of a coverage run whose federal
    Entwine project is a work unit that also has tiles, read from the tiles too, and the
    displacement between the two height pictures
    (:func:`evals.lidar_second_source.displacement`).

The footprint on record is the only reference a no-lidar house has: the overlap and the ratio
say whether the draft and the footprint agree, not which is right.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import httpx

from basis.geo import structures, usgs_tiles
from basis.geo.http import PoliteClient, SourceError
from evals import lidar_coverage as lc
from evals import lidar_second_source as l2
from evals import lidar_setups as ls
from evals import measure_points, record

COMPONENT: Final = "lidar_third_source"
VERSION: Final = "v1"
#: The cap the harness reads with: high enough that every tile a house needs is read and its
#: size recorded (the product's cap is ``GEO_LIDAR_TILE_MAX_MB``).
READ_CAP_BYTES: Final = 1_500_000_000
NOAA_NONE: Final = ("no_survey", "no_points")
#: The product's draft rules today: section 137's ("wall height") and since then
#: GEO_SHELL_WALL_PLANES drop (section 150) and GEO_SHELL_KEEP larger (section 154). Both are
#: scored; the first is the headline, the second is the comparison with section 137.
DEFAULTS: Final = ls.Setup(
    "defaults",
    "as wall height, and GEO_SHELL_WALL_PLANES drop (section 150) and GEO_SHELL_KEEP larger "
    "(section 154): the product's defaults on 2026-12-15",
    {"pieces": "one", "old_classes": "read", "wall_planes": "drop"},
    "refuse",
    "refuse",
    height_reads=9,
    wall_height="reread",
    keep="larger",
)
AS_137: Final = ls.SETUPS[l2.SETUP]
CACHED: Final = (".laz", ".vpc")


class BudgetSpent(httpx.TransportError):
    """A new download was asked for after the run's byte budget was spent."""


class CachingTransport(httpx.AsyncBaseTransport):
    """Tiles and tile lists from ``folder`` when they were fetched before, else from the
    network, kept and logged (one JSON line a download: URL, bytes, seconds). Every other
    request goes to the network untouched. No new download starts once ``budget_bytes`` have
    been fetched (:class:`BudgetSpent`)."""

    def __init__(self, folder: Path, log: Path, budget_bytes: int, inner: Any = None) -> None:
        self.folder = folder
        self.log = log
        self.budget = budget_bytes
        self.inner = inner if inner is not None else httpx.AsyncHTTPTransport()
        self.fetched = 0
        self.budget_hit = False

    def path_for(self, url: str) -> Path:
        parts = url.rstrip("/").split("/")
        name = parts[-1]
        hits = sorted(self.folder.glob(f"*/{name}"))
        if hits:
            return hits[0]
        parent = parts[-3] if parts[-2].lower() == "laz" else parts[-2]
        return self.folder / parent / name

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if not url.lower().split("?")[0].endswith(CACHED):
            return await self.inner.handle_async_request(request)
        path = self.path_for(url)
        if path.is_file():
            return httpx.Response(200, content=path.read_bytes(), request=request)
        if self.fetched >= self.budget:
            self.budget_hit = True
            raise BudgetSpent(f"the run's download budget of {self.budget} bytes is spent")
        started = time.monotonic()
        response = await self.inner.handle_async_request(request)
        body = await response.aread()
        seconds = time.monotonic() - started
        if response.status_code == 200:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_name(path.name + ".part")
            part.write_bytes(body)
            part.rename(path)
            self.fetched += len(body)
            with self.log.open("a", encoding="utf-8") as f:
                f.write(
                    json.dumps({"url": url, "bytes": len(body), "seconds": round(seconds, 2)})
                    + "\n"
                )
        headers = {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        }
        return httpx.Response(response.status_code, headers=headers, content=body, request=request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def download_seconds(logs: Sequence[Path], urls: Sequence[str]) -> float | None:
    """The seconds the tiles took when they were first downloaded, from the download logs
    (this harness's, and the prefetch's ``curl`` timings); ``None`` if any is missing."""
    seen: dict[str, float] = {}
    for log in logs:
        if not log.is_file():
            continue
        for line in log.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("ok", True) and "url" in row:
                if "seconds" in row and "curl" not in row:
                    seen[row["url"]] = float(row["seconds"])
                elif row.get("curl"):
                    seen[row["url"]] = float(str(row["curl"]).split()[1])
    if not urls or any(u not in seen for u in urls):
        return None
    return round(sum(seen[u] for u in urls), 1)


def max_rss_mb() -> float:
    """The process's peak resident memory so far, in MB (macOS reports bytes, Linux KB)."""
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1e6 if sys.platform == "darwin" else 1e3), 1)


# ------------------------------------------------------------------ collect


def unit_row(u: usgs_tiles.WorkUnit) -> dict[str, Any]:
    return {"name": u.name, "year": u.year, "ql": u.ql, "category": u.category}


async def read_house(
    client: PoliteClient,
    transport: CachingTransport,
    sub: Path,
    house: Mapping[str, Any],
    res: dict[str, Any],
    logs: Sequence[Path],
) -> None:
    pin = (float(house["pin"][0]), float(house["pin"][1]))
    box = tuple(house["box_lonlat"])
    assert len(box) == 4
    lc._write(sub / "house.json", dict(house))
    try:
        units = await usgs_tiles.work_units(client, pin[0], pin[1])
    except SourceError as exc:
        res.update(outcome="index_failed", code=exc.code, detail=str(exc.detail)[:200])
        return
    res["work_units"] = [unit_row(u) for u in units]
    if not units:
        res["outcome"] = "no_work_unit"
        return
    started, before = time.monotonic(), client.requests
    try:
        got = await usgs_tiles.read_points(
            client,
            pin[0],
            pin[1],
            (box[0], box[1], box[2], box[3]),
            max_bytes=READ_CAP_BYTES,
            units=units,
        )
    except SourceError as exc:
        res.update(
            outcome="budget" if transport.budget_hit else "source_failed",
            code=exc.code,
            detail=str(exc.detail)[:200],
        )
        return
    res.update(
        lidar_seconds=round(time.monotonic() - started, 2),
        lidar_requests=client.requests - before,
    )
    if got is None:
        res["outcome"] = "no_points"
        return
    read = got.read
    measure_points.save_points(sub, read)
    lc._write(
        sub / "points.json",
        {
            "project": read.project,
            "ept_url": read.ept_url,
            "nodes": read.nodes,
            "bytes": read.bytes,
            "skipped": list(read.skipped),
            "points": int(read.points.x.size),
            "box_lonlat": list(box),
            "tiles": list(got.tiles),
            "lookup": got.lookup,
        },
    )
    res.update(
        outcome="read",
        project=read.project,
        work_unit=unit_row(got.unit),
        year=got.unit.year,
        tiles=len(got.tiles),
        lookup=got.lookup,
        nodes=read.nodes,
        bytes=read.bytes,
        points=int(read.points.x.size),
        skipped=list(read.skipped),
        decode_seconds=got.seconds_decode,
        max_rss_mb=max_rss_mb(),
        crs=got.crs,
        download_seconds=download_seconds(logs, got.tiles),
    )


async def run_collect(args: argparse.Namespace) -> int:
    out: Path = args.out
    houses = out / "houses"
    houses.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    log = out / "downloads.jsonl"
    logs = [log, *args.prefetch_log]
    transport = CachingTransport(args.tiles, log, int(args.budget_mb * 1_000_000))
    client = PoliteClient(host_interval_s=args.interval_s, transport=transport)
    try:
        for old in sorted((args.second / "houses").iterdir()):
            was = lc._read(old / "result.json") if (old / "result.json").is_file() else {}
            if was.get("outcome") not in NOAA_NONE:
                continue
            if args.only and old.name not in args.only:
                continue
            done = houses / old.name / "result.json"
            if done.is_file() and lc._read(done).get("outcome") not in ("budget", None):
                continue
            done.parent.mkdir(parents=True, exist_ok=True)
            house = lc._read(old / "house.json")
            res: dict[str, Any] = {
                "from": was.get("from"),
                "state": was.get("state"),
                "footprint_m2": was.get("footprint_m2"),
                "noaa": was.get("outcome"),
            }
            await read_house(client, transport, done.parent, house, res, logs)
            lc._write(done, res)
            print(old.name, res["outcome"], res.get("project"), res.get("bytes"), flush=True)
    finally:
        await client.aclose()
    rec.finish({"houses": len(list(houses.glob("*/result.json"))), "fetched": transport.fetched})
    return 0


# ------------------------------------------------------------------ score


def score_house(sub: Path) -> dict[str, Any]:
    """One cached read through the product's shell and drafts under :data:`DEFAULTS`, with the
    same house under section 137's rules beside it (``as_137``)."""
    house, meta = lc._read(sub / "house.json"), lc._read(sub / "points.json")
    points = measure_points.load_points(sub)
    structure = {
        "source": structures.SOURCE,
        "name": structures.NAME,
        "area_m2": house.get("area_m2"),
        "outline": [list(p) for p in house["ring"]],
    }
    both = ls.score(
        points,
        tuple(house["pin"]),
        meta["box_lonlat"],
        [DEFAULTS, AS_137],
        project=meta.get("project"),
        structure=structure,
    )
    row = dict(both[DEFAULTS.name])
    old = both[AS_137.name]
    row["as_137"] = {k: old.get(k) for k in ("labels", "shell_code", "size_ratio", "overlap")}
    area = l2.lidar_area_m2(meta["box_lonlat"])
    row.update(
        density_per_m2=round(points.x.size / area, 2) if area > 0 else 0.0,
        classes=sorted({int(c) for c in set(points.cls.tolist())}),
    )
    return row


def _median(values: Sequence[float]) -> float | None:
    return round(statistics.median(values), 3) if values else None


def summarize(
    results: Mapping[str, Mapping[str, Any]],
    rows: Mapping[str, Mapping[str, Any]],
    readings: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The second-source summary of the same houses (:func:`l2.summarize`), with what the
    tiles cost: bytes, tiles and download seconds a house, and which lookup found them."""
    doc = l2.summarize(results, rows, readings)
    doc["drafted_as_137"] = sum("roof" in rows[n].get("as_137", {}).get("labels", []) for n in rows)
    read = [n for n in results if n in rows]
    doc["tiles_median"] = _median([results[n]["tiles"] for n in read])
    doc["tiles_max"] = max((results[n]["tiles"] for n in read), default=None)
    dl = [results[n]["download_seconds"] for n in read if results[n].get("download_seconds")]
    doc["download_seconds_median"] = _median(dl)
    doc["download_seconds_max"] = max(dl, default=None)
    doc["download_seconds_known"] = len(dl)
    doc["decode_seconds_median"] = _median([results[n]["decode_seconds"] for n in read])
    doc["lookups"] = dict(Counter(str(results[n].get("lookup")) for n in read))
    doc["by_unit_year"] = dict(sorted(Counter(str(results[n].get("year")) for n in read).items()))
    return doc


def markdown(doc: Mapping[str, Any]) -> str:
    text = l2.markdown(doc).replace(
        "Houses with no federal lidar at the pin", "Houses with no federal or NOAA lidar"
    )
    return text + (
        f"\nTiles a house: {doc['tiles_median']} at the median (most {doc['tiles_max']}); "
        f"first download {doc['download_seconds_median']} s at the median (most "
        f"{doc['download_seconds_max']}; known for {doc['download_seconds_known']}); decode "
        f"and cut {doc['decode_seconds_median']} s at the median. Tile lists from: "
        f"{doc['lookups']}. Work units by first flight year: {doc['by_unit_year']}. A roof "
        f"drafted under section 137's rules: {doc['drafted_as_137']}.\n"
    )


def run_score(args: argparse.Namespace) -> int:
    out: Path = args.out
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    results = {p.parent.name: lc._read(p) for p in sorted((out / "houses").glob("*/result.json"))}
    rows: dict[str, dict[str, Any]] = {}
    for name in results:
        sub = out / "houses" / name
        if not (sub / "points.npz").is_file():
            continue
        rows[name] = score_house(sub)
        drafted = "roof" in rows[name]["labels"]
        rec.case(name, "passed" if drafted else "failed", detail={"rows": rows[name]["labels"]})
        print(name, rows[name]["labels"], rows[name].get("shell_code"), flush=True)
    readings = None if args.readings is None else json.loads(args.readings.read_text())
    doc = summarize(results, rows, readings)
    lc._write(out / "third_source.json", {"summary": doc, "houses": rows, "results": results})
    text = markdown(doc)
    (out / "third_source.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"houses": doc["houses"], "read": doc["read"]})
    return 0


# ------------------------------------------------------------------ positions


async def run_positions(args: argparse.Namespace) -> int:
    out: Path = args.out
    (out / "houses").mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    log = out / "downloads.jsonl"
    transport = CachingTransport(args.tiles, log, int(args.budget_mb * 1_000_000))
    client = PoliteClient(host_interval_s=args.interval_s, transport=transport)
    rows: list[dict[str, Any]] = []
    try:
        for folder in args.coverage:
            for old in sorted((folder / "houses").iterdir()):
                if len([r for r in rows if r.get("outcome") == "read"]) >= args.n:
                    break
                if args.only and old.name not in args.only:
                    continue
                if not (old / "points.npz").is_file() or not (old / "points.json").is_file():
                    continue
                house, meta = lc._read(old / "house.json"), lc._read(old / "points.json")
                project = str(meta.get("project") or "")
                pin = (float(house["pin"][0]), float(house["pin"][1]))
                row: dict[str, Any] = {"house": old.name, "federal": project}
                try:
                    units = await usgs_tiles.work_units(client, pin[0], pin[1])
                    same = [u for u in units if u.name == project]
                    if not same:
                        continue
                    box = tuple(meta["box_lonlat"])
                    got = await usgs_tiles.read_points(
                        client,
                        pin[0],
                        pin[1],
                        (box[0], box[1], box[2], box[3]),
                        max_bytes=READ_CAP_BYTES,
                        units=same,
                    )
                except SourceError as exc:
                    rows.append({**row, "outcome": "source_failed", "detail": exc.detail[:160]})
                    continue
                if got is None:
                    rows.append({**row, "outcome": "no_points"})
                    continue
                sub = out / "houses" / old.name
                sub.mkdir(parents=True, exist_ok=True)
                measure_points.save_points(sub, got.read)
                lc._write(sub / "points.json", {"project": got.read.project, "box_lonlat": box})
                ours, theirs = measure_points.load_points(old), got.read.points
                mbox = lc.mercator_box(box)
                east, north, at, zero = l2.displacement(
                    l2.height_picture(ours, pin, mbox), l2.height_picture(theirs, pin, mbox)
                )
                row.update(
                    outcome="read",
                    tiles=len(got.tiles),
                    bytes=got.read.bytes,
                    horizontal=got.crs,
                    east_m=east,
                    north_m=north,
                    correlation=at,
                    correlation_no_shift=zero,
                    points_federal=int(ours.x.size),
                    points_tiles=int(theirs.x.size),
                )
                rows.append(row)
                rec.case(old.name, "passed", detail={"east_m": east, "north_m": north})
                print(old.name, project, east, north, at, flush=True)
    finally:
        await client.aclose()
    doc = l2.summarize_positions([{**r, "noaa": r.get("federal")} for r in rows])
    lc._write(out / "positions.json", {"summary": doc, "houses": rows})
    print(json.dumps(doc, indent=1))
    rec.finish({"houses": len(rows)})
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="evals.lidar_third_source", description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    collect = sub.add_parser("collect")
    collect.add_argument("--out", type=Path, required=True)
    collect.add_argument("--second", type=Path, required=True, help="a second-source run")
    collect.add_argument("--tiles", type=Path, required=True, help="the tile cache")
    collect.add_argument("--prefetch-log", type=Path, nargs="*", default=[], dest="prefetch_log")
    collect.add_argument("--budget-mb", type=float, default=2000.0, dest="budget_mb")
    collect.add_argument("--only", nargs="*", default=[])
    collect.add_argument("--interval-s", type=float, default=1.0, dest="interval_s")
    score = sub.add_parser("score")
    score.add_argument("--out", type=Path, required=True)
    score.add_argument("--readings", type=Path)
    positions = sub.add_parser("positions")
    positions.add_argument("--out", type=Path, required=True)
    positions.add_argument("--coverage", type=Path, nargs="+", required=True)
    positions.add_argument("--tiles", type=Path, required=True)
    positions.add_argument("--budget-mb", type=float, default=600.0, dest="budget_mb")
    positions.add_argument("--n", type=int, default=3)
    positions.add_argument("--only", nargs="*", default=[])
    positions.add_argument("--interval-s", type=float, default=1.0, dest="interval_s")
    args = parser.parse_args(argv)
    if getattr(args, "n", 1) < 1:
        parser.error("--n must be positive")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "collect":
        return asyncio.run(run_collect(args))
    if args.stage == "positions":
        return asyncio.run(run_positions(args))
    return run_score(args)


if __name__ == "__main__":
    sys.exit(main())
