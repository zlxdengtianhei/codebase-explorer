"""L0 fast structured Q&A / retrieval regression runner (D-09, R-15).

Tracks operational and anti-regression metrics directly from tool traces and
live-slice hits rather than agent self-reports (following ``measurement``):
- ``tool_call_count`` (mean and total per case)
- ``source_open_rate`` (guards against E9 doc-only shortcutting)
- ``context_hit_rate`` (fraction of cases retrieving expected target files/symbols)
- ``live_slice_hit_rate`` (fraction of cases whose live AST slices cover expected targets)
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from cbe.eval.protocol import DEFAULT_BENCHMARK_REGISTRY, EvalCaseResult, EvalRunSummary


def _norm_path(path: str) -> str:
    clean = str(path or "").replace("\\", "/").strip()
    while clean.startswith("./"):
        clean = clean[2:]
    return clean.lstrip("/")


@dataclass(frozen=True)
class L0Case:
    """One L0 structured regression test case."""

    case_id: str
    repo: str
    question: str
    expected_files: tuple[str, ...] = ()
    expected_symbols: tuple[str, ...] = ()
    expected_terms: tuple[str, ...] = ()
    category: str = "understanding"
    language: str = "unknown"


@dataclass(frozen=True)
class L0Prediction:
    """Observed trace and answer for one L0 case."""

    case_id: str
    answer: str = ""
    tool_calls: tuple[dict[str, Any], ...] = ()
    opened_files: tuple[str, ...] = ()
    live_slices: tuple[dict[str, Any], ...] = ()
    context_files: tuple[str, ...] = ()


class L0RegressionAdapter:
    """L0 fast regression BenchmarkAdapter with explicit tool & live-slice telemetry."""

    name = "l0_regression"
    layer = "L0"

    def load_cases(self, dataset_path: Path, *, limit: int | None = None) -> list[L0Case]:
        raw = json.loads(Path(dataset_path).read_text(encoding="utf-8"))
        rows = raw.get("cases", raw) if isinstance(raw, dict) else raw
        cases: list[L0Case] = []
        for idx, row in enumerate(rows if isinstance(rows, list) else []):
            if not isinstance(row, dict):
                continue
            cases.append(L0Case(
                case_id=str(row.get("case_id") or row.get("id") or f"l0-{idx + 1}"),
                repo=str(row.get("repo") or ""),
                question=str(row.get("question") or ""),
                expected_files=tuple(_norm_path(p) for p in (row.get("expected_files") or [])),
                expected_symbols=tuple(str(s) for s in (row.get("expected_symbols") or [])),
                expected_terms=tuple(str(t) for t in (row.get("expected_terms") or [])),
                category=str(row.get("category") or "understanding"),
                language=str(row.get("language") or "unknown"),
            ))
            if limit is not None and len(cases) >= limit:
                break
        return cases

    def evaluate_predictions(
        self,
        cases: list[L0Case],
        predictions: Mapping[str, Any],
        *,
        arm: str = "cbe-closed-loop",
    ) -> EvalRunSummary:
        results: list[EvalCaseResult] = []
        total_tool_calls = 0
        source_opened_cases = 0
        context_hit_cases = 0
        live_slice_hit_cases = 0
        term_coverage_sum = 0.0

        for case in cases:
            raw_pred = predictions.get(case.case_id)
            if isinstance(raw_pred, L0Prediction):
                pred = raw_pred
            elif isinstance(raw_pred, dict):
                pred = L0Prediction(
                    case_id=case.case_id,
                    answer=str(raw_pred.get("answer") or ""),
                    tool_calls=tuple(raw_pred.get("tool_calls") or ()),
                    opened_files=tuple(_norm_path(p) for p in (raw_pred.get("opened_files") or ())),
                    live_slices=tuple(raw_pred.get("live_slices") or ()),
                    context_files=tuple(_norm_path(p) for p in (raw_pred.get("context_files") or ())),
                )
            else:
                pred = L0Prediction(case_id=case.case_id)

            tool_count = len(pred.tool_calls)
            total_tool_calls += tool_count

            slice_files = {_norm_path(s.get("rel_path") or s.get("file") or "") for s in pred.live_slices if isinstance(s, dict)}
            slice_files.discard("")
            slice_symbols = {str(s.get("resolved_symbol") or s.get("symbol") or "") for s in pred.live_slices if isinstance(s, dict)}
            slice_text = "\n".join(str(s.get("text") or s.get("content") or "") for s in pred.live_slices if isinstance(s, dict))

            opened_any = bool(pred.opened_files or slice_files)
            if opened_any:
                source_opened_cases += 1

            all_context_files = set(pred.context_files) | set(pred.opened_files) | slice_files
            if case.expected_files:
                context_hit = bool(set(case.expected_files) & all_context_files)
            elif case.expected_symbols:
                context_hit = any(sym in pred.answer or sym in slice_text for sym in case.expected_symbols)
            else:
                context_hit = bool(all_context_files or pred.answer.strip())
            if context_hit:
                context_hit_cases += 1

            if case.expected_files or case.expected_symbols:
                file_ok = (not case.expected_files) or bool(set(case.expected_files) & slice_files)
                sym_ok = (not case.expected_symbols) or any(
                    any(sym in cand for cand in slice_symbols) or (sym in slice_text)
                    for sym in case.expected_symbols
                )
                live_slice_hit = bool(pred.live_slices) and file_ok and sym_ok
            else:
                live_slice_hit = bool(pred.live_slices)
            if live_slice_hit:
                live_slice_hit_cases += 1

            if case.expected_terms:
                ans_lower = pred.answer.lower()
                hits = sum(1 for t in case.expected_terms if t.lower() in ans_lower)
                term_cov = round(hits / len(case.expected_terms), 6)
            else:
                term_cov = 1.0 if pred.answer.strip() else 0.0
            term_coverage_sum += term_cov

            results.append(EvalCaseResult(
                instance_id=case.case_id,
                repo=case.repo,
                language=case.language,
                metrics={
                    "tool_call_count": float(tool_count),
                    "source_opened": 1.0 if opened_any else 0.0,
                    "context_hit": 1.0 if context_hit else 0.0,
                    "live_slice_hit": 1.0 if live_slice_hit else 0.0,
                    "term_coverage": term_cov,
                },
                cost={"tool_call_count": tool_count, "live_slice_count": len(pred.live_slices)},
            ))

        n = len(results)
        agg = {
            "tool_call_count": round(total_tool_calls / n, 6) if n else 0.0,
            "tool_call_total": float(total_tool_calls),
            "source_open_rate": round(source_opened_cases / n, 6) if n else 0.0,
            "context_hit_rate": round(context_hit_cases / n, 6) if n else 0.0,
            "live_slice_hit_rate": round(live_slice_hit_cases / n, 6) if n else 0.0,
            "term_coverage": round(term_coverage_sum / n, 6) if n else 0.0,
        }
        return EvalRunSummary(
            benchmark=self.name,
            layer=self.layer,
            arm=arm,
            case_count=n,
            aggregate_metrics=agg,
            cases=results,
            metadata={"categories": sorted({c.category for c in cases})},
        )


def evaluate_l0_file(
    dataset_path: Path,
    predictions_path: Path,
    *,
    limit: int | None = None,
    arm: str = "cbe-closed-loop",
) -> EvalRunSummary:
    adapter = L0RegressionAdapter()
    cases = adapter.load_cases(Path(dataset_path), limit=limit)
    raw = json.loads(Path(predictions_path).read_text(encoding="utf-8"))
    if isinstance(raw, list):
        preds = {str(row["case_id"]): row for row in raw if isinstance(row, dict) and row.get("case_id")}
    elif isinstance(raw, dict):
        preds = raw
    else:
        preds = {}
    return adapter.evaluate_predictions(cases, preds, arm=arm)


DEFAULT_BENCHMARK_REGISTRY.register(L0RegressionAdapter())
