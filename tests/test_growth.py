"""An update keeps the grouping it has: a new unit joins the group it is tied to, and only the
groups the change touched, and the parents whose child text changed, are asked again."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest

from cbe import host_run
from test_host_run import _answer


def _file(repo: Path, name: str, functions: list[str]) -> None:
    path = repo / "pkg" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"def {fn}(value):\n    return value + {index}\n\n\n"
                            for index, fn in enumerate(functions)), encoding="utf-8")


def _repo(tmp_path: Path, files: int = 12) -> Path:
    """Files of three functions; the test model makes a group of each three it is shown."""
    repo = tmp_path / "repo"
    for number in range(files):
        _file(repo, f"part_{number:02}.py", [f"step_{number:02}_{index}" for index in range(3)])
    return repo


def _by_file(prompt: str) -> dict:
    """The first grouping: one group per file, so a test can say where each unit was."""
    rows = re.findall(r"(?m)^[ \t]+(u\d+): (\S+) ·", prompt)
    files: dict[str, list[str]] = {}
    for label, name in rows:
        files.setdefault(name, []).append(label)
    return {"groups": [{"title": f"Work of {name[:-3]}", "capability": f"Does the work of {name[:-3]}.",
                        "summary": "Three steps. They add numbers.", "members": labels}
                       for name, labels in files.items()]}


_answer_task = _answer


def _play(run: Path, update=None, route=None) -> list[str]:
    """Play every task; ``update`` answers the ones that bring groups up to date, ``route`` the one
    that picks the parent of a new file (no usable answer when it is not given)."""
    handed = []
    for _ in range(60):
        batch = host_run.next_tasks(run)["tasks"]
        if not batch:
            break
        for item in batch:
            prompt = Path(item["prompt_file"]).read_text(encoding="utf-8")
            if "BRING THESE GROUPS UP TO DATE" in prompt and update:
                value = update(prompt)
            elif item["kind"] == "route" and route:
                value = route(prompt)
            elif item["kind"] == "layer" and "This is layer 1" in prompt and "BRING THESE" not in prompt:
                value = _by_file(prompt)
            else:
                value = _answer_task({"kind": item["kind"]}, prompt)
            Path(item["output_file"]).write_text(json.dumps(value), encoding="utf-8")
            host_run.submit(run, item["task"])
            handed.append(item["task"])
    return handed


def _run(run: Path, update=None, route=None) -> list[str]:
    handed = _play(run, update, route)
    state = json.loads((run / "host/state.json").read_text())
    assert state["status"] == "complete" and state["verify"]["ok"], state["verify"]
    return handed


def _first(tmp_path: Path, repo: Path) -> Path:
    run = Path(host_run.plan(repo, tmp_path / "run1", review="none", jobs=8)["run_dir"])
    _run(run)
    return run


def _update(tmp_path: Path, repo: Path, before: Path, update=None, name: str = "run2", route=None) -> tuple[Path, list[str]]:
    run = Path(host_run.plan(repo, tmp_path / name, review="none", jobs=8, update_from=before)["run_dir"])
    return run, _run(run, update, route)


def _catalog(run: Path) -> dict:
    return json.loads((run / "catalog.json").read_text())


def _where(run: Path) -> dict[str, str]:
    """``{function name: address of its group}``."""
    return {uid.split("::")[2]: row["node"] for uid, row in _catalog(run)["units"].items()}


def _nodes(run: Path) -> dict[str, dict]:
    return {nid: {key: node[key] for key in ("title", "capability", "summary", "parent")}
            for nid, node in _catalog(run)["nodes"].items()}


def _say(groups: list[dict]):
    return lambda prompt: {"groups": groups}


def test_a_new_function_joins_the_group_of_its_file_and_no_other_group_changes(tmp_path):
    repo = _repo(tmp_path)
    first = _first(tmp_path, repo)
    _file(repo, "part_07.py", ["step_07_0", "step_07_1", "step_07_2", "step_07_new"])
    second, handed = _update(tmp_path, repo, first)
    old, new = _where(first), _where(second)
    assert new["step_07_new"] == new["step_07_0"]
    assert {name: new[name] for name in old} == old
    assert _nodes(second) == _nodes(first)
    # The one group that changed was asked; its text still held, so nothing above it was.
    assert [task for task in handed if not task.startswith("module_")] == ["layer_1_1"]


def _in_two_chunks(tmp_path: Path) -> tuple[Path, Path, dict[str, int]]:
    """A finished map with more units than one grouping task holds, and a file of each task."""
    repo = _repo(tmp_path, files=50)
    first = _first(tmp_path, repo)
    tasks = json.loads((first / "host/state.json").read_text())["tasks"]
    chunk = {uid.split("::")[2]: tid for tid in ("layer_1_1", "layer_1_2") for uid in tasks[tid]["members"]}
    return repo, first, {tid: next(number for number in range(50) if chunk[f"step_{number:02}_0"] == tid)
                         for tid in ("layer_1_1", "layer_1_2")}


def _grow(repo: Path, number: int) -> None:
    _file(repo, f"part_{number:02}.py", [f"step_{number:02}_{index}" for index in (0, 1, 2, "new")])


def test_a_new_function_goes_to_its_own_chunk_not_to_the_first_changed_one(tmp_path, monkeypatch):
    # 4.2.2 put a new unit in the first task that holds a unit with a new explanation.
    repo, first, file_of = _in_two_chunks(tmp_path)
    changed, grown = file_of["layer_1_1"], file_of["layer_1_2"]
    path = repo / "pkg" / f"part_{changed:02}.py"
    path.write_text(path.read_text().replace("value + 0", "value - 9"), encoding="utf-8")
    _grow(repo, grown)

    def explain_anew(task, prompt):
        value = _answer(task, prompt)
        for unit in value.get("units", []):
            unit["explain"] = "Now " + unit["explain"]
        return value

    monkeypatch.setitem(globals(), "_answer_task", explain_anew)
    second, handed = _update(tmp_path, repo, first)
    where = _where(second)
    assert "layer_1_1" in handed  # the changed unit did send its own task back
    assert where[f"step_{grown:02}_new"] == where[f"step_{grown:02}_0"]


def test_a_new_function_goes_to_the_chunk_of_its_file_when_nothing_else_changed(tmp_path):
    # With no other change, 4.2.2 put a new unit in the last task.
    repo, first, file_of = _in_two_chunks(tmp_path)
    grown = file_of["layer_1_1"]
    _grow(repo, grown)
    second, _ = _update(tmp_path, repo, first)
    where = _where(second)
    assert where[f"step_{grown:02}_new"] == where[f"step_{grown:02}_0"]


def test_a_change_climbs_only_through_the_parents_whose_child_text_changed(tmp_path):
    repo = _repo(tmp_path)
    first = _first(tmp_path, repo)
    _file(repo, "part_07.py", ["step_07_0", "step_07_1"])
    asked = []

    def rewrite(prompt):
        asked.append(re.findall(r"(?m)^## (?:G\d+) — (.*)$", prompt))
        level = re.search(r"This is layer (\d)", prompt)[1]
        return {"groups": [{"group": "G1", "title": f"New name {level}", "capability": "Does less now.",
                            "summary": "Two steps. They add numbers."}]}

    second, handed = _update(tmp_path, repo, first, rewrite)
    old, new = _nodes(first), _nodes(second)
    touched = _where(first)["step_07_0"]
    parent = old[touched]["parent"]
    assert old[parent]["parent"] is not None  # a layer between the group and the whole
    assert [len(titles) for titles in asked] == [1, 1] and handed[-1] == "overview"
    # A new title does not move the page; only the group and its ancestors read differently.
    assert old.keys() == new.keys()
    changed = {nid for nid in old if old[nid] != new[nid]}
    assert changed <= {touched, parent, old[parent]["parent"]} and {touched, parent} <= changed
    assert new[touched]["title"] == "New name 1"


def test_a_group_that_outgrows_a_page_is_divided_in_place(tmp_path):
    repo = _repo(tmp_path)
    first = _first(tmp_path, repo)
    added = [f"extra_{index:02}" for index in range(11)]
    _file(repo, "part_07.py", ["step_07_0", "step_07_1", "step_07_2", *added])

    def divide(prompt):
        if "12: it may be divided" not in prompt:
            return {"groups": [{"group": "G1", "unchanged": True}]}
        rows = re.findall(r"(?m)^  (m\d+): .*?(step|extra)_", prompt)
        assert len(rows) == 14
        return {"groups": [{"group": "G1", "title": f"The {kind} part", "capability": f"Does {kind} work.",
                            "summary": "One job.", "members": [label for label, k in rows if k == kind]}
                           for kind in ("extra", "step")]}

    second, _ = _update(tmp_path, repo, first, divide)
    old, new = _where(first), _where(second)
    assert {name: new[name] for name in old} == old
    assert {new[name] for name in added} == {"the-extra-part"}
    assert _nodes(second)["the-extra-part"]["parent"] == _nodes(second)[new["step_07_0"]]["parent"]
    # The next update starts from these groups and addresses.
    third, handed = _update(tmp_path, repo, second, name="run3")
    assert not handed and _where(third) == new and _nodes(third) == _nodes(second)


def test_a_new_file_its_group_has_no_room_for_stands_beside_it(tmp_path):
    repo = _repo(tmp_path, files=20)
    first = _first(tmp_path, repo)
    _file(repo, "fresh.py", [f"fresh_{index:02}" for index in range(15)])
    prompts = []

    def write(prompt):
        prompts.append(prompt)
        labels = re.findall(r"(?m)^  (m\d+): \[new\] fresh.py", prompt)
        return {"groups": [{"group": "G1", "title": f"Fresh half {half}", "capability": "Does fresh work.",
                            "summary": "One job.", "members": part}
                           for half, part in enumerate((labels[:8], labels[8:]), 1)] if labels else
                [{"group": "G1", "unchanged": True}]}

    second, _ = _update(tmp_path, repo, first, write)
    old, new = _where(first), _where(second)
    assert {name: new[name] for name in old} == old
    assert {new[f"fresh_{index:02}"] for index in range(15)} == {"fresh-half-1", "fresh-half-2"}
    assert "no text yet" in prompts[0] and "part_" not in prompts[0]  # no older group is asked about
    assert all(_nodes(second)[nid] == node for nid, node in _nodes(first).items())


def test_new_files_that_arrive_together_do_not_overfill_the_group_they_join(tmp_path):
    repo = tmp_path / "repo"
    for number in range(8):
        _file(repo, f"part_{number:02}.py", [f"step_{number:02}_{index}" for index in range(6)])
    first = _first(tmp_path, repo)
    for name in ("alpha", "beta"):
        _file(repo, f"{name}.py", [f"{name}_{index}" for index in range(5)])
    text = {"title": "Late work", "capability": "Does late work.", "summary": "One job."}
    second, _ = _update(tmp_path, repo, first, lambda prompt: {"groups": [
        {"group": label, **(text if "no text yet" in rest else {"unchanged": True})}
        for label, rest in re.findall(r"(?m)^## (G\d+) — (.*)$", prompt)]})
    sizes = Counter(_where(second).values())
    # Six and five fit in one group; five more do not, so the second file stands beside it.
    assert sorted(sizes.values())[-2:] == [6, 11] and sizes["late-work"] == 5


def test_what_an_older_file_gained_counts_before_a_new_file_joins_its_group(tmp_path):
    repo = tmp_path / "repo"
    for number in range(8):
        _file(repo, f"part_{number:02}.py", [f"step_{number:02}_{index}" for index in range(6)])
    first = _first(tmp_path, repo)
    _file(repo, "alpha.py", [f"alpha_{index}" for index in range(5)])
    text = {"title": "Late work", "capability": "Does late work.", "summary": "One job."}
    say = lambda prompt: {"groups": [  # noqa: E731
        {"group": label, **(text if "no text yet" in rest else {"unchanged": True})}
        for label, rest in re.findall(r"(?m)^## (G\d+) — (.*)$", prompt)]}
    probe, _ = _update(tmp_path, repo, first, say, name="probe")
    where = _where(probe)
    number = next(int(name[5:7]) for name, node in where.items() if name.startswith("step_") and node == where["alpha_0"])
    _file(repo, f"part_{number:02}.py", [f"step_{number:02}_{index}" for index in range(10)])
    second, _ = _update(tmp_path, repo, first, say)
    # Six and the four its own file gained leave no room for five more: the new file stands beside it.
    sizes = Counter(_where(second).values())
    assert sizes[_where(second)[f"step_{number:02}_0"]] == 10 and sizes["late-work"] == 5


def test_a_parent_divided_in_place_is_not_asked_about_the_groups_that_left_it(tmp_path, monkeypatch):
    repo = _repo(tmp_path, files=36)

    def by_twelve(task, prompt):
        labels = re.findall(r"(?m)^## (g\d+) —", prompt)
        if task["kind"] != "layer" or not labels:
            return _answer(task, prompt)
        return {"groups": [{"title": f"Dozen {start // 12 + 1}", "capability": "Holds a dozen.", "summary": "Twelve jobs.",
                            "members": labels[start:start + 12]} for start in range(0, len(labels), 12)]}

    monkeypatch.setitem(globals(), "_answer_task", by_twelve)
    first = _first(tmp_path, repo)
    _file(repo, "fresh.py", [f"fresh_{index:02}" for index in range(10)])
    prompts = []

    def halve(prompt):
        prompts.append(prompt)
        text = {"group": "G1", "capability": "Does its half.", "summary": "One half."}
        labels = re.findall(r"(?m)^  (m\d+): ", prompt)
        return {"groups": [{**text, "title": f"Half {half}", "members": part}
                           for half, part in enumerate((labels[:7], labels[7:]), 1)] if labels
                else [{**text, "title": "Fresh work"}]}

    second, handed = _update(tmp_path, repo, first, halve)
    assert [re.search(r"This is layer (\d)", prompt)[1] for prompt in prompts] == ["1", "2"]
    assert not any("  - [gone]" in prompt for prompt in prompts) and handed.count("layer_2_1") == 1
    assert {"Half 1", "Half 2"} <= {node["title"] for node in _nodes(second).values()}


@pytest.mark.parametrize("regrouped", [False, True])
def test_an_overview_that_gets_no_answer_leaves_the_earlier_one_on_the_index(tmp_path, monkeypatch, regrouped):
    repo = _repo(tmp_path, files=4)
    first = _first(tmp_path, repo)
    before = "A tiny job reservation package."
    assert before in (first / "docs/INDEX.md").read_text()
    _file(repo, "part_03.py", ["step_03_0", "step_03_1"])
    for number in range(20, 26) if regrouped else ():
        _file(repo, f"part_{number}.py", [f"step_{number}_{index}" for index in range(3)])
    submit, asked = host_run.submit, []

    def no_overview(run, task):
        if task != "overview":
            return submit(run, task)
        asked.append((run / "host/tasks/overview.md").read_text())
        return submit(run, task, error="HTTP 503: no provider")

    monkeypatch.setattr(host_run, "submit", no_overview)
    renamed = {"group": "G1", "title": "New name", "capability": "Does less now.", "summary": "Two steps."}
    second = Path(host_run.plan(repo, tmp_path / "run2", review="none", jobs=8, update_from=first)["run_dir"])
    _play(second, _say([renamed]))
    assert before in (second / "docs/INDEX.md").read_text()
    assert "The overview is the earlier one because the `overview` task is failed" in (second / "docs/RUN.md").read_text()
    # The run still owes the overview; a grouping made anew does not ask whether the old text holds.
    summary = json.loads((second / "summary.json").read_text())
    assert summary["status"] == "partial" and "overview" in summary["pending"]
    assert ("OVERVIEW NOW" in asked[0]) == (not regrouped)


def _fresh_file(tmp_path: Path) -> tuple[Path, Path]:
    """A finished map of 20 files, and then a new file of 15 functions that nothing calls."""
    repo = _repo(tmp_path, files=20)
    first = _first(tmp_path, repo)
    _file(repo, "fresh.py", [f"fresh_{index:02}" for index in range(15)])
    return repo, first


def _in_thirds(prompt: str) -> dict:
    """Divide the new file's group into three; any other group still holds."""
    labels = re.findall(r"(?m)^  (m\d+): \[new\] fresh.py", prompt)
    return {"groups": [{"group": "G1", "title": f"Fresh third {start // 5 + 1}", "capability": "Does fresh work.",
                        "summary": "One job.", "members": labels[start:start + 5]} for start in (0, 5, 10)]
            if labels else [{"group": label, "unchanged": True} for label in re.findall(r"(?m)^## (G\d+) ", prompt)]}


