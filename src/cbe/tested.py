"""Test code: what it is, and which production code each test reaches.

A map explains the production code. Test code is read by no model and sits on no page; this
module names it (the one rule for the whole program) and links each test to the code it
reaches, so "which test covers X" is a lookup. No model call.

A wrong "test" hides production code from the reader, a wrong "production" only explains a test
as well. So a name counts only where a tool or a language gives it that meaning; ``spec``,
``fixtures`` and ``testing`` are ordinary words and name no test by themselves.
"""
from __future__ import annotations

import builtins
import io
import re
import tokenize
from collections import defaultdict
from pathlib import Path
from typing import Iterable

from cbe import symbols
from cbe.token_budget import count_text_tokens

_DIR = re.compile(r"(?i)^(unit)?(tests?|testsuites?|test[-_]?data|__tests__|__mocks__|__fixtures__|__snapshots__)$|\.tests?$")
#: Test directories only at the top of a repository: deeper, ``e2e/`` may be end-to-end encryption.
_TOP = frozenset({"t", "e2e"})
_FILE = re.compile(
    r"(?i:_tests?\.\w+$|^conftest\.py$|^tests\.(py|rs)$|\.(tests?|spec)\.([cm]?[jt]sx?|rb)$|_spec\.rb$)|^test\.rs$"
    # ``Test`` may follow an acronym (``HTTPTest.java``). ``IT`` and ``Spec`` are narrower: ``EXIT.java`` and
    # ``PodSpec.java`` are production names, so ``Spec`` counts only where Spock and ScalaTest write it.
    r"|\w(Tests?\.(java|kt|cs|php|swift|scala|groovy)|(?<=[a-z0-9])IT\.(java|kt|groovy|scala)|Spec\.(groovy|scala))$")
#: ``test_*`` is a test, unless what follows names a tool for running or writing tests.
_PREFIX = re.compile(r"(?i)^test_(?!(runners?|utils?|helpers?|harness|framework|support|case|base)\.)")
#: The attributes that keep a Rust item out of a normal build.
_RUST_TEST = re.compile(r"#\[\s*(cfg\(\s*(test\s*\)|all\(\s*([^()]*,\s*)?test\s*[,)])|(\w+::)*test\s*[\](])")

NOT_EXPLAINED = "test code: indexed, not explained; the code it reaches is under `tests` in `cbe query`"

_NAMED = frozenset({"class", "function", "method", "interface", "type_alias"})
#: Words said of anything, however few define them.
_COMMON = frozenset(
    "add call check clear close connect create delete execute fetch init list load main name next parse print process push "
    "read receive remove reset result run save send setup size start state status stderr stdin stdout stop type update "
    "value write".split())
#: Python's own: ``text.splitlines()`` and ``set()`` say nothing about a name the repository defines.
_METHODS = {name for kind in (str, bytes, list, dict, set, int, float, Path) for name in dir(kind)}
_BUILTINS = set(dir(builtins))
#: A shorter name is linked only when it is called as a function of a file the test file imports.
TELLING_NAME = 6
_JS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
#: Languages that write text between single quotes too; elsewhere ' marks a character or a lifetime.
_QUOTED = (".py", ".rb", ".rake", ".php", ".phtml", *_JS)
#: Languages with ``#`` comments and no ``/* */``.
_HASH = (".py", ".rb", ".rake", ".gemspec", ".ru")
_STRING = r'"""(?s:.*?)"""|"(?:\\(?s:.)|[^"\\\n])*"'
#: A JavaScript regular expression, told from a division by what stands before it.
_REGEX = r"(?:(?<=[(=,:\[!&|?{;])|(?<==>)|(?<=\breturn))\s*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/"
#: The text of a JavaScript template, up to its end or to the next expression in it.
_TEMPLATE = re.compile(r"(?:\\(?s:.)|\$(?!\{)|[^`\\$])*(`|\$\{)")
#: ``to_root = util.to_root`` in a class body, and ``import lib.plain as p``.
_TAKEN = re.compile(r"(?m)^[ \t]+(\w+)[ \t]*=[ \t]*(?:staticmethod\()?(?:\w+\.)*\1\)?[ \t]*$")
_IMPORTED = re.compile(r"(?m)^\s*from\s+[\w.]+\s+import\s+(\([^)]*\)|[^\n]*)")
_ALIAS = re.compile(r"\bimport\s[^\n;]*?\b(\w+)\s+as\s+(\w+)")
_USE = re.compile(r"(?<!def )(?<!func )(?<!fn )(\.?)(?<![\w$])([A-Za-z_]\w*)(\s*\()?")


def is_test_path(path: str) -> bool:
    """A file under a test directory, or named the way a test tool finds tests."""
    *folders, name = path.split("/")
    return bool(_FILE.search(name) or _PREFIX.search(name)
                or (folders and (folders[0].lower() in _TOP or (folders[0] == "spec" and name.endswith(".rb"))))
                or any(_DIR.search(folder) for folder in folders))


