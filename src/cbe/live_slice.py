"""Single-hop live workspace AST source slicing (Module 6).

Reads source from the live workspace, never from the frozen ``context.json``:
- Always reads directly from the live workspace repository on disk.
- When the file is byte-for-byte the one the map was made from, prints the recorded
  line ranges exactly (a ``::sN`` segment is its own lines, not its whole class).
- When the file changed, re-parses it with Tree-sitter so slices follow the code after
  lines are inserted/deleted above the symbol; a segment moves with its declaration.
- Slices class attributes and top-level constants (such as ``Flask.default_config``)
  to the exact member assignment lines rather than dumping an entire 1,500-line class.
- Raises ``SourceUnavailableError`` (never falling back silently to frozen old source)
  whenever the repository or target file is missing or inaccessible.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cbe import declarations, grammars
from cbe.symbols import SemanticError

#: A chunk ID that ends in ``::sN`` names one segment of a declaration cut into pieces.
SEGMENT_SUFFIX = re.compile(r"::s\d+$")


class SourceUnavailableError(SemanticError):
    """Raised when live workspace source cannot be reached (no silent fallback to context.json)."""

    def __init__(
        self,
        message: str,
        *,
        repo_root: str | None = None,
        rel_path: str | None = None,
        snapshot_commit: str | None = None,
        planned_at: str | None = None,
        reason: str = "source_unavailable",
    ) -> None:
        self.repo_root = repo_root
        self.rel_path = rel_path
        self.snapshot_commit = snapshot_commit
        self.planned_at = planned_at
        self.reason = reason
        meta_parts: list[str] = []
        if snapshot_commit:
            meta_parts.append(f"snapshot_commit={snapshot_commit}")
        if planned_at:
            meta_parts.append(f"planned_at={planned_at}")
        meta_str = ", ".join(meta_parts) if meta_parts else "snapshot_metadata=unknown"
        full_msg = (
            f"{message} [{meta_str}]. "
            "No fallback to frozen context.json was performed; "
            "pass a valid --repo path or use --docs-only."
        )
        super().__init__(full_msg)

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": "SourceUnavailableError",
            "reason": self.reason,
            "repo_root": self.repo_root,
            "rel_path": self.rel_path,
            "snapshot_commit": self.snapshot_commit,
            "planned_at": self.planned_at,
            "message": str(self),
        }


@dataclass(frozen=True)
class LiveSlice:
    """One live workspace source slice located directly from the current file AST."""

    rel_path: str
    start_line: int
    end_line: int
    text: str
    numbered_text: str
    language: str
    resolved_symbol: str
    match_kind: str  # recorded_range | segment | class_attribute | constant | declaration | file_range
    line_count: int
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rel_path": self.rel_path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "line_count": self.line_count,
            "language": self.language,
            "resolved_symbol": self.resolved_symbol,
            "match_kind": self.match_kind,
            "sha256": self.sha256,
            "text": self.text,
            "numbered_text": self.numbered_text,
        }


def _node_text(raw: bytes, node: Any) -> str:
    return raw[node.start_byte:node.end_byte].decode("utf-8", errors="replace").strip()


def _format_slice(
    rel_path: str,
    lines: list[str],
    start_line: int,
    end_line: int,
    *,
    context_lines: int,
    language: str,
    resolved_symbol: str,
    match_kind: str,
) -> LiveSlice:
    nlines = len(lines)
    if nlines == 0:
        return LiveSlice(
            rel_path=rel_path,
            start_line=1,
            end_line=1,
            text="",
            numbered_text=f"# {rel_path}: empty file",
            language=language,
            resolved_symbol=resolved_symbol,
            match_kind=match_kind,
            line_count=0,
            sha256=hashlib.sha256(b"").hexdigest(),
        )
    lo = max(1, start_line - max(0, context_lines))
    hi = min(nlines, end_line + max(0, context_lines))
    if lo > hi:
        raise SemanticError(f"lines L{start_line}-L{end_line} are outside {rel_path} ({nlines} lines): "
                            "the file changed after the map was made; cbe stale lists what changed")
    selected = lines[lo - 1:hi]
    text = "\n".join(selected)
    numbered_lines = [f"# {rel_path}:L{lo}-L{hi}"] + [
        f"{num}: {lines[num - 1]}" for num in range(lo, hi + 1)
    ]
    return LiveSlice(
        rel_path=rel_path,
        start_line=lo,
        end_line=hi,
        text=text,
        numbered_text="\n".join(numbered_lines),
        language=language,
        resolved_symbol=resolved_symbol,
        match_kind=match_kind,
        line_count=hi - lo + 1,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


def _find_class_attribute_span(
    raw: bytes,
    root: Any,
    language: str,
    owner_class: str | None,
    member_name: str,
) -> tuple[int, int, str] | None:
    """Locate a class attribute / field assignment inside ``owner_class`` without dumping the whole class."""
    lang = language.lower()

    def search_python(node: Any, cur_class: str | None) -> tuple[int, int, str] | None:
        if node.type == "decorated_definition":
            for child in node.named_children:
                res = search_python(child, cur_class)
                if res is not None:
                    return res
            return None
        if node.type == "class_definition":
            name_node = node.child_by_field_name("name")
            cname = _node_text(raw, name_node) if name_node is not None else ""
            full_cls = f"{cur_class}.{cname}" if cur_class and cname else (cname or cur_class)
            body = node.child_by_field_name("body")
            if body is not None:
                cls_matches = (
                    owner_class is None
                    or cname == owner_class
                    or full_cls == owner_class
                )
                for stmt in body.named_children:
                    if cls_matches and stmt.type == "expression_statement":
                        for inner in stmt.named_children:
                            if inner.type == "assignment":
                                left = inner.child_by_field_name("left")
                                if left is not None and left.type == "identifier" and _node_text(raw, left) == member_name:
                                    return stmt.start_point[0] + 1, stmt.end_point[0] + 1, f"{full_cls}.{member_name}"
                    if stmt.type in ("class_definition", "decorated_definition"):
                        nested = search_python(stmt, full_cls)
                        if nested is not None:
                            return nested
            return None
        for child in node.named_children:
            res = search_python(child, cur_class)
            if res is not None:
                return res
        return None

    def search_js_ts_java_cpp(node: Any, cur_class: str | None) -> tuple[int, int, str] | None:
        if node.type in ("class_declaration", "class", "interface_declaration", "class_specifier", "struct_specifier"):
            name_node = node.child_by_field_name("name")
            cname = _node_text(raw, name_node) if name_node is not None else ""
            full_cls = f"{cur_class}.{cname}" if cur_class and cname else (cname or cur_class)
            body = node.child_by_field_name("body")
            if body is not None:
                cls_matches = (
                    owner_class is None
                    or cname == owner_class
                    or full_cls == owner_class
                )
                for stmt in body.named_children:
                    if cls_matches:
                        if stmt.type in ("public_field_definition", "field_definition", "property_definition"):
                            n_node = stmt.child_by_field_name("name") or stmt.child_by_field_name("property")
                            if n_node is not None and _node_text(raw, n_node) == member_name:
                                return stmt.start_point[0] + 1, stmt.end_point[0] + 1, f"{full_cls}.{member_name}"
                        elif stmt.type in ("field_declaration", "constant_declaration"):
                            for child in stmt.named_children:
                                if child.type in ("variable_declarator", "init_declarator"):
                                    n_node = child.child_by_field_name("name") or child.child_by_field_name("declarator")
                                    if n_node is not None and _node_text(raw, n_node).lstrip("*& ") == member_name:
                                        return stmt.start_point[0] + 1, stmt.end_point[0] + 1, f"{full_cls}.{member_name}"
                    nested = search_js_ts_java_cpp(stmt, full_cls)
                    if nested is not None:
                        return nested
            return None
        for child in node.named_children:
            res = search_js_ts_java_cpp(child, cur_class)
            if res is not None:
                return res
        return None

    if lang == "python":
        return search_python(root, None)
    return search_js_ts_java_cpp(root, None)


def _find_constant_span(raw: bytes, root: Any, language: str, name: str) -> tuple[int, int, str] | None:
    """Locate a module/top-level constant or variable declaration matching ``name``."""
    lang = language.lower()

    def visit(node: Any, depth: int = 0) -> tuple[int, int, str] | None:
        if depth > 3:
            return None
        ntype = node.type
        if lang == "python" and ntype == "expression_statement":
            for child in node.named_children:
                if child.type == "assignment":
                    left = child.child_by_field_name("left")
                    if left is not None and left.type == "identifier" and _node_text(raw, left) == name:
                        return node.start_point[0] + 1, node.end_point[0] + 1, name
            return None
        if ntype == "export_statement":
            for child in node.named_children:
                res = visit(child, depth + 1)
                if res is not None:
                    return node.start_point[0] + 1, node.end_point[0] + 1, name
            return None
        if ntype in ("lexical_declaration", "variable_declaration"):
            for child in node.named_children:
                if child.type == "variable_declarator":
                    n_node = child.child_by_field_name("name")
                    if n_node is not None and _node_text(raw, n_node) == name:
                        return node.start_point[0] + 1, node.end_point[0] + 1, name
            return None
        if ntype in ("const_declaration", "var_declaration"):
            for child in node.named_children:
                if child.type in ("const_spec", "var_spec"):
                    n_node = child.child_by_field_name("name")
                    if n_node is not None and _node_text(raw, n_node) == name:
                        return child.start_point[0] + 1, child.end_point[0] + 1, name
            return None
        if ntype == "preproc_def":
            n_node = node.child_by_field_name("name")
            if n_node is not None and _node_text(raw, n_node) == name:
                return node.start_point[0] + 1, node.end_point[0] + 1, name
            return None
        if ntype == "declaration":
            for child in node.named_children:
                if child.type == "init_declarator":
                    decl = child.child_by_field_name("declarator")
                    if decl is not None and _node_text(raw, decl).lstrip("*& ") == name:
                        return node.start_point[0] + 1, node.end_point[0] + 1, name
        for child in node.named_children:
            res = visit(child, depth + 1)
            if res is not None:
                return res
        return None

    return visit(root, 0)


def _parse_target_parts(
    canonical_key: str | None,
    symbol_name: str | None,
    member_name: str | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Return ``(kind, qname, owner_class, member)`` inferred from target hints."""
    kind = None
    qname = None
    if canonical_key and "::" in canonical_key:
        parts = canonical_key.split("::")
        if len(parts) >= 3:
            kind = parts[1]
            qname = parts[2]
    # Prefer a dotted qualified name (e.g. Flask.default_config) over a bare short name
    if symbol_name and "." in symbol_name:
        effective_name = symbol_name
    elif qname and "." in qname:
        effective_name = qname
    else:
        effective_name = symbol_name or qname
    owner_class: str | None = None
    member: str | None = member_name
    if member is None and effective_name and "." in effective_name:
        owner_class, member = effective_name.rsplit(".", 1)
    elif member is not None and effective_name:
        if effective_name.endswith(f".{member}"):
            owner_class = effective_name[: -(len(member) + 1)]
        else:
            owner_class = effective_name.split(".")[-1] if "." in effective_name else effective_name
    return kind, effective_name, owner_class, member


