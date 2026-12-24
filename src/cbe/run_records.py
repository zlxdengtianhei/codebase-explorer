"""The records of one run directory, shared by the run state machine and its parts.

Where ``host/`` keeps the state, the accepted answers and the partial detail; how a JSON file
is written atomically; the event log (``host/events.jsonl`` and ``progress.log``); the
check that the frozen ``context.json`` is the planned one; and how a task row is made and
read (its accepted answer, its module, whether it is settled, its dispatch order).
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cbe import catalog_query, parts, tested
from cbe.grammars import ContextError
from cbe.graph import check_graph_source


RUN_VERSION_ERROR = catalog_query.RUN_VERSION_ERROR
FALLBACK_CODES = ("source_reassembly_fallback", "context_fallback")   # diagnostics kept in the run state


def repo_name(state: dict[str, Any]) -> str:
    """What the run calls its repository: the name of its folder, or the name the first run of a chain of
    updates gave it, so an update from another checkout keeps the address of the top page."""
    return state.get("repo_name") or Path(state["repo"]).name


class HostRunError(ValueError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch(stamp: str) -> float:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def state_dir(run_dir: Path) -> Path:
    return run_dir / "host"


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


class RunState(dict[str, Any]):
    # Cache only within one locked operation; attributes are never serialized.
    context: dict[str, Any] | None = None
    aggregation_cache: tuple | None = None


def _verify_graph_manifest(repo: Path, state: dict[str, Any], context: dict[str, Any]) -> None:
    """Re-check that the frozen graph still matches the planned source (see ``check_graph_source``)."""
    graph = context.get("graph")
    if not graph:
        return
    try:
        check_graph_source(repo, graph, {row["path"]: row["digest"] for row in state["files"]})
    except ContextError as exc:
        raise HostRunError(f"frozen graph does not match the planned source: {exc.message}; "
                           "start a new plan") from exc


def read_files(state: dict[str, Any]) -> list[dict[str, Any]]:
    """The planned files a model reads, with the tokens it reads of each: all but the test files, and
    the test code inside other files, that the run only indexes."""
    indexed = set(state.get("test_files") or [])
    return [{**row, "tokens": row["tokens"] - row.get("test_tokens", 0)} for row in state["files"] if row["path"] not in indexed]


def indexed_tests(state: dict[str, Any]) -> set[str]:
    """The symbols of the test code a run indexes without explaining it."""
    whole = set(state.get("test_files") or [])
    return {symbol["id"] for path, entry in state["inventory"].items() for symbol in entry["symbols"]
            if path in whole or symbol.get("index_only")}


def verified_context(run_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    """Return the frozen context only if it is byte-identical to the plan.

    Runs before every prompt, dispatch, submission, resume and verification, so
    a rewritten ``context.json`` cannot smuggle a forged graph, chunk or
    manifest into a model prompt or into evidence."""
    path = run_dir / "context.json"
    if not path.is_file():
        raise HostRunError(f"no frozen source context at {path}")
    raw = path.read_bytes()
    raw_digest = hashlib.sha256(raw).hexdigest()
    frozen = state.get("context") or {}
    if raw_digest != frozen.get("raw_digest"):
        if frozen.get("raw_digest") is None:
            raise HostRunError(RUN_VERSION_ERROR)
        raise HostRunError("frozen source context was modified after planning; start a new plan")
    context = state.context if isinstance(state, RunState) else None
    if context is None:
        context = json.loads(raw)
    if context.get("schema") != frozen.get("schema"):
        raise HostRunError("frozen context schema changed after planning; start a new plan")
    if bool(context.get("graph")) != bool(frozen.get("graph_present")):
        raise HostRunError("frozen context graph presence changed after planning; start a new plan")
    planned = {row["path"]: row["digest"] for row in state["files"]}
    context_files = {row.get("path"): row.get("sha256") for row in context.get("files") or []}
    for path, digest in planned.items():
        if context_files.get(path) != digest:
            raise HostRunError(f"frozen context and plan disagree on {path}; start a new plan")
    _verify_graph_manifest(Path(state["repo"]), state, context)
    if isinstance(state, RunState):
        state.context = context
    return context


def semantic_units(run_dir: Path, state: dict[str, Any]) -> tuple[dict[str, dict], dict[str, dict]]:
    """The detail units plus the whole units of cut units (see ``cbe.parts``); the test code
    the run indexes without explaining is ``index_only``."""
    units, dispositions = detail_units(run_dir, state)
    dispositions.update({sid: {"how": "index_only", "unit": None, "reason": tested.NOT_EXPLAINED}
                         for sid in indexed_tests(state)})
    for task in state["tasks"].values():
        answer = read_accepted(run_dir, task["id"]) if task["kind"] == "whole" and task["status"] == "done" else None
        if answer:
            units[task["unit"]] = parts.whole_unit(task, answer["explain"])
    return units, dispositions


def detail_units(run_dir: Path, state: dict[str, Any]) -> tuple[dict[str, dict], dict[str, dict]]:
    """Merge accepted module/repair detail payloads into (units, dispositions).

    A repair output supersedes its module's original output, matching
    ``module_output``; unit ids are keyed once and a cross-batch duplicate is
    caught by the deterministic checks rather than silently overwritten."""
    units: dict[str, dict] = {}
    dispositions: dict[str, dict] = {}
    for row in state["modules"]:
        output = module_output(run_dir, state, row["number"])
        if not output:
            continue
        for unit in output.get("units") or []:
            uid = unit.get("id") if isinstance(unit, dict) else None
            if uid and uid not in units:
                units[uid] = unit
        for key, entry in (output.get("dispositions") or {}).items():
            dispositions.setdefault(key, entry)
    return units, dispositions


def task_order(task: dict[str, Any]) -> tuple:
    """Dispatch order: detail, then layer by layer from the leaves, then the overview."""
    kind = task["kind"]
    if kind in {"module", "repair"}:
        return (1 if kind == "module" else 2, task["module"] or 0)
    if kind == "layer":
        return (3, task.get("level") or 0, task.get("chunk") or 0)
    if kind == "route":
        return (3, 1.5, 0)   # between the leaves and the layer that takes them
    if kind == "review":
        return (4, task["module"] or 0)
    if kind == "overview":
        return (5, 0)
    if kind == "whole":
        return (2.5, task["id"])
    if kind == "build":
        return (0, 0)   # reads no source and waits for nothing, so it runs beside the detail
    return (9, 0)


def log_event(run_dir: Path, kind: str, text: str, **fields: Any) -> None:
    """Append one machine record and one human-readable progress line."""
    stamp = utc_now()
    with (state_dir(run_dir) / "events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"at": stamp, "event": kind, **fields}, ensure_ascii=False) + "\n")
    with (run_dir / "progress.log").open("a", encoding="utf-8") as stream:
        stream.write(f"{stamp} {kind:<9} {text}\n")


def new_task(task_id: str, kind: str, module: int | None = None, **extra: Any) -> dict[str, Any]:
    return {"id": task_id, "kind": kind, "module": module, "status": "pending", "attempts": 0,
            "errors": [], "flags": [], "lease": None, "leased_at": None, "submitted_at": None,
            "seconds": None, "output": None, "usage": [], **extra}


def read_accepted(run_dir: Path, task_id: str) -> dict[str, Any] | None:
    path = state_dir(run_dir) / "accepted" / f"{task_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def module_task(state: dict[str, Any], number: int) -> dict[str, Any]:
    return state["tasks"][f"module_{number + 1}"]


def standing_task(state: dict[str, Any], number: int) -> dict[str, Any] | None:
    """The finished detail task whose answer stands for a reading batch: its repair, else its own."""
    tasks = (state["tasks"].get(f"{kind}_{number + 1}") for kind in ("repair", "module"))
    return next((task for task in tasks if task and task["status"] == "done"), None)


def module_output(run_dir: Path, state: dict[str, Any], number: int) -> dict[str, Any] | None:
    task = standing_task(state, number)
    return read_accepted(run_dir, task["id"]) if task else None


def done_modules(state: dict[str, Any]) -> list[int]:
    return [row["number"] for row in state["modules"] if module_task(state, row["number"])["status"] == "done"]


def task_title(state: dict[str, Any], task: dict[str, Any]) -> str:
    return state["modules"][task["module"]]["title"] if task["module"] is not None else ""


def settled(state: dict[str, Any], task: dict[str, Any]) -> bool:
    """Done, failed, or unable to run because the module it depends on failed."""
    if task["status"] in {"done", "failed"}:
        return True
    if task["kind"] in {"review", "repair"}:
        return module_task(state, task["module"])["status"] == "failed"
    return False


def partial_path(run_dir: Path, task_id: str) -> Path:
    return state_dir(run_dir) / "partial" / f"{task_id}.json"
