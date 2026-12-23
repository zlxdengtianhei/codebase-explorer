"""Test code is indexed and linked to what it reaches; the map explains production code only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import catalog_query, host_run, tested
from test_growth import _file, _nodes, _repo, _run, _where


@pytest.mark.parametrize("path", [
    "tests/test_a.py", "test/a.c", "t/basic.pl", "pint/testsuite/helpers.py", "src/__tests__/a.ts",
    "src/a.test.ts", "src/a.spec.tsx", "pkg/a_test.go", "crate/tests/it.rs", "src/net/tests.rs", "conftest.py",
    "a/test_b.py", "app/models_test.py", "spec/a_spec.rb", "src/FooTest.java", "Lib.Tests/Foo.cs", "a/testdata/x.go",
    "app/tests.py", "src/HTTPTest.java", "src/URLTest.kt", "Sources/JSONTests.swift", "src/ASTTest.kt", "src/SQLTests.cs",
    "src/OrderIT.java", "src/StackSpec.scala", "spec/support/db.rb", "src/a.spec.js", "lib/a.test.mjs", "e2e/login.ts",
    "tests/fixtures/app.py", "tests/test_runner.py", "src/test/java/PodSpec.java", "src/net_tests.rs"])
def test_a_test_path(path):
    assert tested.is_test_path(path)


@pytest.mark.parametrize("path", [
    "src/a.py", "pint/testing.py", "numpy/testing/utils.py", "src/latest.py", "src/contest.go", "src/protest/a.py",
    "src/attest.rs", "werkzeug/test.py", "src/inspector.py", "src/Latest.java", "tox/pytest.py", "src/spectrum.ts",
    "src/testimonials/list.tsx", "t.py", "response_spec.py", "app/spec/schema.py", "src/fixtures/loader.py", "test_runner.py",
    "src/spec/validator.py", "src/testing_utils.py", "src/test_utils.py", "web/fixtures/x.js", "spec/openapi.py",
    "src/crypto/e2e/session.ts", "src/PodSpec.java", "src/TypeSpec.kt", "src/EXIT.java", "src/AUDIT.kt", "src/Latest.kt",
    "src/Test.java", "testing/client.py"])
def test_a_production_path(path):
    assert not tested.is_test_path(path)


def test_a_top_level_testing_directory_is_a_suite_only_when_it_holds_tests_and_is_no_package():
    suite = ["src/a.py", "testing/test_a.py", "testing/plugin.py"]
    assert tested.test_paths(suite) == set(suite[1:])
    assert tested.test_paths([*suite, "testing/__init__.py"]) == {"testing/test_a.py"}
    assert tested.test_paths(["src/a.py", "testing/client.py"]) == set()


@pytest.mark.parametrize("text, marked", [
    ("#[cfg(test)]", True), ("#[cfg(all(test, not(miri)))]", True), ("#[cfg(all(unix, test))]", True), ("#[test]", True),
    ("#[tokio::test(flavor = \"multi_thread\")]", True), ("#[cfg(not(test))]", False),
    ("#[cfg(any(test, feature = \"mock\"))]", False), ("#[cfg(feature = \"test\")]", False),
    ("#[cfg(all(not(test), unix))]", False), ("#[derive(Debug)]", False)])
def test_a_rust_test_attribute(text, marked):
    assert tested.is_test_attribute(text) is marked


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
        said = json.loads(capsys.readouterr().out)
        assert (said["tests_skipped_count"], said["explain_tests"]) == (indexed, bool(flag))
        note = said.get("tests_skipped", "")
        assert ("1 test file(s)" in note and "--explain-tests" in note) if not flag else not note


def test_what_was_skipped_is_said_on_the_entry_page_in_the_summary_and_on_the_site(tmp_path):
    from cbe.site import build_site

    repo = _repo(tmp_path)
    _tests(repo)
    _tests(repo, name="test_more.py")
    run, _ = _map(tmp_path, repo, "run")
    names = ["tests/test_more.py", "tests/test_part_00.py"]
    index, listing = (run / "docs/INDEX.md").read_text(), (run / "docs/SKIPPED_TESTS.md").read_text()
    assert "2 test file(s)" in index and "--explain-tests" in index and "(SKIPPED_TESTS.md)" in index
    assert all(f"- `{name}`" in listing for name in names)
    summary = json.loads((run / "summary.json").read_text())
    assert (summary["explain_tests"], summary["tests_skipped_count"], summary["tests_skipped_files"]) == (False, 2, names)
    build_site(run, tmp_path / "site")
    assert 'href="SKIPPED_TESTS.html"' in (tmp_path / "site/index.html").read_text()
    assert all(name in (tmp_path / "site/SKIPPED_TESTS.html").read_text() for name in names)


def test_nothing_is_said_to_be_skipped_when_tests_are_explained_or_there_are_none(tmp_path):
    repo = _repo(tmp_path)
    bare, _ = _map(tmp_path, repo, "bare")
    _tests(repo)
    run, _ = _map(tmp_path, repo, "run", explain_tests=True)
    for each, explained in ((bare, False), (run, True)):
        summary = json.loads((each / "summary.json").read_text())
        assert (summary["explain_tests"], summary["tests_skipped_files"]) == (explained, []) and "tests_skipped" not in summary
        assert "Skipped by default" not in (each / "docs/INDEX.md").read_text()
        assert not (each / "docs/SKIPPED_TESTS.md").exists()


RUST = """use std::fmt;

