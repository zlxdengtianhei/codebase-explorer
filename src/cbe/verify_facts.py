"""Multi-language live-source fact extraction and drift verification (Module 4).

Closes VERDICT.md Risk 1 and the `.py`-only limitation of ``grounding.py`` /
``concrete_facts.py``: uses CBE's installed ``tree-sitter`` grammars (Python,
JavaScript, TypeScript, TSX, Go, Java, C, C++) to extract constants, class
attributes, dictionary/object default entries (such as ``Flask.default_config``),
and function parameter defaults directly from live source, then checks whether
values or identifiers cited in an explanation have drifted.

Extensible via ``FactExtractorRegistry`` (R-22) so future languages plug in
without modifying core verification logic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from cbe import grammars, grounding


_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])(-?\d+(?:\.\d+)?)(?![A-Za-z0-9_])")
_QUOTED_RE = re.compile(r"""(?:"([^"\n]{1,120})"|'([^'\n]{1,120})')""")
_BOOL_RE = re.compile(r"\b(True|False|true|false|None|null|nil)\b")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;。！？])\s+|\n+")


@dataclass(frozen=True)
class SourceFact:
    """One verifiable concrete fact extracted from live source AST."""

    kind: str  # constant | class_attr | dict_entry | param_default
    name: str
    value_text: str
    literals: tuple[str, ...]
    line: int
    end_line: int
    owner: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "value_text": self.value_text,
            "literals": list(self.literals),
            "line": self.line,
            "end_line": self.end_line,
            **({"owner": self.owner} if self.owner else {}),
        }


@dataclass(frozen=True)
class DriftedFact:
    """One mismatch between an explanation's stated value and live source."""

    name: str
    claimed_value: str
    live_value: str
    line: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "claimed_value": self.claimed_value,
            "live_value": self.live_value,
            "line": self.line,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class FactVerificationResult:
    """Result of verifying an explanation against live source text."""

    ok: bool
    language: str
    drifted_facts: list[DriftedFact] = field(default_factory=list)
    missing_identifiers: list[str] = field(default_factory=list)
    verified_facts: list[dict[str, Any]] = field(default_factory=list)
    stale_recommended: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "language": self.language,
            "stale_recommended": self.stale_recommended,
            "drifted_facts": [item.to_dict() for item in self.drifted_facts],
            "missing_identifiers": list(self.missing_identifiers),
            "verified_facts": list(self.verified_facts),
        }


LanguageFactExtractor = Callable[[bytes, Any], list[SourceFact]]


class FactExtractorRegistry:
    """Registry mapping language names to Tree-sitter fact extractors (R-22)."""

    def __init__(self) -> None:
        self._extractors: dict[str, LanguageFactExtractor] = {}

    def register(self, languages: str | tuple[str, ...], extractor: LanguageFactExtractor) -> None:
        names = (languages,) if isinstance(languages, str) else languages
        for lang in names:
            self._extractors[lang.lower()] = extractor

    def get(self, language: str) -> LanguageFactExtractor | None:
        return self._extractors.get(language.lower())

    def supported_languages(self) -> list[str]:
        return sorted(self._extractors)


# ------------------------------------------------------------------ Helpers

def _node_text(raw: bytes, node: Any) -> str:
    return raw[node.start_byte:node.end_byte].decode("utf-8", errors="replace").strip()


