"""``python -m evals.lidar_third_source``: what the USGS work-unit tiles give at houses neither
the federal index nor NOAA has lidar for (EVAL_REPORT 155; ``GEO_LIDAR_FALLBACK=noaa+usgs``).

Four stages over one directory, every one free (public sources, no key, no model):

``collect``
    The houses of a second-source run (:mod:`evals.lidar_second_source`) that NOAA had no
    lidar for, in the order of their ids. At each, the product's 80 m area read through
    :func:`basis.geo.usgs_tiles.read_points` and cached as the other harnesses cache their
    houses. Tiles are downloaded once into ``--tiles`` (a disk cache in front of the client:
    :class:`CachingTransport`), each download's bytes and seconds logged, and no new download
    is started past ``--budget-mb`` in all. Without ``--tiles`` no tile is written to disk:
    each is held in memory for its read and dropped (:class:`WatchingTransport` logs it).
    ``--connections`` reads each tile over that many connections (EVAL_REPORT 163) and
    ``--deadline-s`` stops a house's read there, as the gather does. A refused connection is
    the client's to wait out (EVAL_REPORT 165); the run stops itself (``stopped.json``) when
    the plain first request of a tile is refused twice in a row, when refusals in the run
    (every house in ``--out``) reach ``--max-refusals``, or when the tile server answers 401,
    403 or 451 (it may be blocking the address): no request is sent to it after that.
    ``--pause-s`` waits between houses.

``speed``
    One tile at a time, whole, in memory, over 1, 2, 4 and 8 connections (``--connections``)
    through the product's own client (EVAL_REPORT 163): seconds, KB/s, every status the
    server answered, the connections it served, and whether the bytes are the single
    stream's (SHA-256). Stops at the first sign the server is limiting the downloads, and
    before a download when the disk has under ``--min-free-gb`` free.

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
import hashlib
import json
import shutil
import statistics
import sys
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import httpx

from basis.geo import structures, usgs_tiles
from basis.geo.http import CONNECT_INTERVAL_S, THROTTLE_STATUSES, PoliteClient, SourceError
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
#: The most connections the harness opens to a public server for one tile.
MAX_SPEED_CONNECTIONS: Final = 8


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


class RunStopped(RuntimeError):
    """The run's stop rule (EVAL_REPORT 165): nothing more is asked of the tile server. Not an
    ``httpx`` error, so the client does not retry it: it ends the read and the run."""


#: Answers that may mean the address is being blocked rather than slowed: stop at once.
BLOCKED_STATUSES: Final = frozenset({401, 403, 451})


class _NotedStream(httpx.AsyncByteStream):
    """An answer's body passed through untouched, its end noted (seconds, bytes) in ``row``."""

    def __init__(self, inner: Any, row: dict[str, Any], started: float) -> None:
        self.inner, self.row, self.started = inner, row, started
        self.row["bytes"] = 0

    def _end(self, how: str) -> None:
        if "ended_s" not in self.row:
            self.row["ended_s"] = round(time.monotonic() - self.started, 2)
            self.row["ended"] = how

    async def __aiter__(self) -> Any:
        try:
            async for chunk in self.inner:
                self.row["bytes"] += len(chunk)
                yield chunk
        except BaseException:
            self._end("broken")
            raise
        self._end("whole")

    async def aclose(self) -> None:
        self._end("closed")
        await self.inner.aclose()


