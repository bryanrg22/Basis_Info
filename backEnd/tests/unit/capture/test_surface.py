"""The surface's heights read under the pointer (EVAL_REPORT 176, ``CAPTURE_EARTH_SURFACE``;
:mod:`basis.capture.surface`).

* The status bar's readout is parsed in every form seen or allowed for, and anything else is
  no height.
* The grid: 51 x 51 points 0.6 m apart round the view's centre, north up, in viewport pixels,
  centred on the footprint on record at the pin when there is one near it, else on the pin.
* Off (the default), a capture is exactly the one before: the pointer is never moved.
* On, one more camera move straight down over the pin at 120 m (a governed move), the pointer
  over the grid, the heights read on a thread, the record on the capture and its picture.
* No text reader, or too few points read, leaves a note and no record; a block signal on the
  move pauses as anywhere else; a resumed capture with a record does not read it again.
"""

from __future__ import annotations

import math
import random
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from capturetest_support import Clock, FakeBrowser, MemoryStorage, factory, failed_page

from basis.capture import messages
from basis.capture import surface as surfaces
from basis.capture.camera import Camera, parse
from basis.capture.frame import Layout
from basis.capture.governor import GovernorConfig
from basis.capture.runner import CaptureOptions, CaptureRunner, Done, Waiting
from basis.capture.store import MemoryCaptureStore, PinRow, footprint_of
from basis.config import Settings
from basis.errors.codes import E
from basis.geo import earth_surface as es
from basis.pictures import Pictures

from .test_terrain import needs_chromium

BUCKET = "bucket"
STUDY = uuid.UUID("00000000-0000-4000-8000-000000000176")
LAYOUT = Layout(margin=170)


# ---------------------------------------------------------------------- the readout


@pytest.mark.parametrize(
    ("text", "want"),
    [
        # As tesseract read the trial's strips (section 176.3).
        ("39°05'37.72\"N 94°25'21.47\"W 316 m", 316.0),
        ("39°05'37.72\"N 94°25'21.47\"W 316m", 316.0),
        ("  39°05'37.72\"N 94°25'21.47\"W   316 m  ", 316.0),
        ("39°05'37.72\"N 94°25'21.47\"W 1,036 ft", 1036 * 0.3048),
        ("33°10'01.00\"N 115°36'00.00\"W -3 m", -3.0),
        ("316 m", 316.0),
    ],
)
def test_the_readouts_height_is_parsed(text: str, want: float) -> None:
    assert surfaces.parse_height(text) == pytest.approx(want)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "39°05'37.72\"N 94°25'21.47\"W",  # no height (the pointer off the map)
        "Imagery date: 8/4/2026",
        "316 mi",
        "316 meters",
        "m",
        "Camera: 120 m 39°05'37.72\"N",  # a height not at the end
    ],
)
def test_anything_else_is_no_height(text: str) -> None:
    assert surfaces.parse_height(text) is None


def test_the_grid_is_51_by_51_points_0_6_m_apart_north_up() -> None:
    cam = surfaces.camera(Camera(41.6, -93.6, 250.0, 589.0, 35.0, 30.0, 45.0))
    assert (cam.range_m, cam.heading_deg, cam.tilt_deg) == (120.0, 0.0, 0.0)
    assert (cam.lat, cam.lon, cam.alt_m) == (41.6, -93.6, 250.0)
    points = surfaces.grid(LAYOUT, cam)
    assert len(points) == 51 * 51
    pixel = LAYOUT.pixel_size_m(120.0, 35.0)
    centre = next(p for p in points if (p.i, p.j) == (0, 0))
    assert (centre.x, centre.y) == (720.0, 620.0)
    east = next(p for p in points if (p.i, p.j) == (1, 0))
    north = next(p for p in points if (p.i, p.j) == (0, 1))
    assert east.x - centre.x == pytest.approx(0.6 / pixel) and east.y == centre.y
    assert centre.y - north.y == pytest.approx(0.6 / pixel) and north.x == centre.x
    # The whole grid stays on the map, clear of the status bar and the toolbar.
    assert all(170 < p.y < 1240 - 170 and 0 < p.x < 1440 for p in points)
    assert surfaces.strip_box(LAYOUT) == {"x": 1060.0, "y": 1212.0, "width": 380.0, "height": 28.0}


