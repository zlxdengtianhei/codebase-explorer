"""Page-briefs pass: a short "How it works" section per page and the main flows on INDEX.md.

Off by default (``cbe generate --page-briefs``). A finished run explains every unit on
its own, so a mechanism spread over several units, the design idea behind a group and
the values that change its behavior are left for the reader to put together. This pass
gives the model, for each page, what the program already knows: the page's units with
their one-line summaries, the call chains among them and the calls that cross into and
out of the page (from the call graph), and the numbered source of the page's entry
units (called from other pages, or public entry points and configuration types that
nothing in the repository calls). The model only tells the story: what the part is
for in the terms engineers use, the flow across the units, and the key values and
conditions with line numbers. One more call writes the repository's main flows across
pages for INDEX.md from the page briefs.

The pass never changes grouping, pages or the stored unit explanations. Briefs live in
``host/briefs.json``; rendering prints them after the page plan is cut, so page
boundaries, anchors of units and URLs stay those of the run without the pass.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable

from cbe.deepen import _CITE, USE_KINDS, _numbered, is_test_path
from cbe.limits import (
    BRIEF_CALL_MAX_TOKENS,
    BRIEF_ENTRY_MAX_TOKENS,
    BRIEF_FIELD_LINE_MAX_TOKENS,
    BRIEF_FIELD_MAX_TOKENS,
    BRIEF_MAX_TOKENS,
    BRIEF_MIN_TOKENS,
    BRIEF_PAGE_SOURCE_MAX_TOKENS,
    BRIEF_SUMMARY_MAX_TOKENS,
    FLOW_ITEM_MAX_TOKENS,
    FLOW_ITEM_MIN_TOKENS,
    FLOWS_MAX_TOKENS,
    FLOWS_OVERVIEW_MAX_TOKENS,
    FLOWS_SNIPPET_MAX_TOKENS,
    LABEL_MAX_TOKENS,
    TOKENS_PER_NUMBERED_LINE,
    cut_sentence_tokens,
    truncate_tokens,
)
from cbe.token_budget import count_text_tokens

SCHEMA = "cbe-briefs/1"
#: What one page shows the model; one call packs small pages up to MAX_CALL_TOKENS.
MAX_ENTRIES = 3
MAX_ENTRY_TOKENS = BRIEF_ENTRY_MAX_TOKENS
MAX_PAGE_SOURCE_TOKENS = BRIEF_PAGE_SOURCE_MAX_TOKENS
MAX_UNIT_ROWS = 36
MAX_SUMMARY_TOKENS = BRIEF_SUMMARY_MAX_TOKENS
MAX_CROSS = 5
MAX_CHAINS = 5
CHAIN_DEPTH = 4
MAX_CALL_PAGES = 3
MAX_CALL_TOKENS = BRIEF_CALL_MAX_TOKENS
MIN_UNITS = 2
MAX_BRIEF_TOKENS = BRIEF_MAX_TOKENS
MIN_BRIEF_TOKENS = BRIEF_MIN_TOKENS
MAX_FLOW_PAGES = 120
MAX_FLOWS_TOKENS = FLOWS_MAX_TOKENS
ATTEMPTS = 2
LIMIT_PAUSE_SECONDS = 30.0
LIMIT_TRIES = 6

ENTRY_KINDS = ("function", "method", "class", "interface", "struct", "type", "enum", "group")
CLASS_KINDS = ("class", "interface", "struct", "type", "group")
_ENTRY_FILE = re.compile(r"(^|/)(cli|main|index|app|api|program|startup|server|__init__|__main__)"
                         r"(\.[a-z]+)?$|(^|/)(cli|api|commands?)/", re.IGNORECASE)
_CONFIG_NAME = re.compile(r"(config|configuration|settings|options|defaults|manager|registry|factory|provider|"
                          r"engine|builder|pipeline|validator|service)$", re.IGNORECASE)
#: A configuration-like type shows its field and constant lines (name, type, default), not its first lines.
_FIELD_LINE = re.compile(r"^\s{2,12}(?:(?:public|private|protected|internal|readonly|static|const|final|export|"
                         r"declare|override|required|virtual)\s+)*[A-Za-z_$][\w$<>\[\],? ]*\s*(?::|=|\{\s*get)")
MAX_FIELD_TOKENS = BRIEF_FIELD_MAX_TOKENS
_LINK = re.compile(r"\[\[([^\]\s]+)\]\]")


class BriefsError(ValueError):
    pass


def overlay_path(run_dir: Path) -> Path:
    return run_dir / "host" / "briefs.json"


def _short(name: str) -> str:
    return name.split(".")[-1]


def _lines(unit: dict) -> int:
    return sum(b - a + 1 for row in unit.get("ranges") or [] for a, b in row.get("lines") or [])


def page_units(catalog: dict) -> dict[str, list[str]]:
    """``{page root: [unit ids printed on that page]}`` from the catalog's page plan."""
    nodes = catalog.get("nodes") or {}
    units = catalog.get("units") or {}
    out: dict[str, list[str]] = {}
    for page in (catalog.get("pages") or {}).get("pages") or []:
        printed = [page["root"], *(page.get("members") or [])]
        out[page["root"]] = [uid for nid in printed for uid in (nodes.get(nid) or {}).get("unit_ids") or []
                             if uid in units]
    return out


