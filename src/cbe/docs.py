"""Published documents and their index: node pages, INDEX, catalog, structural checks, queries.

The program writes every source range and anchor; the model writes only the
explanations. ``verify`` checks identity, coverage, ownership and navigation;
it does not judge whether an explanation is true.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from cbe import concrete_facts, page_budget, tested, treename
from cbe.catalog_query import query_catalog
from cbe.symbols import SemanticError, inventory_ids
from cbe.token_budget import count_text_tokens
from cbe.treename import normalize_title

# One repository file larger than this becomes its own inventory unit region set;
# a chunk never has to fit a model context alone because batches group many.
SCHEMA = "cbe-semantic/1"
DEPENDENCY_STYLES = {"graph_confirmed": ("graph-confirmed", "-->"),
                     "graph_only": ("graph-only", "==>")}


#: The page that lists the test files a run did not explain.
SKIPPED_TESTS = "SKIPPED_TESTS.md"


def unit_ranges(uid: str, unit: dict, inventory: dict[str, dict]) -> list[dict]:
    """Program-derived ``[{path, lines:[[start,end],...]}]`` from the inventory.

    The model never supplies a range; the ranged ids come from the unit's own
    inventory id and from any declared members."""
    collected: dict[str, list[list[int]]] = {}
    ids: list[str] = []
    path = uid.split("::", 1)[0]
    if "::" in uid and path in inventory:
        ids.append(uid)
    for member in unit.get("members") or []:
        if isinstance(member, str) and "::" in member \
                and member.split("::", 1)[0] in inventory and member not in ids:
            ids.append(member)
    if not ids:
        return []
    for member in ids:
        member_path = member.split("::", 1)[0]
        for row in inventory.get(member_path, {}).get("symbols", []):
            if row["id"] == member:
                for pair in row["lines"]:
                    if pair not in collected.setdefault(member_path, []):
                        collected[member_path].append(pair)
    return [{"path": p, "lines": pairs} for p, pairs in sorted(collected.items())]


def short_name(uid: str) -> str:
    if uid.startswith("grp:"):
        return uid[4:]
    _path, _, symbol = uid.partition("::")
    return symbol or uid


def anchor(uid: str) -> str:
    return "u-" + hashlib.sha256(uid.encode("utf-8")).hexdigest()[:12]


def link_text(text: str) -> str:
    """Escape generated Markdown link labels, including literal backslashes."""
    return re.sub(r"([\\\[\]()`*_<>])", r"\\\1", text)


def code_text(text: str) -> str:
    """Keep original IDs verbatim, even when they contain Markdown characters."""
    width = max((len(run) for run in re.findall(r"`+", text)), default=0) + 1
    fence = "`" * width
    return f"{fence} {text} {fence}"


def _build_unit_block(uid: str, units: dict, name_of: Callable[[str], str]) -> str:
    """One unit's page block: the name, then prose only (design 2.4)."""
    unit = units[uid]
    from cbe.records import summary_and_remainder

    lines = [f"### `{name_of(uid)}`", ""]
    summary, explain = summary_and_remainder(unit)
    if summary:
        lines += [literal_links(summary), ""]
    if explain:
        lines += [literal_links(explain), ""]
    if unit.get("ungrounded"):
        lines += [f"check: names {', '.join(unit['ungrounded'])}, not found in this unit's source", ""]
    extras = [extra for extra in unit.get("extras") or []
              if isinstance(extra, dict) and isinstance(extra.get("note"), str)
              and extra["note"].strip()]
    if extras:
        lines += ["**Notes.**", ""]
        lines += [f"- {extra.get('topic')}: {literal_links(extra['note'].strip())}" for extra in extras]
        lines.append("")
    uncertainties = [item for item in unit.get("uncertainties") or []
                     if isinstance(item, str) and item.strip()]
    if uncertainties:
        lines += ["**Uncertainties.**", ""]
        lines += [f"- {literal_links(item)}" for item in uncertainties]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _graph_coverage(graph: dict | None, source_root: Path) -> list[str]:
    """What the graph covers, in plain lines (RUN.md)."""
    lines: list[str] = []
    if graph is None:
        lines += ["No graph was provided. This run has no call or import edges: DEPENDENCIES.md "
                  "lists nothing and the catalog carries no edge table."]
    else:
        from cbe.graph import read_graph_quality, graph_state
        quality = read_graph_quality(graph)
        state, _ = graph_state(graph, quality=quality)
        if state == "failed":
            lines += ["No graph backend succeeded, so this run has no call or import edges."]
        elif state == "empty":
            lines += ["The graph is empty: it has no call or import edges."]
        elif state == "unsupported":
            lines += ["The graph does not support this analysis, so this run has no call or import edges."]
        else:
            lines += ["Source: static analysis graph. Resolved relations are graph-confirmed; this does not guarantee semantic correctness. "
                            "External targets are outside the repository; ambiguous targets have multiple candidates. "
                            "Unresolved or unsupported relations, and languages or relation kinds without coverage, "
                            "are listed with their status and are not published as edges."]
        by_language: dict[str, list[dict]] = {}
        for row in quality["edge_counts"]:
            by_language.setdefault(row["language"], []).append(row)
        lines += ["Import and call status ratios use the edge count of each kind. "
                        "CFG and dataflow are structural edges; only their counts are shown, without status ratios."]
        for language, rows in sorted(by_language.items()):
            by_kind = {row["kind"]: row for row in rows}
            relations = []
            for kind in ("import", "call"):
                row = by_kind.get(kind)
                if row is None:
                    continue
                total = row["total"]
                proportions = ", ".join(f"{status} {count}/{total} ({count / total:.0%})"
                                        for status, count in row["statuses"].items() if count) if total else "no edges"
                relations.append(f"{language} {kind}: {proportions}")
            structural = ", ".join(f"{kind}={by_kind[kind]['total']}"
                                   for kind in ("cfg", "dataflow") if kind in by_kind)
            if relations:
                lines += [" · ".join(relations) + "."]
            if structural:
                lines += [f"{language} structural edges: {structural}."]
        incomplete = quality["incomplete_capabilities"]
        if incomplete:
            lines += ["Incomplete capabilities: " + "; ".join(
                f"{c.get('language')}/{c.get('graph')} {c.get('status')}"
                for c in incomplete) + "."]
        integrity = [f"dangling edges {quality['dangling_edges']['count']}",
                     f"nodes outside manifest {quality['nodes_outside_manifest']['count']}",
                     f"nodes with missing files {quality['nodes_missing_files']['count']}"
                     if quality["file_existence_checked"] else "file existence not checked"]
        if quality["frontend_failures"]:
            integrity.append("frontend failed; see graph diagnostics")
        if quality["backend_completed"] is None:
            integrity.append("backend completion unknown")
        lines += ["Program checks: " + "; ".join(integrity) + "."]
    return lines


INDEX_BUDGET = 1500      # tokens the entry page may use before it drops to one level
#: What a ``--groups files`` tree node adds to its catalog row (``cbe.file_groups``, ``_apply_forms``).
FILES_NODE_KEYS = ("fg", "fg_title", "path", "files", "why", "tokens", "over", "calls_in", "calls_out",
                   "capability_cite", "overview", "role")
INDEX_SHOWN_LEVELS = 2   # top-level groups, then one line per child
FILES_SHOWN = 5          # kept for callers that want the old abridged line; pages name every file


def member_files(unit_ids: list[str], symbol_records: dict) -> list[tuple[str, int]]:
    """Files a leaf page's members live in, most members first, then by path."""
    counts: dict[str, int] = {}
    for uid in unit_ids:
        file = (symbol_records.get(uid) or {}).get("file") or (uid.split("::", 1)[0] if "::" in uid else "")
        if file:
            counts[file] = counts.get(file, 0) + 1
    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))


def files_line(counts: list[tuple[str, int]], shown: int | None = None) -> str:
    """The line under a page's title: every file its members live in, most members first.

    The names are the reader's only way to reach a file from a page (a 3.0 experiment
    caught a model guessing paths on pages that carried none), and a page now covers
    several groups, so the list is not abridged by default. ``shown`` keeps the older
    five-name cut for callers that ask for it."""
    listed = counts if shown is None else counts[:shown]
    line = "Files: " + ", ".join(f"`{path}`" for path, _ in listed)
    if len(counts) > len(listed):
        line += f" and {len(counts) - len(listed)} more ({len(counts)} files)"
    return line + "."


def _node_prose(prep: _RenderPrep, nid: str) -> list[str]:
    """A node's own capability and summary lines, as its page prints them."""
    node = prep.nodes[nid]
    lines: list[str] = []
    if (node.get("capability") or "").strip():
        lines += [literal_links(node["capability"].strip()), ""]
    if (node.get("summary") or "").strip():
        lines += [literal_links(node["summary"].strip()), ""]
    return lines


def _unit_lines(prep: _RenderPrep, nid: str) -> list[str]:
    """The unit explanations one node owns, each as its own block."""
    lines: list[str] = []
    for uid in prep.nodes[nid].get("unit_ids") or []:
        if uid in prep.units:
            lines += _build_unit_block(uid, prep.units, prep.name_of).splitlines() + [""]
    return lines


