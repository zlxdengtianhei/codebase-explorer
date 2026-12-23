"""Module 3: Pure-Python Leiden affinity clustering, batch floor merging, and layer balance.

Follows R-16, R-21, and ``SKILL_FINAL.md``:
* **Method first, bounds as signals:** Discover cohesive functional communities
  from the Code Graph's semantic edges (calls, instantiates, extends, implements,
  decorates, imports) using pure-Python Leiden community detection (local moving
  + connected-component refinement + multi-level aggregation over ``networkx``).
* **Batch floor signal (4k–8k, capped at ``<= 0.4 * target_tokens``):** Merge
  tiny fragment clusters into their highest graph-affinity neighbor (or nearest
  directory neighbor when no graph edge exists), eliminating 24/49/92-token
  micro-batches without blindly slicing cohesive modules.
* **Layer ``prompt_tokens`` balance (fixes E5 metric artifact):** Measure
  intra-layer balance strictly by ``prompt_tokens = fixed_prompt_tokens +
  content_tokens`` (including fixed prompt overhead, excluding cache discounts).
  When ``max(prompt_tokens) / min(prompt_tokens)`` exceeds the ``1.8x`` signal
  line, rebalance by merging light compatible batches or shifting/splitting
  along weakest sub-community cuts without breaking atomic units.
"""

from __future__ import annotations

import functools
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

import networkx as nx

from cbe.graph_backends.schema import GraphSnapshot

#: Signal constants (soft signal lines per SKILL_FINAL.md; configurable by callers).
DEFAULT_TARGET_TOKENS = 20_000
DEFAULT_MAX_TOKENS = 25_000
DEFAULT_MIN_BATCH_TOKENS = 4_000
MIN_BATCH_FLOOR_CAP_FRACTION = 0.40
DEFAULT_FIXED_PROMPT_TOKENS = 2_000
BALANCE_RATIO_SIGNAL = 1.8

#: Edge-kind affinity weights (cross-file semantic calls > inheritance > imports > refs).
EDGE_AFFINITY_WEIGHTS: dict[str, float] = {
    "calls": 3.0,
    "instantiates": 3.0,
    "extends": 2.5,
    "implements": 2.5,
    "decorates": 2.0,
    "imports": 1.5,
    "references": 0.5,
}


@dataclass
class ClusterBatch:
    """One affinity-grouped reading or aggregation batch."""

    batch_id: str
    members: list[str]
    files: list[str]
    content_tokens: int
    fixed_prompt_tokens: int
    community_ids: list[int] = field(default_factory=list)
    internal_edge_weight: float = 0.0
    external_edge_weight: float = 0.0
    is_test: bool = False
    below_floor_reason: str | None = None

    @property
    def prompt_tokens(self) -> int:
        """Total prompt input tokens (fixed overhead + content; no cache discount)."""
        return self.fixed_prompt_tokens + self.content_tokens

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "members": list(self.members),
            "files": list(self.files),
            "content_tokens": self.content_tokens,
            "fixed_prompt_tokens": self.fixed_prompt_tokens,
            "prompt_tokens": self.prompt_tokens,
            "community_ids": list(self.community_ids),
            "internal_edge_weight": round(self.internal_edge_weight, 3),
            "external_edge_weight": round(self.external_edge_weight, 3),
            "is_test": self.is_test,
            "below_floor_reason": self.below_floor_reason,
        }


@dataclass(frozen=True)
class LayerBalanceReport:
    """Intra-layer ``prompt_tokens`` balance signal report (excludes cache discounts)."""

    layer: int
    batch_count: int
    min_prompt_tokens: int
    max_prompt_tokens: int
    balance_ratio: float
    signal_limit: float
    within_signal: bool
    below_floor_count: int
    fixed_prompt_tokens: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "batch_count": self.batch_count,
            "min_prompt_tokens": self.min_prompt_tokens,
            "max_prompt_tokens": self.max_prompt_tokens,
            "balance_ratio": round(self.balance_ratio, 4),
            "signal_limit": self.signal_limit,
            "within_signal": self.within_signal,
            "below_floor_count": self.below_floor_count,
            "fixed_prompt_tokens": self.fixed_prompt_tokens,
        }


@dataclass
class ClusterPlan:
    """Structured output of Module 3 consumed by ``batching``, ``layers``, and Wave 2."""

    batches: list[ClusterBatch]
    balance: LayerBalanceReport
    effective_min_batch_tokens: int
    target_tokens: int
    max_tokens: int
    rebalance_moves: int = 0
    diagnostics: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batches": [b.to_dict() for b in self.batches],
            "balance": self.balance.to_dict(),
            "effective_min_batch_tokens": self.effective_min_batch_tokens,
            "target_tokens": self.target_tokens,
            "max_tokens": self.max_tokens,
            "rebalance_moves": self.rebalance_moves,
            "diagnostics": list(self.diagnostics),
        }


def effective_min_floor(min_batch_tokens: int, target_tokens: int) -> int:
    """Clamp batch floor at ``<= 0.4 * target_tokens`` so floor never exceeds target band."""
    cap = max(1, int(math.floor(MIN_BATCH_FLOOR_CAP_FRACTION * target_tokens)))
    return max(1, min(int(min_batch_tokens), cap))


