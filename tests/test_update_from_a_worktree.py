"""An update knows its repository by git identity, not by the path of the checkout."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from cbe import host_run
from test_growth import _file, _repo, _run
from test_source_selection import _git


def _plan(repo: Path, run: Path, before: Path | None = None) -> Path:
    return Path(host_run.plan(repo, run, review="none", jobs=8, update_from=before)["run_dir"])


def _pages(run: Path) -> dict[str, str]:
    return {uid.split("::")[2]: row["page"] for uid, row in json.loads((run / "catalog.json").read_text())["units"].items()}


@pytest.fixture()
def mapped(tmp_path) -> tuple[Path, Path]:
    repo = _repo(tmp_path)
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "one")
    run = _plan(repo, tmp_path / "run1")
    _run(run)
    return repo, run


def test_a_worktree_of_the_repository_can_be_updated(tmp_path, mapped):
    repo, first = mapped
    tree = tmp_path / "other-checkout"
    _git(repo, "worktree", "add", "-q", str(tree), "-b", "side")
    _file(tree, "part_07.py", ["step_07_0", "step_07_1", "step_07_2", "step_07_new"])
    second = _plan(tree, tmp_path / "run2", first)
    handed = _run(second)
    assert "step_07_new" in _pages(second) and len(handed) < 5
    assert {name: page for name, page in _pages(second).items() if name != "step_07_new"} == _pages(first)
    _git(repo, "worktree", "remove", "--force", str(tree))
    third = _plan(repo, tmp_path / "run3", second)  # the checkout the earlier run read is gone
    assert third.is_dir()


def test_another_repository_and_another_folder_are_refused(tmp_path, mapped):
    repo, first = mapped
    clone = tmp_path / "clone"
    shutil.copytree(repo, clone)
    for other in (clone, repo / "pkg"):
        with pytest.raises(host_run.HostRunError, match="same repository"):
            _plan(other, tmp_path / f"run-{other.name}", first)


def test_outside_git_only_the_same_path_is_the_same_repository(tmp_path):
    repo = _repo(tmp_path)
    first = _plan(repo, tmp_path / "run1")
    _run(first)
    assert _plan(repo, tmp_path / "run2", first).is_dir()
    moved = tmp_path / "moved"
    shutil.copytree(repo, moved)
    with pytest.raises(host_run.HostRunError, match="same repository"):
        _plan(moved, tmp_path / "run3", first)
