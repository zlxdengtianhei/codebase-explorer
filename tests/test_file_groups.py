"""--groups files: pages follow folders and files; a cut only where it is clean; cited overviews.

Off (the default) changes nothing; on, the layer tasks are not asked, the tree is the folder
tree, each page's overview is checked sentence by sentence, and resume and --update ask again
only what changed.
"""

from __future__ import annotations

import importlib
import json
import re

from cbe import file_groups, group_overview
from cbe.api_completion import Completion

generator = importlib.import_module("cbe.generate")


# ---- the cut ----
def _records(files: dict[str, int]) -> dict:
    """One unit per file, ``tokens`` words of explanation each."""
    return {f"{path}::function::f{i}": {"kind": "function", "primary_range": {"path": path, "lines": [[1, 5]]},
                                         "ranges": [{"path": path, "lines": [[1, 5]]}], "explain": "w " * tokens}
            for i, (path, tokens) in enumerate(files.items())}


def _edges(records: dict, pairs: list[tuple[str, str, int]]) -> list[dict]:
    by_file = {uid.split("::")[0]: uid for uid in records}
    return [{"from": by_file[a], "to": by_file[b], "kind": "call", "count": n} for a, b, n in pairs]


def _pages(tree: dict) -> dict[str, dict]:
    return {node["path"]: node for node in tree["nodes"] if node["fg"] == "page"}


def _size(records: dict):
    return lambda uid: len(records[uid]["explain"].split())


def test_a_hub_folder_whose_cut_is_not_clean_stays_one_page_with_a_heading_per_file() -> None:
    # src/core: hub.js calls every other file; a 5,000-token page cannot hold them all.
    files = {"src/core/hub.js": 1500, **{f"src/core/part{i}.js": 1200 for i in range(6)}}
    records = _records(files)
    edges = _edges(records, [("src/core/hub.js", f"src/core/part{i}.js", 6) for i in range(6)])
    tree = file_groups.build_tree(records, edges, _size(records), 5000, "repo")
    pages = _pages(tree)
    assert list(pages) == ["src/core"], pages.keys()
    page = pages["src/core"]
    assert page["over"] == file_groups.KEPT_WHOLE and "no clean cut" in page["why"]
    assert page["title"] == "src/core/"
    # a cut folder that is one long page is no section of one page: it hangs where the folder sits
    assert {n["fg"] for n in tree["nodes"]} == {"root", "page", "heading"}
    heads = [n for n in tree["nodes"] if n["parent"] == page["id"]]
    assert [h["title"] for h in heads] == sorted(f.rsplit("/", 1)[-1] for f in files)
    assert all(h["fg"] == "heading" and h["unit_ids"] for h in heads)


def test_two_clusters_with_one_link_between_them_are_cut_and_the_page_says_why() -> None:
    files = {**{f"src/a/a{i}.js": 1500 for i in range(3)}, **{f"src/a/b{i}.js": 1500 for i in range(3)}}
    records = _records(files)
    pairs = [("src/a/a0.js", "src/a/a1.js", 5), ("src/a/a1.js", "src/a/a2.js", 5),
             ("src/a/b0.js", "src/a/b1.js", 5), ("src/a/b1.js", "src/a/b2.js", 5), ("src/a/a0.js", "src/a/b0.js", 1)]
    tree = file_groups.build_tree(records, _edges(records, pairs), _size(records), 5000, "repo")
    pages = _pages(tree)
    assert sorted(pages) == ["src/a#1", "src/a#2"]
    assert all("fewer than a third" in p["why"] and "share 10 calls" in p["why"] for p in pages.values())
    assert sorted(pages["src/a#1"]["files"]) == [f"src/a/a{i}.js" for i in range(3)]


def test_one_big_file_is_a_page_with_its_classes_as_headings_and_small_subfolders_ride_along() -> None:
    path = "src/types/index.d.ts"
    records = {f"{path}::class::Chart::s0": {"kind": "class", "primary_range": {"path": path, "lines": [[1, 9]]},
                                             "explain": "w " * 3000},
               f"{path}::method::Chart.update": {"kind": "method", "primary_range": {"path": path, "lines": [[3, 5]]},
                                                 "explain": "w " * 2500},
               f"{path}::function::helper": {"kind": "function", "primary_range": {"path": path, "lines": [[20, 22]]},
                                             "explain": "w " * 100}}
    records.update(_records({"src/types/basic.ts": 300, "src/types/tiny/x.ts": 50}))
    tree = file_groups.build_tree(records, [], _size(records), 5000, "repo")
    pages = _pages(tree)
    assert pages[path]["over"] == file_groups.FILE_OVER
    heads = [n["title"] for n in tree["nodes"] if n["parent"] == pages[path]["id"]]
    assert heads == ["class Chart", "top-level declarations"]
    rest = pages["src/types#files"]
    assert "tiny/" in rest["why"] and {n["title"] for n in tree["nodes"] if n["parent"] == rest["id"]} == {
        "basic.ts", "tiny/"}