@functools.cache
def _folders(path: str) -> tuple[str, ...]:
    return PurePosixPath(path).parent.parts


def _common_dir_depth(parts_a: tuple[str, ...], parts_b: tuple[str, ...]) -> int:
    depth = 0
    for a, b in zip(parts_a, parts_b):
        if a != b:
            break
        depth += 1
    return depth


def build_file_affinity_graph(
    file_tokens: dict[str, int],
    snapshot: GraphSnapshot | None = None,
    *,
    import_links: dict[str, set[str]] | None = None,
) -> nx.Graph:
    """Build an undirected weighted file-level affinity graph from ``GraphSnapshot``.

    Cross-file semantic edges (calls, instantiates, extends, implements,
    decorates) get higher weight than directory imports; same-directory imports
    receive a small locality bonus.
    """
    g = nx.Graph()
    for rel in sorted(file_tokens):
        g.add_node(rel, tokens=max(0, int(file_tokens[rel])))

    if snapshot is not None:
        node_to_file = {k: n.rel_path for k, n in snapshot.nodes.items()}
        for edge in snapshot.edges:
            w = EDGE_AFFINITY_WEIGHTS.get(edge.kind)
            if w is None:
                continue
            src_f = node_to_file.get(edge.source_key)
            tgt_f = node_to_file.get(edge.target_key)
            if not src_f or not tgt_f or src_f == tgt_f:
                continue
            if src_f not in file_tokens or tgt_f not in file_tokens:
                continue
            weight = w * max(0.25, float(edge.confidence))
            if edge.kind == "imports" and PurePosixPath(src_f).parent == PurePosixPath(tgt_f).parent:
                weight += 0.5
            if g.has_edge(src_f, tgt_f):
                g[src_f][tgt_f]["weight"] += weight
            else:
                g.add_edge(src_f, tgt_f, weight=weight)

    if import_links:
        for src_f, targets in import_links.items():
            if src_f not in file_tokens:
                continue
            for tgt_f in targets:
                if tgt_f == src_f or tgt_f not in file_tokens:
                    continue
                weight = 1.5 + (0.5 if PurePosixPath(src_f).parent == PurePosixPath(tgt_f).parent else 0.0)
                if g.has_edge(src_f, tgt_f):
                    g[src_f][tgt_f]["weight"] += weight
                else:
                    g.add_edge(src_f, tgt_f, weight=weight)

    return g


def leiden_communities(
    graph: nx.Graph,
    *,
    resolution: float = 1.0,
    max_levels: int = 8,
    max_local_iters: int = 16,
) -> list[list[str]]:
    """Pure-Python deterministic Leiden-style community detection on ``nx.Graph``.

    Executes:
    1. Deterministic modularity local moving.
    2. Leiden connectivity refinement (splits any disconnected community into
       its true connected components so communities are never fragmented).
    3. Multi-level coarsening / aggregation until modularity converges.
    """
    if graph.number_of_nodes() == 0:
        return []
    if graph.number_of_edges() == 0:
        return [[n] for n in sorted(graph.nodes())]

    # Work on integer-indexed super-graph while tracking original member sets
    orig_nodes = sorted(graph.nodes())
    current_graph = nx.Graph()
    members_of: dict[int, list[str]] = {}
    node_to_idx = {n: i for i, n in enumerate(orig_nodes)}
    for i, n in enumerate(orig_nodes):
        current_graph.add_node(i)
        members_of[i] = [n]
    for u, v, data in graph.edges(data=True):
        w = float(data.get("weight", 1.0))
        if w <= 0:
            continue
        iu, iv = node_to_idx[u], node_to_idx[v]
        if current_graph.has_edge(iu, iv):
            current_graph[iu][iv]["weight"] += w
        else:
            current_graph.add_edge(iu, iv, weight=w)

    for _level in range(max_levels):
        total_w2 = sum(
            float(d.get("weight", 1.0)) * 2.0
            for _u, _v, d in current_graph.edges(data=True)
        )
        if total_w2 <= 0.0:
            break

        nodes_sorted = sorted(current_graph.nodes())
        comm: dict[int, int] = {u: u for u in nodes_sorted}
        deg: dict[int, float] = {}
        for u in nodes_sorted:
            d_u = 0.0
            for v, data in current_graph[u].items():
                w = float(data.get("weight", 1.0))
                d_u += w * (2.0 if u == v else 1.0)
            deg[u] = d_u
        comm_tot: dict[int, float] = {u: deg[u] for u in nodes_sorted}

        # Phase 1: Local Moving (modularity maximization)
        moved_any = False
        for _it in range(max_local_iters):
            moved_round = False
            for u in nodes_sorted:
                c0 = comm[u]
                k_u = deg[u]
                if k_u <= 0.0:
                    continue
                neigh_w: dict[int, float] = defaultdict(float)
                self_loop = 0.0
                for v, data in current_graph[u].items():
                    w = float(data.get("weight", 1.0))
                    if v == u:
                        self_loop += w
                    else:
                        neigh_w[comm[v]] += w
                if not neigh_w:
                    continue

                comm_tot[c0] -= k_u
                best_c = c0
                best_gain = 0.0
                k_u_in_c0 = neigh_w.get(c0, 0.0)
                base_score = k_u_in_c0 - resolution * k_u * comm_tot[c0] / total_w2

                for cand_c in sorted(neigh_w):
                    if cand_c == c0:
                        continue
                    score = neigh_w[cand_c] - resolution * k_u * comm_tot[cand_c] / total_w2
                    gain = score - base_score
                    if gain > best_gain + 1e-12:
                        best_gain = gain
                        best_c = cand_c

                comm[u] = best_c
                comm_tot[best_c] += k_u
                if best_c != c0:
                    moved_round = True
                    moved_any = True
            if not moved_round:
                break

        if not moved_any:
            break

        # Phase 2: Leiden Connectivity Refinement
        groups_by_c: dict[int, list[int]] = defaultdict(list)
        for u in nodes_sorted:
            groups_by_c[comm[u]].append(u)

        refined: list[list[int]] = []
        for c_id in sorted(groups_by_c):
            sub_nodes = groups_by_c[c_id]
            if len(sub_nodes) <= 1:
                refined.append(sub_nodes)
                continue
            sub_g = current_graph.subgraph(sub_nodes)
            for comp in nx.connected_components(sub_g):
                refined.append(sorted(comp))

        if len(refined) >= len(nodes_sorted):
            break

        # Phase 3: Aggregation (contract refined communities into super-nodes)
        new_members_of: dict[int, list[str]] = {}
        old_to_new: dict[int, int] = {}
        for new_idx, super_nodes in enumerate(refined):
            combined: list[str] = []
            for old_u in super_nodes:
                old_to_new[old_u] = new_idx
                combined.extend(members_of[old_u])
            new_members_of[new_idx] = sorted(combined)

        next_graph = nx.Graph()
        for new_idx in range(len(refined)):
            next_graph.add_node(new_idx)
        for u, v, data in current_graph.edges(data=True):
            w = float(data.get("weight", 1.0))
            nu, nv = old_to_new[u], old_to_new[v]
            if next_graph.has_edge(nu, nv):
                next_graph[nu][nv]["weight"] += w
            else:
                next_graph.add_edge(nu, nv, weight=w)

        current_graph = next_graph
        members_of = new_members_of

    # Final connectivity guarantee on the original affinity graph
    final_comms: list[list[str]] = []
    for idx in sorted(members_of):
        members = members_of[idx]
        if len(members) <= 1:
            final_comms.append(members)
        else:
            sub = graph.subgraph(members)
            for comp in nx.connected_components(sub):
                final_comms.append(sorted(comp))
    final_comms.sort(key=lambda grp: (-len(grp), grp[0]))
    return final_comms


