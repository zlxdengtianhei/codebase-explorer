"""The module tree the model makes from the detail, one layer at a time (design 2.3).

Which layer tasks exist and in what order; each layer's groups (a failed chunk is grouped by
the program); the prompt bodies of the layer and overview tasks; decoding a layer answer; and
what a detail change asks again: only the layer-1 chunks whose units changed, and the layers
above only when the layer below came back with a different semantic summary (two-level early
stop).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from cbe import aggregation, layers, prompts, skeleton, treename
from cbe.run_records import (RunState, done_modules, log_event, new_task, partial_path, read_accepted, semantic_units,
                             settled, state_dir, verified_context)


def semantic_tree(run_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    """The tree as far as the layers have grouped it: accepted groups, program-made ones for a
    failed layer task, nothing for a pending one."""
    levels = layer_levels(run_dir, state)
    if not levels:
        return treename.empty_tree()
    overview = None
    task = state["tasks"].get("overview")
    if task is not None and task["status"] == "done":
        overview = read_accepted(run_dir, "overview")
    _, edges = aggregation_inputs(run_dir, state)
    return layers.assemble(levels, overview, Path(state["repo"]).name, edges)


def task_ids(state: dict[str, Any], level: int) -> list[str]:
    rows = [(task.get("chunk") or 0, tid) for tid, task in state["tasks"].items()
            if task["kind"] == "layer" and task.get("level") == level]
    return [tid for _, tid in sorted(rows)]


def _subtrees(below: list[dict] | None) -> dict[str, list[str]]:
    return {group["id"]: group.get("subtree") or [] for group in below or []}


def _layer_groups(run_dir: Path, state: dict[str, Any], level: int,
                  below: list[dict] | None) -> list[dict]:
    """One layer's groups, in chunk order; a failed chunk falls back to the program grouping."""
    groups: list[dict] = []
    subtrees = _subtrees(below)
    for tid in task_ids(state, level):
        task = state["tasks"][tid]
        if task["status"] == "done":
            accepted = read_accepted(run_dir, tid) or {}
            if isinstance(accepted.get("groups"), list):
                groups += accepted["groups"]
                continue
        if task["status"] == "failed":
            records, _ = aggregation_inputs(run_dir, state) if level == 1 else ({}, None)
            groups += layers.fallback_groups({"members": task.get("members") or []}, level, records,
                                             subtrees, task.get("candidates"),
                                             {row["id"]: row for row in below or []})
    return groups


def layer_levels(run_dir: Path, state: dict[str, Any]) -> list[list[dict]]:
    """Each layer's groups, up to the first layer still being asked: the layers above it name
    groups it may not keep (a failed task asked again on resume, a chunk an update asks again)."""
    levels: list[list[dict]] = []
    level = 1
    while ids := task_ids(state, level):
        levels.append(_layer_groups(run_dir, state, level, levels[-1] if levels else None))
        if not all(settled(state, state["tasks"][tid]) for tid in ids):
            break
        level += 1
    return levels


def groups_at(run_dir: Path, state: dict[str, Any], level: int) -> list[dict]:
    below = None
    for number in range(1, level + 1):
        groups = _layer_groups(run_dir, state, number, below)
        if number == level:
            return groups
        below = groups
    return []


def detail_fingerprint(run_dir: Path, state: dict[str, Any]) -> str:
    digest = hashlib.sha256()
    for row in state["modules"]:
        tid = f"repair_{row['number'] + 1}"
        if state["tasks"].get(tid, {}).get("status") != "done":
            tid = f"module_{row['number'] + 1}"
        digest.update(f"{tid}:{state['tasks'][tid]['status']}".encode())
        path = state_dir(run_dir) / "accepted" / f"{tid}.json"
        if state["tasks"][tid]["status"] == "done" and path.is_file():
            digest.update(path.read_bytes())
    for tid, task in state["tasks"].items():
        if task["kind"] == "whole" and task["status"] == "done":
            digest.update((state_dir(run_dir) / "accepted" / f"{tid}.json").read_bytes())
    return digest.hexdigest()


