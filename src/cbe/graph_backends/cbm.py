"""Thin anti-corruption adapter for ``DeusData/codebase-memory-mcp`` (v0.12.1+).

Invokes ``codebase-memory-mcp cli --quiet index_repository`` with an isolated
``CBM_CACHE_DIR`` (never touching global state or running an MCP server), reads
its SQLite DB strictly read-only, strips CBM's ``<project>.<module>.`` prefix,
and feeds all symbols through ``assign_canonical_keys`` so core symbols yield
0% drift against ``CodeGraphBackend``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from .canonical_key import RawSymbol, assign_canonical_keys, normalize_edge_kind, normalize_rel_path
from .schema import GraphBackendError, GraphEdge, GraphNode, GraphSnapshot

REQUIRED_TABLES = frozenset({"nodes", "edges", "projects"})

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


def _sanitized_env(cache_dir: Path) -> dict[str, str]:
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    env["CBM_CACHE_DIR"] = str(cache_dir)
    return env


def find_cbm_bin(explicit: str | Path | None = None) -> Path | None:
    """Locate the ``codebase-memory-mcp`` binary in priority order."""
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(Path(explicit).expanduser())
    env_bin = os.environ.get("CBE_CBM_BIN")
    if env_bin:
        candidates.append(Path(env_bin).expanduser())
    which = shutil.which("codebase-memory-mcp")
    if which:
        candidates.append(Path(which))
    cache_root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    candidates.append(cache_root / "cbe" / "tools" / "cbm" / "codebase-memory-mcp")
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    return None


def _strip_cbm_module_prefix(qn: str, project_name: str, rel_path: str, name: str) -> str:
    """Strip CBM's ``<project>.<module_path>.`` prefix from ``qualified_name``."""
    s = qn or ""
    if project_name and s.startswith(project_name + "."):
        s = s[len(project_name) + 1:]
    p = normalize_rel_path(rel_path)
    if p:
        no_ext = re.sub(r"\.[^./]+$", "", p)
        parts = [seg for seg in no_ext.split("/") if seg]
        candidates = [".".join(parts)]
        if parts and parts[-1] in ("__init__", "index"):
            candidates.append(".".join(parts[:-1]))
        for cand in sorted({c for c in candidates if c}, key=len, reverse=True):
            if s.startswith(cand + "."):
                s = s[len(cand) + 1:]
                break
            if s == cand:
                s = name
                break
    return s or name


def _repo_slug(repo: Path) -> str:
    """Match CBM's project DB naming convention for an absolute repo path."""
    return str(repo).lstrip("/").replace("/", "-")


