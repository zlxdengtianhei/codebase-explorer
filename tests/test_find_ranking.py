"""Ranking and output for word lookups."""
import json

import pytest

from cbe import catalog_query, cli
from test_layers_o4 import _run


def _catalog(run):
    path = run / "catalog.json"
    return path, json.loads(path.read_text())


def test_find_keeps_its_line_and_matches_the_words_of_a_term_nothing_holds_whole(tmp_path, capsys):
    run, ids, _, _, _ = _run(tmp_path)
    path, catalog = _catalog(run)
    catalog["units"][ids[0]].update(explain="Network counters are read from io stats.", summary="")
    path.write_text(json.dumps(catalog))
    assert cli.main(["find", "--run-dir", str(run), "network io"]) == 0
    assert capsys.readouterr().out.split(" | ")[1] == ids[0]
    assert cli.main(["find", "--run-dir", str(run), "--term", ids[0].split("::")[-1]]) == 0
    out = capsys.readouterr().out
    assert "| match: " in out and "Likely answer" not in out and "best first" not in out


@pytest.mark.parametrize("field", ["name", "display_name"])
def test_find_ranked_puts_name_hits_above_prose(tmp_path, field):
    run, ids, _, _, _ = _run(tmp_path)
    path, catalog = _catalog(run)
    prose, named = ids[0], ids[-1]
    catalog["units"][prose].update(explain="This mentions zebra in passing.", summary="")
    # The name only contains the term, so the exact-name bonus does not apply: the order comes
    # from FIND_WEIGHTS[field] being above FIND_WEIGHTS["explain"]. A short name is the display name.
    if field == "name":
        catalog["symbols"][named]["name"] = "zebrafish"
    else:
        catalog["short_names"][named] = "zebrafish"
    path.write_text(json.dumps(catalog))
    rows = catalog_query.find_ranked(run, "zebra")["results"]
    assert [row["id"] for row in rows][:2] == [named, prose]
    assert rows[0]["matched_fields"] == [field]


def test_find_ranked_matches_every_word_when_the_phrase_is_absent(tmp_path):
    run, ids, _, _, _ = _run(tmp_path)
    path, catalog = _catalog(run)
    catalog["units"][ids[0]].update(explain="Network counters are read from io stats.", summary="")
    path.write_text(json.dumps(catalog))
    assert ids[0] in [row["id"] for row in catalog_query.find_ranked(run, "network io")["results"]]
    assert catalog_query.find_ranked(run, "network qqqq")["results"] == []


def test_find_ranked_folds_module_code_pieces_with_one_summary(tmp_path):
    run, ids, _, _, _ = _run(tmp_path)
    path, catalog = _catalog(run)
    for i in range(5):
        catalog["symbols"][f"pkg/jobs.py::module_residual::residual::{i}"] = {
            "name": "jobs.py", "kind": "module_residual", "file": "pkg/jobs.py",
            "explain": "Module code of jobs: walrus constants.", "ranges": [{"path": "pkg/jobs.py", "lines": [[i + 1, i + 1]]}]}
    path.write_text(json.dumps(catalog))
    found = catalog_query.find_ranked(run, "walrus")
    assert len(found["results"]) == 1 and found["folded"] == 4


def test_find_ranked_puts_tests_after_the_code_they_test(tmp_path):
    run, ids, _, _, _ = _run(tmp_path)
    path, catalog = _catalog(run)
    for sid, file in (("tests/test_jobs.py::function::test_quokka", "tests/test_jobs.py"),
                      ("pkg/quokka.py::function::quokka", "pkg/quokka.py")):
        catalog["symbols"][sid] = {"name": sid.rsplit("::", 1)[1], "kind": "function", "file": file,
                                   "explain": "x", "ranges": [{"path": file, "lines": [[1, 2]]}]}
    path.write_text(json.dumps(catalog))
    assert [row["id"] for row in catalog_query.find_ranked(run, "quokka")["results"]][:2] == [
        "pkg/quokka.py::function::quokka", "tests/test_jobs.py::function::test_quokka"]


def test_source_and_query_print_no_third_party_line(tmp_path, capsys):
    run, ids, _, _, _ = _run(tmp_path)
    jobs = tmp_path / "repo/pkg/jobs.py"
    jobs.write_text(jobs.read_text().replace("import typing\n", "import attrs\n", 1))
    unit = next(i for i in ids if "reserve" in i)
    for command in (["source", "--id", unit], ["query", "--id", unit]):
        assert cli.main([*command, "--run-dir", str(run), "--repo", str(tmp_path / "repo")]) == 0
        assert "not in this checkout" not in capsys.readouterr().out
