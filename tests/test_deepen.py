"""--explain-depth: off changes nothing; on rewrites only the key units and keeps the page boundaries."""

from __future__ import annotations

import importlib
import json
import re

import pytest

from cbe import deepen
from cbe.api_completion import Completion

generator = importlib.import_module("cbe.generate")

SOURCES = {
    "src/pkg/core.py": (
        "LIMIT = 3\n\n\n"
        "def reserve(value, retries=LIMIT):\n"
        "    if value < 0:\n"
        "        raise ValueError('negative')\n"
        "    return value\n"
    ),
    "src/pkg/api.py": (
        "from pkg.core import reserve\n\n\n"
        "def book(value):\n"
        "    return reserve(value)\n\n\n"
        "def cancel(value):\n"
        "    return reserve(-value)\n"
    ),
    "src/pkg/util.py": "def _helper(value):\n    return value\n",
}


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    for path, text in SOURCES.items():
        (repo / path).write_text(text, encoding="utf-8")
    (repo / "tests" / "test_core.py").write_text(
        "from pkg.core import reserve\n\n\ndef test_reserve():\n    assert reserve(1) == 1\n", encoding="utf-8")
    return repo


def _deep_answer(prompt: str) -> dict:
    ids = re.findall(r"^=== unit id: (.+)$", prompt, re.MULTILINE)
    first = int(re.search(r"^\s+(\d+)  ", prompt, re.MULTILINE).group(1))
    return {"units": [{"id": uid, "explain": f"`{uid.split('::')[-1]}` is a key unit DEEPENED-{i}; "
                                             f"the check sits at (L{first}) and an invented one at (L999)."}
                      for i, uid in enumerate(ids)] + [{"id": "not/asked.py::function::x", "explain": "x" * 80}]}