def aggregation_inputs(run_dir: Path, state: dict[str, Any]) -> tuple[dict, list[dict]]:
    fingerprint = detail_fingerprint(run_dir, state)
    cached = getattr(state, "aggregation_cache", None)
    if cached and cached[0] == fingerprint:
        return cached[1]
    cache_path = state_dir(run_dir) / "aggregation-inputs.json"
    compressed_path = cache_path.with_suffix(".json.gz")
    payload = None
    if compressed_path.is_file() or cache_path.is_file():
        stored_path = compressed_path if compressed_path.is_file() else cache_path
        raw = stored_path.read_bytes()
        metadata = state.get("aggregation_cache") or {}
        if (metadata.get("fingerprint") == fingerprint and
                metadata.get("content_digest") == hashlib.sha256(raw).hexdigest()):
            cached = json.loads(gzip.decompress(raw) if stored_path == compressed_path else raw)
            if cached["fingerprint"] == fingerprint:
                payload = cached["records"], cached["edges"]
    if payload is None:
        units, dispositions = semantic_units(run_dir, state)
        payload = aggregation.inputs(units, dispositions, state["inventory"], verified_context(run_dir, state))
        serialized = json.dumps({"fingerprint": fingerprint, "records": payload[0], "edges": payload[1]},
                                ensure_ascii=False).encode("utf-8")
        if len(serialized) > 10_000_000:
            stored_path = compressed_path
            temporary = compressed_path.with_suffix(".tmp")
            temporary.write_bytes(gzip.compress(serialized, mtime=0))
            os.replace(temporary, compressed_path)
            cache_path.unlink(missing_ok=True)
        else:
            stored_path = cache_path
            temporary = cache_path.with_suffix(".tmp")
            temporary.write_bytes(serialized)
            os.replace(temporary, cache_path)
            compressed_path.unlink(missing_ok=True)
        state["aggregation_cache"] = {"fingerprint": fingerprint,
                                      "content_digest": hashlib.sha256(stored_path.read_bytes()).hexdigest()}
    if isinstance(state, RunState):
        state.aggregation_cache = fingerprint, payload
    return payload


def _unit_record_hashes(records: dict[str, dict]) -> dict[str, str]:
    """Stable per-unit digest used for localized incremental layer reconciliation."""
    return {
        uid: hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        for uid, record in records.items()
    }


def new_clustering(records: dict[str, dict], fingerprint: str) -> dict[str, Any]:
    """The run state's record of the first grouping: what each unit was when layer 1 was asked."""
    return {"input": fingerprint, "unit_hashes": _unit_record_hashes(records),
            "contract_hashes": {uid: layers.unit_contract_fingerprint(rec) for uid, rec in records.items()},
            "layer_fingerprints": {}}


def _forget(run_dir: Path, tasks: dict[str, dict], tid: str, *, drop: bool) -> None:
    """Throw away a layer task's answer: ``drop`` removes the task, otherwise it is asked again from the start."""
    if drop:
        del tasks[tid]
    else:
        tasks[tid].update(status="pending", attempts=0, round_attempts=0, output=None)
    (state_dir(run_dir) / "accepted" / f"{tid}.json").unlink(missing_ok=True)
    partial_path(run_dir, tid).unlink(missing_ok=True)


def _drop_layers_above(run_dir: Path, state: dict[str, Any], level: int) -> None:
    """Remove the layer tasks above ``level`` and the overview; the next pass plans them again."""
    tasks, clustering = state["tasks"], state["clustering"]
    for tid, task in list(tasks.items()):
        if (task["kind"] == "layer" and int(task.get("level") or 1) > level) or task["kind"] == "overview":
            _forget(run_dir, tasks, tid, drop=True)
    clustering["chunks"] = {k: v for k, v in (clustering.get("chunks") or {}).items() if int(k) <= level}
    clustering["layer_fingerprints"] = {k: v for k, v in (clustering.get("layer_fingerprints") or {}).items()
                                        if int(k) <= level}


def _has_layers_above(state: dict[str, Any], level: int) -> bool:
    return any((task["kind"] == "layer" and int(task.get("level") or 1) > level) or task["kind"] == "overview"
               for task in state["tasks"].values())


