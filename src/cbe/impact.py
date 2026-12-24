"""Who directly uses the code that changed since a map was made: the list ``cbe stale`` prints for its reader.

The users come from the graph the run froze, so nothing is analyzed again and no model is asked. They are not
stale: their own code is the same, and an explanation seldom speaks of the code it uses. But whoever changed a
function has to look at them."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from cbe.graph_backends.canonical_key import strip_comments_and_whitespace
from cbe.records import SourceOwnership, edge_lines, edge_use, frozen_sources
from cbe.tested import is_test_path

SYMBOLS_SHOWN, USERS_SHOWN = 20, 8
#: The lists of one changed symbol, and what the text calls them.
LISTS = {"called_from": "called from", "used_as_type": "used as type/base or value in", "imported_in": "imported in",
         "tests": "tests"}


def _place(key: str) -> tuple[str, ...]:
    """Path, qualified name and what tells namesakes apart: two parsers can give one symbol different kinds."""
    path, _, *rest = key.split("::")
    return path, *rest


def _statements(text: str, language: str) -> list[str]:
    """The lines without comments and blank lines, as ``cbe.delta`` sees them."""
    return [line for raw in text.splitlines() if (line := strip_comments_and_whitespace(raw, language))]


def _changed_values(nodes: dict[str, dict], old: dict[str, str], new: dict[str, str]) -> set[str]:
    """Constants, fields and other values whose statement is no longer in the file: the comparison of a changed
    file (``cbe.delta``) knows functions and classes and sees these only as a change of the module or class."""
    count: dict[tuple[str, bool, tuple], int] = {}
    found = set()
    for nid, node in nodes.items():
        path, language = node.get("path"), str(node.get("language") or "")
        if node.get("kind") not in ("variable", "type") or path not in old:
            continue
        own = tuple(_statements("\n".join(old[path].splitlines()[node["start_line"] - 1:node["end_line"]]), language))
        for is_new, texts in ((False, old), (True, new)):
            if own and (path, is_new, own) not in count:
                rows = _statements(texts.get(path, ""), language)
                count[path, is_new, own] = sum(tuple(rows[i:i + len(own)]) == own for i in range(len(rows)))
        if own and count[path, True, own] < count[path, False, own]:
            found.add(nid)
    return found


def _changed(nodes: dict[str, dict], delta: dict[str, Any], old: dict[str, str], new: dict[str, str]) -> dict[str, list[str]]:
    """The nodes of the graph that stand for changed or removed symbols, and what changed. A module is left out:
    everything that imports the file would be its user."""
    reasons = {_place(row["canonical_key"]): [why for why in row["reasons"] if why in ("signature", "body")]
               for row in delta.get("modified") or []}
    reasons.update({_place(key): ["removed"] for key in delta.get("removed") or [] if "::" in key})
    values = _changed_values(nodes, old, new)
    return {nid: why for nid, node in nodes.items() if node.get("kind") != "module" and nid.count("::") >= 2
            if (why := reasons.get(_place(nid)) or (["value"] if nid in values else []))}


def users_of_changed(context: dict[str, Any], catalog: dict[str, Any], delta: dict[str, Any] | None,
                     old: dict[str, str], new: dict[str, str]) -> list[dict[str, Any]]:
    """One row for each changed symbol that something uses: who calls it, who names it as a type, base or value, who
    imports it and which tests reach it, each with lines, page and whether the link was checked by type."""
    if not (graph := context.get("graph")) or not delta:
        return []
    nodes = {node["id"]: node for node in graph.get("nodes") or []}
    changed = _changed(nodes, delta, old, new)
    edges = [edge for edge in graph.get("edges") or [] if edge.get("target") in changed and edge.get("source") in nodes
             and edge_use(edge) in {"call", "type", "import"} and edge["source"] != edge["target"]]
    paths = {edge.get("path") or nodes[edge["source"]]["path"] for edge in edges}
    chunks = [chunk for chunk in context.get("chunks") or [] if chunk["path"] in paths]
    index, units = catalog.get("symbol_index") or {}, catalog.get("units") or {}
    ownership = SourceOwnership(frozen_sources(context, sorted(paths)), chunks, {chunk["id"] for chunk in chunks})
    lists: dict[str, dict[str, dict[tuple, dict]]] = defaultdict(lambda: defaultdict(dict))

    def add(target: str, name: str, user: str, path: str, relation: str, checked: str | None, lines: list[int]) -> None:
        unit = (index.get(user) or {}).get("unit") or (user if user in units else None)
        row = lists[target][name].setdefault((user, relation), {
            "id": user, "path": path, "relation": relation, "lines": [], "verification": checked,
            "page": (units.get(unit) or {}).get("page")})
        row["lines"] = sorted({*row["lines"], *lines})
        row["verification"] = "name" if "name" in (checked, row["verification"]) else checked

    for edge in edges:
        node, use = nodes[edge["source"]], edge_use(edge)
        path = edge.get("path") or node["path"]
        name = "tests" if is_test_path(path) else {"call": "called_from", "type": "used_as_type", "import": "imported_in"}[use]
        for line in edge_lines(edge) or [None]:
            user = ownership.at(path, line or node.get("start_line")) or node["id"]
            add(edge["target"], name, user, path, edge.get("relation") or edge["kind"], edge.get("verification"),
                [line] if line else [])
    places = {_place(nid): nid for nid in changed}
    for sid, rows in (catalog.get("tested_by") or {}).items():
        if target := places.get(_place(sid)):
            for row in rows:
                if not any(user == row["test"] for user, _ in lists[target]["tests"]):
                    add(target, "tests", row["test"], row["test"].split("::", 1)[0], row["by"], "name", [])
    return [{"symbol": nid, "change": changed[nid],
             **{name: sorted(lists[nid][name].values(), key=lambda row: (row["path"], row["lines"], row["id"])) for name in LISTS}}
            for nid in sorted(lists) if any(lists[nid].values())]


def _user(row: dict[str, Any], mixed: bool) -> str:
    said = row["id"] + (" " + ",".join(f"L{line}" for line in row["lines"]) if row["lines"] else "")
    said += " ?" if mixed and row["verification"] == "name" else ""
    return said + (f" (docs/{row['page']})" if row["page"] else "")


def lines(report: dict[str, Any]) -> list[str]:
    """What ``cbe stale`` prints of it, after everything that is stale."""
    rows = report.get("possibly_affected") or []
    if not rows:
        return [] if report.get("users_known", True) else [
            "direct users of the changed code: not known, this map was made without a code graph"]
    states = {user["verification"] for row in rows for name in LISTS for user in row[name]}
    out = [f"directly used by (possibly affected, not counted as stale): {len(rows)} changed symbol(s) have users"
           + ("; ? marks a link found by name, not checked by type" if {"typed", "name"} <= states else "")]
    for row in rows[:SYMBOLS_SHOWN]:
        out.append(f"  {row['symbol']} ({', '.join(row['change'])})")
        for name, title in LISTS.items():
            if users := row[name]:
                more = f"; … {len(users) - USERS_SHOWN} more" if len(users) > USERS_SHOWN else ""
                out.append(f"    {title} {len(users)}: "
                           + "; ".join(_user(user, "typed" in states) for user in users[:USERS_SHOWN]) + more)
    if len(rows) > SYMBOLS_SHOWN or any(len(row[name]) > USERS_SHOWN for row in rows for name in LISTS):
        out.append("  (--json lists every changed symbol and every user)")
    return out
