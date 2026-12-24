"""Public code graph facade for CBE v4.

Delegates repository indexing strictly to the thin anti-corruption layer in
``cbe.graph_backends`` (default ``codegraph``, hot-standby ``cbm``, offline
fallback ``ast``, optional overlay ``pyright``) with a unified position-independent
canonical symbol schema.

Exports both the structured ``GraphSnapshot`` API (``build_snapshot``) and the
JSON-serializable ``cbe-graph/1``/``cbe-graph/2`` facade (``analyze_graph``,
``query_graph``, ``graph_quality``, ``graph_state``, provenance checks) used by
the CLI, context builder, and downstream generation modules.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from cbe.grammars import (
    ContextError,
    DEFAULT_EXCLUDE_DIR_NAMES,
    GraphSourceMismatch,
    _validate_relative,
    sha256_bytes,
    suffix_languages,
)
from cbe.graph_backends import (
    DEFAULT_REGISTRY,
    EDGE_KINDS,
    NORM_KINDS,
    SCHEMA_GRAPH_V1,
    SCHEMA_GRAPH_V2,
    CbmBackend,
    CodeGraphBackend,
    GraphBackend,
    GraphBackendError,
    GraphBackendRegistry,
    GraphEdge,
    GraphNode,
    GraphOverlayBackend,
    GraphSnapshot,
    SourceSpan,
    TreeSitterFallbackBackend,
    assign_canonical_keys,
    build_canonical_key,
    canonical_repo_path,
    compute_sig_fp,
    default_registry,
    repository_files,
    validate_canonical_key,
    validate_identities,
)

BACKEND_FAILURE_CODES = frozenset({
    "backend_error",
    "backend_timeout",
    "frontend_error",
    "backend_unavailable",
    "schema_mismatch",
})

SCHEMA_GRAPH = SCHEMA_GRAPH_V1
SUPPORTED_GRAPH_SCHEMAS = frozenset({SCHEMA_GRAPH_V1, SCHEMA_GRAPH_V2})

#: Build/module-resolution files that change what an analyzer sees.
GRAPH_CONFIG_NAMES = frozenset({
    "compile_commands.json", "CMakeLists.txt", "Makefile", "tsconfig.json",
    "package.json", "pyproject.toml", "go.mod", "go.sum", "pom.xml",
    "build.gradle", "settings.gradle", "Cargo.toml", "composer.json",
    "Gemfile", "Package.swift", "setup.py", "setup.cfg", "compile_flags.txt",
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
    "Cargo.lock", "composer.lock", "Gemfile.lock", "Package.resolved",
    "gradle.properties", "gradle.lockfile", "CMakePresets.json", "CMakeUserPresets.json",
})
GRAPH_CONFIG_SUFFIXES = (".csproj", ".sln", ".gemspec", ".cmake", ".mk")

GRAPH_KINDS = frozenset({"import", "call", "calls", "imports", "extends", "implements", "instantiates", "decorates", "references", "contains", "cfg", "dataflow"})

NO_DATAFLOW_MESSAGE = "dataflow edges are not exported by the v4 codegraph/cbm backends"


class GraphError(ValueError):
    """Raised when no graph could be produced or an input is invalid."""

    def __init__(self, message: str, *, graph: dict | None = None):
        super().__init__(message)
        self.graph = graph


def discover_sources(repo, languages: list[str] | None = None, *, suffix_map=None) -> list[dict]:
    """Return ``[{path, language, sha256}]`` for source files under ``repo``."""
    suffix_map = suffix_languages() if suffix_map is None else suffix_map
    wanted = set(languages) if languages else None
    manifest: list[dict] = []
    repo = Path(repo).resolve()
    for rel in sorted(repository_files(repo)):
        language = suffix_map.get(os.path.splitext(rel)[1].lower())
        if language is None or (wanted is not None and language not in wanted):
            continue
        with (repo / rel).open("rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        manifest.append({"path": rel, "language": language, "sha256": digest})
    manifest.sort(key=lambda entry: entry["path"])
    return manifest


def discover_config(repo) -> list[dict]:
    """Return ``[{path, sha256}]`` for build/module-resolution files."""
    repo = Path(repo).resolve()
    return [{"path": rel, "sha256": hashlib.sha256((repo / rel).read_bytes()).hexdigest()}
            for rel in sorted(repository_files(repo))
            for name in (rel.rpartition("/")[2],)
            if name in GRAPH_CONFIG_NAMES or name.endswith(GRAPH_CONFIG_SUFFIXES)
            or (name.startswith("tsconfig.") and name.endswith(".json"))]


def _registered_source_manifest(
    manifest: list[dict[str, Any]],
    suffix_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Shared filter so graph build and provenance validation enforce the exact same source scope."""
    smap = suffix_map if suffix_map is not None else suffix_languages()
    return sorted(
        (
            row
            for row in manifest
            if isinstance(row, dict)
            and isinstance(row.get("path"), str)
            and smap.get(os.path.splitext(row["path"])[1].lower()) is not None
        ),
        key=lambda row: row["path"],
    )