def _ruled(first: Path, second: Path) -> tuple[str, str]:
    """The rule that placed the new file, and the parent of the group it named."""
    placed = json.loads((second / "host/state.json").read_text())["clustering"]["last_update"]["placed"]
    (gid, rule), = {tuple(where) for where in placed.values()}
    groups = json.loads((first / "host/accepted/layer_1_1.json").read_text())["groups"]
    member = next(group["members"][0] for group in groups if group["id"] == gid)
    return rule, _nodes(first)[_where(first)[member.split("::")[2]]]["parent"]


def _parents_of_fresh(run: Path) -> set[str]:
    where, nodes = _where(run), _nodes(run)
    leaves = {where[f"fresh_{index:02}"] for index in range(15)}
    assert len(leaves) == 3
    return {nodes[leaf]["parent"] for leaf in leaves}


def test_the_parts_of_a_new_file_share_one_parent(tmp_path):
    # Up to here each part but one named the new group it was divided from, which the layer above had
    # never seen: those parts went to the last group of that layer, away from the first.
    repo, first = _fresh_file(tmp_path)
    second, _ = _update(tmp_path, repo, first, _in_thirds)
    rule, parent = _ruled(first, second)
    assert rule == "same_directory" and _parents_of_fresh(second) == {parent}
    assert all(_nodes(second)[nid] == node for nid, node in _nodes(first).items())


