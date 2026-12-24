"""``--update``: keep from an earlier run of the same repository what the code change did not touch."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Collection

from cbe import batching, checks, layer_tree, old_addresses, symbols
from cbe.run_records import HostRunError, module_output, partial_path, read_accepted, repo_name, state_dir, write_json


def _symbol_digests(context: dict[str, Any]) -> dict[str, str]:
    """One digest per inventory id: a symbol's source text across every chunk it was cut into,
    or one segment's text where the inventory lists segments."""
    pieces: dict[str, list[tuple[int, str]]] = {}
    for chunk in context.get("chunks") or []:
        sid = chunk.get("symbol_id") or chunk["id"]
        digest = chunk.get("sha256") or hashlib.sha256((chunk.get("text") or "").encode("utf-8")).hexdigest()
        pieces.setdefault(sid, []).append((int(chunk.get("segment_index") or 0), digest))
    digests = {sid: hashlib.sha256("".join(d for _, d in sorted(rows)).encode()).hexdigest()
               for sid, rows in pieces.items()}
    # A class cut into segments is inventoried per segment (``…::s0``): those ids are chunk ids.
    for chunk in context.get("chunks") or []:
        digests.setdefault(chunk["id"], chunk.get("sha256")
                           or hashlib.sha256((chunk.get("text") or "").encode("utf-8")).hexdigest())
    return digests


