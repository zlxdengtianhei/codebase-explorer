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

from cbe import batching, detail_answers, usage
from cbe.api_completion import FIELDS, CSV_LOCK, invoke
from cbe.model_settings import (DEFAULT_API_CONFIG, build_page_tokens, explicit_effort, load_config,
                                task_overrides)


class GenerateError(ValueError):
    pass


#: ``--groups``: ``layers`` (the default: the model groups the units layer by layer) or ``files``
#: (pages follow the repository's folders and files, ``cbe.file_groups``; off unless given).
GROUP_MODES = ("layers", "files")


class SourceNotEmbedded(GenerateError):
    """A script-driver prompt lacks a source body it must embed before any model call.

    The v2.1.0 failure mode: modules were rebuilt from run state that keeps
    digests, not text, so every prompt named the files but carried empty bodies.
    """


class GapSourceMissing(SourceNotEmbedded):
    """A gap-fill re-ask whose symbols have no source text: only that task is closed, the run goes on."""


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
            raise GapSourceMissing("the gap-fill prompt carries no source text; the model was not called")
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
        if part or "test_tokens" in row:  # not the whole file: every chunk it has to hold, verbatim
            context = json.loads((run_dir / "context.json").read_text(encoding="utf-8"))
            missing = [c["id"] for c in context["chunks"] if (c["id"] in set(part["ids"]) if part else
                       c["path"] == path and not c.get("index_only")) and c["text"] not in prompt]
            if missing:
                raise SourceNotEmbedded(f"{path}: {'part %(index)s of %(count)s' % part if part else 'the prompt'} lacks "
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


def _check_run_request(run_dir: Path, *, model: str, resume: bool, update_from: Path | None,
                       explain_depth: float | None = None, groups: str | None = None,
                       page_briefs: bool = False, explain_tests: bool = False) -> None:
    """Refuse a run that cannot start: no model, a run directory that does not fit the request,
    or an explain-depth share out of range."""
    if not model:
        raise GenerateError("generate needs a model name (--model)")
    has_state = (run_dir / "host" / "state.json").is_file()
    if resume and not has_state:
        raise GenerateError("nothing to resume: the run directory has no run state")
    if explain_depth is not None:
        from cbe import deepen
        if not 0 < explain_depth <= deepen.MAX_SHARE:
            raise GenerateError(f"--explain-depth takes a share of units in (0, {deepen.MAX_SHARE}]")
    if resume and explain_tests:
        raise GenerateError("--explain-tests is chosen when a run starts; it cannot be combined with --resume")
    if resume and update_from is not None:
        raise GenerateError("--update starts a new run; it cannot be combined with --resume")
    if groups is not None and groups not in GROUP_MODES:
        raise GenerateError(f"--groups takes one of {', '.join(GROUP_MODES)}")
    if groups == "files" and page_briefs:
        raise GenerateError("--groups files writes each page's overview itself; drop --page-briefs")
    if not resume and ((run_dir / "calls.csv").exists() or has_state):
        raise GenerateError("run directory already contains a run; pass --resume or choose a fresh run directory")


def _groups_of(update_from: Path | None) -> str | None:
    """``files`` when the run ``--update`` starts from grouped by files: the new run keeps it."""
    path = update_from / "host" / "state.json" if update_from is not None else None
    if path is None or not path.is_file():
        return None
    return "files" if (json.loads(path.read_text(encoding="utf-8")).get("groups") or {}).get("mode") == "files" else None


def _run_config(run_dir: Path, config: Path | None) -> Path:
    """The API config file: the given one, or the run's own copy of the defaults (written once)."""
    run_dir.mkdir(parents=True, exist_ok=True)
    if config is None:
        config = run_dir / "api-completion.json"
        if not config.is_file():
            config.write_text(json.dumps(DEFAULT_API_CONFIG, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return config
    config = config.resolve()
    if not config.is_file():
        raise GenerateError("config file does not exist")
    return config


def _checked_prompt(run_dir: Path, task: str) -> tuple[str | None, SourceNotEmbedded | None]:
    """The task's completion prompt, or why it must not be sent (the run is then marked partial).

    A gap-fill with no source to send is not a reason to stop the run: the task is closed with
    the units it already has, its gaps stay unexplained and recorded, and the prompt is ``None``."""
    from cbe import host_run

    try:
        prompt, prompt_source = host_run.completion_prompt(run_dir, task)
        _verify_embedded_source(run_dir, task, prompt, prompt_source)
        return prompt, None
    except GapSourceMissing as exc:
        host_run.submit(run_dir, task, error=f"{detail_answers.GAP_SOURCE_MISSING}: {exc}")
        return None, None
    except (SourceNotEmbedded, host_run.HostRunError, OSError) as exc:
        # The prompt cannot carry this module's source (unreadable,
        # drifted, or bodies missing), so the model must not be
        # called; stop the run instead of paying for documentation
        # written from file names.
        preflight = exc if isinstance(exc, SourceNotEmbedded) else SourceNotEmbedded(str(exc))
        host_run.mark_partial(run_dir, "source_not_embedded", str(preflight))
        return "", preflight


def _send_batch(run_dir: Path, batch: list[dict[str, Any]], review: str,
                send: Any) -> tuple[SourceNotEmbedded | None, bool]:
    """Send each leased task's checked prompt; stop at the first pre-flight failure. Returns that
    failure and whether a task was closed without a call (a gap-fill with no source frees its slot)."""
    closed = False
    for item in batch:
        prompt, preflight = _checked_prompt(run_dir, item["task"])
        if preflight is not None:
            return preflight, closed
        if prompt is None:
            closed = True
            continue
        send(item, _csv_task(item["task"], review), prompt)
    return None, closed


def _hand_in(run_dir: Path, csv_path: Path, item: dict[str, Any], csv_task: str, completion: Any) -> None:
    """Submit one finished call (its answer or its error); the CSV row shows what the check found."""
    from cbe import host_run

    if completion.error:
        host_run.submit(run_dir, item["task"], error=completion.error, raw_text=completion.raw_text or None)
        return
    delivery = _call_delivery_problem(run_dir, item["task"], completion.usage)
    if delivery is not None:
        # The model never saw this prompt's source, so its answer
        # is not accepted; the retry/partial logic takes over.
        host_run.submit(run_dir, item["task"], error=delivery, raw_text=completion.raw_text or None)
        _mark_result(csv_path, csv_task, item["attempt"], "source_not_delivered")
        return
    if completion.usage is None:
        host_run.note_usage_unknown(run_dir, item["task"], item["attempt"])
    Path(item["output_file"]).write_text(completion.raw_text, encoding="utf-8")
    outcome = host_run.submit(run_dir, item["task"])
    if not outcome["accepted"] and outcome["error"].startswith(("schema_error", "incomplete")):
        # The host call completed; its CSV row must still show the check failure.
        _mark_result(csv_path, csv_task, item["attempt"], outcome["error"].split(":", 1)[0])
    elif outcome.get("normalized"):
        _mark_result(csv_path, csv_task, item["attempt"], "normalized")


def _write_summary(run_dir: Path, result: dict[str, Any], *, stopped: str | None, model: str,
                   cost: dict[str, Any], wall_seconds: float, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """The script driver's summary.json: the run's own summary plus this driver's calls and cost."""
    summary = {**result, "status": result.get("status", "partial"),
               "stopped": stopped, "wall_seconds": wall_seconds,
               "run_dir": str(run_dir), "index": str(run_dir / "docs" / "INDEX.md"),
               "progress_log": str(run_dir / "progress.log"), "host": "api", "model": model,
               "input_token_basis": "provider prompt_tokens minus cached_tokens; cache reported separately",
               **cost, **(extra or {})}
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def _start_run(repo: Path, run_dir: Path, settings: dict[str, Any], *, resume: bool, review: str, jobs: int,
               graph_path: Path | None, build_tokens: int | None, build_facts: bool,
               update_from: Path | None, groups: str | None = None,
               explain_tests: bool = False) -> tuple[str, bool]:
    """Plan a new run, or resume one (re-reading the build page's or the build facts' inputs first
    when asked). Returns the run's review mode and whether it groups by folders and files.

    ``groups="files"`` makes the pages follow the repository's folders and files instead of the
    model's layers (``cbe.file_groups``); ``--update`` from such a run keeps it, and a resume with
    it switches the run (a finished one renders again)."""
    from cbe import host_run

    _plan_or_resume(repo, run_dir, settings, resume=resume, review=review, jobs=jobs, graph_path=graph_path,
                    build_tokens=build_tokens, build_facts=build_facts, update_from=update_from, groups=groups,
                    explain_tests=explain_tests)
    state = json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))
    return state["review"], host_run.groups_by_files(state)


def _plan_or_resume(repo: Path, run_dir: Path, settings: dict[str, Any], *, resume: bool, review: str, jobs: int,
                    graph_path: Path | None, build_tokens: int | None, build_facts: bool,
                    update_from: Path | None, groups: str | None, explain_tests: bool) -> None:
    from cbe import host_run

    if resume:
        if build_tokens is not None:
            host_run.refresh_build(run_dir, build_tokens)
        elif build_facts:
            host_run.refresh_build_facts(run_dir)
        host_run.use_groups(run_dir, groups)
        host_run.resume(run_dir, owner="api", graph_path=graph_path)
        return
    if build_tokens is None:
        build_tokens = build_page_tokens(settings)
        if build_facts and build_tokens is not None:
            raise GenerateError("--build-facts and the config key build_page are alternatives; "
                                "set build_page to false or drop --build-facts")
    host_run.plan(repo, run_dir, review=review, jobs=jobs, host="api", driver="script",
                  graph_path=graph_path, build_tokens=build_tokens,
                  batch_target_tokens=settings.get("batch_target_tokens", batching.TARGET_TOKENS),
                  batch_max_tokens=settings.get("batch_max_tokens", batching.MAX_TOKENS),
                  update_from=update_from, build_facts_page=build_facts, groups=groups, explain_tests=explain_tests)


def _after_passes(run_dir: Path, *, model: str, config: Path, timeout: int, jobs: int,
                  overrides: dict[str, Any], effort: str | None, explain_depth: float | None,
                  page_briefs: bool, forms: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """The optional passes after a finished run; each re-renders the docs. Returns the run's
    summary after them and their own results.

    ``explain_depth`` (a share of all units, ``cbe.deepen``) runs first: the key units are
    rewritten deeper. Off when ``None``. ``page_briefs`` (``cbe.page_briefs``) runs next: a
    "How it works" section per page and the main flows on INDEX.md. Off unless set. With
    ``resume=True`` on ``generate`` either pass is added to a finished run. ``forms`` (a
    ``--groups files`` run, ``cbe.group_overview``) runs last: each page's name and overview, each
    section's and the repository's overview; answers already given are kept.
    """
    from cbe import host_run

    extra: dict[str, Any] = {}
    if explain_depth is not None:
        from cbe import deepen
        extra["explain_depth"] = deepen.run(
            run_dir, invoke=invoke, model=model, config=config, timeout=timeout,
            overrides={**overrides, **task_overrides(model, "deepen", effort)} or None,
            share=explain_depth, jobs=jobs)
        host_run.render(run_dir)
    if page_briefs:
        from cbe import page_briefs as briefs_pass
        extra["page_briefs"] = briefs_pass.run(
            run_dir, invoke=invoke, model=model, config=config, timeout=timeout,
            overrides={**overrides, **task_overrides(model, "briefs", effort)} or None, jobs=jobs)
        host_run.render(run_dir)
    if forms:
        from cbe import group_overview
        extra["groups_files"] = group_overview.run(
            run_dir, invoke=invoke, model=model, config=config, timeout=timeout,
            overrides={**overrides, **task_overrides(model, "forms", effort)} or None, jobs=jobs)
        host_run.render(run_dir)
    return host_run.finish(run_dir), extra


def generate(repo: Path, run_dir: Path, *, model: str, config: Path | None = None,
             jobs: int = 4, review: str | None = None, timeout: int | None = None,
             resume: bool = False, effort: str | None = None,
             graph_path: Path | None = None, api_base_url: str | None = None,
             api_key_env: str | None = None, default_timeout: int = 360,
             build_tokens: int | None = None, update_from: Path | None = None,
             explain_depth: float | None = None, build_facts: bool = False, page_briefs: bool = False,
             groups: str | None = None, explain_tests: bool = False) -> dict[str, Any]:
    """Script driver: the shared run state, with each task as one tool-free completion.

    ``build_tokens`` (or the config key ``build_page``: true or a token count) adds the
    BUILD.md task; off when both are unset. ``build_facts`` (only without a build page) writes
    BUILD.md from the program-read facts alone, with no task and no model call. With
    ``resume=True``, an explicit ``build_tokens`` re-reads the build page's inputs and reruns only
    that task. A task failure never voids the run. Finished modules render; failed parts stay
    pending in the run state, and ``resume=True`` continues the same run.

    Two hard delivery checks guard every call: a pre-flight that each prompt
    really embeds its module's source (``SourceNotEmbedded`` stops the run
    before the call is spent), and a per-call token check that rejects answers
    whose reported input is under half the embedded source.

    ``explain_depth`` and ``page_briefs`` add the optional passes after the run (``_after_passes``).
    ``explain_tests`` explains test code like the rest (``host_run.plan``); it is a choice of a new run.
    """
    from cbe import host_run

    review = review or host_run.DEFAULT_REVIEW
    repo, run_dir = repo.resolve(), run_dir.resolve()
    if not repo.is_dir():
        raise GenerateError("repository root is not a directory")
    if jobs < 1 or default_timeout < 1 or review not in host_run.REVIEW_MODES or (timeout is not None and timeout < 1):
        raise GenerateError("jobs and timeout must be positive; review must be none, sample, or all")
    _check_run_request(run_dir, model=model, resume=resume, update_from=update_from, explain_depth=explain_depth,
                       groups=(groups := groups or _groups_of(update_from)), page_briefs=page_briefs, explain_tests=explain_tests)
    config = _run_config(run_dir, config)
    settings = load_config(config, model)
    # Keep the historical Python default (360) and CLI default (420), while
    # distinguishing an explicit --timeout from a model/config default.
    timeout = timeout if timeout is not None else settings.get("timeout", default_timeout)
    # Apply the CLI overrides in memory only: never copy a user config that
    # may carry an auth header into the run directory.
    api_overrides = {key: value for key, value in (("base_url", api_base_url), ("api_key_env", api_key_env)) if value}
    # What the user chose (config file, then --effort) wins over the per-task defaults.
    chosen_effort = explicit_effort(config, effort)
    previous_wall = 0.0
    if resume and (run_dir / "summary.json").is_file():
        previous_wall = json.loads((run_dir / "summary.json").read_text(encoding="utf-8")).get("wall_seconds", 0)
    started = time.monotonic()
    review, forms = _start_run(repo, run_dir, settings, resume=resume, review=review, jobs=jobs, graph_path=graph_path,
                               build_tokens=build_tokens, build_facts=build_facts, update_from=update_from, groups=groups,
                               explain_tests=explain_tests)
    csv_path = run_dir / "calls.csv"
    stopped: str | None = None
    limit_streak, pause_until = 0, 0.0
    active: dict[Any, tuple[dict[str, Any], str]] = {}
    preflight: SourceNotEmbedded | None = None
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        def send(item: dict[str, Any], csv_task: str, prompt: str) -> None:
            overrides = {**api_overrides, **task_overrides(model, item["task"], chosen_effort)}
            future = pool.submit(invoke, task=csv_task, attempt=item["attempt"], prompt=prompt, run_dir=run_dir,
                                 model=model, config=config, timeout=timeout, csv_path=csv_path,
                                 overrides=overrides or None)
            active[future] = (item, csv_task)

        while True:
            paused = bool(pause_until) and time.monotonic() < pause_until
            closed = False  # a task closed without a call (a gap-fill with no source) frees its slot
            if stopped is None and preflight is None and len(active) < jobs and not paused:
                try:
                    batch = host_run.next_tasks(run_dir, limit=jobs - len(active), owner="api")["tasks"]
                except host_run.HostRunError as exc:
                    # Dispatch itself refused the task (a listed source is
                    # missing, unreadable, or drifted); stop the same way.
                    preflight = SourceNotEmbedded(str(exc))
                    host_run.mark_partial(run_dir, "source_not_embedded", str(preflight))
                    batch = []
                if preflight is None:  # dispatch itself may have refused the batch above
                    preflight, closed = _send_batch(run_dir, batch, review, send)
            if not active:
                if stopped is None and preflight is None and (paused or closed):
                    _sleep(max(pause_until - time.monotonic(), 0.0) if paused else 0.0)
                    continue
                break
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                item, csv_task = active.pop(future)
                try:
                    completion = future.result()
                except Exception as exc:  # noqa: BLE001 - one broken call must not void the run
                    host_run.submit(run_dir, item["task"], error=f"driver_error:{exc}")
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
                _hand_in(run_dir, csv_path, item, csv_task, completion)
                if completion.error == "provider_auth":
                    stopped = completion.error
    if stopped or preflight is not None:
        host_run.release(run_dir)
    cost = (usage.script_cost(run_dir, price=settings.get("price_per_million"))
            if csv_path.is_file() else {"calls": 0})
    if preflight is None:
        host_run.mark_partial(run_dir, *_delivery_problem(run_dir))
    result, extra = host_run.finish(run_dir), {}
    if stopped is None and preflight is None and (explain_depth is not None or page_briefs or forms):
        result, extra = _after_passes(run_dir, model=model, config=config, timeout=timeout, jobs=jobs,
                                      overrides=api_overrides, effort=chosen_effort,
                                      explain_depth=explain_depth, page_briefs=page_briefs, forms=forms)
        cost = usage.script_cost(run_dir, price=settings.get("price_per_million"))
    summary = _write_summary(run_dir, result, stopped=stopped, model=model, cost=cost,
                             wall_seconds=round(previous_wall + time.monotonic() - started, 3), extra=extra)
    if preflight is not None:
        raise preflight
    return summary