def test_the_record_has_one_reading_a_point_and_counts_them() -> None:
    cam = surfaces.camera(Camera(41.6, -93.6, 250.0, 250.0, 35.0))
    points = surfaces.grid(LAYOUT, cam)[:4]
    rec = surfaces.record(cam, LAYOUT, points, [316.0, None, float("nan"), 317.4], seconds=12.34)
    assert rec["readings"] == [
        [points[0].i, points[0].j, 316.0],
        [points[1].i, points[1].j, None],
        [points[2].i, points[2].j, None],
        [points[3].i, points[3].j, 317.4],
    ]
    assert (rec["points"], rec["read"], rec["seconds"]) == (4, 2, 12.3)
    assert (rec["range_m"], rec["target_alt_m"], rec["step_m"]) == (120.0, 250.0, 0.6)
    with pytest.raises(ValueError):
        surfaces.record(cam, LAYOUT, points, [1.0], seconds=0)
    # The derivation reads it (it refuses this one: too few points).
    assert es.derive(rec).code == E.AERIAL_SURFACE_UNREAD


def test_the_engineers_sentence_names_no_provider() -> None:
    text = messages.part(E.AERIAL_SURFACE_UNREAD)
    assert "wait for you" in text
    assert not any(w in text.lower() for w in ("google", "earth", "maps"))


def test_the_setting_is_off_by_default_and_reaches_the_capture() -> None:
    plain = Settings(_env_file=None, env="test")
    assert plain.capture_earth_surface is False
    assert CaptureOptions.of(plain).earth_surface is False
    assert CaptureOptions().earth_surface is False
    on = Settings(_env_file=None, env="test", capture_earth_surface=True)
    assert CaptureOptions.of(on).earth_surface is True


def test_the_api_returns_a_surface_note() -> None:
    from typing import get_args

    from basis.api.schemas.property import CaptureNoteOut

    assert "surface" in get_args(CaptureNoteOut.model_fields["part"].annotation)


# ---------------------------------------------------------------------- the runner


def house_strips(x: float, y: float) -> bytes:
    """The status bar over a 12 x 8 m flat roof 4 m up at the centre (the test's reader
    decodes the bytes as the height)."""
    pixel = LAYOUT.pixel_size_m(120.0, 35.0)
    east, north = (x - 720.0) * pixel, (620.0 - y) * pixel
    on_roof = abs(east) <= 6.4 and abs(north) <= 4.3
    return b"254" if on_roof else b"250"


def decode(strips: list[bytes]) -> list[float | None]:
    return [None if s == b"?" else float(s.decode()) for s in strips]


def rounds(browser: FakeBrowser) -> list[int]:
    """The points of each round of the grid (the grid, then each band), from the parts the
    pointer was sent: a round's parts are full but for its last (section 179's heartbeat)."""
    out: list[int] = []
    run = 0
    for n, _, _ in browser.pointer_calls:
        run += n
        if n < surfaces.CHUNK_POINTS:
            out.append(run)
            run = 0
    return out + ([run] if run else [])


class Rig:
    def __init__(self, browser: FakeBrowser | None = None, *, on: bool = True) -> None:
        self.store = MemoryCaptureStore()
        self.storage = MemoryStorage()
        self.clock = Clock()
        self.browser = browser or FakeBrowser(strips=house_strips, height=1240)
        pin = PinRow(STUDY, None, 41.60, -93.60, "engineer", 3, confirmed=True)
        self.capture = self.store.add_capture(STUDY, pin)
        self.options = CaptureOptions(layout=LAYOUT, earth_surface=on, tesseract="tesseract")
        self.pictures: list[Any] = []
        self.beats: list[str] = []
        self.reads: list[int] = []

    def counted(self, reader: Any) -> Any:
        if reader is None:
            return None

        def read(strips: list[bytes]) -> Any:
            self.reads.append(len(strips))
            return reader(strips)

        return read

    async def sink(self, picture: Any) -> None:
        self.pictures.append(picture)

    async def run(
        self, browser: FakeBrowser | None = None, *, reader: Any = decode
    ) -> Done | Waiting:
        runner = CaptureRunner(
            self.store,
            self.storage,  # type: ignore[arg-type]
            BUCKET,
            factory(browser or self.browser),  # type: ignore[arg-type]
            config=GovernorConfig(),
            holder="w1",
            settle_s=0,
            clock=self.clock,
            sleep=self.clock.sleep,
            rng=random.Random(7),
            options=self.options,
            pictures=Pictures(self.storage, self.sink),  # type: ignore[arg-type]
            read_heights=self.counted(reader),
            heartbeat=self.beats.append,
        )
        out = await runner.run(self.capture.id)
        assert not isinstance(out, type(None))
        return out  # type: ignore[return-value]

    @property
    def row(self) -> Any:
        return self.store.captures[self.capture.id]


