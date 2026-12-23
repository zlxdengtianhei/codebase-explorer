"""`--update`: a new run keeps what the code change did not touch and asks only for the rest."""
from __future__ import annotations

import importlib
import json
from pathlib import Path

from cbe.api_completion import Completion, _csv_row
from test_generate import _semantic_answer

generator = importlib.import_module("cbe.generate")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "jobs.py").write_text(
        "def reserve_run(value):\n    if value < 0:\n        raise ValueError('negative')\n    return value\n\n\n"
        "def release_run(value):\n    return value - 1\n\n\n"
        "def count_runs(values):\n    return len(values)\n",
        encoding="utf-8")
    (repo / "src" / "pkg" / "store.py").write_text(
        "class Store:\n    def put(self, key, value):\n        self.data[key] = value\n\n"
        "    def get(self, key):\n        return self.data.get(key)\n",
        encoding="utf-8")
    return repo


def _model(monkeypatch, calls: list[tuple[str, str]]):
    def fake(**kw):
        calls.append((kw["task"], kw["prompt"]))
        value = _semantic_answer(kw["prompt"])
        if "SYMBOLS" in kw["prompt"] and "units" in value:
            # Tie each explanation to the run that wrote it, so a kept one is recognisable.
            value = {"units": [{**unit, "explain": unit["explain"] + f" Written in call {len(calls)}."}
                               for unit in value["units"]]}
        _csv_row(kw["csv_path"], {"task": kw["task"], "attempt": kw["attempt"], "input_tokens": 500,
                                  "output_tokens": 2, "cache_tokens": 0, "result": "ok", "seconds": .01})
        return Completion(value, None, json.dumps(value), {"input": 500, "output": 2, "cache": 0}, .01)

    monkeypatch.setattr(generator, "invoke", fake)


def _explanations(run_dir: Path) -> dict[str, str]:
    units: dict[str, str] = {}
    for path in sorted((run_dir / "host" / "accepted").glob("module_*.json")):
        for unit in json.loads(path.read_text(encoding="utf-8"))["units"]:
            units[unit["id"]] = unit["explain"]
    return units


def test_an_update_after_a_one_function_change_asks_only_for_that_function(tmp_path, monkeypatch) -> None:
    repo = _repo(tmp_path)
    calls: list[tuple[str, str]] = []
    _model(monkeypatch, calls)
    first = generator.generate(repo, tmp_path / "run1", model="m", review="none", jobs=1)
    assert first["status"] == "complete"
    before = _explanations(tmp_path / "run1")
    first_calls = len(calls)

    jobs = repo / "src" / "pkg" / "jobs.py"
    # One body changes; a line added at the top moves every symbol below it.
    jobs.write_text("import os\n" + jobs.read_text(encoding="utf-8").replace("return value - 1", "return value - 2"),
                    encoding="utf-8")
    calls.clear()
    second = generator.generate(repo, tmp_path / "run2", model="m", review="none", jobs=1,
                                update_from=tmp_path / "run1")
    assert second["status"] == "complete"
    detail_prompts = [prompt for task, prompt in calls if task.startswith("module_")]
    assert len(detail_prompts) == 1
    assert "SYMBOLS STILL WITHOUT A DETAIL" in detail_prompts[0]
    assert "release_run" in detail_prompts[0]
    assert "reserve_run" not in detail_prompts[0] and "count_runs" not in detail_prompts[0]
    after = _explanations(tmp_path / "run2")
    changed = [uid for uid in after if after[uid] != before.get(uid)]
    assert [uid for uid in changed if "release_run" not in uid and "module_residual" not in uid] == []
    assert len(calls) < first_calls
    verify = json.loads((tmp_path / "run2" / "summary.json").read_text(encoding="utf-8"))
    assert verify["deterministic_checks_ok"] is True


def test_an_update_with_no_code_change_calls_no_model_and_keeps_every_page(tmp_path, monkeypatch) -> None:
    repo = _repo(tmp_path)
    calls: list[tuple[str, str]] = []
    _model(monkeypatch, calls)
    generator.generate(repo, tmp_path / "run1", model="m", review="none", jobs=1)
    calls.clear()
    second = generator.generate(repo, tmp_path / "run2", model="m", review="none", jobs=1,
                                update_from=tmp_path / "run1")
    assert second["status"] == "complete"
    assert calls == []
    from cbe import treename

    # Redirect stubs record a run's own render history (a page that moved between its renders).
    pages = lambda run: {path.relative_to(run / "docs").as_posix(): text
                         for path in (run / "docs" / "nodes").glob("*.md")
                         if not treename.is_redirect_stub(text := path.read_text(encoding="utf-8"))}
    assert pages(tmp_path / "run1") == pages(tmp_path / "run2")