def test_every_unit_sits_on_exactly_one_page_and_the_plan_prints_headings_on_their_page() -> None:
    files = {f"src/core/f{i}.js": 900 for i in range(9)} | {"README.md": 10, "lib/x.py": 100}
    records = _records(files)
    tree = file_groups.build_tree(records, [], _size(records), 5000, "repo")
    owned = [u for n in tree["nodes"] for u in n["unit_ids"]]
    assert sorted(owned) == sorted(records)
    nodes = {n["id"]: n for n in tree["nodes"]}
    children: dict[str, list[str]] = {nid: [] for nid in nodes}
    for n in tree["nodes"]:
        if n["parent"]:
            children[n["parent"]].append(n["id"])
    plan = file_groups.page_plan(nodes, children, lambda root, members: 10, 5000)
    assert {page.root for page in plan.pages} == {nid for nid, n in nodes.items() if n["fg"] != "heading"}
    for nid, n in nodes.items():
        top = nid
        while nodes[top]["fg"] == "heading":
            top = nodes[top]["parent"]
        assert plan.page_of(nid) == top


# ---- the overview check ----
def _graph(units: dict, nodes: dict, edges: list[tuple[str, str]], sources: dict[str, str]) -> group_overview.Graph:
    catalog = {"units": units, "nodes": nodes, "short_names": {u: u.split("::")[-1] for u in units},
               "symbols": {u: {"unit": u} for u in units},
               "edges": {f"{a}->{b}": {"kind": "call", "source_symbol": a, "target_symbol": b} for a, b in edges}}
    return group_overview.Graph(catalog, sources, "repo")


def _one_page() -> group_overview.PageInput:
    run, step, other = "src/a.py::function::run", "src/a.py::function::step", "src/b.py::function::caller"
    units = {run: {"kind": "function", "ranges": [{"path": "src/a.py", "lines": [[1, 6]]}], "explain": "`run` runs."},
             step: {"kind": "function", "ranges": [{"path": "src/a.py", "lines": [[8, 9]]}], "explain": "`step`."},
             other: {"kind": "function", "ranges": [{"path": "src/b.py", "lines": [[1, 3]]}], "explain": "calls."}}
    nodes = {"root": {"fg": "root", "children": ["sec"], "unit_ids": [], "title": "repo"},
             "sec": {"fg": "section", "children": ["pa", "pb"], "unit_ids": [], "title": "src/"},
             "pa": {"fg": "page", "children": ["ha"], "unit_ids": [], "title": "src/ (a.py)", "path": "src#1",
                    "files": ["src/a.py"], "parent": "sec"},
             "ha": {"fg": "heading", "children": [], "unit_ids": [run, step], "title": "a.py", "path": "src/a.py"},
             "pb": {"fg": "page", "children": ["hb"], "unit_ids": [], "title": "src/ (b.py)", "path": "src#2",
                    "files": ["src/b.py"], "parent": "sec"},
             "hb": {"fg": "heading", "children": [], "unit_ids": [other], "title": "b.py", "path": "src/b.py"}}
    source = "def run(limit=3):\n    if limit < 0:\n        raise ValueError\n    step()\n    return limit\n\n\n" \
             "def step():\n    pass\n"
    graph = _graph(units, nodes, [(other, run), (run, step)], {"src/a.py": source, "src/b.py": "def caller(): run()\n"})
    return group_overview.PageInput(graph, "pa")


def test_the_page_prompt_carries_units_calls_and_numbered_source_by_handle() -> None:
    item = _one_page()
    text = item.prompt()
    assert "[u1] `run`" in text and "[u2] `step`" in text
    assert "x1 `caller` (src/b.py L1-L3, page src/ (b.py)) -> u1 `run`" in text
    assert "u1 `run` -> u2 `step`" in text and "    2      if limit < 0:" in text


