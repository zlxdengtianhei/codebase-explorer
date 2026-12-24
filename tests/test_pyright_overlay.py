"""The optional pyright layer, against a stand-in language server that answers from a table."""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cbe import cli, host_run, records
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
import json, os, signal, subprocess, sys, time
from pathlib import Path
from urllib.parse import unquote
here = Path(__file__).parent
answers, log, texts = json.loads((here / "answers.json").read_text()), (here / "log").open("a"), {{}}
def send(message):
    body = json.dumps({{"jsonrpc": "2.0", **message}} if isinstance(message, dict) else message).encode()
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
    if method and method == answers.get("at"):
        (here / "pids").write_text(json.dumps([os.getpid(), *([subprocess.Popen(["sleep", "60"]).pid] if "child" in answers else [])]))
        if "raw" in answers:
            sys.stdout.buffer.write(answers["raw"].encode()); sys.stdout.buffer.flush()
        elif "say" in answers:
            send(answers["say"])
        elif "reply" in answers:
            send({{"id": message["id"], "result": answers["reply"]}})
            continue
        elif "answer" in answers:  # the right shape, with some fields changed, left out or sent twice
            answer = {{"jsonrpc": "2.0", "id": message["id"], "result": answers["place"], **answers["answer"]}}
            for _ in range(answers.get("times", 1)):
                body = json.dumps({{key: value for key, value in answer.items() if value != "left out"}}).encode()
                sys.stdout.buffer.write(b"Content-Length: %d\\r\\n\\r\\n" % len(body) + body); sys.stdout.buffer.flush()
            continue
        if "exit" in answers:
            sys.exit(3)
        signal.signal(signal.SIGTERM, signal.SIG_IGN) if "stubborn" in answers else None
        time.sleep(60)
    if method == "initialize":
        root = params["rootUri"]
        send({{"method": "window/logMessage", "params": {{"type": 3, "message": "Pyright language server 9.8.7 starting"}}}})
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


def test_no_overlay_never_looks_for_pyright(repo: Path, tmp_path: Path, monkeypatch, capsys) -> None:
    def refuse(*_args, **_kwargs):
        raise AssertionError("pyright was looked for")
    monkeypatch.setattr(pyright_overlay, "find_pyright_bin", refuse)
    code, printed, _, err = _build(repo, tmp_path, capsys, "--no-overlay")
    assert (code, err, printed["backend"]["overlay_sources"]) == (0, "", [])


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


def _gone(pid: int) -> bool:
    """No process of that number, and no zombie either; a killed grandchild is reaped by init a moment later."""
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def short(monkeypatch) -> list[subprocess.Popen]:
    """Short limits, and every server the layer starts."""
    monkeypatch.setattr(pyright_overlay, "SILENCE_LIMIT", 1)
    monkeypatch.setattr(pyright_overlay, "CLOSE_LIMIT", 0.3, raising=False)
    started, real = [], subprocess.Popen

    def popen(command, *args, **kwargs):
        process = real(command, *args, **kwargs)
        if "--stdio" in command:
            started.append(process)
        return process
    monkeypatch.setattr(pyright_overlay.subprocess, "Popen", popen)
    return started


STAGES = ["initialize", "textDocument/definition"]


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("how", [{}, {"stubborn": 1}, {"child": 1}, {"exit": 1}, {"exit": 1, "child": 1}],
                         ids=lambda how: "+".join(how) or "hangs")
def test_no_process_outlives_a_server_that_hangs_or_dies(repo, tmp_path, server, short, capsys, stage, how) -> None:
    binary = server({"at": stage, **how})
    code, _, graph, err = _build(repo, tmp_path, capsys, "--overlay", "pyright", "--pyright-bin", str(binary))
    pids = json.loads((binary.parent / "pids").read_text())
    assert [process.pid for process in short] == pids[:1] and short[0].returncode is not None
    assert all(map(_gone, pids)) and short[0].stdin.closed and short[0].stdout.closed
    assert code == 0 and graph["nodes"] and [row["code"] for row in graph["diagnostics"]] == ["overlay_failed"]
    # a child keeps the output open, so the end of the server shows as silence
    assert ("stopped early" if how == {"exit": 1} else "gave no answer for 1 s") in err


def test_a_server_that_stops_reading_is_ended_too(repo, tmp_path, server, short, capsys) -> None:
    """A file larger than the pipe: what is sent would wait for ever for somebody to read it."""
    (repo / "test_it.py").write_text(FILES["test_it.py"] + "# " + "x" * 2_000_000, encoding="utf-8")
    binary = server({"at": "initialized"})
    code, _, graph, err = _build(repo, tmp_path, capsys, "--overlay", "pyright", "--pyright-bin", str(binary))
    assert code == 0 and graph["nodes"] and "gave no answer for 1 s" in err and _gone(short[0].pid)


