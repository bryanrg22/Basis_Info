"""``COUNTED_ITEMS`` (EVAL_REPORT 123): ``once`` by default, the two other paths reachable by
the environment, anything else refused; and the example file names it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from basis.config import ConfigError, load_settings, reset_settings
from basis.domain import counted_items


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.delenv("COUNTED_ITEMS", raising=False)
    monkeypatch.delenv("SITE_ITEMS", raising=False)
    monkeypatch.setenv("BASIS_ENV", "test")
    monkeypatch.chdir(tmp_path)
    reset_settings()
    yield monkeypatch
    reset_settings()


def test_once_is_the_default(env: pytest.MonkeyPatch) -> None:
    assert load_settings().counted_items == "once"


@pytest.mark.parametrize("value", counted_items.MODES)
def test_each_path_is_reachable_and_leaves_the_site_setting_alone(
    env: pytest.MonkeyPatch, value: str
) -> None:
    env.setenv("COUNTED_ITEMS", value)
    reset_settings()
    settings = load_settings()
    assert (settings.counted_items, settings.site_items) == (value, "suggest")


@pytest.mark.parametrize("value", ["on", "off", "ONCE", "fold", "true", "inside"])
def test_another_value_is_refused(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("COUNTED_ITEMS", value)
    reset_settings()
    with pytest.raises((ValidationError, ConfigError)):
        load_settings()


def test_the_example_file_and_the_settings_comment_name_it() -> None:
    backend = Path(__file__).resolve().parents[3]
    assert "\nCOUNTED_ITEMS=\n" in (backend / ".env.example").read_text()
    comment = (backend / "basis" / "config.py").read_text()
    assert "# COUNTED_ITEMS (EVAL_REPORT 123" in comment