def _id_index(state: dict[str, Any], symbol_digests: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Per inventory id: the reading batch it falls in and the digest of its source text.

    A unit covers its own id, its members and the ids folded into it (a class segment, a
    file's other leftover regions), so the comparison is per id, not per table row."""
    index: dict[str, dict[str, Any]] = {}
    for module in state["modules"]:
        only = (module.get("part") or {}).get("ids")
        keep = None if only is None else set(only)
        for path in module["files"]:
            for symbol in symbols.read_symbols(state["inventory"][path]):
                if keep is None or symbol["id"] in keep:
                    index[symbol["id"]] = {"module": module["number"], "path": path, "kind": symbol["kind"],
                                           "digest": symbol_digests.get(symbol["id"])}
    return index


def git_identity(repo: Path) -> dict[str, str] | None:
    """The repository a folder belongs to and its place in it, the same from every worktree; ``None`` outside git."""
    done = [batching.git_lines(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"),
            batching.git_lines(repo, "rev-parse", "--show-prefix")]
    return {"common_dir": str(Path(done[0][0]).resolve()), "prefix": "".join(done[1] or [])} if done[0] else None


def _same_repository(before: dict[str, Any], state: dict[str, Any]) -> bool:
    """One checkout, or two worktrees of one git repository. A run made before the identity was recorded
    is asked at the path it read, when that is still there."""
    old, new = Path(before.get("repo") or "").resolve(), Path(state["repo"]).resolve()
    known = before.get("git") or (git_identity(old) if before.get("repo") and old.is_dir() else None)
    return old == new or (known is not None and known == state.get("git"))


def _page_cut(previous: Path) -> dict[str, Any]:
    """Where the earlier run cut its pages, for this run to cut them there too (``kept_pages``)."""
    try:
        plan = json.loads((previous / "catalog.json").read_text(encoding="utf-8")).get("pages") or {}
        return {"pages": {"mode": plan["mode"], "budget": plan["budget"], "roots": [page["root"] for page in plan["pages"]]}}
    except (OSError, json.JSONDecodeError, KeyError):
        return {}


def kept_pages(state: dict[str, Any], mode: str, budget: int) -> list[str]:
    """The page roots of the run this one updates, when both cut pages the same way; a render with
    another mode or budget is a request for other pages."""
    cut = (state.get("update_from") or {}).get("pages") or {}
    return cut["roots"] if (cut.get("mode"), cut.get("budget")) == (mode, budget) else []


def _ask_again(rows: list[dict], explained: set[str], kinds: set[tuple[str, str]], old_ids: dict[str, dict],
               new_ids: dict[str, dict], files: Collection[str], partly_kept: bool) -> list[str]:
    """Which rows of a batch must get a unit or a flag, from a kept unit or from an answer; a repair writes the
    whole batch again, so what a kept unit covers is among them. Functions, methods and classes always must
    (``checks.find_gaps``); this is about types and module code.

    Always those the earlier run explained, and the named declarations new to a file it had. When
    part of the batch is kept, the rest is asked for by number and not read as a whole, so also the
    module code of a file it did not have, and new or changed code of the ``kinds`` it explained there."""

    def asked(row: dict) -> bool:
        ids, known = row["ids"], row["path"] in files
        if any(sid in explained for sid in ids):
            return True
        if known and symbols.is_named(row["kind"], row["name"]) and not any(sid in old_ids for sid in ids):
            return True
        same = all(sid in old_ids and old_ids[sid]["digest"] == new_ids[sid]["digest"] for sid in ids)
        return partly_kept and (not known or ((row["path"], row["kind"]) in kinds and not same))

    return [row["id"] for row in rows if row["kind"] not in checks.GAP_KINDS and asked(row)]


def _same_files(old_ids: dict[str, dict], new_ids: dict[str, dict], files: Collection[str]) -> set[str]:
    """Which of ``files``, those of the earlier run, hold the same symbols with the same text now."""
    old, new = {}, {}
    for side, index in ((old, old_ids), (new, new_ids)):
        for sid, row in index.items():
            side.setdefault(row["path"], {})[sid] = row["digest"]
    return {path for path in files if old.get(path) == new.get(path) and all(new.get(path, {}).values())}


def from_previous_run(run_dir: Path, state: dict[str, Any], context: dict[str, Any], previous: Path) -> dict[str, Any]:
    """Keep from an earlier run of this repository what the code change did not touch.

    A detail unit is kept when every symbol it explains has the same source text in both
    snapshots (symbol ids carry no byte offset, so a line added above does not change them)
    and all of them fall in one reading batch of the new plan. A batch whose units are all
    kept needs no subagent, nor does one whose files are the same and which the earlier run read and
    left without a unit; a batch with some kept asks only for its changed and new symbols,
    with only their source. A file read in parts is compared the same way; only the pieces of a
    unit cut for length are read again, because where it is cut moves with its text. The earlier
    grouping layers and overview are kept too: once the detail is settled, only the groups the
    change touches are asked again (``layer_tree.reconcile``), and every group keeps its page
    address."""
    previous = Path(previous).resolve()
    try:
        before = json.loads((state_dir(previous) / "state.json").read_text(encoding="utf-8"))
        before_context = json.loads((previous / "context.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HostRunError(f"--update needs a finished earlier run directory: {exc}") from exc
    if not _same_repository(before, state):
        raise HostRunError("--update must name a run of the same repository")
    if before.get("schema") != state["schema"]:
        raise HostRunError("--update needs a run made by this CBE version; start a fresh plan")
    new_ids = _id_index(state, _symbol_digests(context))
    old_ids = _id_index(before, _symbol_digests(before_context))
    pieces = {sid for chunk in context.get("chunks") or [] if chunk.get("piece")
              for sid in (chunk["id"], chunk.get("symbol_id"))}
    explained: set[str] = set()  # every inventory id the earlier run explained, alone or in a group
    read: set[str] = set()  # and every one it had an answer for
    units_before = 0
    kept: dict[int, list[dict]] = {}
    for row in before["modules"]:
        output = module_output(previous, before, row["number"]) or {}
        read.update(output.get("dispositions") or {})
        for unit in output.get("units") or []:
            units_before += 1
            covered = checks._covered_ids(unit)
            explained.update(covered)
            if unit.get("piece") or any(sid in pieces for sid in covered):
                continue
            homes = {new_ids.get(sid, {}).get("module") for sid in covered}
            same = all(sid in new_ids and sid in old_ids and new_ids[sid]["digest"] is not None
                       and new_ids[sid]["digest"] == old_ids[sid]["digest"] for sid in covered)
            if same and len(homes) == 1 and None not in homes:
                kept.setdefault(homes.pop(), []).append(unit)
    host = state_dir(run_dir)
    done = gap_only = 0
    ask: list[str] = []
    kinds = {(old_ids[sid]["path"], old_ids[sid]["kind"]) for sid in explained if sid in old_ids}
    same_files = _same_files(old_ids, new_ids, before["inventory"])
    for module in state["modules"]:
        units = kept.get(module["number"]) or []
        tid = f"module_{module['number'] + 1}"
        task = state["tasks"][tid]
        table = symbols.batch_table(module["files"], state["inventory"], only=(module.get("part") or {}).get("ids"))
        must = _ask_again(table, explained, kinds, old_ids, new_ids, before["inventory"], bool(units))
        ask += must
        missing = set(must) - checks.covered_ids(units, table) or checks.find_gaps(table, units)
        ids = {sid for row in table for sid in row["ids"]}
        as_before = ids and ids <= read - pieces and same_files.issuperset(module["files"])
        if not units and (missing or not as_before):
            continue
        if missing:
            write_json(partial_path(run_dir, tid), {"units": units, "flags": [f"kept {len(units)} unit(s) from run "
                                                                              f"{before['run_tag']}"],
                                                    "invalid": [], "notes": "", "decoded": True})
            gap_only += 1
            continue
        write_json(host / "accepted" / f"{tid}.json", checks.assemble_details(table, units))
        task.update(status="done", output=f"host/accepted/{tid}.json",
                    flags=[f"kept from run {before['run_tag']}: " + (
                        f"the source of all {len(units)} unit(s) is unchanged" if units else
                        "the same files, which its answer indexed without a unit")])
        done += 1
    layer_kept = 0
    if before.get("clustering"):
        for tid, task in before["tasks"].items():
            if task["kind"] not in {"layer", "overview"} or task["status"] != "done":
                continue
            answer = read_accepted(previous, tid)
            if answer is None:
                continue
            write_json(host / "accepted" / f"{tid}.json", answer)
            # No subagent runs for a kept task in this run: its usage and attempts stay with the
            # earlier run, so `cost` and `import-usage` count only this run's work.
            history = {"usage", "exact_usage", "sent", "lease", "leased_at", "submitted_at", "seconds", "errors"}
            state["tasks"][tid] = {**{k: v for k, v in task.items() if k not in history},
                                   "attempts": 0, "usage": [], "sent": [], "errors": [], "lease": None,
                                   "seconds": None, "flags": [f"kept from run {before['run_tag']}"]}
            layer_kept += 1
        if layer_kept:
            state["clustering"] = {key: value for key, value in before["clustering"].items()
                                   if key in {"input", "contract_hashes", "read", "chunks"}}
            state["clustering"]["addresses"] = layer_tree.addresses(previous, before)
    state["repo_name"] = repo_name(before)
    state["update_from"] = {"run_dir": str(previous), "run_tag": before["run_tag"], "ask": ask, **_page_cut(previous)}
    write_json(host / old_addresses.EARLIER, old_addresses.snapshot(previous))
    return {"from_run_tag": before["run_tag"], "units_before": units_before,
            "units_kept": sum(len(units) for units in kept.values()),
            "modules_done": done, "modules_gap_only": gap_only,
            "modules_full": len(state["modules"]) - done - gap_only,
            "layer_tasks_kept": layer_kept}
