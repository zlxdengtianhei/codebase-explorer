"""Group-name check: may a section group's children stand as pages of their own?

A page that splits a group into child pages asks the reader one more choice: which
child to open. That choice is only as good as the child names. Before promoting, a
model that did not write the names sorts a sample of each child's units back into
the children, from the names and their one-line capability alone (a closed card
sort). A child whose units come back to it at least ``threshold`` of the time may be
promoted; the others stay sections of the group's page (``--pages sections-checked``).

The candidates are the section groups a ``sections`` render kept whole past the page
budget (``page_budget.SECTIONED_GROUP`` in the catalog's page plan): only those would
be split, so only those are asked about. The result lives in ``name_check.json`` in
the run directory; rendering reads it and calls no model.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import random
import re
from pathlib import Path
from typing import Any, Callable

from cbe import page_budget

NAME_CHECK_FILE = "name_check.json"
DEFAULT_SAMPLE = 10
DEFAULT_THRESHOLD = 0.8
DEFAULT_SEED = 20261212

PROMPT = """Below are the groups that one part of a code base's documentation is split into: each \
group's name and its one-line description. After them comes a shuffled list of code units \
(functions, classes, methods or a file's module code), each with its name and the first sentence of \
its explanation.

Put every unit in the one group it belongs to. Judge only from the group names and descriptions.

Groups:
{groups}

Units:
{units}

Answer with one JSON object that maps every unit label to a group label, for example \
{{"u1": "g2", "u2": "g1"}}. No other text."""


def first_sentence(text: str, cap: int = 240) -> str:
    text = re.sub(r"\s+", " ", (text or "").replace("`", "")).strip()
    match = re.search(r"(?<=[.!?])\s", text)
    sentence = text[: match.start()] if match else text
    return sentence if len(sentence) <= cap else sentence[: cap - 1].rstrip() + "…"


def candidates(catalog: dict) -> list[str]:
    """Section groups the catalog's page plan kept whole past the budget, in plan order."""
    plan = catalog.get("pages") or {}
    if plan.get("mode") not in page_budget.SECTION_MODES:
        raise ValueError("the group-name check reads a `sections` page plan: render with "
                         "`cbe host render --pages sections` first")
    return [row["root"] for row in plan.get("pages") or []
            if row.get("over_budget") == page_budget.SECTIONED_GROUP]


def build_question(catalog: dict, parent: str, sample: int = DEFAULT_SAMPLE,
                   seed: int = DEFAULT_SEED) -> tuple[str, dict[str, str], dict[str, str]]:
    """The prompt for one section group, the unit label -> true child map, and group label -> child."""
    nodes, units = catalog["nodes"], catalog["units"]
    names = catalog.get("short_names") or {}
    kids = list(nodes[parent].get("children") or [])
    group_of = {f"g{i}": kid for i, kid in enumerate(kids, 1)}
    picked: list[tuple[str, str]] = []
    for kid in kids:
        own = [uid for uid in nodes[kid].get("unit_ids") or [] if uid in units]
        rng = random.Random(f"{seed}|{kid}")
        picked += [(uid, kid) for uid in rng.sample(own, min(sample, len(own)))]
    random.Random(f"{seed}|{parent}").shuffle(picked)
    truth: dict[str, str] = {}
    unit_lines = []
    for i, (uid, kid) in enumerate(picked, 1):
        label = f"u{i}"
        truth[label] = kid
        summary = first_sentence(units[uid].get("summary") or units[uid].get("explain") or "")
        unit_lines.append(f"{label}: {names.get(uid, uid.split('::')[-1])}" + (f" — {summary}" if summary else ""))
    group_lines = []
    for label, kid in group_of.items():
        capability = first_sentence(nodes[kid].get("capability") or "")
        group_lines.append(f"{label}: {nodes[kid].get('title') or kid}" + (f" — {capability}" if capability else ""))
    prompt = PROMPT.format(groups="\n".join(group_lines), units="\n".join(unit_lines))
    return prompt, truth, group_of


def score(answer: dict[str, Any], truth: dict[str, str], group_of: dict[str, str],
          threshold: float = DEFAULT_THRESHOLD) -> dict[str, dict[str, Any]]:
    """Per child: units sampled, units sorted back to it, the share, and whether it may be promoted.
    A unit the answer leaves out or puts in an unknown group counts as wrong."""
    rows: dict[str, dict[str, Any]] = {}
    for label, kid in truth.items():
        row = rows.setdefault(kid, {"sampled": 0, "correct": 0})
        row["sampled"] += 1
        row["correct"] += int(group_of.get(str(answer.get(label, "")).strip()) == kid)
    for row in rows.values():
        row["accuracy"] = round(row["correct"] / row["sampled"], 4)
        row["promote"] = row["accuracy"] >= threshold
    return rows


def check(catalog: dict, ask: Callable[[str, str, int], tuple[dict | None, dict | None, str | None]], *,
          sample: int = DEFAULT_SAMPLE, threshold: float = DEFAULT_THRESHOLD, seed: int = DEFAULT_SEED,
          workers: int = 4, attempts: int = 2) -> dict[str, Any]:
    """Run the check on every candidate. ``ask(task, prompt, attempt)`` returns (JSON answer, usage, error).
    A group whose every attempt fails is recorded with its error and promotes nothing."""
    parents = candidates(catalog)

    def one(parent: str) -> tuple[str, dict[str, Any]]:
        prompt, truth, group_of = build_question(catalog, parent, sample, seed)
        used: list[dict] = []
        error = None
        for attempt in range(1, attempts + 1):
            answer, usage, error = ask(f"name_check_{parent}", prompt, attempt)
            if usage:
                used.append(usage)
            if answer is not None and error is None:
                return parent, {"children": score(answer, truth, group_of, threshold), "usage": used,
                                "attempts": attempt}
        return parent, {"children": {kid: {"sampled": sum(1 for v in truth.values() if v == kid),
                                           "correct": 0, "accuracy": None, "promote": False}
                                     for kid in group_of.values()},
                        "usage": used, "attempts": attempts, "error": error}

    with cf.ThreadPoolExecutor(max(1, workers)) as pool:
        results = dict(pool.map(one, parents))
    totals = {"input": 0, "output": 0, "cache": 0}
    for row in results.values():
        for usage in row["usage"]:
            for key in totals:
                totals[key] += int(usage.get(key) or 0)
    return {"sample": sample, "threshold": threshold, "seed": seed, "parents": results,
            "promote": sorted(kid for row in results.values() for kid, c in row["children"].items()
                              if c["promote"]),
            "usage": totals}


def run(run_dir: Path, *, model: str, config: Path | None, sample: int = DEFAULT_SAMPLE,
        threshold: float = DEFAULT_THRESHOLD, seed: int = DEFAULT_SEED, timeout: int = 300,
        workers: int = 4) -> dict[str, Any]:
    """``cbe host name-check``: ask ``model`` through the OpenAI-compatible API settings in
    ``config`` and write ``name_check.json``; raw answers go to ``name_check/raw``."""
    from cbe import api_completion

    catalog = json.loads((run_dir / "catalog.json").read_text(encoding="utf-8"))
    log_dir = run_dir / "name_check"
    log_dir.mkdir(parents=True, exist_ok=True)
    config_path = config or (log_dir / "no-config.json")

    def ask(task: str, prompt: str, attempt: int):
        done = api_completion.invoke(task=task, attempt=attempt, prompt=prompt, run_dir=log_dir,
                                     model=model, config=config_path, timeout=timeout,
                                     csv_path=log_dir / "calls.csv")
        return done.value, done.usage, done.error

    result = {"model": model, **check(catalog, ask, sample=sample, threshold=threshold, seed=seed,
                                      workers=workers)}
    (run_dir / NAME_CHECK_FILE).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                           encoding="utf-8")
    return {"name_check": str(run_dir / NAME_CHECK_FILE), "groups_checked": len(result["parents"]),
            "children_promoted": len(result["promote"]), "usage": result["usage"]}


def promoted(run_dir: Path) -> frozenset[str]:
    """The children ``sections-checked`` may promote, from ``name_check.json``."""
    path = run_dir / NAME_CHECK_FILE
    if not path.is_file():
        raise ValueError(f"--pages sections-checked needs {NAME_CHECK_FILE} in the run directory: "
                         "render with --pages sections, then run `cbe host name-check`")
    return frozenset(json.loads(path.read_text(encoding="utf-8")).get("promote") or [])
