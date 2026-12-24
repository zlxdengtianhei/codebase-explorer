"""A reading batch's answers: decode them unit by unit, check they are attached to the right
symbols, ask again only for what is missing, and stop asking once the source read budget is spent.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cbe import checks, grounding, old_addresses, prompts, symbols
from cbe.run_records import (log_event, module_output, partial_path, read_files, semantic_units, verified_context,
                             write_json)
from cbe.token_budget import count_text_tokens


#: Design 2.2's hard gate: running source tokens sent may not pass this multiple of the source.
SOURCE_BUDGET = 1.5
#: Smaller repositories report the read ratio but are not held to it (fixed prompt overhead).
BUDGET_MIN_SOURCE = 20_000
DETAIL_KINDS = {"module", "repair"}
#: The error a script driver submits for a gap-fill it could not send: the task closes with what it has.
GAP_SOURCE_MISSING = "gap_source_missing"


def _known_unit_ids(run_dir: Path, state: dict[str, Any], *, exclude: int | None = None) -> set[str]:
    units, _ = semantic_units(run_dir, state)
    if exclude is None:
        return set(units)
    paths = set(state["modules"][exclude]["files"])
    # A repair supersedes the module's own output, so that output's unit ids are
    # not foreign collisions. Path-prefixed ids drop out via ``paths``; group
    # (``grp:``) ids carry no path, so subtract the module's current output ids
    # explicitly. Cross-module collisions are still reported.
    own = module_output(run_dir, state, exclude) or {}
    own_ids = {unit.get("id") for unit in own.get("units") or [] if isinstance(unit, dict)}
    return {uid for uid in units if uid.split("::", 1)[0] not in paths and uid not in own_ids}


def _load_partial(run_dir: Path, task_id: str) -> dict[str, Any]:
    """Units already accepted from earlier answers of one detail task."""
    path = partial_path(run_dir, task_id)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"units": [], "flags": [], "invalid": [], "notes": "", "decoded": False}


def batch_table(state: dict[str, Any], task: dict[str, Any]) -> list[dict]:
    module = state["modules"][task["module"]]
    return symbols.batch_table(module["files"], state["inventory"], only=(module.get("part") or {}).get("ids"))


def _detail_sources(run_dir: Path, state: dict[str, Any], table: list[dict]) -> dict[str, dict]:
    """Per symbol: its source tokens, its source text and its language, from the frozen context.

    The length cap follows the source a unit covers (``checks.detail_cap``), so the program
    reads the same frozen chunks the model was given, never the file on disk."""
    by_id = {chunk["id"]: chunk for chunk in verified_context(run_dir, state).get("chunks") or []}
    sources: dict[str, dict] = {}
    for row in table:
        ids = row.get("ids") or [row["id"]]
        rows = [by_id[sid] for sid in ids if sid in by_id]
        text = "".join(chunk.get("text") or "" for chunk in rows)
        languages = {chunk.get("language") for chunk in rows if chunk.get("language")}
        sources[row["id"]] = {
            "tokens": sum(count_text_tokens(chunk.get("text") or "") for chunk in rows),
            "text": text,
            "language": languages.pop() if len(languages) == 1 else "",
        }
    return sources


def length_counters(state: dict[str, Any]) -> dict[str, int]:
    """Program counters for the detail length signal, printed in summary.json and RUN.md.

    A long explanation is kept as written and counted here; it is never sent back: a second
    subagent round costs a cold start and loses the conditions a reader needs."""
    return state.setdefault("explain_length", {"over_signal": 0, "truncated": 0})


def _gaps(run_dir: Path, state: dict[str, Any], table: list[dict], partial: dict[str, Any]) -> list[dict]:
    """Symbols no unit explains yet: every function, method and class (see ``checks.find_gaps``),
    plus the types and module code an update must not lose (``carry_over._ask_again``)."""
    gaps, also = checks.find_gaps(table, partial["units"]), (state.get("update_from") or {}).get("ask")
    if also is None:  # no update, or one planned by 4.6.0: it noted only what to ask beside the units it kept
        also = [*(partial.get("ask") or []), *(old_addresses.owed(run_dir, table) or [])]
    left = set(also) - checks.covered_ids(partial["units"], table) - {row["id"] for row in gaps}
    return gaps + [row for row in table if row["id"] in left]


def gap_inputs(run_dir: Path, state: dict[str, Any], task: dict[str, Any]) -> tuple | None:
    """The gaps of a task whose earlier answer was kept, in the shape the prompt needs."""
    if not partial_path(run_dir, task["id"]).is_file():
        return None
    partial = _load_partial(run_dir, task["id"])
    if not partial.get("decoded"):
        return None
    gaps = _gaps(run_dir, state, batch_table(state, task), partial)
    problem = (task["errors"][-1][:300] if task["errors"]
               and task["errors"][-1].startswith(("schema_error", "ungrounded")) else None)
    return gaps, partial.get("invalid") or [], problem


def _source_spent(state: dict[str, Any]) -> int:
    """Source tokens every dispatched attempt has put before a model so far."""
    return sum(entry.get("source_tokens") or 0 for task in state["tasks"].values()
               for entry in task.get("sent") or [])


def _budget_gate(state: dict[str, Any], extra_source: int) -> bool:
    """Design 2.2's hard gate: do not start a gap-fill that would pass 1.5x the source.

    The gate is a real-repository budget; below ``BUDGET_MIN_SOURCE`` the fixed prompt
    overhead makes it meaningless, so such a run only reports its ratio."""
    total = sum(row["tokens"] for row in read_files(state))
    if total < BUDGET_MIN_SOURCE:
        return False
    return _source_spent(state) + extra_source > SOURCE_BUDGET * total


def _gap_source_tokens(run_dir: Path, state: dict[str, Any], gaps: list[dict]) -> int:
    if state.get("driver") == "script":
        wanted = {sid for row in gaps for sid in row.get("ids") or [row["id"]]}
        return sum(count_text_tokens(chunk.get("text") or "")
                   for chunk in verified_context(run_dir, state).get("chunks") or []
                   if chunk["id"] in wanted)
    return 0


def _ground_answer(run_dir: Path, state: dict[str, Any], table: list[dict], decoded, final: bool) -> str | None:
    """Reject an answer whose explanations look attached to the wrong symbols (see ``grounding``).

    One suspect explanation is not acted on: about 3% of correct explanations are suspect, and a
    re-ask sends the whole batch again. Explanations attached to the wrong numbers show as many
    suspects in one answer. On the last answer the suspects are kept and marked ``ungrounded``."""
    chunks = {chunk["id"]: chunk for chunk in verified_context(run_dir, state).get("chunks") or []}
    by_id = {row["id"]: row for row in table}
    names = grounding.repo_names(symbol["name"] for entry in (state.get("inventory") or {}).values()
                                 for symbol in entry.get("symbols") or [])
    suspects = {}
    for unit in decoded.units:
        ids = [unit["id"], *(unit.get("members") or []), *(unit.get("folded") or [])]
        text = [chunks[sid].get("text") or "" for sid in ids if sid in chunks]
        text += [by_id[sid]["path"] for sid in ids if sid in by_id] + ids
        missing = grounding.ungrounded(unit["explain"], "\n".join(text), names)
        if missing:
            suspects[unit["id"]] = missing
    if len(suspects) < grounding.BATCH_MIN or len(suspects) < grounding.BATCH_SHARE * len(decoded.units):
        return None
    if final:
        for unit in decoded.units:
            if unit["id"] in suspects:
                unit["ungrounded"] = suspects[unit["id"]]
        decoded.flags += [f"ungrounded: {uid}: {', '.join(words)}" for uid, words in suspects.items()]
        return None
    for unit in decoded.units:
        ids = {unit["id"], *(unit.get("members") or [])}
        words = suspects.get(unit["id"])
        decoded.invalid.append({
            "h": [row["n"] for row in table if row["id"] in ids],
            "why": (f"names {', '.join(words)}, not found in the source under these numbers" if words
                    else "discarded with the rest of that answer; write it again from the source under these numbers")})
    decoded.units = []
    return (f"ungrounded: {len(suspects)} explanation(s) name identifiers that are not in the source under "
            "their own symbol numbers; they look attached to other numbers. None of that answer was kept. "
            "Check every explanation against the source under its number and answer again.")


def retry_note(run_dir: Path, state: dict[str, Any], task: dict[str, Any]) -> str | None:
    """The note a detail re-ask appends: only what is still missing."""
    if task["kind"] not in DETAIL_KINDS:
        return None
    inputs = gap_inputs(run_dir, state, task)
    if inputs is None:
        return None
    return prompts.gap_note(*inputs)


def settle_detail(run_dir: Path, state: dict[str, Any], task: dict[str, Any], value: dict[str, Any] | None,
                   error: str | None, final: bool) -> tuple[str | None, dict[str, Any] | None, list[str]]:
    """Decode one detail answer and fold it into the task's accepted units.

    Returns ``(error, payload, flags)``: ``payload`` is the internal result when the
    batch is complete, or when this was the last answer (remaining gaps are indexed
    without prose and flagged ``unexplained``). Otherwise ``error`` names what is
    still missing and the decoded units stay saved for the re-ask."""
    unsourced = (error or "").startswith(GAP_SOURCE_MISSING)
    if value is None and not unsourced and not (error or "").startswith("schema_error"):
        return error, None, []  # a provider-side failure: no answer to decode; saved units wait
    if unsourced:  # nothing could be sent: close now with the kept units; the gaps stay unexplained
        final = True
    table = batch_table(state, task)
    partial = _load_partial(run_dir, task["id"])
    sources = _detail_sources(run_dir, state, table)
    decoded = None
    if value is not None:
        try:
            decoded = checks.decode_details(value, table, have=partial["units"],
                                            known_ids=_known_unit_ids(run_dir, state, exclude=task["module"]))
        except ValueError as exc:
            error = f"schema_error:{exc}"
    if decoded is not None:
        grounding_error = _ground_answer(run_dir, state, table, decoded, final)
        partial["units"] += decoded.units
        partial["flags"] += decoded.flags
        partial["invalid"] = decoded.invalid
        partial["notes"] = decoded.notes or partial["notes"]
        partial["decoded"] = True
        if grounding_error:
            partial_path(run_dir, task["id"]).parent.mkdir(exist_ok=True)
            write_json(partial_path(run_dir, task["id"]), partial)
            return grounding_error, None, []
    gaps: list[dict] = []
    budget_stop = False
    gaps = _gaps(run_dir, state, table, partial)
    budget_stop = bool(gaps) and not final and _budget_gate(
        state, _gap_source_tokens(run_dir, state, gaps))
    if decoded is not None and not gaps:
        # A rejected unit alone never earns a re-ask: if its symbols mattered they are gaps, and
        # a unit that names no symbol (a stray string in the list) has nothing to recover.
        error = None
        partial["flags"] += [f"invalid unit h={row['h']}: {row['why']}" for row in decoded.invalid]
    elif (not final and not budget_stop) or not partial["decoded"]:
        if decoded is not None:
            partial_path(run_dir, task["id"]).parent.mkdir(exist_ok=True)
            write_json(partial_path(run_dir, task["id"]), partial)
            error = (f"incomplete: {len(gaps)} symbol(s) with logic still without a unit "
                     f"{[row['n'] for row in gaps][:20]}; {len(decoded.invalid)} unit(s) rejected")
        return error, None, []
    else:
        if budget_stop:
            state["budget_gated"] = True
            log_event(run_dir, "budget", f"{task['id']}: the source read budget is spent; "
                      f"{len(gaps)} symbol(s) stay unexplained", task=task["id"])
            partial["flags"].append("source read budget reached: the remaining gaps were not asked again")
        if unsourced:
            state.setdefault("gap_fill_unsourced", []).append({"task": task["id"], "gaps": len(gaps)})
            log_event(run_dir, GAP_SOURCE_MISSING, f"{task['id']}: {len(gaps)} symbol(s) stay unexplained: "
                      f"{error}", task=task["id"])
            partial["flags"].append(error)
        error = None
        partial["flags"] += [f"invalid unit h={row['h']}: {row['why']}" for row in partial["invalid"]]
        partial["flags"] += [f"unexplained: {row['id']}" for row in gaps]
    partial_path(run_dir, task["id"]).unlink(missing_ok=True)
    payload = checks.assemble_details(table, partial["units"], notes=partial["notes"])
    flags, _ = checks.cap_details(payload["units"], sources, table)
    partial["flags"] += flags
    length_counters(state)["over_signal"] += sum(flag.startswith("length_signal:") for flag in flags)
    if any(flag.startswith("length_signal:") for flag in flags):
        state.setdefault("quality_signals", []).extend(
            {"task": task["id"], "signal": flag} for flag in flags if flag.startswith("length_signal:")
        )
    return None, payload, partial["flags"]
