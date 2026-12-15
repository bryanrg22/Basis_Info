"""Helpers for the tests that compare what two settings store (EVAL_REPORT 161).

Since section 161 a lidar record carries the settings its gather ran under
(``lidar["settings"]``) and a drafted row the three draft settings (on its inputs and on its
record). Two runs that differ in one setting therefore differ in that one recorded value, and
in nothing else: these helpers say exactly that, so "stored the same on and off" stays a
whole-record comparison and the one recorded difference is asserted, not ignored."""

from __future__ import annotations

from typing import Any

from basis.domain import measure_drafts as md
from basis.geo import trace

DRAFT_SETTINGS = tuple(md.draft_settings("draft", "off", "eave"))


def changed(a: dict[str, Any], b: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """The settings two records disagree on: ``{name: (a's, b's)}``. Both must list the same
    settings."""
    assert set(a) == set(b)
    return {k: (a[k], b[k]) for k in a if a[k] != b[k]}


def lidar_differs_only_in(
    one: dict[str, Any], other: dict[str, Any], **expected: tuple[Any, Any]
) -> None:
    """Two stored lidar records are the same record apart from the named settings."""
    assert changed(one[trace.SETTINGS], other[trace.SETTINGS]) == expected
    strip = lambda r: {k: v for k, v in r.items() if k != trace.SETTINGS}  # noqa: E731
    assert strip(one) == strip(other)


def inputs_without_settings(inputs: dict[str, Any]) -> dict[str, Any]:
    assert set(DRAFT_SETTINGS) <= set(inputs)
    return {k: v for k, v in inputs.items() if k not in DRAFT_SETTINGS}


def record_without_settings(record: dict[str, Any]) -> dict[str, Any]:
    assert set(record[md.SETTINGS]) == set(DRAFT_SETTINGS)
    return {k: v for k, v in record.items() if k != md.SETTINGS}


def draft_differs_only_in(one: md.Draft, other: md.Draft, **expected: tuple[str, str]) -> None:
    """Two drafted rows are the same row apart from the named draft settings, which both the
    inputs and the record state."""
    names = {k.upper(): v for k, v in expected.items()}
    for a, b in (
        ({k: one.inputs[k] for k in DRAFT_SETTINGS}, {k: other.inputs[k] for k in DRAFT_SETTINGS}),
        (one.record[md.SETTINGS], other.record[md.SETTINGS]),
    ):
        assert changed(a, b) == names
    assert (one.quantity, one.formula, one.measurement) == (
        other.quantity,
        other.formula,
        other.measurement,
    )
    assert record_without_settings(one.record) == record_without_settings(other.record)
