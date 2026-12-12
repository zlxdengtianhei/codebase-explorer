"""The ``wide`` page layout: fewer navigation levels, and every page readable as an entry page.

The tree, its titles and its unit explanations stay as generated; only the presentation
changes, so a run re-renders in this layout without a model call (``--pages wide``).

- The entry page lists the top-level groups as in-page sections and, under each of their
  children, every page that prints part of that child: one hop from the entry page to any
  unit's page.
- A group with no units of its own is not a page (``page_budget`` decides which); its name
  and one-line capability open each page below it, in the ``Where:`` line.
- A page opens with where it sits (the group path from the top) and with up to
  ``RELATED_LIMIT`` units on other pages that its own units call or are called by, ranked by
  resolved call edges. The program computes these; no model writes them.
- Unit blocks are the same blocks the other layouts print; nothing is split or repeated.

Link targets on a page depend on the final plan; the planner measures pages before the plan
is final with a stand-in target, and ``PagePlan.remeasured`` counts them again afterwards.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Callable

from cbe import aggregation, treename
from cbe.docs import (_node_prose, _unit_lines, files_line, link_text, literal_links,
                      member_files)
from cbe.token_budget import count_text_tokens

RELATED_LIMIT = 3
PageOf = Callable[[str], str]


def _same(nid: str) -> str:
    return nid


class Layout:
    """What the ``wide`` writers share for one render: ancestors and call neighbours."""

    def __init__(self, prep) -> None:
        self.prep = prep
        self.roots = [nid for nid, node in prep.nodes.items() if not node.get("parent")]
        neighbours: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
        for edge in aggregation.unit_edges(prep.units, prep.edge_table):
            if edge["kind"] != "call" or edge["from"] not in prep.owner or edge["to"] not in prep.owner:
                continue
            neighbours[edge["from"]][edge["to"]][0] += edge["count"]   # from calls to
            neighbours[edge["to"]][edge["from"]][1] += edge["count"]   # to is called by from
        self.neighbours = neighbours

    # -- shared pieces -------------------------------------------------------------------

    def title(self, nid: str) -> str:
        return str(self.prep.nodes[nid].get("title") or nid)

    def ancestors(self, nid: str) -> list[str]:
        """Groups above ``nid``, top first, without the tree root."""
        path: list[str] = []
        parent = self.prep.nodes[nid].get("parent")
        while parent in self.prep.nodes:
            path.append(parent)
            parent = self.prep.nodes[parent].get("parent")
        return [nid for nid in reversed(path) if nid not in self.roots]

    def tops(self, printed: list[str]) -> list[str]:
        """The printed nodes whose parent is not printed with them: the page's subjects."""
        inside = set(printed)
        return [nid for nid in printed if self.prep.nodes[nid].get("parent") not in inside]

    def headings(self, printed: list[str]) -> dict[str, str]:
        """Section heading of each printed node after the first; one title twice is told
        apart by the parent, as the other layouts do."""
        seen = {self.title(printed[0])}
        found: dict[str, str] = {}
        for nid in printed[1:]:
            heading = self.title(nid)
            if heading in seen:
                parent = self.prep.nodes.get(self.prep.nodes[nid].get("parent") or "") or {}
                heading = f"{heading} ({parent.get('title') or parent.get('id') or 'same level'})"
            seen.add(self.title(nid))
            found[nid] = heading
        return found

    def page_title(self, printed: list[str]) -> str:
        return " · ".join(self.title(nid) for nid in self.tops(printed))

    def unit_anchor(self, uid: str) -> str:
        return treename._heading_anchor(f"`{self.prep.name_of(uid)}`")

    def related(self, unit_ids: list[str]) -> list[tuple[str, int, int]]:
        """Up to ``RELATED_LIMIT`` units off this page joined to its units by resolved calls:
        ``(unit, calls from this page, calls into this page)``, most calls first."""
        here = set(unit_ids)
        totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for uid in unit_ids:
            for other, (out, into) in self.neighbours.get(uid, {}).items():
                if other not in here:
                    totals[other][0] += out
                    totals[other][1] += into
        ranked = sorted(totals.items(), key=lambda row: (-(row[1][0] + row[1][1]), self.prep.name_of(row[0])))
        return [(uid, out, into) for uid, (out, into) in ranked[:RELATED_LIMIT]]

    # -- node pages ----------------------------------------------------------------------

    def page_text(self, root: str, members: tuple[str, ...] = (), page_of: PageOf = _same) -> str:
        """One page: title, where it sits, files, related units elsewhere, then the sections."""
        prep = self.prep
        printed = [root, *members]
        unit_ids = [uid for nid in printed for uid in prep.nodes[nid].get("unit_ids") or []
                    if uid in prep.units]
        tops = self.tops(printed)
        lines = [f"# {self.page_title(printed)}", ""]
        path = self.ancestors(tops[0])
        where = "Where: [Code map](../INDEX.md)" + "".join(f" › {self.title(nid)}" for nid in path)
        parent = prep.nodes[tops[0]].get("parent")
        if path and parent == path[-1]:
            capability = (prep.nodes[parent].get("capability") or "").strip()
            if capability:
                where += f" — {literal_links(capability)}"
        lines += [where, ""]
        counts = member_files(unit_ids, prep.symbol_records)
        if counts:
            lines += [files_line(counts), ""]
        related = self.related(unit_ids)
        if related:
            links = []
            for uid, out, into in related:
                how = ("calls and is called from here" if out and into
                       else "called from here" if out else "calls into this page")
                owner = prep.owner[uid]
                links.append(f"[{link_text(prep.name_of(uid))}]({page_of(owner)}.md#{self.unit_anchor(uid)})"
                             f" ({how})")
            lines += ["Related on other pages, by calls: " + " · ".join(links) + ".", ""]
        headings = self.headings(printed)
        single = len(tops) == 1
        for index, nid in enumerate(printed):
            if index or not single:
                lines += [f"## {headings.get(nid, self.title(nid))}", ""]
            lines += _node_prose(prep, nid)
            left = [kid for kid in prep.children.get(nid) or [] if kid not in printed]
            if left:
                lines += ["**Children.**", ""]
                for kid in left:
                    capability = literal_links((prep.nodes[kid].get("capability") or "").strip())
                    lines.append(f"- [{link_text(self.title(kid))}]({page_of(kid)}.md)"
                                 + (f" — {capability}" if capability else ""))
                lines.append("")
            lines += _unit_lines(prep, nid)
        return "\n".join(lines).strip() + "\n"

    def cost(self, root: str, members: tuple[str, ...]) -> int:
        return count_text_tokens(self.page_text(root, members))

    # -- entry page ----------------------------------------------------------------------

    def entry_tops(self) -> list[str]:
        """Top-level groups as the other entry page picks them (one wrapper level is skipped)."""
        children = self.prep.children
        top = [kid for root in self.roots for kid in (children.get(root) or [])] or self.roots
        if len(top) == 1 and children.get(top[0]):
            kids = children.get(top[0]) or []
            if any(children.get(kid) for kid in kids):
                top = kids
        return top

    def href(self, nid: str, plan) -> str:
        """Entry-page link to the page printing ``nid``, at its section unless it opens the page."""
        root = plan.page_of(nid)
        page = next(page for page in plan.pages if page.root == root)
        if nid == root:
            if len(self.tops(list(page.nodes))) > 1:
                return f"nodes/{root}.md#{treename._heading_anchor(self.title(nid))}"
            return f"nodes/{root}.md"
        heading = self.headings(list(page.nodes)).get(nid, self.title(nid))
        return f"nodes/{root}.md#{treename._heading_anchor(heading)}"

    def entry_page(self, *, repo: str, overview: str | None, plan, budget: int,
                   build: bool = False) -> tuple[str, dict]:
        """INDEX.md. A page is labelled by the groups it prints; when that list takes the entry
        page over ``budget``, each label keeps its first group and the count of the rest."""
        text = self._entry_text(repo=repo, overview=overview, plan=plan, build=build, short=False)
        tokens = count_text_tokens(text)
        mode = "wide"
        if tokens > budget:
            text = self._entry_text(repo=repo, overview=overview, plan=plan, build=build, short=True)
            tokens = count_text_tokens(text)
            mode = "wide_short_labels"
        return text, {"budget": budget, "tokens": tokens, "over_budget": tokens > budget,
                      "levels": 2, "levels_shown": 2, "elastic_mode": mode,
                      "pages_linked": len(plan.pages)}

    def _entry_text(self, *, repo: str, overview: str | None, plan, build: bool, short: bool) -> str:
        prep = self.prep
        below: dict[str, set[str]] = {}

        def subtree(nid: str) -> set[str]:
            if nid not in below:
                below[nid] = {nid}.union(*(subtree(kid) for kid in prep.children.get(nid) or []))
            return below[nid]

        titles = {}
        for page in plan.pages:
            tops = self.tops(list(page.nodes))
            titles[page.root] = (self.title(tops[0]) + f" and {len(tops) - 1} more"
                                 if short and len(tops) > 1 else self.page_title(list(page.nodes)))
        linked: set[str] = set()
        lines = [f"# {repo}: code map", ""]
        if (overview or "").strip():
            lines += [literal_links(overview.strip()), ""]
        lines += ["## Modules", "",
                  f"{len(plan.pages)} pages, cut by a {plan.budget:,}-token budget. Each group below links "
                  "straight to every page that prints it; each page opens with where it sits and with "
                  "related units on other pages.", ""]

        def entry(nid: str) -> list[str]:
            """A child of a top-level group: linked when a page prints it; then every further
            page below it, so each page is one link from here."""
            capability = literal_links((prep.nodes[nid].get("capability") or "").strip())
            name = f"**{link_text(self.title(nid))}**"
            if plan.prints(nid):
                linked.add(plan.page_of(nid))
                name = f"[{name}]({self.href(nid, plan)})"
            rows = [f"- {name}" + (f" — {capability}" if capability else "")]
            inside = subtree(nid)
            more = [page.root for page in plan.pages if page.root in inside and page.root not in linked]
            if more:
                linked.update(more)
                rows.append("  - Pages: " + " · ".join(
                    f"[{link_text(titles[root])}](nodes/{root}.md)" for root in more))
            return rows

        for top in self.entry_tops():
            lines += [f"### {self.title(top)}", ""]
            capability = literal_links((prep.nodes[top].get("capability") or "").strip())
            if capability:
                lines += [capability, ""]
            kids = prep.children.get(top) or []
            for kid in kids or [top]:
                lines += entry(kid)
            lines.append("")
        rest = [page.root for page in plan.pages if page.root not in linked]
        if rest:
            lines += ["Other pages: " + " · ".join(f"[{link_text(titles[root])}](nodes/{root}.md)"
                                                   for root in rest), ""]
        lines += ["## Read further", "",
                  "`RUN` is this run directory; `REPO` is the live workspace checkout. "
                  "Live source slices and call edges are queried on demand:", "",
                  '- `cbe find --run-dir "$RUN" --term "NAME"` — locate a unit, symbol or file by name',
                  '- `cbe query --run-dir "$RUN" --repo "$REPO" --id "ID"` — explanation, live workspace source slice, fact check and 1-hop neighbors',
                  '- `cbe source --run-dir "$RUN" --repo "$REPO" --id "ID" --context 2` — live workspace source slice',
                  *(["", "How to install, build, package, integrate and migrate, from the README, docs and "
                     "build manifests: [BUILD.md](BUILD.md)"] if build else []),
                  "", "More: [DEPENDENCIES.md](DEPENDENCIES.md) · [RUN.md](RUN.md)"]
        return "\n".join(lines) + "\n"
