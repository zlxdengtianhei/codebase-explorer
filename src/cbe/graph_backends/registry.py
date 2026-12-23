"""Pluggable Code Graph backend & overlay registry (R-14 / R-22).

Default order:
1. ``codegraph`` (``colbymchenry/codegraph v1.6.7+``) — primary engine
2. ``cbm`` (``DeusData/codebase-memory-mcp v0.12.1+``) — hot-standby engine
3. ``ast`` (``TreeSitterFallbackBackend``) — lightweight fallback

Overlay seam:
``register_overlay(overlay)`` reserves a clean Tier-2 enrichment hook (e.g.
future SCIP compiler-grade type/reference overlay) without changing downstream
consumers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .cbm import CbmBackend
from .codegraph import CodeGraphBackend
from .schema import GraphBackend, GraphBackendError, GraphOverlayBackend, GraphSnapshot
from .treesitter_fallback import TreeSitterFallbackBackend


def fallback_warning(graph: dict[str, Any] | None) -> str | None:
    """The line a command prints on stderr when ``auto`` ended at the built-in parser."""
    if not any(row.get("code") == "fallback_backend_used" for row in (graph or {}).get("diagnostics") or []):
        return None
    return ("cbe: warning: no external code graph tool (codegraph or codebase-memory-mcp) was found, so this graph "
            "comes from CBE's smaller built-in parser and misses more calls; see `cbe graph setup --check`")


class GraphBackendRegistry:
    """Registry for pluggable primary graph backends and optional Tier-2 overlays."""

    def __init__(self) -> None:
        self._backends: dict[str, GraphBackend] = {}
        self._order: list[str] = []
        self._overlays: dict[str, GraphOverlayBackend] = {}

    def register(self, backend: GraphBackend, *, priority: int | None = None) -> None:
        name = backend.name
        self._backends[name] = backend
        if name in self._order:
            self._order.remove(name)
        if priority is None:
            self._order.append(name)
        else:
            self._order.insert(priority, name)

    def register_overlay(self, overlay: GraphOverlayBackend) -> None:
        """Register an optional Tier-2 overlay source (e.g. future SCIP backend)."""
        self._overlays[overlay.name] = overlay

    def get(self, name: str) -> GraphBackend:
        if name not in self._backends:
            available = ", ".join(self._order)
            raise GraphBackendError(
                f"unknown graph backend {name!r}; registered backends: {available}",
                backend=name,
                code="backend_unavailable",
            )
        return self._backends[name]

    def list_overlays(self) -> list[str]:
        return sorted(self._overlays)

    def select(self, preferred: str = "auto", *, allow_fallback: bool = True) -> GraphBackend:
        """Select an available backend by name or priority order."""
        if preferred and preferred != "auto":
            backend = self.get(preferred)
            if not backend.is_available():
                raise GraphBackendError(
                    f"requested graph backend {preferred!r} is not available in this environment",
                    backend=preferred,
                    code="backend_unavailable",
                )
            return backend
        for name in self._order:
            if name == "ast" and not allow_fallback:
                continue
            backend = self._backends[name]
            if backend.is_available():
                return backend
        raise GraphBackendError(
            "no graph backend is available (checked: " + ", ".join(self._order) + ")",
            code="backend_unavailable",
        )

    def index_repo(
        self,
        repo_root: Path,
        *,
        backend: str = "auto",
        incremental: bool = True,
        languages: list[str] | None = None,
        timeout: int = 300,
        overlays: list[str] | None = None,
    ) -> GraphSnapshot:
        """Index ``repo_root`` with selected backend and apply any requested Tier-2 overlays."""
        chosen = self.select(backend)
        snapshot = chosen.index_repo(
            repo_root,
            incremental=incremental,
            languages=languages,
            timeout=timeout,
        )
        if backend == "auto" and chosen.name == "ast":
            snapshot.diagnostics.append({
                "path": None,
                "code": "fallback_backend_used",
                "message": "external codegraph/cbm binaries not found; used tree-sitter fallback backend",
            })
        for overlay_name in overlays or []:
            overlay = self._overlays.get(overlay_name)
            if overlay is None or not overlay.is_available():
                snapshot.diagnostics.append({
                    "path": None,
                    "code": "overlay_unavailable",
                    "message": f"requested Tier-2 overlay {overlay_name!r} is not available",
                })
                continue
            snapshot = overlay.overlay(snapshot, Path(repo_root))
            if overlay_name not in snapshot.overlay_sources:
                snapshot.overlay_sources.append(overlay_name)
        return snapshot

    def status_report(self) -> dict[str, Any]:
        """Return availability and version of every registered backend and overlay."""
        backends_info: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        for name in self._order:
            b = self._backends[name]
            avail = b.is_available()
            backends_info[name] = {
                "available": avail,
                "version": b.version() if avail else None,
            }
            if name in ("codegraph", "cbm") and not avail:
                missing.append(name)
        overlays_info = {
            name: {"available": ov.is_available()}
            for name, ov in sorted(self._overlays.items())
        }
        default_active = next((n for n in self._order if backends_info[n]["available"]), None)
        return {
            "default_backend": default_active,
            "backends": backends_info,
            "overlays": overlays_info,
            "missing": [] if default_active in ("codegraph", "cbm") else missing,
        }


def default_registry() -> GraphBackendRegistry:
    """Create a fresh default registry (``codegraph`` -> ``cbm`` -> ``ast``)."""
    reg = GraphBackendRegistry()
    reg.register(CodeGraphBackend())
    reg.register(CbmBackend())
    reg.register(TreeSitterFallbackBackend())
    return reg


DEFAULT_REGISTRY = default_registry()
