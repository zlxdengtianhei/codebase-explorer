"""``cbe query --brief``: place, explanation, callers, callees, tests and code of one symbol on one short card."""
from __future__ import annotations

import json
import re

import pytest

from cbe import card, catalog_query, cli
from cbe.token_budget import count_text_tokens
from test_layers_o4 import _run


def _edge(path: str, name: str, line: int | None, kind: str = "call", status: str = "resolved", end: str = "source") -> dict:
    return {"id": f"{path}{name}{line}", "kind": kind, "status": status, "path": path, "line": line,
            f"{end}_name": name, f"{end}_symbol": f"{path}::function::{name}"}


def _record(**fields) -> dict:
    return {"id": "src/a.py::function::walk", "name": "walk", "explain": "`walk` takes one step.", "incoming": [], "outgoing": [],
            "live_ranges": [{"path": "src/a.py", "lines": [[3, 5]]}],
            "live_source": [{"numbered_text": "# src/a.py:L3-L5\n3: def walk(d):\n4:     e = d\n5:     return e + 1"}], **fields}


def test_the_card_has_the_place_the_explanation_the_callers_the_callees_the_tests_and_the_code():
    text = card.brief_text(_record(
        incoming=[_edge("src/run.py", "main", 9), _edge("src/run.py", "main", 12), _edge("src/run.py", "retry", 30),
                  _edge("src/cli.py", "entry", 4), _edge("src/cli.py", "cli.py", 1, "import"), _edge("src/x.py", "x.py", 1, "import"),
                  _edge("src/a.py", "a.py", None, "contains")],
        outgoing=[_edge("src/a.py", "step", 4, end="target"), _edge("src/a.py", "left_pad", 5, status="external", end="target")],
        tested_by=[{"test": "tests/test_a.py::function::test_walk", "by": "call"}]))
    assert text.startswith("src/a.py::function::walk | src/a.py:L3-L5\n`walk` takes one step.\n")
    assert "called from 4 place(s) in 2 file(s):\n  src/run.py: main L9,L12; retry L30\n  src/cli.py: entry L4\n" in text
    assert "imported in 1 more file(s): src/x.py" in text and "contains" not in text
    assert "calls 2: src/a.py::function::step; left_pad [external]" in text
    assert "tests 1 in 1 file(s): tests/test_a.py (test_walk)" in text
    assert "5:     return e + 1" in text and "--full" not in text


def test_a_symbol_used_everywhere_stays_short_and_every_cut_says_how_much_is_left():
    many = [_edge(f"src/part_{n:03}.py", f"caller_{k}_of_{n}", 10 + k) for n in range(80) for k in range(9)]
    tests = [{"test": f"tests/test_{n:03}.py::function::test_{k}", "by": "call"} for n in range(50) for k in range(6)]
    code = [{"numbered_text": "# src/a.py:L1-L400\n" + "\n".join(f"{n}: x = {n}" for n in range(1, 401))}]
    record = _record(incoming=many, tested_by=tests, live_source=code,
                     outgoing=[_edge("src/a.py", f"callee_{n}", n, end="target") for n in range(40)])
    text = card.brief_text(record)
    assert count_text_tokens(text) < 1_900
    assert "called from 720 place(s) in 80 file(s)" in text and "… 68 more file(s), 612 place(s)" in text
    assert "+5 more" in text and "calls 40:" in text and "… 28 more" in text
    assert "tests 300 in 50 file(s)" in text and "… 44 more file(s)" in text and "(test_0, test_1, +4)" in text
    assert "… 340 more lines: cbe source --id src/a.py::function::walk" in text
    assert text.rstrip().endswith("cbe query src/a.py::function::walk --full lists everything that is cut here.")


def test_a_map_without_a_test_index_keeps_the_callers_that_are_tests():
    calls = [_edge("tests/test_a.py", "test_walk", 7), _edge("src/run.py", "main", 9)]
    old = card.brief_text(_record(incoming=calls))
    assert "called from 1 place(s) in 1 file(s):\n  src/run.py: main L9" in old
    assert "tests 1 in 1 file(s): tests/test_a.py (test_walk)" in old
    both = card.brief_text(_record(incoming=[*calls, _edge("tests/helpers.py", "helpers.py", 3)],
                                   tested_by=[{"test": "tests/test_a.py::function::test_walk", "by": "call"}]))
    assert "tests 2 in 2 file(s): tests/helpers.py (helpers.py); tests/test_a.py (test_walk)" in both


def test_nothing_known_is_said_not_left_out():
    text = card.brief_text(_record(incoming=[_edge("src/a.py", "a.py", None, "contains")], graph_state="provided"))
    assert "called from: no caller found" in text and "tests: none found" in text and "calls: nothing" in text
    text = card.brief_text(_record(graph_state="absent"))
    assert "this map was made without a code graph" in text


def test_what_a_reader_must_know_is_on_the_card():
    text = card.brief_text(_record(uncertainties=["The unit is unknown."], ungrounded=["walks"],
                                   extras=[{"topic": "Order", "note": "Call `open` first."}],
                                   fact_check={"drifted_facts": [{"reason": "default changed"}]}))
    for line in ("uncertain: The unit is unknown.", "Order: Call `open` first.", "check: names walks, not found",
                 "fact_drift: default changed"):
        assert line in text