def test_an_interrupt_ends_the_server(repo, server, short, monkeypatch) -> None:
    def interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(pyright_overlay._Server, "ask", interrupt)
    with pytest.raises(KeyboardInterrupt):
        PyrightOverlay(server(RUN)).overlay(_base(repo), repo)
    assert _gone(short[0].pid)


SAID = [{"say": {"result_without_id": 1}}, {"say": {"id": None, "error": {"code": -32700}}}, {"say": {"id": 99}},
        {"say": {"id": [0]}}, {"say": [1, 2]}, {"say": "text"}, {"say": 5}, {"raw": "garbage\r\n\r\n"},
        {"raw": "Content-Length: 4\r\n\r\n{{{{"}, {"raw": "Content-Length: many\r\n\r\n{}"},
        {"raw": "Content-Length: 99999999999999999999\r\n\r\n{}"},
        *({"raw": f"Content-Length: {len(body)}\r\n\r\n{body}"} for body in (
            '{"jsonrpc": "2.0", "method": "x", "params": %s}' % number for number in ("NaN", "Infinity", "-Infinity")))]


def _place(uri: str, line: object = 0, character: object = 4, end: object = None) -> dict:
    return {"uri": uri, "range": {"start": {"line": line, "character": character},
                                  "end": end or {"line": 9, "character": 9}}}


LOCATED = [{"reply": value} for value in (
    5, "x", [5], [{"uri": 1}], {"uri": "file:///x"}, [_place("file:///x", -1)], [_place("file:///x", "1")],
    _place("file:///x", False), _place("file:///x", 0, True), _place("file:///x", 0.0),
    _place("file:///x", 1, 4, {"line": 0, "character": 9}), _place("file:///x", 1, 4, {"line": 1}),
    {"uri": "file:///x", "range": {"start": {"line": 1, "character": 4}}})]


@pytest.mark.parametrize("stage, how", [*((stage, how) for stage in STAGES for how in SAID), *((STAGES[1], how) for how in LOCATED)])
def test_an_answer_that_breaks_the_protocol_leaves_the_base_graph(repo, tmp_path, server, short, capsys, stage, how) -> None:
    binary = server({"at": stage, **how})
    code, printed, graph, err = _build(repo, tmp_path, capsys, "--overlay", "pyright", "--pyright-bin", str(binary))
    assert code == 0 and graph["nodes"] and printed["backend"]["overlay_sources"] == []
    assert "the graph was built without the pyright overlay: pyright-langserver sent " in err and _gone(short[0].pid)


@pytest.fixture
def two_uses(tmp_path: Path) -> Path:
    """Two files that each use one function of ``foo.py``, and a function that nothing calls."""
    root = tmp_path / "repo"
    root.mkdir()
    for name, text in {"foo.py": "def amount_due(value):\n    return value * 7\n\n\ndef amount_paid():\n    return 0\n",
                       "bar.py": "from foo import amount_due\n\n\ndef pay():\n    return amount_due(3)\n",
                       "baz.py": "from foo import amount_paid\n\n\ndef check():\n    return amount_paid()\n",
                       "other.py": "def wrong_place():\n    return False\n"}.items():
        (root / name).write_text(text, encoding="utf-8")
    return root


def _with_answer(repo: Path, tmp_path: Path, server, capsys, stage: str, **how) -> tuple:
    """The graph without the overlay, then with a server that gives ``how`` as its answer at ``stage``."""
    _, _, base, _ = _build(repo, tmp_path, capsys, "--no-overlay")
    place = {} if stage == "initialize" else _place((repo / "other.py").as_uri(), end={"line": 0, "character": 15})
    binary = server({"at": stage, "place": place, "child": 1, **how})
    code, printed, graph, err = _build(repo, tmp_path, capsys, "--overlay", "pyright", "--pyright-bin", str(binary))
    assert all(map(_gone, json.loads((binary.parent / "pids").read_text())))
    return base, graph, code, printed["backend"]["overlay_sources"], err


