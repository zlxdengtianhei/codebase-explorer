"""The grouping prompts carry the call counts the graph gives.

Layer 1 says how many calls stay inside each candidate group; the layers above say how often
one group of the layer below calls another. Both lines were never printed: layer 1 counted
only calls between candidates, and above it the calls were keyed by group id while the
blocks looked them up by the prompt's short labels (g1, g2 ...)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from cbe import host_run
from test_host_run import _answer, _graph_for


def _called_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Ten files of four functions; each calls the next in its file, the first calls the next file."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    paths, nodes, edges = [], [], []
    for number in range(10):
        lines = []
        for index in range(4):
            callee = f"step_{number}_{index + 1}" if index < 3 else "int"
            lines.append(f"def step_{number}_{index}(value):\n    return {callee}(value)\n\n\n")
            nodes.append({"id": f"n{number}_{index}", "kind": "function", "path": f"pkg/part_{number}.py",
                          "start_line": 1 + 4 * index, "end_line": 2 + 4 * index, "name": f"step_{number}_{index}"})
        path = f"pkg/part_{number}.py"
        (repo / path).write_text("".join(lines), encoding="utf-8")
        paths.append(path)
        edges += [{"id": f"e{number}_{index}", "kind": "call", "source": f"n{number}_{index}",
                   "target": f"n{number}_{index + 1}", "path": path, "line": 2 + 4 * index,
                   "status": "resolved"} for index in range(3)]
        if number < 9:
            edges.append({"id": f"x{number}", "kind": "call", "source": f"n{number}_0",
                          "target": f"n{number + 1}_0", "path": path, "line": 2, "status": "resolved"})
    graph = _graph_for(repo, paths)
    graph["nodes"], graph["edges"] = nodes, edges
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(graph), encoding="utf-8")
    return repo, graph_path


def test_layer_prompts_print_the_call_counts(tmp_path: Path) -> None:
    repo, graph_path = _called_repo(tmp_path)
    run = Path(host_run.plan(repo, tmp_path / "run", review="none", jobs=8, graph_path=graph_path)["run_dir"])
    prompts: dict[str, str] = {}
    for _ in range(60):
        batch = host_run.next_tasks(run)["tasks"]
        if not batch:
            break
        for item in batch:
            prompt = Path(item["prompt_file"]).read_text(encoding="utf-8")
            prompts[item["task"]] = prompt
            Path(item["output_file"]).write_text(json.dumps(_answer({"kind": item["kind"]}, prompt)),
                                                 encoding="utf-8")
            assert host_run.submit(run, item["task"])["accepted"]
    assert json.loads((run / "host/state.json").read_text())["status"] == "complete"
    assert re.search(r"(?m)^  calls inside this candidate: [1-9]", prompts["layer_1_1"]), prompts["layer_1_1"]
    upper = prompts["layer_2_1"]
    assert re.search(r"(?m)^calls out: g\d+ x[1-9]", upper), upper
    assert re.search(r"(?m)^called from: g\d+ x[1-9]", upper), upper
