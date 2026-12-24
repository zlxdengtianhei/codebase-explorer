"""The module tree the model makes from the detail, one layer at a time (design 2.3).

Which layer tasks exist and in what order; each layer's groups (a failed chunk is grouped by
the program); the prompt bodies of the layer and overview tasks; decoding a layer answer; and
when a detail change reaches the layers: a finished grouping is changed in place
(``group_update``), group by group and only as far up as a text really changed.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from cbe import aggregation, group_update, layers, prompts, skeleton, treename
from cbe.run_records import (RunState, done_modules, log_event, new_task, partial_path, read_accepted, repo_name, semantic_units,
                             settled, state_dir, verified_context, write_json)


def semantic_tree(run_dir: Path, state: dict[str, Any]) -> dict[str, Any]:
    """The tree as far as the layers have grouped it: accepted groups, program-made ones for a
    failed layer task, nothing for a pending one."""
    levels = layer_levels(run_dir, state)
    if not levels:
        return treename.empty_tree()
    _, edges = aggregation_inputs(run_dir, state)
    return layers.assemble(levels, standing_overview(run_dir, state), repo_name(state), edges,
                           (state.get("clustering") or {}).get("addresses"))


def _earlier_overview(run_dir: Path) -> dict[str, Any]:
    """What an overview being asked again was: its text, and the groups that ``changed`` under it
    (no such list when the groups were made anew, and the text is only kept, not asked about)."""
    held = partial_path(run_dir, "overview")
    return json.loads(held.read_text(encoding="utf-8")) if held.is_file() else {}


def standing_overview(run_dir: Path, state: dict[str, Any]) -> dict[str, str] | None:
    """The overview to print: the accepted one, else the one the map had before it was asked again.
    While the groups under it are still being made anew there is none."""
    if "overview" not in state["tasks"]:
        return None
    text = (read_accepted(run_dir, "overview") or _earlier_overview(run_dir)).get("overview")
    return {"overview": text} if text else None


def addresses(run_dir: Path, state: dict[str, Any]) -> dict[str, str]:
    """``{group id: page address}`` of a finished run, for an update to publish the same groups
    at the same addresses whatever their titles become."""
    layer_tasks = [task for task in state["tasks"].values() if task["kind"] == "layer"]
    if not layer_tasks or any(task["status"] != "done" for task in layer_tasks):
        return {}
    known = (state.get("clustering") or {}).get("addresses")
    return layers.assemble(layer_levels(run_dir, state), None, repo_name(state), [], known)["addresses"]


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
        held = group_update.waiting(run_dir, task)
        if held is not None:
            groups += held["groups"]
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


def new_clustering(records: dict[str, dict], fingerprint: str) -> dict[str, Any]:
    """The run state's record of the first grouping: what each unit was when layer 1 was asked."""
    return {"input": fingerprint,
            "contract_hashes": {uid: layers.unit_contract_fingerprint(rec) for uid, rec in records.items()}}


def _drop_layers_above(run_dir: Path, state: dict[str, Any], level: int) -> None:
    """Remove the layer tasks above ``level`` and the overview; the next pass plans them again."""
    tasks, clustering = state["tasks"], state["clustering"]
    overview = standing_overview(run_dir, state)
    for tid, task in list(tasks.items()):
        if (task["kind"] == "layer" and int(task.get("level") or 1) > level) or task["kind"] in {"route", "overview"}:
            del tasks[tid]
            (state_dir(run_dir) / "accepted" / f"{tid}.json").unlink(missing_ok=True)
            partial_path(run_dir, tid).unlink(missing_ok=True)
    if overview:
        write_json(partial_path(run_dir, "overview"), overview)
    clustering["chunks"] = {k: v for k, v in (clustering.get("chunks") or {}).items() if int(k) <= level}
    clustering.pop("read", None)


def reconcile(run_dir: Path, state: dict[str, Any], records: dict[str, dict], edges: list[dict]) -> None:
    """Bring layer 1 to the changed detail; ``queue_next`` then carries it up.

    A unit whose explanation reads the same (``layers.unit_contract_fingerprint``) changes
    nothing here. The others touch only the groups that hold them (``group_update``); when so
    many units came or went that the grouping no longer fits the code, all of it is asked again."""
    clustering = state["clustering"]
    before: dict[str, str] = clustering.get("contract_hashes") or {}
    now = {uid: layers.unit_contract_fingerprint(rec) for uid, rec in records.items()}
    changed = {uid for uid, digest in now.items() if before.get(uid) != digest}
    clustering["contract_hashes"] = now
    if not changed and before.keys() == now.keys():
        clustering["last_update"] = {"reason": "explanations_unchanged"}
        return
    level = 2
    while ids := task_ids(state, level):
        group_update.remember(run_dir, state, ids, groups_at(run_dir, state, level - 1))
        level += 1
    _remember_top(run_dir, state, groups_at(run_dir, state, level - 1))
    done = group_update.update_units(run_dir, state, task_ids(state, 1), records, edges, changed)
    if done is None:
        _drop_layers_above(run_dir, state, 0)
        done = {"reason": "regrouped"}
    else:
        done = {"reason": "groups_updated", **done}
    rewritten = len(changed & before.keys())
    clustering["last_update"] = {"changed_units": rewritten, **done}
    log_event(run_dir, "delta", f"{done['reason']}: {rewritten} changed, {len(done.get('placed') or {})} new, "
              f"{len(done.get('gone') or [])} deleted unit(s); asked again: {', '.join(done.get('asked') or []) or 'none'}",
              **clustering["last_update"])