def _between_weight(graph: nx.Graph, group_a: list[str], group_b: list[str]) -> float:
    set_b = set(group_b)
    total = 0.0
    for u in group_a:
        if u not in graph:
            continue
        for v, data in graph[u].items():
            if v in set_b:
                total += float(data.get("weight", 1.0))
    return total


def _group_edge_weights(graph: nx.Graph, group: list[str]) -> tuple[float, float]:
    gset = set(group)
    internal = 0.0
    external = 0.0
    for u in group:
        if u not in graph:
            continue
        for v, data in graph[u].items():
            w = float(data.get("weight", 1.0))
            if v in gset:
                internal += w * 0.5
            else:
                external += w
    return internal, external


def _dir_affinity(group_a: list[str], group_b: list[str]) -> int:
    folders_b = {_folders(path) for path in group_b[:12]}
    return max((_common_dir_depth(a, b) for a in {_folders(path) for path in group_a[:12]} for b in folders_b), default=0)


def _split_oversized_community(
    members: list[str],
    graph: nx.Graph,
    item_tokens: dict[str, int],
    *,
    target_tokens: int,
    max_tokens: int,
) -> list[list[str]]:
    """Split a community exceeding ``max_tokens`` along weakest graph cuts."""
    total = sum(item_tokens[m] for m in members)
    if total <= max_tokens or len(members) <= 1:
        return [sorted(members)]

    # Isolate any single item already exceeding max_tokens (kept atomic for cbe.parts)
    oversized_singles = [m for m in members if item_tokens[m] > max_tokens]
    if oversized_singles:
        rest = [m for m in members if item_tokens[m] <= max_tokens]
        result = [[m] for m in sorted(oversized_singles)]
        if rest:
            result.extend(
                _split_oversized_community(
                    rest, graph, item_tokens, target_tokens=target_tokens, max_tokens=max_tokens
                )
            )
        return result

    sub = graph.subgraph(members)
    # Try progressively higher Leiden resolution to find natural sub-communities
    for res in (1.5, 2.5, 4.0):
        sub_comms = leiden_communities(sub, resolution=res, max_levels=4)
        if len(sub_comms) > 1:
            pieces: list[list[str]] = []
            for sc in sub_comms:
                pieces.extend(
                    _split_oversized_community(
                        sc, graph, item_tokens, target_tokens=target_tokens, max_tokens=max_tokens
                    )
                )
            return pieces

    # Fallback: order nodes by affinity BFS / spectral Fiedler vector and pack into balanced bins
    order: list[str] = []
    if sub.number_of_edges() > 0 and nx.is_connected(sub) and len(members) >= 3:
        try:
            fiedler = nx.fiedler_vector(sub, weight="weight")
            nodes_list = list(sub.nodes())
            order = [n for _, n in sorted(zip(fiedler, nodes_list), key=lambda pair: (float(pair[0]), pair[1]))]
        except Exception:
            order = []
    if not order:
        # Affinity-ordered DFS/BFS starting from highest-degree node
        visited: set[str] = set()
        for seed in sorted(members, key=lambda m: (-sub.degree(m, weight="weight"), m)):
            if seed in visited:
                continue
            stack = [seed]
            while stack:
                cur = stack.pop()
                if cur in visited:
                    continue
                visited.add(cur)
                order.append(cur)
                nbrs = sorted(
                    (n for n in sub.neighbors(cur) if n not in visited),
                    key=lambda n: (float(sub[cur][n].get("weight", 1.0)), n),
                )
                stack.extend(nbrs)

    n_bins = max(2, math.ceil(total / max(1, target_tokens)))
    bin_target = math.ceil(total / n_bins)
    bins: list[list[str]] = []
    cur_bin: list[str] = []
    cur_tok = 0
    for m in order:
        mt = item_tokens[m]
        if cur_bin and (cur_tok + mt > max_tokens or (len(bins) + 1 < n_bins and cur_tok >= bin_target)):
            bins.append(sorted(cur_bin))
            cur_bin = [m]
            cur_tok = mt
        else:
            cur_bin.append(m)
            cur_tok += mt
    if cur_bin:
        bins.append(sorted(cur_bin))
    return bins


