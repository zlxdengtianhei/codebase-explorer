"""Layered clustering: the model groups detail, one level at a time, into a module tree.

The program freezes the source once, writes one detail per function, method and
class (``checks``, ``prompts``), and then never sends source again. This module
turns the detail into a tree:

* ``candidate_groups`` - the program grouping (``skeleton``) used only as a hint;
* ``leaf_chunks`` / ``group_chunks`` - about ``LAYER_BATCH_TOKENS`` of detail per
  layer task;
* ``blocks`` - what one task sees: members, candidate groups, call counts;
* ``decode`` - one layer answer into groups, with the program checks of design
  2.3 (each member once, 2-12 members, summary length caps); a group above 12
  members is sent back once so its author can divide it by function;
* ``fallback_groups`` - what the program makes of a chunk whose answer stays
  unusable (design 2.3: fall back to the candidate grouping, not to a re-ask);
* ``assemble`` - the layers into the published tree.

Layers are numbered from the leaves: layer 1 groups units into modules, layer 2
groups modules into systems, and so on. How many layers exist is decided while
the run goes on: a layer whose groups are at most ``TOP_MAX`` is the top, and the
overview (L0) is written from it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cbe import mustlink, skeleton, treename
from cbe.limits import CAPABILITY_MAX_TOKENS, TITLE_MAX_TOKENS
from cbe.records import summary_sentence
from cbe.treename import normalize_title
from cbe.token_budget import count_text_tokens

LAYER_BATCH_TOKENS = 12_000
#: Design 2.3: one leaf chunk holds about this many members, so one author can group it.
MAX_CHUNK_MEMBERS = 120
MIN_GROUP = 2
MAX_GROUP = 12
TOP_MAX = 8
#: Summary caps by the layer above the leaves (design 2.3: 150 / 300 / 500 tokens).
SUMMARY_CAPS = {1: 150, 2: 300}
SUMMARY_CAP_TOP = 500
#: Design 2.3: a chunk of N members is expected to become about N/8 groups.
MEMBERS_PER_GROUP = 8


class LayerError(ValueError):
    """A layer answer breaks a structural invariant (cannot partition the members)."""


class LayerShapeError(LayerError):
    """Retained for structural invariant compatibility; soft group-size deviations emit LayerQualitySignal instead."""


@dataclass(frozen=True)
class LayerQualitySignal:
    """Structured soft-signal diagnostic for layer shape or length (never throws or truncates)."""

    code: str  # oversized_group | undersized_group | split_mustlink | summary_length_signal | capability_length_signal | title_length_signal
    level: int
    group_title: str
    observed: int
    signal_bound: int
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "level": self.level,
            "group_title": self.group_title,
            "observed": self.observed,
            "signal_bound": self.signal_bound,
            "message": self.message,
        }


@dataclass
class EarlyStopStats:
    """Two-level semantic early-stop telemetry for incremental layer updates."""

    level1_stopped_units: list[str] = field(default_factory=list)
    level2_stopped_nodes: list[str] = field(default_factory=list)
    propagated_l1_tasks: list[str] = field(default_factory=list)
    propagated_upper_layers: bool = False
    skipped_upper_layers: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "level1_stopped_units": list(self.level1_stopped_units),
            "level2_stopped_nodes": list(self.level2_stopped_nodes),
            "propagated_l1_tasks": list(self.propagated_l1_tasks),
            "propagated_upper_layers": self.propagated_upper_layers,
            "skipped_upper_layers": self.skipped_upper_layers,
            "reason": self.reason,
        }


def unit_contract_fingerprint(record: dict[str, Any]) -> str:
    """Normalized semantic contract digest of a unit (whitespace-insensitive)."""
    payload = {
        "explain": " ".join(str(record.get("explain") or "").split()),
        "summary": " ".join(str(record.get("summary") or "").split()),
        "signature": " ".join(str(record.get("signature") or "").split()),
        "extras": [
            {"topic": str(e.get("topic") or ""), "note": " ".join(str(e.get("note") or "").split())}
            for e in (record.get("extras") or [])
            if isinstance(e, dict)
        ],
        "uncertainties": [" ".join(str(u).split()) for u in (record.get("uncertainties") or [])],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def layer_semantic_fingerprint(groups: list[dict[str, Any]]) -> str:
    """Normalized semantic fingerprint of one layer's groups for Level-2 early stop."""
    canonical = sorted(
        (
            {
                "title": normalize_title(str(g.get("title") or "")),
                "capability": " ".join(str(g.get("capability") or "").split()).lower(),
                "summary": " ".join(str(g.get("summary") or "").split()).lower(),
                "subtree": sorted(str(u) for u in (g.get("subtree") or g.get("members") or [])),
            }
            for g in groups
        ),
        key=lambda row: (row["title"], tuple(row["subtree"])),
    )
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def group_text_fingerprint(group: dict[str, Any]) -> str:
    """What a parent reads of a group: its title, capability and summary, not its members."""
    return layer_semantic_fingerprint([{key: group.get(key) for key in ("title", "capability", "summary")}])


def classify_level1_delta(
    delta_report: Any,
    *,
    prev_unit_records: dict[str, dict[str, Any]] | None = None,
    new_unit_records: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[str], list[str]]:
    """Single source of truth for Level-1 early-stop classification.

    Returns ``(stopped_units, propagating_units)``:
    - Any added or removed symbol propagates.
    - Any modified symbol with a contract-changing reason (``signature`` or
      ``out_calls``), or whose semantic contract fingerprint changed, propagates.
    - Only body-only modified symbols whose contract fingerprint stayed
      identical qualify as ``stopped_units``. Untouched ``unchanged`` symbols
      never count as stopped edits and never suppress propagation of another
      symbol's contract change.
    """
    if delta_report is None:
        return [], []
    from cbe.delta import CONTRACT_CHANGE_REASONS

    stopped: set[str] = set()
    propagating: set[str] = set()

    for key in getattr(delta_report, "added", []) or []:
        if key:
            propagating.add(key)
    for key in getattr(delta_report, "removed", []) or []:
        if key:
            propagating.add(key)

    for item in getattr(delta_report, "modified", []) or []:
        key = getattr(item, "canonical_key", "")
        if not key:
            continue
        reasons = set(getattr(item, "reasons", ()) or ())
        if reasons & CONTRACT_CHANGE_REASONS:
            propagating.add(key)
            continue
        prev_rec = (prev_unit_records or {}).get(key)
        new_rec = (new_unit_records or {}).get(key)
        if prev_rec is not None and new_rec is not None and unit_contract_fingerprint(prev_rec) != unit_contract_fingerprint(new_rec):
            propagating.add(key)
        else:
            stopped.add(key)

    return sorted(stopped - propagating), sorted(propagating)