def _match_declaration(
    raw_bytes: bytes,
    tree: Any,
    spec: Any,
    clean_rel: str,
    canonical_key: str | None,
    effective_name: str | None,
    fallback_lines: list[tuple[int, int]] | None,
) -> tuple[int, int, str] | None:
    """``(first line, last line, symbol ID)`` of the live declaration ``canonical_key`` names.

    Exact ID first, then the qualified name, then the short name; several candidates are
    decided by the one nearest the first recorded line."""
    try:
        offsets = grammars.OffsetMap.from_bytes(raw_bytes)
        decls = declarations.extract_declarations(spec, offsets, tree.root_node, clean_rel)
    except Exception:
        return None
    if not decls:
        return None

    def _decl_lines(d: Any) -> tuple[int, int]:
        if getattr(d, "node", None) is not None:
            return d.node.start_point[0] + 1, d.node.end_point[0] + 1
        s_char = offsets.char_of_byte(d.start_byte)
        e_char = offsets.char_of_byte(max(d.start_byte, d.end_byte - 1))
        lstarts = grammars.line_starts(offsets.text)
        import bisect
        sl = max(1, bisect.bisect_right(lstarts, s_char))
        el = max(sl, bisect.bisect_right(lstarts, e_char))
        return sl, el

    def _pick(candidates: list[Any]) -> Any:
        if len(candidates) == 1:
            return candidates[0]
        if candidates and fallback_lines:
            target_line = fallback_lines[0][0]
            return min(candidates, key=lambda d: abs(_decl_lines(d)[0] - target_line))
        return candidates[0] if candidates else None

    matched = None
    if canonical_key:
        matched = next((d for d in decls if d.symbol_id == canonical_key), None)
    if matched is None and effective_name:
        # Match dotted qualified name (e.g. Flask.make_response) first
        matched = _pick([d for d in decls if d.qualified_name == effective_name])
    if matched is None and effective_name:
        short = effective_name.rsplit(".", 1)[-1]
        matched = _pick([d for d in decls if d.name == short])
    if matched is None:
        return None
    sl, el = _decl_lines(matched)
    return sl, el, matched.symbol_id


