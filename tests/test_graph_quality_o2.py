"""Quality contract: deterministic audit, persisted build, and INDEX."""
import copy
import json
from pathlib import Path

import pytest

from cbe import cli, docs, graph
from cbe.source_context import context_for_paths


def bad_graph():
    value = {"schema": "cbe-graph/1", "backend": {"name": "test", "components": [{"name": "test"}]},
            "source_manifest": [{"path": "main.py", "language": "python"},
                                {"path": "gone.py", "language": "python"}],
            "nodes": [{"id": "a", "path": "main.py"}, {"id": "b", "path": "gone.py"},
                      {"id": "c", "path": "../outside.py"}, {"id": "ext", "path": None}],
            "edges": [{"id": "e1", "source": "a", "target": "b", "path": "main.py",
                       "kind": "import", "status": "resolved"},
                      {"id": "e2", "source": "a", "target": "missing", "path": "main.py",
                       "kind": "call", "status": "unresolved"},
                      {"id": "e3", "source": "a", "target": None, "path": "main.py",
                       "kind": "call", "status": "external"}],
            "capabilities": [{"language": "python", "graph": "call", "status": "partial"},
                             {"language": "ruby", "graph": "cfg", "status": "failed"}],
            "diagnostics": [{"code": "frontend_error", "language": "ruby", "message": "ruby failed"}]}
    value["quality"] = graph.graph_quality(value)
    return value


def test_quality_bad_graph_and_purity():
    value = bad_graph()
    original = copy.deepcopy(value)
    quality = graph.graph_quality(value, existing_paths={"main.py"})
    assert value == original
    assert quality["dangling_edges"] == {"count": 1, "examples": [{"id": "e2", "missing_endpoints": ["missing"]}]}
    assert quality["nodes_outside_manifest"] == {"count": 1, "examples": ["c"]}
    assert quality["nodes_missing_files"] == {"count": 2, "examples": ["b", "c"]}
    rows = {(r["language"], r["kind"]): r for r in quality["edge_counts"]}
    assert rows["python", "import"]["statuses"]["resolved"] == 1
    assert rows["python", "call"]["statuses"] == dict(resolved=0, ambiguous=0, unresolved=1, external=1, unsupported=0)
    assert rows["ruby", "cfg"]["total"] == 0
    assert quality["incomplete_capabilities"] == value["capabilities"]
    assert quality["backend_completed"] and not quality["empty_graph"]
    assert graph.graph_quality(value)["nodes_missing_files"]["count"] is None


def test_distribution_preserves_every_status_and_source_language():
    value = bad_graph()
    value["source_manifest"].append({"path": "target.rb", "language": "ruby"})
    value["nodes"].append({"id": "ruby_target", "path": "target.rb"})
    statuses = ("resolved", "ambiguous", "unresolved", "external", "unsupported")
    value["edges"] = [dict(id=f"e{i}", source="a", target="ruby_target", kind="call", status=status)
                      for i, status in enumerate(statuses)]
    rows = {(r["language"], r["kind"]): r for r in graph.graph_quality(value)["edge_counts"]}
    assert rows["python", "call"]["statuses"] == dict.fromkeys(statuses, 1)
    assert rows["python", "call"]["total"] == 5
    assert rows["ruby", "call"]["total"] == 0


def test_empty_success_differs_from_failed():
    value = {"nodes": [], "edges": [], "capabilities": [{"language": "python", "graph": "import", "status": "empty"}]}
    assert graph.graph_quality(value)["empty_graph"]
    assert graph.graph_quality(value)["backend_completed"] is True
    value["diagnostics"] = [{"code": "no_backend_completed"}]
    assert graph.graph_quality(value)["backend_completed"] is False


