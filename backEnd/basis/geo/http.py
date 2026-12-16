"""The HTTP client every public source is fetched through (EVAL_REPORT 101).

These are public government servers, so the client is polite and bounded:

* **one request at a time per host, at least ``host_interval_s`` apart** (1 s by default), across
  every coroutine of the process: an ``asyncio.Lock`` and the last request's start per host;
* **timeouts:** 10 s to connect, ``timeout_s`` (60 s) for the whole response;
* **retries with backoff:** a timeout, a connection error, HTTP 429 or 5xx is tried again up
  to ``retries`` more times, waiting ``2, 4, 8 ...`` s (times 0.5 to 1.5 at random), or the
  ``Retry-After`` the server sent when it is longer (capped at 120 s). Other 4xx are not retried:
  asking again would get the same answer;
* a plain ``User-Agent`` naming the client, and nothing that identifies a study or a person
  (only the coordinates the request needs).

Failures raise :class:`SourceError` with the ``BASIS-GEO-<nnn>`` code the gatherer records.

**A large body over several connections** (``get(connections=n)``, EVAL_REPORT 163). USGS's
download server sends a lidar tile at about 120 KB/s a connection, so a tile of tens of MB is
read in parts the way download managers do (HTTP range requests, RFC 9110 section 14), with the
care a public server is owed:

* the first request is the plain GET it always was, and it goes on reading from byte 0;
* a further connection is opened only ``connect_interval_s`` after the one before it, and only
  when the first answer names a length, ``Accept-Ranges: bytes``, no content coding and a strong
  validator (a strong ``ETag``, else a ``Last-Modified`` at least a minute before ``Date``:
  RFC 9110 sections 8.8.1 and 13.1.5). It asks for the second half of the largest stretch still
  unread (``Range``), on condition the file is the one the first answer described (``If-Range``);
* the stretch is handed over only when the answer is a ``206`` whose ``Content-Range`` is
  exactly the range asked, of the same total length, with the same ``ETag``. Anything else (a
  ``200``: the server does not honour ranges; another range; a coded body) is dropped unread
  and the connections already reading go on as they were: with one, that is the plain download;
* a ``429`` or ``503`` to a further connection is the server saying "not now" (EVAL_REPORT
  165): the connection is asked for again after the ``Retry-After`` the server sent (never
  sooner than ``connect_interval_s``; a ``Retry-After`` past :data:`MAX_RETRY_AFTER_S` ends the
  opening instead of being cut short), or with none after a wait that doubles from twice
  ``connect_interval_s``; after :data:`MAX_PART_REFUSALS` refusals no more are opened for that
  body. Every refusal is counted and the answer says so (``Fetched.throttled``,
  ``Fetched.refusals``);
* at most ``connections`` read at once: a connection that has read its stretch frees its
  place, and another may open (still ``connect_interval_s`` after the last one) for the second
  half of the largest stretch left; no body costs more than
  :data:`MAX_PART_REQUESTS_PER_CONNECTION` further requests a connection asked;
* an answer that shows the file changed while it was read (another ``ETag``; a ``200`` to a
  conditional range after a ``206`` was accepted) refuses the body
  (:data:`~basis.errors.codes.E.GEO_SOURCE_BAD_RESPONSE`): parts of two files are never joined;
* a part that fails or ends early cancels the others, and the whole request is retried as a
  failed one always was. The parts are written into one buffer the size of the body; nothing
  is written to disk.
"""

from __future__ import annotations

import asyncio
import contextlib
import email.utils
import itertools
import random
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

from basis.errors.codes import E

