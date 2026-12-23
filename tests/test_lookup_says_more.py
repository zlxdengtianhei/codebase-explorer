"""An empty lookup says what to try next, and ``cbe stale`` names the symbols the map does not know yet."""
from __future__ import annotations

import json

from cbe import cli
from test_layers_o4 import _run
from test_stale import _report
from test_stale import _run as _stale_run


def test_find_with_no_match_says_so_and_what_to_try(tmp_path, capsys):
    run, _, _, _, _ = _run(tmp_path)
    assert cli.main(["find", "--run-dir", str(run), "qqqq absent"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert '"qqqq absent"' in captured.err and f"cbe find --run-dir {run}" in captured.err and "one word" in captured.err
    assert cli.main(["find", "--run-dir", str(run), "qqqq", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == [] and '"qqqq"' in captured.err


def test_find_with_a_match_says_nothing_more(tmp_path, capsys):
    run, ids, _, _, _ = _run(tmp_path)
    assert cli.main(["find", "--run-dir", str(run), ids[0].split("::")[-1]]) == 0
    assert capsys.readouterr().err == ""


def test_stale_names_a_function_added_to_a_planned_file(tmp_path, capsys):
    repo, run = _stale_run(tmp_path)
    path = repo / "src/pkg/jobs.py"
    path.write_text(path.read_text() + "\n\ndef cancel_run(value):\n    return -value\n")
    code, report = _report(capsys, "--run-dir", str(run))
    assert code == 3 and report["new_symbols"] == ["src/pkg/jobs.py::function::cancel_run"]
    assert cli.main(["stale", "--run-dir", str(run)]) == 3
    text = capsys.readouterr().out
    assert "symbols: 1 new, not in the map" in text and "new symbol: src/pkg/jobs.py::function::cancel_run" in text


def test_stale_lists_a_long_run_of_new_symbols_up_to_a_limit_and_counts_the_rest(tmp_path, capsys):
    repo, run = _stale_run(tmp_path)
    (repo / "src/pkg/many.py").write_text("".join(f"def step_{n}(a):\n    return a + {n}\n\n\n" for n in range(60)))
    _, report = _report(capsys, "--run-dir", str(run))
    assert len(report["new_symbols"]) == 60
    cli.main(["stale", "--run-dir", str(run)])
    text = capsys.readouterr().out
    assert text.count("new symbol: ") == 40 and "20 more new symbols: --json lists them all" in text


def test_a_fresh_map_has_no_new_symbols(tmp_path, capsys):
    _, run = _stale_run(tmp_path)
    assert _report(capsys, "--run-dir", str(run))[1]["new_symbols"] == []
    cli.main(["stale", "--run-dir", str(run)])
    assert "symbol" not in capsys.readouterr().out.replace("every planned symbol", "")