def page_text(prep: _RenderPrep, root: str, members: tuple[str, ...] = ()) -> str:
    """One published page: the root node, then a section per further node it prints.

    ``members`` names the other nodes printed here; their own units come with
    them. A child that is not printed keeps its own page at ``nodes/<child>.md``
    in both page modes, so a link needs no plan state and the page's token count
    can be measured before the plan is final.
    """
    if prep.nodes[root].get("fg"):
        return files_page_text(prep, root, members)
    printed = [root, *members]
    unit_ids = [uid for nid in printed for uid in prep.nodes[nid].get("unit_ids") or []
                if uid in prep.units]
    lines = [f"# {prep.nodes[root].get('title') or root}", ""]
    counts = member_files(unit_ids, prep.symbol_records)
    if counts:
        lines += [files_line(counts), ""]
    seen_titles: dict[str, str] = {str(prep.nodes[root].get("title") or root): root}
    for level, nid in enumerate(printed):
        node = prep.nodes[nid]
        title = str(node.get("title") or nid)
        if level:
            heading = title
            if title in seen_titles:
                # Two nodes of one page share a title: the parent tells them apart.
                parent = prep.nodes.get(node.get("parent") or "") or {}
                heading = f"{title} ({parent.get('title') or parent.get('id') or 'same level'})"
            seen_titles[title] = nid
            lines += [f"## {heading}", ""]
        lines += _node_prose(prep, nid)
        left = [kid for kid in prep.children.get(nid) or [] if kid not in printed]
        if left:
            lines += ["**Children.**", ""]
            for kid in left:
                kid_node = prep.nodes[kid]
                capability = literal_links((kid_node.get("capability") or "").strip())
                lines.append(f"- [{link_text(kid_node.get('title') or kid)}]({kid}.md)"
                             + (f" — {capability}" if capability else ""))
            lines.append("")
        own = _unit_lines(prep, nid)
        brief = (getattr(prep, "briefs", None) or {}).get(root) if not level else None
        if brief:  # a catalog query passes a lighter stand-in for the render state
            lines += ["## How it works", "", literal_links(brief), ""]
            if own:
                lines += ["## Units", ""]  # the root's units are not part of the brief's section
        lines += own
    return "\n".join(lines).strip() + "\n"


def cited_markdown(sentence: dict, name_of: Callable[[str], str], prefix: str = "") -> str:
    """A checked overview sentence with its support: units as code names (``cbe find`` takes the
    name; the lines a value came from after it), pages and sections as links."""
    refs = []
    for cite in sentence.get("cite") or []:
        if cite.get("unit"):
            name = name_of(cite["unit"])
            ref = (f"`{name}`" if "`" not in name else code_text(name)) + (
                f" L{cite['lines'][0]}–{cite['lines'][1]}" if cite.get("lines") else "")
        elif cite.get("node"):
            ref = f"[{link_text(cite.get('title') or cite['node'])}]({prefix}{cite['node']}.md)"
        else:
            continue
        if ref not in refs:
            refs.append(ref)
    refs.sort(key=lambda ref: " L" not in ref)
    more = f"; +{len(refs) - 3} more" if len(refs) > 3 else ""
    return literal_links(sentence["s"]) + (f" ({'; '.join(refs[:3])}{more})" if refs else "")


def files_page_text(prep: Any, root: str, members: tuple[str, ...] = ()) -> str:
    """A ``--groups files`` page: the folder, file or section with its cited overview, why it is
    one page, the pages it calls and is called from, then one heading per file, subfolder or class
    (nested as the repository nests them), each with its cited role and its units."""
    nodes, children = prep.nodes, prep.children
    node = nodes[root]
    kind = node.get("fg")
    printed = set(members)
    unit_ids = [uid for nid in (root, *members) for uid in nodes[nid].get("unit_ids") or [] if uid in prep.units]
    lines = [f"# {node.get('title') or root}", ""]
    counts = member_files(unit_ids, prep.symbol_records)
    if counts:
        lines += [files_line(counts), ""]
    if node.get("capability"):
        lines += [cited_markdown({"s": node["capability"], "cite": node.get("capability_cite") or []},
                                 prep.name_of), ""]
    overview = node.get("overview") or []
    if overview:
        lines += ["## Overview", ""]
        texts = [cited_markdown(row, prep.name_of) for row in overview]
        lines += [" ".join(texts[i:i + 2]) + "\n" for i in range(0, len(texts), 2)]
    if node.get("why") and kind in ("page", "section"):
        lines += [f"Why this is one {kind}: {literal_links(node['why'])}", ""]
    for label, key in (("Called from", "calls_in"), ("Calls into", "calls_out")):
        rows = [(pid, count) for pid, count in node.get(key) or [] if pid in nodes]
        if rows:
            lines += [f"{label}: " + ", ".join(f"[{link_text(nodes[pid].get('title') or pid)}]({pid}.md) ({count})"
                                              for pid, count in rows), ""]
    kids = [kid for kid in children.get(root) or [] if kid not in printed]
    if kids:
        lines += ["**Sections.**" if kind == "root" else "**Pages.**", ""]
        lines += [f"- [{link_text(nodes[kid].get('title') or kid)}]({kid}.md)"
                  + (f" — {literal_links(nodes[kid]['capability'])}" if nodes[kid].get("capability") else "")
                  for kid in kids]
        lines.append("")

    def heading(nid: str, level: int) -> list[str]:
        out = [f"{'#' * min(6, level)} {nodes[nid].get('title') or nid}", ""]
        if nodes[nid].get("role"):
            out += [cited_markdown(nodes[nid]["role"], prep.name_of), ""]
        for uid in nodes[nid].get("unit_ids") or []:
            if uid in prep.units:
                block = _build_unit_block(uid, prep.units, prep.name_of)
                out += block.replace("### ", "#" * min(6, level + 1) + " ", 1).splitlines() + [""]
        for kid in children.get(nid) or []:
            if kid in printed:
                out += heading(kid, level + 1)
        return out
    for kid in children.get(root) or []:
        if kid in printed:
            lines += heading(kid, 2)
    lines += _unit_lines(prep, root)
    return "\n".join(lines).strip() + "\n"


def _apply_forms(prep: _RenderPrep) -> None:
    """Print a ``--groups files`` run's overviews (``cbe.group_overview``) on its tree: each page's
    name, capability, overview and file roles, each section's overview, and the repository's on
    INDEX.md. A page whose units changed since its overview was written keeps its path as title."""
    from cbe import group_overview

    if not any(node.get("fg") for node in prep.nodes.values()):
        return
    data = group_overview.load(prep.run_dir) or {}
    nodes = prep.nodes
    for node in nodes.values():
        node["fg_title"] = node.get("title")
    view = {nid: {**node, "children": prep.children.get(nid) or []} for nid, node in nodes.items()}
    for pid, got in (data.get("pages") or {}).items():
        if pid not in nodes or nodes[pid].get("fg") != "page":
            continue
        if group_overview.units_digest(group_overview.page_unit_ids(view, pid)) != got.get("units"):
            continue
        nodes[pid]["title"] = group_overview.display_title(view, pid, got)
        if got.get("capability"):
            nodes[pid]["capability"] = got["capability"]["s"]
            nodes[pid]["capability_cite"] = got["capability"]["cite"]
        nodes[pid]["overview"] = got.get("overview") or []
        for head, role in (got.get("roles") or {}).items():
            if head in nodes:
                nodes[head]["role"] = role

    def titled(rows: list[dict]) -> list[dict]:
        return [{**row, "cite": [{**c, "title": (nodes.get(c.get("node")) or {}).get("title")}
                                 for c in row.get("cite") or [] if c.get("node") in nodes]} for row in rows]
    for sid, got in (data.get("sections") or {}).items():
        if sid in nodes and nodes[sid].get("fg") == "section":
            nodes[sid]["overview"] = titled(got.get("overview") or [])
    repo = titled(((data.get("repo") or {}).get("overview")) or [])
    if repo:
        prep.forms_index = " ".join(cited_markdown(row, prep.name_of, prefix="nodes/") for row in repo)
        root = next(nid for nid, node in nodes.items() if node.get("fg") == "root")
        nodes[root]["overview"] = repo


def subtree_text(catalog: dict, nid: str, depth: int | None = None) -> str:
    """The text of the pages for one node and the nodes below it (``depth`` levels, all when
    None), built from ``catalog.json`` alone: what ``cbe query --id NODE --units`` prints."""
    from types import SimpleNamespace

    names = catalog.get("short_names") or {}
    children = {kid: row.get("children") or [] for kid, row in catalog["nodes"].items()}
    inventory_ids = {row["id"] for entry in catalog["inventory"].values() for row in entry["symbols"]}
    prep = SimpleNamespace(nodes=catalog["nodes"], children=children, units=catalog["units"],
                           symbol_records={sid: row for sid, row in catalog["symbols"].items()
                                           if sid in inventory_ids},
                           name_of=lambda uid: names.get(uid, short_name(uid)))
    return page_text(prep, nid, page_budget.descendants(children, nid, depth))


