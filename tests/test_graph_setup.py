"""Tests for ``cbe graph setup`` inspecting pluggable Code Graph backends."""

from __future__ import annotations

import json
from pathlib import Path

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
