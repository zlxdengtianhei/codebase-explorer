"""Read view of a finished tree: parents, members, titles, slugs, dependencies.

The structure comes from ``layers`` (the model groups detail, level by level).
This module holds the parts every later stage shares: a read view of the node
list, the readable slug for a node id, the program-made record used when a group
never got a usable answer, and the cross-node dependency counts.
"""
from __future__ import annotations

import hashlib
import math
import posixpath
import re
import unicodedata
from collections import Counter, defaultdict
from typing import Any

from cbe import skeleton
from cbe.limits import TITLE_MAX_TOKENS

_STOP_PATH = {"lib", "src", "main", "java", "com", "test", "tests", "include", "rb", "py", "js", "ts", "org"}


class Tree:
    """Read view of a frozen skeleton (``skeleton.build()["nodes"]``)."""

    def __init__(self, nodes: list[dict]):
        self.nodes = {n["id"]: n for n in nodes}
        self.order = [n["id"] for n in nodes]
        self.kids: dict[str, list[str]] = defaultdict(list)
        for n in nodes:
            if n["parent"]:
                self.kids[n["parent"]].append(n["id"])
        self.root = next(i for i in self.order if self.nodes[i]["parent"] is None)
        self._members: dict[str, list[str]] = {}
        self.leaf_of = {u: n["id"] for n in nodes for u in n["unit_ids"]}

    def leaves(self) -> list[str]:
        return [i for i in self.order if not self.kids[i]]

    def internals(self) -> list[str]:
        return [i for i in self.order if self.kids[i]]

    def members(self, node: str) -> list[str]:
        if node not in self._members:
            out = list(self.nodes[node]["unit_ids"])
            for kid in self.kids[node]:
                out += self.members(kid)
            self._members[node] = out
        return self._members[node]


def empty_tree() -> dict:
    """The tree of a run with no units: one root node."""
    return {"nodes": [{"id": "root", "parent": None, "title": "Codebase", "unit_ids": [], "evidence_units": [],
                       "capability": "This run has no explainable code units.",
                       "summary": "Every file read was empty, so there is nothing to map."}],
            "depends_on": []}


def normalize_title(text: str) -> str:
    return re.sub(r"\W+", " ", str(text or "").lower()).strip()


# ------------------------------------------------- program-made titles ----

def _words(units: dict[str, dict], members: list[str]) -> Counter:
    count = Counter()
    for u in members:
        for w in set(skeleton.word_tokens(skeleton.symbol_words(u) + " " + (units[u].get("summary") or ""))):
            count[w] += 1
    return count


def program_record(units: dict[str, dict], members: list[str], *, avoid: set[str] = frozenset(),
                   siblings: list[list[str]] = ()) -> dict:
    """A title and a capability made from the members: telling words plus the main directory.

    Never numbered; ``avoid`` holds normalized titles the result must not equal."""
    words = _words(units, members)
    others = Counter()
    for other in siblings:
        others.update(_words(units, other))
    score = {w: c * (1 + math.log(len(members) / (1 + others.get(w, 0)) + 1)) for w, c in words.items()}
    ranked = [w for w, _ in sorted(score.items(), key=lambda t: (-t[1], t[0]))]
    dirs = Counter(posixpath.dirname((skeleton.unit_paths(units[u]) or [""])[0]).split("/")[-1] for u in members)
    main_dir = next((d for d, _ in dirs.most_common() if d and d.lower() not in _STOP_PATH), "")

    def prefixed(text: str) -> str:
        return f"{main_dir}: {text}" if main_dir else text

    options = [prefixed(" ".join(w.capitalize() for w in ranked[:k])) for k in range(2, len(ranked) + 1)]
    files = Counter((skeleton.unit_paths(units[u]) or [""])[0] for u in members)
    stem = posixpath.splitext(posixpath.basename(files.most_common(1)[0][0]))[0] if files else ""
    base = prefixed(" ".join(w.capitalize() for w in ranked[:3])) if ranked else (main_dir or "Miscellaneous")
    first = skeleton.symbol_words(sorted(members)[0]) if members else ""
    options += [f"{base} ({stem})" if stem else base, f"{base} ({stem}: {first})" if stem else f"{base} ({first})"]
    title = next((t for t in options if normalize_title(t) not in avoid), options[-1])
    capability = f"Units around {', '.join(ranked[:4])}" + (f" in {main_dir}" if main_dir else "") + " (program-made description)."
    return {"title": title, "capability": capability, "summary": capability, "evidence_units": [],
            "program_made": True}


