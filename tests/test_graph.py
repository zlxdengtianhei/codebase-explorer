"""Tests for the CBE v4 public graph facade, canonical keys, and backend registry."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from cbe.graph import (
    CbmBackend,
    CodeGraphBackend,
    GraphBackendRegistry,
    GraphError,
    GraphNode,
    GraphSnapshot,
    SourceSpan,
    TreeSitterFallbackBackend,
    analyze_graph,
    build_canonical_key,
    build_snapshot,
    discover_config,
    discover_sources,
    query_graph,
    validate_canonical_key,
)
from cbe.graph_backends._paths import canonical_repo_path
from cbe.graph_backends.canonical_key import RawSymbol, assign_canonical_keys
from cbe.grammars import suffix_languages


def test_canonical_repo_path_normalizes_and_rejects() -> None:
    assert canonical_repo_path("./a/b.py") == "a/b.py"
    assert canonical_repo_path("a/../b.py") == "b.py"
    assert canonical_repo_path(".hidden") == ".hidden"
    assert canonical_repo_path("a//b.py") == "a/b.py"
    assert canonical_repo_path("../a.py") is None
    assert canonical_repo_path("/abs/a.py") is None
    assert canonical_repo_path("C:/a.py") is None
    assert canonical_repo_path("") is None


def test_discover_sources_hashes_languages_and_skips_caches(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.c").write_text("int main(){return 0;}\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("ignore\n", encoding="utf-8")
    cache = tmp_path / ".venv"
    cache.mkdir()
    (cache / "hidden.py").write_text("y = 2\n", encoding="utf-8")

    manifest = discover_sources(tmp_path)
    by_path = {entry["path"]: entry for entry in manifest}
    assert set(by_path) == {"a.py", "b.c"}
    assert by_path["a.py"]["language"] == "python"
    assert by_path["b.c"]["language"] == "c"
    assert by_path["a.py"]["sha256"] == hashlib.sha256(b"x = 1\n").hexdigest()


def test_discover_sources_covers_registry_extensions(tmp_path: Path) -> None:
    for name, language in [
        ("m.rs", "rust"), ("m.rb", "ruby"), ("m.php", "php"),
        ("M.cs", "c_sharp"), ("m.kt", "kotlin"), ("m.swift", "swift"), ("m.tsx", "tsx"),
    ]:
        (tmp_path / name).write_text("// x\n", encoding="utf-8")
    manifest = {entry["path"]: entry["language"] for entry in discover_sources(tmp_path)}
    assert manifest == {
        "m.rs": "rust", "m.rb": "ruby", "m.php": "php",
        "M.cs": "c_sharp", "m.kt": "kotlin", "m.swift": "swift", "m.tsx": "tsx",
    }


def test_suffix_languages_match_the_published_language_list() -> None:
    from cbe.grammars import available_languages

    registry = {}
    for entry in available_languages()["languages"]:
        for suffix in entry["suffixes"]:
            registry[suffix.lower()] = entry["name"]
    assert suffix_languages() == registry


def test_discover_config_hashes_build_files(tmp_path: Path) -> None:
    (tmp_path / "compile_commands.json").write_text("[]\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("x\n", encoding="utf-8")
    config = {entry["path"]: entry["sha256"] for entry in discover_config(tmp_path)}
    assert set(config) == {"compile_commands.json", "pyproject.toml"}
    assert config["compile_commands.json"] == hashlib.sha256(b"[]\n").hexdigest()


def _sample_graph() -> dict:
    return {
        "schema": "cbe-graph/1",
        "source_manifest": [{"path": "a.py", "language": "python", "sha256": "0" * 64}],
        "backend": {"name": "codegraph", "version": "1.6.7", "components": [{"name": "codegraph", "status": "resolved"}]},
        "provenance": {"source_stable": True},
        "nodes": [
            {"id": "a.py::module::a.py", "kind": "module", "path": "a.py"},
            {"id": "b.py::module::b.py", "kind": "module", "path": "b.py"},
            {"id": "c.py::module::c.py", "kind": "module", "path": "c.py"},
        ],
        "edges": [
            {"id": "e1", "source": "a.py::module::a.py", "target": "b.py::module::b.py", "kind": "import", "status": "resolved"},
            {"id": "e2", "source": "b.py::module::b.py", "target": "c.py::module::c.py", "kind": "call", "status": "resolved"},
        ],
        "capabilities": [],
        "diagnostics": [],
    }


def test_query_graph_filters_by_path_and_direction() -> None:
    graph = _sample_graph()
    out_only = query_graph(graph, paths=["a.py"], direction="out")
    assert {edge["id"] for edge in out_only["edges"]} == {"e1"}
    assert {node["id"] for node in out_only["nodes"]} == {"a.py::module::a.py", "b.py::module::b.py"}
    in_only = query_graph(graph, paths=["b.py"], direction="in")
    assert {edge["id"] for edge in in_only["edges"]} == {"e1"}


def test_query_graph_kind_only_returns_filtered_graph_not_empty() -> None:
    graph = _sample_graph()
    calls = query_graph(graph, kind="call")
    assert {edge["id"] for edge in calls["edges"]} == {"e2"}
    assert {node["id"] for node in calls["nodes"]} == {"b.py::module::b.py", "c.py::module::c.py"}
    assert calls["scope"]["edge_filter"] == "kind_only"
    assert calls["scope"]["partial"] is True


def test_query_graph_absent_path_is_empty_partial_with_manifest() -> None:
    graph = _sample_graph()
    result = query_graph(graph, paths=["not-present.c"])
    assert result["nodes"] == [] and result["edges"] == []
    assert result["scope"]["partial"] is True
    assert result["scope"]["unmatched_paths"] == ["not-present.c"]
    assert result["scope"]["edge_filter"] == "empty_selection"
    assert result["source_manifest"] == graph["source_manifest"]
    assert result["provenance"] == graph["provenance"]
    assert any(item["code"] == "query_paths_not_found" for item in result["diagnostics"])


def test_query_graph_normalizes_dot_and_rejects_parent() -> None:
    graph = _sample_graph()
    dotted = query_graph(graph, paths=["./a.py"])
    assert {edge["id"] for edge in dotted["edges"]} == {"e1"}

    escaping = query_graph(graph, paths=["../a.py"])
    assert escaping["nodes"] == []
    assert escaping["scope"]["invalid_paths"] == ["../a.py"]
    assert any(item["code"] == "query_paths_invalid" for item in escaping["diagnostics"])


def test_query_graph_by_node_id_and_unknown_errors() -> None:
    graph = _sample_graph()
    focused = query_graph(graph, node_id="b.py::module::b.py")
    assert {edge["id"] for edge in focused["edges"]} == {"e1", "e2"}
    with pytest.raises(GraphError):
        query_graph(graph, kind="nope")
    with pytest.raises(GraphError):
        query_graph(graph, node_id="missing")


def test_canonical_key_rejects_ordinals_and_numeric_anchors() -> None:
    key = build_canonical_key("./src/app.py", "Method", "Flask::route")
    assert key == "src/app.py::method::Flask.route"
    validate_canonical_key(key)

    with pytest.raises(ValueError, match="ordinal"):
        validate_canonical_key("src/app.py::function::view::#1")
    with pytest.raises(ValueError):
        validate_canonical_key("src/app.py::function::view::2404")


def test_assign_canonical_keys_line_shift_invariant_and_collision_disambiguated(tmp_path: Path) -> None:
    code = (
        "class View:\n"
        "    def as_view(self, flag):\n"
        "        if flag:\n"
        "            def view(x):\n"
        "                return x + 1\n"
        "        else:\n"
        "            def view(x):\n"
        "                return x * 2\n"
        "        return view\n"
    )
    (tmp_path / "views.py").write_text(code, encoding="utf-8")
    raw1 = [
        RawSymbol("n1", "views.py", "class", "View", "View", 1, 9, language="python"),
        RawSymbol("n2", "views.py", "method", "as_view", "View::as_view", 2, 9, language="python"),
        RawSymbol("n3", "views.py", "function", "view", "View::as_view::view", 4, 5, language="python"),
        RawSymbol("n4", "views.py", "function", "view", "View::as_view::view", 7, 8, language="python"),
    ]
    nodes1 = assign_canonical_keys(raw1, tmp_path)
    keys1 = [n.canonical_key for n in nodes1]
    assert len(set(keys1)) == 4
    assert "views.py::class::View" in keys1
    assert "views.py::method::View.as_view" in keys1
    assert "views.py::function::View.as_view.view" in keys1
    secondary_views = [k for k in keys1 if k.startswith("views.py::function::View.as_view.view::")]
    assert len(secondary_views) == 1
    for k in keys1:
        validate_canonical_key(k)
        assert "::#" not in k

    # Prepend `import os\n` shifting all lines by +1 -> 0 drift!
    (tmp_path / "views.py").write_text("import os\n" + code, encoding="utf-8")
    raw2 = [
        RawSymbol("m1", "views.py", "class", "View", "View", 2, 10, language="python"),
        RawSymbol("m2", "views.py", "method", "as_view", "View::as_view", 3, 10, language="python"),
        RawSymbol("m3", "views.py", "function", "view", "View::as_view::view", 5, 6, language="python"),
        RawSymbol("m4", "views.py", "function", "view", "View::as_view::view", 8, 9, language="python"),
    ]
    nodes2 = assign_canonical_keys(raw2, tmp_path)
    assert [n.canonical_key for n in nodes2] == keys1


def test_graph_node_serialization_never_leaks_backend_native_id() -> None:
    node = GraphNode(
        canonical_key="src/a.py::function::foo",
        rel_path="src/a.py",
        norm_kind="function",
        norm_qname="foo",
        name="foo",
        span=SourceSpan("src/a.py", 1, 3),
        backend_native_id="codegraph-sha-with-line-deadbeef",
    )
    d = node.to_dict()
    assert d["id"] == "src/a.py::function::foo"
    assert "backend_native_id" not in d
    assert "deadbeef" not in json.dumps(d)


def test_registry_overlay_seam_and_ast_fallback_analyze_graph(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("from a import helper\n\ndef main():\n    return helper()\n", encoding="utf-8")

    class DummyScipOverlay:
        name = "scip"
        def is_available(self) -> bool:
            return True
        def overlay(self, snapshot: GraphSnapshot, repo_root: Path) -> GraphSnapshot:
            return snapshot

    reg = GraphBackendRegistry()
    reg.register(TreeSitterFallbackBackend())
    reg.register_overlay(DummyScipOverlay())
    assert reg.list_overlays() == ["scip"]

    out = tmp_path / "out" / "graph.json"
    graph = analyze_graph(tmp_path, out, backend="ast", registry=reg, overlays=["scip"])
    assert out.is_file()
    assert graph["backend"]["name"] == "ast"
    assert graph["backend"]["overlay_sources"] == ["scip"]
    node_ids = {n["id"] for n in graph["nodes"]}
    assert "a.py::function::helper" in node_ids
    assert "b.py::function::main" in node_ids
    assert any(e["source"] == "b.py::function::main" and e["target"] == "a.py::function::helper" for e in graph["edges"])
    assert graph["quality"]["dangling_edges"]["count"] == 0