def _stop(clustering: dict[str, Any], stats: layers.EarlyStopStats) -> layers.EarlyStopStats:
    clustering["early_stop"] = stats.to_dict()
    return stats


def _reask_chunks(run_dir: Path, state: dict[str, Any], changed: set[str], current: set[str],
                  added: set[str]) -> list[str]:
    """Ask again each layer-1 chunk that holds a changed unit, without its deleted units (a chunk left
    empty is removed), and add the new units to the first such chunk (or to the last chunk)."""
    tasks = state["tasks"]
    affected: list[str] = []
    for tid in task_ids(state, 1):
        task = tasks[tid]
        members = list(task.get("members") or [])
        if not set(members) & changed:
            continue
        kept = [m for m in members if m in current]
        if kept:
            task["members"] = kept
            task["candidates"] = [group for group in ([u for u in grp if u in current]
                                                      for grp in task.get("candidates") or []) if group] or [kept]
            task["linked"] = [[u for u in grp if u in current] for grp in (task.get("linked") or [])
                              if all(u in current for u in grp)]
        _forget(run_dir, tasks, tid, drop=not kept)
        affected.append(tid)
    l1_ids = task_ids(state, 1) if added else []
    if l1_ids:
        target = affected[0] if affected and affected[0] in tasks else l1_ids[-1]
        existing = list(tasks[target].get("members") or [])
        new_list = sorted(added - set(existing))
        if new_list:
            tasks[target]["members"] = existing + new_list
            tasks[target]["candidates"] = list(tasks[target].get("candidates") or []) + [new_list]
            _forget(run_dir, tasks, target, drop=False)
            if target not in affected:
                affected.append(target)
    return affected


def reconcile(run_dir: Path, state: dict[str, Any], records: dict[str, dict]) -> layers.EarlyStopStats:
    """Incrementally dirty ONLY affected layer-1 chunks with two-level semantic early stop.

    Level 1: units whose semantic contract fingerprint (``layers.unit_contract_fingerprint``)
    stayed unchanged stop here without dirtying layer 1 or upper layers. (The git-delta rule
    ``layers.classify_level1_delta`` serves the standalone ``layers.evaluate_early_stop``; in a
    run the unit records themselves are compared.)
    Level 2: when layer-1 chunks ARE dirtied, existing upper layers (level >= 2 and overview)
    are held pending a semantic fingerprint comparison once layer 1 settles; if layer 1's
    recomputed semantic summary fingerprint is unchanged, upper layers are NOT recomputed
    (``_record_layer``).
    """
    tasks = state["tasks"]
    clustering = state.setdefault("clustering", {})
    prev_hashes: dict[str, str] = dict(clustering.get("unit_hashes") or {})
    prev_contracts: dict[str, str] = dict(clustering.get("contract_hashes") or {})
    curr_hashes = _unit_record_hashes(records)
    curr_contracts = {uid: layers.unit_contract_fingerprint(rec) for uid, rec in records.items()}
    raw_changed = {uid for uid in prev_hashes.keys() | curr_hashes.keys() if prev_hashes.get(uid) != curr_hashes.get(uid)}
    clustering["unit_hashes"] = curr_hashes
    clustering["contract_hashes"] = curr_contracts
    if not prev_hashes or not raw_changed:
        return _stop(clustering, layers.EarlyStopStats(skipped_upper_layers=True, reason="no_unit_changes"))
    added_units = set(curr_hashes) - set(prev_hashes)
    removed_units = set(prev_hashes) - set(curr_hashes)
    level1_stopped = [uid for uid in sorted(raw_changed - added_units - removed_units)
                      if prev_contracts.get(uid) == curr_contracts.get(uid)]
    changed_units = raw_changed - set(level1_stopped)
    if not changed_units:
        log_event(run_dir, "delta",
                  f"level-1 early stop: {len(level1_stopped)} modified unit(s) kept identical semantic contract",
                  level1_stopped=level1_stopped)
        return _stop(clustering, layers.EarlyStopStats(
            level1_stopped_units=level1_stopped, propagated_l1_tasks=[], propagated_upper_layers=False,
            skipped_upper_layers=True, reason="level1_contract_unchanged"))
    # Snapshot current L1 semantic fingerprint before dirtying so Level-2 early stop can compare
    l1_ids_before = task_ids(state, 1)
    if l1_ids_before and all(settled(state, tasks[tid]) for tid in l1_ids_before):
        prev_l1_groups = _layer_groups(run_dir, state, 1, None)
        if prev_l1_groups:
            clustering.setdefault("layer_fingerprints", {})["1"] = layers.layer_semantic_fingerprint(prev_l1_groups)
            clustering["pending_upper_check"] = {"level": 1, "prev_fp": clustering["layer_fingerprints"]["1"]}
    affected_l1 = _reask_chunks(run_dir, state, changed_units, set(curr_hashes), added_units)
    propagated_upper = False
    if affected_l1 or removed_units or added_units:
        # Hold upper layers for Level-2 semantic early-stop ONLY when unit membership didn't structurally change
        # and a previous L1 semantic fingerprint exists; otherwise invalidate upper layers immediately.
        if not clustering.get("pending_upper_check") or added_units or removed_units:
            clustering.pop("pending_upper_check", None)
            _drop_layers_above(run_dir, state, 1)
            propagated_upper = True
        log_event(run_dir, "delta", f"incremental layer reconcile: {len(changed_units)} changed unit(s), "
                  f"{len(affected_l1)} affected L1 chunk(s), {len(level1_stopped)} L1-early-stopped",
                  changed_units=len(changed_units), affected_l1=affected_l1, level1_stopped=level1_stopped)
    return _stop(clustering, layers.EarlyStopStats(
        level1_stopped_units=level1_stopped, level2_stopped_nodes=[], propagated_l1_tasks=affected_l1,
        propagated_upper_layers=propagated_upper, skipped_upper_layers=not propagated_upper,
        reason="pending_level2_semantic_check" if not propagated_upper else "propagated_to_upper_layers"))