def test_paths(paths: Iterable[str]) -> set[str]:
    """The test files among a repository's ``paths``. A top-level ``testing/`` is a test suite when it
    holds tests and is not a package (pytest's own); else it is a library's API."""
    paths = set(paths)
    found = {path for path in paths if is_test_path(path)}
    if "testing/__init__.py" not in paths and any(path.startswith("testing/") for path in found):
        found |= {path for path in paths if path.startswith("testing/")}
    return found


def is_test_attribute(text: str) -> bool:
    """``#[cfg(test)]``, ``#[cfg(all(test, ...))]``, ``#[test]``, ``#[tokio::test]``; not ``cfg(not(test))``
    nor ``cfg(any(test, ...))``, which normal builds may compile too."""
    return bool(_RUST_TEST.match(text))


def leave_out(context: dict) -> tuple[set[str], dict[str, int]] | None:
    """``(test files, {production file with tests inside: tokens of those tests})`` of a frozen context,
    whose test chunks inside production files become ``index_only``; ``None`` when it is all tests."""
    files = {chunk["path"] for chunk in context["chunks"] if not chunk.get("inline_test") and chunk["text"].strip()}
    known = {row["path"] for row in context["files"]}
    inside: dict[str, int] = {}
    marked = {chunk["path"] for chunk in context["chunks"] if chunk.get("inline_test")}
    whole = test_paths(known) | (marked - files)
    if whole == known:
        return None
    for chunk in context["chunks"]:
        if chunk.get("inline_test") and chunk["path"] not in whole:
            chunk["index_only"] = True
            inside[chunk["path"]] = inside.get(chunk["path"], 0) + count_text_tokens(chunk["text"])
    return whole, inside


def used_by_production(graph: dict | None, test_files: set[str]) -> dict[str, list[str]] | None:
    """``{test file: the other files whose code the graph resolved a use of it from}``; ``None`` with no graph.
    Production code seldom uses test code, so such a file may have been taken for a test by its name."""
    if not graph:
        return None
    home = {node["id"]: node.get("path") for node in graph.get("nodes") or []}
    used: dict[str, set[str]] = defaultdict(set)
    for edge in graph.get("edges") or []:
        source, target = home.get(edge.get("source")) or edge.get("path"), home.get(edge.get("target"))
        if (target in test_files and source and source not in test_files
                and edge.get("status") == "resolved" and edge.get("kind") != "contains"):
            used[target].add(source)
    return {path: sorted(sources) for path, sources in sorted(used.items())}


def _attribute_owners(rows: list[tuple[str, dict]], sources: dict[str, str]) -> dict[str, set[str] | None]:
    """``{top-level function: what may stand before the dot when ``x.name()`` calls it}``: its module or
    package, or one that imports it. ``None``: anything, because a class takes it as its method."""
    taken, passed_on = set(), defaultdict(set)
    for path, text in sources.items():
        taken.update(_TAKEN.findall(text))
        for name in {word for names in _IMPORTED.findall(text) for word in re.findall(r"\w+", names)}:
            passed_on[name] |= _module_names(path)
    return {row["id"]: None if row["name"] in taken else _module_names(path) | passed_on[row["name"]]
            for path, row in rows if row["kind"] == "function" and "." not in row["name"]}


def _module_names(path: str) -> set[str]:
    return set(path.rsplit(".", 1)[0].split("/")[-2:])


def _subject(path: str) -> str:
    """``tests/test_unit.py`` -> ``unit``: the name of the file a test file is about."""
    stem = path.rsplit("/", 1)[-1].split(".", 1)[0].lower()
    return re.sub(r"^tests?_|_(tests?|spec)$|tests?$", "", stem)


def _code_only(path: str, source: str) -> list[str]:
    """The lines of ``source`` without its comments and the text of its strings: what a string or a comment
    names is not called. The expressions inside a Python f-string or a JavaScript template are code and stay."""
    lines = source.split("\n")
    if path.endswith(".py"):
        try:
            words = [token for token in tokenize.generate_tokens(io.StringIO(source).readline)
                     if token.type in {tokenize.STRING, tokenize.COMMENT, tokenize.FSTRING_MIDDLE}]
        except (tokenize.TokenError, SyntaxError):
            words = None
        if words is not None:
            for token in reversed(words):
                (first, left), (last, right) = token.start, token.end
                if last <= len(lines):  # one blank for the text, and the line count stays
                    lines[first - 1:last] = [lines[first - 1][:left] + " " + lines[last - 1][right:]] + [""] * (last - first)
            return lines
    return _blanked(path, source).split("\n")


