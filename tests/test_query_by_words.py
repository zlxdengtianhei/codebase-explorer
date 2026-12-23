"""``cbe query`` takes words as well as a name, and ``cbe find`` puts the likeliest match first."""
from __future__ import annotations

import json

import pytest

from cbe import catalog_query, cli
from cbe.symbols import SemanticError
from test_layers_o4 import _run


@pytest.fixture()
def worded(tmp_path):
    """A map where one unit is about network counters and another only mentions them."""
    run, ids, _, _, _ = _run(tmp_path)
    path = run / "catalog.json"
    catalog = json.loads(path.read_text())
    catalog["units"][ids[0]].update(explain="Mentions network counters io once.", summary="")
    catalog["units"][ids[-1]].update(explain="Network counters are read from io stats.", summary="Reads io network counters.")
    path.write_text(json.dumps(catalog))
    return run, ids


def _query(run, capsys, *words) -> tuple[int, str, str]:
    code = cli.main(["query", "--run-dir", str(run), *words])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_words_print_the_best_match_and_name_the_others(worded, capsys):
    run, ids = worded
    for form in ([], ["--brief"]):
        code, out, _ = _query(run, capsys, "network", "io", *form)
        assert code == 0 and ids[-1] in out.splitlines()[0] + out.splitlines()[1]
        assert f"also matching: {ids[0]} | " in out
        assert _query(run, capsys, "network io", *form)[1] == out  # quoted or not
    record = json.loads(_query(run, capsys, "network", "io", "--json")[1])
    assert (record["id"], record["resolved_from"]) == (ids[-1], "network io")
    assert [row["id"] for row in record["also_matching"]] == [ids[0]]


def test_a_name_is_still_a_name(worded, capsys):
    run, ids = worded
    assert "also matching" not in _query(run, capsys, ids[0])[1]
    code, out, err = _query(run, capsys, "qqqq zzzz")
    assert code == 2 and out == "" and "cbe find --run-dir" in err


def test_an_unknown_name_is_an_error_that_shows_the_nearest_entries(worded, capsys):
    run, ids = worded
    code, out, err = _query(run, capsys, "counter")
    assert code == 2 and out == "" and "unknown unit, symbol or file: counter" in err and f"  {ids[-1]}" in err


def test_a_name_many_symbols_share_lists_a_few_production_ones_first():
    rows = [f"tests/t_{n:02}.py::function::setup" for n in range(5)] + [f"zlib/m_{n:02}.py::function::setup" for n in range(30)]
    catalog = {"symbols": {sid: {"name": "setup"} for sid in rows}, "units": {}, "short_names": {}}
    with pytest.raises(SemanticError) as error:
        catalog_query.resolve_name(catalog, "setup")
    lines = str(error.value).splitlines()
    assert lines[0] == "setup matches 35 IDs; query one of them:" and len(lines) == 14
    assert lines[1:13] == rows[5:17] and lines[13].startswith("… 23 more: cbe find")


def test_find_puts_a_name_above_prose_and_falls_back_to_the_words(worded, capsys):
    run, ids = worded
    assert [row["id"] for row in catalog_query.find(run, "network io")] == [ids[-1], ids[0]]
    assert cli.main(["find", "--run-dir", str(run), "network qqqq"]) == 0
    captured = capsys.readouterr()
    assert ids[-1] in captured.out and "| match: " in captured.out and "no entry holds every word" in captured.err