def test_check_keeps_cited_sentences_and_drops_bad_lines_unknown_names_and_uncited_ones() -> None:
    item = _one_page()
    answer = {"name": "Run loop", "capability": "Runs a limited loop.", "capability_cite": ["u1"],
              "overview": [{"s": "`run` checks `limit` and calls `step`.", "cite": ["u1:L2-L3", "u2"]},
                           {"s": "A caller enters from `caller`.", "cite": ["x1"]},
                           {"s": "The limit defaults to 3.", "cite": ["u1:L40-L41"]},
                           {"s": "`ghost_name` retries forever.", "cite": ["u1"]},
                           {"s": "No citation at all.", "cite": []}],
              "files": [{"file": "a.py", "s": "Holds `run` and `step`.", "cite": ["u1", "u2"]}]}
    got = group_overview.check(answer, item)
    kept = [row["s"] for row in got["overview"]]
    assert kept == ["`run` checks `limit` and calls `step`.", "A caller enters from `caller`."]
    assert got["overview"][0]["cite"] == [{"unit": "src/a.py::function::run", "lines": [2, 3]},
                                          {"unit": "src/a.py::function::step"}]
    report = got["report"]
    assert report["sentences"] == 7 and report["kept"] == 4 and len(report["dropped"]) == 3
    assert report["unknown_names"] == ["ghost_name"] and report["bad_cites"] == 1
    assert list(got["roles"]) == ["ha"] and got["capability"]["s"] == "Runs a limited loop."



def test_one_citation_that_does_not_resolve_drops_the_whole_sentence() -> None:
    item = _one_page()
    answer = {"name": "Run loop", "capability": "Runs a loop.", "capability_cite": ["u1", "u999"],
              "overview": [{"s": "`run` calls `step`.", "cite": ["u1", "u999"]},
                           {"s": "`run` checks its limit.", "cite": ["u1:L2-L3", "u1:L999-L1000"]},
                           {"s": "`run` raises on a negative limit.", "cite": ["u1:L2-L3"]}],
              "files": [{"file": "a.py", "s": "Holds `run`.", "cite": ["u1", "x9"]}]}
    got = group_overview.check(answer, item)
    assert [row["s"] for row in got["overview"]] == ["`run` raises on a negative limit."]
    assert got["capability"] is None and got["roles"] == {}
    report = got["report"]
    assert report["kept"] == 1 and len(report["dropped"]) == 4 and report["bad_cites"] == 4
    assert all("do not resolve" in row["why"] for row in report["dropped"])
    rows = [{"id": "pa", "title": "A"}, {"id": "pb", "title": "B"}]
    parents = group_overview._check_parents({"overview": [{"s": "Both pages run.", "cite": ["p1", "p7"]},
                                                          {"s": "A runs.", "cite": ["p1"]}]}, rows, "p", "")
    assert [row["s"] for row in parents["overview"]] == ["A runs."] and parents["report"]["bad_cites"] == 1

# ---- the run ----
def _forms_answer(prompt: str) -> dict:
    if "PAGES:" in prompt and "[p1]" in prompt:
        return {"overview": [{"s": "SECTION-OV: this folder splits its work over its pages.", "cite": ["p1"]},
                             {"s": "It names `nothing_here`.", "cite": ["p1"]}]}
    if "SECTIONS:" in prompt:
        return {"overview": [{"s": "REPO-OV: the repository reserves work.", "cite": ["s1"]},
                             {"s": "An uncited claim.", "cite": ["s99"]}]}
    names = re.findall(r"^\[(u\d+)\] `([^`]+)`", prompt, re.MULTILINE)
    files = re.findall(r"^- (.+)$", prompt.split("FILES:", 1)[1].split("UNITS", 1)[0], re.MULTILINE)
    handle, name = names[0]
    return {"name": "Part " + name, "capability": f"CAP-{name}: does the work of `{name}`.",
            "capability_cite": [handle],
            "overview": [{"s": f"OV-1: `{name}` is where the page starts.", "cite": [handle]},
                         {"s": "OV-BAD: an invented `phantom_call` happens.", "cite": [handle]},
                         {"s": "OV-LINE: a value at a line out of range.", "cite": [f"{handle}:L9000-L9001"]}],
            "files": [{"file": f, "s": f"ROLE: `{name}` lives here.", "cite": [handle]} for f in files]}


def _fake(prompts: list):
    from test_generate import _semantic_answer

    def fake_invoke(**kwargs):
        prompts.append((kwargs["task"], kwargs["prompt"]))
        value = (_forms_answer(kwargs["prompt"]) if kwargs["task"].startswith("forms_")
                 else _semantic_answer(kwargs["prompt"]))
        from cbe.api_completion import _csv_row
        _csv_row(kwargs["csv_path"], {"task": kwargs["task"], "attempt": kwargs["attempt"], "input_tokens": 200,
                                      "output_tokens": 2, "cache_tokens": 0, "result": "ok", "seconds": 0.01})
        return Completion(value, None, json.dumps(value), {"input": 200, "output": 2, "cache": 0}, 0.01)
    return fake_invoke