USER_AGENT: Final = "Basis-public-geo/1.0 (property records; polite client)"
MAX_RETRY_AFTER_S: Final = 120.0
RETRY_STATUSES: Final = frozenset({429, 500, 502, 503, 504})
#: What a server answers a connection it will not serve yet (RFC 6585 section 4; RFC 9110
#: section 15.6.4). To a further connection of a body read in parts: wait, then ask again.
THROTTLE_STATUSES: Final = frozenset({429, 503})
#: The refusals of further connections one body takes before it opens no more (EVAL_REPORT
#: 165): the read goes on over the connections it has.
MAX_PART_REFUSALS: Final = 3
#: The further requests one body may send, a connection asked: a bound on what the server is
#: asked whatever the speeds (EVAL_REPORT 165's model sends at most one more than asked).
MAX_PART_REQUESTS_PER_CONNECTION: Final = 2
#: The least time between two connections opened for one body (EVAL_REPORT 163.3: USGS's
#: download server refused the third of three requests 5 s apart and accepted six of six 15 s
#: apart).
CONNECT_INTERVAL_S: Final = 20.0
#: A stretch of a body is not split in two parts smaller than this: a further connection costs
#: the server a request, and at 120 KB/s a part this size is half a minute of one connection.
MIN_PART_BYTES: Final = 4_000_000
#: ``Last-Modified`` is a strong validator only when the answer's ``Date`` is this much later
#: (RFC 9110 section 8.8.2.2 asks for a second; RFC 7232, which it replaced, for a minute).
STRONG_DATE_AGE_S: Final = 60.0
_CONTENT_RANGE: Final = re.compile(r"bytes (\d+)-(\d+)/(\d+)", re.IGNORECASE)


class SourceError(RuntimeError):
    """A public source did not give a usable answer."""

    def __init__(
        self, code: str, detail: str, *, url: str | None = None, status: int | None = None
    ) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.url = url
        self.status = status


@dataclass(frozen=True, slots=True)
class Fetched:
    url: str
    status: int
    content_type: str
    content: bytes
    seconds: float
    attempts: int
    #: The most connections that read the body at one time (EVAL_REPORT 163); 1: one stream,
    #: as always.
    connections: int = 1
    #: The status (429 or 503) the server first refused a further connection with while this
    #: body was read in parts, where it did (EVAL_REPORT 165: the connection was asked for again
    #: after a wait, up to :data:`MAX_PART_REFUSALS` refusals).
    throttled: int | None = None
    #: Why a further connection was not used, in words; empty when every one asked for was.
    note: str = ""
    #: How many times the server answered 429 or 503 while this body was asked for over more
    #: than one connection (EVAL_REPORT 165): further connections refused, and the first
    #: request of an attempt refused, over every attempt. 0 with one connection.
    refusals: int = 0
    #: The connections that carried bytes of the body in all, a freed place taken again
    #: included (EVAL_REPORT 165); never fewer than ``connections``.
    opened: int = 1

    def json(self) -> Any:
        import json

        try:
            return json.loads(self.content)
        except ValueError as exc:
            raise SourceError(
                E.GEO_SOURCE_BAD_RESPONSE, "the answer is not JSON", url=self.url
            ) from exc


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def _http_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def range_validator(headers: Mapping[str, str]) -> str | None:
    """What a range request for the same file may carry in ``If-Range`` (RFC 9110 section
    13.1.5): the answer's entity tag when it is a strong one; with no entity tag, its
    ``Last-Modified`` when that is a strong validator (:data:`STRONG_DATE_AGE_S`). ``None``:
    the file cannot be asked for in parts safely (a weak tag is never sent, and never replaced
    by the date)."""
    tag = (headers.get("etag") or "").strip()
    if tag:
        strong = len(tag) >= 2 and tag.startswith('"') and tag.endswith('"')
        return tag if strong else None
    modified = headers.get("last-modified")
    then, now = _http_date(modified), _http_date(headers.get("date"))
    if modified is None or then is None or now is None:
        return None
    return modified.strip() if (now - then).total_seconds() >= STRONG_DATE_AGE_S else None


def _identity(headers: Mapping[str, str]) -> bool:
    return (headers.get("content-encoding") or "identity").strip().lower() == "identity"


def range_plan(response: httpx.Response) -> tuple[int, str] | None:
    """``(length, validator)`` when a ``200`` says its body may be asked for in parts: a stated
    length, ``Accept-Ranges: bytes``, no content coding (a coded body's offsets are not the
    file's) and a strong validator. ``None`` otherwise: the body is read as one stream."""
    headers = response.headers
    declared = (headers.get("content-length") or "").strip()
    units = [u.strip().lower() for u in (headers.get("accept-ranges") or "").split(",")]
    if response.status_code != 200 or not declared.isdigit() or "bytes" not in units:
        return None
    validator = range_validator(headers)
    if validator is None or not _identity(headers):
        return None
    return int(declared), validator


