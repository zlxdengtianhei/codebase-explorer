"""Change a finished grouping where the code changed, and nowhere else.

A group keeps its id, its text and its page while nothing in it changed. A new unit joins the
group it is tied to (``placement``), a deleted one leaves its group, and only the groups so
touched go back to the model, each with the text it has and what changed in it. The model answers
that the text still holds, rewrites it, or - when the new units took the group past
``layers.MAX_GROUP`` - divides it; the part that holds most of the old members stays the old group.
A new file its group has no room for becomes a group beside it, so the old one is not touched.

Upwards the same step repeats: a parent remembers the text of each child it was written from
(``clustering["read"]``), so it is asked again only when a child's text, or its list of children,
is no longer that. The climb stops where a parent's text still holds. The groups a new file was
divided into go to one parent: that of the group the file first came from, or, when only its
directory spoke for that group, the one a short task (``ROUTE``) picks from the parents' titles.

The groups of a task being asked again wait in ``host/partial/<task>.json``; if no usable answer
comes, they stand with the text they had.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from cbe import layers, placement, prompts, skeleton, treename
from cbe.records import summary_sentence
from cbe.run_records import log_event, new_task, partial_path, read_accepted, settled, state_dir, write_json

#: More units added and deleted than this share of the grouped ones: the grouping no longer
#: describes the code, and the caller groups everything again.
REGROUP_SHARE = 1 / 3


#: The task that picks the parent of new files no call ties to the code the map had.
ROUTE = "layer_route"

#: The note of a group whose text the program wrote: it has nothing worth keeping yet.
PROGRAM_TEXT = "program-made group (no usable layer answer)"


def _path(uid: str, records: dict[str, dict]) -> str:
    return (skeleton.unit_paths(records[uid]) or [uid])[0]


def waiting(run_dir: Path, task: dict[str, Any]) -> dict[str, Any] | None:
    """The groups (and what to ask about them) of a task this module sent back to the model."""
    path = partial_path(run_dir, task["id"])
    if not task.get("refresh") or not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _load(run_dir: Path, task: dict[str, Any]) -> tuple[list[dict], dict[str, dict]] | None:
    """A task's model-made groups and what is still to be asked about them; ``None`` when it has none."""
    if task["status"] == "done":
        groups = (read_accepted(run_dir, task["id"]) or {}).get("groups")
        return (groups, {}) if groups else None
    held = waiting(run_dir, task)
    return (held["groups"], held["ask"]) if held else None


def _store(run_dir: Path, state: dict[str, Any], tid: str, groups: list[dict], ask: dict[str, dict]) -> bool:
    """Keep a task's changed groups; ask the model about those in ``ask``. True when it is asked."""
    task, accepted = state["tasks"][tid], state_dir(run_dir) / "accepted" / f"{tid}.json"
    if (groups, ask) == _load(run_dir, task):
        return False
    groups = [group for group in groups if group["members"]]
    ask = {group["id"]: ask[group["id"]] for group in groups if group["id"] in ask}
    if not groups:
        del state["tasks"][tid]
        accepted.unlink(missing_ok=True)
        partial_path(run_dir, tid).unlink(missing_ok=True)
        return False
    task["members"] = [member for group in groups for member in group["members"]]
    if task["level"] == 1:
        present = set(task["members"])
        task["candidates"] = [list(group["members"]) for group in groups]
        task["linked"] = [grp for grp in task.get("linked") or [] if set(grp) <= present]
    if not ask:
        write_json(accepted, {"groups": groups})
        return False
    write_json(partial_path(run_dir, tid), {"groups": groups, "ask": ask})
    accepted.unlink(missing_ok=True)
    task.update(status="pending", attempts=0, round_attempts=0, output=None, refresh=True)
    return True


def _mark(ask: dict[str, dict], gid: str, key: str, value: str) -> None:
    row = ask.setdefault(gid, {})
    if value not in row.setdefault(key, []):
        row[key].append(value)


