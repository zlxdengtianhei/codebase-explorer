"""L3 zero-LLM-judge evaluator for ContextBench Verified (D-09, R-13, R-15).

Natively parses ContextBench Verified JSON sample records (where ``gold_context``
may be a JSON-encoded string or a list of ``{file, start_line, end_line, content}``
objects) and deterministically computes:
- File Precision / Recall / F1
- AST-Block Precision / Recall / F1 (1-to-1 greedy bipartite IoU matching so
  dumping whole files cannot inflate Block Recall without being penalized)
- Line Precision / Recall / F1
- Context Token Efficiency (matched-line tokens / predicted tokens)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from cbe.eval.protocol import DEFAULT_BENCHMARK_REGISTRY, EvalCaseResult, EvalRunSummary
from cbe.token_budget import count_text_tokens


def _norm_path(path: str) -> str:
    clean = str(path or "").replace("\\", "/").strip()
    while clean.startswith("./"):
        clean = clean[2:]
    return clean.lstrip("/")


def _prf(matched: int, pred_total: int, gold_total: int) -> tuple[float, float, float]:
    precision = matched / pred_total if pred_total > 0 else (1.0 if gold_total == 0 else 0.0)
    recall = matched / gold_total if gold_total > 0 else (1.0 if pred_total == 0 else 0.0)
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return round(precision, 6), round(recall, 6), round(f1, 6)


@dataclass(frozen=True)
class ContextSpan:
    """One file/line span in gold or predicted context."""

    file: str
    start_line: int
    end_line: int
    content: str = ""
    symbol: str = ""

    def __post_init__(self) -> None:
        s = max(1, int(self.start_line))
        e = max(s, int(self.end_line))
        object.__setattr__(self, "file", _norm_path(self.file))
        object.__setattr__(self, "start_line", s)
        object.__setattr__(self, "end_line", e)

    @property
    def line_count(self) -> int:
        return self.end_line - self.start_line + 1

    def estimated_tokens(self) -> int:
        if self.content:
            return count_text_tokens(self.content)
        # Fallback estimate (~10 tokens/line) when content text is omitted
        return self.line_count * 10

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
            **({"symbol": self.symbol} if self.symbol else {}),
            **({"content": self.content} if self.content else {}),
        }


@dataclass(frozen=True)
class ContextBenchCase:
    """One parsed ContextBench Verified evaluation sample."""

    instance_id: str
    repo: str
    language: str
    base_commit: str
    problem_statement: str
    gold_spans: tuple[ContextSpan, ...]
    source: str = ""
    original_inst_id: str = ""


def parse_gold_context(raw_gold: Any) -> list[ContextSpan]:
    """Parse ``gold_context`` from either a JSON-encoded string or a list of span dicts."""
    items = raw_gold
    if isinstance(raw_gold, str):
        stripped = raw_gold.strip()
        if not stripped:
            return []
        items = json.loads(stripped)
    if not isinstance(items, list):
        return []
    spans: list[ContextSpan] = []
    for row in items:
        if not isinstance(row, dict):
            continue
        file_path = row.get("file") or row.get("rel_path") or row.get("path")
        if not file_path:
            continue
        start = row.get("start_line")
        end = row.get("end_line")
        if start is None or end is None:
            continue
        spans.append(ContextSpan(
            file=str(file_path),
            start_line=int(start),
            end_line=int(end),
            content=str(row.get("content") or row.get("text") or ""),
            symbol=str(row.get("symbol") or row.get("resolved_symbol") or ""),
        ))
    return spans


def load_contextbench_cases(
    dataset_path: Path,
    *,
    limit: int | None = None,
    languages: Sequence[str] | None = None,
) -> list[ContextBenchCase]:
    """Load ContextBench Verified cases from a JSON list or JSONL file."""
    path = Path(dataset_path)
    raw_text = path.read_text(encoding="utf-8").strip()
    if not raw_text:
        return []
    if raw_text.startswith("["):
        rows = json.loads(raw_text)
    else:
        rows = [json.loads(line) for line in raw_text.splitlines() if line.strip()]
    wanted_langs = {lang.lower() for lang in languages} if languages else None
    cases: list[ContextBenchCase] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        lang = str(row.get("language") or "unknown").lower()
        if wanted_langs is not None and lang not in wanted_langs:
            continue
        spans = tuple(parse_gold_context(row.get("gold_context")))
        cases.append(ContextBenchCase(
            instance_id=str(row.get("instance_id") or ""),
            repo=str(row.get("repo") or ""),
            language=lang,
            base_commit=str(row.get("base_commit") or ""),
            problem_statement=str(row.get("problem_statement") or ""),
            gold_spans=spans,
            source=str(row.get("source") or ""),
            original_inst_id=str(row.get("original_inst_id") or ""),
        ))
        if limit is not None and len(cases) >= limit:
            break
    return cases


def _span_iou(a: ContextSpan, b: ContextSpan) -> float:
    if a.file != b.file:
        return 0.0
    inter_lo = max(a.start_line, b.start_line)
    inter_hi = min(a.end_line, b.end_line)
    if inter_lo > inter_hi:
        return 0.0
    inter = inter_hi - inter_lo + 1
    union = a.line_count + b.line_count - inter
    return inter / union if union > 0 else 0.0


def _coerce_spans(raw: Any) -> list[ContextSpan]:
    if isinstance(raw, dict) and "spans" in raw:
        raw = raw["spans"]
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[ContextSpan] = []
    for item in raw:
        if isinstance(item, ContextSpan):
            out.append(item)
        elif isinstance(item, dict):
            file_path = item.get("file") or item.get("rel_path") or item.get("path")
            if file_path and item.get("start_line") is not None and item.get("end_line") is not None:
                out.append(ContextSpan(
                    file=str(file_path),
                    start_line=int(item["start_line"]),
                    end_line=int(item["end_line"]),
                    content=str(item.get("content") or item.get("text") or ""),
                    symbol=str(item.get("symbol") or item.get("resolved_symbol") or ""),
                ))
    return out


def score_contextbench_case(
    gold_spans: Sequence[ContextSpan],
    pred_spans: Sequence[ContextSpan],
    *,
    block_iou_threshold: float = 0.5,
) -> dict[str, Any]:
    """Deterministic zero-judge File / AST-Block / Line F1 and Context Token Efficiency."""
    # 1. File-level set metrics
    gold_files = {s.file for s in gold_spans}
    pred_files = {s.file for s in pred_spans}
    file_matched = len(gold_files & pred_files)
    file_p, file_r, file_f1 = _prf(file_matched, len(pred_files), len(gold_files))

    # 2. AST-Block level metrics (greedy 1-to-1 matching by IoU >= threshold)
    candidates: list[tuple[float, int, int]] = []
    for gi, g in enumerate(gold_spans):
        for pi, p in enumerate(pred_spans):
            iou = _span_iou(g, p)
            if iou >= block_iou_threshold:
                candidates.append((iou, gi, pi))
    candidates.sort(key=lambda row: (-row[0], row[1], row[2]))
    used_g: set[int] = set()
    used_p: set[int] = set()
    block_matched = 0
    for _iou, gi, pi in candidates:
        if gi in used_g or pi in used_p:
            continue
        used_g.add(gi)
        used_p.add(pi)
        block_matched += 1
    block_p, block_r, block_f1 = _prf(block_matched, len(pred_spans), len(gold_spans))

    # 3. Line-level exact (file, line) set metrics
    gold_lines = {(s.file, ln) for s in gold_spans for ln in range(s.start_line, s.end_line + 1)}
    pred_lines = {(s.file, ln) for s in pred_spans for ln in range(s.start_line, s.end_line + 1)}
    line_matched = len(gold_lines & pred_lines)
    line_p, line_r, line_f1 = _prf(line_matched, len(pred_lines), len(gold_lines))

    # 4. Context token efficiency
    gold_tokens = sum(s.estimated_tokens() for s in gold_spans)
    pred_tokens = sum(s.estimated_tokens() for s in pred_spans)
    matched_ratio = (line_matched / len(pred_lines)) if pred_lines else 0.0
    matched_tokens_est = int(round(pred_tokens * matched_ratio))
    token_efficiency = round(matched_tokens_est / pred_tokens, 6) if pred_tokens > 0 else 0.0
    overhead_ratio = round(pred_tokens / gold_tokens, 6) if gold_tokens > 0 else 0.0

    return {
        "metrics": {
            "file_precision": file_p,
            "file_recall": file_r,
            "file_f1": file_f1,
            "block_precision": block_p,
            "block_recall": block_r,
            "block_f1": block_f1,
            "line_precision": line_p,
            "line_recall": line_r,
            "line_f1": line_f1,
            "token_efficiency": token_efficiency,
            "context_overhead_ratio": overhead_ratio,
        },
        "cost": {
            "gold_files": len(gold_files),
            "pred_files": len(pred_files),
            "gold_blocks": len(gold_spans),
            "pred_blocks": len(pred_spans),
            "gold_lines": len(gold_lines),
            "pred_lines": len(pred_lines),
            "matched_lines": line_matched,
            "gold_tokens": gold_tokens,
            "predicted_tokens": pred_tokens,
            "matched_tokens_est": matched_tokens_est,
        },
    }


def _extract_query_terms(problem_statement: str, *, max_terms: int = 8) -> list[str]:
    """Extract high-signal code identifiers/paths from a ContextBench problem statement."""
    terms: list[str] = []
    # Prefer backticked identifiers or dotted names first
    for m in re.finditer(r"`([A-Za-z_][A-Za-z0-9_./:-]{2,80})`", problem_statement):
        tok = m.group(1).strip("()")
        if tok and tok not in terms:
            terms.append(tok)
    for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*)\b", problem_statement):
        tok = m.group(1)
        if tok not in terms:
            terms.append(tok)
    for m in re.finditer(r"\b([a-z][a-z0-9]+_[a-z0-9_]+|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)\b", problem_statement):
        tok = m.group(1)
        if tok not in terms:
            terms.append(tok)
    return terms[:max_terms]


def predict_from_cbe_run(
    case: ContextBenchCase,
    run_dir: Path,
    repo_root: Path,
    *,
    max_queries: int = 5,
) -> list[ContextSpan]:
    """Offline CBE retrieval + live-slice bridge producing ContextSpans for a ContextBench case."""
    from cbe import catalog_query

    terms = _extract_query_terms(case.problem_statement, max_terms=max_queries * 2)
    spans: list[ContextSpan] = []
    seen_ids: set[str] = set()
    queries_used = 0
    for term in terms:
        if queries_used >= max_queries:
            break
        hits = catalog_query.find(run_dir, term, limit=3)
        for hit in hits:
            sid = hit["id"]
            if sid in seen_ids:
                continue
            seen_ids.add(sid)
            try:
                rec = catalog_query.query(run_dir, sid, repo=repo_root)
            except Exception:
                continue
            queries_used += 1
            for item in rec.get("live_source") or []:
                spans.append(ContextSpan(
                    file=item["rel_path"],
                    start_line=item["start_line"],
                    end_line=item["end_line"],
                    content=item.get("text") or "",
                    symbol=item.get("resolved_symbol") or sid,
                ))
            if queries_used >= max_queries:
                break
    return spans


class ContextBenchAdapter:
    """L3 BenchmarkAdapter for ContextBench Verified (zero LLM judge)."""

    name = "contextbench_verified"
    layer = "L3"

    def __init__(self, *, block_iou_threshold: float = 0.5) -> None:
        self.block_iou_threshold = block_iou_threshold

    def load_cases(
        self,
        dataset_path: Path,
        *,
        limit: int | None = None,
        languages: Sequence[str] | None = None,
    ) -> list[ContextBenchCase]:
        return load_contextbench_cases(dataset_path, limit=limit, languages=languages)

    def evaluate_predictions(
        self,
        cases: list[ContextBenchCase],
        predictions: Mapping[str, Any],
        *,
        arm: str = "cbe-closed-loop",
    ) -> EvalRunSummary:
        results: list[EvalCaseResult] = []
        metric_sums: dict[str, float] = {}
        for case in cases:
            raw_pred = predictions.get(case.instance_id, [])
            pred_spans = _coerce_spans(raw_pred)
            scored = score_contextbench_case(
                case.gold_spans,
                pred_spans,
                block_iou_threshold=self.block_iou_threshold,
            )
            diagnostics: list[str] = []
            if case.instance_id not in predictions:
                diagnostics.append("no_prediction_supplied")
            results.append(EvalCaseResult(
                instance_id=case.instance_id,
                repo=case.repo,
                language=case.language,
                metrics=scored["metrics"],
                cost=scored["cost"],
                diagnostics=diagnostics,
            ))
            for k, v in scored["metrics"].items():
                metric_sums[k] = metric_sums.get(k, 0.0) + float(v)

        n = len(results)
        agg = {k: round(v / n, 6) for k, v in sorted(metric_sums.items())} if n else {}
        return EvalRunSummary(
            benchmark=self.name,
            layer=self.layer,
            arm=arm,
            case_count=n,
            aggregate_metrics=agg,
            cases=results,
            metadata={
                "zero_judge": True,
                "block_iou_threshold": self.block_iou_threshold,
                "languages": sorted({c.language for c in cases}),
            },
        )


def evaluate_contextbench_file(
    dataset_path: Path,
    predictions_path: Path | None = None,
    *,
    oracle_self_check: bool = False,
    limit: int | None = None,
    arm: str = "cbe-closed-loop",
    block_iou_threshold: float = 0.5,
) -> EvalRunSummary:
    """Load a ContextBench Verified JSON file and compute full File/Block/Line F1 summary."""
    adapter = ContextBenchAdapter(block_iou_threshold=block_iou_threshold)
    cases = adapter.load_cases(Path(dataset_path), limit=limit)
    if oracle_self_check:
        preds: dict[str, Any] = {case.instance_id: list(case.gold_spans) for case in cases}
        arm = "oracle-self-check"
    elif predictions_path is not None:
        raw = json.loads(Path(predictions_path).read_text(encoding="utf-8"))
        if isinstance(raw, list):
            preds = {str(row["instance_id"]): row.get("spans") or row.get("predicted_context") or []
                     for row in raw if isinstance(row, dict) and row.get("instance_id")}
        elif isinstance(raw, dict):
            preds = raw
        else:
            preds = {}
    else:
        preds = {}
    return adapter.evaluate_predictions(cases, preds, arm=arm)


DEFAULT_BENCHMARK_REGISTRY.register(ContextBenchAdapter())
