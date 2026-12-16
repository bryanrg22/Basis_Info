"""basis.geo.http: one body read over several connections (EVAL_REPORT 163;
``PoliteClient.get(connections=n)``). A scripted range server (no network): ranges honoured and
not, every wrong answer to a range request, a file that changes while it is read, a part that
fails or ends early, the server refusing a connection, the cap, a deadline, and the same bytes
as one stream at every size and split; and ``connections=1`` is the request it always was."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest

from basis.errors.codes import E
from basis.geo import http as h
from basis.geo.http import PoliteClient, SourceError

URL = "https://tiles.test/LAZ/t.laz"
TAG = '"v1"'
DATE = "Tue, 15 Dec 2026 12:00:00 GMT"
OLD = "Wed, 01 Apr 2026 20:22:15 GMT"


def body_of(size: int) -> bytes:
    """Bytes that differ at every offset a split could land on."""
    out = bytearray()
    block = 0
    while len(out) < size:
        out += hashlib.sha256(block.to_bytes(8, "big")).digest()
        block += 1
    return bytes(out[:size])


class Stream(httpx.AsyncByteStream):
    """A body sent ``chunk`` bytes a loop turn. ``fail_after``: the connection breaks once
    that many bytes are sent; ``stop_after``: it ends there with no error (a short body);
    ``gate``: nothing is sent past ``hold_after`` bytes until the event is set."""

    def __init__(
        self,
        data: bytes,
        chunk: int,
        *,
        fail_after: int | None = None,
        stop_after: int | None = None,
        hold_after: int | None = None,
        gate: asyncio.Event | None = None,
        on_sent: Callable[[int], None] | None = None,
        server: Server | None = None,
    ) -> None:
        self.data, self.chunk = data, max(1, chunk)
        self.fail_after, self.stop_after = fail_after, stop_after
        self.hold_after, self.gate, self.on_sent = hold_after, gate, on_sent
        self.server = server
        self.sent = 0
        self.closed = False
        self.sending = False
        self.done = False  # every byte of the answer was sent

    def _ended(self) -> None:
        if self.sending and self.server is not None:
            self.server.live -= 1
        self.sending = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self.server is not None and not self.sending:
            self.sending = True
            self.server.live += 1
            self.server.most_live = max(self.server.most_live, self.server.live)
        try:
            for i in range(0, len(self.data), self.chunk):
                if self.gate is not None and self.hold_after is not None and i >= self.hold_after:
                    await self.gate.wait()
                if self.fail_after is not None and i >= self.fail_after:
                    raise httpx.ReadError("the connection broke")
                if self.stop_after is not None and i >= self.stop_after:
                    return
                piece = self.data[i : i + self.chunk]
                self.sent += len(piece)
                if self.on_sent is not None:
                    self.on_sent(self.sent)
                yield piece
                await asyncio.sleep(0)
            self.done = True
        finally:
            self._ended()

    async def aclose(self) -> None:
        self.closed = True
        self._ended()


Answer = Callable[[httpx.Request, "Server"], httpx.Response | Awaitable[httpx.Response]]


class Server(httpx.AsyncBaseTransport):
    """One file behind a server that serves ranges of it as nginx does. ``answers`` replaces
    the answer to the request of that ordinal (0 is the first)."""

    def __init__(
        self,
        body: bytes,
        *,
        chunk: int = 997,
        tag: str | None = TAG,
        ranges: bool = True,
        headers: dict[str, str] | None = None,
        length: bool = True,
    ) -> None:
        self.body, self.chunk, self.tag, self.ranges = body, chunk, tag, ranges
        self.extra = {"accept-ranges": "bytes", "date": DATE, "last-modified": OLD}
        self.extra.update(headers or {})
        self.length = length
        self.requests: list[httpx.Request] = []
        self.streams: list[Stream] = []
        self.answers: dict[int, Answer] = {}
        self.stream_options: dict[int, dict[str, Any]] = {}
        self.live = 0  # answers being sent now
        self.most_live = 0  # the most sent at one time

    def base_headers(self) -> dict[str, str]:
        out = dict(self.extra)
        if self.tag is not None:
            out["etag"] = self.tag
        return out

    def stream(self, data: bytes, ordinal: int) -> Stream:
        made = Stream(data, self.chunk, server=self, **self.stream_options.get(ordinal, {}))
        self.streams.append(made)
        return made

    def whole(self, request: httpx.Request, ordinal: int) -> httpx.Response:
        headers = self.base_headers()
        if self.length:
            headers["content-length"] = str(len(self.body))
        return httpx.Response(
            200, headers=headers, stream=self.stream(self.body, ordinal), request=request
        )

    def part(
        self,
        request: httpx.Request,
        ordinal: int,
        *,
        content_range: str | None = None,
        tag: str | None = None,
        length: str | None = None,
        more: dict[str, str] | None = None,
    ) -> httpx.Response:
        found = re.fullmatch(r"bytes=(\d+)-(\d+)", request.headers["range"])
        assert found is not None
        first, last = int(found.group(1)), int(found.group(2))
        data = self.body[first : last + 1]
        headers = self.base_headers()
        headers["content-range"] = content_range or f"bytes {first}-{last}/{len(self.body)}"
        headers["content-length"] = length or str(len(data))
        if tag is not None:
            headers["etag"] = tag
        headers.update(more or {})
        return httpx.Response(
            206, headers=headers, stream=self.stream(data, ordinal), request=request
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        ordinal = len(self.requests)
        self.requests.append(request)
        if ordinal in self.answers:
            made = self.answers[ordinal](request, self)
            return await made if asyncio.iscoroutine(made) else made  # type: ignore[return-value]
        condition = request.headers.get("if-range")
        if "range" in request.headers and self.ranges and condition in (None, self.tag, OLD):
            return self.part(request, ordinal)
        return self.whole(request, ordinal)

    # what the tests read back
    def ranges_asked(self) -> list[tuple[int, int]]:
        out = []
        for r in self.requests:
            found = re.fullmatch(r"bytes=(\d+)-(\d+)", r.headers.get("range", ""))
            if found is not None:
                out.append((int(found.group(1)), int(found.group(2))))
        return out


def turns(n: int) -> Callable[[float], Awaitable[None]]:
    """A sleep that lets every stream send ``n`` chunks, whatever the seconds asked."""

    async def sleep(_s: float) -> None:
        for _ in range(n):
            await asyncio.sleep(0)

    return sleep


def client(server: Server, *, wait: int = 0, **kw: Any) -> PoliteClient:
    return PoliteClient(transport=server, sleep=turns(wait), host_interval_s=0, **kw)


async def read(server: Server, connections: int, *, wait: int = 0, **kw: Any) -> h.Fetched:
    polite = client(server, wait=wait, **{k: kw.pop(k) for k in ("retries",) if k in kw})
    try:
        return await polite.get(
            URL, max_bytes=10**9, connections=connections, min_part_bytes=1, **kw
        )
    finally:
        await polite.aclose()


# ------------------------------------------------------------------ ranges honoured


async def test_a_body_is_read_over_the_connections_asked_and_is_the_same_bytes() -> None:
    body = body_of(40_000)
    server = Server(body)
    seen: list[int] = []
    got = await read(server, 4, progress=seen.append)
    assert got.content == body and got.status == 200 and got.attempts == 1
    assert (got.connections, got.throttled, got.note) == (4, None, "")
    first, *more = server.requests
    # the first request is the plain one: nothing of a range in it
    assert not {"range", "if-range"} & set(first.headers)
    assert len(more) == 3
    for request in more:  # each further one: a range, on condition it is the same file
        assert request.headers["if-range"] == TAG
        assert request.headers["accept-encoding"] == "identity"
        assert re.fullmatch(r"bytes=\d+-\d+", request.headers["range"])
    # opened before a byte was read: the second half, then the second half of each half, so
    # four equal stretches (the first range was cut at 30,000 when the fourth took over)
    assert server.ranges_asked() == [(20_000, 39_999), (10_000, 19_999), (30_000, 39_999)]
    # a cut stream is closed within a chunk of its cut, not left sending the rest
    assert all(10_000 <= s.sent < 10_000 + s.chunk for s in server.streams)
    assert seen == sorted(seen) and seen[-1] == len(body)  # the heartbeat saw every byte
    assert all(s.closed for s in server.streams)


@pytest.mark.parametrize("size", [1, 2, 3, 7, 8, 9, 1000, 1001, 4097, 65_537])
@pytest.mark.parametrize("connections", [2, 3, 8])
async def test_the_same_bytes_as_one_stream_at_every_size_and_split(
    size: int, connections: int
) -> None:
    """A size smaller than the connections, one they do not divide, and connections opened
    at every moment of the first stream (``wait``) and at every chunk size."""
    body = body_of(size)
    for chunk in (1, 3, 997):
        for wait in (0, 1, 2, 5, 40):
            if size / chunk > 5000:
                continue  # a byte a turn of a large body: nothing a smaller one does not show
            server = Server(body, chunk=chunk)
            got = await read(server, connections, wait=wait)
            assert got.content == body, (size, connections, chunk, wait)
            assert 1 <= got.connections <= min(connections, max(1, size))
            # never more than asked at once, and a bounded number of requests in all
            assert server.most_live <= connections and got.opened >= got.connections
            assert len(server.requests) <= 1 + h.MAX_PART_REQUESTS_PER_CONNECTION * connections
            assert all(s.closed for s in server.streams)


async def test_a_cut_stream_is_closed_at_its_cut_not_when_the_body_is_done() -> None:
    """The barrier: the second connection is held by the server until the first stream has
    been closed, or the test gives up waiting for that."""
    body = body_of(30_000)
    server = Server(body)
    held = asyncio.Event()
    server.stream_options[1] = {"hold_after": 2_000, "gate": held}
    closed_while_the_other_read: list[bool] = []

    async def release() -> None:
        for _ in range(2_000):
            if server.streams and server.streams[0].closed:
                break
            await asyncio.sleep(0)
        closed_while_the_other_read.append(server.streams[0].closed)
        held.set()

    releasing = asyncio.create_task(release())
    got = await read(server, 2)
    await releasing
    assert got.content == body and got.connections == 2
    assert closed_while_the_other_read == [True]
    assert server.streams[0].sent < 15_000 + server.chunk  # and the rest was never sent


async def test_connections_open_one_at_a_time_each_after_the_interval() -> None:
    body = body_of(30_000)
    server = Server(body)
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    polite = PoliteClient(transport=server, sleep=sleep, host_interval_s=0)
    got = await polite.get(URL, max_bytes=10**9, connections=3, min_part_bytes=1)
    assert got.content == body and got.connections == 3
    # one wait before every further request (a freed place taken again included), all of them
    # the interval: never two requests closer together
    further = len(server.requests) - 1
    assert further >= 2 and slept[:further] == [h.CONNECT_INTERVAL_S] * further
    assert set(slept) == {h.CONNECT_INTERVAL_S} and h.CONNECT_INTERVAL_S >= 15
    slept.clear()
    before = len(server.requests)
    got = await polite.get(
        URL, max_bytes=10**9, connections=3, min_part_bytes=1, connect_interval_s=7.5
    )
    assert set(slept) == {7.5} and len(slept) >= len(server.requests) - before - 1


async def test_a_stretch_too_small_to_split_is_left_to_its_connection() -> None:
    body = body_of(10_000)
    server = Server(body)
    polite = client(server)
    got = await polite.get(URL, max_bytes=10**9, connections=8, min_part_bytes=2_500)
    # 10,000 in two, then each 5,000 in two; a 2,500 stretch is not split again
    assert got.content == body and got.connections == 4 and len(server.requests) == 4
    small = Server(body)
    got = await client(small).get(URL, max_bytes=10**9, connections=8, min_part_bytes=5_001)
    assert got.content == body and got.connections == 1 and len(small.requests) == 1
    # the default: a body under 8 MB is one stream
    assert h.MIN_PART_BYTES == 4_000_000
    plain = Server(body)
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    polite = PoliteClient(transport=plain, sleep=sleep, host_interval_s=0)
    got = await polite.get(URL, max_bytes=10**9, connections=8)
    assert got.content == body and len(plain.requests) == 1
    assert slept == []  # read as the one stream it is: nothing waits to open a connection


# ------------------------------------------------------------------ one connection: as before


async def test_one_connection_is_the_request_it_always_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def never(*_a: Any, **_kw: Any) -> httpx.Response:
        raise AssertionError("one connection is not read by the code that reads in parts")

    monkeypatch.setattr(PoliteClient, "_in_parts", never)
    body = body_of(20_000)
    for extra in ({}, {"max_bytes": 10**9}, {"max_bytes": 10**9, "progress": lambda _n: None}):
        before, after = Server(body), Server(body)
        was = await client(before).get(URL, **extra)
        now = await client(after).get(URL, connections=1, **extra)
        assert was.content == now.content == body
        assert (was.status, was.content_type, was.attempts) == (
            now.status,
            now.content_type,
            now.attempts,
        )
        assert (now.connections, now.throttled, now.note) == (1, None, "")
        assert (now.refusals, now.opened) == (was.refusals, was.opened) == (0, 1)
        assert len(before.requests) == len(after.requests) == 1
        assert dict(before.requests[0].headers) == dict(after.requests[0].headers)
        assert "range" not in after.requests[0].headers
        # read to its end, never cut
        assert before.streams[0].sent == after.streams[0].sent == len(body)


@pytest.mark.parametrize("status", [429, 503])
async def test_one_connection_refused_is_retried_as_it_always_was(status: int) -> None:
    for connections in (None, 1):
        server = Server(body_of(20_000))
        server.answers[0] = refuse(status, "7")
        slept: list[float] = []
        polite = PoliteClient(transport=server, sleep=recording(slept), host_interval_s=0)
        kw = {} if connections is None else {"connections": connections}
        got = await polite.get(URL, **kw)
        assert got.content == server.body and got.attempts == 2
        assert (got.throttled, got.refusals, got.connections) == (None, 0, 1)
        assert len(server.requests) == 2 and slept == [7.0]
        assert not {"range", "if-range"} & set(server.requests[1].headers)


async def test_one_connection_asked_and_none_asked_fail_the_same_way() -> None:
    for connections in (None, 1):
        server = Server(body_of(5_000))
        kw = {} if connections is None else {"connections": connections}
        with pytest.raises(SourceError) as err:
            await client(server).get(URL, max_bytes=1_000, **kw)
        assert err.value.code == E.GEO_SOURCE_TOO_LARGE and len(server.requests) == 1


# ------------------------------------------------------------------ ranges not honoured


async def test_a_server_that_answers_200_to_a_range_is_read_as_one_stream() -> None:
    body = body_of(30_000)
    server = Server(body, ranges=False)
    got = await read(server, 8)
    assert got.content == body and got.connections == 1 and got.throttled is None
    assert "HTTP 200 to a range request" in got.note
    assert len(server.requests) == 2  # the one attempt at a range, and no other
    # the second answer (the whole file again) was dropped unread
    assert server.streams[1].sent == 0 and server.streams[1].closed
    assert server.streams[0].sent == len(body)


@pytest.mark.parametrize(
    "kw",
    [
        {"headers": {"accept-ranges": "none"}},
        {"headers": {"accept-ranges": ""}},
        {"tag": 'W/"v1"'},  # a weak tag is never sent in If-Range, nor replaced by the date
        {"tag": "v1"},  # not an entity tag
        {"tag": None, "headers": {"last-modified": ""}},  # no validator at all
        {"tag": None, "headers": {"last-modified": DATE}},  # changed this second: not strong
        {"tag": None, "headers": {"date": ""}},
        {"headers": {"content-encoding": "gzip"}},
        {"length": False},
    ],
)
async def test_a_first_answer_that_does_not_allow_parts_is_never_asked_for_one(
    kw: dict[str, Any],
) -> None:
    import gzip

    body = body_of(30_000)
    coded = (kw.get("headers") or {}).get("content-encoding") == "gzip"
    server = Server(gzip.compress(body) if coded else body, **kw)
    got = await read(server, 8)
    assert got.content == body and got.connections == 1 and len(server.requests) == 1


async def test_with_no_entity_tag_the_condition_is_a_strong_date() -> None:
    body = body_of(30_000)
    server = Server(body, tag=None)  # last modified months before the answer's date
    got = await read(server, 3)
    assert got.content == body and got.connections == 3
    assert {r.headers["if-range"] for r in server.requests[1:]} == {OLD}


# ------------------------------------------------------------------ a wrong answer to a range


@pytest.mark.parametrize(
    ("how", "note"),
    [
        ({"content_range": "bytes 0-14999/30000"}, "Content-Range"),  # another range
        ({"content_range": "bytes 15000-29999/30001"}, "Content-Range"),  # another total
        ({"content_range": "bytes 15000-29999/*"}, "Content-Range"),  # no total
        ({"content_range": "items 15000-29999/30000"}, "Content-Range"),
        ({"more": {"content-range": ""}}, "Content-Range"),
        ({"length": "14999"}, "length"),
        ({"more": {"content-encoding": "gzip"}}, "content coding"),
        ({"more": {"etag": ""}}, "entity tag"),
    ],
)
async def test_a_206_that_is_not_the_part_asked_is_dropped_unread(
    how: dict[str, Any], note: str
) -> None:
    body = body_of(30_000)
    server = Server(body)
    server.answers[1] = lambda request, s: s.part(request, 1, **how)
    got = await read(server, 8)
    assert got.content == body and got.connections == 1 and note in got.note
    assert len(server.requests) == 2  # no further connection after an unusable one
    assert server.streams[1].sent == 0 and server.streams[1].closed
    assert server.streams[0].sent == len(body)  # the first stream was never cut


@pytest.mark.parametrize("status", [416, 403, 500])
async def test_any_other_answer_to_a_range_ends_the_opening(status: int) -> None:
    body = body_of(30_000)
    server = Server(body)
    server.answers[2] = lambda request, _s: httpx.Response(status, request=request)
    got = await read(server, 8)
    assert got.content == body and got.connections == 2 and got.throttled is None
    assert f"HTTP {status}" in got.note and len(server.requests) == 3


async def test_a_further_connection_that_cannot_open_is_done_without() -> None:
    body = body_of(30_000)
    server = Server(body)

    def refused(request: httpx.Request, _s: Server) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    server.answers[1] = refused
    got = await read(server, 4)
    assert got.content == body and got.connections == 1 and "ConnectError" in got.note
    assert len(server.requests) == 2 and got.attempts == 1


async def test_a_part_whose_bytes_were_read_while_it_opened_is_dropped() -> None:
    """The barrier: the server answers the range only once the first stream is past it."""
    body = body_of(30_000)
    server = Server(body, chunk=500)
    passed = asyncio.Event()
    server.stream_options[0] = {"on_sent": lambda n: passed.set() if n > 16_000 else None}

    async def late(request: httpx.Request, s: Server) -> httpx.Response:
        await passed.wait()
        return s.part(request, 1)

    server.answers[1] = late
    got = await read(server, 2)
    assert got.content == body and got.connections == 1
    assert "read before its connection opened" in got.note
    assert server.streams[1].sent == 0 and server.streams[1].closed


# ------------------------------------------------------------------ the file changes


async def test_a_part_with_another_entity_tag_refuses_the_body() -> None:
    body = body_of(30_000)
    server = Server(body)
    server.answers[2] = lambda request, s: s.part(request, 2, tag='"v2"')
    with pytest.raises(SourceError) as err:
        await read(server, 4)
    assert err.value.code == E.GEO_SOURCE_BAD_RESPONSE and "changed" in err.value.detail
    assert len(server.requests) == 3  # refused, never retried
    assert all(s.closed for s in server.streams)


async def test_a_200_to_a_conditional_range_after_a_206_refuses_the_body() -> None:
    """The file is replaced after the second connection opened: the server, as RFC 9110
    13.1.5 has it, ignores the range of a request whose If-Range no longer matches."""
    body = body_of(30_000)
    server = Server(body)

    def replaced(request: httpx.Request, s: Server) -> httpx.Response:
        s.tag, s.body = '"v2"', body_of(30_001)
        return s.whole(request, 2)

    server.answers[2] = replaced
    with pytest.raises(SourceError) as err:
        await read(server, 4)
    assert err.value.code == E.GEO_SOURCE_BAD_RESPONSE and err.value.status == 200
    assert len(server.requests) == 3 and all(s.closed for s in server.streams)


async def test_a_file_replaced_before_any_part_is_read_as_the_one_stream_it_began() -> None:
    body = body_of(30_000)
    server = Server(body)

    def replaced(request: httpx.Request, s: Server) -> httpx.Response:
        return httpx.Response(
            200, headers={"etag": '"v2"'}, stream=s.stream(b"new" * 9, 1), request=request
        )

    server.answers[1] = replaced
    got = await read(server, 4)
    assert got.content == body and got.connections == 1 and len(server.requests) == 2


async def test_a_part_with_another_date_refuses_the_body_where_the_date_is_the_validator() -> None:
    body = body_of(30_000)
    server = Server(body, tag=None)
    later = "Thu, 02 Apr 2026 20:22:15 GMT"
    server.answers[1] = lambda request, s: s.part(request, 1, more={"last-modified": later})
    with pytest.raises(SourceError) as err:
        await read(server, 4)
    assert err.value.code == E.GEO_SOURCE_BAD_RESPONSE


# ------------------------------------------------------------------ a part fails


async def test_a_part_that_breaks_cancels_the_others_and_the_request_is_retried() -> None:
    body = body_of(40_000)
    server = Server(body)
    server.stream_options[2] = {"fail_after": 2_000}
    got = await read(server, 4, wait=0)
    # the first attempt: four requests, then the break; the retry: read in parts again
    assert got.content == body and got.attempts == 2 and got.connections == 4
    retry = [i for i, r in enumerate(server.requests) if i and "range" not in r.headers]
    assert len(retry) == 1 and 4 <= retry[0] <= 1 + h.MAX_PART_REQUESTS_PER_CONNECTION * 4
    assert all(s.closed for s in server.streams)
    first_attempt = server.streams[: retry[0]]
    assert not all(s.done for s in first_attempt)  # the others were stopped


async def test_a_part_that_breaks_with_no_retry_left_is_the_sources_failure() -> None:
    server = Server(body_of(40_000))
    server.stream_options[1] = {"fail_after": 1_000}
    with pytest.raises(SourceError) as err:
        await read(server, 4, retries=0)
    assert err.value.code == E.GEO_SOURCE_HTTP and "ReadError" in err.value.detail
    assert all(s.closed for s in server.streams)


@pytest.mark.parametrize("ordinal", [0, 1, 3])
async def test_a_part_that_ends_early_is_never_joined(ordinal: int) -> None:
    body = body_of(40_000)
    server = Server(body)
    server.stream_options[ordinal] = {"stop_after": 3_000}
    with pytest.raises(SourceError) as err:
        await read(server, 4, retries=0)
    assert err.value.code == E.GEO_SOURCE_HTTP and "RemoteProtocolError" in err.value.detail
    again = Server(body)
    again.stream_options[ordinal] = {"stop_after": 3_000}
    got = await read(again, 4)  # with the retries: read again from the start, whole
    assert got.content == body and got.attempts == 2


async def test_a_read_timeout_in_a_part_is_the_timeout_it_always_was() -> None:
    server = Server(body_of(40_000))

    def slow(request: httpx.Request, s: Server) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    server.answers[0] = slow
    server.answers[1] = slow
    with pytest.raises(SourceError) as err:
        await read(server, 4, retries=1)
    assert err.value.code == E.GEO_SOURCE_TIMEOUT and len(server.requests) == 2


# ------------------------------------------------------------------ the server has enough


def recording(slept: list[float], n: int = 0) -> Callable[[float], Awaitable[None]]:
    """A sleep that notes the seconds asked and lets every stream send ``n`` chunks."""

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        for _ in range(n):
            await asyncio.sleep(0)

    return sleep


async def read_noting(
    server: Server, connections: int, slept: list[float], *, jitter: float = 0.0, **kw: Any
) -> h.Fetched:
    polite = PoliteClient(
        transport=server, sleep=recording(slept), host_interval_s=0, jitter=lambda: jitter
    )
    try:
        return await polite.get(
            URL, max_bytes=10**9, connections=connections, min_part_bytes=1, **kw
        )
    finally:
        await polite.aclose()


def refuse(status: int, retry_after: str | None = None) -> Answer:
    headers = {} if retry_after is None else {"retry-after": retry_after}
    return lambda request, _s: httpx.Response(status, headers=headers, request=request)


@pytest.mark.parametrize("status", [429, 503])
async def test_a_refused_connection_is_asked_for_again_after_a_wait_and_used(status: int) -> None:
    """EVAL_REPORT 165: the refusal is waited out (twice the interval, no Retry-After), the
    same stretch's second half asked for again, and accepted; every refusal reported."""
    body = body_of(40_000)
    server = Server(body)
    server.answers[1] = refuse(status)
    slept: list[float] = []
    got = await read_noting(server, 2, slept)
    assert got.content == body and got.attempts == 1
    assert (got.connections, got.throttled, got.refusals) == (2, status, 1)
    assert f"HTTP {status} to a further connection (1): asked again" in got.note
    assert slept[:2] == [h.CONNECT_INTERVAL_S, 2 * h.CONNECT_INTERVAL_S]
    assert server.requests[1].headers["range"] == server.requests[2].headers["range"]
    assert server.most_live <= 2 and all(s.closed for s in server.streams)


