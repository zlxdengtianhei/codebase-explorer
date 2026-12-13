"""--page-briefs: off changes nothing; on adds a "How it works" section per page and main flows, pages unchanged."""

from __future__ import annotations

import importlib
import json
import re

from cbe import page_briefs
from cbe.api_completion import Completion

generator = importlib.import_module("cbe.generate")


def _catalog(units: dict, edges: list[tuple[str, str]], pages: dict[str, list[str]]) -> dict:
    return {"units": {uid: {"kind": kind, "ranges": [{"path": uid.split("::")[0], "lines": [[1, lines]]}],
                            "explain": f"`{uid.split('::')[-1]}` does one thing."}
                      for uid, (kind, lines) in units.items()},
            "symbols": {uid: {"unit": uid} for uid in units},
            "edges": {f"{s}->{t}": {"kind": "call", "source_symbol": s, "target_symbol": t, "path": s.split("::")[0]}
                      for s, t in edges},
            "nodes": {root: {"title": root.title(), "unit_ids": ids} for root, ids in pages.items()},
            "pages": {"mode": "budget", "pages": [{"root": root, "members": []} for root in pages]},
            "short_names": {uid: uid.split("::")[-1] for uid in units}}


def test_entries_rank_the_head_of_a_mechanism_configuration_and_entry_files_and_skip_tests() -> None:
    head, step, leaf, cfg, cli, test = ("src/a.py::function::run", "src/a.py::function::step",
                                        "src/a.py::function::leaf", "src/a.py::class::RetryConfig",
                                        "src/cli/main.py::function::_serve_cli", "tests/test_a.py::function::test_run")
    other = "src/b.py::function::caller"
    units = {head: ("function", 30), step: ("function", 20), leaf: ("function", 9), cfg: ("class", 40),
             cli: ("function", 25), test: ("function", 30), other: ("function", 10)}
    edges = [(other, head), (head, step), (step, leaf), (test, head), (test, cfg)]
    catalog = _catalog(units, edges, {"core": [head, step, leaf, cfg, cli, test], "rest": [other]})
    page_of = {uid: root for root, ids in page_briefs.page_units(catalog).items() for uid in ids}
    picked = page_briefs.entries(catalog, page_briefs.page_units(catalog)["core"], page_of,
                                 page_briefs.call_edges(catalog))
    assert picked[0] == head and test not in picked and leaf not in picked and step not in picked
    assert set(picked) == {head, cfg, cli}
    chains = page_briefs.chains([head, step, leaf, cfg, cli], picked, page_briefs.call_edges(catalog),
                                catalog["short_names"])
    assert chains == ["`run` -> `step` -> `leaf`"]


def test_a_configuration_type_shows_its_field_lines() -> None:
    source = "class RetryConfig(BaseModel):\n    \"\"\"doc\"\"\"\n\n    proxy: str | None = None\n" \
             "    max_retries: int = 10\n    def check(self):\n        return 1\n"
    text, count, shown = page_briefs._fields(source, [[1, 7]])
    assert "proxy: str | None = None" in text and "max_retries" in text and "return 1" not in text
    assert [a for a, _ in shown] == [1, 4, 5]


def test_check_keeps_asked_pages_drops_citations_outside_the_shown_lines_and_flags_unknown_names() -> None:
    batch = {"pages": [{"page": "core", "shown": [("a.py", 10, 20)], "known": ["run", "step"], "entries": []},
                       {"page": "rest", "shown": [], "known": [], "entries": []}]}
    value = {"pages": [{"page": "core", "brief": "`run` calls `step` with a limit of 3 (L12) and retries (L40); "
                                                  "`ghost` is never shown anywhere on this page."},
                       {"page": "rest", "brief": "too short"},
                       {"page": "other", "brief": "an answer for a page nobody asked about, long enough to pass"}]}
    got, missing = page_briefs.check(value, batch)
    assert set(got) == {"core"} and missing == ["rest"]
    assert "(L12)" in got["core"]["brief"] and "(L40)" not in got["core"]["brief"]
    assert got["core"]["dropped_cites"] == 1 and got["core"]["unknown_names"] == ["ghost"]


def test_flows_keep_known_pages_only() -> None:
    flows, bad = page_briefs.check_flows({"flows": [
        {"name": "Index", "text": "Documents enter on [[core]] and are stored by [[gone]] at the end of the run."},
        {"name": "", "text": "no name, dropped even though the text is long enough"}]}, {"core"})
    assert bad == 1 and flows == [{"name": "Index", "text": "Documents enter on [[core]] and are stored by  at the "
                                                            "end of the run."}]