def update_units(run_dir: Path, state: dict[str, Any], tids: list[str], records: dict[str, dict],
                 edges: list[dict], changed: set[str]) -> dict[str, Any] | None:
    """Bring layer 1 to the units the code has now. ``changed`` are the units whose explanation is
    new. Returns what was done, or ``None`` when the layer must be grouped from the start."""
    tasks = state["tasks"]
    kept = {tid: held for tid in tids if (held := _load(run_dir, tasks[tid]))}
    homes = {uid: group["id"] for groups, _ in kept.values() for group in groups for uid in group["members"]}
    open_units = {uid for tid in tids if tid not in kept for uid in tasks[tid].get("members") or []}
    new = set(records) - set(homes) - open_units
    gone = {uid: gid for uid, gid in homes.items() if uid not in records}
    if not homes or len(new) + len(gone) > REGROUP_SHARE * len(homes):
        return None
    placed = placement.place(new, records, {uid: gid for uid, gid in homes.items() if uid in records}, edges, gone)
    known_files = {_path(uid, records) for uid in homes if uid in records}
    asked = []
    for tid, (groups, ask) in kept.items():
        beside: list[dict] = []
        for group in groups:
            gid = group["id"]
            joining = sorted(uid for uid, (home, _) in placed.items() if home == gid)
            staying = sum(uid in records for uid in group["members"])
            arrived: dict[str, list[str]] = {}
            for uid in joining:
                if placed[uid][1] != "moved" and _path(uid, records) not in known_files:
                    arrived.setdefault(_path(uid, records), []).append(uid)
            staying += len(joining) - sum(map(len, arrived.values()))  # what older files gained is here already
            for units in arrived.values():
                if len(units) >= layers.MIN_GROUP and staying + len(units) > layers.MAX_GROUP:
                    text = treename.program_record(records, units)
                    beside.append({"id": layers._gid(units), "members": units, "subtree": units, "split_from": gid,
                                   **{key: text[key] for key in ("title", "capability", "summary")}, "note": PROGRAM_TEXT})
                    ask[beside[-1]["id"]] = {"new": units}
                    joining = [uid for uid in joining if uid not in units]
                else:
                    staying += len(units)
            for uid in group["members"]:
                if uid in gone:
                    _mark(ask, gid, "gone", skeleton.symbol_words(uid))
                elif uid in changed:
                    _mark(ask, gid, "changed", uid)
            for uid in joining:
                _mark(ask, gid, "new", uid)
            group["members"] = [uid for uid in group["members"] if uid in records] + joining
            group["subtree"] = list(group["members"])
        if _store(run_dir, state, tid, groups + beside, ask):
            asked.append(tid)
    for tid in tids:
        if tid in kept or not (set(tasks[tid].get("members") or []) & changed
                               or set(tasks[tid].get("members") or []) - set(records)):
            continue
        # A task with no groups yet (pending, or grouped by the program): asked in full, on today's units.
        members = [uid for uid in tasks[tid]["members"] if uid in records]
        (state_dir(run_dir) / "accepted" / f"{tid}.json").unlink(missing_ok=True)
        if not members:
            del tasks[tid]
            continue
        tasks[tid].update(status="pending", attempts=0, round_attempts=0, output=None, members=members, candidates=[
            grp for grp in ([u for u in row if u in records] for row in tasks[tid].get("candidates") or []) if grp]
            or [members], linked=[grp for grp in tasks[tid].get("linked") or [] if set(grp) <= set(records)])
        asked.append(tid)
    return {"asked": asked, "placed": {uid: list(where) for uid, where in sorted(placed.items())}, "gone": sorted(gone)}


def remember(run_dir: Path, state: dict[str, Any], tids: list[str], below: list[dict]) -> None:
    """Note, for each group of a finished upper layer, the child texts it was written from."""
    read = state["clustering"].setdefault("read", {})
    texts = {group["id"]: layers.group_text_fingerprint(group) for group in below}
    for tid in tids:
        for group in (_load(run_dir, state["tasks"][tid]) or ([], {}))[0]:
            read.setdefault(group["id"], {child: texts[child] for child in group["members"] if child in texts})


