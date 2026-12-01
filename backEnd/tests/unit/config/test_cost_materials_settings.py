"""``COST_MATERIALS`` (EVAL_REPORT 117, docs/api/COST_MATERIALS.md): ``strict`` by default
(a material the cost table has no row for is not priced on another material's line), ``flag``
and ``label`` reachable, anything else refused at startup."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from basis.config import load_settings, reset_settings
from basis.domain.costs import DEFAULT_MATERIAL_PRICING, MATERIAL_PRICINGS


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.delenv("COST_MATERIALS", raising=False)
    monkeypatch.setenv("BASIS_ENV", "test")
    monkeypatch.chdir(tmp_path)
    reset_settings()
    yield monkeypatch
    reset_settings()


def test_strict_is_the_default_and_the_domains_default(env: pytest.MonkeyPatch) -> None:
    assert load_settings().cost_materials == "strict" == DEFAULT_MATERIAL_PRICING


@pytest.mark.parametrize("value", MATERIAL_PRICINGS)
def test_each_setting_is_reachable(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("COST_MATERIALS", value)
    assert load_settings().cost_materials == value


@pytest.mark.parametrize("value", ["on", "true", "STRICT", "material"])
def test_another_value_is_refused_at_startup(env: pytest.MonkeyPatch, value: str) -> None:
    env.setenv("COST_MATERIALS", value)
    with pytest.raises(ValidationError):
        load_settings()