def slice_live_source(
    repo_root: Path,
    rel_path: str,
    *,
    canonical_key: str | None = None,
    symbol_name: str | None = None,
    member_name: str | None = None,
    fallback_lines: list[tuple[int, int]] | None = None,
    context_lines: int = 0,
    snapshot_commit: str | None = None,
    planned_at: str | None = None,
    recorded_sha256: str | None = None,
    segment_origin: int | None = None,
) -> LiveSlice:
    """Read and AST-slice a symbol, class attribute, constant, or line range from live workspace source.

    ``fallback_lines`` are the lines the map recorded for the target. When the live file's
    SHA-256 equals ``recorded_sha256`` they are printed exactly. A ``::sN`` segment is never
    widened to its whole declaration: when the file changed, its recorded lines move by as
    much as the declaration's first line moved from ``segment_origin`` (the recorded first
    line of the declaration it was cut from).

    NEVER falls back to frozen ``context.json``. Raises ``SourceUnavailableError`` when the
    repository directory or target file is missing or unreadable.
    """
    repo = Path(repo_root).expanduser()
    if not repo.is_dir():
        raise SourceUnavailableError(
            f"live repository directory not found or inaccessible: {repo}",
            repo_root=str(repo),
            rel_path=rel_path,
            snapshot_commit=snapshot_commit,
            planned_at=planned_at,
            reason="repo_not_found",
        )
    clean_rel = rel_path.replace("\\", "/").lstrip("./")
    full_path = repo / clean_rel
    if not full_path.is_file():
        raise SourceUnavailableError(
            f"live source file not found in workspace: {full_path}",
            repo_root=str(repo),
            rel_path=clean_rel,
            snapshot_commit=snapshot_commit,
            planned_at=planned_at,
            reason="file_not_found",
        )
    try:
        raw_bytes = full_path.read_bytes()
        text = raw_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SourceUnavailableError(
            f"live source file unreadable ({exc}): {full_path}",
            repo_root=str(repo),
            rel_path=clean_rel,
            snapshot_commit=snapshot_commit,
            planned_at=planned_at,
            reason="file_unreadable",
        ) from exc

    lines = text.splitlines()
    spec = grammars.grammar_for_path(clean_rel)
    language = spec.name if spec is not None else "unknown"
    kind, effective_name, owner_class, member = _parse_target_parts(canonical_key, symbol_name, member_name)

    if spec is not None:
        try:
            parser = grammars.load_parser(spec)
            tree = parser.parse(raw_bytes)
        except Exception:
            tree = None
    else:
        tree = None

    # 0. The recorded lines: exact while the file is unchanged; a segment stays a segment.
    unchanged = recorded_sha256 is not None and hashlib.sha256(raw_bytes).hexdigest() == recorded_sha256
    segment = bool(canonical_key and SEGMENT_SUFFIX.search(canonical_key))
    if fallback_lines and (unchanged or segment):
        shift = 0
        if not unchanged and tree is not None and spec is not None and segment_origin is not None:
            base_key = SEGMENT_SUFFIX.sub("", canonical_key or "")
            found = _match_declaration(raw_bytes, tree, spec, clean_rel, base_key, effective_name,
                                       [(segment_origin, segment_origin)])
            if found is None:
                raise SourceUnavailableError(
                    f"declaration of segment {canonical_key!r} not found in live source file {full_path}",
                    repo_root=str(repo),
                    rel_path=clean_rel,
                    snapshot_commit=snapshot_commit,
                    planned_at=planned_at,
                    reason="symbol_not_found_in_live_source",
                )
            shift = found[0] - segment_origin
        return _format_slice(
            clean_rel, lines,
            min(a for a, _ in fallback_lines) + shift,
            max(b for _, b in fallback_lines) + shift,
            context_lines=context_lines,
            language=language,
            resolved_symbol=canonical_key or symbol_name or clean_rel,
            match_kind="recorded_range" if unchanged else "segment",
        )

    # 1. Exact class attribute / member slice (e.g. Flask.default_config) — NEVER dumps the whole class!
    if tree is not None and member:
        attr_span = _find_class_attribute_span(raw_bytes, tree.root_node, language, owner_class, member)
        if attr_span is not None:
            sl, el, resolved = attr_span
            return _format_slice(
                clean_rel, lines, sl, el,
                context_lines=context_lines,
                language=language,
                resolved_symbol=resolved,
                match_kind="class_attribute",
            )

    # 2. Exact declaration match via Tree-sitter declarations (position-independent!)
    if tree is not None and spec is not None and kind not in ("module_residual", "module_region", "file"):
        found = _match_declaration(raw_bytes, tree, spec, clean_rel, canonical_key, effective_name, fallback_lines)
        if found is not None:
            sl, el, resolved = found
            return _format_slice(
                clean_rel, lines, sl, el,
                context_lines=context_lines,
                language=language,
                resolved_symbol=resolved,
                match_kind="declaration",
            )

    # 3. Top-level constant / variable declaration match (e.g. DEFAULT_TIMEOUT, CONFIG)
    if tree is not None and effective_name and kind not in ("module_residual", "module_region", "file"):
        const_name = effective_name.rsplit(".", 1)[-1]
        const_span = _find_constant_span(raw_bytes, tree.root_node, language, const_name)
        if const_span is not None:
            sl, el, resolved = const_span
            return _format_slice(
                clean_rel, lines, sl, el,
                context_lines=context_lines,
                language=language,
                resolved_symbol=resolved,
                match_kind="constant",
            )

    # 4. Fallback line ranges (for module_residual, file queries, or non-AST spans)
    if fallback_lines:
        start_line = min(a for a, _ in fallback_lines)
        end_line = max(b for _, b in fallback_lines)
        return _format_slice(
            clean_rel, lines, start_line, end_line,
            context_lines=context_lines,
            language=language,
            resolved_symbol=canonical_key or symbol_name or clean_rel,
            match_kind="file_range",
        )

    if canonical_key or symbol_name or member_name:
        target_label = member_name or symbol_name or canonical_key or clean_rel
        raise SourceUnavailableError(
            f"symbol {target_label!r} not found in live source file {full_path}",
            repo_root=str(repo),
            rel_path=clean_rel,
            snapshot_commit=snapshot_commit,
            planned_at=planned_at,
            reason="symbol_not_found_in_live_source",
        )

    return _format_slice(
        clean_rel, lines, 1, max(1, len(lines)),
        context_lines=context_lines,
        language=language,
        resolved_symbol=clean_rel,
        match_kind="file_range",
    )