def part_fault(response: httpx.Response, first: int, last: int, total: int) -> str | None:
    """Why a ``206`` is not the part asked for (bytes ``first`` to ``last`` of ``total``), or
    ``None`` when it is: the range and the total it states, its length, and no content coding."""
    stated = _CONTENT_RANGE.fullmatch((response.headers.get("content-range") or "").strip())
    if stated is None or tuple(int(v) for v in stated.groups()) != (first, last, total):
        return f"a part's Content-Range is not bytes {first}-{last}/{total}"
    declared = response.headers.get("content-length")
    if declared is not None and declared.strip() != str(last - first + 1):
        return f"a part's length is not the {last - first + 1} bytes asked for"
    if not _identity(response.headers):
        return "a part came with a content coding"
    return None


@dataclass(slots=True)
class _Stretch:
    """One connection's share of a body: bytes ``start`` to ``end`` (inclusive), read up to
    ``cursor``. ``asked_end`` is the last byte its answer will send: a stretch cut short
    (``end`` before it) stops reading there and closes its connection."""

    start: int
    end: int
    cursor: int
    asked_end: int

    def left(self) -> int:
        return self.end + 1 - self.cursor


@dataclass(slots=True)
class _Parts:
    """How one body was read (what :class:`Fetched` reports)."""

    connections: int = 1  # the most reading at once
    throttled: int | None = None
    note: str = ""
    refusals: int = 0
    opened: int = 1  # every connection that carried bytes


def refusal_wait(
    refusals: int, retry_after: float | None, connect_interval_s: float, jitter: float
) -> float | None:
    """How long to wait before a further connection is asked for again after the server
    refused it for the ``refusals``-th time (EVAL_REPORT 165), or ``None``: ask no more.

    The ``Retry-After`` the server sent is honoured (RFC 6585 section 4, RFC 9110 section
    10.2.3: how long the client "ought to wait before making a follow-up request"), never
    shorter than ``connect_interval_s``; one past :data:`MAX_RETRY_AFTER_S` ends the opening,
    since asking sooner would disregard it. With none, the wait doubles from twice the interval
    (curl's ``--retry`` doubles its wait; aria2's ``--retry-wait`` is a fixed one), times 1 to
    1.5 at random (``jitter`` in 0 to 1) so that two clients refused together do not ask again
    together. After :data:`MAX_PART_REFUSALS` refusals: none."""
    if refusals >= MAX_PART_REFUSALS:
        return None
    if retry_after is not None:
        return None if retry_after > MAX_RETRY_AFTER_S else max(retry_after, connect_interval_s)
    return connect_interval_s * 2.0**refusals * (1.0 + 0.5 * jitter)