BROKEN = {
    "id is false": {"id": False}, "id is true": {"id": True}, "id is 0.0": {"id": 0.0}, "id is text": {"id": "0"},
    "id is null": {"id": None}, "id is missing": {"id": "left out"},
    "result and error": {"error": {"code": -32603, "message": "internal error"}}, "result and a null error": {"error": None},
    "another version": {"jsonrpc": "invalid"}, "version as a number": {"jsonrpc": 2.0}, "no version": {"jsonrpc": "left out"},
    "no result and no error": {"result": "left out"},
    "an error": {"result": "left out", "error": {"code": -32600, "message": "bad"}}}


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("answer", BROKEN.values(), ids=BROKEN)
def test_an_answer_that_is_no_json_rpc_response_changes_no_edge(two_uses, tmp_path, server, short, capsys, stage, answer) -> None:
    """Each answer names a function that nothing calls; taken for true, it would be an edge of confidence 1.0."""
    base, graph, code, overlays, err = _with_answer(two_uses, tmp_path, server, capsys, stage, answer=answer)
    assert (graph["nodes"], graph["edges"]) == (base["nodes"], base["edges"])
    assert code == 0 and overlays == [] and [row["code"] for row in graph["diagnostics"]][-1] == "overlay_failed"
    assert "the graph was built without the pyright overlay: pyright-langserver sent " in err


def test_the_same_answer_in_the_right_form_is_taken(two_uses, tmp_path, server, short, capsys) -> None:
    _, graph, code, overlays, err = _with_answer(two_uses, tmp_path, server, capsys, STAGES[1], answer={})
    assert (code, overlays, err) == (0, ["pyright"], "")
    assert {(e["source"], e["target"]) for e in graph["edges"] if e["provenance"] == "pyright"} == {
        ("bar.py::function::pay", "other.py::function::wrong_place"),
        ("baz.py::function::check", "other.py::function::wrong_place")}


def test_an_answer_sent_twice_is_not_taken_for_the_answer_about_the_next_file(two_uses, tmp_path, server, short, capsys) -> None:
    base, graph, code, overlays, err = _with_answer(two_uses, tmp_path, server, capsys, STAGES[1], answer={}, times=2)
    assert graph["edges"] == base["edges"] and code == 0 and overlays == [] and "to nothing that was asked" in err


@pytest.mark.parametrize("result", [None, [], 5, "x"])
def test_an_initialize_result_that_is_no_object_leaves_the_base_graph(two_uses, tmp_path, server, short, capsys, result) -> None:
    base, graph, code, overlays, err = _with_answer(two_uses, tmp_path, server, capsys, "initialize", answer={"result": result})
    assert graph["edges"] == base["edges"] and code == 0 and overlays == [] and "pyright-langserver sent " in err


@pytest.mark.parametrize("notice", [{"jsonrpc": "1.0", "method": "window/logMessage"}, {"method": 5},
                                    {"method": "x", "id": False}, {"method": "x", "id": 1, "result": None}])
def test_a_request_or_notice_of_the_server_is_checked_too(repo, tmp_path, server, short, capsys, notice) -> None:
    binary = server({"at": STAGES[1], "say": notice})
    code, printed, _, err = _build(repo, tmp_path, capsys, "--overlay", "pyright", "--pyright-bin", str(binary))
    assert code == 0 and printed["backend"]["overlay_sources"] == [] and "pyright-langserver sent " in err


def test_a_place_past_the_end_of_its_file_is_no_symbol(repo) -> None:
    symbols = pyright_overlay._Symbols(_base(repo), repo)
    for line, character in ((999, 0), (0, 999)):
        place = {"uri": (repo / "app.py").as_uri(), "range": {"start": {"line": line, "character": character}}}
        assert symbols.defined_at(place) is None and symbols.alias_at(place) is None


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


@pytest.mark.parametrize("uri", ["file://[", "https://evil/app.py", "file://host/app.py", "file:///app.py?y", "file://[/app.py"])
def test_a_place_outside_the_files_of_the_graph_is_no_symbol(repo, uri) -> None:
    symbols = pyright_overlay._Symbols(_base(repo), repo)
    assert symbols.defined_at(_place(uri, 0, 6)) is None and symbols.alias_at(_place(uri, 0, 6)) is None


def test_a_place_is_found_however_the_server_quotes_the_path(tmp_path) -> None:
    root = tmp_path / "a #b (中文) 100%41@c+d"
    root.mkdir()
    for name, text in FILES.items():
        (root / name).write_text(text, encoding="utf-8")
    symbols, uri = pyright_overlay._Symbols(_base(root), root), (root / "app.py").as_uri()
    for said in (uri, uri.replace("@", "%40").replace("+", "%2B").replace("(", "%28")):
        assert symbols.defined_at(_place(said, 0, 6)).name == "Flask"