def test_a_new_file_no_call_ties_to_the_map_goes_where_the_model_says(tmp_path):
    repo, first = _fresh_file(tmp_path)
    target = _nodes(first)[_where(first)["step_10_0"]]["parent"]
    title, prompts = _nodes(first)[target]["title"], []

    def route(prompt):
        prompts.append(prompt)
        return {"files": [{"file": "F1", "part": re.search(rf"(?m)^(P\d+): {re.escape(title)} ·", prompt)[1]}]}

    second, handed = _update(tmp_path, repo, first, _in_thirds, route=route)
    assert _parents_of_fresh(second) == {target} != {_ruled(first, second)[1]}
    assert handed.count("layer_route") == len(prompts) == 1
    assert handed.index("layer_1_1") < handed.index("layer_route") < handed.index("layer_2_1")
    # It reads one line for each part of the file and each parent, and no leaf group of the old map.
    assert "F1: pkg/fresh.py" in prompts[0] and prompts[0].count("Fresh third") == 3 and "Work of part_" not in prompts[0]
    # The next update keeps the answer and asks nothing.
    third, handed = _update(tmp_path, repo, second, name="run3")
    assert not handed and _parents_of_fresh(third) == {target}


@pytest.mark.parametrize("answer", [{}, {"files": "none"}, {"files": [{"file": "F1", "part": "P99"}]}, None])
def test_without_a_usable_choice_a_new_file_stays_where_the_rules_put_it(tmp_path, monkeypatch, answer):
    repo, first = _fresh_file(tmp_path)
    if answer is None:  # the provider gave no answer at all
        submit = host_run.submit
        monkeypatch.setattr(host_run, "submit", lambda run, task: submit(run, task, error="HTTP 503: no provider")
                            if task == "layer_route" else submit(run, task))
    second, handed = _update(tmp_path, repo, first, _in_thirds, route=lambda prompt: answer)
    assert handed.count("layer_route") == 2
    assert _parents_of_fresh(second) == {_ruled(first, second)[1]}
    flag = json.loads((second / "host/state.json").read_text())["tasks"]["layer_route"]["flags"][0]
    assert flag.startswith("placed by rule: F1 (pkg/fresh.py)") and ("HTTP 503" in flag) == (answer is None)


