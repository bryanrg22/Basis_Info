"""``SITE_ITEMS`` (EVAL_REPORT 119): ``suggest`` by default (nothing is folded until the
engineer says so, 119.8), the two other paths reachable by the environment, anything else
refused; and the example file names it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from basis.config import ConfigError, load_settings, reset_settings
from basis.domain import site_items


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.delenv("SITE_ITEMS", raising=False)
    monkeypatch.setenv("BASIS_ENV", "test")
    monkeypatch.chdir(tmp_path)
    reset_settings()
    yield monkeypatch
    reset_settings()


def test_suggest_is_the_default(env: pytest.MonkeyPatch) -> None:
    assert load_settings().site_items == "suggest"


@pytest.mark.parametrize("value", site_items.MODES)
def test_each_path_is_reachable(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("SITE_ITEMS", value)
    reset_settings()
    assert load_settings().site_items == value


@pytest.mark.parametrize("value", ["on", "off", "ONCE", "merge", "true"])
def test_another_value_is_refused(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("SITE_ITEMS", value)
    reset_settings()
    with pytest.raises((ValidationError, ConfigError)):
        load_settings()


def test_the_example_file_and_the_settings_comment_name_it() -> None:
    backend = Path(__file__).resolve().parents[3]
    assert "\nSITE_ITEMS=\n" in (backend / ".env.example").read_text()
    comment = (backend / "basis" / "config.py").read_text()
    assert "# SITE_ITEMS (EVAL_REPORT 119" in comment
