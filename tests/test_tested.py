"""Test code is indexed and linked to what it reaches; the map explains production code only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import catalog_query, host_run, tested
from test_growth import _file, _nodes, _repo, _run, _where


@pytest.mark.parametrize("path", [
    "tests/test_a.py", "test/a.c", "t/basic.pl", "testing/plugin.py", "pint/testsuite/helpers.py", "src/__tests__/a.ts",
    "src/a.test.ts", "src/a.spec.tsx", "pkg/a_test.go", "crate/tests/it.rs", "src/net/tests.rs", "conftest.py",
    "a/test_b.py", "app/models_test.py", "spec/a_spec.rb", "src/FooTest.java", "Lib.Tests/Foo.cs", "a/testdata/x.go",
    "web/fixtures/x.js", "app/tests.py"])
def test_a_test_path(path):
    assert tested.is_test_path(path)


@pytest.mark.parametrize("path", [
    "src/a.py", "pint/testing.py", "numpy/testing/utils.py", "src/latest.py", "src/contest.go", "src/protest/a.py",
    "src/attest.rs", "werkzeug/test.py", "src/inspector.py", "src/Latest.java", "tox/pytest.py", "src/spectrum.ts",
    "src/testimonials/list.tsx", "t.py"])
def test_a_production_path(path):
    assert not tested.is_test_path(path)


def _tests(repo: Path, body: str = "    assert step_00_0(1) == 1\n", name: str = "test_part_00.py") -> None:
    path = repo / "tests" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"from pkg.part_00 import step_00_0, step_00_1\n\n\ndef test_step_zero():\n{body}\n\n"
                    "def test_other():\n    assert step_00_1(1) == 2\n", encoding="utf-8")


def _graph(repo: Path, path: Path) -> Path:
    from cbe.cli import main

    assert main(["graph", "build", str(repo), "--backend", "ast", "--output", str(path)]) == 0
    return path


def _map(tmp_path: Path, repo: Path, name: str, **options) -> tuple[Path, list[str]]:
    graph = _graph(repo, tmp_path / f"{name}.graph.json")
    run = Path(host_run.plan(repo, tmp_path / name, review="none", jobs=8, graph_path=graph, **options)["run_dir"])
    return run, _run(run)


def _pages(run: Path) -> dict[str, str]:
    return {path.name: path.read_text() for path in sorted((run / "docs/nodes").glob("*.md"))}


def test_the_map_of_a_repository_does_not_change_when_it_gets_tests(tmp_path):
    repo = _repo(tmp_path)
    bare, _ = _map(tmp_path, repo, "bare")
    _tests(repo)
    run, _ = _map(tmp_path, repo, "with")
    prompts = "".join(path.read_text() for path in (run / "host/tasks").glob("*.md"))
    assert "test_step_zero" not in prompts and "tests/test_part_00.py" not in prompts
    assert _where(run) == _where(bare)
    assert not any("test_part_00" in text for text in _pages(run).values())


def test_test_code_can_still_be_found_read_and_asked_what_it_covers(tmp_path):
    repo = _repo(tmp_path)
    _tests(repo)
    run, _ = _map(tmp_path, repo, "run")
    found = catalog_query.find(run, "test_step_zero")
    assert found[0]["id"] == "tests/test_part_00.py::function::test_step_zero"
    subject = catalog_query.query(run, "step_00_0")
    assert [row["test"] for row in subject["tested_by"]] == [found[0]["id"]]
    text = catalog_query.query_text(subject)
    assert f"tested_by: {found[0]['id']}" in text
    test = catalog_query.query(run, found[0]["id"])
    assert "assert step_00_0(1) == 1" in json.dumps(test["live_source"])
    assert [row["id"] for row in test["tests"]] == ["pkg/part_00.py::function::step_00_0"]
    assert "tested_by" not in catalog_query.query(run, "step_07_0")
    checks = {row["check"]: row["ok"] for row in host_run.verify(run)["checks"]}
    assert checks["test_code_indexed_not_explained"] and checks["each_file_in_exactly_one_module"]


def test_a_commit_that_changes_only_tests_asks_no_model_and_changes_no_page(tmp_path):
    repo = _repo(tmp_path)
    _tests(repo)
    first, _ = _map(tmp_path, repo, "first")
    _tests(repo, "    assert step_00_0(2) == 2\n    assert step_00_1(0) == 1\n")
    _tests(repo, name="test_more.py")
    second, handed = _map(tmp_path, repo, "second", update_from=first)
    assert handed == [] and _pages(second) == _pages(first) and _nodes(second) == _nodes(first)
    covering = {row["test"] for row in catalog_query.query(second, "step_00_1")["tested_by"]}
    assert covering == {"tests/test_part_00.py::function::test_step_zero", "tests/test_part_00.py::function::test_other",
                        "tests/test_more.py::function::test_other"}


def test_explain_tests_gives_test_code_pages_and_an_update_keeps_the_choice(tmp_path):
    repo = _repo(tmp_path)
    _tests(repo)
    first, _ = _map(tmp_path, repo, "first", explain_tests=True)
    assert "test_step_zero" in _where(first)
    _file(repo, "part_07.py", ["step_07_0", "step_07_1", "step_07_2", "step_07_new"])
    second, _ = _map(tmp_path, repo, "second", update_from=first)
    assert _where(second)["test_step_zero"] == _where(first)["test_step_zero"]
    assert [row["test"] for row in catalog_query.query(second, "step_00_0")["tested_by"]] == [
        "tests/test_part_00.py::function::test_step_zero"]


def test_a_repository_that_is_all_tests_is_explained(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n\n\ndef test_b():\n    assert 2\n")
    run = Path(host_run.plan(repo, tmp_path / "run", review="none", jobs=2)["run_dir"])
    _run(run)
    assert set(_where(run)) == {"test_a", "test_b"}


def test_a_method_the_graph_cannot_resolve_is_linked_by_name():
    inventory = {path: {"symbols": [{"id": f"{path}::{kind}::{name}", "name": name, "kind": kind, "lines": [[1, 3]]}
                                    for kind, name in rows]}
                 for path, rows in {"lib/unit.py": [("class", "Unit"), ("method", "Unit.simplify")],
                                    "lib/other.py": [("method", "Other.simplify")],
                                    "tests/test_unit.py": [("function", "test_simplify")]}.items()}
    links = tested.index(inventory, {}, {"tests/test_unit.py": "def test_simplify(ureg):\n    q = ureg.m\n    q.simplify()\n"})
    assert links == {"lib/unit.py::method::Unit.simplify": [{"test": "tests/test_unit.py::function::test_simplify", "by": "name"}]}


def test_a_long_name_with_one_definition_needs_no_import_to_be_linked():
    inventory = {path: {"symbols": [{"id": f"{path}::method::{name}", "name": name, "kind": "method", "lines": [[1, 2]]}]}
                 for path, name in {"lib/plain.py": "Quantity.to_base_units", "lib/a.py": "A.get",
                                    "testsuite/test_flow.py": "TestFlow.test_x"}.items()}
    links = tested.index(inventory, {}, {"testsuite/test_flow.py": "def test_x(q):\n    q.to_base_units().get(1)\n"})
    assert list(links) == ["lib/plain.py::method::Quantity.to_base_units"]


def test_the_command_line_takes_the_choice(tmp_path, capsys):
    from cbe import cli

    repo = _repo(tmp_path, files=2)
    _tests(repo)
    for number, (flag, indexed) in enumerate((([], 1), (["--explain-tests"], 0))):
        assert cli.main(["host", "plan", str(repo), "--run-dir", str(tmp_path / f"run{number}"), *flag]) == 0
        assert json.loads(capsys.readouterr().out)["test_files_indexed"] == indexed