def evaluate_early_stop(
    prev_layer_groups: list[dict[str, Any]],
    new_layer_groups: list[dict[str, Any]],
    *,
    delta_report: Any = None,
    prev_unit_records: dict[str, dict[str, Any]] | None = None,
    new_unit_records: dict[str, dict[str, Any]] | None = None,
) -> EarlyStopStats:
    """Evaluate two-level semantic early stop across code delta (L1) and layer recompute (L2).

    - Level 1: only when ``delta_report`` has NO propagating changes (no added,
      removed, signature, outgoing-call, or semantic-contract changes) and at
      least one body-only modified unit was stopped, stop before upper aggregation.
    - Level 2: after lower-layer groups recompute, if ``layer_semantic_fingerprint`` matches
      the previous layer's semantic fingerprint, stop propagation to higher layers and overview.
    """
    level1_stopped, level1_propagating = classify_level1_delta(
        delta_report,
        prev_unit_records=prev_unit_records,
        new_unit_records=new_unit_records,
    )

    prev_fp = layer_semantic_fingerprint(prev_layer_groups) if prev_layer_groups else ""
    new_fp = layer_semantic_fingerprint(new_layer_groups) if new_layer_groups else ""

    if prev_fp and new_fp and prev_fp == new_fp:
        return EarlyStopStats(
            level1_stopped_units=level1_stopped,
            level2_stopped_nodes=[str(g.get("id") or g.get("title") or "") for g in new_layer_groups],
            propagated_l1_tasks=[],
            propagated_upper_layers=False,
            skipped_upper_layers=True,
            reason="level2_semantic_summary_unchanged",
        )
    if level1_stopped and not level1_propagating and not (prev_layer_groups or new_layer_groups):
        return EarlyStopStats(
            level1_stopped_units=level1_stopped,
            level2_stopped_nodes=[],
            propagated_l1_tasks=[],
            propagated_upper_layers=False,
            skipped_upper_layers=True,
            reason="level1_contract_unchanged",
        )
    return EarlyStopStats(
        level1_stopped_units=level1_stopped,
        level2_stopped_nodes=[],
        propagated_l1_tasks=[],
        propagated_upper_layers=True,
        skipped_upper_layers=False,
        reason="semantic_summary_changed_propagate_upper",
    )


def summary_cap(level: int) -> int:
    return SUMMARY_CAPS.get(level, SUMMARY_CAPS[2] if level == 2 else SUMMARY_CAP_TOP)


def expected_groups(members: int) -> int:
    """The count the chunk hint names (design 2.3: about one group per eight members)."""
    return max(1, round(members / MEMBERS_PER_GROUP))


def leaf_plan(units: dict, edges: list[dict]) -> dict:
    """What the leaf layer starts from: the candidate grouping, and the linked unit sets.

    ``skeleton`` gives candidate groups (a hint only, design 2.3). ``mustlink`` then
    merges the candidates that hold units which must be grouped together - a declaration
    and its implementation, a test and what it tests, a header and its source - so that
    chunking cannot put them in front of two different authors. The merged candidates
    are still only a hint; the model may split them."""
    nodes = skeleton.build(units, edges)["nodes"]
    hinted = [sorted(node["unit_ids"]) for node in nodes if node.get("unit_ids")]
    merged = mustlink.merge(hinted, mustlink.links(units, edges)["pairs"], max_group=MAX_GROUP)
    return merged


def candidate_groups(units: dict, edges: list[dict]) -> list[list[str]]:
    """The program's leaf grouping, a hint only (``skeleton`` output, merged by ``mustlink``)."""
    return leaf_plan(units, edges)["candidates"]


def _member_tokens(unit: dict) -> int:
    return count_text_tokens(summary_sentence(unit)) + 8


def leaf_chunks(
    units: dict,
    candidates: list[list[str]],
    linked: list[list[str]] | None = None,
    *,
    fixed_prompt_tokens: int | None = None,
) -> list[dict]:
    """Cut the detail into balanced chunks around ``LAYER_BATCH_TOKENS`` and ``MAX_CHUNK_MEMBERS``,
    keeping candidates whole (design 2.3 + Module 3 ``prompt_tokens`` balance).

    A candidate is never split, so a ``mustlink`` set inside it is never split either.
    Each chunk carries the linked sets it holds (``linked``), for the answer check."""
    from cbe.cluster import DEFAULT_FIXED_PROMPT_TOKENS, balance_layer_chunks

    items = []
    for idx, candidate in enumerate(candidates):
        inside = [uid for uid in candidate if uid in units]
        size = sum(_member_tokens(units[uid]) for uid in inside) + 60
        items.append({
            "id": f"c{idx}",
            "tokens": size,
            "member_count": len(inside),
            "candidate": list(candidate),
        })
    grouped_items, _report = balance_layer_chunks(
        items,
        target_tokens=LAYER_BATCH_TOKENS,
        max_tokens=LAYER_BATCH_TOKENS,
        max_members=MAX_CHUNK_MEMBERS,
        fixed_prompt_tokens=(
            DEFAULT_FIXED_PROMPT_TOKENS if fixed_prompt_tokens is None else fixed_prompt_tokens
        ),
    )
    chunks = []
    for group_list in grouped_items:
        cands = [it["candidate"] for it in group_list]
        members = [uid for grp in cands for uid in grp]
        members_here = set(members)
        chunks.append({
            "members": members,
            "candidates": cands,
            "linked": [list(grp) for grp in linked or [] if set(grp) <= members_here],
        })
    return chunks


