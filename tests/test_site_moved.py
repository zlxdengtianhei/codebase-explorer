"""The reading site of an updated run takes an old address, page or ``#anchor``, to its new place in one hop."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from cbe import docs
from cbe.site import build_site
from test_old_addresses import _render

# moved.js runs in node with the page's own scripts: the ids are the page's, a jump is recorded, not made.
_HARNESS = r"""
const fs = require('fs'), path = require('path');
const [site, casesFile] = process.argv.slice(2);
const out = [];
for (const [rel, hash] of JSON.parse(fs.readFileSync(casesFile, 'utf8'))) {
  const text = fs.readFileSync(path.join(site, rel), 'utf8');
  const ids = new Set([...text.matchAll(/ id="([^"]+)"/g)].map(m => m[1]));
  const to = /id="pf-moved-to" href="([^"]+)"/.exec(text), jumps = [], said = [];
  const node = () => ({appendChild() {}, set textContent(t) { said.push(t); }});
  const window = {addEventListener: () => {}};
  const location = {hash, replace: h => jumps.push(h)};
  const document = {body: {getAttribute: () => /data-root="([^"]*)"/.exec(text)[1]},
    getElementById: id => !ids.has(id) ? null : id === 'pf-moved-to' ? {getAttribute: () => to[1]} : {},
    createElement: node, querySelector: () => ({insertBefore() {}, firstChild: null})};
  for (const m of text.matchAll(/<script src="([^"]+)"/g)) {
    if (!/moved|search-index/.test(m[1])) continue;
    new Function('window', 'document', 'location', fs.readFileSync(path.join(site, path.dirname(rel), m[1]), 'utf8'))(window, document, location);
  }
  out.push([jumps.map(h => path.posix.normalize(path.posix.join(path.dirname(rel), h))), said.length > 0]);
}
console.log(JSON.stringify(out));
"""


def _open(site: Path, tmp_path: Path, cases: list[tuple[str, str]]) -> list[list]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    (tmp_path / "harness.js").write_text(_HARNESS)
    (tmp_path / "cases.json").write_text(json.dumps(cases))
    return json.loads(subprocess.run([node, str(tmp_path / "harness.js"), str(site), str(tmp_path / "cases.json")],
                                     capture_output=True, text=True, check=True).stdout)


def _anchor(fn: str) -> str:
    return "#" + docs.anchor(f"pkg/a.py::function::{fn}")


def test_every_old_address_is_one_hop_from_its_new_place(tmp_path: Path) -> None:
    steps = [{"a": ["f", "keep"], "b": ["g"], "c": ["h", "k"]},
             {"a": ["keep"], "b": ["g", "f"], "c": ["h", "k"]},
             {"a": ["keep"], "b": ["g", "k"], "d": ["h", "f"]}]
    site, runs, cases = tmp_path / "site", [], []
    for number, groups in enumerate(steps):
        runs.append(_render(tmp_path, f"r{number}", groups, runs[-1] if runs else None))
        build_site(runs[-1], site)
        cases += [(f"pages/{page}.html", _anchor(fn)) for page, fns in groups.items() for fn in fns]
    now = {fn: f"pages/{page}.html{_anchor(fn)}" for page, fns in steps[-1].items() for fn in fns}
    names = {_anchor(fn): fn for fn in now}
    for (rel, hash_), (jumps, said) in zip(cases, _open(site, tmp_path, cases)):
        target = now[names[hash_]]
        assert jumps == ([] if target == rel + hash_ else [target]), (rel, hash_)
        assert said == (bool(jumps) and rel != "pages/c.html")  # c is gone: its page says so itself
    # without JavaScript the old page lists what left it, and a page nothing left has no such list
    page = (site / "pages/a.html").read_text()
    assert page.count("<h2>Moved Symbols</h2>") == 1 and f'<a href="d.html{_anchor("f")}"><code>f</code></a>' in page
    assert "Moved Symbols" not in (site / "pages/d.html").read_text()
    # c without an anchor goes to what holds both halves of it; an unknown anchor and a plain address stay where they are
    plain = _open(site, tmp_path, [("pages/c.html", ""), ("pages/a.html", "#nowhere"), ("pages/a.html", ""), ("index.html", _anchor("f"))])
    assert [jumps for jumps, _ in plain] == [["index.html"], [], [], [now["f"]]]
    assert '<a id="pf-moved-to" href="../index.html">' in (site / "pages/c.html").read_text()


def test_a_regrouped_unit_is_found_by_its_old_anchor(tmp_path: Path) -> None:
    run = _render(tmp_path, "r1", {"a": ["keep"], "b": ["g", "f"]}, _render(tmp_path, "r0", {"a": ["f", "keep"], "b": ["g"]}))
    table = json.loads((run / "docs/symbol_moves.json").read_text())
    table["moves"][0]["old_unit"] = "grp:was-a-group"
    (run / "docs/symbol_moves.json").write_text(json.dumps(table))
    build_site(run, tmp_path / "site")
    old = "#" + docs.anchor("grp:was-a-group")
    assert _open(tmp_path / "site", tmp_path, [("pages/a.html", old)]) == [[[f"pages/b.html{_anchor('f')}"], True]]


def test_a_run_that_updates_nothing_has_the_site_it_had(tmp_path: Path) -> None:
    build_site(_render(tmp_path, "r0", {"a": ["f"], "b": ["g"]}), tmp_path / "site")
    assert not list((tmp_path / "site").glob("moved*"))
    assert not any(re.search("moved", page.read_text()) for page in (tmp_path / "site").rglob("*.html"))
