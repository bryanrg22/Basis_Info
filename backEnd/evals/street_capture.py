"""``python -m evals.street_capture``: the street-level panoramas of each house, with everything
the page downloads to show them, for the street measuring harness (EVAL_REPORT 145).

Per house, one page load of the documented panorama address at the house's point
(:func:`basis.capture.street.pano_lookup_address`), exactly as the product's capture opens it
(:mod:`basis.capture.street`), in a headed Chromium window, signed out (section 99.1: the
service refuses a headless browser). Then two camera moves, which are not page loads (the page's
address changes in place, :data:`basis.capture.playwright_browser._MOVE_JS`):

1. the nearest panorama turned to the house, and a screenshot;
2. a second panorama of the same drive, 6 to 25 m along the street from the first, turned to the
   house (the second view of :mod:`evals.street_measure`'s two-panorama setups), and a screenshot.

Everything the page receives for the street level is kept: the panorama metadata (the
``/maps/photometa/`` answers: position, elevation, heading, tilt and roll, the date, the older
dates, the panoramas along the street and the depth map; :mod:`evals.street_pano` reads them)
and the imagery tiles of both panoramas, at every zoom the viewer asked for. Nothing is
requested that the viewer would not request by itself, and no key is used.

Gentleness, the product's own limits (:class:`basis.capture.governor.GovernorConfig`: 6 page
loads an hour, 30 a day, 8 to 20 s between navigations), counted across every page-load ledger
this machine keeps (``--also`` names the others): each load is written to ``<out>/loads.jsonl``
before it happens; before a house the run waits until the hour has room; the first block signal
(the unusual-traffic page, a reCAPTCHA, an HTTP 429) stops the whole run, with the page kept.

Writes ``<out>/<house>/`` with ``result.json``, ``meta/<pano>.json`` (the raw metadata
answers), ``tiles/<pano>/<zoom>_<x>_<y>.jpg`` and the screenshots. Private: the output lives
under ``$BASIS_EVAL_DATA_DIR``, never in the repository.

Usage (from ``backEnd/``)::

    uv run python -m evals.street_capture --houses houses.json --out "$DIR" \\
        --also "$BASIS_EVAL_DATA_DIR/measure_truth/captures/loads.jsonl"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from basis.capture import street
from basis.capture.governor import DAY, HOUR

if TYPE_CHECKING:
    from playwright.async_api import ViewportSize

LOADS_PER_HOUR: Final = 6
LOADS_PER_DAY: Final = 30
SPACING_S: Final = (8.0, 20.0)
SETTLE_S: Final = 14.0
VIEWPORT: Final[ViewportSize] = {"width": 1440, "height": 1240}
# The second panorama: far enough along the street for the two rays to the house to cross at a
# useful angle, near enough to see the same wall (EVAL_REPORT 145.4).
SECOND_MIN_M: Final = 6.0
SECOND_MAX_M: Final = 25.0
TILE: Final = re.compile(
    r"panoid=(?P<pano>[A-Za-z0-9_-]+)&x=(?P<x>\d+)&y=(?P<y>\d+)&zoom=(?P<z>\d+)"
)
META_PANO: Final = re.compile(r"!1e2!2s(?P<pano>[A-Za-z0-9_-]{10,})!")
BLOCK_TEXT: Final = ("unusual traffic", "not a robot", "recaptcha")


class Blocked(RuntimeError):
    """A block signal: the run stops."""


@dataclass(frozen=True, slots=True)
class House:
    id: str
    lat: float
    lon: float
    note: str = ""
    # The panorama to open (the service's own, chosen by :mod:`evals.street_metadata`); without
    # it the documented lookup address opens the nearest of any kind, a visitor's included.
    pano: str | None = None
    pano_lat: float | None = None
    pano_lon: float | None = None


def load_houses(path: Path) -> list[House]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    return [
        House(
            r["id"],
            float(r["lat"]),
            float(r["lon"]),
            r.get("note", ""),
            r.get("pano"),
            r.get("pano_lat"),
            r.get("pano_lon"),
        )
        for r in rows
    ]


def first_address(house: House) -> str:
    """The page to load: the chosen panorama turned to the house, or the lookup address."""
    if house.pano and house.pano_lat is not None and house.pano_lon is not None:
        heading = street.heading_deg(house.pano_lat, house.pano_lon, house.lat, house.lon)
        return street.pano_address(house.pano, house.pano_lat, house.pano_lon, heading)
    return street.pano_lookup_address(house.lat, house.lon)


def ledger_times(paths: Sequence[Path]) -> list[datetime]:
    out: list[datetime] = []
    for path in paths:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(datetime.fromisoformat(json.loads(line)["at"]))
    return out


def wait_for_room(
    times: Sequence[datetime],
    now: datetime,
    per_hour: int = LOADS_PER_HOUR,
    per_day: int = LOADS_PER_DAY,
) -> timedelta | None:
    """How long until one more load fits the hour and the day; None when the day is full for
    longer than an hour (the run stops rather than sleep for most of a day)."""
    hour = sorted(t for t in times if t > now - HOUR)
    day = sorted(t for t in times if t > now - DAY)
    wait = timedelta(0)
    if len(day) >= per_day:
        free = day[len(day) - per_day] + DAY - now
        if free > HOUR:
            return None
        wait = max(wait, free)
    if len(hour) >= per_hour:
        wait = max(wait, hour[len(hour) - per_hour] + HOUR - now)
    return wait + timedelta(seconds=20) if wait > timedelta(0) else wait


def second_pano(
    first: dict[str, Any], others: Sequence[dict[str, Any]], house: House
) -> dict[str, Any] | None:
    """The panorama of the same street, ``SECOND_MIN_M`` to ``SECOND_MAX_M`` from the first,
    whose ray to the house crosses the first's at the widest angle."""
    best: tuple[float, dict[str, Any]] | None = None
    h1 = street.heading_deg(first["lat"], first["lon"], house.lat, house.lon)
    for o in others:
        if o["id"] == first["id"]:
            continue
        gap = street.distance_m(first["lat"], first["lon"], o["lat"], o["lon"])
        if not SECOND_MIN_M <= gap <= SECOND_MAX_M:
            continue
        h2 = street.heading_deg(o["lat"], o["lon"], house.lat, house.lon)
        angle = abs((h2 - h1 + 180) % 360 - 180)
        if best is None or angle > best[0]:
            best = (angle, o)
    return None if best is None else best[1]