# ---- a declaration for the type checker alone stands for the member that runs
STUBBED = {
    "base.py": "class Root:\n    def units(self):\n        return 0\n\n\nclass Plain(Root):\n    def units(self):\n        return 1\n",
    "other.py": "class Other:\n    def units(self):\n        return 2\n",
    "quantity.py": ("from typing import TYPE_CHECKING\nfrom base import Plain\nfrom other import Other\n\n\n"
                    "class Mixed(Plain):\n    pass\n\n\nclass Quantity(Mixed, Other):\n    if TYPE_CHECKING:\n\n"
                    "        @property\n        def units(self) -> int: ...\n"),
    "test_it.py": "def test_units(q):\n    q.units\n\n\ndef test_other(q):\n    q.units\n"}


def _stubbed(root: Path, files: dict[str, str], mixed: str = "Mixed") -> GraphSnapshot:
    root.mkdir()
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    quantity = files["quantity.py"].split("\n")
    start = next(i for i, line in enumerate(quantity, 1) if "@property" in line)
    rows = [("base.py", "class", "Root", "Root", 1, 3), ("base.py", "method", "units", "Root.units", 2, 3),
            ("base.py", "class", "Plain", "Plain", 6, 8), ("base.py", "method", "units", "Plain.units", 7, 8),
            ("other.py", "class", "Other", "Other", 1, 3), ("other.py", "method", "units", "Other.units", 2, 3),
            ("quantity.py", "class", mixed, mixed, 6, 7), ("quantity.py", "class", "Quantity", "Quantity", 10, len(quantity) - 1),
            ("quantity.py", "method", "units", "Quantity.units", start, start + 1),
            ("test_it.py", "function", "test_units", "test_units", 1, 2), ("test_it.py", "function", "test_other", "test_other", 5, 6)]
    nodes = assign_canonical_keys([RawSymbol(str(i), path, kind, name, qname, first, last, language="python")
                                   for i, (path, kind, name, qname, first, last) in enumerate(rows)], root)
    extends = dict(kind="extends", rel_path="quantity.py")
    return GraphSnapshot("stub", "1", str(root), {n.canonical_key: n for n in nodes}, [
        GraphEdge("quantity.py::class::Quantity", f"quantity.py::class::{mixed}", line=10, **extends),
        GraphEdge("base.py::class::Plain", "base.py::class::Root", line=6, kind="extends", rel_path="base.py"),
        GraphEdge(TEST + "test_other", "quantity.py::method::Quantity.units", kind="references", rel_path="test_it.py", line=6)])


def _stub_answers(files: dict[str, str]) -> dict:
    lines = files["quantity.py"].split("\n")
    at = ["quantity.py", next(i for i, line in enumerate(lines, 1) if "def units(self) -> int: ..." in line), "units"]
    return {"test_it.py:2:units": at, "test_it.py:6:units": at,
            "quantity.py:6:Plain": ["base.py", 6, "Plain"], "quantity.py:10:Other": ["other.py", 1, "Other"]}


@pytest.mark.parametrize("bases, runs", [("Mixed, Other", "base.py::method::Plain.units"), ("Other, Mixed", "other.py::method::Other.units"),
                                         ("Other, Quant", "other.py::method::Other.units")])
def test_a_declaration_for_the_type_checker_stands_for_the_member_that_runs(tmp_path, server, bases, runs) -> None:
    """The nearest body in the order Python looks: neither the other base nor what the found one overrides."""
    mixed = "Quant" if "Quant" in bases else "Mixed"  # its name is also the start of ``Quantity``
    root, files = tmp_path / "repo", {**STUBBED, "quantity.py": STUBBED["quantity.py"].replace("Mixed, Other", bases).replace("Mixed", mixed)}
    after = PyrightOverlay(server(_stub_answers(files))).overlay(_stubbed(root, files, mixed), root)
    for test in ("test_units", "test_other"):  # the base graph had linked the second to the declaration
        assert _calls(after, test) == {(runs, "references")}


@pytest.mark.parametrize("change", ["no body anywhere", "a body beside it", "an else branch"])
def test_a_declaration_that_nothing_stands_behind_keeps_its_edge(tmp_path, server, change) -> None:
    files = dict(STUBBED)
    if change == "no body anywhere":
        for name in ("base.py", "other.py"):
            files[name] = files[name].replace("def units", "def other")
    elif change == "a body beside it":
        files["quantity.py"] = files["quantity.py"].replace("-> int: ...", "-> int: ... ; return 5").replace("... ; ", "")
    else:
        files["quantity.py"] += "    else:\n        units = property(lambda self: 7)\n"
    root = tmp_path / "repo"
    snapshot = _stubbed(root, files)
    if change == "no body anywhere":
        snapshot.nodes = {key: node for key, node in snapshot.nodes.items() if node.name != "units" or "Quantity" in key}
    answers = _stub_answers(STUBBED)
    after = PyrightOverlay(server(answers)).overlay(snapshot, root)
    assert _calls(after, "test_units") == {("quantity.py::method::Quantity.units", "references")}