class WatchingTransport(httpx.AsyncBaseTransport):
    """The network untouched, and every answer noted: seconds since the transport was made,
    status, the range asked and the range answered, ``Retry-After``, and when and how its
    body ended (read whole, closed at a cut, broken) with its bytes. Nothing is kept of a body
    and nothing is written to disk. ``budget_hit`` and ``fetched`` are
    :class:`CachingTransport`'s, never reached: a run without a tile cache has no download
    budget.

    With ``guard_host``, the run's stop rule for that host (EVAL_REPORT 165): once its plain
    first request (no ``Range``) has been refused (429, 503) twice in a row, refusals reach
    ``max_refusals`` (``prior`` counted from earlier houses), or it answers 401, 403 or 451,
    ``stop`` says why and every later request to it raises :class:`RunStopped` unsent."""

    budget_hit = False

    def __init__(
        self,
        inner: Any = None,
        *,
        guard_host: str | None = None,
        max_refusals: int | None = None,
        prior: int = 0,
    ) -> None:
        self.inner = inner if inner is not None else httpx.AsyncHTTPTransport()
        self.started = time.monotonic()
        self.seen: list[dict[str, Any]] = []
        self.fetched = 0
        self.guard_host = guard_host
        self.max_refusals = max_refusals
        self.refusals = prior
        self.plain_refused = 0  # plain first requests refused in a row
        self.stop: str | None = None

    def _judge(self, row: Mapping[str, Any]) -> None:
        status = int(row["status"])
        if status in BLOCKED_STATUSES:
            self.stop = f"HTTP {status} from the tile server: it may be blocking the address"
        elif status in THROTTLE_STATUSES:
            self.refusals += 1
            if row["range"] is None:
                self.plain_refused += 1
                if self.plain_refused >= 2:
                    self.stop = "the plain first request of a tile was refused twice in a row"
            if self.max_refusals is not None and self.refusals >= self.max_refusals:
                limit = self.max_refusals
                self.stop = f"{self.refusals} refusals in the run (the limit is {limit})"
        elif row["range"] is None:
            self.plain_refused = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        guarded = self.guard_host is not None and request.url.host == self.guard_host
        if guarded and self.stop is not None:
            raise RunStopped(self.stop)
        response = await self.inner.handle_async_request(request)
        row: dict[str, Any] = {
            "at_s": round(time.monotonic() - self.started, 2),
            "host": request.url.host,
            "file": request.url.path.rsplit("/", 1)[-1],
            "status": response.status_code,
            "range": request.headers.get("range"),
            "content_range": response.headers.get("content-range"),
            "retry_after": response.headers.get("retry-after"),
        }
        self.seen.append(row)
        if guarded:
            self._judge(row)
        response.stream = _NotedStream(response.stream, row, self.started)
        return response

    def throttled(self) -> list[dict[str, Any]]:
        return [row for row in self.seen if row["status"] in THROTTLE_STATUSES]

    async def aclose(self) -> None:
        await self.inner.aclose()


def free_gb(path: Path) -> float:
    return shutil.disk_usage(path).free / 1e9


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


#: The USGS download server the tiles come from (EVAL_REPORT 155): the host the run's stop
#: rule watches.
TILE_HOST: Final = "rockyweb.usgs.gov"


async def pause_between(seconds: float) -> None:
    """The wait between two houses of ``collect`` (``--pause-s``)."""
    await asyncio.sleep(seconds)


def refusals_so_far(houses: Path) -> int:
    """The refusals the tile server gave in the houses of this run already read (their
    ``requests.json``): the run's stop rule counts across processes."""
    total = 0
    for noted in houses.glob("*/requests.json"):
        for row in lc._read(noted):
            if row.get("host") == TILE_HOST and row.get("status") in THROTTLE_STATUSES:
                total += 1
    return total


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
    transport: CachingTransport | WatchingTransport,
    sub: Path,
    house: Mapping[str, Any],
    res: dict[str, Any],
    logs: Sequence[Path],
    *,
    connections: int = 1,
    deadline_s: float | None = None,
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
    area = (box[0], box[1], box[2], box[3])
    try:
        if connections == 1 and deadline_s is None:  # the read sections 155 made
            got = await usgs_tiles.read_points(
                client, pin[0], pin[1], area, max_bytes=READ_CAP_BYTES, units=units
            )
        else:
            got = await usgs_tiles.read_points_within(
                deadline_s if deadline_s is not None else 86_400.0,
                client,
                pin[0],
                pin[1],
                area,
                max_bytes=READ_CAP_BYTES,
                units=units,
                connections=connections,
            )
    except SourceError as exc:
        res.update(
            outcome="budget" if transport.budget_hit else "source_failed",
            code=exc.code,
            detail=str(exc.detail)[:200],
            lidar_seconds=round(time.monotonic() - started, 2),
            max_rss_mb=max_rss_mb(),
        )
        return
    except RunStopped as exc:
        res.update(
            outcome="stopped",
            detail=str(exc)[:200],
            lidar_seconds=round(time.monotonic() - started, 2),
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
        connections=got.connections,
        throttled=got.throttled,
        refusals=got.refusals,
        deadline_s=deadline_s,
    )
    if res["download_seconds"] is None and isinstance(transport, WatchingTransport):
        res["download_seconds"] = round(got.seconds_download, 1)  # no cache: this read's own


