"""The capture's cameras aimed at the viewer's terrain (EVAL_REPORT 129.3,
``CAPTURE_TERRAIN_ALTITUDE``; :mod:`basis.capture.terrain`).

* The measure tool's text is read in every form seen or allowed for (metres as the tool
  printed them on 2026-12-10, feet, thousands separators, below sea level with either minus),
  and anything else is no reading.
* Off (the default), a capture is exactly the one before: the tool is never touched.
* On, one more camera move puts the view straight down over the place, the tool is read once,
  and every view is aimed at and records the terrain; both count as camera moves.
* A reading that is absent or cannot be the ground there leaves the search's altitude in use
  with one note, one incident and its evidence; the capture completes.
* A block signal, a timeout and a crash on the new steps end as they do anywhere else, and a
  resumed capture reads the terrain again.
* The real headless browser presses the tool on a local page modelled on the viewer's: the
  switch, two clicks across the centre, the reading, then Done and Close.
"""

from __future__ import annotations

import random
import threading
import uuid
from collections.abc import Iterator
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from capturetest_support import PLACE, Clock, FakeBrowser, MemoryStorage, factory, failed_page

from basis.capture import messages, terrain
from basis.capture.browser import BrowserCrashed
from basis.capture.camera import parse
from basis.capture.governor import GovernorConfig
from basis.capture.runner import CaptureOptions, CaptureRunner, Done, Failed, Waiting
from basis.capture.store import MemoryCaptureStore, PinRow
from basis.config import Settings
from basis.errors.codes import E

BUCKET = "bucket"
STUDY = uuid.UUID("00000000-0000-4000-8000-000000000031")
MINUS = chr(0x2212)
NBSP = chr(0xA0)

# ---------------------------------------------------------------------- the tool's text


@pytest.mark.parametrize(
    ("texts", "want"),
    [
        # As the tool printed it on 2026-12-10 (EVAL_REPORT 128.1): the label, then the reading.
        (
            [
                "Length",
                "12.4 m",
                "Elevation estimate",
                "Min: 280.6 m, Median: 280.71 m, Max: 280.81 m",
            ],
            280.71,
        ),
        (["Elevation estimate", "Min: 272.53 m, Median: 272.53 m, Max: 272.53 m"], 272.53),
        # Label and reading in one entry.
        (["Elevation estimate\nMin: 310.2 m, Median: 310.4 m, Max: 311.4 m"], 310.4),
        (["Elevation estimate: Min: 310.2 m, Median: 310.4 m, Max: 311.4 m"], 310.4),
        # Feet, and a thousands separator.
        (
            ["Elevation estimate", "Min: 1,018 ft, Median: 1,018.4 ft, Max: 1,022 ft"],
            1018.4 * 0.3048,
        ),
        (["Elevation estimate", "Min: 5,279 ft, Median: 5,280 ft, Max: 5,281 ft"], 1609.344),
        # Whole numbers, zero, and below sea level with either minus sign.
        (["Elevation estimate", "Min: 3 m, Median: 4 m, Max: 5 m"], 4.0),
        (["Elevation estimate", "Min: 0 m, Median: 0 m, Max: 0 m"], 0.0),
        (["Elevation estimate", "Min: -86.1 m, Median: -85.9 m, Max: -85 m"], -85.9),
        (
            ["Elevation estimate", f"Min: {MINUS}86.1 m, Median: {MINUS}85.9 m, Max: {MINUS}85 m"],
            -85.9,
        ),
        # A no-break space between the number and its unit.
        (["Elevation estimate", f"Min: 3{NBSP}m, Median:{NBSP}4.5{NBSP}m, Max: 5{NBSP}m"], 4.5),
    ],
)
def test_the_tools_reading_is_parsed(texts: list[str], want: float) -> None:
    assert terrain.parse_elevation(texts) == pytest.approx(want, abs=1e-9)