def _runs(tmp_path: Path, server, files: dict[str, str], answers: dict, backend: str = "ast") -> set[tuple[str, str]]:
    """What ``q.run()`` in ``user.py`` calls in the graph that `cbe graph build` writes."""
    root = tmp_path / "repo"
    root.mkdir()
    for name, text in {**files, "user.py": "from sub import Sub\n\n\ndef use(q: Sub):\n    return q.run()\n"}.items():
        (root / name).write_text(text, encoding="utf-8")
    line = next(i for i, text in enumerate(files["sub.py"].split("\n"), 1) if "def run(self) -> int: ..." in text)
    binary = server({**answers, "user.py:5:run": ["sub.py", line, "run"]})
    assert cli.main(["graph", "build", str(root), "--output", str(tmp_path / "g.json"), "--backend", backend, "--pyright-bin", str(binary)]) == 0
    return {(edge["target"], edge["verification"]) for edge in json.loads((tmp_path / "g.json").read_text())["edges"]
            if edge["source"] == "user.py::function::use" and edge["relation"] == "calls"}


STUB = "    if TYPE_CHECKING:\n        def run(self) -> int: ...\n"
BODY = "    def run(self):\n        return 1\n"
OTHER = {"other.py": f"class Other:\n{BODY}\n\nclass BaseMixin:\n    pass\n"}


@pytest.mark.parametrize("sub, answers, runs", [
    # A(X, Y) and B(X) share X: Python looks into B before Y
    (f"class X: pass\nclass Y:\n{BODY}class A(X, Y): pass\nclass B(X):\n{BODY}class Sub(A, B):\n{STUB}", {}, "sub.py::method::B.run"),
    # the name of a base inside the name of the class, and at the start of the name of another base
    (f"class S:\n{BODY}class Sub(Other, S):\n{STUB}", {"Other": 1}, "other.py::method::Other.run"),
    (f"class Base:\n{BODY}class Sub(BaseMixin, Base):\n{STUB}", {"BaseMixin": 6}, "sub.py::method::Base.run"),
    # bases on lines of their own, with type arguments, a dotted name, a decorator and wide characters before them
    (f"class Late:\n{BODY}@final\nclass Sub(\n    Generic['😀é'], other.Other[int],\n    Late, metaclass=Meta):\n{STUB}", {"Other": 1},
     "other.py::method::Other.run"),
    # a class outside the graph with the name of a class of this file is not that class
    (f"class Client:\n{BODY}class Last:\n{BODY}class Sub(httpx.Client, Last):\n{STUB}", {}, "sub.py::method::Last.run"),
    # the class a name means is the one above it, and in the class around it
    (f"class Outer:\n    class Base:\n        def run(self):\n            return 1\nclass Sub(Outer.Base):\n{STUB}", {}, "sub.py::method::Outer.Base.run"),
    (f"class Sub(Missing):\n{STUB}", {}, "sub.py::method::Sub.run"),
], ids=["shared base", "base in the class name", "base starts another base", "several lines", "outside the graph", "nested", "no base known"])
def test_the_member_that_runs_is_the_one_python_finds(tmp_path, server, sub, answers, runs) -> None:
    text = "from typing import TYPE_CHECKING, Generic, final\nimport httpx, other\nfrom other import Other, BaseMixin\n" + sub
    asked = {f"sub.py:{n}:{name}": ["other.py", at, name] for name, at in answers.items()
             for n, line in enumerate(text.split("\n"), 1) if name in line and n > 3}
    assert _runs(tmp_path, server, {**OTHER, "sub.py": text}, asked) == {(runs, "typed")}


def test_the_order_of_bases_is_that_of_python() -> None:
    """Random class hierarchies, among them ones Python refuses; those still give every class once."""
    draw, refused = random.Random(460), 0
    for _ in range(400):
        table: dict[str, tuple[str, ...]] = {}
        made: dict[str, type] = {}
        for number in range(8):
            name = f"C{number}"
            table[name] = tuple(draw.sample(sorted(table), min(len(table), draw.randint(0, 3))))
            try:
                made[name] = type(name, tuple(made[base] for base in table[name]), {})
            except (TypeError, KeyError):  # no consistent order, or a base that has none
                refused += 1
        for name in table:
            found = pyright_overlay._mro(name, table.__getitem__)
            assert found[0] == name and len(found) == len(set(found))
            if name in made:
                assert found == [cls.__name__ for cls in made[name].__mro__[:-1]]
    assert refused > 50
    ring = {"a": ("b", "c"), "b": ("a",), "c": ()}
    assert pyright_overlay._mro("a", ring.__getitem__) == ["a", "b", "c"]


