"""The browser keeps the answer to the page's own panorama lookup (EVAL_REPORT 145.7): a 200
lookup's body by its panorama, nothing for other responses or a failed one, and a body the page
has let go of is not kept. A fake page stands in for Playwright's: it records the handlers."""

from __future__ import annotations

import asyncio
from typing import Any

from basis.capture.playwright_browser import PlaywrightBrowser

PANO = "fUvhOXZciJOhTERy2VJqxQ"
LOOKUP = (
    "https://www.google.com/maps/photometa/v1?authuser=0&hl=en&gl=us&pb=!1m4!1smaps_sv.tactile"
    f"!11m2!2m1!1b1!2m2!1sen!2sus!3m3!1m2!1e2!2s{PANO}!4m61!1"
)


class _Page:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}

    def on(self, event: str, handler: Any) -> None:
        self.handlers[event] = handler


class _Response:
    def __init__(self, url: str, status: int, body: bytes | BaseException) -> None:
        self.url, self.status, self._body = url, status, body

    async def body(self) -> bytes:
        await asyncio.sleep(0)
        if isinstance(self._body, BaseException):
            raise self._body
        return self._body


async def test_a_lookup_answer_is_kept_by_its_panorama() -> None:
    page = _Page()
    browser = PlaywrightBrowser(page, timeout_s=1)
    page.handlers["response"](_Response(LOOKUP, 200, b")]}'\n[[1]]"))
    page.handlers["response"](_Response("https://www.google.com/maps/vt?x=1", 200, b"tile"))
    assert await browser.pano_lookup(PANO) == b")]}'\n[[1]]"
    assert await browser.pano_lookup("another-panorama-id") is None


async def test_a_failed_lookup_is_not_kept_and_is_recorded_as_failed() -> None:
    page = _Page()
    browser = PlaywrightBrowser(page, timeout_s=1)
    page.handlers["response"](_Response(LOOKUP, 500, b"error"))
    assert await browser.pano_lookup(PANO) is None
    assert [r.status for r in browser._drain()] == [500]


async def test_a_body_the_page_let_go_of_is_not_kept() -> None:
    from playwright.async_api import Error as PlaywrightError

    page = _Page()
    browser = PlaywrightBrowser(page, timeout_s=1)
    page.handlers["response"](
        _Response(LOOKUP, 200, PlaywrightError("Response body is unavailable"))
    )
    assert await browser.pano_lookup(PANO) is None
