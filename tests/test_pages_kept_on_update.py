"""An update cuts the pages where the earlier run cut them; only a page grown past the budget is cut again."""
from __future__ import annotations

import json
from pathlib import Path

from cbe import host_run, page_budget
from test_growth import _file, _repo, _run, _update

#: A root with four groups; each group weighs what its units weigh, a page the sum of its nodes.
TREE = {"root": ["a", "b", "c", "d"], "a": [], "b": [], "c": [], "d": []}


def _plan(weights: dict[str, int], keep=(), tree=TREE, budget: int = 100, mode: str = "budget") -> dict[str, tuple[str, ...]]:
    plan = page_budget.plan_pages(nodes={nid: {"unit_ids": [nid]} for nid in tree}, children=tree, roots=["root"], budget=budget,
                                  mode=mode, cost=lambda root, members: sum(weights[nid] for nid in (root, *members)), keep=keep)
    return {page.root: page.members for page in plan.pages}


def test_a_group_that_shrinks_does_not_pull_another_onto_its_page():
    before = _plan({"root": 10, "a": 40, "b": 45, "c": 40, "d": 30})
    assert before == {"root": ("a", "b"), "c": (), "d": ()}
    smaller = {"root": 10, "a": 10, "b": 45, "c": 30, "d": 30}
    assert _plan(smaller) == {"root": ("a", "b", "c"), "d": ()}
    assert _plan(smaller, keep=before) == before


def test_only_a_page_over_the_budget_is_cut_again():
    before = {"root": ("a",), "b": (), "c": (), "d": ()}
    grown = {"root": 10, "a": 95, "b": 5, "c": 5, "d": 5}
    assert _plan(grown, keep=before) == {"root": (), "a": (), "b": (), "c": (), "d": ()}


def test_a_page_that_grew_a_little_gives_up_the_smallest_group_that_is_enough():
    tree = {"root": ["area", "z"], "area": ["a", "b", "c"], "a": [], "b": [], "c": [], "z": []}
    before = {"root": 20, "area": 5, "a": 40, "b": 10, "c": 20, "z": 50}
    assert _plan(before, tree=tree) == {"root": ("area", "a", "b", "c"), "z": ()}
    grown = {**before, "a": 50}  # 105 of 100: giving up b (10) is enough, a cut from scratch moves all of area
    assert _plan(grown, tree=tree)["root"] == ()
    assert _plan(grown, tree=tree, keep=["root", "z"]) == {"root": ("area", "a", "c"), "b": (), "z": ()}
    huge = {**before, "a": 85}
    assert _plan(huge, tree=tree, keep=["root", "z"]) == {"root": ("area", "b", "c"), "a": (), "z": ()}


def test_a_new_group_is_printed_with_its_parent_and_a_deleted_one_leaves_no_page():
    tree = {**TREE, "root": ["a", "b", "new", "d"], "new": []}
    del tree["c"]
    assert _plan(dict.fromkeys(tree, 20), keep=["root", "b", "c", "d"], tree=tree) == {"root": ("a", "new"), "b": (), "d": ()}


def test_nothing_kept_is_the_plan_as_it_was():
    weights = {"root": 10, "a": 40, "b": 45, "c": 40, "d": 30}
    assert _plan(weights, keep=()) == _plan(weights) and _plan(weights, keep=["gone"]) == _plan(weights)
    assert _plan(weights, keep=["d"], mode="group") == _plan(weights, mode="group")


def _pages(run: Path) -> dict[str, str]:
    return {uid.split("::")[2]: row["page"] for uid, row in json.loads((run / "catalog.json").read_text())["units"].items()}


def _budget(run: Path, tokens: int) -> None:
    host_run.render(run, pages="budget", page_budget_tokens=tokens)


def test_an_update_keeps_the_page_of_every_function_it_did_not_change(tmp_path, monkeypatch):
    monkeypatch.setattr(page_budget, "DEFAULT_PAGE_BUDGET", 600)
    repo = _repo(tmp_path)
    first = Path(host_run.plan(repo, tmp_path / "run1", review="none", jobs=8)["run_dir"])
    _run(first)
    before = _pages(first)
    assert len(set(before.values())) > 3
    for number in (0, 2, 4):  # two functions fewer in each: a page has room for its neighbour now
        _file(repo, f"part_{number:02}.py", [f"step_{number:02}_0"])
    second, _ = _update(tmp_path, repo, first)
    after = _pages(second)
    assert {name: page for name, page in before.items() if name in after} == after
    host_run.render(second)
    assert _pages(second) == after
    _budget(second, 100_000)  # another budget is another request: the whole plan is cut anew
    assert len(set(_pages(second).values())) == 1