async def test_the_wait_after_a_refusal_doubles_and_is_spread_at_random() -> None:
    body = body_of(40_000)
    for jitter, waits in ((0.0, [40.0, 80.0]), (1.0, [60.0, 120.0]), (0.5, [50.0, 100.0])):
        server = Server(body)
        server.answers[1] = refuse(429)
        server.answers[2] = refuse(429)
        slept: list[float] = []
        got = await read_noting(server, 2, slept, jitter=jitter)
        assert got.content == body and got.refusals == 2 and got.connections == 2
        assert slept[:3] == [h.CONNECT_INTERVAL_S, *waits]
    assert h.refusal_wait(1, None, 20.0, 0.0) == 40.0
    assert h.refusal_wait(2, None, 20.0, 0.0) == 80.0
    assert h.refusal_wait(h.MAX_PART_REFUSALS, None, 20.0, 0.0) is None


async def test_the_first_refusals_status_is_the_one_reported_and_every_one_counted() -> None:
    body = body_of(40_000)
    server = Server(body)
    server.answers[1] = refuse(429)
    server.answers[2] = refuse(503)
    slept: list[float] = []
    got = await read_noting(server, 2, slept)
    assert got.content == body and (got.throttled, got.refusals) == (429, 2)
    assert "HTTP 503 to a further connection (2)" in got.note