def _unquote(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`"):
        return s[1:-1]
    return s


def _extract_literals(value_text: str) -> tuple[str, ...]:
    """Extract normalized numeric, boolean, and short string literals from a value expression."""
    out: list[str] = []
    # Remove underscore digit separators like 1_000 -> 1000
    cleaned = re.sub(r"(?<=\d)_(?=\d)", "", value_text)
    for m in _NUMBER_RE.finditer(cleaned):
        val = m.group(1)
        if val not in out:
            out.append(val)
    for m in _BOOL_RE.finditer(value_text):
        val = m.group(1).lower()
        if val == "none":
            val = "null"
        if val not in out:
            out.append(val)
    for m in _QUOTED_RE.finditer(value_text):
        val = m.group(1) if m.group(1) is not None else m.group(2)
        if val and len(val) <= 60 and val not in out:
            out.append(val)
    return tuple(out)


def _line_span(node: Any) -> tuple[int, int]:
    return node.start_point[0] + 1, node.end_point[0] + 1


def _strip_comments_and_strings_for_assign_check(text: str) -> str:
    return text.strip()


# ------------------------------------------------------------------ Python Extractor

def _walk_python_dict_entries(raw: bytes, node: Any, owner: str, out: list[SourceFact]) -> None:
    """Recursively find dict literal pairs inside an expression (including ImmutableDict({...}))."""
    if node.type == "dictionary":
        for child in node.named_children:
            if child.type == "pair":
                key_node = child.child_by_field_name("key")
                val_node = child.child_by_field_name("value")
                if key_node is not None and val_node is not None:
                    key_raw = _node_text(raw, key_node)
                    key_name = _unquote(key_raw)
                    val_text = _node_text(raw, val_node)
                    start_line, end_line = _line_span(child)
                    lits = _extract_literals(val_text)
                    if key_name:
                        out.append(SourceFact(
                            kind="dict_entry",
                            name=key_name,
                            value_text=val_text[:200],
                            literals=lits,
                            line=start_line,
                            end_line=end_line,
                            owner=owner,
                        ))
                    _walk_python_dict_entries(raw, val_node, f"{owner}.{key_name}" if owner else key_name, out)
        return
    if node.type == "call":
        args = node.child_by_field_name("arguments")
        if args is not None:
            for arg in args.named_children:
                if arg.type == "keyword_argument":
                    k_node = arg.child_by_field_name("name")
                    v_node = arg.child_by_field_name("value")
                    if k_node is not None and v_node is not None:
                        k_name = _node_text(raw, k_node)
                        v_text = _node_text(raw, v_node)
                        sl, el = _line_span(arg)
                        out.append(SourceFact(
                            kind="dict_entry",
                            name=k_name,
                            value_text=v_text[:200],
                            literals=_extract_literals(v_text),
                            line=sl,
                            end_line=el,
                            owner=owner,
                        ))
                        _walk_python_dict_entries(raw, v_node, f"{owner}.{k_name}" if owner else k_name, out)
                else:
                    _walk_python_dict_entries(raw, arg, owner, out)


def _extract_python_facts(raw: bytes, root: Any) -> list[SourceFact]:
    facts: list[SourceFact] = []

    def visit(node: Any, scope: list[str]) -> None:
        ntype = node.type
        if ntype == "decorated_definition":
            for child in node.named_children:
                if child.type in ("class_definition", "function_definition"):
                    visit(child, scope)
            return

        if ntype == "class_definition":
            name_node = node.child_by_field_name("name")
            cls_name = _node_text(raw, name_node) if name_node is not None else ""
            body = node.child_by_field_name("body")
            if body is not None:
                for stmt in body.named_children:
                    visit(stmt, [*scope, cls_name] if cls_name else scope)
            return

        if ntype == "function_definition":
            name_node = node.child_by_field_name("name")
            fn_name = _node_text(raw, name_node) if name_node is not None else ""
            owner = ".".join([*scope, fn_name]) if fn_name else ".".join(scope)
            params = node.child_by_field_name("parameters")
            if params is not None:
                for param in params.named_children:
                    if param.type in ("default_parameter", "typed_default_parameter"):
                        p_name_node = param.child_by_field_name("name")
                        p_val_node = param.child_by_field_name("value")
                        if p_name_node is not None and p_val_node is not None:
                            p_name = _node_text(raw, p_name_node)
                            p_val = _node_text(raw, p_val_node)
                            sl, el = _line_span(param)
                            facts.append(SourceFact(
                                kind="param_default",
                                name=p_name,
                                value_text=p_val[:200],
                                literals=_extract_literals(p_val),
                                line=sl,
                                end_line=el,
                                owner=owner,
                            ))
            return

        if ntype == "expression_statement":
            for child in node.named_children:
                if child.type == "assignment":
                    left = child.child_by_field_name("left")
                    right = child.child_by_field_name("right")
                    if left is not None and right is not None and left.type == "identifier":
                        var_name = _node_text(raw, left)
                        val_text = _node_text(raw, right)
                        sl, el = _line_span(child)
                        owner = ".".join(scope)
                        full_name = f"{owner}.{var_name}" if owner else var_name
                        kind = "class_attr" if scope else "constant"
                        facts.append(SourceFact(
                            kind=kind,
                            name=full_name,
                            value_text=val_text[:240],
                            literals=_extract_literals(val_text),
                            line=sl,
                            end_line=el,
                            owner=owner,
                        ))
                        _walk_python_dict_entries(raw, right, full_name, facts)
            return

        for child in node.named_children:
            visit(child, scope)

    for child in root.named_children:
        visit(child, [])
    return facts


# ------------------------------------------------------------------ JS / TS Extractor

def _walk_js_object_entries(raw: bytes, node: Any, owner: str, out: list[SourceFact]) -> None:
    if node.type == "object":
        for prop in node.named_children:
            if prop.type == "pair":
                key_node = prop.child_by_field_name("key")
                val_node = prop.child_by_field_name("value")
                if key_node is not None and val_node is not None:
                    key_name = _unquote(_node_text(raw, key_node))
                    val_text = _node_text(raw, val_node)
                    sl, el = _line_span(prop)
                    if key_name:
                        out.append(SourceFact(
                            kind="dict_entry",
                            name=key_name,
                            value_text=val_text[:200],
                            literals=_extract_literals(val_text),
                            line=sl,
                            end_line=el,
                            owner=owner,
                        ))
                    _walk_js_object_entries(raw, val_node, f"{owner}.{key_name}" if owner else key_name, out)
        return
    if node.type in ("call_expression", "new_expression"):
        args = node.child_by_field_name("arguments")
        if args is not None:
            for arg in args.named_children:
                _walk_js_object_entries(raw, arg, owner, out)
    elif node.type in ("as_expression", "satisfies_expression", "parenthesized_expression"):
        for child in node.named_children:
            _walk_js_object_entries(raw, child, owner, out)


def _extract_js_ts_facts(raw: bytes, root: Any) -> list[SourceFact]:
    facts: list[SourceFact] = []

    def handle_params(params: Any, owner: str) -> None:
        if params is None:
            return
        for param in params.named_children:
            if param.type in ("assignment_pattern", "required_parameter", "optional_parameter"):
                left = param.child_by_field_name("left") or param.child_by_field_name("pattern")
                right = param.child_by_field_name("right") or param.child_by_field_name("value")
                if left is not None and right is not None:
                    pname = _node_text(raw, left)
                    pval = _node_text(raw, right)
                    sl, el = _line_span(param)
                    facts.append(SourceFact(
                        kind="param_default",
                        name=pname,
                        value_text=pval[:200],
                        literals=_extract_literals(pval),
                        line=sl,
                        end_line=el,
                        owner=owner,
                    ))

    def visit(node: Any, scope: list[str]) -> None:
        ntype = node.type
        if ntype == "export_statement":
            for child in node.named_children:
                visit(child, scope)
            return

        if ntype in ("class_declaration", "class"):
            name_node = node.child_by_field_name("name")
            cls_name = _node_text(raw, name_node) if name_node is not None else ""
            body = node.child_by_field_name("body")
            if body is not None:
                for member in body.named_children:
                    visit(member, [*scope, cls_name] if cls_name else scope)
            return

        if ntype in ("public_field_definition", "field_definition", "property_definition"):
            name_node = node.child_by_field_name("name") or node.child_by_field_name("property")
            val_node = node.child_by_field_name("value")
            if name_node is not None and val_node is not None:
                fname = _node_text(raw, name_node)
                vtext = _node_text(raw, val_node)
                sl, el = _line_span(node)
                owner = ".".join(scope)
                full = f"{owner}.{fname}" if owner else fname
                facts.append(SourceFact(
                    kind="class_attr",
                    name=full,
                    value_text=vtext[:240],
                    literals=_extract_literals(vtext),
                    line=sl,
                    end_line=el,
                    owner=owner,
                ))
                _walk_js_object_entries(raw, val_node, full, facts)
            return

        if ntype in ("lexical_declaration", "variable_declaration"):
            for decl in node.named_children:
                if decl.type == "variable_declarator":
                    name_node = decl.child_by_field_name("name")
                    val_node = decl.child_by_field_name("value")
                    if name_node is not None and val_node is not None and name_node.type == "identifier":
                        vname = _node_text(raw, name_node)
                        vtext = _node_text(raw, val_node)
                        sl, el = _line_span(decl)
                        owner = ".".join(scope)
                        full = f"{owner}.{vname}" if owner else vname
                        if val_node.type in ("arrow_function", "function_expression", "function"):
                            handle_params(val_node.child_by_field_name("parameters"), full)
                        else:
                            facts.append(SourceFact(
                                kind="constant",
                                name=full,
                                value_text=vtext[:240],
                                literals=_extract_literals(vtext),
                                line=sl,
                                end_line=el,
                                owner=owner,
                            ))
                            _walk_js_object_entries(raw, val_node, full, facts)
            return

        if ntype in ("function_declaration", "method_definition"):
            name_node = node.child_by_field_name("name")
            fn_name = _node_text(raw, name_node) if name_node is not None else ""
            owner = ".".join([*scope, fn_name]) if fn_name else ".".join(scope)
            handle_params(node.child_by_field_name("parameters"), owner)
            return

        for child in node.named_children:
            visit(child, scope)

    for child in root.named_children:
        visit(child, [])
    return facts


# ------------------------------------------------------------------ Go / Java / C / C++ Extractors

def _extract_go_facts(raw: bytes, root: Any) -> list[SourceFact]:
    facts: list[SourceFact] = []

    def visit(node: Any) -> None:
        if node.type in ("const_spec", "var_spec"):
            name_node = node.child_by_field_name("name")
            val_node = node.child_by_field_name("value")
            if name_node is not None and val_node is not None:
                vname = _node_text(raw, name_node)
                vtext = _node_text(raw, val_node)
                sl, el = _line_span(node)
                facts.append(SourceFact(
                    kind="constant",
                    name=vname,
                    value_text=vtext[:200],
                    literals=_extract_literals(vtext),
                    line=sl,
                    end_line=el,
                ))
        for child in node.named_children:
            visit(child)

    visit(root)
    return facts


def _extract_java_facts(raw: bytes, root: Any) -> list[SourceFact]:
    facts: list[SourceFact] = []

    def visit(node: Any, scope: list[str]) -> None:
        if node.type in ("class_declaration", "interface_declaration", "enum_declaration"):
            name_node = node.child_by_field_name("name")
            cname = _node_text(raw, name_node) if name_node is not None else ""
            body = node.child_by_field_name("body")
            if body is not None:
                for child in body.named_children:
                    visit(child, [*scope, cname] if cname else scope)
            return
        if node.type in ("field_declaration", "constant_declaration"):
            for child in node.named_children:
                if child.type == "variable_declarator":
                    n_node = child.child_by_field_name("name")
                    v_node = child.child_by_field_name("value")
                    if n_node is not None and v_node is not None:
                        fname = _node_text(raw, n_node)
                        vtext = _node_text(raw, v_node)
                        sl, el = _line_span(child)
                        owner = ".".join(scope)
                        full = f"{owner}.{fname}" if owner else fname
                        facts.append(SourceFact(
                            kind="class_attr" if scope else "constant",
                            name=full,
                            value_text=vtext[:200],
                            literals=_extract_literals(vtext),
                            line=sl,
                            end_line=el,
                            owner=owner,
                        ))
            return
        for child in node.named_children:
            visit(child, scope)

    visit(root, [])
    return facts


def _extract_c_cpp_facts(raw: bytes, root: Any) -> list[SourceFact]:
    facts: list[SourceFact] = []

    def visit(node: Any, scope: list[str]) -> None:
        if node.type == "preproc_def":
            name_node = node.child_by_field_name("name")
            val_node = node.child_by_field_name("value")
            if name_node is not None and val_node is not None:
                vname = _node_text(raw, name_node)
                vtext = _node_text(raw, val_node)
                sl, el = _line_span(node)
                facts.append(SourceFact(
                    kind="constant",
                    name=vname,
                    value_text=vtext[:200],
                    literals=_extract_literals(vtext),
                    line=sl,
                    end_line=el,
                ))
            return
        if node.type in ("class_specifier", "struct_specifier"):
            name_node = node.child_by_field_name("name")
            cname = _node_text(raw, name_node) if name_node is not None else ""
            body = node.child_by_field_name("body")
            if body is not None:
                for child in body.named_children:
                    visit(child, [*scope, cname] if cname else scope)
            return
        if node.type == "init_declarator":
            decl = node.child_by_field_name("declarator")
            val = node.child_by_field_name("value")
            if decl is not None and val is not None:
                vname = _node_text(raw, decl).lstrip("*& ")
                vtext = _node_text(raw, val)
                sl, el = _line_span(node)
                owner = ".".join(scope)
                full = f"{owner}.{vname}" if owner else vname
                facts.append(SourceFact(
                    kind="class_attr" if scope else "constant",
                    name=full,
                    value_text=vtext[:200],
                    literals=_extract_literals(vtext),
                    line=sl,
                    end_line=el,
                    owner=owner,
                ))
            return
        for child in node.named_children:
            visit(child, scope)

    visit(root, [])
    return facts


DEFAULT_FACT_REGISTRY = FactExtractorRegistry()
DEFAULT_FACT_REGISTRY.register("python", _extract_python_facts)
DEFAULT_FACT_REGISTRY.register(("javascript", "typescript", "tsx"), _extract_js_ts_facts)
DEFAULT_FACT_REGISTRY.register("go", _extract_go_facts)
DEFAULT_FACT_REGISTRY.register("java", _extract_java_facts)
DEFAULT_FACT_REGISTRY.register(("c", "cpp"), _extract_c_cpp_facts)


def extract_source_facts(
    source_text: str,
    language: str,
    *,
    registry: FactExtractorRegistry | None = None,
) -> list[SourceFact]:
    """Parse ``source_text`` with Tree-sitter and extract verifiable facts."""
    lang = (language or "").lower()
    extractor = (registry or DEFAULT_FACT_REGISTRY).get(lang)
    if extractor is None or not source_text:
        return []
    spec = next((g for g in grammars.GRAMMARS if g.name == lang), None)
    if spec is None:
        return []
    try:
        parser = grammars.load_parser(spec)
    except Exception:
        return []
    raw = source_text.encode("utf-8")
    tree = parser.parse(raw)
    return extractor(raw, tree.root_node)


# ------------------------------------------------------------------ Verification Engine

def _fact_aliases(fact: SourceFact) -> list[str]:
    """Candidate names by which an explanation may refer to ``fact``."""
    names = [fact.name]
    if "." in fact.name:
        tail = fact.name.rsplit(".", 1)[-1]
        if len(tail) >= 3 and tail not in names:
            names.append(tail)
    return names


_CLAUSE_SPLIT_RE = re.compile(r"(?:\s*[,;，；]\s*|\s+\band\b\s+|\s+\bwhile\b\s+|\s*与\s*|\s*和\s*)")


def _find_fact_mentions(explain: str, fact: SourceFact) -> list[str]:
    """Return local clauses in ``explain`` that mention this fact's name."""
    aliases = _fact_aliases(fact)
    clauses: list[str] = []
    for sentence in _SENTENCE_SPLIT_RE.split(explain):
        for piece in _CLAUSE_SPLIT_RE.split(sentence):
            part = piece.strip()
            if not part:
                continue
            for alias in aliases:
                if re.search(rf"(?<![A-Za-z0-9_]){re.escape(alias)}(?![A-Za-z0-9_])", part):
                    for match in re.finditer(rf"(?<![A-Za-z0-9_]){re.escape(alias)}(?![A-Za-z0-9_])", part):
                        lo = max(0, match.start() - 24)
                        hi = min(len(part), match.end() + 70)
                        clauses.append(part[lo:hi])
                    break
    return clauses


def _claimed_numeric_literals(clause: str, alias: str) -> list[str]:
    """Numeric literals directly associated with ``alias`` in ``clause``."""
    # Ignore line references like L12-L34 or version strings like v1.6.7
    scrubbed = re.sub(r"\bL\d+(?:-L?\d+)?\b", " ", clause)
    scrubbed = re.sub(r"\bv\d+(?:\.\d+)+\b", " ", scrubbed)
    cleaned = re.sub(r"(?<=\d)_(?=\d)", "", scrubbed)
    return list(dict.fromkeys(m.group(1) for m in _NUMBER_RE.finditer(cleaned)))


def _is_numeric_fact(fact: SourceFact) -> bool:
    return any(_NUMBER_RE.fullmatch(lit) for lit in fact.literals)


def verify_explanation_facts(
    explain: str,
    source_text: str,
    language: str,
    *,
    repo_names: frozenset[str] = frozenset(),
    registry: FactExtractorRegistry | None = None,
) -> FactVerificationResult:
    """Verify an explanation's identifiers and constant/default values against live source.

    Returns ``FactVerificationResult`` with ``stale_recommended=True`` whenever a
    numeric/constant value in ``explain`` disagrees with the live source or when
    all mentioned code identifiers are missing from the live source.
    """
    lang = (language or "").lower()
    if not explain or not source_text:
        return FactVerificationResult(ok=True, language=lang, stale_recommended=False)

    missing_identifiers = grounding.ungrounded(explain, source_text, repo_names)
    facts = extract_source_facts(source_text, lang, registry=registry)

    drifted: list[DriftedFact] = []
    verified: list[dict[str, Any]] = []
    seen_drift_keys: set[tuple[str, str]] = set()

    # Check most specific facts first (dict_entry / param_default / constant / class_attr)
    kind_priority = {"dict_entry": 0, "param_default": 1, "constant": 2, "class_attr": 3}
    ordered_facts = sorted(facts, key=lambda f: (kind_priority.get(f.kind, 9), f.line))

    for fact in ordered_facts:
        if not fact.literals:
            continue
        clauses = _find_fact_mentions(explain, fact)
        if not clauses:
            continue
        fact_nums = [lit for lit in fact.literals if _NUMBER_RE.fullmatch(lit)]
        if not fact_nums:
            # Check quoted string / boolean mismatch when explicit `= "..."` or `is "..."` is written
            live_lower = {lit.lower() for lit in fact.literals}
            for clause in clauses:
                for m in _QUOTED_RE.finditer(clause):
                    claimed = m.group(1) if m.group(1) is not None else m.group(2)
                    if not claimed or claimed == fact.name or claimed in _fact_aliases(fact):
                        continue
                    if claimed.lower() not in live_lower and re.search(
                        rf"(?:=|defaults?\s+to|is|set\s+to)\s*[`'\"]?{re.escape(claimed)}",
                        clause,
                        re.IGNORECASE,
                    ):
                        key = (fact.name, claimed)
                        if key not in seen_drift_keys:
                            seen_drift_keys.add(key)
                            drifted.append(DriftedFact(
                                name=fact.name,
                                claimed_value=claimed,
                                live_value=fact.value_text,
                                line=fact.line,
                                reason=f"explanation claims {fact.name}={claimed!r}, live source has {fact.value_text!r}",
                            ))
            continue

        matched_any = False
        for clause in clauses:
            claimed_nums = _claimed_numeric_literals(clause, fact.name)
            if not claimed_nums:
                continue
            if any(num in fact_nums for num in claimed_nums):
                matched_any = True
                verified.append({
                    "name": fact.name,
                    "kind": fact.kind,
                    "live_value": fact.value_text,
                    "line": fact.line,
                })
                continue
            # None of the claimed numbers in this clause match the live numeric literals of this fact
            for claimed in claimed_nums:
                key = (fact.name, claimed)
                if key not in seen_drift_keys:
                    seen_drift_keys.add(key)
                    drifted.append(DriftedFact(
                        name=fact.name,
                        claimed_value=claimed,
                        live_value=fact.value_text,
                        line=fact.line,
                        reason=(
                            f"constant/default value drift for {fact.name}: "
                            f"explanation states {claimed}, live source has {fact.value_text} (L{fact.line})"
                        ),
                    ))
        if not matched_any and not any(d.name == fact.name for d in drifted):
            # Fact was mentioned by name without claiming a numeric value -> still grounded
            verified.append({
                "name": fact.name,
                "kind": fact.kind,
                "live_value": fact.value_text,
                "line": fact.line,
            })

    ok = not drifted and not missing_identifiers
    stale_recommended = bool(drifted or missing_identifiers)
    return FactVerificationResult(
        ok=ok,
        language=lang,
        drifted_facts=drifted,
        missing_identifiers=missing_identifiers,
        verified_facts=verified,
        stale_recommended=stale_recommended,
    )
