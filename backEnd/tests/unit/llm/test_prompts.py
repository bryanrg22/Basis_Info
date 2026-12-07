"""The prompt registry: versions, ``latest``, and released files that cannot change."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from basis.llm import prompts
from basis.llm.prompts import Prompt, PromptError, latest, load, version_number, versions
from basis.vision.analyze import PROMPT_VERSION, released_prompt

PROMPTS_DIR = Path(prompts.__file__).resolve().parents[1] / "prompts"


def test_every_file_is_released_and_every_release_has_its_file() -> None:
    on_disk = prompts.files_on_disk()
    released = {name: sorted(v, key=version_number) for name, v in prompts.manifest().items()}
    assert on_disk == released


@pytest.mark.parametrize(
    ("name", "version"),
    [(name, version) for name, vs in prompts.manifest().items() for version in vs],
)
def test_released_prompts_are_unchanged(name: str, version: str) -> None:
    """Immutability: the bytes of a released version match the manifest's sha256.

    If this fails, a released prompt was edited. Revert the edit and add the next version
    (``<name>/v<N+1>.md`` plus its manifest entry) instead.
    """
    data = (PROMPTS_DIR / name / f"{version}.md").read_bytes()
    assert hashlib.sha256(data).hexdigest() == prompts.manifest()[name][version]
    assert load(name, version).sha256 == prompts.manifest()[name][version]


def test_the_prompts_this_stage_uses_exist() -> None:
    # v2 is released for evaluation (evals.predict_photos --prompt v2); the pipeline stays
    # pinned to PROMPT_VERSION until a version wins (basis.vision.analyze.released_prompt).
    assert latest("photo_analysis").version_id == "photo_analysis/v2"
    assert released_prompt().version_id == f"photo_analysis/{PROMPT_VERSION}"
    assert latest("appraisal_field_fallback").version_id == "appraisal_field_fallback/v1"
    # room_inventory/v2-v3, photo_overlap/v1 and surface_material/v1-v3 are released for
    # evaluation (EVAL_REPORT section 16); evals.predict_rooms pins --room-prompt v1 by default.
    # room_inventory/v4 and outside_elevations/v1 are released for the outside-count
    # evaluation (EVAL_REPORT 121); the pipeline stays pinned to ROOM_PROMPT_VERSION v3.
    assert latest("room_inventory").version_id == "room_inventory/v4"
    assert load("room_inventory", "v3").version_id == "room_inventory/v3"
    assert latest("outside_elevations").version_id == "outside_elevations/v1"
    assert load("room_inventory", "v1").version_id == "room_inventory/v1"
    assert latest("photo_overlap").version_id == "photo_overlap/v1"
    assert latest("surface_material").version_id == "surface_material/v3"


def test_latest_is_the_highest_version(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = {"demo": {"v2": "b", "v10": "c", "v1": "a"}}
    monkeypatch.setattr(prompts, "manifest", lambda: fake)
    assert versions("demo") == ["v1", "v2", "v10"]


def test_an_edited_release_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    load.cache_clear()
    real = prompts.manifest()
    tampered = {**real, "photo_analysis": {"v1": "0" * 64}}
    monkeypatch.setattr(prompts, "manifest", lambda: tampered)
    try:
        with pytest.raises(PromptError, match="changed after release"):
            load("photo_analysis", "v1")
    finally:
        load.cache_clear()


@pytest.mark.parametrize(
    ("name", "version", "message"),
    [
        ("photo_analysis", "v99", "not released"),
        ("nope", "v1", "not released"),
        ("photo_analysis", "1", "of the form"),
        ("../etc", "v1", "invalid prompt name"),
    ],
)
def test_lookup_errors(name: str, version: str, message: str) -> None:
    with pytest.raises(PromptError, match=message):
        load(name, version)


def test_unknown_name_has_no_versions() -> None:
    with pytest.raises(PromptError):
        versions("nope")


def test_prompt_identity() -> None:
    prompt = latest("photo_analysis")
    assert isinstance(prompt, Prompt) and prompt.text.strip()
    assert prompt.version_id == f"{prompt.name}/{prompt.version}"