def _entry_page(*, repo: str, nodes: dict, children: dict, roots: list[str],
                overview: str | None, owner: dict, name_of: Callable[[str], str],
                budget: int = INDEX_BUDGET, build: bool = False,
                pages: page_budget.PagePlan | None = None, overview_md: str = "") -> tuple[str, dict]:
    """INDEX.md: the overview, the module tree two levels deep (top-level groups, then one
    capability line per child), and the three commands written once (design 2.4). No file lists,
    unit counts or flows: structure lives in DEPENDENCIES.md and the catalog, not in the reading
    path.

    A page over ``budget`` tokens keeps the top level only and says why; deeper levels stay on the
    node pages."""
    from cbe.token_budget import count_text_tokens

    top = [kid for root in roots for kid in (children.get(root) or [])] or roots
    # Elastic 2-level expansion: when a single top-level domain wraps multiple sub-domains
    # that themselves have children, promote one level so the entry page saves a hop.
    if len(top) == 1 and children.get(top[0]):
        single_kids = children.get(top[0]) or []
        if any(children.get(k) for k in single_kids):
            top = single_kids

    def depth(nid: str) -> int:
        return 1 + max((depth(kid) for kid in children.get(nid) or []), default=0)

    levels = max((depth(nid) for nid in top), default=1)

    def _href_for(nid: str) -> str:
        page_root = pages.page_of(nid) if pages else nid
        if pages and page_root != nid:
            sec_anchor = treename._heading_anchor(str(nodes[nid].get("title") or nid))
            return f"nodes/{page_root}.md#{sec_anchor}" if sec_anchor else f"nodes/{page_root}.md"
        return f"nodes/{page_root}.md"

    def module_lines(nid: str, level: int, shown: int, *, compact_children: bool = False) -> list[str]:
        node = nodes[nid]
        capability = literal_links((node.get("capability") or "").strip())
        href = _href_for(nid)
        rows = ["  " * level + f"- [**{link_text(node.get('title') or nid)}**]({href})"
                + (f" — {capability}" if capability else "")]
        kids = children.get(nid) or []
        if level + 1 < shown and kids:
            if compact_children and level == 0:
                links = " · ".join(
                    f"[{link_text(nodes[kid].get('title') or kid)}]({_href_for(kid)})"
                    for kid in kids
                )
                rows.append(f"  - Sub-features: {links}")
            else:
                for kid in kids:
                    rows += module_lines(kid, level + 1, shown, compact_children=False)
        return rows

    def page(shown: int, two_level_tokens: int | None = None, *, compact_children: bool = False) -> str:
        lines = [f"# {repo}: code map", ""]
        if overview_md:
            lines += [overview_md, ""]
        elif (overview or "").strip():
            lines += [literal_links(overview.strip()), ""]
        lines += ["## Modules", ""]
        if pages and pages.mode == "files":
            lines += ["Pages follow the repository's folders and files: a folder over the "
                      f"{pages.budget:,}-token page is a section, its subfolders and files are pages, and each "
                      "page says why it is one.", ""]
        if pages and pages.mode == "budget" and len(pages.pages) < len(nodes):
            lines += [f"Pages are cut by a {pages.budget:,}-token budget: one page may carry several "
                      "groups, printed on it as sections.", ""]
        elif pages and pages.mode in page_budget.SECTION_MODES:
            lines += ["A group whose subgroups hold the code prints them all on its page as sections, "
                      "in reading order" + (", unless a subgroup's name proved clear enough to stand "
                                            "as a page of its own" if pages.mode == "sections-checked" else "")
                      + f"; other pages are cut by a {pages.budget:,}-token budget.", ""]
        for nid in top:
            lines += module_lines(nid, 0, shown, compact_children=compact_children)
        if two_level_tokens is not None:
            lines += ["", f"Two levels would take about {two_level_tokens:,} tokens, over this page's "
                      f"{budget:,}-token budget, so only the top level is listed here. "
                      "Each page lists the children it does not print."]
        lines += ["", "## Read further", "",
                  "`RUN` is this run directory; `REPO` is the live workspace checkout. "
                  "Live source slices and call edges are queried on demand:", "",
                  '- `cbe find --run-dir "$RUN" --term "NAME"` — locate a unit, symbol or file by name',
                  '- `cbe query --run-dir "$RUN" --repo "$REPO" --id "ID"` — explanation, live workspace source slice, fact check and 1-hop neighbors',
                  '- `cbe source --run-dir "$RUN" --repo "$REPO" --id "ID" --context 2` — live workspace source slice',
                  *(["", "How to install, build, package, integrate and migrate, from the README, docs and "
                     "build manifests: [BUILD.md](BUILD.md)"] if build else []),
                  "", "More: [DEPENDENCIES.md](DEPENDENCIES.md) · [RUN.md](RUN.md)"]
        return "\n".join(lines) + "\n"

    shown = min(INDEX_SHOWN_LEVELS, levels)
    elastic_mode = "full_2_level" if shown >= 2 else "single_level"
    text = page(shown)
    tokens = count_text_tokens(text)
    if tokens > budget and shown > 1:
        compact_text = page(2, compact_children=True)
        compact_tokens = count_text_tokens(compact_text)
        if compact_tokens <= budget:
            shown = 2
            text = compact_text
            tokens = compact_tokens
            elastic_mode = "compact_2_level"
        else:
            shown = 1
            text = page(1, two_level_tokens=tokens)
            tokens = count_text_tokens(text)
            elastic_mode = "collapsed_1_level"
    return text, {"budget": budget, "tokens": tokens, "over_budget": tokens > budget, "levels": levels,
                  "levels_shown": shown, "elastic_mode": elastic_mode}


@dataclass
class _RenderPrep:
    """Common preparation for the document writers ``render`` calls.

    Holds the node tree views, the rebuilt unit records, display names and the
    annotated relationship view, so each writer takes one object instead of
    sharing state through module globals."""
    run_dir: Path
    source_root: Path
    inventory: dict
    dispositions: dict
    tree: dict
    languages: dict[str, str]
    index_notes: list[str] | None
    overview: dict | None
    graph: dict | None
    context: dict | None
    basis: dict | None
    source_tokens: int | None
    read_budget: dict | None
    clustering: dict | None
    docs_dir: Path
    nodes_dir: Path
    nodes: dict
    children: dict[str, list[str]]
    owner: dict[str, str]
    units: dict
    symbol_records: dict
    sources: dict[str, str]
    ranges_map: dict
    edge_table: dict
    names: dict
    relationships: dict
    labels: dict[str, str]
    edges_by_from: dict[str, list[dict]]
    edges_by_to: dict[str, list[dict]]
    prev_slug_map: dict[str, Any] | None = None
    prev_redirects: dict[str, Any] | None = None
    existing_node_files: set[str] = field(default_factory=set)
    slug_map: dict[str, Any] = field(default_factory=dict)
    redirects_doc: dict[str, Any] = field(default_factory=dict)
    pages: page_budget.PagePlan = None  # type: ignore[assignment]  # set by attach_pages
    layout: Any = None  # ``wide_pages.Layout`` when the page mode is ``wide``; set by attach_pages
    deepened: int = 0  # key units printed with their explain-depth rewrite; set by _apply_deepen
    briefs: dict[str, str] = field(default_factory=dict)  # page root -> "How it works"; set by _apply_briefs
    flows: str = ""  # INDEX.md "Main flows" section; set by _apply_briefs
    forms_index: str = ""  # INDEX.md overview of a --groups files run; set by _apply_forms

    def name_of(self, uid: str) -> str:
        return self.names.get(uid, short_name(uid))

    def page_link(self, nid: str, prefix: str = "") -> str:
        """Link to the page that prints this node; a node printed as a section of a bigger
        page is found by its heading there (pages carry no anchors, design 2.4)."""
        return f"{prefix}{self.pages.page_of(nid)}.md"

    def dependency_line(self, edge, target, prefix=""):
        return (f"- [{link_text(self.nodes[target].get('title') or target)}]({self.page_link(target, prefix)}) · "
                + (f"containment · → {edge['count']} / ← {edge['reverse_count']} edge(s) "
                   f"(ancestor direct units and descendant subtree; → follows {code_text(edge['from'])} → {code_text(edge['to'])})"
                   if edge["source"] == "containment" else
                   self.labels[edge["source"]]
                   + (f" · {edge['count']} edge(s)" if edge["count"] else ""))
                + (" · " + literal_links(edge["description"]) if edge["description"] else ""))


