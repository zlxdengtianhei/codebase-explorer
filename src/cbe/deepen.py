"""Explain-depth pass: rewrite the explanations of a run's key units, deeper.

Off by default (``cbe generate --explain-depth``). A finished run gives every unit
one or two sentences, so a central function reads like a leaf helper: its values,
conditions and partners are left for the reader to dig out. This pass picks the
key units (most used from other units, then public), shows the model each one's
numbered source with its callers and callees, and asks for what it does and why
it exists, its key values and conditions with line numbers, and how it works with
the named partners.

The pass never changes grouping or the stored answers. Rewrites live in
``host/deepen.json``; rendering applies them after the pages are cut, so page
boundaries, anchors and URLs stay those of the run without the pass.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable

from cbe.limits import (
    DEEPEN_BATCH_MAX_TOKENS,
    DEEPEN_EXPLAIN_MAX_TOKENS,
    DEEPEN_EXPLAIN_MIN_TOKENS,
    DEEPEN_SUMMARY_MAX_TOKENS,
    DEEPEN_UNIT_MAX_TOKENS,
    cut_sentence_tokens,
    numbered_by_tokens,
    truncate_tokens,
)
from cbe.token_budget import count_text_tokens

SCHEMA = "cbe-deepen/1"
DEFAULT_SHARE = 0.10
MAX_SHARE = 0.15
#: Per-unit source shown to the model, and one batch's cap: a batch is one page's key units.
MAX_UNIT_TOKENS = DEEPEN_UNIT_MAX_TOKENS
MAX_BATCH_TOKENS = DEEPEN_BATCH_MAX_TOKENS
MAX_BATCH_UNITS = 6
MAX_NEIGHBORS = 6
MAX_EXPLAIN_TOKENS = DEEPEN_EXPLAIN_MAX_TOKENS
MIN_EXPLAIN_TOKENS = DEEPEN_EXPLAIN_MIN_TOKENS
ATTEMPTS = 2
LIMIT_PAUSE_SECONDS = 30.0
LIMIT_TRIES = 6

USE_KINDS = ("call", "references", "extends")
SKIP_KINDS = ("module_residual",)
_TEST_DIR = re.compile(r"(?i)^(tests?|__tests__|__mocks__|specs?|fixtures?|testdata|test_data|e2e|"
                       r"benchmarks?|examples?|samples?|demos?)$|(?i:\.tests?$)")
_TEST_FILE = re.compile(r"(?i:^test_|_test\.|\.test\.|\.spec\.|^conftest\.py$)|[a-z]Tests?\.cs$")
_CITE = re.compile(r"\s?\(L(\d+)(?:\s*[-–]\s*L?(\d+))?\)")


class DeepenError(ValueError):
    pass


def overlay_path(run_dir: Path) -> Path:
    return run_dir / "host" / "deepen.json"


def is_test_path(path: str) -> bool:
    parts = path.split("/")
    return any(_TEST_DIR.search(part) for part in parts[:-1]) or bool(_TEST_FILE.search(parts[-1]))


def _unit_paths(unit: dict) -> list[str]:
    return [row["path"] for row in unit.get("ranges") or []]


def usage_counts(catalog: dict) -> dict[str, dict[str, int]]:
    """Per unit: distinct other units that call, reference or extend it, those in
    other files, and distinct files that import it."""
    owner = {sid: row.get("unit") for sid, row in (catalog.get("symbols") or {}).items()}
    units = catalog.get("units") or {}
    for uid in units:
        owner.setdefault(uid, uid)
    users: dict[str, set[str]] = {}
    far: dict[str, set[str]] = {}
    importers: dict[str, set[str]] = {}
    for edge in (catalog.get("edges") or {}).values():
        target = owner.get(edge.get("target_symbol") or "")
        source = owner.get(edge.get("source_symbol") or "")
        if not target or target == source:
            continue
        kind = edge.get("kind")
        if kind in USE_KINDS and source:
            users.setdefault(target, set()).add(source)
            if edge.get("path") and target in units and edge["path"] not in _unit_paths(units[target]):
                far.setdefault(target, set()).add(source)
        elif kind == "import" and edge.get("path"):
            importers.setdefault(target, set()).add(edge["path"])
    return {uid: {"users": len(users.get(uid, ())), "far_users": len(far.get(uid, ())),
                  "importers": len(importers.get(uid, ()))} for uid in units}


def _lines(unit: dict) -> int:
    return sum(b - a + 1 for row in unit.get("ranges") or [] for a, b in row.get("lines") or [])


def _public(uid: str) -> bool:
    name = uid.split("::")[-1] if "::" in uid else uid
    return not name.split(".")[-1].startswith("_")


def select(catalog: dict, share: float = DEFAULT_SHARE) -> list[dict]:
    """The key units, at most ``share`` of all units (capped at 15%).

    Rank: used from other files, then used at all, then imported, then public,
    then size. One per page first, so every page with a candidate gets its most
    used unit, then the rest by rank. Test, fixture and example files never count."""
    if not 0 < share <= MAX_SHARE:
        raise DeepenError(f"explain-depth share must be in (0, {MAX_SHARE}]")
    units = catalog.get("units") or {}
    node_of = {uid: row.get("node") for uid, row in (catalog.get("symbol_index") or {}).items()}
    counts = usage_counts(catalog)
    quota = max(1, int(len(units) * share))
    ranked = []
    for uid, unit in units.items():
        paths = _unit_paths(unit)
        if unit.get("kind") in SKIP_KINDS or not paths or all(is_test_path(p) for p in paths):
            continue
        c = counts.get(uid, {})
        if unit.get("kind") == "group" and not (c.get("users") or c.get("importers")):
            continue
        key = (c.get("far_users", 0), c.get("users", 0), c.get("importers", 0), _public(uid), _lines(unit))
        ranked.append((key, uid))
    ranked.sort(key=lambda row: (tuple(-x for x in row[0]), row[1]))
    chosen: list[str] = []
    seen_nodes: set[str] = set()
    for key, uid in ranked:
        node = node_of.get(uid)
        if node and node not in seen_nodes and key[1] > 0:
            seen_nodes.add(node)
            chosen.append(uid)
    order = {uid: i for i, (_, uid) in enumerate(ranked)}
    chosen = sorted(chosen, key=order.get)[:quota]
    for _, uid in ranked:
        if len(chosen) >= quota:
            break
        if uid not in chosen:
            chosen.append(uid)
    return [{"id": uid, "node": node_of.get(uid), **counts.get(uid, {})} for uid in chosen]


def _numbered(source: str, pairs: list[list[int]], cap: int) -> tuple[str, int, list[list[int]]]:
    return numbered_by_tokens(source, pairs, cap)


def _summary(catalog: dict, uid: str) -> str:
    unit = (catalog.get("units") or {}).get(uid) or {}
    text = " ".join(str(unit.get("summary") or unit.get("explain") or "").split())
    capped, _ = truncate_tokens(text, DEEPEN_SUMMARY_MAX_TOKENS)
    return capped


def _neighbors(catalog: dict, uid: str) -> tuple[list[str], list[str]]:
    owner = {sid: row.get("unit") for sid, row in (catalog.get("symbols") or {}).items()}
    callers: dict[str, None] = {}
    callees: dict[str, None] = {}
    for edge in (catalog.get("edges") or {}).values():
        if edge.get("kind") not in USE_KINDS:
            continue
        source, target = owner.get(edge.get("source_symbol") or ""), owner.get(edge.get("target_symbol") or "")
        if not source or not target or source == target:
            continue
        if target == uid:
            callers.setdefault(source)
        elif source == uid:
            callees.setdefault(target)
    names = catalog.get("short_names") or {}

    def line(other: str) -> str:
        path = other.split("::", 1)[0]
        return f"- `{names.get(other, other)}` ({path}): {_summary(catalog, other)}"
    def ranked(found: dict[str, None]) -> list[str]:
        # Code that uses the unit tells its role; tests only fill the spare places.
        return sorted(found, key=lambda other: is_test_path(other.split("::", 1)[0]))[:MAX_NEIGHBORS]
    return [line(x) for x in ranked(callers)], [line(x) for x in ranked(callees)]


def unit_brief(catalog: dict, sources: dict[str, str], uid: str) -> dict[str, Any]:
    """What the model sees for one key unit, and the line ranges it may cite."""
    unit = catalog["units"][uid]
    names = catalog.get("short_names") or {}
    blocks, shown_ranges, total_tokens = [], [], 0
    for row in unit.get("ranges") or []:
        text, used, shown = _numbered(
            sources.get(row["path"], ""), row.get("lines") or [], MAX_UNIT_TOKENS - total_tokens
        )
        if text:
            blocks.append(f"--- {row['path']}\n{text}")
            shown_ranges += [(row["path"], a, b) for a, b in shown]
            total_tokens += used
    facts = []
    for sid, sym in (catalog.get("symbols") or {}).items():
        if sym.get("unit") == uid or sid == uid:
            facts += [f"- L{f['line']} {f['kind']}: {f['text']}" for f in sym.get("facts") or []]
    callers, callees = _neighbors(catalog, uid)
    shown_lines = sum(b - a + 1 for _, a, b in shown_ranges)
    return {"id": uid, "name": names.get(uid, uid), "explain": unit.get("explain") or "",
            "source": "\n".join(blocks), "tokens": total_tokens, "lines": shown_lines,
            "shown": shown_ranges, "facts": facts[:12], "callers": callers, "callees": callees}


def batches(catalog: dict, selected: list[dict], sources: dict[str, str]) -> list[dict]:
    """Key units packed page by page into calls, cut by unit and token caps.

    Units of one page go into the same call where they fit, so one answer can tell
    how they work together; small pages share a call with the next page."""
    index = catalog.get("symbol_index") or {}
    nodes = catalog.get("nodes") or {}
    briefs = []
    for row in selected:
        brief = unit_brief(catalog, sources, row["id"])
        node = nodes.get(row.get("node") or "") or {}
        brief["page"] = (index.get(row["id"]) or {}).get("page") or ""
        brief["group"] = node.get("title") or row.get("node") or ""
        brief["capability"] = node.get("capability") or ""
        briefs.append(brief)
    order = {uid: i for i, uid in enumerate(r["id"] for r in selected)}
    briefs.sort(key=lambda b: (b["page"], order[b["id"]]))
    out: list[dict] = []
    current: list[dict] = []
    for brief in briefs:
        if current and (len(current) >= MAX_BATCH_UNITS
                        or sum(b["tokens"] for b in current) + brief["tokens"] > MAX_BATCH_TOKENS):
            out.append({"units": current})
            current = []
        current.append(brief)
    if current:
        out.append({"units": current})
    for i, batch in enumerate(out, 1):
        batch["task"] = f"deepen_{i}"
    return out


INSTRUCTIONS = """You are deepening the documentation of the repository {repo}. The units below are its
key units: code that many other parts use, or a public entry point. Each has a short explanation
that a reader finds too thin. Rewrite each explanation so a reader who never opens the source learns:

