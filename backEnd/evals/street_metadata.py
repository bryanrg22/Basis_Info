"""``python -m evals.street_metadata``: is there a street-level panorama of each house, how old,
how far from it, and looking at which side (EVAL_REPORT 145.1).

The lookup is the one the Property page's viewer makes (``web/live/street-view.js``
``nearest``): the Maps JavaScript API's ``StreetViewService.getPanorama`` with ``sources``
``GOOGLE`` (the service's own collections, no visitor photo spheres) and ``NEAREST``, at radius
50 m and then 100 m. The API's documentation says this lookup is not billed (research notes
``work/street_measure/research_access.md`` section 2); no panorama is shown, no map is made.
Beside it, the same point with ``sources`` ``DEFAULT``, to count how often the nearest panorama
of any kind is a visitor's.

The script runs in a browser on the page origin the existing browser key is restricted to
(``http://127.0.0.1:3790/``): the page is served by the browser itself (Playwright's
``route``), not by the stack, so nothing on the stack changes. The key is read from the
git-ignored ``backEnd/.env`` named by ``--env`` and is never printed or written: the answers
are stored without it.

Per house it writes one line of ``<out>/metadata.jsonl``: for each lookup the panorama id,
where it stands, its month (``imageDate``), the links (neighbours and their headings), the
tiles' centre heading and the copyright line; and the house's id and point. One lookup a
second.

Usage (from ``backEnd/``)::

    uv run python -m evals.street_metadata --houses houses.json --out "$DIR" \\
        --env ../../../backEnd/.env
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

ORIGIN: Final = "http://127.0.0.1:3790"
PAGE: Final = f"{ORIGIN}/__street_metadata.html"
KEY_LINE: Final = re.compile(
    r"^STREET_VIEW_BROWSER_KEY=(?P<key>[A-Za-z0-9_-]{20,200})[ \t\r]*$", re.M
)
RADII_M: Final = (50, 100)
SPACING_S: Final = 1.0

_HTML: Final = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<script>
window.__ready = new Promise(r => { window.__basisReady = r; });
window.gm_authFailure = () => { window.__authFailed = true; };
async function lookup(lat, lng, radius, source) {
  const {StreetViewService, StreetViewSource, StreetViewPreference} =
    await google.maps.importLibrary('streetView');
  const svc = new StreetViewService();
  const req = {location: {lat, lng}, radius,
               sources: [source === 'google' ? StreetViewSource.GOOGLE : StreetViewSource.DEFAULT],
               preference: StreetViewPreference.NEAREST};
  try {
    const res = await svc.getPanorama(req);
    const d = res.data;
    return {status: 'OK', pano: d.location.pano,
            lat: d.location.latLng.lat(), lng: d.location.latLng.lng(),
            description: d.location.description || null,
            imageDate: d.imageDate || null, copyright: d.copyright || null,
            centerHeading: d.tiles ? d.tiles.centerHeading : null,
            worldSize: d.tiles && d.tiles.worldSize
              ? [d.tiles.worldSize.width, d.tiles.worldSize.height] : null,
            links: (d.links || []).map(l => ({pano: l.pano, heading: l.heading})),
            time: (d.time || []).map(t => ({pano: t.pano, date: t.Wh || t.date || null}))};
  } catch (e) {
    return {status: String((e && e.code) || (e && e.message) || e)};
  }
}
window.lookup = lookup;
</script>
<script async src="https://maps.googleapis.com/maps/api/js?key=__KEY__&v=weekly&loading=async&callback=__basisReady"></script>
</body></html>"""


def read_key(env: Path) -> str:
    found = KEY_LINE.search(env.read_text(encoding="utf-8"))
    if found is None:
        raise SystemExit(f"no STREET_VIEW_BROWSER_KEY line in {env}")
    return found["key"]


def strip(value: Any, key: str) -> Any:
    """``value`` with the key removed from every string in it."""
    if isinstance(value, str):
        return value.replace(key, "<key>")
    if isinstance(value, list):
        return [strip(v, key) for v in value]
    if isinstance(value, dict):
        return {k: strip(v, key) for k, v in value.items()}
    return value


async def run(args: argparse.Namespace) -> int:
    from playwright.async_api import async_playwright

    key = read_key(Path(args.env))
    houses = json.loads(Path(args.houses).read_text(encoding="utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    target = out / "metadata.jsonl"
    done = set()
    if target.is_file():
        done = {json.loads(line)["id"] for line in target.read_text().splitlines() if line.strip()}
    html = _HTML.replace("__KEY__", key)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()

        async def serve(route: Any) -> None:
            await route.fulfill(status=200, content_type="text/html", body=html)

        await page.route(PAGE, serve)
        await page.goto(PAGE)
        await page.wait_for_function(
            "() => window.google && google.maps && google.maps.importLibrary", timeout=30_000
        )
        if await page.evaluate("() => !!window.__authFailed"):
            print("the key was refused", flush=True)
            return 2
        for house in houses:
            if house["id"] in done:
                continue
            row: dict[str, Any] = {"id": house["id"], "lat": house["lat"], "lon": house["lon"]}
            started = time.monotonic()
            for source in ("google", "default"):
                for radius in RADII_M:
                    answer = await page.evaluate(
                        "([a, b, r, s]) => window.lookup(a, b, r, s)",
                        [house["lat"], house["lon"], radius, source],
                    )
                    row[f"{source}_{radius}"] = strip(answer, key)
                    await asyncio.sleep(SPACING_S)
                    if answer.get("status") == "OK":
                        break
            row["seconds"] = round(time.monotonic() - started, 2)
            with target.open("a") as f:
                f.write(json.dumps(row) + "\n")
            g = row.get("google_50", {})
            print(house["id"], g.get("status"), g.get("pano"), g.get("imageDate"), flush=True)
        await browser.close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--houses", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--env", required=True)
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
