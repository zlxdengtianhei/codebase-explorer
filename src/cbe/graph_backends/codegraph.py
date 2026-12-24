"""Thin anti-corruption adapter for ``colbymchenry/codegraph`` (v1.6.7+).

Runs ``codegraph init -y --local-only`` or ``codegraph sync`` with telemetry
explicitly disabled (``CODEGRAPH_TELEMETRY=0``, ``DO_NOT_TRACK=1``), reads
``.codegraph/codegraph.db`` strictly read-only, verifies required schema tables,
and translates all symbols & edges through ``assign_canonical_keys`` so
``codegraph``'s line-hashed native ``nodes.id`` is NEVER persisted as an ID.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from .canonical_key import (
    RawSymbol,
    assign_canonical_keys,
    normalize_edge_kind,
    normalize_rel_path,
)
from .schema import GraphBackendError, GraphEdge, GraphNode, GraphSnapshot

REQUIRED_TABLES = frozenset({"nodes", "edges", "files", "unresolved_refs"})

_SAFE_ENV_KEYS = (
    "PATH",
    "HOME",
    "USER",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "TEMP",
    "TMP",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
)


def _sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal whitelisted subprocess environment with telemetry off."""
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    env["CODEGRAPH_TELEMETRY"] = "0"
    env["DO_NOT_TRACK"] = "1"
    if extra:
        env.update(extra)
    return env


def find_codegraph_bin(explicit: str | Path | None = None) -> Path | None:
    """Locate the ``codegraph`` binary in priority order."""
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(Path(explicit).expanduser())
    env_bin = os.environ.get("CBE_CODEGRAPH_BIN")
    if env_bin:
        candidates.append(Path(env_bin).expanduser())
    which = shutil.which("codegraph")
    if which:
        candidates.append(Path(which))
    cache_root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    candidates.extend([
        cache_root / "cbe" / "tools" / "codegraph" / "bin" / "codegraph",
        cache_root / "cbe" / "tools" / "codegraph-linux-x64" / "bin" / "codegraph",
    ])
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    return None


