"""The HTML of each kind of site page, from a ``SitePlan`` and the run's own text.

Every page carries the same sidebar (search, the overview link, every section and page, test
sections folded), a Where line back up the tree, and its body. Text is the run's: node titles,
capabilities and summaries, unit explanations in the pages' own wording (``docs``), and the
cited overviews of a ``--groups files`` run. No text is written here.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from cbe import docs
from cbe.site.markdown import block, inline
from cbe.records import edge_use
from cbe.site.plan import SitePlan, unit_path

RAIL_ROWS = 4
FILES_SHOWN = 6
#: What the rail calls each use of another page's code; the page with most calls comes first.
LINK_WORDS = {"call": "call", "type": "type use", "import": "import"}


@dataclass
class SiteText:
    project: str
    overview: str            # Markdown, from INDEX.md
    build: str               # BUILD.md, or ""
    skipped: str             # SKIPPED_TESTS.md, or ""
    short_names: dict[str, str]
    dependencies: list[dict]  # rows of from, to (tree nodes) and count, with their kind or kinds
    symbols: dict             # catalog symbol_index: symbol id -> {node, unit, ...}


class Pages:
    def __init__(self, plan: SitePlan, text: SiteText):
        self.plan, self.text = plan, text
        self.owner = {uid: nid for nid, node in plan.nodes.items() for uid in node.get("unit_ids") or []}

    # ---- shared pieces ----
    def name_of(self, uid: str) -> str:
        return self.text.short_names.get(uid) or docs.short_name(uid)

    def link(self, nid: str, from_root: bool, label: str | None = None, current: str | None = None) -> str:
        cur = ' aria-current="page"' if current is not None and current == nid else ""
        return (f'<a href="{self.plan.href(nid, from_root)}"{cur}>'
                f'{html.escape(label if label is not None else self.plan.label(nid))}</a>')

    def md_href(self, from_root: bool):
        """Map the run's own Markdown links (``nodes/<id>.md``, ``BUILD.md``) to site pages."""
        def href(target: str) -> str:
            match = re.match(r"^(?:\.\./|nodes/)*([\w.\-]+)\.md(#.*)?$", target)
            if match and match.group(1) in self.plan.nodes:
                return self.plan.href(match.group(1), from_root)
            if match and match.group(1) in ("BUILD", "INDEX", "SKIPPED_TESTS"):
                name = "index" if match.group(1) == "INDEX" else match.group(1)
                return ("" if from_root else "../") + f"{name}.html"
            return target
        return href

    def shell(self, title: str, main: str, from_root: bool, current: str | None, right: str = "") -> str:
        up = "" if from_root else "../"
        aside = f'<aside class="pf-right" id="pf-right">{right}</aside>' if right else ""
        layout = "three" if right else "two"
        return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
                f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
                f'<title>{html.escape(title)} · {html.escape(self.text.project)}</title>\n'
                f'<link rel="stylesheet" href="{up}site.css"><script src="{up}panels.js"></script></head>\n'
                f'<body class="pf-body pf-{layout}" data-root="{up}">\n'
                f'<div class="pf-band"><span class="pf-band-tag">{html.escape(self.text.project)}: code map</span>'
                f'<span class="pf-band-tools">{self.toggles(bool(right))}'
                f'<span class="pf-band-links">Made by Codebase Explorer from this run\'s catalog</span></span></div>\n'
                f'<div class="pf-grid">\n<nav class="pf-left" id="pf-left" aria-label="Site">{self.sidebar(current, from_root)}</nav>\n'
                f'<main class="pf-main">{main}</main>\n{aside}\n</div>\n'
                f'<script src="{up}search-index.js"></script><script src="{up}search.js"></script>'
                f'<script src="{up}relations.js"></script>\n'
                f'</body></html>\n')

    @staticmethod
    def toggles(rail: bool) -> str:
        """The band's buttons that fold the contents and, on pages that have it, the calls rail."""
        out = '<button type="button" class="pf-toggle" data-panel="left" aria-controls="pf-left">Contents</button>'
        if rail:
            out += ('<button type="button" class="pf-toggle" data-panel="right" aria-controls="pf-right">'
                    'Uses and used by</button>')
        return out

    def sidebar(self, current: str | None, from_root: bool) -> str:
        plan = self.plan
        out = ['<div class="pf-search"><label for="q">Find a unit, file or page by name</label>'
               '<input id="q" type="search" placeholder="a function, class or file name" autocomplete="off">'
               '<ol id="hits" class="pf-hits"></ol></div>',
               f'<p class="pf-nav-home">{self.link(plan.root, from_root, "Overview", current)}</p>']
        if plan.kind[plan.root] == "root":
            out.append(self._nav_children(plan.root, current, from_root))
        return "".join(out)

    def _nav_children(self, nid: str, current: str | None, from_root: bool) -> str:
        plan = self.plan
        kids = plan.children(nid)
        plain = [k for k in kids if k not in plan.tests]
        tests = [k for k in kids if k in plan.tests]
        out = [self._nav_item(k, current, from_root) for k in plain]
        if tests:
            pages = sum(max(1, len(plan.children(k))) if plan.kind[k] == "section" else 1 for k in tests)
            opened = " open" if current and any(t == current or t in plan.ancestors(current) for t in tests) else ""
            out.append(f'<details class="pf-nav-tests"{opened}><summary>Tests and fixtures: '
                       f'{len(tests)} sections, {pages} pages</summary>'
                       + "".join(self._nav_item(k, current, from_root) for k in tests) + "</details>")
        return "".join(out)

    def _nav_item(self, nid: str, current: str | None, from_root: bool) -> str:
        plan = self.plan
        kind = plan.kind[nid]
        if kind == "heading":
            return (f'<div class="pf-nav-l1"><p class="pf-nav-l1-title">{self.link(nid, from_root, plan.title(nid))}</p>'
                    + self._nav_children(nid, current, from_root) + "</div>")
        row = f'<p class="pf-nav-l2">{self.link(nid, from_root, current=current)}</p>'
        if kind == "section":
            row += ('<ul class="pf-nav-l3">' + "".join(
                f"<li>{self.link(k, from_root, current=current)}</li>" for k in plan.children(nid)) + "</ul>")
        return row

    def where(self, nid: str) -> str:
        plan = self.plan
        steps = []
        for anc in plan.ancestors(nid):
            label = self.text.project if anc == plan.root else plan.label(anc)
            steps.append(self.link(anc, False, label))
        return '<p class="pf-where">Where: ' + " › ".join(steps) + "</p>"

    def files_line(self, uids: list[str]) -> str:
        counts = docs.member_files(uids, {u: {"file": unit_path(u, self.plan.units[u])} for u in uids})
        return f"<p>{inline(docs.files_line(counts, shown=FILES_SHOWN))}</p>" if counts else ""

    def cited(self, sentence: dict, from_root: bool) -> str:
        """A ``--groups files`` overview sentence, its cited units linked to their place on the site."""
        refs = []
        for cite in sentence.get("cite") or []:
            target = cite.get("node") or self.owner.get(cite.get("unit") or "")
            if target not in self.plan.nodes:
                continue
            if cite.get("unit"):
                page = self.plan.page_of(target)
                href = (("pages/" if from_root else "") + f"{page}.html" if page else
                        ("" if from_root else "../") + "index.html") + f"#{docs.anchor(cite['unit'])}"
                label = f"<code>{html.escape(self.name_of(cite['unit']))}</code>"
                lines = f" L{cite['lines'][0]}–{cite['lines'][1]}" if cite.get("lines") else ""
                ref = f'<a href="{href}">{label}</a>{lines}'
            else:
                ref = self.link(target, from_root, self.plan.title(target))
            if ref not in refs:
                refs.append(ref)
        refs.sort(key=lambda ref: "</a> L" not in ref)
        more = f"; +{len(refs) - 3} more" if len(refs) > 3 else ""
        return inline(docs.literal_links(sentence["s"])) + (f" ({'; '.join(refs[:3])}{more})" if refs else "")

    def files_prose(self, nid: str, from_root: bool, heading: int | None) -> str:
        """What a ``--groups files`` node prints: its cited capability or file role, its overview
        (two sentences a paragraph), and why it is one page or section."""
        node, out, kind = self.plan.nodes[nid], [], self.plan.kind.get(nid)
        if (node.get("capability") or "").strip():
            out.append(f"<p>{self.cited({'s': node['capability'], 'cite': node.get('capability_cite') or []}, from_root)}</p>")
        if node.get("role"):
            out.append(f'<p class="pf-role">{self.cited(node["role"], from_root)}</p>')
        rows = [self.cited(row, from_root) for row in node.get("overview") or []]
        if rows:
            out.append((f"<h{heading}>Overview</h{heading}>" if heading else "")
                       + "".join(f"<p>{' '.join(rows[i:i + 2])}</p>" for i in range(0, len(rows), 2)))
        if (node.get("why") or "").strip() and kind in ("page", "section"):
            out.append(f'<p class="pf-num pf-why"><strong>Why this is one {kind}.</strong> '
                       f'{inline(docs.literal_links(node["why"].strip()))}</p>')
        return "".join(out)

    def prose(self, nid: str, from_root: bool, heading: int | None) -> str:
        node, out = self.plan.nodes[nid], []
        if node.get("fg"):
            return self.files_prose(nid, from_root, heading)
        for key in ("capability", "summary"):
            if (node.get(key) or "").strip():
                out.append(f"<p>{inline(docs.literal_links(node[key].strip()), self.md_href(from_root))}</p>")
        return "".join(out)

    def unit(self, uid: str, level: int) -> str:
        md = docs._build_unit_block(uid, self.plan.units, self.name_of)
        body = md.split("\n", 1)[1] if md.startswith("### ") else md
        unit = self.plan.units[uid]
        where = unit.get("primary_range") or (unit.get("ranges") or [{}])[0]
        lines = where.get("lines") or []
        place = unit_path(uid, unit) + (f":{lines[0][0]}–{lines[-1][-1]}" if lines else "")
        h = min(6, level)
        return (f'<section class="pf-unit"><h{h} id="{docs.anchor(uid)}"><code>{html.escape(self.name_of(uid))}</code></h{h}>'
                f'<p class="pf-num">{html.escape(place)}</p>{block(body)}'
                f'<details class="pf-rel" data-unit="{docs.anchor(uid)}"><summary>Used by, uses and tests</summary></details>'
                f'</section>')

    # ---- the pages ----
    def entry(self) -> str:
        plan, href = self.plan, self.md_href(True)
        out = [f"<h1>{html.escape(self.text.project)}: code map</h1>", block(self.text.overview, href)]
        out.append('<h2>Map</h2><p>Every page below is one click from here and from the sidebar. '
                   'Numbers stay the same between renders of the same tree.</p>')
        if plan.kind[plan.root] == "root":
            out.append(self._map(plan.root, 3))
        else:
            out.append(self.prose(plan.root, True, 2))
        out += [self.unit(u, 3) for u in plan.own_units(plan.root)]
        if self.text.build:
            out.append('<p>How to install, build, package and integrate: <a href="BUILD.html">BUILD</a></p>')
        return self.shell("Code map", "".join(out), True, plan.root)

    def _map(self, nid: str, level: int) -> str:
        plan, out, items = self.plan, [], []
        for kid in plan.children(nid):
            if plan.kind[kid] == "heading":
                if items:
                    out.append("<ul>" + "".join(items) + "</ul>")
                    items = []
                h = min(6, level)
                out.append(f'<h{h} id="{kid}">{html.escape(plan.title(kid))}</h{h}>' + self.prose(kid, True, None)
                           + "".join(self.unit(u, h + 1) for u in plan.own_units(kid)) + self._map(kid, level + 1))
                continue
            row = f"<li><strong>{self.link(kid, True)}</strong>{self._cap(kid)}"
            if plan.kind[kid] == "section":
                row += "<ul>" + "".join(f"<li>{self.link(k, True)}{self._cap(k)}</li>" for k in plan.children(kid)) + "</ul>"
            items.append(row + "</li>")
        if items:
            out.append("<ul>" + "".join(items) + "</ul>")
        return "".join(out)

    def _cap(self, nid: str) -> str:
        cap = (self.plan.nodes[nid].get("capability") or "").strip()
        return f" — {inline(docs.literal_links(cap))}" if cap else ""

    def section(self, nid: str) -> str:
        plan = self.plan
        main = [f"<h1>{html.escape(plan.label(nid))}</h1>", self.where(nid), self.files_line(plan.units_of(nid)),
                "<h2>Overview</h2>", self.prose(nid, False, None), "<h2>Pages in this section</h2><ul>"]
        main += [f"<li>{self.link(k, False)}{self._cap(k)}</li>" for k in plan.children(nid)]
        main.append("</ul>")
        own = plan.own_units(nid)
        if own:
            main += ["<h2>Units of this section</h2>"] + [self.unit(u, 3) for u in own]
        rail = ('<h2 class="pf-rail-title">In this section</h2><ul class="pf-rail">'
                + "".join(f"<li>{self.link(k, False)}</li>" for k in plan.children(nid)) + "</ul>")
        return self.shell(plan.title(nid), "".join(main), False, nid, rail)

    def page(self, nid: str) -> str:
        plan = self.plan
        kids = plan.children(nid)
        main = [f"<h1>{html.escape(plan.label(nid))}</h1>", self.where(nid), self.files_line(plan.units_of(nid)),
                self.prose(nid, False, 2)]
        if kids:
            main.append("<p><strong>On this page.</strong> " + " · ".join(
                f'<a href="#{k}">{html.escape(plan.title(k))}</a>' for k in kids) + "</p>")
        main += [self.unit(u, 3) for u in plan.own_units(nid)]
        main += [self._part(k, 2) for k in kids]
        return self.shell(plan.title(nid), "".join(main), False, nid, self.related(nid))

    def _part(self, nid: str, level: int) -> str:
        plan, h = self.plan, min(6, level)
        out = [f'<h{h} id="{nid}">{html.escape(plan.title(nid))}</h{h}>', self.prose(nid, False, None)]
        out += [self.unit(u, max(3, level + 1)) for u in plan.own_units(nid)]
        out += [self._part(k, level + 1) for k in plan.children(nid)]
        return "".join(out)

    def related(self, nid: str) -> str:
        """The pages this one uses and those that use it, with the links of the catalog counted by kind: calls,
        uses as a type, base or value, and imports."""
        plan = self.plan
        inside = set(plan.subtree(nid))
        into: dict[str, dict[str, int]] = {}
        came: dict[str, dict[str, int]] = {}
        for row in self.text.dependencies:
            src, dst = row.get("from"), row.get("to")
            if row.get("containment") or src not in plan.nodes or dst not in plan.nodes:
                continue
            kinds = row.get("kinds") or {row.get("kind") or "call": int(row.get("count") or 1)}
            uses = [(use, count) for kind, count in kinds.items() if (use := edge_use({"kind": kind})) in LINK_WORDS]
            for a, b, bucket in ((src, dst, into), (dst, src, came)):
                if uses and a in inside and b not in inside:
                    other = plan.page_of(b)
                    if other and plan.kind[other] == "page":
                        counts = bucket.setdefault(other, dict.fromkeys(LINK_WORDS, 0))
                        for use, count in uses:
                            counts[use] += count

        def said(counts: dict[str, int]) -> str:
            return ", ".join(f"{n} {word}{'' if n == 1 else 's'}" for use, word in LINK_WORDS.items() if (n := counts[use]))

        def rows(pages: dict[str, dict[str, int]]) -> str:
            top = sorted(pages.items(), key=lambda kv: (*(-kv[1][use] for use in LINK_WORDS), plan.label(kv[0])))
            more = f'<li class="pf-num">{len(top) - RAIL_ROWS} more pages</li>' if len(top) > RAIL_ROWS else ""
            return "".join(f'<li>{self.link(p, False)} <span class="pf-num">{said(c)}</span></li>'
                           for p, c in top[:RAIL_ROWS]) + more or "<li>none found in the code graph</li>"

        return (f'<h2 class="pf-rail-title">Uses</h2><ul class="pf-rail">{rows(into)}</ul>'
                f'<h2 class="pf-rail-title">Used by</h2><ul class="pf-rail">{rows(came)}</ul>')

    def document(self, text: str) -> str:
        """One of the run's own documents (BUILD.md, SKIPPED_TESTS.md) as a page."""
        first = text.split("\n", 1)[0].lstrip("# ").strip() or "Build facts"
        return self.shell(first, block(text, self.md_href(True)), True, None)

    def placed(self) -> dict[str, str]:
        """Where each unit is printed: its address from the site root."""
        return {uid: (f"pages/{page}.html" if (page := self.plan.page_of(nid)) else "index.html") + f"#{docs.anchor(uid)}"
                for nid in self.plan.subtree(self.plan.root) for uid in self.plan.own_units(nid)}

    def search_index(self) -> list[list[str]]:
        """``[name, what (file path, "page" or "section"), href from the site root]`` rows:
        pages and sections, then every unit, then catalog symbols not yet listed by name
        (members folded into a unit), pointing at that unit."""
        plan, rows = self.plan, []
        for nid in plan.pages():
            rows.append([plan.label(nid), "section" if plan.kind[nid] == "section" else "page",
                         plan.href(nid, True)])
        placed = self.placed()
        rows += [[self.name_of(uid), unit_path(uid, plan.units[uid]), href] for uid, href in placed.items()]
        seen = {(row[0], row[1]) for row in rows}
        for sid, row in self.text.symbols.items():
            name, path = sid.rsplit("::", 1)[-1], sid.split("::", 1)[0]
            target = placed.get((row or {}).get("unit") or "")
            if target and (name, path) not in seen:
                seen.add((name, path))
                rows.append([name, path, target])
        return rows