@pytest.mark.parametrize("status", [429, 503])
async def test_refused_up_to_the_cap_no_more_are_opened_and_the_body_is_whole(
    status: int,
) -> None:
    body = body_of(40_000)
    server = Server(body)
    for ordinal in range(1, 1 + h.MAX_PART_REFUSALS):
        server.answers[ordinal] = refuse(status)
    slept: list[float] = []
    got = await read_noting(server, 8, slept)
    assert got.content == body and got.attempts == 1 and h.MAX_PART_REFUSALS == 3
    assert (got.connections, got.opened, got.throttled) == (1, 1, status)
    assert got.refusals == h.MAX_PART_REFUSALS and "(3): no more opened" in got.note
    assert len(server.requests) == 1 + h.MAX_PART_REFUSALS  # not one more after the cap
    assert slept == [h.CONNECT_INTERVAL_S, 40.0, 80.0]
    assert server.streams[0].sent == len(body) and server.streams[0].done


async def test_refusals_between_accepted_connections_are_counted_and_waited_out() -> None:
    body = body_of(40_000)
    server = Server(body)
    server.answers[2] = refuse(429)
    slept: list[float] = []
    got = await read_noting(server, 3, slept)
    assert got.content == body and got.connections == 3 and got.refusals == 1
    assert slept[:3] == [h.CONNECT_INTERVAL_S, h.CONNECT_INTERVAL_S, 2 * h.CONNECT_INTERVAL_S]
    assert server.most_live <= 3


