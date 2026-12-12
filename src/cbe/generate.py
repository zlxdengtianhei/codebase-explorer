"""Script-driven, single-turn codebase documentation generation.

The controller is ordinary Python: there is no model parent session and no
per-task native handoff. Every host completion is a fresh, tool-free session.
"""

from __future__ import annotations

import csv
import hashlib
import json
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from cbe import batching, usage
from cbe.api_completion import FIELDS, CSV_LOCK, invoke
from cbe.model_settings import (DEFAULT_API_CONFIG, build_page_tokens, explicit_effort, load_config,
                                task_overrides)


class GenerateError(ValueError):
    pass


class SourceNotEmbedded(GenerateError):
    """A script-driver prompt lacks a source body it must embed before any model call.

    The v2.1.0 failure mode: modules were rebuilt from run state that keeps
    digests, not text, so every prompt named the files but carried empty bodies.
    """


# Module and repair detail tasks allow 3 answers; other tasks allow 2 (see
# host_run). The provider's own pushback (HTTP 429/502/503/504) is waited out inside the
# call and never uses an answer attempt. A task whose call still ends in
# ``provider_limit`` goes back to the queue and the whole run pauses; the run
# stops only after this many such calls in a row with no response in between.
LIMIT_STREAK_STOP = 3
LIMIT_PAUSE_SECONDS = 60
_sleep = time.sleep


def _mark_result(csv_path: Path, task: str, attempt: int, result: str) -> None:
    # This runs after invoke has appended its row. Other workers may append
    # rows meanwhile, so rewrite under the same lock invoke uses.
    with CSV_LOCK:
        with csv_path.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        for row in reversed(rows):
            if row["task"] == task and row["attempt"] == str(attempt):
                row["result"] = result
                break
        with csv_path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)


# A script completion has no file tools, so the model must have been sent the source text. If the
# model reports far fewer input tokens than the source it was sent, it never saw the code.
DELIVERY_FLOOR = 0.5


def _delivery_problem(run_dir: Path) -> tuple[str | None, str]:
    """Report delivery failure only when a source-bearing call proved it.

    Failed calls have no reported usage. Comparing their missing counts to all
    source sent confuses timeout/provider failures with missing source.
    """
    state = json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))
    failures = [(task_id, task["errors"][-1]) for task_id, task in state["tasks"].items()
                if task["status"] == "failed" and task["errors"]
                and task["errors"][-1].startswith("source_not_delivered")]
    if failures:
        return "source_not_delivered", "; ".join(f"{task}: {error}" for task, error in failures)
    return None, ""


# Tasks whose prompt embeds source bodies; tree naming and system prompts embed none.
SOURCE_TASK_KINDS = ("module", "repair", "review")


def _embedded_paths(state: dict[str, Any], task_id: str) -> list[str]:
    """Module file paths a task's prompt must embed; empty when it embeds none."""
    task = state["tasks"][task_id]
    if task["kind"] not in SOURCE_TASK_KINDS:
        return []
    return list(state["modules"][task["module"]]["files"])


def _verify_embedded_source(run_dir: Path, task_id: str, prompt: str,
                            source_tokens: int | None = None) -> None:
    """Pre-flight before each script-driver model call: every file the task's
    prompt must embed is present in the prompt with its full body, read back
    from disk and checked against the plan digest.

    Under the semantic mainline the prompt embeds the frozen context chunks
    rather than whole files, so the check is that each of the task's chunks is
    present verbatim in the prompt. Raises :class:`SourceNotEmbedded` naming the
    file, so the run stops before the call is spent."""
    state = json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))
    paths = _embedded_paths(state, task_id)
    if not paths:
        return
    if "SYMBOLS STILL WITHOUT A DETAIL" in prompt:
        # A gap-fill re-ask carries only the affected symbols' source blocks by design.
        if not source_tokens:
            raise SourceNotEmbedded("the gap-fill prompt carries no source text; the model was not called")
        return
    planned = {row["path"]: row for row in state["files"]}
    repo = Path(state["repo"])
    part = state["modules"][state["tasks"][task_id]["module"]].get("part")
    for path in paths:
        row = planned[path]
        try:
            raw = (repo / path).read_bytes()
        except OSError as exc:
            raise SourceNotEmbedded(f"{path}: cannot be read ({exc.strerror or exc})") from exc
        if hashlib.sha256(raw).hexdigest() != row["digest"]:
            raise SourceNotEmbedded(f"{path}: changed since the plan (digest mismatch)")
        body = raw.decode("utf-8")
        if not body and not row["tokens"]:
            continue  # an empty file embeds nothing by design
        if part:  # one part of a long file: every chunk of the part, verbatim
            context = json.loads((run_dir / "context.json").read_text(encoding="utf-8"))
            missing = [c["id"] for c in context["chunks"] if c["id"] in set(part["ids"]) and c["text"] not in prompt]
            if missing:
                raise SourceNotEmbedded(f"{path}: part {part['index']} of {part['count']} lacks "
                                        f"{len(missing)} chunk(s) in the prompt, e.g. {missing[0]}; the model was not called")
            continue
        if body not in prompt:
            raise SourceNotEmbedded(
                f"{path}: not embedded in the prompt ({row['tokens']} planned tokens); the model was not called")


