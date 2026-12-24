"""`cbe site`: the HTML reading site made from a finished run (off unless asked).

A run rendered by ``docs.render`` (five levels, a test-only section and a call
dependency added to its catalog) and the published flask example are turned into sites; the
tests read the written HTML the way a browser would follow it."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

from cbe import docs
from cbe.cli import main
from cbe.site import build_site
from cbe.site.markdown import block, inline
from cbe.site.plan import build_plan, choose_page_level
from cbe.tested import is_test_path

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
TEXT = "It reads the incoming value, checks the boundary, and returns the result to the caller. "


def _case() -> dict:
    """root > t1, t2 > sections > pages > parts. Section t2s2 holds only test code."""
    rows = [("root", None)]
    for top in ("t1", "t2"):
        rows.append((top, "root"))
        for s in (1, 2):
            sec = f"{top}s{s}"
            rows.append((sec, top))
            for p in (1, 2):
                rows.append((f"{sec}p{p}", sec))
                rows.append((f"{sec}p{p}x", f"{sec}p{p}"))
    units, nodes = {}, []
    for nid, parent in rows:
        path = f"tests/test_{nid}.py" if nid.startswith("t2s2") else f"src/{nid}.py"
        ids = [f"{path}::function::f_{nid}_{i}" for i in range(2)] if nid.endswith(("x", "p1", "p2")) else []
        for uid in ids:
            units[uid] = {"id": uid, "kind": "function", "summary": f"`{uid.rsplit('::', 1)[1]}` does one step.",
                          "explain": TEXT * 3, "ranges": [{"path": path, "lines": [[3, 9]]}]}
        nodes.append({"id": nid, "parent": parent, "title": nid.upper(), "summary": f"{nid} groups related work.",
                      "capability": f"{nid} is responsible for one thing.", "unit_ids": ids})
    return {"units": units, "tree": {"nodes": nodes, "depends_on": []}}


@pytest.fixture()
def run(tmp_path: Path) -> Path:
    case = _case()
    run = tmp_path / "run"
    run.mkdir()
    docs.render(run_dir=run, source_root=tmp_path, inventory={}, units=case["units"], dispositions={},
                tree=case["tree"], languages={}, overview={"overview": "A five-level fixture for the site."})
    catalog = json.loads((run / "catalog.json").read_text())
    catalog["node_dependencies"] = [
        {"from": "t1s1p1x", "to": "t2s1p2x", "count": 3, "containment": False},
        {"from": "t1s2p1", "to": "t1s1p1", "count": 2, "containment": False},
        {"from": "t1s1p1x", "to": "t1s1p1", "count": 9, "containment": True}]
    (run / "catalog.json").write_text(json.dumps(catalog))
    (run / "host").mkdir(exist_ok=True)
    # Left by `--page-briefs` of 4.1 to 4.3: read by nothing now, and in nobody's way.
    (run / "host" / "briefs.json").write_text(json.dumps({
        "schema": "cbe-briefs/1", "pages": {"t1s1p1": {"brief": "A call enters `f_t1s1p1_0` (L3)."}},
        "flows": [{"name": "Main path", "text": "Work enters [[t1s1p1]] and ends in [[gone]]."}]}))
    (run / "docs" / "BUILD.md").write_text("# fixture: how to build\n\n## Install\n\n- run `make` — `Makefile:L1`\n")
    return run


class _Doc(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.hrefs, self.nav_hrefs, self._nav = [], [], [], 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "nav":
            self._nav += 1
        if a.get("id"):
            self.ids.append(a["id"])
        if tag == "a" and a.get("href"):
            self.hrefs.append(a["href"])
            if self._nav:
                self.nav_hrefs.append(a["href"])

    def handle_endtag(self, tag):
        if tag == "nav":
            self._nav -= 1


def _read(site: Path) -> dict[str, _Doc]:
    out = {}
    for path in sorted(site.rglob("*.html")):
        doc = _Doc()
        doc.feed(path.read_text(encoding="utf-8"))
        out[path.relative_to(site).as_posix()] = doc
    return out


def _broken(site: Path, docs_: dict[str, _Doc]) -> list[str]:
    bad = []
    for rel, doc in docs_.items():
        for href in doc.hrefs:
            if re.match(r"^[a-z]+:", href):
                continue
            target, _, frag = href.partition("#")
            dest = (Path(rel).parent / target).as_posix() if target else rel
            dest = str(Path(dest)).replace("\\", "/")
            dest = re.sub(r"[^/]+/\.\./", "", dest)
            if dest not in docs_ or (frag and frag not in docs_[dest].ids):
                bad.append(f"{rel} -> {href}")
    return bad


def test_two_levels_under_the_top_groups_with_parts_inside_pages(run: Path, tmp_path: Path) -> None:
    summary = build_site(run, tmp_path / "site", page_level=3)
    assert (summary["page_level"], summary["headings"], summary["sections"], summary["pages"]) == (3, 2, 4, 8)
    pages = sorted(p.stem for p in (tmp_path / "site" / "pages").glob("*.html"))
    assert pages == sorted([f"t{t}s{s}" for t in (1, 2) for s in (1, 2)]
                           + [f"t{t}s{s}p{p}" for t in (1, 2) for s in (1, 2) for p in (1, 2)])
    page = (tmp_path / "site" / "pages" / "t1s1p1.html").read_text()
    assert 'id="t1s1p1x"' in page and "How it works" not in page
    assert 'Where: <a href="../index.html">' in page and 'href="../index.html#t1">T1</a>' in page \
        and 'href="t1s1.html">1 T1S1</a>' in page
    assert "<h1>1.1 T1S1P1</h1>" in page


def test_every_unit_is_printed_once_and_every_link_resolves(run: Path, tmp_path: Path) -> None:
    build_site(run, tmp_path / "site", page_level=3)
    read = _read(tmp_path / "site")
    units = json.loads((run / "catalog.json").read_text())["units"]
    anchors = [i for doc in read.values() for i in doc.ids if i.startswith("u-")]
    assert sorted(anchors) == sorted(docs.anchor(u) for u in units)
    assert _broken(tmp_path / "site", read) == []


def test_the_sidebar_lists_every_page_once_and_folds_the_test_section(run: Path, tmp_path: Path) -> None:
    build_site(run, tmp_path / "site", page_level=3)
    site = tmp_path / "site"
    read = _read(site)
    nav = [h.split("#")[0] for h in read["index.html"].nav_hrefs if h.startswith("pages/")]
    assert sorted(nav) == sorted(f"pages/{p.name}" for p in (site / "pages").glob("*.html"))
    index = (site / "index.html").read_text()
    fold = re.search(r'<details class="pf-nav-tests">(.*?)</details>', index, re.S)
    assert fold and "Tests and fixtures: 1 sections, 2 pages" in fold.group(1)
    assert "pages/t2s2.html" in fold.group(1) and "pages/t2s1.html" not in fold.group(1)
    page = (site / "pages" / "t2s2p1.html").read_text()
    assert '<details class="pf-nav-tests" open>' in page and 'aria-current="page">4.1 T2S2P1</a>' in page
    # every page carries the same sidebar
    assert len({tuple(h.split("#")[0].removeprefix("../").removeprefix("pages/") for h in d.nav_hrefs)
                for rel, d in read.items() if rel.startswith("pages/")}) == 1


def test_the_search_index_reaches_every_unit_page_and_section(run: Path, tmp_path: Path) -> None:
    summary = build_site(run, tmp_path / "site", page_level=3)
    site = tmp_path / "site"
    raw = (site / "search-index.js").read_text()
    rows = json.loads(raw.removeprefix("window.CBE_SITE_INDEX=").rstrip(";\n"))
    assert summary["search_rows"] == len(rows)
    units = json.loads((run / "catalog.json").read_text())["units"]
    assert {r[2].split("#")[1] for r in rows if "#u-" in r[2]} == {docs.anchor(u) for u in units}
    assert {r[1] for r in rows} >= {"page", "section", "tests/test_t2s2p1x.py"}
    read = _read(site)
    for name, _what, href in rows:
        page, _, frag = href.partition("#")
        assert page in read and (not frag or frag in read[page].ids), (name, href)
    assert (site / "search.js").read_text().count("CBE_SITE_INDEX") == 2


def test_calls_into_and_called_from_count_per_page(run: Path, tmp_path: Path) -> None:
    build_site(run, tmp_path / "site", page_level=3)
    page = (tmp_path / "site" / "pages" / "t1s1p1.html").read_text()
    rail = page.split('<aside class="pf-right" id="pf-right">', 1)[1]
    into, came = rail.split("Used by</h2>")
    assert "3.2 T2S1P2</a> <span class=\"pf-num\">3 calls" in into
    assert "2.1 T1S2P1</a> <span class=\"pf-num\">2 calls" in came and "9 calls" not in rail


def test_the_entry_page_links_the_build_page_and_an_old_run_with_page_briefs_still_renders(run: Path, tmp_path: Path) -> None:
    build_site(run, tmp_path / "site", page_level=3)
    index = (tmp_path / "site" / "index.html").read_text()
    assert "Main flows" not in index
    assert "A five-level fixture for the site." in index and 'href="BUILD.html"' in index
    assert "<code>make</code>" in (tmp_path / "site" / "BUILD.html").read_text()


def test_the_budget_picks_the_page_level(run: Path, tmp_path: Path) -> None:
    catalog = json.loads((run / "catalog.json").read_text())
    sizes = {"wide": lambda n, u: 10, "narrow": lambda n, u: 400 * len(u)}
    assert build_plan(catalog, sizes["wide"], budget=2500).page_level == 2
    assert build_plan(catalog, sizes["narrow"], budget=2000).page_level == 3
    assert build_plan(catalog, sizes["narrow"], budget=1).page_level == 4
    depth = {"r": 0, "a": 1}
    assert choose_page_level(["r", "a"], depth, {"r": 9, "a": 9}, 1) == 1


def test_the_out_folder_is_only_ever_one_written_by_cbe_site(run: Path, tmp_path: Path) -> None:
    out = tmp_path / "site"
    out.mkdir()
    (out / "notes.txt").write_text("mine")
    with pytest.raises(ValueError, match="not empty"):
        build_site(run, out)
    (out / "notes.txt").unlink()
    build_site(run, out, page_level=3)
    build_site(run, out, page_level=2)
    assert not (out / "pages" / "t1s1p1.html").exists() and (out / "pages" / "t1.html").exists()
    (out / "notes.txt").write_text("mine")
    build_site(run, out, page_level=3)
    assert (out / "notes.txt").read_text() == "mine"


def test_the_page_level_is_kept_when_the_tree_grows(run: Path, tmp_path: Path) -> None:
    out = tmp_path / "site"
    first = build_site(run, out)
    names = sorted(p.name for p in (out / "pages").glob("*.html"))
    assert first["page_level"] == 2 and "chosen by the 2,500-token page budget" in first["page_level_note"]
    assert json.loads((out / ".cbe-site.json").read_text())["page_level"] == 2
    catalog = json.loads((run / "catalog.json").read_text())
    for unit in catalog["units"].values():  # every group grows well past the page budget
        unit["explain"] = TEXT * 25
    (run / "catalog.json").write_text(json.dumps(catalog))
    assert build_site(run, tmp_path / "fresh")["page_level"] == 3  # a new folder would cut deeper
    again = build_site(run, out)
    assert again["page_level"] == 2 and again["page_level_note"] == "kept page level 2 from the earlier site in this folder"
    assert sorted(p.name for p in (out / "pages").glob("*.html")) == names
    moved = build_site(run, out, page_level=3)
    assert moved["page_level_note"] == "changed page level from 2 to 3 (--page-level)"
    assert build_site(run, out)["page_level"] == 3


def test_contents_and_calls_rail_fold_from_the_band(run: Path, tmp_path: Path) -> None:
    build_site(run, tmp_path / "site", page_level=3)
    site = tmp_path / "site"
    for path in site.rglob("*.html"):
        text = path.read_text()
        head = text.split("</head>", 1)[0]
        assert "panels.js" in head and 'data-panel="left" aria-controls="pf-left"' in text and 'id="pf-left"' in text
        rail = 'id="pf-right"' in text
        assert rail == ('data-panel="right" aria-controls="pf-right"' in text), path.name
    assert 'data-panel="right"' in (site / "pages" / "t1s1p1.html").read_text()
    script = (site / "panels.js").read_text()
    assert "(orientation: portrait), (max-width: 760px)" in script and "localStorage.setItem" in script


# panels.js run in node against a stub page: matchMedia answers the two kinds of query the script
# may ask from the viewport, so the rule itself is exercised, not its text.
_PANELS_HARNESS = r"""
const fs = require('fs');
const [script, casesFile] = process.argv.slice(2);
const code = fs.readFileSync(script, 'utf8');
const out = [];
for (const c of JSON.parse(fs.readFileSync(casesFile, 'utf8'))) {
  let [w, h] = c.viewport;
  const store = Object.assign({}, c.stored || {});
  const classes = new Set(), listeners = [], buttons = {}, ready = [];
  const fits = q => q.split(',').some(part => {
    part = part.trim();
    if (part === '(orientation: portrait)') return h >= w;
    const m = /^\(max-width: (\d+)px\)$/.exec(part);
    if (m) return w <= +m[1];
    throw new Error('unexpected media query ' + part);
  });
  const button = p => ({attrs: {}, click: null, setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(t, f) { if (t === 'click') this.click = f; }});
  buttons.left = button('left'); buttons.right = button('right');
  const window = {matchMedia: q => ({get matches() { return fits(q); },
    addEventListener: (t, f) => listeners.push(f)})};
  const document = {documentElement: {classList: {
      toggle: (k, on) => on ? classes.add(k) : classes.delete(k), contains: k => classes.has(k)}},
    querySelector: sel => buttons[/data-panel="(\w+)"/.exec(sel)[1]] || null,
    addEventListener: (t, f) => ready.push(f)};
  const localStorage = {getItem: k => k in store ? store[k] : null, setItem: (k, v) => { store[k] = String(v); }};
  new Function('window', 'document', 'localStorage', code)(window, document, localStorage);
  ready.forEach(f => f());
  const state = () => ({left: !classes.has('pf-left-closed'), right: !classes.has('pf-right-closed'),
    left_button: buttons.left.attrs['aria-expanded']});
  const row = {loaded: state()};
  if (c.click) { buttons.left.click(); row.clicked = state(); }
  if (c.turn) { [w, h] = c.turn; listeners.forEach(f => f()); row.turned = state(); }
  row.stored = store;
  out.push(row);
}
console.log(JSON.stringify(out));
"""


def _run_panels(site: Path, tmp_path: Path, cases: list[dict]) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    harness = tmp_path / "harness.js"
    harness.write_text(_PANELS_HARNESS)
    data = tmp_path / "cases.json"
    data.write_text(json.dumps(cases))
    done = subprocess.run([node, str(harness), str(site / "panels.js"), str(data)],
                          capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def test_contents_fold_by_default_on_a_portrait_or_narrow_screen(run: Path, tmp_path: Path) -> None:
    site = tmp_path / "site"
    build_site(run, site, page_level=3)
    folded = [(390, 844), (768, 1024), (834, 1194), (1024, 1366), (700, 500)]
    unfolded = [(1440, 900), (1024, 768), (1920, 1080), (1280, 800)]
    rows = _run_panels(site, tmp_path, [{"viewport": v} for v in folded + unfolded])
    for viewport, row in zip(folded + unfolded, rows):
        expect_open = viewport in unfolded
        assert row["loaded"] == {"left": expect_open, "right": False,
                                 "left_button": str(expect_open).lower()}, viewport


def test_a_chosen_fold_is_kept_per_screen_shape(run: Path, tmp_path: Path) -> None:
    site = tmp_path / "site"
    build_site(run, site, page_level=3)
    rows = _run_panels(site, tmp_path, [
        # opened on a portrait tablet: kept there, stored under the folded-screen key
        {"viewport": [768, 1024], "click": True},
        {"viewport": [768, 1024], "stored": {"cbe-site-left-narrow": "open"}},
        # closed on the desktop: kept there, and it does not decide the phone or the tablet
        {"viewport": [1440, 900], "click": True},
        {"viewport": [1440, 900], "stored": {"cbe-site-left": "closed"}},
        {"viewport": [390, 844], "stored": {"cbe-site-left": "open"}},
        # turning the tablet re-applies the choice of the new shape
        {"viewport": [1024, 1366], "turn": [1366, 1024]},
        {"viewport": [1366, 1024], "stored": {"cbe-site-left": "closed"}, "turn": [1024, 1366]},
    ])
    assert rows[0]["clicked"]["left"] is True and rows[0]["stored"] == {"cbe-site-left-narrow": "open"}
    assert rows[1]["loaded"]["left"] is True
    assert rows[2]["clicked"]["left"] is False and rows[2]["stored"] == {"cbe-site-left": "closed"}
    assert rows[3]["loaded"]["left"] is False
    assert rows[4]["loaded"]["left"] is False
    assert rows[5]["loaded"]["left"] is False and rows[5]["turned"]["left"] is True
    assert rows[6]["loaded"]["left"] is False and rows[6]["turned"]["left"] is False


def test_the_published_flask_example_from_the_cli(tmp_path: Path, capsys) -> None:
    out = tmp_path / "flask"
    assert main(["site", "--run-dir", str(EXAMPLES / "flask"), "--out", str(out)]) == 0
    summary = json.loads(capsys.readouterr().out)
    read = _read(out)
    assert summary["html_files"] == len(read) and summary["page_level"] == 2
    assert _broken(out, read) == []
    anchors = [i for d in read.values() for i in d.ids if i.startswith("u-")]
    assert len(anchors) == len(set(anchors)) == summary["units"]


def test_no_model_client_is_loaded(run: Path, tmp_path: Path) -> None:
    code = ("import sys; from pathlib import Path; from cbe.site import build_site; "
            f"build_site(Path({str(run)!r}), Path({str(tmp_path / 'site')!r})); "
            "print(sorted(m for m in sys.modules if m.startswith(('cbe.api_completion', 'cbe.generate', "
            "'cbe.host_run', 'openai', 'urllib.request'))))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


def test_markdown_subset() -> None:
    assert inline("a `x<y` and **b** [c](nodes/n.md) \\[d\\]", lambda h: "N.html") == \
        'a <code>x&lt;y</code> and <strong>b</strong> <a href="N.html">c</a> [d]'
    assert inline("<script>alert(1)</script>") == "&lt;script&gt;alert(1)&lt;/script&gt;"
    html = block("# T\n\n- one\n  - two\n- three\n\n```\n<b>\n```\n\n| a | b |\n|---|---|\n| 1 | `2` |\n", shift=1)
    assert html == ("<h2>T</h2>\n<ul>\n<li>one\n<ul>\n<li>two</li>\n</ul></li>\n<li>three</li>\n</ul>\n"
                    "<pre><code>&lt;b&gt;</code></pre>\n"
                    "<table><thead><tr><th>a</th><th>b</th></tr></thead><tbody>"
                    "<tr><td>1</td><td><code>2</code></td></tr></tbody></table>")


def test_test_paths() -> None:
    assert all(map(is_test_path, ("tests/a.py", "test/fixtures/x.js", "src/__tests__/a.ts", "pkg/a.test.ts",
                                  "pkg/a.spec.js", "go/x_test.go", "a/test/b.js")))
    assert not any(map(is_test_path, ("src/latest.py", "src/contest/a.py", "src/attest.js")))


# ---- the panel under each unit and the counts of the rail, from the edges of the catalog
A, B, C = "src/t1s1p1.py::function::f_t1s1p1_0", "src/t2s1p2.py::function::f_t2s1p2_1", "src/t1s1p1.py::function::f_t1s1p1_1"
TESTING = "tests/other.py::function::test_a"


def _with_edges(run: Path, *more: tuple) -> dict:
    catalog = json.loads((run / "catalog.json").read_text())
    rows = [(B, A, "call", [4, 9], "typed"), (B, A, "references", [6], "name"), (B, A, "import", [1], "name"),
            (C, A, "call", [8], "typed"), (A, B, "extends", [3], "typed"), (TESTING, A, "call", [5], "typed"),
            (A, A, "call", [7], "typed"), (B, A, "contains", [2], "name"), *more]
    catalog["edges"] = {f"e{i}": {"id": f"e{i}", "kind": kind, "status": "resolved", "source": s, "target": t, "source_symbol": s,
                                  "target_symbol": t, "path": s.split("::")[0], "line": lines[0], "lines": lines, "verification": state}
                        for i, (s, t, kind, lines, state) in enumerate(rows)}
    catalog["tested_by"] = {A: [{"test": TESTING, "by": "call"}, {"test": "tests/other.py::function::test_b", "by": "name"}]}
    (run / "catalog.json").write_text(json.dumps(catalog))
    return catalog


def _relations(site: Path) -> dict:
    return json.loads((site / "relations-data.js").read_text().removeprefix("window.CBE_SITE_RELATIONS=").rstrip(";\n"))


def test_the_relations_of_a_unit_are_in_a_file_of_their_own(run: Path, tmp_path: Path) -> None:
    _with_edges(run)
    build_site(run, tmp_path / "site", page_level=3)
    data, read = _relations(tmp_path / "site"), _read(tmp_path / "site")
    row = data["units"][docs.anchor(A)]

    def said(rows: list) -> list:
        return [(data["places"][item[0]][0].split("::")[-1], *item[1:]) for item in rows]
    assert said(row["in"]) == [("f_t1s1p1_1", "call", [8], 0), ("f_t2s1p2_1", "call", [4, 9], 0),
                               ("f_t2s1p2_1", "type", [6], 1), ("f_t2s1p2_1", "import", [1], 0)]
    assert said(row["out"]) == [("f_t2s1p2_1", "type", [3], 0)]
    assert said(row["tests"]) == [("test_a", [5], 0), ("test_b", [], 1)]
    for name, path, href in data["places"]:
        page, _, anchor = href.partition("#")
        assert (href == "") == path.startswith("tests/other") and (not href or anchor in read[page].ids), name


def test_two_links_between_the_same_units_are_one_row_and_a_group_has_its_file(run: Path, tmp_path: Path) -> None:
    """A group unit has several members; a caller of two of them is named once, with the lines of both."""
    catalog = _with_edges(run, (B, "src/t1s1p1.py::function::folded", "call", [30], "name"), (A, "grp:pair", "call", [6], "typed"))
    unit = catalog["units"].pop(C)
    catalog["units"]["grp:pair"] = {**unit, "id": "grp:pair", "ranges": [{"path": "src/t1s1p1.py", "lines": [[3, 9]]}]}
    catalog["nodes"]["t1s1p1"]["unit_ids"] = ["grp:pair" if uid == C else uid for uid in catalog["nodes"]["t1s1p1"]["unit_ids"]]
    catalog["symbol_index"]["src/t1s1p1.py::function::folded"] = {"unit": A}
    (run / "catalog.json").write_text(json.dumps(catalog))
    build_site(run, tmp_path / "site", page_level=3)
    data = _relations(tmp_path / "site")
    row = data["units"][docs.anchor(A)]
    assert [item[1:] for item in row["in"] if data["places"][item[0]][0].endswith("f_t2s1p2_1") and item[1] == "call"] == [["call", [4, 9, 30], 1]]
    assert [data["places"][item[0]][1] for item in row["out"] if item[1] == "call"] == ["src/t1s1p1.py"]


def test_a_new_caller_changes_the_data_and_no_page_but_the_rails(run: Path, tmp_path: Path) -> None:
    _with_edges(run)
    pages = {path.name: path.read_bytes() for path in (run / "docs").rglob("*.md")}
    build_site(run, tmp_path / "one", page_level=3)
    _with_edges(run, (C, "src/t1s1p1.py::function::f_t1s1p1_0", "references", [12], "typed"))  # from the same page
    build_site(run, tmp_path / "two", page_level=3)
    changed = [path.relative_to(tmp_path / "one").as_posix() for path in sorted((tmp_path / "one").rglob("*"))
               if path.is_file() and path.read_bytes() != (tmp_path / "two" / path.relative_to(tmp_path / "one")).read_bytes()]
    assert changed == ["relations-data.js"]
    assert {path.name: path.read_bytes() for path in (run / "docs").rglob("*.md")} == pages


def test_the_rail_counts_calls_type_uses_and_imports_apart(run: Path, tmp_path: Path) -> None:
    _with_edges(run)
    build_site(run, tmp_path / "site", page_level=3)
    rail = (tmp_path / "site" / "pages" / "t1s1p1.html").read_text().split('id="pf-right">', 1)[1]
    uses, used_by = rail.split("Used by</h2>")
    assert '3.2 T2S1P2</a> <span class="pf-num">1 type use</span>' in uses
    assert '3.2 T2S1P2</a> <span class="pf-num">1 call, 1 type use, 1 import</span>' in used_by


def test_the_rail_leaves_out_links_of_a_kind_it_has_no_word_for(run: Path, tmp_path: Path) -> None:
    catalog = json.loads((run / "catalog.json").read_text())
    catalog["node_dependencies"] = [{"from": "t1s1p1x", "to": "t2s1p2x", "kind": "dataflow", "count": 3},
                                    {"from": "t1s1p1x", "to": "t1s2p1", "kinds": {"cfg": 1, "implements": 2, "extends": 1}}]
    (run / "catalog.json").write_text(json.dumps(catalog))
    build_site(run, tmp_path / "site", page_level=3)
    rail = (tmp_path / "site" / "pages" / "t1s1p1.html").read_text().split('id="pf-right">', 1)[1]
    assert rail.count('class="pf-num"') == 1 and '<span class="pf-num">3 type uses</span>' in rail


_PANEL_HARNESS = r"""
const fs = require('fs');
const [site, anchor] = process.argv.slice(2);
function Node(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.on = {}; }
Node.prototype = {
  appendChild(n) { this.children.push(n); if (n.tag === 'script') { loads++; eval(fs.readFileSync(site + '/' + n.src.replace('../', ''), 'utf8')); n.onload(); } },
  addEventListener(t, f) { this.on[t] = f; }, getAttribute(k) { return this.attrs[k] || null; }, setAttribute(k, v) { this.attrs[k] = v; }, remove() { this.gone = true; },
  text() { return this.gone ? '' : (this.href ? '[' + this.href + ']' : '') + (this.textContent || '') + this.children.map(c => c.text()).join(this.tag === 'ul' || this.tag === 'div' ? '\n' : ''); }};
