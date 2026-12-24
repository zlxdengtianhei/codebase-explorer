"""Optional precise layer for Python: ask pyright's language server where each name is defined.

The base graph resolves a name by spelling and imports; pyright knows types. For every place that
uses a name some other file defines, this layer asks ``textDocument/definition``. An answer that is
a symbol of the graph replaces what the base graph says about that name on that line. Where pyright
has no such answer (an untyped test fixture, for example) the base graph's edge stays.

The repository is only read: files are sent over the protocol and nothing is written next to them.
"""

from __future__ import annotations

import ast
import contextlib
import itertools
import json
import math
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from cbe import grammars

from .codegraph import _SAFE_ENV_KEYS
from .schema import GraphBackendError, GraphEdge, GraphNode, GraphSnapshot

INSTALL_HINT = ("install it with `npm install -g pyright` (needs Node.js), or give its path with --pyright-bin "
                "or CBE_PYRIGHT_BIN")
#: Seconds without any answer after which the server counts as stuck.
SILENCE_LIMIT = 120
#: Seconds the server gets to end by itself, and then to end when told to, before it is killed.
CLOSE_LIMIT = 5
#: What ``--overlay auto`` may cost: names to ask about, and seconds in all. Measured on five repositories of
#: 7,000 to 301,000 places, the layer took about 8 s and 1 s more for every thousand.
AUTO_PLACES, AUTO_SECONDS = 100_000, 180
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


def _sites(source: bytes, defined: Collection[str], only_here: Collection[str]) -> list[_Site]:
    """Every use, outside import statements, of a name that another file defines or of an alias imported for one.
    ``defined`` holds the names of all files, ``only_here`` those that no other file defines."""
    lines, found, aliases = source.split(b"\n"), [], set()

    def wanted(name: str) -> bool:
        return name in aliases or name in defined and name not in only_here

    stack = [grammars.load_parser(grammars.grammar_for_path("a.py")).parse(source).root_node]
    while stack:
        node = stack.pop()
        if node.type in _IMPORTS:
            for item in node.named_children:
                if item.type == "aliased_import":
                    name, alias = (item.child_by_field_name(field).text.decode() for field in ("name", "alias"))
                    if wanted(name.rsplit(".", 1)[-1]):
                        aliases.add(alias)
        elif node.type == "identifier":
            if not (node.parent.type in _NAMED and node.parent.child_by_field_name("name") == node):
                found.append(node)
        else:
            stack.extend(node.named_children)
    sites = []
    for node in found:
        if wanted(name := node.text.decode()):
            row, column = node.start_point
            kind, top = _edge_kind(node)
            sites.append(_Site(name, frozenset({row + 1, top.start_point[0] + 1}), row + 1,
                               _utf16(lines[row][:column]), kind))
    return sorted(sites, key=lambda site: (site.line, site.character))


def _utf16(before: bytes) -> int:
    """The column behind these bytes of a line, as the protocol counts it."""
    return len(before.decode("utf-8", "replace").encode("utf-16-le")) // 2


def _classes(source: bytes) -> tuple[set[tuple[str, int]], dict[tuple[str, int], list[tuple[str, int, int]]]]:
    """What a file writes in its classes. First the methods without a body of their own under ``if
    TYPE_CHECKING:``, which do not exist when the program runs. Then the bases of every class in the order
    written: the dotted name, and the line and column of its last part. A method or class is given by its name and
    line, of the ``def`` or ``class`` and of its first decorator."""
    declared: set[tuple[str, int]] = set()
    bases: dict[tuple[str, int], list[tuple[str, int, int]]] = {}
    with contextlib.suppress(SyntaxError, ValueError, RecursionError):  # code of another Python version
        lines = source.split(b"\n")
        for owner in ast.walk(ast.parse(source)):
            if not isinstance(owner, ast.ClassDef):
                continue
            written = []
            for base in owner.bases:
                base = base.value if isinstance(base, ast.Subscript) else base
                if isinstance(base, ast.Name | ast.Attribute):
                    dotted, line = ast.unparse(base), base.end_lineno
                    start = base.end_col_offset - len(dotted.rpartition(".")[2].encode())
                    written.append((dotted, line, _utf16(b"".join(lines[line - 1:line])[:start])))
            bases |= dict.fromkeys(((owner.name, at.lineno) for at in (owner, *owner.decorator_list[:1])), written)
            for block in owner.body:
                if (isinstance(block, ast.If) and not block.orelse
                        and getattr(block.test, "id", getattr(block.test, "attr", "")) == "TYPE_CHECKING"):
                    for item in block.body:
                        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and all(
                                isinstance(line, ast.Pass) or isinstance(line, ast.Expr) and isinstance(line.value, ast.Constant)
                                for line in item.body):
                            declared |= {(item.name, at.lineno) for at in (item, *item.decorator_list[:1])}
    return declared, bases