def test_an_update_from_another_repository_is_refused(tmp_path, monkeypatch) -> None:
    import pytest

    from cbe import host_run

    calls: list[tuple[str, str]] = []
    _model(monkeypatch, calls)
    generator.generate(_repo(tmp_path), tmp_path / "run1", model="m", review="none", jobs=1)
    other = _repo(tmp_path / "other")
    with pytest.raises(host_run.HostRunError, match="same repository"):
        host_run.plan(other, tmp_path / "run2", update_from=tmp_path / "run1")


def test_an_update_compares_the_layers_once_all_changed_batches_are_back(tmp_path) -> None:
    # A host update run on a real repository re-asked every layer-1 chunk: the first gap batch
    # to come back triggered the layer comparison while the other batch was still out, so that
    # batch's units looked removed and its chunk was dirtied too.
    from cbe import host_run
    from test_host_run import _answer, _drive, _repo as host_repo

    repo = host_repo(tmp_path)
    first = Path(host_run.plan(repo, review="none", jobs=4, host="test", explain_tests=True)["run_dir"])
    _drive(first)
    jobs = repo / "src" / "pkg" / "jobs.py"
    jobs.write_text(jobs.read_text(encoding="utf-8").replace("raise ValueError('negative')",
                                                             "raise ValueError('below zero')"), encoding="utf-8")
    test = repo / "tests" / "test_jobs.py"
    test.write_text(test.read_text(encoding="utf-8").replace("== 1", "== 1 and True"), encoding="utf-8")
    planned = host_run.plan(repo, review="none", jobs=4, host="test", update_from=first)
    second = Path(planned["run_dir"])
    batch = host_run.next_tasks(second)["tasks"]
    detail = [item for item in batch if item["kind"] == "module"]
    assert len(detail) == 2, planned["update"]
    layer_tasks = lambda: {tid: task["status"] for tid, task in
                           json.loads((second / "host" / "state.json").read_text())["tasks"].items()
                           if task["kind"] in {"layer", "overview"}}
    kept = layer_tasks()
    def answer(item: dict) -> None:
        prompt = Path(item["prompt_file"]).read_text(encoding="utf-8")
        Path(item["output_file"]).write_text(json.dumps(_answer({"kind": "module"}, prompt)), encoding="utf-8")
        host_run.submit(second, item["task"])

    answer(detail[0])
    assert layer_tasks() == kept  # nothing is compared while a changed batch is still out
    answer(detail[1])
    _drive(second)
    log = (second / "progress.log").read_text(encoding="utf-8")
    assert log.count(" delta ") <= 1
    assert json.loads((second / "host" / "state.json").read_text())["status"] == "complete"


def test_an_update_keeps_module_code_and_grouped_units_and_asks_again_for_changed_module_code(
        tmp_path, monkeypatch) -> None:
    # The first host update kept 138 of 147 units though only one function and one import line
    # had changed: a unit that covers folded ids (a class segment, a file's other leftover
    # regions) was compared per table row, and those ids are no row. The changed file's module
    # code was then never asked for, since a gap-fill asks only for functions, methods, classes.
    # Here a module-level constant changes: its explanation is asked for again, nothing else.
    repo = _repo(tmp_path)
    (repo / "src" / "pkg" / "jobs.py").write_text(
        "LIMIT = 3\n\n" + (repo / "src" / "pkg" / "jobs.py").read_text(encoding="utf-8"), encoding="utf-8")
    calls: list[tuple[str, str]] = []

    def fake(**kw):
        calls.append((kw["task"], kw["prompt"]))
        value = _semantic_answer(kw["prompt"])
        if "SYMBOLS" in kw["prompt"] and "units" in value:
            import re
            extra = re.findall(r"(?m)^(\d+) module_(?:region|residual) (\S+)", kw["prompt"].split("SYMBOLS", 1)[1])
            value = {"units": value["units"] + [{"h": [int(n)], "explain": f"{name} module code sets limits."}
                                                for n, name in extra]}
        _csv_row(kw["csv_path"], {"task": kw["task"], "attempt": kw["attempt"], "input_tokens": 500,
                                  "output_tokens": 2, "cache_tokens": 0, "result": "ok", "seconds": .01})
        return Completion(value, None, json.dumps(value), {"input": 500, "output": 2, "cache": 0}, .01)

    monkeypatch.setattr(generator, "invoke", fake)
    generator.generate(repo, tmp_path / "run1", model="m", review="none", jobs=1)
    before = _explanations(tmp_path / "run1")
    assert any("module_region" in uid and "jobs.py" in uid for uid in before)
    jobs = repo / "src" / "pkg" / "jobs.py"
    jobs.write_text(jobs.read_text(encoding="utf-8").replace("LIMIT = 3", "LIMIT = 4"), encoding="utf-8")
    calls.clear()
    second = generator.generate(repo, tmp_path / "run2", model="m", review="none", jobs=1,
                                update_from=tmp_path / "run1")
    detail = [prompt for task, prompt in calls if task.startswith("module_")]
    assert len(detail) == 1 and "module_region LIMIT" in detail[0]
    assert "reserve_run" not in detail[0].split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1]
    after = _explanations(tmp_path / "run2")
    assert after["src/pkg/jobs.py::module_region::LIMIT"] != before["src/pkg/jobs.py::module_region::LIMIT"]
    assert {uid: text for uid, text in after.items() if "LIMIT" not in uid} == \
        {uid: text for uid, text in before.items() if "LIMIT" not in uid}
    assert second["status"] == "complete"