def test_a_new_file_that_calls_the_map_is_not_asked_about(tmp_path, monkeypatch):
    from cbe import aggregation

    repo, first = _fresh_file(tmp_path)
    monkeypatch.setattr(aggregation, "unit_edges", lambda records, table: [
        {"from": uid, "to": f"pkg/part_{(4, 11)[index % 2]:02}.py::function::step_{(4, 11)[index % 2]:02}_0",
         "kind": "call", "count": 1} for index, uid in enumerate(sorted(u for u in records if "fresh" in u)[:4])])
    second, handed = _update(tmp_path, repo, first, _in_thirds)
    # Two groups share its calls evenly, so its directory decides; the calls still say it is no stranger.
    rule, parent = _ruled(first, second)
    assert rule == "same_directory" and "layer_route" not in handed and _parents_of_fresh(second) == {parent}


def test_a_deleted_file_takes_its_group_away_and_a_moved_one_keeps_it(tmp_path):
    repo = _repo(tmp_path)
    first = _first(tmp_path, repo)
    (repo / "pkg" / "part_03.py").unlink()
    (repo / "pkg" / "part_05.py").rename(repo / "pkg" / "renamed.py")
    second, _ = _update(tmp_path, repo, first)
    old, new = _where(first), _where(second)
    assert old["step_03_0"] not in _nodes(second)
    assert new == {name: node for name, node in old.items() if not name.startswith("step_03")}


def test_without_a_usable_answer_the_group_keeps_its_text_and_names_what_joined(tmp_path):
    repo = _repo(tmp_path)
    first = _first(tmp_path, repo)
    _file(repo, "part_07.py", ["step_07_0", "step_07_1", "step_07_2", "step_07_new"])
    second, handed = _update(tmp_path, repo, first, _say([{"group": "G1", "title": "Half an answer"}]))
    node = _nodes(second)[_where(second)["step_07_new"]]
    assert handed.count("layer_1_1") == 2
    assert node["title"] == "Work of part_07" and "Also holds `step_07_new`" in node["capability"]


def test_an_answer_may_not_move_members_between_groups_or_lose_one(tmp_path):
    repo = _repo(tmp_path)
    first = _first(tmp_path, repo)
    _file(repo, "part_07.py", ["step_07_0", "step_07_1", "step_07_2", *[f"extra_{i}" for i in range(11)]])
    part = {"group": "G1", "title": "A part", "capability": "Does it.", "summary": "One job."}
    second, _ = _update(tmp_path, repo, first, lambda prompt: {"groups": (
        [{**part, "members": ["m1", "m2"]}, {**part, "members": ["m2", "m3"]}] if "12: it may be divided" in prompt
        else [{"group": "G1", "unchanged": True}])})
    assert len({_where(second)[name] for name in ("step_07_0", "extra_0", "extra_10")}) == 1