1. What it does and why it exists: its role in the system and the design idea it carries. Name the
   approach the way engineers usually call it (for example "plugin registry", "retry with backoff",
   "hybrid of global and local search", "tree-shakable registration") only when the shown source
   supports that name.
2. The key values and conditions: defaults, constants, limits, file names and paths, config keys,
   the branches that change behavior and what triggers them, the errors it raises. Cite each value
   with the line number shown on the left, as (L123).
3. How it works with the named callers and callees: who calls it, what it hands on to whom, so a
   mechanism spread over several units is told in one place.

Rules: 3 to 6 sentences of plain prose for each unit; no lists, headings or code blocks. Start with
the unit's name in backticks. Keep identifiers in backticks. Write only what the source, facts and
neighbors shown here support; leave out what you cannot see. Do not invent line numbers.

Answer with one JSON object only:
{{"units": [{{"id": "<the id exactly as given>", "explain": "..."}}]}}
"""


def prompt(repo: str, batch: dict) -> str:
    parts = [INSTRUCTIONS.format(repo=repo)]
    for brief in batch["units"]:
        group = brief.get("group") or ""
        if group and brief.get("capability"):
            group += f" ({brief['capability']})"
        parts += [f"=== unit id: {brief['id']}", f"name: {brief['name']}",
                  *([f"group: {group}"] if group else []),
                  f"current explanation: {brief['explain']}"]
        if brief["facts"]:
            parts += ["facts read from the syntax tree:", *brief["facts"]]
        if brief["callers"]:
            parts += ["used by:", *brief["callers"]]
        if brief["callees"]:
            parts += ["uses:", *brief["callees"]]
        parts += ["source (line numbers on the left):", brief["source"] or "(no source text)", ""]
    return "\n".join(parts)


def check(value: Any, batch: dict) -> tuple[dict[str, dict], list[str]]:
    """Accept one explanation per asked unit; drop citations outside the shown lines.

    Returns ``({uid: {"explain", "dropped_cites"}}, missing_ids)``."""
    rows = value.get("units") if isinstance(value, dict) else None
    asked = {brief["id"]: brief for brief in batch["units"]}
    got: dict[str, dict] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("id") not in asked or row["id"] in got:
            continue
        text = " ".join(str(row.get("explain") or "").split())
        if count_text_tokens(text) < MIN_EXPLAIN_TOKENS:
            continue
        shown = asked[row["id"]]["shown"]
        dropped = 0

        def keep(match: re.Match) -> str:
            nonlocal dropped
            lo = int(match.group(1))
            hi = int(match.group(2) or lo)
            if any(a <= lo <= b and a <= hi <= b for _, a, b in shown):
                return match.group(0)
            dropped += 1
            return ""
        text = _CITE.sub(keep, text)
        text = cut_sentence_tokens(text, MAX_EXPLAIN_TOKENS)
        got[row["id"]] = {"explain": text, "dropped_cites": dropped}
    return got, [uid for uid in asked if uid not in got]


def load(run_dir: Path) -> dict[str, Any] | None:
    path = overlay_path(run_dir)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if data.get("schema") == SCHEMA else None


def explanations(run_dir: Path) -> dict[str, str]:
    """``{uid: explanation}`` to print instead of the stored answer (empty without the pass)."""
    data = load(run_dir) or {}
    return {uid: row["explain"] for uid, row in (data.get("units") or {}).items()
            if isinstance(row, dict) and isinstance(row.get("explain"), str)}


def run(run_dir: Path, *, invoke: Callable[..., Any], model: str, config: Path, timeout: int,
        overrides: dict[str, Any] | None, share: float = DEFAULT_SHARE, jobs: int = 4) -> dict[str, Any]:
    """Select, ask, check and store. Units already rewritten in an earlier pass with the
    same selection are kept; a unit whose answer fails twice keeps its stored explanation."""
    from cbe.records import frozen_sources

    catalog_path = run_dir / "catalog.json"
    if not catalog_path.is_file():
        raise DeepenError("explain-depth needs a rendered run (catalog.json is missing)")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    context = json.loads((run_dir / "context.json").read_text(encoding="utf-8"))
    selected = select(catalog, share)
    paths = sorted({row["path"] for s in selected for row in catalog["units"][s["id"]].get("ranges") or []})
    sources = frozen_sources(context, paths)
    previous = load(run_dir) or {}
    done = {uid: row for uid, row in (previous.get("units") or {}).items()
            if uid in {s["id"] for s in selected}}
    todo = [s for s in selected if s["id"] not in done]
    plan = batches(catalog, todo, sources)
    first = previous.get("next_batch", 1)
    for i, batch in enumerate(plan):
        batch["task"] = f"deepen_{first + i}"
    state = json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))
    repo = Path(state.get("repo") or run_dir).name
    csv_path = run_dir / "calls.csv"
    log: list[dict] = list(previous.get("batches") or [])
    units = dict(done)

    def ask(batch: dict, attempt: int) -> Any:
        return invoke(task=batch["task"], attempt=attempt, prompt=prompt(str(repo), batch),
                      run_dir=run_dir, model=model, config=config, timeout=timeout,
                      csv_path=csv_path, overrides=overrides)

    queue = [(batch, 1) for batch in plan]
    limit_tries = 0
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        active: dict[Any, tuple[dict, int]] = {}
        while queue or active:
            while queue and len(active) < jobs:
                batch, attempt = queue.pop(0)
                active[pool.submit(ask, batch, attempt)] = (batch, attempt)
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
                got, missing = ({}, [b["id"] for b in batch["units"]]) if completion.error \
                    else check(completion.value, batch)
                for uid, row in got.items():
                    units[uid] = {**row, "task": batch["task"]}
                log.append({"task": batch["task"], "attempt": attempt, "units": len(batch["units"]),
                            "accepted": len(got), "error": completion.error, "usage": completion.usage})
                if missing and attempt < ATTEMPTS:
                    retry = {**batch, "units": [b for b in batch["units"] if b["id"] in missing]}
                    queue.append((retry, attempt + 1))
    data = {"schema": SCHEMA, "model": model, "share": share,
            "units_total": len(catalog.get("units") or {}),
            "selected": selected, "units": units, "batches": log,
            "next_batch": first + len(plan),
            "dropped_cites": sum(row.get("dropped_cites", 0) for row in units.values())}
    path = overlay_path(run_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"selected": len(selected), "rewritten": len(units), "calls": len(log) - len(previous.get("batches") or []),
            "path": str(path)}
