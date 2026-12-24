"""``cbe query --brief``: what a reader needs before changing one symbol, on one short card.

The full text of ``cbe query`` prints one line for each edge, and most of them are calls from tests. Here
the same record is grouped by file: where the symbol is, what it does, who calls it in production code,
what it calls, which tests reach it, and its code. Every list has a limit, and every cut says how much
it leaves out and how to get it."""
from __future__ import annotations

from typing import Any, Iterable

from cbe.catalog_query import also_lines, format_ranges, link_check, query_text
from cbe.records import edge_lines, edge_use
from cbe.tested import is_test_path

CALLER_FILES, CALLERS_PER_FILE, SITES_PER_CALLER = 12, 4, 4
CALLEES = 12
TEST_FILES, TESTS_PER_FILE = 6, 2
IMPORTERS = 4
CODE_LINES = 60


def _some(items: list[str], shown: int, joint: str = "; ") -> str:
    return joint.join(items[:shown]) + (f"{joint}… {len(items) - shown} more" if len(items) > shown else "")


def _by_file(edges: Iterable[dict], doubtful: set[str]) -> dict[str, dict[str, set[int]]]:
    """``{file: {caller: its line numbers}}``, the file with most calls first."""
    files: dict[str, dict[str, set[int]]] = {}
    for edge in edges:
        name = str(edge.get("source_name") or edge.get("source"))
        name += "" if edge.get("status") in (None, "resolved") else f" [{edge['status']}]"
        name += "?" if edge["id"] in doubtful else ""
        files.setdefault(edge.get("path") or "?", {}).setdefault(name, set()).update(edge_lines(edge) or [0])
    return dict(sorted(files.items(), key=lambda row: (-sum(map(len, row[1].values())), row[0])))


def _users(title: str, edges: list[dict], doubtful: set[str]) -> list[str]:
    files = _by_file(edges, doubtful)
    lines = [f"{title} {sum(len(at) for names in files.values() for at in names.values())} place(s) in {len(files)} file(s):"]
    for path, names in list(files.items())[:CALLER_FILES]:
        said = [f"{name} {_some([f'L{line}' for line in sorted(at) if line], SITES_PER_CALLER, ',')}".rstrip()
                for name, at in names.items()]
        more = f"; +{len(said) - CALLERS_PER_FILE} more" if len(said) > CALLERS_PER_FILE else ""
        lines.append(f"  {path}: {'; '.join(said[:CALLERS_PER_FILE])}{more}")
    if len(files) > CALLER_FILES:
        rest = sum(len(at) for names in list(files.values())[CALLER_FILES:] for at in names.values())
        lines.append(f"  … {len(files) - CALLER_FILES} more file(s), {rest} place(s)")
    return lines


def _callers(edges: list[dict], graph: bool, doubtful: set[str]) -> list[str]:
    """Who calls the symbol, then who names it as a type, a base or a value, then who only imports it."""
    uses: dict[str, list[dict]] = {}
    for edge in edges:
        uses.setdefault(edge_use(edge), []).append(edge)
    calls, types = uses.get("call", []), uses.get("type", [])
    lines = _users("called from", calls, doubtful) if calls else [
        "called from: no caller found" if graph else "called from: not known, this map was made without a code graph"]
    lines += _users("used as type/base or value in", types, doubtful) if types else []
    only = sorted({edge.get("path") or "?" for edge in uses.get("import", [])} - {edge.get("path") or "?" for edge in calls + types})
    return lines + ([f"imported in {len(only)} more file(s): {_some(only, IMPORTERS)}"] if only else [])


def _callees(edges: list[dict], doubtful: set[str]) -> list[str]:
    names: dict[str, dict[str, None]] = {"call": {}, "type": {}}
    for edge in edges:
        if (use := edge_use(edge)) in names:
            said = (str(edge.get("target_symbol") or edge.get("target")) if edge.get("status") in (None, "resolved")
                    else f"{edge.get('target_name') or edge.get('target')} [{edge['status']}]")
            names[use][said + ("?" if edge["id"] in doubtful else "")] = None
    calls, types = list(names["call"]), list(names["type"])
    lines = [f"calls {len(calls)}: {_some(calls, CALLEES)}" if calls else "calls: nothing the graph resolved"]
    return lines + ([f"uses type/base or value {len(types)}: {_some(types, CALLEES)}"] if types else [])


