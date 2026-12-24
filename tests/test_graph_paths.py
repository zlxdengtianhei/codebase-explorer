"""The databases of the graph backends open read-only whatever characters their path has."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cbe.graph_backends import GraphBackendError
from cbe.graph_backends.cbm import CbmBackend
from cbe.graph_backends.codegraph import CodeGraphBackend

NAMES = ["plain", "a#b", "what?mode=rwc", "100%41", "with space (中文)@+"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("backend", [CodeGraphBackend, CbmBackend])
def test_a_database_is_read_and_never_made(tmp_path: Path, backend, name: str) -> None:
    home = tmp_path / name
    home.mkdir()
    con = sqlite3.connect(home / "index.db")
    con.execute("CREATE TABLE something (x)")
    con.commit()
    con.close()
    before = sorted(path.name for path in tmp_path.rglob("*"))
    with pytest.raises(GraphBackendError, match="missing required table"):  # it was opened, and is not one of theirs
        backend().read_sqlite(home / "index.db", home)
    assert sorted(path.name for path in tmp_path.rglob("*")) == before


@pytest.mark.parametrize("name", NAMES)
def test_cbm_finds_its_database_by_the_repository(tmp_path: Path, name: str) -> None:
    cache = tmp_path / name
    cache.mkdir()
    con = sqlite3.connect(cache / "x.db")
    con.execute("CREATE TABLE projects (name, root_path)")
    con.execute("INSERT INTO projects VALUES ('x', ?)", (str(tmp_path),))
    con.commit()
    con.close()
    assert CbmBackend()._locate_db(cache, tmp_path) == cache / "x.db"
