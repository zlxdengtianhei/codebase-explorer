"""Unified benchmark protocol and registry across L0 / L1 / L2 / L3 evaluation layers."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol, runtime_checkable


@dataclass
class EvalCaseResult:
    """Evaluation output for a single benchmark instance."""

    instance_id: str
    repo: str
    language: str
    metrics: dict[str, float] = field(default_factory=dict)
    cost: dict[str, Any] = field(default_factory=dict)
    diagnostics: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "repo": self.repo,
            "language": self.language,
            "metrics": dict(self.metrics),
            "cost": dict(self.cost),
            "diagnostics": list(self.diagnostics),
        }


@dataclass
class EvalRunSummary:
    """Aggregate summary for one benchmark run under a specific experimental arm."""

    benchmark: str
    layer: str  # L0 | L1 | L2 | L3
    arm: str
    case_count: int
    aggregate_metrics: dict[str, float] = field(default_factory=dict)
    cases: list[EvalCaseResult] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "benchmark": self.benchmark,
            "layer": self.layer,
            "arm": self.arm,
            "case_count": self.case_count,
            "aggregate_metrics": dict(self.aggregate_metrics),
            "metadata": dict(self.metadata),
            "cases": [case.to_dict() for case in self.cases],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent) + "\n"


@runtime_checkable
class BenchmarkAdapter(Protocol):
    """Extensible protocol for plugging L0/L1/L2/L3 benchmarks into CBE (R-22)."""

    name: str
    layer: str

    def load_cases(self, dataset_path: Path, *, limit: int | None = None) -> list[Any]:
        ...

    def evaluate_predictions(
        self,
        cases: list[Any],
        predictions: Mapping[str, Any],
        *,
        arm: str = "cbe-closed-loop",
    ) -> EvalRunSummary:
        ...


class BenchmarkRegistry:
    """Registry of benchmark adapters across evaluation layers (L0/L1/L2/L3)."""

    def __init__(self) -> None:
        self._adapters: dict[str, BenchmarkAdapter] = {}

    def register(self, adapter: BenchmarkAdapter, *, replace: bool = True) -> None:
        key = adapter.name.lower()
        if not replace and key in self._adapters:
            raise ValueError(f"benchmark adapter already registered: {adapter.name!r}")
        self._adapters[key] = adapter

    def get(self, name: str) -> BenchmarkAdapter:
        key = name.lower()
        if key not in self._adapters:
            available = ", ".join(sorted(self._adapters)) or "(none)"
            raise KeyError(f"unknown benchmark {name!r}; registered: {available}")
        return self._adapters[key]

    def list_adapters(self) -> list[dict[str, str]]:
        return [
            {"name": adapter.name, "layer": adapter.layer}
            for _, adapter in sorted(self._adapters.items())
        ]


DEFAULT_BENCHMARK_REGISTRY = BenchmarkRegistry()