def _run(tmp_path, monkeypatch, **options):
    from test_generate import _semantic_answer

    prompts: list[tuple[str, str]] = []

    def fake_invoke(**kwargs):
        prompts.append((kwargs["task"], kwargs["prompt"]))
        value = (_deep_answer(kwargs["prompt"]) if kwargs["task"].startswith("deepen_")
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


def _catalog(units: dict, edges: list[tuple[str, str, str]], nodes: dict) -> dict:
    return {"units": {uid: {"kind": kind, "ranges": [{"path": uid.split("::")[0], "lines": [[1, lines]]}],
                            "explain": "short."} for uid, (kind, lines) in units.items()},
            "symbols": {uid: {"unit": uid} for uid in units},
            "symbol_index": {uid: {"node": node, "page": f"nodes/{node}.md"} for node, ids in nodes.items()
                             for uid in ids},
            "edges": {f"{s}->{t}": {"kind": kind, "source_symbol": s, "target_symbol": t, "path": s.split("::")[0]}
                      for s, t, kind in edges},
            "nodes": {node: {"title": node} for node in nodes}}


def test_select_ranks_use_from_other_files_skips_tests_and_caps_the_share() -> None:
    hub, local, lone, test_hub = ("a.py::function::hub", "b.py::function::local",
                                  "c.py::function::lone", "tests/t.py::function::hub_test")
    others = [f"d{i}.py::function::f{i}" for i in range(16)]
    units = {hub: ("function", 9), local: ("function", 9), lone: ("function", 40), test_hub: ("function", 5),
             **{uid: ("function", 2) for uid in others}}
    edges = [(uid, hub, "call") for uid in others[:3]] + [(test_hub, hub, "call")]
    edges += [("b.py::function::local", "b.py::function::local", "call")]          # self use never counts
    edges += [(uid, test_hub, "call") for uid in others]                           # a test file never counts
    edges += [("b.py::function::caller", local, "call")]                           # same file: user, not far
    catalog = _catalog(units, edges, {"n1": [hub, local], "n2": [lone, test_hub, *others]})
    catalog["units"]["b.py::function::caller"] = {"kind": "function", "explain": "",
                                                  "ranges": [{"path": "b.py", "lines": [[20, 22]]}]}
    catalog["symbols"]["b.py::function::caller"] = {"unit": "b.py::function::caller"}
    chosen = [row["id"] for row in deepen.select(catalog, 0.15)]
    assert chosen[0] == hub and test_hub not in chosen and len(chosen) == int(len(catalog["units"]) * 0.15)
    counts = deepen.usage_counts(catalog)
    assert counts[hub]["far_users"] == 4 and counts[local] == {"users": 1, "far_users": 0, "importers": 0}
    with pytest.raises(deepen.DeepenError):
        deepen.select(catalog, 0.2)


def test_check_keeps_asked_ids_only_and_drops_citations_outside_the_shown_lines() -> None:
    batch = {"units": [{"id": "a.py::function::f", "shown": [("a.py", 10, 20)]},
                       {"id": "a.py::function::g", "shown": [("a.py", 30, 31)]}]}
    value = {"units": [{"id": "a.py::function::f", "explain": "`f` checks the limit (L12) and (L40-L41) then returns."},
                       {"id": "a.py::function::g", "explain": "too short"},
                       {"id": "x.py::function::h", "explain": "an answer for a unit nobody asked about, long enough"}]}
    got, missing = deepen.check(value, batch)
    assert set(got) == {"a.py::function::f"} and missing == ["a.py::function::g"]
    assert got["a.py::function::f"] == {"explain": "`f` checks the limit (L12) and then returns.", "dropped_cites": 1}


def test_off_by_default_writes_no_pass(tmp_path, monkeypatch) -> None:
    _repo_dir, run_dir, result, prompts = _run(tmp_path, monkeypatch)
    assert result["status"] == "complete" and "explain_depth" not in result
    assert not any(task.startswith("deepen_") for task, _ in prompts)
    assert not deepen.overlay_path(run_dir).exists()
    assert "Explain depth" not in (run_dir / "docs" / "RUN.md").read_text(encoding="utf-8")


def test_resume_adds_the_pass_rewrites_key_units_and_keeps_page_boundaries(tmp_path, monkeypatch) -> None:
    repo, run_dir, result, prompts = _run(tmp_path, monkeypatch)
    before = _docs(run_dir)
    prompts.clear()
    again = generator.generate(repo, run_dir, model="example/model", jobs=1, resume=True, explain_depth=0.15)
    assert again["status"] == "complete"
    assert prompts and {task for task, _ in prompts} <= {f"deepen_{i}" for i in range(1, 10)}
    assert "tests/test_core.py" not in "".join(text.split("source (line numbers")[1] for _, text in prompts)
    data = json.loads(deepen.overlay_path(run_dir).read_text(encoding="utf-8"))
    assert data["units"] and data["dropped_cites"] == len(data["units"])        # every (L999) dropped
    assert "src/pkg/core.py::function::reserve" in data["units"]
    after = _docs(run_dir)
    assert set(after) == set(before)                                              # same pages, same names
    changed = {name for name in after if after[name] != before[name]}
    assert "RUN.md" in changed and all(name.startswith("nodes/") or name == "RUN.md" for name in changed)
    pages = "".join(after[name].decode("utf-8") for name in changed if name.startswith("nodes/"))
    assert "DEEPENED-" in pages and "(L999)" not in pages
    assert "Explain depth: " in after["RUN.md"].decode("utf-8")
    catalog = json.loads((run_dir / "catalog.json").read_text(encoding="utf-8"))
    assert "DEEPENED-" in catalog["units"]["src/pkg/core.py::function::reserve"]["explain"]
    assert again["explain_depth"]["rewritten"] == len(data["units"])
    assert sum(1 for row in (run_dir / "calls.csv").read_text().splitlines() if row.startswith("deepen_")) == len(prompts)


def test_share_out_of_range_is_refused(tmp_path) -> None:
    with pytest.raises(generator.GenerateError):
        generator.generate(tmp_path, tmp_path / "run", model="example/model", explain_depth=0.5)
