"""Module 2: Triple-hash symbol delta detection and Git move/rename reconciliation.

Replaces whole-file coarse dirtying and full-tree clustering wipes with
symbol-level incremental change detection based on three position-independent
content hashes per ``GraphNode``:

* ``sig_hash``       — normalized signature / declaration header hash
* ``norm_body_hash`` — comment-stripped, whitespace-normalized own-body hash
                       (excluding child declaration spans for containers)
* ``out_calls_hash`` — sorted outgoing semantic edge ``canonical_key`` hash

Properties guaranteed by design:
1. Prepending blank lines, comments, or unrelated imports at the top of a file
   produces 0 dirty symbols.
2. Modifying one function/method body marks ONLY that symbol dirty (0 dirty on
   sibling functions and untouched enclosing classes).
3. Moving or renaming a file/symbol (with or without Git) is reconciled as
   ``MovedSymbol(old_key, new_key)`` rather than destructive delete + add.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cbe.graph_backends.canonical_key import (
    normalize_rel_path,
    strip_comments_and_whitespace,
)
from cbe.graph_backends.schema import GraphNode, GraphSnapshot

#: Canonical modification reason constants (single source of truth for delta/layers/host_run).
REASON_SIGNATURE = "signature"
REASON_BODY = "body"
REASON_OUT_CALLS = "out_calls"
CONTRACT_CHANGE_REASONS = frozenset({REASON_SIGNATURE, REASON_OUT_CALLS})

#: Semantic outgoing edge kinds tracked in ``out_calls_hash``.
SEMANTIC_OUT_EDGE_KINDS = frozenset({
    "calls",
    "imports",
    "extends",
    "implements",
    "instantiates",
    "decorates",
})

_CONTAINER_KINDS = frozenset({"module", "class", "interface", "type"})

_PURE_IMPORT_LINE_RE = re.compile(
    r"^\s*(?:"
    r"import\s+\S|"
    r"from\s+\S+\s+import\s+|"
    r"import\s+type\s+|"
    r"import\s*\{|"
    r"export\s+\*?\s*from\s+|"
    r"#include\s*[\"<]"
    r")"
)


@dataclass(frozen=True)
class SymbolFingerprint:
    """Position-independent triple content fingerprint of one ``GraphNode``."""

    canonical_key: str
    norm_kind: str
    rel_path: str
    norm_qname: str
    sig_hash: str
    norm_body_hash: str
    out_calls_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "canonical_key": self.canonical_key,
            "norm_kind": self.norm_kind,
            "rel_path": self.rel_path,
            "norm_qname": self.norm_qname,
            "sig_hash": self.sig_hash,
            "norm_body_hash": self.norm_body_hash,
            "out_calls_hash": self.out_calls_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SymbolFingerprint:
        return cls(
            canonical_key=str(data["canonical_key"]),
            norm_kind=str(data["norm_kind"]),
            rel_path=str(data["rel_path"]),
            norm_qname=str(data["norm_qname"]),
            sig_hash=str(data["sig_hash"]),
            norm_body_hash=str(data["norm_body_hash"]),
            out_calls_hash=str(data["out_calls_hash"]),
        )


@dataclass(frozen=True)
class DirtySymbol:
    """An existing symbol whose signature, own body, or outgoing edges changed."""

    canonical_key: str
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"canonical_key": self.canonical_key, "reasons": list(self.reasons)}


@dataclass(frozen=True)
class MovedSymbol:
    """A symbol reconciled across a file move/rename or scope relocation."""

    old_key: str
    new_key: str
    old_path: str
    new_path: str
    match_kind: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_key": self.old_key,
            "new_key": self.new_key,
            "old_path": self.old_path,
            "new_path": self.new_path,
            "match_kind": self.match_kind,
        }


@dataclass
class DeltaReport:
    """Structured incremental change report consumed by ``host_run`` and ``stale``."""

    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    modified: list[DirtySymbol] = field(default_factory=list)
    moved: list[MovedSymbol] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    dirty_keys: list[str] = field(default_factory=list)
    dirty_files: list[str] = field(default_factory=list)
    reconciled_from_git: bool = False

    @property
    def is_clean(self) -> bool:
        return not (self.added or self.removed or self.modified or self.moved)

    def to_dict(self) -> dict[str, Any]:
        return {
            "added": list(self.added),
            "removed": list(self.removed),
            "modified": [m.to_dict() for m in self.modified],
            "moved": [m.to_dict() for m in self.moved],
            "unchanged": list(self.unchanged),
            "dirty_keys": list(self.dirty_keys),
            "dirty_files": list(self.dirty_files),
            "reconciled_from_git": self.reconciled_from_git,
            "summary": {
                "added": len(self.added),
                "removed": len(self.removed),
                "modified": len(self.modified),
                "moved": len(self.moved),
                "unchanged": len(self.unchanged),
                "dirty_total": len(self.dirty_keys),
            },
        }


def _sha16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _extract_header_and_body(lines: list[str], node: GraphNode, child_spans: list[tuple[int, int]]) -> tuple[str, str]:
    """Return ``(header_text, own_body_text)`` for ``node`` without child spans."""
    sl = max(1, node.span.start_line)
    el = max(sl, node.span.end_line)
    if not lines or sl > len(lines):
        return node.signature, ""
    end_idx = min(len(lines), el)

    if node.norm_kind == "module":
        # Exclude child declaration spans and pure import lines so adding an
        # unused/external import or shifting line numbers never dirties the module.
        own_lines: list[str] = []
        for lineno in range(sl, end_idx + 1):
            if any(cs <= lineno <= ce for cs, ce in child_spans):
                continue
            line = lines[lineno - 1]
            if _PURE_IMPORT_LINE_RE.match(line):
                continue
            own_lines.append(line)
        return f"module:{node.name}", "\n".join(own_lines)

    # For container nodes (class/interface/type), exclude strict child spans
    # so editing a method body does NOT dirty the enclosing class!
    if node.norm_kind in _CONTAINER_KINDS and child_spans:
        own_lines = []
        for lineno in range(sl, end_idx + 1):
            if any(cs <= lineno <= ce for cs, ce in child_spans):
                continue
            own_lines.append(lines[lineno - 1])
        slice_text = "\n".join(own_lines)
    else:
        slice_text = "\n".join(lines[sl - 1:end_idx])

    # Split header vs body cleanly across Python (colon) and brace languages ({)
    header = ""
    body = slice_text
    if node.signature:
        header = " ".join(node.decorators) + " " + node.signature if node.decorators else node.signature
    else:
        # Derive header from opening lines up to first ':' or '{'
        m = re.search(r"[:{]", slice_text)
        if m:
            header = slice_text[:m.end()]
            body = slice_text[m.end():]
        else:
            header = slice_text.splitlines()[0] if slice_text else ""

    # If we had an explicit signature, still derive body after the header delimiter
    if node.signature:
        m = re.search(r"(?:\)\s*(?:->[^:\n]+)?\s*:|\{)", slice_text)
        if m:
            body = slice_text[m.end():]

    return header, body


def fingerprint_snapshot(
    snapshot: GraphSnapshot,
    *,
    repo_root: Path | None = None,
    source_overrides: dict[str, str] | None = None,
) -> dict[str, SymbolFingerprint]:
    """Compute position-independent triple hashes for every node in ``snapshot``."""
    root = Path(repo_root or snapshot.repo_root).expanduser().resolve() if (repo_root or snapshot.repo_root) else None
    overrides = source_overrides or {}

    # Group nodes by file for container child-span calculation
    by_file: dict[str, list[GraphNode]] = defaultdict(list)
    for node in snapshot.nodes.values():
        by_file[node.rel_path].append(node)

    # Pre-index outgoing semantic edges per canonical_key
    out_edges: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for edge in snapshot.edges:
        if edge.kind in SEMANTIC_OUT_EDGE_KINDS:
            out_edges[edge.source_key].append((edge.kind, edge.target_key))

    fingerprints: dict[str, SymbolFingerprint] = {}
    for rel_path, file_nodes in by_file.items():
        if rel_path in overrides:
            lines = overrides[rel_path].splitlines()
        elif root is not None and (root / rel_path).is_file():
            lines = (root / rel_path).read_text(encoding="utf-8", errors="replace").splitlines()
        else:
            lines = []

        # Collect declaration spans in this file
        decl_spans = [
            (n.canonical_key, n.span.start_line, n.span.end_line)
            for n in file_nodes
            if n.norm_kind != "module" and n.span.start_line > 0 and n.span.end_line >= n.span.start_line
        ]

        for node in file_nodes:
            child_spans: list[tuple[int, int]] = []
            if node.norm_kind == "module":
                child_spans = [(s, e) for _k, s, e in decl_spans]
            elif node.norm_kind in _CONTAINER_KINDS:
                ns, ne = node.span.start_line, node.span.end_line
                child_spans = [
                    (s, e)
                    for k, s, e in decl_spans
                    if k != node.canonical_key and s >= ns and e <= ne and (s > ns or e < ne)
                ]

            header_raw, body_raw = _extract_header_and_body(lines, node, child_spans)
            norm_sig = strip_comments_and_whitespace(header_raw, node.language)
            norm_body = strip_comments_and_whitespace(body_raw, node.language)

            # For module nodes, also ignore module-level comments/docstrings only? No, keep real module code!
            # Outgoing edges sorted deterministically
            outs = sorted(set(out_edges.get(node.canonical_key, ())))
            out_payload = "\n".join(f"{k}:{t}" for k, t in outs)

            fingerprints[node.canonical_key] = SymbolFingerprint(
                canonical_key=node.canonical_key,
                norm_kind=node.norm_kind,
                rel_path=node.rel_path,
                norm_qname=node.norm_qname,
                sig_hash=_sha16(norm_sig),
                norm_body_hash=_sha16(norm_body),
                out_calls_hash=_sha16(out_payload),
            )
    return fingerprints


def detect_git_renames(repo_root: Path | None, *, base_ref: str = "HEAD") -> dict[str, str]:
    """Detect renamed/moved files in ``repo_root`` via ``git`` (returns ``{old_path: new_path}``)."""
    if repo_root is None:
        return {}
    root = Path(repo_root).expanduser().resolve()
    if not (root / ".git").exists():
        return {}

    renames: dict[str, str] = {}
    commands = [
        ["git", "diff", "--name-status", "--find-renames", base_ref],
        ["git", "diff", "--cached", "--name-status", "--find-renames"],
        ["git", "status", "--porcelain", "-M"],
    ]
    for cmd in commands:
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            if not line.strip():
                continue
            if cmd[1] == "status":
                # Porcelain format: "R  old -> new" or "RM old -> new"
                status = line[:2]
                if "R" in status and " -> " in line[3:]:
                    old_p, new_p = line[3:].split(" -> ", 1)
                    renames[normalize_rel_path(old_p.strip('"'))] = normalize_rel_path(new_p.strip('"'))
            else:
                parts = line.split("\t")
                if len(parts) >= 3 and parts[0].startswith("R"):
                    renames[normalize_rel_path(parts[1])] = normalize_rel_path(parts[2])
    return renames


def compute_delta(
    old_snapshot: GraphSnapshot | None,
    new_snapshot: GraphSnapshot,
    *,
    old_repo_root: Path | None = None,
    new_repo_root: Path | None = None,
    old_fingerprints: dict[str, SymbolFingerprint] | None = None,
    new_fingerprints: dict[str, SymbolFingerprint] | None = None,
    old_source_overrides: dict[str, str] | None = None,
    new_source_overrides: dict[str, str] | None = None,
    git_renames: dict[str, str] | None = None,
) -> DeltaReport:
    """Compute symbol-level triple-hash delta with Git & content move reconciliation."""
    new_fps = (
        new_fingerprints
        if new_fingerprints is not None
        else fingerprint_snapshot(
            new_snapshot,
            repo_root=new_repo_root,
            source_overrides=new_source_overrides,
        )
    )
    if old_snapshot is None and old_fingerprints is None:
        all_added = sorted(new_fps)
        dirty_files = sorted({new_fps[k].rel_path for k in all_added})
        return DeltaReport(
            added=all_added,
            dirty_keys=all_added,
            dirty_files=dirty_files,
            reconciled_from_git=False,
        )

    old_fps = (
        old_fingerprints
        if old_fingerprints is not None
        else fingerprint_snapshot(
            old_snapshot,  # type: ignore[arg-type]
            repo_root=old_repo_root,
            source_overrides=old_source_overrides,
        )
    )

    if git_renames is None:
        git_root = new_repo_root or (Path(new_snapshot.repo_root) if new_snapshot.repo_root else None)
        rename_map = detect_git_renames(git_root)
    else:
        rename_map = {normalize_rel_path(k): normalize_rel_path(v) for k, v in git_renames.items()}

    old_keys = set(old_fps)
    new_keys = set(new_fps)
    common_keys = old_keys & new_keys
    removed_pool = set(old_keys - new_keys)
    added_pool = set(new_keys - old_keys)

    unchanged: list[str] = []
    modified: list[DirtySymbol] = []
    moved: list[MovedSymbol] = []
    used_git = False

    # 1. Compare common keys via triple hash
    for key in sorted(common_keys):
        ofp = old_fps[key]
        nfp = new_fps[key]
        reasons: list[str] = []
        if ofp.sig_hash != nfp.sig_hash:
            reasons.append(REASON_SIGNATURE)
        if ofp.norm_body_hash != nfp.norm_body_hash:
            reasons.append(REASON_BODY)
        if ofp.out_calls_hash != nfp.out_calls_hash:
            reasons.append(REASON_OUT_CALLS)
        if reasons:
            modified.append(DirtySymbol(canonical_key=key, reasons=tuple(reasons)))
        else:
            unchanged.append(key)

    # 2. Reconcile moved / renamed symbols (non-module first, then modules)
    def _pair_key(fp: SymbolFingerprint) -> tuple[str, str, str]:
        return (fp.norm_kind, fp.sig_hash, fp.norm_body_hash)

    # Pass 2a: Git rename + exact (norm_kind, sig_hash, norm_body_hash)
    if rename_map and removed_pool and added_pool:
        added_by_path_sig: dict[tuple[str, str, str, str], list[str]] = defaultdict(list)
        for nk in sorted(added_pool):
            nfp = new_fps[nk]
            added_by_path_sig[(nfp.rel_path, *_pair_key(nfp))].append(nk)
        for ok in sorted(list(removed_pool)):
            ofp = old_fps[ok]
            target_path = rename_map.get(ofp.rel_path)
            if not target_path:
                continue
            bucket = added_by_path_sig.get((target_path, *_pair_key(ofp)), [])
            candidates = [nk for nk in bucket if nk in added_pool]
            if candidates:
                # Prefer matching norm_qname
                chosen = next((nk for nk in candidates if new_fps[nk].norm_qname == ofp.norm_qname), candidates[0])
                moved.append(
                    MovedSymbol(
                        old_key=ok,
                        new_key=chosen,
                        old_path=ofp.rel_path,
                        new_path=new_fps[chosen].rel_path,
                        match_kind="git_rename+content",
                    )
                )
                removed_pool.remove(ok)
                added_pool.remove(chosen)
                used_git = True

    # Pass 2b: Pure content fingerprint match (works without Git too!)
    if removed_pool and added_pool:
        added_by_sig: dict[tuple[str, str, str], list[str]] = defaultdict(list)
        for nk in sorted(added_pool):
            nfp = new_fps[nk]
            if nfp.norm_kind == "module":
                continue
            added_by_sig[_pair_key(nfp)].append(nk)
        for ok in sorted(list(removed_pool)):
            ofp = old_fps[ok]
            if ofp.norm_kind == "module":
                continue
            cands = [nk for nk in added_by_sig.get(_pair_key(ofp), []) if nk in added_pool]
            if not cands:
                continue
            # Prefer same norm_qname, then same leaf name
            chosen = next((nk for nk in cands if new_fps[nk].norm_qname == ofp.norm_qname), None)
            if chosen is None:
                old_leaf = ofp.norm_qname.rsplit(".", 1)[-1]
                leaf_cands = [nk for nk in cands if new_fps[nk].norm_qname.rsplit(".", 1)[-1] == old_leaf]
                if len(leaf_cands) == 1:
                    chosen = leaf_cands[0]
                elif len(cands) == 1:
                    chosen = cands[0]
            if chosen is not None:
                moved.append(
                    MovedSymbol(
                        old_key=ok,
                        new_key=chosen,
                        old_path=ofp.rel_path,
                        new_path=new_fps[chosen].rel_path,
                        match_kind="content_fingerprint",
                    )
                )
                removed_pool.remove(ok)
                added_pool.remove(chosen)

    # Pass 2c: Git rename + same (norm_kind, norm_qname) even if body/sig/out_calls changed
    if rename_map and removed_pool and added_pool:
        added_by_path_qn: dict[tuple[str, str, str], list[str]] = defaultdict(list)
        for nk in sorted(added_pool):
            nfp = new_fps[nk]
            added_by_path_qn[(nfp.rel_path, nfp.norm_kind, nfp.norm_qname)].append(nk)
        for ok in sorted(list(removed_pool)):
            ofp = old_fps[ok]
            target_path = rename_map.get(ofp.rel_path)
            if not target_path:
                continue
            if ofp.norm_kind == "module":
                mod_cands = [nk for nk in added_pool if new_fps[nk].rel_path == target_path and new_fps[nk].norm_kind == "module"]
                if len(mod_cands) == 1:
                    chosen = mod_cands[0]
                    moved.append(
                        MovedSymbol(
                            old_key=ok,
                            new_key=chosen,
                            old_path=ofp.rel_path,
                            new_path=target_path,
                            match_kind="git_rename",
                        )
                    )
                    removed_pool.remove(ok)
                    added_pool.remove(chosen)
                    used_git = True
                continue
            cands = [nk for nk in added_by_path_qn.get((target_path, ofp.norm_kind, ofp.norm_qname), []) if nk in added_pool]
            if len(cands) == 1:
                chosen = cands[0]
                nfp = new_fps[chosen]
                moved.append(
                    MovedSymbol(
                        old_key=ok,
                        new_key=chosen,
                        old_path=ofp.rel_path,
                        new_path=target_path,
                        match_kind="git_rename",
                    )
                )
                removed_pool.remove(ok)
                added_pool.remove(chosen)
                used_git = True
                reasons = []
                if ofp.sig_hash != nfp.sig_hash:
                    reasons.append(REASON_SIGNATURE)
                if ofp.norm_body_hash != nfp.norm_body_hash:
                    reasons.append(REASON_BODY)
                if ofp.out_calls_hash != nfp.out_calls_hash:
                    reasons.append(REASON_OUT_CALLS)
                if reasons:
                    modified.append(DirtySymbol(canonical_key=chosen, reasons=tuple(reasons)))

    # Pass 2d: Infer module move when declarations moved 1-to-1 between a removed file and an added file
    moved_file_pairs: dict[str, set[str]] = defaultdict(set)
    for mv in moved:
        if mv.old_path != mv.new_path:
            moved_file_pairs[mv.old_path].add(mv.new_path)
    for old_p, new_ps in moved_file_pairs.items():
        if len(new_ps) != 1:
            continue
        new_p = next(iter(new_ps))
        old_mods = [ok for ok in removed_pool if old_fps[ok].rel_path == old_p and old_fps[ok].norm_kind == "module"]
        new_mods = [nk for nk in added_pool if new_fps[nk].rel_path == new_p and new_fps[nk].norm_kind == "module"]
        if len(old_mods) == 1 and len(new_mods) == 1:
            moved.append(
                MovedSymbol(
                    old_key=old_mods[0],
                    new_key=new_mods[0],
                    old_path=old_p,
                    new_path=new_p,
                    match_kind="content_fingerprint",
                )
            )
            removed_pool.remove(old_mods[0])
            added_pool.remove(new_mods[0])

    # Remap moved targets for common symbols whose ONLY change was out_calls:
    # if a caller's own signature and body are unchanged and every differing
    # outgoing edge target belongs to a reconciled MovedSymbol, do not falsely
    # dirty the untouched caller!
    moved_old_to_new = {mv.old_key: mv.new_key for mv in moved}
    if moved_old_to_new and old_snapshot is not None:
        moved_old_keys = set(moved_old_to_new)
        moved_new_keys = set(moved_old_to_new.values())
        old_out: dict[str, set[tuple[str, str]]] = defaultdict(set)
        new_out: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for edge in old_snapshot.edges:
            if edge.kind in SEMANTIC_OUT_EDGE_KINDS:
                old_out[edge.source_key].add((edge.kind, edge.target_key))
        for edge in new_snapshot.edges:
            if edge.kind in SEMANTIC_OUT_EDGE_KINDS:
                new_out[edge.source_key].add((edge.kind, edge.target_key))

        kept_modified: list[DirtySymbol] = []
        for item in modified:
            if item.reasons != (REASON_OUT_CALLS,):
                kept_modified.append(item)
                continue
            o_edges = {(k, moved_old_to_new.get(t, t)) for k, t in old_out.get(item.canonical_key, set())}
            n_edges = new_out.get(item.canonical_key, set())
            diff_edges = o_edges ^ n_edges
            # If every differing edge endpoint is a moved symbol (either remapped or
            # awaiting import path update after git mv), the caller's own code didn't change.
            if all(t in moved_old_keys or t in moved_new_keys for _, t in diff_edges):
                unchanged.append(item.canonical_key)
            else:
                kept_modified.append(item)
        modified = kept_modified

    added_sorted = sorted(added_pool)
    removed_sorted = sorted(removed_pool)
    modified.sort(key=lambda d: d.canonical_key)
    moved.sort(key=lambda m: (m.old_key, m.new_key))
    unchanged.sort()

    dirty_keys = sorted(set(added_sorted) | {m.canonical_key for m in modified})
    dirty_files = sorted({new_fps[k].rel_path for k in dirty_keys if k in new_fps})

    return DeltaReport(
        added=added_sorted,
        removed=removed_sorted,
        modified=modified,
        moved=moved,
        unchanged=unchanged,
        dirty_keys=dirty_keys,
        dirty_files=dirty_files,
        reconciled_from_git=used_git,
    )


def compute_source_delta(
    old_sources: dict[str, str],
    new_sources: dict[str, str],
    *,
    repo_root: Path | None = None,
    git_renames: dict[str, str] | None = None,
) -> DeltaReport:
    """Compute symbol-level triple-hash delta directly from two ``{rel_path: text}`` maps.

    Used by ``cbe stale`` and ``host_run`` to pinpoint changed symbols without
    requiring an external graph binary or modifying disk.
    """
    import tempfile
    from cbe.graph_backends.treesitter_fallback import TreeSitterFallbackBackend

    backend = TreeSitterFallbackBackend()

    def _index_texts(sources: dict[str, str]) -> GraphSnapshot:
        with tempfile.TemporaryDirectory(prefix="cbe-delta-") as td:
            root = Path(td)
            for rel, text in sources.items():
                clean = normalize_rel_path(rel)
                if not clean:
                    continue
                target = root / clean
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            return backend.index_repo(root)

    old_snap = _index_texts(old_sources)
    new_snap = _index_texts(new_sources)
    if git_renames is None and repo_root is not None:
        git_renames = detect_git_renames(repo_root)
    return compute_delta(
        old_snap,
        new_snap,
        old_source_overrides=old_sources,
        new_source_overrides=new_sources,
        git_renames=git_renames or {},
    )