@pytest.mark.parametrize(
    "texts",
    [
        [],
        ["Length", "12.4 m", "Heading", "90 deg"],  # the tool is open, no elevation shown
        ["Elevation estimate"],  # the label with nothing after it
        ["Elevation estimate", "Loading"],
        ["Elevation estimate", "Min: 3 m, Max: 5 m"],  # no median
        ["Elevation estimate", "Median: m"],
        ["Elevation estimate", "Median: 4 mi"],  # not a unit of height the tool prints
        ["Elevation estimate", "Median: 4 meters"],
        ["Elevation estimate", "Median: four m"],
        ["Elevation estimate", "Median: 1.2.3 m"],
        ["Elevation estimate", "Median: . m"],
        ["Median: 310.4 m"],  # a median that is not under the elevation label
        ["Slope estimate", "Median: 2.1 m"],
        ["elevation estimate", "Median: 310.4 m"],
    ],
)
def test_anything_else_is_no_reading(texts: list[str]) -> None:
    assert terrain.parse_elevation(texts) is None


def test_the_first_elevation_entry_is_the_one_read() -> None:
    texts = ["Elevation estimate", "Median: 10 m", "Elevation estimate", "Median: 99 m"]
    assert terrain.parse_elevation(texts) == 10.0


@pytest.mark.parametrize(
    ("read", "search", "ok"),
    [
        (310.4, 313.98, True),  # the house of EVAL_REPORT 128.1
        (250.05, 250.10, True),  # open ground: the smallest difference measured
        (238.07, 250.10, True),  # the largest measured, 12.03 m
        (255.10, 250.10, True),  # 5 m above: the edge
        (255.11, 250.10, False),
        (50.10, 250.10, True),  # 200 m below: the edge
        (50.09, 250.10, False),
        (0.0, 313.98, False),  # a reading of nothing
        (-85.9, -84.0, True),  # below sea level
    ],
)
def test_a_reading_must_be_able_to_be_the_ground_under_the_place(
    read: float, search: float, ok: bool
) -> None:
    assert terrain.plausible(read, search) is ok


def test_the_engineers_sentence_names_no_provider_and_says_what_it_costs() -> None:
    text = messages.part(E.CAPTURE_TERRAIN_UNREAD)
    assert "2 %" in text and "ground" in text
    assert not any(w in text.lower() for w in ("google", "earth", "maps"))


def test_the_api_returns_a_terrain_note() -> None:
    """The response model lists the parts a note may have; the runner's new part is one."""
    from typing import get_args

    from basis.api.schemas.property import CaptureNoteOut

    assert "terrain" in get_args(CaptureNoteOut.model_fields["part"].annotation)
    note = CaptureNoteOut(
        part="terrain",
        code=E.CAPTURE_TERRAIN_UNREAD,
        message=messages.part(E.CAPTURE_TERRAIN_UNREAD),
    )
    assert note.part == "terrain"


def test_the_setting_reaches_the_capture_and_is_on_by_default() -> None:
    """On since 2026-12-15 (EVAL_REPORT 132); the options built with no setting stay off."""
    plain = Settings(_env_file=None, env="test")
    assert plain.capture_terrain_altitude is True
    assert CaptureOptions.of(plain).terrain_altitude is True
    assert CaptureOptions().terrain_altitude is False
    off = Settings(_env_file=None, env="test", capture_terrain_altitude=False)
    assert CaptureOptions.of(off).terrain_altitude is False


# ---------------------------------------------------------------------- the runner


def address_pin() -> PinRow:
    return PinRow(STUDY, "1 Main St, Anytown, IA", None, None, "engineer", 1)


def point_pin() -> PinRow:
    return PinRow(STUDY, None, 41.60, -93.60, "engineer", 3, confirmed=True)


