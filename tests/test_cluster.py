"""Tests for Module 3 (``cbe.cluster``): Leiden affinity batching, 4k–8k floor, and prompt_tokens balance."""

from __future__ import annotations

import networkx as nx

from cbe import batching, cluster, layers
from cbe.graph_backends.schema import GraphEdge, GraphNode, GraphSnapshot, SourceSpan


def test_leiden_communities_discovers_connected_clusters() -> None:
    g = nx.Graph()
    # Two strongly connected triangles linked by one weak bridge
    for a, b in [("a1", "a2"), ("a2", "a3"), ("a1", "a3")]:
        g.add_edge(a, b, weight=5.0)
    for a, b in [("b1", "b2"), ("b2", "b3"), ("b1", "b3")]:
        g.add_edge(a, b, weight=5.0)
    g.add_edge("a3", "b1", weight=0.5)

    comms = cluster.leiden_communities(g)
    assert sorted(comms) == [["a1", "a2", "a3"], ["b1", "b2", "b3"]]
    # Every community must be internally connected
    for comm in comms:
        assert nx.is_connected(g.subgraph(comm))


def test_affinity_batching_eliminates_micro_batches_and_balances_prompt_tokens() -> None:
    # Build 20 files with tiny 30/60/120 token fragments + medium files across two subsystems
    file_tokens = {}
    nodes = {}
    edges = []
    for idx in range(10):
        p = f"src/auth/f{idx}.py"
        file_tokens[p] = 50 if idx < 4 else 4_500
        k = f"{p}::function::auth_{idx}"
        nodes[k] = GraphNode(k, p, "function", f"auth_{idx}", f"auth_{idx}", SourceSpan(p, 1, 10))
        if idx > 0:
            prev = f"src/auth/f{idx - 1}.py::function::auth_{idx - 1}"
            edges.append(GraphEdge(k, prev, "calls"))
    for idx in range(10):
        p = f"src/billing/g{idx}.py"
        file_tokens[p] = 80 if idx < 4 else 5_000
        k = f"{p}::function::bill_{idx}"
        nodes[k] = GraphNode(k, p, "function", f"bill_{idx}", f"bill_{idx}", SourceSpan(p, 1, 10))
        if idx > 0:
            prev = f"src/billing/g{idx - 1}.py::function::bill_{idx - 1}"
            edges.append(GraphEdge(k, prev, "calls"))

    snap = GraphSnapshot("codegraph", "1.6.7", "/repo", nodes=nodes, edges=edges)
    plan = cluster.plan_affinity_batches(
        file_tokens,
        snap,
        target_tokens=20_000,
        max_tokens=25_000,
        min_batch_tokens=4_000,
        fixed_prompt_tokens=2_000,
        balance_ratio_signal=1.8,
    )
    assert len(plan.batches) >= 2
    assert all(b.content_tokens >= 4_000 for b in plan.batches)
    assert plan.balance.below_floor_count == 0
    assert plan.balance.balance_ratio <= 1.8
    assert plan.balance.within_signal is True
    # Verify prompt_tokens explicitly includes fixed_prompt_tokens
    for b in plan.batches:
        assert b.prompt_tokens == b.content_tokens + 2_000


def test_layer_group_chunks_eliminates_tail_imbalance() -> None:
    # Simulate Flask L2 scenario where naive greedy packing left a tiny tail chunk (10.95x imbalance)
    groups = [
        {"id": f"g{i}", "title": f"Group {i}", "capability": "Handles subsystem work.", "summary": "word " * 140}
        for i in range(90)
    ]
    chunks = layers.group_chunks(groups)
    assert len(chunks) >= 2
    # Check prompt_tokens balance (with 2000 fixed prompt overhead)
    from cbe.token_budget import count_text_tokens
    by_id = {g["id"]: g for g in groups}
    pts = []
    for ch in chunks:
        ctok = sum(
            count_text_tokens(by_id[gid]["title"])
            + count_text_tokens(by_id[gid]["capability"])
            + count_text_tokens(by_id[gid]["summary"])
            + 24
            for gid in ch["members"]
        )
        pts.append(2_000 + ctok)
    ratio = max(pts) / min(pts)
    assert ratio <= 1.8, f"expected <= 1.8x, got {ratio:.2f}x ({pts})"


def test_batching_plan_with_graph_delegates_to_cluster() -> None:
    files = [
        batching.SourceFile(f"src/mod/f{i}.py", "x = 1\n", 100 if i < 3 else 5_000, f"d{i}")
        for i in range(6)
    ]
    modules, plan = batching.plan_with_graph(files, min_batch_tokens=4_000)
    assert len(modules) == len(plan.batches)
    assert all(m.tokens >= 4_000 for m in modules)
    assert plan.balance.balance_ratio <= 1.8


def test_leiden_self_loop_normalization_keeps_total_w2_consistent() -> None:
    # Each node has a self-loop of weight 10 and each pair shares an edge of weight 10:
    # deg[u] = 2*10 + 10 = 30. With total_w2 counting self-loops as 2*w (120),
    # null penalty 30*30/120 = 7.5 < 10 so each pair merges. If self-loops were
    # counted as 1*w (total_w2 = 80), penalty 900/80 = 11.25 > 10 splits them.
    g = nx.Graph()
    for n in ("a", "b", "c", "d"):
        g.add_edge(n, n, weight=10.0)
    g.add_edge("a", "b", weight=10.0)
    g.add_edge("c", "d", weight=10.0)
    comms = sorted(sorted(c) for c in cluster.leiden_communities(g, resolution=1.0))
    assert comms == [["a", "b"], ["c", "d"]]
