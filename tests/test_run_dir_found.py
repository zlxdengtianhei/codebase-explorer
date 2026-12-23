"""Inside a mapped repository a lookup needs no --run-dir: it takes the newest finished run."""
from __future__ import annotations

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
