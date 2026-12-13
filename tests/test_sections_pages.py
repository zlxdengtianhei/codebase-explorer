"""``--pages sections`` and ``--pages sections-checked``: a group of code-holding subgroups
stays one page with a section per subgroup, and the group-name check decides which
subgroups may still stand as pages of their own.

These pin the promises the two optional modes make: the default stays ``budget``;
a section group is never split in ``sections`` and is flagged, not silently
oversized; anything else is cut exactly as ``budget`` cuts it; ``sections-checked``
promotes only children the check let through; the check itself is deterministic,
scores a missing answer as wrong and asks only about groups a ``sections`` plan kept
whole past the budget.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import docs, group_check, page_budget
from test_page_budget_render import _fixture, _page_tokens

TREE = {"top": None, "a": "top", "b": "top", "a1": "a", "a2": "a", "a3": "a", "b1": "b", "b2": "b"}


def _views(tree):
    from collections import defaultdict

    nodes = {nid: {"id": nid, "parent": parent} for nid, parent in tree.items()}
    children = defaultdict(list)
    for nid, node in nodes.items():
        if node["parent"] in nodes:
            children[node["parent"]].append(nid)
    roots = [nid for nid, node in nodes.items() if node["parent"] not in nodes]
    return nodes, children, roots


def _cost(sizes):
    return lambda root, covers: sizes[root] + sum(sizes[c] for c in covers)


SIZES = {"top": 1, "a": 1, "b": 1, "a1": 40, "a2": 40, "a3": 40, "b1": 10, "b2": 10}


def _plan(mode, budget=100, promote=(), tree=TREE, sizes=SIZES):
    nodes, children, roots = _views(tree)
    return page_budget.plan_pages(nodes=nodes, children=children, roots=roots, cost=_cost(sizes),
                                  budget=budget, mode=mode, promote=promote)


def test_the_default_stays_budget_and_the_new_modes_are_listed() -> None:
    assert page_budget.DEFAULT_PAGE_MODE == "budget"
    assert {"sections", "sections-checked"} <= set(page_budget.PAGE_MODES)


def test_a_section_group_over_the_budget_stays_one_page_in_tree_order() -> None:
    plan = _plan("sections")
    page = next(p for p in plan.pages if p.root == "a")
    assert page.members == ("a1", "a2", "a3")
    assert page.over_budget == page_budget.SECTIONED_GROUP and page.tokens == 121
    # the budget plan splits the same group into child pages
    budget = _plan("budget")
    assert any(p.root in ("a2", "a3") for p in budget.pages)


def test_what_is_not_a_section_group_is_cut_as_budget_cuts_it() -> None:
    # b fits whole, so both modes print it the same way; top is not a section group
    plan, budget = _plan("sections"), _plan("budget")
    assert next(p for p in plan.pages if p.root == "b") == next(p for p in budget.pages if p.root == "b")
    assert not page_budget.section_group(_views(TREE)[1], "top")
    deep = dict(TREE, a1x="a1")  # a grandchild: a is no longer a section group
    assert not page_budget.section_group(_views(deep)[1], "a")


def test_too_many_subgroups_fall_back_to_the_budget_split() -> None:
    wide = {"top": None, **{f"k{i}": "top" for i in range(page_budget.MAX_SECTIONS + 1)}}
    sizes = {"top": 1, **{f"k{i}": 20 for i in range(page_budget.MAX_SECTIONS + 1)}}
    plan = _plan("sections", tree=wide, sizes=sizes)
    assert not any(p.over_budget == page_budget.SECTIONED_GROUP for p in plan.pages)
    assert plan.pages == _plan("budget", tree=wide, sizes=sizes).pages


def test_sections_checked_promotes_only_children_that_passed() -> None:
    plan = _plan("sections-checked", promote={"a2", "a3"})
    page = next(p for p in plan.pages if p.root == plan.page_of("a"))
    # a1 failed the check and stays; a2 is packed while the page fits; a3 stands alone
    # (the now small page of a then packs into its parent, as budget packs it)
    assert page.nodes[-3:] == ("a", "a1", "a2") and page.over_budget is None
    assert any(p.root == "a3" and p.members == () for p in plan.pages)
    # every child passed: the same pages as budget
    assert _plan("sections-checked", promote={"a1", "a2", "a3"}).pages == _plan("budget").pages
    # nothing passed: same as sections; promote is ignored outside sections-checked
    assert _plan("sections-checked").pages == _plan("sections").pages
    assert _plan("sections", promote={"a2", "a3"}).pages == _plan("sections").pages
    assert _plan("budget", promote={"a1"}).pages == _plan("budget").pages


def test_every_node_lands_on_exactly_one_page_in_both_modes() -> None:
    for mode, promote in (("sections", ()), ("sections-checked", {"a1", "a3"})):
        plan = _plan(mode, promote=promote)
        printed = [n for p in plan.pages for n in p.nodes]
        assert sorted(printed) == sorted(TREE)


STRUCTURE = ([("root", None, 0)] + [("g1", "root", 0), ("g2", "root", 0)]
             + [(f"g1{leaf}", "g1", 6) for leaf in "abc"] + [(f"g2{leaf}", "g2", 1) for leaf in "ab"])


def _render(tmp_path: Path, **kwargs):
    units, tree = _fixture(STRUCTURE)
    for node in tree["nodes"]:
        if node["id"] in ("root", "g1", "g2"):
            node["unit_ids"] = []
    units = {uid: unit for uid, unit in units.items()
             if not uid.split(":")[1].rsplit("-", 1)[0] in ("root", "g1", "g2")}
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    meta = docs.render(run_dir=run, source_root=tmp_path, inventory={}, units=units, dispositions={},
                       tree=tree, languages={}, **kwargs)
    return run, meta


def test_render_sections_prints_the_group_whole_and_says_so(tmp_path: Path) -> None:
    run, meta = _render(tmp_path, pages="sections", page_budget_tokens=300)
    page = next(row for row in meta["pages"]["pages"] if row["root"] == "g1")
    assert page["members"] == ["g1a", "g1b", "g1c"] and page["over_budget"] == page_budget.SECTIONED_GROUP
    text = (run / "docs" / "nodes" / "g1.md").read_text(encoding="utf-8")
    assert text.index("## G1A") < text.index("## G1B") < text.index("## G1C")
    assert "**Children.**" not in text
    assert "as sections, in reading order" in (run / "docs" / "INDEX.md").read_text(encoding="utf-8")
    assert _page_tokens(run)["g1.md"] > 300
    (tmp_path / "b").mkdir()
    _, budget_meta = _render(tmp_path / "b", pages="budget", page_budget_tokens=300)
    budget_roots = {row["root"] for row in budget_meta["pages"]["pages"]}
    assert budget_roots & {"g1b", "g1c"}  # the budget plan splits the same group into child pages


def test_render_sections_checked_needs_the_check_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="name_check.json"):
        _render(tmp_path, pages="sections-checked", page_budget_tokens=300)


# ---- the group-name check ----

def _catalog(tmp_path: Path) -> dict:
    run, _ = _render(tmp_path, pages="sections", page_budget_tokens=300)
    return json.loads((run / "catalog.json").read_text(encoding="utf-8"))


def test_candidates_are_the_groups_kept_whole_past_the_budget(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    assert group_check.candidates(catalog) == ["g1"]
    with pytest.raises(ValueError, match="--pages sections"):
        group_check.candidates({"pages": {"mode": "budget", "pages": []}})


def test_the_question_is_deterministic_and_samples_each_child(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    one = group_check.build_question(catalog, "g1", sample=1, seed=7)
    assert one == group_check.build_question(catalog, "g1", sample=1, seed=7)
    prompt, truth, group_of = one
    assert sorted(truth.values()) == ["g1a", "g1b", "g1c"]
    assert set(group_of.values()) == {"g1a", "g1b", "g1c"}
    assert "G1A" in prompt and "is responsible for one thing" in prompt


def test_score_counts_a_missing_or_unknown_answer_as_wrong() -> None:
    truth = {"u1": "x", "u2": "x", "u3": "y", "u4": "y", "u5": "y"}
    group_of = {"g1": "x", "g2": "y"}
    rows = group_check.score({"u1": "g1", "u2": "g9", "u3": "g2", "u4": "g2", "u5": "g2"}, truth, group_of)
    assert rows["x"] == {"sampled": 2, "correct": 1, "accuracy": 0.5, "promote": False}
    assert rows["y"]["accuracy"] == 1.0 and rows["y"]["promote"] is True


def test_check_and_render_sections_checked_end_to_end(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)

    def ask(task, prompt, attempt):
        # sort every unit of G1A right, everything else into g1: only g1a passes
        labels = [line.split(":")[0] for line in prompt.splitlines() if line.startswith("u")]
        target = {v: k for k, v in group_check.build_question(catalog, "g1")[2].items()}
        return ({lab: target["g1a"] for lab in labels}, {"input": 10, "output": 2, "cache": 0}, None)

    result = group_check.check(catalog, ask)
    assert result["promote"] == ["g1a"]
    assert result["usage"] == {"input": 10, "output": 2, "cache": 0}
    run = tmp_path / "run"
    (run / group_check.NAME_CHECK_FILE).write_text(json.dumps(result), encoding="utf-8")
    assert group_check.promoted(run) == frozenset({"g1a"})
    _, meta = _render(tmp_path, pages="sections-checked", page_budget_tokens=300)
    roots = {row["root"]: row for row in meta["pages"]["pages"]}
    assert "g1a" not in roots["g1"]["members"] or "g1a" not in roots
    assert {"g1b", "g1c"} <= set(roots["g1"]["members"])


def test_a_failed_call_promotes_nothing(tmp_path: Path) -> None:
    catalog = _catalog(tmp_path)
    result = group_check.check(catalog, lambda task, prompt, attempt: (None, None, "provider_limit"))
    assert result["promote"] == []
    assert result["parents"]["g1"]["error"] == "provider_limit"