def validate_graph_provenance(repo, graph: dict) -> None:
    """Reject stale analysis inputs before a graph enters a reading task."""
    provenance = graph.get("provenance")
    if provenance is None:
        return
    if not isinstance(provenance, dict):
        raise GraphError("graph provenance must be an object")
    for flag in ("source_stable", "config_stable"):
        if flag in provenance and provenance[flag] is not True:
            raise GraphError(f"graph build was unstable or malformed ({flag}); rebuild the graph")
    repo_path = Path(repo).resolve()

    def identities(entries, label: str) -> dict[str, str]:
        if not isinstance(entries, list):
            raise GraphError(f"graph {label} must be a manifest list")
        result = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise GraphError(f"malformed graph {label} entry")
            path, digest = entry.get("path"), entry.get("sha256")
            if (
                not isinstance(path, str)
                or canonical_repo_path(path) != path
                or not isinstance(digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
            ):
                raise GraphError(f"malformed graph {label} identity")
            if path in result:
                raise GraphError(f"duplicate graph {label} path: {path}")
            result[path] = digest
        return result

    checks = []
    if "config_manifest" in provenance:
        checks.append(("configuration", provenance["config_manifest"], discover_config(repo_path)))
    if provenance.get("source_manifest_scope") == "registered_sources":
        checks.append((
            "source",
            _registered_source_manifest(graph.get("source_manifest") or []),
            discover_sources(repo_path),
        ))
    for label, expected_entries, actual_entries in checks:
        expected, actual = identities(expected_entries, label), identities(actual_entries, label)
        if expected != actual:
            changed = sorted(
                path for path in expected.keys() | actual.keys()
                if expected.get(path) != actual.get(path)
            )
            raise GraphError(f"graph {label} drift: {', '.join(changed[:10])}; rebuild the graph")


def _graph_source_anchors(payload: dict[str, Any]):
    for key in ("nodes", "edges"):
        for item in payload.get(key) or []:
            if isinstance(item, dict):
                yield item


def check_graph_source(repo: Path, graph: dict[str, Any], frozen_hashes: dict[str, str]) -> None:
    """Raise ``ContextError`` unless ``graph`` matches the frozen source."""
    try:
        validate_graph_provenance(repo, graph)
    except (GraphError, OSError) as exc:
        raise ContextError("graph_provenance_mismatch", str(exc)) from exc
    manifest = graph.get("source_manifest")
    if not isinstance(manifest, list):
        raise ContextError(
            "graph_manifest_missing",
            "graph has no source_manifest; cannot prove it matches the source",
        )
    manifested: set[str] = set()
    for entry in manifest:
        if not isinstance(entry, dict) or "path" not in entry or "sha256" not in entry:
            raise ContextError("graph_manifest_missing", f"malformed source_manifest entry: {entry!r}")
        raw_rel, expected = str(entry["path"]), str(entry["sha256"])
        try:
            rel = _validate_relative(repo, raw_rel)
        except ContextError as exc:
            raise ContextError(
                "graph_source_mismatch",
                f"graph manifest path is not a valid repo path: {raw_rel}: {exc.message}",
                path=raw_rel,
                reason="invalid_path",
            ) from exc
        manifested.add(rel)
        if rel in frozen_hashes:
            if frozen_hashes[rel] != expected:
                raise GraphSourceMismatch(rel, expected, frozen_hashes[rel], "content hash differs from current source")
            continue
        try:
            actual = sha256_bytes((repo / PurePosixPath(rel)).read_bytes())
        except OSError:
            raise GraphSourceMismatch(rel, expected, None, "file present in graph manifest is missing on disk") from None
        if actual != expected:
            raise GraphSourceMismatch(rel, expected, actual, "boundary source drifted: content hash differs from current source")

    sources = suffix_languages()
    manifested |= {
        row["path"]
        for row in (graph.get("provenance") or {}).get("config_manifest") or []
        if isinstance(row, dict)
        and isinstance(row.get("path"), str)
        and os.path.splitext(row["path"])[1].lower() not in sources
    }
    unmanifested: set[str] = set()
    anchored = {
        path
        for anchor in _graph_source_anchors(graph)
        if isinstance(path := anchor.get("path"), str) and path
    }
    for raw_path in anchored:
        try:
            rel = _validate_relative(repo, raw_path)
        except ContextError:
            continue
        if rel not in manifested and (repo / rel).exists():
            unmanifested.add(rel)
    if unmanifested:
        listed = ", ".join(sorted(unmanifested)[:10])
        raise ContextError(
            "graph_unmanifested_source",
            f"graph anchors repo source not covered by source_manifest: {listed}",
            paths=sorted(unmanifested),
        )


def _prune_graph(graph: dict[str, Any] | None, selected: set[str]) -> dict[str, Any] | None:
    if graph is None:
        return None
    nodes = [node for node in graph.get("nodes", []) if isinstance(node, dict)]
    edges = [edge for edge in graph.get("edges", []) if isinstance(edge, dict)]
    by_id = {node.get("id"): node for node in nodes}

    kept_ids: set[str] = {node.get("id") for node in nodes if node.get("path") in selected}
    kept_edges: list[dict[str, Any]] = []
    for edge in edges:
        source = edge.get("source")
        target = edge.get("target")
        source_node = by_id.get(source)
        target_node = by_id.get(target)
        touches = (
            (source_node is not None and source_node.get("path") in selected)
            or (target_node is not None and target_node.get("path") in selected)
        )
        if touches:
            kept_edges.append(edge)
            if source is not None:
                kept_ids.add(source)
            if target is not None:
                kept_ids.add(target)

    kept_nodes = [node for node in nodes if node.get("id") in kept_ids]
    pruned: dict[str, Any] = {
        key: value
        for key, value in graph.items()
        if key not in {"nodes", "edges", "source_manifest", "quality"}
    }
    pruned["nodes"] = kept_nodes
    pruned["edges"] = kept_edges
    pruned["source_manifest"] = list(graph.get("source_manifest", []))
    pruned["scope"] = {
        "paths": sorted(selected),
        "partial": True,
        "edge_filter": "incident_to_selected",
        "note": "Boundary/external nodes kept; relationships outside the selection are not shown.",
    }
    return pruned


def graph_quality(graph: dict, *, existing_paths: Iterable[str] | None = None) -> dict:
    """Pure audit of a graph payload and an optional repository-file snapshot."""
    nodes, edges = graph.get("nodes", []), graph.get("edges", [])
    by_id = {n.get("id"): n for n in nodes}
    manifest = {row["path"]: row.get("language", "unknown") for row in graph.get("source_manifest", [])}
    capabilities = graph.get("capabilities", [])
    languages = set(manifest.values()) | {c.get("language") or "unknown" for c in capabilities}
    statuses = ("resolved", "ambiguous", "unresolved", "external", "unsupported")
    not_exported = {
        (c.get("language") or "unknown", "dataflow")
        for c in capabilities
        if c.get("graph") == "dataflow" and c.get("status") == "not_requested"
    }
    base_kinds = ("call", "cfg", "dataflow", "import")
    counts = {
        (language, kind): dict.fromkeys(statuses, 0)
        for language in languages
        for kind in base_kinds
        if (language, kind) not in not_exported
    }
    dangling = []
    for edge in edges:
        source = by_id.get(edge.get("source"), {})
        edge_path, source_path = edge.get("path"), source.get("path")
        language = manifest.get(edge_path) if isinstance(edge_path, str) else None
        language = (
            language
            or (manifest.get(source_path) if isinstance(source_path, str) else None)
            or edge.get("language")
            or source.get("language")
            or "unknown"
        )
        key = (language, edge.get("kind") or "unknown")
        row = counts.setdefault(key, dict.fromkeys(statuses, 0))
        status = edge.get("status") or "resolved"
        row[status] = row.get(status, 0) + 1
        missing = [
            edge[endpoint]
            for endpoint in ("source", "target")
            if edge.get(endpoint) is not None and edge[endpoint] not in by_id
        ]
        if missing:
            dangling.append({"id": edge.get("id"), "missing_endpoints": missing})
    anchored = [n for n in nodes if isinstance(n.get("path"), str)]
    outside = [n for n in anchored if n["path"] not in manifest]
    missing_files = None
    if existing_paths is not None:
        existing = set(existing_paths)
        missing_files = [n for n in anchored if n["path"] not in existing]
    diagnostics = graph.get("diagnostics", [])
    no_backend = any(d.get("code") == "no_backend_completed" for d in diagnostics)
    backend = graph.get("backend") or {}
    successful = {"resolved", "partial", "empty", "not_requested"}
    all_failed = bool(capabilities) and all(c.get("status") == "failed" for c in capabilities)
    successful_component = any(c.get("status") in successful for c in backend.get("components", []))
    completed = (
        False
        if no_backend or backend.get("name") == "none" or (all_failed and not successful_component)
        else True
        if backend.get("components") or any(c.get("status") in successful for c in capabilities)
        else None
    )
    return {
        "edge_counts": [
            {"language": language, "kind": kind, "statuses": row, "total": sum(row.values())}
            for (language, kind), row in sorted(counts.items())
        ],
        "dangling_edges": {"count": len(dangling), "examples": dangling[:5]},
        "nodes_outside_manifest": {"count": len(outside), "examples": [n.get("id") for n in outside[:5]]},
        "nodes_missing_files": {
            "count": None if missing_files is None else len(missing_files),
            "examples": [] if missing_files is None else [n.get("id") for n in missing_files[:5]],
        },
        "file_existence_checked": existing_paths is not None,
        "empty_graph": not nodes and not edges,
        "backend_completed": completed,
        "incomplete_capabilities": [
            dict(c) for c in capabilities if c.get("status") not in {"resolved", "empty", "not_requested"}
        ],
        "frontend_failures": [dict(d) for d in diagnostics if d.get("code") in BACKEND_FAILURE_CODES],
        "non_call_sites": dict(graph.get("non_call_sites", {})),
    }


def read_graph_quality(graph: dict, *, existing_paths: Iterable[str] | None = None) -> dict:
    """Read the build's persisted audit; an explicit file snapshot refreshes it."""
    if "quality" not in graph:
        raise GraphError("this graph has no quality audit; rebuild it with this version of cbe")
    if existing_paths is None:
        return graph["quality"]
    return graph_quality(graph, existing_paths=existing_paths)


def built_without_dataflow(graph: object) -> bool:
    rows = (
        [c for c in (graph.get("capabilities") or []) if isinstance(c, dict) and c.get("graph") == "dataflow"]
        if isinstance(graph, dict)
        else []
    )
    return bool(rows) and all(c.get("status") == "not_requested" for c in rows)


def graph_state(graph: object, *, quality: dict | None = None) -> tuple[str, str]:
    """Classify graph availability for prompts and quality consumers."""
    if graph is None:
        return "absent", "no graph was provided for this run"
    if not isinstance(graph, dict) or graph.get("schema") not in SUPPORTED_GRAPH_SCHEMAS:
        found = graph.get("schema") if isinstance(graph, dict) else type(graph).__name__
        return "unsupported", f"graph schema is {found!r}, expected 'cbe-graph/1' or 'cbe-graph/2'"
    quality = read_graph_quality(graph) if quality is None else quality
    if quality["backend_completed"] is False:
        return "failed", "no backend completed; the empty graph is not authoritative"
    nodes, edges = graph.get("nodes") or [], graph.get("edges") or []
    if nodes or edges:
        return "provided", f"{len(nodes)} nodes, {len(edges)} edges"
    if quality["backend_completed"] is True:
        return "empty", "the analyzer ran and found no relation"
    statuses = {c.get("status") for c in quality["incomplete_capabilities"]}
    if statuses & {"failed", "unavailable"}:
        return "failed", "backend failed or was unavailable"
    if "unsupported" in statuses:
        return "unsupported", "no requested language/graph type is supported"
    diagnostics = {row.get("code") for row in graph.get("diagnostics") or []}
    if "no_language_requested" in diagnostics or (
        "analyzed_languages" in graph and not graph["analyzed_languages"]
    ):
        return "unsupported", "no language was selected for analysis"
    return "empty", "the analyzer ran and found no relation"


def build_snapshot(
    repo: str | Path,
    *,
    backend: str = "auto",
    incremental: bool = True,
    languages: list[str] | None = None,
    timeout: int = 300,
    codegraph_bin: str | Path | None = None,
    cbm_bin: str | Path | None = None,
    cbm_cache_dir: str | Path | None = None,
    pyright_bin: str | Path | None = None,
    registry: GraphBackendRegistry | None = None,
    overlays: list[str] | None = None,
) -> GraphSnapshot:
    """Index ``repo`` via the thin anti-corruption layer and return a ``GraphSnapshot``."""
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise GraphError("timeout must be a positive integer")
    repo_path = Path(repo).expanduser().resolve()
    if not repo_path.is_dir():
        raise GraphError(f"repository root is not a directory: {repo_path}")

    reg = registry
    if reg is None:
        given = dict(codegraph_bin=codegraph_bin, cbm_bin=cbm_bin, cbm_cache_dir=cbm_cache_dir, pyright_bin=pyright_bin)
        reg = DEFAULT_REGISTRY if not any(given.values()) else default_registry(**given)
    try:
        return reg.index_repo(
            repo_path,
            backend=backend,
            incremental=incremental,
            languages=languages,
            timeout=timeout,
            overlays=overlays,
        )
    except GraphBackendError as exc:
        raise GraphError(str(exc)) from exc


def _fingerprint(manifest: list[dict], config_manifest: list[dict], components: list[dict],
                 overlays: dict[str, str]) -> str:
    """``overlays``: name to version of those in the graph; a graph without one keeps the fingerprint it had."""
    payload = json.dumps(
        {"manifest": manifest, "config": config_manifest, "components": components,
         **({"overlays": overlays} if overlays else {})},
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _graph_document(repo_path: Path, suffix_map: dict[str, str], manifest: list[dict], config_manifest: list,
                    requested: list[str], *, name: str, version: str, status: str, overlays: dict[str, str], overlays_asked: list,
                    nodes: list[dict], edges: list[dict], unresolved_refs: list,
                    diagnostics: list[dict]) -> dict[str, Any]:
    """The cbe-graph document of one backend run, ``resolved`` or ``failed``; its provenance records
    whether the source and the build configuration stayed the same while the backend ran."""
    components = [{"name": name, "version": version, "status": status}]
    provenance = {
        "source_stable": discover_sources(repo_path, suffix_map=suffix_map) == manifest,
        "config_stable": discover_config(repo_path) == config_manifest,
        "config_manifest": config_manifest,
        "source_manifest_scope": "registered_sources",
        "analyzed_languages": requested,
        "backend_components": components,
        "overlay_sources": sorted(overlays),
        "overlays_asked": overlays_asked,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "fingerprint": _fingerprint(manifest, config_manifest, components, overlays),
    }
    return {
        "schema": SCHEMA_GRAPH,
        "source_manifest": manifest,
        "backend": {"name": name, "version": version, "components": components,
                    "overlay_sources": sorted(overlays), "overlay_versions": overlays},
        "provenance": provenance,
        "nodes": nodes,
        "edges": edges,
        "unresolved_refs": unresolved_refs,
        "capabilities": [{"language": lang, "graph": gkind, "backend": name, "status": status}
                         for lang in (requested or ["unknown"]) for gkind in ("call", "import")],
        "diagnostics": diagnostics,
        "non_call_sites": {},
    }


def _overlays_of(snapshot: GraphSnapshot) -> dict[str, str]:
    return {name: snapshot.overlay_versions.get(name, "unknown") for name in sorted(snapshot.overlay_sources)}


def refine_graph(repo: Path, graph: dict[str, Any], overlays: list[str], *,
                 pyright_bin: str | Path | None = None) -> dict[str, Any]:
    """``graph``, which matches the source in ``repo``, after ``overlays``; the same object if there is nothing to do:
    it has one already, or ``auto`` meets a graph whose maker chose (``overlays_asked``) or of another format."""
    provenance, backend = graph.get("provenance") or {}, graph.get("backend") or {}
    readable = all("relation" in edge for edge in graph.get("edges") or [])
    if not overlays or backend.get("overlay_sources") or (
            overlays == ["auto"] and ("overlays_asked" in provenance or not readable or not graph.get("nodes"))):
        return graph
    if not readable:
        raise GraphError("the graph was made by another version of cbe; build it again to use an overlay")
    snapshot = default_registry(pyright_bin=pyright_bin).apply_overlays(GraphSnapshot.from_dict(graph), Path(repo), overlays)
    found = _overlays_of(snapshot)
    refined = {**graph, "diagnostics": snapshot.diagnostics,
               "provenance": {**provenance, "overlays_asked": overlays, "overlay_sources": sorted(found)}}
    if found:
        refined["edges"] = [edge.to_dict() for edge in snapshot.edges]
        refined["backend"] = {**backend, "overlay_sources": sorted(found), "overlay_versions": found}
        refined["provenance"]["fingerprint"] = _fingerprint(
            graph.get("source_manifest") or [], provenance.get("config_manifest") or [], backend.get("components") or [], found)
        refined["quality"] = graph_quality(refined, existing_paths=repository_files(Path(repo)))
    return refined


def _write_graph(graph: dict[str, Any], repo_path: Path, out_path: Path, files) -> dict[str, Any]:
    """Drop repository paths, add the quality report, and write the graph JSON."""
    graph = _scrub_repository_paths(graph, repo_path)
    graph["quality"] = graph_quality(graph, existing_paths=files)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return graph


def analyze_graph(
    repo: str | Path,
    output: str | Path,
    *,
    backend: str = "auto",
    languages: list[str] | None = None,
    incremental: bool = True,
    timeout: int = 300,
    codegraph_bin: str | Path | None = None,
    cbm_bin: str | Path | None = None,
    cbm_cache_dir: str | Path | None = None,
    pyright_bin: str | Path | None = None,
    registry: GraphBackendRegistry | None = None,
    overlays: list[str] | None = None,
) -> dict[str, Any]:
    """Build a canonical code graph via ``GraphBackendRegistry`` and write JSON to ``output``."""
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise GraphError("timeout must be a positive integer")
    repo_path = Path(repo).expanduser().resolve()
    if not repo_path.is_dir():
        raise GraphError(f"repository root is not a directory: {repo_path}")
    out_path = Path(output).expanduser()

    suffix_map = suffix_languages()
    manifest = discover_sources(repo_path, suffix_map=suffix_map)
    config_manifest = discover_config(repo_path)
    detected = sorted({entry["language"] for entry in manifest})
    requested = sorted(set(languages)) if languages else detected

    files = repository_files(repo_path)
    try:
        snapshot = build_snapshot(
            repo_path,
            backend=backend,
            incremental=incremental,
            languages=languages,
            timeout=timeout,
            codegraph_bin=codegraph_bin,
            cbm_bin=cbm_bin,
            cbm_cache_dir=cbm_cache_dir,
            pyright_bin=pyright_bin,
            registry=registry,
            overlays=overlays,
        )
    except GraphError as exc:
        failed_graph = _graph_document(
            repo_path, suffix_map, manifest, config_manifest, requested, name=backend, version="unavailable",
            status="failed", overlays={}, overlays_asked=overlays or [], nodes=[], edges=[], unresolved_refs=[],
            diagnostics=[{"path": None, "code": "no_backend_completed", "message": str(exc)},
                         {"path": None, "code": "backend_unavailable", "message": str(exc)}])
        failed_graph = _write_graph(failed_graph, repo_path, out_path, files)
        raise GraphError(str(exc), graph=failed_graph) from exc

    # Nodes and edges stay within the manifest: a backend may also index files that git ignores, or
    # non-source files, and ``validate_graph_provenance`` compares with ``discover_sources`` alone.
    manifest = _registered_source_manifest(manifest, suffix_map=suffix_map)
    registered_paths = {row["path"] for row in manifest}

    nodes = [
        snapshot.nodes[k].to_dict()
        for k in sorted(snapshot.nodes)
        if not snapshot.nodes[k].rel_path or snapshot.nodes[k].rel_path in registered_paths
    ]
    kept_node_ids = {n["id"] for n in nodes}
    edges = [
        e_dict
        for e in snapshot.edges
        for e_dict in (e.to_dict(),)
        if (
            e_dict.get("source") in kept_node_ids
            and e_dict.get("target") in kept_node_ids
            and (not e_dict.get("path") or e_dict.get("path") in registered_paths)
        )
    ]
    graph = _graph_document(
        repo_path, suffix_map, manifest, config_manifest, requested, name=snapshot.backend_name,
        version=snapshot.backend_version, status="resolved", overlays=_overlays_of(snapshot), overlays_asked=overlays or [],
        nodes=nodes, edges=edges, unresolved_refs=list(snapshot.unresolved_refs),
        diagnostics=list(snapshot.diagnostics))
    if not graph["provenance"]["source_stable"]:
        graph["diagnostics"].append({
            "path": None,
            "code": "source_changed_during_build",
            "message": "source bytes changed while the analyzer ran; the graph no longer matches the current source",
        })
    if not graph["provenance"]["config_stable"]:
        graph["diagnostics"].append({
            "path": None,
            "code": "config_changed_during_build",
            "message": "build/module-resolution configuration changed while the analyzer ran",
        })
    return _write_graph(graph, repo_path, out_path, files)


def _scrub_repository_paths(value, repo):
    """Remove the repository's absolute prefix from every graph text field."""
    if isinstance(value, dict):
        return {key: _scrub_repository_paths(item, repo) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub_repository_paths(item, repo) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_repository_paths(item, repo) for item in value)
    if isinstance(value, str):
        root = str(repo).rstrip(os.sep)
        return value.replace(root + os.sep, "").replace(root, ".")
    return value


def query_graph(
    graph: dict,
    *,
    paths: list[str] | None = None,
    kind: str | None = None,
    direction: str = "both",
    node_id: str | None = None,
) -> dict:
    """Select a local slice of an already-built graph. Pure; reads no source."""
    if not isinstance(graph, dict) or graph.get("schema") not in SUPPORTED_GRAPH_SCHEMAS:
        raise GraphError("expected a cbe-graph/1 or cbe-graph/2 payload")
    if kind is not None and kind not in GRAPH_KINDS:
        raise GraphError(f"unknown graph kind {kind!r}; expected one of {sorted(GRAPH_KINDS)}")
    if kind == "dataflow" and built_without_dataflow(graph):
        raise GraphError(NO_DATAFLOW_MESSAGE)
    if direction not in ("both", "in", "out"):
        raise GraphError(f"unknown direction {direction!r}")

    nodes = [node for node in graph.get("nodes", []) if isinstance(node, dict)]
    edges = [edge for edge in graph.get("edges", []) if isinstance(edge, dict)]
    by_id = {node.get("id"): node for node in nodes}

    canonical_paths: list[str] = []
    invalid_paths: list[str] = []
    for raw in paths or []:
        canonical = canonical_repo_path(raw)
        if canonical is None:
            invalid_paths.append(str(raw))
        else:
            canonical_paths.append(canonical)

    selected: set[str] = set()
    unmatched: list[str] = []
    if node_id is not None:
        if node_id not in by_id:
            raise GraphError(f"node {node_id!r} is not in this graph")
        selected.add(node_id)
    if canonical_paths:
        present = {node.get("path") for node in nodes}
        selected |= {node["id"] for node in nodes if node.get("path") in set(canonical_paths)}
        unmatched = sorted({path for path in canonical_paths if path not in present})

    if kind is not None:
        edges = [
            edge for edge in edges
            if edge.get("kind") == kind or edge.get("relation") == kind
        ]

    def incident(edge: dict) -> bool:
        source, target = edge.get("source"), edge.get("target")
        if direction in ("both", "out") and source in selected:
            return True
        if direction in ("both", "in") and target in selected:
            return True
        return False

    filtered = bool(paths or kind or node_id or invalid_paths)
    selection_requested = bool(paths or node_id or invalid_paths)
    if selected:
        kept_edges = [edge for edge in edges if incident(edge)]
        kept_ids = set(selected) if kind is None else ({node_id} if node_id else set())
        for edge in kept_edges:
            if edge.get("source") is not None:
                kept_ids.add(edge["source"])
            if edge.get("target") is not None:
                kept_ids.add(edge["target"])
        kept_nodes = [node for node in nodes if node.get("id") in kept_ids]
    elif selection_requested:
        kept_edges = []
        kept_nodes = []
    else:
        kept_edges = edges
        endpoint_ids = {edge.get(endpoint) for edge in edges for endpoint in ("source", "target")}
        kept_nodes = nodes if kind is None else [node for node in nodes if node.get("id") in endpoint_ids]

    diagnostics = list(graph.get("diagnostics", []))
    if unmatched:
        diagnostics.append({
            "path": None,
            "code": "query_paths_not_found",
            "message": "no graph node matches the requested path(s): " + ", ".join(unmatched[:10]),
        })
    if invalid_paths:
        diagnostics.append({
            "path": None,
            "code": "query_paths_invalid",
            "message": "query paths must be repo-relative POSIX paths: " + ", ".join(invalid_paths[:10]),
        })

    return {
        "schema": graph.get("schema") or SCHEMA_GRAPH,
        "backend": graph.get("backend"),
        "provenance": graph.get("provenance"),
        "source_manifest": list(graph.get("source_manifest", [])),
        "nodes": kept_nodes,
        "edges": kept_edges,
        "capabilities": graph.get("capabilities", []),
        "diagnostics": diagnostics,
        "scope": {
            "paths": canonical_paths or None,
            "kind": kind,
            "direction": direction,
            "node_id": node_id,
            "partial": filtered,
            "edge_filter": (
                ("incident_to_selection" if selected else "empty_selection")
                if selection_requested
                else ("kind_only" if kind else "none")
            ),
            "unmatched_paths": unmatched or None,
            "invalid_paths": invalid_paths or None,
        },
    }


__all__ = [
    "BACKEND_FAILURE_CODES",
    "DEFAULT_REGISTRY",
    "EDGE_KINDS",
    "GRAPH_CONFIG_NAMES",
    "GRAPH_CONFIG_SUFFIXES",
    "GRAPH_KINDS",
    "NORM_KINDS",
    "NO_DATAFLOW_MESSAGE",
    "SCHEMA_GRAPH",
    "SCHEMA_GRAPH_V1",
    "SCHEMA_GRAPH_V2",
    "SUPPORTED_GRAPH_SCHEMAS",
    "CbmBackend",
    "CodeGraphBackend",
    "GraphBackend",
    "GraphBackendError",
    "GraphBackendRegistry",
    "GraphEdge",
    "GraphError",
    "GraphNode",
    "GraphOverlayBackend",
    "GraphSnapshot",
    "SourceSpan",
    "TreeSitterFallbackBackend",
    "_prune_graph",
    "analyze_graph",
    "assign_canonical_keys",
    "build_canonical_key",
    "build_snapshot",
    "built_without_dataflow",
    "canonical_repo_path",
    "check_graph_source",
    "compute_sig_fp",
    "default_registry",
    "discover_config",
    "discover_sources",
    "graph_quality",
    "graph_state",
    "query_graph",
    "read_graph_quality",
    "refine_graph",
    "repository_files",
    "validate_canonical_key",
    "validate_graph_provenance",
    "validate_identities",
]
