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
