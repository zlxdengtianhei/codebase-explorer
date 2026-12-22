"""Run the benchmark adapters from a checkout with CBE installed (`cbe eval` up to 4.2.1).

    python -m evaluation.adapters list
    python -m evaluation.adapters contextbench --dataset FILE [--predictions FILE | --oracle-check]
    python -m evaluation.adapters l0 --dataset FILE --predictions FILE
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import DEFAULT_BENCHMARK_REGISTRY, evaluate_contextbench_file, evaluate_l0_file


def _path(value: str) -> Path:
    return Path(value).expanduser()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.adapters", description="Run the CBE benchmark adapters")
    sub = parser.add_subparsers(dest="command", required=True)
    cb = sub.add_parser("contextbench", help="Evaluate ContextBench Verified File/AST-Block/Line F1 (zero LLM judge)")
    cb.add_argument("--dataset", type=_path, required=True, help="ContextBench JSON/JSONL dataset file")
    cb.add_argument("--predictions", type=_path, default=None, help="predictions JSON mapping instance_id -> spans")
    cb.add_argument("--oracle-check", action="store_true", help="self-verify evaluator using gold_context as predictions")
    cb.add_argument("--iou", type=float, default=0.5, help="AST-Block IoU threshold (default: 0.5)")
    l0 = sub.add_parser("l0", help="Evaluate L0 structured regression metrics")
    l0.add_argument("--dataset", type=_path, required=True)
    l0.add_argument("--predictions", type=_path, required=True)
    for command in (cb, l0):
        command.add_argument("--arm", default="cbe-closed-loop", help="experimental arm label")
        command.add_argument("--limit", type=int, default=None, help="evaluate at most N cases")
    sub.add_parser("list", help="List registered benchmark adapters")
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            print(json.dumps({"adapters": DEFAULT_BENCHMARK_REGISTRY.list_adapters()}, ensure_ascii=False, indent=2))
        elif args.command == "contextbench":
            print(evaluate_contextbench_file(args.dataset, args.predictions, oracle_self_check=args.oracle_check,
                                             limit=args.limit, arm=args.arm, block_iou_threshold=args.iou).to_json(), end="")
        else:
            print(evaluate_l0_file(args.dataset, args.predictions, limit=args.limit, arm=args.arm).to_json(), end="")
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