def _call_delivery_problem(run_dir: Path, task_id: str,
                           usage: dict[str, int | None] | None) -> str | None:
    """Per-call delivery check: reject an answer unless the model reported at
    least the delivery floor of the source tokens embedded in its own prompt.

    Returns None when the call is fine or nothing was reported (the caller
    records ``usage_unknown`` for silent hosts instead of failing)."""
    if not usage:
        return None
    state = json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))
    paths = _embedded_paths(state, task_id)
    if not paths:
        return None
    task = state["tasks"].get(task_id) or {}
    sent = (task.get("sent") or [{}])[-1].get("source_tokens") or 0
    reported = (usage.get("input") or 0) + (usage.get("cache") or 0)
    if sent <= 0 or reported >= DELIVERY_FLOOR * sent:
        return None
    return (f"source_not_delivered: reported {reported} input tokens (input + cache-read) "
            f"against the {sent} source tokens embedded in this prompt")


def _csv_task(task_id: str, review: str) -> str:
    """Keep calls.csv task names comparable with earlier script runs."""
    if task_id == "overview":
        return "overview"
    if review == "sample" and task_id.startswith(("review_", "repair_")):
        return "sample_review" if task_id.startswith("review_") else "sample_repair"
    return task_id


def generate(repo: Path, run_dir: Path, *, model: str, config: Path | None = None,
             jobs: int = 4, review: str | None = None, timeout: int | None = None,
             resume: bool = False, effort: str | None = None,
             graph_path: Path | None = None, api_base_url: str | None = None,
             api_key_env: str | None = None, default_timeout: int = 360,
             build_tokens: int | None = None, update_from: Path | None = None) -> dict[str, Any]:
    """Script driver: the shared run state, with each task as one tool-free completion.

    ``build_tokens`` (or the config key ``build_page``: true or a token count) adds the
    BUILD.md task; off when both are unset. With ``resume=True``, an explicit ``build_tokens``
    re-reads the build page's inputs and reruns only that task. A task failure never voids the
    run. Finished modules render; failed parts stay pending in the run state, and ``resume=True``
    continues the same run.

    Two hard delivery checks guard every call: a pre-flight that each prompt
    really embeds its module's source (``SourceNotEmbedded`` stops the run
    before the call is spent), and a per-call token check that rejects answers
    whose reported input is under half the embedded source.
    """
    from cbe import host_run

    review = review or host_run.DEFAULT_REVIEW
    repo, run_dir = repo.resolve(), run_dir.resolve()
    if not repo.is_dir():
        raise GenerateError("repository root is not a directory")
    if jobs < 1 or default_timeout < 1 or review not in host_run.REVIEW_MODES or (timeout is not None and timeout < 1):
        raise GenerateError("jobs and timeout must be positive; review must be none, sample, or all")
    if not model:
        raise GenerateError("generate needs a model name (--model)")
    has_state = (run_dir / "host" / "state.json").is_file()
    if resume and not has_state:
        raise GenerateError("nothing to resume: the run directory has no run state")
    if resume and update_from is not None:
        raise GenerateError("--update starts a new run; it cannot be combined with --resume")
    if not resume and ((run_dir / "calls.csv").exists() or has_state):
        raise GenerateError("run directory already contains a run; pass --resume or choose a fresh run directory")
    run_dir.mkdir(parents=True, exist_ok=True)
    if config is None:
        config = run_dir / "api-completion.json"
        if not config.is_file():
            config.write_text(json.dumps(DEFAULT_API_CONFIG, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        config = config.resolve()
        if not config.is_file():
            raise GenerateError("config file does not exist")
    api_overrides: dict[str, Any] = {}
    settings = load_config(config, model)
    # Keep the historical Python default (360) and CLI default (420), while
    # distinguishing an explicit --timeout from a model/config default.
    timeout = timeout if timeout is not None else settings.get("timeout", default_timeout)
    # Apply the CLI overrides in memory only: never copy a user config that
    # may carry an auth header into the run directory.
    if api_base_url:
        api_overrides["base_url"] = api_base_url
    if api_key_env:
        api_overrides["api_key_env"] = api_key_env
    # What the user chose (config file, then --effort) wins over the per-task defaults.
    chosen_effort = explicit_effort(config, effort)
    previous_wall = 0.0
    if resume and (run_dir / "summary.json").is_file():
        previous_wall = json.loads((run_dir / "summary.json").read_text(encoding="utf-8")).get("wall_seconds", 0)
    started = time.monotonic()
    if resume:
        if build_tokens is not None:
            host_run.refresh_build(run_dir, build_tokens)
        host_run.resume(run_dir, owner="api", graph_path=graph_path)
    else:
        host_run.plan(repo, run_dir, review=review, jobs=jobs, host="api", driver="script",
                      graph_path=graph_path, build_tokens=build_tokens if build_tokens is not None
                      else build_page_tokens(settings),
                      batch_target_tokens=settings.get("batch_target_tokens", batching.TARGET_TOKENS),
                      batch_max_tokens=settings.get("batch_max_tokens", batching.MAX_TOKENS),
                      update_from=update_from)
    review = json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))["review"]
    csv_path = run_dir / "calls.csv"
    stopped: str | None = None
    limit_streak, pause_until = 0, 0.0
    active: dict[Any, tuple[dict[str, Any], str]] = {}
    preflight: SourceNotEmbedded | None = None
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        while True:
            paused = bool(pause_until) and time.monotonic() < pause_until
            if stopped is None and preflight is None and len(active) < jobs and not paused:
                try:
                    batch = host_run.next_tasks(run_dir, limit=jobs - len(active), owner="api")["tasks"]
                except host_run.HostRunError as exc:
                    # Dispatch itself refused the task (a listed source is
                    # missing, unreadable, or drifted); stop the same way.
                    preflight = SourceNotEmbedded(str(exc))
                    host_run.mark_partial(run_dir, "source_not_embedded", str(preflight))
                    batch = []
                for item in batch:
                    csv_task = _csv_task(item["task"], review)
                    try:
                        prompt, prompt_source = host_run.completion_prompt(run_dir, item["task"])
                        _verify_embedded_source(run_dir, item["task"], prompt, prompt_source)
                    except (SourceNotEmbedded, host_run.HostRunError, OSError) as exc:
                        # The prompt cannot carry this module's source (unreadable,
                        # drifted, or bodies missing), so the model must not be
                        # called; stop the run instead of paying for documentation
                        # written from file names.
                        preflight = exc if isinstance(exc, SourceNotEmbedded) else SourceNotEmbedded(str(exc))
                        host_run.mark_partial(run_dir, "source_not_embedded", str(preflight))
                        break
                    future = pool.submit(invoke, task=csv_task, attempt=item["attempt"],
                                         prompt=prompt,
                                         run_dir=run_dir, model=model, config=config,
                                         timeout=timeout, csv_path=csv_path,
                                         overrides={**api_overrides,
                                                    **task_overrides(model, item["task"],
                                                                     chosen_effort)} or None)
                    active[future] = (item, csv_task)
            if not active:
                if stopped is None and preflight is None and paused:
                    _sleep(max(pause_until - time.monotonic(), 0.0))
                    continue
                break
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                item, csv_task = active.pop(future)
                try:
                    completion = future.result()
                except Exception as exc:  # noqa: BLE001 - one broken call must not void the run
                    outcome = host_run.submit(run_dir, item["task"], error=f"driver_error:{exc}")
                    continue
                if completion.error == "provider_limit":
                    # Not an answer: back to the queue without using an attempt.
                    host_run.release(run_dir, item["task"])
                    limit_streak += 1
                    if limit_streak >= LIMIT_STREAK_STOP:
                        stopped = "provider_limit"
                    else:
                        pause_until = max(pause_until, time.monotonic() + LIMIT_PAUSE_SECONDS)
                    continue
                limit_streak = 0
                if completion.error:
                    outcome = host_run.submit(run_dir, item["task"], error=completion.error,
                                              raw_text=completion.raw_text or None)
                    if completion.error == "provider_auth":
                        stopped = completion.error
                    continue
                delivery = _call_delivery_problem(run_dir, item["task"], completion.usage)
                if delivery is not None:
                    # The model never saw this prompt's source, so its answer
                    # is not accepted; the retry/partial logic takes over.
                    outcome = host_run.submit(run_dir, item["task"], error=delivery,
                                              raw_text=completion.raw_text or None)
                    _mark_result(csv_path, csv_task, item["attempt"], "source_not_delivered")
                    continue
                if completion.usage is None:
                    host_run.note_usage_unknown(run_dir, item["task"], item["attempt"])
                Path(item["output_file"]).write_text(completion.raw_text, encoding="utf-8")
                outcome = host_run.submit(run_dir, item["task"])
                if not outcome["accepted"] and outcome["error"].startswith(("schema_error", "incomplete")):
                    # The host call completed; its CSV row must still show the check failure.
                    _mark_result(csv_path, csv_task, item["attempt"], outcome["error"].split(":", 1)[0])
                elif outcome.get("normalized"):
                    _mark_result(csv_path, csv_task, item["attempt"], "normalized")
    if stopped or preflight is not None:
        host_run.release(run_dir)
    cost = (usage.script_cost(run_dir, price=settings.get("price_per_million"))
            if csv_path.is_file() else {"calls": 0})
    if preflight is None:
        host_run.mark_partial(run_dir, *_delivery_problem(run_dir))
    result = host_run.finish(run_dir)
    summary = {**result, "status": result.get("status", "partial"),
               "stopped": stopped, "wall_seconds": round(previous_wall + time.monotonic() - started, 3),
               "run_dir": str(run_dir), "index": str(run_dir / "docs" / "INDEX.md"),
               "progress_log": str(run_dir / "progress.log"), "host": "api", "model": model,
               "input_token_basis": "provider prompt_tokens minus cached_tokens; cache reported separately",
               **cost}
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if preflight is not None:
        raise preflight
    return summary