SOURCES = {
    "src/pkg/core.py": (
        "LIMIT = 3\n\n\n"
        "def reserve(value, retries=LIMIT):\n"
        "    if value < 0:\n"
        "        raise ValueError('negative')\n"
        "    return value\n"
    ),
    "src/pkg/api.py": (
        "from pkg.core import reserve\n\n\n"
        "def book(value):\n"
        "    return reserve(value)\n\n\n"
        "def cancel(value):\n"
        "    return reserve(-value)\n"
    ),
    "src/pkg/util.py": "def _helper(value):\n    return value\n",
}


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    for path, text in SOURCES.items():
        (repo / path).write_text(text, encoding="utf-8")
    (repo / "tests" / "test_core.py").write_text(
        "from pkg.core import reserve\n\n\ndef test_reserve():\n    assert reserve(1) == 1\n", encoding="utf-8")
    return repo


def _run(tmp_path, monkeypatch, run_name="run", **options):
    prompts: list[tuple[str, str]] = []
    monkeypatch.setattr(generator, "invoke", _fake(prompts))
    repo = tmp_path / "repo"
    if not repo.exists():
        repo = _repo(tmp_path)
    run_dir = tmp_path / run_name
    return repo, run_dir, generator.generate(repo, run_dir, model="example/model", jobs=1, **options), prompts


def _docs(run_dir):
    return {path.relative_to(run_dir / "docs").as_posix(): path.read_bytes()
            for path in (run_dir / "docs").rglob("*") if path.is_file()}


def test_on_skips_the_layer_tasks_and_prints_cited_overviews_on_folder_pages(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_groups, "PAGE_MAX", 60)
    _repo_dir, run_dir, result, prompts = _run(tmp_path, monkeypatch, groups="files")
    assert result["status"] == "complete", result
    tasks = {task for task, _ in prompts}
    assert not any(t.startswith("layer_") or t == "overview" for t in tasks)
    assert any(t.startswith("forms_") for t in tasks) and "forms_repository" in tasks
    catalog = json.loads((run_dir / "catalog.json").read_text())
    kinds = {n.get("fg") for n in catalog["nodes"].values()}
    assert kinds == {"root", "section", "page", "heading"}
    assert catalog["pages"]["mode"] == "files"
    docs = {k: v.decode("utf-8") for k, v in _docs(run_dir).items()}
    pages = "".join(text for name, text in docs.items() if name.startswith("nodes/"))
    assert "OV-1:" in pages and "ROLE:" in pages and "Why this is one page:" in pages
    assert "OV-BAD" not in pages and "OV-LINE" not in pages and "phantom_call" not in pages
    assert "REPO-OV" in docs["INDEX.md"] and "(nodes/" in docs["INDEX.md"].split("## Modules")[0]
    assert "Pages follow the repository's folders and files" in docs["INDEX.md"]
    state = json.loads((run_dir / "host" / "state.json").read_text())
    assert state["verify"]["ok"], [c for c in state["verify"]["checks"] if not c["ok"]]
    # the page count is the pages written (INDEX.md and docs/nodes), not the tree's file headings
    summary = json.loads((run_dir / "summary.json").read_text())
    written = 1 + sum(1 for name in docs if name.startswith("nodes/"))
    assert summary["published_pages"] == written == len(catalog["pages"]["pages"]) + 1
    assert summary["published_pages"] < summary["semantic_nodes"]
    data = group_overview.load(run_dir)
    assert data["pages"] and group_overview.totals_of(data)["kept"] < group_overview.totals_of(data)["sentences"]


def _forms_tasks(prompts) -> list[str]:
    return sorted(task for task, _ in prompts if task.startswith("forms_"))


def test_resume_asks_only_the_overview_that_has_no_answer(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_groups, "PAGE_MAX", 60)
    repo, run_dir, _result, prompts = _run(tmp_path, monkeypatch, groups="files")
    before = _docs(run_dir)
    prompts.clear()
    again = generator.generate(repo, run_dir, model="example/model", jobs=1, resume=True)
    assert again["status"] == "complete" and again["groups_files"]["asked"] == 0
    assert _forms_tasks(prompts) == [] and _docs(run_dir).keys() == before.keys()
    assert {k for k, v in _docs(run_dir).items() if v != before[k]} <= {"RUN.md", "slug_map.json", "redirects.json"}
    data = json.loads(group_overview.overlay_path(run_dir).read_text())
    task_of = {row["task"]: key for key, row in data["answers"].items()}
    drop = sorted(t for t in task_of if t.startswith("forms_src-pkg-"))[0]
    del data["answers"][task_of[drop]]
    group_overview.overlay_path(run_dir).write_text(json.dumps(data))
    generator.generate(repo, run_dir, model="example/model", jobs=1, resume=True)
    assert _forms_tasks(prompts) == [drop]