def _mro(start: str, bases: Callable[[str], tuple[str, ...]]) -> list[str]:
    """The order in which Python looks through a class and its bases (C3). Where there is none, because the graph
    has a ring or bases that contradict each other: the nearest first."""
    @cache
    def order(cls: str) -> tuple[str, ...]:
        if cls in entered:
            raise ValueError(f"{cls} is a base of itself")
        entered.add(cls)
        rows, found = [*map(order, bases(cls)), bases(cls)], [cls]
        while rows := [row for row in rows if row]:
            head = next((row[0] for row in rows if not any(row[0] in other[1:] for other in rows)), None)
            if head is None:
                raise ValueError(f"the bases of {cls} have no order")
            found.append(head)
            rows = [row[row[0] == head:] for row in rows]
        return tuple(found)

    entered: set[str] = set()
    with contextlib.suppress(ValueError, RecursionError):
        return list(order(start))
    near = [start]
    for cls in near:
        near += [base for base in bases(cls) if base not in near]
    return near


def _broken(what: object) -> GraphBackendError:
    return GraphBackendError(f"pyright-langserver sent {what}", backend="pyright")


def _no_constant(text: str) -> None:
    raise ValueError(f"{text} is no JSON")


def _checked(message: Any) -> dict:
    """A JSON-RPC 2.0 message: a call, a result or an error, and exactly one of them. The types are compared
    as they are, because ``False == 0`` would make ``"id": false`` the answer to request 0."""
    if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or type(message.get("id", 0)) not in (int, str)
            or len({"method", "result", "error"} & message.keys()) != 1 or not isinstance(message.get("method", ""), str)):
        raise _broken(f"a message that is not JSON-RPC 2.0: {str(message)[:80]}")
    return message


def _locations(found: Any) -> list[dict]:
    """The locations in the answer to a definition request; anything else is an error of the server."""
    locations = [found] if isinstance(found, dict) else [] if found is None else found
    for location in locations if isinstance(locations, list) else [locations]:
        match location:
            case {"uri": str(), "range": {"start": {"line": line, "character": character},
                                          "end": {"line": last, "character": end}}}:
                if {*map(type, (line, character, last, end))} == {int} and min(line, character, end) >= 0 and (
                        (line, character) <= (last, end)):
                    continue
        raise _broken(f"something that is no location: {str(location)[:80]}")
    return locations