def test_cli_build_warns_and_emits_quality(tmp_path, monkeypatch, capsys):
    value = bad_graph()
    monkeypatch.setattr(graph, "analyze_graph", lambda *a, **kw: value)
    assert cli.main(["graph", "build", str(tmp_path), "--output", str(tmp_path / "graph.json")]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["quality"]["dangling_edges"]["count"] == 1
    assert "dangling edges: 1" in output.err and "ruby failed" in output.err


def test_quality_reports_missing_source_endpoint():
    value = bad_graph()
    value["edges"] = [{"id": "missing-source", "source": "gone", "target": "a",
                       "kind": "call", "status": "unresolved"}]
    assert graph.graph_quality(value)["dangling_edges"] == {
        "count": 1, "examples": [{"id": "missing-source", "missing_endpoints": ["gone"]}]}


def test_cli_warns_failed_capability_without_failure_diagnostic(tmp_path, monkeypatch, capsys):
    value = bad_graph()
    value["diagnostics"] = []
    value["edges"] = []
    value["quality"] = graph.graph_quality(value)
    monkeypatch.setattr(graph, "analyze_graph", lambda *a, **kw: value)
    assert cli.main(["graph", "build", str(tmp_path), "--output", str(tmp_path / "graph.json")]) == 0
    output = capsys.readouterr()
    assert output.err.strip() == "cbe graph build: ruby/cfg: failed"
    assert json.loads(output.out)["quality"]["incomplete_capabilities"] == value["capabilities"]


def test_build_persists_quality(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("def run():\n    return 1\n")
    output = tmp_path / "graph.json"
    result = graph.analyze_graph(repo, output, backend="ast")
    assert json.loads(output.read_text())["quality"] == result["quality"]
    assert result["quality"]["file_existence_checked"]
    assert result["quality"]["nodes_missing_files"]["count"] == 0


def test_failed_build_keeps_auditable_quality_and_nonzero_exit(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("pass\n")
    path = tmp_path / "graph.json"
    # Requesting an unavailable backend persists an auditable empty graph with quality and exits 2
    monkeypatch.delenv("CBE_CODEGRAPH_BIN", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    assert cli.main(["graph", "build", str(repo), "--backend", "codegraph", "--output", str(path)]) == 2
    output = capsys.readouterr()
    assert "not available" in output.err
    assert path.is_file()
    saved = json.loads(path.read_text(encoding="utf-8"))
    reported = json.loads(output.out)
    assert reported["quality"] == saved["quality"]
    assert saved["quality"]["empty_graph"] is True
    assert saved["quality"]["backend_completed"] is False


def test_graph_manifest_filters_non_registered_files_for_host_plan(tmp_path):
    """Regression: external backends indexing .github/workflows/*.yaml or .md must not cause host plan drift."""
    from cbe import host_run
    from cbe.graph_backends.registry import GraphBackendRegistry
    from cbe.graph_backends.schema import GraphSnapshot
    from cbe.graph_backends.treesitter_fallback import TreeSitterFallbackBackend

    repo = tmp_path / "repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yaml").write_text("name: ci\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    (repo / "app.py").write_text("def greet(name):\n    return f'hi {name}'\n", encoding="utf-8")

    class _ExtraFilesBackend(TreeSitterFallbackBackend):
        name = "extra_stub"

        def index_repo(self, repo_root, *, incremental=True, languages=None, timeout=300):
            from cbe.graph_backends.schema import GraphNode, SourceSpan

            snap = super().index_repo(repo_root, incremental=incremental, languages=languages, timeout=timeout)
            files = dict(snap.files)
            files[".github/workflows/ci.yaml"] = "a" * 64
            files["README.md"] = "b" * 64
            nodes = dict(snap.nodes)
            extra_key = "README.md::module::README"
            nodes[extra_key] = GraphNode(
                canonical_key=extra_key,
                rel_path="README.md",
                norm_kind="module",
                norm_qname="README",
                name="README",
                span=SourceSpan(rel_path="README.md", start_line=1, end_line=1),
                language="unknown",
            )
            return GraphSnapshot(
                backend_name=snap.backend_name,
                backend_version=snap.backend_version,
                repo_root=snap.repo_root,
                nodes=nodes,
                edges=snap.edges,
                files=files,
                unresolved_refs=snap.unresolved_refs,
                diagnostics=snap.diagnostics,
                overlay_sources=snap.overlay_sources,
            )

    reg = GraphBackendRegistry()
    reg.register(_ExtraFilesBackend())
    gpath = tmp_path / "graph.json"
    built = graph.analyze_graph(repo, gpath, backend="extra_stub", registry=reg)
    manifest_paths = {row["path"] for row in built["source_manifest"]}
    assert manifest_paths == {"app.py"}
    graph.validate_graph_provenance(repo, built)
    plan_res = host_run.plan(repo, tmp_path / "run", graph_path=gpath, review="none")
    assert Path(plan_res["run_dir"]).is_dir()


def test_graph_without_an_audit_must_be_rebuilt(tmp_path, capsys):
    path = tmp_path / "graph.json"
    value = bad_graph()
    value.pop("quality")
    path.write_text(json.dumps(value))
    assert cli.main(["graph", "capabilities", "--graph", str(path)]) == 2
    assert "rebuild it with this version of cbe" in capsys.readouterr().err


def test_query_slices_omit_whole_graph_quality(tmp_path, capsys):
    value = bad_graph()
    value["quality"] = graph.graph_quality(value)
    original = copy.deepcopy(value)
    path = tmp_path / "graph.json"
    path.write_text(json.dumps(value))
    assert cli.main(["graph", "query", "--graph", str(path), "--path", "main.py"]) == 0
    assert "quality" not in json.loads(capsys.readouterr().out)
    context = {"schema": "cbe-context/1", "files": [], "chunks": [], "graph": value}
    assert "quality" not in context_for_paths(context, ["main.py"])["graph"]
    context_path = tmp_path / "context.json"
    context_path.write_text(json.dumps(context))
    assert cli.main(["context", "query", "--context", str(context_path), "--path", "main.py"]) == 0
    assert "quality" not in json.loads(capsys.readouterr().out)["graph"]
    assert value == original
    assert cli.main(["graph", "capabilities", "--graph", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["quality"] == original["quality"]


@pytest.mark.parametrize("mode", ["missing", "failed", "partial"])
def test_index_coverage_without_successful_graph(tmp_path, mode):
    value = None if mode == "missing" else bad_graph()
    if mode == "failed":
        value["diagnostics"].append({"code": "no_backend_completed"})
    if value is not None:
        value["quality"] = graph.graph_quality(value)
    docs.render(run_dir=tmp_path, source_root=tmp_path, inventory={}, units={}, dispositions={},
                tree={"nodes": []}, languages={}, graph=value)
    index = (tmp_path / "docs/RUN.md").read_text()
    assert "## Graph coverage" in index and ("no call or import edges" in index
                                             or "Source: static analysis graph" in index)
    if mode == "missing":
        assert "No graph was provided" in index
    elif mode == "failed":
        assert "No graph backend succeeded" in index
    else:
        assert "python import: resolved 1/1 (100%)" in index and "ruby/cfg failed" in index
        assert "External targets are outside the repository" in index and "ambiguous targets have multiple candidates" in index
        assert "other statuses" not in index
        assert "dangling edges 1" in index