def _remember_top(run_dir: Path, state: dict[str, Any], top: list[dict]) -> bool:
    """Whether the overview was written from the top groups as they are (noted the first time)."""
    task = state["tasks"].get("overview")
    if task is None or task["status"] != "done":
        return True
    now = {group["id"]: layers.group_text_fingerprint(group) for group in top}
    return state["clustering"].setdefault("read", {}).setdefault("overview", now) == now


def _refresh_overview(run_dir: Path, state: dict[str, Any], top: list[dict]) -> None:
    """Ask for the overview again, with the text it has and the groups that changed under it."""
    if _remember_top(run_dir, state, top):
        return
    read, earlier = state["clustering"]["read"], read_accepted(run_dir, "overview") or {}
    before = read.pop("overview")
    write_json(partial_path(run_dir, "overview"), {"overview": earlier.get("overview") or "", "changed": [
        group["id"] for group in top if before.get(group["id"]) != layers.group_text_fingerprint(group)]})
    (state_dir(run_dir) / "accepted" / "overview.json").unlink(missing_ok=True)
    state["tasks"]["overview"].update(status="pending", attempts=0, round_attempts=0, output=None)


def detail_changed(run_dir: Path, state: dict[str, Any], detail_settled: bool) -> None:
    """An accepted detail answer changed the units. Compare with the layers only once every detail
    batch is back: a batch still out would read as removed units and dirty its chunk too (an update
    run plans several)."""
    clustering = state.get("clustering")
    if not clustering:
        return
    clustering["input"] = ""
    if done_modules(state) and detail_settled:
        records, edges = aggregation_inputs(run_dir, state)
        if records:
            reconcile(run_dir, state, records, edges)
            clustering["input"] = detail_fingerprint(run_dir, state)


def queue_next(run_dir: Path, state: dict[str, Any]) -> None:
    """Group the settled detail layer by layer (design 2.3); the caller checks the detail is settled.

    Layer 1 tasks group units. A layer whose groups number at most ``layers.TOP_MAX``
    is the top and gets one ``overview`` task. The layer count follows from the
    answers; nothing is fixed in advance. A layer that already exists is brought to the one
    below it; the top of a finished map stays the top up to ``layers.MAX_GROUP`` groups."""
    tasks = state["tasks"]
    fingerprint = detail_fingerprint(run_dir, state)
    records, edges = aggregation_inputs(run_dir, state)
    if not records:
        return  # an empty run: the run state published its one-node tree
    clustering = state.get("clustering")
    if not clustering:
        clustering = state["clustering"] = new_clustering(records, fingerprint)
    elif clustering.get("input") != fingerprint:
        reconcile(run_dir, state, records, edges)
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
        next_ids = task_ids(state, level + 1)
        if level == 1 and next_ids and group_update.queue_route(run_dir, state, next_ids, groups, records, edges):
            return
        if next_ids and not group_update.update_parents(run_dir, state, next_ids, groups, edges):
            log_event(run_dir, "delta", f"layer {level} was grouped anew under the layers above; "
                      "they and the overview are asked again", level=level)
            _drop_layers_above(run_dir, state, level)
        next_ids = task_ids(state, level + 1)
        if not next_ids and len(groups) <= (layers.MAX_GROUP if "overview" in tasks else layers.TOP_MAX):
            if "overview" in tasks:
                _refresh_overview(run_dir, state, groups)
            else:
                tasks["overview"] = new_task("overview", "overview")
                log_event(run_dir, "queue", f"top layer is {level} with {len(groups)} group(s); "
                          "the overview is next", level=level, groups=len(groups))
            return
        if not next_ids:
            _drop_layers_above(run_dir, state, level)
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
    if task["kind"] == "route":
        return group_update.route_body(task, groups_at(run_dir, state, 1), groups_at(run_dir, state, 2))
    records, edges = aggregation_inputs(run_dir, state)
    level = task.get("level") or 1
    if task.get("refresh"):
        return group_update.body(run_dir, task, records, groups_at(run_dir, state, level - 1) if level > 1 else None)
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
    earlier = _earlier_overview(run_dir)
    blocks = []
    for group in top:
        lines = [f"## {group.get('title') or group['id']}" + (" [changed]" if group["id"] in earlier.get("changed", []) else ""),
                 f"capability: {' '.join((group.get('capability') or '').split())}",
                 f"summary: {' '.join((group.get('summary') or '').split())}"]
        blocks.append("\n".join(lines))
    return prompts.overview_prompt(repo_name(state), blocks, earlier.get("overview") if "changed" in earlier else None)


def overview_answer(run_dir: Path, value: dict[str, Any]) -> dict[str, Any]:
    """The answer, or the earlier overview when the answer says it still holds."""
    earlier = _earlier_overview(run_dir)
    return {"overview": earlier["overview"]} if value.get("unchanged") is True and "changed" in earlier else value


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
    if task["kind"] == "route":
        return group_update.settle_route(task, value, error, final)
    if value is None and not (error or "").startswith("schema_error"):
        return error, None, []  # a provider-side failure: no answer to decode
    level = task.get("level") or 1
    members = list(task.get("members") or [])
    labels = layers.labels_for(members, unit_layer=level == 1)
    below = groups_at(run_dir, state, level - 1) if level > 1 else None
    subtrees = _subtrees(below)
    if task.get("refresh"):
        return group_update.settle(run_dir, state, task, value, error, final, subtrees, aggregation_inputs(run_dir, state)[0])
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
