"""Tests for ``cbe graph setup`` inspecting pluggable Code Graph backends."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import cli


def test_graph_setup_reports_registered_backends_without_joern(capsys) -> None:
    rc = cli.main(["graph", "setup"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert set(payload["backends"]) == {"codegraph", "cbm", "ast"}
    assert payload["backends"]["ast"]["available"] is True
    assert "joern" not in payload["backends"]


def test_graph_setup_check_exits_2_when_external_binaries_missing(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.delenv("CBE_CODEGRAPH_BIN", raising=False)
    monkeypatch.delenv("CBE_CBM_BIN", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    rc = cli.main(["graph", "setup", "--check"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert set(payload["missing"]) == {"codegraph", "cbm"}
    assert payload["default_backend"] == "ast"


@pytest.mark.parametrize("backend, told", [("auto", True), ("ast", False)])
def test_a_graph_from_the_built_in_parser_is_said_on_stderr(tmp_path: Path, monkeypatch, capsys, backend, told) -> None:
    for name in ("CBE_CODEGRAPH_BIN", "CBE_CBM_BIN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty-cache"))
    repo, graph = tmp_path / "repo", tmp_path / "graph.json"
    repo.mkdir()
    (repo / "jobs.py").write_text("def one():\n    return two()\n\n\ndef two():\n    return 2\n", encoding="utf-8")
    for command in (["graph", "build", str(repo), "--output", str(graph), "--backend", backend, "--no-overlay"],
                    ["host", "plan", str(repo), "--graph", str(graph), "--run-dir", str(tmp_path / "run")]):
        assert cli.main(command) == 0
        out, err = capsys.readouterr()
        assert isinstance(json.loads(out), dict)
        assert [line.startswith("cbe: warning: no external code graph tool") for line in err.splitlines()] == [True] * told
