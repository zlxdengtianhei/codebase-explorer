"""A re-ask after an ungrounded answer carries source, and a gap-fill with no source never stops the run.

The failure these tests pin: a part of a long file that holds only declarations (a C header's
enums, the regions of a single-include library) has no function, method or class. When its
first answer is rejected as ungrounded, no symbol is a "gap", so the old re-ask was a gap-fill
with an empty symbol list and no source text; the pre-flight refused it and stopped the whole
run, and ``--resume`` took the same path every time.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path

from cbe import host_run
from cbe.token_budget import count_text_tokens
from cbe.api_completion import Completion, _csv_row
from test_generate import _semantic_answer
from test_host_run import _prompt_symbols

generator = importlib.import_module("cbe.generate")
LIMIT = 2_000


def _header_repo(tmp_path: Path) -> Path:
    """One header over the read limit with enums only (no function, method or class), one helper."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    enums = "".join(f"enum Mode{i} {{\n" + "".join(f"    MODE_{i}_{n} = {n * 7},\n" for n in range(12)) + "};\n\n"
                    for i in range(40))
    (repo / "pkg" / "modes.h").write_text(enums, encoding="utf-8")
    (repo / "pkg" / "small.py").write_text("def tiny_helper():\n    return 1\n", encoding="utf-8")
    return repo