def group_chunks(
    groups: list[dict],
    *,
    fixed_prompt_tokens: int | None = None,
) -> list[dict]:
    """Cut one layer's groups into balanced chunks around ``LAYER_BATCH_TOKENS`` of summaries."""
    from cbe.cluster import DEFAULT_FIXED_PROMPT_TOKENS, balance_layer_chunks

    items = []
    for group in groups:
        size = (
            count_text_tokens(group.get("title") or "")
            + count_text_tokens(group.get("capability") or "")
            + count_text_tokens(group.get("summary") or "")
            + 24
        )
        items.append({
            "id": group["id"],
            "tokens": size,
            "member_count": 1,
            "group": group,
        })
    grouped_items, _report = balance_layer_chunks(
        items,
        target_tokens=LAYER_BATCH_TOKENS,
        max_tokens=LAYER_BATCH_TOKENS,
        fixed_prompt_tokens=(
            DEFAULT_FIXED_PROMPT_TOKENS if fixed_prompt_tokens is None else fixed_prompt_tokens
        ),
    )
    return [{"members": [it["id"] for it in grp]} for grp in grouped_items]


def labels_for(members: list[str], *, unit_layer: bool) -> dict[str, str]:
    """``{member: label}``: u1, u2 ... for a unit layer, g1, g2 ... above it."""
    prefix = "u" if unit_layer else "g"
    return {member: f"{prefix}{i + 1}" for i, member in enumerate(members)}


def _edge_table(edges: list[dict], membership: dict[str, str]) -> dict[tuple[str, str], int]:
    """Call counts between the groups ``membership`` puts each end in; ``(a, a)`` counts calls inside ``a``."""
    counts: Counter = Counter()
    for edge in edges:
        a, b = membership.get(edge["from"]), membership.get(edge["to"])
        if a and b:
            counts[a, b] += edge.get("count") or 1
    return dict(counts)


def leaf_blocks(units: dict, chunk: dict, labels: dict[str, str], edges: list[dict]) -> list[str]:
    """One block per candidate group: its member detail, and calls in and out of it.

    A candidate that holds a ``mustlink`` set says so in its heading, because the model
    may split a candidate group and must not split that set."""
    candidate_of = {uid: f"C{i + 1}" for i, group in enumerate(chunk["candidates"]) for uid in group}
    ties = _edge_table(edges, candidate_of)
    linked = [set(group) for group in chunk.get("linked") or []]
    blocks = []
    for index, group in enumerate(chunk["candidates"]):
        label = f"C{index + 1}"
        kept = sum(1 for group_units in linked if group_units <= set(group))
        note = f"; keep {kept} linked set(s) in one group" if kept else ""
        lines = [f"## {label}  ({len(group)} units; candidate group, not fixed{note})"]
        for uid in group:
            unit = units.get(uid)
            if unit is None:
                continue
            # The file name keeps the locality hint; the directory does not, because the
            # answer follows the work and not the tree. The symbol name is skipped when the
            # detail already opens with it (design 2.1 starts every detail with its subject).
            path = Path((skeleton.unit_paths(unit) or ["?"])[0]).name
            name = skeleton.symbol_words(uid).strip()
            text = " ".join((summary_sentence(unit) or "").split())
            head = f"  {labels[uid]}: {path} · " + (f"{name} · " if name and name.lower() not in text.lower() else "")
            lines.append(head + text)
        out = sorted(((b, n) for (a, b), n in ties.items() if a == label != b), key=lambda t: (-t[1], t[0]))
        into = sorted(((a, n) for (a, b), n in ties.items() if b == label != a), key=lambda t: (-t[1], t[0]))
        if out:
            lines.append("  calls out: " + ", ".join(f"C{int(b[1:])} x{n}" for b, n in out[:6]))
        if into:
            lines.append("  called from: " + ", ".join(f"C{int(a[1:])} x{n}" for a, n in into[:6]))
        inside = sum(n for (a, b), n in ties.items() if a == b == label)
        if inside:
            lines.append(f"  calls inside this candidate: {inside}")
        blocks.append("\n".join(lines))
    return blocks


def group_blocks(groups: list[dict], labels: dict[str, str], edges: list[dict],
                 membership: dict[str, str]) -> list[str]:
    """One block per child group of the layer below, plus the calls between them.

    ``membership`` maps a unit to the id of its group; the blocks name the groups by ``labels``."""
    ties = _edge_table(edges, membership)
    blocks = []
    for group in groups:
        gid, label = group["id"], labels[group["id"]]
        lines = [f"## {label} — {group.get('title') or group['id']}"]
        if group.get("capability"):
            lines.append(f"capability: {' '.join(group['capability'].split())}")
        if group.get("summary"):
            lines.append(f"summary: {' '.join(group['summary'].split())}")
        out = sorted(((labels[b], n) for (a, b), n in ties.items() if a == gid != b and b in labels),
                     key=lambda t: (-t[1], t[0]))
        into = sorted(((labels[a], n) for (a, b), n in ties.items() if b == gid != a and a in labels),
                      key=lambda t: (-t[1], t[0]))
        if out:
            lines.append("calls out: " + ", ".join(f"{b} x{n}" for b, n in out[:6]))
        if into:
            lines.append("called from: " + ", ".join(f"{a} x{n}" for a, n in into[:6]))
        blocks.append("\n".join(lines))
    return blocks


def _trim_tokens(text: str, cap: int) -> str:
    from cbe.checks import cut_to_tokens
    return cut_to_tokens(text, cap)


def _gid(subtree: list[str]) -> str:
    return "g" + hashlib.sha1("\n".join(sorted(subtree)).encode()).hexdigest()[:10]