def _owner(catalog: dict) -> dict[str, str]:
    owner = {sid: row.get("unit") for sid, row in (catalog.get("symbols") or {}).items()}
    for uid in catalog.get("units") or {}:
        owner.setdefault(uid, uid)
    return owner


def call_edges(catalog: dict) -> set[tuple[str, str]]:
    """Distinct (caller unit, callee unit) pairs of call, reference and extends edges."""
    owner = _owner(catalog)
    out: set[tuple[str, str]] = set()
    for edge in (catalog.get("edges") or {}).values():
        if edge.get("kind") not in USE_KINDS:
            continue
        source, target = owner.get(edge.get("source_symbol") or ""), owner.get(edge.get("target_symbol") or "")
        if source and target and source != target:
            out.add((source, target))
    return out


def _paths(unit: dict) -> list[str]:
    return [row["path"] for row in unit.get("ranges") or []]


def _is_test(unit: dict) -> bool:
    paths = _paths(unit)
    return not paths or all(is_test_path(p) for p in paths)


def _reach(start: str, nxt: dict[str, list[str]]) -> int:
    seen = {start}
    todo = [start]
    while todo:
        for kid in nxt.get(todo.pop(), []):
            if kid not in seen:
                seen.add(kid)
                todo.append(kid)
    return len(seen) - 1


def entries(catalog: dict, uids: list[str], page_of: dict[str, str],
            edges: set[tuple[str, str]]) -> list[str]:
    """The page's entry units, most telling first.

    A unit counts when units on other pages use it, when it is a configuration-like
    type, or when it is a public unit that nothing calls (an entry point, a command,
    an exported API: the call graph has no caller for those). Rank: used from other
    pages or configuration-like first; then how many units of the page it reaches
    through calls (the head of a mechanism), with a configuration name and an
    entry-like file (cli, main, index, api, ``__init__``) adding to it; then size.
    Test files never count; a unit of under 5 lines shows too little source. A page
    with no such unit shows its largest units."""
    units = catalog["units"]
    names = catalog.get("short_names") or {}
    inside = set(uids)
    users: dict[str, set[str]] = {}
    far: dict[str, set[str]] = {}
    nxt: dict[str, list[str]] = {}
    for source, target in sorted(edges):
        if target in units:
            users.setdefault(target, set()).add(source)
            if page_of.get(source) != page_of.get(target):
                far.setdefault(target, set()).add(source)
        if source in inside and target in inside:
            nxt.setdefault(source, []).append(target)
    ranked, spare = [], []
    for uid in uids:
        unit = units[uid]
        if _is_test(unit) or unit.get("kind") == "module_residual":
            continue
        name = _short(names.get(uid, uid.split("::")[-1]))
        public = not name.startswith("_")
        config = _is_config(unit, name)
        entry_file = any(_ENTRY_FILE.search(p) for p in _paths(unit))
        uncalled = not users.get(uid) and (public or entry_file) and unit.get("kind") in ENTRY_KINDS
        if _lines(unit) < 5:
            continue
        if not (far.get(uid) or config or uncalled or entry_file):
            spare.append(((0, _lines(unit)), uid))
            continue
        reach = _reach(uid, nxt)
        ranked.append(((reach + 3 * bool(far.get(uid)) + 3 * config + 3 * entry_file, _lines(unit)), uid))
    if not ranked:
        ranked = spare  # nothing enters the page: show its largest units
    ranked.sort(key=lambda row: (tuple(-int(x) for x in row[0]), row[1]))
    chosen: list[str] = []
    total = 0
    for _, uid in ranked:
        unit = units[uid]
        est_tokens = int(unit.get("tokens") or 0) or (_lines(unit) * TOKENS_PER_NUMBERED_LINE)
        cap = MAX_FIELD_TOKENS if _is_config(unit, names.get(uid, uid)) else MAX_ENTRY_TOKENS
        size = min(est_tokens, cap)
        if len(chosen) >= MAX_ENTRIES:
            break
        if chosen and total + size > MAX_PAGE_SOURCE_TOKENS:
            continue
        chosen.append(uid)
        total += size
    return chosen