def _arrivals(children: dict[str, dict], parent: dict[str, str]) -> dict[str, tuple[list[str], str | None]]:
    """``{oldest new group: (it and every group divided from it, the parent it came from)}`` for the
    groups the layer above has not seen. A new group may be divided before that layer sees it, so
    the parts name a group which is itself a stranger there: follow them to the one it knows."""
    arrivals: dict[str, tuple[list[str], str | None]] = {}
    for gid in children:
        if gid in parent:
            continue
        oldest, seen = gid, {gid}
        while (source := (children.get(oldest) or {}).get("split_from")) and source not in parent and source not in seen:
            oldest = source
            seen.add(source)
        arrivals.setdefault(oldest, ([], parent.get(source)))[0].append(gid)
    return arrivals


def _parent_of(groups: list[dict]) -> dict[str, str]:
    return {child: group["id"] for group in groups for child in group["members"]}


def queue_route(run_dir: Path, state: dict[str, Any], tids: list[str], below: list[dict],
                records: dict[str, dict], edges: list[dict]) -> bool:
    """Whether the layer above the leaves (``tids``) must wait for the ``ROUTE`` task. It is asked
    once a run, about whole new files placed by location alone, without a call to or from code the
    map had."""
    tasks = state["tasks"]
    if ROUTE in tasks:
        return not settled(state, tasks[ROUTE])
    if any(tasks[tid]["status"] != "done" for tid in tids):
        return False
    placed = (state["clustering"].get("last_update") or {}).get("placed") or {}
    by_location = {uid for uid, (_, rule) in placed.items() if rule in placement.BY_LOCATION}
    if not by_location:
        return False
    parents = [group for tid in tids for group in (_load(run_dir, tasks[tid]) or ([], {}))[0]]
    children = {group["id"]: group for group in below}
    in_file: dict[str, set[str]] = {}
    for uid in records:
        in_file.setdefault(_path(uid, records), set()).add(uid)
    called = {end for edge in edges if edge.get("kind") == "call"
              for end, other in ((edge["from"], edge["to"]), (edge["to"], edge["from"])) if other not in placed}
    files = {}
    for oldest, (parts, _) in _arrivals(children, _parent_of(parents)).items():
        units = {uid for gid in parts for uid in children[gid]["subtree"]}
        paths = sorted({_path(uid, records) for uid in units})
        if units <= by_location - called and all(in_file[path] <= units for path in paths):
            files[oldest] = {"paths": paths, "parts": parts}
    if not files or len(parents) < 2:
        return False
    tasks[ROUTE] = new_task(ROUTE, "route", files=files, parents=[group["id"] for group in parents])
    log_event(run_dir, "queue", f"{ROUTE}: which part of the map takes {len(files)} new file(s) no call ties to it",
              task=ROUTE, files=[path for row in files.values() for path in row["paths"]])
    return True


def route_body(task: dict[str, Any], below: list[dict], above: list[dict]) -> str:
    """The prompt of the ``ROUTE`` task: a title and one sentence for each new group and each parent."""
    texts = {group["id"]: " · ".join(" ".join(str(group.get(key) or "").split()) for key in ("title", "capability"))
             for group in [*below, *above]}
    files = [f"F{number}: {', '.join(row['paths'])}\n" + "\n".join(f"  - {texts[gid]}" for gid in row["parts"] if gid in texts)
             for number, row in enumerate(task["files"].values(), 1)]
    return prompts.route_prompt(files, [f"P{number}: {texts.get(gid, gid)}" for number, gid in enumerate(task["parents"], 1)])


def settle_route(task: dict[str, Any], value: dict[str, Any] | None, error: str | None,
                 final: bool) -> tuple[str | None, dict | None, list[str]]:
    """``{oldest new group: parent}``. A file without a usable answer stays where the rules put it:
    a placement is never worth stopping the run, and the flag says what went wrong."""
    rows = value.get("files") if isinstance(value, dict) else None
    said = {str(row.get("file")): str(row.get("part")) for row in rows or [] if isinstance(row, dict)} if isinstance(rows, list) else {}
    parents = {f"P{number}": gid for number, gid in enumerate(task["parents"], 1)}
    homes, flags = {}, []
    for number, (oldest, row) in enumerate(task["files"].items(), 1):
        if (part := said.get(f"F{number}")) in parents:
            homes[oldest] = parents[part]
        else:
            flags.append(f"F{number} ({', '.join(row['paths'])}) needs one part, P1 to P{len(parents)}")
    if flags and not final:
        return error or "schema_error:" + "; ".join(flags), None, []
    return None, {"homes": homes}, [f"placed by rule: {flag}" + (f" ({error[:300]})" if error else "") for flag in flags]


