"""``ROW_ORDER`` (EVAL_REPORT 118): ``stable`` unless set, ``id`` is the order before, and
nothing else is accepted."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pydantic import ValidationError

from basis.config import ConfigError, Settings, load_settings, reset_settings


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.delenv("ROW_ORDER", raising=False)
    monkeypatch.setenv("BASIS_ENV", "test")
    reset_settings()
    yield monkeypatch
    reset_settings()


def test_stable_is_the_default(env: pytest.MonkeyPatch) -> None:
    assert load_settings().row_order == "stable"
    assert Settings.model_fields["row_order"].default == "stable"


def test_id_is_the_order_before(env: pytest.MonkeyPatch) -> None:
    env.setenv("ROW_ORDER", "id")
    assert load_settings().row_order == "id"


@pytest.mark.parametrize("value", ["random", "Stable", "true"])
def test_any_other_value_is_refused_at_startup(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("ROW_ORDER", value)
    with pytest.raises((ValidationError, ConfigError)):
        load_settings()