# ---- what an edge says about itself
def _twice(repo: Path, body: str) -> GraphSnapshot:
    text = "def test_run(project):\n" + "".join(f"    {line}\n" for line in body.split("; "))
    (repo / "test_it.py").write_text(text, encoding="utf-8")
    base = _base(repo)
    nodes = {key: node for key, node in base.nodes.items() if not key.startswith("test_it")}
    [test] = assign_canonical_keys([RawSymbol("t", "test_it.py", "function", "test_run", "test_run", 1, len(body.split("; ")) + 1,
                                              language="python")], repo)
    return GraphSnapshot("stub", "1", str(repo), {**nodes, test.canonical_key: test}, [])


ROUTE, FLASK = "app.py::method::Flask.route", "app.py::class::Flask"


def test_every_line_of_a_repeated_use_is_kept(repo, server) -> None:
    snapshot = _twice(repo, "a.route(); a.route(); pass; a.route()")
    after = PyrightOverlay(server({f"test_it.py:{n}:route": ["app.py", 2, "route"] for n in (2, 3, 5)})).overlay(snapshot, repo)
    [edge] = after.edges
    assert (edge.line, edge.lines, edge.verification) == (2, (2, 3, 5), "typed")
    row = edge.to_dict()
    assert (row["line"], row["lines"], row["verification"], row["relation"]) == (2, [2, 3, 5], "typed", "calls")
    assert GraphEdge.from_dict(json.loads(json.dumps(row))) == edge


def test_a_confirmed_base_edge_is_typed_gets_the_other_lines_and_one_without_an_answer_stays_by_name(repo, server) -> None:
    snapshot = _twice(repo, "a.route(); a.route(); b.assert_success()")
    call = dict(source_key=TEST + "test_run", kind="calls", rel_path="test_it.py")
    snapshot.edges = [GraphEdge(target_key=ROUTE, line=2, **call),
                      GraphEdge(target_key="run.py::method::ToxRunOutcome.assert_success", line=4, **call)]
    after = PyrightOverlay(server({f"test_it.py:{n}:route": ["app.py", 2, "route"] for n in (2, 3)})).overlay(snapshot, repo)
    assert [(e.target_key, e.provenance, e.verification, e.all_lines) for e in after.edges] == [
        (ROUTE, "extracted", "typed", (2, 3)), ("run.py::method::ToxRunOutcome.assert_success", "extracted", "name", (4,))]


def test_a_base_edge_without_a_line_gives_way_to_the_confirmed_one(repo, server) -> None:
    snapshot = _twice(repo, "a.route(); a.route(); Flask(); b.assert_success()")
    call = dict(source_key=TEST + "test_run", kind="calls", rel_path="test_it.py")
    other = "run.py::method::ToxRunOutcome.assert_success"
    snapshot.edges = [GraphEdge(target_key=target, **call) for target in (ROUTE, FLASK, other)]
    answers = {**{f"test_it.py:{n}:route": ["app.py", 2, "route"] for n in (2, 3)}, "test_it.py:4:Flask": ["app.py", 1, "Flask"]}
    after = PyrightOverlay(server(answers)).overlay(snapshot, repo)
    assert {(e.target_key, e.kind, e.verification, e.all_lines) for e in after.edges} == {
        (ROUTE, "calls", "typed", (2, 3)), (FLASK, "instantiates", "typed", (4,)), (other, "calls", "name", ())}


@pytest.mark.parametrize("rows, state, lines", [
    ([([4, 5], "typed"), (None, "name")], "typed", [4, 5]),   # a row without a line adds no place
    ([([4, 5], "typed"), ([5], "name")], "typed", [4, 5]),    # the place is confirmed
    ([([4], "typed"), ([5], "name")], "name", [4, 5]),        # one place is not
    ([(None, "name"), (None, "name")], "name", None),
    ([([4], None), ([5], "name")], "name", [4, 5]),
])
def test_rows_of_one_relation_are_typed_when_every_place_is(rows, state, lines) -> None:
    for first, second in (rows, rows[::-1]):
        earlier, row = ({key: value for key, value in (("line", at and at[0]), ("lines", at), ("verification", said)) if value}
                        for at, said in (first, second))
        records._join_places(row, earlier)
        assert (row["verification"], row.get("lines")) == (state, lines)


