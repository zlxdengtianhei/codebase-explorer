"""Durable run state shared by both generation drivers: plan, schedule, check, render, resume.

``cbe host`` lets a host agent (Claude Code, Codex, ...) dispatch one subagent
per task; ``cbe generate`` runs the same tasks as tool-free OpenAI-compatible
API completions. Either way this state machine keeps every deterministic
step: freezing the source context, reading batches (``batching``), the unit
inventory (``symbols``), task order and leases, result checks (``checks``),
rendering and structural verification (``docs``). Task bodies come from
``prompts``; usage and cost reports from ``usage``. Its parts: the run's files
(``run_records``), detail answers (``detail_answers``), the layer tasks
(``layer_tree``), ``--update`` (``carry_over``) and what a run reports (``run_report``).

The runtime records are the resume point. ``<run>/host/state.json`` holds the
frozen plan and every task's state, attempts, timings, and output path;
``<run>/progress.log`` gets one human-readable line per event; and
``<run>/STATUS.md`` is a snapshot table rewritten on every change. Every command
re-reads the state under a lock, so any host continues with ``resume``.

No single task failure voids a run. Detail tasks have three answer attempts;
other tasks have two. A detail answer is decoded unit by unit: what is usable is
kept, and a re-ask lists only the gaps (symbols with logic that no unit explains,
units that were rejected). After the last attempt the remaining gaps are indexed
without prose and flagged ``unexplained``; the task still completes.

The module tree is made by the model, one layer at a time, from the detail only
(``layers``): once all detail is settled, ``layer_<n>_<k>`` tasks group it, the layers grow
until a layer has at most eight groups, and one ``overview`` task writes the whole-repository
page. No task after the detail reads source again. An unusable layer answer is re-asked once;
after that the program groups the chunk by the skeleton candidates and marks the groups.

Other tasks are re-asked with the exact error, and a usable final answer is normalized and
flagged. Only an unusable final answer marks a task failed. Finished batches always
render; failed parts stay pending until retried, and the overview task can be
retried on its own.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import secrets
import sys
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from cbe import (batching, build_facts, build_page, carry_over, checks, detail_answers, docs, file_groups, layer_tree,
                 old_addresses, page_budget, parts, prompts, run_report, source_context, symbols, tested)
from cbe import __version__
from cbe.detail_answers import DETAIL_KINDS
from cbe.grammars import ContextError
from cbe.graph import read_graph_quality, refine_graph
from cbe.graph_backends.registry import fallback_warning, overlay_warnings
from cbe.run_records import (FALLBACK_CODES, RUN_VERSION_ERROR, HostRunError, RunState, detail_units, done_modules,
                             epoch, indexed_tests, log_event, module_output, module_task, new_task, read_accepted, read_files,
                             repo_name,
                             semantic_units, settled, state_dir, task_order, task_title, utc_now, verified_context, write_json)
from cbe.token_budget import count_text_tokens


SCHEMA = "cbe-host-run/3"
MAX_ATTEMPTS = 2
DETAIL_MAX_ATTEMPTS = 3
REVIEW_MODES = ("none", "sample", "all")
# Design 2.2: a separate reviewer and a rewriter are off by default; --review opens them.
DEFAULT_REVIEW = "none"
LAYER_KINDS = {"layer", "route", "overview"}


def context_digest(context: dict[str, Any]) -> str:
    """Canonical digest of a frozen context object.

    Sorted keys and fixed separators make the digest reproducible across
    processes and platforms, so a rewritten ``context.json`` cannot pass as
    the frozen snapshot."""
    payload = json.dumps(context, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _build_context(repo: Path, paths: list[str],
                   graph_path: Path | None = None, overlay: str | None = None, pyright_bin: Path | None = None,
                   say: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Freeze the source context once through the packaged product module.

    ``cbe.source_context`` is a required product module; there is no second
    context implementation. A graph path is validated against the frozen
    source by ``build_context``. ``graph_given``: the digest of a graph the overlay changed.
    """
    try:
        context = source_context.build_context(repo, paths, graph_path=graph_path)
        if (given := context.get("graph")) and overlay not in (None, "none"):
            context["graph"] = refine_graph(repo, given, [overlay], pyright_bin=pyright_bin)
            if context["graph"] is not given:
                context["graph_given"] = context_digest(given)
                for line in overlay_warnings(context["graph"]) if say else ():
                    say(line)
    except Exception as exc:  # noqa: BLE001 - surface a locatable context/graph failure
        raise HostRunError(f"source context build failed: {exc}") from exc
    if warning := fallback_warning(context.get("graph")):
        print(warning, file=sys.stderr)
    return context


def _context_state(context: dict[str, Any]) -> dict[str, Any]:
    """What the run state says of its context. ``graph_given``: the graph file an overlay changed, for ``resume``."""
    given = context.pop("graph_given", None)
    return {"schema": context.get("schema"), "graph_present": bool(context.get("graph")),
            "graph_digest": context_digest(context["graph"]) if context.get("graph") else None,
            **({"graph_given": given} if given else {})}


def _git_head_commit(repo: Path) -> str | None:
    """Best-effort short/full git HEAD commit SHA for snapshot metadata."""
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            sha = proc.stdout.strip()
            return sha or None
    except Exception:
        pass
    return None


def _drop_wholes(run_dir: Path, state: dict[str, Any]) -> None:
    """Forget the whole-unit tasks (their pieces changed); the next call plans them again."""
    for tid, task in list(state["tasks"].items()):
        if task["kind"] == "whole":
            del state["tasks"][tid]
            (state_dir(run_dir) / "accepted" / f"{tid}.json").unlink(missing_ok=True)
    state.pop("wholes", None)


def _prepare_wholes(run_dir: Path, state: dict[str, Any]) -> bool:
    """Queue one task per cut unit whose pieces are all explained; True once all are settled."""
    if "wholes" not in state:
        wholes = parts.whole_tasks(detail_units(run_dir, state)[0], state["inventory"])
        state["tasks"].update({f"whole_{n}": new_task(f"whole_{n}", "whole", **row) for n, row in enumerate(wholes, 1)})
        state["wholes"] = len(wholes)
    return all(settled(state, task) for task in state["tasks"].values() if task["kind"] == "whole")


def _detail_settled(state: dict[str, Any]) -> bool:
    return all(settled(state, task) for task in state["tasks"].values()
               if task["kind"] in {"module", "repair", "review"})


def _prepare_layers(run_dir: Path, state: dict[str, Any]) -> None:
    """Once all detail and review is settled and every cut unit is whole again, queue the
    next grouping layer or the overview (``layer_tree.queue_next``)."""
    if done_modules(state) and _detail_settled(state) and _prepare_wholes(run_dir, state) \
            and not groups_by_files(state):
        layer_tree.queue_next(run_dir, state)


def groups_by_files(state: dict[str, Any]) -> bool:
    """Whether the run groups by folders and files (``--groups files``) instead of by layers."""
    return (state.get("groups") or {}).get("mode") == file_groups.MODE


def set_groups(run_dir: Path, state: dict[str, Any], mode: str | None) -> None:
    """Record ``--groups files``: the layer tasks are not queued and the tree is the folder tree.
    Layer tasks an ``--update`` carried over are dropped; a finished run's are kept (unused)."""
    if mode != file_groups.MODE or groups_by_files(state):
        return
    state["groups"] = {"mode": file_groups.MODE, "page_max": file_groups.PAGE_MAX}
    for tid in [tid for tid, task in state["tasks"].items()
                if task["kind"] in LAYER_KINDS and task["status"] != "done"]:
        del state["tasks"][tid]
    log_event(run_dir, "groups", "pages follow folders and files (--groups files); no layer tasks",
              page_max=file_groups.PAGE_MAX)


