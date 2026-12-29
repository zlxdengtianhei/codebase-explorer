"""Wave 2 Module 5 tests: budget-decoupled slugs, redirects.json 0 dead links, elastic 2-level INDEX."""

from __future__ import annotations

import json
from pathlib import Path

from cbe import docs, treename


def _sample_tree(rename_leaf: bool = False) -> tuple[dict, dict, dict, dict]:
    units = {}
    dispositions = {}
    inventory = {"pkg/a.py": {"tokens": 400, "nlines": 60, "symbols": []}}
    long_explain = "Handles domain orchestration, checks preconditions, and emits normalized results. " * 6
    nodes = [
        {"id": "root", "parent": None, "title": "Demo Repo", "capability": "Top-level container.",
         "summary": "Demo repo.", "unit_ids": []},
        {"id": "auth-domain", "parent": "root", "title": "Auth Domain", "capability": "Manages authentication.",
         "summary": "Auth summary.", "unit_ids": []},
        {"id": "data-domain", "parent": "root", "title": "Data Domain", "capability": "Manages persistence.",
         "summary": "Data summary.", "unit_ids": []},
    ]
    leaf_specs = [
        ("token-verify-v2" if rename_leaf else "token-verify", "auth-domain", "Token Verify"),
        ("session-store", "auth-domain", "Session Store"),
        ("query-exec", "data-domain", "Query Exec"),
        ("cache-layer", "data-domain", "Cache Layer"),
    ]
    line = 1
    for slug, parent, title in leaf_specs:
        leaf_units = []
        for i in range(2):
            uid = f"pkg/a.py::function::{parent.replace('-', '_')}_{i}_{slug.split('-')[0]}"
            if rename_leaf and slug == "token-verify-v2":
                # Keep the exact same underlying unit IDs to simulate rename/recluster
                uid = f"pkg/a.py::function::auth_domain_{i}_token"
            units[uid] = {"id": uid, "kind": "function", "explain": long_explain}
            dispositions[uid] = {"how": "unit", "unit": uid}
            inventory["pkg/a.py"]["symbols"].append({"id": uid, "name": uid.split("::")[-1], "kind": "function",
                                                   "lines": [[line, line + 4]]})
            line += 5
            leaf_units.append(uid)
        nodes.append({"id": slug, "parent": parent, "title": title,
                      "capability": f"{title} capability.", "summary": f"{title} summary.",
                      "unit_ids": leaf_units})
    return units, dispositions, inventory, {"nodes": nodes, "depends_on": []}


