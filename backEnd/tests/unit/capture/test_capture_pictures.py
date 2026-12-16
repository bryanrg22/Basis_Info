"""A capture's pictures (EVAL_REPORT 170, ``STEP_PICTURES``): the full screenshot of every
view as the viewer showed it (its panels and status bar), the clean crop and the status strip
indexed where the capture stored them, the measure tool's line on screen, and the evidence
page of a signal.

A scripted browser and in-memory storage (``capturetest_support``); no Chromium. What is
protected: each picture row names a file whose bytes hash to the row's sha256; the full
screenshot is the screenshot before any crop (the crop is a band of it); an uncropped view is
not stored twice; a browser that took no ruler screenshot leaves a missing row, never a saved
one; pictures off leave the capture exactly as before.
"""

from __future__ import annotations

import hashlib
import io
import random
import uuid
from typing import Any

from capturetest_support import Clock, FakeBrowser, MemoryStorage, factory, failed_page
from PIL import Image

from basis.capture.frame import Layout
from basis.capture.governor import GovernorConfig
from basis.capture.runner import CaptureOptions, CaptureRunner, Done, Waiting
from basis.capture.store import MemoryCaptureStore, PinRow
from basis.errors.codes import E
from basis.pictures import MemoryPictureSink, Pictures

BUCKET = "bucket"
STUDY = uuid.UUID("00000000-0000-4000-8000-000000000170")
MARGIN = 60


def address_pin() -> PinRow:
    return PinRow(STUDY, "1 Main St, Anytown, IA", None, None, "engineer", 1)


class Rig:
    def __init__(
        self, browser: FakeBrowser | None = None, *, on: bool = True, **options: Any
    ) -> None:
        self.store = MemoryCaptureStore()
        self.storage = MemoryStorage()
        self.clock = Clock()
        self.browser = browser or FakeBrowser()
        self.capture = self.store.add_capture(STUDY, address_pin())
        self.options = CaptureOptions(**options)
        self.sink = MemoryPictureSink()
        self.pictures = Pictures(self.storage, self.sink, enabled=on)  # type: ignore[arg-type]

    async def run(self) -> object:
        runner = CaptureRunner(
            self.store,
            self.storage,  # type: ignore[arg-type]
            BUCKET,
            factory(self.browser),  # type: ignore[arg-type]
            config=GovernorConfig(),
            holder="w1",
            settle_s=0,
            source_text="Aerial imagery",
            clock=self.clock,
            sleep=self.clock.sleep,
            rng=random.Random(7),
            options=self.options,
            pictures=self.pictures,
        )
        return await runner.run(self.capture.id)

    def matches(self) -> None:
        """Every saved row's file is in storage and hashes to the row's sha256."""
        for row in self.sink.saved():
            assert row.uri is not None and row.uri in self.storage.objects, row.label
            data, content_type = self.storage.objects[row.uri]
            assert hashlib.sha256(data).hexdigest() == row.sha256, row.label
            assert len(data) == row.bytes and content_type == row.content_type


def size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as image:
        return image.size


async def test_a_cropped_capture_keeps_each_full_screenshot_and_indexes_the_crop() -> None:
    rig = Rig(FakeBrowser(height=900 + 2 * MARGIN), layout=Layout(margin=MARGIN))
    assert await rig.run() == Done(6)
    labels = [v.label for v in rig.store.views]
    full = {r.label: r for r in rig.sink.saved() if r.label.endswith(".full")}
    crops = {r.label: r for r in rig.sink.saved() if r.label in labels}
    assert set(full) == {f"{label}.full" for label in labels}
    assert set(crops) == set(labels)
    for label in labels:
        screenshot = rig.storage.objects[full[f"{label}.full"].uri or ""][0]
        view = rig.storage.objects[crops[label].uri or ""][0]
        assert size(screenshot) == (1440, 900 + 2 * MARGIN)
        assert size(view) == (1440, 900)
        # The crop is the screenshot's band between the margins.
        with Image.open(io.BytesIO(screenshot)) as image:
            band = image.crop((0, MARGIN, 1440, MARGIN + 900)).convert("RGB")
        with Image.open(io.BytesIO(view)) as image:
            assert band.tobytes() == image.convert("RGB").tobytes()
        # The crop's row is the view's own row: the same file and hash.
        [stored] = [v for v in rig.store.views if v.label == label]
        assert crops[label].uri == stored.uri and crops[label].sha256 == stored.sha256
    rig.matches()
    assert rig.sink.missing() == []


