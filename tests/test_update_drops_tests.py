"""``--update RUN --no-explain-tests`` takes a map that explained its tests to one that indexes them."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import catalog_query, cli, host_run
from test_growth import _file, _repo, _run


@pytest.fixture()
def explained(tmp_path) -> tuple[Path, Path]:
    repo = _repo(tmp_path, files=6)
    for number in range(3):
        path = repo / "tests" / f"test_part_{number:02}.py"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"from pkg.part_{number:02} import step_{number:02}_0\n\n\n"
                        f"def test_step_{number}():\n    assert step_{number:02}_0(1) == 1\n", encoding="utf-8")
    first = Path(host_run.plan(repo, tmp_path / "first", review="none", jobs=8, explain_tests=True)["run_dir"])
    _run(first)
    return repo, first


def _units(run: Path) -> dict[str, str]:
    return {uid: row["explain"] for uid, row in json.loads((run / "catalog.json").read_text())["units"].items()}


def test_the_test_units_go_and_the_production_units_stay_word_for_word(tmp_path, explained, capsys):
    repo, first = explained
    assert any(uid.startswith("tests/") for uid in _units(first))
    second = tmp_path / "second"
    assert cli.main(["host", "plan", str(repo), "--run-dir", str(second), "--update", str(first), "--no-explain-tests"]) == 0
    said = json.loads(capsys.readouterr().out)
    assert (said["explain_tests"], said["tests_skipped_count"]) == (False, 3)
    assert said["update"]["units_kept"] == len([uid for uid in _units(first) if uid.startswith("pkg/")])
    handed = _run(second)
    assert not [task for task in handed if task.startswith(("module", "repair"))]  # no code is read again
    before = {uid: text for uid, text in _units(first).items() if uid.startswith("pkg/")}
    assert _units(second) == before
    pages = "".join(page.read_text() for page in (second / "docs/nodes").glob("*.md"))
    assert "test_step_0" not in pages
    moves = json.loads((second / "docs/symbol_moves.json").read_text())["moves"]
    removed = [row for row in moves if row["symbol_id"].startswith("tests/")]
    assert removed and all(row["deleted"] for row in removed)
    assert host_run.verify(second)["ok"]
    record = catalog_query.query(second, "step_00_0")
    assert record["tested_by"][0]["test"] == "tests/test_part_00.py::function::test_step_0"
    third = Path(host_run.plan(repo, tmp_path / "third", review="none", update_from=second)["run_dir"])
    assert "test_files" in json.loads((third / "host/state.json").read_text())  # later updates keep the choice


def test_without_the_flag_an_update_keeps_what_the_earlier_run_did(tmp_path, explained):
    repo, first = explained
    for flags, skipped in (({}, False), ({"explain_tests": True}, False), ({"explain_tests": False}, True)):
        run = tmp_path / f"run{len(flags)}{skipped}"
        host_run.plan(repo, run, review="none", update_from=first, **flags)
        assert ("test_files" in json.loads((run / "host/state.json").read_text())) is skipped


def test_an_update_that_still_explains_tests_names_the_way_out(tmp_path, explained, capsys):
    repo, first = explained
    assert cli.main(["host", "plan", str(repo), "--run-dir", str(tmp_path / "second"), "--update", str(first)]) == 0
    assert "--no-explain-tests" in capsys.readouterr().err
