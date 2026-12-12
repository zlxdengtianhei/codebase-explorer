"""The ``wide`` page mode: fewer navigation levels from the same frozen tree and explanations.

What the reader gets: every page one link from INDEX.md, a group without units of its own
never a page of its own, each page opening with where it sits and with call-linked units on
other pages, every unit printed exactly once, and the structural checks still passing.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from cbe import docs, page_budget
from test_default_pages_unchanged import _graph_case, _layered_case


def _render_layered(tmp_path: Path, **options) -> tuple[Path, dict]:
    case = _layered_case()
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    docs.render(run_dir=run, source_root=tmp_path, inventory={}, units=case["units"],
                dispositions={}, tree=case["tree"], languages={},
                overview={"overview": "A layered fixture."}, **options)
    return run, case


def _render_graph(tmp_path: Path, **options) -> tuple[Path, dict]:
    case = _graph_case(tmp_path)
    run = tmp_path / "run"
    docs.render(run_dir=run, source_root=case["repo"], inventory=case["inventory"], units=case["units"],
                dispositions=case["dispositions"], tree=case["tree"], languages=case["languages"],
                graph=case["graph"], overview=case["overview"], **options)
    return run, case


def _links(text: str) -> list[str]:
    return re.findall(r"\]\(([^)\s]+)\)", text)


def _failed(run: Path, case: dict) -> list:
    checks = docs.verify(run, case.get("inventory", {}), case["units"], case.get("dispositions", {}),
                         case["tree"])
    return [(check["check"], check.get("detail")) for check in checks if not check["ok"]]


# -- planning ------------------------------------------------------------------------------

def _plan(structure, cost, budget, mode="wide"):
    nodes = {nid: {"id": nid, "parent": parent, "unit_ids": units} for nid, parent, units in structure}
    children = {nid: [kid for kid, parent, _ in structure if parent == nid] for nid in nodes}
    roots = [nid for nid, parent, _ in structure if parent is None]
    return page_budget.plan_pages(nodes=nodes, children=children, roots=roots, cost=cost,
                                  budget=budget, mode=mode)


def _sized(sizes):
    """A cost that adds fixed node sizes, as a page prints each node once."""
    return lambda root, members: sum(sizes[nid] for nid in (root, *members))


STRUCTURE = [("r", None, []), ("a", "r", []), ("b", "r", []),
             ("a1", "a", ["u"]), ("a2", "a", ["u"]), ("a3", "a", ["u"]),
             ("b1", "b", ["u"]), ("b2", "b", ["u"])]
SIZES = {"r": 5, "a": 5, "b": 5, "a1": 40, "a2": 40, "a3": 40, "b1": 30, "b2": 30}


def test_a_group_without_units_that_does_not_fit_is_no_page() -> None:
    plan = _plan(STRUCTURE, _sized(SIZES), budget=90)
    assert [page.nodes for page in plan.pages] == [("a1", "a2"), ("a3",), ("b",  "b1", "b2")]
    assert not plan.prints("r") and not plan.prints("a") and plan.prints("b")
    # a node printed nowhere is found on its subtree's first page
    assert plan.page_of("a") == "a1" and plan.page_of("r") == "a1"
    assert plan.report()["not_printed"] == ["a", "r"]


def test_budget_mode_keeps_the_group_as_its_own_page() -> None:
    plan = _plan(STRUCTURE, _sized(SIZES), budget=90, mode="budget")
    assert all(plan.prints(nid) for nid in SIZES)
    assert "not_printed" not in plan.report()


def test_a_child_cut_into_several_pages_keeps_them_and_is_not_merged_with_siblings() -> None:
    structure = STRUCTURE + [("c", "r", []), ("c1", "c", ["u"])]
    sizes = {**SIZES, "c": 5, "c1": 10}
    plan = _plan(structure, _sized(sizes), budget=90)
    # ``a`` is cut, so its pages stay; ``b`` and ``c`` each fit whole and share a page
    assert [page.nodes for page in plan.pages] == [("a1", "a2"), ("a3",), ("b", "b1", "b2", "c", "c1")]


def test_remeasured_flags_a_page_its_final_links_push_over_the_budget() -> None:
    plan = _plan(STRUCTURE, _sized(SIZES), budget=90)
    heavier = plan.remeasured(lambda root, members: _sized(SIZES)(root, members) + 25)
    flagged = {page.root: page.over_budget for page in heavier.pages if page.over_budget}
    assert flagged == {"a1": page_budget.LINKS_OVER_BUDGET}
    assert [page.tokens for page in heavier.pages] == [105, 65, 90]


# -- rendering -----------------------------------------------------------------------------

def test_every_page_is_one_link_from_the_entry_page_and_units_print_once(tmp_path: Path) -> None:
    run, case = _render_layered(tmp_path, pages="wide", page_budget_tokens=600)
    catalog = json.loads((run / "catalog.json").read_text())
    plan = catalog["pages"]
    assert plan["mode"] == "wide"
    pages = {f"nodes/{row['root']}.md" for row in plan["pages"]}
    linked = {target.split("#")[0] for target in _links((run / "docs" / "INDEX.md").read_text())}
    assert pages <= linked
    headings = re.findall(r"^### `(.+?)`$", "\n".join(
        (run / "docs" / page).read_text() for page in sorted(pages)), re.M)
    assert sorted(headings) == sorted(uid[4:] for uid in case["units"])
    # the hollow middle groups are not pages: no page file and no section heading for them
    assert set(plan["not_printed"]) == {"root", "t1", "t2", "t1m1", "t1m2", "t2m1", "t2m2"}
    for page in pages:
        assert not re.search(r"^#+ T\dM\d$", (run / "docs" / page).read_text(), re.M)
    assert _failed(run, case) == []


def test_each_page_opens_with_where_it_sits(tmp_path: Path) -> None:
    run, _ = _render_layered(tmp_path, pages="wide", page_budget_tokens=600)
    text = (run / "docs" / "nodes" / "t2m2l3.md").read_text()
    lines = text.splitlines()
    assert lines[0] == "# T2M2L3"
    assert lines[2] == "Where: [Code map](../INDEX.md) › T2 › T2M2 — t2m2 is responsible for one thing."


def _called_case(tmp_path: Path) -> dict:
    """``a`` calls ``b`` twice and ``c`` calls ``b`` once, through a real source context."""
    from cbe import source_context
    from cbe.symbols import inventory_from_context

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("def a():\n    b()\n    b()\n\ndef b():\n    return 3\n")
    (repo / "c.py").write_text("from a import b\n\ndef c():\n    return b()\n")
    context = source_context.build_context(repo)
    inventory = inventory_from_context(context)
    ids = {s["name"]: s["id"] for row in inventory.values() for s in row["symbols"]}
    units = {uid: {"id": uid, "kind": "function", "summary": f"{name} does one thing.",
                   "explain": f"{name} does one thing. " + "It keeps the value in range. " * 12}
             for name, uid in ids.items()}
    dispositions = {uid: {"how": "unit", "unit": uid} for uid in units}
    rest = sorted(set(units) - {ids["a"], ids["b"], ids["c"]})
    tree = {"nodes": [dict(id="top", parent=None, title="Top", unit_ids=[]),
                      dict(id="callers", parent="top", title="Callers", unit_ids=[ids["a"], ids["c"]]),
                      dict(id="callee", parent="top", title="Callee", unit_ids=[ids["b"], *rest])],
            "depends_on": []}
    context["graph"] = {"nodes": [
        {"id": "ga", "kind": "method", "path": "a.py", "start_line": 1},
        {"id": "gb", "kind": "method", "path": "a.py", "start_line": 5},
        {"id": "gc", "kind": "method", "path": "c.py", "start_line": 3}],
        "edges": [{"id": "1", "source": "ga", "target": "gb", "kind": "call", "path": "a.py", "line": 2,
                   "status": "resolved"},
                  {"id": "2", "source": "ga", "target": "gb", "kind": "call", "path": "a.py", "line": 3,
                   "status": "resolved"},
                  {"id": "3", "source": "gc", "target": "gb", "kind": "call", "path": "c.py", "line": 4,
                   "status": "resolved"}]}
    from cbe.graph import graph_quality
    context["graph"]["quality"] = graph_quality(context["graph"])
    return {"repo": repo, "inventory": inventory, "units": units, "dispositions": dispositions,
            "tree": tree, "context": context, "ids": ids}


def _render_called(tmp_path: Path, **options) -> tuple[Path, dict]:
    case = _called_case(tmp_path)
    run = tmp_path / "run"
    docs.render(run_dir=run, source_root=case["repo"], inventory=case["inventory"], units=case["units"],
                dispositions=case["dispositions"], tree=case["tree"],
                languages={"a.py": "python", "c.py": "python"}, graph=case["context"]["graph"],
                context=case["context"], **options)
    return run, case


RELATED = re.compile(r"^Related on other pages, by calls: (.+)$", re.M)


def test_a_page_links_units_on_other_pages_by_resolved_calls(tmp_path: Path) -> None:
    run, case = _render_called(tmp_path, pages="wide", page_budget_tokens=200)
    plan = json.loads((run / "catalog.json").read_text())["pages"]
    assert plan["root_of"]["callers"] != plan["root_of"]["callee"], "the fixture needs two pages"
    callers = (run / "docs" / "nodes" / f"{plan['root_of']['callers']}.md").read_text()
    callee = (run / "docs" / "nodes" / f"{plan['root_of']['callee']}.md").read_text()
    out, into = RELATED.search(callers), RELATED.search(callee)
    assert out and out.group(1) == f"[b]({plan['root_of']['callee']}.md#b) (called from here)."
    # ``a`` (two calls) ranks before ``c`` (one call)
    assert into and into.group(1) == (f"[a]({plan['root_of']['callers']}.md#a) (calls into this page) · "
                                      f"[c]({plan['root_of']['callers']}.md#c) (calls into this page).")
    assert _failed(run, case) == []


def test_units_on_the_same_page_are_not_offered_as_related(tmp_path: Path) -> None:
    run, case = _render_called(tmp_path, pages="wide")
    assert len(list((run / "docs" / "nodes").glob("*.md"))) == 1
    assert not RELATED.search(next((run / "docs" / "nodes").glob("*.md")).read_text())
    assert _failed(run, case) == []


def test_default_pages_carry_no_related_line(tmp_path: Path) -> None:
    run, _ = _render_called(tmp_path, page_budget_tokens=200)
    for page in (run / "docs" / "nodes").glob("*.md"):
        assert not RELATED.search(page.read_text()) and "Where:" not in page.read_text()


def test_switching_a_run_from_budget_to_wide_keeps_old_links_alive(tmp_path: Path) -> None:
    run, case = _render_layered(tmp_path, page_budget_tokens=600)
    old = {path.name for path in (run / "docs" / "nodes").glob("*.md")}
    run, case = _render_layered(tmp_path, pages="wide", page_budget_tokens=600)
    assert old <= {path.name for path in (run / "docs" / "nodes").glob("*.md")}
    assert _failed(run, case) == []
    run, case = _render_layered(tmp_path, page_budget_tokens=600)
    assert _failed(run, case) == []


def test_run_notes_name_the_wide_boundary(tmp_path: Path) -> None:
    run, _ = _render_layered(tmp_path, pages="wide", page_budget_tokens=600)
    notes = (run / "docs" / "RUN.md").read_text()
    assert "wide and shallow, cut at render time by a 600-token budget" in notes
    assert "7 group(s) without units of their own are not pages" in notes


def test_the_cli_accepts_the_wide_mode() -> None:
    from cbe.cli import build_parser

    args = build_parser().parse_args(["host", "render", "--run-dir", "/tmp/run", "--pages", "wide"])
    assert args.pages == "wide"
    with pytest.raises(SystemExit):
        build_parser().parse_args(["host", "render", "--run-dir", "/tmp/run", "--pages", "deep"])


def test_an_entry_page_over_its_budget_shortens_page_labels(tmp_path: Path) -> None:
    case = _layered_case()
    prep = docs._prepare_render(run_dir=tmp_path / "run", source_root=tmp_path, inventory={},
                                units=case["units"], dispositions={}, tree=case["tree"], languages={})
    plan = docs.attach_pages(prep, mode="wide", budget=600)
    full, meta = prep.layout.entry_page(repo="r", overview=None, plan=plan, budget=10_000)
    short, short_meta = prep.layout.entry_page(repo="r", overview=None, plan=plan, budget=50)
    assert "[T1M1L1 · T1M1L2](nodes/t1m1l1.md)" in full and meta["elastic_mode"] == "wide"
    assert "[T1M1L1 and 1 more](nodes/t1m1l1.md)" in short
    assert short_meta["elastic_mode"] == "wide_short_labels" and short_meta["tokens"] < meta["tokens"]