def chains(uids: list[str], starts: list[str], edges: set[tuple[str, str]], names: dict) -> list[str]:
    """Call chains among ``uids`` (a page's units, tests left out by the caller), from its entry
    units, then from the units nobody among ``uids`` calls."""
    inside = set(uids)
    nxt: dict[str, list[str]] = {}
    called: set[str] = set()
    for source, target in sorted(edges):
        if source in inside and target in inside:
            nxt.setdefault(source, []).append(target)
            called.add(target)
    roots = [u for u in starts if u in nxt] + [u for u in uids if u in nxt and u not in called and u not in starts]
    out: list[str] = []
    seen: set[tuple[str, ...]] = set()

    def walk(path: list[str]) -> None:
        if len(out) >= MAX_CHAINS:
            return
        kids = [k for k in nxt.get(path[-1], []) if k not in path][:3]
        if not kids or len(path) >= CHAIN_DEPTH:
            key = tuple(path)
            if len(path) > 1 and key not in seen:
                seen.add(key)
                out.append(" -> ".join(f"`{_short(names.get(u, u))}`" for u in path))
            return
        for kid in kids:
            walk(path + [kid])
    for start in roots:
        walk([start])
    return out[:MAX_CHAINS]


def _summary(unit: dict) -> str:
    from cbe.records import summary_sentence

    text = " ".join(summary_sentence(unit).split())
    capped, _ = truncate_tokens(text, MAX_SUMMARY_TOKENS, ellipsis="…")
    return capped


def _is_config(unit: dict, name: str) -> bool:
    return bool(_CONFIG_NAME.search(_short(name).split("-")[0])) and unit.get("kind") in CLASS_KINDS


def _fields(source: str, pairs: list[list[int]], cap: int = MAX_FIELD_TOKENS) -> tuple[str, int, list[list[int]]]:
    """The field, property and constant lines of a configuration-like type, numbered within ``cap`` tokens."""
    rows = source.splitlines()
    out: list[str] = []
    shown: list[list[int]] = []
    used = 0
    for a, b in pairs:
        for n in range(a, min(b, len(rows)) + 1):
            line = rows[n - 1]
            if n == a or _FIELD_LINE.match(line):
                clipped, _ = truncate_tokens(line, BRIEF_FIELD_LINE_MAX_TOKENS)
                formatted = f"{n:>5}  {clipped}"
                cost = count_text_tokens(formatted) + (1 if out else 0)
                if out and used + cost > cap:
                    return "\n".join(out), used, shown
                out.append(formatted)
                used += cost
                shown.append([n, n])
    return "\n".join(out), used, shown


