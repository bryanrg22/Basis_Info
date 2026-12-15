"""The pure parts of the operators' measure-sources list (EVAL_REPORT 161;
``basis.db.repositories.measure_sources``): how a revision's roof, siding and gutter rows are
counted from their takeoff inputs, what a pin and a gather are reduced to, and the cursor."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from basis.db.repositories.measure_sources import (
    EXTERIOR_LABELS,
    ExteriorRows,
    Reason,
    decode_cursor,
    encode_cursor,
    exterior_rows,
    gather_summary,
    pin_summary,
)
from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import trace

LIDAR_DRAFT = {"drawn_by": md.SHELL_DRAWN_BY, "verified": False}
NO_LIDAR = "the newest public records gather found no lidar at this address (BASIS-GEO-010)"


def drafted(**record: Any) -> dict[str, Any]:
    return {"component": "roof", "quantity_source": "draft", md.DRAFT: {**LIDAR_DRAFT, **record}}


def kept(reason: str, code: str | None = E.MEASURE_EXTERIOR_NOT_DRAFTED) -> dict[str, Any]:
    out: dict[str, Any] = {"component": "siding", "draft_not_used": reason}
    return out if code is None else {**out, "draft_not_used_code": code}


# --------------------------------------------------------------------------- the rows


def test_the_labels_counted_are_the_rows_a_shell_drafts() -> None:
    assert set(EXTERIOR_LABELS) == {"roof", "siding", "gutter"}


def test_no_rows_count_nothing() -> None:
    assert exterior_rows([]) == ExteriorRows(0, 0, 0, 0, ())


def test_a_draft_counts_while_pending_once_verified_and_once_replaced() -> None:
    got = exterior_rows(
        [
            drafted(),
            drafted(verified=True),
            drafted(replaced_by="engineer", engineer_quantity="1 SF"),
        ]
    )
    assert (got.rows, got.from_lidar_draft, got.drafts_unverified, got.not_drafted) == (3, 3, 1, 0)
    assert got.reasons == ()


def test_a_draft_another_model_drew_is_not_a_lidar_draft() -> None:
    """A row's draft record names who drew it; only the lidar shell's are counted here."""
    got = exterior_rows([drafted(drawn_by="model:some-other@v1"), {"component": "roof"}])
    assert (got.rows, got.from_lidar_draft, got.not_drafted) == (2, 0, 0)


def test_the_reasons_are_grouped_as_written_most_rows_first() -> None:
    got = exterior_rows(
        [
            kept("the pin is not confirmed (nothing is measured before it)"),
            kept(NO_LIDAR, E.GEO_NO_LIDAR),
            kept(NO_LIDAR, E.GEO_NO_LIDAR),
            kept("a reason with no code", None),
            drafted(),
        ]
    )
    assert (got.rows, got.from_lidar_draft, got.not_drafted) == (5, 1, 4)
    assert got.reasons == (
        Reason(NO_LIDAR, E.GEO_NO_LIDAR, 2),
        Reason("a reason with no code", None, 1),
        Reason(
            "the pin is not confirmed (nothing is measured before it)",
            E.MEASURE_EXTERIOR_NOT_DRAFTED,
            1,
        ),
    )


def test_the_same_sentence_under_two_codes_is_two_reasons() -> None:
    got = exterior_rows(
        [kept("why", E.GEO_NO_LIDAR), kept("why", E.GEO_SOURCE_HTTP), kept("why", None)]
    )
    assert [(r.code, r.rows) for r in got.reasons] == [
        (None, 1),
        (E.GEO_SOURCE_HTTP, 1),
        (E.GEO_NO_LIDAR, 1),
    ]


def test_a_second_row_of_a_quantity_measured_once_is_not_counted() -> None:
    second = {**kept("why"), "measured_with_asset": str(uuid.uuid4())}
    got = exterior_rows([kept("why"), second])
    assert (got.rows, got.not_drafted) == (1, 1) and got.reasons[0].rows == 1


def test_a_row_with_neither_a_draft_nor_a_reason_is_a_row_only() -> None:
    """``MEASURE_DRAFTS_EXTERIOR`` off, or an engineer's typed quantity."""
    got = exterior_rows([{"component": "roof", "quantity_source": "engineer"}])
    assert got == ExteriorRows(1, 0, 0, 0, ())


def test_inputs_that_are_not_what_was_expected_are_passed_over() -> None:
    got = exterior_rows(
        [None, "text", 3, {"component": "roof", md.DRAFT: "x", "draft_not_used": 5}]
    )
    assert got == ExteriorRows(1, 0, 0, 0, ())


def test_a_reasons_code_that_is_not_text_reads_as_none() -> None:
    got = exterior_rows([{**kept("why", None), "draft_not_used_code": 4}])
    assert got.reasons == (Reason("why", None, 1),)


# --------------------------------------------------------------------------- the pin


def pin(**kw: Any) -> Any:
    return SimpleNamespace(
        **{"lat": 40.0, "lon": -90.0, "confirmed": True, "placement_check": None, **kw}
    )


def test_no_pin_is_none() -> None:
    assert pin_summary(None) is None and gather_summary(None, None) is None