def _answer(prompt: str) -> dict:
    if "Main flows" in prompt:
        page = re.search(r"^- ([^:\s]+): ", prompt.split("pages (id: title", 1)[1], re.MULTILINE).group(1)
        return {"flows": [{"name": "Booking", "text": f"A booking enters on [[{page}]] and is checked there, FLOW-1."}]}
    pages = re.findall(r"^=== page id: (.+)$", prompt, re.MULTILINE)
    return {"pages": [{"page": p, "brief": f"BRIEF-{i}: this part reserves a value and rejects negatives; "
                                           "an invented line (L999) is dropped."} for i, p in enumerate(pages)]}


def _run(tmp_path, monkeypatch, **options):
    from test_deepen import _repo
    from test_generate import _semantic_answer

    prompts: list[tuple[str, str]] = []

    def fake_invoke(**kwargs):
        prompts.append((kwargs["task"], kwargs["prompt"]))
        value = (_answer(kwargs["prompt"]) if kwargs["task"].startswith("briefs_")
                 else _semantic_answer(kwargs["prompt"]))
        from cbe.api_completion import _csv_row
        _csv_row(kwargs["csv_path"], {"task": kwargs["task"], "attempt": kwargs["attempt"], "input_tokens": 200,
                                      "output_tokens": 2, "cache_tokens": 0, "result": "ok", "seconds": 0.01})
        return Completion(value, None, json.dumps(value), {"input": 200, "output": 2, "cache": 0}, 0.01)

    monkeypatch.setattr(generator, "invoke", fake_invoke)
    repo, run_dir = _repo(tmp_path), tmp_path / "run"
    return repo, run_dir, generator.generate(repo, run_dir, model="example/model", jobs=1, **options), prompts


def _docs(run_dir):
    return {path.relative_to(run_dir / "docs").as_posix(): path.read_bytes()
            for path in (run_dir / "docs").rglob("*") if path.is_file()}


def test_off_by_default_writes_no_pass(tmp_path, monkeypatch) -> None:
    _repo_dir, run_dir, result, prompts = _run(tmp_path, monkeypatch)
    assert result["status"] == "complete" and "page_briefs" not in result
    assert not any(task.startswith("briefs_") for task, _ in prompts)
    assert not page_briefs.overlay_path(run_dir).exists()
    assert "How it works" not in "".join(t.decode("utf-8") for t in _docs(run_dir).values())


def test_resume_adds_briefs_and_flows_and_keeps_the_pages(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(page_briefs, "MIN_UNITS", 1)
    repo, run_dir, _result, prompts = _run(tmp_path, monkeypatch)
    before = _docs(run_dir)
    prompts.clear()
    again = generator.generate(repo, run_dir, model="example/model", jobs=1, resume=True, page_briefs=True)
    assert again["status"] == "complete" and again["page_briefs"]["briefed"] >= 1
    assert {task for task, _ in prompts} <= {f"briefs_{i}" for i in range(1, 20)} | {"briefs_flows"}
    assert "tests/test_core.py" not in "".join(text for _, text in prompts if "=== page id" in text)
    data = json.loads(page_briefs.overlay_path(run_dir).read_text(encoding="utf-8"))
    assert data["dropped_cites"] == len(data["pages"]) and data["flows"]
    after = _docs(run_dir)
    assert set(after) == set(before)
    changed = {name for name in after if after[name] != before[name]}
    assert {"RUN.md", "INDEX.md"} <= changed
    assert all(name.startswith("nodes/") or name in ("RUN.md", "INDEX.md") for name in changed)
    pages = "".join(after[name].decode("utf-8") for name in changed if name.startswith("nodes/"))
    assert "## How it works" in pages and "BRIEF-" in pages and "(L999)" not in pages
    index = after["INDEX.md"].decode("utf-8")
    assert index.index("## Main flows") < index.index("## Modules") and "FLOW-1" in index and "[[" not in index
    assert "Page briefs: " in after["RUN.md"].decode("utf-8")
    assert sum(1 for row in (run_dir / "calls.csv").read_text().splitlines() if row.startswith("briefs_")) \
        == len(prompts)


def test_the_main_flows_prompt_reads_the_run_overview(tmp_path) -> None:
    # The overview answer is read through run_records (host_run's own reader moved there in 4.1).
    from test_layers_o4 import _run

    run, _, _, _, _ = _run(tmp_path)
    assert isinstance(page_briefs._overview(run), str)
    assert page_briefs._overview(tmp_path / "no-run") == ""