@pytest.mark.parametrize(
    ("retry_after", "wait"),
    [("45", 45.0), ("1", h.CONNECT_INTERVAL_S), ("0", h.CONNECT_INTERVAL_S), ("120", 120.0)],
)
async def test_retry_after_is_honoured_and_never_shorter_than_the_interval(
    retry_after: str, wait: float
) -> None:
    body = body_of(40_000)
    server = Server(body)
    server.answers[1] = refuse(429, retry_after)
    slept: list[float] = []
    got = await read_noting(server, 2, slept, jitter=1.0)  # the jitter is not added to it
    assert got.content == body and got.connections == 2 and got.refusals == 1
    assert slept[:2] == [h.CONNECT_INTERVAL_S, wait]


async def test_retry_after_as_a_date_is_honoured() -> None:
    import email.utils
    from datetime import UTC, datetime, timedelta

    body = body_of(40_000)
    server = Server(body)
    when = email.utils.format_datetime(datetime.now(UTC) + timedelta(seconds=50), usegmt=True)
    server.answers[1] = refuse(503, when)
    slept: list[float] = []
    got = await read_noting(server, 2, slept)
    assert got.content == body and got.refusals == 1
    assert 45.0 <= slept[1] <= 50.0


@pytest.mark.parametrize("retry_after", ["121", "3600"])
async def test_a_retry_after_past_the_cap_ends_the_opening_rather_than_being_cut(
    retry_after: str,
) -> None:
    """Asking again sooner than the server said would disregard it: the read goes on over the
    connections it has, and the server is asked nothing more for this body."""
    body = body_of(40_000)
    server = Server(body)
    server.answers[2] = refuse(429, retry_after)
    slept: list[float] = []
    got = await read_noting(server, 4, slept)
    assert got.content == body and got.attempts == 1
    assert (got.connections, got.throttled, got.refusals) == (2, 429, 1)
    assert "no more opened" in got.note and len(server.requests) == 3
    assert h.MAX_RETRY_AFTER_S == 120.0 and max(slept) <= h.MAX_RETRY_AFTER_S


