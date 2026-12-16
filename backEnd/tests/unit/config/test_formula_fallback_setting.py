"""``MEASURE_FORMULA_FALLBACK`` (EVAL_REPORT 169): off unless set (no formula stands in for an
outside measurement), the old formulas reachable with ``true``, the empty line the example file
ships to be filled in (as every true/false setting's: CORRECTIONS_STAND, GEO_SHELL), anything
else refused; and the example file and the settings comment name
it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from basis.config import ConfigError, Settings, load_settings, reset_settings


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.delenv("MEASURE_FORMULA_FALLBACK", raising=False)
    monkeypatch.setenv("BASIS_ENV", "test")
    monkeypatch.chdir(tmp_path)
    reset_settings()
    yield monkeypatch
    reset_settings()


def test_off_is_the_default(env: pytest.MonkeyPatch) -> None:
    assert load_settings().measure_formula_fallback is False
    assert Settings.model_fields["measure_formula_fallback"].default is False


@pytest.mark.parametrize(
    ("value", "expected"), [("true", True), ("false", False), ("1", True), ("0", False)]
)
def test_each_value(env: pytest.MonkeyPatch, value: str, expected: bool) -> None:
    env.setenv("MEASURE_FORMULA_FALLBACK", value)
    reset_settings()
    assert load_settings().measure_formula_fallback is expected


@pytest.mark.parametrize("value", ["formulas", "sometimes", "2"])
def test_another_value_is_refused(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("MEASURE_FORMULA_FALLBACK", value)
    reset_settings()
    with pytest.raises((ValidationError, ConfigError)):
        load_settings()


def test_the_example_file_and_the_settings_comment_name_it() -> None:
    backend = Path(__file__).resolve().parents[3]
    assert "\nMEASURE_FORMULA_FALLBACK=\n" in (backend / ".env.example").read_text()
    comment = (backend / "basis" / "config.py").read_text()
    assert "# MEASURE_FORMULA_FALLBACK (false; EVAL_REPORT 169" in comment
