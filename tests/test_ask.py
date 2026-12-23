"""``cbe ask`` and ``cbe ask --list``: several unquoted words, name hits first, likely answer
places, the code in one call, and third-party packages named as not in this checkout. ``cbe find``
ranks the same way and keeps its own line."""
import json

import pytest

from cbe import ask, catalog_query, cli, third_party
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


def test_ask_list_takes_several_words(tmp_path, capsys):
    run, ids, _, _, _ = _run(tmp_path)
    path, catalog = _catalog(run)
    catalog["units"][ids[0]].update(explain="Network counters are read from io stats.", summary="")
    path.write_text(json.dumps(catalog))
    assert cli.main(["ask", "--list", "--run-dir", str(run), "network io"]) == 0
    assert capsys.readouterr().out.startswith(ids[0] + " | ")
    found = ask.ranked(run, "network qqqq", 10)
    assert found["partial"] and found["results"][0]["id"] == ids[0]
    assert cli.main(["ask", "--list", "--run-dir", str(run), "network qqqq"]) == 0
    assert capsys.readouterr().out.startswith('(no entry holds every word of "network qqqq"')


def test_ask_list_falls_back_to_the_checkout_text(tmp_path, capsys):
    run, _, _, _, _ = _run(tmp_path)
    (tmp_path / "repo/notes.md").write_text("intro\nThe wombat setting lives here.\n")
    (tmp_path / "repo/pnpm-lock.yaml").write_text("wombat: 1\n")
    assert cli.main(["ask", "--list", "--run-dir", str(run), "wombat"]) == 0
    out = capsys.readouterr().out
    assert 'no map entry for "wombat"' in out and "notes.md:L2: The wombat setting lives here." in out
    assert "pnpm-lock" not in out


def test_ask_list_text_is_short_and_says_what_to_do_next(tmp_path, capsys):
    run, ids, _, _, _ = _run(tmp_path)
    assert cli.main(["ask", "--list", "--run-dir", str(run), "qqqq-absent"]) == 0
    out = capsys.readouterr().out
    assert out.startswith('no match for "qqqq-absent"') and "Third-party packages" in out
    assert cli.main(["ask", "--list", "--run-dir", str(run), "--term", ids[0].split("::")[-1]]) == 0
    out = capsys.readouterr().out.splitlines()
    assert all(line.count(" | ") == 2 for line in out[:-2]) and "match:" not in "\n".join(out)
    assert out[-2].startswith("Likely answer: pkg/jobs.py:L") and "cbe ask" in out[-2]
    assert out[-1].startswith("(") and "best first" in out[-1]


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


def test_imports_of_names_only_third_party_packages(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/a.py").write_text("import os\nimport requests\nfrom pkg import b\nfrom .c import d\n"
                                       "from yaml.loader import X\n")
    (tmp_path / "package.json").write_text(json.dumps({"name": "@me/tool"}))
    (tmp_path / "a.ts").write_text("import x from './x'\nimport fs from 'node:fs'\nimport { y } from '@scope/lib/sub'\n"
                                   "import path from 'path'\nconst r = require('rolldown')\nimport '@me/tool/z'\n")
    (tmp_path / "go.mod").write_text("module github.com/me/app\n")
    (tmp_path / "m.go").write_text('package m\n\nimport (\n\t"fmt"\n\t"github.com/me/app/internal/x"\n'
                                   '\tpb "github.com/pocketbase/pocketbase/core"\n)\n')
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "my-crate"\n')
    (tmp_path / "l.rs").write_text("use std::io;\nuse serde::Deserialize;\nuse my_crate::x;\nuse crate::y;\n")
    third_party._local_names.cache_clear()
    assert [n for n, _ in third_party.imports_of(tmp_path, "pkg/a.py")] == ["requests", "yaml"]
    assert third_party.imports_of(tmp_path, "pkg/a.py")[0] == ("requests", 2)
    assert [n for n, _ in third_party.imports_of(tmp_path, "a.ts")] == ["@scope/lib", "rolldown"]
    assert [n for n, _ in third_party.imports_of(tmp_path, "m.go")] == ["github.com/pocketbase/pocketbase"]
    assert [n for n, _ in third_party.imports_of(tmp_path, "l.rs")] == ["serde"]
    assert "not in this checkout" in third_party.note(tmp_path, ["pkg/a.py"])
    assert third_party.note(tmp_path, ["m.go"]).startswith("Third-party packages this code imports "
                                                           "(github.com/pocketbase/pocketbase)")