def update_parents(run_dir: Path, state: dict[str, Any], tids: list[str], below: list[dict],
                   edges: list[dict]) -> bool:
    """Bring one upper layer to the groups below it now; False when too many of them are strangers
    to it (the layer below was grouped anew) and the layer must be asked from the start.

    A layer still being asked, or grouped by the program after a failed answer, has no text of its
    own to bring up to date: it only has to name the groups that exist."""
    tasks, children = state["tasks"], {group["id"]: group for group in below}
    kept = {tid: held for tid in tids if settled(state, tasks[tid]) and (held := _load(run_dir, tasks[tid]))}
    if len(kept) < len(tids):
        return set(children) == {member for tid in tids for member in tasks[tid]["members"]}
    remember(run_dir, state, tids, below)
    read = state["clustering"].get("read") or {}
    texts = {gid: layers.group_text_fingerprint(group) for gid, group in children.items()}
    parent = _parent_of([group for groups, _ in kept.values() for group in groups])
    joining: dict[str, list[str]] = {}
    arrivals = _arrivals(children, parent)
    if sum(len(gids) for gids, home in arrivals.values() if home is None) > REGROUP_SHARE * len(children):
        return False
    owner = {uid: parent[gid] for gid, group in children.items() if gid in parent for uid in group["subtree"]}
    routed = (read_accepted(run_dir, ROUTE) or {}).get("homes") or {}
    for oldest, (gids, home) in arrivals.items():
        home = routed.get(oldest) or home
        if home is None:
            inside = {uid for gid in gids for uid in children[gid]["subtree"]}
            ties = Counter(owner[b] for edge in edges for a, b in ((edge["from"], edge["to"]), (edge["to"], edge["from"]))
                           if a in inside and b in owner)
            home = max(ties, key=lambda key: (ties[key], key), default=kept[tids[-1]][0][-1]["id"])
        joining.setdefault(home, []).extend(gids)
    for tid, (groups, ask) in kept.items():
        for group in groups:
            gid = group["id"]
            group["members"] = [child for child in group["members"] if child in children] + joining.get(gid, [])
            group["subtree"] = [uid for child in group["members"] for uid in children[child]["subtree"]]
            before = read.get(gid) or {}
            for child in group["members"]:
                if child not in before:
                    _mark(ask, gid, "new", child)
                elif before[child] != texts[child]:
                    _mark(ask, gid, "changed", child)
            if set(before) - set(group["members"]):
                ask.setdefault(gid, {}).setdefault("gone", ["a group that no longer exists"])
            if gid in ask:
                read[gid] = {child: texts[child] for child in group["members"]}
        _store(run_dir, state, tid, groups, ask)
    return True


# ----------------------------------------------------------------- the ask and its answer


def _divides(group: dict, row: dict) -> bool:
    return bool(row.get("new")) and len(group["members"]) > layers.MAX_GROUP


