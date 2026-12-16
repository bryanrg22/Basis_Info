"""The HTTP client libraries' per-request lines (``LOG_HTTP_REQUESTS``, EVAL_REPORT 167).

httpx logs every request it sends at INFO (``HTTP Request: GET ... "HTTP/1.1 200 OK"``): on the
local worker that was 35,912 of 35,927 lines, the provider health checks, and a step's own lines
were lost among them. What is protected:

* by default a real httpx request (through ``httpx.MockTransport``, no network) writes no line,
  and a step's own lines are left in order, readable;
* ``http_requests=True`` (the setting on) writes the request line again;
* the libraries' warnings and errors are still written either way;
* the level the setting leaves is the root's (``NOTSET``), so ``LOG_LEVEL`` still applies;
* every process that configures logging passes the setting through.
"""

from __future__ import annotations

import ast
import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from basis.config import Settings
from basis.obs.logging import HTTP_CLIENT_LOGGERS, bound, configure_logging

BASIS = Path(__file__).resolve().parents[3] / "basis"


@pytest.fixture
def restore() -> Iterator[None]:
    root = logging.getLogger()
    level = root.level
    levels = {name: logging.getLogger(name).level for name in HTTP_CLIENT_LOGGERS}
    handlers = list(root.handlers)
    try:
        yield
    finally:
        for handler in list(root.handlers):
            if handler not in handlers:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(level)
        for name, previous in levels.items():
            logging.getLogger(name).setLevel(previous)


def lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line]


def request() -> None:
    """One real httpx request, answered in memory."""
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": True}))
    with httpx.Client(transport=transport) as client:
        assert client.get("https://provider.example.test/health").status_code == 200


def step(stream: io.StringIO, *, http_requests: bool) -> list[str]:
    configure_logging("INFO", stream=stream, http_requests=http_requests)
    log = logging.getLogger("basis.worker.interceptors")
    with bound(activity_id="measure_rooms:r1", attempt=2):
        log.info("activity started")
        for _ in range(3):
            request()
        log.info("activity completed")
    return [line["message"] for line in lines(stream)]


def test_by_default_a_request_writes_no_line_and_the_steps_lines_read_in_order(
    restore: None,
) -> None:
    stream = io.StringIO()
    assert step(stream, http_requests=False) == ["activity started", "activity completed"]
    for line in lines(stream):
        assert line["activity_id"] == "measure_rooms:r1" and line["attempt"] == 2


def test_with_the_setting_on_every_request_is_written_again(restore: None) -> None:
    stream = io.StringIO()
    messages = step(stream, http_requests=True)
    assert messages[0] == "activity started" and messages[-1] == "activity completed"
    requests = messages[1:-1]
    assert len(requests) == 3
    assert all(
        m.startswith("HTTP Request: GET https://provider.example.test/health") for m in requests
    )
    # Back at the root's level: LOG_LEVEL still decides.
    assert all(logging.getLogger(name).level == logging.NOTSET for name in HTTP_CLIENT_LOGGERS)


def test_with_the_setting_on_and_log_level_warning_requests_stay_out(restore: None) -> None:
    stream = io.StringIO()
    configure_logging("WARNING", stream=stream, http_requests=True)
    request()
    assert lines(stream) == []


@pytest.mark.parametrize("http_requests", [False, True])
@pytest.mark.parametrize("name", HTTP_CLIENT_LOGGERS)
def test_a_librarys_warning_and_error_are_written_either_way(
    restore: None, name: str, http_requests: bool
) -> None:
    stream = io.StringIO()
    configure_logging("INFO", stream=stream, http_requests=http_requests)
    logging.getLogger(name).warning("connection pool is full")
    logging.getLogger(f"{name}._child").error("could not connect")
    logging.getLogger(name).info("an ordinary request")
    found = [(line["severity"], line["message"]) for line in lines(stream)]
    expected = [("WARNING", "connection pool is full"), ("ERROR", "could not connect")]
    if http_requests:
        expected.append(("INFO", "an ordinary request"))
    assert found == expected


@pytest.mark.parametrize("name", ["httpx", "httpcore", "urllib3"])
def test_at_log_level_debug_the_three_libraries_still_write_no_request_line(
    restore: None, name: str
) -> None:
    """Named here, not read from the module: a library dropped from its list is caught.
    httpcore and urllib3 write their per-request lines at DEBUG."""
    stream = io.StringIO()
    configure_logging("DEBUG", stream=stream)
    logging.getLogger(f"{name}.connection").debug("send_request_headers.started")
    logging.getLogger(name).info("HTTP Request: GET https://provider.example.test/health")
    assert lines(stream) == []


def test_turning_the_setting_off_again_quiets_the_libraries(restore: None) -> None:
    configure_logging("INFO", stream=io.StringIO(), http_requests=True)
    stream = io.StringIO()
    configure_logging("INFO", stream=stream, http_requests=False)
    request()
    assert lines(stream) == []


def test_the_setting_is_off_by_default_and_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LOG_HTTP_REQUESTS", raising=False)
    assert Settings(_env_file=None).log_http_requests is False  # type: ignore[call-arg]
    monkeypatch.setenv("LOG_HTTP_REQUESTS", "true")
    assert Settings(_env_file=None).log_http_requests is True  # type: ignore[call-arg]


def test_every_process_that_configures_logging_passes_the_setting() -> None:
    """A process that called configure_logging without it would log every request again."""
    callers = []
    for path in sorted(BASIS.rglob("*.py")):
        if path.name == "logging.py" and path.parent.name == "obs":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", None))
                == "configure_logging"
            ):
                callers.append(path.relative_to(BASIS).as_posix())
                passed = {k.arg: ast.unparse(k.value) for k in node.keywords}
                assert passed.get("http_requests") == "settings.log_http_requests", path
    assert sorted(set(callers)) == [
        "api/main.py",
        "capture/worker.py",
        "geo/worker.py",
        "relay/main.py",
        "retention/__main__.py",
        "worker/main.py",
    ]