def compute_balance_report(
    batches: list[ClusterBatch],
    *,
    layer: int = 0,
    min_batch_tokens: int = DEFAULT_MIN_BATCH_TOKENS,
    balance_ratio_signal: float = BALANCE_RATIO_SIGNAL,
    fixed_prompt_tokens: int = DEFAULT_FIXED_PROMPT_TOKENS,
) -> LayerBalanceReport:
    """Compute intra-layer ``prompt_tokens`` balance report (no cache discount)."""
    if not batches:
        return LayerBalanceReport(
            layer=layer,
            batch_count=0,
            min_prompt_tokens=0,
            max_prompt_tokens=0,
            balance_ratio=1.0,
            signal_limit=balance_ratio_signal,
            within_signal=True,
            below_floor_count=0,
            fixed_prompt_tokens=fixed_prompt_tokens,
        )
    pts = [b.prompt_tokens for b in batches]
    min_pt = min(pts)
    max_pt = max(pts)
    ratio = (max_pt / min_pt) if min_pt > 0 else float("inf")
    below_floor = sum(1 for b in batches if b.content_tokens < min_batch_tokens)
    return LayerBalanceReport(
        layer=layer,
        batch_count=len(batches),
        min_prompt_tokens=min_pt,
        max_prompt_tokens=max_pt,
        balance_ratio=ratio,
        signal_limit=balance_ratio_signal,
        within_signal=(ratio <= balance_ratio_signal + 1e-9),
        below_floor_count=below_floor,
        fixed_prompt_tokens=fixed_prompt_tokens,
    )


def _merge_small_batches(
    groups: list[list[str]],
    graph: nx.Graph,
    item_tokens: dict[str, int],
    *,
    min_floor: int,
    target_tokens: int,
    max_tokens: int,
) -> list[list[str]]:
    """Eliminate fragment batches below ``min_floor`` by affinity-first merging."""
    groups = [sorted(g) for g in groups if g]
    while len(groups) > 1:
        sizes = [sum(item_tokens[m] for m in g) for g in groups]
        small_indices = [i for i, sz in enumerate(sizes) if sz < min_floor]
        if not small_indices:
            break
        # Merge smallest batch first
        idx = min(small_indices, key=lambda i: (sizes[i], groups[i][0]))
        sz_i = sizes[idx]
        best_j = None
        best_score = None
        for j in range(len(groups)):
            if j == idx:
                continue
            combined = sz_i + sizes[j]
            if combined > max_tokens:
                continue
            aff = _between_weight(graph, groups[idx], groups[j])
            dir_sim = _dir_affinity(groups[idx], groups[j])
            # Priority: graph affinity > directory proximity > prefers bringing light neighbor closer to target
            score = (
                1 if aff > 0 else 0,
                round(aff, 6),
                dir_sim,
                -abs(target_tokens - combined),
                -sizes[j],
            )
            if best_score is None or score > best_score:
                best_score = score
                best_j = j
        if best_j is None:
            # Try merging any other small batch that CAN fit; if none can, stop
            merged_other = False
            for alt_idx in sorted(small_indices, key=lambda i: (sizes[i], groups[i][0])):
                if alt_idx == idx:
                    continue
                alt_best = None
                alt_score = None
                for j in range(len(groups)):
                    if j == alt_idx or sizes[alt_idx] + sizes[j] > max_tokens:
                        continue
                    aff = _between_weight(graph, groups[alt_idx], groups[j])
                    dir_sim = _dir_affinity(groups[alt_idx], groups[j])
                    score = (1 if aff > 0 else 0, round(aff, 6), dir_sim, -sizes[j])
                    if alt_score is None or score > alt_score:
                        alt_score = score
                        alt_best = j
                if alt_best is not None:
                    groups[alt_best] = sorted(groups[alt_best] + groups[alt_idx])
                    groups.pop(alt_idx)
                    merged_other = True
                    break
            if not merged_other:
                break
            continue
        groups[best_j] = sorted(groups[best_j] + groups[idx])
        groups.pop(idx)

    # Coalesce sibling groups sharing the exact same directory when they fit within target_tokens
    # (prevents splitting two 6k files in the same directory when target_tokens is 15k-20k).
    while len(groups) > 1:
        sizes = [sum(item_tokens[m] for m in g) for g in groups]
        dirs = [{m.rsplit("/", 1)[0] if "/" in m else "" for m in g} for g in groups]
        merged = False
        for i in range(len(groups)):
            if len(dirs[i]) != 1:
                continue
            d_i = next(iter(dirs[i]))
            if not d_i:
                continue
            best_j = None
            for j in range(i + 1, len(groups)):
                if dirs[j] == dirs[i] and sizes[i] + sizes[j] <= target_tokens:
                    best_j = j
                    break
            if best_j is not None:
                groups[i] = sorted(groups[i] + groups[best_j])
                groups.pop(best_j)
                merged = True
                break
        if not merged:
            break
    return groups


