"""Which units call which, and which units a reader enters a page by: what the program knows from
the call graph before a model writes a page's overview (``group_overview``)."""

from __future__ import annotations

import re

from cbe.limits import ENTRY_MAX_TOKENS, ENTRY_FIELDS_MAX_TOKENS, ENTRY_PAGE_MAX_TOKENS, TOKENS_PER_NUMBERED_LINE
from cbe.tested import is_test_path

USE_KINDS = ("call", "references", "extends")
_DEMO_DIR = re.compile(r"(?i)^(benchmarks?|examples?|samples?|demos?)$")
MAX_ENTRIES = 3
ENTRY_KINDS = ("function", "method", "class", "interface", "struct", "type", "enum", "group")
CLASS_KINDS = ("class", "interface", "struct", "type", "group")
_ENTRY_FILE = re.compile(r"(^|/)(cli|main|index|app|api|program|startup|server|__init__|__main__)"
                         r"(\.[a-z]+)?$|(^|/)(cli|api|commands?)/", re.IGNORECASE)
_CONFIG_NAME = re.compile(r"(config|configuration|settings|options|defaults|manager|registry|factory|provider|"
                          r"engine|builder|pipeline|validator|service)$", re.IGNORECASE)


def _short(name: str) -> str:
    return name.split(".")[-1]


def _lines(unit: dict) -> int:
    return sum(b - a + 1 for row in unit.get("ranges") or [] for a, b in row.get("lines") or [])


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


def is_side_path(path: str) -> bool:
    """Test, example or benchmark code: not what a reader of the product comes for."""
    return is_test_path(path) or any(_DEMO_DIR.search(part) for part in path.split("/")[:-1])


def is_side_unit(unit: dict) -> bool:
    """Only test, example or benchmark code, or no code at all."""
    paths = _paths(unit)
    return not paths or all(is_side_path(p) for p in paths)


def _is_config(unit: dict, name: str) -> bool:
    return bool(_CONFIG_NAME.search(_short(name).split("-")[0])) and unit.get("kind") in CLASS_KINDS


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
        if is_side_unit(unit) or unit.get("kind") == "module_residual":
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
        cap = ENTRY_FIELDS_MAX_TOKENS if _is_config(unit, names.get(uid, uid)) else ENTRY_MAX_TOKENS
        size = min(est_tokens, cap)
        if len(chosen) >= MAX_ENTRIES:
            break
        if chosen and total + size > ENTRY_PAGE_MAX_TOKENS:
            continue
        chosen.append(uid)
        total += size
    return chosen