def _plan(tmp_path: Path) -> Path:
    run = tmp_path / "run"
    host_run.plan(_header_repo(tmp_path), run, review="none", host="api", driver="script",
                  batch_target_tokens=LIMIT * 4 // 5, batch_max_tokens=LIMIT)
    return run


def _ungrounded(prompt: str) -> dict:
    """Every explanation names a repository function that is not in its own source."""
    return {"units": [{"h": [number], "explain": "It calls tiny_helper to do its job."}
                      for number, _, _ in _prompt_symbols(prompt)]}


def _completion(kwargs: dict, value: dict) -> Completion:
    """One answered call, with its calls.csv row (the per-call delivery check reads usage)."""
    _csv_row(kwargs["csv_path"], {"task": kwargs["task"], "attempt": kwargs["attempt"], "input_tokens": 100_000,
                                  "output_tokens": 2, "cache_tokens": 0, "result": "ok", "seconds": 0.01})
    return Completion(value, None, json.dumps(value), {"input": 100_000, "output": 2, "cache": 0}, 0.01)


def _first_part_task(run: Path) -> str:
    state = json.loads((run / "host" / "state.json").read_text(encoding="utf-8"))
    number = next(row["number"] for row in state["modules"] if "part" in row)
    return f"module_{number + 1}"


def test_the_re_ask_of_an_ungrounded_declarations_only_part_carries_its_source(tmp_path: Path) -> None:
    run = _plan(tmp_path)
    task = _first_part_task(run)
    leased = {item["task"]: item for item in host_run.next_tasks(run, limit=8)["tasks"]}
    first, _ = host_run.completion_prompt(run, task)
    assert "PART 1 OF" in first and "SYMBOLS (this batch" in first
    Path(leased[task]["output_file"]).write_text(json.dumps(_ungrounded(first)), encoding="utf-8")
    result = host_run.submit(run, task)
    assert not result["accepted"] and result["error"].startswith("ungrounded:")

    again = {item["task"] for item in host_run.next_tasks(run, limit=8)["tasks"]}
    assert task in again
    prompt, source_tokens = host_run.completion_prompt(run, task)
    assert source_tokens > 0
    generator._verify_embedded_source(run, task, prompt, source_tokens)  # does not raise
    assert "MODE_0_3 = 21" in prompt and "names tiny_helper, not found in the source" in prompt


def test_generate_runs_past_an_ungrounded_declarations_only_part(tmp_path: Path, monkeypatch) -> None:
    run = _plan(tmp_path)
    sent: dict[tuple[str, int], str] = {}

    def fake_invoke(**kwargs):
        sent[(kwargs["task"], kwargs["attempt"])] = kwargs["prompt"]
        part = "PART " in kwargs["prompt"] and kwargs["attempt"] == 1
        return _completion(kwargs, _ungrounded(kwargs["prompt"]) if part else _semantic_answer(kwargs["prompt"]))

    monkeypatch.setattr(generator, "invoke", fake_invoke)
    result = generator.generate(Path(json.loads((run / "host" / "state.json").read_text())["repo"]), run,
                                model="example/model", jobs=2, resume=True)
    assert result["status"] == "complete" and "partial_reason" not in result
    re_asks = [prompt for (task, attempt), prompt in sent.items() if attempt == 2]
    assert re_asks and all("enum Mode" in prompt for prompt in re_asks)


def test_a_gap_fill_with_no_source_closes_its_task_and_the_run_goes_on(tmp_path: Path, monkeypatch) -> None:
    """The safety net: when a gap-fill still finds no source, only that task stays unexplained."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "jobs.py").write_text(
        "def alpha():\n    return 1\n\ndef beta():\n    return 2\n\ndef gamma():\n    return 3\n", encoding="utf-8")
    (repo / "lib").mkdir()
    (repo / "lib" / "other.py").write_text("def delta():\n    return 4\n", encoding="utf-8")
    run = tmp_path / "run"
    host_run.plan(repo, run, review="none", jobs=2, host="api", driver="script")
    real_prompt = host_run.completion_prompt

    def no_gap_source(run_dir, task_id):
        prompt, source = real_prompt(run_dir, task_id)
        return (prompt, 0) if "SYMBOLS STILL WITHOUT A DETAIL" in prompt else (prompt, source)

    def fake_invoke(**kwargs):
        value = _semantic_answer(kwargs["prompt"])
        if "def alpha" in kwargs["prompt"] and kwargs["attempt"] == 1:
            value["units"] = value["units"][:1]  # beta and gamma become gaps
        return _completion(kwargs, value)

    monkeypatch.setattr(host_run, "completion_prompt", no_gap_source)
    monkeypatch.setattr(generator, "invoke", fake_invoke)
    result = generator.generate(repo, run, model="example/model", jobs=1, resume=True)
    assert result["status"] == "complete" and "partial_reason" not in result
    state = json.loads((run / "host" / "state.json").read_text(encoding="utf-8"))
    [row] = state["gap_fill_unsourced"]
    task = state["tasks"][row["task"]]
    assert task["status"] == "done" and row["gaps"] == 2
    assert all(other["status"] == "done" for other in state["tasks"].values())
    assert sorted(flag for flag in task["flags"] if flag.startswith("unexplained: ")) == [
        "unexplained: pkg/jobs.py::function::beta", "unexplained: pkg/jobs.py::function::gamma"]
    assert any(flag.startswith("gap_source_missing:") for flag in task["flags"])
    assert "gap_source_missing" in (run / "progress.log").read_text(encoding="utf-8")
    assert "gap_fill_unsourced 1" in (run / "STATUS.md").read_text(encoding="utf-8")


def test_a_gap_fill_carries_every_segment_of_a_long_function(tmp_path: Path) -> None:
    """A declaration over the chunk size is cut into ``::s<N>`` segments, one symbol row; its gap-fill
    carried only the first segment's text, so the model saw half of the function it was asked about."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    body = "\n".join(f"    total += compute_{n}(value) * {n}" for n in range(1500))
    (repo / "pkg" / "jobs.py").write_text(
        "def alpha():\n    return 1\n\ndef beta(value):\n    total = 0\n" + body + "\n    return total\n",
        encoding="utf-8")
    run = tmp_path / "run"
    host_run.plan(repo, run, review="none", host="api", driver="script")
    [item] = host_run.next_tasks(run)["tasks"]
    first, _ = host_run.completion_prompt(run, item["task"])
    alpha = {"units": [{"h": [number], "explain": "Returns one."}
                       for number, _, name in _prompt_symbols(first) if name == "alpha"]}
    Path(item["output_file"]).write_text(json.dumps(alpha), encoding="utf-8")
    assert host_run.submit(run, item["task"])["error"].startswith("incomplete:")

    host_run.next_tasks(run)
    prompt, source_tokens = host_run.completion_prompt(run, item["task"])
    assert "SYMBOLS STILL WITHOUT A DETAIL" in prompt
    assert "compute_0(value)" in prompt and "compute_1499(value)" in prompt
    generator._verify_embedded_source(run, item["task"], prompt, source_tokens)
    beta = (repo / "pkg" / "jobs.py").read_text(encoding="utf-8").split("def beta", 1)[1]
    assert source_tokens >= count_text_tokens(beta) * 9 // 10


def test_a_host_gap_fill_lists_every_segment_of_a_long_function(tmp_path: Path) -> None:
    """``cbe host next`` names line spans instead of embedding source; for a segmented symbol it
    listed only the first segment's span, so the subagent read half of the function."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    body = "\n".join(f"    total += compute_{n}(value) * {n}" for n in range(1500))
    text = "def alpha():\n    return 1\n\ndef beta(value):\n    total = 0\n" + body + "\n    return total\n"
    (repo / "pkg" / "jobs.py").write_text(text, encoding="utf-8")
    last_line = text.count("\n")
    run = tmp_path / "run"
    host_run.plan(repo, run, review="none", host="test")
    [item] = host_run.next_tasks(run)["tasks"]
    first = Path(item["prompt_file"]).read_text(encoding="utf-8")
    alpha = {"units": [{"h": [number], "explain": "Returns one."}
                       for number, _, name in _prompt_symbols(first) if name == "alpha"]}
    Path(item["output_file"]).write_text(json.dumps(alpha), encoding="utf-8")
    assert host_run.submit(run, item["task"])["error"].startswith("incomplete:")

    [again] = host_run.next_tasks(run)["tasks"]
    prompt = Path(again["prompt_file"]).read_text(encoding="utf-8")
    spans = prompt.split("SOURCE FILES AND LINES (read only these spans):\n", 1)[1].split("\n\n", 1)[0]
    [row] = [line for line in spans.splitlines() if "jobs.py" in line]
    covered = [tuple(map(int, span.split("-L"))) for span in row.split("(", 1)[1].rstrip(")").lstrip("L").split(",L")]
    assert covered[0][0] == 4 and covered[-1][1] == last_line, row