def test_budget_change_and_recluster_keep_zero_dead_links_via_redirects(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "a.py").write_text("\n".join(f"x_{i} = {i}" for i in range(1, 70)) + "\n", encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()

    units, dispositions, inventory, tree = _sample_tree(rename_leaf=False)
    # Render 1: group mode -> every logical node has its own standalone URL
    docs.render(
        run_dir=run, source_root=repo, inventory=inventory, units=units,
        dispositions=dispositions, tree=tree, languages={"pkg/a.py": "python"},
        pages="group", page_budget_tokens=2500,
    )
    old_urls = {p.name for p in (run / "docs" / "nodes").glob("*.md")}
    assert "token-verify.md" in old_urls and "session-store.md" in old_urls
    slug_map_1 = json.loads((run / "docs" / "slug_map.json").read_text(encoding="utf-8"))
    assert "token-verify" in slug_map_1["nodes"]

    # Render 2: switch to large budget -> children get absorbed into parent/root pages
    docs.render(
        run_dir=run, source_root=repo, inventory=inventory, units=units,
        dispositions=dispositions, tree=tree, languages={"pkg/a.py": "python"},
        pages="budget", page_budget_tokens=10_000,
    )
    redirects_2 = json.loads((run / "docs" / "redirects.json").read_text(encoding="utf-8"))
    assert "token-verify" in redirects_2["redirects"]
    assert redirects_2["redirects"]["token-verify"]["reason"] == "absorbed_by_budget"
    # Every historical URL still exists on disk and resolves cleanly!
    for fname in old_urls:
        stub_path = run / "docs" / "nodes" / fname
        assert stub_path.is_file(), f"dead URL: {fname}"
    checks_2 = docs.verify(run, inventory, units, dispositions, tree)
    failed_2 = [c for c in checks_2 if not c["ok"]]
    assert not failed_2, failed_2

    # Render 3: rename/recluster `token-verify` -> `token-verify-v2` with tight budget
    units2, dispositions2, inventory2, tree2 = _sample_tree(rename_leaf=True)
    docs.render(
        run_dir=run, source_root=repo, inventory=inventory2, units=units2,
        dispositions=dispositions2, tree=tree2, languages={"pkg/a.py": "python"},
        pages="group", page_budget_tokens=2500,
    )
    redirects_3 = json.loads((run / "docs" / "redirects.json").read_text(encoding="utf-8"))
    assert "token-verify" in redirects_3["redirects"]
    assert redirects_3["redirects"]["token-verify"]["target_page"] == "nodes/token-verify-v2.md"
    assert redirects_3["redirects"]["token-verify"]["reason"] == "renamed"
    # Verify 0 dead links and 1-hop chain flattening
    for fname in old_urls:
        assert (run / "docs" / "nodes" / fname).is_file(), f"dead URL after recluster: {fname}"
    checks_3 = docs.verify(run, inventory2, units2, dispositions2, tree2)
    failed_3 = [c for c in checks_3 if not c["ok"]]
    assert not failed_3, failed_3


def test_elastic_two_level_index_compact_mode_and_single_domain_promotion() -> None:
    # Single top-level domain with nested children auto-promotes so 2 levels remain directly navigable
    nodes = {
        "root": {"id": "root", "parent": None, "title": "Root", "capability": "Root", "summary": "", "unit_ids": []},
        "app": {"id": "app", "parent": "root", "title": "App", "capability": "App core", "summary": "", "unit_ids": []},
        "routing": {"id": "routing", "parent": "app", "title": "Routing", "capability": "Matches URLs", "summary": "", "unit_ids": []},
        "sessions": {"id": "sessions", "parent": "app", "title": "Sessions", "capability": "Tracks cookies", "summary": "", "unit_ids": []},
        "matcher": {"id": "matcher", "parent": "routing", "title": "URL Matcher", "capability": "Compiles rules", "summary": "", "unit_ids": []},
    }
    children = {nid: [] for nid in nodes}
    for nid, n in nodes.items():
        if n["parent"] in children:
            children[n["parent"]].append(nid)
    text, meta = docs._entry_page(
        repo="demo", nodes=nodes, children=children, roots=["root"],
        overview="Demo overview.", owner={}, name_of=str,
    )
    assert meta["levels_shown"] == 2
    assert "URL Matcher" in text

    # Moderate tree that exceeds full 2-level budget uses compact 2-level instead of collapsing to 1 level
    mod_nodes = {"root": {"id": "root", "parent": None, "title": "Root", "capability": "", "summary": "", "unit_ids": []}}
    for i in range(6):
        mod_nodes[f"dom-{i}"] = {"id": f"dom-{i}", "parent": "root", "title": f"Domain {i}",
                                 "capability": f"Handles domain {i}.", "summary": "", "unit_ids": []}
        for j in range(4):
            mod_nodes[f"sub-{i}-{j}"] = {
                "id": f"sub-{i}-{j}", "parent": f"dom-{i}", "title": f"Sub {i}.{j}",
                "capability": "Detailed sub-feature description with extra explanatory context words " * 4,
                "summary": "", "unit_ids": [],
            }
    mod_children = {nid: [] for nid in mod_nodes}
    for nid, n in mod_nodes.items():
        if n["parent"] in mod_children:
            mod_children[n["parent"]].append(nid)
    compact_text, compact_meta = docs._entry_page(
        repo="demo", nodes=mod_nodes, children=mod_children, roots=["root"],
        overview="Demo overview.", owner={}, name_of=str, budget=900,
    )
    assert compact_meta["levels_shown"] == 2
    assert compact_meta["elastic_mode"] == "compact_2_level"
    assert "Sub-features:" in compact_text and "Sub 0.0" in compact_text


def test_a_re_render_that_changes_no_redirect_writes_the_same_file() -> None:
    def build(previous: dict | None, at: str, target: str = "new") -> dict:
        return treename.build_redirects(
            previous_slug_map=None, previous_redirects=previous, existing_node_files=set(),
            active_pages={"new", "other"}, nodes={}, children={}, page_plan=None, owner={}, updated_at=at)
    seed = {"redirects": {"old": {"target_page": "nodes/new.md", "relative_target": "new.md", "anchor": "",
                                  "reason": "reclustered", "updated_at": "2026-12-12T09:00:00Z"}}}
    first = build(seed, "2026-12-12T10:00:00Z")
    again = build(first, "2026-12-12T10:00:01Z")
    assert first["redirects"], "the test needs a non-empty redirect table"
    assert json.dumps(again, sort_keys=True) == json.dumps(first, sort_keys=True)
    gone = {"redirects": {"old": {**seed["redirects"]["old"], "target_page": "nodes/gone.md",
                                  "relative_target": "gone.md"}}}
    retired = build(gone, "2026-12-12T10:00:02Z")
    assert retired["redirects"]["old"]["target_page"] == "INDEX.md"
    assert retired["redirects"]["old"]["updated_at"] == "2026-12-12T10:00:02Z"


def test_absorbed_punctuation_titles_use_github_heading_anchors(tmp_path: Path) -> None:
    from cbe import old_addresses

    titles = {
        "http-websocket": "HTTP & WebSocket",
        "storage-cache": "Storage / Cache",
        "io-pipeline": "I/O Pipeline",
        "pkg-helpers": "my_pkg: Helpers",
    }
    for title in titles.values():
        assert treename._heading_anchor(title) == old_addresses.page_anchors(f"## {title}\n")[title]

    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg/a.py").write_text("\n".join(f"def f_{i}():\n    return {i}" for i in range(4)) + "\n", encoding="utf-8")
    units, dispositions, syms = {}, {}, []
    nodes = [{"id": "root", "parent": None, "title": "Root", "capability": "Top.", "summary": "Top.", "unit_ids": []}]
    for i, (slug, title) in enumerate(titles.items()):
        uid = f"pkg/a.py::function::f_{i}"
        units[uid] = {"id": uid, "kind": "function", "explain": f"Implements {title}."}
        dispositions[uid] = {"how": "unit", "unit": uid}
        syms.append({"id": uid, "name": f"f_{i}", "kind": "function", "lines": [[2 * i + 1, 2 * i + 2]]})
        nodes.append({"id": slug, "parent": "root", "title": title, "capability": title, "summary": title, "unit_ids": [uid]})
    inventory = {"pkg/a.py": {"tokens": 80, "nlines": 8, "symbols": syms}}
    tree = {"nodes": nodes, "depends_on": []}
    run = tmp_path / "run"
    run.mkdir()
    docs.render(run_dir=run, source_root=repo, inventory=inventory, units=units, dispositions=dispositions,
                tree=tree, languages={"pkg/a.py": "python"}, pages="group", page_budget_tokens=2500)
    docs.render(run_dir=run, source_root=repo, inventory=inventory, units=units, dispositions=dispositions,
                tree=tree, languages={"pkg/a.py": "python"}, pages="budget", page_budget_tokens=10_000)

    root_anchors = set(old_addresses.page_anchors((run / "docs/nodes/root.md").read_text(encoding="utf-8")).values())
    redirects = json.loads((run / "docs/redirects.json").read_text(encoding="utf-8"))["redirects"]
    index_text = (run / "docs/INDEX.md").read_text(encoding="utf-8")
    for slug, title in titles.items():
        expected = old_addresses.page_anchors(f"## {title}\n")[title]
        assert expected in root_anchors
        assert redirects[slug]["anchor"] == expected
        assert f"nodes/root.md#{expected}" in index_text
        assert f"root.md#{expected}" in (run / "docs/nodes" / f"{slug}.md").read_text(encoding="utf-8")
    assert not [c for c in docs.verify(run, inventory, units, dispositions, tree) if not c["ok"]]
