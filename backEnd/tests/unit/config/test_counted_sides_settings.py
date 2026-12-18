"""``COUNTED_SIDES`` (EVAL_REPORT 191): ``off`` by default, ``max`` reachable by the
environment, anything else refused; and the example file names it. ``COUNTED_SIDES_TIE``
(EVAL_REPORT 192) the same, with ``image_match``."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from basis.config import ConfigError, load_settings, reset_settings


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.delenv("COUNTED_SIDES", raising=False)
    monkeypatch.delenv("COUNTED_SIDES_TIE", raising=False)
    monkeypatch.delenv("COUNTED_ITEMS", raising=False)
    monkeypatch.setenv("BASIS_ENV", "test")
    monkeypatch.chdir(tmp_path)
    reset_settings()
    yield monkeypatch
    reset_settings()


def test_off_is_the_default(env: pytest.MonkeyPatch) -> None:
    settings = load_settings()
    assert (settings.counted_sides, settings.counted_items) == ("off", "once")
    assert settings.counted_sides_tie == "off"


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


def test_image_match_is_reachable_and_leaves_the_side_rule_alone(env: pytest.MonkeyPatch) -> None:
    env.setenv("COUNTED_SIDES_TIE", "image_match")
    reset_settings()
    settings = load_settings()
    assert (settings.counted_sides_tie, settings.counted_sides) == ("image_match", "off")


@pytest.mark.parametrize("value", ["on", "true", "IMAGE_MATCH", "sift", "dinov2", "1"])
def test_another_tie_value_is_refused(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("COUNTED_SIDES_TIE", value)
    reset_settings()
    with pytest.raises((ValidationError, ConfigError)):
        load_settings()


def test_the_example_file_and_the_settings_comment_name_the_tie() -> None:
    backend = Path(__file__).resolve().parents[3]
    assert "\nCOUNTED_SIDES_TIE=\n" in (backend / ".env.example").read_text()
    assert "# COUNTED_SIDES_TIE (EVAL_REPORT 192" in (backend / "basis" / "config.py").read_text()