async def test_off_the_pointer_never_moves_and_the_capture_is_the_one_before() -> None:
    rig = Rig(on=False)
    assert await rig.run() == Done(6)
    assert rig.browser.pointer_calls == []
    assert len(rig.browser.moves) == 6
    assert rig.store.surfaces == {} and rig.row.surface is False
    assert all(p.step != "surface" for p in rig.pictures)


async def test_on_one_more_move_reads_the_grid_and_stores_the_record() -> None:
    rig = Rig()
    off = Rig(on=False)
    assert await rig.run() == Done(6) and await off.run() == Done(6)
    # The six views as before, then one move straight down over the pin at 120 m.
    assert rig.browser.moves[:6] == off.browser.moves
    assert len(rig.browser.moves) == 7
    cam = parse(rig.browser.moves[6])
    assert cam is not None
    assert (cam.lat, cam.lon, cam.range_m, cam.tilt_deg, cam.heading_deg) == (
        41.6,
        -93.6,
        120.0,
        0.0,
        0.0,
    )
    assert [k for k, _, _ in rig.store.navigations] == ["load"] + ["move"] * 7
    # The grid in parts of at most CHUNK_POINTS, each followed by a heartbeat (section 179).
    sizes = [n for n, _, _ in rig.browser.pointer_calls]
    assert sum(sizes) == 2601 and max(sizes) == surfaces.CHUNK_POINTS
    assert len(sizes) == math.ceil(2601 / surfaces.CHUNK_POINTS)
    for _, clip, pause in rig.browser.pointer_calls:
        assert clip == surfaces.strip_box(LAYOUT) and pause == surfaces.PAUSE_S
    # A heartbeat after the pointer's part and after its reading, never two parts unbeaten.
    assert rig.beats.count("surface") == 2 * len(sizes)
    assert rig.reads == sizes
    rec = rig.store.surfaces[rig.capture.id]
    assert rig.row.surface is True
    assert (rec["points"], rec["read"]) == (2601, 2601)
    assert rec["lat"] == 41.6 and rec["range_m"] == 120.0
    assert (rec["centred_on"], rec["pin_lat"], rec["pin_lon"]) == ("pin", 41.6, -93.6)
    # The derivation reads the roof the strips described.
    shell = es.derive(rec)
    assert shell.code is None and shell.roof_kind == "flat"
    assert shell.roof_plan_m2 == pytest.approx(12.8 * 8.6, rel=0.12)
    # Its picture, indexed under the capture.
    (picture,) = [p for p in rig.pictures if p.step == "surface"]
    assert picture.status == "saved" and picture.label == "heights"
    assert picture.uri.endswith("/surface/heights.jpg")
    assert rig.row.notes == () and rig.store.incidents == {}
    ended = {f["detail"]["step"]: f for e, f in rig.store.steps if e == "capture.step_ended"}
    assert ended["surface"]["detail"]["outcome"] == "ok"
    # EVAL_REPORT 183: the viewport the pixels assume and the camera the page's address named
    # before the pointer and after it, beside the camera asked for; nothing derives from them.
    assert rec["viewport_px"] == [LAYOUT.width, LAYOUT.viewport_height]
    assert rec["camera_seen"] == [surfaces.seen_camera(rig.browser.moves[6])] * 2
    assert rec["camera_seen"][0]["range_m"] == 120.0
    assert es.derive({k: v for k, v in rec.items() if k not in ("viewport_px", "camera_seen")}) == (
        shell
    )


class DriftingBrowser(FakeBrowser):
    """A page whose camera has moved by the end of the pointer (as a page still flying to the
    camera asked for would show): its address then names a camera 45 m farther away."""

    async def pointer_strips(self, points: Any, clip: Any, pause_s: float) -> list[bytes]:
        strips = await super().pointer_strips(points, clip, pause_s)
        self.url = self.url.replace(",120.00d,", ",165.33d,")
        self._last = None
        return strips


