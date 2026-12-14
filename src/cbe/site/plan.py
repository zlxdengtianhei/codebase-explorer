"""Where every tree node goes in the reading site: the one decision this package makes.

The site is two levels of pages under the top groups: a *section* page per group one level
above the page level, a *page* per group at the page level, and every group below that printed
as a section inside its page. The top groups above the sections are headings on the entry page
and in the sidebar, not pages of their own.

The page level is the shallowest level (from 2 down) whose groups, at the median, fit the page
budget: wider and shallower when groups are small, one level deeper when they are not. A leaf
above the page level is a page itself. A ``--groups files`` tree says which node is a section,
a page or a heading itself, so the budget does not move it. Nothing here reads or writes files.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from cbe.batching import is_test_path
from cbe.page_budget import DEFAULT_PAGE_BUDGET

# A path reads as test code under batching's rule or one of the forms it does not cover
# (fixture folders, `*.test.*` and `*.spec.*` files, `__tests__`). This only decides which
# sections the sidebar folds; batching keeps its own narrower rule for what it reads.
_TEST_PARTS = ("/test/", "/tests/", "/__tests__/", "/fixtures/", "/testdata/")
_TEST_NAMES = (".test.", ".spec.", "_test.")
TEST_SHARE = 0.5


def is_test_file(path: str) -> bool:
    wrapped = "/" + path
    return (is_test_path(path) or any(part in wrapped for part in _TEST_PARTS)
            or any(name in path.rsplit("/", 1)[-1] for name in _TEST_NAMES))


def unit_path(uid: str, unit: dict) -> str:
    primary = unit.get("primary_range") or {}
    ranges = unit.get("ranges") or [{}]
    return primary.get("path") or ranges[0].get("path") or uid.split("::", 1)[0]


@dataclass
class SitePlan:
    nodes: dict
    units: dict
    root: str
    page_level: int
    depth: dict[str, int] = field(default_factory=dict)
    kind: dict[str, str] = field(default_factory=dict)        # root, heading, section, page, part
    number: dict[str, str] = field(default_factory=dict)      # "3" for a section, "3.2" for a page
    tests: set[str] = field(default_factory=set)              # sections or pages folded as tests

    # ---- reading the tree ----
    def children(self, nid: str) -> list[str]:
        return [kid for kid in self.nodes[nid].get("children") or [] if kid in self.nodes]

    def subtree(self, nid: str) -> list[str]:
        out = [nid]
        for kid in self.children(nid):
            out += self.subtree(kid)
        return out

    def units_of(self, nid: str) -> list[str]:
        return [uid for n in self.subtree(nid) for uid in self.own_units(n)]

    def own_units(self, nid: str) -> list[str]:
        return [uid for uid in self.nodes[nid].get("unit_ids") or [] if uid in self.units]

    def ancestors(self, nid: str) -> list[str]:
        """Root first, ``nid`` itself not included."""
        out = []
        while self.nodes[nid].get("parent") in self.nodes:
            nid = self.nodes[nid]["parent"]
            out.append(nid)
        return out[::-1]

    def title(self, nid: str) -> str:
        return str(self.nodes[nid].get("title") or nid)

    def label(self, nid: str) -> str:
        """The title with its number, as the sidebar, the map and page headings print it."""
        num = self.number.get(nid)
        return f"{num} {self.title(nid)}" if num else self.title(nid)

    # ---- where things are printed ----
    def page_of(self, nid: str) -> str | None:
        """The section or page that prints ``nid``; ``None`` for the root and the headings
        (they live on the entry page)."""
        while self.kind[nid] == "part":
            nid = self.nodes[nid]["parent"]
        return nid if self.kind[nid] in ("section", "page") else None

    def pages(self) -> list[str]:
        """Every section and page, in tree order."""
        return [nid for nid in self.subtree(self.root) if self.kind[nid] in ("section", "page")]

    def href(self, nid: str, from_root: bool) -> str:
        """Link to where ``nid`` is printed, from the entry page (``from_root``) or a page in pages/."""
        up = "" if from_root else "../"
        here = "pages/" if from_root else ""
        page = self.page_of(nid)
        if page is None:
            return f"{up}index.html" + ("" if nid == self.root else f"#{nid}")
        return f"{here}{page}.html" + ("" if page == nid else f"#{nid}")

    def test_share(self, nid: str) -> float:
        uids = self.units_of(nid)
        return sum(is_test_file(unit_path(u, self.units[u])) for u in uids) / max(1, len(uids))


def choose_page_level(nodes: dict, depth: dict[str, int], size: dict[str, int], budget: int) -> int:
    deepest = max(depth.values())
    for level in range(min(2, deepest), deepest + 1):
        sizes = [size[n] for n in nodes if depth[n] == level]
        if sizes and statistics.median(sizes) <= budget:
            return level
    return deepest


def build_plan(catalog: dict, size_of, budget: int = DEFAULT_PAGE_BUDGET,
               page_level: int | None = None) -> SitePlan:
    """``size_of(node, own_unit_ids)`` gives the tokens a node prints by itself; a group's size is
    its whole subtree's. ``page_level`` overrides the budget rule (tests, shallow fixtures)."""
    nodes = {nid: row for nid, row in (catalog.get("nodes") or {}).items() if isinstance(row, dict)}
    roots = [nid for nid, row in nodes.items() if row.get("parent") not in nodes]
    if len(roots) != 1:
        raise ValueError(f"the site needs one tree root in catalog.json; found {len(roots)}")
    plan = SitePlan(nodes=nodes, units=catalog.get("units") or {}, root=roots[0], page_level=0)
    order = plan.subtree(plan.root)
    for nid in order:
        plan.depth[nid] = len(plan.ancestors(nid))
    size: dict[str, int] = {}
    for nid in reversed(order):
        size[nid] = size_of(nid, plan.own_units(nid)) + sum(size[k] for k in plan.children(nid))
    if any(nodes[nid].get("fg") for nid in order):
        return _files_plan(plan, order)
    level = page_level if page_level is not None else choose_page_level(order, plan.depth, size, budget)
    plan.page_level = level = max(0, min(level, max(plan.depth.values())))
    for nid in order:
        d, kids = plan.depth[nid], plan.children(nid)
        if d == 0:
            plan.kind[nid] = "root" if level else "page"
        elif d > level:
            plan.kind[nid] = "part"
        elif d == level or not kids:
            plan.kind[nid] = "page"
        elif d == level - 1:
            plan.kind[nid] = "section"
        else:
            plan.kind[nid] = "heading"
    if plan.kind[plan.root] == "page":  # a one-node tree: the entry page prints it
        plan.kind[plan.root] = "root"
    _number(plan)
    for nid in order:
        parent = nodes[nid].get("parent")
        if plan.kind[nid] in ("section", "page") and plan.kind.get(parent) in ("root", "heading") \
                and plan.test_share(nid) > TEST_SHARE:
            plan.tests.add(nid)
    return plan


