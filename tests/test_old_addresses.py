"""An update keeps every address the earlier run published: a page that is gone says where its code went,
and so does a page that is still there but no longer explains a function it explained before."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import docs, host_run, old_addresses, page_budget
from cbe.run_records import write_json
from test_growth import _file, _first, _repo, _run, _update

SOURCE = "pkg/a.py"


def _render(tmp_path: Path, name: str, groups: dict[str, list[str]], before: Path | None = None, mode: str = "group",
            joined: dict[str, list[str]] | None = None) -> Path:
    """One run of a chain: ``groups`` names the pages under the root and the functions each explains. The
    source never changes, so whatever moves was moved by the grouping. ``joined`` names the groups among them:
    functions explained as one unit."""
    run = tmp_path / name
    (run / "host").mkdir(parents=True, exist_ok=True)
    uid = "pkg/a.py::function::{}".format
    joined = joined or {}
    known = sorted({fn for fns in groups.values() for name in fns for fn in joined.get(name, [name])})
    single = [fn for fn in known if not any(fn in members for members in joined.values())]
    units = {uid(fn): {"id": uid(fn), "kind": "function", "explain": f"`{fn}` adds one to the value."} for fn in single}
    units |= {f"grp:{name}": {"id": f"grp:{name}", "kind": "group", "members": [uid(fn) for fn in fns],
                              "explain": "They add to the value."} for name, fns in joined.items()}
    inventory = {SOURCE: {"tokens": 100, "nlines": 900, "symbols": [
        {"id": uid(fn), "name": fn, "kind": "function", "lines": [[1 + 5 * i, 4 + 5 * i]]} for i, fn in enumerate(known)]}}
    tree = {"nodes": [{"id": "root", "parent": None, "title": "Demo", "unit_ids": []}] + [
        {"id": nid, "parent": "root", "title": f"Work of {nid}", "capability": f"Does {nid}.", "summary": "Steps.",
         "unit_ids": [f"grp:{fn}" if fn in joined else uid(fn) for fn in fns]} for nid, fns in groups.items()], "depends_on": []}
    dispositions = {key: {"how": "unit", "unit": key} for key in units}
    dispositions |= {uid(fn): {"how": "grouped", "unit": f"grp:{name}"} for name, fns in joined.items() for fn in fns}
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


def _pages(run: Path) -> dict[str, str]:
    return {path.stem: path.read_text() for path in (run / "docs/nodes").glob("*.md")}


def _moves(run: Path) -> dict[tuple[str, str], str | None]:
    """``{(function, old page): new page}``; ``None`` for a function that is gone."""
    rows = json.loads((run / "docs/symbol_moves.json").read_text())["moves"]
    return {(row["name"], Path(row["old_page"]).stem): None if row.get("deleted") else Path(row["new_page"]).stem for row in rows}


def _reaches(run: Path, start: str, name: str) -> bool:
    """A reader of ``start`` finds ``name`` there, or one link away under the heading that explains it."""
    text = _pages(run)[start]
    if f"### `{name}`" in text:
        return True
    hops = [line.split(f"[`{name}`](", 1)[1].split(")")[0] for line in text.splitlines() if f"[`{name}`](" in line]
    if docs.treename.is_redirect_stub(text):  # the page went as a whole, or lists what went elsewhere
        hops += [_redirects(run)[start].removeprefix("nodes/")]
    file, _, anchor = hops[0].partition("#")
    page = _pages(run)[file.removesuffix(".md")]
    return f"### `{name}`" in page and (not anchor or old_addresses.page_anchors(page)[f"`{name}`"] == anchor)


def test_a_function_that_moves_leaves_word_on_its_old_page_and_no_other_page_changes(tmp_path):
    first = _render(tmp_path, "r0", {"a": ["load_all", "save"], "b": ["send"], "c": ["parse"]})
    second = _render(tmp_path, "r1", {"a": ["save"], "b": ["send", "load_all"], "c": ["parse"]}, first)
    old, new = _pages(first), _pages(second)
    assert new["c"] == old["c"] and new["root"] == old["root"]  # nothing left them: byte for byte the same
    assert new["a"].endswith("## Moved Symbols\n\n- To [Work of b](b.md): [`load_all`](b.md#load_all)\n")
    assert "Moved Symbols" not in new["b"] + old["a"] and not (first / "docs/symbol_moves.json").exists()
    row, = json.loads((second / "docs/symbol_moves.json").read_text())["moves"]
    assert row == {"symbol_id": "pkg/a.py::function::load_all", "name": "load_all",
                   "old_page": "nodes/a.md", "old_anchor": "load_all", "old_unit": "pkg/a.py::function::load_all",
                   "new_page": "nodes/b.md", "new_anchor": "load_all", "new_unit": "pkg/a.py::function::load_all"}
    listed = next(p for p in json.loads((second / "catalog.json").read_text())["pages"]["pages"] if p["root"] == "a")
    assert listed["tokens"] == docs.count_text_tokens(new["a"])
    third = _render(tmp_path, "r2", {"a": ["save"], "b": ["send", "load_all"], "c": ["parse"]}, second)
    assert _pages(third) == new  # an update that moves nothing changes no page


def test_a_chain_of_moves_is_one_hop_from_every_page_a_function_was_on(tmp_path):
    steps = [{"a": ["f", "keep"], "b": ["g"], "c": ["h", "k"], "d": ["m"]},
             {"a": ["keep"], "b": ["g", "f"], "c": ["h", "k"], "d": ["m"]},      # f: a > b
             {"a": ["keep"], "b": ["g"], "c": ["h", "f"], "d": ["m", "k"]},      # f: b > c, k: c > d
             {"a": ["keep"], "b": ["g"], "d": ["m", "k", "h"], "e": ["f"]},      # c is gone: h > d, f > e
             {"a": ["keep", "f"], "b": ["g"], "d": ["m", "k"]}]                  # f returns, h is deleted, e is gone
    runs = []
    for number, groups in enumerate(steps):
        runs.append(_render(tmp_path, f"r{number}", groups, runs[-1] if runs else None))
        for earlier, then in zip(runs, steps):
            for page, fns in then.items():
                for fn in fns:
                    if any(fn in now for now in groups.values()):
                        assert _reaches(runs[-1], page, fn), (number, page, fn)
    assert _moves(runs[2]) == {("f", "a"): "c", ("f", "b"): "c", ("k", "c"): "d"}
    assert _moves(runs[4]) == {("f", "b"): "a", ("f", "c"): "a", ("f", "e"): "a", ("k", "c"): "d",
                               ("h", "c"): None, ("h", "d"): None}
    assert "Moved Symbols" not in _pages(runs[4])["a"] and "`h`" not in _pages(runs[4])["d"]


def test_verify_reports_a_move_that_leads_nowhere(tmp_path, monkeypatch):
    monkeypatch.setattr(page_budget, "DEFAULT_PAGE_BUDGET", 600)
    repo = _repo(tmp_path)
    first = _first(tmp_path, repo)
    second, _ = _update(tmp_path, repo, first)
    assert _check(second, "moved_symbols_reachable")["ok"]
    path = second / "docs/symbol_moves.json"
    assert json.loads(path.read_text())["moves"] == []
    uid, row = next(iter(json.loads((second / "docs/symbol_map.json").read_text())["symbols"].items()))
    move = {"symbol_id": uid, "name": row["name"], "old_page": "nodes/x.md", "old_anchor": "", "old_unit": uid,
            "new_page": row["page"], "new_anchor": row["anchor"], "new_unit": uid}
    # Give the synthetic move a real source page and a link a reader could follow.
    (second / "docs/nodes/x.md").write_text(old_addresses.moved_section([move], "nodes/x.md",
                                              {Path(row["page"]).stem: "Destination"}))
    for change, ok in (({}, True), ({"new_anchor": "nowhere"}, False), ({"new_page": "nodes/gone.md"}, False),
                       ({"new_page": "nodes/gone.md", "deleted": True}, False)):
        path.write_text(json.dumps({"moves": [{**move, **change}]}))
        assert _check(second, "moved_symbols_reachable")["ok"] == ok, change
    # a function whose page changed without a word in the table is found from the copy of the earlier run
    path.write_text(json.dumps({"moves": []}))
    kept = json.loads((second / "host" / old_addresses.EARLIER).read_text())
    kept["symbols"][uid]["page"] = "nodes/before.md"
    write_json(second / "host" / old_addresses.EARLIER, kept)
    assert _check(second, "moved_symbols_reachable")["detail"]["broken"] == [f"{uid}: nodes/before.md: left without a word"]


def test_a_run_made_before_the_symbol_map_is_read_from_its_catalog_and_pages(tmp_path):
    first = _render(tmp_path, "r0", {"a": ["f", "g"], "b": ["h"]})
    kept = old_addresses.snapshot(first)["symbols"]
    (first / "docs/symbol_map.json").unlink()
    assert kept and old_addresses.snapshot(first)["symbols"] == kept
    assert _moves(_render(tmp_path, "r1", {"a": ["g"], "b": ["h", "f"]}, first)) == {("f", "a"): "b"}


def test_an_update_keeps_what_every_earlier_unit_explained(tmp_path):
    first = _render(tmp_path, "r0", {"a": ["pair"], "b": ["h"]}, None, "group", {"pair": ["f", "g"]})
    second = _render(tmp_path, "r1", {"a": ["pair", "f"], "b": ["h"]}, first, "group", {"pair": ["g", "k"]})
    third = _render(tmp_path, "r2", {"a": ["f", "g", "k"], "b": ["h"]}, second)
    ids = {name: f"pkg/a.py::function::{name}" for name in "fghk"}
    seen = [old_addresses.snapshot(run)["unit_members"] for run in (first, second, third)]
    assert seen[0] == {"grp:pair": ["grp:pair", ids["f"], ids["g"]], ids["h"]: [ids["h"]]}
    assert seen[1] == {"grp:pair": ["grp:pair", ids["f"], ids["g"], ids["k"]], ids["f"]: [ids["f"]], ids["h"]: [ids["h"]]}
    assert seen[2] == {**seen[1], ids["g"]: [ids["g"]], ids["k"]: [ids["k"]]}


def test_headings_get_the_anchors_a_markdown_viewer_gives_them():
    text = "# A page\n\n### `Pool.submit`\n\n### `run_it (a.py)`\n\n```\n# not a heading\n```\n\n### `run_it a.py`\n"
    assert old_addresses.page_anchors(text) == {"A page": "a-page", "`Pool.submit`": "poolsubmit",
                                                "`run_it (a.py)`": "run_it-apy", "`run_it a.py`": "run_it-apy-1"}


def test_the_note_that_functions_moved_is_a_reason_to_be_over_the_budget():
    reason = page_budget.over_reason
    band, moved = page_budget.GROWN_WITHIN_BAND, page_budget.MOVES_OVER_BUDGET
    assert reason(110, 100, band, moved) == band and reason(121, 100, band, moved) == moved
    assert reason(100, 100, None, moved) is None and reason(101, 100, None, moved) == moved


def _reachable(run):
    texts = {f"nodes/{slug}.md": text for slug, text in _pages(run).items()}
    return old_addresses.check_moves(run, texts)


@pytest.mark.parametrize("damage", ["link", "missing", "both", "map", "unit", "deleted"])
def test_move_must_reach_its_own_section_even_when_another_anchor_exists(tmp_path, damage):
    a = _render(tmp_path, "r0", {"a": ["example", "stay"], "b": ["other"]})
    b = _render(tmp_path, "r1", {"a": ["stay"], "b": ["example", "other"]}, a)
    page = b / "docs/nodes/a.md"
    link = page.read_text()
    table = b / "docs/symbol_moves.json"
    good = json.loads(table.read_text())
    assert _reachable(b)[0] and "b.md#example" in link
    row, = good["moves"]
    if damage in {"link", "missing", "both", "map"}:
        page.write_text(link.replace("b.md#example", "" if damage == "missing" else "b.md#other"))
    if damage in {"both", "map"}:
        row["new_anchor"] = "other"
    if damage == "map":  # even if both files and the link agree
        mapping = b / "docs/symbol_map.json"
        data = json.loads(mapping.read_text())
        data["symbols"][row["symbol_id"]]["anchor"] = "other"
        write_json(mapping, data)
    if damage == "unit":
        row["new_unit"] = "pkg/a.py::function::other"
    if damage == "deleted":
        row["deleted"] = True
    write_json(table, good)
    assert not _reachable(b)[0]


def _omit_move(run, page):
    path = run / "docs/symbol_moves.json"
    rows = json.loads(path.read_text())["moves"]
    ok, detail = _reachable(run)
    assert ok and detail["all_published_old_link_ok"] and len(detail["published_rounds"]) == 2
    assert detail["published_rounds"][-1] == {"checked": 3, "reached": 3}
    kept = [row for row in rows if row["old_page"] != f"nodes/{page}.md"]
    assert len(kept) == len(rows) - 1
    write_json(path, {"moves": kept})
    ok, detail = _reachable(run)
    assert not ok and "example" in str(detail["broken"])
    assert not detail["all_published_old_link_ok"]
    assert sum(r["checked"] - r["reached"] for r in detail["published_rounds"]) == 1


def test_move_from_a_page_first_published_midway_is_required(tmp_path):
    a = _render(tmp_path, "r0", {"a": ["stay"], "b": ["other"]})
    b = _render(tmp_path, "r1", {"a": ["stay", "example"], "b": ["other"]}, a)
    c = _render(tmp_path, "r2", {"a": ["stay"], "b": ["other", "example"]}, b)
    _omit_move(c, "a")


def test_return_to_original_page_still_requires_the_intermediate_move(tmp_path):
    a = _render(tmp_path, "r0", {"a": ["example", "stay"], "b": ["other"]})
    b = _render(tmp_path, "r1", {"a": ["stay"], "b": ["other", "example"]}, a)
    c = _render(tmp_path, "r2", {"a": ["example", "stay"], "b": ["other"]}, b)
    _omit_move(c, "b")


def test_two_moves_still_require_the_first_address(tmp_path):
    a = _render(tmp_path, "r0", {"a": ["example", "stay"], "b": ["other"]})
    b = _render(tmp_path, "r1", {"a": ["stay"], "b": ["other", "example"]}, a)
    c = _render(tmp_path, "r2", {"a": ["stay"], "b": ["other"], "c": ["example"]}, b)
    _omit_move(c, "a")


def test_a_returning_declaration_cannot_be_treated_as_deleted(tmp_path):
    a = _render(tmp_path, "r0", {"a": ["example", "stay"]})
    b = _render(tmp_path, "r1", {"a": ["stay"]}, a)
    c = _render(tmp_path, "r2", {"a": ["stay"], "b": ["example"]}, b)
    assert _reachable(c)[0]
    table = c / "docs/symbol_moves.json"
    move, = json.loads(table.read_text())["moves"]
    move["deleted"] = True
    write_json(table, {"moves": [move]})
    assert not _reachable(c)[0]
    path = c / "docs/symbol_map.json"
    data = json.loads(path.read_text())
    del data["symbols"][move["symbol_id"]]
    write_json(path, data)
    assert not _reachable(c)[0]


def test_rounds_yields_distinct_snapshots(tmp_path):
    a = _render(tmp_path, "r0", {"a": ["example", "stay"], "b": ["other"]})
    b = _render(tmp_path, "r1", {"a": ["stay"], "b": ["other", "example"]}, a)
    c = _render(tmp_path, "r2", {"a": ["stay"], "b": ["other"], "c": ["example"]}, b)
    rounds = list(old_addresses._rounds(old_addresses.snapshot(c)))
    sid = "pkg/a.py::function::example"
    assert [r[sid] for r in rounds] == ["nodes/c.md", "nodes/b.md", "nodes/a.md"]


@pytest.mark.parametrize("joined_name,old_anchor", [("pair", "pair"), ("other", "other")])
def test_same_page_anchor_change_emits_move_and_rejects_omission(tmp_path, joined_name, old_anchor):
    a = _render(tmp_path, "r0", {"a": [joined_name, "stay"], "b": ["z"]}, joined={joined_name: ["example", "other"]})
    b = _render(tmp_path, "r1", {"a": ["example", "other", "stay"], "b": ["z"]}, a)
    sid = "pkg/a.py::function::example"
    rows = [r for r in json.loads((b / "docs/symbol_moves.json").read_text())["moves"] if r["symbol_id"] == sid]
    assert len(rows) == 1
    assert rows[0]["old_page"] == "nodes/a.md" and rows[0]["old_anchor"] == old_anchor
    assert rows[0]["new_page"] == "nodes/a.md" and rows[0]["new_anchor"] == "example"
    assert "[`example`](a.md#example)" in (b / "docs/nodes/a.md").read_text()
    ok, detail = _reachable(b)
    assert ok and detail["all_published_old_link_ok"]

    # Omitting the same-page move must fail verification even though example stayed on nodes/a.md.
    table = b / "docs/symbol_moves.json"
    all_rows = json.loads(table.read_text())["moves"]
    write_json(table, {"moves": [r for r in all_rows if r["symbol_id"] != sid]})
    ok, detail = _reachable(b)
    assert not ok and not detail["all_published_old_link_ok"]
    assert any(sid in err for err in detail["broken"])


def test_same_page_anchor_return_keeps_intermediate_anchor_tracked(tmp_path):
    a = _render(tmp_path, "r0", {"a": ["pair", "stay"], "b": ["z"]}, joined={"pair": ["example", "other"]})
    b = _render(tmp_path, "r1", {"a": ["example", "other", "stay"], "b": ["z"]}, a)
    c = _render(tmp_path, "r2", {"a": ["pair", "stay"], "b": ["z"]}, b, joined={"pair": ["example", "other"]})
    sid = "pkg/a.py::function::example"
    ok, detail = _reachable(c)
    assert ok and detail["all_published_old_link_ok"]
    rows = [r for r in json.loads((c / "docs/symbol_moves.json").read_text())["moves"] if r["symbol_id"] == sid]
    assert [(r["old_anchor"], r["new_anchor"]) for r in rows] == [("example", "pair")]
    table = c / "docs/symbol_moves.json"
    all_rows = json.loads(table.read_text())["moves"]
    write_json(table, {"moves": [r for r in all_rows if r["symbol_id"] != sid]})
    ok, detail = _reachable(c)
    assert not ok and not detail["all_published_old_link_ok"]


def test_same_page_anchor_history_tracks_rounds_without_prior_moves(tmp_path):
    a = _render(tmp_path, "r0", {"a": ["pair", "stay"], "b": ["z"]}, joined={"pair": ["example", "other"]})
    b = _render(tmp_path, "r1", {"a": ["example", "other", "stay"], "b": ["z"]}, a)
    c = _render(tmp_path, "r2", {"a": ["triple", "stay"], "b": ["z"]}, b, joined={"triple": ["example", "other"]})
    sid = "pkg/a.py::function::example"
    rounds = list(old_addresses._round_addresses(old_addresses.snapshot(c)))
    assert [r[sid] for r in rounds] == [
        ("nodes/a.md", "triple"),
        ("nodes/a.md", "example"),
        ("nodes/a.md", "pair"),
    ]
    rows = [r for r in json.loads((c / "docs/symbol_moves.json").read_text())["moves"] if r["symbol_id"] == sid]
    assert {(r["old_anchor"], r["new_anchor"]) for r in rows} == {("pair", "triple"), ("example", "triple")}
    # Even if prior moves are dropped from earlier_docs.json, anchor_history still catches a missing r0 anchor.
    earlier = c / "host" / old_addresses.EARLIER
    kept = json.loads(earlier.read_text())
    kept["moves"] = []
    write_json(earlier, kept)
    table = c / "docs/symbol_moves.json"
    all_rows = json.loads(table.read_text())["moves"]
    write_json(table, {"moves": [r for r in all_rows if not (r["symbol_id"] == sid and r["old_anchor"] == "pair")]})
    ok, detail = _reachable(c)
    assert not ok and not detail["all_published_old_link_ok"]
    assert any(sid in err and "#pair" in err for err in detail["broken"])