def test_a_code_base_that_mostly_changed_is_grouped_again(tmp_path):
    repo = _repo(tmp_path, files=4)
    first = _first(tmp_path, repo)
    for number in range(20, 26):
        _file(repo, f"part_{number}.py", [f"step_{number}_{index}" for index in range(3)])
    second, handed = _update(tmp_path, repo, first)
    state = json.loads((second / "host/state.json").read_text())
    assert state["clustering"]["last_update"]["reason"] == "regrouped"
    assert _where(second)["step_20_0"] == "work-of-part-20" and handed[-1] == "overview"


def test_an_update_reads_only_the_changed_part_of_a_long_file(tmp_path, monkeypatch):
    from cbe import batching

    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    body = lambda number, extra="": (f"def fn_{number:03}(value):\n    total = value{extra}\n" + "".join(
        f"    total += {number} * {line}\n" for line in range(20)) + "    return total\n\n\n")
    path = repo / "pkg" / "big.py"
    path.write_text("".join(body(n) for n in range(40)), encoding="utf-8")
    plan = dict(review="none", jobs=8, batch_target_tokens=1500, batch_max_tokens=2000)
    first = Path(host_run.plan(repo, tmp_path / "run1", **plan)["run_dir"])
    _run(first)
    assert sum("part" in row for row in json.loads((first / "host/state.json").read_text())["modules"]) > 2
    path.write_text("".join(body(n, " + 1" if n == 17 else "") for n in range(40)), encoding="utf-8")
    planned = host_run.plan(repo, tmp_path / "run2", update_from=first, **plan)
    assert planned["update"]["units_kept"] == planned["update"]["units_before"] - 1
    second = Path(planned["run_dir"])
    prompts = [Path(item["prompt_file"]).read_text() for item in host_run.next_tasks(second)["tasks"]]
    host_run.release(second)
    assert len(prompts) == 1 and "fn_017" in prompts[0] and "fn_016" not in prompts[0]
    _run(second)


# ------------------------------------------------------------------ the rules, one at a time


def _record(path: str, kind: str) -> dict:
    return {"kind": kind, "ranges": [{"path": path, "lines": [[1, 2]]}], "summary": ""}


def _place(old: dict[str, str], new: list[str], calls=(), gone=None) -> dict:
    from cbe import placement

    records = {uid: _record(uid.split("::")[0], uid.split("::")[1]) for uid in [*old, *new]}
    edges = [{"from": a, "to": b, "kind": "call", "count": 1} for a, b in calls]
    return placement.place(set(new), records, old, edges, gone)


OLD = {"a/x.py::class::Box": "g1", "a/x.py::method::Box.put": "g1", "a/x.py::function::load": "g2",
       "a/x.py::function::save": "g2", "a/y.py::function::parse": "g3", "a/y.py::function::scan": "g3",
       "b/z.py::function::send": "g4", "b/z.py::function::recv": "g4", "a/w.py::function::one": "g3"}


@pytest.mark.parametrize("new, calls, gone, expected", [
    (["a/x.py::method::Box.get"], [("a/x.py::method::Box.get", "a/x.py::function::load")], None, ("g1", "same_class")),
    (["a/x.py::function::sync"], [("a/x.py::function::sync", "b/z.py::function::send")], None, ("g2", "same_kind")),
    (["a/new.py::function::go"], [("a/new.py::function::go", "b/z.py::function::send"),
                                  ("b/z.py::function::recv", "a/new.py::function::go"),
                                  ("a/new.py::function::go", "a/y.py::function::scan")], None, ("g4", "calls")),
    (["a/new.py::function::go"], [("a/new.py::function::go", "b/z.py::function::send"),
                                  ("a/new.py::function::go", "a/y.py::function::scan")], None, ("g3", "same_directory")),
    (["a/new.py::function::go"], [], None, ("g3", "same_directory")),
    (["a/deep/er/new.py::function::go"], [], None, ("g1", "nearest")),
    (["c/moved.py::function::old"], [], {"b/gone.py::function::old": "g4"}, ("g4", "moved")),
    (["b/box.h::class::parse"], [], None, ("g4", "same_directory")),
])
def test_each_placement_rule(new, calls, gone, expected):
    assert _place(OLD, new, calls, gone) == {new[0]: expected}


def test_a_header_joins_its_source_and_a_test_its_subject():
    old = {"src/io.c::function::flush": "g1", "src/net.c::function::open": "g2", "lib/q.py::function::push": "g3"}
    assert _place(old, ["include/io.h::function::flush"]) == {"include/io.h::function::flush": ("g1", "linked")}
    assert _place(old, ["tests/test_q.py::function::push"]) == {"tests/test_q.py::function::push": ("g3", "linked")}


def test_units_that_arrive_together_stay_together():
    new = ["b/fresh.py::class::Job", "b/fresh.py::method::Job.run", "b/fresh.py::function::main"]
    calls = [("b/fresh.py::method::Job.run", "a/y.py::function::parse"), ("b/fresh.py::function::main", "a/y.py::function::scan")]
    assert set(_place(OLD, new, calls).values()) == {("g3", "calls")}
    member = ["a/x.py::class::Bag", "a/x.py::method::Bag.put"]  # a new class in a known file
    assert len(set(_place(OLD, member).values())) == 1


def test_the_route_task_has_a_row_of_its_own_in_the_token_report(tmp_path):
    from cbe import run_report

    rows = ("layer_1_1,100,0,7", "layer_route,40,0,3", "layer_2_1,50,0,5", "module_1,10,0,2", "overview,10,0,1")
    (tmp_path / "calls.csv").write_text("task,input_tokens,cache_tokens,output_tokens\n" + "\n".join(rows) + "\n")
    report = run_report._provider_usage(tmp_path, {"tasks": {}})
    assert report["output_by_kind"] == {"detail": 2, "layer": 12, "overview": 1, "route": 3}