def _inseparable(group: dict, level: int, records: dict[str, dict], subtrees: dict[str, list[str]]) -> list[list[str]]:
    """The members a division leaves in one part: those that hold a function, class or namespace and what is
    declared inside it (``Outer`` and ``Outer.inner`` of one file), at every depth. A set too large for a part, or
    that would leave the other members no part of their own, may be divided like any other; what is declared
    inside one of its members (``Outer.inner`` and ``Outer.inner.step``) is then held on its own."""
    holders: dict[tuple[str, str], dict[str, None]] = {}
    declared, nested = set(), set()
    for member in group["members"]:
        for uid in [member] if level == 1 else subtrees.get(member, []):
            for pieces in (sid.split("::") for sid in (records.get(uid) or {}).get("members") or [uid]):
                names = pieces[2].split(".") if len(pieces) > 2 else []
                owners = [(pieces[0], ".".join(names[:depth])) for depth in range(1, len(names) + 1)]
                declared.update(owners[-1:])
                nested.update(owners[:-1])
                for owner in owners:
                    holders.setdefault(owner, {})[member] = None
    limit = min(layers.MAX_GROUP, len(group["members"]) - layers.MIN_GROUP)
    sets = {member: {member} for member in group["members"]}
    for owner in sorted(holders, key=lambda owner: owner[1].count(".")):  # from the outside in
        joined = set().union(*(sets[member] for member in holders[owner]))
        if owner in declared & nested and len(joined) <= limit:
            sets.update(dict.fromkeys(joined, joined))
    whole = {id(one): one for one in sets.values() if len(one) > 1}
    return [[member for member in group["members"] if member in one] for one in whole.values()]


def _unwritten(group: dict) -> bool:
    return str(group.get("note") or "").startswith("program-made group")


def _asked(held: dict[str, Any]) -> list[tuple[str, dict, dict]]:
    """``(label, group, what changed)`` for each group the task asks about."""
    return [(f"G{number}", group, held["ask"][group["id"]]) for number, group in
            enumerate((group for group in held["groups"] if group["id"] in held["ask"]), 1)]


def body(run_dir: Path, task: dict[str, Any], records: dict[str, dict], below: list[dict] | None) -> str:
    """The prompt of a task that brings groups up to date."""
    children = {group["id"]: group for group in below or []}
    subtrees = {gid: child.get("subtree") or [] for gid, child in children.items()}

    def line(member: str, full: bool) -> str:
        if task["level"] > 1:
            child = children[member]
            texts = [child["title"], child.get("capability"), child.get("summary") if full else None]
        else:
            texts = [_path(member, records).rsplit("/", 1)[-1], skeleton.symbol_words(member).strip(), summary_sentence(records[member]) if full else None]
        return " · ".join(" ".join(text.split()) for text in texts if text)

    blocks = []
    for label, group, row in _asked(waiting(run_dir, task) or {"groups": [], "ask": {}}):
        divide = _divides(group, row)
        lines = ([f"## {label} — a new group, no text yet"] if _unwritten(group) else
                 [f"## {label} — {group['title']}", f"capability: {group['capability']}", f"summary: {group['summary']}"])
        if divide:
            lines.append(f"This group now has {len(group['members'])} members, more than {layers.MAX_GROUP}: it may be divided.")
            labels = {member: f"m{number}" for number, member in enumerate(group["members"], 1)}
            lines += [f"Keep in one part: {', '.join(labels[member] for member in one)} (a function, class or namespace and "
                      "what is declared inside it)." for one in _inseparable(group, task["level"], records, subtrees)]
        for number, member in enumerate(group["members"], 1):
            mark = "new" if member in row.get("new", []) else "changed" if member in row.get("changed", []) else ""
            lines.append(f"  {f'm{number}: ' if divide else '- '}{f'[{mark}] ' if mark else ''}"
                         + line(member, bool(mark) or divide))
        lines += [f"  - [gone] {name}" for name in row.get("gone", [])]
        blocks.append("\n".join(lines))
    return prompts.group_update_prompt(task["level"], blocks)


def _rewritten(group: dict, row: dict) -> dict | None:
    fields = {key: " ".join(str(row.get(key) or "").split()) for key in ("title", "capability", "summary")}
    kept = {key: value for key, value in group.items() if key not in {"note", "why"}}
    return {**kept, **fields} if all(fields.values()) else None


def _no_labels(rows: list[dict]) -> str:
    """Which parts of a division name their members by something else than a list of labels; "" when none does."""
    wrong = [str(number) for number, row in enumerate(rows, 1) if not isinstance(row.get("members"), list)
             or not all(isinstance(label, str) for label in row["members"])]
    return f'; "members" of part {", ".join(wrong)} is not a list of labels such as ["m1", "m2"]' if wrong else ""


