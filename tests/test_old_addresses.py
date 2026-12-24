"""An update keeps every address the earlier run published: a page that is gone says where its code went."""
from __future__ import annotations

import json
from pathlib import Path

from cbe import docs, host_run, old_addresses, page_budget
from cbe.run_records import write_json
from test_growth import _file, _first, _repo, _run, _update

SOURCE = "pkg/a.py"


def _render(tmp_path: Path, name: str, groups: dict[str, list[str]], before: Path | None = None, mode: str = "group") -> Path:
    """One run of a chain: ``groups`` names the pages under the root and the functions each explains. The
    source never changes, so whatever moves was moved by the grouping."""
    run = tmp_path / name
    (run / "host").mkdir(parents=True, exist_ok=True)
    uid = "pkg/a.py::function::{}".format
    known = sorted({fn for fns in groups.values() for fn in fns})
    units = {uid(fn): {"id": uid(fn), "kind": "function", "explain": f"`{fn}` adds one to the value."} for fn in known}
    inventory = {SOURCE: {"tokens": 100, "nlines": 900, "symbols": [
        {"id": uid(fn), "name": fn, "kind": "function", "lines": [[1 + 5 * i, 4 + 5 * i]]} for i, fn in enumerate(known)]}}
    tree = {"nodes": [{"id": "root", "parent": None, "title": "Demo", "unit_ids": []}] + [
        {"id": nid, "parent": "root", "title": f"Work of {nid}", "capability": f"Does {nid}.", "summary": "Steps.",
         "unit_ids": [uid(fn) for fn in fns]} for nid, fns in groups.items()], "depends_on": []}
    dispositions = {key: {"how": "unit", "unit": key} for key in units}
    if before is not None:
        write_json(run / "host" / old_addresses.EARLIER, old_addresses.snapshot(before))
    docs.render(run_dir=run, source_root=tmp_path, inventory=inventory, units=units, dispositions=dispositions,
                tree=tree, languages={SOURCE: "python"}, pages=mode)
    failed = [row for row in docs.verify(run, inventory, units, dispositions, tree)
              if not row["ok"] and row["check"] != "semantic_dispositions_cover_inventory"]
    assert not failed, failed
    return run


def _redirects(run: Path) -> dict[str, str]:
    table = json.loads((run / "docs" / "redirects.json").read_text())["redirects"]
    return {slug: row["target_page"] for slug, row in table.items()}


def _check(run: Path, name: str) -> dict:
    return next(row for row in host_run.verify(run)["checks"] if row["check"] == name)


def test_a_page_that_is_gone_after_an_update_sends_its_readers_on(tmp_path, monkeypatch):
    monkeypatch.setattr(page_budget, "DEFAULT_PAGE_BUDGET", 600)
    repo = _repo(tmp_path)
    first = _first(tmp_path, repo)
    published = {path.name for path in (first / "docs/nodes").glob("*.md")}
    catalog = json.loads((first / "catalog.json").read_text())
    page = sorted({row["page"] for row in catalog["units"].values()} - {"nodes/repo.md"})[0]
    for uid, row in catalog["units"].items():  # every file that page explains
        if row["page"] == page:
            (repo / uid.split("::")[0]).unlink(missing_ok=True)
    second, _ = _update(tmp_path, repo, first)
    gone = published - {f"{page['root']}.md" for page in json.loads((second / "catalog.json").read_text())["pages"]["pages"]}
    assert gone and {f"{slug}.md" for slug in _redirects(second)} == gone
    assert published <= {path.name for path in (second / "docs/nodes").glob("*.md")}
    assert _check(second, "earlier_pages_reachable")["detail"] == {"pages": len(published), "lost": []}
    table = (second / "docs/redirects.json").read_text()
    host_run.render(second)
    assert (second / "docs/redirects.json").read_text() == table

    _file(repo, "part_05.py", ["step_05_0"])
    third, _ = _update(tmp_path, repo, second, name="run3")  # two updates later the address still answers
    assert gone <= {f"{slug}.md" for slug in _redirects(third)}

    slug = sorted(gone)[0][:-3]
    doc = json.loads((third / "docs/redirects.json").read_text())
    del doc["redirects"][slug]
    (third / "docs/redirects.json").write_text(json.dumps(doc))
    assert _check(third, "earlier_pages_reachable")["detail"]["lost"] == [slug]
    assert not host_run.verify(third)["ok"]


def test_a_page_that_moves_twice_is_one_hop_away_and_a_page_that_returns_has_no_redirect(tmp_path):
    fns = ["one", "two"]
    a = _render(tmp_path, "r0", {"a": fns, "z": ["other"]})
    b = _render(tmp_path, "r1", {"b": fns, "z": ["other"]}, a)
    assert _redirects(b) == {"a": "nodes/b.md"}
    c = _render(tmp_path, "r2", {"c": fns, "z": ["other"]}, b)
    assert _redirects(c) == {"a": "nodes/c.md", "b": "nodes/c.md"}
    back = _render(tmp_path, "r3", {"a": fns, "z": ["other"]}, c)  # a is a page again: no loop a > b > a
    assert _redirects(back) == {"b": "nodes/a.md", "c": "nodes/a.md"}
    assert not docs.treename.is_redirect_stub((back / "docs/nodes/a.md").read_text())


def test_a_damaged_redirect_that_names_itself_or_a_ring_ends_at_the_entry_page(tmp_path):
    a = _render(tmp_path, "r0", {"a": ["one"], "z": ["other"]})
    doc = json.loads((a / "docs/redirects.json").read_text())
    doc["redirects"] = {slug: {"target_page": f"nodes/{to}.md", "relative_target": f"{to}.md", "anchor": "", "reason": "renamed"}
                        for slug, to in (("self", "self"), ("x", "y"), ("y", "x"))}
    (a / "docs/redirects.json").write_text(json.dumps(doc))
    after = _render(tmp_path, "r1", {"a": ["one"], "z": ["other"]}, a)
    assert _redirects(after) == dict.fromkeys(("self", "x", "y"), "INDEX.md")


def test_an_update_from_a_run_without_a_slug_map_says_it_did_not_check_the_pages(tmp_path):
    repo = _repo(tmp_path, files=4)
    first = _first(tmp_path, repo)
    for name in ("slug_map.json", "redirects.json"):
        (first / "docs" / name).unlink()
    _file(repo, "part_01.py", ["step_01_0"])
    second = Path(host_run.plan(repo, tmp_path / "run2", review="none", jobs=8, update_from=first)["run_dir"])
    _run(second)
    row = _check(second, "earlier_pages_reachable")
    assert row["ok"] and "slug_map.json" in row["detail"]["skipped"]
    assert not any(check["check"].startswith("earlier_") for check in host_run.verify(first)["checks"])
