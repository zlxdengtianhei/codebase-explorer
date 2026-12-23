"""An update keeps the grouping it has: a new unit joins the group it is tied to, and only the
groups the change touched, and the parents whose child text changed, are asked again."""
from __future__ import annotations

import json
import re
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


def _run(run: Path, update=None, route=None) -> list[str]:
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
                value = _answer({"kind": item["kind"]}, prompt)
            Path(item["output_file"]).write_text(json.dumps(value), encoding="utf-8")
            host_run.submit(run, item["task"])
            handed.append(item["task"])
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


def test_a_new_function_goes_to_its_own_chunk_not_to_the_first_changed_one(tmp_path):
    # More units than one grouping task holds. 4.2.1 put every new unit in the first task with a
    # change in it, so this one could never share a group with its own file.
    repo = _repo(tmp_path, files=50)
    first = _first(tmp_path, repo)
    tasks = json.loads((first / "host/state.json").read_text())["tasks"]
    chunk = {uid.split("::")[2]: tid for tid in ("layer_1_1", "layer_1_2") for uid in tasks[tid]["members"]}
    changed, grown = (next(number for number in range(50) if chunk[f"step_{number:02}_0"] == tid)
                      for tid in ("layer_1_1", "layer_1_2"))
    path = repo / "pkg" / f"part_{changed:02}.py"
    path.write_text(path.read_text().replace("value + 0", "value - 9"), encoding="utf-8")
    _file(repo, f"part_{grown:02}.py", [f"step_{grown:02}_{index}" for index in (0, 1, 2, "new")])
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