async def run_collect(args: argparse.Namespace) -> int:
    out: Path = args.out
    houses = out / "houses"
    houses.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    log = out / "downloads.jsonl"
    logs = [log, *args.prefetch_log]
    stop_file = out / "stopped.json"
    if stop_file.is_file():
        print(f"not started: the run stopped before ({lc._read(stop_file)['why']})", flush=True)
        rec.finish({"houses": 0, "stopped": lc._read(stop_file)["why"]})
        return 0
    transport: CachingTransport | WatchingTransport = (
        WatchingTransport(
            guard_host=TILE_HOST, max_refusals=args.max_refusals, prior=refusals_so_far(houses)
        )
        if args.tiles is None
        else CachingTransport(args.tiles, log, int(args.budget_mb * 1_000_000))
    )
    client = PoliteClient(host_interval_s=args.interval_s, transport=transport)
    started_houses = 0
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
            if free_gb(out) < args.min_free_gb:
                print(f"stopped before {old.name}: under {args.min_free_gb} GB free", flush=True)
                break
            if started_houses and args.pause_s > 0:
                await pause_between(args.pause_s)
            started_houses += 1
            await read_house(
                client,
                transport,
                done.parent,
                house,
                res,
                logs,
                connections=args.connections,
                deadline_s=args.deadline_s,
            )
            lc._write(done, res)
            print(old.name, res["outcome"], res.get("project"), res.get("bytes"), flush=True)
            if isinstance(transport, WatchingTransport):
                lc._write(done.with_name("requests.json"), transport.seen)
                if transport.stop is not None:
                    lc._write(stop_file, {"after": old.name, "why": transport.stop})
                    print(f"stopped after {old.name}: {transport.stop}", flush=True)
                    break
                transport.seen = []
    finally:
        await client.aclose()
    rec.finish({"houses": len(list(houses.glob("*/result.json"))), "fetched": transport.fetched})
    return 0


# ------------------------------------------------------------------ speed

KB: Final = 1024  # the unit of sections 155 and 163's KB/s


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def download_once(
    url: str,
    connections: int,
    *,
    interval_s: float,
    connect_interval_s: float,
    transport: Any = None,
    sleep: Any = asyncio.sleep,
) -> dict[str, Any]:
    """One whole download of ``url`` through the product's client over ``connections``
    connections, held in memory for its SHA-256 and dropped: what it took and what the server
    answered. A download that fails is a row with ``error``, not an exception."""
    watching = WatchingTransport(transport)
    client = PoliteClient(host_interval_s=interval_s, transport=watching, sleep=sleep)
    row: dict[str, Any] = {"file": url.rsplit("/", 1)[-1], "asked": connections}
    started = time.monotonic()
    try:
        got = await client.get(
            url,
            max_bytes=READ_CAP_BYTES,
            progress=lambda _n: None,
            connections=connections,
            connect_interval_s=connect_interval_s,
        )
    except SourceError as exc:
        row.update(error=exc.code, detail=str(exc.detail)[:200], status=exc.status)
    else:
        seconds = time.monotonic() - started
        row.update(
            bytes=len(got.content),
            seconds=round(seconds, 2),
            kb_s=round(len(got.content) / KB / seconds, 1) if seconds > 0 else None,
            served=got.connections,
            opened=got.opened,
            refusals=got.refusals,
            attempts=got.attempts,
            throttled=got.throttled,
            note=got.note,
            sha256=await asyncio.to_thread(_sha256, got.content),
        )
    finally:
        await client.aclose()
    row["answers"] = watching.seen
    row["statuses"] = dict(sorted(Counter(str(a["status"]) for a in watching.seen).items()))
    row["limited"] = bool(watching.throttled()) or row.get("throttled") is not None
    return row


