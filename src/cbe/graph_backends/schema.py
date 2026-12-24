"""Backend-independent code graph contracts and protocols.

Defines the canonical data model consumed by ``cbe.graph``, ``cbe.delta``,
``cbe.cluster``, and Wave 2 authoring/publishing/query modules. Stable identity
(``canonical_key``) is strictly separated from volatile source coordinates
(``SourceSpan``), and ``backend_native_id`` is kept strictly in-memory for
diagnostics and never serialized as a persistent key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

SCHEMA_GRAPH_V2 = "cbe-graph/2"
SCHEMA_GRAPH_V1 = "cbe-graph/1"

#: Closed cross-language node kind set shared by all adapters.
NORM_KINDS: frozenset[str] = frozenset({
    "module",
    "class",
    "function",
    "method",
    "interface",
    "type",
    "variable",
})

#: Closed cross-language edge kind set shared by all adapters.
EDGE_KINDS: frozenset[str] = frozenset({
    "calls",
    "imports",
    "extends",
    "implements",
    "instantiates",
    "decorates",
    "references",
    "contains",
})


class GraphBackendError(RuntimeError):
    """Raised when a graph backend fails to index or read a repository."""

    def __init__(
        self,
        message: str,
        *,
        backend: str = "",
        code: str = "backend_error",
        returncode: int | None = None,
        stderr: str = "",
    ):
        super().__init__(message)
        self.backend = backend
        self.code = code
        self.returncode = returncode
        self.stderr = stderr


@dataclass(frozen=True)
class SourceSpan:
    """Volatile source coordinates (never part of symbol identity)."""

    rel_path: str
    start_line: int
    end_line: int
    start_byte: int | None = None
    end_byte: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rel_path": self.rel_path,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }
        if self.start_byte is not None:
            out["start_byte"] = self.start_byte
        if self.end_byte is not None:
            out["end_byte"] = self.end_byte
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SourceSpan:
        return cls(
            rel_path=str(data.get("rel_path") or data.get("path") or ""),
            start_line=int(data.get("start_line") or 0),
            end_line=int(data.get("end_line") or 0),
            start_byte=data.get("start_byte"),
            end_byte=data.get("end_byte"),
        )


@dataclass(frozen=True)
class GraphNode:
    """Backend-independent symbol node with separated identity and span."""

    canonical_key: str
    rel_path: str
    norm_kind: str
    norm_qname: str
    name: str
    span: SourceSpan
    language: str = "unknown"
    signature: str = ""
    sig_fp: str = ""
    docstring: str = ""
    decorators: tuple[str, ...] = ()
    is_exported: bool = False
    #: In-memory debug pointer to backend's internal ID; NEVER serialized as id.
    backend_native_id: str = field(default="", repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to canonical JSON dict (omits ``backend_native_id``)."""
        out: dict[str, Any] = {
            "id": self.canonical_key,
            "canonical_key": self.canonical_key,
            "path": self.rel_path,
            "rel_path": self.rel_path,
            "kind": self.norm_kind,
            "norm_kind": self.norm_kind,
            "name": self.name,
            "qualified_name": self.norm_qname,
            "norm_qname": self.norm_qname,
            "language": self.language,
            "start_line": self.span.start_line,
            "end_line": self.span.end_line,
            "span": self.span.to_dict(),
            "signature": self.signature,
            "sig_fp": self.sig_fp,
        }
        if self.docstring:
            out["docstring"] = self.docstring
        if self.decorators:
            out["decorators"] = list(self.decorators)
        if self.is_exported:
            out["is_exported"] = True
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GraphNode:
        span_raw = data.get("span")
        rel_path = str(data.get("rel_path") or data.get("path") or "")
        if isinstance(span_raw, dict):
            span = SourceSpan.from_dict(span_raw)
        else:
            span = SourceSpan(
                rel_path=rel_path,
                start_line=int(data.get("start_line") or 0),
                end_line=int(data.get("end_line") or 0),
                start_byte=data.get("start_byte"),
                end_byte=data.get("end_byte"),
            )
        ckey = str(data.get("canonical_key") or data.get("id") or "")
        norm_kind = str(data.get("norm_kind") or data.get("kind") or "variable")
        norm_qname = str(data.get("norm_qname") or data.get("qualified_name") or data.get("name") or "")
        return cls(
            canonical_key=ckey,
            rel_path=rel_path,
            norm_kind=norm_kind,
            norm_qname=norm_qname,
            name=str(data.get("name") or norm_qname.rsplit(".", 1)[-1]),
            span=span,
            language=str(data.get("language") or "unknown"),
            signature=str(data.get("signature") or ""),
            sig_fp=str(data.get("sig_fp") or ""),
            docstring=str(data.get("docstring") or ""),
            decorators=tuple(data.get("decorators") or ()),
            is_exported=bool(data.get("is_exported", False)),
        )