def _blanked(path: str, source: str) -> str:
    """``_code_only`` by rules, not by a parser. Whatever opens first wins: a quote inside a comment is comment,
    and ``/*`` inside a string is string."""
    kinds = [_STRING, r"'(?:\\(?s:.)|[^'\\\n])" + ("*'" if path.endswith(_QUOTED) else "'")]
    # In Ruby ``#{`` right after other text opens an expression, in a regular expression for example.
    kinds += [r"(?:(?<!\S)#|#(?!\{)).*"] if path.endswith(_HASH) else ["//.*", r"/\*(?s:.*?)\*/"]
    if path.endswith(_JS):
        kinds += ["[`{}]", _REGEX]
    elif path.endswith(".go"):
        kinds.append("`[^`]*`")
    kind, kept, at = re.compile("|".join(kinds)), [], 0
    braces: list[int] = []  # the open braces in each template expression around ``at``, the outermost first
    while found := kind.search(source, at):
        kept.append(source[at:found.start()])
        text, at = found[0], found.end()
        if braces and text in "{}":
            braces[-1] += 1 if text == "{" else -1
            if not braces[-1]:  # the end of the expression; the text of the template goes on
                braces.pop()
                text = "`"
        if text == "`" and (rest := _TEMPLATE.match(source, at)):
            text, at = rest[0], rest.end()
            if rest[1] == "${":
                braces.append(1)
        kept.append(text if text in "{}" else " " + "\n" * text.count("\n"))  # the line count stays
    return "".join([*kept, source[at:]])


def index(inventory: dict[str, dict], edges: dict[str, dict], sources: dict[str, str]) -> dict[str, list[dict]]:
    """``{production symbol: [{"test": symbol, "by": "call" | "name"}]}``, one row for each test and symbol
    however many pieces either was cut into.

    ``call``: the graph resolved a call, reference or inheritance from the test to the symbol.
    ``name``: the graph could not (a method on a fixture), but the test calls a name that is no common word
    and that one production symbol has, or one in a file the test file imports or is named after. Reading
    the name as an attribute (``q.magnitude``) counts only for such a file, and an attribute call reaches a
    top-level function only through its module (``util.split``, not ``registry.split``) or a class that
    takes it as a method."""
    test_files = test_paths(inventory)
    rows = [(path, row) for path, entry in inventory.items() for row in symbols.symbol_rows(path, entry["symbols"])]
    first = {sid: row["id"] for _, row in rows for sid in row["ids"]}
    inline = {symbol["id"] for entry in inventory.values() for symbol in entry["symbols"] if symbol.get("inline_test")}
    tests = [(path, row) for path, row in rows if path in test_files or inline.issuperset(row["ids"])]
    if not tests:
        return {}
    is_test, home = {row["id"] for _, row in tests}, {row["id"]: path for path, row in rows}
    reached: dict[str, dict[str, str]] = defaultdict(dict)
    near: dict[str, set[str]] = defaultdict(set)
    for edge in edges.values():
        source, target = first.get(edge.get("source_symbol")), first.get(edge.get("target_symbol"))
        path = home.get(source) or edge.get("path")
        if edge.get("status") != "resolved" or target is None or target in is_test:
            continue
        if source in is_test or path in test_files:
            near[path].add(home[target])
            if edge.get("kind") != "import" and source is not None:
                reached[target][source] = "call"
    by_subject: dict[str, set[str]] = defaultdict(set)
    named: dict = defaultdict(list)
    owners = _attribute_owners([row for row in rows if row[1]["id"] not in is_test],
                               {path: text for path, text in sources.items() if path not in test_files})
    for path, row in rows:
        if row["id"] not in is_test:
            by_subject[_subject(path)].add(path)
            if row["kind"] in _NAMED:
                named[row["name"].rsplit(".", 1)[-1]].append(row["id"])
    named = {name: ids for name, ids in named.items() if name not in _COMMON}
    own = defaultdict(set)
    for path, row in tests:
        own[path].add(row["name"].rsplit(".", 1)[-1])
    code = {path: _code_only(path, sources.get(path, "")) for path in {path for path, _ in tests}}
    alias = {path: {new: old for old, new in _ALIAS.findall("\n".join(lines))} for path, lines in code.items()}
    for path, row in tests:
        if row["kind"] == "module_residual":
            continue  # import lines name what the file uses, not what one test covers
        close = near[path] | by_subject[_subject(path)] | {path}
        text = "\n".join("\n".join(code[path][start - 1:end]) for start, end in row["lines"])
        for use in _USE.finditer(text):
            dot, name, called = use.groups()
            targets = named.get(name, []) if name not in own[path] and (called or dot) else []
            if dot and targets:
                before = re.search(r"\w*$", text[max(0, use.start() - 80):use.start()]).group()
                before = alias[path].get(before, before)
                targets = [target for target in targets if (through := owners.get(target)) is None or before in through]
            if name in (_METHODS if dot else _BUILTINS) or (dot and len(name) < TELLING_NAME):
                continue
            if len(targets) > 1 or not called or len(name) < TELLING_NAME:
                targets = [target for target in targets if home[target] in close]
            if len(targets) == 1:
                reached[targets[0]].setdefault(row["id"], "name")
    return {target: [{"test": test, "by": by} for test, by in sorted(tests_of.items(), key=lambda row: (row[1], row[0]))]
            for target, tests_of in sorted(reached.items())}
