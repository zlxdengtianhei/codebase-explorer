"""Modular benchmark evaluation harness for CBE (D-09, R-15, R-22).

Provides:
- ``protocol``: unified ``BenchmarkAdapter`` protocol, ``EvalRunSummary``, and
  ``BenchmarkRegistry`` with clean extension seams for L0/L1/L2/L3 benchmarks.
- ``contextbench``: L3 zero-judge deterministic File / AST-Block / Line F1 and
  Context Token Efficiency evaluator for ``ContextBench Verified``.
- ``l0_runner``: L0 fast regression runner recording ``tool_call_count``,
  ``source_open_rate``, ``context_hit_rate``, and ``live_slice_hit_rate``.
"""

from cbe.eval.contextbench import (
    ContextBenchAdapter,
    ContextBenchCase,
    ContextSpan,
    evaluate_contextbench_file,
    load_contextbench_cases,
    parse_gold_context,
    predict_from_cbe_run,
    score_contextbench_case,
)
from cbe.eval.l0_runner import (
    L0Case,
    L0Prediction,
    L0RegressionAdapter,
    evaluate_l0_file,
)
from cbe.eval.protocol import (
    DEFAULT_BENCHMARK_REGISTRY,
    BenchmarkAdapter,
    BenchmarkRegistry,
    EvalCaseResult,
    EvalRunSummary,
)

__all__ = [
    "BenchmarkAdapter",
    "BenchmarkRegistry",
    "ContextBenchAdapter",
    "ContextBenchCase",
    "ContextSpan",
    "DEFAULT_BENCHMARK_REGISTRY",
    "EvalCaseResult",
    "EvalRunSummary",
    "L0Case",
    "L0Prediction",
    "L0RegressionAdapter",
    "evaluate_contextbench_file",
    "evaluate_l0_file",
    "load_contextbench_cases",
    "parse_gold_context",
    "predict_from_cbe_run",
    "score_contextbench_case",
]