def _record(
    row: dict,
    subtree: list[str],
    members: list[str],
    level: int,
    *,
    signals_out: list[LayerQualitySignal] | None = None,
) -> tuple[dict, list[str]]:
    """Build a checked group record without silently truncating prose (E4)."""
    flags: list[str] = []
    title = " ".join(str(row.get("title") or "").split())
    capability = " ".join(str(row.get("capability") or "").split())
    summary = " ".join(str(row.get("summary") or "").split())
    title_tokens = count_text_tokens(title)
    if title_tokens > TITLE_MAX_TOKENS:
        msg = f"length_signal: title has {title_tokens} tokens (soft signal {TITLE_MAX_TOKENS}); preserved without truncation"
        flags.append(msg)
        if signals_out is not None:
            signals_out.append(LayerQualitySignal("title_length_signal", level, title, title_tokens, TITLE_MAX_TOKENS, msg))
    cap_tokens_used = count_text_tokens(capability)
    if cap_tokens_used > CAPABILITY_MAX_TOKENS:
        msg = f"length_signal: capability has {cap_tokens_used} tokens (soft signal {CAPABILITY_MAX_TOKENS}); preserved without truncation"
        flags.append(msg)
        if signals_out is not None:
            signals_out.append(LayerQualitySignal("capability_length_signal", level, title, cap_tokens_used, CAPABILITY_MAX_TOKENS, msg))
    sum_tokens = count_text_tokens(summary)
    cap_tokens = summary_cap(level)
    if sum_tokens > cap_tokens:
        msg = f"length_signal: summary has {sum_tokens} tokens (soft signal {cap_tokens}); preserved without truncation"
        flags.append(msg)
        if signals_out is not None:
            signals_out.append(LayerQualitySignal("summary_length_signal", level, title, sum_tokens, cap_tokens, msg))
    group = {"id": _gid(subtree), "title": title, "capability": capability, "summary": summary,
             "members": members, "subtree": subtree}
    if isinstance(row.get("why"), str) and row["why"].strip():
        group["why"] = " ".join(row["why"].split())
    return group, flags


_SINGLE_PREFIX_RE = re.compile(r"^([A-Za-z])(\d+)$")


def _unique_label_prefix(by_label: dict[str, str]) -> str | None:
    """Return the shared single-letter prefix when every key in ``by_label`` has the same one."""
    prefix: str | None = None
    for key in by_label:
        match = _SINGLE_PREFIX_RE.fullmatch(key)
        if not match:
            return None
        if prefix is None:
            prefix = match.group(1)
        elif prefix != match.group(1):
            return None
    return prefix


def _resolve_member_label(
    label: Any,
    by_label: dict[str, str],
    prefix: str | None,
) -> tuple[str | None, str | None]:
    """Resolve a member label, safely restoring a dropped unique single-letter prefix."""
    if isinstance(label, str) and label in by_label:
        return by_label[label], None
    if prefix is None:
        return None, None
    digits: str | None = None
    if isinstance(label, int) and not isinstance(label, bool) and label >= 0:
        digits = str(label)
    elif isinstance(label, str) and label.isascii() and label.isdigit():
        digits = label
    if digits is not None:
        candidate = f"{prefix}{digits}"
        if candidate in by_label:
            return by_label[candidate], candidate
    return None, None


def decode(answer: dict, chunk: dict, labels: dict[str, str], level: int,
           subtrees: dict[str, list[str]], *, allow_split: bool = False,
           names: dict[str, str] | None = None,
           edges: list[dict] | None = None,
           signals_out: list[LayerQualitySignal] | None = None,
           force_shape: bool = False) -> tuple[list[dict], list[str]]:
    """Decode one layer answer against its chunk.

    Structural invariants (missing/duplicate members, invalid payload, missing title/capability/summary)
    raise ``LayerError``. Soft deviations (group size < 2 or > 12, split linked set, long summary)
    emit ``LayerQualitySignal`` warnings and pass through without raising ``LayerShapeError`` or
    silently chopping/truncating the author's grouping (E4).
    """
    rows = answer.get("groups") if isinstance(answer, dict) else None
    if not isinstance(rows, list):
        raise LayerError('answer needs {"groups": [...]}')
    by_label = {label: member for member, label in labels.items()}
    shared_prefix = _unique_label_prefix(by_label)
    unit_layer = level == 1
    seen: Counter = Counter()
    groups: list[dict] = []
    flags: list[str] = []
    problems: list[str] = []
    collected_signals: list[LayerQualitySignal] = signals_out if signals_out is not None else []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            problems.append(f"group {index + 1} is not an object")
            continue
        listed = row.get("members")
        members = []
        for label in listed if isinstance(listed, list) else []:
            member, normalized = _resolve_member_label(label, by_label, shared_prefix)
            if member is None:
                problems.append(f"group {index + 1} names an unknown member {label!r}")
            else:
                if normalized is not None:
                    flags.append(f"group {index + 1}: normalized member label {label!r} to {normalized!r}")
                if member not in members:
                    members.append(member)
        if not members:
            problems.append(f"group {index + 1} has no member of this chunk")
            continue
        if not all(isinstance(row.get(key), str) and row[key].strip()
                   for key in ("title", "capability", "summary")):
            problems.append(f"group {index + 1} needs title, capability and summary")
            continue
        for member in members:
            seen[member] += 1
        subtree = members if unit_layer else [u for member in members for u in subtrees.get(member, [])]
        group, length_flags = _record(row, subtree, members, level, signals_out=collected_signals)
        flags += [f"group {index + 1}: {flag}" for flag in length_flags]
        groups.append(group)
    missing = [label for member, label in labels.items() if member not in seen]
    repeated = [label for member, label in labels.items() if seen[member] > 1]
    if missing and not allow_split:
        problems.append(f"modules without a group: {', '.join(missing[:20])}")
    if repeated:
        problems.append(f"modules in more than one group: {', '.join(repeated[:20])}")
    if problems:
        raise LayerError("; ".join(problems))
    left_out = [member for member in members_in_order(labels) if seen[member] == 0]
    if left_out:
        groups, placed, still = _place_left_out(groups, left_out, list(chunk.get("candidates") or []),
                                               level, subtrees, names or {})
        flags += placed
        if still:
            raise LayerError("modules without a group: "
                             + ", ".join(labels[uid] for uid in still[:20]))
    minimum = MIN_GROUP if len(labels) >= MIN_GROUP else 1
    flags.extend(_emit_group_signals(groups, chunk, labels, level, minimum, collected_signals))
    if force_shape:
        groups, shaped = _shape_groups(groups, minimum, level, subtrees,
                                       list(chunk.get("candidates") or []), names or {}, edges)
        flags += shaped
    return groups, flags