let loads = 0;
const window = {}, panels = [0, 1].map(() => { const d = new Node('details'); d.attrs['data-unit'] = anchor; return d; });
const document = {body: new Node('body'), createElement: t => new Node(t), querySelectorAll: () => panels};
document.body.attrs['data-root'] = '../';
new Function('window', 'document', fs.readFileSync(site + '/relations.js', 'utf8'))(window, document);
const before = loads;
for (const d of panels) { d.open = true; d.on.toggle(); d.on.toggle(); }
const first = panels[0].text();
const walk = n => [n, ...n.children.flatMap(walk)];
walk(panels[1]).filter(n => n.tag === 'button').forEach(b => b.on.click());
console.log(JSON.stringify({before, loads, first, all: panels[1].text()}));
"""


def test_a_panel_reads_the_file_once_when_it_is_opened(run: Path, tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    _with_edges(run, *((f"src/x.py::function::g{i}", A, "call", [i], "typed") for i in range(100, 140)))
    build_site(run, tmp_path / "site", page_level=3)
    (tmp_path / "panel.js").write_text(_PANEL_HARNESS)
    done = subprocess.run([node, str(tmp_path / "panel.js"), str(tmp_path / "site"), docs.anchor(A)], capture_output=True, text=True, check=True)
    said = json.loads(done.stdout)
    assert (said["before"], said["loads"]) == (0, 1)
    assert "Called from (42)" in said["first"] and "Show 12 more" in said["first"] and "g139" not in said["first"]
    assert "g139 src/x.py L139" in said["all"] and "more" not in said["all"]
    href = "../pages/t2s1p2.html#" + docs.anchor(B)
    assert f"[{href}]function::f_t2s1p2_1 src/t2s1p2.py L4, L9\n" in said["first"] and "L6 \u00b7 by name" in said["first"]
    assert "src/t2s1p2.py \u00b7 used on L3\n" in said["first"]  # a line of this unit, not of the file it names
    assert "Tests (2)" in said["first"] and "test_a tests/other.py L5" in said["first"]