def test_update_rewrites_only_the_overview_whose_units_changed(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_groups, "PAGE_MAX", 60)
    repo, run1, _result, prompts = _run(tmp_path, monkeypatch, groups="files")
    pages = {n for n, row in json.loads((run1 / "catalog.json").read_text())["nodes"].items() if row.get("fg") == "page"}
    (repo / "src" / "pkg" / "util.py").write_text("def _helper(value):\n    return value * 2\n", encoding="utf-8")
    prompts.clear()
    second = generator.generate(repo, tmp_path / "run2", model="example/model", jobs=1, update_from=run1)
    assert second["status"] == "complete"
    state = json.loads((tmp_path / "run2" / "host" / "state.json").read_text())
    assert state["groups"]["mode"] == "files"
    assert not any(t.startswith("layer_") or t == "overview" for t, _ in prompts)
    asked = _forms_tasks(prompts)
    util_page = next(p for p in pages if "util.py" in json.dumps(
        json.loads((run1 / "catalog.json").read_text())["nodes"][p].get("files")))
    assert f"forms_{util_page}" in asked
    assert not any(f"forms_{p}" in asked for p in pages - {util_page})
    assert "OV-1:" in (tmp_path / "run2" / "docs" / "nodes" / f"{util_page}.md").read_text()


def test_the_site_uses_the_folder_tree_and_links_every_citation(tmp_path, monkeypatch) -> None:
    from cbe.site import build_site

    monkeypatch.setattr(file_groups, "PAGE_MAX", 60)
    _repo_dir, run_dir, _result, _prompts = _run(tmp_path, monkeypatch, groups="files")
    out = tmp_path / "site"
    summary = build_site(run_dir, out)
    catalog = json.loads((run_dir / "catalog.json").read_text())
    kinds = [row["fg"] for row in catalog["nodes"].values()]
    assert summary["page_level"] == 2 and summary["sections"] == kinds.count("section")
    assert summary["pages"] == kinds.count("page")
    page = next(out.glob("pages/src-pkg-1.html")).read_text()
    assert "<h2>Overview</h2>" in page and "Why this is one page." in page and "ROLE:" in page
    assert "OV-BAD" not in page
    for target in re.findall(r'href="([^"#]+\.html)#(u-[0-9a-f]{12})"', page):
        assert f'id="{target[1]}"' in (out / "pages" / target[0]).read_text()
    assert "REPO-OV" in (out / "index.html").read_text()


def test_off_writes_the_same_bytes_as_before(tmp_path, monkeypatch) -> None:
    # The default never builds the folder tree, never asks for overviews and keeps the layer tasks.
    _repo_dir, run_dir, result, prompts = _run(tmp_path, monkeypatch)
    assert result["status"] == "complete" and "groups_files" not in result
    assert any(t.startswith("layer_") for t, _ in prompts) and not _forms_tasks(prompts)
    assert not group_overview.overlay_path(run_dir).exists()
    catalog = json.loads((run_dir / "catalog.json").read_text())
    assert not any("fg" in row for row in catalog["nodes"].values()) and catalog["pages"]["mode"] == "budget"
    assert "groups" not in json.loads((run_dir / "host" / "state.json").read_text())


def test_resume_switches_a_finished_layer_run_to_folder_pages_without_reading_again(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_groups, "PAGE_MAX", 60)
    repo, run_dir, _result, prompts = _run(tmp_path, monkeypatch)
    assert any(t.startswith("layer_") for t, _ in prompts)
    prompts.clear()
    again = generator.generate(repo, run_dir, model="example/model", jobs=1, resume=True, groups="files")
    assert again["status"] == "complete" and again["groups_files"]["written"] >= 1
    assert all(t.startswith("forms_") for t, _ in prompts)   # no detail, no layer task asked again
    catalog = json.loads((run_dir / "catalog.json").read_text())
    assert catalog["pages"]["mode"] == "files"
    docs = "".join(v.decode("utf-8") for v in _docs(run_dir).values())
    assert "OV-1:" in docs
    state = json.loads((run_dir / "host" / "state.json").read_text())
    assert state["groups"]["mode"] == "files" and state["verify"]["ok"]
