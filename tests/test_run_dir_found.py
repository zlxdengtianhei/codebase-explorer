"""Inside a mapped repository a lookup needs no --run-dir: it takes the newest finished run."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from cbe import cli, host_run
from test_growth import _repo, _run


@pytest.fixture()
def mapped(tmp_path, monkeypatch) -> tuple[Path, Path]:
    repo = _repo(tmp_path, files=2)
    run = Path(host_run.plan(repo, review="none", jobs=8)["run_dir"])
    _run(run)
    monkeypatch.chdir(repo / "pkg")
    return repo, run


COMMANDS = [["query", "step_00_0"], ["find", "step_00_0"], ["source", "--id", "step_00_0"], ["stale"], ["ask", "step_00_0"]]


@pytest.mark.parametrize("command", COMMANDS, ids=lambda command: command[0])
def test_a_lookup_from_a_folder_inside_the_repository(mapped, capsys, command):
    _, run = mapped
    assert cli.main([command[0], "--run-dir", str(run), *command[1:]]) == 0
    named = capsys.readouterr()
    assert cli.main(command) == 0
    found = capsys.readouterr()
    assert (found.out, found.err) == (named.out, named.err) and found.out


def test_a_newer_run_that_is_not_finished_is_passed_over_and_named(mapped, capsys):
    repo, run = mapped
    planned = host_run.plan(repo, review="none", jobs=8)["run_dir"]
    assert host_run.latest_run(repo) == Path(planned)
    assert cli.main(["query", "step_00_0"]) == 0
    captured = capsys.readouterr()
    assert "step_00_0" in captured.out and str(run) in captured.err and Path(planned).name in captured.err


def test_the_newest_of_two_finished_runs_is_taken(mapped):
    repo, run = mapped
    second = Path(host_run.plan(repo, review="none", jobs=8, update_from=run)["run_dir"])
    _run(second)
    host_run.render(run)  # rendering the older one again does not make it the newest
    assert host_run.latest_finished(repo / "pkg")[0] == second


@pytest.mark.parametrize("command", [command for command in COMMANDS if command[0] != "find"], ids=lambda command: command[0])
@pytest.mark.parametrize("below", ["", "pkg"])
def test_a_repository_given_by_path_is_looked_up_the_same_way(mapped, tmp_path, monkeypatch, capsys, command, below):
    """From anywhere, and past a newer run that is only planned."""
    repo, run = mapped
    newer = Path(host_run.plan(repo, review="none", jobs=8)["run_dir"])
    monkeypatch.chdir(tmp_path)
    assert cli.main([*command, "--repo", str(repo / below)]) == 0
    found = capsys.readouterr()
    assert str(run) in found.err and newer.name in found.err
    assert cli.main([command[0], "--run-dir", str(run), *command[1:]]) == 0
    assert capsys.readouterr().out == found.out


def test_a_checkout_without_a_map_is_read_with_the_map_of_the_current_folder(mapped, tmp_path, capsys):
    other = tmp_path / "other"
    shutil.copytree(mapped[0], other, ignore=shutil.ignore_patterns(".codebase-analysis"))
    assert cli.main(["query", "step_00_0", "--repo", str(other)]) == 0
    assert "step_00_0" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:  # `stale` compares a repository with its own map
        cli.main(["stale", "--repo", str(other)])
    assert exc.value.code == 2 and "no finished map" in capsys.readouterr().err


@pytest.mark.parametrize("command", COMMANDS, ids=lambda command: command[0])
def test_without_a_finished_run_the_command_says_what_to_give(tmp_path, monkeypatch, capsys, command):
    repo = _repo(tmp_path, files=1)
    host_run.plan(repo, review="none", jobs=8)
    monkeypatch.chdir(repo)
    with pytest.raises(SystemExit) as exc:
        cli.main(command)
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "no finished map" in error and "--run-dir" in error
