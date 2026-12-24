"""The direct users of changed code that ``cbe stale`` lists, from the graph the run froze."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import cli, host_run
from cbe.graph import analyze_graph
from cbe.graph_backends import GraphBackendRegistry, GraphEdge, GraphSnapshot, RawSymbol, assign_canonical_keys
from test_host_run import _drive

FILES = {
    "core.py": ("LIMIT = 3\nCOLOR = 'red'  # as in the logo\n\n\ndef load(path):\n    \"\"\"Read it.\"\"\"\n    return path\n\n\n"
                "def drop(path):\n    return None\n\n\nclass Store:\n    size = 1\n\n    def put(self, value):\n        return value\n"),
    "app.py": ("from core import LIMIT, Store, drop, load\n\n\ndef main(argv):\n    first = load(argv)\n    drop(first)\n"
               "    return load(first)\n\n\ndef keep(store: Store) -> int:\n    return store.put(LIMIT)\n"),
    "quiet.py": "def alone():\n    return 1\n",
    "tests/test_core.py": "from core import load\n\n\ndef test_load():\n    assert load(1) == 1\n",
}
SYMBOLS = [("core.py", "module", "core.py", 1, 18), ("core.py", "variable", "LIMIT", 1, 1), ("core.py", "variable", "COLOR", 2, 2),
           ("core.py", "function", "load", 5, 7), ("core.py", "function", "drop", 10, 11), ("core.py", "class", "Store", 14, 18),
           ("core.py", "method", "Store.put", 17, 18), ("app.py", "module", "app.py", 1, 11), ("app.py", "function", "main", 4, 7),
           ("app.py", "function", "keep", 10, 11), ("quiet.py", "function", "alone", 1, 2),
           ("tests/test_core.py", "function", "test_load", 4, 5)]
LOAD, DROP, PUT = "core.py::function::load", "core.py::function::drop", "core.py::method::Store.put"
MAIN, KEEP, TEST = "app.py::function::main", "app.py::function::keep", "tests/test_core.py::function::test_load"
EDGES = [(MAIN, LOAD, "calls", (5, 7), "typed"), (MAIN, DROP, "calls", (6,), "name"), (KEEP, PUT, "calls", (11,), "typed"),
         (KEEP, "core.py::class::Store", "references", (10,), "typed"), (KEEP, "core.py::variable::LIMIT", "references", (11,), "typed"),
         (KEEP, "core.py::variable::COLOR", "references", (11,), "typed"),
         ("app.py::module::app.py", LOAD, "imports", (1,), "name"), (TEST, LOAD, "calls", (5,), "typed"),
         ("core.py::class::Store", PUT, "contains", (17,), "name")]


class _Stub:
    name = "stub"

    def is_available(self):
        return True

    def version(self):
        return "1"

    def index_repo(self, root, **_):
        nodes = assign_canonical_keys([RawSymbol(str(i), path, kind, name.rsplit(".", 1)[-1], name, start, end, language="python")
                                       for i, (path, kind, name, start, end) in enumerate(SYMBOLS)], root)
        keys = {node.canonical_key: node for node in nodes}
        return GraphSnapshot("stub", "1", str(root), keys, [
            GraphEdge(a, b, kind, rel_path=a.split("::")[0], line=lines[0], lines=lines if len(lines) > 1 else (), verification=state)
            for a, b, kind, lines, state in EDGES if a in keys and b in keys])


@pytest.fixture(params=[True])
def mapped(request, tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    for name, text in FILES.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    graph = None
    if request.param:
        registry, graph = GraphBackendRegistry(), tmp_path / "graph.json"
        registry.register(_Stub())
        analyze_graph(repo, graph, backend="stub", registry=registry)
    run = Path(host_run.plan(repo, tmp_path / "run", review="none", jobs=4, graph_path=graph)["run_dir"])
    _drive(run)
    return repo, run


def _stale(repo: Path, run: Path, capsys, change: tuple[str, str] | None = None, path: str = "core.py") -> tuple[int, dict, str]:
    if change:
        text = (repo / path).read_text(encoding="utf-8")
        assert text.count(change[0]) == 1
        (repo / path).write_text(text.replace(*change), encoding="utf-8")
    code = cli.main(["stale", "--run-dir", str(run), "--json"])
    report = json.loads(capsys.readouterr().out)
    assert cli.main(["stale", "--run-dir", str(run)]) == code
    return code, report, capsys.readouterr().out


CHANGES = {
    "what it returns": (("return path\n", "return [path]\n"), LOAD, ["body"], {MAIN}),
    "a constant": (("LIMIT = 3", "LIMIT = 30"), "core.py::variable::LIMIT", ["value"], {KEEP}),
    "a new default parameter": (("def put(self, value):", "def put(self, value, force=False):"), PUT, ["signature"], {KEEP}),
    "a function removed": (("def drop(path):\n    return None\n\n\n", ""), DROP, ["removed"], {MAIN})}


@pytest.mark.parametrize("change, symbol, why, users", CHANGES.values(), ids=CHANGES)
def test_each_kind_of_change_lists_its_users_in_other_files(mapped, capsys, change, symbol, why, users) -> None:
    repo, run = mapped
    code, report, text = _stale(repo, run, capsys, change)
    [row] = [row for row in report["possibly_affected"] if row["symbol"] == symbol]
    assert row["change"] == why and {user["id"] for name in ("called_from", "used_as_type") for user in row[name]} == users
    assert code == 3 and not users & set(report["stale_units"])  # they are listed, not stale
    assert not any(page for page in report["stale_pages"] if page not in {
        json.loads((run / "catalog.json").read_text())["units"][uid]["page"] for uid in report["stale_units"]})
    assert "directly used by (possibly affected, not counted as stale)" in text and f"  {symbol} ({why[0]})" in text


def test_a_user_has_its_lines_its_page_and_how_the_link_was_found(mapped, capsys) -> None:
    repo, run = mapped
    _, report, text = _stale(repo, run, capsys, CHANGES["what it returns"][0])
    [row] = report["possibly_affected"]
    page = json.loads((run / "catalog.json").read_text())["units"][MAIN]["page"]
    assert row["called_from"] == [{"id": MAIN, "path": "app.py", "relation": "calls", "lines": [5, 7],
                                   "verification": "typed", "page": page}] and page
    assert [user["path"] for user in row["imported_in"]] == ["app.py"] and row["used_as_type"] == []
    assert [(user["id"], user["lines"]) for user in row["tests"]] == [(TEST, [5])]
    assert f"    called from 1: {MAIN} L5,L7 (docs/{page})\n" in text and f"    tests 1: {TEST} L5" in text


@pytest.mark.parametrize("change", [("    return path\n", "    # read it once\n    return path\n"),
                                    ("LIMIT = 3", "LIMIT = 3  # at most"), ("LIMIT = 3\n", "\n\nLIMIT = 3\n")])
def test_a_comment_or_a_blank_line_affects_nobody(mapped, capsys, change) -> None:
    code, report, text = _stale(*mapped, capsys, change)
    assert (code, report["possibly_affected"]) == (0, []) and "directly used by" not in text


def test_a_change_that_nobody_uses_lists_nobody(mapped, capsys) -> None:
    code, report, text = _stale(*mapped, capsys, ("return 1", "return 2"), "quiet.py")
    assert code == 3 and report["possibly_affected"] == [] and "directly used by" not in text


@pytest.mark.parametrize("mapped", [False], indirect=True)
def test_a_map_without_a_graph_says_that_the_users_are_not_known(mapped, capsys) -> None:
    code, report, text = _stale(*mapped, capsys, CHANGES["what it returns"][0])
    assert code == 3 and report["possibly_affected"] == [] and report["users_known"] is False
    assert "direct users of the changed code: not known" in text


def test_an_update_reads_only_the_changed_code_again(mapped, tmp_path, capsys) -> None:
    repo, run = mapped
    (repo / "core.py").write_text(FILES["core.py"].replace("return path\n", "return [path]\n"), encoding="utf-8")
    after = Path(host_run.plan(repo, tmp_path / "next", review="none", jobs=4, update_from=run)["run_dir"])
    asked = "".join(Path(row["prompt_file"]).read_text(encoding="utf-8") for row in host_run.next_tasks(after)["tasks"])
    assert "core.py" in asked and "app.py" not in asked and "quiet.py" not in asked