def test_the_leftover_code_of_a_file_is_not_a_unit_that_moved():
    # tsdown C2->C3: every file has a ``module_residual::residual``. That of the new resolve.ts was taken for the one
    # preprocessors.ts had lost, pulled the file apart and pushed a full group over its limit.
    css, new = "css/src/preprocessors.ts", "css/src/resolve.ts"
    old = {f"{css}::function::step{index}": "url" for index in range(12)} | {"css/src/index.ts::function::main": "main"}
    fresh = [f"{new}::module_residual::residual::7bd2dead",
             *(f"{new}::function::{name}" for name in ("getCssResolver", "getSassResolver", "resolveWithResolver"))]
    placed = _place(old, fresh, calls=[(f"{css}::function::step1", fresh[1])], gone={f"{css}::module_residual::residual::0ld": "url"})
    assert set(placed) == set(fresh) and set(placed.values()) == {("url", "calls")}


def test_a_new_file_with_leftover_code_of_its_own_stands_beside_the_full_group(tmp_path, monkeypatch):
    def explain_all(task, prompt):
        if task["kind"] != "module" or "SYMBOLS STILL WITHOUT A DETAIL" not in prompt:
            return _answer(task, prompt)
        listed = prompt.split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1].split("\n\n", 1)[0]
        return {"units": [{"h": [int(number)], "explain": "It does one job."} for number in re.findall(r"(?m)^(\d+) ", listed)]}

    monkeypatch.setitem(globals(), "_answer_task", explain_all)
    repo = _repo(tmp_path)
    text = "import os\n\n\n" + "".join(f"def old_{index:02}(value):\n    return value + {index}\n\n\n" for index in range(11)) + "print(os)\n"
    (repo / "pkg" / "full.py").write_text(text, encoding="utf-8")
    first = _first(tmp_path, repo)
    # The leftover code of full.py changes with its import; fresh.py brings leftover code too, and calls full.py.
    (repo / "pkg" / "full.py").write_text(text.replace("import os", "import re, os"), encoding="utf-8")
    (repo / "pkg" / "fresh.py").write_text("import sys\nfrom pkg.full import old_00\n\n\n" + "".join(
        f"def fresh_{index}(value):\n    return old_00(value)\n\n\n" for index in range(3)) + "print(sys)\n", encoding="utf-8")
    second, _ = _update(tmp_path, repo, first, lambda prompt: {"groups": [
        {"group": label, "title": f"Fresh work {label}", "capability": "Does fresh work.", "summary": "One job."}
        if "no text yet" in head else {"group": label, "unchanged": True}
        for label, head in re.findall(r"(?m)^## (G\d+) — (.*)$", prompt)]})
    node = {uid: row["node"] for uid, row in _catalog(second)["units"].items()}
    full, fresh = ({at for uid, at in node.items() if uid.startswith(f"pkg/{name}.py")} for name in ("full", "fresh"))
    assert len(full) == len(fresh) == 1 and full != fresh
    assert full == {_where(first)["old_00"]}


def test_a_named_constant_that_moved_to_another_file_keeps_its_group():
    gone = {"css/src/plugin.ts::module_region::CSS_LANGS_RE": "g4", "css/src/plugin.ts::module_residual::residual": "g1"}
    new = "css/src/utils.ts::module_region::CSS_LANGS_RE"
    assert _place(OLD, [new], gone=gone) == {new: ("g4", "moved")}


# ------------------------------------------------------- a function and what is declared inside it


def _plugin(hooks: list[str], helpers: int) -> str:
    return ("export function CssPlugin(config: number) {\n  return {\n    name: 'css',\n    buildStart() {\n      return config\n    },\n"
            + "".join(f"    {hook}: {{\n      handler(id: string) {{\n        return id + '{hook}'\n      }},\n    }},\n" for hook in hooks)
            + "  }\n}\n" + "".join(f"\nexport function helper{index}(value: number) {{\n  return value + {index}\n}}\n"
                                   for index in range(helpers)))


def _node_of(run: Path) -> dict[str, str]:
    return {uid: row["node"] for uid, row in _catalog(run)["units"].items()}


def _part(title: str, members: list[str]) -> dict:
    return {"group": "G1", "title": title, "capability": f"Does {title}.", "summary": "One job.", "members": members}


def test_a_divided_group_keeps_a_function_and_its_hooks_in_one_part(tmp_path):
    # tsdown C0->C3: ``CssPlugin`` and its ``handler`` hooks went to two groups, then to two pages.
    repo = _repo(tmp_path)
    path = repo / "pkg" / "plugin.ts"
    path.write_text(_plugin(["transform"], 8), encoding="utf-8")
    first = _first(tmp_path, repo)
    path.write_text(_plugin(["transform", "resolveId", "load"], 9), encoding="utf-8")
    prompts = []

    def divide(prompt):
        rows = re.findall(r"(?m)^  (m\d+): .*?plugin\.ts · (\S+)", prompt)
        if not rows:
            return {"groups": [{"group": "G1", "unchanged": True}]}
        prompts.append(prompt)
        inside = [label for label, name in rows if name.startswith("CssPlugin.") or len(prompts) > 1 and name == "CssPlugin"]
        return {"groups": [_part("Plugin work", inside), _part("Helper work", [label for label, _ in rows if label not in inside])]}

    second, _ = _update(tmp_path, repo, first, divide)
    where = _node_of(second)
    nested = {uid for uid in where if "::CssPlugin" in uid}
    assert len(nested) == 5 and len({where[uid] for uid in nested}) == 1
    assert len({at for uid, at in where.items() if "plugin.ts" in uid}) == 2  # the group is divided, elsewhere
    assert len(prompts) == 2  # the first answer took the function away from its hooks
    labels = [label for label, name in re.findall(r"(?m)^  (m\d+): .*?plugin\.ts · (\S+)", prompts[0]) if name.startswith("CssPlugin")]
    assert f"Keep in one part: {', '.join(labels)} (" in prompts[0] and prompts[0].count("Keep in one part") == 1