def test_a_call_confirmed_on_every_line_has_no_mark_with_the_built_in_backend(tmp_path, server, capsys) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "lib.py").write_text("def load():\n    return 1\n")
    (repo / "use.py").write_text("from lib import load\n\n\ndef go():\n" + "    load()\n" * 5)
    code, _, graph, _ = _build(repo, tmp_path, capsys, "--pyright-bin", str(server({f"use.py:{n}:load": ["lib.py", 1, "load"] for n in range(5, 10)})))
    assert code == 0
    [edge] = [edge for edge in graph["edges"] if edge["relation"] == "calls"]
    assert (edge["lines"], edge["verification"]) == ([5, 6, 7, 8, 9], "typed")


def test_a_call_and_a_type_annotation_of_one_class_are_two_relations(repo, server) -> None:
    snapshot = _twice(repo, "x = Flask(); y: Flask = x; Flask(Flask)")
    after = PyrightOverlay(server({f"test_it.py:{n}:Flask": ["app.py", 1, "Flask"] for n in (2, 3, 4)})).overlay(snapshot, repo)
    assert {(e.kind, e.all_lines) for e in after.edges} == {("instantiates", (2, 4)), ("references", (3,))}


def test_without_the_overlay_every_edge_says_it_is_by_name(repo, tmp_path, capsys) -> None:
    _, _, graph, _ = _build(repo, tmp_path, capsys, "--no-overlay")
    assert graph["edges"] and {e["verification"] for e in graph["edges"]} == {"name"}
    assert all(e["lines"] == [e["line"]] for e in graph["edges"] if e.get("line"))


# ---- auto: on by default, within limits, and every time it does not run it says why
def _auto(repo: Path, tmp_path: Path, capsys, binary: Path, *more: str) -> tuple:
    _, _, base, _ = _build(repo, tmp_path, capsys, "--no-overlay")
    code, printed, graph, err = _build(repo, tmp_path, capsys, "--pyright-bin", str(binary), *more)
    return base, code, graph, err


def test_auto_is_the_default_and_the_graph_says_which_version_ran(repo, tmp_path, server, capsys) -> None:
    base, code, graph, err = _auto(repo, tmp_path, capsys, server(RUN))
    assert (code, err, graph["backend"]["overlay_versions"]) == (0, "", {"pyright": "9.8.7"})
    assert graph["provenance"]["fingerprint"] != base["provenance"]["fingerprint"]
    _, _, asked, _ = _build(repo, tmp_path, capsys, "--overlay", "pyright", "--pyright-bin", str(tmp_path / "server/pyright-langserver"))
    assert asked["edges"] == graph["edges"] and asked["provenance"]["fingerprint"] == graph["provenance"]["fingerprint"]


@pytest.mark.parametrize("case, told", [
    ("no python", "0 of the 1 files in the graph are Python"), ("no tool", "pyright-langserver was not found"),
    ("too many", "4 places to ask, limit 1 (about 0 min)"), ("too long", "pyright-langserver was not done after 1 s"),
    ("dies", "pyright-langserver stopped early")])
def test_auto_that_does_not_run_says_why_and_leaves_the_base_graph(repo, tmp_path, server, short, monkeypatch, capsys, case, told) -> None:
    how = {"too long": {"at": "textDocument/definition", "child": 1, "stubborn": 1}, "dies": {"die": 1}}.get(case, {})
    binary = server(how)
    if case == "no python":
        for path in repo.iterdir():
            path.unlink()
        (repo / "a.js").write_text("function a() {}\nfunction b() { a(); }\n", encoding="utf-8")
    elif case == "no tool":
        binary = tmp_path / "nowhere"
    elif case == "too many":
        monkeypatch.setattr(pyright_overlay, "AUTO_PLACES", 1)
    elif case == "too long":
        monkeypatch.setattr(pyright_overlay, "SILENCE_LIMIT", 60)
        monkeypatch.setattr(pyright_overlay, "AUTO_SECONDS", 1)
    base, code, graph, err = _auto(repo, tmp_path, capsys, binary)
    assert err.startswith("cbe: note: names were not resolved by type: " + told) and err.count("\n") == 1
    assert "--overlay pyright" in err and "--no-overlay" in err
    assert code == 0 and graph["nodes"] and (graph["nodes"], graph["edges"]) == (base["nodes"], base["edges"])
    assert graph["backend"] == base["backend"] and graph["provenance"]["fingerprint"] == base["provenance"]["fingerprint"]
    assert len(short) == (case in ("too long", "dies")) and all(_gone(process.pid) for process in short)
    if case == "too long":
        assert all(map(_gone, json.loads((binary.parent / "pids").read_text())))