def test_ask_list_package_points_at_the_lines_that_import_it(tmp_path, capsys):
    run, _, _, _, _ = _run(tmp_path)
    (tmp_path / "repo/pkg/net.py").write_text("import json\nimport httpx\n\nCLIENT = httpx.Client()\n")
    (tmp_path / "repo/pyproject.toml").write_text('[project]\nname = "pkg"\ndependencies = ["httpx>=0.27"]\n')
    third_party._local_names.cache_clear()
    assert cli.main(["ask", "--list", "--run-dir", str(run), "httpx"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("`httpx` is a third-party package: its code is not in this checkout")
    assert "pkg/net.py:L2" in out and "pyproject.toml" in out


def test_ask_prints_likely_places_with_code_tests_last(tmp_path, capsys):
    run, ids, _, _, _ = _run(tmp_path)
    path, catalog = _catalog(run)
    catalog["symbols"]["tests/test_jobs.py::function::test_reserve"] = {
        "name": "test_reserve", "kind": "function", "file": "tests/test_jobs.py", "explain": "Checks reserve.",
        "ranges": [{"path": "tests/test_jobs.py", "lines": [[1, 2]]}]}
    path.write_text(json.dumps(catalog))
    assert cli.main(["ask", "--run-dir", str(run), "--repo", str(tmp_path / "repo"), "reserve"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == 'Most likely answer locations for "reserve", best first:'
    assert lines[1].startswith("1. pkg/jobs.py") and "tests/" not in "\n".join(lines[1:4])
    assert "if it answers the question, answer without searching further" in out
    assert "--- 1. pkg/jobs.py:L" in out and "raise ValueError('negative')" in out
    assert lines[-1].startswith("Next, only if needed")


@pytest.mark.parametrize("options,shown", [([], 40), (["--lines", "5"], 5)])
def test_ask_prints_up_to_lines_of_a_long_function(tmp_path, capsys, options, shown):
    """--lines counts lines: 4.2.1 passed it as a token budget and printed two or three lines."""
    run, ids, _, _, _ = _run(tmp_path)
    jobs = tmp_path / "repo/pkg/jobs.py"
    head, body = jobs.read_text().rsplit("def reserve(", 1)  # the implementation, after its overloads
    signature, rest = body.split("\n", 1)
    filler = "".join(f"    step_{n} = compute_next_value(previous_total, multiplier={n}, offset={n})\n" for n in range(60))
    jobs.write_text(f"{head}def reserve({signature}\n{filler}{rest}")
    assert cli.main(["ask", "--run-dir", str(run), "--repo", str(tmp_path / "repo"), "--count", "1", *options, "reserve"]) == 0
    code = capsys.readouterr().out.split("--- 1. ", 1)[1].splitlines()[1:]
    cut = next(n for n, line in enumerate(code) if line.startswith("… "))
    assert cut == shown
    assert f"step_{shown - 2} = " in code[cut - 1]
    assert " more lines: cbe source --id " in code[cut]


def test_source_and_query_print_no_third_party_line(tmp_path, capsys):
    run, ids, _, _, _ = _run(tmp_path)
    jobs = tmp_path / "repo/pkg/jobs.py"
    jobs.write_text(jobs.read_text().replace("import typing\n", "import attrs\n", 1))
    third_party._local_names.cache_clear()
    unit = next(i for i in ids if "reserve" in i)
    for command in (["source", "--id", unit], ["query", "--id", unit]):
        assert cli.main([*command, "--run-dir", str(run), "--repo", str(tmp_path / "repo")]) == 0
        assert "not in this checkout" not in capsys.readouterr().out