@dataclass
class PoliteClient:
    """See the module docstring. ``sleep`` and ``clock`` are injectable so the tests run
    without waiting."""

    host_interval_s: float = 1.0
    timeout_s: float = 60.0
    retries: int = 3
    transport: httpx.AsyncBaseTransport | None = None
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], float] = time.monotonic
    jitter: Callable[[], float] = random.random
    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    _last: dict[str, float] = field(default_factory=dict)
    _client: httpx.AsyncClient | None = None
    requests: int = 0

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self.transport,
                timeout=httpx.Timeout(self.timeout_s, connect=min(10.0, self.timeout_s)),
                headers={"User-Agent": USER_AGENT},
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _turn(self, host: str) -> None:
        wait = self._last.get(host, -1e18) + self.host_interval_s - self.clock()
        if wait > 0:
            await self.sleep(wait)
        self._last[host] = self.clock()

    async def get(
        self,
        url: str,
        params: Mapping[str, str | int | float] | None = None,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
        progress: Callable[[int], None] | None = None,
        connections: int = 1,
        connect_interval_s: float | None = None,
        min_part_bytes: int | None = None,
    ) -> Fetched:
        """One GET, retried as the module says. ``max_bytes`` (EVAL_REPORT 155) streams the body
        and stops as soon as it would pass that many bytes (or the server says it will), with
        :data:`~basis.errors.codes.E.GEO_SOURCE_TOO_LARGE`, never retried; ``progress`` is
        called with the bytes received so far after each chunk of a streamed body (a long
        download's heartbeat). With neither, the request is the plain one it always was.
        ``connections`` above 1 (EVAL_REPORT 163) reads the body over up to that many
        connections where the server proves it serves ranges of it (the module docstring); 1 is
        the request it always was. A further connection refused with 429 or 503 is asked for
        again after a wait (:func:`refusal_wait`); once the server has answered 429 or 503, a
        retry of the whole request is one stream. ``connect_interval_s`` and ``min_part_bytes``
        default to
        :data:`CONNECT_INTERVAL_S` and :data:`MIN_PART_BYTES`."""
        interval = CONNECT_INTERVAL_S if connect_interval_s is None else connect_interval_s
        least = MIN_PART_BYTES if min_part_bytes is None else min_part_bytes
        host = urlsplit(url).netloc.lower()
        lock = self._locks.setdefault(host, asyncio.Lock())
        attempt = 0
        started = self.clock()
        throttled: int | None = None
        refused = 0  # refusals of the attempts before this one (connections above 1)
        while True:
            attempt += 1
            async with lock:
                await self._turn(host)
                self.requests += 1
                parts = _Parts()
                try:
                    if connections > 1 and throttled is None:
                        response = await self._in_parts(
                            url,
                            params,
                            headers,
                            max_bytes,
                            progress,
                            parts,
                            connections=connections,
                            connect_interval_s=interval,
                            min_part_bytes=max(1, least),
                        )
                    elif max_bytes is None and progress is None and connections <= 1:
                        response = await self._http().get(url, params=params, headers=headers)
                    else:
                        response = await self._streamed(url, params, headers, max_bytes, progress)
                except httpx.TimeoutException as exc:
                    throttled = parts.throttled if throttled is None else throttled
                    refused += parts.refusals
                    error: SourceError | None = SourceError(
                        E.GEO_SOURCE_TIMEOUT, f"no answer within {self.timeout_s:g} s", url=url
                    )
                    retry_after = None
                    cause: Exception = exc
                except httpx.HTTPError as exc:
                    throttled = parts.throttled if throttled is None else throttled
                    refused += parts.refusals
                    error = SourceError(
                        E.GEO_SOURCE_HTTP, f"connection failed: {type(exc).__name__}", url=url
                    )
                    retry_after = None
                    cause = exc
                else:
                    if response.status_code < 400:
                        return Fetched(
                            url=str(response.url),
                            status=response.status_code,
                            content_type=response.headers.get("content-type", ""),
                            content=response.content,
                            seconds=self.clock() - started,
                            attempts=attempt,
                            connections=parts.connections,
                            throttled=parts.throttled if throttled is None else throttled,
                            note=parts.note,
                            refusals=refused + parts.refusals,
                            opened=parts.opened,
                        )
                    error = SourceError(
                        E.GEO_SOURCE_HTTP,
                        f"HTTP {response.status_code}",
                        url=url,
                        status=response.status_code,
                    )
                    cause = error
                    if response.status_code not in RETRY_STATUSES:
                        raise error
                    if connections > 1 and response.status_code in THROTTLE_STATUSES:
                        throttled = response.status_code if throttled is None else throttled
                        refused += 1
                    retry_after = _retry_after(response.headers.get("retry-after"))
            assert error is not None
            if attempt > self.retries:
                raise error from cause
            backoff = (2.0**attempt) * (0.5 + self.jitter())
            if retry_after is not None:
                backoff = max(backoff, min(retry_after, MAX_RETRY_AFTER_S))
            await self.sleep(backoff)

    async def _streamed(
        self,
        url: str,
        params: Mapping[str, str | int | float] | None,
        headers: Mapping[str, str] | None,
        max_bytes: int | None,
        progress: Callable[[int], None] | None,
    ) -> httpx.Response:
        """The response with its body read chunk by chunk, refused past ``max_bytes``."""
        too_large = SourceError(
            E.GEO_SOURCE_TOO_LARGE, f"the answer is over {max_bytes} bytes", url=url
        )
        async with self._http().stream("GET", url, params=params, headers=headers) as response:
            if response.status_code >= 400:
                await response.aread()
                return response
            return await self._drained(response, max_bytes, progress, too_large)

    @staticmethod
    async def _drained(
        response: httpx.Response,
        max_bytes: int | None,
        progress: Callable[[int], None] | None,
        too_large: SourceError,
    ) -> httpx.Response:
        """An open response read to its end as one stream, refused past ``max_bytes``."""
        declared = response.headers.get("content-length")
        if max_bytes is not None and declared is not None and declared.isdigit():
            if int(declared) > max_bytes:
                raise too_large
        chunks: list[bytes] = []
        received = 0
        async for chunk in response.aiter_bytes():
            received += len(chunk)
            if max_bytes is not None and received > max_bytes:
                raise too_large
            chunks.append(chunk)
            if progress is not None:
                progress(received)
        return PoliteClient._copy(response, b"".join(chunks))

    @staticmethod
    def _copy(response: httpx.Response, body: bytes) -> httpx.Response:
        # The body is already decoded: the copy must not name an encoding to undo.
        kept = {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        }
        return httpx.Response(
            response.status_code, headers=kept, content=body, request=response.request
        )

    async def _in_parts(
        self,
        url: str,
        params: Mapping[str, str | int | float] | None,
        headers: Mapping[str, str] | None,
        max_bytes: int | None,
        progress: Callable[[int], None] | None,
        parts: _Parts,
        *,
        connections: int,
        connect_interval_s: float,
        min_part_bytes: int,
    ) -> httpx.Response:
        """The response with its body read over up to ``connections`` connections (the module
        docstring); ``parts`` is told how it was read. The first request is
        :meth:`_streamed`'s; where its answer does not allow parts, so is everything after it."""
        too_large = SourceError(
            E.GEO_SOURCE_TOO_LARGE, f"the answer is over {max_bytes} bytes", url=url
        )
        http = self._http()
        host = urlsplit(url).netloc.lower()
        async with http.stream("GET", url, params=params, headers=headers) as response:
            if response.status_code >= 400:
                await response.aread()
                return response
            plan = range_plan(response)
            if plan is None or plan[0] < 2 * min_part_bytes:
                return await self._drained(response, max_bytes, progress, too_large)
            total, validator = plan
            if max_bytes is not None and total > max_bytes:
                raise too_large
            tag = validator if validator.startswith('"') else None
            buffer = await asyncio.to_thread(bytearray, total)
            view = memoryview(buffer)
            first = _Stretch(0, total - 1, 0, total - 1)
            stretches = [first]
            received = 0
            # The connections reading now, and an event set whenever one has finished (read
            # its stretch, been closed at its cut, or failed): its place is free.
            live = 1
            freed = asyncio.Event()

            async def read(source: httpx.Response, stretch: _Stretch) -> None:
                nonlocal received, live
                try:
                    async for chunk in source.aiter_bytes():
                        take = min(len(chunk), stretch.left())
                        if take > 0:
                            view[stretch.cursor : stretch.cursor + take] = chunk[:take]
                            stretch.cursor += take
                            received += take
                            if progress is not None:
                                progress(received)
                        if stretch.left() <= 0 and stretch.end != stretch.asked_end:
                            # Cut short: the rest of this answer is another connection's, so
                            # the server is not left sending it.
                            await source.aclose()
                            return
                    if stretch.left() > 0:
                        raise httpx.RemoteProtocolError(
                            f"the body ended {stretch.left()} bytes early", request=source.request
                        )
                finally:
                    live -= 1
                    freed.set()

            async def read_part(
                held: contextlib.AsyncExitStack, source: httpx.Response, stretch: _Stretch
            ) -> None:
                async with held:
                    await read(source, stretch)

            running: set[asyncio.Task[None]] = set()

            async def open_more() -> None:
                """One further connection at a time, ``connect_interval_s`` or more apart, each
                for the second half of the largest stretch still unread, whenever fewer than
                ``connections`` are reading (a connection that has read its stretch frees its
                place). A refused one is asked for again after :func:`refusal_wait`. It stops
                when the largest stretch is too small to split, the refusals or the further
                requests a body may send run out, or an answer is not usable."""
                nonlocal live
                wait = connect_interval_s
                asks = 0
                while True:
                    await self.sleep(wait)
                    wait = connect_interval_s
                    while live >= connections:
                        freed.clear()
                        await freed.wait()
                    await self._turn(host)
                    largest = max(stretches, key=_Stretch.left)
                    if largest.left() < 2 * min_part_bytes:
                        return
                    if asks >= MAX_PART_REQUESTS_PER_CONNECTION * connections:
                        parts.note = f"{asks} further requests sent for this body: no more"
                        return
                    asks += 1
                    start, last = largest.cursor + largest.left() // 2, largest.end
                    asked = {
                        **(headers or {}),
                        "Range": f"bytes={start}-{last}",
                        "If-Range": validator,
                        "Accept-Encoding": "identity",
                    }
                    async with contextlib.AsyncExitStack() as held:
                        self.requests += 1
                        try:
                            answer = await held.enter_async_context(
                                http.stream("GET", url, params=params, headers=asked)
                            )
                        except httpx.HTTPError as exc:
                            parts.note = f"a further connection failed: {type(exc).__name__}"
                            return
                        status = answer.status_code
                        if status in THROTTLE_STATUSES:
                            if parts.throttled is None:
                                parts.throttled = status
                            parts.refusals += 1
                            then = refusal_wait(
                                parts.refusals,
                                _retry_after(answer.headers.get("retry-after")),
                                connect_interval_s,
                                self.jitter(),
                            )
                            times = f"HTTP {status} to a further connection ({parts.refusals})"
                            if then is None:
                                parts.note = f"{times}: no more opened"
                                return
                            parts.note = f"{times}: asked again after {then:.0f} s"
                            wait = then
                            continue
                        changed = SourceError(
                            E.GEO_SOURCE_BAD_RESPONSE,
                            "the file changed while it was read in parts",
                            url=url,
                            status=status,
                        )
                        if status == 200 and parts.connections > 1:
                            raise changed  # ranges were served: this is another file
                        if status != 206:
                            parts.note = f"HTTP {status} to a range request"
                            return
                        theirs = (answer.headers.get("etag") or "").strip()
                        if tag is not None and theirs and theirs != tag:
                            raise changed
                        if tag is not None and not theirs:
                            parts.note = "a part came without the file's entity tag"
                            return
                        dated = (answer.headers.get("last-modified") or "").strip()
                        if tag is None and dated and dated != validator:
                            raise changed
                        fault = part_fault(answer, start, last, total)
                        if fault is not None:
                            parts.note = fault
                            return
                        if largest.cursor >= start or largest.end != last:
                            parts.note = "a part was read before its connection opened"
                            return
                        largest.end = start - 1
                        stretch = _Stretch(start, last, start, last)
                        stretches.append(stretch)
                        parts.opened += 1
                        live += 1
                        parts.connections = max(parts.connections, live)
                        running.add(asyncio.create_task(read_part(held.pop_all(), answer, stretch)))

            opening = asyncio.create_task(open_more())
            running.update({asyncio.create_task(read(response, first)), opening})
            try:
                while any(s.left() > 0 for s in stretches):
                    done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        running.discard(task)
                        task.result()  # a part's failure, or a changed file, ends them all
                    if not running:
                        break
            finally:
                for task in running:
                    task.cancel()
                await asyncio.gather(*running, return_exceptions=True)
                view.release()
            stretches.sort(key=lambda s: s.start)
            whole = (
                stretches[0].start == 0
                and stretches[-1].end == total - 1
                and all(s.left() == 0 for s in stretches)
                and all(a.end + 1 == b.start for a, b in itertools.pairwise(stretches))
            )
            if not whole or received != total:
                raise SourceError(
                    E.GEO_SOURCE_BAD_RESPONSE, "the parts read do not make the file", url=url
                )
            body = await asyncio.to_thread(bytes, buffer)
            return self._copy(response, body)