def _emit_group_signals(
    groups: list[dict],
    chunk: dict,
    labels: dict[str, str],
    level: int,
    minimum: int,
    collected_signals: list[LayerQualitySignal],
) -> list[str]:
    """Emit soft structural warnings for split linked sets and out-of-range group sizes."""
    flags: list[str] = []
    split = _split_links(groups, list(chunk.get("linked") or []))
    if split:
        listed = ", ".join(
            " ".join(labels.get(uid, uid) for uid in grp[:4]) for grp in split[:3]
        )
        msg = (
            f"signal:split_mustlink: the program linked {listed} "
            "but the answer put them in different groups; kept as signal without rejecting"
        )
        collected_signals.append(LayerQualitySignal(
            code="split_mustlink",
            level=level,
            group_title=listed,
            observed=len(split),
            signal_bound=0,
            message=msg,
        ))
        flags.append(msg)
    oversized = [group for group in groups if len(group["members"]) > MAX_GROUP]
    undersized = [group for group in groups if len(group["members"]) < minimum] if minimum > 1 else []
    for group in oversized:
        msg = (
            f"signal:oversized_group: {group['title']!r} has {len(group['members'])} members "
            f"(soft signal <= {MAX_GROUP}); preserved without hard error"
        )
        collected_signals.append(LayerQualitySignal(
            code="oversized_group",
            level=level,
            group_title=group["title"],
            observed=len(group["members"]),
            signal_bound=MAX_GROUP,
            message=msg,
        ))
        flags.append(msg)
    for group in undersized:
        msg = (
            f"signal:undersized_group: {group['title']!r} has {len(group['members'])} member(s) "
            f"(soft signal >= {minimum}); preserved without hard error"
        )
        collected_signals.append(LayerQualitySignal(
            code="undersized_group",
            level=level,
            group_title=group["title"],
            observed=len(group["members"]),
            signal_bound=minimum,
            message=msg,
        ))
        flags.append(msg)
    return flags


def decode_with_signals(
    answer: dict,
    chunk: dict,
    labels: dict[str, str],
    level: int,
    subtrees: dict[str, list[str]],
    *,
    allow_split: bool = False,
    names: dict[str, str] | None = None,
    edges: list[dict] | None = None,
) -> tuple[list[dict], list[str], list[LayerQualitySignal]]:
    """Decode a layer answer and return structured ``LayerQualitySignal`` records alongside flags."""
    signals: list[LayerQualitySignal] = []
    groups, flags = decode(
        answer, chunk, labels, level, subtrees,
        allow_split=allow_split, names=names, edges=edges, signals_out=signals,
    )
    return groups, flags, signals


def _split_links(groups: list[dict], linked: list[list[str]]) -> list[list[str]]:
    """The linked sets an answer put in more than one group (``mustlink``)."""
    split = []
    for units in linked:
        wanted = set(units)
        homes = sum(1 for group in groups if wanted & set(group["members"]))
        if homes > 1:
            split.append(list(units))
    return split


def members_in_order(labels: dict[str, str]) -> list[str]:
    """The chunk's members in the order the prompt lists them (labels are u1, u2 ... or g1 ...)."""
    return [member for member, _ in sorted(labels.items(), key=lambda item: int(item[1][1:]))]


def _place_left_out(groups: list[dict], left_out: list[str], candidates: list[list[str]], level: int,
                    subtrees: dict[str, list[str]],
                    names: dict[str, str]) -> tuple[list[dict], list[str], list[str]]:
    """Put members a final answer left out into the group that holds their candidate.

    Design 2.3 asks once more for an answer that does not partition the members; when the
    last answer still leaves some out, its own groups are kept and the leftovers join the
    groups that already hold most of their candidate group. A leftover with no such home
    keeps the program's candidate grouping (the whole-chunk fallback)."""
    flags: list[str] = []
    remaining = list(left_out)
    for candidate in candidates:
        piece = [uid for uid in candidate if uid in remaining]
        if not piece:
            continue
        home, overlap = None, 0
        for group in groups:
            shared = len(set(group["members"]) & set(candidate))
            if shared > overlap:
                home, overlap = group, shared
        if home is None:
            continue  # no model group follows this candidate: the caller falls back per chunk
        home["members"] = home["members"] + piece
        home["subtree"] = _subtree_for(home["members"], level, subtrees)
        home["id"] = _gid(home["subtree"])
        _add_holds(home, [names.get(uid) or uid for uid in piece], level)
        remaining = [uid for uid in remaining if uid not in set(piece)]
        flags.append(f"member(s) the answer left out were placed in {home['title']!r}: "
                     + ", ".join(names.get(uid) or uid for uid in piece[:6]))
    return groups, flags, remaining


def _subtree_for(members: list[str], level: int, subtrees: dict[str, list[str]]) -> list[str]:
    return list(members) if level == 1 else [u for member in members for u in subtrees.get(member, [])]


def _units_under(group: dict, level: int, subtrees: dict[str, list[str]]) -> list[str]:
    """The inventory ids a group covers, one level up or down."""
    return _subtree_for(group["members"], level, subtrees)


def _group_ties(groups: list[dict], level: int, subtrees: dict[str, list[str]],
                edges: list[dict] | None) -> dict[tuple[int, int], int]:
    """Call edges between two groups, both directions, keyed by their answer positions."""
    owner: dict[str, int] = {}
    for index, group in enumerate(groups):
        for uid in _units_under(group, level, subtrees):
            owner.setdefault(uid, index)
    counted: Counter = Counter()
    for edge in edges or []:
        a, b = owner.get(edge.get("from")), owner.get(edge.get("to"))
        if a is None or b is None or a == b:
            continue
        counted[a, b] += edge.get("count") or 1
        counted[b, a] += edge.get("count") or 1
    return dict(counted)


def _candidate_index(groups: list[dict], candidates: list[list[str]], level: int) -> dict[str, int]:
    """``{member: candidate number}`` at the leaf layer; empty above it (no candidates there)."""
    if level != 1 or not candidates:
        return {}
    inside = {uid for group in groups for uid in group["members"]}
    return {uid: index for index, candidate in enumerate(candidates)
            for uid in candidate if uid in inside}


