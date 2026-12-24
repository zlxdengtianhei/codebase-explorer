"""Which existing group a unit that is new to the map joins.

An update keeps the groups it has, so a new unit needs a home among them. The rules run from
the strongest tie to the weakest and the first that names a group decides:

* ``moved`` - the unit left another file under the same kind and name: it keeps its group (the
  leftover code of a file has no name of its own and never counts as moved);
* ``same_class`` / ``same_kind`` - units of its class, else of its kind, in its file;
* ``linked`` - its ``mustlink`` partner (declaration and implementation, test and subject);
* ``calls`` - the group that holds more than half of the units it calls or is called by;
* ``same_file`` / ``same_directory`` - where most of its file, then its directory, already is;
* ``nearest`` - the group whose files share the longest path with it, the smallest on a tie.

Units that arrive together stay together: a file the map has never seen, or a new class, is
placed as one. No rule asks a model, and the same input gives the same answer.
"""
from __future__ import annotations

import posixpath
from collections import Counter, defaultdict

from cbe import mustlink, skeleton, symbols

#: The rules that only know where a file lies, not what it does.
BY_LOCATION = {"same_directory", "nearest"}


def _describe(uid: str, record: dict) -> tuple[str, str, str, str]:
    """``(path, kind, name, class)`` of a unit; a class is its own class."""
    pieces = uid.split("::")
    path = (skeleton.unit_paths(record) or [pieces[0] if len(pieces) > 2 else ""])[0]
    kind = str(record.get("kind") or (pieces[1] if len(pieces) > 2 else ""))
    name = skeleton.symbol_words(uid)
    return path, kind, name, name if kind == "class" else name.rpartition(".")[0]


def _shared_depth(a: str, b: str) -> int:
    depth = 0
    for left, right in zip(posixpath.dirname(a).split("/"), posixpath.dirname(b).split("/")):
        if left != right:
            break
        depth += 1
    return depth


def place(new: set[str], records: dict[str, dict], homes: dict[str, str], edges: list[dict],
          gone: dict[str, str] | None = None) -> dict[str, tuple[str, str]]:
    """``{new unit: (group id, rule)}``.

    ``homes`` maps every unit that is already grouped to its group; ``gone`` maps the units the
    code no longer has to the group they were in, which is where a moved unit is looked up."""
    if not new or not homes:
        return {}
    facts = {uid: _describe(uid, records.get(uid) or {}) for uid in new | set(homes)}
    homes = dict(homes)
    order = {gid: index for index, gid in enumerate(dict.fromkeys([*homes.values(), *(gone or {}).values()]))}
    placed: dict[str, tuple[str, str]] = {}

    left: dict[tuple[str, str], list[str]] = defaultdict(list)
    for uid in gone or {}:
        pieces = uid.split("::")
        if len(pieces) > 2 and symbols.is_named(pieces[1], pieces[2]):
            left[pieces[1], pieces[2]].append(uid)
    for uid in sorted(new):
        pieces = uid.split("::")
        former = left.get((pieces[1], pieces[2]), []) if len(pieces) > 2 else []
        if len(former) == 1 and gone[former[0]] in order:
            placed[uid] = gone[former[0]], "moved"
    homes.update({uid: gid for uid, (gid, _) in placed.items()})

    in_file: dict[str, list[str]] = defaultdict(list)
    for uid in homes:
        in_file[facts[uid][0]].append(uid)
    in_directory: dict[str, Counter] = defaultdict(Counter)
    for path, uids in in_file.items():
        in_directory[posixpath.dirname(path)].update(homes[uid] for uid in uids)
    linked: dict[str, set[str]] = defaultdict(set)
    for a, b in mustlink.links(records, edges)["pairs"]:
        linked[a].add(b)
        linked[b].add(a)
    calls: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        if edge.get("kind") == "call":
            calls[edge["from"]].add(edge["to"])
            calls[edge["to"]].add(edge["from"])

    together: dict[tuple, list[str]] = defaultdict(list)
    for uid in sorted(new - set(placed)):
        path, _, _, cls = facts[uid]
        if path not in in_file:
            together[path,].append(uid)
        elif cls and not any(facts[other][3] == cls for other in in_file[path]):
            together[path, cls].append(uid)
        else:
            together[path, cls, uid].append(uid)

    for pool in together.values():
        path = facts[pool[0]][0]
        classes, kinds = {facts[uid][3] for uid in pool} - {""}, {facts[uid][1] for uid in pool}
        neighbours = {other for uid in pool for other in calls[uid] if other in homes}
        near = Counter(homes[other] for other in neighbours)

        def most(votes: Counter) -> str | None:
            return max(votes, key=lambda gid: (votes[gid], near[gid], -order[gid]), default=None)

        def called() -> str | None:
            best = most(near)
            return best if best is not None and near[best] * 2 > len(neighbours) else None

        def nearest() -> str:
            depth, size = Counter(), Counter(homes.values())
            for other, uids in in_file.items():
                for gid in {homes[uid] for uid in uids}:
                    depth[gid] = max(depth[gid], _shared_depth(path, other))
            return min(size, key=lambda gid: (-depth[gid], size[gid], order[gid]))

        here = in_file.get(path, [])
        gid, rule = next((gid, rule) for rule, find in (
            ("same_class", lambda: most(Counter(homes[uid] for uid in here if facts[uid][3] in classes))),
            ("same_kind", lambda: most(Counter(homes[uid] for uid in here if facts[uid][1] in kinds))),
            ("linked", lambda: most(Counter(homes[o] for uid in pool for o in linked[uid] if o in homes))),
            ("calls", called),
            ("same_file", lambda: most(Counter(homes[uid] for uid in here))),
            ("same_directory", lambda: most(in_directory.get(posixpath.dirname(path), Counter()))),
            ("nearest", nearest)) if (gid := find()) is not None)
        placed.update({uid: (gid, rule) for uid in pool})
    return placed