def test_a_server_that_keeps_talking_does_not_outlast_the_limit_in_all(repo, server, short, monkeypatch) -> None:
    monkeypatch.setattr(pyright_overlay, "AUTO_SECONDS", 1)
    chatter = pyright_overlay.queue.Queue.get

    def get(self, *args, **kwargs):
        if kwargs.get("timeout") is None:
            return chatter(self, *args, **kwargs)
        time.sleep(0.01)
        return {"jsonrpc": "2.0", "method": "window/logMessage", "params": {"message": "still here"}}
    monkeypatch.setattr(pyright_overlay.queue.Queue, "get", get)
    began = time.monotonic()
    with pytest.raises(GraphBackendError, match="not done after 1 s"):
        PyrightOverlay(server(RUN)).automatic(_base(repo), repo)
    assert time.monotonic() - began < 5 and _gone(short[0].pid)


def test_asked_for_by_name_the_limits_do_not_hold(repo, tmp_path, server, monkeypatch, capsys) -> None:
    monkeypatch.setattr(pyright_overlay, "AUTO_PLACES", 0)
    monkeypatch.setattr(pyright_overlay, "AUTO_SECONDS", 0)
    _, code, graph, err = _auto(repo, tmp_path, capsys, server(RUN), "--overlay", "pyright")
    assert (code, err, graph["backend"]["overlay_sources"]) == (0, "", ["pyright"])


def test_the_names_to_ask_about_are_those_another_file_defines(repo) -> None:
    """Counted once for all files; the set of each file is the one it had when each was counted anew."""
    (repo / "again.py").write_text(FILES["app.py"], encoding="utf-8")
    symbols = pyright_overlay._Symbols(_base(repo), repo)
    symbols.files_of["Flask"].add("again.py")
    symbols = pyright_overlay._Symbols(_base(repo), repo)
    for path, source in symbols.text.items():
        elsewhere = {name for name, files in symbols.files_of.items() if files - {path}}
        assert elsewhere == symbols.files_of.keys() - symbols.only_in.get(path, set())
        assert (pyright_overlay._sites(source, symbols.files_of.keys(), symbols.only_in.get(path, ()))
                == pyright_overlay._sites(source, elsewhere, ()))


# ---- a plan with a graph
def _plan(repo: Path, tmp_path: Path, graph: dict, capsys, *more: str) -> tuple[dict, str, Path]:
    given, run = tmp_path / "given.json", tmp_path / f"run{len(list(tmp_path.iterdir()))}"
    given.write_text(json.dumps(graph), encoding="utf-8")
    assert cli.main(["host", "plan", str(repo), "--graph", str(given), "--run-dir", str(run), *more]) == 0
    return json.loads((run / "context.json").read_text())["graph"], capsys.readouterr().err, run


def test_a_plan_refines_a_graph_from_before_auto_and_respects_a_choice(repo, tmp_path, server, capsys) -> None:
    binary = str(server(RUN))
    _, _, chosen, _ = _build(repo, tmp_path, capsys, "--no-overlay")
    _, _, precise, _ = _build(repo, tmp_path, capsys, "--pyright-bin", binary)
    old = json.loads(json.dumps(chosen))
    del old["provenance"]["overlays_asked"]
    refined, _, run = _plan(repo, tmp_path, old, capsys, "--pyright-bin", binary)
    assert (refined["nodes"], refined["edges"], refined["quality"]) == (precise["nodes"], precise["edges"], precise["quality"])
    assert refined["provenance"]["fingerprint"] == precise["provenance"]["fingerprint"]
    host_run.resume(run, graph_path=tmp_path / "given.json")  # the same file as before is the same graph
    assert _plan(repo, tmp_path, chosen, capsys, "--pyright-bin", binary)[0] == chosen
    assert _plan(repo, tmp_path, old, capsys, "--pyright-bin", binary, "--no-overlay")[0] == old
    assert _plan(repo, tmp_path, chosen, capsys, "--pyright-bin", binary, "--overlay", "pyright")[0]["edges"] == precise["edges"]
    assert _plan(repo, tmp_path, precise, capsys, "--pyright-bin", binary, "--overlay", "pyright")[0] == precise
    kept, err, _ = _plan(repo, tmp_path, old, capsys, "--pyright-bin", str(tmp_path / "nowhere"))
    assert kept["edges"] == old["edges"] and "cbe: note: names were not resolved by type: pyright-langserver was not found" in err