def detail_changed(run_dir: Path, state: dict[str, Any], detail_settled: bool) -> None:
    """An accepted detail answer changed the units. Compare with the layers only once every detail
    batch is back: a batch still out would read as removed units and dirty its chunk too (an update
    run plans several)."""
    clustering = state.get("clustering")
    if not clustering:
        return
    clustering["input"] = ""
    if done_modules(state) and detail_settled:
        records, _ = aggregation_inputs(run_dir, state)
        if records:
            reconcile(run_dir, state, records)
            clustering["input"] = detail_fingerprint(run_dir, state)


def _record_layer(run_dir: Path, state: dict[str, Any], level: int, groups: list[dict]) -> None:
    """Keep a settled layer's semantic fingerprint. When an update held the layers above it
    (``reconcile``), keep them if the fingerprint is unchanged (level-2 early stop), else drop them."""
    clustering = state["clustering"]
    new_fp = layers.layer_semantic_fingerprint(groups)
    pending_check = clustering.get("pending_upper_check")
    if not (isinstance(pending_check, dict) and int(pending_check.get("level") or 0) == level):
        fingerprints = clustering.setdefault("layer_fingerprints", {})
        built_on = fingerprints.get(str(level))
        fingerprints[str(level)] = new_fp
        if built_on and built_on != new_fp and _has_layers_above(state, level):
            # The layers above were planned on other groups of this layer (a failed task the
            # program grouped, answered on resume): their members name groups that are gone.
            log_event(run_dir, "delta", f"layer {level} changed under the layers above "
                      f"({built_on} -> {new_fp}); they and the overview are asked again",
                      level=level, fingerprint=new_fp)
            _drop_layers_above(run_dir, state, level)
        return
    prev_fp = str(pending_check.get("prev_fp") or "")
    clustering.pop("pending_upper_check", None)
    clustering.setdefault("layer_fingerprints", {})[str(level)] = new_fp
    kept = bool(prev_fp) and new_fp == prev_fp
    if kept:
        log_event(run_dir, "delta", f"level-2 early stop at layer {level}: semantic summary fingerprint unchanged "
                  f"({new_fp}); upper layers preserved", level=level, fingerprint=new_fp)
    else:
        _drop_layers_above(run_dir, state, level)
    earlier = clustering.get("early_stop") or {}
    clustering["early_stop"] = layers.EarlyStopStats(
        level1_stopped_units=list(earlier.get("level1_stopped_units") or []),
        level2_stopped_nodes=[str(g.get("id") or g.get("title") or "") for g in groups] if kept else [],
        propagated_l1_tasks=list(earlier.get("propagated_l1_tasks") or []),
        propagated_upper_layers=not kept, skipped_upper_layers=kept,
        reason="level2_semantic_summary_unchanged" if kept else "level2_semantic_summary_changed").to_dict()


