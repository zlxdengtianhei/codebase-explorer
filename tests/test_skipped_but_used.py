"""A skipped test file that production code uses is marked in the list: it may not be test code at all."""
from __future__ import annotations

import json
from pathlib import Path

from cbe import cli, host_run, tested
from test_growth import _repo, _run
from test_tested import _graph, _tests


def _used(tmp_path: Path) -> Path:
    """A repository whose production code calls a helper that lives under ``tests/``."""
    repo = _repo(tmp_path, files=2)
    _tests(repo)
    (repo / "tests/helpers.py").write_text("def build_sample(value):\n    return value + 1\n", encoding="utf-8")
    (repo / "pkg/demo.py").write_text("from tests.helpers import build_sample\n\n\ndef demo():\n"
                                      "    return build_sample(1)\n", encoding="utf-8")
    return repo


def test_a_skipped_file_production_code_calls_is_marked(tmp_path, capsys):
    repo = _used(tmp_path)
    graph = _graph(repo, tmp_path / "graph.json")
    capsys.readouterr()
    run = tmp_path / "run"
    assert cli.main(["host", "plan", str(repo), "--run-dir", str(run), "--graph", str(graph)]) == 0
    assert "production code references 1 of them" in capsys.readouterr().err
    rows = {line.split("`")[1]: line for line in (run / "docs/SKIPPED_TESTS.md").read_text().splitlines()
            if line.startswith("- `")}
    assert "**production code references this file**" in rows["tests/helpers.py"] and "`pkg/demo.py`" in rows["tests/helpers.py"]
    assert rows["tests/test_part_00.py"] == "- `tests/test_part_00.py`"
    planned = (run / "docs/SKIPPED_TESTS.md").read_text()
    _run(run)
    assert (run / "docs/SKIPPED_TESTS.md").read_text() == planned


def test_without_a_graph_the_list_says_it_was_not_checked(tmp_path):
    run = Path(host_run.plan(_used(tmp_path), tmp_path / "run")["run_dir"])
    text = (run / "docs/SKIPPED_TESTS.md").read_text()
    assert "not checked (no graph)" in text and "**production code references this file**" not in text


def test_with_a_graph_and_no_such_use_the_list_says_none_was_found(tmp_path):
    repo = _repo(tmp_path, files=2)
    _tests(repo)
    run = Path(host_run.plan(repo, tmp_path / "run", graph_path=_graph(repo, tmp_path / "graph.json"))["run_dir"])
    text = (run / "docs/SKIPPED_TESTS.md").read_text()
    assert "none found in the code graph" in text and "not checked" not in text


def test_a_run_planned_before_this_was_recorded_claims_nothing(tmp_path):
    run = Path(host_run.plan(_used(tmp_path), tmp_path / "run")["run_dir"])
    state = json.loads((run / "host/state.json").read_text())
    del state["test_uses"]
    page = host_run.run_report.skipped_tests_page(state)[1]
    assert "not checked" not in page and "none found" not in page


def test_only_a_resolved_use_from_production_code_counts():
    nodes = [{"id": name, "path": path} for name, path in
             (("helper", "tests/h.py"), ("test", "tests/test_a.py"), ("code", "src/a.py"), ("other", "src/b.py"))]
    def edge(source, target, kind="call", status="resolved"):
        return {"source": source, "target": target, "kind": kind, "status": status}
    graph = {"nodes": nodes, "edges": [edge("test", "helper"), edge("code", "other"), edge("helper", "code"),
                                       edge("code", "helper", status="unresolved"), edge("code", "helper", kind="contains")]}
    files = {"tests/h.py", "tests/test_a.py"}
    assert tested.used_by_production(graph, files) == {}
    graph["edges"] += [edge("code", "helper", kind="import"), edge("code", "helper")]
    assert tested.used_by_production(graph, files) == {"tests/h.py": ["src/a.py"]}
    assert tested.used_by_production(None, files) is None