async def test_the_camera_seen_after_the_pointer_is_the_pages_then() -> None:
    rig = Rig(DriftingBrowser(strips=house_strips, height=1240))
    assert await rig.run() == Done(6)
    before, after = rig.store.surfaces[rig.capture.id]["camera_seen"]
    assert (before["range_m"], after["range_m"]) == (120.0, 165.33)


def test_the_camera_seen_is_the_one_the_address_names_and_none_without_one() -> None:
    seen = surfaces.seen_camera(
        "https://earth.google.com/web/@46.8954868,-113.9858929,1096.32a,120.00d,35y,0h,0t,0r"
    )
    assert seen == {
        "lat": 46.8954868,
        "lon": -113.9858929,
        "alt_m": 1096.32,
        "range_m": 120.0,
        "fov_deg": 35.0,
        "heading_deg": 0.0,
        "tilt_deg": 0.0,
    }
    assert surfaces.seen_camera("https://earth.google.com/web/search/x") is None


def ring_round(lat: float, lon: float, half_e: float, half_n: float) -> list[list[float]]:
    """A closed [lon, lat] rectangle round (lat, lon), as a placement check stores one."""
    dlat = math.degrees(half_n / 6_371_008.8)
    dlon = math.degrees(half_e / (6_371_008.8 * math.cos(math.radians(lat))))
    corners = [(-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1)]
    return [[lon + a * dlon, lat + b * dlat] for a, b in corners]


def test_the_grid_is_centred_on_the_footprint_near_the_pin_else_on_the_pin() -> None:
    lat, lon = 41.6, -93.6
    near = ring_round(lat - 0.00006, lon, 6.0, 9.0)  # its centre 6.7 m south of the pin
    c_lat, c_lon, how = surfaces.centred(lat, lon, near)
    assert how == "footprint on record"
    assert c_lat == pytest.approx(lat - 0.00006, abs=1e-9) and c_lon == pytest.approx(lon)
    # The closing corner is not counted twice: an open ring has the same centre.
    assert surfaces.centred(lat, lon, near[:-1])[:2] == pytest.approx((c_lat, c_lon))
    far = ring_round(lat - 0.0002, lon, 6.0, 9.0)  # 22 m away: another building's
    assert surfaces.centred(lat, lon, far) == (lat, lon, "pin")
    for nothing in (None, [], [[lon, lat]], [[lon, lat], [lon, lat + 1e-5]]):
        assert surfaces.centred(lat, lon, nothing) == (lat, lon, "pin")


def test_the_footprint_is_read_from_a_placement_check_and_nothing_else() -> None:
    ring = ring_round(41.6, -93.6, 6.0, 9.0)
    assert footprint_of({"building": {"outline": ring}}) == tuple((a, b) for a, b in ring)
    for bad in (
        None,
        {},
        {"building": None},
        {"building": {"outline": None}},
        {"building": {"outline": "x"}},
        {"building": {"outline": [[1.0, 2.0], [3.0]]}},
        {"building": {"outline": [[1.0, True], [3.0, 4.0], [5.0, 6.0]]}},
        {"building": {"outline": [[1.0, 2.0], [3.0, 4.0]]}},
    ):
        assert footprint_of(bad) is None, bad