pub fn walk(depth: u32) -> u32 {
    depth + 1
}

#[test]
fn walks_alone() {
    assert_eq!(walk(1), 2);
}

#[cfg(not(test))]
pub fn only_outside_tests() -> u32 {
    let first = 3;
    first + 4
}

#[cfg(test)]
mod tests {
    use super::*;

    fn helper_of_tests() -> u32 {
        7
    }

    #[test]
    fn walks_one_step() {
        assert_eq!(walk(helper_of_tests()), 8);
    }
}
"""


def _rust(tmp_path: Path) -> Path:
    pytest.importorskip("tree_sitter_rust")
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src/walk.rs").write_text(RUST)
    (repo / "src/plain.rs").write_text("pub fn plain(a: u32) -> u32 {\n    let b = a;\n    b + 2\n}\n")
    return repo


def test_tests_inside_a_rust_file_are_indexed_and_the_rest_of_the_file_is_explained(tmp_path):
    repo = _rust(tmp_path)
    run, _ = _map(tmp_path, repo, "run")
    prompts = "".join(path.read_text() for path in (run / "host/tasks").glob("*.md"))
    assert "walk" in prompts and "helper_of_tests" not in prompts and "walks_alone" not in prompts
    assert {name for name in _where(run) if name != "residual"} == {"walk", "only_outside_tests", "plain"}
    summary = json.loads((run / "summary.json").read_text())
    assert (summary["tests_skipped_files"], summary["tests_skipped_inside_files"]) == ([], ["src/walk.rs"])
    assert "`src/walk.rs`" in (run / "docs/SKIPPED_TESTS.md").read_text()
    covering = [row["test"] for row in catalog_query.query(run, "walk")["tested_by"]]
    assert covering == ["src/walk.rs::function::tests.walks_one_step", "src/walk.rs::function::walks_alone"]
    embedded = host_run.completion_prompt(Path(host_run.plan(repo, tmp_path / "script", review="none", driver="script")["run_dir"]),
                                          "module_1")[0]
    assert "pub fn walk" in embedded and "helper_of_tests" not in embedded and "use std::fmt" in embedded


def test_a_change_inside_a_rust_test_module_asks_no_model(tmp_path):
    repo = _rust(tmp_path)
    first, _ = _map(tmp_path, repo, "first")
    (repo / "src/walk.rs").write_text(RUST.replace("        7\n", "        6 + 1\n"))
    second, handed = _map(tmp_path, repo, "second", update_from=first)
    assert handed == [] and _where(second) == _where(first)


def test_explain_tests_explains_the_tests_inside_a_rust_file(tmp_path):
    repo = _rust(tmp_path)
    run, _ = _map(tmp_path, repo, "run", explain_tests=True)
    assert {"tests.walks_one_step", "walks_alone"} <= set(_where(run))
    (repo / "src/plain.rs").write_text("pub fn plain(a: u32) -> u32 {\n    let b = a;\n    b + 3\n}\n")
    second, _ = _map(tmp_path, repo, "second", update_from=run)
    assert "tests.walks_one_step" in _where(second) and json.loads((second / "summary.json").read_text())["explain_tests"]


def test_a_rust_file_over_the_read_limit_leaves_its_tests_out_of_every_part(tmp_path):
    repo = _rust(tmp_path)
    body = "".join(f"pub fn step_{n}(a: u32) -> u32 {{\n    let b = a * {n};\n    b + {n}\n}}\n\n" for n in range(60))
    (repo / "src/walk.rs").write_text(body + RUST)
    run = Path(host_run.plan(repo, tmp_path / "run", review="none", jobs=8, batch_target_tokens=600, batch_max_tokens=700)["run_dir"])
    state = json.loads((run / "host/state.json").read_text())
    held = [sid for module in state["modules"] for sid in (module.get("part") or {}).get("ids", [])]
    assert held and not any("::tests" in sid or "walks_alone" in sid for sid in held)
    _run(run)


def _inventory(files: dict[str, list[tuple]]) -> dict:
    return {path: {"symbols": [{"id": f"{path}::{kind}::{name}{tail}", "name": name, "kind": kind, "lines": [[1, 9]]}
                               for kind, name, *rest in rows for tail in (rest or [""])]} for path, rows in files.items()}


def test_common_words_and_mere_mentions_link_no_test():
    inventory = _inventory({"lib/text.py": [("method", "Host.splitlines"), ("method", "Host.run"), ("method", "Env.env_name"),
                                            ("class", "ProjectCreator"), ("method", "Runner.wait_for_all")],
                            "tests/test_flow.py": [("function", "test_x")]})
    body = ("def test_x(project: ProjectCreator, env_name: str) -> None:\n    env_name = 'a'\n    # wait_for_all is slow\n"
            "    out = subprocess.run(['x']).splitlines()\n    assert out.env_name\n")
    assert tested.index(inventory, {}, {"tests/test_flow.py": body}) == {}


def test_a_symbol_cut_into_pieces_is_linked_once():
    inventory = _inventory({"lib/big.py": [("class", "BigRegistry", "::s0", "::s1", "::s2")],
                            "tests/test_big.py": [("function", "test_x", "::s0", "::s1")]})
    links = tested.index(inventory, {}, {"tests/test_big.py": "def test_x():\n    BigRegistry()\n"})
    assert links == {"lib/big.py::class::BigRegistry::s0": [{"test": "tests/test_big.py::function::test_x::s0", "by": "name"}]}