def neighbours(raw: bytes) -> list[dict[str, Any]]:
    """The panoramas the metadata lists along the street (id and position)."""
    text = raw.decode("utf-8", "replace")
    data = json.loads(text[text.index("\n") + 1 :] if text.startswith(")]}'") else text)
    out = []
    for n in data[1][0][5][0][3][0] or []:
        try:
            out.append({"id": n[0][1], "lat": n[2][0][2], "lon": n[2][0][3]})
        except (IndexError, TypeError):
            continue
    return out


async def capture(house: House, out: Path, ledger: Path, others: Sequence[Path]) -> dict[str, Any]:
    from playwright.async_api import async_playwright

    from basis.capture.playwright_browser import _MOVE_JS, MAC_ARGS

    folder = out / house.id
    (folder / "meta").mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {"house": house.id, "lat": house.lat, "lon": house.lon, "at": None}
    statuses: list[dict[str, Any]] = []
    metas: dict[str, bytes] = {}
    pending: list[asyncio.Task[None]] = []

    async def keep(response: Any) -> None:
        url = response.url
        tile = TILE.search(url)
        is_meta = "/maps/photometa/" in url
        if not (tile or is_meta):
            return
        statuses.append({"url": url[:160], "status": response.status})
        if response.status != 200:
            return
        try:
            body = await response.body()
        except Exception:  # noqa: BLE001 - a body the page dropped is simply not kept
            return
        if tile:
            path = folder / "tiles" / tile["pano"] / f"{tile['z']}_{tile['x']}_{tile['y']}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        else:
            found = META_PANO.search(url)
            key = found["pano"] if found else f"search{len(metas)}"
            metas[key] = body
            (folder / "meta" / f"{key}.json").write_bytes(body)

    started = time.monotonic()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=False, args=list(MAC_ARGS))
        context = await browser.new_context(
            viewport=VIEWPORT, device_scale_factor=1, locale="en-US"
        )
        page = await context.new_page()
        page.on("response", lambda r: pending.append(asyncio.ensure_future(keep(r))))
        try:
            url = first_address(house)
            with ledger.open("a") as f:
                row = {"at": datetime.now(UTC).isoformat(), "house": house.id, "url": url}
                f.write(json.dumps(row) + "\n")
            result["at"] = datetime.now(UTC).isoformat()
            await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            await asyncio.sleep(SETTLE_S)
            await _check(page, statuses, folder)
            pano = street.parse_pano(page.url)
            result["landed"] = page.url
            if pano is None:
                result["outcome"] = "no_panorama"
                return result
            result["pano"] = {"id": pano.pano_id, "lat": pano.lat, "lon": pano.lon}
            result["contributed"] = street.contributed(pano.pano_id)
            shots = []
            targets: list[dict[str, Any]] = [{"id": pano.pano_id, "lat": pano.lat, "lon": pano.lon}]
            raw = metas.get(pano.pano_id)
            if raw is not None:
                try:
                    second = second_pano(targets[0], neighbours(raw), house)
                except (ValueError, IndexError, TypeError):
                    second = None
                if second is not None:
                    targets.append(second)
            for i, t in enumerate(targets):
                await asyncio.sleep(random.uniform(*SPACING_S))
                heading = street.heading_deg(t["lat"], t["lon"], house.lat, house.lon)
                aim = street.pano_address(t["id"], t["lat"], t["lon"], heading)
                await page.evaluate(_MOVE_JS, aim)
                await asyncio.sleep(SETTLE_S)
                await _check(page, statuses, folder)
                name = f"view{i}.png"
                (folder / name).write_bytes(await page.screenshot())
                shots.append({"pano": t["id"], "heading": heading, "file": name, "url": page.url})
            result["views"] = shots
            result["outcome"] = "captured"
        finally:
            await asyncio.sleep(1.0)
            await asyncio.gather(*pending, return_exceptions=True)
            result["seconds"] = round(time.monotonic() - started, 1)
            result["responses"] = statuses
            result["metas"] = sorted(metas)
            (folder / "result.json").write_text(json.dumps(result, indent=1) + "\n")
            await context.close()
            await browser.close()
    return result


