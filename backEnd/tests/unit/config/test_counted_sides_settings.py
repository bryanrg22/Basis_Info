"""``COUNTED_SIDES`` (EVAL_REPORT 191): ``off`` by default, ``max`` reachable by the
environment, anything else refused; and the example file names it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from basis.config import ConfigError, load_settings, reset_settings


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.delenv("COUNTED_SIDES", raising=False)
    monkeypatch.delenv("COUNTED_ITEMS", raising=False)
    monkeypatch.setenv("BASIS_ENV", "test")
    monkeypatch.chdir(tmp_path)
    reset_settings()
    yield monkeypatch
    reset_settings()


def test_off_is_the_default(env: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert (settings.counted_sides, settings.counted_items) == ("off", "once")


def test_max_is_reachable_and_leaves_counted_items_alone(env: pytest.MonkeyPatch) -> None:
    env.setenv("COUNTED_SIDES", "max")
    reset_settings()
    settings = load_settings()
    assert (settings.counted_sides, settings.counted_items) == ("max", "once")


@pytest.mark.parametrize("value", ["on", "true", "MAX", "median", "union", "1"])
def test_another_value_is_refused(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("COUNTED_SIDES", value)
    reset_settings()
    with pytest.raises((ValidationError, ConfigError)):
        load_settings()


def test_the_example_file_and_the_settings_comment_name_it() -> None:
    backend = Path(__file__).resolve().parents[3]
    assert "\nCOUNTED_SIDES=\n" in (backend / ".env.example").read_text()
    assert "# COUNTED_SIDES (EVAL_REPORT 191" in (backend / "basis" / "config.py").read_text()
