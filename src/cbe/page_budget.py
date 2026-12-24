"""Page assembly: which tree nodes share one published page, under a token budget.

The page boundary is a publishing decision, not a generation decision. The tree
and its unit explanations stay frozen; this module only decides how many nodes
one page prints, so re-rendering an existing run needs no model call.

Modes:

``group``   one page per tree node (the rule before 3.2)
``budget``  walk the tree from the top: a node whose whole subtree fits the
            budget becomes one page and prints its descendants as sections; when
            it does not fit, its children's pages are packed in tree order as long
            as they still fit together, and the rest stay pages of their own
``wide``    as ``budget``, except that a node with no units of its own whose
            subtree does not fit is not a page: it is named where its pages
            begin, and its children's whole-subtree pages share pages with
            each other instead of with it. Fewer navigation levels; the entry
            page links every page (see ``cbe.wide_pages``)
``sections`` as ``budget``, except that a section group (a node whose children all
            are leaves, at most ``MAX_SECTIONS`` of them) is never split into child
            pages: its page prints every child as a section, in tree order (the order
            the grouping answer gives), even past the budget. Optional, not the default
``sections-checked``
            as ``sections``, except that a section group over the budget may still
            promote a child to a page of its own when that child passed the group-name
            check (``promote``, from ``cbe.group_check``); the others stay sections.
            Promoted children are packed as ``budget`` packs them

A page prints its root and a list of further tree nodes (``members``). A node's
own unit explanations are never split, so the groups stay whole. Every node with
units is printed on exactly one page: the plan raises rather than writing a unit
twice or dropping one. In ``wide`` a node without units may be printed nowhere;
``page_of`` then names the first page of its subtree.

A page that cannot meet the budget is reported with a reason instead of being
silently oversized: either the node has no children to split into, or its own
unit explanations alone are larger than the budget.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import cache, cached_property
from typing import Callable, Collection, Mapping, Sequence

PAGE_MODES = ("group", "budget", "wide", "sections", "sections-checked")
SECTION_MODES = ("sections", "sections-checked")
#: A section group with more children than this is too many headings to scan
#: (about 15 headings a page is where a reader stops scanning); it is split as ``budget`` splits.
MAX_SECTIONS = 15
DEFAULT_PAGE_MODE = "budget"
DEFAULT_PAGE_BUDGET = 2500

Cost = Callable[[str, tuple[str, ...]], int]

UNSPLITTABLE_LEAF = "leaf_over_budget"
OWN_CONTENT_OVER_BUDGET = "own_content_over_budget"
LINKS_OVER_BUDGET = "links_over_budget"
SECTIONED_GROUP = "sectioned_group_kept_whole"
#: A page the explain-depth rewrites (``cbe.deepen``) pushed past the budget it was cut by.
DEEPENED_OVER_BUDGET = "deepened_over_budget"
#: A page an update keeps is cut again only past this many times the budget: a page that grew a little
#: stays whole, so the units on it that did not change keep their address. A new page has no such room.
KEPT_PAGE_BAND = 1.2
GROWN_WITHIN_BAND = "grown_within_band"
#: The list of the symbols that left a page (``cbe.old_addresses``) pushed it past the budget it was cut by.
MOVES_OVER_BUDGET = "moved_symbols_listed"
#: The reasons of a ``--groups files`` page (``cbe.file_groups``).
KEPT_WHOLE, FILE_OVER, TEXT_OVER = "folder_kept_whole_no_clean_cut", "single_file_over_page", "headings_and_overview_over_page"
#: Every reason a page may be over the budget for, and those only the pages of an update can have. Runs made
#: with 4.1 to 4.3 can hold ``briefed_over_budget``, from an option that is gone.
UPDATE_REASONS = frozenset({GROWN_WITHIN_BAND, MOVES_OVER_BUDGET})
REASONS = UPDATE_REASONS | {UNSPLITTABLE_LEAF, OWN_CONTENT_OVER_BUDGET, LINKS_OVER_BUDGET, SECTIONED_GROUP,
                            DEEPENED_OVER_BUDGET, KEPT_WHOLE, FILE_OVER, TEXT_OVER, "briefed_over_budget"}


@dataclass(frozen=True)
class Page:
    """One published page: the node it is rooted at, the nodes it also prints, its size."""

    root: str
    members: tuple[str, ...]
    tokens: int
    over_budget: str | None = None

    @property
    def nodes(self) -> tuple[str, ...]:
        return (self.root,) + self.members


def over_reason(tokens: int, budget: int, reason: str | None, otherwise: str | None = None) -> str | None:
    """Why a page of ``tokens`` may be over the budget: its ``reason``, unless that is the band of a kept
    page and the page is past it; then, or without a reason, ``otherwise``."""
    if reason == GROWN_WITHIN_BAND and tokens > KEPT_PAGE_BAND * budget:
        reason = None
    return reason or (otherwise if tokens > budget else None)


def respects_budget(tokens: int, budget: int, reason: str | None, is_update: bool) -> bool:
    """Whether a published page fits the budget or says why not, with a reason that this program gives and
    that a page of such a run can have."""
    known = REASONS if is_update else REASONS - UPDATE_REASONS
    return tokens <= budget or (isinstance(reason, str) and over_reason(tokens, budget, reason) in known)


@dataclass
class PagePlan:
    mode: str
    budget: int
    pages: list[Page]
    root_of: dict[str, str]

    def page_of(self, nid: str) -> str:
        """The page root that prints this node; an unknown id stands for itself."""
        return self.root_of.get(nid, nid)

    @cached_property
    def printed(self) -> frozenset[str]:
        return frozenset(nid for page in self.pages for nid in page.nodes)

    def prints(self, nid: str) -> bool:
        """Whether some page prints this node (in ``wide`` a node without units may not be)."""
        return nid in self.printed

    def remeasured(self, cost: Cost) -> "PagePlan":
        """The plan with each page's tokens counted again by ``cost``.

        ``wide`` pages link to other pages, and the link targets are known only
        once the plan is final; a page the final links push over the budget is
        flagged rather than silently oversized."""
        pages = []
        for page in self.pages:
            tokens = cost(page.root, page.members)
            reason = page.over_budget or (LINKS_OVER_BUDGET if tokens > self.budget else None)
            pages.append(replace(page, tokens=tokens, over_budget=reason))
        return PagePlan(mode=self.mode, budget=self.budget, pages=pages, root_of=self.root_of)

    @property
    def over_budget(self) -> list[Page]:
        return [page for page in self.pages if page.over_budget]

    def report(self) -> dict:
        """What the catalog and RUN.md record about this plan."""
        return {"mode": self.mode, "budget": self.budget, "page_count": len(self.pages),
                "pages": [{"root": page.root, "members": list(page.members), "tokens": page.tokens,
                           **({"over_budget": page.over_budget} if page.over_budget else {})}
                          for page in self.pages],
                "root_of": dict(sorted(self.root_of.items())),
                **({"not_printed": sorted(set(self.root_of) - self.printed)}
                   if self.mode == "wide" else {})}


def descendants(children: Mapping[str, Sequence[str]], nid: str,
                depth: int | None = None) -> tuple[str, ...]:
    """Every node below ``nid`` in pre-order, at most ``depth`` levels down (all when None)."""
    order: list[str] = []

    def walk(current: str, left: int | None) -> None:
        if left == 0:
            return
        for kid in children.get(current) or []:
            order.append(kid)
            walk(kid, None if left is None else left - 1)

    walk(nid, depth)
    return tuple(order)


def section_group(children: Mapping[str, Sequence[str]], nid: str) -> bool:
    """Whether ``nid`` is a section group: it has children, all of them leaves, and few
    enough of them to print as headings on one page."""
    kids = list(children.get(nid) or [])
    return bool(kids) and len(kids) <= MAX_SECTIONS and not any(children.get(kid) for kid in kids)


def plan_pages(*, nodes: Mapping[str, dict], children: Mapping[str, Sequence[str]],
               roots: Sequence[str], cost: Cost, budget: int = DEFAULT_PAGE_BUDGET,
               mode: str = DEFAULT_PAGE_MODE, promote: Collection[str] = (), keep: Collection[str] = ()) -> PagePlan:
    """Cut the tree into pages. See the module docstring for the modes.

    ``cost(root, members)`` returns the token count of the page that would be
    written for that root and those members; the renderer owns it, so this module
    never guesses what a page will weigh. ``promote`` names the children of section
    groups that may stand as pages of their own (``sections-checked`` only). ``keep`` names the page
    roots of the run an update starts from (``budget`` only): the tree is cut at them first, so each
    part is again one page unless it has grown past ``KEPT_PAGE_BAND`` times the budget, and only then
    is it cut again, by moving the smallest group that is enough to a page of its own.
    """
    if mode not in PAGE_MODES:
        raise ValueError(f"unknown page mode {mode!r}; expected one of {', '.join(PAGE_MODES)}")
    if budget < 1:
        raise ValueError("page budget must be at least 1 token")
    order = [nid for root in roots for nid in (root, *descendants(children, root))]
    if mode == "budget" and keep:
        roots, children = _cut_at(keep, order, roots, children)
    below = {nid: descendants(children, nid) for nid in nodes}
    promote = frozenset(promote) if mode == "sections-checked" else frozenset()
    if mode == "group":
        pages = [Page(root=nid, members=(), tokens=cost(nid, ())) for nid in nodes]
        return PagePlan(mode=mode, budget=budget, pages=pages, root_of={nid: nid for nid in nodes})

    measure = cache(cost)

    def side_by_side(nid: str, kids: list[str]) -> list[Page]:
        """``wide``: the pages of a node that is not a page itself. Children whose whole
        subtree fits one page share pages in tree order while they fit together; a child
        cut into several pages keeps them. The first child of a shared page is its root."""
        out: list[Page] = []
        shared: list[Page] = []

        def close() -> None:
            if len(shared) == 1:
                out.append(shared[0])
            elif shared:
                members = tuple(n for page in shared for n in page.nodes)[1:]
                out.append(Page(root=shared[0].root, members=members,
                                tokens=measure(shared[0].root, members)))
            shared.clear()

        for kid in kids:
            pages = plan_subtree(kid)
            if len(pages) == 1 and pages[0].root == kid and pages[0].members == below[kid] \
                    and not pages[0].over_budget:
                trial = tuple(n for page in shared for n in page.nodes) + pages[0].nodes
                if shared and measure(trial[0], trial[1:]) <= budget:
                    shared.append(pages[0])
                    continue
                close()
                shared.append(pages[0])
                continue
            close()
            out.extend(pages)
        close()
        return out

    def sectioned(nid: str, kids: list[str], whole: int) -> list[Page]:
        """A section group over the budget: every child stays a section of this page
        unless it may be promoted; promoted children are packed in tree order while
        the page still fits, and the rest become pages of their own."""
        members: list[str] = []
        own_pages: list[Page] = []
        for kid in kids:
            if kid in promote:
                trial = tuple(members) + (kid,) + below[kid]
                if measure(nid, trial) <= budget:
                    members = list(trial)
                else:
                    own_pages.extend(plan_subtree(kid))
                continue
            members += [kid, *below[kid]]
        tokens = whole if len(members) == len(below[nid]) else measure(nid, tuple(members))
        first = Page(root=nid, members=tuple(members), tokens=tokens,
                     over_budget=SECTIONED_GROUP if tokens > budget else None)
        return [first] + own_pages

    def plan_subtree(nid: str) -> list[Page]:
        """Pages covering this node's subtree, in tree order. In ``budget`` the first has
        ``nid`` as root; in ``wide`` a node without units may be on none."""
        kids = list(children.get(nid) or [])
        whole = measure(nid, below[nid])
        if whole <= budget:
            return [Page(root=nid, members=below[nid], tokens=whole)]
        if not kids:
            return [Page(root=nid, members=(), tokens=whole, over_budget=UNSPLITTABLE_LEAF)]
        if mode == "wide" and not nodes[nid].get("unit_ids"):
            return side_by_side(nid, kids)
        if mode in SECTION_MODES and section_group(children, nid):
            return sectioned(nid, kids, whole)
        subs = [page for kid in kids for page in plan_subtree(kid)]
        packs: list[list[Page]] = [[]]
        for candidate in subs:
            trial = [nid for page in packs[-1] for nid in page.nodes] + list(candidate.nodes)
            if measure(nid, tuple(trial)) <= budget:
                packs[-1].append(candidate)
            else:
                packs.append([candidate])
        if not packs[0]:
            # The node's own content plus any child page is over the budget: its
            # own units, with links to the child pages, stand alone.
            own = measure(nid, ())
            first = Page(root=nid, members=(), tokens=own,
                         over_budget=OWN_CONTENT_OVER_BUDGET if own > budget else None)
            return [first] + [page for pack in packs[1:] for page in pack]
        members = tuple(nid for page in packs[0] for nid in page.nodes)
        first = Page(root=nid, members=members, tokens=measure(nid, members))
        return [first] + [page for pack in packs[1:] for page in pack]

    pages: list[Page] = []
    for root in roots:
        if root in nodes:
            trimmed = _give_up_one(root, below, measure, budget, root in keep) if keep and mode == "budget" else []
            pages.extend(trimmed or plan_subtree(root))
    if mode == "budget" and keep:
        pages.sort(key=lambda page: order.index(page.root))
    return PagePlan(mode=mode, budget=budget, pages=pages, root_of=_root_of(nodes, below, pages, mode))


def _cut_at(keep: Collection[str], order: Sequence[str], roots: Sequence[str],
            children: Mapping[str, Sequence[str]]) -> tuple[list[str], dict[str, list[str]]]:
    """The tree as a forest: each node of ``keep`` leaves its parent and is a root."""
    apart = {nid for nid in keep if nid in order} - set(roots)
    return ([*roots, *(nid for nid in order if nid in apart)],
            {nid: [kid for kid in kids if kid not in apart] for nid, kids in children.items()})


def _give_up_one(root: str, below: Mapping[str, tuple[str, ...]], measure: Cost, budget: int, kept: bool) -> list[Page]:
    """A page that has grown past the budget: whole while it was ``kept`` and is within the band, else without
    the smallest group whose leaving is enough, and that group's own page; nothing when the page fits or no
    single group is enough."""
    whole = measure(root, below[root])
    if whole <= budget:
        return []
    if kept and below[root] and whole <= KEPT_PAGE_BAND * budget:
        return [Page(root=root, members=below[root], tokens=whole, over_budget=GROWN_WITHIN_BAND)]
    for nid in sorted(below[root], key=lambda nid: measure(nid, below[nid])):
        alone = measure(nid, below[nid])
        gone = {nid, *below[nid]}
        rest = tuple(member for member in below[root] if member not in gone)
        if alone <= budget and measure(root, rest) <= budget:
            return [Page(root=root, members=rest, tokens=measure(root, rest)),
                    Page(root=nid, members=below[nid], tokens=alone)]
    return []


def _root_of(nodes: Mapping[str, dict], below: Mapping[str, tuple[str, ...]], pages: list[Page],
             mode: str) -> dict[str, str]:
    """The page root that prints each node; a node on two pages or on none is an error."""
    root_of: dict[str, str] = {}
    for page in pages:
        for nid in page.nodes:
            if nid in root_of:
                raise ValueError(f"node {nid!r} would be printed on two pages: "
                                 f"{root_of[nid]!r} and {page.root!r}")
            root_of[nid] = page.root
    if mode == "wide":
        # A node printed nowhere is found where its subtree's first page begins.
        for nid in nodes:
            if nid not in root_of:
                first = next((kid for kid in below[nid] if kid in root_of), None)
                if first is not None and not nodes[nid].get("unit_ids"):
                    root_of[nid] = root_of[first]
    missing = sorted(set(nodes) - set(root_of))
    if missing:
        raise ValueError(f"{len(missing)} node(s) belong to no page: {missing[:5]}")
    return root_of