async def test_a_retry_after_a_refused_connection_is_one_stream() -> None:
    """A part that breaks after a refusal: the whole request is retried, and as one stream."""
    body = body_of(40_000)
    server = Server(body)
    server.answers[2] = refuse(429)
    server.stream_options[1] = {"fail_after": 5_000}  # then the second connection breaks
    got = await read(server, 2, wait=3)
    assert got.content == body and got.attempts == 2
    assert (got.connections, got.throttled, got.refusals) == (1, 429, 1)
    retry = [i for i, r in enumerate(server.requests) if i and "range" not in r.headers]
    assert len(retry) == 1 and retry[0] == len(server.requests) - 1


# ------------------------------------------------------------------ a freed place


async def test_a_connection_that_finishes_frees_its_place_for_another() -> None:
    """Two connections asked. The first stream is held (the barrier) while the second reads
    its half to the end; the place it frees is taken by a third connection for the second
    half of what the first has left, and so on up to the requests a body may send. Never more
    than two at once, each opening the interval after the one before."""
    body = body_of(40_000)
    server = Server(body)
    held = asyncio.Event()
    server.stream_options[0] = {"hold_after": 2_000, "gate": held}
    cap = h.MAX_PART_REQUESTS_PER_CONNECTION * 2

    async def release() -> None:
        while not (len(server.streams) > cap and server.streams[cap].done):
            await asyncio.sleep(0)
        held.set()

    releasing = asyncio.create_task(release())
    slept: list[float] = []
    got = await read_noting(server, 2, slept)
    await releasing
    assert got.content == body and got.attempts == 1
    assert (got.connections, got.opened, got.refusals) == (2, 1 + cap, 0)
    assert server.most_live == 2
    # the first stream sent 2,991 bytes (three chunks of 997) and was held: each freed place
    # took the second half of what it had left
    assert server.ranges_asked() == [
        (20_000, 39_999),
        (11_495, 19_999),
        (7_243, 11_494),
        (5_117, 7_242),
    ]
    assert f"{cap} further requests" in got.note
    assert set(slept) == {h.CONNECT_INTERVAL_S}
    assert all(s.closed for s in server.streams)