def _parts(group: dict, rows: list[dict], level: int, subtrees: dict[str, list[str]],
           records: dict[str, dict]) -> list[dict] | None:
    """A divided group: every member in one part, no part of one, no ``_inseparable`` set in two. The part with most of the
    members the group had keeps its id; the others say which group they came from."""
    if _no_labels(rows):
        return None
    labels = {f"m{number}": member for number, member in enumerate(group["members"], 1)}
    listed = [row["members"] for row in rows]
    if sorted(label for part in listed for label in part) != sorted(labels) or min(map(len, listed)) < layers.MIN_GROUP:
        return None
    part_of = {labels[label]: number for number, part in enumerate(listed) for label in part}
    if any(len({part_of[member] for member in one}) > 1 for one in _inseparable(group, level, records, subtrees)):
        return None
    parts = []
    for row, part in zip(rows, listed):
        members = [labels[label] for label in part]
        subtree = layers._subtree_for(members, level, subtrees)
        written = _rewritten({**group, "id": layers._gid(subtree), "members": members, "subtree": subtree,
                              "split_from": group["id"]}, row)
        if written is None:
            return None
        parts.append(written)
    return parts


def settle(run_dir: Path, state: dict[str, Any], task: dict[str, Any], value: dict[str, Any] | None,
           error: str | None, final: bool, subtrees: dict[str, list[str]],
           records: dict[str, dict]) -> tuple[str | None, dict | None, list[str]]:
    """Fold the answer into the task's groups. On the last answer a group without a usable one keeps
    its text, and names the members that joined it."""
    held, level = waiting(run_dir, task) or {"groups": [], "ask": {}}, task["level"]
    rows = value.get("groups") if isinstance(value, dict) else None
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    asked = _asked(held)
    if len(asked) == 1:
        rows = [{"group": asked[0][0], **row} for row in rows]
    replaced: dict[str, list[dict]] = {}
    problems, flags = [], []
    for label, group, row in asked:
        mine = [answer for answer in rows if str(answer.get("group")) == label]
        if len(mine) == 1 and mine[0].get("unchanged") is True and not _unwritten(group):
            replaced[group["id"]] = [group]
        elif len(mine) == 1 and (written := _rewritten(group, mine[0])):
            replaced[group["id"]] = [written]
        elif len(mine) > 1 and _divides(group, row) and (parts := _parts(group, mine, level, subtrees, records)):
            old = set(group["members"]) - set(row["new"])
            stays = max(parts, key=lambda part: len(old & set(part["members"])))
            stays["id"] = group["id"]
            stays["split_from"] = group.get("split_from")
            replaced[group["id"]] = [stays, *(part for part in parts if part is not stays)]
            if level > 1:  # each part was written from its own members: ``remember`` notes them afresh
                state["clustering"].get("read", {}).pop(group["id"], None)
            flags.append(f"{group['title']!r} was divided into {len(parts)} groups")
        else:
            problems.append(f"{label} needs one object with title, capability and summary, or \"unchanged\": true"
                            + ("; to divide it, one object per part, with every member in exactly one part of two or more, "
                               "and the members of a \"Keep in one part\" line together" + (_no_labels(mine) if len(mine) > 1 else "")
                               if _divides(group, row) else ""))
    if problems and not final:
        return error or "schema_error:" + "; ".join(problems), None, []
    for _, group, row in asked:
        if group["id"] not in replaced:
            if level == 1 and not _unwritten(group):
                layers._add_holds(group, [skeleton.symbol_words(uid) for uid in row.get("new", [])], level)
            replaced[group["id"]] = layers._drop_merge_notes([group])
            flags.append(f"{group['title']!r} keeps its earlier text: no usable answer")
    task.pop("refresh", None)
    partial_path(run_dir, task["id"]).unlink(missing_ok=True)
    groups = [new for group in held["groups"] for new in replaced.get(group["id"], [group])]
    log_event(run_dir, "update", f"{task['id']}: {len(asked)} of {len(held['groups'])} group(s) brought up to date",
              task=task["id"], asked=len(asked), groups=len(groups))
    return None, {"groups": groups}, flags