class CodeGraphBackend:
    """Default primary Code Graph adapter backed by ``colbymchenry/codegraph``."""

    name = "codegraph"

    def __init__(self, binary_path: str | Path | None = None):
        self._explicit_bin = Path(binary_path).expanduser() if binary_path is not None else None
        self._cached_version: str | None = None

    def _resolve_bin(self) -> Path | None:
        return find_codegraph_bin(self._explicit_bin)

    def is_available(self) -> bool:
        return self._resolve_bin() is not None

    def version(self) -> str:
        if self._cached_version is not None:
            return self._cached_version
        binary = self._resolve_bin()
        if binary is None:
            return "unavailable"
        try:
            proc = subprocess.run(
                [str(binary), "--version"],
                capture_output=True,
                text=True,
                timeout=15,
                env=_sanitized_env(),
            )
            out = (proc.stdout or proc.stderr or "").strip().splitlines()
            self._cached_version = out[0].strip() if out else "unknown"
        except (OSError, subprocess.SubprocessError) as exc:
            self._cached_version = f"error:{exc}"
        return self._cached_version

    def _run_cli(self, binary: Path, args: list[str], cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]:
        try:
            proc = subprocess.run(
                [str(binary), *args],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=timeout,
                env=_sanitized_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise GraphBackendError(
                f"codegraph timed out after {timeout}s: {' '.join(args)}",
                backend=self.name,
                code="backend_timeout",
            ) from exc
        except OSError as exc:
            raise GraphBackendError(
                f"failed to execute codegraph binary {binary}: {exc}",
                backend=self.name,
                code="backend_error",
            ) from exc
        if proc.returncode != 0:
            raise GraphBackendError(
                f"codegraph {' '.join(args)} exited with {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:400]}",
                backend=self.name,
                code="backend_error",
                returncode=proc.returncode,
                stderr=proc.stderr or "",
            )
        return proc

    def index_repo(
        self,
        repo_root: Path,
        *,
        incremental: bool = True,
        languages: list[str] | None = None,
        timeout: int = 300,
    ) -> GraphSnapshot:
        """Index or incrementally sync ``repo_root`` via ``codegraph`` CLI and read its SQLite DB."""
        repo = Path(repo_root).expanduser().resolve()
        if not repo.is_dir():
            raise GraphBackendError(f"repository root is not a directory: {repo}", backend=self.name)
        binary = self._resolve_bin()
        if binary is None:
            raise GraphBackendError(
                "codegraph binary not found; set CBE_CODEGRAPH_BIN or pass binary_path",
                backend=self.name,
                code="backend_unavailable",
            )

        db_path = repo / ".codegraph" / "codegraph.db"
        if db_path.is_file() and incremental:
            self._run_cli(binary, ["sync", str(repo), "--quiet"], cwd=repo, timeout=timeout)
        else:
            if db_path.is_file() and not incremental:
                # Re-initialize cleanly when full rebuild is explicitly requested
                shutil.rmtree(repo / ".codegraph", ignore_errors=True)
            self._run_cli(binary, ["init", str(repo), "-y", "--local-only"], cwd=repo, timeout=timeout)

        if not db_path.is_file():
            raise GraphBackendError(
                f"codegraph completed without creating {db_path}",
                backend=self.name,
                code="backend_error",
            )
        return self.read_sqlite(db_path, repo, languages=languages)

    def read_sqlite(
        self,
        db_path: Path,
        repo_root: Path,
        *,
        languages: list[str] | None = None,
    ) -> GraphSnapshot:
        """Strictly read-only ingestion of ``.codegraph/codegraph.db`` into a ``GraphSnapshot``."""
        repo = Path(repo_root).expanduser().resolve()
        wanted_langs = {lang.lower() for lang in languages} if languages else None
        con = sqlite3.connect(f"{Path(db_path).absolute().as_uri()}?mode=ro", uri=True)
        try:
            tables = {
                row[0]
                for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            missing = REQUIRED_TABLES - tables
            if missing:
                raise GraphBackendError(
                    f"codegraph SQLite schema missing required table(s): {sorted(missing)}",
                    backend=self.name,
                    code="schema_mismatch",
                )

            files_map: dict[str, str] = {}
            for fpath, chash, flang in con.execute("SELECT path, content_hash, language FROM files").fetchall():
                rel = normalize_rel_path(fpath)
                if not rel:
                    continue
                if wanted_langs and (flang or "").lower() not in wanted_langs:
                    continue
                # Compute real SHA-256 of disk bytes when available for consistent provenance
                full = repo / rel
                if full.is_file():
                    files_map[rel] = hashlib.sha256(full.read_bytes()).hexdigest()
                else:
                    files_map[rel] = str(chash or "")

            raw_symbols: list[RawSymbol] = []
            for row in con.execute(
                """
                SELECT id, kind, name, qualified_name, file_path, language,
                       start_line, end_line, docstring, signature, decorators, is_exported
                FROM nodes
                """
            ).fetchall():
                (
                    native_id,
                    kind,
                    name,
                    qname,
                    fpath,
                    lang,
                    start_line,
                    end_line,
                    docstring,
                    signature,
                    decorators_raw,
                    is_exported,
                ) = row
                rel = normalize_rel_path(fpath)
                if not rel:
                    continue
                if wanted_langs and (lang or "").lower() not in wanted_langs:
                    continue
                decorators: tuple[str, ...] = ()
                if decorators_raw:
                    try:
                        parsed = json.loads(decorators_raw)
                        if isinstance(parsed, list):
                            decorators = tuple(str(x) for x in parsed if x is not None)
                    except json.JSONDecodeError:
                        decorators = ()
                raw_symbols.append(
                    RawSymbol(
                        backend_native_id=str(native_id),
                        rel_path=rel,
                        raw_kind=str(kind or ""),
                        name=str(name or ""),
                        raw_qname=str(qname or name or ""),
                        start_line=int(start_line or 0),
                        end_line=int(end_line or 0),
                        language=str(lang or "unknown").lower(),
                        signature=str(signature or ""),
                        docstring=str(docstring or ""),
                        decorators=decorators,
                        is_exported=bool(is_exported),
                    )
                )

            nodes = assign_canonical_keys(raw_symbols, repo)
            native_to_key: dict[str, str] = {
                node.backend_native_id: node.canonical_key
                for node in nodes
                if node.backend_native_id
            }
            nodes_by_key: dict[str, GraphNode] = {node.canonical_key: node for node in nodes}

            # Map edges strictly via canonical_key; drop edges referencing filtered aux nodes
            edges: list[GraphEdge] = []
            seen_edges: set[tuple[str, str, str, int | None]] = set()
            for src_id, tgt_id, ekind, meta_raw, line, prov in con.execute(
                "SELECT source, target, kind, metadata, line, provenance FROM edges"
            ).fetchall():
                src_key = native_to_key.get(str(src_id))
                tgt_key = native_to_key.get(str(tgt_id))
                if not src_key or not tgt_key or src_key == tgt_key:
                    continue
                norm_ekind = normalize_edge_kind(str(ekind or ""))
                if norm_ekind is None:
                    continue
                meta: dict[str, Any] = {}
                confidence = 1.0
                if meta_raw:
                    try:
                        parsed = json.loads(meta_raw)
                        if isinstance(parsed, dict):
                            meta = parsed
                            if isinstance(parsed.get("confidence"), (int, float)):
                                confidence = float(parsed["confidence"])
                    except json.JSONDecodeError:
                        pass
                dedup = (src_key, tgt_key, norm_ekind, line)
                if dedup in seen_edges:
                    continue
                seen_edges.add(dedup)
                src_node = nodes_by_key[src_key]
                edges.append(
                    GraphEdge(
                        source_key=src_key,
                        target_key=tgt_key,
                        kind=norm_ekind,
                        confidence=confidence,
                        provenance=str(prov or "extracted"),
                        rel_path=src_node.rel_path,
                        line=int(line) if line is not None else None,
                        metadata=meta,
                    )
                )

            unresolved: list[dict[str, Any]] = []
            for from_id, ref_name, ref_kind, line, fpath, status in con.execute(
                "SELECT from_node_id, reference_name, reference_kind, line, file_path, status FROM unresolved_refs"
            ).fetchall():
                rel = normalize_rel_path(fpath)
                if wanted_langs and rel and rel not in files_map:
                    continue
                unresolved.append({
                    "source_key": native_to_key.get(str(from_id), ""),
                    "reference_name": str(ref_name or ""),
                    "reference_kind": str(ref_kind or ""),
                    "rel_path": rel,
                    "line": int(line) if line is not None else None,
                    "status": str(status or "pending"),
                })
        finally:
            con.close()

        return GraphSnapshot(
            backend_name=self.name,
            backend_version=self.version(),
            repo_root=str(repo),
            nodes=nodes_by_key,
            edges=edges,
            files=files_map,
            unresolved_refs=unresolved,
        )
