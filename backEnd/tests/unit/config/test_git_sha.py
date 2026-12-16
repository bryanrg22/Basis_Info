"""Why a local run recorded ``workflow_version`` ``unknown``, and the fix (EVAL_REPORT 166).

``GIT_SHA`` is passed only by CI's image build; a stack run from a checkout had none, so every
run and every paid call it made named no commit (9 of 17 runs on the local copy). With
``BASIS_ENV=dev`` and no value, the settings now read the checkout: ``git rev-parse HEAD``,
``-dirty`` when the package has a change not committed (staged, unstaged or a new file), and
``unknown`` still where git cannot say. A value given always wins; ``test``, ``staging`` and
``prod`` take only what the environment gives.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from basis import config
from basis.config import UNKNOWN_SHA, load_settings, reset_settings, sha_of


def git(directory: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
        cwd=directory,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    git(repo, "init", "-q")
    (repo / "pkg" / "a.py").write_text("x = 1\n")
    (repo / ".gitignore").write_text("*.log\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "first")
    return repo


def test_a_clean_checkout_names_its_commit(checkout: Path) -> None:
    head = git(checkout, "rev-parse", "HEAD")
    assert sha_of(checkout / "pkg") == head and len(head) == 40


@pytest.mark.parametrize("change", ["unstaged", "staged", "new file"])
def test_a_change_not_committed_is_dirty(checkout: Path, change: str) -> None:
    head = git(checkout, "rev-parse", "HEAD")
    if change == "new file":
        (checkout / "pkg" / "b.py").write_text("y = 2\n")
    else:
        (checkout / "pkg" / "a.py").write_text("x = 2\n")
        if change == "staged":
            git(checkout, "add", "pkg/a.py")
    assert sha_of(checkout / "pkg") == f"{head}-dirty"


def test_an_ignored_file_or_a_change_outside_the_package_is_not_dirty(checkout: Path) -> None:
    head = git(checkout, "rev-parse", "HEAD")
    (checkout / "pkg" / "run.log").write_text("ignored\n")
    (checkout / "README").write_text("outside the package\n")
    assert sha_of(checkout / "pkg") == head


def test_outside_a_checkout_git_cannot_say(tmp_path: Path) -> None:
    assert sha_of(tmp_path) is None
    assert sha_of(tmp_path / "missing") is None


def test_a_repository_with_no_commit_cannot_say(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    assert sha_of(tmp_path) is None


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.delenv("GIT_SHA", raising=False)
    monkeypatch.chdir(tmp_path)  # no .env file
    reset_settings()
    yield monkeypatch
    reset_settings()


@pytest.mark.parametrize("given", [None, "", "unknown"])
def test_dev_without_a_value_reads_the_checkout(env: pytest.MonkeyPatch, given: str | None) -> None:
    env.setenv("BASIS_ENV", "dev")
    if given is not None:
        env.setenv("GIT_SHA", given)
    env.setattr(config, "checkout_sha", lambda: "a" * 40 + "-dirty")
    assert load_settings().git_sha == "a" * 40 + "-dirty"


def test_dev_where_git_cannot_say_stays_unknown(env: pytest.MonkeyPatch) -> None:
    env.setenv("BASIS_ENV", "dev")
    env.setattr(config, "checkout_sha", lambda: None)
    assert load_settings().git_sha == UNKNOWN_SHA


def test_a_given_value_wins_in_dev(env: pytest.MonkeyPatch) -> None:
    env.setenv("BASIS_ENV", "dev")
    env.setenv("GIT_SHA", "from-ci")
    env.setattr(config, "checkout_sha", lambda: "b" * 40)
    assert load_settings().git_sha == "from-ci"


def test_test_env_never_reads_the_checkout(env: pytest.MonkeyPatch) -> None:
    env.setenv("BASIS_ENV", "test")
    env.setattr(config, "checkout_sha", lambda: "c" * 40)
    assert load_settings().git_sha == UNKNOWN_SHA


def test_this_checkout_is_read_once_per_process() -> None:
    config.checkout_sha.cache_clear()
    first = config.checkout_sha()
    assert config.checkout_sha() == first
    assert config.checkout_sha.cache_info().hits == 1