async def test_a_long_house_off_the_pin_is_read_whole_round_its_footprint() -> None:
    """Section 176.5: mo1222's pin sits 6 m from one end of a 19.5 m house; round the pin the
    grid cut it. Centred on the footprint on record, the house is inside and drafted."""
    lat, lon = 41.6, -93.6
    centre_lat = lat - math.degrees(5.0 / 6_371_008.8)  # the house's middle, 5 m south
    pixel = LAYOUT.pixel_size_m(120.0, 35.0)

    def long_house(x: float, y: float) -> bytes:
        east, north = (x - 720.0) * pixel, (620.0 - y) * pixel
        return b"254" if abs(east) <= 4.3 and abs(north) <= 9.75 else b"250"

    rig = Rig(FakeBrowser(strips=long_house, height=1240))
    pin = PinRow(
        STUDY,
        None,
        lat,
        lon,
        "engineer",
        3,
        confirmed=True,
        footprint=footprint_of({"building": {"outline": ring_round(centre_lat, lon, 4.3, 9.75)}}),
    )
    rig.store.pins[STUDY] = pin
    assert await rig.run() == Done(6)
    cam = parse(rig.browser.moves[6])
    assert cam is not None
    assert cam.lat == pytest.approx(centre_lat, abs=1e-7) and cam.lon == pytest.approx(lon)
    rec = rig.store.surfaces[rig.capture.id]
    assert rec["centred_on"] == "footprint on record"
    assert (rec["pin_lat"], rec["pin_lon"]) == (lat, lon)
    # The footprint it centred on is kept, for the derivation to keep the building to.
    assert rec["footprint"] == [list(p) for p in pin.footprint or ()]
    shell = es.derive(rec, (lat, lon))
    assert shell.code is None
    assert shell.roof_plan_m2 == pytest.approx(8.6 * 19.5, rel=0.12)
    # Round the pin alone, the same house runs past the 13 m the grid used to reach.
    assert 9.75 + 5.0 > 13.0


async def test_a_house_past_the_grids_edge_is_read_on_by_bands_beyond_it() -> None:
    """Section 176.5 (h007): the footprint on record sits 4 m off the house, and the house runs
    past the 15 m the grid reaches round it. The capture reads a 3 m band beyond each side the
    house reaches, the camera unmoved, until it is inside; the house is then drafted whole."""
    lat, lon = 41.6, -93.6
    pixel = LAYOUT.pixel_size_m(120.0, 35.0)

    def house(x: float, y: float) -> bytes:  # 10 m east-west, 2 to 17 m south of the pin
        east, north = (x - 720.0) * pixel, (620.0 - y) * pixel
        return b"254" if abs(east) <= 5.0 and -17.0 <= north <= -2.0 else b"250"

    rig = Rig(FakeBrowser(strips=house, height=1240))
    rig.store.pins[STUDY] = PinRow(STUDY, None, lat, lon, "engineer", 3, confirmed=True)
    assert await rig.run() == Done(6)
    n = round(surfaces.HALF_M / surfaces.STEP_M)
    k = round(surfaces.GROW_M / surfaces.STEP_M)
    # The grid, then one band south (its south side reached): 51 x 5 points; no camera move.
    assert rounds(rig.browser) == [(2 * n + 1) ** 2, (2 * n + 1) * k]
    assert len(rig.browser.moves) == 7
    rec = rig.store.surfaces[rig.capture.id]
    assert rec["footprint"] is None  # none on record: nothing to keep the building to
    assert rec["points"] == (2 * n + 1) ** 2 + (2 * n + 1) * k
    assert min(r[1] for r in rec["readings"]) == -(n + k)
    shell = es.derive(rec, (lat, lon))
    assert shell.code is None
    assert shell.roof_plan_m2 == pytest.approx(10 * 15, rel=0.12)
    # Read 15 m round the pin alone, it was cut on its south side.
    first = {**rec, "readings": [r for r in rec["readings"] if r[1] >= -n]}
    assert es.cut_sides(first, (lat, lon)) == ("south",)


async def test_the_grid_grows_no_further_than_its_limit() -> None:
    """A raised surface running past the grid on two sides (a terrace of houses) is read out to
    21 m on those sides and no further, the other two not at all, and refused as cut."""
    pixel = LAYOUT.pixel_size_m(120.0, 35.0)

    def slab(x: float, y: float) -> bytes:  # 16 m deep, east to west across everything
        return b"254" if abs((620.0 - y) * pixel) <= 8.0 else b"250"

    rig = Rig(FakeBrowser(strips=slab, height=1240))
    assert await rig.run() == Done(6)
    rec = rig.store.surfaces[rig.capture.id]
    n = round(surfaces.HALF_M / surfaces.STEP_M)
    reach = round(surfaces.MAX_HALF_M / surfaces.STEP_M)
    ii = [r[0] for r in rec["readings"]]
    jj = [r[1] for r in rec["readings"]]
    assert (min(ii), max(ii), min(jj), max(jj)) == (-reach, reach, -n, n)
    # Every cell of that rectangle once.
    assert rec["points"] == (2 * reach + 1) * (2 * n + 1)
    assert len(set(zip(ii, jj, strict=True))) == rec["points"]
    assert len(rounds(rig.browser)) == 3  # the grid, then two rounds of bands
    shell = es.derive(rec)
    assert shell.code == E.AERIAL_CUT and set(shell.cut_sides) == {"west", "east"}