@dataclass(frozen=True)
class GraphEdge:
    """Directed semantic relationship anchored by ``canonical_key`` endpoints."""

    source_key: str
    target_key: str
    kind: str
    confidence: float = 1.0
    provenance: str = "extracted"
    rel_path: str = ""
    line: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    #: ``typed``: the type of the expression names the target. ``name``: only spelling and imports do.
    verification: str = "name"
    #: Every line of the source that uses the target this way; empty when ``line`` is the only one.
    lines: tuple[int, ...] = ()

    @property
    def all_lines(self) -> tuple[int, ...]:
        return self.lines or (() if self.line is None else (self.line,))

    def to_dict(self) -> dict[str, Any]:
        # Map edge kind to legacy-compatible category for readers expecting call/import
        legacy_kind = "call" if self.kind in {"calls", "instantiates", "decorates"} else (
            "import" if self.kind == "imports" else self.kind
        )
        out: dict[str, Any] = {
            "id": f"{self.source_key}->{self.kind}->{self.target_key}",
            "source": self.source_key,
            "target": self.target_key,
            "source_key": self.source_key,
            "target_key": self.target_key,
            "kind": legacy_kind,
            "relation": self.kind,
            "status": "resolved",
            "confidence": self.confidence,
            "provenance": self.provenance,
            "verification": self.verification,
        }
        if self.rel_path:
            out["path"] = self.rel_path
        if self.line is not None:
            out["line"] = self.line
            out["lines"] = list(self.all_lines)
        if self.metadata:
            out["metadata"] = dict(self.metadata)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GraphEdge:
        kind = str(data.get("relation") or data.get("kind") or "references")
        if kind == "call":
            kind = "calls"
        elif kind == "import":
            kind = "imports"
        return cls(
            source_key=str(data.get("source_key") or data.get("source") or ""),
            target_key=str(data.get("target_key") or data.get("target") or ""),
            kind=kind,
            confidence=float(data.get("confidence", 1.0)),
            provenance=str(data.get("provenance") or "extracted"),
            rel_path=str(data.get("path") or data.get("rel_path") or ""),
            line=data.get("line"),
            metadata=dict(data.get("metadata") or {}),
            verification=str(data.get("verification") or "name"),
            lines=tuple(lines) if len(lines := data.get("lines") or ()) > 1 else (),
        )


@dataclass
class GraphSnapshot:
    """Complete backend-independent snapshot of a repository code graph."""

    backend_name: str
    backend_version: str
    repo_root: str
    nodes: dict[str, GraphNode] = field(default_factory=dict)
    edges: list[GraphEdge] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    unresolved_refs: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    overlay_sources: list[str] = field(default_factory=list)
    overlay_versions: dict[str, str] = field(default_factory=dict)
    schema: str = SCHEMA_GRAPH_V2

    def neighbors(
        self,
        canonical_key: str,
        *,
        direction: str = "both",
        kinds: set[str] | None = None,
    ) -> list[GraphEdge]:
        """Return incident edges for ``canonical_key``."""
        out: list[GraphEdge] = []
        for edge in self.edges:
            if kinds is not None and edge.kind not in kinds:
                continue
            if direction in ("both", "out") and edge.source_key == canonical_key:
                out.append(edge)
            elif direction in ("both", "in") and edge.target_key == canonical_key:
                out.append(edge)
        return out

    def to_dict(self) -> dict[str, Any]:
        """Serialize snapshot in canonical v2 format."""
        return {
            "schema": self.schema,
            "backend": {
                "name": self.backend_name,
                "version": self.backend_version,
                "components": [{"name": self.backend_name, "version": self.backend_version, "status": "resolved"}],
                "overlay_sources": list(self.overlay_sources),
                **({"overlay_versions": dict(self.overlay_versions)} if self.overlay_versions else {}),
            },
            "repo_root": self.repo_root,
            "files": dict(sorted(self.files.items())),
            "nodes": [self.nodes[k].to_dict() for k in sorted(self.nodes)],
            "edges": [e.to_dict() for e in self.edges],
            "unresolved_refs": list(self.unresolved_refs),
            "diagnostics": list(self.diagnostics),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GraphSnapshot:
        backend = data.get("backend") or {}
        nodes_map: dict[str, GraphNode] = {}
        for row in data.get("nodes") or []:
            node = GraphNode.from_dict(row)
            nodes_map[node.canonical_key] = node
        edges = [GraphEdge.from_dict(row) for row in data.get("edges") or []]
        files: dict[str, str] = {}
        if isinstance(data.get("files"), dict):
            files = {str(k): str(v) for k, v in data["files"].items()}
        elif isinstance(data.get("source_manifest"), list):
            for row in data["source_manifest"]:
                if isinstance(row, dict) and row.get("path") and row.get("sha256"):
                    files[str(row["path"])] = str(row["sha256"])
        return cls(
            backend_name=str(backend.get("name") or "unknown"),
            backend_version=str(backend.get("version") or "unknown"),
            repo_root=str(data.get("repo_root") or ""),
            nodes=nodes_map,
            edges=edges,
            files=files,
            unresolved_refs=list(data.get("unresolved_refs") or []),
            diagnostics=list(data.get("diagnostics") or []),
            overlay_sources=list(backend.get("overlay_sources") or []),
            overlay_versions=dict(backend.get("overlay_versions") or {}),
            schema=str(data.get("schema") or SCHEMA_GRAPH_V2),
        )


@runtime_checkable
class GraphBackend(Protocol):
    """Pluggable Code Graph engine protocol (R-14 / R-22)."""

    name: str

    def is_available(self) -> bool:
        """Return True iff the underlying tool/runtime is ready to execute."""
        ...

    def version(self) -> str:
        """Return the resolved version string of the backend."""
        ...

    def index_repo(
        self,
        repo_root: Path,
        *,
        incremental: bool = True,
        languages: list[str] | None = None,
        timeout: int = 300,
    ) -> GraphSnapshot:
        """Index ``repo_root`` and return a normalized ``GraphSnapshot``."""
        ...


@runtime_checkable
class GraphOverlayBackend(Protocol):
    """Optional Tier-2 semantic overlay protocol (e.g. future SCIP enrichment). An overlay that costs much has a
    method ``automatic`` too, with the arguments of ``overlay``: it is what ``auto`` runs, and it raises
    ``GraphBackendError`` where it would take too long or has nothing to do."""

    name: str

    def is_available(self) -> bool:
        ...

    def overlay(self, snapshot: GraphSnapshot, repo_root: Path) -> GraphSnapshot:
        ...
