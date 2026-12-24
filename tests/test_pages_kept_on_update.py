"""An update cuts the pages where the earlier run cut them; only a page grown past the band over the budget is cut again."""
from __future__ import annotations

import json
from pathlib import Path

from cbe import file_groups, host_run, old_addresses, page_budget
from cbe.run_records import write_json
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


def test_only_a_page_past_the_band_is_cut_again():
    before = {"root": ("a",), "b": (), "c": (), "d": ()}
    grown = {"root": 25, "a": 100, "b": 5, "c": 5, "d": 5}  # 125 of 100: past the band of a kept page
    assert _plan(grown, keep=before) == {"root": (), "a": (), "b": (), "c": (), "d": ()}


def test_a_page_that_grew_a_little_gives_up_the_smallest_group_that_is_enough():
    tree = {"root": ["area", "z"], "area": ["a", "b", "c"], "a": [], "b": [], "c": [], "z": []}
    before = {"root": 20, "area": 5, "a": 40, "b": 10, "c": 20, "z": 50}
    assert _plan(before, tree=tree) == {"root": ("area", "a", "b", "c"), "z": ()}
    grown = {**before, "a": 66, "b": 25, "c": 5}  # 121 of 100: giving up b (25) is enough, a cut from scratch moves all of area
    assert _plan(grown, tree=tree)["root"] == ()
    assert _plan(grown, tree=tree, keep=["root", "z"]) == {"root": ("area", "a", "c"), "b": (), "z": ()}
    huge = {**before, "a": 85}
    assert _plan(huge, tree=tree, keep=["root", "z"]) == {"root": ("area", "b", "c"), "a": (), "z": ()}


def test_a_kept_page_up_to_a_fifth_over_the_budget_is_left_whole_and_a_new_page_is_not():
    tree = {"root": ["a", "b"], "a": ["a1"], "a1": [], "b": []}
    nodes = {nid: {"unit_ids": [nid]} for nid in tree}

    def pages(weights: dict[str, int], keep=("root", "a", "b")) -> dict[str, page_budget.Page]:
        plan = page_budget.plan_pages(nodes=nodes, children=tree, roots=["root"], budget=100, keep=keep,
                                      cost=lambda root, members: sum(weights[nid] for nid in (root, *members)))
        return {page.root: page for page in plan.pages}

    grown = pages({"root": 10, "a": 70, "a1": 50, "b": 100})
    assert (grown["a"].members, grown["a"].tokens, grown["a"].over_budget) == (("a1",), 120, page_budget.GROWN_WITHIN_BAND)
    assert grown["root"].over_budget is None
    assert set(pages({"root": 10, "a": 70, "a1": 51, "b": 100})) == {"root", "a", "a1", "b"}  # 121: cut as before
    new = pages({"root": 60, "a": 30, "a1": 20, "b": 100}, keep=("b",))  # root is no page of the earlier run
    assert set(new) > {"root", "b"} and all(page.tokens <= 100 for page in new.values())
    leaf = pages({"root": 10, "a": 10, "a1": 10, "b": 110})["b"]
    assert leaf.over_budget == page_budget.UNSPLITTABLE_LEAF  # nothing below it could leave


def test_verify_takes_the_band_and_still_reports_a_page_past_it(tmp_path, monkeypatch):
    monkeypatch.setattr(page_budget, "DEFAULT_PAGE_BUDGET", 600)
    repo = _repo(tmp_path)
    run = Path(host_run.plan(repo, tmp_path / "run1", review="none", jobs=8)["run_dir"])
    _run(run)

    def budget_check(tokens: int, reason: object) -> bool:
        catalog = json.loads((run / "catalog.json").read_text())
        page = catalog["pages"]["pages"][0]
        page.update(tokens=tokens, over_budget=reason)
        (run / "catalog.json").write_text(json.dumps(catalog))
        row = next(row for row in host_run.verify(run)["checks"] if row["check"] == "pages_respect_budget")
        # a page is on one of the two lists at most: a reason that is not taken is not listed as one
        assert (page["root"] in row["detail"]["pages_over_budget_with_reason"]) == (row["ok"] and reason is not None)
        return row["ok"]

    band, moved = page_budget.GROWN_WITHIN_BAND, page_budget.MOVES_OVER_BUDGET
    # a run that updates nothing has no kept page and no moved symbol, so these reasons are none of its own
    assert not budget_check(720, band) and not budget_check(601, moved)
    assert budget_check(600, None) and budget_check(5000, page_budget.UNSPLITTABLE_LEAF)
    for broken in (["bogus"], [page_budget.UNSPLITTABLE_LEAF], {"why": "bogus"}, 7, True):  # not even a word
        assert not budget_check(601, broken)

    state = json.loads((run / "host/state.json").read_text())
    for mark in ("state", "copy"):  # an update planned before 4.6 has no copy of the earlier pages
        if mark == "state":
            write_json(run / "host/state.json", {**state, "update_from": {"run_dir": "gone", "run_tag": "r0"}})
        else:
            write_json(run / "host/state.json", state)
            write_json(run / "host" / old_addresses.EARLIER, {})
        assert budget_check(720, band) and budget_check(5000, moved)
        assert not budget_check(721, band) and not budget_check(601, None)
        assert not budget_check(601, "bogus") and not budget_check(5000, "bogus")


def test_every_reason_the_program_gives_is_known_to_verify():
    given = {value for module in (page_budget, file_groups) for name, value in vars(module).items()
             if name.isupper() and isinstance(value, str) and name not in ("DEFAULT_PAGE_MODE", "MODE")}
    assert given == page_budget.REASONS - {"briefed_over_budget"} and page_budget.UPDATE_REASONS < given
    assert all(page_budget.respects_budget(101, 100, reason, True) for reason in page_budget.REASONS)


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