class _Server:
    """A language server on stdio. One thread writes and one reads, so the calling thread never waits longer
    than ``SILENCE_LIMIT``. Whatever ends the work, ``close`` leaves no process behind."""

    def __init__(self, binary: Path, root: Path, scratch: Path, deadline: float = math.inf):
        self.version, self._deadline = "", deadline
        (scratch / "site").mkdir()
        (scratch / "site" / "builtins.py").touch()
        interpreter = scratch / "python"
        interpreter.write_text(_INTERPRETER.format(python=shlex.quote(sys.executable), site=shlex.quote(str(scratch / "site"))),
                               encoding="utf-8")
        interpreter.chmod(0o755)
        self._settings = {"python": {"pythonPath": str(interpreter)},
                          "python.analysis": {"typeCheckingMode": "off", "diagnosticMode": "openFilesOnly"}}
        self._inbox: queue.Queue = queue.Queue()  # messages, then None or what was wrong with the output
        self._outbox: queue.Queue = queue.Queue()  # messages, then None
        self._open: set[str] = set()
        self._numbers = itertools.count()  # of the requests; none is used twice, so a late answer fits no later one
        # In a process group of its own: some installs of pyright are a script that starts the server.
        self._process = subprocess.Popen([str(binary), "--stdio"], cwd=scratch, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
                                         env={key: os.environ[key] for key in _SAFE_ENV_KEYS if key in os.environ})
        self._threads = [threading.Thread(target=work, daemon=True) for work in (self._read, self._write)]
        try:
            for thread in self._threads:
                thread.start()
            folder = {"uri": root.as_uri(), "name": root.name}
            [found] = self.ask("initialize", [{
                "processId": os.getpid(), "rootUri": folder["uri"], "workspaceFolders": [folder],
                "capabilities": {"workspace": {"configuration": True, "workspaceFolders": True}}}])
            if not isinstance(found, dict):
                raise _broken(f"no object as the result of initialize: {str(found)[:80]}")
            self.send(method="initialized", params={})
        except BaseException:
            self.close()
            raise

    def _read(self) -> None:
        end = None
        try:
            with self._process.stdout as stream:
                while True:
                    size = 0
                    while (header := stream.readline()).strip():
                        if header.lower().startswith(b"content-length:"):
                            size = int(header.split(b":")[1])
                    if not header:
                        break
                    self._inbox.put(json.loads(stream.read(size), parse_constant=_no_constant))
        except Exception as exc:  # any: the output is not ours, and ``ask`` raises what is put here
            end = exc
        self._inbox.put(end)

    def _write(self) -> None:
        with contextlib.suppress(OSError), self._process.stdin as stream:  # it ended; ``_read`` sees that too
            while (body := self._outbox.get()) is not None:
                stream.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
                stream.flush()

    def send(self, **message: Any) -> None:
        self._outbox.put(json.dumps({"jsonrpc": "2.0", **message}).encode())

    def ask(self, method: str, requests: list[dict]) -> list[Any]:
        """Send all requests, then return their results in the same order. An error for one of them is an error
        of the server: nothing it said is used."""
        asked = [(next(self._numbers), params) for params in requests]
        for number, params in asked:
            self.send(id=number, method=method, params=params)
        waiting, results = {number for number, _ in asked}, {}
        while waiting:
            if (left := self._deadline - time.monotonic()) <= 0:
                raise queue.Empty
            message = self._inbox.get(timeout=min(SILENCE_LIMIT, left))
            if message is None:
                raise EOFError
            if isinstance(message, Exception):
                raise _broken(f"output that is not JSON-RPC ({message})") from message
            match _checked(message):
                case {"method": "workspace/configuration", "id": number, "params": {"items": [*items]}}:
                    self.send(id=number, result=[self._settings.get(str(item.get("section")), {}) if isinstance(item, dict)
                                                 else {} for item in items])
                case {"method": _, "id": number}:  # a request that needs no real answer
                    self.send(id=number, result=None)
                case {"method": "window/logMessage", "params": {"message": str(text)}} if not self.version:
                    self.version = found[1] if (found := re.search(r"language server (\d\S*)", text)) else ""
                case {"method": _}:
                    pass
                case {"id": number, "result": found} if number in waiting:
                    waiting.remove(number)
                    results[number] = found
                case {"id": number, "error": error} if number in waiting:
                    raise _broken(f"an error for {method}: {str(error)[:80]}")
                case _:
                    raise _broken(f"an answer to nothing that was asked: {str(message)[:80]}")
        return [results[number] for number, _ in asked]

    def definitions(self, uri: str, text: bytes, positions: list[tuple[int, int]]) -> list[list[dict]]:
        """The locations that define the name at each (line, character) of a file, both counted from 0."""
        if uri not in self._open:
            self._open.add(uri)
            self.send(method="textDocument/didOpen", params={"textDocument": {
                "uri": uri, "languageId": "python", "version": 1, "text": text.decode("utf-8", "replace")}})
        return [_locations(found) for found in self.ask("textDocument/definition", [
            {"textDocument": {"uri": uri}, "position": {"line": line, "character": character}}
            for line, character in positions])]

    def _signal(self, number: int) -> None:
        with contextlib.suppress(OSError):  # nobody is left in the group
            os.killpg(self._process.pid, number)

    def close(self) -> None:
        """End the server and what it started, whatever state it is in, and wait until it is gone."""
        self.send(id=0, method="shutdown")
        self.send(method="exit")
        self._outbox.put(None)
        for number in (signal.SIGTERM, signal.SIGKILL):
            try:
                self._process.wait(timeout=CLOSE_LIMIT)
                break
            except subprocess.TimeoutExpired:
                self._signal(number)
        self._process.wait()
        self._signal(signal.SIGKILL)  # a process it started can outlive it and hold the pipes open
        for thread in self._threads:  # each closes its own pipe
            thread.join(CLOSE_LIMIT)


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
        self.only_in: dict[str, set[str]] = defaultdict(set)  # a file -> the names that no other file defines
        for name, files in self.files_of.items():
            if len(files) == 1:
                self.only_in[next(iter(files))].add(name)
        self.lines = {path: source.split(b"\n") for path, source in self.text.items()}
        self._paths = {unquote((root / path).as_uri()): path for path in self.text}  # servers quote differently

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
        rel, start = self._paths.get(unquote(location["uri"]), ""), location["range"]["start"]
        if start["line"] >= len(self.lines.get(rel, ())):
            return None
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


