"""Lightweight pure-Python Tree-sitter fallback graph backend.

Uses CBE's installed Tree-sitter grammars (``cbe.declarations``) to produce a
``GraphSnapshot`` with the exact same ``canonical_key`` grammar and schema as
``CodeGraphBackend`` and ``CbmBackend``. Intended for offline unit tests and
environments without external binaries; production runs default to ``codegraph``.
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
from pathlib import Path, PurePosixPath

from cbe import declarations, grammars
from cbe.graph_backends.identity import repository_files

from .canonical_key import RawSymbol, assign_canonical_keys
from .schema import GraphEdge, GraphNode, GraphSnapshot


def _extract_imports_and_calls(rel: str, text: str, language: str) -> tuple[set[str], set[str]]:
    """Lightweight syntactic extraction of import targets and called names."""
    imports: set[str] = set()
    calls: set[str] = set()
    if language == "python":
        try:
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imports.add(alias.name)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports.add(node.module)
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name):
                        calls.add(node.func.id)
                    elif isinstance(node.func, ast.Attribute):
                        calls.add(node.func.attr)
        except SyntaxError:
            pass
    else:
        imports.update(re.findall(r"\bfrom\s*[\"']([^\"']+)[\"']", text))
        imports.update(re.findall(r"\brequire\s*\(\s*[\"']([^\"']+)[\"']", text))
        imports.update(re.findall(r"#include\s*[\"<]([^\">]+)[\">]", text))
        calls.update(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", text))
    return imports, calls


def _lightweight_edges(nodes: list[GraphNode], file_texts: dict[str, tuple[str, str]]) -> list[GraphEdge]:
    """Import edges between modules and call edges to unambiguous declarations, read from the text."""
    # Resolve lightweight import and call edges between canonical_keys
    module_by_stem: dict[str, list[str]] = {}
    module_by_rel: dict[str, str] = {}
    decls_by_name: dict[str, list[str]] = {}
    for node in nodes:
        if node.norm_kind == "module":
            module_by_rel[node.rel_path] = node.canonical_key
            p = PurePosixPath(node.rel_path)
            for alias in {
                p.stem,
                ".".join(p.with_suffix("").parts),
                ".".join(p.with_suffix("").parts[1:]) if len(p.parts) > 1 else p.stem,
            }:
                if alias:
                    module_by_stem.setdefault(alias, []).append(node.canonical_key)
        else:
            decls_by_name.setdefault(node.name, []).append(node.canonical_key)

    edges: list[GraphEdge] = []
    seen: set[tuple[str, str, str]] = set()
    for rel, (text, lang) in file_texts.items():
        src_mod = module_by_rel.get(rel)
        if not src_mod:
            continue
        imports, _ = _extract_imports_and_calls(rel, text, lang)
        for imp in sorted(imports):
            clean = imp.lstrip("./").replace("/", ".")
            clean = re.sub(r"\.(?:js|ts|tsx|py|c|h)$", "", clean)
            targets = module_by_stem.get(clean) or module_by_stem.get(clean.rsplit(".", 1)[-1]) or []
            for tgt_mod in targets:
                if tgt_mod != src_mod and (src_mod, tgt_mod, "imports") not in seen:
                    seen.add((src_mod, tgt_mod, "imports"))
                    edges.append(
                        GraphEdge(
                            source_key=src_mod,
                            target_key=tgt_mod,
                            kind="imports",
                            confidence=0.8,
                            provenance="extracted",
                            rel_path=rel,
                        )
                    )

        # Per-declaration call edges (only to unambiguous targets)
        lines = text.splitlines()
        for node in nodes:
            if node.rel_path != rel or node.norm_kind not in {"function", "method"}:
                continue
            body = "\n".join(lines[max(0, node.span.start_line - 1):max(node.span.start_line, node.span.end_line)])
            _, called = _extract_imports_and_calls(rel, body, lang)
            for cname in sorted(called):
                if cname == node.name:
                    continue
                cands = decls_by_name.get(cname) or []
                if len(cands) == 1:
                    tgt = cands[0]
                    if tgt != node.canonical_key and (node.canonical_key, tgt, "calls") not in seen:
                        seen.add((node.canonical_key, tgt, "calls"))
                        edges.append(
                            GraphEdge(
                                source_key=node.canonical_key,
                                target_key=tgt,
                                kind="calls",
                                confidence=0.7,
                                provenance="inferred",
                                rel_path=rel,
                            )
                        )
    return edges


class TreeSitterFallbackBackend:
    """Zero-external-binary fallback backend using CBE's Tree-sitter grammars."""

    name = "ast"

    def is_available(self) -> bool:
        return True

    def version(self) -> str:
        return "tree-sitter-fallback/1"

    def index_repo(
        self,
        repo_root: Path,
        *,
        incremental: bool = True,
        languages: list[str] | None = None,
        timeout: int = 300,
    ) -> GraphSnapshot:
        repo = Path(repo_root).expanduser().resolve()
        suffix_map = grammars.suffix_languages()
        wanted = {lang.lower() for lang in languages} if languages else None

        files_map: dict[str, str] = {}
        raw_symbols: list[RawSymbol] = []
        file_texts: dict[str, tuple[str, str]] = {}

        for rel in sorted(repository_files(repo)):
            ext = os.path.splitext(rel)[1].lower()
            lang = suffix_map.get(ext)
            if lang is None:
                continue
            if wanted is not None and lang not in wanted:
                continue
            full = repo / rel
            try:
                raw_bytes = full.read_bytes()
                text = raw_bytes.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            files_map[rel] = hashlib.sha256(raw_bytes).hexdigest()
            file_texts[rel] = (text, lang)
            lines = text.splitlines()
            nlines = max(len(lines), 1)
            raw_symbols.append(
                RawSymbol(
                    backend_native_id=f"mod:{rel}",
                    rel_path=rel,
                    raw_kind="module",
                    name=PurePosixPath(rel).name,
                    raw_qname=PurePosixPath(rel).name,
                    start_line=1,
                    end_line=nlines,
                    start_byte=0,
                    end_byte=len(raw_bytes),
                    language=lang,
                )
            )
            spec = grammars.grammar_for_path(rel)
            if spec is None:
                continue
            try:
                offsets = grammars.OffsetMap.from_bytes(raw_bytes)
                lstarts = grammars.line_starts(offsets.text)
                parser = grammars.load_parser(spec)
                tree = parser.parse(raw_bytes)
                decls = declarations.extract_declarations(spec, offsets, tree.root_node, rel)
            except Exception:
                decls = []
            for idx, decl in enumerate(decls):
                start_char = offsets.char_of_byte(decl.start_byte)
                end_char = offsets.char_of_byte(max(decl.start_byte, decl.end_byte - 1)) if decl.end_byte > decl.start_byte else start_char
                start_line = _line_of_char(lstarts, start_char)
                end_line = _line_of_char(lstarts, end_char)
                raw_symbols.append(
                    RawSymbol(
                        backend_native_id=f"decl:{rel}:{idx}",
                        rel_path=rel,
                        raw_kind=decl.kind,
                        name=decl.name,
                        raw_qname=decl.qualified_name,
                        start_line=start_line,
                        end_line=end_line,
                        start_byte=decl.start_byte,
                        end_byte=decl.end_byte,
                        language=lang,
                        signature=decl.signature,
                    )
                )

        nodes = assign_canonical_keys(raw_symbols, repo)
        nodes_by_key: dict[str, GraphNode] = {n.canonical_key: n for n in nodes}

        edges = _lightweight_edges(nodes, file_texts)

        return GraphSnapshot(
            backend_name=self.name,
            backend_version=self.version(),
            repo_root=str(repo),
            nodes=nodes_by_key,
            edges=edges,
            files=files_map,
        )


def _line_of_char(starts: tuple[int, ...], char_index: int) -> int:
    lo, hi = 0, len(starts) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if starts[mid] <= char_index:
            lo = mid
        else:
            hi = mid - 1
    return lo + 1