def _shared_candidates(a: dict, b: dict, candidate_of: dict[str, int]) -> int:
    first = {candidate_of[uid] for uid in a["members"] if uid in candidate_of}
    second = {candidate_of[uid] for uid in b["members"] if uid in candidate_of}
    return len(first & second)


def _hold_note(held: list[str], shown: int) -> str:
    """``Also holds `a`, `b` and 3 more.`` - bounded, so one bad answer cannot flood a page."""
    listed = ", ".join(f"`{label}`" for label in held[:shown])
    if len(held) > shown:
        listed += f" and {len(held) - shown} more"
    return f"Also holds {listed}."


def _add_holds(group: dict, labels: list[str], level: int) -> None:
    """Say in the group's own sentence what the program also put in it (design 2.3).

    The author's sentence stays as written; it is not pretended to cover the added
    members, so the page names them instead of claiming the old sentence is enough. A
    summary gets the same sentence, so the reader of index or page is not misled."""
    fresh = [label for label in labels if label]
    if not fresh:
        return
    group.setdefault("_capability_base", group["capability"])
    group.setdefault("_summary_base", group["summary"])
    held: list[str] = group.setdefault("_holds", [])
    for label in fresh:
        if label not in held:
            held.append(label)
    shown = 5
    note = _hold_note(held, shown)
    while shown > 1 and count_text_tokens(" " + note) > CAPABILITY_MAX_TOKENS - 16:
        shown -= 1
        note = _hold_note(held, shown)
    reserve = count_text_tokens(" " + note)
    capability = group["_capability_base"]
    if count_text_tokens(capability) + reserve > CAPABILITY_MAX_TOKENS:
        capability = _trim_tokens(capability, max(12, CAPABILITY_MAX_TOKENS - reserve))
    group["capability"] = f"{capability} {note}"
    summary = group["_summary_base"]
    cap = summary_cap(level)
    if count_text_tokens(summary) + reserve > cap:
        summary = _trim_tokens(summary, max(1, cap - reserve))
    group["summary"] = f"{summary} {note}"


def _drop_merge_notes(groups: list[dict]) -> list[dict]:
    for group in groups:
        for key in ("_capability_base", "_summary_base", "_holds"):
            group.pop(key, None)
    return groups


def _merge_undersized(groups: list[dict], minimum: int, level: int, subtrees: dict[str, list[str]],
                      candidates: list[list[str]], names: dict[str, str],
                      edges: list[dict] | None) -> tuple[list[dict], list[str]]:
    """Place a group below ``minimum`` in the group it is tied to - never by answer order.

    Design 2.3 and the second judge: a single-member group does not join the group that
    happens to be listed before it. The program prefers the group it shares the most call
    edges with; with no edges it prefers the group that holds members of the same
    candidate group; answer order is only the last tie-break. The host's sentence and
    summary are written again (``_add_holds``) so the page names the added group. When no
    group has room below the ceiling, one member moves instead of merging."""
    flags: list[str] = []
    current = [dict(group) for group in groups]
    while len(current) > 1:
        small = [index for index, group in enumerate(current) if len(group["members"]) < minimum]
        if not small:
            break
        ties = _group_ties(current, level, subtrees, edges)
        candidate_of = _candidate_index(current, candidates, level)
        # Prefer a host that is still below the expected group size, so one bad answer
        # cannot fill a single host to the ceiling while other groups stay alone.
        choices: list[tuple[tuple[int, int, int, int], int, int]] = []
        for index in small:
            for other_index, other in enumerate(current):
                if other_index == index:
                    continue
                if len(current[index]["members"]) + len(other["members"]) > MAX_GROUP:
                    continue
                score = (ties.get((index, other_index), 0),
                         _shared_candidates(current[index], other, candidate_of),
                         len(other["members"]), -abs(other_index - index))
                choices.append((score, index, other_index))
        roomy = [choice for choice in choices
                 if len(current[choice[2]]["members"]) < MEMBERS_PER_GROUP]
        best = max(roomy or choices, default=None)
        if best is None:
            moved = _move_one_member(current, small[0], ties, minimum, level, subtrees, names, flags)
            if not moved:
                break
            continue
        score, index, host_index = best
        host, extra = current[host_index], current[index]
        host["members"] = host["members"] + extra["members"]
        host["subtree"] = _subtree_for(host["members"], level, subtrees)
        host["id"] = _gid(host["subtree"])
        _add_holds(host, [extra.get("title") or extra["id"]], level)
        reason = (f"{score[0]} call edge(s) to it" if score[0]
                  else "same candidate group" if score[1] else "next to it in the answer")
        flags.append(f"group {extra['title']!r} merged into {host['title']!r} "
                     f"(it was too small; {reason})")
        # Keep the earlier position: the published order follows the answer, not the merge.
        current[min(index, host_index)] = host
        current.pop(max(index, host_index))
    return current, flags


def _move_one_member(groups: list[dict], index: int, ties: dict[tuple[int, int], int],
                     minimum: int, level: int, subtrees: dict[str, list[str]],
                     names: dict[str, str], flags: list[str]) -> bool:
    """No group has room: take one member from the closest group that can spare it."""
    donors = [other for other in range(len(groups))
              if other != index and len(groups[other]["members"]) > minimum]
    if not donors:
        return False
    donor = max(donors, key=lambda other: (ties.get((index, other), 0), len(groups[other]["members"])))
    moved = groups[donor]["members"].pop()
    groups[index]["members"].append(moved)
    for target in (groups[index], groups[donor]):
        target["subtree"] = _subtree_for(target["members"], level, subtrees)
        target["id"] = _gid(target["subtree"])
    label = names.get(moved) or skeleton.symbol_words(moved) or moved
    _add_holds(groups[index], [label], level)
    flags.append(f"group {groups[index]['title']!r} took one member from {groups[donor]['title']!r} "
                 "(it would have been a group of one)")
    return True