def test_the_bands_cover_the_corners_and_stop_at_the_limit() -> None:
    cells = [[i, j, 0.0] for i in range(-2, 3) for j in range(-2, 3)]
    got = surfaces.band(cells, ("east", "north"), step_m=1.0, grow_m=2.0, max_half_m=3.0)
    # East: 1 column (to the limit), as tall as the grid; north: 1 row, as wide as both.
    assert sorted(got) == sorted([(3, j) for j in range(-2, 3)] + [(i, 3) for i in range(-2, 4)])
    assert surfaces.band(cells, (), step_m=1.0) == []
    edge = [[i, j, 0.0] for i in range(-3, 4) for j in range(-3, 4)]
    assert surfaces.band(edge, ("west", "south"), step_m=1.0, max_half_m=3.0) == []


async def test_without_a_text_reader_the_part_is_noted_and_nothing_stored() -> None:
    rig = Rig()
    rig.options = CaptureOptions(layout=LAYOUT, earth_surface=True, tesseract=None)
    assert await rig.run(reader=None) == Done(6)
    assert rig.browser.pointer_calls == []
    assert rig.store.surfaces == {}
    assert [n["code"] for n in rig.row.notes] == [E.AERIAL_SURFACE_UNREAD]
    assert [n["part"] for n in rig.row.notes] == ["surface"]
    assert rig.row.status == "succeeded"


async def test_too_few_points_read_is_noted_and_nothing_stored() -> None:
    browser = FakeBrowser(strips=lambda x, y: b"?" if int(x) % 3 == 0 else b"250", height=1240)
    rig = Rig(browser)
    assert await rig.run() == Done(6)
    assert rig.store.surfaces == {}
    assert [n["code"] for n in rig.row.notes] == [E.AERIAL_SURFACE_UNREAD]
    assert E.AERIAL_SURFACE_UNREAD in rig.store.incidents


async def test_a_block_on_the_move_pauses_as_anywhere_else() -> None:
    url = "https://earth.google.com/web/@41.6,-93.6,250a,120d,35y,0h,0t,0r"
    browser = FakeBrowser(
        strips=house_strips, on_move={6: failed_page(url, 429, (429, url))}, height=1240
    )
    rig = Rig(browser)
    out = await rig.run()
    assert isinstance(out, Waiting)
    assert browser.pointer_calls == []
    assert rig.store.surfaces == {}


async def test_a_resumed_capture_with_a_record_does_not_read_it_again() -> None:
    rig = Rig()
    assert await rig.run() == Done(6)
    rig.store.captures[rig.capture.id] = rig.row.__class__(
        **{**{f: getattr(rig.row, f) for f in rig.row.__dataclass_fields__}, "status": "running"}
    )
    again = FakeBrowser(strips=house_strips, height=1240)
    assert await rig.run(again) == Done(6)
    assert again.pointer_calls == []


async def test_a_crash_while_hovering_fails_as_a_crash() -> None:
    from basis.capture.browser import BrowserCrashed

    rig = Rig(FakeBrowser(strips=BrowserCrashed("gone"), height=1240))
    out = await rig.run()
    assert rig.row.status == "failed" and rig.row.code == E.CAPTURE_BROWSER_CRASH
    assert out is not None


# ---------------------------------------------------------------------- the real browser

STATUS_PAGE = """<html><body style="margin:0;background:#345">
<div id="bar" style="position:fixed;right:0;bottom:0;width:380px;height:28px;background:#202124;
  color:#e8eaed;font:13px Arial,sans-serif;line-height:28px;text-align:right;padding-right:8px;
  box-sizing:border-box"></div>
<script>
window.log = {clicks: 0, moves: 0};
document.addEventListener('click', () => { log.clicks += 1; });
document.addEventListener('mousemove', (e) => {
  log.moves += 1;
  const x = e.clientX, y = e.clientY;
  const h = (x > 600 && x < 840 && y > 500 && y < 740) ? 254 : 250;
  const at = '39\\u00b005\\'37.72"N 94\\u00b025\\'21.47"W ';
  document.getElementById('bar').textContent = at + h + ' m';
});
</script></body></html>"""


