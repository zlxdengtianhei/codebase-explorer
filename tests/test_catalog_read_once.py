"""One lookup reads and parses the catalogue once, however many places it prints."""
from __future__ import annotations

import json

import pytest

from cbe import ask, catalog_query, cli
from test_layers_o4 import _run


@pytest.fixture()
def reads(monkeypatch):
    count = []
    real = catalog_query.read_catalog_text
    monkeypatch.setattr(catalog_query, "read_catalog_text", lambda run: count.append(run) or real(run))
    return count


@pytest.mark.parametrize("words", [["ask", "NAME"], ["ask", "NAME", "qqqq"], ["ask", "--list", "NAME"], ["ask", "qqqq", "zzzz"],
                                   ["find", "NAME"], ["query", "ID"], ["source", "--id", "ID"], ["source", "--id", "FILE"]])
def test_a_lookup_reads_the_catalogue_once(tmp_path, capsys, reads, words):
    run, ids, _, _, _ = _run(tmp_path)
    reads.clear()
    names = {"NAME": ids[0].split("::")[-1], "ID": ids[0], "FILE": ids[0].split("::")[0]}
    assert cli.main([words[0], "--run-dir", str(run), *(names.get(word, word) for word in words[1:])]) == 0
    assert len(reads) == 1


def test_a_catalogue_read_once_answers_like_one_read_for_each_question(tmp_path):
    run, ids, _, _, _ = _run(tmp_path)
    shared = catalog_query.query_catalog(run)
    for sid in ids:
        name = sid.split("::")[-1]
        assert catalog_query.find_ranked(run, name, catalog=shared) == catalog_query.find_ranked(run, name)
        assert catalog_query.query(run, sid, catalog=shared) == catalog_query.query(run, sid)
        assert ask.ask_report(run, name) == ask.ask_report(run, name)
    again = catalog_query.query_catalog(run)
    assert json.dumps({key: shared[key] for key in again}, sort_keys=True) == json.dumps(again, sort_keys=True)