class Rig:
    def __init__(
        self, browser: FakeBrowser | None = None, *, pin: PinRow | None = None, on: bool = True
    ) -> None:
        self.store = MemoryCaptureStore()
        self.storage = MemoryStorage()
        self.clock = Clock()
        self.browser = browser or FakeBrowser()
        self.capture = self.store.add_capture(STUDY, pin or address_pin())
        self.options = CaptureOptions(terrain_altitude=on)

    async def run(self, browser: FakeBrowser | None = None) -> Done | Waiting | Failed:
        """One attempt; a resumed attempt opens a new browser, as the worker does."""
        runner = CaptureRunner(
            self.store,
            self.storage,  # type: ignore[arg-type]
            BUCKET,
            factory(browser or self.browser),  # type: ignore[arg-type]
            config=GovernorConfig(),
            holder="w1",
            settle_s=0,
            source_text="Aerial imagery",
            clock=self.clock,
            sleep=self.clock.sleep,
            rng=random.Random(7),
            options=self.options,
        )
        return await runner.run(self.capture.id)

    @property
    def row(self) -> Any:
        return self.store.captures[self.capture.id]

    def events(self, event_type: str) -> list[dict[str, Any]]:
        return [e for e in self.store.events if e["event_type"] == event_type]


STRAIGHT_DOWN = "https://earth.google.com/web/@41.6000000,-93.6000000,250.10a,250.00d,35y,0h,0t,0r"


async def test_off_the_tool_is_never_touched_and_the_capture_is_the_one_before() -> None:
    rig = Rig(FakeBrowser(terrain=246.44), on=False)
    assert await rig.run() == Done(6)
    assert rig.browser.terrain_reads == []
    assert len(rig.browser.loads) == 1 and len(rig.browser.moves) == 6
    assert all(v.ground_alt_m == pytest.approx(250.10) for v in rig.store.views)
    assert all("250.10a" in m for m in rig.browser.moves)
    assert [k for k, _, _ in rig.store.navigations] == ["load"] + ["move"] * 6
    assert rig.row.notes == () and rig.store.incidents == {}


async def test_on_the_views_are_aimed_at_and_record_the_terrain() -> None:
    rig = Rig(FakeBrowser(terrain=246.44))
    off = Rig(FakeBrowser(), on=False)
    assert await rig.run() == Done(6) and await off.run() == Done(6)
    # One load, then straight down over the place at the search's altitude, then the tool.
    assert len(rig.browser.loads) == 1
    assert rig.browser.moves[0] == STRAIGHT_DOWN
    assert rig.browser.terrain_reads == [STRAIGHT_DOWN]
    # The six views: the same cameras as with the setting off, the altitude apart.
    assert len(rig.browser.moves) == 7
    assert rig.browser.moves[1:] == [m.replace("250.10a", "246.44a") for m in off.browser.moves]
    assert [v.label for v in rig.store.views] == [v.label for v in off.store.views]
    for got, was in zip(rig.store.views, off.store.views, strict=True):
        assert got.ground_alt_m == pytest.approx(246.44) and was.ground_alt_m == pytest.approx(
            250.10
        )
        assert (got.lat, got.lon, got.range_m, got.fov_deg, got.heading_deg, got.tilt_deg) == (
            was.lat,
            was.lon,
            was.range_m,
            was.fov_deg,
            was.heading_deg,
            was.tilt_deg,
        )
        # The pixel size is the range's: what changed is that the range is now the ground's.
        assert got.pixel_size_m == was.pixel_size_m
    # The move and the tool are camera moves for the governor, and are spaced like any other.
    assert [k for k, _, _ in rig.store.navigations] == ["load"] + ["move"] * 8
    assert len(rig.clock.slept) == 8 and all(8 <= s <= 20 for s in rig.clock.slept)
    # Nothing failed, nothing noted; the search still placed the pin where it found it.
    assert rig.row.notes == () and rig.store.incidents == {} and rig.store.alerts == {}
    assert [e["event_type"] for e in rig.store.events] == [
        "capture.started",
        "property.pin_placed",
        "capture.completed",
    ]
    pin = rig.store.pins[STUDY]
    assert (pin.lat, pin.lon, pin.source) == (41.6, -93.6, "search")