async def test_an_uncropped_view_is_indexed_once_and_never_stored_twice() -> None:
    rig = Rig()
    assert await rig.run() == Done(6)
    assert [r.label for r in rig.sink.rows] == [v.label for v in rig.store.views]
    assert not [u for u in rig.storage.objects if u.endswith(".full.png")]
    for row in rig.sink.rows:
        assert (row.detail or {})["what_else"].startswith("the view is the full screenshot")
    rig.matches()


async def test_the_ruler_screenshot_is_kept_with_its_reading() -> None:
    rig = Rig(FakeBrowser(terrain=246.44), terrain_altitude=True)
    assert await rig.run() == Done(6)
    [ruler] = [r for r in rig.sink.rows if r.step == "ruler"]
    assert ruler.status == "saved" and ruler.uri is not None
    assert ruler.uri.endswith("/ruler/terrain.png")
    assert rig.storage.objects[ruler.uri][0] == rig.browser.ruler_png
    assert (ruler.detail or {})["elevation_m"] == 246.44
    rig.matches()


async def test_no_ruler_screenshot_is_a_missing_row_never_a_saved_one() -> None:
    rig = Rig(FakeBrowser(terrain=None, ruler_png=None), terrain_altitude=True)
    assert await rig.run() == Done(6)
    [ruler] = [r for r in rig.sink.rows if r.step == "ruler"]
    assert ruler.status == "missing" and ruler.code == E.PICTURE_INPUT_MISSING
    assert not [u for u in rig.storage.objects if "/ruler/" in u]


async def test_a_ruler_screenshot_that_raises_never_fails_the_capture() -> None:
    rig = Rig(FakeBrowser(terrain=246.44, ruler_png=RuntimeError("planted")), terrain_altitude=True)
    assert await rig.run() == Done(6)
    [ruler] = [r for r in rig.sink.rows if r.step == "ruler"]
    assert ruler.status == "missing" and "planted" in (ruler.detail or {})["error"]


async def test_the_evidence_page_of_a_signal_is_indexed() -> None:
    from capturetest_support import PLACE

    sorry = failed_page("https://www.google.com/sorry/index?continue=x", 429)
    rig = Rig(FakeBrowser(on_load={0: sorry}, landing=PLACE))
    assert isinstance(await rig.run(), Waiting)
    [page] = [r for r in rig.sink.rows if r.step == "evidence"]
    assert page.status == "saved" and (page.uri or "").endswith("/page.png")
    rig.matches()


async def test_off_the_capture_is_the_one_before() -> None:
    on = Rig(FakeBrowser(height=900 + 2 * MARGIN), layout=Layout(margin=MARGIN))
    off = Rig(FakeBrowser(height=900 + 2 * MARGIN), on=False, layout=Layout(margin=MARGIN))
    assert await on.run() == await off.run() == Done(6)
    assert off.sink.rows == []

    def names(rig: Rig) -> set[str]:
        return {u.rsplit("/", 1)[-1] for u in rig.storage.objects}

    extra = names(on) - names(off)
    # The only files pictures add are the full screenshots.
    assert extra and all(u.endswith(".full.png") for u in extra)
    assert [(v.label, v.sha256) for v in on.store.views] == [
        (v.label, v.sha256) for v in off.store.views
    ]