def queue_next(run_dir: Path, state: dict[str, Any]) -> None:
    """Group the settled detail layer by layer (design 2.3); the caller checks the detail is settled.

    Layer 1 tasks group units. A layer whose groups number at most ``layers.TOP_MAX``
    is the top and gets one ``overview`` task. The layer count follows from the
    answers; nothing is fixed in advance. Changed detail drops the grouping."""
    tasks = state["tasks"]
    fingerprint = detail_fingerprint(run_dir, state)
    records, edges = aggregation_inputs(run_dir, state)
    if not records:
        return  # an empty run: the run state published its one-node tree
    clustering = state.get("clustering")
    if not clustering:
        clustering = state["clustering"] = new_clustering(records, fingerprint)
    elif clustering.get("input") != fingerprint:
        reconcile(run_dir, state, records)
        clustering["input"] = fingerprint
    if not task_ids(state, 1):
        planned = layers.leaf_plan(records, edges)
        chunks = layers.leaf_chunks(records, planned["candidates"], planned["linked"])
        chunks = chunks or [{"members": sorted(records), "candidates": [sorted(records)],
                             "linked": []}]
        for number, chunk in enumerate(chunks, 1):
            tid = f"layer_1_{number}"
            tasks[tid] = new_task(tid, "layer", level=1, chunk=number,
                                  members=chunk["members"], candidates=chunk["candidates"],
                                  linked=chunk.get("linked") or [])
        clustering["chunks"] = {1: len(chunks)}
        log_event(run_dir, "queue", f"layer 1: {len(chunks)} grouping task(s) for {len(records)} units",
                  level=1, tasks=len(chunks), linked_sets=len(planned["linked"]),
                  linked_sets_too_large=len(planned["oversized"]))
        return
    level, below = 1, None
    while True:
        ids = task_ids(state, level)
        if not ids or not all(settled(state, tasks[tid]) for tid in ids):
            return
        groups = _layer_groups(run_dir, state, level, below)
        _record_layer(run_dir, state, level, groups)
        if len(groups) <= layers.TOP_MAX:
            if "overview" not in tasks:
                tasks["overview"] = new_task("overview", "overview")
                log_event(run_dir, "queue", f"top layer is {level} with {len(groups)} group(s); "
                          "the overview is next", level=level, groups=len(groups))
            return
        next_ids = task_ids(state, level + 1)
        if not next_ids:
            chunks = layers.group_chunks(groups)
            for number, chunk in enumerate(chunks, 1):
                tid = f"layer_{level + 1}_{number}"
                tasks[tid] = new_task(tid, "layer", level=level + 1, chunk=number, members=chunk["members"])
            clustering.setdefault("chunks", {})[level + 1] = len(chunks)
            log_event(run_dir, "queue", f"layer {level + 1}: {len(chunks)} grouping task(s) for "
                      f"{len(groups)} groups of layer {level}", level=level + 1, tasks=len(chunks))
            return
        if not all(settled(state, tasks[tid]) for tid in next_ids):
            return
        below, level = groups, level + 1