async def test_no_place_is_taken_while_every_connection_reads() -> None:
    """Every connection held: nothing more is opened however long the wait."""
    body = body_of(40_000)
    server = Server(body)
    held = asyncio.Event()
    for ordinal in range(3):
        server.stream_options[ordinal] = {"hold_after": 1_000, "gate": held}
    slept: list[float] = []

    async def release() -> None:
        for _ in range(500):
            await asyncio.sleep(0)
        held.set()

    releasing = asyncio.create_task(release())
    got = await read_noting(server, 3, slept)
    await releasing
    assert got.content == body and server.most_live <= 3
    assert len(server.requests) >= 3 and got.connections == 3


@pytest.mark.parametrize("status", [429, 503])
async def test_refused_at_the_first_request_the_retry_is_one_stream(status: int) -> None:
    body = body_of(40_000)
    server = Server(body)
    server.answers[0] = lambda request, _s: httpx.Response(status, request=request)
    got = await read(server, 8)
    assert got.content == body and got.attempts == 2
    assert (got.connections, got.throttled) == (1, status)
    assert len(server.requests) == 2 and "range" not in server.requests[1].headers
    assert got.refusals == 1  # a refused first request is counted with the others


async def test_refused_every_time_is_the_sources_failure_with_its_status() -> None:
    server = Server(body_of(40_000))
    for ordinal in range(3):
        server.answers[ordinal] = lambda request, _s: httpx.Response(429, request=request)
    with pytest.raises(SourceError) as err:
        await read(server, 8, retries=2)
    assert (err.value.code, err.value.status) == (E.GEO_SOURCE_HTTP, 429)