class CbmBackend:
    """Hot-standby Code Graph adapter backed by ``codebase-memory-mcp``."""

    name = "cbm"

    def __init__(
        self,
        binary_path: str | Path | None = None,
        cache_dir: str | Path | None = None,
    ):
        self._explicit_bin = Path(binary_path).expanduser() if binary_path is not None else None
        self._cache_dir = Path(cache_dir).expanduser() if cache_dir is not None else None
        self._cached_version: str | None = None

    def _resolve_bin(self) -> Path | None:
        return find_cbm_bin(self._explicit_bin)

    def _resolve_cache_dir(self) -> Path:
        if self._cache_dir is not None:
            return self._cache_dir
        cache_root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        return cache_root / "cbe" / "cbm-cache"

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
                env=_sanitized_env(self._resolve_cache_dir()),
            )
            out = (proc.stdout or proc.stderr or "").strip().splitlines()
            self._cached_version = out[0].strip() if out else "unknown"
        except (OSError, subprocess.SubprocessError) as exc:
            self._cached_version = f"error:{exc}"
        return self._cached_version

    def _locate_db(self, cache_dir: Path, repo: Path) -> Path:
        expected = cache_dir / f"{_repo_slug(repo)}.db"
        if expected.is_file():
            return expected
        # Scan cache dir for any DB whose projects.root_path matches repo
        repo_str = str(repo)
        for db_file in sorted(cache_dir.glob("*.db")):
            try:
                con = sqlite3.connect(f"{db_file.absolute().as_uri()}?mode=ro", uri=True)
                try:
                    cols = {r[1] for r in con.execute("PRAGMA table_info(projects)").fetchall()}
                    if "root_path" in cols:
                        rows = con.execute("SELECT root_path FROM projects").fetchall()
                        if any(Path(r[0]).resolve() == repo for r in rows if r and r[0]):
                            return db_file
                    rows = con.execute("SELECT name FROM projects").fetchall()
                    if any(r[0] == _repo_slug(repo) for r in rows if r and r[0]):
                        return db_file
                finally:
                    con.close()
            except sqlite3.Error:
                continue
        raise GraphBackendError(
            f"codebase-memory-mcp indexed {repo_str} but no matching SQLite DB found in {cache_dir}",
            backend=self.name,
            code="backend_error",
        )

    def index_repo(
        self,
        repo_root: Path,
        *,
        incremental: bool = True,
        languages: list[str] | None = None,
        timeout: int = 300,
    ) -> GraphSnapshot:
        """Index ``repo_root`` using ``codebase-memory-mcp cli`` and read its SQLite DB."""
        repo = Path(repo_root).expanduser().resolve()
        if not repo.is_dir():
            raise GraphBackendError(f"repository root is not a directory: {repo}", backend=self.name)
        binary = self._resolve_bin()
        if binary is None:
            raise GraphBackendError(
                "codebase-memory-mcp binary not found; set CBE_CBM_BIN or pass binary_path",
                backend=self.name,
                code="backend_unavailable",
            )
        cache_dir = self._resolve_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
        if not incremental:
            stale_db = cache_dir / f"{_repo_slug(repo)}.db"
            stale_db.unlink(missing_ok=True)

        payload = json.dumps({"repo_path": str(repo)})
        try:
            proc = subprocess.run(
                [str(binary), "cli", "--quiet", "index_repository", payload],
                cwd=str(repo),
                capture_output=True,
                text=True,
                timeout=timeout,
                env=_sanitized_env(cache_dir),
            )
        except subprocess.TimeoutExpired as exc:
            raise GraphBackendError(
                f"codebase-memory-mcp timed out after {timeout}s",
                backend=self.name,
                code="backend_timeout",
            ) from exc
        except OSError as exc:
            raise GraphBackendError(
                f"failed to execute codebase-memory-mcp binary {binary}: {exc}",
                backend=self.name,
                code="backend_error",
            ) from exc
        if proc.returncode != 0:
            raise GraphBackendError(
                f"codebase-memory-mcp exited with {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:400]}",
                backend=self.name,
                code="backend_error",
                returncode=proc.returncode,
                stderr=proc.stderr or "",
            )

        db_path = self._locate_db(cache_dir, repo)
        return self.read_sqlite(db_path, repo, languages=languages)

    def read_sqlite(
        self,
        db_path: Path,
        repo_root: Path,
        *,
        languages: list[str] | None = None,
    ) -> GraphSnapshot:
        """Strictly read-only ingestion of CBM SQLite DB into a ``GraphSnapshot``."""
        from cbe import grammars  # noqa: PLC0415

        repo = Path(repo_root).expanduser().resolve()
        wanted_langs = {lang.lower() for lang in languages} if languages else None
        suffix_map = grammars.suffix_languages()

        con = sqlite3.connect(f"{Path(db_path).absolute().as_uri()}?mode=ro", uri=True)
        try:
            tables = {
                row[0]
                for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            missing = REQUIRED_TABLES - tables
            if missing:
                raise GraphBackendError(
                    f"cbm SQLite schema missing required table(s): {sorted(missing)}",
                    backend=self.name,
                    code="schema_mismatch",
                )
            proj_row = con.execute("SELECT name FROM projects LIMIT 1").fetchone()
            project_name = str(proj_row[0]) if proj_row and proj_row[0] else ""

            raw_symbols: list[RawSymbol] = []
            files_seen: set[str] = set()
            for row in con.execute(
                "SELECT id, label, name, qualified_name, file_path, start_line, end_line, properties FROM nodes"
            ).fetchall():
                native_id, label, name, qn, fpath, start_line, end_line, props_raw = row
                rel = normalize_rel_path(str(fpath or ""))
                if not rel or rel.startswith("<"):
                    continue
                ext = Path(rel).suffix.lower()
                lang = suffix_map.get(ext, "unknown")
                if wanted_langs and lang not in wanted_langs:
                    continue
                # CBM emits both File (0,0) and Module (1,N) for each file; prefer Module
                if str(label) == "File":
                    continue
                files_seen.add(rel)
                signature = ""
                docstring = ""
                is_exported = False
                if props_raw:
                    try:
                        props = json.loads(props_raw)
                        if isinstance(props, dict):
                            sig = str(props.get("signature") or "")
                            ret = str(props.get("return_type") or "")
                            signature = f"{sig} -> {ret}".strip() if (sig and ret) else sig
                            docstring = str(props.get("docstring") or "")
                            is_exported = bool(props.get("is_exported", False))
                    except json.JSONDecodeError:
                        pass
                clean_qn = _strip_cbm_module_prefix(str(qn or ""), project_name, rel, str(name or ""))
                raw_symbols.append(
                    RawSymbol(
                        backend_native_id=str(native_id),
                        rel_path=rel,
                        raw_kind=str(label or ""),
                        name=str(name or ""),
                        raw_qname=clean_qn,
                        start_line=int(start_line or 0),
                        end_line=int(end_line or 0),
                        language=lang,
                        signature=signature,
                        docstring=docstring,
                        is_exported=is_exported,
                    )
                )

            files_map: dict[str, str] = {}
            for rel in sorted(files_seen):
                full = repo / rel
                if full.is_file():
                    files_map[rel] = hashlib.sha256(full.read_bytes()).hexdigest()

            nodes = assign_canonical_keys(raw_symbols, repo)
            native_to_key: dict[str, str] = {
                node.backend_native_id: node.canonical_key
                for node in nodes
                if node.backend_native_id
            }
            nodes_by_key: dict[str, GraphNode] = {node.canonical_key: node for node in nodes}

            edges: list[GraphEdge] = []
            seen_edges: set[tuple[str, str, str]] = set()
            for src_id, tgt_id, etype, props_raw in con.execute(
                "SELECT source_id, target_id, type, properties FROM edges"
            ).fetchall():
                src_key = native_to_key.get(str(src_id))
                tgt_key = native_to_key.get(str(tgt_id))
                if not src_key or not tgt_key or src_key == tgt_key:
                    continue
                norm_ekind = normalize_edge_kind(str(etype or ""))
                if norm_ekind is None:
                    continue
                dedup = (src_key, tgt_key, norm_ekind)
                if dedup in seen_edges:
                    continue
                seen_edges.add(dedup)
                meta: dict[str, Any] = {}
                confidence = 1.0
                if props_raw:
                    try:
                        parsed = json.loads(props_raw)
                        if isinstance(parsed, dict):
                            meta = parsed
                            if isinstance(parsed.get("confidence"), (int, float)):
                                confidence = float(parsed["confidence"])
                    except json.JSONDecodeError:
                        pass
                line = meta.get("line")  # CBM has no line column: the line of a call is in the properties only
                edges.append(
                    GraphEdge(
                        source_key=src_key,
                        target_key=tgt_key,
                        kind=norm_ekind,
                        confidence=confidence,
                        provenance="extracted",
                        rel_path=nodes_by_key[src_key].rel_path,
                        line=line if type(line) is int and line > 0 else None,
                        metadata=meta,
                    )
                )
        finally:
            con.close()

        return GraphSnapshot(
            backend_name=self.name,
            backend_version=self.version(),
            repo_root=str(repo),
            nodes=nodes_by_key,
            edges=edges,
            files=files_map,
        )