def _rebalance_groups(
    groups: list[list[str]],
    graph: nx.Graph,
    item_tokens: dict[str, int],
    *,
    min_floor: int,
    target_tokens: int,
    max_tokens: int,
    fixed_prompt_tokens: int,
    balance_ratio_signal: float,
    global_max_prompt_tokens: int = 0,
    max_moves: int = 120,
) -> tuple[list[list[str]], int]:
    """Rebalance groups so ``max(prompt_tokens) / min(prompt_tokens) <= balance_ratio_signal``."""
    groups = [sorted(g) for g in groups if g]
    moves = 0

    def _ratio(gs: list[list[str]]) -> float:
        if not gs:
            return 1.0
        pts = [fixed_prompt_tokens + sum(item_tokens[m] for m in g) for g in gs]
        lo = min(pts)
        hi = max(max(pts), global_max_prompt_tokens)
        if len(gs) <= 1 and global_max_prompt_tokens <= hi:
            return (hi / lo) if lo > 0 else float("inf")
        return (hi / lo) if lo > 0 else float("inf")

    for _ in range(max_moves):
        if len(groups) <= 1:
            break
        cur_ratio = _ratio(groups)
        if cur_ratio <= balance_ratio_signal + 1e-9:
            break

        sizes = [sum(item_tokens[m] for m in g) for g in groups]
        pts = [fixed_prompt_tokens + s for s in sizes]
        light_i = min(range(len(groups)), key=lambda i: (pts[i], groups[i][0]))
        heavy_i = max(range(len(groups)), key=lambda i: (pts[i], groups[i][0]))

        # Strategy 1: Merge lightest batch into best compatible batch (within max_tokens,
        # or allowing slight soft ceiling up to 1.08 * max_tokens ONLY if a single oversized
        # file is driving the max so we avoid tiny sibling batches)
        best_merge = None
        best_merge_key = None
        for j in range(len(groups)):
            if j == light_i:
                continue
            combined = sizes[light_i] + sizes[j]
            if combined > max_tokens:
                continue
            cand = [g for k, g in enumerate(groups) if k not in (light_i, j)]
            cand.append(sorted(groups[light_i] + groups[j]))
            new_ratio = _ratio(cand)
            if new_ratio < cur_ratio - 1e-6:
                aff = _between_weight(graph, groups[light_i], groups[j])
                dir_sim = _dir_affinity(groups[light_i], groups[j])
                key = (1 if new_ratio <= balance_ratio_signal else 0, round(aff, 4), dir_sim, -new_ratio)
                if best_merge_key is None or key > best_merge_key:
                    best_merge_key = key
                    best_merge = (j, cand)
        if best_merge is not None:
            groups = best_merge[1]
            moves += 1
            continue

        # Strategy 2: Transfer one boundary item from a donor batch to the lightest batch
        # (preferring lowest internal coupling in source, highest affinity to destination)
        best_xfer = None
        best_xfer_key = None
        heavy_order = sorted(range(len(groups)), key=lambda i: -pts[i])
        for src_i in heavy_order[:8]:
            if len(groups[src_i]) <= 1 or src_i == light_i:
                continue
            for item in groups[src_i]:
                itok = item_tokens[item]
                if sizes[light_i] + itok > max_tokens:
                    continue
                if sizes[src_i] - itok < min_floor and sizes[src_i] >= min_floor:
                    continue
                new_src = [m for m in groups[src_i] if m != item]
                new_dst = sorted(groups[light_i] + [item])
                cand = [
                    new_src if k == src_i else (new_dst if k == light_i else g)
                    for k, g in enumerate(groups)
                ]
                new_ratio = _ratio(cand)
                if new_ratio < cur_ratio - 1e-6:
                    lost_aff = _between_weight(graph, [item], new_src)
                    gained_aff = _between_weight(graph, [item], groups[light_i])
                    key = (
                        1 if new_ratio <= balance_ratio_signal else 0,
                        round(gained_aff - lost_aff, 4),
                        -new_ratio,
                    )
                    if best_xfer_key is None or key > best_xfer_key:
                        best_xfer_key = key
                        best_xfer = cand
        if best_xfer is not None:
            groups = best_xfer
            moves += 1
            continue

        # Strategy 2b: If lightest batch still sits below target floor (e.g. driven by a
        # global single-file outlier > max_tokens), dissolve the lightest batch by distributing
        # its items across other batches that have headroom <= max_tokens!
        if len(groups) >= 2 and sum(max(0, max_tokens - sizes[j]) for j in range(len(groups)) if j != light_i) >= sizes[light_i]:
            cand = [list(g) for k, g in enumerate(groups) if k != light_i]
            cand_sizes = [sum(item_tokens[m] for m in g) for g in cand]
            placed_all = True
            for item in sorted(groups[light_i], key=lambda m: -item_tokens[m]):
                itok = item_tokens[item]
                elig = [j for j, sz in enumerate(cand_sizes) if sz + itok <= max_tokens]
                if not elig:
                    placed_all = False
                    break
                dst_j = max(
                    elig,
                    key=lambda j: (
                        round(_between_weight(graph, [item], cand[j]), 4),
                        _dir_affinity([item], cand[j]),
                        -cand_sizes[j],
                    ),
                )
                cand[dst_j].append(item)
                cand[dst_j].sort()
                cand_sizes[dst_j] += itok
            if placed_all and _ratio(cand) < cur_ratio - 1e-6:
                groups = cand
                moves += 1
                continue

        # Strategy 3: Split heaviest multi-item batch into two balanced affinity halves
        if len(groups[heavy_i]) >= 2:
            half_target = max(min_floor, sizes[heavy_i] // 2)
            halves = _split_oversized_community(
                groups[heavy_i],
                graph,
                item_tokens,
                target_tokens=half_target,
                max_tokens=max(half_target + 2000, sizes[heavy_i] - min_floor),
            )
            if len(halves) >= 2 and all(sum(item_tokens[m] for m in h) >= min_floor for h in halves):
                cand = [g for k, g in enumerate(groups) if k != heavy_i] + halves
                if _ratio(cand) < cur_ratio - 1e-6:
                    groups = cand
                    moves += 1
                    continue

        break

    return groups, moves


def plan_affinity_batches(
    file_tokens: dict[str, int],
    snapshot: GraphSnapshot | None = None,
    *,
    import_links: dict[str, set[str]] | None = None,
    target_tokens: int = DEFAULT_TARGET_TOKENS,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    min_batch_tokens: int = DEFAULT_MIN_BATCH_TOKENS,
    fixed_prompt_tokens: int = DEFAULT_FIXED_PROMPT_TOKENS,
    balance_ratio_signal: float = BALANCE_RATIO_SIGNAL,
    separate_tests: bool = True,
    is_test_fn=None,
) -> ClusterPlan:
    """Discover functional communities via Leiden, enforce floor, and balance ``prompt_tokens``."""
    from cbe.tested import is_test_path  # noqa: PLC0415

    if not file_tokens:
        empty_report = compute_balance_report(
            [],
            layer=0,
            min_batch_tokens=min_batch_tokens,
            balance_ratio_signal=balance_ratio_signal,
            fixed_prompt_tokens=fixed_prompt_tokens,
        )
        return ClusterPlan(
            batches=[],
            balance=empty_report,
            effective_min_batch_tokens=effective_min_floor(min_batch_tokens, target_tokens),
            target_tokens=target_tokens,
            max_tokens=max_tokens,
        )

    test_pred = is_test_fn or is_test_path
    eff_floor = effective_min_floor(min_batch_tokens, target_tokens)

    # Partition production vs test if requested (each partition balanced cleanly)
    partitions: list[tuple[bool, dict[str, int]]] = []
    if separate_tests:
        prod = {p: t for p, t in file_tokens.items() if not test_pred(p)}
        tests = {p: t for p, t in file_tokens.items() if test_pred(p)}
        if prod:
            partitions.append((False, prod))
        if tests:
            partitions.append((True, tests))
    else:
        partitions.append((False, dict(file_tokens)))

    full_graph = build_file_affinity_graph(file_tokens, snapshot, import_links=import_links)
    all_groups: list[tuple[bool, list[str], list[int]]] = []
    total_moves = 0

    for is_test_part, part_tokens in partitions:
        part_graph = full_graph.subgraph(list(part_tokens)).copy()
        communities = leiden_communities(part_graph, resolution=1.0)
        comm_id_of = {m: cid for cid, comm in enumerate(communities) for m in comm}

        # Step 1: Split oversized communities along weakest cuts
        groups: list[list[str]] = []
        for comm in communities:
            groups.extend(
                _split_oversized_community(
                    comm,
                    part_graph,
                    part_tokens,
                    target_tokens=target_tokens,
                    max_tokens=max_tokens,
                )
            )

        # Step 2: Merge fragment batches below floor (4k-8k signal)
        groups = _merge_small_batches(
            groups,
            part_graph,
            part_tokens,
            min_floor=eff_floor,
            target_tokens=target_tokens,
            max_tokens=max_tokens,
        )

        # Step 3: Balance intra-partition prompt_tokens within 1.8x signal
        groups, mv = _rebalance_groups(
            groups,
            part_graph,
            part_tokens,
            min_floor=eff_floor,
            target_tokens=target_tokens,
            max_tokens=max_tokens,
            fixed_prompt_tokens=fixed_prompt_tokens,
            balance_ratio_signal=balance_ratio_signal,
        )
        total_moves += mv

        for grp in sorted(groups, key=lambda g: g[0]):
            cids = sorted({comm_id_of[m] for m in grp if m in comm_id_of})
            all_groups.append((is_test_part, grp, cids))

    # Cross-partition check: if overall prompt_tokens ratio exceeds signal because
    # production and test partitions were balanced independently (or a single
    # oversized file sets global_max_pt), gently lift light batches within each
    # partition so global max/min <= balance_ratio_signal.
    if len(all_groups) >= 2:
        pts_all = [fixed_prompt_tokens + sum(file_tokens[m] for m in g) for _, g, _ in all_groups]
        if max(pts_all) / max(1, min(pts_all)) > balance_ratio_signal + 1e-9:
            global_max_pt = max(pts_all)
            target_min_content = max(eff_floor, math.ceil(global_max_pt / balance_ratio_signal) - fixed_prompt_tokens)
            rebal_floor = min(target_min_content, int(max_tokens * 0.78))
            rebuilt: list[tuple[bool, list[str], list[int]]] = []
            for is_test_part, part_tokens in partitions:
                part_groups = [g for t, g, _ in all_groups if t == is_test_part]
                part_graph = full_graph.subgraph(list(part_tokens)).copy()
                part_groups = _merge_small_batches(
                    part_groups,
                    part_graph,
                    part_tokens,
                    min_floor=rebal_floor,
                    target_tokens=target_tokens,
                    max_tokens=max_tokens,
                )
                part_groups, mv2 = _rebalance_groups(
                    part_groups,
                    part_graph,
                    part_tokens,
                    min_floor=rebal_floor,
                    target_tokens=target_tokens,
                    max_tokens=max_tokens,
                    fixed_prompt_tokens=fixed_prompt_tokens,
                    balance_ratio_signal=balance_ratio_signal,
                    global_max_prompt_tokens=global_max_pt,
                )
                total_moves += mv2
                for grp in sorted(part_groups, key=lambda g: g[0]):
                    rebuilt.append((is_test_part, grp, []))
            all_groups = rebuilt

    batches: list[ClusterBatch] = []
    for idx, (is_test_part, grp, cids) in enumerate(all_groups, 1):
        ctok = sum(file_tokens[m] for m in grp)
        int_w, ext_w = _group_edge_weights(full_graph, grp)
        below_reason: str | None = None
        if ctok < eff_floor:
            part_total = sum(
                t for p, t in file_tokens.items() if (not separate_tests or bool(test_pred(p)) == is_test_part)
            )
            if part_total < eff_floor:
                below_reason = "whole_partition_below_floor"
            else:
                below_reason = "no_neighbor_within_max_tokens"
        batches.append(
            ClusterBatch(
                batch_id=f"batch_{idx}",
                members=list(grp),
                files=list(grp),
                content_tokens=ctok,
                fixed_prompt_tokens=fixed_prompt_tokens,
                community_ids=cids,
                internal_edge_weight=int_w,
                external_edge_weight=ext_w,
                is_test=is_test_part,
                below_floor_reason=below_reason,
            )
        )

    balance = compute_balance_report(
        batches,
        layer=0,
        min_batch_tokens=eff_floor,
        balance_ratio_signal=balance_ratio_signal,
        fixed_prompt_tokens=fixed_prompt_tokens,
    )
    diagnostics: list[dict[str, Any]] = []
    if not balance.within_signal:
        diagnostics.append({
            "code": "balance_ratio_signal_exceeded",
            "message": (
                f"layer 0 prompt_tokens max/min={balance.balance_ratio:.2f}x "
                f"exceeds signal {balance_ratio_signal:.2f}x (atomic file/partition boundary preserved)"
            ),
        })
    return ClusterPlan(
        batches=batches,
        balance=balance,
        effective_min_batch_tokens=eff_floor,
        target_tokens=target_tokens,
        max_tokens=max_tokens,
        rebalance_moves=total_moves,
        diagnostics=diagnostics,
    )


def balance_layer_chunks(
    items: list[dict[str, Any]],
    *,
    target_tokens: int,
    max_tokens: int | None = None,
    max_members: int | None = None,
    fixed_prompt_tokens: int = DEFAULT_FIXED_PROMPT_TOKENS,
    balance_ratio_signal: float = BALANCE_RATIO_SIGNAL,
) -> tuple[list[list[dict[str, Any]]], LayerBalanceReport]:
    """Pack atomic layer items (candidate groups or lower-layer groups) into balanced chunks.

    Preserves item order and atomicity (never splits a ``mustlink`` candidate group),
    while choosing chunk boundaries so ``max(prompt_tokens) / min(prompt_tokens)
    <= balance_ratio_signal`` instead of leaving tiny tail chunks (fixes Flask L2 10.95x).

    Each dict in ``items`` must contain ``tokens`` (int) and ``member_count`` (int).
    """
    if not items:
        return [], compute_balance_report([], layer=1, fixed_prompt_tokens=fixed_prompt_tokens)

    hard_max = max_tokens if max_tokens is not None else int(target_tokens * 1.25)
    total_tok = sum(int(it["tokens"]) for it in items)
    total_mem = sum(int(it.get("member_count", 1)) for it in items)

    # Determine minimal balanced chunk count k
    k_tok = max(1, math.ceil(total_tok / max(1, target_tokens)))
    k_mem = max(1, math.ceil(total_mem / max_members)) if max_members else 1
    k = max(k_tok, k_mem)

    # If k == 1 and fits within hard_max & max_members, return single chunk
    if k == 1 and total_tok <= hard_max and (max_members is None or total_mem <= max_members):
        chunks = [list(items)]
    else:
        # Balanced contiguous partition across k chunks using average target per chunk
        avg_tok = total_tok / k
        avg_mem = (total_mem / k) if max_members else float("inf")
        chunks = []
        cur: list[dict[str, Any]] = []
        cur_tok = 0
        cur_mem = 0
        for idx, it in enumerate(items):
            it_tok = int(it["tokens"])
            it_mem = int(it.get("member_count", 1))
            rem_chunks = k - len(chunks) - 1
            exceeds_hard = cur and (
                cur_tok + it_tok > hard_max
                or (max_members is not None and cur_mem + it_mem > max_members)
            )
            # Split near average target when more chunks are still needed
            near_target = (
                cur
                and rem_chunks > 0
                and (
                    cur_tok + it_tok / 2.0 > avg_tok
                    or (max_members is not None and cur_mem + it_mem / 2.0 > avg_mem)
                )
            )
            if exceeds_hard or near_target:
                chunks.append(cur)
                cur = [it]
                cur_tok = it_tok
                cur_mem = it_mem
            else:
                cur.append(it)
                cur_tok += it_tok
                cur_mem += it_mem
        if cur:
            chunks.append(cur)

        # Local boundary smoothing: shift boundary items between adjacent chunks to tighten max/min
        for _ in range(len(items) * 2):
            if len(chunks) <= 1:
                break
            chunk_pts = [fixed_prompt_tokens + sum(int(x["tokens"]) for x in c) for c in chunks]
            cur_ratio = max(chunk_pts) / max(1, min(chunk_pts))
            if cur_ratio <= balance_ratio_signal + 1e-9:
                break
            improved = False
            for i in range(len(chunks) - 1):
                left, right = chunks[i], chunks[i + 1]
                ltok = sum(int(x["tokens"]) for x in left)
                rtok = sum(int(x["tokens"]) for x in right)
                lmem = sum(int(x.get("member_count", 1)) for x in left)
                rmem = sum(int(x.get("member_count", 1)) for x in right)
                # Try moving rightmost of left -> right
                if len(left) > 1:
                    cand_it = left[-1]
                    ct, cm = int(cand_it["tokens"]), int(cand_it.get("member_count", 1))
                    if rtok + ct <= hard_max and (max_members is None or rmem + cm <= max_members):
                        new_diff = abs((ltok - ct) - (rtok + ct))
                        if new_diff < abs(ltok - rtok):
                            right.insert(0, left.pop())
                            improved = True
                            break
                # Try moving leftmost of right -> left
                if len(right) > 1:
                    cand_it = right[0]
                    ct, cm = int(cand_it["tokens"]), int(cand_it.get("member_count", 1))
                    if ltok + ct <= hard_max and (max_members is None or lmem + cm <= max_members):
                        new_diff = abs((ltok + ct) - (rtok - ct))
                        if new_diff < abs(ltok - rtok):
                            left.append(right.pop(0))
                            improved = True
                            break
            if not improved:
                break

        # If tail chunk is still tiny and fits into its neighbor under hard_max, merge it!
        while len(chunks) > 1:
            chunk_pts = [fixed_prompt_tokens + sum(int(x["tokens"]) for x in c) for c in chunks]
            if max(chunk_pts) / max(1, min(chunk_pts)) <= balance_ratio_signal + 1e-9:
                break
            light_i = min(range(len(chunks)), key=lambda i: chunk_pts[i])
            neighbors = [j for j in (light_i - 1, light_i + 1) if 0 <= j < len(chunks)]
            merged = False
            for j in sorted(neighbors, key=lambda idx: chunk_pts[idx]):
                comb_tok = sum(int(x["tokens"]) for x in chunks[light_i]) + sum(int(x["tokens"]) for x in chunks[j])
                comb_mem = sum(int(x.get("member_count", 1)) for x in chunks[light_i]) + sum(int(x.get("member_count", 1)) for x in chunks[j])
                if comb_tok <= hard_max and (max_members is None or comb_mem <= max_members):
                    lo, hi = min(light_i, j), max(light_i, j)
                    chunks[lo] = chunks[lo] + chunks[hi]
                    chunks.pop(hi)
                    merged = True
                    break
            if not merged:
                break

    batch_objs = [
        ClusterBatch(
            batch_id=f"chunk_{i}",
            members=[str(x.get("id", j)) for j, x in enumerate(c)],
            files=[],
            content_tokens=sum(int(x["tokens"]) for x in c),
            fixed_prompt_tokens=fixed_prompt_tokens,
        )
        for i, c in enumerate(chunks, 1)
    ]
    report = compute_balance_report(
        batch_objs,
        layer=1,
        min_batch_tokens=0,
        balance_ratio_signal=balance_ratio_signal,
        fixed_prompt_tokens=fixed_prompt_tokens,
    )
    return chunks, report
