"""Backend-independent canonical logical key builder and validator.

Key grammar:
    ``{rel_path}::{norm_kind}::{norm_qname}``
or, strictly on intra-repo base-key collision (e.g. overloads, getter/setter
pairs, or sibling nested closures like ``View.as_view.view``):
    ``{rel_path}::{norm_kind}::{norm_qname}::{sig_fp}``

Hard invariants enforced here:
1. ZERO sequential ordinals (``::#ord`` is forbidden).
2. ZERO line numbers or byte offsets in ``canonical_key``.
3. ZERO backend-specific prefixes or scope delimiters (``::`` inside qname,
   ``codebase-memory-mcp`` project/module prefixes, synthetic ``default.``).
4. ``norm_qname`` is computed identically across all backends from lexical
   containment of enclosing declaration containers in the same file, giving
   0% drift between ``codegraph``, ``cbm``, and ``TreeSitterFallbackBackend``.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .schema import EDGE_KINDS, NORM_KINDS, GraphNode, SourceSpan

_FORBIDDEN_ORDINAL_RE = re.compile(r"::#\d+(?:::|$)")
_FORBIDDEN_NUMERIC_ANCHOR_RE = re.compile(r"::\d+$")
_HEX8_RE = re.compile(r"^[0-9a-f]{8}$")

#: Raw node kind -> normalized closed kind set (None = non-symbol auxiliary node).
_RAW_KIND_MAP: dict[str, str | None] = {
    # Modules / files
    "file": "module",
    "module": "module",
    "namespace": "module",
    "package": "module",
    # Classes / structs / enums / traits
    "class": "class",
    "struct": "class",
    "enum": "class",
    "trait": "class",
    "record": "class",
    "union": "class",
    "impl": "class",
    # Functions
    "function": "function",
    "macro": "function",
    "lambda": "function",
    "closure": "function",
    # Methods
    "method": "method",
    "constructor": "method",
    "getter": "method",
    "setter": "method",
    # Interfaces / protocols
    "interface": "interface",
    "protocol": "interface",
    # Type aliases / typedefs
    "type": "type",
    "type_alias": "type",
    "typedef": "type",
    # Variables / constants / properties / fields
    "variable": "variable",
    "constant": "variable",
    "const": "variable",
    "property": "variable",
    "field": "variable",
    "enum_member": "variable",
    # Non-declaration auxiliary nodes (filtered out from symbol nodes)
    "import": None,
    "route": None,
    "section": None,
    "folder": None,
    "project": None,
    "branch": None,
    "decorator": None,
    "envvar": None,
    "table": None,
    "diagram": None,
    "diagramelement": None,
    "image": None,
    "process": None,
    "resource": None,
    "module_region": "module",
    "module_residual": "module",
}

#: Raw edge kind -> normalized closed edge kind set.
_RAW_EDGE_KIND_MAP: dict[str, str | None] = {
    "calls": "calls",
    "call": "calls",
    "http_calls": "calls",
    "imports": "imports",
    "import": "imports",
    "extends": "extends",
    "inherits": "extends",
    "override": "extends",
    "implements": "implements",
    "instantiates": "instantiates",
    "decorates": "decorates",
    "references": "references",
    "usage": "references",
    "call_reference": "references",
    "type_ref": "references",
    "contains": "contains",
    "defines": "contains",
    "defines_method": "contains",
}

_CONTAINER_KINDS = frozenset({"class", "interface", "type", "function", "method"})


@dataclass(frozen=True)
class RawSymbol:
    """Normalized pre-key record produced by any graph adapter."""

    backend_native_id: str
    rel_path: str
    raw_kind: str
    name: str
    raw_qname: str
    start_line: int
    end_line: int
    start_byte: int | None = None
    end_byte: int | None = None
    language: str = "unknown"
    signature: str = ""
    docstring: str = ""
    decorators: tuple[str, ...] = ()
    is_exported: bool = False


def normalize_rel_path(path: str) -> str:
    """Normalize a repository-relative path to clean POSIX form without leading ``./``."""
    clean = (path or "").replace("\\", "/").strip()
    while clean.startswith("./"):
        clean = clean[2:]
    clean = clean.lstrip("/")
    return clean


def normalize_kind(raw_kind: str) -> str | None:
    """Map a backend-specific node kind/label to ``NORM_KINDS`` (or None to skip)."""
    key = (raw_kind or "").strip().lower()
    if key in _RAW_KIND_MAP:
        return _RAW_KIND_MAP[key]
    if key in NORM_KINDS:
        return key
    return None


def normalize_edge_kind(raw_kind: str) -> str | None:
    """Map a backend-specific edge kind/type to ``EDGE_KINDS`` (or None to skip)."""
    key = (raw_kind or "").strip().lower()
    if key in _RAW_EDGE_KIND_MAP:
        return _RAW_EDGE_KIND_MAP[key]
    if key in EDGE_KINDS:
        return key
    return None


def strip_comments_and_whitespace(text: str, language: str = "") -> str:
    """Strip comments and normalize whitespace without retaining line numbers."""
    if not text:
        return ""
    # Strip block comments /* ... */
    out = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    # Strip single-line comments // and # (preserve string contents conservatively for # inside quotes)
    lang = (language or "").lower()
    if lang in {"python", "ruby", "shell", "bash", "yaml", "toml"}:
        out = re.sub(r"(?m)#[^\n]*$", " ", out)
    else:
        out = re.sub(r"(?m)//[^\n]*$", " ", out)
        if not lang:
            out = re.sub(r"(?m)#[^\n]*$", " ", out)
    return re.sub(r"\s+", " ", out).strip()


def _extract_ast_skeleton(source_slice: str, language: str) -> str:
    """Extract normalized parameter signature + top-level statement kind sequence.

    Uses tree-sitter when an installed grammar matches ``language``, falling
    back cleanly to comment/whitespace-stripped token structure.
    """
    if not source_slice:
        return ""
    try:
        from cbe import grammars  # noqa: PLC0415

        spec = next((s for s in grammars.GRAMMARS if s.name == language), None)
        if spec is not None:
            parser = grammars.load_parser(spec)
            raw = source_slice.encode("utf-8", errors="replace")
            tree = parser.parse(raw)
            root = tree.root_node
            # Collect parameter/signature tokens + top-level child statement types
            tokens: list[str] = []

            def walk(node: Any, depth: int) -> None:
                ntype = node.type
                if "comment" in ntype:
                    return
                if ntype in {
                    "parameters",
                    "formal_parameters",
                    "parameter_list",
                    "type_parameters",
                    "type_annotation",
                    "return_type",
                    "type",
                    "identifier",
                    "typed_parameter",
                    "default_parameter",
                    "required_parameter",
                    "optional_parameter",
                } and depth <= 4:
                    txt = raw[node.start_byte:node.end_byte].decode("utf-8", errors="replace")
                    txt = re.sub(r"\s+", " ", txt).strip()
                    if txt:
                        tokens.append(f"{ntype}:{txt}")
                    return
                if depth <= 3:
                    tokens.append(ntype)
                if depth < 4:
                    for child in node.named_children:
                        walk(child, depth + 1)

            walk(root, 0)
            if tokens:
                return "|".join(tokens[:96])
    except Exception:
        pass
    return strip_comments_and_whitespace(source_slice, language)


def compute_sig_fp(
    source_slice: str,
    signature: str = "",
    language: str = "",
    context_prefix: str = "",
) -> str:
    """Compute an 8-char hex fingerprint from normalized signature + structural skeleton.

    Excludes line numbers, comments, whitespace, and expression literals so minor
    body edits (e.g. ``return value`` -> ``return value + 0``) keep the same
    ``canonical_key`` and are reported by ``delta`` as in-place modifications.
    """
    norm_sig = strip_comments_and_whitespace(signature, language)
    skeleton = _extract_ast_skeleton(source_slice, language)
    if not norm_sig and not skeleton:
        skeleton = strip_comments_and_whitespace(source_slice, language)
    parts = [norm_sig, skeleton]
    if context_prefix:
        parts.append(strip_comments_and_whitespace(context_prefix, language))
    payload = "\x1f".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]


def build_canonical_key(
    rel_path: str,
    norm_kind: str,
    norm_qname: str,
    sig_fp: str = "",
) -> str:
    """Format a backend-independent canonical logical key."""
    clean_path = normalize_rel_path(rel_path)
    clean_kind = normalize_kind(norm_kind) or norm_kind.strip().lower()
    clean_qname = norm_qname.replace("::", ".").strip(".")
    if clean_qname.startswith("default."):
        clean_qname = clean_qname[len("default."):]
    base = f"{clean_path}::{clean_kind}::{clean_qname}"
    if sig_fp:
        key = f"{base}::{sig_fp}"
    else:
        key = base
    validate_canonical_key(key)
    return key


def validate_canonical_key(key: str) -> None:
    """Enforce hard key invariants (no ``::#ord``, no numeric line/byte anchor)."""
    if not key or "::" not in key:
        raise ValueError(f"invalid canonical_key (missing '::'): {key!r}")
    if _FORBIDDEN_ORDINAL_RE.search(key):
        raise ValueError(f"canonical_key must not contain ordinal suffix '::#N': {key!r}")
    parts = key.split("::")
    if len(parts) not in (3, 4):
        raise ValueError(f"canonical_key must have 3 or 4 '::' segments: {key!r}")
    if len(parts) == 4:
        tail = parts[3]
        if _FORBIDDEN_NUMERIC_ANCHOR_RE.search(f"::{tail}") and not _HEX8_RE.match(tail):
            raise ValueError(f"canonical_key 4th segment must be 8-hex sig_fp, not position anchor: {key!r}")
        if not _HEX8_RE.match(tail):
            raise ValueError(f"canonical_key 4th segment must be 8-char lowercase hex sig_fp: {key!r}")


def _read_file_lines(repo_root: Path, rel_path: str, cache: dict[str, list[str]]) -> list[str]:
    if rel_path not in cache:
        full = repo_root / rel_path
        if full.is_file():
            cache[rel_path] = full.read_text(encoding="utf-8", errors="replace").splitlines()
        else:
            cache[rel_path] = []
    return cache[rel_path]


def _slice_lines(lines: list[str], start_line: int, end_line: int) -> str:
    if not lines or start_line < 1:
        return ""
    s = max(0, start_line - 1)
    e = min(len(lines), max(start_line, end_line))
    return "\n".join(lines[s:e])


def _preceding_context(lines: list[str], start_line: int, window: int) -> str:
    """Return up to ``window`` non-empty lines strictly before ``start_line``."""
    if not lines or start_line <= 1:
        return ""
    collected: list[str] = []
    idx = min(len(lines), start_line - 1) - 1
    while idx >= 0 and len(collected) < window:
        stripped = lines[idx].strip()
        if stripped:
            collected.append(stripped)
        idx -= 1
    collected.reverse()
    return "\n".join(collected)


def _lexical_qname(raw: RawSymbol, nk: str, containers: list[tuple[int, int, str, str]]) -> str:
    """Step 2: the qualified name from the declaration containers that enclose the symbol's lines,
    or from the backend's qualified name when the symbol has no line span."""
    name = raw.name.strip()
    if not name:
        name = raw.raw_qname.replace("::", ".").rsplit(".", 1)[-1].strip() or f"<{nk}>"
    sl, el = raw.start_line, raw.end_line
    if sl > 0 and el >= sl:
        enclosing = [
            (s2, e2, n2)
            for s2, e2, n2, _ in containers
            if (s2 < sl or (s2 == sl and e2 > el)) and e2 >= el and n2 != name
        ]
        enclosing.sort(key=lambda item: (item[0], -item[1]))
        chain: list[tuple[int, int, str]] = []
        for s2, e2, n2 in enclosing:
            if not chain or (s2 >= chain[-1][0] and e2 <= chain[-1][1]):
                chain.append((s2, e2, n2))
        return ".".join([item[2] for item in chain] + [name])
    cleaned = raw.raw_qname.replace("::", ".").strip(".")
    if cleaned.startswith("default."):
        cleaned = cleaned[len("default."):]
    return cleaned or name


def _separate_identical(staged: list[tuple], group: list[int], indices: list[int], lines: list[str],
                        base: tuple[str, str, str], final_keys: list[str], final_fps: list[str]) -> None:
    """Step 4's last resort: keys for secondary declarations whose source slices are identical."""
    # Byte-identical duplicate declarations in same file: expand with
    # normalized preceding lexical context windows (content-based, line-shift invariant)
    remaining = list(group)
    for window in (3, 8, 20, 50, 120):
        if not remaining:
            break
        sub_groups: dict[str, list[int]] = defaultdict(list)
        for i in remaining:
            raw_i = staged[i][0]
            ctx = _preceding_context(lines, raw_i.start_line, window)
            ctx_fp = compute_sig_fp(staged[i][5], raw_i.signature, raw_i.language, ctx)
            sub_groups[ctx_fp].append(i)
        next_remaining: list[int] = []
        for ctx_fp, sub in sub_groups.items():
            if len(sub) == 1:
                i = sub[0]
                final_fps[i] = ctx_fp
                final_keys[i] = build_canonical_key(*base, ctx_fp)
            else:
                next_remaining.extend(sub)
        remaining = next_remaining

    # Ultimate deterministic fallback for truly identical full-prefix duplicates:
    # hash the normalized following context lines (still pure content, no line/ord)
    if remaining:
        for i in remaining:
            raw_i = staged[i][0]
            after = "\n".join(
                ln.strip() for ln in lines[raw_i.end_line:raw_i.end_line + 25] if ln.strip()
            )
            before = _preceding_context(lines, raw_i.start_line, 200)
            ctx_fp = compute_sig_fp(
                staged[i][5],
                raw_i.signature,
                raw_i.language,
                f"{before}\x1e{after}",
            )
            while any(final_keys[j] == build_canonical_key(*base, ctx_fp) for j in indices if final_keys[j]):
                ctx_fp = hashlib.sha256(f"{ctx_fp}:{raw_i.signature}:{raw_i.raw_qname}".encode()).hexdigest()[:8]
            final_fps[i] = ctx_fp
            final_keys[i] = build_canonical_key(*base, ctx_fp)


def _graph_node(raw: RawSymbol, rel_p: str, nk: str, norm_qname: str, key: str, sig_fp: str) -> GraphNode:
    return GraphNode(
        canonical_key=key,
        rel_path=rel_p,
        norm_kind=nk,
        norm_qname=norm_qname,
        name=raw.name.strip() or norm_qname.rsplit(".", 1)[-1],
        span=SourceSpan(
            rel_path=rel_p,
            start_line=raw.start_line,
            end_line=raw.end_line,
            start_byte=raw.start_byte,
            end_byte=raw.end_byte,
        ),
        language=raw.language,
        signature=raw.signature,
        sig_fp=sig_fp,
        docstring=raw.docstring,
        decorators=raw.decorators,
        is_exported=raw.is_exported,
        backend_native_id=raw.backend_native_id,
    )


def assign_canonical_keys(
    raw_symbols: list[RawSymbol],
    repo_root: Path,
) -> list[GraphNode]:
    """Normalize raw adapter symbols into ``GraphNode``s with 0-drift canonical keys.

    Algorithm:
    1. Normalize ``rel_path`` and ``norm_kind`` (filtering out auxiliary non-symbol nodes).
    2. Reconstruct ``norm_qname`` purely from lexical line-containment of enclosing
       declaration containers (``class``, ``interface``, ``type``, ``function``,
       ``method``) in the same file. This guarantees 100% identical ``norm_qname``
       across ``codegraph``, ``cbm``, and ``TreeSitterFallbackBackend`` and is
       100% invariant to line shifts.
    3. Compute ``sig_fp`` from each symbol's normalized source slice (not backend
       signature quirks).
    4. Append ``::{sig_fp}`` ONLY when multiple symbols share ``(rel_path, norm_kind,
       norm_qname)``. If byte-identical duplicates still collide (e.g. repeated test
       fixture stubs in distinct ``it(...)`` blocks), expand ``sig_fp`` with the
       normalized preceding lexical context (never using ``::#ord`` or line numbers).
    """
    line_cache: dict[str, list[str]] = {}
    by_file: dict[str, list[tuple[RawSymbol, str, str]]] = defaultdict(list)

    for raw in raw_symbols:
        rel = normalize_rel_path(raw.rel_path)
        if not rel or rel.startswith("<"):
            continue
        nk = normalize_kind(raw.raw_kind)
        if nk is None:
            continue
        by_file[rel].append((raw, rel, nk))

    # Deduplicate exact duplicate module nodes emitted by a backend for the same file
    staged: list[tuple[RawSymbol, str, str, str, str, str]] = []
    for rel, entries in sorted(by_file.items()):
        lines = _read_file_lines(repo_root, rel, line_cache)
        # Keep only one module node per file (prefer the one with widest span)
        module_entries = [e for e in entries if e[2] == "module"]
        decl_entries = [e for e in entries if e[2] != "module"]
        if module_entries:
            best_mod = max(module_entries, key=lambda e: (e[0].end_line - e[0].start_line, e[0].start_line == 1))
            mod_raw, mod_rel, mod_nk = best_mod
            mod_name = PurePosixPath(mod_rel).name
            mod_sig_fp = compute_sig_fp("", mod_name, mod_raw.language)
            staged.append((mod_raw, mod_rel, mod_nk, mod_name, mod_sig_fp, ""))

        # Build container list for lexical containment
        containers = [
            (r.start_line, r.end_line, r.name, nk)
            for r, _, nk in decl_entries
            if nk in _CONTAINER_KINDS and r.start_line > 0 and r.end_line >= r.start_line and r.name
        ]

        for raw, rel_p, nk in decl_entries:
            norm_qname = _lexical_qname(raw, nk, containers)
            src_slice = _slice_lines(lines, raw.start_line, raw.end_line)
            sig_fp = compute_sig_fp(src_slice, raw.signature, raw.language)
            staged.append((raw, rel_p, nk, norm_qname, sig_fp, src_slice))

    # Group by base key to detect real intra-repo collisions
    by_base: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for idx, (_raw, rel_p, nk, norm_qname, _sig_fp, _src) in enumerate(staged):
        by_base[(rel_p, nk, norm_qname)].append(idx)

    final_keys: list[str] = [""] * len(staged)
    final_fps: list[str] = [""] * len(staged)

    for (rel_p, nk, norm_qname), indices in by_base.items():
        if len(indices) == 1:
            i = indices[0]
            final_fps[i] = staged[i][4]
            final_keys[i] = build_canonical_key(rel_p, nk, norm_qname)
            continue

        # Collision: preserve the clean unsuffixed base key for the primary
        # definition (final implementation in lexical order, matching Python/TS
        # overload implementation placement and CBM last-write-wins), and
        # disambiguate secondary overloads/siblings via content-based ::{sig_fp}
        # (never ::#ord or line/byte offset).
        ordered_indices = sorted(
            indices,
            key=lambda idx: (staged[idx][0].start_line, staged[idx][0].end_line, staged[idx][4]),
        )
        primary_idx = ordered_indices[-1]
        final_fps[primary_idx] = staged[primary_idx][4]
        final_keys[primary_idx] = build_canonical_key(rel_p, nk, norm_qname)

        secondary_indices = ordered_indices[:-1]
        lines = _read_file_lines(repo_root, rel_p, line_cache)
        fp_groups: dict[str, list[int]] = defaultdict(list)
        for i in secondary_indices:
            fp_groups[staged[i][4]].append(i)

        for fp, group in fp_groups.items():
            if len(group) == 1:
                i = group[0]
                final_fps[i] = fp
                final_keys[i] = build_canonical_key(rel_p, nk, norm_qname, fp)
                continue

            _separate_identical(staged, group, indices, lines, (rel_p, nk, norm_qname), final_keys, final_fps)

    return [_graph_node(raw, rel_p, nk, norm_qname, final_keys[idx], final_fps[idx])
            for idx, (raw, rel_p, nk, norm_qname, _sig_fp, _src) in enumerate(staged)]