def _shape_groups(groups: list[dict], minimum: int, level: int, subtrees: dict[str, list[str]],
                  candidates: list[list[str]], names: dict[str, str],
                  edges: list[dict] | None = None) -> tuple[list[dict], list[str]]:
    """Program checks on size: merge a group of one, cut one above the ceiling by candidates.

    Design 2.3: a model answer that comes back too large a second time is cut by the
    program's candidate grouping, not by member order; each part's responsibility and
    summary are written again from that part's own members, never repeated from the
    parent group. A group of one is merged by its call edges (``_merge_undersized``),
    not by its position in the answer."""
    flags: list[str] = []
    merged = [dict(group) for group in groups]
    if minimum > 1 and len(merged) > 1:
        merged, merge_flags = _merge_undersized(merged, minimum, level, subtrees, candidates,
                                                names, edges)
        flags += merge_flags
    shaped: list[dict] = []
    for group in merged:
        members = group["members"]
        if len(members) <= MAX_GROUP:
            shaped.append(group)
            continue
        parts = (_cut_by_candidates(members, candidates, minimum) if level == 1 and candidates
                 else _pack(members))
        for index, part in enumerate(parts, 1):
            subtree = _subtree_for(part, level, subtrees)
            capability, summary = _segment_texts(group, part, index, len(parts), level, subtrees, names)
            shaped.append({**group, "id": _gid(subtree), "members": part, "subtree": subtree,
                           "title": f"{group['title']} ({index})", "capability": capability,
                           "summary": summary, "note": "program-made part (the group exceeded the member limit twice)"})
        flags.append(f"group {group['title']!r} split into {len(parts)} program groups (the {MAX_GROUP}-member limit)")
    return _drop_merge_notes(shaped), flags


def _cut_by_candidates(members: list[str], candidates: list[list[str]],
                      minimum: int) -> list[list[str]]:
    """Cut an oversized group along the program's candidate grouping (design 2.3)."""
    inside, chosen = set(members), set()
    parts: list[list[str]] = []
    for candidate in candidates:
        piece = [uid for uid in candidate if uid in inside]
        if not piece:
            continue
        chosen |= set(piece)
        parts.extend([piece] if len(piece) <= MAX_GROUP else _pack(piece))
    leftover = [uid for uid in members if uid not in chosen]
    if leftover:
        parts.extend([leftover] if len(leftover) <= MAX_GROUP else _pack(leftover))
    return _fit_sizes(parts, minimum)


def _fit_sizes(parts: list[list[str]], minimum: int) -> list[list[str]]:
    """Keep every part between ``minimum`` and ``MAX_GROUP`` after a cut.

    A part that is too small takes one member from a neighbour that can spare it; when no
    neighbour can spare one, it joins a neighbour that has room. Moving a member is
    preferred to joining, because joining two pieces of twelve would publish thirteen."""
    out = [list(part) for part in parts if part]
    split: list[list[str]] = []
    for part in out:
        split.extend([part] if len(part) <= MAX_GROUP else _pack(part))
    out = split
    for index, part in enumerate(out):
        while len(part) < minimum:
            donors = [i for i in (index - 1, index + 1)
                      if 0 <= i < len(out) and i != index and len(out[i]) > minimum]
            if not donors:
                break
            part.insert(0, out[max(donors, key=lambda i: len(out[i]))].pop())
    merged: list[list[str]] = []
    for part in out:
        if not merged:
            merged.append(part)
            continue
        if len(part) < minimum:
            need = minimum - len(part)
            while need > 0 and len(merged[-1]) > minimum:
                part.insert(0, merged[-1].pop())
                need -= 1
            if len(part) >= minimum:
                merged.append(part)
                continue
            if len(merged[-1]) + len(part) <= MAX_GROUP:
                merged[-1].extend(part)
                continue
        merged.append(part)
    if len(merged) > 1 and len(merged[0]) < minimum:
        first = merged[0]
        need = minimum - len(first)
        while need > 0 and len(merged[1]) > minimum:
            first.append(merged[1].pop(0))
            need -= 1
        if len(first) >= minimum:
            pass
        elif len(merged[1]) + len(first) <= MAX_GROUP:
            first_part = merged.pop(0)
            merged[0][:0] = first_part
    return merged


def _segment_texts(group: dict, part: list[str], index: int, total: int, level: int,
                   subtrees: dict[str, list[str]], names: dict[str, str]) -> tuple[str, str]:
    """A cut part's responsibility and summary, written from its own members (design 2.3).

    Members are named once each, however many inventory ids they cover; the parent
    group's sentence is not repeated, because it describes the whole group."""
    listed: list[str] = []
    for member in part:
        for uid in ([member] if level == 1 else subtrees.get(member) or [member]):
            label = (names.get(uid) or skeleton.symbol_words(uid) or "").strip()
            if label and label not in listed:
                listed.append(label)
    shown = listed[:6]
    listing = ", ".join(f"`{name}`" for name in shown)
    if len(listed) > len(shown):
        listing += f" and {len(listed) - len(shown)} more"
    if not listing:
        listing = f"{len(part)} units"
    return (f"Part {index} of {total} of {group['title']}: it holds {listing}.",
            f"Part {index} of {group['title']}, holding {listing}.")


def _pack(members: list[str], size: int = MAX_GROUP) -> list[list[str]]:
    groups = [members[i:i + size] for i in range(0, len(members), size)]
    while len(groups) > 1 and len(groups[-1]) < MIN_GROUP:
        groups[-1].insert(0, groups[-2].pop())
    return groups


def fallback_groups(chunk: dict, level: int, units: dict, subtrees: dict[str, list[str]],
                    candidates: list[list[str]] | None = None,
                    records: dict[str, dict] | None = None) -> list[dict]:
    """The program's grouping when an answer stays unusable: candidates, else member order.

    Each group gets a program-made title and sentence (``note`` says so)."""
    groups: list[dict] = []
    if level == 1 and candidates:
        parts: list[list[str]] = []
        for candidate in candidates:
            parts.extend([candidate] if len(candidate) <= MAX_GROUP else _pack(candidate))
        merged: list[list[str]] = []
        for part in parts:
            if merged and len(part) < MIN_GROUP:
                merged[-1].extend(part)
            else:
                merged.append(part)
        if len(merged) > 1 and len(merged[-1]) < MIN_GROUP:
            merged[-2].extend(merged.pop())
        for part in merged:
            subtree = [uid for uid in part if uid in units] or part
            record = treename.program_record(units, subtree)
            groups.append({"id": _gid(subtree), "title": record["title"],
                           "capability": record["capability"], "summary": record["summary"],
                           "members": list(part), "subtree": subtree,
                           "note": "program-made group (no usable layer answer)"})
        return groups
    records = records or {}
    for part in _pack(list(chunk["members"])):
        subtree = [u for member in part for u in subtrees.get(member, [])]
        words = skeleton.word_tokens(" ".join(
            f"{records.get(member, {}).get('title') or ''} {records.get(member, {}).get('capability') or ''}"
            for member in part))[:3]
        title = " ".join(word.capitalize() for word in words) or "Group"
        capability = (f"Units around {', '.join(words[:4])} (program-made description)."
                      if words else "A program-made group of neighbouring modules.")
        groups.append({"id": _gid(subtree), "title": title, "capability": capability,
                       "summary": capability, "members": part, "subtree": subtree,
                       "note": "program-made group (no usable layer answer)"})
    return groups


