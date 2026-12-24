"""Who uses each unit, what it uses and which tests reach it: one data file beside the pages.

The pages do not hold any of it, only an empty panel under each unit that reads this file when it is opened. A new
caller elsewhere therefore changes this file and not the page of the code it calls."""
from __future__ import annotations

from typing import Any

from cbe import docs
from cbe.records import edge_lines, edge_use
from cbe.site.plan import unit_path
from cbe.tested import is_test_path

DATA_FILE = "relations-data.js"
USES = ("call", "type", "import")


def _owner(catalog: dict[str, Any], sid: str) -> str:
    """The unit that explains a symbol, or the symbol itself when no unit does."""
    return sid if sid in (catalog.get("units") or {}) else ((catalog.get("symbol_index") or {}).get(sid) or {}).get("unit") or sid


def unit_links(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """The resolved links of the catalogue between two different units, or from code without a page to a unit."""
    units, links = catalog.get("units") or {}, []
    for edge in (catalog.get("edges") or {}).values():
        source, target = (_owner(catalog, edge.get(end) or "") for end in ("source_symbol", "target_symbol"))
        source = source or str(edge.get("source"))
        whole = {units.get(source, {}).get("piece_of"), units.get(target, {}).get("piece_of")} - {None}
        if (edge.get("status") == "resolved" and edge_use(edge) in USES and target and source != target
                and not {source, target} & whole):  # a piece that uses its own unit is no link between units
            links.append({"source": source, "target": target, "use": edge_use(edge), "lines": edge_lines(edge),
                          "path": edge.get("path") or source.split("::", 1)[0], "verification": edge.get("verification")})
    return links


def _name(catalog: dict[str, Any], sid: str) -> str:
    """The name on the pages; for code without a page, its own name or, outside any function or class, ``module code``."""
    parts = sid.split("::")
    return (catalog.get("short_names") or {}).get(sid) or (
        parts[2] if len(parts) > 2 and not parts[1].startswith("module") else "module code")


def relation_data(catalog: dict[str, Any], links: list[dict[str, Any]], placed: dict[str, str]) -> dict[str, Any]:
    """``places``: name, file and address on the site (empty for code without a page). ``units``, by anchor: ``in`` and
    ``out`` rows of [place, use, lines, 1 if a link was made by name only], and ``tests`` rows of [place, lines, the same].
    There is one row for each other unit and use, with the lines of all links between the two; the lines of ``out`` are
    lines of the unit itself. An import is a link by name for everybody, so no row says it."""
    known = catalog.get("units") or {}
    places: dict[str, int] = {}
    units: dict[str, dict[str, dict[tuple, list]]] = {}

    def path_of(sid: str) -> str:
        return unit_path(sid, known[sid]) if sid in known else sid.split("::", 1)[0]

    def place(sid: str) -> int:
        return places.setdefault(sid, len(places))

    def add(uid: str, kind: str, key: tuple, lines: list[int], by_name: bool) -> None:
        if uid in placed:
            row = units.setdefault(docs.anchor(uid), {"in": {}, "out": {}, "tests": {}})[kind].setdefault(key, [[], 0])
            row[:] = sorted({*row[0], *lines}), max(row[1], int(by_name))

    reached = set()
    for link in links:
        source, target, use = link["source"], link["target"], link["use"]
        by_name = link["verification"] == "name" and use != "import"
        if is_test_path(link["path"]) and not is_test_path(path_of(target)):
            if use != "import":
                reached.add((target, source))
                add(target, "tests", (place(source),), link["lines"], by_name)
        else:
            add(target, "in", (place(source), use), link["lines"], by_name)
        if target in placed:
            add(source, "out", (place(target), use), link["lines"], by_name)
    for sid, rows in sorted((catalog.get("tested_by") or {}).items()):
        uid = _owner(catalog, sid)
        for row in rows:
            if (uid, test := _owner(catalog, row["test"])) not in reached:  # a test that only names it
                reached.add((uid, test))
                add(uid, "tests", (place(test),), [], row["by"] == "name")
    order = {use: n for n, use in enumerate(USES)}
    keys = list(places)
    return {"places": [[_name(catalog, sid), path_of(sid), placed.get(sid, "")] for sid in keys],
            "units": {anchor: {kind: [[*key, *rest] for key, rest in sorted(
                found.items(), key=lambda item: (*(order[use] for use in item[0][1:]), keys[item[0][0]]))]
                for kind, found in row.items()} for anchor, row in units.items()}}
