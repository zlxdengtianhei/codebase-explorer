"""Merging small batches compares folders of every pair of groups; a path is taken apart once, not at each comparison."""
from __future__ import annotations

import random
from pathlib import PurePosixPath

import networkx as nx

from cbe import cluster


def _slow_affinity(group_a: list[str], group_b: list[str]) -> int:
    def depth(a: str, b: str) -> int:
        count = 0
        for x, y in zip(PurePosixPath(a).parent.parts, PurePosixPath(b).parent.parts):
            if x != y:
                break
            count += 1
        return count
    return max((depth(a, b) for a in group_a[:12] for b in group_b[:12]), default=0)


def _groups(count: int, seed: int = 7) -> list[list[str]]:
    draw = random.Random(seed)
    return [[f"{'/'.join(draw.choices('abc', k=draw.randint(0, 4)))}/f{number}_{k}.py".lstrip("/")
             for k in range(draw.randint(1, 15))] for number in range(count)]


def test_the_folder_affinity_is_the_same():
    groups = _groups(60)
    for a in groups:
        for b in groups:
            assert cluster._dir_affinity(a, b) == _slow_affinity(a, b)


def test_a_path_is_taken_apart_once(monkeypatch):
    groups = [[f"pkg{number % 40}/sub{number}/f{number}.py"] for number in range(120)]
    sizes = {path: 100 for group in groups for path in group}
    parsed = []
    monkeypatch.setattr(cluster, "PurePosixPath", lambda path: parsed.append(path) or PurePosixPath(path))
    merged = cluster._merge_small_batches(groups, nx.Graph(), sizes, min_floor=300, target_tokens=1_000, max_tokens=2_000)
    assert sorted(path for group in merged for path in group) == sorted(sizes)
    assert len(parsed) <= len(sizes)


def test_the_inventory_reads_the_chunks_once_not_for_each_file():
    from cbe import symbols
    from cbe.token_budget import count_text_tokens

    class Chunks(list):
        passes = 0

        def __iter__(self):
            Chunks.passes += 1
            return super().__iter__()

    paths = [f"pkg/m{number}.py" for number in range(30)]
    chunks = Chunks({"id": f"{path}::{k}", "path": path, "name": f"f{k}", "kind": "function", "start_line": k + 1,
                     "end_line": k + 1, "text": f"def f{k}(): return {k}", "index_only": k == 2} for path in paths for k in range(3))
    found = symbols.inventory_from_context({"chunks": chunks, "files": [{"path": path, "sha256": ""} for path in paths]})
    assert {entry["tokens"] for entry in found.values()} == {sum(count_text_tokens(f"def f{k}(): return {k}") for k in range(2))}
    assert Chunks.passes <= 3