def page_brief_input(catalog: dict, root: str, uids: list[str], page_of: dict[str, str],
                     edges: set[tuple[str, str]], sources: dict[str, str]) -> dict[str, Any] | None:
    """What the model sees for one page, and the line ranges it may cite; ``None`` skips the page."""
    units = catalog["units"]
    nodes = catalog.get("nodes") or {}
    names = catalog.get("short_names") or {}
    real = [u for u in uids if not _is_test(units[u]) and units[u].get("kind") != "module_residual"]
    if len(real) < MIN_UNITS:
        return None
    picked = entries(catalog, uids, page_of, edges)
    titles = {r: (nodes.get(r) or {}).get("title") or r for r in set(page_of.values())}
    page = next((p for p in (catalog.get("pages") or {}).get("pages") or [] if p["root"] == root), {})
    groups = []
    for nid in [root, *(page.get("members") or [])]:
        node = nodes.get(nid) or {}
        cap = " ".join(str(node.get("capability") or "").split())
        groups.append(f"- {node.get('title') or nid}" + (f": {cap}" if cap else ""))
    rows = [f"- `{_short(names.get(u, u))}` ({units[u].get('kind')}, {_paths(units[u])[0]}): {_summary(units[u])}"
            for u in real[:MAX_UNIT_ROWS]]
    if len(real) > MAX_UNIT_ROWS:
        rows.append(f"- … {len(real) - MAX_UNIT_ROWS} more unit(s)")
    inside = set(uids)
    came: dict[str, list[str]] = {}
    went: dict[str, list[str]] = {}
    for source, target in sorted(edges):
        if target in inside and source not in inside and source in page_of and not _is_test(units.get(source) or {}):
            came.setdefault(page_of[source], []).append(f"`{_short(names.get(source, source))}` -> "
                                                        f"`{_short(names.get(target, target))}`")
        elif source in inside and target not in inside and target in page_of:
            went.setdefault(page_of[target], []).append(f"`{_short(names.get(source, source))}` -> "
                                                        f"`{_short(names.get(target, target))}`")

    def cross(found: dict[str, list[str]]) -> list[str]:
        best = sorted(found.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:MAX_CROSS]
        return [f"- {titles.get(p, p)}: " + ", ".join(sorted(set(v))[:3]) for p, v in best]
    blocks, shown, used_source = [], [], 0
    for uid in picked:
        remaining = MAX_PAGE_SOURCE_TOKENS - used_source
        if remaining <= 0:
            break
        config = _is_config(units[uid], names.get(uid, uid))
        for row in units[uid].get("ranges") or []:
            text, used, got = (_fields(sources.get(row["path"], ""), row.get("lines") or [],
                                       min(MAX_FIELD_TOKENS, remaining)) if config else
                               _numbered(sources.get(row["path"], ""), row.get("lines") or [],
                                         min(MAX_ENTRY_TOKENS, remaining)))
            if text:
                blocks.append(f"--- `{_short(names.get(uid, uid))}` in {row['path']}\n{text}")
                shown += [(row["path"], a, b) for a, b in got]
                used_source += used
            break
    return {"page": root, "title": (nodes.get(root) or {}).get("title") or root, "groups": groups,
            "units": rows, "came": cross(came), "went": cross(went),
            "chains": chains(real, picked, edges, names), "entries": picked,
            "source": "\n".join(blocks), "shown": shown,
            "known": sorted({_short(names.get(u, u)) for u in uids} | {_short(names.get(u, u)) for e in edges
                             for u in e if (e[0] in inside or e[1] in inside)})}


INSTRUCTIONS = """You are writing the "How it works" section of pages in the documentation of the
repository {repo}. Each page already explains its units one by one; a reader still has to put the
mechanism together. For each page below, write one section that a reader who never opens the
source can rely on:

1. What this part of the system is for, and the design approach it follows, named the way
   engineers usually call it (for example "plugin registry", "retry with backoff", "middleware
   chain", "observer", "lazy loading", "fallback chain") only when the units and source shown
   support that name.
2. The main flow across the units: where a call enters (name the entry unit and, when given, the
   page it comes from), what is called next and what is handed on, ending where control leaves for
   another page. Follow the call chains given; do not invent calls.
3. The key values and conditions that change behavior: defaults, limits, file names and paths,
   config keys and fields, fallbacks, the errors raised. Take them from the numbered source and
   cite each with its line number as (L123).

Rules: 3 to 6 sentences, at most {brief_tokens} tokens, plain prose; no lists, headings or code blocks. Keep
identifiers in backticks. Name only units, files and values that appear in what is shown for that
page. Do not invent line numbers.

Answer with one JSON object only:
{{"pages": [{{"page": "<the page id exactly as given>", "brief": "..."}}]}}
"""