def _tests(record: dict[str, Any], calls: list[dict]) -> str:
    """The tests of the index, and the callers in test files it does not name (a map made without it has only these)."""
    files: dict[str, list[str]] = {}
    for row in record.get("tested_by") or []:
        path, *rest = row["test"].split("::")
        files.setdefault(path, []).append(rest[1] if len(rest) > 1 else path)
    indexed = set(files)
    for edge in calls:
        if edge["path"] not in indexed:
            files.setdefault(edge["path"], []).append(str(edge.get("source_name")))
    named = {path: list(dict.fromkeys(names)) for path, names in sorted(files.items())}
    if not named:
        return "tests: none found"
    said = [f"{path} ({', '.join(names[:TESTS_PER_FILE])}{f', +{len(names) - TESTS_PER_FILE}' if len(names) > TESTS_PER_FILE else ''})"
            for path, names in named.items()]
    more = f"; … {len(said) - TEST_FILES} more file(s)" if len(said) > TEST_FILES else ""
    return f"tests {sum(map(len, named.values()))} in {len(said)} file(s): {'; '.join(said[:TEST_FILES])}{more}"


def _notes(record: dict[str, Any]) -> list[str]:
    """What the explanation leaves open or gets wrong: a reader must see it before trusting the card."""
    lines = [f"check: names {', '.join(record['ungrounded'])}, not found in this unit's source"] if record.get("ungrounded") else []
    lines += [f"{extra.get('topic')}: {str(extra.get('note', '')).strip()}" if isinstance(extra, dict) else str(extra)
              for extra in record.get("extras") or []]
    lines += [f"uncertain: {item}" for item in record.get("uncertainties") or []]
    lines += [f"fact_drift: {drift.get('reason')}" for drift in (record.get("fact_check") or {}).get("drifted_facts") or []]
    return lines + ([f"notice: {record['notice']}"] if record.get("notice") else [])


def brief_text(record: dict[str, Any]) -> str:
    """The card of a unit or symbol. A file or a tree node has no callers of its own: its full text is printed."""
    if "::" not in record["id"] and not record["id"].startswith("grp:"):
        return query_text(record)
    said = (record.get("explain") or record.get("summary") or record.get("reason") or "").strip()
    incoming = [edge for edge in record.get("incoming") or [] if edge.get("kind") != "contains"]
    used = [edge for edge in incoming if edge.get("kind") != "import"]
    from_tests = [edge for edge in used if is_test_path(edge.get("path") or "")]
    outgoing = record.get("outgoing") or []
    checked, doubtful = link_check([*incoming, *outgoing])
    callers, graph = [edge for edge in incoming if not is_test_path(edge.get("path") or "")], record.get("graph_state") != "absent"
    links = [*_callers(callers, graph, doubtful), *_callees(outgoing, doubtful)]
    if doubtful and links == [*_callers(callers, graph, set()), *_callees(outgoing, set())]:  # no ? is on the card
        checked = f"links: checked by type, except {len(doubtful)} cut here or from tests"
    lists = [*links, _tests(record, from_tests), *([checked] if checked else [])]
    if record.get("tests"):
        lists.append(f"tests these: {_some([row['id'] for row in record['tests']], CALLEES)}")
    code = "\n".join(piece.get("numbered_text") or "" for piece in record.get("live_source") or []).splitlines()
    kept = code[:CODE_LINES + 1]  # the first line names the place
    lines = [f"{record['id']} | {format_ranges(record.get('live_ranges') or record.get('ranges') or [])}",
             *([said] if said else []), *_notes(record), *lists, *also_lines(record), *kept]
    if len(code) > len(kept):
        lines.append(f"… {len(code) - len(kept)} more lines: cbe source --id {record['id']}")
    if not code:
        docs_only = (record.get("snapshot_meta") or {}).get("mode") == "docs_only"
        lines.append(f"source: not {'read (--docs-only)' if docs_only else 'in this directory'}")
    if any("… " in line or ", +" in line or "; +" in line for line in lists):
        lines.append(f"cbe query {record['id']} --full lists everything that is cut here.")
    return "\n".join(lines) + "\n"