def test_brief_is_asked_for_and_full_is_the_default(tmp_path, capsys):
    run, ids, _, _, _ = _run(tmp_path)

    def out(*flags) -> str:
        assert cli.main(["query", "--run-dir", str(run), ids[0], *flags]) == 0
        return capsys.readouterr().out

    record = catalog_query.query(run, ids[0])
    assert record["graph_state"] == "absent" and "without a code graph" in card.brief_text(record)
    assert out() == out("--full") == catalog_query.query_text(record)
    assert out("--brief") == card.brief_text(record) != out()
    assert json.loads(out("--json"))["id"] == ids[0]
    file_id = ids[0].split("::")[0]  # a file and a tree node have no callers of their own: their text is the full one
    assert cli.main(["query", "--run-dir", str(run), file_id, "--brief"]) == 0
    assert capsys.readouterr().out == catalog_query.query_text(catalog_query.query(run, file_id))
    assert "not read (--docs-only)" in out("--brief", "--docs-only")


@pytest.mark.parametrize("flags", [["--full"], ["--json"], ["--units"], ["--edges", "all"]])
def test_brief_goes_with_no_other_form(tmp_path, capsys, flags):
    run, ids, _, _, _ = _run(tmp_path)
    try:
        code = cli.main(["query", "--run-dir", str(run), ids[0], "--brief", *flags])
    except SystemExit as exc:
        code = exc.code
    assert code == 2 and re.search(r"--brief", capsys.readouterr().err)


# ---- calls apart from uses as a type, a base or a value; every line; and which links were not checked by type
def _links(*rows) -> list[dict]:
    return [{**_edge(path, name, lines[0], kind, end=end), "lines": lines, "verification": state}
            for path, name, lines, kind, state, end in rows]


MIXED = dict(incoming=_links(("src/run.py", "main", [40, 88], "call", "typed", "source"),
                             ("src/run.py", "stop", [102], "call", "name", "source"),
                             ("src/types.py", "Holder", [7, 9], "references", "typed", "source"),
                             ("src/sub.py", "Sub", [3], "extends", "typed", "source")),
             outgoing=_links(("src/a.py", "step", [4], "call", "typed", "target"),
                             ("src/a.py", "Config", [3], "references", "name", "target")))


def test_the_card_tells_calls_from_uses_as_a_type_and_marks_only_the_exceptions():
    text = card.brief_text(_record(**MIXED))
    assert "called from 3 place(s) in 1 file(s):\n  src/run.py: main L40,L88; stop? L102\n" in text
    assert ("used as type/base or value in 3 place(s) in 2 file(s):\n  src/types.py: Holder L7,L9\n  src/sub.py: Sub L3\n") in text
    assert "calls 1: src/a.py::function::step\n" in text
    assert "uses type/base or value 1: src/a.py::function::Config?\n" in text
    assert "links: checked by type, except those marked ?\n" in text and text.count("?") == 3


def test_the_card_speaks_of_marks_only_when_it_shows_one():
    typed = _links(("src/run.py", "main", [40], "call", "typed", "source"))
    from_test = _links(("tests/test_a.py", "test_walk", [3], "call", "name", "source"))
    text = card.brief_text(_record(incoming=typed + from_test))
    assert "links: checked by type, except 1 cut here or from tests\n" in text and "?" not in text
    many = _links(*((f"src/m{n:02}.py", "go", [1], "call", "name" if n == card.CALLER_FILES else "typed", "source")
                    for n in range(card.CALLER_FILES + 1)))
    text = card.brief_text(_record(incoming=many))  # the one by name is in the last file, which is cut
    assert "except 1 cut here" in text and "?" not in text
    ruby = _links(("src/a.rb", "empty?", [40], "call", "typed", "source"))  # the ? of a name is no mark
    assert "except 1 cut here" in card.brief_text(_record(incoming=ruby + from_test))
    assert "except those marked ?" in card.brief_text(_record(incoming=typed + _links(("src/run.py", "stop", [9], "call", "name", "source"))))


def test_links_that_all_have_one_origin_are_said_once_without_marks():
    for state, told in (("typed", "links: checked by type\n"), ("name", "links: by name and imports, not checked by type\n")):
        rows = {key: [{**edge, "verification": state} for edge in edges] for key, edges in MIXED.items()}
        for text in (card.brief_text(_record(**rows)), catalog_query.query_text(_record(**rows))):
            assert text.count(told) == 1 and "?" not in text
    old = {key: [{k: v for k, v in edge.items() if k not in ("verification", "lines")} for edge in edges] for key, edges in MIXED.items()}
    assert "links:" not in card.brief_text(_record(**old))  # a map made before edges said it


def test_the_full_text_groups_the_edges_and_keeps_one_row_for_each():
    text = catalog_query.query_text(_record(**MIXED))
    order = ["calls: 1 place(s), 1 link(s)", "outgoing: call step", "uses type/base or value: 1 place(s)", "outgoing: references Config",
             "called from: 3 place(s), 2 link(s)", "src/run.py:L40,L88 id=", "[resolved] ? src/run.py:L102 id=",
             "used as type/base or value in: 3 place(s), 2 link(s)", "src/types.py:L7,L9 id=", "links: checked by type, except"]
    places = [text.index(piece) for piece in order]
    assert places == sorted(places)
    assert text.count("\nincoming: ") == 4 and text.count("\noutgoing: ") == 2