def _prepare_render(*, run_dir: Path, source_root: Path, inventory: dict, units: dict,
                    dispositions: dict, tree: dict, languages: dict[str, str],
                    index_notes: list[str] | None = None, overview: dict | None = None,
                    graph: dict | None = None, context: dict | None = None, basis: dict | None = None,
                    source_tokens: int | None = None, read_budget: dict | None = None,
                    clustering: dict | None = None) -> _RenderPrep:
    """Build the tree views, records, display names and relations every writer needs."""
    docs_dir = run_dir / "docs"
    nodes_dir = docs_dir / "nodes"
    nodes_dir.mkdir(parents=True, exist_ok=True)
    # Snapshot previous public URLs, slug map, and redirects instead of unlinking blindly (E6).
    prev_slug_map = None
    slug_map_path = docs_dir / "slug_map.json"
    if slug_map_path.is_file():
        try:
            prev_slug_map = json.loads(slug_map_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev_slug_map = None
    prev_redirects = None
    redirects_path = docs_dir / "redirects.json"
    if redirects_path.is_file():
        try:
            prev_redirects = json.loads(redirects_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev_redirects = None
    existing_node_files: set[str] = set()
    for md_file in nodes_dir.glob("*.md"):
        existing_node_files.add(md_file.stem)

    nodes = {node["id"]: dict(node) for node in tree.get("nodes") or []}
    children: dict[str, list[str]] = {nid: [] for nid in nodes}
    owner: dict[str, str] = {}
    for nid, node in nodes.items():
        if node.get("parent") in nodes:
            children[node["parent"]].append(nid)
        for uid in node.get("unit_ids") or []:
            owner[uid] = nid

    anchors: dict[str, str] = {}
    for uid in sorted(units):
        key = anchor(uid)
        if key in anchors:
            raise SemanticError(f"anchor collision: {anchors[key]!r} and {uid!r}")
        anchors[key] = uid
    ranges_map = {uid: unit_ranges(uid, unit, inventory) for uid, unit in units.items()}
    from cbe.records import build_records, frozen_sources

    if context is None and (run_dir / "context.json").is_file():
        context = json.loads((run_dir / "context.json").read_text(encoding="utf-8"))
    sources = (frozen_sources(context, list(inventory)) if context is not None else
               {path: (source_root / path).read_text(encoding="utf-8")
                for path in inventory if (source_root / path).is_file()})
    edge_table = {}
    units, symbol_records = build_records(units, dispositions, inventory, ranges_map,
                                          sources, languages, context, graph, edge_table)
    ranges_map = {uid: record["ranges"] for uid, record in units.items()}
    names = {}
    taken: set[str] = set()
    for uid in sorted(units):
        symbol = symbol_records.get(uid, {})
        base = symbol.get("name") or short_name(uid)
        parts = uid.split("::")
        if symbol.get("kind") == "method" and len(parts) > 2 and "." in parts[2]:
            base = parts[2]
        if "::module_residual::" in uid or symbol.get("kind") == "module_residual":
            # A file's leftover regions have no symbol name: the file is the name.
            base = f"{Path(symbol.get('file') or uid.split('::', 1)[0]).name} module code"
        if units[uid].get("pieces"):
            base = units[uid]["title"]  # the whole of a cut unit is named by its title, not its id
        elif units[uid].get("piece"):
            piece = units[uid]["piece"]
            label = piece["first"] if piece["first"] == piece["last"] else f"{piece['first']}-{piece['last']}"
            base = f"{base.split(' (part ')[0]} (part {label} of {piece['count']})"
        if base in taken:
            # Same name twice in the repository: the file tells them apart, then a number.
            file = Path(symbol.get("file") or uid.split("::", 1)[0]).name
            stem = f"{base} ({file})" if file else base
            base, extra = stem, 2
            while base in taken:
                base, extra = f"{stem} {extra}", extra + 1
        name = base
        suffix = 2
        while name in taken:
            name = f"{base} ({suffix})"
            suffix += 1
        taken.add(name)
        names[uid] = name
    from cbe import aggregation
    unit_edges = aggregation.unit_edges(units, edge_table)
    relationships = aggregation.relationship_view(tree, unit_edges, graph)
    labels = {source: style[0] for source, style in DEPENDENCY_STYLES.items()}
    labels["within_containment"] = "within containment"
    edges_by_from: dict[str, list[dict]] = {nid: [] for nid in nodes}
    edges_by_to: dict[str, list[dict]] = {nid: [] for nid in nodes}
    for edge in relationships["dependencies"]:
        edges_by_from[edge["from"]].append(edge)
        edges_by_to[edge["to"]].append(edge)
    return _RenderPrep(run_dir=run_dir, source_root=source_root, inventory=inventory,
                       dispositions=dispositions, tree=tree, languages=languages,
                       index_notes=index_notes, overview=overview, graph=graph, context=context, basis=basis,
                       source_tokens=source_tokens, read_budget=read_budget, clustering=clustering,
                       docs_dir=docs_dir, nodes_dir=nodes_dir,
                       nodes=nodes, children=children, owner=owner, units=units,
                       symbol_records=symbol_records, sources=sources, ranges_map=ranges_map,
                       edge_table=edge_table, names=names, relationships=relationships,
                       labels=labels, edges_by_from=edges_by_from, edges_by_to=edges_by_to,
                       prev_slug_map=prev_slug_map, prev_redirects=prev_redirects,
                       existing_node_files=existing_node_files)


def attach_pages(prep: _RenderPrep, *, mode: str, budget: int) -> page_budget.PagePlan:
    """Cut the frozen tree into pages and keep the plan on ``prep``.

    ``cost`` measures the page text this renderer would write, so a page's token
    count in the plan is the count of the bytes that land on disk."""
    roots = [nid for nid, node in prep.nodes.items() if not node.get("parent")]
    if mode == "files":
        from cbe import file_groups
        prep.pages = file_groups.page_plan(prep.nodes, prep.children, lambda root, members: count_text_tokens(
            page_text(prep, root, members)), budget)
        return prep.pages
    if mode == "wide":
        from cbe import wide_pages
        prep.layout = wide_pages.Layout(prep)
        plan = page_budget.plan_pages(
            nodes=prep.nodes, children=prep.children, roots=roots, budget=budget, mode=mode,
            cost=prep.layout.cost)
        plan = plan.remeasured(lambda root, members: count_text_tokens(
            prep.layout.page_text(root, members, plan.page_of)))
        prep.pages = plan
        return plan
    promote: frozenset[str] = frozenset()
    if mode == "sections-checked":
        from cbe import group_check
        promote = group_check.promoted(prep.run_dir)
    plan = page_budget.plan_pages(
        nodes=prep.nodes, children=prep.children, roots=roots, budget=budget, mode=mode,
        cost=lambda root, members: count_text_tokens(page_text(prep, root, members)), promote=promote)
    prep.pages = plan
    return plan


def _apply_deepen(prep: _RenderPrep) -> None:
    """Print the explain-depth rewrites (``cbe.deepen``) in place of the stored answers.

    Applied after the page plan is cut, so the page boundaries are those of the run
    without the pass; each page's token count is measured again on the new text."""
    from cbe import deepen
    from cbe.records import summary_sentence

    deep = {uid: text for uid, text in deepen.explanations(prep.run_dir).items() if uid in prep.units}
    prep.deepened = len(deep)
    if not deep:
        return
    for uid, text in deep.items():
        prep.units[uid] = {**prep.units[uid], "explain": text, "summary": summary_sentence({"explain": text})}
    _recount_pages(prep, page_budget.DEEPENED_OVER_BUDGET)


def _recount_pages(prep: _RenderPrep, reason_over: str) -> None:
    """Measure each page's tokens again after an overlay changed its text (the boundary stays)."""
    plan = prep.pages
    pages = []
    for page in plan.pages:
        text = (prep.layout.page_text(page.root, page.members, plan.page_of) if prep.layout is not None
                else page_text(prep, page.root, page.members))
        tokens = count_text_tokens(text)
        reason = page.over_budget or (reason_over if tokens > plan.budget else None)
        pages.append(replace(page, tokens=tokens, over_budget=reason))
    prep.pages = page_budget.PagePlan(mode=plan.mode, budget=plan.budget, pages=pages, root_of=plan.root_of)


def _apply_briefs(prep: _RenderPrep) -> None:
    """Print the page briefs (``cbe.page_briefs``): a "How it works" section under each briefed
    page's title, and the main flows on INDEX.md.

    Applied after the page plan is cut, like ``_apply_deepen``; a brief whose page is no longer
    a page root is not printed. The wide layout prints no briefs."""
    from cbe import page_briefs

    if prep.layout is not None or prep.pages.mode == "files":
        return  # the wide layout prints no briefs; a --groups files page has its own overview
    roots = {page.root for page in prep.pages.pages}
    prep.briefs = {root: text for root, text in page_briefs.briefs(prep.run_dir).items() if root in roots}
    prep.flows = page_briefs.flows_markdown(
        prep.run_dir, title_of=lambda nid: link_text(str((prep.nodes.get(nid) or {}).get("title") or nid)),
        href_of=lambda nid: f"nodes/{nid}.md", known=roots) if prep.briefs else ""
    if prep.briefs:
        _recount_pages(prep, page_budget.BRIEFED_OVER_BUDGET)


def _write_node_pages(prep: _RenderPrep) -> None:
    """Write active node pages, persistent ``slug_map.json``, ``redirects.json`` and redirect stubs.

    Every previously published slug that is no longer an active main page (because of a
    budget change, reclustering, or rename) gets a flattened 1-hop entry in ``docs/redirects.json``
    and a lightweight Markdown redirect stub at ``docs/nodes/<old_slug>.md`` (0 dead links).
    """
    active_pages = {page.root for page in prep.pages.pages}
    for page in prep.pages.pages:
        text = (prep.layout.page_text(page.root, page.members, prep.pages.page_of) if prep.layout
                else page_text(prep, page.root, page.members))
        (prep.nodes_dir / f"{page.root}.md").write_text(text, encoding="utf-8")

    updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    prep.slug_map = treename.build_slug_map(
        prep.nodes, prep.children, prep.pages, previous_slug_map=prep.prev_slug_map
    )
    prep.redirects_doc = treename.build_redirects(
        previous_slug_map=prep.prev_slug_map,
        previous_redirects=prep.prev_redirects,
        existing_node_files=prep.existing_node_files,
        active_pages=active_pages,
        nodes=prep.nodes,
        children=prep.children,
        page_plan=prep.pages,
        owner=prep.owner,
        updated_at=updated_at,
    )
    for old_slug, entry in sorted((prep.redirects_doc.get("redirects") or {}).items()):
        stub = treename.render_redirect_stub(old_slug, entry)
        (prep.nodes_dir / f"{old_slug}.md").write_text(stub, encoding="utf-8")

    (prep.docs_dir / "slug_map.json").write_text(
        json.dumps(prep.slug_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (prep.docs_dir / "redirects.json").write_text(
        json.dumps(prep.redirects_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _write_index(prep: _RenderPrep, build: bool = False) -> dict:
    """INDEX.md, the module tree entry page (see ``_entry_page``)."""
    if prep.layout:
        index_text, index_meta = prep.layout.entry_page(
            repo=prep.source_root.name, overview=(prep.overview or {}).get("overview"),
            plan=prep.pages, budget=prep.pages.budget, build=build)
        (prep.docs_dir / "INDEX.md").write_text(index_text, encoding="utf-8")
        return index_meta
    roots = [nid for nid, node in prep.nodes.items() if not node.get("parent")]
    index_text, index_meta = _entry_page(
        repo=prep.source_root.name, nodes=prep.nodes, children=prep.children, roots=roots,
        overview=(prep.overview or {}).get("overview"), owner=prep.owner, name_of=prep.name_of,
        build=build, pages=prep.pages, overview_md=prep.forms_index)
    if prep.flows and "\n## Modules\n" in index_text:
        index_text = index_text.replace("\n## Modules\n", "\n" + prep.flows + "\n## Modules\n", 1)
    (prep.docs_dir / "INDEX.md").write_text(index_text, encoding="utf-8")
    return index_meta


def _write_dependencies(prep: _RenderPrep) -> None:
    """DEPENDENCIES.md: the cross-node dependency list with a Mermaid diagram."""
    relationships = prep.relationships
    nodes = prep.nodes
    dependency_line = prep.dependency_line
    dep_lines = ["# Dependencies", "",
                 "Arrows point from a user to its dependency. Containment is structural, not a dependency. "
                 "Graph-confirmed pairs appear in both the tree and resolved call/import edges. "
                 "Graph-only pairs appear only in the graph.",
                 "Graph-confirmed pairs count edges between two subtrees. "
                 "Graph-only pairs count edges between direct node owners. "
                 "Containment rows show resolved edges between ancestor direct units and a descendant subtree in both directions. "
                 "Within containment rows count direct owner pairs separately. Neither kind of containment row appears in Mermaid or the three dependency totals."]
    if relationships["graph_state"] != "provided":
        dep_lines += ["No usable graph evidence, so no dependency pairs are listed: " + relationships["graph_reason"] + "."]
    degree = {}
    for edge in relationships["dependencies"]:
        if edge.get("containment"):
            continue
        for endpoint in (edge["from"], edge["to"]):
            degree[endpoint] = degree.get(endpoint, 0) + 1
    selected = sorted(degree, key=lambda nid: (-degree[nid], nid))[:15]
    aliases = {nid: f"n{i}" for i, nid in enumerate(selected)}
    if selected:
        # Numeric Mermaid entity escapes protect quotes, brackets, markup and
        # fences; only safe program-generated aliases become Mermaid ids.
        def mermaid_label(text):
            return "".join(c if c.isalnum() or c in " _-" else f"#{ord(c)};" for c in text[:100])
        dep_lines += ["", "```mermaid", "flowchart LR"]
        dep_lines += [f'  {aliases[nid]}["{mermaid_label(nodes[nid].get("title") or nid)}"]'
                      for nid in selected]
        for edge in relationships["dependencies"]:
            if not edge.get("containment") and edge["from"] in aliases and edge["to"] in aliases:
                arrow = DEPENDENCY_STYLES[edge["source"]][1]
                dep_lines.append(f"  {aliases[edge['from']]} {arrow} {aliases[edge['to']]}")
        dep_lines += ["```", "", f"Selected {len(selected)} nodes by connection count. Legend: "
                      + "; ".join(f"`{arrow}` {label}" for label, arrow in DEPENDENCY_STYLES.values()) + "."]
    else:
        dep_lines += ["No node dependencies."]
    dep_lines += ["", "## Dependency list", ""]
    for edge in relationships["dependencies"]:
        if edge["source"] == "within_containment":
            continue
        dep_lines += [f"- [{link_text(nodes[edge['from']].get('title') or edge['from'])}]"
                      f"({prep.page_link(edge['from'], 'nodes/')}) → " + dependency_line(edge, edge["to"], "nodes/")[2:]]
    dep_lines += ["", f"Graph-only pairs are ranked by edge count; {relationships['graph_only_omitted']} omitted.",
                  "", "### Within containment", ""]
    for edge in relationships["dependencies"]:
        if edge["source"] == "within_containment":
            dep_lines += [f"- [{link_text(nodes[edge['from']].get('title') or edge['from'])}]"
                          f"({prep.page_link(edge['from'], 'nodes/')}) → " + dependency_line(edge, edge["to"], "nodes/")[2:]]
    dep_lines += ["", f"Within containment: {relationships['within_containment_count']} pairs, ranked by edge count; "
                  f"{relationships['within_containment_omitted']} omitted. Each graph list keeps at most 40 pairs independently."]
    (prep.docs_dir / "DEPENDENCIES.md").write_text("\n".join(dep_lines) + "\n", encoding="utf-8")


def models_line(models: list[str]) -> str:
    """RUN.md's model line; host runs learn their models only from ``cbe host import-usage``."""
    return "- Models: " + (", ".join(f"`{model}`" for model in models)
                           or "not recorded (run `cbe host import-usage`)")


def _basis_lines(basis: dict) -> list[str]:
    lines = [f"- CBE version: `{basis['cbe_version']}`",
             models_line(basis["models"]),
             f"- Source: {basis['source']['files']} files · SHA-256 `{basis['source']['sha256']}`"]
    graph = basis["graph"]
    if graph is None:
        return lines + ["- Graph: none"]
    backend = graph.get("backend") or {}
    edges = ", ".join(f"{kind}={count}" for kind, count in graph["edge_counts"].items()) or "none"
    replaced = f"yes, latest {graph['updated_at']}" if graph["updated"] else "no"
    tools = ", ".join(f"`{part.get('name')}` {part.get('version') or 'version unknown'}"
                      for part in backend.get("components") or [backend]) or "unknown"
    return lines + [f"- Graph: SHA-256 `{graph['digest']}` · built by {tools} · edges {edges} · replaced {replaced}"]


def _write_run(prep: _RenderPrep) -> None:
    """RUN.md: where this run's facts come from and what was and was not checked."""
    run_lines = ["# Run notes", "", "Where this run's facts come from and what was and was not checked.", ""]
    if prep.basis is not None:
        run_lines += ["## Generation basis", "", *_basis_lines(prep.basis), ""]
    run_lines += ["## Reading stats", "",
                  f"- units: {len(prep.units)} · semantic nodes: {len(prep.nodes)} · "
                  f"dispositioned inventory ids: {len(prep.dispositions)}",
                  "- source ranges are program-derived from the inventory, never model-written",
                  "", "## Graph coverage", ""] + _graph_coverage(prep.graph, prep.source_root)
    if prep.read_budget:
        budget = prep.read_budget
        run_lines += ["", "## Read budget", "",
                      f"- Prompts built for a model: {budget['read_tokens']} tokens "
                      f"(ratio to source {budget['read_ratio']}; target 2.0)",
                      f"- Of which embedded source: {budget['source_read_tokens']} tokens "
                      f"(ratio {budget['source_read_ratio']}; target 1.2)",
                      "- By task: " + ", ".join(f"{kind} {count}" for kind, count in
                                                budget["read_by_kind"].items()),
                      *([f"- Provider receipts: {budget['provider_read_tokens']} tokens "
                         f"(input + cache, ratio to source {budget['provider_read_ratio']})"]
                        if budget.get("provider_read_tokens") else []),
                      *(["- Output tokens by task: "
                         + ", ".join(f"{kind} {count}" for kind, count in
                                     (budget.get("output_by_kind") or {}).items())]
                        if budget.get("output_by_kind") else []),
                      f"- Basis: {budget['basis']}"]
        length = budget.get("explain_length") or {}
        if length:
            run_lines += [f"- Detail length: {length.get('over_signal', 0)} explanation(s) longer than the "
                          "length signal, kept as written (never sent back, never cut)"]
        if budget.get("gate_hit"):
            run_lines += ["- The 1.5x source hard gate was reached; the unexplained list below is the rest."]
    docs_tokens = sum(
        count_text_tokens(text)
        for path in sorted(prep.docs_dir.rglob("*.md"))
        if not treename.is_redirect_stub(text := path.read_text(encoding="utf-8"))
    )
    ratio = docs_tokens / prep.source_tokens if prep.source_tokens else None
    run_lines += ["", "## Pages", "",
                  f"- Published Markdown: {docs_tokens} tokens"
                  + (f" (ratio to source {ratio:.2f}; target 0.6, hard 0.7)" if ratio is not None else "")]
    plan = prep.pages
    run_lines += [f"- Page boundary: " + (
        f"cut at render time by a {plan.budget:,}-token budget, not written by the model: "
        f"{len(plan.pages)} page(s) for {len(prep.nodes)} tree node(s)" if plan.mode == "budget"
        else f"wide and shallow, cut at render time by a {plan.budget:,}-token budget, not written "
             f"by the model: {len(plan.pages)} page(s) for {len(prep.nodes)} tree node(s); "
             f"{len(prep.nodes) - len(plan.printed)} group(s) without units of their own are not "
             "pages and are named in the Where line of the pages below them" if plan.mode == "wide"
        else f"sections: a group whose children all hold the code prints them as sections of one page "
             f"(kept whole past the budget{'; children that passed the group-name check may stand alone' if plan.mode == 'sections-checked' else ''}), "
             f"other pages cut by a {plan.budget:,}-token budget: {len(plan.pages)} page(s) for "
             f"{len(prep.nodes)} tree node(s)" if plan.mode in page_budget.SECTION_MODES
        else f"one page per tree node ({len(plan.pages)} page(s))")]
    if plan.mode in ("budget", "wide", *page_budget.SECTION_MODES):
        over = plan.over_budget
        run_lines += [f"- Pages over the budget: {len(over)}" + "".join(
            f"; `{page.root}` {page.tokens:,} tokens ({page.over_budget})" for page in over[:8])]
    if prep.briefs:
        run_lines += [f"- Page briefs: {len(prep.briefs)} page(s) carry a \"How it works\" section "
                      "(the flow across their units, values and conditions with line numbers; "
                      "`host/briefs.json`)" + ("; INDEX.md has the main flows" if prep.flows else "")]
    if prep.deepened:
        run_lines += [f"- Explain depth: {prep.deepened} key unit(s) printed with a deeper rewrite "
                      "(values, conditions and partners with line numbers; `host/deepen.json`), "
                      "after the page boundary was cut"]
    if prep.clustering:
        run_lines += ["", "## Clustering", ""] + _clustering_lines(prep.clustering)
    if prep.index_notes:
        run_lines += ["", "## Generation notes", ""] + [f"- {item}" for item in prep.index_notes]
    (prep.docs_dir / "RUN.md").write_text("\n".join(run_lines) + "\n", encoding="utf-8")


def _clustering_lines(clustering: dict) -> list[str]:
    """RUN.md's clustering lines: the layers, what the program cut or merged, and the graph.

    Design 2.3: the reader must see where the structure is the model's and where the
    program had to step in, and whether call counts were available at all."""
    lines: list[str] = []
    for row in clustering.get("layers") or []:
        line = (f"- Layer {row['level']}: {row['groups']} group(s) from {row['tasks']} task(s)"
                + (f"; {row['program_made']} program-made" if row.get("program_made") else "")
                + (f"; {row['parts']} part(s) cut by the program" if row.get("parts") else ""))
        if row.get("retried"):
            line += (f"; {row['retried']} oversized answer(s) were sent back once for division by function")
        if row.get("merged"):
            line += f"; {len(row['merged'])} group(s) merged by the program"
        lines.append(line)
        for item in row.get("split") or []:
            lines.append(f"  - program cut: {item}")
        for item in row.get("merged") or []:
            lines.append(f"  - program merge: {item}")
        for item in row.get("fallback") or []:
            lines.append(f"  - program-made grouping: {item}")
    if not lines:
        lines.append("- No grouping layer ran.")
    if clustering.get("graph"):
        lines.append("- Call counts came from the analysis graph; group blocks showed the call "
                     "counts in and out and, on the first layer, the calls inside each candidate.")
    else:
        lines.append("- No graph was provided to this run, so the grouping blocks carried no call "
                     "counts: the group-internal call note and the shared-utility hint did not apply.")
    return lines


def _write_catalog(prep: _RenderPrep) -> dict:
    """``catalog.json``: semantic index plus the per-id ``symbols`` and per-file ``files`` maps."""
    units, owner, nodes = prep.units, prep.owner, prep.nodes
    plan = prep.pages

    def page_of(node: str | None) -> str | None:
        return f"nodes/{plan.page_of(node)}.md" if node in nodes else None

    symbol_index: dict[str, dict] = {}
    for uid in sorted(units):
        node = owner.get(uid)
        symbol_index[uid] = {"how": "unit", "unit": uid, "node": node,
                             "page": page_of(node),
                             "anchor": f"#{anchor(uid)}"}
    for key in sorted(prep.dispositions):
        if key in symbol_index:
            continue
        entry = prep.dispositions[key]
        target = entry.get("unit")
        if entry.get("how") in {"unit", "grouped"} and target in units:
            node = owner.get(target)
            symbol_index[key] = {"how": entry.get("how"), "unit": target, "node": node,
                                 "page": page_of(node),
                                 "anchor": f"#{anchor(target)}"}
        else:
            symbol_index[key] = {"how": entry.get("how", "index_only"), "unit": None,
                                 "node": None, "page": None, "anchor": None,
                                 "reason": entry.get("reason", "")}

    catalog_symbol_rows: dict[str, dict] = {}
    catalog_file_rows: dict[str, dict] = {}
    for path, entry in prep.inventory.items():
        lang = prep.languages.get(path, "unknown")
        src_text = prep.sources.get(path, "")
        facts = concrete_facts.file_facts(path, src_text) if path.endswith(".py") else None
        catalog_file_rows[path] = {"tokens": entry.get("tokens", 0),
                                   "language": lang,
                                   "known_empty": bool(entry.get("known_empty")),
                                   "ranges": [{"path": path, "lines": [[1, max(1, len(src_text.splitlines()))]]}],
                                   "signatures": [{"id": sid, "signature": row["signature"]}
                                                  for sid, row in prep.symbol_records.items() if row["file"] == path]}
        if facts and facts.get("file"):
            catalog_file_rows[path]["facts"] = facts["file"]
        for symbol in entry["symbols"]:
            record: dict[str, Any] = {**prep.symbol_records[symbol["id"]], "file": path, "name": symbol["name"],
                                      **symbol_index.get(symbol["id"], {"node": None, "page": None})}
            parts = symbol["id"].split("::")
            fact_name = parts[2] if symbol.get("kind") == "method" and len(parts) > 2 else symbol["name"]
            if facts and (facts.get("symbols") or {}).get(fact_name):
                record["facts"] = facts["symbols"][fact_name]
            catalog_symbol_rows[symbol["id"]] = record

    # Snapshot metadata for Module 6 live-source freshness & SourceUnavailableError diagnostics
    snapshot_meta: dict[str, Any] = {
        "repo": str(prep.source_root),
        "planned_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "snapshot_commit": None,
    }
    state_json = prep.run_dir / "host" / "state.json"
    if state_json.is_file():
        try:
            st = json.loads(state_json.read_text(encoding="utf-8"))
            snapshot_meta["repo"] = st.get("repo") or snapshot_meta["repo"]
            snapshot_meta["planned_at"] = st.get("created_at") or snapshot_meta["planned_at"]
            snapshot_meta["snapshot_commit"] = st.get("snapshot_commit")
        except (OSError, ValueError):
            pass

    relationships = prep.relationships
    catalog = {
        "schema": SCHEMA, "project": "Codebase Explorer", "version": "",
        "snapshot": snapshot_meta,
        "slug_registry": prep.slug_map,
        "redirects": (prep.redirects_doc or {}).get("redirects") or {},
        "units": {uid: {**units[uid], "node": owner.get(uid),
                        "page": page_of(owner.get(uid)),
                        "anchor": f"#{anchor(uid)}"} for uid in sorted(units)},
        "pages": plan.report(),
        "edges": prep.edge_table,
        "graph": None if (prep.context or {}).get("graph") is not None else prep.graph,
        "graph_ref": "context.json" if (prep.context or {}).get("graph") is not None else None,
        "nodes": {nid: {"parent": node.get("parent"), "children": prep.children.get(nid) or [],
                        "unit_ids": node.get("unit_ids") or [], "title": node.get("title"),
                        "capability": node.get("capability"), "summary": node.get("summary"),
                        **{key: node[key] for key in FILES_NODE_KEYS if key in node}}
                  for nid, node in sorted(nodes.items())},
        "depends_on": prep.tree.get("depends_on") or [],
        "node_dependencies": relationships["dependencies"],
        "relationships": {k: v for k, v in relationships.items() if k not in {"dependencies"}},
        "dispositions": prep.dispositions,
        "symbol_index": symbol_index,
        **({"tested_by": tests} if (tests := tested.index(prep.inventory, prep.edge_table, prep.sources)) else {}),
        "inventory": prep.inventory,
        "short_names": prep.names,
        "symbols": catalog_symbol_rows,
        "files": catalog_file_rows,
    }
    (prep.run_dir / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8")
    return symbol_index


def render(*, run_dir: Path, source_root: Path, inventory: dict, units: dict,
           dispositions: dict, tree: dict, languages: dict[str, str],
           index_notes: list[str] | None = None, overview: dict | None = None,
           graph: dict | None = None, context: dict | None = None, basis: dict | None = None,
           source_tokens: int | None = None, read_budget: dict | None = None,
           clustering: dict | None = None, build_page: str | None = None,
           skipped_tests: tuple[str, str] | None = None,
           pages: str = page_budget.DEFAULT_PAGE_MODE,
           page_budget_tokens: int = page_budget.DEFAULT_PAGE_BUDGET) -> dict:
    """Render node pages, INDEX.md, DEPENDENCIES.md, RUN.md and a catalog under ``run_dir/docs``,
    BUILD.md when ``build_page`` holds its text (``--build-page``), and the line of INDEX.md and the
    page about test code that is not explained (``skipped_tests``).

    ``languages`` maps each path to the language frozen in the source context,
    so the catalog agrees with the plan even when it remapped a suffix.

    ``pages`` chooses the page boundary: ``budget`` (default) cuts pages by
    ``page_budget_tokens`` from the frozen unit explanations, ``group`` keeps one
    page per tree node, ``wide`` cuts by the budget with fewer navigation levels
    (``cbe.wide_pages``). No mode calls a model.

    Returns metadata the caller stores in run state for verification."""
    prep = _prepare_render(run_dir=run_dir, source_root=source_root, inventory=inventory,
                           units=units, dispositions=dispositions, tree=tree, languages=languages,
                           index_notes=index_notes, overview=overview, graph=graph, context=context,
                           basis=basis, source_tokens=source_tokens, read_budget=read_budget,
                           clustering=clustering)
    _apply_forms(prep)
    plan = attach_pages(prep, mode=pages, budget=page_budget_tokens)
    _apply_deepen(prep)
    _apply_briefs(prep)
    if build_page is not None:
        (prep.docs_dir / "BUILD.md").write_text(build_page, encoding="utf-8")
    _write_node_pages(prep)
    index_meta = _write_index(prep, build=build_page is not None)
    index_path, listing = prep.docs_dir / "INDEX.md", prep.docs_dir / SKIPPED_TESTS
    listing.unlink(missing_ok=True)
    if skipped_tests is not None:
        index_path.write_text(index_path.read_text(encoding="utf-8").replace(
            "\n## ", f"\n{skipped_tests[0]}\n\n## ", 1), encoding="utf-8")
    _write_dependencies(prep)
    _write_run(prep)
    symbol_index = _write_catalog(prep)
    page_tokens = sum(
        count_text_tokens(text)
        for path in sorted(prep.docs_dir.rglob("*.md"))
        if not treename.is_redirect_stub(text := path.read_text(encoding="utf-8"))
    )
    if skipped_tests is not None:  # a list of files, not text to read: outside the page budget
        listing.write_text(skipped_tests[1], encoding="utf-8")
    return {"units_rendered": len(prep.units), "nodes": len(prep.nodes), "owner": prep.owner,
            "pages": plan.report(), "page_count": len(plan.pages),
            "relationship_counts": prep.relationships["counts"],
            "within_containment_count": prep.relationships["within_containment_count"],
            "page_tokens": page_tokens,
            "ranges_map": prep.ranges_map, "symbol_index": symbol_index,
            "index": {**index_meta, "path": str(prep.docs_dir / "INDEX.md")}}


def _map_prose(text: str, prose: Callable[[str], str], code: Callable[[str], str]) -> str:
    """Map prose and code separately, respecting fences and paired code spans."""
    paragraphs = []
    pending = []
    fence = None

    def flush():
        paragraph = "".join(pending)
        parts, start = [], 0
        for match in re.finditer(r"(?<!`)(`+)(?!`)(.*?)(?<!`)\1(?!`)", paragraph, re.DOTALL):
            parts.extend((prose(paragraph[start:match.start()]), code(match[0])))
            start = match.end()
        parts.append(prose(paragraph[start:]))
        paragraphs.append("".join(parts))
        pending.clear()

    for line in text.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            paragraphs.append(code(line))
            continue
        if marker and (marker[1][0] != "`" or "`" not in marker[2]):
            flush()
            fence = marker[1]
            paragraphs.append(code(line))
        elif not line.strip():
            flush()
            paragraphs.append(line)
        elif line.startswith(("    ", "\t")) and not pending:
            paragraphs.append(code(line))
        else:
            pending.append(line)
    flush()
    return "".join(paragraphs)


def literal_links(text: str) -> str:
    """Keep model-written inline links as visible text; code stays verbatim.

    Source and navigation links are generated separately by the renderer.
    Escaping the opening parenthesis prevents accidental Markdown links such
    as ``environ['werkzeug.debug.preserve_context'](ctx)``.
    """
    return _map_prose(text, lambda part: part.replace("](", r"]\("), lambda part: part)


def prose_for_links(text: str) -> str:
    """Hide code blocks and paired code spans within each prose paragraph."""
    return _map_prose(text, lambda part: part, lambda part: "")


def _add_check(checks: list[dict], name: str, ok: bool, detail: Any = None) -> None:
    checks.append({"check": name, "ok": bool(ok),
                   **({"detail": detail} if detail is not None else {})})


def _markdown_has_anchor(md_text: str, fragment: str) -> bool:
    """True if ``md_text`` contains either an HTML id or a Markdown heading matching ``fragment``."""
    if f'id="{fragment}"' in md_text:
        return True
    for line in md_text.splitlines():
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
            if treename._heading_anchor(heading) == fragment:
                return True
    return False


def _verify_catalog(checks: list[dict], run_dir: Path, inventory: dict, units: dict,
                    dispositions: dict, owner: dict, nodes: dict, inv_ids: set,
                    page_texts: dict) -> None:
    """The catalog-related checks: every file listed, every navigation target reachable."""
    catalog_path = run_dir / "catalog.json"
    if catalog_path.is_file():
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        listed = set(catalog.get("files") or {})
        missing = sorted(set(inventory) - listed)
        known_empty_missing = sorted(path for path, entry in inventory.items()
                                     if entry.get("known_empty")
                                     and not (catalog.get("files") or {}).get(path, {}).get("known_empty"))
        _add_check(checks, "catalog_lists_every_file", not missing and not known_empty_missing,
                   {"inventory_files": len(inventory), "missing": missing[:12],
                    "known_empty_not_marked": known_empty_missing[:12]})
        # The page a node lands on is the plan's decision, recorded in the catalog;
        # a catalog without a plan is the older one-page-per-node shape.
        root_of = {nid: str(catalog.get("pages", {}).get("root_of", {}).get(nid, nid))
                   for nid in nodes}
        page_files = {f"nodes/{root}.md" for root in set(root_of.values())}
        rendered_pages = {
            name for name, text in page_texts.items()
            if name.startswith("nodes/") and not treename.is_redirect_stub(text)
        }
        _add_check(checks, "catalog_pages_match_plan",
                   page_files == rendered_pages,
                   {"pages": len(page_files), "missing": sorted(page_files - rendered_pages)[:12],
                    "unplanned": sorted(rendered_pages - page_files)[:12]})
        # Verify redirects.json has 0 dead links and every obsolete slug stub resolves in 1 hop
        redirects_path = run_dir / "docs" / "redirects.json"
        broken_redirects: list[str] = []
        redirect_count = 0
        if redirects_path.is_file():
            try:
                redir_payload = json.loads(redirects_path.read_text(encoding="utf-8"))
                redir_map = redir_payload.get("redirects") or {}
            except (OSError, ValueError):
                redir_map = {}
                broken_redirects.append("redirects.json unreadable")
            redirect_count = len(redir_map)
            for old_slug, entry in sorted(redir_map.items()):
                stub_rel = f"nodes/{old_slug}.md"
                target_page = str(entry.get("target_page") or "")
                anchor_id = str(entry.get("anchor") or "")
                if stub_rel not in page_texts:
                    broken_redirects.append(f"{old_slug}: missing redirect stub {stub_rel}")
                    continue
                if target_page not in page_texts:
                    broken_redirects.append(f"{old_slug}: target page {target_page} missing")
                    continue
                if treename.is_redirect_stub(page_texts[target_page]):
                    broken_redirects.append(f"{old_slug}: multi-hop redirect to {target_page}")
                if anchor_id and not _markdown_has_anchor(page_texts[target_page], anchor_id):
                    broken_redirects.append(f"{old_slug}: target anchor #{anchor_id} missing in {target_page}")
        _add_check(checks, "redirects_resolve_zero_dead_links", not broken_redirects,
                   {"redirects": redirect_count, "broken": broken_redirects[:12]})
        plan_pages = (catalog.get("pages") or {}).get("pages") or []
        budget = (catalog.get("pages") or {}).get("budget") or 0
        over = [f"{row['root']}: {row['tokens']} tokens" for row in plan_pages
                if budget and row.get("tokens", 0) > budget and not row.get("over_budget")]
        _add_check(checks, "pages_respect_budget", not over,
                   {"budget": budget, "pages": len(plan_pages), "over_budget_without_reason": over[:12],
                    "pages_over_budget_with_reason": [row["root"] for row in plan_pages
                                                      if row.get("over_budget")][:12]})
        # A page's Files line is a reader's only path to a file, so a source file that has
        # a unit printed on a page must be named on at least one page. Files whose symbols
        # only sit inside a group unit have no unit of their own and are not asked for.
        named = {path for name, text in page_texts.items() if name.startswith("nodes/")
                 for line in text.splitlines() if line.startswith("Files: ")
                 for path in re.findall(r"`([^`]+)`", line)}
        placed = {row["file"] for row in (catalog.get("symbols") or {}).values() if row.get("how") == "unit" and row.get("page")}
        _add_check(checks, "source_files_named_on_a_page", placed <= named,
                   {"files": len(placed), "unnamed": sorted(placed - named)[:12]})
        # Compare the actual CLI view with accepted ownership and rendered
        # anchors, not just the number of catalog entries.
        searchable = query_catalog(run_dir)["symbols"]
        navigation_errors = []
        for sid in sorted(inv_ids | set(units)):
            record = searchable.get(sid)
            disposition = dispositions.get(sid) or {}
            target = sid if sid in units else disposition.get("unit")
            if sid not in units and disposition.get("how") == "index_only":
                if (record is None or record.get("how") != "index_only"
                        or record.get("page") is not None or record.get("anchor") is not None
                        or record.get("reason") != disposition.get("reason", "")):
                    navigation_errors.append(f"{sid}: index-only disposition lost")
                continue
            node = owner.get(target)
            page = f"nodes/{root_of.get(node, node)}.md"
            if (target not in units or node not in nodes
                    or not record or record.get("unit") != target or record.get("node") != node
                    or record.get("page") != page
                    or record.get("how") != ("unit" if sid in units else disposition.get("how"))
                    or page not in page_texts):
                navigation_errors.append(f"{sid}: primary page is missing/wrong")
        _add_check(checks, "catalog_navigation_resolves", not navigation_errors,
                   {"checked": len(inv_ids | set(units)), "broken": navigation_errors[:12]})
    else:
        _add_check(checks, "catalog_lists_every_file", False, "catalog.json is missing")
        _add_check(checks, "catalog_navigation_resolves", False, "catalog.json is missing")


def _verify_files(checks: list[dict], run_dir: Path) -> None:
    """A ``--groups files`` run: every printed overview sentence cites a unit or page that exists."""
    catalog = json.loads((run_dir / "catalog.json").read_text(encoding="utf-8"))
    nodes, units = catalog.get("nodes") or {}, catalog.get("units") or {}
    bad = []
    for nid, node in nodes.items():
        rows = list(node.get("overview") or []) + ([node["role"]] if node.get("role") else [])
        rows.append({"cite": node.get("capability_cite") or []})
        for row in rows:
            for cite in row.get("cite") or []:
                if (cite.get("unit") and cite["unit"] not in units) or (cite.get("node") and cite["node"] not in nodes):
                    bad.append(f"{nid}: {cite}")
    _add_check(checks, "files_overview_cites_resolve", not bad, bad[:12])


def program_made_top_level(tree: dict) -> list[dict]:
    """Return top-level groups (direct children of a root) that fell back to program-made text."""
    nodes = {node["id"]: node for node in tree.get("nodes") or []}
    roots = {nid for nid, node in nodes.items() if not node.get("parent")}
    found: list[dict] = []
    for nid, node in nodes.items():
        if node.get("parent") not in roots:
            continue
        note = str(node.get("note") or "")
        is_pm = (
            node.get("program_made") is True
            or (note.startswith("program-made") and not note.startswith("program-made part"))
            or "(program-made description)" in str(node.get("capability") or "")
        )
        if is_pm:
            found.append({
                "id": nid,
                "title": node.get("title"),
                "note": note or "program-made description",
            })
    return found


def verify(run_dir: Path, inventory: dict, units: dict, dispositions: dict,
           tree: dict) -> list[dict]:
    """Deterministic structural/coverage checks for the semantic artifact.

    These check identity, coverage and ownership. They do NOT judge prose
    quality or whether an explanation is true; that stays with an independent
    review of the source, and a run that passes here is not thereby
    semantically verified."""
    checks: list[dict] = []

    inv_ids = set(inventory_ids(inventory))
    missing = sorted(inv_ids - set(dispositions))
    broken = [key for key, entry in dispositions.items()
              if (entry or {}).get("how") in {"unit", "grouped"}
              and entry.get("unit") not in units]
    _add_check(checks, "semantic_dispositions_cover_inventory", not missing and not broken,
               {"inventory_ids": len(inv_ids), "missing": missing[:12], "broken": broken[:12]})

    nodes = {node["id"]: node for node in tree.get("nodes") or []}
    owner: dict[str, str] = {}
    dupes = []
    for nid, node in nodes.items():
        for uid in node.get("unit_ids") or []:
            if uid in owner:
                dupes.append(f"{uid}:{owner[uid]}+{nid}")
            owner[uid] = nid
    _add_check(checks, "unique_primary_ownership", not dupes and set(units) <= set(owner),
               {"units": len(units), "assigned": len(owner), "dupes": dupes[:12],
                "unassigned": sorted(set(units) - set(owner))[:12]})

    roots = [nid for nid, node in nodes.items() if not node.get("parent")]
    children: dict[str, list[str]] = {nid: [] for nid in nodes}
    for nid, node in nodes.items():
        if node.get("parent") in nodes:
            children[node["parent"]].append(nid)
    cycle = False
    seen: set[str] = set()
    stack = roots[:1]
    while stack:
        nid = stack.pop()
        if nid in seen:
            cycle = True
            continue
        seen.add(nid)
        stack.extend(children.get(nid, []))
    _add_check(checks, "tree_single_root_acyclic_reachable",
               len(roots) == 1 and not cycle and seen == set(nodes),
               {"nodes": len(nodes), "roots": roots, "cycle": cycle,
                "unreachable": sorted(set(nodes) - seen)[:12]})
    hollow = sorted(nid for nid, node in nodes.items() if not node.get("unit_ids") and not children[nid])
    _add_check(checks, "no_empty_nodes", not hollow or not units, hollow[:12])
    clashes = [f"{kid}: {nodes[kid].get('title')!r}" for kids in children.values()
               for i, kid in enumerate(kids)
               if normalize_title(str(nodes[kid].get("title"))) in
               {normalize_title(str(nodes[other].get("title"))) for other in kids[:i]}]
    _add_check(checks, "sibling_titles_distinct", not clashes, clashes[:12])

    bad_ranges = []
    for uid, unit in units.items():
        ranges = unit_ranges(uid, unit, inventory)
        if not ranges and not uid.startswith("grp:"):
            bad_ranges.append(f"{uid}: no program-derived range")
        for entry in ranges:
            nlines = inventory.get(entry["path"], {}).get("nlines", 0)
            for pair in entry["lines"]:
                if not (1 <= pair[0] <= pair[1] <= nlines):
                    bad_ranges.append(f"{uid}:{entry['path']}:{pair}")
    _add_check(checks, "unit_ranges_present_and_inbounds", not bad_ranges, bad_ranges[:12])

    docs = run_dir / "docs"
    links = sorted(docs.rglob("*.md"))
    broken_links = []
    page_texts = {}
    for md in links:
        text = md.read_text(encoding="utf-8")
        page_texts[md.relative_to(docs).as_posix()] = text
        # Undefined CommonMark references are literal text (e.g. Python a[b][c]).
        # Only fN is our generated reference namespace; code examples are opaque.
        link_text = prose_for_links(text)
        references = dict(re.findall(r"^\[([^\]\n]+)\]:\s*(\S+)\s*$", link_text, re.MULTILINE))
        for reference in re.findall(r"\[[^\]\n]+\]\[([^\]\n]+)\]", link_text):
            if re.fullmatch(r"f\d+", reference) and reference not in references:
                broken_links.append(f"{md.relative_to(docs)} -> [{reference}] (definition missing)")
        targets = re.findall(r"\]\(([^)\s]+)\)", link_text) + list(references.values())
        for target in targets:
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            file_part, _, fragment = target.partition("#")
            resolved = (md.parent / file_part).resolve() if file_part else md
            if not resolved.exists():
                broken_links.append(f"{md.relative_to(docs)} -> {target}")
            elif fragment and resolved.suffix == ".md" \
                    and not _markdown_has_anchor(resolved.read_text(encoding="utf-8"), fragment):
                broken_links.append(f"{md.relative_to(docs)} -> {target} (anchor missing)")
    _add_check(checks, "relative_links_resolve", not broken_links,
               {"checked": len(links), "broken": broken_links[:12]})
    _verify_catalog(checks, run_dir, inventory, units, dispositions, owner, nodes,
                    inv_ids, page_texts)
    if any(node.get("fg") for node in nodes.values()):
        _verify_files(checks, run_dir)
    empty_leaves = []
    signal_nodes = []
    for nid, node in nodes.items():
        kids = children[nid]
        if not kids and not node.get("unit_ids"):
            empty_leaves.append(f"{nid}: empty leaf")
        if kids and not 2 <= len(kids) <= 12:
            signal_nodes.append(f"{nid}: {len(kids)} children")
        if not kids and len(node.get("unit_ids") or []) > 12:
            signal_nodes.append(f"{nid}: {len(node['unit_ids'])} units")
    # Structural invariant: no empty leaves. Group/child counts outside 2..12 are
    # diagnostic soft signals (E4 / R-21) and never fail the run.
    _add_check(checks, "group_sizes_within_bounds", not empty_leaves or not units,
               {"problem_nodes": empty_leaves[:12], "signal_nodes": signal_nodes[:12]})
    source_tokens = sum(entry.get("tokens", 0) for entry in inventory.values() if not entry["symbols"] or any(
        (dispositions.get(symbol["id"]) or {}).get("reason") != tested.NOT_EXPLAINED for symbol in entry["symbols"]))
    pages_tokens = sum(
        count_text_tokens(text) for name, text in page_texts.items()
        if name != SKIPPED_TESTS and not treename.is_redirect_stub(text)
    )
    page_ratio = pages_tokens / source_tokens if source_tokens else None
    _add_check(checks, "pages_within_budget",
               not source_tokens or source_tokens < 20_000 or page_ratio <= 0.7,
               {"source_tokens": source_tokens, "page_tokens": pages_tokens,
                "ratio": round(page_ratio, 3) if page_ratio is not None else None,
                "target": 0.6, "hard_max": 0.7})
    top_pm = program_made_top_level(tree)
    _add_check(checks, "top_level_program_made_groups_reported", True,
               {"warning": bool(top_pm), "count": len(top_pm), "nodes": top_pm[:20]})
    _add_check(checks, "semantic_rendered", (docs / "INDEX.md").is_file() and (run_dir / "catalog.json").is_file())
    return checks