def _page_prompt(item: dict) -> list[str]:
    parts = [f"=== page id: {item['page']}", f"title: {item['title']}", "groups on this page:", *item["groups"],
             "units on this page (name, kind, file: summary):", *item["units"]]
    if item["came"]:
        parts += ["called from other pages:", *item["came"]]
    if item["went"]:
        parts += ["hands off to other pages:", *item["went"]]
    if item["chains"]:
        parts += ["call chains inside this page (from the call graph):", *(f"- {c}" for c in item["chains"])]
    if item["source"]:
        parts += ["source of the entry units (line numbers on the left):", item["source"]]
    return parts + [""]


def prompt(repo: str, batch: dict) -> str:
    parts = [INSTRUCTIONS.format(repo=repo, brief_tokens=MAX_BRIEF_TOKENS)]
    for item in batch["pages"]:
        parts += _page_prompt(item)
    return "\n".join(parts)


def batches(items: list[dict]) -> list[dict]:
    """Pages packed into calls in page-plan order, at most MAX_CALL_PAGES and MAX_CALL_TOKENS a call."""
    out: list[dict] = []
    current: list[dict] = []
    size = 0
    for item in items:
        n = count_text_tokens("\n".join(_page_prompt(item)))
        if current and (len(current) >= MAX_CALL_PAGES or size + n > MAX_CALL_TOKENS):
            out.append({"pages": current})
            current, size = [], 0
        current.append(item)
        size += n
    if current:
        out.append({"pages": current})
    return out


def _clean_cites(text: str, shown: list[tuple[str, int, int]]) -> tuple[str, int]:
    dropped = 0

    def keep(match: re.Match) -> str:
        nonlocal dropped
        lo = int(match.group(1))
        hi = int(match.group(2) or lo)
        if any(a <= lo <= b and a <= hi <= b for _, a, b in shown):
            return match.group(0)
        dropped += 1
        return ""
    return _CITE.sub(keep, text), dropped


def _cut(text: str, cap: int) -> str:
    return cut_sentence_tokens(text, cap)


def unknown_names(text: str, known: list[str]) -> list[str]:
    """Backticked names in a brief that are not a unit or partner of that page (a grounding signal)."""
    names = set(known)
    out = []
    for token in re.findall(r"`([^`]{2,80})`", text):
        bare = re.sub(r"\(.*$", "", token).strip()
        leaf = _short(bare.split("::")[-1]) if bare else bare
        if bare and leaf not in names and bare not in names and "/" not in bare and "." not in bare:
            out.append(bare)
    return out


def check(value: Any, batch: dict) -> tuple[dict[str, dict], list[str]]:
    """Accept one brief per asked page; drop citations outside the shown lines."""
    rows = value.get("pages") if isinstance(value, dict) else None
    asked = {item["page"]: item for item in batch["pages"]}
    got: dict[str, dict] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("page") not in asked or row["page"] in got:
            continue
        text = " ".join(str(row.get("brief") or "").split())
        if count_text_tokens(text) < MIN_BRIEF_TOKENS:
            continue
        item = asked[row["page"]]
        text, dropped = _clean_cites(text, item["shown"])
        text = _cut(text, MAX_BRIEF_TOKENS)
        got[row["page"]] = {"brief": text, "dropped_cites": dropped,
                            "unknown_names": unknown_names(text, item["known"]), "entries": item["entries"]}
    return got, [p for p in asked if p not in got]


FLOWS_INSTRUCTIONS = """You are writing the "Main flows" section of the entry page of the documentation of
the repository {repo}. Below are its pages, each with the first sentences of its "How it works"
section, and the pages that call each other most. Write 3 to 6 main flows of the system: for each,
a short name and 1 to 3 sentences that follow the flow from page to page (for example: a command
enters on one page, the pipeline runs on the next, results are stored by a third). Refer to a page
only as [[page-id]] with an id exactly as given; name the approach the way engineers usually call
it when the briefs support it. At most {flow_tokens} tokens per flow; use only what is shown.

Answer with one JSON object only:
{{"flows": [{{"name": "...", "text": "..."}}]}}
"""