def _past_declarations(snapshot: GraphSnapshot, symbols: _Symbols,
                       answers: list[tuple[str, _Site, list[GraphNode]]]) -> list[tuple[str, _Site, list[GraphNode]]]:
    """An answer that is a declaration for the type checker alone becomes the member that runs: the first one with
    a body in the order in which Python looks through the base classes. Without one the answer stays."""
    read = cache(lambda path: _classes(symbols.text.get(path, b"")))
    checked = {path for path, source in symbols.text.items() if b"TYPE_CHECKING" in source}

    def is_declared(node: GraphNode) -> bool:
        return node.rel_path in checked and (node.name, node.span.start_line) in read(node.rel_path)[0]

    if not any(is_declared(node) for *_, targets in answers for node in targets):
        return answers
    told = {(path, site.line, site.character): targets for path, site, targets in answers if site.kind == "extends"}
    linked: dict[str, list[GraphNode]] = defaultdict(list)
    for edge in snapshot.edges:
        if edge.kind == "extends" and edge.target_key in snapshot.nodes:
            linked[edge.source_key].append(snapshot.nodes[edge.target_key])
    named: dict[tuple[str, str], list[GraphNode]] = defaultdict(list)
    for path, nodes in symbols.by_file.items():
        for node in nodes:
            if node.norm_kind != "module":
                named[path, node.norm_qname].append(node)

    @cache
    def bases(key: str) -> tuple[str, ...]:
        """The bases of a class that are in the graph, in the order written: pyright's answer; the base graph's
        where pyright has none; for a name it was not asked about, the class of that name above in the file."""
        cls = snapshot.nodes[key]
        written = read(cls.rel_path)[1].get((cls.name, cls.span.start_line), ())
        found = [told.get((cls.rel_path, line, column)) for _, line, column in written]
        taken = {key, *(targets[0].canonical_key for targets in found if targets)}
        for at, (dotted, *_) in enumerate(written):
            if found[at] is None:
                scope = cls.norm_qname.rpartition(".")[0]
                near = [node for name in (dotted, f"{scope}.{dotted}") for node in named.get((cls.rel_path, name), ())]
                found[at] = sorted((node for node in near if node.norm_kind == "class" and node.span.start_line < cls.span.start_line),
                                   key=lambda node: -node.span.start_line)
            elif not found[at]:
                found[at] = [node for node in linked[key] if node.name == dotted.rpartition(".")[2] and node.canonical_key not in taken]
        return tuple(dict.fromkeys(targets[0].canonical_key for targets in found if targets and targets[0].canonical_key != key))

    def runs(node: GraphNode) -> GraphNode:
        owner, _, name = node.norm_qname.rpartition(".")
        around = [cls for cls in named.get((node.rel_path, owner), ()) if cls.span.start_line <= node.span.start_line <= cls.span.end_line]
        order = [snapshot.nodes[key] for key in _mro(around[-1].canonical_key, bases)] if around else []
        bodies = (found for cls in order for found in reversed(named.get((cls.rel_path, f"{cls.norm_qname}.{name}"), ()))
                  if not is_declared(found))
        return next(bodies, node)

    return [(path, site, [runs(node) if is_declared(node) else node for node in targets]) for path, site, targets in answers]


