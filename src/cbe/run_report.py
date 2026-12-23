"""What a run reports about itself: the INDEX.md notes, ``summary.json``, the read budget and
grouping report RUN.md prints, the review record, the models used, and ``STATUS.md``.
"""

from __future__ import annotations

import csv
import hashlib
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from cbe import catalog_query, docs, grammars, layer_tree, tested
from cbe.detail_answers import BUDGET_MIN_SOURCE, SOURCE_BUDGET, length_counters
from cbe.group_update import ROUTE
from cbe.run_records import (FALLBACK_CODES, epoch, module_output, module_task, read_accepted, read_files, task_order,
                             task_title)
from cbe.token_budget import count_text_tokens


def _wall_seconds(run_dir: Path, state: dict[str, Any]) -> float:
    """Time from the plan to this render; a run that was already complete keeps the time it finished in."""
    try:
        previous = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        previous = {}
    if previous.get("status") == "complete" and type(previous.get("wall_seconds")) in (int, float):
        return previous["wall_seconds"]
    return round(time.time() - epoch(state["created_at"]), 3)


def fallback_fields(state: dict[str, Any]) -> dict[str, Any]:
    """``<code>`` and ``<code>_count`` for every source fallback the plan recorded."""
    return {key: value for code in FALLBACK_CODES if (rows := state.get(code, []))
            for key, value in ((code + "_count", len(rows)), (code, rows))}


def _review_note(run_dir: Path, state: dict[str, Any]) -> str:
    """One RUN.md line: which batches a second model read, what it found, what was not read."""
    batches = [m for m in state["modules"] if "known_empty" not in module_task(state, m["number"])["flags"]]
    review = _semantic_review_summary(run_dir, state)
    done, found = review["reviewed"], sum(len(row["issues"]) for row in review["reviewed"])
    if state["review"] == "none":
        return "Review: none; no batch was read by a second model."
    escalated = state.get("review_escalated")
    if escalated:
        return (f"Review: the sampled batch ({escalated['from']}) reported {escalated['issues']} issue(s), "
                f"so every batch was reviewed: {len(done)} of {len(batches)} reviewed, {found} issue(s) in total"
                + (f", {len(review['pending'])} still pending." if review["pending"] else "."))
    if state["review"] == "sample":
        if not done:
            return "Review: one sampled batch, not reviewed yet."
        row = done[0]
        units = len((module_output(run_dir, state, row["module"]) or {}).get("units") or [])
        return (f"Review: sampled batch module_{row['module'] + 1} ({units} units), {len(row['issues'])} issue(s); "
                f"the other {len(batches) - 1} batch(es) were not reviewed.")
    return (f"Review: {len(done)} of {len(batches)} batches reviewed, {found} issue(s) in total"
            + (f", {len(review['pending'])} still pending." if review["pending"] else "."))