def flows_prompt(repo: str, catalog: dict, briefs: dict[str, dict], page_of: dict[str, str],
                 edges: set[tuple[str, str]], overview: str) -> str:
    nodes = catalog.get("nodes") or {}
    parts = [FLOWS_INSTRUCTIONS.format(repo=repo, flow_tokens=FLOW_ITEM_MAX_TOKENS)]
    if overview:
        ov_text, _ = truncate_tokens(" ".join(overview.split()), FLOWS_OVERVIEW_MAX_TOKENS)
        parts += ["repository overview:", ov_text, ""]
    parts.append("pages (id: title: how it works, first sentences):")
    for root, row in list(briefs.items())[:MAX_FLOW_PAGES]:
        text = row["brief"]
        first = text[: text.find(". ", text.find(". ") + 2) + 1] or text
        snippet, _ = truncate_tokens(first, FLOWS_SNIPPET_MAX_TOKENS)
        parts.append(f"- {root}: {(nodes.get(root) or {}).get('title') or root}: {snippet}")
    counts: dict[tuple[str, str], int] = {}
    for source, target in edges:
        a, b = page_of.get(source), page_of.get(target)
        if a and b and a != b:
            counts[(a, b)] = counts.get((a, b), 0) + 1
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:30]
    if top:
        parts += ["", "pages that call each other most (caller page -> called page: unit pairs):",
                  *(f"- {a} -> {b}: {n}" for (a, b), n in top)]
    return "\n".join(parts) + "\n"


def check_flows(value: Any, pages: set[str]) -> tuple[list[dict], int]:
    """Keep well-formed flows; a [[page-id]] that is not a page is dropped (counted)."""
    rows = value.get("flows") if isinstance(value, dict) else None
    out: list[dict] = []
    bad = 0
    total = 0
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        name, _ = truncate_tokens(" ".join(str(row.get("name") or "").split()), LABEL_MAX_TOKENS)
        name = name.strip()
        text = " ".join(str(row.get("text") or "").split())

        def keep(match: re.Match) -> str:
            nonlocal bad
            if match.group(1) in pages:
                return match.group(0)
            bad += 1
            return ""
        text = _LINK.sub(keep, text)
        if not name or count_text_tokens(text) < FLOW_ITEM_MIN_TOKENS:
            continue
        text = _cut(text, FLOW_ITEM_MAX_TOKENS)
        t_len = count_text_tokens(text)
        if total + t_len > MAX_FLOWS_TOKENS:
            break
        total += t_len
        out.append({"name": name, "text": text})
    return out[:6], bad


def load(run_dir: Path) -> dict[str, Any] | None:
    path = overlay_path(run_dir)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if data.get("schema") == SCHEMA else None


def briefs(run_dir: Path) -> dict[str, str]:
    """``{page root: brief}`` to print on the pages (empty without the pass)."""
    data = load(run_dir) or {}
    return {root: row["brief"] for root, row in (data.get("pages") or {}).items()
            if isinstance(row, dict) and isinstance(row.get("brief"), str)}


def flows_markdown(run_dir: Path, title_of: Callable[[str], str], href_of: Callable[[str], str],
                   known: set[str] | None = None) -> str:
    """The INDEX.md "Main flows" section, or ``""`` without the pass. A ``[[page]]`` outside
    ``known`` prints as plain text, so a page that is gone leaves no dead link."""
    data = load(run_dir) or {}
    rows = data.get("flows") or []
    if not rows:
        return ""
    lines = ["## Main flows", ""]
    for row in rows:
        text = _LINK.sub(lambda m: (f"[{title_of(m.group(1))}]({href_of(m.group(1))})"
                                    if known is None or m.group(1) in known else title_of(m.group(1))), row["text"])
        lines.append(f"- **{row['name']}.** {text}")
    return "\n".join(lines) + "\n"


def _overview(run_dir: Path) -> str:
    from cbe.run_records import read_accepted

    value = read_accepted(run_dir, "overview")
    return str((value or {}).get("overview") or "") if isinstance(value, dict) else ""


