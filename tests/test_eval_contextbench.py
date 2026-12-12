"""Wave 2 Eval harness tests: protocol, L3 ContextBench Verified zero-judge F1, L0 runner, CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path

from cbe import cli
from cbe.eval import (
    DEFAULT_BENCHMARK_REGISTRY,
    BenchmarkAdapter,
    ContextBenchAdapter,
    ContextSpan,
    L0Case,
    L0Prediction,
    L0RegressionAdapter,
    evaluate_contextbench_file,
    score_contextbench_case,
)

# A local file of real ContextBench Verified samples; the test returns early when it is not set.
REAL_CONTEXTBENCH_SAMPLES = Path(os.environ.get("CBE_CONTEXTBENCH_SAMPLES", "contextbench_samples.json"))


def test_benchmark_registry_registers_l0_and_l3_adapters() -> None:
    listed = {row["name"]: row["layer"] for row in DEFAULT_BENCHMARK_REGISTRY.list_adapters()}
    assert listed["contextbench_verified"] == "L3"
    assert listed["l0_regression"] == "L0"
    assert isinstance(DEFAULT_BENCHMARK_REGISTRY.get("contextbench_verified"), BenchmarkAdapter)
    assert isinstance(DEFAULT_BENCHMARK_REGISTRY.get("l0_regression"), BenchmarkAdapter)


def test_contextbench_zero_judge_metrics_and_anti_gaming() -> None:
    gold = [
        ContextSpan("src/a.py", 10, 30, content="line\n" * 21),
        ContextSpan("src/b.py", 50, 70, content="line\n" * 21),
    ]
    # Exact oracle -> 1.0 across File / AST-Block / Line F1
    oracle = score_contextbench_case(gold, gold)
    assert oracle["metrics"]["file_f1"] == 1.0
    assert oracle["metrics"]["block_f1"] == 1.0
    assert oracle["metrics"]["line_f1"] == 1.0
    assert oracle["metrics"]["token_efficiency"] == 1.0

    # Partial prediction (hits src/a.py block accurately, misses src/b.py)
    partial = score_contextbench_case(gold, [ContextSpan("src/a.py", 10, 30, content="line\n" * 21)])
    assert partial["metrics"]["file_precision"] == 1.0
    assert partial["metrics"]["file_recall"] == 0.5
    assert partial["metrics"]["block_f1"] == round(2 * 1.0 * 0.5 / 1.5, 6)
    assert partial["metrics"]["line_recall"] == 0.5

    # Anti-gaming check: dumping a 1,000-line whole file MUST NOT inflate Block F1 or Precision!
    whole_file_dump = [ContextSpan("src/a.py", 1, 1000, content="line\n" * 1000)]
    gamed = score_contextbench_case(gold, whole_file_dump)
    assert gamed["metrics"]["block_recall"] == 0.0
    assert gamed["metrics"]["block_f1"] == 0.0
    assert gamed["metrics"]["line_precision"] < 0.05
    assert gamed["metrics"]["token_efficiency"] < 0.05


def test_contextbench_loads_real_verified_samples_and_cli(capsys) -> None:
    if not REAL_CONTEXTBENCH_SAMPLES.is_file():
        return
    adapter = ContextBenchAdapter()
    cases = adapter.load_cases(REAL_CONTEXTBENCH_SAMPLES)
    assert len(cases) >= 1
    assert all(len(c.gold_spans) > 0 for c in cases)

    summary = evaluate_contextbench_file(REAL_CONTEXTBENCH_SAMPLES, oracle_self_check=True)
    assert summary.layer == "L3"
    assert summary.case_count == len(cases)
    assert summary.aggregate_metrics["file_f1"] == 1.0
    assert summary.aggregate_metrics["block_f1"] == 1.0
    assert summary.aggregate_metrics["line_f1"] == 1.0

    # CLI end-to-end smoke check
    code = cli.main(["eval", "contextbench", "--dataset", str(REAL_CONTEXTBENCH_SAMPLES), "--oracle-check"])
    assert code == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["benchmark"] == "contextbench_verified"
    assert cli_payload["aggregate_metrics"]["line_f1"] == 1.0


def test_l0_runner_tracks_tool_calls_source_open_and_live_slice_hits(tmp_path: Path, capsys) -> None:
    cases = [
        L0Case(
            case_id="q1", repo="flask", question="What is default session lifetime?",
            expected_files=("src/flask/app.py",),
            expected_symbols=("Flask.default_config",),
            expected_terms=("31", "timedelta"),
        ),
        L0Case(
            case_id="q2", repo="flask", question="How does routing work?",
            expected_files=("src/flask/routing.py",),
            expected_symbols=("Map.bind",),
            expected_terms=("Map",),
        ),
    ]
    preds = {
        "q1": L0Prediction(
            case_id="q1",
            answer="Flask.default_config uses timedelta(days=31).",
            tool_calls=({"tool": "cbe query", "target": "Flask.default_config"},),
            opened_files=("src/flask/app.py",),
            live_slices=({"rel_path": "src/flask/app.py", "resolved_symbol": "Flask.default_config", "text": "days=31"},),
        ),
        "q2": L0Prediction(
            case_id="q2",
            answer="Guessed from docs only without opening source.",
            tool_calls=({"tool": "cbe find"}, {"tool": "cbe query --docs-only"}),
            opened_files=(),
            live_slices=(),
        ),
    }
    adapter = L0RegressionAdapter()
    summary = adapter.evaluate_predictions(cases, preds)
    assert summary.layer == "L0"
    assert summary.aggregate_metrics["tool_call_count"] == 1.5
    assert summary.aggregate_metrics["source_open_rate"] == 0.5
    assert summary.aggregate_metrics["context_hit_rate"] == 0.5
    assert summary.aggregate_metrics["live_slice_hit_rate"] == 0.5

    # CLI check for `cbe eval list`
    assert cli.main(["eval", "list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert any(a["name"] == "contextbench_verified" for a in listed["adapters"])