# ------------------------------------------------------------- assemble ----

def dependencies(tree: Tree, edges: list[dict]) -> list[dict]:
    """``depends_on`` between sibling nodes, from the unit edges that cross between their subtrees."""
    path_of: dict[str, list[str]] = {}
    for leaf in tree.leaves():
        chain, node = [], leaf
        while node:
            chain.append(node)
            node = tree.nodes[node]["parent"]
        for unit in tree.nodes[leaf]["unit_ids"]:
            path_of[unit] = chain[::-1]
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for edge in edges:
        pa, pb = path_of.get(edge["from"]), path_of.get(edge["to"])
        if not pa or not pb or edge["from"] == edge["to"]:
            continue
        if edge.get("kind") not in ("call", "import"):
            continue
        depth = next((i for i, (x, y) in enumerate(zip(pa, pb)) if x != y), None)
        if depth is not None:
            counts[pa[depth], pb[depth]] += edge["count"]
    return [{"from": a, "to": b, "basis": f"{n} resolved call/import edge(s)"}
            for (a, b), n in sorted(counts.items())]


def slugs(tree: Tree, titles: dict[str, str], known: dict[str, str] | None = None) -> dict[str, str]:
    """Node ids people can read and type: the title as lower-case ASCII words joined by hyphens.

    The first node to use a slug keeps it; a later node, or one whose title has no ASCII letter, gets a
    short hash of its node id (the same input always gives the same ids). A node in ``known`` keeps
    the address it was published at, whatever its title is now."""
    out = {node: known[node] for node in tree.order if node in known} if known else {}
    taken = set(out.values())
    for node in tree.order:
        if node in out:
            continue
        ascii_title = unicodedata.normalize("NFKD", titles[node]).encode("ascii", "ignore").decode()
        base = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")[:48].strip("-")
        slug, extra = base, 0
        while not slug or slug in taken:
            digest = hashlib.sha1(f"{node}{extra}".encode()).hexdigest()[:5]
            slug, extra = f"{base}-{digest}" if base else f"node-{digest}", extra + 1
        taken.add(slug)
        out[node] = slug
    return out


# ----------------------------------------- permanent slugs & redirects (Module 5) ----

REDIRECT_MARKER = "<!-- cbe-redirect:"


def is_redirect_stub(text: str) -> bool:
    """True when a Markdown file in ``docs/nodes/`` is a lightweight redirect stub."""
    return text.lstrip().startswith(REDIRECT_MARKER)


def _subtree_units(nid: str, nodes: dict[str, dict], children: dict[str, list[str]]) -> set[str]:
    out = set(nodes.get(nid, {}).get("unit_ids") or [])
    stack = list(children.get(nid) or [])
    seen = {nid}
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        out.update(nodes.get(cur, {}).get("unit_ids") or [])
        stack.extend(children.get(cur) or [])
    return out