def semantic_tree(run_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    """The run's tree: the folder and file tree (``--groups files``) or the layers'."""
    if not groups_by_files(state):
        return layer_tree.semantic_tree(run_dir, state)
    records, edges = layer_tree.aggregation_inputs(run_dir, state)
    return file_groups.build_tree(
        records, edges, lambda uid: count_text_tokens(docs._build_unit_block(uid, records, file_groups.unit_name_of(records))),
        int(state["groups"].get("page_max") or file_groups.PAGE_MAX), repo_name(state))


def _module_inventory_ids(state: dict[str, Any], module: dict[str, Any]) -> list[str]:
    inventory = state.get("inventory") or {}
    keep = (module.get("part") or {}).get("ids")
    return [symbol["id"]
            for path in module["files"]
            for symbol in symbols.read_symbols(inventory.get(path) or {"symbols": []})
            if keep is None or symbol["id"] in keep]


def _auto_complete_empty_modules(run_dir: Path, state: dict[str, Any]) -> list[str]:
    """Complete a known-empty batch mechanically, without a model call.

    A module whose files hold no inventory id has no explainable detail: it may
    only be empty files. Writing an empty, explicit accepted payload prevents
    both a ``units must be a nonempty list`` rejection and the invented prose
    that a forced retry produces. Comments and docstrings still produce chunks
    and inventory ids, so they are never auto-completed."""
    completed: list[str] = []
    for row in state["modules"]:
        number = row["number"]
        task = state["tasks"].get(f"module_{number + 1}")
        if task is None or task["status"] != "pending" or _module_inventory_ids(state, row):
            continue
        output = {"units": [], "dispositions": {},
                  "batch_notes": "No explainable detail: every file in this batch is empty and has "
                                 "no inventory id, so no model call was made.",
                  "known_empty": True}
        write_json(state_dir(run_dir) / "accepted" / f"module_{number + 1}.json", output)
        task["status"], task["flags"] = "done", ["known_empty"]
        task["output"] = f"host/accepted/module_{number + 1}.json"
        log_event(run_dir, "accept", f"module_{number + 1} auto-completed: known-empty batch, no model call",
               task=task["id"], flags=["known_empty"])
        completed.append(task["id"])
        review = state["tasks"].get(f"review_{number + 1}")
        if review is not None and review["status"] == "pending":
            write_json(state_dir(run_dir) / "accepted" / f"review_{number + 1}.json",
                        {"decision": "accepted", "issues": []})
            review["status"], review["output"] = "done", f"host/accepted/review_{number + 1}.json"
            log_event(run_dir, "accept", f"review_{number + 1} auto-accepted: known-empty module has no "
                   "prose to review", task=review["id"])
    modules = [task for task in state["tasks"].values() if task["kind"] == "module"]
    if modules and all(task["status"] in {"done", "failed"} for task in modules):
        # Only once every reading batch is settled can "no units" mean an empty
        # repository; before that the real units are still in flight.
        units, _ = semantic_units(run_dir, state)
        if not units:
            overview = state["tasks"].setdefault("overview", new_task("overview", "overview"))
            if overview["status"] == "pending":
                write_json(state_dir(run_dir) / "accepted" / "overview.json",
                            _mechanical_semantic_overview(state, {"nodes": []}))
                overview["status"], overview["output"] = "done", "host/accepted/overview.json"
                log_event(run_dir, "accept", "overview auto-completed mechanically: no units in this "
                       "run", task="overview")
    return completed


def _assert_paths_unchanged(state: dict[str, Any], paths: list[str]) -> None:
    """The script driver builds a prompt outside ``next_tasks``; a drifted source
    must stop it exactly as the host dispatch refuses a drifted path."""
    changed = _drift(state, paths)
    if changed:
        raise HostRunError(f"source changed since plan: {changed[0]}; `cbe stale` lists what it affects; "
                           "start a new plan")


@contextlib.contextmanager
def locked_state(run_dir: Path) -> Iterator[dict[str, Any]]:
    """Yield the state under an exclusive lock; save it and STATUS.md on normal exit."""
    host = state_dir(run_dir)
    state_path = host / "state.json"
    if not state_path.is_file():
        raise HostRunError(f"no run state at {state_path}; run `cbe host plan` first")
    with open(host / ".lock", "a+", encoding="utf-8") as handle:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except ImportError:  # pragma: no cover - non-POSIX hosts run one command at a time
            pass
        state = RunState(json.loads(state_path.read_text(encoding="utf-8")))
        if state.get("schema") != SCHEMA:
            raise HostRunError(RUN_VERSION_ERROR)
        if any(task["kind"] in {"names", "tree"} for task in state["tasks"].values()):
            raise HostRunError(RUN_VERSION_ERROR)
        yield state
        state["updated_at"] = utc_now()
        write_json(state_path, state)
        (run_dir / "STATUS.md").write_text(run_report.status_markdown(state), encoding="utf-8")


def _attempt_limit(task: dict[str, Any]) -> int:
    return DETAIL_MAX_ATTEMPTS if task["kind"] in {"module", "repair"} else MAX_ATTEMPTS


def _build_inputs(run_dir: Path) -> dict[str, Any]:
    """The README, docs and manifest text the plan froze for the ``build`` task."""
    return json.loads((state_dir(run_dir) / "build_inputs.json").read_text(encoding="utf-8"))


def _build_markdown(run_dir: Path, state: dict[str, Any]) -> str | None:
    """BUILD.md when the run asked for it; None (no page, no link) otherwise."""
    if "build_page" not in state:
        if "build_facts" in state:                     # --build-facts: the program-only page, no task
            extracted = json.loads((state_dir(run_dir) / "build_facts.json").read_text(encoding="utf-8"))
            return build_facts.render(repo_name(state), extracted)
        return None
    inputs = _build_inputs(run_dir)
    task, answer = state["tasks"].get("build"), read_accepted(run_dir, "build")
    note = (build_page.no_task_note(inputs) if task is None
            else "The `build` task failed; resume the run to retry it." if task["status"] == "failed"
            else "The `build` task is not finished yet; only the program-read facts are shown."
            if answer is None else
            f"The citation check dropped part of the answer ({len(task['flags'])} problem(s), listed in "
            "the `build` task's flags in host/state.json)." if task["flags"] else None)
    return build_page.render(repo_name(state), inputs, answer, note)


def _drift(state: dict[str, Any], paths: list[str] | None = None) -> list[str]:
    """Planned paths that are missing, unreadable, or no longer match their digest."""
    repo = Path(state["repo"])
    wanted = set(paths) if paths is not None else None
    changed = []
    for row in state["files"]:
        if wanted is not None and row["path"] not in wanted:
            continue
        path = repo / row["path"]
        try:
            raw = path.read_bytes()
        except OSError:
            # Missing or unreadable: a host task must not list a path the
            # subagent cannot actually read.
            changed.append(row["path"])
            continue
        if hashlib.sha256(raw).hexdigest() != row["digest"]:
            changed.append(row["path"])
    return changed


# ---------------------------------------------------------------- plan


def _runtime_environment() -> dict[str, Any]:
    """Record declared distribution requirements, including optional dependencies."""
    import importlib.metadata as metadata
    import platform
    import sys

    try:
        requirements = metadata.requires("codebase-explorer") or []
    except metadata.PackageNotFoundError:
        # A source checkout can run without its own distribution metadata.
        import tomllib
        project = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        requirements = list(project["dependencies"])
        for extra in project.get("optional-dependencies", {}).values():
            requirements.extend(extra)
    dependencies = {}
    for requirement in requirements:
        name = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", requirement).group()
        try:
            dependencies[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            dependencies[name] = None
    return {"at": utc_now(), "python": sys.version, "platform": platform.platform(),
            "cbe": __version__, "dependencies": dependencies}


def _fresh_run_dir(repo: Path, run_dir: Path | None, driver: str) -> Path:
    if run_dir is None:
        run_dir = repo / ".codebase-analysis" / "runs" / (
            datetime.now(timezone.utc).strftime(f"{driver}-%Y%m%dT%H%M%SZ-") + secrets.token_hex(4))
    run_dir = run_dir.resolve()
    if (state_dir(run_dir) / "state.json").exists():
        raise HostRunError("run directory already has a run; resume it or choose a fresh directory")
    return run_dir


def plan(repo: Path, run_dir: Path | None = None, *, review: str = DEFAULT_REVIEW, jobs: int = 4,
         host: str = "other", driver: str = "host",
         graph_path: Path | None = None, batch_target_tokens: int = batching.TARGET_TOKENS,
         batch_max_tokens: int = batching.MAX_TOKENS, build_tokens: int | None = None,
         update_from: Path | None = None, build_facts_page: bool = False,
         groups: str | None = None, explain_tests: bool | None = None, exclude: list[str] | None = None,
         say: Callable[[str], None] | None = None, overlay: str | None = None,
         pyright_bin: Path | None = None) -> dict[str, Any]:
    """Freeze the source and plan the tasks. ``build_tokens`` (off when None) also freezes the
    README, docs and build manifests within that many tokens and queues the ``build`` task.

    ``update_from`` names an earlier run of the same repository: what the code change did
    not touch is kept from it (see ``carry_over.from_previous_run``), so only changed code is read again.

    Test code (``cbe.tested``) is indexed and linked to the code it reaches, not read by a model.
    ``explain_tests`` reads and explains it like other code; ``None`` does so for an update of a run that did.
    A repository that is all tests is always explained. ``say`` is told what is left out before a model is paid.
    ``exclude`` holds glob patterns of files to leave out; ``None`` takes those of the run an update starts from.
    ``overlay`` (``auto`` or ``pyright``) refines a graph that was built without one (``graph.refine_graph``)."""
    repo = repo.resolve()
    if not repo.is_dir():
        raise HostRunError("repository root is not a directory")
    if review not in REVIEW_MODES:
        raise HostRunError("review must be none, sample, or all")
    if jobs < 1:
        raise HostRunError("jobs must be positive")
    run_dir = _fresh_run_dir(repo, run_dir, driver)
    exclude = _earlier(update_from).get("exclude") or [] if exclude is None else exclude
    files = batching.scan(repo, exclude)
    selected = [item.path for item in files]
    context = _build_context(repo, selected, graph_path=graph_path, overlay=overlay, pyright_bin=pyright_bin, say=say)
    symbols.ensure_chunk_coverage(context, repo, selected)
    graph_snapshot = None
    if isinstance(context.get("graph"), dict):
        from cbe.graph_backends.schema import GraphSnapshot
        graph_snapshot = GraphSnapshot.from_dict(context["graph"])
    left_out = None if (_explained_tests(update_from) if explain_tests is None else explain_tests) else tested.leave_out(context)
    test_files, test_tokens = left_out or (set(), {})
    read = [replace(item, tokens=item.tokens - test_tokens.get(item.path, 0)) for item in files if item.path not in test_files]
    total_source_tokens = sum(item.tokens for item in read)
    default_min_batch = 4_000 if (graph_snapshot is not None or total_source_tokens >= 8_000) else None
    modules = batching.plan(
        read,
        target_tokens=batch_target_tokens,
        max_tokens=batch_max_tokens,
        graph_snapshot=graph_snapshot,
        min_batch_tokens=default_min_batch,
    )
    modules = parts.split_modules(modules, context, batch_max_tokens)
    inventory = symbols.inventory_from_context(context, selected)
    tasks: dict[str, dict[str, Any]] = {}
    for module in modules:
        tasks[f"module_{module.number + 1}"] = new_task(f"module_{module.number + 1}", "module", module.number)
    if review == "sample":
        reviewed = [max(modules, key=lambda module: (module.tokens, -module.number))]
    else:
        reviewed = modules if review == "all" else []
    for module in reviewed:
        tasks[f"review_{module.number + 1}"] = new_task(f"review_{module.number + 1}", "review", module.number)
    state = {
        "schema": SCHEMA, "cbe_version": __version__, "run_tag": secrets.token_hex(3),
        "repo": str(repo), "git": carry_over.git_identity(repo), "snapshot_commit": _git_head_commit(repo),
        "run_dir": str(run_dir), "host": host, "driver": driver,
        "review": review, "jobs": jobs, "created_at": utc_now(), "updated_at": utc_now(), "status": "running",
        "context": _context_state(context),
        "inventory": inventory, "exclude": exclude, "files_left_out": batching.left_out(repo, exclude),
        "files": [{"path": item.path, "tokens": item.tokens, "digest": item.digest,
                   **({"test_tokens": test_tokens[item.path]} if item.path in test_tokens else {})} for item in files],
        "modules": [{"number": module.number, "bucket": module.bucket, "title": batching.fallback_title(module),
                     "files": [item.path for item in module.files],
                     **({"part": module.part} if module.part else {})} for module in modules],
        **({} if left_out is None else {"test_files": sorted(test_files),
                                        "test_uses": tested.used_by_production(context.get("graph"), test_files)}),
        "tasks": tasks, "rendered": False, "verify": None,
        "runtime_environments": [_runtime_environment()],
    }
    for code in FALLBACK_CODES:
        fallbacks = [row for row in context.get("diagnostics", []) if row.get("code") == code]
        if fallbacks:
            state[code] = fallbacks
    host_dir = state_dir(run_dir)
    for name in ("tasks", "outbox", "accepted", "raw"):
        (host_dir / name).mkdir(parents=True, exist_ok=True)
    carried = carry_over.from_previous_run(run_dir, state, context, update_from) if update_from is not None else None
    set_groups(run_dir, state, groups)
    if build_tokens is not None:
        inputs = build_page.collect(repo, build_tokens)
        write_json(host_dir / "build_inputs.json", inputs)
        state["build_page"] = build_page.summary(inputs)
        if inputs["files"]:
            tasks["build"] = new_task("build", "build")
    if build_facts_page and build_tokens is None:
        _freeze_build_facts(repo, host_dir, state)
    write_json(run_dir / "context.json", context)
    state["context"]["raw_digest"] = hashlib.sha256((run_dir / "context.json").read_bytes()).hexdigest()
    write_json(host_dir / "state.json", state)
    (run_dir / "STATUS.md").write_text(run_report.status_markdown(state), encoding="utf-8")
    run_report.tell_left_out(run_dir, state, context, say)
    log_event(run_dir, "plan", f"{len(files)} files, {len(modules)} modules, {len(tasks)} tasks "
           f"(review {review}, jobs {jobs}, host {host})",
           modules=len(modules), files=len(files), tests_skipped=len(test_files),
           review=review, jobs=jobs, host=host)
    if carried is not None:
        log_event(run_dir, "update", f"from run {carried['from_run_tag']}: kept {carried['units_kept']} of "
                  f"{carried['units_before']} unit(s) and {carried['layer_tasks_kept']} grouping task(s); "
                  f"{carried['modules_done']} reading batch(es) need no subagent, "
                  f"{carried['modules_gap_only']} ask only for changed or new symbols",
                  **{k: v for k, v in carried.items() if k != "from_run_tag"})
    runs_root = repo / ".codebase-analysis" / "runs"
    if run_dir.is_relative_to(runs_root):
        (repo / ".codebase-analysis" / "host-latest").write_text(str(run_dir) + "\n", encoding="utf-8")
    return {"run_dir": str(run_dir), "run_tag": state["run_tag"], "source_files": len(files),
            "source_tokens": total_source_tokens, **run_report.skipped_tests(state, listed=False),
            **({"files_left_out": state["files_left_out"]} if state["files_left_out"] else {}), "modules": len(modules),
            "tasks": len(tasks), "review": review, "jobs": jobs,
            **({"build_page_tokens": state["build_page"]["read_tokens"]} if "build_page" in state else {}),
            **({"update": carried} if carried is not None else {}),
            "progress_log": str(run_dir / "progress.log"),
            "next_action": f"cbe host next --run-dir {run_dir}"}


def _explained_tests(update_from: Path | None) -> bool:
    """Whether the run an update starts from explained its test code (as every run up to 4.2 did)."""
    state = _earlier(update_from)
    return bool(state) and "test_files" not in state


def _earlier(update_from: Path | None) -> dict[str, Any]:
    """The state of the run an update starts from; empty without one."""
    path = state_dir(Path(update_from)) / "state.json" if update_from is not None else None
    return json.loads(path.read_text(encoding="utf-8")) if path is not None and path.is_file() else {}


def _freeze_build_facts(repo: Path, host_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    """Read the program-only build facts (``--build-facts``) into the run; no task is queued."""
    extracted = build_facts.extract(repo)
    write_json(host_dir / "build_facts.json", extracted)
    state["build_facts"] = {"facts": len(extracted["facts"]), "files": len(extracted["files"]),
                            "problems": extracted["problems"]}
    return state["build_facts"]


def use_groups(run_dir: Path, mode: str | None) -> None:
    """Switch a planned or finished run to ``--groups files`` (``set_groups``); render when it was rendered."""
    if mode != file_groups.MODE:
        return
    with locked_state(run_dir) as state:
        if not groups_by_files(state):
            set_groups(run_dir, state, mode)
            if state.get("rendered"):
                _render(run_dir, state)


def refresh_build_facts(run_dir: Path) -> dict[str, Any]:
    """Re-read the program-only build facts of an existing run (``generate --resume --build-facts``).

    Nothing else changes and no model is asked; the next render writes BUILD.md from them. A run
    that has the model-written page keeps it: the two pages are alternatives, not layers."""
    with locked_state(run_dir) as state:
        if "build_page" in state:
            raise ValueError("this run has the model-written build page (--build-page); "
                             "--build-facts is its program-only alternative, not an addition")
        summary = _freeze_build_facts(Path(state["repo"]), state_dir(run_dir), state)
        log_event(run_dir, "build_facts", f"build facts read by the program: {summary['facts']} fact(s) "
                  f"from {summary['files']} file(s), no model call", **summary)
        return summary


def refresh_build(run_dir: Path, build_tokens: int) -> dict[str, Any]:
    """Re-read the build page's inputs for an existing run and queue a fresh ``build`` task.

    Nothing else is planned, read or rewritten: the next render keeps every other page and
    replaces BUILD.md (``generate --resume --build-page``). The attempt count carries on, so
    the raw answers of earlier build attempts stay archived under their own numbers."""
    with locked_state(run_dir) as state:
        inputs = build_page.collect(Path(state["repo"]), build_tokens)
        host_dir = state_dir(run_dir)
        write_json(host_dir / "build_inputs.json", inputs)
        state["build_page"] = build_page.summary(inputs)
        for stale in (host_dir / "accepted" / "build.json", host_dir / "outbox" / "build.json"):
            stale.unlink(missing_ok=True)
        previous = state["tasks"].pop("build", None)
        if inputs["files"]:
            task = new_task("build", "build")
            if previous:
                task["attempts"] = task["attempt_base"] = previous["attempts"]
            state["tasks"]["build"] = task
        if state["status"] != "running":
            state["status"] = "running"
        log_event(run_dir, "build_refresh", f"build page inputs re-read: {len(inputs['files'])} file(s), "
                  f"{inputs['read_tokens']:,} of {build_tokens:,} tokens; "
                  + ("a fresh build task is queued" if inputs["files"] else "no file, so no task"),
                  files=len(inputs["files"]), read_tokens=inputs["read_tokens"])
        return build_page.summary(inputs)


def update_graph(run_dir: Path, graph_path: Path) -> dict[str, Any]:
    """Replace only the dataflow layer of a completed run's frozen graph."""
    render_error = None
    with locked_state(run_dir) as state:
        if state["status"] != "complete" or any(task["status"] != "done" for task in state["tasks"].values()):
            raise HostRunError("only a completed run with no pending or failed tasks can update its graph")
        frozen = state["context"]
        if not frozen.get("graph_present"):
            raise HostRunError("this run was planned without a graph; start a new plan with --graph")
        context = verified_context(run_dir, state)
        try:
            graph = source_context._load_graph(
                graph_path, Path(state["repo"]), {row["path"]: row["digest"] for row in state["files"]})
            read_graph_quality(graph)
        except (ContextError, ValueError, OSError) as exc:
            raise HostRunError(f"cannot read the new graph: {exc}") from exc
        old_graph = context["graph"]
        old_digest = frozen["graph_digest"]
        new_digest = context_digest(graph)
        if new_digest == old_digest:
            return {"status": "nothing to update", "graph_digest": old_digest}
        if graph.get("source_manifest") != old_graph.get("source_manifest"):
            raise HostRunError("the new graph has a different source_manifest; start a new plan")
        old_structure = ([n for n in old_graph["nodes"] if n.get("kind") != "dataflow_node"],
                         [e for e in old_graph["edges"] if e.get("kind") != "dataflow"])
        new_structure = ([n for n in graph["nodes"] if n.get("kind") != "dataflow_node"],
                         [e for e in graph["edges"] if e.get("kind") != "dataflow"])
        if new_structure != old_structure:
            raise HostRunError("the new graph differs from this run's graph in more than dataflow; start a new plan")
        stamp = utc_now()
        context["graph"] = graph
        write_json(run_dir / "context.json", context)
        frozen["raw_digest"] = hashlib.sha256((run_dir / "context.json").read_bytes()).hexdigest()
        frozen["graph_digest"] = new_digest
        state.context = context
        state.setdefault("graph_updates", []).append(
            {"at": stamp, "old_graph_digest": old_digest, "new_graph_digest": new_digest})
        # context.json and its digest in the state change together: save now, so that a failure
        # while rendering cannot leave a new context beside the old digest.
        write_json(state_dir(run_dir) / "state.json", state)
        log_event(run_dir, "graph", "replaced the frozen graph without rerunning tasks",
                  old_graph_digest=old_digest, new_graph_digest=new_digest)
        _render(run_dir, state)
        render_error = state.get("render_error")
        result = {"status": "updated", "old_graph_digest": old_digest,
                  "new_graph_digest": new_digest, "updated_at": stamp}
    if render_error:
        raise HostRunError(f"graph was updated but rendering failed: {render_error}")
    return result


def latest_run(repo: Path) -> Path:
    pointer = repo.resolve() / ".codebase-analysis" / "host-latest"
    if not pointer.is_file():
        raise HostRunError(f"no run recorded under {repo}; pass --run-dir")
    return Path(pointer.read_text(encoding="utf-8").strip())


def latest_finished(start: Path) -> tuple[Path | None, str, Path | None]:
    """The newest finished run of the nearest folder at or above ``start`` that has one, the name of a newer
    run there that is not finished, and that folder. ``host-latest`` is no answer: planning a run writes it."""
    for folder in (start.resolve(), *start.resolve().parents):
        rows = []
        for context in (folder / ".codebase-analysis" / "runs").glob("*/context.json"):  # written once, by the plan
            run, done = context.parent, False
            with contextlib.suppress(OSError, json.JSONDecodeError):
                done = json.loads((run / "summary.json").read_text(encoding="utf-8")).get("status") == "complete"
            rows.append((context.stat().st_mtime_ns, run, done and (run / "catalog.json").is_file()))
        rows.sort()
        if finished := [run for _, run, done in rows if done]:
            return finished[-1], "" if rows[-1][2] else rows[-1][1].name, folder
    return None, "", None


# ---------------------------------------------------------------- scheduling


def _ready(state: dict[str, Any]) -> list[str]:
    """Pending tasks that can run now. Layer tasks are created only when the layer below is
    settled, and the overview only when the top layer is known (``_prepare_layers``)."""
    ready = []
    for task_id, task in state["tasks"].items():
        if task["status"] != "pending":
            continue
        kind = task["kind"]
        if kind in {"module", "repair"}:
            ok = True
        elif kind in LAYER_KINDS | {"build", "whole"}:
            ok = True
        elif kind == "review":
            ok = module_task(state, task["module"])["status"] == "done"
        else:
            ok = False
        if ok:
            ready.append(task_id)
    return sorted(ready, key=lambda task_id: task_order(state["tasks"][task_id]))


def _labels(state: dict[str, Any], task_id: str) -> dict[str, str]:
    return {"description": f"cbe {state['run_tag']} {task_id}",
            "codex_task_name": f"cbe_{state['run_tag']}_{task_id}"}


def _detail_task(run_dir: Path, state: dict[str, Any], task: dict[str, Any], *, embed: bool,
                 with_diagnostics: bool = True, gaps: tuple | None = None,
                 issues: list[str] | None = None) -> str:
    """The detail task for one reading batch, built from the verified frozen context.

    ``gaps`` makes it a gap-fill ask: only the missing symbols and only their own
    source blocks (design 2.2), never the whole batch again."""
    paths = list(state["modules"][task["module"]]["files"])
    part = state["modules"][task["module"]].get("part")
    _assert_paths_unchanged(state, paths)
    context = verified_context(run_dir, state)
    wanted = set(paths)
    chunks = context.get("chunks") or []
    diagnostics = [row for row in context.get("diagnostics") or [] if row.get("path") in wanted]
    source_root = Path(state["repo"])
    if gaps:
        missing, invalid, problem = gaps
        return prompts.gap_detail_prompt(
            paths, state["inventory"], missing, chunks=chunks, source_root=source_root,
            invalid=invalid, problem=problem, embed=embed)
    return prompts.detail_prompt(
        paths, state["inventory"], chunks=chunks, source_root=source_root,
        context_diagnostics=diagnostics if with_diagnostics else None, issues=issues, embed=embed, part=part)


def _detail_source_tokens(run_dir: Path, state: dict[str, Any], task: dict[str, Any], *,
                          embed: bool, gaps: tuple | None = None) -> int:
    """Program count of the source text this detail prompt puts before the model."""
    if not embed:
        return 0  # the host subagent reads the files itself; that read is not measured here
    context = verified_context(run_dir, state)
    paths = list(state["modules"][task["module"]]["files"])
    only = {sid for row in gaps[0] for sid in row.get("ids") or [row["id"]]} if gaps else None
    return prompts.embedded_source_tokens(paths, context.get("chunks") or [], Path(state["repo"]), only=only,
                                          part=state["modules"][task["module"]].get("part"))


def _body(run_dir: Path, state: dict[str, Any], task: dict[str, Any], *,
          embed: bool) -> tuple[str, str, int]:
    """Return (rules, task body, source tokens sent); ``embed`` puts source in a tool-free prompt.

    Script completions embed the source of a detail batch once (``embed=True``).
    Host subagents get absolute paths and the chunk line ranges, so the text is not
    sent twice. Layer and overview tasks never read source."""
    kind = task["kind"]
    reading = prompts.NO_FILE_RULES if embed or state.get("driver") == "script" else prompts.FILE_TASK_RULES
    if kind in {"module", "repair", "review"} and "part" in state["modules"][task["module"]]:
        reading = reading.replace(prompts.FILE_TASK_RULES, prompts.PART_TASK_RULES)
    no_source = prompts.NO_FILE_RULES
    if not embed and state.get("driver") != "script":
        no_source += (" Use your file-writing tool to write the result JSON. "
                      "Do not run shell commands, scripts, or interpreters, not even to assemble or check the JSON: "
                      "in the user's harness each one asks for permission, and this task does not need them.")
    if kind in {"module", "repair"}:
        gaps = detail_answers.gap_inputs(run_dir, state, task)
        # No symbol left to fill (a rejected answer over declarations only): ask the whole batch again.
        gaps = gaps if gaps and gaps[0] else None
        return (reading, _detail_task(run_dir, state, task, embed=embed, gaps=gaps,
                                      issues=task.get("issues") if kind == "repair" else None),
                _detail_source_tokens(run_dir, state, task, embed=embed, gaps=gaps))
    if kind in {"layer", "route"}:
        return no_source, layer_tree.layer_body(run_dir, state, task), 0
    if kind == "overview":
        return no_source, layer_tree.overview_body(run_dir, state), 0
    if kind == "whole":
        return no_source, parts.whole_prompt(task, detail_units(run_dir, state)[0], state["inventory"]), 0
    if kind == "build":
        return no_source, build_page.prompt(repo_name(state), _build_inputs(run_dir)), 0
    if kind == "review":
        units = module_output(run_dir, state, task["module"])
        return (reading, prompts.review_prompt(
            units, _detail_task(run_dir, state, task, embed=embed, with_diagnostics=False)),
            _detail_source_tokens(run_dir, state, task, embed=embed))
    raise HostRunError(f"unknown task kind {kind}")


def _previous_error(task: dict[str, Any]) -> str:
    if not task["errors"]:
        return ""
    return ("\n\nA previous attempt failed validation. Correct it now. Original error: "
            + task["errors"][-1][:2000] + "\n")


def _record_sent(task: dict[str, Any], text: str, source_tokens: int) -> None:
    """Remember what this attempt sent (design 2.2's read accounting), once per attempt."""
    entry = {"attempt": task["attempts"] + 1, "prompt_tokens": count_text_tokens(text),
             "source_tokens": source_tokens}
    sent = task.setdefault("sent", [])
    if sent and sent[-1]["attempt"] == entry["attempt"]:
        sent[-1] = entry
    else:
        sent.append(entry)


def _prompt(run_dir: Path, state: dict[str, Any], task: dict[str, Any]) -> tuple[str, int]:
    rules, body, source = _body(run_dir, state, task, embed=False)
    outbox = state_dir(run_dir) / "outbox" / f"{task['id']}.json"
    note = detail_answers.retry_note(run_dir, state, task)
    if note is None:
        note = _previous_error(task)
    text = (f"# Codebase Explorer task `{task['id']}` (run {state['run_tag']})\n\n{rules}\n\n"
            f"When you are done, write exactly one JSON object (no Markdown fences, no commentary) to this "
            f"file, creating or replacing it:\n{outbox}\n\nThen reply with the single line: DONE {task['id']}\n"
            f"{note or ''}\n---\n\n{body}")
    return text, source


def completion_prompt(run_dir: Path, task_id: str) -> tuple[str, int]:
    """The same task as one tool-free completion: the detail source is embedded."""
    with locked_state(run_dir) as state:
        task = state["tasks"][task_id]
        _, body, source = _body(run_dir, state, task, embed=True)
        prompt = prompts.TOOL_FREE_RULES + "\n\n" + body
        note = detail_answers.retry_note(run_dir, state, task)
        if note is not None:
            prompt += note
        elif task["errors"]:
            prompt += "\n\nPrevious completion failed. Correct it now. Original error: " + task["errors"][-1][:2000]
            # A grouping retry gets the whole member list again anyway; repeating its previous
            # answer would only add tokens to the read budget and invite copying it back.
            previous = state_dir(run_dir) / "raw" / f"{task_id}.attempt-{task['attempts']}.txt"
            if previous.is_file() and task["kind"] not in LAYER_KINDS:
                prompt += "; original_output:" + previous.read_text(encoding="utf-8")[:8000]
        _record_sent(task, prompt, source)
        return prompt, source


def next_tasks(run_dir: Path, *, limit: int | None = None, owner: str | None = None,
               reclaim_after: int | None = None) -> dict[str, Any]:
    with locked_state(run_dir) as state:
        verified_context(run_dir, state)
        _auto_complete_empty_modules(run_dir, state)
        _prepare_layers(run_dir, state)
        if not state.get("rendered"):
            _maybe_render(run_dir, state, refresh=False)  # an update with nothing left to ask
        now = time.time()
        if reclaim_after is not None:
            for task in state["tasks"].values():
                if task["status"] == "leased" and now - epoch(task["lease"]["at"]) > reclaim_after:
                    task["status"], task["lease"] = "pending", None
                    log_event(run_dir, "reclaim", f"{task['id']} lease older than {reclaim_after}s returned to queue",
                           task=task["id"])
        active = sum(task["status"] == "leased" for task in state["tasks"].values())
        slots = max(0, state["jobs"] - active)
        if limit is not None:
            slots = min(slots, limit)
        handed = []
        queue = _ready(state)[:slots]
        for task_id in queue:
            task = state["tasks"][task_id]
            if task["kind"] in {"module", "repair", "review"}:
                changed = _drift(state, state["modules"][task["module"]]["files"])
                if changed:
                    raise HostRunError("source missing or changed since plan: " + ", ".join(changed[:10])
                                       + "; `cbe stale` lists what it affects; start a new plan")
            prompt_path = state_dir(run_dir) / "tasks" / f"{task_id}.md"
            prompt_text, prompt_source = _prompt(run_dir, state, task)
            prompt_path.write_text(prompt_text, encoding="utf-8")
            if state.get("driver") != "script":
                _record_sent(task, prompt_text, prompt_source)
            (state_dir(run_dir) / "outbox" / f"{task_id}.json").unlink(missing_ok=True)
            stamp = utc_now()
            task["status"], task["leased_at"] = "leased", stamp
            task["lease"] = {"id": secrets.token_hex(4), "at": stamp, "owner": owner or state["host"]}
            labels = _labels(state, task_id)
            handed.append({
                "task": task_id, "kind": task["kind"], "attempt": task["attempts"] + 1,
                "title": task_title(state, task), "prompt_file": str(prompt_path),
                "output_file": str(state_dir(run_dir) / "outbox" / f"{task_id}.json"),
                **labels,
                "dispatch_message": (f"Codebase Explorer task {task_id}. Read the instruction file {prompt_path} "
                                     f"and follow it exactly: it lists the files to read and the JSON file to "
                                     f"write. Reply only with: DONE {task_id}"),
            })
            title = f" \"{task_title(state, task)}\"" if task["module"] is not None else ""
            log_event(run_dir, "claim", f"{task_id}{title} attempt {task['attempts'] + 1} -> {task['lease']['owner']}",
                   task=task_id, owner=task["lease"]["owner"])
        summary = _summary(state)
    return {"tasks": handed, **summary}


# ---------------------------------------------------------------- submit


def _checks(run_dir: Path, state: dict[str, Any], task: dict[str, Any]) -> tuple[Any, Any]:
    """(strict check, normalizer) for a non-detail task; both mutate the value they accept."""
    if task["kind"] == "review":
        return checks.check_review, checks.normalize_review
    if task["kind"] == "whole":
        return parts.check_whole, parts.normalize_whole
    if task["kind"] == "build":
        inputs = _build_inputs(run_dir)
        return (lambda value: build_page.check(value, inputs),
                lambda value: build_page.normalize(value, inputs))
    limit = checks.overview_limit()
    return (lambda value: checks.check_overview(value, limit),
            lambda value: checks.normalize_overview(value, limit))


def _settle_overview(run_dir: Path, state: dict[str, Any], task: dict[str, Any],
                     value: dict[str, Any] | None, error: str | None,
                     final: bool) -> tuple[str | None, dict[str, Any] | None, list[str]]:
    """Check (or, on the last answer, repair) the whole-repository overview text."""
    limit = checks.overview_limit()
    if value is not None:
        value = layer_tree.overview_answer(run_dir, value)
        try:
            sig_flags = checks.check_overview(value, limit) or []
            return None, {"overview": value["overview"].strip()}, sig_flags
        except ValueError as exc:
            error = f"schema_error:{exc}"
    if not final:
        return error, None, []
    if value is None:
        return error, None, []
    try:
        flags = checks.normalize_overview(value, limit)
    except ValueError as exc:
        return f"schema_error:{exc}", None, []
    return None, {"overview": value["overview"]}, flags


def _usage_entry(usage: dict[str, Any] | None, attempt: int) -> dict[str, Any] | None:
    if not usage or not any(value is not None for value in usage.values()):
        return None
    return {"attempt": attempt, "basis": "reported", **{k: v for k, v in usage.items() if v is not None}}


def _apply_submit(run_dir: Path, state: dict[str, Any], task: dict[str, Any], result: Path,
                  usage: dict[str, Any] | None, *, error: str | None = None,
                  raw_text: str | None = None) -> dict[str, Any]:
    task["attempts"] += 1
    attempt = task["attempts"]
    limit = _attempt_limit(task)
    round_attempt = attempt - task.get("attempt_base", 0)
    final = round_attempt >= limit
    entry = _usage_entry(usage, attempt)
    if entry:
        task["usage"].append(entry)
    stamp = utc_now()
    task["submitted_at"] = stamp
    task["seconds"] = round(epoch(stamp) - epoch(task["leased_at"]), 1) if task.get("leased_at") else None
    raw = raw_text if error is not None else (result.read_text(encoding="utf-8") if result.is_file() else None)
    if error is None and raw is None:
        error = f"no result file at {result}"
    archive = state_dir(run_dir) / "raw"
    if raw is not None:
        (archive / f"{task['id']}.attempt-{attempt}.txt").write_text(raw, encoding="utf-8")
    value: dict[str, Any] | None = None
    flags: list[str] = []
    detail = task["kind"] in DETAIL_KINDS
    naming = task["kind"] in {"layer", "route"}
    if not (detail or naming or task["kind"] == "overview"):
        strict, normalize = _checks(run_dir, state, task)
    if error is None:
        try:
            value = checks.json_object(raw or "")
            if not (detail or naming or task["kind"] == "overview"):
                strict(value)
        except (ValueError, TypeError) as exc:
            error, value = f"schema_error:{exc}", None
    if detail:
        error, value, flags = detail_answers.settle_detail(run_dir, state, task, value, error, final)
    elif naming:
        error, value, flags = layer_tree.settle_layer(run_dir, state, task, value, error, final)
    elif task["kind"] == "overview":
        error, value, flags = _settle_overview(run_dir, state, task, value, error, final)
    elif error is not None and final:
        # Answers without delivered source or with provider truncation must
        # never be resurrected by the final-attempt normalizer.
        undelivered = set(task.get("undelivered_attempts") or []) | set(task.get("unsafe_attempts") or [])
        if error.startswith(("source_not_delivered", "output_limit")):
            undelivered.add(attempt)
        for number in range(attempt, task.get("attempt_base", 0), -1):
            if number in undelivered:
                continue
            candidate = archive / f"{task['id']}.attempt-{number}.txt"
            if not candidate.is_file():
                continue
            try:
                parsed = checks.json_object(candidate.read_text(encoding="utf-8"))
                flags = normalize(parsed)
                strict(parsed)
            except (ValueError, TypeError):
                continue
            value = parsed
            task["normalized_from"] = error
            error = None
            break
    task["lease"] = None
    label = f"{task['id']}" + (f" \"{task_title(state, task)}\"" if task["module"] is not None else "")
    timing = f" in {task['seconds']}s" if task["seconds"] is not None else ""
    if error is not None:
        task["errors"].append(error)
        if error.startswith("source_not_delivered"):
            task.setdefault("undelivered_attempts", []).append(attempt)
        if error.startswith("output_limit"):
            task.setdefault("unsafe_attempts", []).append(attempt)
        result.unlink(missing_ok=True)
        task["status"] = "failed" if final else "pending"
        if task["status"] == "failed":
            log_event(run_dir, "fail", f"{label} after {attempt} total attempts "
                   f"({round_attempt}/{limit} this round){timing}: {error[:300]}; "
                   "pending until the run is resumed", task=task["id"], error=error[:300],
                   attempt=attempt, round_attempt=round_attempt, attempt_limit=limit)
        else:
            log_event(run_dir, "reject", f"{label} attempt {attempt} ({round_attempt}/{limit} this round)"
                   f"{timing}: {error[:300]}; re-asking with this error",
                   task=task["id"], attempt=attempt, error=error[:300],
                   round_attempt=round_attempt, attempt_limit=limit)
        _maybe_render(run_dir, state, refresh=False)
        return {"accepted": False, "task": task["id"], "error": error[:1000],
                "attempts": attempt, "task_status": task["status"]}
    assert value is not None
    write_json(state_dir(run_dir) / "accepted" / f"{task['id']}.json", value)
    task["status"], task["flags"] = "done", flags
    task["output"] = f"host/accepted/{task['id']}.json"
    if flags:
        log_event(run_dir, "normalize", f"{label} attempt {attempt}: accepted after normalization: "
               + "; ".join(flags)[:600], task=task["id"], flags=flags)
    log_event(run_dir, "accept", f"{label} attempt {attempt}{timing} -> {task['output']}", task=task["id"],
           attempt=attempt)
    if task["kind"] == "review" and value["decision"] == "needs_repair" and value["issues"]:
        repair_id = f"repair_{task['module'] + 1}"
        if repair_id not in state["tasks"]:
            state["tasks"][repair_id] = new_task(repair_id, "repair", task["module"], issues=value["issues"])
            log_event(run_dir, "queue", f"{repair_id} for {len(value['issues'])} review finding(s)", task=repair_id)
        if state["review"] == "sample" and not state.get("review_escalated"):
            _escalate_review(run_dir, state, task, len(value["issues"]))
    elif task["kind"] in {"module", "repair"}:
        # Detail changed: drop whole-unit merges and ask again only the layer tasks it reaches.
        _drop_wholes(run_dir, state)
        layer_tree.detail_changed(run_dir, state, _detail_settled(state))
    # Queue the work this answer unlocks (the next layer, the overview) before the status is
    # computed: otherwise a run whose queued tasks are all done reads "complete" while its
    # tree is still missing layers.
    _prepare_layers(run_dir, state)
    _maybe_render(run_dir, state, force=task["kind"] == "overview")
    return {"accepted": True, "task": task["id"], "attempts": attempt, "task_status": "done",
            "normalized": bool(flags), "flags": flags}


def submit(run_dir: Path, task_id: str, *, result: Path | None = None, usage: dict[str, Any] | None = None,
           error: str | None = None, raw_text: str | None = None) -> dict[str, Any]:
    with locked_state(run_dir) as state:
        # Evidence is only consumed against the frozen snapshot.
        verified_context(run_dir, state)
        task = state["tasks"].get(task_id)
        if task is None:
            raise HostRunError(f"unknown task {task_id}")
        if task["status"] == "done":
            return {"accepted": True, "task": task_id, "already": True, **_summary(state)}
        if task["status"] == "failed":
            raise HostRunError(f"{task_id} failed after {task['attempts']} attempts; use `cbe host retry`")
        outcome = _apply_submit(run_dir, state, task, result or state_dir(run_dir) / "outbox" / f"{task_id}.json",
                                usage, error=error, raw_text=raw_text)
        return {**outcome, **_summary(state)}


def note_usage_unknown(run_dir: Path, task_id: str, attempt: int) -> None:
    """Record a completed script-driver call whose host reported no usage at all.

    Per-call source delivery could not be verified for it. The call is not
    failed on this, but the gap must be visible in STATUS.md."""
    with locked_state(run_dir) as state:
        state.setdefault("usage_unknown", []).append({"task": task_id, "attempt": attempt})
        log_event(run_dir, "usage", f"{task_id} attempt {attempt} reported no usage; "
               "per-call source delivery not verified", task=task_id, attempt=attempt)


# ---------------------------------------------------------------- status / resume


def _summary(state: dict[str, Any]) -> dict[str, Any]:
    tasks = list(state["tasks"].values())
    counts = dict(Counter(task["status"] for task in tasks))
    failed = [{"task": task["id"], "error": task["errors"][-1][:300]} for task in tasks
              if task["status"] == "failed"]
    leased = [task["id"] for task in tasks if task["status"] == "leased"]
    ready = _ready(state)
    run = state["run_dir"]
    if state["status"] == "complete":
        action = f"done; open {run}/docs/INDEX.md, then run `cbe host cost --run-dir {run}`"
    elif state["status"] == "partial" and state.get("partial_reason") == "source_not_embedded":
        action = (f"partial: source_not_embedded ({state.get('partial_detail', '')}); "
                  "source changed or could not be embedded from the frozen plan. "
                  "Create a new plan for the current source before generating documentation.")
    elif state["status"] == "partial" and state.get("partial_reason"):
        affected = ", ".join(row["task"] for row in failed) or state.get("partial_detail", "")
        again = (f"`cbe generate {state['repo']} --resume --run-dir {run}`" if state.get("driver") == "script"
                 else f"`cbe host resume --run-dir {run}` and continue with `cbe host next`")
        action = (f"partial: {state['partial_reason']} ({state.get('partial_detail', '')}); "
                  f"affected tasks: {affected}. Rejected answers were not published. Fix the cause, then {again}")
    elif state["status"] == "partial" and state.get("verify") and not state["verify"]["ok"] and not failed:
        names = ", ".join(row["check"] for row in state["verify"]["checks"] if not row["ok"])
        action = (f"partial: deterministic verification failed ({names}); inspect `cbe host verify --run-dir {run}`, "
                  "fix the cause and verify again")
    elif state["status"] == "partial":
        again = (f"`cbe generate {state['repo']} --resume --run-dir {run}`" if state.get("driver") == "script"
                 else f"`cbe host resume --run-dir {run}` and continue with `cbe host next`")
        action = (f"partial: docs are rendered and {len(failed)} task(s) are pending; fix the cause, then {again}")
    elif leased and not ready:
        action = "wait for the dispatched subagents, then submit each task"
    else:
        action = f"cbe host next --run-dir {run}"
    unknown = [f"{row['task']}#attempt-{row['attempt']}" for row in state.get("usage_unknown") or []]
    return {"status": state["status"], "counts": counts, "leased": leased, "failed": failed,
            "ready": len(ready), "next_action": action, "usage_unknown": unknown,
            **run_report.fallback_fields(state)}


def status(run_dir: Path) -> dict[str, Any]:
    with locked_state(run_dir) as state:
        rows = [{"task": task["id"], "title": task_title(state, task), "status": task["status"],
                 "attempts": task["attempts"], "seconds": task["seconds"], "output": task["output"],
                 "flags": len(task["flags"])} for task in state["tasks"].values()]
        return {"run_dir": state["run_dir"], "run_tag": state["run_tag"], "review": state["review"],
                "jobs": state["jobs"], "modules": len(state["modules"]), "tasks": rows,
                "progress_log": str(run_dir / "progress.log"), **_summary(state)}


def resume(run_dir: Path, *, owner: str | None = None, retry_failed: bool = True,
           graph_path: Path | None = None) -> dict[str, Any]:
    """Continue a run from its records: adopt finished outbox files, release lost
    leases, and (by default) give failed tasks fresh attempts.

    A ``graph_path`` passed on resume must be the same graph the plan froze; a
    different graph is rejected instead of silently ignored."""
    with locked_state(run_dir) as state:
        verified_context(run_dir, state)
        state.setdefault("runtime_environments", []).append(_runtime_environment())
        _auto_complete_empty_modules(run_dir, state)
        if graph_path is not None:
            frozen = state.get("context") or {}
            if not frozen.get("graph_present"):
                raise HostRunError("this run was planned without a graph; --graph cannot be added on resume")
            try:
                provided = json.loads(Path(graph_path).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise HostRunError(f"cannot read the --graph passed on resume: {exc}") from exc
            if context_digest(provided) not in (frozen.get("graph_digest"), frozen.get("graph_given")):
                raise HostRunError("the --graph passed on resume differs from the frozen graph; "
                                   "start a new plan to change the graph")
        if owner:
            state["host"] = owner
        changed = _drift(state)
        submitted, released, retried = [], [], []
        for task in list(state["tasks"].values()):
            if task["status"] != "leased":
                continue
            outbox = state_dir(run_dir) / "outbox" / f"{task['id']}.json"
            if outbox.is_file():
                submitted.append(_apply_submit(run_dir, state, task, outbox, None))
            else:
                task["status"], task["lease"] = "pending", None
                released.append(task["id"])
        if retry_failed and not changed:
            for task in state["tasks"].values():
                if task["status"] == "failed":
                    task["status"], task["attempt_base"] = "pending", task["attempts"]
                    retried.append(task["id"])
        if (released or retried) and state["status"] == "partial":
            state["status"] = "running"
        limits = {tid: _attempt_limit(state["tasks"][tid]) for tid in retried}
        log_event(run_dir, "resume", f"by {owner or state['host']}: adopted {[row['task'] for row in submitted]}, "
               f"released {released}, retrying {retried}"
               + (f"; fresh attempts {limits}" if limits else "")
               + (f"; {len(changed)} source file(s) changed" if changed else ""),
               submitted=[row["task"] for row in submitted], released=released, retried=retried,
               **({"attempt_limits": limits} if limits else {}))
        _maybe_render(run_dir, state, refresh=False)
        return {"submitted": submitted, "released": released, "retried": retried, "changed_sources": changed[:50],
                **({"warning": "sources changed since plan; `cbe stale --run-dir RUN` lists the affected "
                               "units and pages; start a new plan"} if changed else {}),
                **_summary(state)}


def retry(run_dir: Path, task_id: str) -> dict[str, Any]:
    with locked_state(run_dir) as state:
        chosen = [task for task in state["tasks"].values()
                  if task["status"] == "failed" and task_id in ("all", task["id"])]
        if not chosen:
            raise HostRunError(f"{task_id} is not a failed task")
        for task in chosen:
            # Keep the cumulative count: raw archives and cost rows stay per attempt.
            task["status"], task["attempt_base"] = "pending", task["attempts"]
            log_event(run_dir, "retry", f"{task['id']} gets {_attempt_limit(task)} fresh attempts",
                      task=task["id"], attempt_limit=_attempt_limit(task))
        if state["status"] == "partial":
            state["status"] = "running"
        return _summary(state)


def release(run_dir: Path, task_id: str | None = None) -> dict[str, Any]:
    with locked_state(run_dir) as state:
        released = []
        for task in state["tasks"].values():
            if task["status"] == "leased" and task_id in (None, task["id"]):
                task["status"], task["lease"] = "pending", None
                released.append(task["id"])
        if released:
            log_event(run_dir, "release", f"returned {released} to the queue", tasks=released)
        return {"released": released, **_summary(state)}


# ---------------------------------------------------------------- render / verify


def _maybe_render(run_dir: Path, state: dict[str, Any], *, force: bool = False, refresh: bool = True) -> None:
    """Render when the overview arrives, when nothing more can run, or to refresh rendered docs."""
    terminal = all(settled(state, task) for task in state["tasks"].values())
    if force or terminal or (refresh and state.get("rendered")):
        _render(run_dir, state)


def _mechanical_semantic_overview(state: dict[str, Any], tree: dict[str, Any]) -> dict[str, str]:
    nodes = tree.get("nodes") or []
    return {"overview": (f"This map covers {len(state['files'])} source files in {len(nodes)} semantic "
                         "nodes. The model-written overview is not available yet, so this summary is "
                         "generated mechanically from the responsibility tree.")}


def _escalate_review(run_dir: Path, state: dict[str, Any], task: dict[str, Any], issues: int) -> None:
    """A sampled batch with findings means this run's writing is not reliable: review every batch.

    Acceptance sampling's tightened inspection: a clean sample costs nothing extra; a sample with
    defects pays for full review. Batches without units (known empty) have nothing to review."""
    added = []
    for module in state["modules"]:
        review_id = f"review_{module['number'] + 1}"
        if review_id in state["tasks"] or "known_empty" in module_task(state, module["number"])["flags"]:
            continue
        state["tasks"][review_id] = new_task(review_id, "review", module["number"])
        added.append(review_id)
    state["review_escalated"] = {"from": task["id"], "issues": issues, "added": added}
    log_event(run_dir, "queue", f"{len(added)} more review(s): the sampled {task['id']} reported {issues} "
              "issue(s), so every batch is reviewed", task=task["id"], added=added)


def _pages_setting(state: dict[str, Any]) -> tuple[str, int]:
    """The page boundary this run renders with; older runs predate the setting."""
    rows = state.get("pages") or {}
    return (rows.get("mode") or page_budget.DEFAULT_PAGE_MODE,
            int(rows.get("budget") or page_budget.DEFAULT_PAGE_BUDGET))


def _render(run_dir: Path, state: dict[str, Any]) -> None:
    try:
        context = verified_context(run_dir, state)
        _auto_complete_empty_modules(run_dir, state)
        tree = semantic_tree(run_dir, state)
    except (HostRunError, symbols.SemanticError) as exc:
        state["render_error"] = str(exc)
        log_event(run_dir, "render", f"failed: {exc}", error=str(exc))
        return
    units, dispositions = semantic_units(run_dir, state)
    read_budget = run_report.read_budget(run_dir, state)
    basis = run_report.basis(run_dir, state, context)
    clustering = run_report.clustering_report(run_dir, state, context)
    pages_mode, page_budget_tokens = _pages_setting(state)
    if groups_by_files(state):
        pages_mode, page_budget_tokens = file_groups.MODE, int(state["groups"].get("page_max") or file_groups.PAGE_MAX)
    try:
        meta = docs.render(run_dir=run_dir, source_root=Path(state["repo"]),
                           inventory=state.get("inventory") or {}, units=units,
                           dispositions=dispositions, tree=tree,
                           index_notes=run_report.index_notes(run_dir, state, units, tree),
                           skipped_tests=run_report.skipped_tests_page(state),
                           overview=None if groups_by_files(state) else layer_tree.standing_overview(run_dir, state),
                           read_budget=read_budget,
                           clustering=clustering, graph=context.get("graph"), context=context, basis=basis,
                           source_tokens=sum(row["tokens"] for row in read_files(state)),
                           languages={row["path"]: row.get("language") or "unknown" for row in context["files"]},
                           build_page=_build_markdown(run_dir, state),
                           pages=pages_mode, page_budget_tokens=page_budget_tokens,
                           keep_pages=carry_over.kept_pages(state, pages_mode, page_budget_tokens))
    except symbols.SemanticError as exc:
        state["render_error"] = str(exc)
        log_event(run_dir, "render", f"failed: {exc}", error=str(exc))
        return
    state.pop("render_error", None)
    state["published"] = {"units": meta["units_rendered"], "nodes": meta["nodes"]}
    complete = all(task["status"] == "done" for task in state["tasks"].values()) and not state.get("partial_reason")
    state["status"], state["rendered"] = ("complete" if complete else "partial"), True
    if not complete and not all(settled(state, task) for task in state["tasks"].values()):
        state["status"] = "running"
    state["verify"] = verify_state(run_dir, state)
    if not state["verify"]["ok"] and state["status"] == "complete":
        state["status"] = "partial"
    summary = run_report.summary(run_dir, state, units=units, tree=tree, meta=meta, read_budget=read_budget,
                                 basis=basis, clustering=clustering)
    write_json(run_dir / "summary.json", summary)
    log_event(run_dir, "render", f"{summary['published_pages']} pages, status {state['status']}"
              + (f", pending {summary['pending']}" if summary["pending"] else "")
              + f", verify {'ok' if state['verify']['ok'] else 'has failures'} -> docs/INDEX.md",
              pages=summary["published_pages"], status=state["status"], verify_ok=state["verify"]["ok"])


def verify_state(run_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"check": name, "ok": bool(ok), **({"detail": detail} if detail else {})})

    unfinished = [task["id"] for task in state["tasks"].values() if task["status"] != "done"]
    check("all_tasks_done", not unfinished, unfinished[:20])
    try:
        verified_context(run_dir, state)
        check("frozen_context_intact", True)
    except HostRunError as exc:
        check("frozen_context_intact", False, str(exc)[:300])
    changed = _drift(state)
    check("sources_unchanged", not changed, changed[:20])
    planned = [row["path"] for row in read_files(state)]
    assigned = parts.covered_files(state["modules"], state["inventory"])
    duplicates = sorted({path for path in assigned if assigned.count(path) > 1})
    check("each_file_in_exactly_one_module", sorted(assigned) == sorted(planned) and not duplicates,
          {"planned": len(planned), "assigned": len(assigned), "duplicates": duplicates[:20]})
    try:
        current = {item.path for item in batching.scan(Path(state["repo"]), state.get("exclude") or ())}
    except batching.BatchingError as exc:
        current = set()
        check("rescan", False, str(exc))
    unplanned = sorted(current - {row["path"] for row in state["files"]})
    check("no_unplanned_source_files", not unplanned, unplanned[:20])
    if not (run_dir / "docs" / "INDEX.md").is_file() or not (run_dir / "catalog.json").is_file():
        check("semantic_rendered", False, "docs/INDEX.md or catalog.json is missing")
        return {"ok": False, "checks": checks}
    top_pm: list[dict[str, Any]] = []
    try:
        units, dispositions = semantic_units(run_dir, state)
        tree = semantic_tree(run_dir, state)
        top_pm = docs.program_made_top_level(tree)
        checks += docs.verify(run_dir, state.get("inventory") or {}, units, dispositions, tree)
        rows = [row for module in state["modules"] for row in detail_answers.batch_table(state, {"module": module["number"]})]
        flagged = {flag.removeprefix("unexplained: ") for task in state["tasks"].values() for flag in task.get("flags") or []}
        if (told := old_addresses.check_explained(run_dir, rows, dispositions, flagged)) is not None:
            check("earlier_symbols_explained", *told)
        if "test_files" in state:
            wrong = _test_index_errors(run_dir, state, units)
            check("test_code_indexed_not_explained", not wrong, wrong[:20])
    except (symbols.SemanticError, OSError, ValueError) as exc:
        check("semantic_checks", False, str(exc)[:300])
    result: dict[str, Any] = {
        "ok": all(row["ok"] for row in checks),
        "checks": checks,
        "program_made_top_level": top_pm,
    }
    if top_pm:
        result["warnings"] = [
            f"{len(top_pm)} top-level group(s) fell back to program-made descriptions: "
            + ", ".join(str(item["id"]) for item in top_pm[:12])
        ]
    return result


def _test_index_errors(run_dir: Path, state: dict[str, Any], units: dict[str, dict]) -> list[str]:
    """Test code that got onto a page or out of the catalog, and test links to nothing."""
    catalog = json.loads((run_dir / "catalog.json").read_text(encoding="utf-8"))
    symbols_of, owned = catalog["symbols"], indexed_tests(state)
    wrong = [f"{sid}: not indexed as test code" for sid in sorted(owned)
             if symbols_of.get(sid, {}).get("how") != "index_only"]
    wrong += [f"{uid}: a page explains test code" for uid, unit in units.items()
              if {uid, *(unit.get("members") or [])} & owned]
    return wrong + [f"{target}: tested_by names {row['test']}" for target, rows in (catalog.get("tested_by") or {}).items()
                    for row in rows if target not in symbols_of or target in owned or row["test"] not in owned]


def verify(run_dir: Path) -> dict[str, Any]:
    with locked_state(run_dir) as state:
        state["verify"] = verify_state(run_dir, state)
        write_json(state_dir(run_dir) / "verify.json", state["verify"])
        if state.get("rendered") and all(task["status"] == "done" for task in state["tasks"].values()):
            state["status"] = "complete" if state["verify"]["ok"] and not state.get("partial_reason") else "partial"
        summary_path = run_dir / "summary.json"
        if summary_path.is_file():
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            summary.update(status=state["status"], deterministic_checks_ok=state["verify"]["ok"])
            write_json(summary_path, summary)
        return {**state["verify"], **_agents_md(run_dir, state)} if state["verify"]["ok"] else state["verify"]


def _agents_md(run_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    """The lines that let the repository's later agents find this map (printed, never written)."""
    from cbe import AGENTS_MD_NOTE, agents_md_lines

    try:
        relative = run_dir.resolve().relative_to(Path(state["repo"]).resolve()).as_posix()
    except ValueError:
        return {"agents_md": {"note": "The run directory is outside the repository, so there is no "
                                      "repository-relative pointer to paste into AGENTS.md."}}
    return {"agents_md": {"note": AGENTS_MD_NOTE, "lines": agents_md_lines(relative)}}


def render(run_dir: Path, *, pages: str | None = None,
           page_budget_tokens: int | None = None) -> dict[str, Any]:
    """Render now, including placeholders for anything still pending.

    ``pages`` and ``page_budget_tokens`` re-cut the page boundary without touching
    the stored explanations; the choice is recorded in the run state, so ``verify``
    and later renders agree with the catalog."""
    with locked_state(run_dir) as state:
        if page_budget_tokens is not None and page_budget_tokens < 1:
            raise HostRunError("page budget must be at least one token")
        if pages or page_budget_tokens:
            mode, budget = _pages_setting(state)
            state["pages"] = {"mode": pages or mode, "budget": page_budget_tokens or budget}
        _render(run_dir, state)
        if state.get("render_error"):
            raise HostRunError(f"render failed: {state['render_error']}")
        return {"index": str(run_dir / "docs" / "INDEX.md"), "status": state["status"], "verify": state["verify"]}


def mark_partial(run_dir: Path, reason: str | None, detail: str = "") -> None:
    """Keep a finished run from reading "complete" when something outside the tasks says it is not.

    Set or clear ``reason``; the summary, STATUS.md and the render status follow it."""
    with locked_state(run_dir) as state:
        if state.get("partial_reason") == reason and state.get("partial_detail", "") == detail:
            return
        if reason:
            state["partial_reason"], state["partial_detail"] = reason, detail
            log_event(run_dir, "partial", f"{reason}: {detail}", reason=reason)
        else:
            state.pop("partial_reason", None)
            state.pop("partial_detail", None)
        if state.get("rendered"):
            _render(run_dir, state)


def finish(run_dir: Path) -> dict[str, Any]:
    """Make sure the docs reflect the current state; return the run summary."""
    with locked_state(run_dir) as state:
        if not state.get("rendered") or state["status"] == "running":
            _render(run_dir, state)
        summary_path = run_dir / "summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
        return {**summary, **_summary(state), "render_error": state.get("render_error")}
