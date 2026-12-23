"""Test code: which files hold it, and which production code each test reaches.

A map explains the production code. Test files are read by no model and sit on no page; this
module names them (the one rule for the whole program) and links each of their symbols to the
code it reaches, so "which test covers X" is a lookup. No model call.
"""
from __future__ import annotations

import re
from collections import defaultdict

_DIR = re.compile(r"(?i)^(unit)?(tests?|testsuites?|specs?|fixtures?|e2e|test[-_]?data|__tests__|__mocks__|"
                  r"__fixtures__|__snapshots__)$|\.tests?$")
#: Test directories only at the top of a repository: deeper, ``testing/`` is a library's own API.
_TOP = frozenset({"t", "testing"})
_FILE = re.compile(r"(?i:^test_|^tests\.|_test\.|_tests\.|\.tests?\.|[._]spec\.|^conftest\.py$)|^test\.rs$|"
                   r"[a-z0-9]Tests?\.(java|kt|cs|php|swift|scala|groovy)$")

NOT_EXPLAINED = "test code: indexed, not explained; the code it reaches is under `tests` in `cbe query`"
#: A name defined in more files than this says nothing about which one a test means.
MAX_NAME_FILES = 4
#: Shorter names (``get``, ``items``, ``parse``) are said of anything, however few define them.
TELLING_NAME = 8
_NAMED = frozenset({"class", "function", "method", "interface", "type_alias"})
_WORD = re.compile(r"[A-Za-z_]\w{2,}")


def is_test_path(path: str) -> bool:
    """A file under a test directory, or named like a test."""
    *folders, name = path.split("/")
    return bool(_FILE.search(name) or (folders and folders[0].lower() in _TOP)
                or any(_DIR.search(folder) for folder in folders))


def _subject(path: str) -> str:
    """``tests/test_unit.py`` -> ``unit``: the name of the file a test file is about."""
    stem = path.rsplit("/", 1)[-1].split(".", 1)[0].lower()
    return re.sub(r"^tests?_|_(tests?|spec)$|tests?$", "", stem)


def index(inventory: dict[str, dict], edges: dict[str, dict], sources: dict[str, str]) -> dict[str, list[dict]]:
    """``{production symbol: [{"test": symbol, "by": "call" | "name"}]}``.

    ``call``: the graph resolved a call, reference or inheritance from the test to the symbol.
    ``name``: the test's own text names the symbol (a call the graph could not resolve, such as a
    method on a fixture), and its file imports the symbol's file or is named after it, or the name
    is long and defined in one file only."""
    tests = {path for path in inventory if is_test_path(path)}
    if not tests:
        return {}
    file_of = {symbol["id"]: path for path, entry in inventory.items() for symbol in entry["symbols"]}
    reached: dict[str, dict[str, str]] = defaultdict(dict)
    imported: dict[str, set[str]] = defaultdict(set)
    for edge in edges.values():
        source, target = edge.get("source_symbol"), edge.get("target_symbol")
        if edge.get("status") != "resolved" or target not in file_of or file_of[target] in tests:
            continue
        path = file_of.get(source) or edge.get("path")
        if path not in tests:
            continue
        imported[path].add(file_of[target])
        if edge.get("kind") != "import" and source in file_of:
            reached[target][source] = "call"
    by_subject: dict[str, set[str]] = defaultdict(set)
    named: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for path in inventory.keys() - tests:
        by_subject[_subject(path)].add(path)
        for symbol in inventory[path]["symbols"]:
            if symbol["kind"] in _NAMED:
                named[symbol["name"].rsplit(".", 1)[-1]][path].append(symbol["id"])
    for path in sorted(tests):
        near = imported[path] | by_subject.get(_subject(path), set())
        lines = sources.get(path, "").splitlines()
        for symbol in inventory[path]["symbols"]:
            if symbol["kind"] == "module_residual":
                continue  # import lines name what the file uses, not what one test covers
            text = "\n".join("\n".join(lines[start - 1:end]) for start, end in symbol["lines"])
            for word in set(_WORD.findall(text)) & named.keys():
                files = named[word]
                if len(files) <= MAX_NAME_FILES:
                    telling = len(files) == 1 and len(word) >= TELLING_NAME
                    for home in files if telling else files.keys() & near:
                        for target in files[home]:
                            reached[target].setdefault(symbol["id"], "name")
    return {target: [{"test": test, "by": by} for test, by in sorted(tests_of.items(), key=lambda row: (row[1], row[0]))]
            for target, tests_of in sorted(reached.items())}