# ------------------------------------------------------------------ the cap and the deadline


async def test_a_body_over_the_cap_is_refused_before_any_part() -> None:
    server = Server(body_of(40_000))
    polite = client(server)
    with pytest.raises(SourceError) as err:
        await polite.get(URL, max_bytes=39_999, connections=4, min_part_bytes=1)
    assert err.value.code == E.GEO_SOURCE_TOO_LARGE
    assert len(server.requests) == 1 and server.streams[0].sent == 0
    exact = Server(body_of(40_000))
    got = await client(exact).get(URL, max_bytes=40_000, connections=4, min_part_bytes=1)
    assert len(got.content) == 40_000 and got.connections == 4
    unstated = Server(body_of(40_000), length=False)  # no length: capped as it streams
    with pytest.raises(SourceError) as err:
        await client(unstated).get(URL, max_bytes=10_000, connections=4, min_part_bytes=1)
    assert err.value.code == E.GEO_SOURCE_TOO_LARGE and len(unstated.requests) == 1


async def test_past_a_deadline_every_connection_is_closed_and_none_is_left_running() -> None:
    server = Server(body_of(40_000))
    never = asyncio.Event()
    for ordinal in range(4):
        server.stream_options[ordinal] = {"hold_after": 3_000, "gate": never}
    polite = client(server)
    before = asyncio.all_tasks()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await polite.get(URL, max_bytes=10**9, connections=4, min_part_bytes=1)
    assert len(server.requests) == 4 and all(s.closed for s in server.streams)
    assert asyncio.all_tasks() == before
    # the host is free again: the next request is not left waiting on the one that was stopped
    server.stream_options.clear()
    got = await polite.get(URL, max_bytes=10**9)
    assert got.content == server.body


