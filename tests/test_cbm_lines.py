"""codebase-memory-mcp keeps the call line inside an edge's ``properties``; the adapter must hand it on."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from cbe import records, source_context, symbols
from cbe.graph_backends.cbm import CbmBackend

SOURCES = {"lib.py": "def helper():\n    return 1\n",
           "app.py": "from lib import helper\n\n\ndef first():\n    return 0\n\n\ndef second():\n    return helper()\n"}


def _snapshot(tmp_path: Path, call: str | None, usage: str | None = None):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name, text in SOURCES.items():
        (repo / name).write_text(text, encoding="utf-8")
    db = tmp_path / "p.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE projects (name TEXT, root_path TEXT)")
    con.execute("INSERT INTO projects VALUES ('p', ?)", (str(repo),))
    con.execute("CREATE TABLE nodes (id INTEGER, label TEXT, name TEXT, qualified_name TEXT, file_path TEXT,"
                " start_line INTEGER, end_line INTEGER, properties TEXT)")
    con.executemany("INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, '{}')", [
        (1, "Function", "helper", "p.lib.helper", "lib.py", 1, 2),
        (2, "Module", "app", "p.app", "app.py", 1, 9),
        (3, "Function", "second", "p.app.second", "app.py", 8, 9)])
    con.execute("CREATE TABLE edges (source_id INTEGER, target_id INTEGER, type TEXT, properties TEXT)")
    con.executemany("INSERT INTO edges VALUES (?, ?, ?, ?)",
                    [(3, 1, "CALLS", call), (2, 1, "USAGE", usage)])
    con.commit()
    con.close()
    return repo, CbmBackend(binary_path="/nonexistent").read_sqlite(db, repo)


def test_call_and_reference_edges_carry_the_line_cbm_recorded(tmp_path: Path) -> None:
    _, snapshot = _snapshot(tmp_path, '{"callee": "helper", "line": 9}', '{"line": 1}')
    assert {edge.kind: edge.line for edge in snapshot.edges} == {"calls": 9, "references": 1}


@pytest.mark.parametrize("properties", [None, "", "not json", "[9]", "{}", *(
    json.dumps({"line": bad}) for bad in (None, "9", 9.5, True, 0, -3))])
def test_a_missing_or_malformed_line_stays_unknown(tmp_path: Path, properties: str | None) -> None:
    _, snapshot = _snapshot(tmp_path, properties)
    call = next(edge for edge in snapshot.edges if edge.kind == "calls")
    assert call.line is None and "line" not in call.to_dict()


def test_a_symbol_lists_its_caller_from_a_cbm_graph(tmp_path: Path) -> None:
    """The records behind ``cbe query``: without the line the call had no known caller."""
    repo, snapshot = _snapshot(tmp_path, '{"line": 9}')
    context = source_context.build_context(repo)
    inventory = symbols.inventory_from_context(context)
    languages = {row["path"]: row["language"] for row in context["files"]}
    edges: dict = {}
    _, found = records.build_records({}, {}, inventory, {}, SOURCES, languages, context,
                                     {"schema": "cbe-graph/1", "quality": {"backend_completed": True},
                                      "nodes": [n.to_dict() for n in snapshot.nodes.values()],
                                      "edges": [e.to_dict() for e in snapshot.edges]}, edges)
    helper = next(row for row in found.values() if row["name"] == "helper")
    callers = {edges[eid]["source_name"] for eid in helper["incoming"] if edges[eid]["kind"] == "call"
               and edges[eid]["source_symbol"]}
    assert callers == {"second"}
