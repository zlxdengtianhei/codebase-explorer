"""A layer task that failed, was grouped by the program and built on, is answered on resume.

The layers above were planned on the program's groups. The model's groups have other ids, so
the layers above and the overview are asked again instead of naming groups that are gone
(a resumed run stopped with ``internal error: missing key g...``)."""

from __future__ import annotations

import json
from pathlib import Path

from cbe import host_run
from test_host_run import _answer


def _wide_repo(tmp_path: Path, files: int = 10) -> Path:
    """Files of four functions: the program's fallback makes one group per file, more than one top."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    for number in range(files):
        body = "".join(f"def step_{number}_{index}(value):\n    return value + {index}\n\n\n"
                       for index in range(4))
        (repo / "pkg" / f"part_{number}.py").write_text(body, encoding="utf-8")
    return repo


def _run(run_dir: Path, *, fail_layer: str | None = None) -> list[str]:
    handed: list[str] = []
    for _ in range(80):
        batch = host_run.next_tasks(run_dir)["tasks"]
        if not batch:
            break
        for item in batch:
            if item["task"] == fail_layer:
                host_run.submit(run_dir, item["task"],
                                error="output_limit:provider response was truncated")
                continue
            prompt = Path(item["prompt_file"]).read_text(encoding="utf-8")
            Path(item["output_file"]).write_text(json.dumps(_answer({"kind": item["kind"]}, prompt)),
                                                 encoding="utf-8")
            assert host_run.submit(run_dir, item["task"])["accepted"]
            handed.append(item["task"])
    return handed


def _state(run_dir: Path) -> dict:
    return json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))


def test_resumed_layer_answer_asks_the_layers_above_again(tmp_path: Path) -> None:
    run_dir = Path(host_run.plan(_wide_repo(tmp_path), tmp_path / "run", review="none", jobs=8)["run_dir"])
    _run(run_dir, fail_layer="layer_1_1")
    state = _state(run_dir)
    assert state["tasks"]["layer_1_1"]["status"] == "failed"
    assert state["tasks"]["layer_2_1"]["status"] == "done"  # built on the program's groups
    fallback_ids = set(json.loads((run_dir / "host/accepted/layer_2_1.json").read_text())["groups"][0]["members"])

    resumed = host_run.resume(run_dir)
    assert resumed["retried"] == ["layer_1_1"]
    handed = _run(run_dir)
    assert handed[0] == "layer_1_1"
    assert "layer_2_1" in handed and handed[-1] == "overview"  # asked again on the model's groups

    state = _state(run_dir)
    assert state["status"] == "complete" and state["verify"]["ok"], state["verify"]
    layer_1 = {group["id"] for group in json.loads((run_dir / "host/accepted/layer_1_1.json").read_text())["groups"]}
    assert not fallback_ids & layer_1
    for tid, task in state["tasks"].items():
        if task["kind"] == "layer" and task["level"] == 2:
            assert set(task["members"]) <= layer_1, tid


def test_render_while_the_failed_layer_is_asked_again(tmp_path: Path) -> None:
    """Between resume and the answer, the layers above are not shown on a layer missing groups.

    Two layer-1 chunks (more units than one chunk holds): the other chunk's groups stay shown."""
    run_dir = Path(host_run.plan(_wide_repo(tmp_path, files=33), tmp_path / "run", review="none",
                                 jobs=8)["run_dir"])
    _run(run_dir, fail_layer="layer_1_1")
    assert _state(run_dir)["tasks"]["layer_1_2"]["status"] == "done"
    assert _state(run_dir)["tasks"]["layer_2_1"]["status"] == "done"
    host_run.resume(run_dir)
    assert _state(run_dir)["tasks"]["layer_1_1"]["status"] == "pending"
    rendered = host_run.render(run_dir)
    assert rendered["status"] == "running"
    assert (run_dir / "docs" / "INDEX.md").is_file()