def test_a_pin_is_reduced_to_what_it_is_never_where() -> None:
    got = pin_summary(pin())
    assert got is not None
    assert (got.placed, got.confirmed, got.check, got.check_code) == (True, True, None, None)
    assert set(got.__slots__) == {"placed", "confirmed", "check", "check_code"}


def test_an_address_alone_is_not_placed() -> None:
    got = pin_summary(pin(lat=None, lon=None, confirmed=False))
    assert got is not None and (got.placed, got.confirmed) == (False, False)


@pytest.mark.parametrize(
    ("check", "expected"),
    [
        ({"status": "refused", "code": E.GEO_PIN_AMBIGUOUS}, ("refused", E.GEO_PIN_AMBIGUOUS)),
        ({"status": "on_building"}, ("on_building", None)),
        ({"status": 3, "code": 4}, (None, None)),
        ("junk", (None, None)),
        ({}, (None, None)),
    ],
)
def test_the_typed_address_check_is_its_status_and_code(check: Any, expected: Any) -> None:
    got = pin_summary(pin(placement_check=check))
    assert got is not None and (got.check, got.check_code) == expected


# --------------------------------------------------------------------------- the gather

T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)


def gather(**kw: Any) -> Any:
    values = {
        "id": uuid.uuid4(),
        "status": "succeeded",
        "code": E.GEO_COMPLETED,
        "created_at": T0,
        "finished_at": T0 + timedelta(minutes=2),
        "lat": 40.0,
        "lon": -90.0,
        "sources": [],
        "lidar": None,
    }
    return SimpleNamespace(**{**values, **kw})


def test_a_succeeded_gather_carries_its_lidar_trace_and_the_records_settings() -> None:
    settings = {"GEO_LIDAR": True, "GEO_SHELL": True}
    lidar = {"project": "P_2019", "year": 2019, "shell": {"method": "m"}, "settings": settings}
    got = gather_summary(gather(lidar=lidar), pin())
    assert got is not None and got.lidar is not None
    assert got.lidar == {
        **trace.lidar_trace([], lidar),
        "settings": settings,
    }
    assert (got.lidar["outcome"], got.lidar["shell"], got.stale) == ("used", "drafted", False)
    assert (got.status, got.code, got.requested_at) == ("succeeded", E.GEO_COMPLETED, T0)


def test_a_record_from_before_the_settings_were_stored_says_null() -> None:
    got = gather_summary(gather(lidar={"project": "P_2019"}), pin())
    assert got is not None and got.lidar is not None and got.lidar["settings"] is None
    none = gather_summary(gather(sources=[{"kind": "lidar", "status": "none"}]), pin())
    assert none is not None and none.lidar is not None
    assert (none.lidar["outcome"], none.lidar["settings"]) == ("none", None)


@pytest.mark.parametrize("status", ["queued", "running", "failed"])
def test_a_gather_that_has_not_succeeded_has_no_lidar_to_report(status: str) -> None:
    lidar = {"project": "P_2019"}  # never stored on such a row; not reported if it were
    got = gather_summary(gather(status=status, lidar=lidar, finished_at=None), pin())
    assert got is not None and got.lidar is None and got.finished_at is None


def test_stale_is_a_pin_now_more_than_a_metre_from_where_the_gather_looked() -> None:
    def stale(p: Any) -> bool:
        got = gather_summary(gather(), p)
        assert got is not None
        return got.stale

    metre = 1 / 111_195  # a metre of latitude, in degrees
    assert stale(pin(lat=40.0 + 0.9 * metre)) is False
    assert stale(pin(lat=40.0 + 1.2 * metre)) is True
    assert stale(pin(lon=-90.0 + 2 * metre)) is True
    assert stale(pin(lat=None, lon=None)) is True  # the pin lost its point
    assert stale(None) is False  # no pin to be away from


# --------------------------------------------------------------------------- the cursor


def test_a_cursor_round_trips_its_study() -> None:
    ident = uuid.uuid4()
    at = datetime(2026, 12, 1, 7, 30, 15, 123456, tzinfo=timezone(timedelta(hours=-5)))
    cursor = encode_cursor(SimpleNamespace(created_at=at, id=ident))  # type: ignore[arg-type]
    assert cursor == f"2026-12-01T12:30:15.123456+00:00|{ident}"
    assert decode_cursor(cursor) == (at.astimezone(UTC), ident)
    assert len(cursor) <= 80  # the route's bound on the parameter


@pytest.mark.parametrize(
    "cursor",
    [
        "x",
        "|",
        "2026-12-01T12:30:15+00:00",
        f"2026-12-01T12:30:15+00:00|{'0' * 31}",
        f"2026-12-01T12:30:15|{uuid.UUID(int=1)}",  # no offset
        f"not-a-time|{uuid.UUID(int=1)}",
        f"0001-01-01T00:00:00+23:59|{uuid.UUID(int=1)}",  # before the first day in UTC
        f"2026-12-01T12:30:15+00:00|{str(uuid.UUID(int=10)).upper()}",  # not as written
        f"2026-12-01T12:30:15+00:00|{uuid.UUID(int=1).hex}",
        f"2026-12-01T12:30:15+00:00|{uuid.UUID(int=1)}|more",
    ],
)
def test_a_cursor_this_list_did_not_issue_is_refused(cursor: str) -> None:
    with pytest.raises(ValueError):
        decode_cursor(cursor)
