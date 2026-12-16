"""The browser the runner drives, as a protocol, so the runner's every path can be tested with
a scripted fake (``tests/unit/capture/fakes.py``) and run for real with Playwright
(:mod:`basis.capture.playwright_browser`).

``load`` opens an address (a page load: counted against the load caps); ``move`` changes the
address of the open page without loading it (``history.pushState`` and a ``popstate`` event,
which the viewer follows: EVAL_REPORT 98), counted against the move cap. Both return what the
page looks like afterwards (:class:`~basis.capture.signals.PageRecord`), with the failed
responses since the previous call, so the runner can check for a block after every
navigation. A browser that died raises :class:`BrowserCrashed`; one that took too long raises
``TimeoutError``.

``history_on`` and ``history_older`` press the viewer's own history controls (EVAL_REPORT 99):
each fetches imagery of another date for the same camera, so the runner counts it as a camera
move (governor, spacing, block check) like a ``move``. They answer the page afterwards, or
None when the control is not there (no history control; no older date: the arrow is
disabled at the oldest date).

``terrain_m`` draws a short line across the view's centre with the viewer's measure tool and
reads the terrain height the tool reports (EVAL_REPORT 129.3); counted as a camera move too.
Before the tool is closed it takes a screenshot with the line and the reading on screen, which
``ruler_screenshot`` hands over (EVAL_REPORT 170).

``pointer_strips`` moves the pointer to each point and keeps the status bar's right part there,
where the viewer prints the height of the surface under the pointer (EVAL_REPORT 176,
``CAPTURE_EARTH_SURFACE``). It moves no camera and loads nothing: the runner counts the camera
move that set the view up before it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Protocol

from basis.capture.signals import PageRecord


class BrowserCrashed(RuntimeError):
    """The browser or its page closed or crashed under the capture."""


class CaptureBrowser(Protocol):
    async def load(self, url: str) -> PageRecord: ...

    async def move(self, url: str) -> PageRecord: ...

    async def settle(self, seconds: float, *, dismiss: bool = True) -> None:
        """Wait for the imagery to stream and, with ``dismiss``, close whatever covers the
        view (never on the street-level page, whose Close leaves the panorama)."""
        ...

    async def history_on(self) -> PageRecord | None:
        """Switch the viewer's historical imagery on; None when it has no such control."""
        ...

    async def history_older(self) -> PageRecord | None:
        """Step to the next older date; None at the oldest date or without the control."""
        ...

    async def current(self) -> PageRecord:
        """The page as it is now, with its HTML (the evidence of a signal)."""
        ...

    async def screenshot(self) -> bytes:
        """The viewport as a PNG at one device pixel per CSS pixel."""
        ...

    async def imagery_date(self) -> str | None:
        """The date of the imagery as the page shows it, None when it shows none."""
        ...

    async def place_label(self) -> str | None:
        """The name and address of the place a search matched, when the page shows one."""
        ...

    async def pano_lookup(self, pano_id: str) -> bytes | None:
        """The answer to the page's own lookup of panorama ``pano_id`` (its position,
        elevation, date and depth map; EVAL_REPORT 145.2), as the page received it; None when
        the page made no such lookup or its answer was not a 200."""
        ...

    async def terrain_m(self) -> float | None:
        """The terrain's height in metres under the centre of the view, read with the viewer's
        own measure tool and the tool closed again; None when the tool or its reading is not
        there (EVAL_REPORT 129.3). It asks the viewer for an elevation: the runner counts it
        as a camera move."""
        ...

    async def ruler_screenshot(self) -> bytes | None:
        """The screenshot :meth:`terrain_m` took while the measure tool's line and its reading
        were on screen (EVAL_REPORT 170), once; None when it took none (no tool)."""
        ...

    async def pointer_strips(
        self, points: Sequence[tuple[float, float]], clip: Mapping[str, float], pause_s: float
    ) -> list[bytes]:
        """At each viewport point in turn, the pointer moved there, ``pause_s`` waited, and the
        ``clip`` of the viewport (the status bar's right part) as a PNG; the pointer back at the
        view's centre after (EVAL_REPORT 176)."""
        ...


BrowserFactory = Callable[[], AbstractAsyncContextManager[CaptureBrowser]]
