"""4.0.1: a ``::sN`` segment prints its own lines, a file ID lists its units, ``find`` shows a unit once.

4.0.0 re-parsed the live file and matched a segment by its declaration name, so ``source`` and
``query`` on ``Chart::s0`` printed the whole 1,160-line class; a file ID printed the whole file.
3.3.0 printed the recorded ranges; these tests hold 4.0.1 to that."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import catalog_query, cli, docs, grammars, source_context, symbols

PATH = "pkg/engine.py"


def _make_run(tmp_path: Path) -> tuple[Path, Path, dict]:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    body = "class Engine:\n    \"\"\"Engine.\"\"\"\n\n    LIMIT = 3\n\n" + "\n".join(
        f"    def step_{i}(self, x):\n        y = x + {i}\n        return y * {i}\n" for i in range(40))
    (repo / PATH).write_text(body + "\n\ndef helper():\n    return 1\n", encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    ctx = source_context.build_context(repo, [PATH], max_segment_bytes=600)
    (run / "context.json").write_text(json.dumps(ctx), encoding="utf-8")
    inv = symbols.inventory_from_context(ctx, [PATH])
    ids = {row["id"]: row for row in inv[PATH]["symbols"]}
    seg = next(sid for sid in ids if sid.endswith("::class::Engine::s0"))
    step0 = next(sid for sid in ids if sid.endswith("::method::Engine.step_0"))
    step1 = next(sid for sid in ids if sid.endswith("::method::Engine.step_1"))
    units = {
        seg: {"id": seg, "kind": "class", "explain": "Engine holds LIMIT and the step methods."},
        step1: {"id": step1, "kind": "method", "explain": "step_1 adds one and multiplies by one."},
    }
    dispositions = {sid: {"how": "index_only", "unit": None, "reason": "indexed"} for sid in ids}
    dispositions[seg] = {"how": "unit", "unit": seg}
    dispositions[step1] = {"how": "unit", "unit": step1}
    dispositions[step0] = {"how": "unit", "unit": step1}  # folded into the step_1 unit
    tree = {"nodes": [{"id": "core", "parent": None, "title": "Core", "capability": "Engine.",
                       "summary": "Engine.", "unit_ids": [seg, step1]}], "depends_on": []}
    (run / "host").mkdir()
    (run / "host" / "state.json").write_text(json.dumps({
        "repo": str(repo), "created_at": "2026-12-12T12:00:00Z", "snapshot_commit": "feedface"}), encoding="utf-8")
    docs.render(run_dir=run, source_root=repo, inventory=inv, units=units, dispositions=dispositions,
                tree=tree, languages={PATH: "python"}, context=ctx)
    return repo, run, {"seg": seg, "step0": step0, "step1": step1, "lines": ids}


def _headers(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("# ")]


def test_segment_source_prints_only_its_recorded_lines(tmp_path: Path, capsys) -> None:
    repo, run, ids = _make_run(tmp_path)
    (start, end), = ids["lines"][ids["seg"]]["lines"]
    assert end - start < 10, "fixture: the segment must be much shorter than the class"
    assert cli.main(["source", "--run-dir", str(run), "--id", ids["seg"]]) == 0
    out = capsys.readouterr().out
    assert _headers(out) == [f"# {PATH}:L{start}-L{end}"]
    assert len(out.splitlines()) == end - start + 2
    assert "def step_39" not in out

    record = catalog_query.query(run, ids["seg"])
    assert [(s["start_line"], s["end_line"], s["match_kind"]) for s in record["live_source"]] == [
        (start, end, "recorded_range")]


def test_segment_follows_its_declaration_when_the_file_changed(tmp_path: Path, capsys) -> None:
    repo, run, ids = _make_run(tmp_path)
    (start, end), = ids["lines"][ids["seg"]]["lines"]
    target = repo / PATH
    target.write_text("# added\n" * 5 + target.read_text(encoding="utf-8"), encoding="utf-8")
    assert cli.main(["source", "--run-dir", str(run), "--id", ids["seg"]]) == 0
    out = capsys.readouterr().out
    assert _headers(out) == [f"# {PATH}:L{start + 5}-L{end + 5}"]
    assert f"{start + 5}: class Engine:" in out


def test_recorded_range_outside_a_shrunk_file_is_an_error_not_the_whole_file(tmp_path: Path, capsys) -> None:
    repo, run, ids = _make_run(tmp_path)
    (start, end), = ids["lines"][ids["step1"]]["lines"]
    (repo / PATH).write_text("x = 1\n", encoding="utf-8")
    code = cli.main(["source", "--run-dir", str(run), "--id", ids["step1"]])
    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""


def test_file_id_lists_units_and_prints_the_file_only_when_asked(tmp_path: Path, capsys) -> None:
    repo, run, ids = _make_run(tmp_path)
    nlines = len((repo / PATH).read_text(encoding="utf-8").splitlines())

    record = catalog_query.query(run, PATH)
    assert not record.get("live_source")
    assert "--whole-file" in record["source_hint"]
    assert cli.main(["query", "--run-dir", str(run), PATH]) == 0
    text = capsys.readouterr().out
    assert "source_hint: whole file not printed" in text and "def step_39" not in text

    assert cli.main(["source", "--run-dir", str(run), "--id", PATH]) == 0
    listing = capsys.readouterr().out
    assert listing.splitlines()[0].startswith(f"# {PATH}: whole file not printed ({nlines} lines)")
    assert any(line.startswith(ids["seg"] + " | ") for line in listing.splitlines())
    assert "def step_39" not in listing

    assert cli.main(["source", "--run-dir", str(run), "--id", PATH, "--whole-file"]) == 0
    whole = capsys.readouterr().out
    assert _headers(whole) == [f"# {PATH}:L1-L{nlines}"]
    with (repo / PATH).open("a", encoding="utf-8") as handle:
        handle.write("EXTRA = 1\n")
    assert cli.main(["source", "--run-dir", str(run), "--id", PATH, "--whole-file"]) == 0
    assert _headers(capsys.readouterr().out) == [f"# {PATH}:L1-L{nlines + 1}"]


def test_find_shows_a_unit_once(tmp_path: Path) -> None:
    repo, run, ids = _make_run(tmp_path)
    rows = catalog_query.find(run, "Engine.step_")
    units = [catalog_query.query_catalog(run)["symbols"][row["id"]].get("unit") or row["id"] for row in rows]
    assert len(units) == len(set(units))
    assert not ({ids["step0"], ids["step1"]} <= {row["id"] for row in rows})


@pytest.mark.parametrize("name,status", [("python", "works"), ("go", "works"), ("cpp", "untested"),
                                         ("kotlin", "untested")])
def test_languages_say_which_call_graphs_we_checked(name: str, status: str) -> None:
    langs = {row["name"]: row for row in grammars.available_languages()["languages"]}
    assert langs[name]["call_graph"]["status"] == status


def test_member_of_a_segmented_class_slices_the_member(tmp_path: Path) -> None:
    repo, run, ids = _make_run(tmp_path)
    record = catalog_query.query(run, f"{PATH}::variable::Engine.LIMIT")
    assert record["id"] == ids["seg"] and record["member_target"]
    (slc,) = record["live_source"]
    assert slc["text"].strip() == "LIMIT = 3" and slc["match_kind"] == "class_attribute"


def test_member_resolved_to_a_file_keeps_its_slice(tmp_path: Path) -> None:
    repo, run, ids = _make_run(tmp_path)
    record = catalog_query.query(run, f"{PATH}::method::Missing.step_7")
    assert record["id"] == PATH and not record.get("source_hint")
    assert any("def step_7" in s["text"] for s in record["live_source"])