async def test_on_an_engineers_point_is_kept_exactly() -> None:
    rig = Rig(FakeBrowser(terrain=246.44), pin=point_pin())
    assert await rig.run() == Done(6)
    assert rig.store.pins[STUDY] == point_pin()
    for move in rig.browser.moves:
        camera = parse(move)
        assert camera is not None and (camera.lat, camera.lon) == (41.60, -93.60)
    first = parse(rig.browser.moves[0])
    assert first is not None and (first.tilt_deg, first.heading_deg, first.range_m) == (0, 0, 250)
    assert {v.ground_alt_m for v in rig.store.views} == {246.44}


@pytest.mark.parametrize(
    ("read", "detail"),
    [
        (None, "the measure tool gave no elevation"),
        (900.0, "the tool read 900.00 m where the search gave 250.10 m"),
        (12.0, "the tool read 12.00 m where the search gave 250.10 m"),
        (255.2, "the tool read 255.20 m where the search gave 250.10 m"),
    ],
)
async def test_an_unread_or_impossible_terrain_keeps_the_searchs_altitude_with_one_note(
    read: float | None, detail: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = Rig(FakeBrowser(terrain=read))
    with caplog.at_level("WARNING", logger="basis.capture.runner"):
        assert await rig.run() == Done(6)
    assert rig.browser.terrain_reads == [STRAIGHT_DOWN]
    # The capture is the one the setting off takes: nothing stands in for the reading.
    assert rig.row.status == "succeeded" and len(rig.store.views) == 6
    assert all(v.ground_alt_m == pytest.approx(250.10) for v in rig.store.views)
    assert all("250.10a" in m for m in rig.browser.moves)
    # One note for the engineer, one incident for the operator, with the page's evidence.
    assert rig.row.notes == (
        {
            "part": "terrain",
            "code": E.CAPTURE_TERRAIN_UNREAD,
            "message": messages.part(E.CAPTURE_TERRAIN_UNREAD),
        },
    )
    incident = rig.store.incidents[E.CAPTURE_TERRAIN_UNREAD]
    assert incident.occurrences == 1 and incident.last_study_id == STUDY
    prefix = incident.last_evidence
    assert prefix is not None
    assert {u.removeprefix(prefix) for u in rig.storage.objects if u.startswith(prefix)} == {
        "page.png",
        "page.html",
        "page.json",
    }
    (event,) = rig.events("capture.part_failed")
    assert event["code"] == E.CAPTURE_TERRAIN_UNREAD
    (line,) = [r for r in caplog.records if r.getMessage() == "capture part failed"]
    assert line.error_code == E.CAPTURE_TERRAIN_UNREAD and line.detail == detail  # type: ignore[attr-defined]
    # Not a block: no breaker, no alert.
    assert rig.store.alerts == {} and rig.store.state.trips == 0


async def test_the_edges_of_a_possible_reading_are_accepted() -> None:
    for read in (255.10, 50.10):
        rig = Rig(FakeBrowser(terrain=read))
        assert await rig.run() == Done(6)
        assert {v.ground_alt_m for v in rig.store.views} == {read} and rig.row.notes == ()


async def test_a_block_signal_on_the_straight_down_move_pauses_and_the_resume_reads_again() -> None:
    blocked = failed_page(
        "https://www.google.com/sorry/index?continue=https://earth.google.com/web/", 429
    )
    browser = FakeBrowser(terrain=246.44, on_move={0: blocked})
    rig = Rig(browser)
    outcome = await rig.run()
    assert isinstance(outcome, Waiting) and outcome.code == E.CAPTURE_UNUSUAL_TRAFFIC
    assert browser.terrain_reads == [] and rig.store.views == []
    rig.clock.advance(minutes=61)
    resumed = FakeBrowser(terrain=246.44)
    assert await rig.run(resumed) == Done(6)
    assert len(resumed.loads) == 1 and resumed.terrain_reads == [STRAIGHT_DOWN]
    assert {v.ground_alt_m for v in rig.store.views} == {246.44}


BLOCKED_IMAGERY = failed_page(
    PLACE, 200, (429, "https://kh.google.com/rt/earth/BulkMetadata/pb=!1m2")
)


async def test_a_resumed_capture_reads_the_terrain_again_and_notes_an_unread_once() -> None:
    # Moves: 0 straight down, 1..6 the views; the block lands on the third view.
    browser = FakeBrowser(terrain=None, on_move={3: BLOCKED_IMAGERY})
    rig = Rig(browser)
    assert isinstance(await rig.run(), Waiting)
    assert len(rig.store.views) == 2 and len(rig.row.notes) == 1
    rig.clock.advance(minutes=61)
    resumed = FakeBrowser(terrain=None)
    assert await rig.run(resumed) == Done(6)
    assert browser.terrain_reads == [STRAIGHT_DOWN] and resumed.terrain_reads == [STRAIGHT_DOWN]
    assert len(resumed.moves) == 5  # straight down, then the four views still missing
    assert len(rig.row.notes) == 1
    assert rig.store.incidents[E.CAPTURE_TERRAIN_UNREAD].occurrences == 1
    assert len(rig.events("capture.part_failed")) == 1
    assert {v.ground_alt_m for v in rig.store.views} == {250.10}


async def test_a_terrain_read_on_the_resume_only_is_recorded_view_by_view() -> None:
    """Each view records the altitude its own camera was aimed at, so a capture whose first
    attempt could not read the terrain and whose second could is still right view by view."""
    rig = Rig(FakeBrowser(terrain=None, on_move={3: BLOCKED_IMAGERY}))
    assert isinstance(await rig.run(), Waiting)
    rig.clock.advance(minutes=61)
    assert await rig.run(FakeBrowser(terrain=246.44)) == Done(6)
    assert [v.ground_alt_m for v in rig.store.views] == [250.10, 250.10] + [246.44] * 4
    assert len(rig.row.notes) == 1  # the first attempt's note stays


@pytest.mark.parametrize(
    ("raised", "code"),
    [
        (TimeoutError(), E.CAPTURE_TIMEOUT),
        (BrowserCrashed("the page closed"), E.CAPTURE_BROWSER_CRASH),
    ],
)
async def test_a_timeout_or_a_crash_in_the_tool_fails_the_capture_as_anywhere(
    raised: BaseException, code: str
) -> None:
    rig = Rig(FakeBrowser(terrain=raised))
    assert await rig.run() == Failed(code)
    assert rig.row.status == "failed" and rig.store.views == []
    assert rig.store.state.trips == 0 and rig.store.lease_holder is None


async def test_spent_move_caps_pause_before_the_tool_like_any_move() -> None:
    rig = Rig(FakeBrowser(terrain=246.44))
    # Room for exactly one more move in the hour (the cap is 120): the straight-down move
    # takes it, and the tool waits like any other move.
    for n in range(GovernorConfig().moves_per_hour - 1):
        rig.store.navigations.append(
            ("move", None, rig.clock.now - timedelta(minutes=10, seconds=n))
        )
    outcome = await rig.run()
    assert isinstance(outcome, Waiting) and outcome.code == E.CAPTURE_CAPS_SPENT
    assert rig.browser.moves == [STRAIGHT_DOWN] and rig.browser.terrain_reads == []
    assert rig.store.views == []


# ---------------------------------------------------------------------- the real browser

TOOL_PAGE = """<html><body style="margin:0">
<div id="map" style="width:100vw;height:100vh;background:#345"></div>
<div role="switch" aria-checked="false" aria-label="Measure distance and area"
     style="position:fixed;left:8px;top:8px;width:40px;height:40px;background:#fff"></div>
<div id="panel" style="position:fixed;right:8px;top:8px;background:#fff"></div>
<script>
window.log = {clicks: [], pressed: [], open: false};
const panel = document.getElementById('panel');
const mode = location.hash.slice(1);
document.querySelector('[role=switch]').addEventListener('click', (e) => {
  e.stopPropagation(); log.open = true; log.pressed.push('switch');
});
document.getElementById('map').addEventListener('click', (e) => {
  if (!log.open) return;
  log.clicks.push([e.clientX, e.clientY]);
  if (log.clicks.length === 2) {
    const reading = {ok: 'Min: 310.2 m, Median: 310.4 m, Max: 311.4 m',
                     feet: 'Min: 1,018 ft, Median: 1,018.4 ft, Max: 1,022 ft',
                     none: ''}[mode];
    panel.innerHTML = '<flt-semantics>Length</flt-semantics><flt-semantics>7.1 m</flt-semantics>'
      + (reading ? '<flt-semantics>Elevation estimate</flt-semantics><flt-semantics>'
                   + reading + '</flt-semantics>' : '')
      + '<button id="done">Done</button>';
    document.getElementById('done').addEventListener('click', () => {
      log.pressed.push('Done');
      panel.innerHTML = '<button id="close">Close</button>';
      document.getElementById('close').addEventListener('click', () => {
        log.pressed.push('Close'); panel.innerHTML = ''; log.open = false;
      });
    });
  }
});
</script></body></html>"""
NO_TOOL_PAGE = "<html><body><div id='map'>a viewer without the tool</div></body></html>"


class _Viewer(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return None

    def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
        body = (NO_TOOL_PAGE if self.path.startswith("/bare") else TOOL_PAGE).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def viewer() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Viewer)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def _chromium_installed() -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as playwright:
            return Path(playwright.chromium.executable_path).exists()
    except Exception:  # no driver or no browser: nothing to test here
        return False


needs_chromium = pytest.mark.skipif(
    not _chromium_installed(), reason="no Playwright Chromium on this machine"
)


async def _press(viewer: str, path: str) -> tuple[float | None, dict[str, Any], dict[str, int]]:
    from basis.capture.playwright_browser import playwright_factory

    settings = Settings(_env_file=None, env="test", capture_page_timeout_s=20)
    async with playwright_factory(settings)() as browser:
        await browser.load(viewer + path)
        got = await browser.terrain_m()
        page = browser._page  # type: ignore[attr-defined]
        log = await page.evaluate("window.log || {clicks: [], pressed: [], open: false}")
        # EVAL_REPORT 170: the screenshot taken while the line was on screen, handed over
        # once (None where the tool was never opened).
        log["ruler"] = await browser.ruler_screenshot()
        log["ruler_again"] = await browser.ruler_screenshot()
        log["after"] = await browser.screenshot()
        return got, log, page.viewport_size


@needs_chromium
@pytest.mark.parametrize(
    ("mode", "want"), [("ok", 310.4), ("feet", 1018.4 * 0.3048), ("none", None)]
)
async def test_the_real_browser_draws_the_line_reads_and_closes_the_tool(
    viewer: str, mode: str, want: float | None
) -> None:
    got, log, size = await _press(viewer, f"/web/#{mode}")
    assert got == (None if want is None else pytest.approx(want, abs=1e-9))
    cx, cy = size["width"] / 2, size["height"] / 2
    assert log["clicks"] == [[cx - 20, cy], [cx + 20, cy]]
    # Read or not, the tool is closed again: no line stays on the views.
    assert log["pressed"] == ["switch", "Done", "Close"] and log["open"] is False
    # The line was on screen when the picture was taken, read or not (EVAL_REPORT 170).
    assert log["ruler"] is not None and log["ruler"].startswith(b"\x89PNG")
    assert log["ruler_again"] is None
    # Taken with the tool's panel open: not the page as the closed tool leaves it.
    assert log["ruler"] != log["after"]


@needs_chromium
async def test_the_real_browser_without_the_tool_reads_nothing_and_clicks_nothing(
    viewer: str,
) -> None:
    got, log, _ = await _press(viewer, "/bare")
    assert got is None and log["clicks"] == [] and log["pressed"] == []
    assert log["ruler"] is None