def test_a_group_whose_last_answer_parts_a_function_from_its_hooks_stays_whole(tmp_path):
    repo = _repo(tmp_path)
    path = repo / "pkg" / "plugin.ts"
    path.write_text(_plugin(["transform"], 8), encoding="utf-8")
    first = _first(tmp_path, repo)
    path.write_text(_plugin(["transform", "resolveId", "load"], 9), encoding="utf-8")

    def apart(prompt):
        rows = re.findall(r"(?m)^  (m\d+): .*?plugin\.ts · (\S+)", prompt)
        inside = [label for label, name in rows if name.startswith("CssPlugin.")]
        return {"groups": [_part("Plugin work", inside), _part("Helper work", [label for label, _ in rows if label not in inside])]
                if rows else [{"group": "G1", "unchanged": True}]}

    second, _ = _update(tmp_path, repo, first, apart)
    assert {at for uid, at in _node_of(second).items() if "plugin.ts" in uid} == {
        at for uid, at in _node_of(first).items() if "plugin.ts" in uid}


def test_a_divided_parent_keeps_the_groups_of_one_function_in_one_part(tmp_path, monkeypatch):
    # A map made by 4.6.0 may have ``CssPlugin`` in one group and its hooks in another; the layer above keeps the two together.
    repo = _repo(tmp_path, files=30)
    (repo / "pkg" / "plugin.ts").write_text(_plugin(["transform", "load"], 1), encoding="utf-8")

    def hooks_apart(prompt):
        rows = re.findall(r"(?m)^[ \t]+(u\d+): (\S+) · (\S+)", prompt)
        files: dict[str, list[str]] = {}
        for label, name, symbol in rows:
            files.setdefault("hooks.ts" if symbol.startswith("CssPlugin.") else name, []).append(label)
        return {"groups": [{"title": f"Work of {name.split('.')[0]}", "capability": f"Does the work of {name}.",
                            "summary": "It adds numbers.", "members": labels} for name, labels in files.items()]}

    def by_twelve(task, prompt):
        labels = re.findall(r"(?m)^## (g\d+) — (.*)$", prompt)
        if task["kind"] != "layer" or not labels:
            return _answer(task, prompt)
        order = [label for label, _ in sorted(labels, key=lambda row: not re.search("plugin|hooks|part_00", row[1]))]
        return {"groups": [{"title": f"Dozen {start // 12 + 1}", "capability": "Holds a dozen.", "summary": "Twelve jobs.",
                            "members": order[start:start + 12]} for start in range(0, len(order), 12)]}

    monkeypatch.setitem(globals(), "_by_file", hooks_apart)
    monkeypatch.setitem(globals(), "_answer_task", by_twelve)
    first = _first(tmp_path, repo)
    parent = lambda run: {uid: _nodes(run)[at]["parent"] for uid, at in _node_of(run).items() if "::CssPlugin" in uid}
    assert len(set(_node_of(first)[uid] for uid in parent(first))) == 2 and len(set(parent(first).values())) == 1
    _file(repo, "part_00.py", ["step_00_0", "step_00_1", "step_00_2", *(f"extra_{index:02}" for index in range(11))])
    asked = []

    def divide(prompt):
        rows = re.findall(r"(?m)^  (m\d+): (.*)$", prompt)
        if not rows:
            return {"groups": [{"group": label, "unchanged": True} for label in re.findall(r"(?m)^## (G\d+) —", prompt)]}
        if "This is layer 1" in prompt:
            extra = [label for label, text in rows if "extra_" in text]
            return {"groups": [_part("Step work", [label for label, _ in rows if label not in extra]), _part("Extra work", extra)]}
        asked.append(prompt)
        near = [label for label, text in rows if "plugin" in text or len(asked) > 1 and "hooks" in text]
        near += [label for label, text in rows if "part_" in text][:3]
        return {"groups": [_part("Near half", near), _part("Far half", [label for label, _ in rows if label not in near])]}

    second, _ = _update(tmp_path, repo, first, divide)
    assert len(set(parent(second).values())) == 1
    assert len(asked) == 2 and "Keep in one part: " in asked[0]