async def _check(page: Any, statuses: Sequence[dict[str, Any]], folder: Path) -> None:
    url = page.url
    text = (await page.content()).lower()
    if (
        "/sorry/" in url
        or any(t in text for t in BLOCK_TEXT)
        or any(s["status"] == 429 for s in statuses)
    ):
        (folder / "blocked.png").write_bytes(await page.screenshot())
        raise Blocked(f"block signal at {url[:120]}")


async def run(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    ledger = out / "loads.jsonl"
    others = [Path(p) for p in args.also]
    houses = load_houses(Path(args.houses))
    if args.only:
        keep = set(args.only.split(","))
        houses = [h for h in houses if h.id in keep]
    for house in houses:
        if (out / house.id / "result.json").is_file():
            continue
        while True:
            wait = wait_for_room(ledger_times([ledger, *others]), datetime.now(UTC))
            if wait is None:
                print("the day's page loads are spent; stopping", flush=True)
                return 0
            if wait <= timedelta(0):
                break
            print(f"waiting {wait.total_seconds():.0f} s for the hour's room", flush=True)
            await asyncio.sleep(wait.total_seconds())
        await asyncio.sleep(random.uniform(*SPACING_S))
        try:
            r = await capture(house, out, ledger, others)
        except Blocked as exc:
            print(f"{house.id}: BLOCKED, stopping: {exc}", flush=True)
            return 2
        print(
            f"{house.id}: {r.get('outcome')} {r.get('pano', {}).get('id')} "
            f"views {len(r.get('views', []))} {r.get('seconds')} s",
            flush=True,
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--houses", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--also", action="append", default=[])
    parser.add_argument("--only", default="")
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
