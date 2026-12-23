"""Thin anti-corruption layer for pluggable Code Graph backends (CBE v4).

Provides a clean, pluggable ``GraphBackend`` anti-corruption layer:
protocol-driven registry backed by ``colbymchenry/codegraph`` (default primary),
``codebase-memory-mcp`` (hot-standby), and ``TreeSitterFallbackBackend`` (offline
fallback), plus the optional overlay ``pyright``, which resolves names in Python
files by type.
"""

from __future__ import annotations

from ._paths import canonical_repo_path
from .canonical_key import (
    RawSymbol,
    assign_canonical_keys,
    build_canonical_key,
    compute_sig_fp,
    normalize_edge_kind,
    normalize_kind,
    normalize_rel_path,
    strip_comments_and_whitespace,
    validate_canonical_key,
)
from .cbm import CbmBackend, find_cbm_bin
from .codegraph import CodeGraphBackend, find_codegraph_bin
from .identity import repository_files, validate_identities
from .pyright_overlay import PyrightOverlay, find_pyright_bin
from .registry import DEFAULT_REGISTRY, GraphBackendRegistry, default_registry
from .schema import (
    EDGE_KINDS,
    NORM_KINDS,
    SCHEMA_GRAPH_V1,
    SCHEMA_GRAPH_V2,
    GraphBackend,
    GraphBackendError,
    GraphEdge,
    GraphNode,
    GraphOverlayBackend,
    GraphSnapshot,
    SourceSpan,
)
from .treesitter_fallback import TreeSitterFallbackBackend

__all__ = [
    "DEFAULT_REGISTRY",
    "EDGE_KINDS",
    "NORM_KINDS",
    "SCHEMA_GRAPH_V1",
    "SCHEMA_GRAPH_V2",
    "CbmBackend",
    "CodeGraphBackend",
    "GraphBackend",
    "GraphBackendError",
    "GraphBackendRegistry",
    "GraphEdge",
    "GraphNode",
    "GraphOverlayBackend",
    "GraphSnapshot",
    "PyrightOverlay",
    "RawSymbol",
    "SourceSpan",
    "TreeSitterFallbackBackend",
    "assign_canonical_keys",
    "build_canonical_key",
    "canonical_repo_path",
    "compute_sig_fp",
    "default_registry",
    "find_cbm_bin",
    "find_codegraph_bin",
    "find_pyright_bin",
    "normalize_edge_kind",
    "normalize_kind",
    "normalize_rel_path",
    "repository_files",
    "strip_comments_and_whitespace",
    "validate_canonical_key",
    "validate_identities",
]