@pytest.mark.parametrize("members, records, expected", [
    # The outer function, its segments' unit and its hooks; the helper stays free, another file's namesake too.
    (["a.ts::function::Outer::s0", "a.ts::method::Outer.run", "a.ts::function::help", "b.ts::method::Outer.run"], {}, [[0, 1]]),
    # Hooks whose function is in another group, and leftover code, tie nothing.
    (["a.ts::method::Outer.run", "a.ts::method::Outer.stop", "a.ts::module_residual::residual::1", "a.ts::module_residual::residual::2"], {}, []),
    # A group unit is tied by the symbols it explains.
    (["grp:outer", "a.ts::method::Outer.run", "a.ts::function::help", "a.ts::function::more"],
     {"grp:outer": {"members": ["a.ts::class::Outer", "a.ts::function::tail"]}}, [[0, 1]]),
    # The rest would be a part of one: the set may be divided.
    (["a.ts::class::Outer", "a.ts::method::Outer.run", "a.ts::function::help"], {}, []),
    # A class larger than a group may be divided.
    (["a.ts::class::Big", *(f"a.ts::method::Big.m{index}" for index in range(12)), "a.ts::function::x", "a.ts::function::y"], {}, []),
    # Dividing it leaves whole what is declared inside one of its methods, and a class inside a namespace of that size.
    (["a.ts::class::Big", "a.ts::method::Big.m0", "a.ts::function::Big.m0.step", *(f"a.ts::method::Big.m{index}" for index in range(1, 12)),
      "a.ts::function::x"], {}, [[1, 2]]),
    (["a.ts::class::Work.Parser::s0", *(f"a.ts::function::Work.helper{index}" for index in range(11)), "a.ts::method::Work.Parser.run",
      "a.ts::namespace::Work::s0"], {}, [[0, 12]]),
    (["a.ts::class::Work.Left", "a.ts::method::Work.Left.run", "a.ts::class::Work.Right", "a.ts::method::Work.Right.run",
      "a.ts::method::Work.Right.stop", *(f"a.ts::function::Work.helper{index}" for index in range(9)), "a.ts::namespace::Work"], {}, [[0, 1], [2, 3, 4]]),
    # Three deep: the largest that fits is the one that is held.
    (["a.ts::namespace::A", *(f"a.ts::function::A.f{index}" for index in range(12)), "a.ts::namespace::A.B", "a.ts::class::A.B.C",
      "a.ts::method::A.B.C.run", "a.ts::function::A.B.more"], {}, [[13, 14, 15, 16]]),
    (["a.ts::namespace::A", "a.ts::namespace::A.B", *(f"a.ts::function::A.B.f{index}" for index in range(12)), "a.ts::class::A.B.C",
      "a.ts::method::A.B.C.run"], {}, [[14, 15]]),
    # A namespace that fits is held whole, once; one that leaves the others no part of their own gives way to its class.
    (["a.ts::namespace::Work", "a.ts::class::Work.Parser", "a.ts::method::Work.Parser.run", "a.ts::function::x", "a.ts::function::y"], {}, [[0, 1, 2]]),
    (["a.ts::namespace::Work", "a.ts::class::Work.Parser", "a.ts::method::Work.Parser.run", "a.ts::function::Work.more", "a.ts::function::x"],
     {}, [[1, 2]]),
])
def test_what_a_division_keeps_together(members, records, expected):
    from cbe import group_update

    found = group_update._inseparable({"members": members}, 1, records, {})
    assert found == [[members[index] for index in row] for row in expected]
    # The layer above: each unit in a group of its own.
    subtrees = {f"g{index}": [uid] for index, uid in enumerate(members)}
    assert group_update._inseparable({"members": list(subtrees)}, 2, records, subtrees) == [[f"g{i}" for i in row] for row in expected]


def test_an_outer_set_that_fits_is_held_before_an_inner_one_of_another_file():
    from cbe import group_update

    # g2 holds code of both files: with {g2, g3} joined first there would be no room for the whole of W.
    subtrees = {"g0": ["a.ts::namespace::W"], "g1": ["a.ts::function::W.a"], "g2": ["a.ts::function::W.b", "b.ts::method::Z.Q.run"],
                "g3": ["b.ts::class::Z.Q", "b.ts::namespace::Z"], "g4": ["b.ts::function::Z.f"]}
    assert group_update._inseparable({"members": list(subtrees)}, 2, {}, subtrees) == [["g0", "g1", "g2"]]


def test_a_class_in_a_namespace_too_large_for_one_group_stays_with_its_method(tmp_path):
    def source(helpers):
        return ("export namespace Work {\n  export class Parser {\n    run() { return 7 }\n  }\n"
                + "".join(f"  export function helper{index}() {{ return {index} }}\n" for index in range(helpers)) + "}\n")

    repo = _repo(tmp_path)
    path = repo / "pkg" / "plugin.ts"
    path.write_text(source(3), encoding="utf-8")
    first = _first(tmp_path, repo)
    path.write_text(source(11), encoding="utf-8")
    prompts = []

    def divide(prompt):
        rows = re.findall(r"(?m)^  (m\d+): .*?plugin\.ts · (\S+)", prompt)
        if not rows:
            return {"groups": [{"group": "G1", "unchanged": True}]}
        prompts.append(prompt)
        near = [label for label, name in rows if name.endswith(".run") or len(prompts) > 1 and name == "Work.Parser"
                or re.fullmatch(r"Work\.helper[0-5]", name)]
        return {"groups": [_part("Near work", near), _part("Other work", [label for label, _ in rows if label not in near])]}

    second, _ = _update(tmp_path, repo, first, divide)
    where = {uid: at for uid, at in _node_of(second).items() if "plugin.ts" in uid}
    assert len({at for uid, at in where.items() if "Work.Parser" in uid}) == 1 and len(set(where.values())) == 2
    assert len(prompts) == 2 and prompts[0].count("Keep in one part: ") == 1


@pytest.mark.parametrize("members", [42, 1.5, True, "m1", {"m1": "m2"}, [1, 2], [["m1"], ["m2"]], [None], None])
def test_a_part_whose_members_are_no_list_of_labels_is_asked_again(tmp_path, members):
    repo = _repo(tmp_path)
    path = repo / "pkg" / "plugin.ts"
    path.write_text(_plugin(["transform"], 8), encoding="utf-8")
    first = _first(tmp_path, repo)
    path.write_text(_plugin(["transform", "resolveId", "load"], 9), encoding="utf-8")
    asked = []

    def broken(prompt):
        rows = [label for label, _ in re.findall(r"(?m)^  (m\d+): .*?plugin\.ts · (\S+)", prompt)]
        if not rows:
            return {"groups": [{"group": label, "unchanged": True} for label in re.findall(r"(?m)^## (G\d+) —", prompt)]}
        asked.append(prompt)
        # The dict names every member the other part leaves out: only its type is wrong.
        given = dict.fromkeys(rows[:2], "x") if isinstance(members, dict) else members
        return {"groups": [_part("Plugin work", given), "a stray line", _part("Helper work", rows[2:])]}

    second, _ = _update(tmp_path, repo, first, broken)
    task = json.loads((second / "host/state.json").read_text(encoding="utf-8"))["tasks"]["layer_1_1"]
    assert len(asked) == 2 and '"members" of part 1 is not a list of labels' in task["errors"][0]
    assert any("keeps its earlier text" in flag for flag in task["flags"])
    assert {at for uid, at in _node_of(second).items() if "plugin.ts" in uid} == {
        at for uid, at in _node_of(first).items() if "plugin.ts" in uid}