#: A ``--groups files`` tree names its own kinds (``cbe.file_groups``): its folders and files decide
#: the pages, not the budget; a heading of a page (file, subfolder, class) is printed inside it.
FILES_KINDS = {"root": "root", "section": "section", "page": "page", "heading": "part"}


def _files_plan(plan: SitePlan, order: list[str]) -> SitePlan:
    plan.page_level = 2
    for nid in order:
        plan.kind[nid] = FILES_KINDS.get(str(plan.nodes[nid].get("fg")), "part")
    _number(plan)
    for nid in order:
        if plan.kind[nid] in ("section", "page") and plan.kind.get(plan.nodes[nid].get("parent")) == "root" \
                and plan.test_share(nid) > TEST_SHARE:
            plan.tests.add(nid)
    return plan


def _number(plan: SitePlan) -> None:
    """Sections (and pages that hang straight under a heading) count 1, 2, 3 in tree order;
    a page in a section is <section>.<n>. The same tree gets the same numbers on every run."""
    top = 0
    for nid in plan.subtree(plan.root):
        kind, parent = plan.kind[nid], plan.nodes[nid].get("parent")
        if kind == "section" or (kind == "page" and plan.kind.get(parent) in ("root", "heading")):
            top += 1
            plan.number[nid] = str(top)
        elif kind == "page" and plan.kind.get(parent) == "section":
            plan.number[nid] = f"{plan.number[parent]}.{plan.children(parent).index(nid) + 1}"
