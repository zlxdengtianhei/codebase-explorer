"""``--pages sections`` keeps small groups of leaf nodes on one page."""
from __future__ import annotations

from pathlib import Path

from cbe import docs, page_budget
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


def _plan(mode, budget=100, tree=TREE, sizes=SIZES):
    nodes, children, roots = _views(tree)
    return page_budget.plan_pages(nodes=nodes, children=children, roots=roots, cost=_cost(sizes),
                                  budget=budget, mode=mode)


def test_the_default_stays_budget_and_the_new_modes_are_listed() -> None:
    assert page_budget.DEFAULT_PAGE_MODE == "budget"
    assert {"group", "budget", "sections"} == set(page_budget.PAGE_MODES)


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


def test_every_node_lands_on_exactly_one_page_in_both_modes() -> None:
    for mode in ("sections", "budget"):
        plan = _plan(mode)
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