def _merge(snapshot: GraphSnapshot, symbols: _Symbols,
           answers: list[tuple[str, _Site, list[GraphNode]]]) -> GraphSnapshot:
    """Answered places take pyright's targets; every other edge of the base graph stays, and says so. An edge the
    base graph has without a line gives way to pyright's edge for the same relation, which has them all."""
    answers = _past_declarations(snapshot, symbols, answers)
    told: dict[tuple[str, int, str], set[str]] = defaultdict(set)
    silent: set[tuple[str, int, str]] = set()  # a line can use one name twice, and only one be known
    for path, site, targets in answers:
        for line in site.lines:
            for name in {site.name, *(node.name for node in targets)}:
                told[path, line, name] |= {node.canonical_key for node in targets}
            if not targets:
                silent.add((path, line, site.name))

    edges, typed = [], {}  # typed: a relation -> the place in ``edges`` of the edge that takes its other lines
    known: dict[tuple[str, ...], set[int]] = defaultdict(set)  # a relation, or a pair of symbols -> its lines
    for edge in snapshot.edges:
        if edge.kind not in ("contains", "imports") and edge.line is not None and edge.target_key in snapshot.nodes:
            place = (edge.rel_path, edge.line, snapshot.nodes[edge.target_key].name)
            if edge.target_key in told.get(place, ()):
                edge = replace(edge, verification="typed")
                typed.setdefault((edge.source_key, edge.target_key, edge.kind), len(edges))
            elif told.get(place) and place not in silent:
                continue  # pyright names something else there
            known[edge.source_key, edge.target_key].add(edge.line)
            known[edge.source_key, edge.target_key, edge.kind].add(edge.line)
        edges.append(edge)
    uses: dict[tuple[str, str, str], tuple[str, set[int]]] = {}
    for path, site, targets in sorted(answers, key=lambda answer: answer[1].kind == "references"):
        source = symbols.at(path, site.line)
        for target in targets:
            kind = "instantiates" if site.kind == "calls" and target.norm_kind == "class" else site.kind
            if source is None or source is target:
                continue
            pair = source.canonical_key, target.canonical_key
            if site.line not in known[pair if kind == "references" else (*pair, kind)]:  # a call says more than a use
                known[pair].add(site.line)
                uses.setdefault((*pair, kind), (path, set()))[1].add(site.line)
    for relation, (path, lines) in uses.items():
        at = typed.get(relation)
        lines |= set(edges[at].all_lines) if at is not None else set()
        every = dict(line=min(lines), lines=tuple(sorted(lines)) if len(lines) > 1 else ())
        if at is not None:
            edges[at] = replace(edges[at], **every)
        else:
            edges.append(GraphEdge(*relation, provenance="pyright", rel_path=path, verification="typed", **every))

    def use_of(edge: GraphEdge) -> tuple[str, str, str]:  # a backend without lines calls a class where pyright sees an instance
        return edge.source_key, edge.target_key, "calls" if edge.kind == "instantiates" else edge.kind

    confirmed = {use_of(edge) for edge in edges if edge.verification == "typed"}
    return replace(snapshot, edges=[edge for edge in edges if edge.line is not None or use_of(edge) not in confirmed])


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
        return self._resolved(snapshot, repo_root)

    def automatic(self, snapshot: GraphSnapshot, repo_root: Path) -> GraphSnapshot:
        """``overlay`` where it has something to do and stays within ``AUTO_PLACES`` and ``AUTO_SECONDS``."""
        if not any(node.language == "python" for node in snapshot.nodes.values()):
            raise GraphBackendError(f"0 of the {len(snapshot.files):,} files in the graph are Python", backend=self.name)
        if reason := self.unavailable_reason():
            raise GraphBackendError(reason, backend=self.name)
        return self._resolved(snapshot, repo_root, AUTO_PLACES, AUTO_SECONDS)

    def _places(self, symbols: _Symbols, most: float, deadline: float) -> dict[str, list[_Site]]:
        places, count = {}, 0
        for path, source in sorted(symbols.text.items()):
            if time.monotonic() >= deadline:
                raise queue.Empty
            if sites := _sites(source, symbols.files_of.keys(), symbols.only_in.get(path, ())):
                places[path] = sites
                count += len(sites)
        if count > most:
            raise GraphBackendError(f"{count:,} places to ask, limit {most:,} (about {round((8 + count / 1000) / 60)} min)",
                                    backend=self.name)
        return places

    def _resolved(self, snapshot: GraphSnapshot, repo_root: Path, most: float = math.inf,
                  seconds: float = math.inf) -> GraphSnapshot:
        root, deadline = Path(repo_root).resolve(), time.monotonic() + seconds
        symbols, server = _Symbols(snapshot, root), None
        with tempfile.TemporaryDirectory(prefix="cbe-pyright-") as scratch:
            try:
                if not (places := self._places(symbols, most, deadline)):
                    return snapshot
                server = _Server(find_pyright_bin(self._explicit_bin), root, Path(scratch), deadline)
                answers = _resolve(server, symbols, places)
            except (OSError, EOFError, queue.Empty) as exc:
                why = (f"stopped early ({str(exc) or 'its output ended'})" if not isinstance(exc, queue.Empty)
                       else f"gave no answer for {SILENCE_LIMIT} s" if time.monotonic() < deadline
                       else f"was not done after {seconds:.0f} s, the limit in all")
                raise GraphBackendError(f"pyright-langserver {why}", backend=self.name) from exc
            finally:
                if server is not None:
                    server.close()
        return replace(_merge(snapshot, symbols, answers), overlay_versions={**snapshot.overlay_versions,
                                                                             self.name: server.version or "unknown"})