def _heading_anchor(title: str) -> str:
    """GitHub-style Markdown heading slug matching ``## <title>`` without raw HTML tags."""
    ascii_title = unicodedata.normalize("NFKD", str(title or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")


def _printed(page_plan: Any, nid: str) -> bool:
    """Whether a page prints ``nid`` as a heading; only the ``wide`` mode leaves nodes unprinted."""
    return page_plan is None or not hasattr(page_plan, "prints") or page_plan.prints(nid)


def build_slug_map(
    nodes: dict[str, dict],
    children: dict[str, list[str]],
    page_plan: Any,
    *,
    previous_slug_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a budget-decoupled persistent slug registry (stored in ``docs/slug_map.json``).

    Every logical tree node keeps its own stable slug regardless of whether ``page_plan``
    prints it as a standalone page or absorbs it as a section inside a parent page.
    """
    prev_nodes = (previous_slug_map or {}).get("nodes") or {}
    slug_entries: dict[str, dict[str, Any]] = {}
    unit_to_slug: dict[str, str] = {}
    for nid in sorted(nodes):
        node = nodes[nid]
        units = sorted(_subtree_units(nid, nodes, children))
        page_root = page_plan.page_of(nid) if page_plan is not None else nid
        title = str(node.get("title") or nid)
        anchor_id = "" if page_root == nid or not _printed(page_plan, nid) else _heading_anchor(title)
        logical_id = (
            prev_nodes.get(nid, {}).get("logical_id")
            or ("n-" + hashlib.sha1("\n".join(units or [nid]).encode("utf-8")).hexdigest()[:12])
        )
        slug_entries[nid] = {
            "logical_id": logical_id,
            "title": title,
            "parent": node.get("parent"),
            "units": units,
            "page": f"nodes/{page_root}.md",
            "page_root": page_root,
            "anchor": anchor_id,
            "absorbed": page_root != nid,
        }
        if not _printed(page_plan, nid):
            slug_entries[nid]["printed"] = False
        for uid in node.get("unit_ids") or []:
            unit_to_slug[uid] = nid
    return {
        "schema": "cbe-slugs/1",
        "nodes": slug_entries,
        "unit_to_slug": unit_to_slug,
    }


def _best_node_for_units(
    old_units: set[str],
    nodes: dict[str, dict],
    children: dict[str, list[str]],
    owner: dict[str, str],
) -> tuple[str | None, float]:
    """Find the current logical node with the highest overlap for ``old_units``."""
    if not old_units:
        return None, 0.0
    # First check direct leaf owners for crisp unit-to-node matching
    owner_hits: Counter[str] = Counter()
    for uid in old_units:
        nid = owner.get(uid)
        if nid:
            owner_hits[nid] += 1
    best_nid: str | None = None
    best_score = 0.0
    for nid in sorted(nodes):
        cur_units = _subtree_units(nid, nodes, children)
        if not cur_units:
            continue
        inter = len(old_units & cur_units)
        if inter == 0:
            continue
        union = len(old_units | cur_units)
        jaccard = inter / union
        coverage = inter / len(old_units)
        score = coverage * 0.7 + jaccard * 0.3
        if score > best_score:
            best_score = score
            best_nid = nid
    if best_nid is None and owner_hits:
        best_nid = owner_hits.most_common(1)[0][0]
        best_score = owner_hits[best_nid] / len(old_units)
    return best_nid, best_score


def build_redirects(
    *,
    previous_slug_map: dict[str, Any] | None,
    previous_redirects: dict[str, Any] | None,
    existing_node_files: set[str],
    active_pages: set[str],
    nodes: dict[str, dict],
    children: dict[str, list[str]],
    page_plan: Any,
    owner: dict[str, str],
    updated_at: str,
) -> dict[str, Any]:
    """Build flattened 1-hop redirects for every historical slug that is not an active main page.

    Guarantees 0 dead links across budget changes, reclustering, and renames:
    - Absorbed into a parent page -> ``absorbed_by_budget`` with section anchor ``#node-<slug>``.
    - Reclustered / renamed -> ``reclustered`` or ``renamed`` pointing to the best-matching active page.
    - Multi-hop historical redirects are flattened directly to the final active destination.
    """
    prev_nodes = (previous_slug_map or {}).get("nodes") or {}
    prev_redir_map = (previous_redirects or {}).get("redirects") or {}

    # Historical slugs that previously existed as published URLs or redirects
    prev_published = {
        slug for slug, info in prev_nodes.items()
        if isinstance(info, dict) and not info.get("absorbed", False)
    }
    historical: set[str] = (
        prev_published
        | set(prev_redir_map.keys())
        | set(existing_node_files)
    )
    obsolete = sorted(slug for slug in historical if slug not in active_pages)

    redirects: dict[str, dict[str, Any]] = {}
    for old_slug in obsolete:
        # Case 1: Logical node still exists in current tree, absorbed by page budget into a parent page
        if old_slug in nodes:
            target_root = page_plan.page_of(old_slug)
            redirects[old_slug] = {
                "target_page": f"nodes/{target_root}.md",
                "relative_target": f"{target_root}.md",
                "anchor": (_heading_anchor(str(nodes[old_slug].get("title") or old_slug))
                           if _printed(page_plan, old_slug) else ""),
                "reason": "absorbed_by_budget",
                "updated_at": updated_at,
            }
            continue

        # Case 2: Node existed in previous slug_map -> find where its units landed after reclustering/rename
        prev_info = prev_nodes.get(old_slug)
        if isinstance(prev_info, dict):
            old_units = set(prev_info.get("units") or [])
            best_nid, overlap = _best_node_for_units(old_units, nodes, children, owner)
            if best_nid is not None:
                target_root = page_plan.page_of(best_nid)
                cur_units = _subtree_units(best_nid, nodes, children)
                reason = "renamed" if (old_units and old_units == cur_units) else "reclustered"
                anchor_id = ("" if target_root == best_nid or not _printed(page_plan, best_nid)
                             else _heading_anchor(str(nodes[best_nid].get("title") or best_nid)))
                redirects[old_slug] = {
                    "target_page": f"nodes/{target_root}.md",
                    "relative_target": f"{target_root}.md",
                    "anchor": anchor_id,
                    "reason": reason,
                    "updated_at": updated_at,
                }
                continue

        # Case 3: Follow previous redirect target and flatten to final active page
        prev_entry = prev_redir_map.get(old_slug)
        if isinstance(prev_entry, dict):
            prev_target_page = str(prev_entry.get("target_page") or "")
            if prev_target_page.startswith("nodes/") and prev_target_page.endswith(".md"):
                prev_target_slug = prev_target_page[len("nodes/"):-len(".md")]
                if prev_target_slug in active_pages:
                    redirects[old_slug] = {
                        "target_page": f"nodes/{prev_target_slug}.md",
                        "relative_target": f"{prev_target_slug}.md",
                        "anchor": str(prev_entry.get("anchor") or ""),
                        "reason": str(prev_entry.get("reason") or "reclustered"),
                        "updated_at": updated_at,
                    }
                    continue
                if prev_target_slug in nodes:
                    target_root = page_plan.page_of(prev_target_slug)
                    redirects[old_slug] = {
                        "target_page": f"nodes/{target_root}.md",
                        "relative_target": f"{target_root}.md",
                        "anchor": (_heading_anchor(str(nodes[prev_target_slug].get("title") or prev_target_slug))
                                   if _printed(page_plan, prev_target_slug) else ""),
                        "reason": "absorbed_by_budget",
                        "updated_at": updated_at,
                    }
                    continue

        # Case 4: Fallback to INDEX.md (never 404!)
        redirects[old_slug] = {
            "target_page": "INDEX.md",
            "relative_target": "../INDEX.md",
            "anchor": "",
            "reason": "retired",
            "updated_at": updated_at,
        }

    # Final chain-flattening pass: guarantee every target_page is an active page or INDEX.md (1-hop max)
    for old_slug, entry in list(redirects.items()):
        tpage = entry["target_page"]
        if tpage.startswith("nodes/") and tpage.endswith(".md"):
            tslug = tpage[len("nodes/"):-len(".md")]
            hops = 0
            while tslug in redirects and tslug not in active_pages and hops < 10:
                nxt = redirects[tslug]
                entry["target_page"] = nxt["target_page"]
                entry["relative_target"] = nxt["relative_target"]
                entry["anchor"] = nxt["anchor"]
                tpage = entry["target_page"]
                if not (tpage.startswith("nodes/") and tpage.endswith(".md")):
                    break
                tslug = tpage[len("nodes/"):-len(".md")]
                hops += 1

    # An entry that says what it said before keeps its stamp, so a re-render that changes no
    # redirect writes the same file.
    for old_slug, entry in redirects.items():
        prev_entry = prev_redir_map.get(old_slug)
        if isinstance(prev_entry, dict) and prev_entry.get("updated_at") and \
                {**prev_entry, "updated_at": None} == {**entry, "updated_at": None}:
            entry["updated_at"] = prev_entry["updated_at"]
    if previous_redirects and previous_redirects.get("redirects") == redirects:
        updated_at = previous_redirects.get("updated_at") or updated_at
    return {
        "schema": "cbe-redirects/1",
        "updated_at": updated_at,
        "redirects": redirects,
    }


def render_redirect_stub(old_slug: str, entry: dict[str, Any]) -> str:
    """Lightweight Markdown stub keeping legacy URLs 100% reachable (0 dead links)."""
    rel = str(entry.get("relative_target") or "../INDEX.md")
    anchor_id = str(entry.get("anchor") or "")
    href = f"{rel}#{anchor_id}" if anchor_id else rel
    reason = str(entry.get("reason") or "moved")
    target_page = str(entry.get("target_page") or "INDEX.md")
    return (
        f"{REDIRECT_MARKER} {old_slug} -> {href} -->\n"
        f"# Moved: `{old_slug}`\n\n"
        f"This page moved ({reason}) to [{target_page}]({href}).\n"
    )
