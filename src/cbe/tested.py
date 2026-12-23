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
import re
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


def _subject(path: str) -> str:
    """``tests/test_unit.py`` -> ``unit``: the name of the file a test file is about."""
    stem = path.rsplit("/", 1)[-1].split(".", 1)[0].lower()
    return re.sub(r"^tests?_|_(tests?|spec)$|tests?$", "", stem)


def index(inventory: dict[str, dict], edges: dict[str, dict], sources: dict[str, str]) -> dict[str, list[dict]]:
    """``{production symbol: [{"test": symbol, "by": "call" | "name"}]}``, one row for each test and symbol
    however many pieces either was cut into.

    ``call``: the graph resolved a call, reference or inheritance from the test to the symbol.
    ``name``: the graph could not (a method on a fixture), but the test calls a name that is no common word
    and that one production symbol has, or one in a file the test file imports or is named after. Reading
    the name as an attribute (``q.magnitude``) counts only for such a file."""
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
    for path, row in rows:
        if row["id"] not in is_test:
            by_subject[_subject(path)].add(path)
            if row["kind"] in _NAMED:
                named[row["name"].rsplit(".", 1)[-1]].append(row["id"])
    named = {name: ids for name, ids in named.items() if name not in _COMMON}
    own = defaultdict(set)
    for path, row in tests:
        own[path].add(row["name"].rsplit(".", 1)[-1])
    for path, row in tests:
        if row["kind"] == "module_residual":
            continue  # import lines name what the file uses, not what one test covers
        close = near[path] | by_subject[_subject(path)] | {path}
        lines = sources.get(path, "").splitlines()
        comment = r"(?m)(^|\s)#.*$" if path.endswith((".py", ".rb")) else r"(?m)(^|\s)//.*$"
        text = re.sub(comment, "", "\n".join("\n".join(lines[start - 1:end]) for start, end in row["lines"]))
        for dot, name, called in _USE.findall(text):
            targets = named.get(name, []) if name not in own[path] and (called or dot) else []
            if name in (_METHODS if dot else _BUILTINS) or (dot and len(name) < TELLING_NAME):
                continue
            if len(targets) > 1 or not called or len(name) < TELLING_NAME:
                targets = [target for target in targets if home[target] in close]
            if len(targets) == 1:
                reached[targets[0]].setdefault(row["id"], "name")
    return {target: [{"test": test, "by": by} for test, by in sorted(tests_of.items(), key=lambda row: (row[1], row[0]))]
            for target, tests_of in sorted(reached.items())}