def speed_markdown(rows: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "| Tile | MB | Connections asked | Served | Seconds | KB/s | Statuses | "
        "Same bytes as one stream |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        if "error" in r:
            lines.append(
                f"| {r['file']} | | {r['asked']} | | failed: {r['error']} | | {r['statuses']} | |"
            )
            continue
        same = {True: "yes", False: "NO", None: "not compared"}[r.get("same_as_single")]
        lines.append(
            f"| {r['file']} | {r['bytes'] / 1e6:.1f} | {r['asked']} | {r['served']} | "
            f"{r['seconds']:.0f} | {r['kb_s']:.0f} | {r['statuses']} | {same} |"
        )
    return "\n".join(lines) + "\n"


async def run_speed(args: argparse.Namespace) -> int:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rows: list[dict[str, Any]] = []
    stopped: str | None = None
    for url in args.url:
        single: str | None = args.sha256.get(url.rsplit("/", 1)[-1])
        for n in args.connections:
            if free_gb(out) < args.min_free_gb:
                stopped = f"under {args.min_free_gb} GB free on the disk"
                break
            if rows:
                await asyncio.sleep(args.pause_s)
            row = await download_once(
                url, n, interval_s=args.interval_s, connect_interval_s=args.connect_interval_s
            )
            if n == 1 and "sha256" in row and single is None:
                single = row["sha256"]
            row["same_as_single"] = (
                None if single is None or "sha256" not in row else row["sha256"] == single
            )
            rows.append(row)
            lc._write(out / "speed.json", {"rows": rows, "stopped": stopped})
            ok = "error" not in row and row["same_as_single"] is not False
            rec.case(f"{row['file']}@{n}", "passed" if ok else "failed", detail=row["statuses"])
            print(
                row["file"],
                n,
                row.get("served"),
                row.get("seconds"),
                row.get("kb_s"),
                row["statuses"],
                row.get("note"),
                flush=True,
            )
            if row["limited"]:
                stopped = f"the server limited the download of {row['file']} at {n} connections"
                break
        if stopped is not None:
            break
    lc._write(out / "speed.json", {"rows": rows, "stopped": stopped})
    text = speed_markdown(rows) + (f"\nStopped: {stopped}.\n" if stopped else "")
    (out / "speed.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"downloads": len(rows), "stopped": stopped})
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
    collect.add_argument("--tiles", type=Path, help="the tile cache; none: nothing on disk")
    collect.add_argument("--prefetch-log", type=Path, nargs="*", default=[], dest="prefetch_log")
    collect.add_argument("--budget-mb", type=float, default=2000.0, dest="budget_mb")
    collect.add_argument("--only", nargs="*", default=[])
    collect.add_argument("--interval-s", type=float, default=1.0, dest="interval_s")
    collect.add_argument("--connections", type=int, default=1)
    collect.add_argument("--deadline-s", type=float, dest="deadline_s")
    collect.add_argument("--min-free-gb", type=float, default=1.0, dest="min_free_gb")
    collect.add_argument("--max-refusals", type=int, default=10, dest="max_refusals")
    collect.add_argument("--pause-s", type=float, default=0.0, dest="pause_s")
    speed = sub.add_parser("speed")
    speed.add_argument("--out", type=Path, required=True)
    speed.add_argument("--url", nargs="+", required=True, help="tiles, read one at a time")
    speed.add_argument("--connections", type=int, nargs="+", default=[1, 2, 4, 8])
    speed.add_argument(
        "--sha256",
        nargs="*",
        default=[],
        metavar="FILE=HEX",
        help="a tile's SHA-256 from an earlier single-stream download, to compare with",
    )
    speed.add_argument("--pause-s", type=float, default=30.0, dest="pause_s")
    speed.add_argument("--interval-s", type=float, default=1.0, dest="interval_s")
    speed.add_argument(
        "--connect-interval-s", type=float, default=CONNECT_INTERVAL_S, dest="connect_interval_s"
    )
    speed.add_argument("--min-free-gb", type=float, default=1.0, dest="min_free_gb")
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
    if args.stage == "speed":
        if any(n < 1 or n > MAX_SPEED_CONNECTIONS for n in args.connections):
            parser.error(f"--connections must be 1 to {MAX_SPEED_CONNECTIONS}")
        if any("=" not in pair for pair in args.sha256):
            parser.error("--sha256 takes FILE=HEX")
        args.sha256 = dict(pair.split("=", 1) for pair in args.sha256)
    if args.stage == "collect" and not 1 <= args.connections <= MAX_SPEED_CONNECTIONS:
        parser.error(f"--connections must be 1 to {MAX_SPEED_CONNECTIONS}")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "collect":
        return asyncio.run(run_collect(args))
    if args.stage == "positions":
        return asyncio.run(run_positions(args))
    if args.stage == "speed":
        return asyncio.run(run_speed(args))
    return run_score(args)


if __name__ == "__main__":
    sys.exit(main())