def layer_body(run_dir: Path, state: dict[str, Any], task: dict[str, Any]) -> str:
    records, edges = aggregation_inputs(run_dir, state)
    level = task.get("level") or 1
    members = list(task.get("members") or [])
    if level == 1:
        chunk = {"members": members, "candidates": task.get("candidates") or [members],
                 "linked": task.get("linked") or []}
        labels = layers.labels_for(members, unit_layer=True)
        blocks = layers.leaf_blocks(records, chunk, labels, edges)
        return prompts.layer_prompt(1, blocks, "functions, methods and classes",
                                    member_count=len(members),
                                    expected_groups=layers.expected_groups(len(members)))
    below = groups_at(run_dir, state, level - 1)
    chosen = [row for row in below if row["id"] in set(members)]
    labels = layers.labels_for(members, unit_layer=False)
    membership = {unit: row["id"] for row in below for unit in row.get("subtree") or []}
    return prompts.layer_prompt(level, layers.group_blocks(chosen, labels, edges, membership),
                                "groups from the layer below")


def overview_body(run_dir: Path, state: dict[str, Any]) -> str:
    levels = layer_levels(run_dir, state)
    top = levels[-1] if levels else []
    blocks = []
    for group in top:
        lines = [f"## {group.get('title') or group['id']}",
                 f"capability: {' '.join((group.get('capability') or '').split())}",
                 f"summary: {' '.join((group.get('summary') or '').split())}"]
        blocks.append("\n".join(lines))
    return prompts.overview_prompt(Path(state["repo"]).name, blocks)


def _layer_names(run_dir: Path, state: dict[str, Any], task: dict[str, Any],
                 below: list[dict] | None) -> dict[str, str]:
    """Display names of a layer task's members: symbol names at the leaves, group titles above.

    A program-cut part names its own members with these (design 2.3); a file's leftover
    regions have no symbol name, so they are named after the file."""
    if (task.get("level") or 1) == 1:
        records, _ = aggregation_inputs(run_dir, state)
        names: dict[str, str] = {}
        for uid in task.get("members") or []:
            name = skeleton.symbol_words(uid).strip()
            if not name:
                paths = skeleton.unit_paths(records.get(uid) or {}) or [uid.split("::", 1)[0]]
                name = f"{Path(paths[0]).name} module code"
            names[uid] = name
        return names
    return {group["id"]: group.get("title") or group["id"] for group in below or []}


def settle_layer(run_dir: Path, state: dict[str, Any], task: dict[str, Any], value: dict[str, Any] | None,
                  error: str | None, final: bool) -> tuple[str | None, dict[str, Any] | None, list[str]]:
    """Decode one layer answer (see ``layers.decode``).

    Group size, split linked sets and summary length are quality signals: the answer is
    kept. An answer that does not partition the members is asked again once; on the last
    answer the groups it placed are kept and its leftovers join their candidate group. A
    chunk with no such home is grouped by the program's candidates and marked, so the run
    always ends with a usable layer."""
    if value is None and not (error or "").startswith("schema_error"):
        return error, None, []  # a provider-side failure: no answer to decode
    level = task.get("level") or 1
    members = list(task.get("members") or [])
    labels = layers.labels_for(members, unit_layer=level == 1)
    below = groups_at(run_dir, state, level - 1) if level > 1 else None
    subtrees = _subtrees(below)
    chunk = {"members": members, "candidates": task.get("candidates") or [members],
             "linked": task.get("linked") or []}
    shape_retry = bool(task.get("shape_retry"))
    _, edges = aggregation_inputs(run_dir, state)
    if value is not None:
        try:
            signals: list[layers.LayerQualitySignal] = []
            groups, flags = layers.decode(
                value, chunk, labels, level, subtrees,
                allow_split=shape_retry or final, names=_layer_names(run_dir, state, task, below),
                edges=edges, signals_out=signals)
            if signals:
                state.setdefault("quality_signals", []).extend(
                    {"task": task["id"], **sig.to_dict()} for sig in signals
                )
        except layers.LayerError as exc:
            error = f"schema_error:{exc}"
        else:
            return None, {"groups": groups}, flags
    if not final:
        return error or "no usable answer", None, []
    records, _ = aggregation_inputs(run_dir, state) if level == 1 else ({}, None)
    groups = layers.fallback_groups(chunk, level, records, subtrees,
                                    task.get("candidates"),
                                    {row["id"]: row for row in below or []})
    return None, {"groups": groups}, [
        f"program-made grouping for {len(groups)} group(s): {(error or 'no usable answer')[:300]}"]