def assemble(levels: list[list[dict]], overview: dict | None, repo: str, edges: list[dict],
             addresses: dict[str, str] | None = None) -> dict:
    """The layers into the published tree: readable ids, parents, and the root page text.

    ``levels[0]`` is the leaf layer (its groups hold units). The top layer's
    groups hang under one root: the repository itself, whose page is the
    overview. A top layer with a single group becomes that root. ``addresses`` are the
    page addresses groups were published at before; a group listed there keeps its own."""
    if not levels or not levels[0]:
        return treename.empty_tree()
    levels = [list(groups) for groups in levels]
    # Leaf groups hold units, whatever layer a promotion below moves them to.
    leaf_ids = {group["id"] for group in levels[0]}
    # Design 2.3: a layer whose group has only one child is skipped. Promote the child
    # into the layer above instead of publishing a node with a single child; the layer
    # above that then names the child where it named the skipped group.
    for index in range(1, len(levels)):
        lower = {group["id"]: group for group in levels[index - 1]}
        promoted: set[str] = set()
        replaced: dict[str, str] = {}
        kept: list[dict] = []
        for group in levels[index]:
            child_id = group["members"][0] if len(group["members"]) == 1 else None
            if child_id in lower:
                promoted.add(child_id)
                replaced[group["id"]] = child_id
                kept.append(lower[child_id])
            else:
                kept.append(group)
        levels[index] = kept
        levels[index - 1] = [group for group in levels[index - 1] if group["id"] not in promoted]
        if replaced and index + 1 < len(levels):
            levels[index + 1] = [{**group, "members": [replaced.get(member, member) for member in group["members"]]}
                                 for group in levels[index + 1]]
    levels = [groups for groups in levels if groups]
    top = levels[-1]
    records: dict[str, dict] = {}
    parent_of: dict[str, str | None] = {}
    for index, groups in enumerate(levels):
        for group in groups:
            records[group["id"]] = dict(group)
            if index == 0:
                parent_of.setdefault(group["id"], None)
    for groups in levels[1:]:
        for group in groups:
            if group["id"] in leaf_ids:
                continue  # a promoted leaf group: its members are units, which are not tree nodes
            for child in group["members"]:
                parent_of[child] = group["id"]
    if len(top) == 1:
        root_id = top[0]["id"]
        records[root_id] = {**records[root_id], "capability": "",
                            "summary": (overview or {}).get("overview") or records[root_id]["summary"]}
        parent_of[root_id] = None
    else:
        root_id = "root"
        records[root_id] = {"id": root_id, "title": repo, "capability": "",
                            "summary": (overview or {}).get("overview") or
                            "The whole repository; the groups below divide the work.",
                            "members": [group["id"] for group in top], "subtree": []}
        for group in top:
            parent_of[group["id"]] = root_id
    children: dict[str, list[str]] = {}
    for node_id, parent in parent_of.items():
        if parent:
            children.setdefault(parent, []).append(node_id)
    for parent, kids in children.items():
        used: set[str] = set()
        for kid in kids:
            record = records[kid]
            title = record.get("title") or kid
            if normalize_title(title) in used:
                hint = next((records[member]["title"] for member in record.get("members") or []
                             if member in records), "")
                if not hint and record.get("subtree"):
                    hint = skeleton.symbol_words(record["subtree"][0])
                base = f"{title} ({hint})" if hint else title
                candidate, extra = base, 2
                while normalize_title(candidate) in used:
                    candidate, extra = f"{base} {extra}", extra + 1
                record["title"] = candidate
                record["note"] = "program-made title (a sibling had the same title)"
                title = candidate
            used.add(normalize_title(title))
    # A promoted child can carry its parent's title; the reader needs two names, not one twice.
    for parent, kids in children.items():
        parent_title = normalize_title(records[parent].get("title") or "")
        if not parent_title:
            continue
        for kid in kids:
            record = records[kid]
            if normalize_title(record.get("title")) != parent_title:
                continue
            hint = next((records[member]["title"] for member in record.get("members") or []
                         if member in records), "")
            if not hint and record.get("subtree"):
                hint = skeleton.symbol_words(record["subtree"][0])
            record["title"] = f"{record['title']} ({hint})" if hint else f"{record['title']} (part)"
            record["note"] = "program-made title (the parent had the same title)"
    nodes = []
    order = [group for groups in levels for group in groups] + ([records[root_id]]
                                                              if root_id == "root" else [])
    for group in order:
        row = {"id": group["id"], "parent": parent_of.get(group["id"]),
               "title": records[group["id"]].get("title") or group["id"],
               "capability": records[group["id"]].get("capability") or "",
               "summary": records[group["id"]].get("summary") or "",
               "unit_ids": sorted(group.get("subtree") or []) if group["id"] in leaf_ids else []}
        if group.get("note"):
            row["note"] = group["note"]
        nodes.append(row)
    tree = treename.Tree(nodes)
    dependencies = treename.dependencies(tree, edges)
    ids = treename.slugs(tree, {node: records[node]["title"] for node in tree.order}, addresses)
    for node in nodes:
        node["id"], node["parent"] = ids[node["id"]], ids[node["parent"]] if node["parent"] else None
    return {"nodes": nodes, "addresses": ids, "depends_on": [{**dep, "from": ids[dep["from"]], "to": ids[dep["to"]]}
                                           for dep in dependencies]}
