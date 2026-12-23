"""Optional precise layer for Python: ask pyright's language server where each name is defined.

The base graph resolves a name by spelling and imports; pyright knows types. For every place that
uses a name some other file defines, this layer asks ``textDocument/definition``. An answer that is
a symbol of the graph replaces what the base graph says about that name on that line. Where pyright
has no such answer (an untyped test fixture, for example) the base graph's edge stays.

The repository is only read: files are sent over the protocol and nothing is written next to them.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from cbe import grammars

from .codegraph import _SAFE_ENV_KEYS
from .schema import GraphBackendError, GraphEdge, GraphNode, GraphSnapshot

INSTALL_HINT = ("install it with `npm install -g pyright` (needs Node.js), or give its path with --pyright-bin "
                "or CBE_PYRIGHT_BIN")
#: Seconds without any answer after which the server counts as stuck.
SILENCE_LIMIT = 120
_IMPORTS = frozenset({"import_statement", "import_from_statement", "future_import_statement"})
_NAMED = frozenset({"function_definition", "class_definition", "keyword_argument", "default_parameter",
                    "typed_default_parameter"})
#: The interpreter pyright asks for its search path. It answers with the standard library and a
#: directory that holds an empty ``builtins.py``. For each name that resolves into a stub, pyright
#: looks for the source behind the stub; without one for ``builtins`` it searches again every time,
#: and installed packages with large stubs (numpy) took most of the run. No edge leads there.
#: Both paths are put in quoted for the shell.
_INTERPRETER = """#!/bin/sh
while [ $# -gt 0 ] && [ "$1" != -c ]; do shift; done
exec {python} -I -S -c 'import sys; sys.path.append(sys.argv[2]); exec(sys.argv[1])' "$2" {site}
"""


def find_pyright_bin(explicit: str | Path | None = None) -> Path | None:
    """Locate ``pyright-langserver``: the given path only, else ``CBE_PYRIGHT_BIN``, else ``PATH``."""
    found = [explicit] if explicit else [os.environ.get("CBE_PYRIGHT_BIN"), shutil.which("pyright-langserver")]
    for path in (Path(item).expanduser() for item in found if item):
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    return None


@dataclass(frozen=True)
class _Site:
    """One use of a name: where to ask, and what kind of edge an answer makes."""

    name: str
    lines: frozenset[int]  # the name's line, and the line its expression starts on
    line: int
    character: int
    kind: str


def _edge_kind(node: Any) -> tuple[str, Any]:
    """The relation that the use of an identifier expresses, and the whole dotted expression."""
    top = node
    if node.parent.type == "attribute" and node.parent.child_by_field_name("attribute") == node:
        top = node.parent
    outer, up = top, top.parent
    if up.type == "subscript" and up.child_by_field_name("value") == outer:
        outer, up = up, up.parent
    if up.type == "call" and up.child_by_field_name("function") == outer:
        return ("decorates" if up.parent.type == "decorator" else "calls"), top
    if up.type == "decorator":
        return "decorates", top
    if up.type == "argument_list" and up.parent.type == "class_definition":
        return "extends", top
    return "references", top


def _sites(source: bytes, wanted: set[str]) -> list[_Site]:
    """Every use, outside import statements, of a wanted name or of an alias imported for one."""
    lines, found, wanted = source.split(b"\n"), [], set(wanted)
    stack = [grammars.load_parser(grammars.grammar_for_path("a.py")).parse(source).root_node]
    while stack:
        node = stack.pop()
        if node.type in _IMPORTS:
            for item in node.named_children:
                if item.type == "aliased_import":
                    name, alias = (item.child_by_field_name(field).text.decode() for field in ("name", "alias"))
                    if name.rsplit(".", 1)[-1] in wanted:
                        wanted.add(alias)
        elif node.type == "identifier":
            if not (node.parent.type in _NAMED and node.parent.child_by_field_name("name") == node):
                found.append(node)
        else:
            stack.extend(node.named_children)
    sites = []
    for node in found:
        if (name := node.text.decode()) in wanted:
            row, column = node.start_point
            kind, top = _edge_kind(node)
            before = lines[row][:column].decode("utf-8", "replace")
            sites.append(_Site(name, frozenset({row + 1, top.start_point[0] + 1}), row + 1,
                               len(before.encode("utf-16-le")) // 2, kind))
    return sorted(sites, key=lambda site: (site.line, site.character))


class _Server:
    """A language server on stdio. Only the calling thread writes; a second thread reads."""

    def __init__(self, binary: Path, root: Path, scratch: Path):
        (scratch / "site").mkdir()
        (scratch / "site" / "builtins.py").touch()
        interpreter = scratch / "python"
        interpreter.write_text(_INTERPRETER.format(python=shlex.quote(sys.executable), site=shlex.quote(str(scratch / "site"))),
                               encoding="utf-8")
        interpreter.chmod(0o755)
        self._settings = {"python": {"pythonPath": str(interpreter)},
                          "python.analysis": {"typeCheckingMode": "off", "diagnosticMode": "openFilesOnly"}}
        self._process = subprocess.Popen([str(binary), "--stdio"], cwd=scratch, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         env={key: os.environ[key] for key in _SAFE_ENV_KEYS if key in os.environ})
        self._inbox: queue.Queue = queue.Queue()
        self._open: set[str] = set()
        threading.Thread(target=self._read, daemon=True).start()
        folder = {"uri": root.as_uri(), "name": root.name}
        self.ask("initialize", [{
            "processId": os.getpid(), "rootUri": folder["uri"], "workspaceFolders": [folder],
            "capabilities": {"workspace": {"configuration": True, "workspaceFolders": True}}}])
        self.send(method="initialized", params={})

    def _read(self) -> None:
        stream, message = self._process.stdout, None
        try:
            while True:
                size = 0
                while (header := stream.readline()).strip():
                    if header.lower().startswith(b"content-length:"):
                        size = int(header.split(b":")[1])
                if not header:
                    break
                message = json.loads(stream.read(size))
                self._inbox.put(message)
        except (OSError, ValueError):
            pass
        self._inbox.put(None)

    def send(self, **message: Any) -> None:
        body = json.dumps({"jsonrpc": "2.0", **message}).encode()
        self._process.stdin.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
        self._process.stdin.flush()

    def ask(self, method: str, requests: list[dict]) -> list[Any]:
        """Send all requests, then return their results in the same order (None for an error)."""
        for number, params in enumerate(requests):
            self.send(id=number, method=method, params=params)
        results: dict[int, Any] = {}
        while len(results) < len(requests):
            message = self._inbox.get(timeout=SILENCE_LIMIT)
            if message is None:
                raise EOFError
            if "method" not in message:
                results[message["id"]] = message.get("result")
            elif "id" in message:  # the server asks for its settings, or for something we need not answer
                items = (message.get("params") or {}).get("items") or []
                self.send(id=message["id"], result=[self._settings.get(item.get("section"), {}) for item in items]
                          if message["method"] == "workspace/configuration" else None)
        return [results[number] for number in range(len(requests))]

    def definitions(self, uri: str, text: bytes, positions: list[tuple[int, int]]) -> list[list[dict]]:
        """The locations that define the name at each (line, character) of a file, both counted from 0."""
        if uri not in self._open:
            self._open.add(uri)
            self.send(method="textDocument/didOpen", params={"textDocument": {
                "uri": uri, "languageId": "python", "version": 1, "text": text.decode("utf-8", "replace")}})
        results = self.ask("textDocument/definition", [
            {"textDocument": {"uri": uri}, "position": {"line": line, "character": character}}
            for line, character in positions])
        return [[found] if isinstance(found, dict) else found or [] for found in results]

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.send(id=0, method="shutdown")
            self.send(method="exit")
        with contextlib.suppress(OSError):  # after a broken pipe, closing flushes into it once more
            self._process.stdin.close()
        try:
            self._process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()


class _Symbols:
    """The graph's nodes by file and line."""

    def __init__(self, snapshot: GraphSnapshot, root: Path):
        self.root = root
        self.by_file: dict[str, list[GraphNode]] = defaultdict(list)
        self.files_of: dict[str, set[str]] = defaultdict(set)  # a name -> the Python files that define it
        for node in snapshot.nodes.values():
            if node.language == "python":
                self.by_file[node.rel_path].append(node)
                if node.norm_kind != "module":
                    self.files_of[node.name].add(node.rel_path)
        self.text = {path: (root / path).read_bytes() for path in self.by_file  # a backend may follow links out
                     if (root / path).is_file() and (root / path).resolve().is_relative_to(root)}
        self.lines = {path: source.split(b"\n") for path, source in self.text.items()}

    def at(self, path: str, line: int, name: str | None = None) -> GraphNode | None:
        """The smallest symbol around a line (with that name, if given); a file's module if there is none."""
        nodes = self.by_file.get(path, [])
        around = [n for n in nodes if n.span.start_line <= line <= n.span.end_line and name in (None, n.name)
                  and n.norm_kind != "module"]
        if around or name is not None:
            return min(around, key=lambda n: n.span.end_line - n.span.start_line, default=None)
        return next((n for n in nodes if n.norm_kind == "module"), None)

    def place(self, location: dict) -> tuple[str, int, str, str] | None:
        """A location the server gave, if it is in the graph's files: file, line, what precedes the name, the rest."""
        from urllib.request import url2pathname  # here only: it loads an HTTP client, and no lookup needs one
        path = Path(url2pathname(urlparse(location["uri"]).path))
        rel = path.relative_to(self.root).as_posix() if path.is_relative_to(self.root) else ""
        if rel not in self.lines:
            return None
        start = location["range"]["start"]
        line = self.lines[rel][start["line"]].decode("utf-8", "replace").encode("utf-16-le")
        cut = 2 * start["character"]
        return rel, start["line"] + 1, *(part.decode("utf-16-le", "replace") for part in (line[:cut], line[cut:]))

    def defined_at(self, location: dict) -> GraphNode | None:
        """The symbol whose name stands at a location."""
        rel, line, _, rest = self.place(location) or ("", 0, "", "")
        name = re.match(r"\w*", rest)[0]
        return self.at(rel, line, name) if name else None

    def alias_at(self, location: dict) -> tuple[str, tuple[int, int]] | None:
        """For ``Unit: TypeAlias = module.Unit`` at a location: the file, and the position of the last ``Unit``."""
        rel, line, before, rest = self.place(location) or ("", 0, "", "")
        match = re.match(r"\w+\s*(?::[^=]*)?=\s*(?:\w+\.)*(?=[^\W\d]\w*\s*(?:#|$))", rest)
        if before.strip() or not match:
            return None
        return rel, (line - 1, len((before + match[0]).encode("utf-16-le")) // 2)


def _resolve(server: _Server, symbols: _Symbols,
             places: dict[str, list[_Site]]) -> list[tuple[str, _Site, list[GraphNode]]]:
    """Ask about every place; an answer that is no symbol but an alias for one is followed one step."""
    def ask(path: str, positions: list[tuple[int, int]]) -> list[list[dict]]:
        return server.definitions((symbols.root / path).as_uri(), symbols.text[path], positions)

    found = [(path, site, locations) for path, sites in places.items()
             for site, locations in zip(sites, ask(path, [(site.line - 1, site.character) for site in sites]))]
    behind: dict[tuple[str, tuple[int, int]], list[GraphNode]] = {}
    answers = []
    for path, site, locations in found:
        targets = []
        for location in locations:
            if node := symbols.defined_at(location):
                targets.append(node)
            elif alias := symbols.alias_at(location):
                if alias not in behind:
                    behind[alias] = [n for n in map(symbols.defined_at, ask(alias[0], [alias[1]])[0]) if n]
                targets += behind[alias]
        answers.append((path, site, targets))
    return answers


def _merge(snapshot: GraphSnapshot, symbols: _Symbols,
           answers: list[tuple[str, _Site, list[GraphNode]]]) -> GraphSnapshot:
    """Answered places take pyright's targets; every other edge of the base graph stays."""
    told: dict[tuple[str, int, str], set[str]] = defaultdict(set)
    silent: set[tuple[str, int, str]] = set()  # a line can use one name twice, and only one be known
    for path, site, targets in answers:
        for line in site.lines:
            for name in {site.name, *(node.name for node in targets)}:
                told[path, line, name] |= {node.canonical_key for node in targets}
            if not targets:
                silent.add((path, line, site.name))

    def contradicted(edge: GraphEdge) -> bool:
        if edge.kind in ("contains", "imports") or edge.line is None or edge.target_key not in snapshot.nodes:
            return False
        place = (edge.rel_path, edge.line, snapshot.nodes[edge.target_key].name)
        return bool(told.get(place)) and place not in silent and edge.target_key not in told[place]

    edges = [edge for edge in snapshot.edges if not contradicted(edge)]
    known: dict[tuple[str, str], set[str]] = defaultdict(set)
    for edge in edges:
        known[edge.source_key, edge.target_key].add(edge.kind)
    for path, site, targets in answers:
        source = symbols.at(path, site.line)
        for target in targets:
            kind = "instantiates" if site.kind == "calls" and target.norm_kind == "class" else site.kind
            if source is None or source is target:
                continue
            kinds = known[source.canonical_key, target.canonical_key]
            if kind not in kinds and not (kinds and kind == "references"):
                kinds.add(kind)
                edges.append(GraphEdge(source.canonical_key, target.canonical_key, kind, provenance="pyright",
                                       rel_path=path, line=site.line))
    return replace(snapshot, edges=edges)


class PyrightOverlay:
    """Tier-2 overlay ``pyright`` for the Python files of a graph."""

    name = "pyright"

    def __init__(self, binary_path: str | Path | None = None):
        self._explicit_bin = binary_path

    def unavailable_reason(self) -> str | None:
        """Why the overlay cannot run here and what to do about it, or None if it can."""
        if sys.platform == "win32":
            return "it works on Linux and macOS only"
        binary = find_pyright_bin(self._explicit_bin)
        if binary is None:
            return f"pyright-langserver was not found; {INSTALL_HINT}"
        with binary.open("rb") as handle:
            needs_node = b"node" in handle.readline()
        if needs_node and shutil.which("node") is None:
            return f"{binary.name} needs Node.js, and there is no `node` on PATH"
        return None

    def is_available(self) -> bool:
        return self.unavailable_reason() is None

    def overlay(self, snapshot: GraphSnapshot, repo_root: Path) -> GraphSnapshot:
        root = Path(repo_root).resolve()
        symbols = _Symbols(snapshot, root)
        places = {}
        for path, source in sorted(symbols.text.items()):
            if sites := _sites(source, {name for name, files in symbols.files_of.items() if files - {path}}):
                places[path] = sites
        if not places:
            return snapshot
        with tempfile.TemporaryDirectory(prefix="cbe-pyright-") as scratch:
            server = None
            try:
                server = _Server(find_pyright_bin(self._explicit_bin), root, Path(scratch))
                answers = _resolve(server, symbols, places)
            except (OSError, EOFError, queue.Empty) as exc:
                why = (f"gave no answer for {SILENCE_LIMIT} s" if isinstance(exc, queue.Empty)
                       else f"stopped early ({str(exc) or 'its output ended'})")
                raise GraphBackendError(f"pyright-langserver {why}", backend=self.name) from exc
            finally:
                if server is not None:
                    server.close()
        return _merge(snapshot, symbols, answers)