class _Status(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return None

    def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
        body = STATUS_PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def status_page() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Status)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}/web/"
    finally:
        httpd.shutdown()
        httpd.server_close()


@needs_chromium
async def test_the_real_browser_hovers_without_clicking_and_keeps_each_strip(
    status_page: str,
) -> None:
    """Chromium on a local page whose status bar prints the height under the pointer: every
    strip is the bar's right part, one a point, nothing clicked; with the text reader installed
    the heights read back are the page's (the whole product path but the viewer itself)."""
    import io

    from PIL import Image

    from basis.capture.imagery_date import tesseract_path
    from basis.capture.playwright_browser import layout_of, playwright_factory

    settings = Settings(_env_file=None, env="test", capture_page_timeout_s=20)
    layout = layout_of(settings)
    points = [(720.0, 620.0), (100.0, 300.0), (700.0, 600.0), (1300.0, 1000.0)]
    async with playwright_factory(settings)() as browser:
        await browser.load(status_page)
        strips = await browser.pointer_strips(points, surfaces.strip_box(layout), 0.05)
        log = await browser._page.evaluate("window.log")  # type: ignore[attr-defined]
    assert len(strips) == 4 and log["clicks"] == 0 and log["moves"] >= 4
    for strip in strips:
        with Image.open(io.BytesIO(strip)) as image:
            assert image.size == (380, 28)
    tesseract = tesseract_path(None)
    if tesseract is None:
        pytest.skip("no text reader on this machine: the strips were checked, not read")
    assert surfaces.read_strips(strips, tesseract) == [254.0, 250.0, 254.0, 250.0]


def test_a_part_of_the_grid_takes_well_under_the_heartbeat_timeout() -> None:
    """Section 179's live run: a part of the grid, at the live viewer's 0.14 s a point and the
    reader's 0.06 s a strip, takes well under the capture activity's heartbeat timeout."""
    from basis.capture.workflow import CAPTURE_HEARTBEAT

    beat = CAPTURE_HEARTBEAT.total_seconds()
    # Even at twice the measured seconds, a part's pointer or its reading is under half of it.
    assert 2 * surfaces.CHUNK_POINTS * max(surfaces.POINT_S, surfaces.READ_S) <= beat / 2
    # The grid whole would not be (the defects): 51 x 51 points, by the pointer and the reader.
    assert 51 * 51 * surfaces.POINT_S > beat
    assert 51 * 51 * surfaces.READ_S * 1.5 > beat


async def test_a_derivation_that_fails_while_deciding_to_read_on_keeps_the_grid(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Section 179's live run lost a whole grid (13 minutes) when the derivation the runner
    asks whether to read further crashed. The grid read is kept, no band is read, the capture
    succeeds, and the failure is logged."""

    def broken(record: Any, pin: Any = None) -> tuple[str, ...]:
        raise ValueError("Points cannot contain NaN")

    monkeypatch.setattr(es, "cut_sides", broken)
    rig = Rig()
    with caplog.at_level("WARNING", logger="basis.capture.runner"):
        assert await rig.run() == Done(6)
    rec = rig.store.surfaces[rig.capture.id]
    assert (rec["points"], rec["read"]) == (2601, 2601)
    assert rounds(rig.browser) == [2601]
    assert rig.row.status == "succeeded" and rig.row.surface is True
    assert any(r.message == "surface sides unread" for r in caplog.records)


def test_the_largest_grid_fits_in_the_captures_bound_on_a_busy_machine() -> None:
    """Section 179: the grid grown to 21 m every way, at the busy machine's 0.33 s a point,
    with 15 minutes for the page load, the views and the ruler, is inside the capture's bound
    (which, at the 20 minutes it was, cut it and retried it from a new page load)."""
    from basis.capture.workflow import CAPTURE_TIMEOUT

    most = (2 * round(surfaces.MAX_HALF_M / surfaces.STEP_M) + 1) ** 2
    assert most == 5041
    need = most * surfaces.BUSY_POINT_S + 15 * 60
    assert need <= CAPTURE_TIMEOUT.total_seconds()
    assert need > 20 * 60  # the old bound