def _semantic_review_summary(run_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    """A separate record of the independent semantic review, not a validity score.

    ``deterministic_checks_ok`` reports structure and coverage. A review clears
    only the module whose source a fresh reviewer read; it never proves the
    whole map, and ``needs_repair`` findings are listed, not hidden."""
    reviewed, pending = [], []
    for module in state["modules"]:
        task_id = f"review_{module['number'] + 1}"
        task = state["tasks"].get(task_id)
        if task is None:
            continue
        if task["status"] == "done":
            output = read_accepted(run_dir, task_id) or {}
            repair_id = f"repair_{module['number'] + 1}"
            repair = state["tasks"].get(repair_id)
            reviewed.append({"module": module["number"], "decision": output.get("decision"),
                             "issues": output.get("issues") or [],
                             "repair": repair["status"] if repair else None})
        else:
            pending.append(task_id)
    outcomes: dict[str, int] = {}
    for row in reviewed:
        outcomes[row["decision"]] = outcomes.get(str(row["decision"]), 0) + 1
    return {"mode": state.get("review"), "reviewed": reviewed, "outcomes": outcomes,
            "pending": pending, "escalated": state.get("review_escalated"),
            "note": "an independent reviewer read the source for each reviewed batch; "
                    "this is not a whole-map proof"}


def _unexplained(state: dict[str, Any]) -> list[dict[str, str]]:
    """Symbols that kept no prose because no answer explained them (flag ``unexplained: <id>``)."""
    return [{"task": task["id"], "symbol": flag.removeprefix("unexplained: ")}
            for task in sorted(state["tasks"].values(), key=lambda row: row["id"])
            for flag in task.get("flags") or [] if flag.startswith("unexplained: ")]


def recorded_models(run_dir: Path, state: dict[str, Any]) -> list[str]:
    """Models named by usage records or API call files; never infer an unrecorded model."""
    records = [record for task in state["tasks"].values()
               for record in [*(task.get("usage") or []), *(task.get("exact_usage") or [])]]
    models = {part.strip() for record in records for part in str(record.get("model") or "").split(",")
              if part.strip()}
    for path in (run_dir / "raw").glob("*.api.json"):  # written by `cbe generate` for every call
        try:
            actual = json.loads(path.read_text(encoding="utf-8")).get("actual_model")
        except (OSError, ValueError):
            continue
        if isinstance(actual, str) and actual:
            models.add(actual)
    return sorted(models)


def basis(run_dir: Path, state: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """The recorded inputs behind this rendering."""
    models = recorded_models(run_dir, state)
    source_rows = [{"path": row["path"], "digest": row["digest"]} for row in state["files"]]
    source_digest = hashlib.sha256(json.dumps(
        source_rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    graph = context.get("graph")
    updates = state.get("graph_updates") or []
    graph_basis = None if graph is None else {
        "digest": state["context"]["graph_digest"], "backend": graph.get("backend"),
        "edge_counts": dict(sorted(Counter(edge.get("kind") for edge in graph.get("edges") or []).items())),
        "updated": bool(updates), "updated_at": updates[-1]["at"] if updates else None}
    return {"cbe_version": state["cbe_version"], "models": models,
            "source": {"files": len(source_rows), "sha256": source_digest}, "graph": graph_basis}


def _provider_usage(run_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    """What the provider reported: input + cache per call, and output tokens per task kind.

    A host run keeps this in the tasks (``usage`` / ``exact_usage``); the script driver keeps
    it in ``calls.csv``. The second reading matters because the program count and the
    provider count differ by the tokenizer, and the judge reads both."""
    read = output = 0
    output_by_kind: Counter = Counter()

    def counts(row: dict) -> tuple[int, int]:
        incoming = (row.get("input") or row.get("input_tokens") or 0) \
            + (row.get("cache") or row.get("cache_read_tokens") or 0)
        return incoming, row.get("output") or row.get("output_tokens") or 0

    for task in state["tasks"].values():
        kind = f"layer_{task.get('level')}" if task["kind"] == "layer" else task["kind"]
        for row in [*(task.get("usage") or []), *(task.get("exact_usage") or [])]:
            incoming, produced = counts(row)
            read += incoming
            output += produced
            output_by_kind[kind] += produced
    csv_path = run_dir / "calls.csv"
    if not read and csv_path.is_file():
        with csv_path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            name = row.get("task") or ""
            kind = ("route" if name == ROUTE else "layer" if name.startswith("layer_") else name if name in {"overview", "build"}
                    else "detail")
            try:
                incoming = int(row.get("input_tokens") or 0) + int(row.get("cache_tokens") or 0)
                produced = int(row.get("output_tokens") or 0)
            except ValueError:
                continue
            read += incoming
            output += produced
            output_by_kind[kind] += produced
    return {"read_tokens": read or None, "output_tokens": output or None,
            "output_by_kind": dict(sorted(output_by_kind.items()))}


def read_budget(run_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    """What the run put before a model, counted by the program (o200k_base) per attempt.

    ``read_tokens`` is every prompt CBE built for a model call; ``source_read_tokens``
    is the part of it that is embedded source (design 2.2). A host subagent reads its
    files itself, so that read is not in this number and the basis says so."""
    total = sum(row["tokens"] for row in read_files(state))
    read = source = 0
    by_kind: Counter = Counter()
    source_by_kind: Counter = Counter()
    for task in state["tasks"].values():
        label = f"layer_{task.get('level')}" if task["kind"] == "layer" else task["kind"]
        for entry in task.get("sent") or []:
            read += entry.get("prompt_tokens") or 0
            source += entry.get("source_tokens") or 0
            by_kind[label] += entry.get("prompt_tokens") or 0
            source_by_kind[label] += entry.get("source_tokens") or 0
    provider = _provider_usage(run_dir, state)
    return {"read_tokens": read, "source_read_tokens": source, "source_tokens": total,
            "read_ratio": round(read / total, 3) if total else None,
            "source_read_ratio": round(source / total, 3) if total else None,
            "read_by_kind": dict(sorted(by_kind.items())),
            "source_read_by_kind": dict(sorted(source_by_kind.items())),
            "provider_read_tokens": provider["read_tokens"],
            "provider_read_ratio": (round(provider["read_tokens"] / total, 3)
                                    if total and provider["read_tokens"] else None),
            "output_tokens": provider["output_tokens"],
            "output_by_kind": provider["output_by_kind"],
            "basis": ("program count (o200k_base) of every prompt CBE built for a model call; "
                      "source_read_tokens counts embedded source only; a host subagent reads its "
                      "files itself and that read is not counted; provider_read_tokens is the "
                      "provider's own input + cache total, a second reading from a different "
                      "tokenizer"),
            "targets": {"read_ratio_max": 2.0, "source_read_ratio_max": 1.2,
                        "hard_gate_source_ratio": SOURCE_BUDGET,
                        "small_repository_tokens": BUDGET_MIN_SOURCE},
            "explain_length": dict(length_counters(state)),
            "gate_hit": bool(state.get("budget_gated"))}


def _layer_shape(run_dir: Path, state: dict[str, Any]) -> list[dict]:
    """The tree's shape as produced: one row per layer and its group sizes."""
    shape = []
    levels = layer_tree.layer_levels(run_dir, state)
    for index, groups in enumerate(levels, 1):
        shape.append({"level": index, "groups": len(groups),
                      "members_per_group": sorted(len(group["members"]) for group in groups),
                      "summary_tokens_max": max((count_text_tokens(group.get("summary") or "")
                                                 for group in groups), default=0)})
    return shape


def clustering_report(run_dir: Path, state: dict[str, Any], context: dict) -> dict:
    """What RUN.md says about the grouping: layers, program cuts and merges, and the graph.

    Design 2.3: the structure is the model's unless the program had to cut or merge a
    group; the reader sees which, and that call counts were unavailable without a graph."""
    from cbe.graph import graph_state
    report: dict[str, Any] = {"layers": [],
                              "graph": graph_state(context.get("graph"))[0] == "provided"}
    for level, groups in enumerate(layer_tree.layer_levels(run_dir, state), 1):
        ids = layer_tree.task_ids(state, level)
        split: list[str] = []
        merged: list[str] = []
        fallback: list[str] = []
        for tid in ids:
            task = state["tasks"][tid]
            for flag in task.get("flags") or []:
                if " split into " in flag:
                    split.append(flag)
                elif " merged into " in flag:
                    merged.append(flag)
                elif flag.startswith("program-made grouping"):
                    fallback.append(f"{tid}: {flag}")
        report["layers"].append({"level": level, "tasks": len(ids), "groups": len(groups),
                                 "program_made": sum(1 for group in groups
                                                     if group.get("note")
                                                     and not group["note"].startswith("program-made part")),
                                 "parts": sum(1 for group in groups
                                              if (group.get("note") or "").startswith("program-made part")),
                                 "retried": sum(1 for tid in ids if state["tasks"][tid].get("shape_retry")),
                                 "split": split, "merged": merged, "fallback": fallback})
    return report


def _size_stats(sizes: list[int]) -> dict:
    if not sizes:
        return {"count": 0, "mean": None, "median": None, "max": None}
    ordered = sorted(sizes)
    middle = ordered[len(ordered) // 2] if len(ordered) % 2 else \
        (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2
    return {"count": len(ordered), "mean": round(sum(ordered) / len(ordered), 1),
            "median": middle, "max": ordered[-1]}


def _detail_stats(units: dict) -> dict:
    """Detail length: all units, and functions/methods apart from types and file remnants.

    Design §4 names one target for regular functions (mean 25-60); a type or a file's
    leftover regions may be shorter, so mixing them into one mean hides the answer."""
    all_sizes = [count_text_tokens(unit.get("explain") or "") for unit in units.values()]
    functions = [count_text_tokens(unit.get("explain") or "") for unit in units.values()
                 if unit.get("kind") in {"function", "method"}]
    other = [count_text_tokens(unit.get("explain") or "") for unit in units.values()
             if unit.get("kind") not in {"function", "method"}]
    stats = _size_stats(all_sizes)
    stats["functions"] = _size_stats(functions)
    stats["other"] = _size_stats(other)
    return stats


def status_markdown(state: dict[str, Any]) -> str:
    counts = Counter(task["status"] for task in state["tasks"].values())
    unknown = [f"{row['task']} (attempt {row['attempt']})" for row in state.get("usage_unknown") or []]
    review_tasks = [task for task in state["tasks"].values() if task["kind"] == "review"]
    review_line = ([f"Semantic review: mode **{state['review']}**; "
                    f"{sum(task['status'] == 'done' for task in review_tasks)}/{len(review_tasks)} "
                    "reviewed by a separate reader of the source. This is independent of the "
                    "deterministic structure/coverage checks and does not prove whole-map truth.", ""]
                   if review_tasks else [])
    unexplained = _unexplained(state)
    correction_lines = [f"unexplained {len(unexplained)}", ""]
    correction_lines += [f"- {row['task']}: {docs.code_text(row['symbol'])}" for row in unexplained]
    if rows := state.get("gap_fill_unsourced"):  # gap-fills closed with no source to send
        correction_lines += ["", f"gap_fill_unsourced {len(rows)}", ""]
        correction_lines += [f"- {row['task']}: {row['gaps']} gap(s) had no source text to send" for row in rows]
    for code in FALLBACK_CODES:
        if rows := state.get(code, []):
            correction_lines += ["", f"{code} {len(rows)}", ""]
            correction_lines += [f"- {docs.code_text(row['path'])}: {row['message']}" for row in rows]
    lines = ["# CBE run status", "",
             f"Run `{state['run_tag']}` · status **{state['status']}** · updated {state['updated_at']} · "
             f"review {state['review']} · jobs {state['jobs']} · host {state['host']}", "",
             *review_line,
             *([f"**Partial: {state['partial_reason']}** · {state.get('partial_detail', '')}", ""]
               if state.get("partial_reason") else []),
             *(["**Deterministic verification failed** · " + ", ".join(
                 row["check"] for row in state["verify"]["checks"] if not row["ok"])
                + ". Inspect `cbe host verify`; fix the cause and rerun verification.", ""]
               if state.get("verify") and not state["verify"]["ok"] else []),
             *([f"**Usage unknown** · the host reported no usage, so per-call source delivery could not "
                f"be verified for: {', '.join(unknown)}", ""] if unknown else []),
             "Counts: " + ", ".join(f"{key} {value}" for key, value in sorted(counts.items())), "",
             *correction_lines, "",
             "| Task | Module | State | Attempts | Seconds | Output | Note |", "|---|---|---|---:|---:|---|---|"]
    for task in sorted(state["tasks"].values(), key=task_order):
        output = task["output"] or ""
        task_unexplained = sum(row["task"] == task["id"] for row in unexplained)
        shape_flags = [flag for flag in task["flags"] if not flag.startswith("unexplained: ")]
        note = (task["errors"][-1][:120] if task["status"] in {"failed", "pending"} and task["errors"]
                else f"normalized ({len(shape_flags)})" if shape_flags else "")
        if task_unexplained:
            note += ("; " if note else "") + f"unexplained {task_unexplained}"
        lines.append(f"| {task['id']} | {task_title(state, task) if task['module'] is not None else ''} | "
                     f"{task['status']} | {task['attempts']} | {task['seconds'] if task['seconds'] is not None else ''} | "
                     f"{output} | {note.replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def _open_work(run_dir: Path, state: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Reading batches without an accepted answer, and layer or overview tasks not yet settled."""
    pending = [f"module_{row['number'] + 1}" for row in state["modules"]
               if module_output(run_dir, state, row["number"]) is None]
    open_layers = [tid for tid, task in state["tasks"].items()
                   if task["kind"] in {"layer", "route", "overview"} and task["status"] not in {"done", "failed"}]
    return pending, open_layers


def _program_made(tree: dict[str, Any]) -> int:
    return sum(1 for node in tree.get("nodes") or []
               if node.get("note") and not (node["note"] or "").startswith("program-made part"))


def _normalized(state: dict[str, Any]) -> list[str]:
    return sorted(task["id"] for task in state["tasks"].values()
                  if task["flags"] and "known_empty" not in task["flags"])


def _skipped_what(told: dict[str, Any]) -> str:
    files, inside = told["tests_skipped_files"], told["tests_skipped_inside_files"]
    said = [f"{len(files)} test file(s)"] if files or not inside else []
    return " and ".join(said + ([f"the test code inside {len(inside)} other file(s)"] if inside else []))


def skipped_tests(state: dict[str, Any], *, listed: bool = True) -> dict[str, Any]:
    """What the run says about test code: whether it explains it and, when not, what it left out."""
    files = state.get("test_files")
    if files is None:
        return {"explain_tests": True, "tests_skipped_count": 0, **({"tests_skipped_files": []} if listed else {})}
    inside = sorted(row["path"] for row in state["files"] if "test_tokens" in row)
    note = (f"Skipped by default: {_skipped_what({'tests_skipped_files': files, 'tests_skipped_inside_files': inside})} (not explained on any page; indexed, and linked to the code "
            "they reach as `tested_by`). To explain test code too, start a run with `--explain-tests`.")
    return {"explain_tests": False, "tests_skipped_count": len(files),
            **({"tests_skipped_files": files, "tests_skipped_inside_files": inside} if listed else {}),
            **({"tests_skipped": note + (f" The list: {Path(state['run_dir']) / 'docs' / docs.SKIPPED_TESTS}"
                                         if not listed else "")} if files or inside else {})}


def _used_note(sources: list[str] | None, shown: int = 3) -> str:
    if not sources:
        return ""
    more = f" and {len(sources) - shown} more" if len(sources) > shown else ""
    return " — **production code references this file**: " + ", ".join(f"`{path}`" for path in sources[:shown]) + more


def skipped_tests_page(state: dict[str, Any]) -> tuple[str, str] | None:
    """The line INDEX.md opens with and the page it links: every file whose test code is not explained."""
    told = skipped_tests(state)
    if "tests_skipped" not in told:
        return None
    lines = ["# Skipped test code", "", told["tests_skipped"], "",
             "A file here that is not test code was misjudged by its name: `--explain-tests` brings it back.", ""]
    uses = state.get("test_uses") or {}
    if "test_uses" in state:
        lines += ["Files here that production code references: "
                  + ("not checked (no graph)." if state["test_uses"] is None else
                     f"{len(uses)}, marked below; look at these first." if uses else "none found in the code graph."), ""]
    for title, paths in (("Test files", told["tests_skipped_files"]),
                         ("Files explained without the test code inside them", told["tests_skipped_inside_files"])):
        lines += [f"## {title} ({len(paths)})", "", *(f"- `{path}`{_used_note(uses.get(path))}" for path in paths), ""] if paths else []
    return f"{told['tests_skipped']} Every skipped file: [{docs.SKIPPED_TESTS}]({docs.SKIPPED_TESTS}).", "\n".join(lines)


def tell_left_out(run_dir: Path, state: dict[str, Any], context: dict[str, Any], say: Callable[[str], None] | None) -> None:
    """Write the list of skipped test code with the plan, so a misjudged file is seen before a model is
    paid, and tell the caller (``say``) what this run leaves out."""
    if (page := skipped_tests_page(state)) is not None:
        (run_dir / "docs").mkdir(parents=True, exist_ok=True)
        (run_dir / "docs" / docs.SKIPPED_TESTS).write_text(page[1], encoding="utf-8")
    for notice in plan_notices(state, context) if say is not None else ():
        say(notice)


def stderr_line(text: str) -> None:
    """The ``say`` of both commands that plan a run; stdout stays one JSON object."""
    print(f"cbe: {text}", file=sys.stderr, flush=True)


def parser_package(language: str) -> str:
    """What to install for the parser of ``language``: the package, with the extra that holds the parser."""
    spec = next(spec for spec in grammars._lookup_specs() if spec.name == language)
    if spec.provenance == "community":
        return "codebase-explorer[languages-community]"
    return "codebase-explorer" + ("[languages]" if language in {"ruby", "rust", "php", "c_sharp"} else "")


def plan_notices(state: dict[str, Any], context: dict[str, Any]) -> list[str]:
    """What a user should know before a model is paid: the test code left out and what that saves, an
    update that goes on explaining tests, and languages read without their parser."""
    told = skipped_tests(state)
    notices = []
    if left := state.get("files_left_out"):
        inside = left.get("ignored_repositories")
        more = f", and {inside} whole repositories in ignored folders, their files not counted" if inside else ""
        said = [f"{left['git_ignored']} ignored by git{more}"] if left["git_ignored"] or inside else []
        said += [f"{left['excluded']} by --exclude ({', '.join(left['patterns'])})"] if left["excluded"] else []
        notices.append(f"{left['git_ignored'] + left['excluded']} source file(s) left out: {', '.join(said)}")
    if "tests_skipped" in told:
        left_out = set(told["tests_skipped_files"])
        saved = sum(row["tokens"] if row["path"] in left_out else row.get("test_tokens", 0) for row in state["files"])
        used = f"; production code references {len(state['test_uses'])} of them" if state.get("test_uses") else ""
        notices.append(f"{_skipped_what(told)} not explained, {saved:,} source tokens not read{used}. The list: "
                       f"{Path(state['run_dir']) / 'docs' / docs.SKIPPED_TESTS} (--explain-tests explains them too)")
    elif told["explain_tests"] and "update_from" in state:
        if tests := tested.test_paths(row["path"] for row in state["files"]):
            notices.append(f"{len(tests)} test file(s) are explained too, as in the earlier run "
                           f"{state['update_from']['run_tag']} (--no-explain-tests leaves them out)")
    no_parser = {row["path"] for row in context.get("diagnostics") or [] if row.get("code") == "grammar_unavailable"}
    unread = Counter(row["language"] for row in context["files"] if row["path"] in no_parser)
    notices += [f"no parser for {language}: {count} file(s) are read whole, without their functions and types, and "
                f"test code inside them is not recognized. To add it: pip install '{parser_package(language)}'"
                for language, count in sorted(unread.items())]
    return notices


def index_notes(run_dir: Path, state: dict[str, Any], units: dict, tree: dict[str, Any]) -> list[str]:
    """The lines INDEX.md prints about what is unfinished, program-made, repaired or left without prose."""
    pending, open_layers = _open_work(run_dir, state)
    notes: list[str] = []
    by_files = (state.get("groups") or {}).get("mode") == "files"
    if by_files:
        notes.append("Pages follow the repository's folders and files (--groups files); each page's name and "
                     "overview are written after the reading, and a sentence with any citation that does not "
                     "resolve is not printed (host/forms.json).")
    elif units and not layer_tree.task_ids(state, 1):
        notes.append("The module tree is not built yet: reading is not finished.")
    elif open_layers:
        notes.append("The module tree is still being grouped; these tasks are not finished: "
                     + ", ".join(open_layers) + ".")
    made = _program_made(tree)
    if made:
        notes.append(f"{made} group(s) are program-made because no usable clustering answer "
                     "was accepted for them (see RUN.md and the task flags).")
    overview_task = state["tasks"].get("overview")
    if not by_files:
        if read_accepted(run_dir, "overview") is None:
            notes.append(("The overview is the earlier one" if layer_tree.standing_overview(run_dir, state)
                          else "The overview is mechanical") + " because the `overview` task is "
                         + ("failed; resume the run to retry it."
                            if overview_task is not None and overview_task["status"] == "failed"
                            else "not finished yet."))
        else:
            notes += [f"CBE normalized the overview after an invalid answer: {flag}"
                      for flag in (overview_task or {}).get("flags") or []]
    if state.get("budget_gated"):
        notes.append("The source read budget (1.5x the source) was reached, so some symbols "
                     "were left without detail; the list is in RUN.md under unexplained.")
    notes.append(_review_note(run_dir, state))
    if pending:
        notes.append(f"{len(pending)} module page(s) are pending: {', '.join(pending)}.")
    known_empty = sorted(path for path, entry in (state.get("inventory") or {}).items()
                         if entry.get("known_empty"))
    if known_empty:
        notes.append("Known-empty files (no source text, no inventory id, no unit, no model "
                     "call): " + ", ".join(known_empty) + ".")
    normalized = _normalized(state)
    if normalized:
        notes.append("Accepted with repairs or gaps (see each task's flags in host/state.json): "
                     + ", ".join(normalized) + ".")
    unexplained: dict[str, int] = {}
    for row in _unexplained(state):
        task = state["tasks"][row["task"]]
        repair = (state["tasks"].get(f"repair_{task['module'] + 1}") if task["kind"] == "module" else None)
        if task["status"] == "done" and not (repair and repair["status"] == "done"):
            unexplained[row["task"]] = unexplained.get(row["task"], 0) + 1
    for tid, count in sorted(unexplained.items()):
        notes.append(f"{tid}: {count} function/method/class symbol(s) were left without prose "
                     "because no model answer explained them.")
    return notes


def _published_pages(tree: dict[str, Any], meta: dict[str, Any]) -> int:
    """INDEX.md and one page per node; a ``--groups files`` tree prints its file, subfolder and
    class headings inside their page, so only its root, sections and pages count."""
    nodes = tree.get("nodes") or []
    if any(node.get("fg") for node in nodes):
        return sum(1 for node in nodes if node.get("fg") != "heading") + 1
    return meta["nodes"] + 1


def _overview_missing(run_dir: Path, state: dict[str, Any]) -> bool:
    """No repository overview yet: the ``overview`` task's, or a ``--groups files`` run's overviews pass."""
    if (state.get("groups") or {}).get("mode") == "files":
        return not (run_dir / "host" / "forms.json").is_file()
    return read_accepted(run_dir, "overview") is None


def summary(run_dir: Path, state: dict[str, Any], *, units: dict, tree: dict[str, Any], meta: dict[str, Any],
            read_budget: dict[str, Any], basis: dict[str, Any], clustering: dict[str, Any]) -> dict[str, Any]:
    """``summary.json`` after a render; ``state["verify"]`` holds the deterministic checks of that render."""
    pending, open_layers = _open_work(run_dir, state)
    source_tokens = sum(row["tokens"] for row in read_files(state))
    unexplained_rows = _unexplained(state)
    shape = _layer_shape(run_dir, state)
    result = {"status": state["status"], "driver": state.get("driver", "host"), "host": state["host"],
              "source_files": len(state["files"]), "source_tokens": source_tokens,
              **skipped_tests(state),
              "modules": len(state["modules"]), "units": meta["units_rendered"],
              "semantic_nodes": meta["nodes"], "published_pages": _published_pages(tree, meta),
              "pending": pending + open_layers + (["overview"] if _overview_missing(run_dir, state) else [])
              + [tid for tid in ("build",) if state["tasks"].get(tid, {}).get("status", "done") != "done"],
              "normalized": _normalized(state),
              "unexplained_count": len(unexplained_rows),
              "unexplained": unexplained_rows,
              "known_empty": sorted(task["id"] for task in state["tasks"].values()
                                    if "known_empty" in task["flags"]),
              "wall_seconds": _wall_seconds(run_dir, state), "basis": basis,
              "run_dir": str(run_dir), "index": str(run_dir / "docs" / "INDEX.md"),
              "subagent_tasks": sum(task["attempts"] for task in state["tasks"].values()),
              "read_tokens": read_budget["read_tokens"],
              "source_read_tokens": read_budget["source_read_tokens"],
              "read_ratio": read_budget["read_ratio"],
              "source_read_ratio": read_budget["source_read_ratio"],
              "read_budget": read_budget,
              "pages": {"tokens": meta["page_tokens"],
                        "ratio": round(meta["page_tokens"] / source_tokens, 3) if source_tokens else None,
                        "index_tokens": meta["index"]["tokens"],
                        "target_max": 0.7, "target": 0.6},
              "detail_tokens": _detail_stats(units),
              "explain_length": dict(read_budget.get("explain_length") or {}),
              "layer_shape": shape,
              "budget_gated": bool(state.get("budget_gated"))}
    if "build_page" in state:
        build = state["build_page"]
        result["build_page"] = {"read_tokens": build["read_tokens"], "budget": build["budget"],
                                "files": len(build["files"]), "skipped": len(build["skipped"]),
                                "status": (state["tasks"].get("build") or {}).get("status", "no input")}
    ungrounded_count = sum(bool(unit.get("ungrounded")) for unit in units.values())
    if ungrounded_count:
        result["ungrounded_count"] = ungrounded_count
    result.update(fallback_fields(state))
    if state.get("partial_reason"):
        result["partial_reason"], result["partial_detail"] = state["partial_reason"], state.get("partial_detail", "")
    result["deterministic_checks_ok"] = state["verify"]["ok"]
    result["tree"] = {"levels": len(shape),
                      "groups": sum(row["groups"] for row in shape),
                      "leaves": sum(1 for node in tree["nodes"] if node.get("unit_ids")),
                      "program_made_groups": _program_made(tree),
                      "program_merged": sum(len(row["merged"]) for row in clustering["layers"]),
                      "program_split_parts": sum(1 for node in tree["nodes"]
                                                 if (node.get("note") or "").startswith("program-made part")),
                      "oversized_answers_sent_back": sum(row["retried"] for row in clustering["layers"]),
                      "layer_tasks": sum(task["kind"] == "layer" for task in state["tasks"].values()),
                      "index": meta["index"]}
    result["node_dependencies"] = meta["relationship_counts"]
    result["within_containment"] = meta["within_containment_count"]
    result["layers"] = catalog_query.layer_metrics(run_dir)
    result["semantic_review"] = _semantic_review_summary(run_dir, state)
    result["truth"] = ("deterministic structure/coverage checks and the separate semantic review are "
                       "different states; neither one proves prose truth")
    return result
