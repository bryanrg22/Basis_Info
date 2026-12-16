"""The origin the workflow carries to each activity (``basis.workflow.origin``, EVAL_REPORT 166):
the header round trip, the cancellation reason round trip, and what does not parse."""

from __future__ import annotations

import json

import pytest
from temporalio.api.common.v1 import Payload
from temporalio.converter import default

from basis.workflow.origin import (
    HEADER,
    Origin,
    cancel_reason,
    from_cancel_reason,
    from_headers,
    to_header,
)

CONVERTER = default().payload_converter


def test_of_is_api_with_an_id_and_system_without() -> None:
    assert Origin.of("req-1", "u-1") == Origin(kind="api", request_id="req-1", user_id="u-1")
    assert Origin.of(None, "u-1") == Origin(kind="system")
    assert Origin.of("", "u-1") == Origin(kind="system")


def test_log_fields_name_only_what_is_known() -> None:
    assert Origin.of("req-1", "u-1").log_fields() == {
        "origin": "api",
        "request_id": "req-1",
        "user_id": "u-1",
    }
    assert Origin.of("req-1").log_fields() == {"origin": "api", "request_id": "req-1"}
    assert Origin.of(None).log_fields() == {"origin": "system"}


@pytest.mark.parametrize("origin", [Origin.of("req-1", "u-1"), Origin.of(None)])
def test_the_header_round_trips(origin: Origin) -> None:
    headers = {HEADER: to_header(origin, CONVERTER)}
    assert from_headers(headers, CONVERTER) == origin


def test_no_header_or_one_that_does_not_parse_is_none() -> None:
    assert from_headers({}, CONVERTER) is None
    other = {"_tracer-data": to_header(Origin.of("x"), CONVERTER)}
    assert from_headers(other, CONVERTER) is None  # another interceptor's header
    bad = Payload(metadata={"encoding": b"json/plain"}, data=b'{"kind": "robot"}')
    assert from_headers({HEADER: bad}, CONVERTER) is None
    broken = Payload(metadata={"encoding": b"json/plain"}, data=b"{not json")
    assert from_headers({HEADER: broken}, CONVERTER) is None


def test_the_cancellation_reason_keeps_the_engineers_words_and_names_the_request() -> None:
    text = cancel_reason("client withdrew", Origin.of("req-9", "u-9"))
    assert json.loads(text) == {
        "reason": "client withdrew",
        "request_id": "req-9",
        "user_id": "u-9",
    }
    assert from_cancel_reason(text) == Origin.of("req-9", "u-9")


@pytest.mark.parametrize(
    "text",
    [None, "", "stop", "[1, 2]", "null", '{"request_id": 7}', '{"reason": "stop"}'],
    ids=["none", "empty", "plain", "list", "null", "id-not-text", "no-id"],
)
def test_a_reason_that_names_no_request_is_system(text: str | None) -> None:
    """The Temporal UI and CLI, and an API before the change, send a plain reason."""
    assert from_cancel_reason(text) == Origin(kind="system")