def run(run_dir: Path, *, invoke: Callable[..., Any], model: str, config: Path, timeout: int,
        overrides: dict[str, Any] | None, jobs: int = 4) -> dict[str, Any]:
    """Build the page inputs, ask, check and store; then ask once for the main flows.

    Pages already briefed in an earlier pass are kept; a page whose answer fails twice
    has no brief."""
    from cbe.records import frozen_sources

    catalog_path = run_dir / "catalog.json"
    if not catalog_path.is_file():
        raise BriefsError("page briefs need a rendered run (catalog.json is missing)")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    if (catalog.get("pages") or {}).get("mode") == "wide":
        raise BriefsError("page briefs are printed on budget or group pages; this run uses --pages wide")
    context = json.loads((run_dir / "context.json").read_text(encoding="utf-8"))
    by_page = page_units(catalog)
    page_of = {uid: root for root, uids in by_page.items() for uid in uids}
    edges = call_edges(catalog)
    picked = {root: entries(catalog, uids, page_of, edges) for root, uids in by_page.items()}
    paths = sorted({row["path"] for uids in picked.values() for uid in uids
                    for row in catalog["units"][uid].get("ranges") or []})
    sources = frozen_sources(context, paths)
    items = [item for root, uids in by_page.items()
             if (item := page_brief_input(catalog, root, uids, page_of, edges, sources)) is not None]
    previous = load(run_dir) or {}
    done = {root: row for root, row in (previous.get("pages") or {}).items() if root in by_page}
    plan = batches([item for item in items if item["page"] not in done])
    first = previous.get("next_batch", 1)
    for i, batch in enumerate(plan):
        batch["task"] = f"briefs_{first + i}"
    state = json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))
    repo = Path(state.get("repo") or run_dir).name
    csv_path = run_dir / "calls.csv"
    log: list[dict] = list(previous.get("batches") or [])
    pages = dict(done)

    def ask(task: str, attempt: int, text: str) -> Any:
        return invoke(task=task, attempt=attempt, prompt=text, run_dir=run_dir, model=model, config=config,
                      timeout=timeout, csv_path=csv_path, overrides=overrides)

    queue = [(batch, 1) for batch in plan]
    limit_tries = 0
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        active: dict[Any, tuple[dict, int]] = {}
        while queue or active:
            while queue and len(active) < jobs:
                batch, attempt = queue.pop(0)
                active[pool.submit(ask, batch["task"], attempt, prompt(repo, batch))] = (batch, attempt)
            finished, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in finished:
                batch, attempt = active.pop(future)
                try:
                    completion = future.result()
                except Exception as exc:  # noqa: BLE001 - one broken call must not stop the pass
                    log.append({"task": batch["task"], "attempt": attempt, "error": f"driver_error:{exc}"})
                    continue
                if completion.error == "provider_limit" and limit_tries < LIMIT_TRIES:
                    limit_tries += 1
                    time.sleep(LIMIT_PAUSE_SECONDS)
                    queue.append((batch, attempt))
                    continue
                got, missing = ({}, [p["page"] for p in batch["pages"]]) if completion.error \
                    else check(completion.value, batch)
                for root, row in got.items():
                    pages[root] = {**row, "task": batch["task"]}
                log.append({"task": batch["task"], "attempt": attempt, "pages": len(batch["pages"]),
                            "accepted": len(got), "error": completion.error, "usage": completion.usage})
                if missing and attempt < ATTEMPTS:
                    retry = {**batch, "pages": [p for p in batch["pages"] if p["page"] in missing]}
                    queue.append((retry, attempt + 1))
    order = {root: i for i, root in enumerate(by_page)}
    pages = dict(sorted(pages.items(), key=lambda kv: order.get(kv[0], len(order))))
    flows = previous.get("flows") or []
    bad_links = previous.get("flow_bad_links", 0)
    if pages and not flows:
        overview = _overview(run_dir)
        text = flows_prompt(repo, catalog, pages, page_of, edges, overview)
        for attempt in range(1, ATTEMPTS + 1):
            completion = ask("briefs_flows", attempt, text)
            log.append({"task": "briefs_flows", "attempt": attempt, "error": completion.error,
                        "usage": completion.usage})
            if not completion.error:
                flows, bad_links = check_flows(completion.value, set(by_page))
                if flows:
                    break
    data = {"schema": SCHEMA, "model": model, "pages_total": len(by_page), "pages_asked": len(items),
            "pages": pages, "flows": flows, "flow_bad_links": bad_links, "batches": log,
            "next_batch": first + len(plan),
            "dropped_cites": sum(row.get("dropped_cites", 0) for row in pages.values()),
            "unknown_names": sum(len(row.get("unknown_names") or []) for row in pages.values())}
    path = overlay_path(run_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"pages": len(by_page), "asked": len(items), "briefed": len(pages), "flows": len(flows),
            "calls": len(log) - len(previous.get("batches") or []), "path": str(path)}
