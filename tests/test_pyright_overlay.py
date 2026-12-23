"""The optional pyright layer, against a stand-in language server that answers from a table."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from cbe import cli
from cbe.graph_backends import pyright_overlay
from cbe.graph_backends.canonical_key import RawSymbol, assign_canonical_keys
from cbe.graph_backends.pyright_overlay import PyrightOverlay
from cbe.graph_backends.schema import GraphBackendError, GraphEdge, GraphSnapshot

FILES = {
    "outcome.py": "class Outcome:\n    def assert_success(self):\n        pass\n",
    "run.py": "class ToxRunOutcome:\n    def assert_success(self):\n        pass\n",
    "app.py": "class Flask:\n    def route(self):\n        pass\n",
    "registry.py": "\n\nclass Registry:\n    pass\n",
    "test_it.py": ("from run import ToxRunOutcome as Result\n\n\n"
                   "def test_run(project):\n    é = '😀'; outcome = project.run(); outcome.assert_success()\n\n\n"
                   "def test_fixture(app):\n    app.route()\n\n\n"
                   "def test_new() -> Result:\n    return Result()\n"),
}
TEST = "test_it.py::function::"

#: Answers a definition request from ``answers.json``: {"file:line:name": [file, line, name]}.
SERVER = '''#!{python}
import json, sys
from pathlib import Path
from urllib.parse import unquote
here = Path(__file__).parent
answers, log, texts = json.loads((here / "answers.json").read_text()), (here / "log").open("a"), {{}}
def send(message):
    body = json.dumps(message).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\\r\\n\\r\\n" % len(body) + body); sys.stdout.buffer.flush()
while True:
    size = 0
    while (line := sys.stdin.buffer.readline()).strip():
        size = int(line.split(b":")[1])
    if not line:
        break
    message = json.loads(sys.stdin.buffer.read(size))
    method, params = message.get("method"), message.get("params")
    print(json.dumps(message), file=log, flush=True)
    if method == "initialize":
        root = params["rootUri"]
        send({{"id": 77, "method": "workspace/configuration", "params": {{"items": [{{"section": "python"}}]}}}})
        send({{"id": message["id"], "result": {{}}}})
    elif method == "textDocument/didOpen":
        texts[params["textDocument"]["uri"]] = params["textDocument"]["text"]
    elif method == "textDocument/definition":
        if "die" in answers:
            sys.exit(3)
        uri, at = params["textDocument"]["uri"], params["position"]
        rest = texts[uri].splitlines()[at["line"]].encode("utf-16-le")[2 * at["character"]:].decode("utf-16-le")
        name = "".join(c if c.isidentifier() else " " for c in rest).split(" ")[0]
        hit = answers.get("%s:%d:%s" % (uri[len(root) + 1:], at["line"] + 1, name))
        result = None
        if hit:
            text = (Path(unquote(root[7:])) / hit[0]).read_text().splitlines()[hit[1] - 1]
            start = text.index(hit[2])
            result = [{{"uri": root + "/" + hit[0], "range": {{"start": {{"line": hit[1] - 1, "character": start}},
                       "end": {{"line": hit[1] - 1, "character": start + len(hit[2])}}}}}}]
        send({{"id": message["id"], "result": result}})
    elif method == "exit":
        break
'''


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "my repo"
    root.mkdir()
    for name, text in FILES.items():
        (root / name).write_text(text, encoding="utf-8")
    return root


@pytest.fixture
def server(tmp_path: Path):
    def make(answers: dict) -> Path:
        home = tmp_path / "server"
        home.mkdir()
        (home / "answers.json").write_text(json.dumps(answers), encoding="utf-8")
        binary = home / "pyright-langserver"
        binary.write_text(SERVER.format(python=sys.executable), encoding="utf-8")
        binary.chmod(0o755)
        return binary
    return make


def _base(repo: Path) -> GraphSnapshot:
    """What a name-based graph says: both calls found, the first one on the wrong class."""
    rows = [("outcome.py", "class", "Outcome", "Outcome", 1, 3),
            ("outcome.py", "method", "assert_success", "Outcome.assert_success", 2, 3),
            ("run.py", "class", "ToxRunOutcome", "ToxRunOutcome", 1, 3),
            ("run.py", "method", "assert_success", "ToxRunOutcome.assert_success", 2, 3),
            ("app.py", "class", "Flask", "Flask", 1, 3), ("app.py", "method", "route", "Flask.route", 2, 3),
            ("registry.py", "class", "Registry", "Registry", 3, 4),
            ("test_it.py", "function", "test_run", "test_run", 4, 5),
            ("test_it.py", "function", "test_fixture", "test_fixture", 8, 9),
            ("test_it.py", "function", "test_new", "test_new", 12, 13)]
    nodes = assign_canonical_keys([RawSymbol(str(i), path, kind, name, qname, start, end, language="python")
                                   for i, (path, kind, name, qname, start, end) in enumerate(rows)], repo)
    call = dict(kind="calls", rel_path="test_it.py")
    return GraphSnapshot("stub", "1", str(repo), {n.canonical_key: n for n in nodes}, [
        GraphEdge(TEST + "test_run", "outcome.py::method::Outcome.assert_success", line=5, **call),
        GraphEdge(TEST + "test_fixture", "app.py::method::Flask.route", line=9, **call)])


def _calls(snapshot: GraphSnapshot, source: str) -> set[tuple[str, str]]:
    return {(edge.target_key, edge.kind) for edge in snapshot.edges if edge.source_key == TEST + source}


RUN = {"test_it.py:5:assert_success": ["run.py", 2, "assert_success"]}


def test_an_answer_replaces_the_base_edge_at_the_same_place(repo: Path, server) -> None:
    after = PyrightOverlay(server(RUN)).overlay(_base(repo), repo)
    assert _calls(after, "test_run") == {("run.py::method::ToxRunOutcome.assert_success", "calls")}
    added = next(edge for edge in after.edges if edge.provenance == "pyright")
    assert (added.rel_path, added.line) == ("test_it.py", 5)


def test_a_place_without_an_answer_keeps_the_base_edge(repo: Path, server) -> None:
    after = PyrightOverlay(server(RUN)).overlay(_base(repo), repo)
    assert _calls(after, "test_fixture") == {("app.py::method::Flask.route", "calls")}


def test_a_name_used_twice_on_a_line_keeps_the_base_edge_unless_both_are_known(
        repo: Path, server, monkeypatch) -> None:
    text = FILES["test_it.py"].replace("outcome.assert_success()", "outcome.assert_success(); project.assert_success")
    (repo / "test_it.py").write_text(text, encoding="utf-8")
    real, seen = pyright_overlay._Symbols.defined_at, []

    def first_only(self, location):
        seen.append(location)
        return real(self, location) if len(seen) == 1 else None
    monkeypatch.setattr(pyright_overlay._Symbols, "defined_at", first_only)
    after = PyrightOverlay(server(RUN)).overlay(_base(repo), repo)
    assert {target.split("::")[0] for target, _ in _calls(after, "test_run")} == {"outcome.py", "run.py"}


def test_a_class_used_through_an_import_alias(repo: Path, server) -> None:
    after = PyrightOverlay(server({"test_it.py:13:Result": ["run.py", 1, "ToxRunOutcome"]})).overlay(_base(repo), repo)
    assert _calls(after, "test_new") == {("run.py::class::ToxRunOutcome", "instantiates")}


def test_an_answer_that_is_an_alias_in_a_class_is_followed_to_the_class(repo: Path, server) -> None:
    """``registry.Flask()`` where the class body says ``Flask: TypeAlias = Flask``: an attribute is no symbol."""
    (repo / "registry.py").write_text("from app import Flask\n\nclass Registry:\n    Flask: Alias = Flask  # é\n",
                                      encoding="utf-8")
    (repo / "test_it.py").write_text(FILES["test_it.py"].replace("return Result()", "return registry.Flask()"),
                                     encoding="utf-8")
    after = PyrightOverlay(server({"test_it.py:13:Flask": ["registry.py", 4, "Flask"],
                                   "registry.py:4:Flask": ["app.py", 1, "Flask"]})).overlay(_base(repo), repo)
    assert _calls(after, "test_new") == {("app.py::class::Flask", "instantiates")}


def test_the_repository_is_only_read(repo: Path, server) -> None:
    def state() -> dict[str, str]:
        return {str(p.relative_to(repo)): hashlib.sha256(p.read_bytes()).hexdigest() for p in repo.rglob("*")}
    before = state()
    binary = server(RUN)
    PyrightOverlay(binary).overlay(_base(repo), repo)
    assert state() == before
    settings = next(m for m in map(json.loads, (binary.parent / "log").read_text().splitlines()) if m.get("id") == 77)
    interpreter = Path(settings["result"][0]["pythonPath"])
    assert repo not in interpreter.parents and not interpreter.exists()


def test_a_file_that_a_link_replaced_is_not_sent_to_the_server(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "outside.py").write_text("SECRET = 1\n", encoding="utf-8")
    (repo / "app.py").unlink()
    (repo / "app.py").symlink_to(tmp_path / "outside.py")
    assert set(pyright_overlay._Symbols(_base(repo), repo).text) == set(FILES) - {"app.py"}


def test_a_server_that_dies_is_an_error_the_registry_turns_into_a_diagnostic(repo: Path, server) -> None:
    binary = server({"die": 1})
    with pytest.raises(GraphBackendError, match="pyright-langserver stopped early"):
        PyrightOverlay(binary).overlay(_base(repo), repo)


def _build(repo: Path, tmp_path: Path, capsys, *more: str) -> tuple[int, dict, dict, str]:
    out = tmp_path / "graph.json"
    code = cli.main(["graph", "build", str(repo), "--output", str(out), "--backend", "ast", *more])
    printed = capsys.readouterr()
    return code, json.loads(printed.out), json.loads(out.read_text()), printed.err


def test_build_applies_the_overlay(repo: Path, tmp_path: Path, server, capsys) -> None:
    code, printed, graph, err = _build(repo, tmp_path, capsys, "--overlay", "pyright", "--pyright-bin", str(server(RUN)))
    assert (code, err, printed["backend"]["overlay_sources"]) == (0, "", ["pyright"])
    assert [e["target"] for e in graph["edges"] if e["provenance"] == "pyright"] == [
        "run.py::method::ToxRunOutcome.assert_success"]


def test_build_without_the_option_never_looks_for_pyright(repo: Path, tmp_path: Path, monkeypatch, capsys) -> None:
    def refuse(*_args, **_kwargs):
        raise AssertionError("pyright was looked for")
    monkeypatch.setattr(pyright_overlay, "find_pyright_bin", refuse)
    code, printed, _, _ = _build(repo, tmp_path, capsys)
    assert code == 0 and printed["backend"]["overlay_sources"] == []


@pytest.mark.parametrize("case, told", [("missing", "pyright-langserver was not found; install it with `npm install"),
                                        ("no node", "needs Node.js, and there is no `node` on PATH"),
                                        ("dies", "pyright-langserver stopped early")])
def test_an_overlay_that_cannot_run_is_said_and_the_base_graph_is_written(
        repo: Path, tmp_path: Path, monkeypatch, capsys, server, case: str, told: str) -> None:
    binary = server({"die": 1})
    if case == "missing":
        binary = tmp_path / "nowhere"
    elif case == "no node":
        binary.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        monkeypatch.setenv("PATH", "")
    code, printed, graph, err = _build(repo, tmp_path, capsys, "--overlay", "pyright", "--pyright-bin", str(binary))
    assert code == 0 and graph["nodes"] and printed["backend"]["overlay_sources"] == []
    assert err.startswith("cbe: warning: the graph was built without the pyright overlay: ") and told in err


def test_setup_reports_the_overlay(tmp_path: Path, server, capsys) -> None:
    for binary, available in ((server({}), True), (tmp_path / "nowhere", False)):
        cli.main(["graph", "setup", "--pyright-bin", str(binary)])
        row = json.loads(capsys.readouterr().out)["overlays"]["pyright"]
        assert row["available"] is available and ("npm install" in row.get("reason", "")) is not available


@pytest.mark.parametrize("name", ["dir$(touch PWNED)", "dir`touch PWNED`", "$HOME", "a \"b\" 'c' {d}"])
def test_the_interpreter_takes_paths_as_they_are(tmp_path, monkeypatch, name) -> None:
    """The paths go into a shell script: nothing in them may be run or expanded."""
    home = tmp_path / name
    (home / "scratch").mkdir(parents=True)
    python = home / "python"
    python.symlink_to(sys.executable)
    monkeypatch.setattr(pyright_overlay.sys, "executable", str(python))

    class Started(Exception):
        pass

    def popen(command, **kwargs):
        raise Started
    monkeypatch.setattr(pyright_overlay.subprocess, "Popen", popen)
    with pytest.raises(Started):
        pyright_overlay._Server(tmp_path / "server", tmp_path, home / "scratch")
    monkeypatch.undo()
    asked = subprocess.run([str(home / "scratch/python"), "-I", "-c", "import json, sys; print(json.dumps(sys.path))"],
                           cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    assert not list(tmp_path.rglob("PWNED"))
    assert asked.returncode == 0 and str(home / "scratch/site") in json.loads(asked.stdout)


def test_windows_is_said_to_be_unsupported(server, monkeypatch) -> None:
    monkeypatch.setattr(pyright_overlay.sys, "platform", "win32")
    assert "Linux and macOS" in PyrightOverlay(server({})).unavailable_reason()