def test_an_update_asks_for_the_module_code_of_a_file_the_earlier_run_did_not_have(tmp_path, monkeypatch) -> None:
    # Measured on walker and beszel (two real upstream commits): a new file landed in a batch
    # whose other units were kept, and the follow-up asked only for its functions and methods;
    # its struct, impl and module-level regions stayed without prose, though a full run on the
    # same code explains them.
    repo = _repo(tmp_path)
    calls: list[tuple[str, str]] = []

    def fake(**kw):
        calls.append((kw["task"], kw["prompt"]))
        value = _semantic_answer(kw["prompt"])
        if "SYMBOLS" in kw["prompt"] and "units" in value:
            import re
            extra = re.findall(r"(?m)^(\d+) module_(?:region|residual) (\S+)", kw["prompt"].split("SYMBOLS", 1)[1])
            value = {"units": value["units"] + [{"h": [int(n)], "explain": f"{name} module code sets limits."}
                                                for n, name in extra]}
        _csv_row(kw["csv_path"], {"task": kw["task"], "attempt": kw["attempt"], "input_tokens": 500,
                                  "output_tokens": 2, "cache_tokens": 0, "result": "ok", "seconds": .01})
        return Completion(value, None, json.dumps(value), {"input": 500, "output": 2, "cache": 0}, .01)

    monkeypatch.setattr(generator, "invoke", fake)
    generator.generate(repo, tmp_path / "run1", model="m", review="none", jobs=1)
    (repo / "src" / "pkg" / "limits.py").write_text(
        "MAX_RUNS = 5\n\n\ndef cap_runs(value):\n    return min(value, MAX_RUNS)\n", encoding="utf-8")
    calls.clear()
    second = generator.generate(repo, tmp_path / "run2", model="m", review="none", jobs=1,
                                update_from=tmp_path / "run1")
    detail = [prompt for task, prompt in calls if task.startswith("module_")]
    assert len(detail) == 1
    asked = detail[0].split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1]
    assert "cap_runs" in asked and "module_region MAX_RUNS" in asked
    assert "reserve_run" not in asked
    assert "src/pkg/limits.py::module_region::MAX_RUNS" in _explanations(tmp_path / "run2")
    assert second["status"] == "complete"


def test_a_kept_grouping_task_carries_no_usage_into_the_new_run(tmp_path) -> None:
    # The cost report of a host update counted a kept layer-1 task at the earlier run's tokens.
    from cbe import host_run, usage
    from test_host_run import _drive, _repo as host_repo

    repo = host_repo(tmp_path)
    first = Path(host_run.plan(repo, review="none", jobs=4, host="test")["run_dir"])
    _drive(first)
    state = json.loads((first / "host" / "state.json").read_text())
    for task in state["tasks"].values():
        task["exact_usage"] = [{"input_tokens": 7, "output_tokens": 7, "model": "claude-sonnet-5-5"}]
    (first / "host" / "state.json").write_text(json.dumps(state))
    second = Path(host_run.plan(repo, review="none", jobs=4, host="test", update_from=first)["run_dir"])
    kept = json.loads((second / "host" / "state.json").read_text())["tasks"]
    assert all(not task.get("exact_usage") and task["attempts"] == 0 for task in kept.values())
    report = usage.cost(second)
    assert report["tasks"] == [] and report["subagent_runs"] == 0