async def test_past_a_deadline_while_a_connection_opens_nothing_is_left_running() -> None:
    server = Server(body_of(40_000))
    never = asyncio.Event()
    server.stream_options[0] = {"hold_after": 3_000, "gate": never}

    async def hangs(request: httpx.Request, _s: Server) -> httpx.Response:
        await never.wait()
        raise AssertionError("never answered")

    server.answers[1] = hangs
    before = asyncio.all_tasks()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await client(server).get(URL, max_bytes=10**9, connections=4, min_part_bytes=1)
    assert asyncio.all_tasks() == before and server.streams[0].closed


# ------------------------------------------------------------------ the helpers


def test_the_validator_a_range_request_may_carry() -> None:
    assert h.range_validator({"etag": TAG, "last-modified": OLD, "date": DATE}) == TAG
    assert h.range_validator({"etag": 'W/"v1"', "last-modified": OLD, "date": DATE}) is None
    assert h.range_validator({"last-modified": OLD, "date": DATE}) == OLD
    minute = "Tue, 15 Dec 2026 11:59:00 GMT"
    assert h.range_validator({"last-modified": minute, "date": DATE}) == minute
    almost = "Tue, 15 Dec 2026 11:59:01 GMT"
    assert h.range_validator({"last-modified": almost, "date": DATE}) is None
    assert h.range_validator({"last-modified": "yesterday", "date": DATE}) is None
    assert h.range_validator({}) is None


def test_a_part_is_checked_against_the_range_asked() -> None:
    def answer(**headers: str) -> httpx.Response:
        return httpx.Response(206, headers=headers)

    good = {"content-range": "bytes 10-19/100", "content-length": "10"}
    assert h.part_fault(answer(**good), 10, 19, 100) is None
    assert h.part_fault(answer(**{"content-range": "bytes 10-19/100"}), 10, 19, 100) is None
    for first, last, total in ((11, 19, 100), (10, 20, 100), (10, 19, 101)):
        assert h.part_fault(answer(**good), first, last, total) is not None
    assert h.part_fault(answer(**{**good, "content-length": "11"}), 10, 19, 100) is not None
    assert h.part_fault(answer(**{**good, "content-encoding": "br"}), 10, 19, 100) is not None
    assert h.part_fault(answer(**{**good, "content-encoding": "identity"}), 10, 19, 100) is None
