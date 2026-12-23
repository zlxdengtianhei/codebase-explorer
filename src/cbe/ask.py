"""Point a reader straight at the code most likely to answer: ``cbe ask`` and ``cbe ask --list``.

Why: a reading agent's input tokens grow with the number of turns, because every tool result is read
again on each later turn. In our 87-question reading benchmark the turns went to locating (``find``,
then ``source`` for each hit, then grep when ``find`` came back empty) and to scanning the disk for
third-party packages. So the lookup output itself names the few places most likely to hold the
answer with line ranges, ``cbe ask`` prints their code in the same call, and both say "if this
answers the question, answer". Several unquoted words are one term; when no entry holds all of
them, entries holding some of them still rank, and the checkout's own text is searched last.
Both are optional: ``cbe find``, ``source`` and ``query`` print as they did in 4.0.1.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from cbe import third_party
from cbe.catalog_query import (_resolve_live_repo, _short_location, find_ranked, query,
                               query_catalog, snapshot_metadata)
from cbe.live_slice import SourceUnavailableError
from cbe.tested import is_test_path

LIKELY = 3
SLICE_LINES = 40
TEXT_HITS = 8
TEXT_SUFFIXES = {".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".go", ".rs", ".java",
                 ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php", ".kt", ".swift", ".vue", ".md",
                 ".rst", ".txt", ".toml", ".yaml", ".yml", ".json", ".cfg", ".ini", ".sh"}
LOCKFILES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "Cargo.lock", "poetry.lock", "uv.lock",
             "go.sum", "Pipfile.lock", "composer.lock", "Gemfile.lock"}
#: Translated copies of the documentation (``docs/zh-CN/``) repeat what the original says.
REGION_LOCALE = re.compile(r"^[a-z]{2}[-_][A-Za-z]{2,4}$")


def live_root(run_dir: Path, repo: Path | None, catalog: dict[str, Any]) -> Path | None:
    """The checkout the run describes, or None when it cannot be read (the output then omits code)."""
    try:
        return _resolve_live_repo(run_dir, repo, snapshot_metadata(run_dir, catalog))
    except SourceUnavailableError:
        return None


def ranked(run_dir: Path, term: str, limit: int, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    """``find_ranked``; when no entry holds every word, entries holding some words, by reciprocal rank."""
    catalog = query_catalog(run_dir) if catalog is None else catalog
    found = find_ranked(run_dir, term, limit=max(limit, 25), catalog=catalog)
    words = [w for w in re.split(r"\s+", term.strip()) if w]
    if found["results"] or len(words) < 2:
        return {**found, "results": found["results"][:limit], "partial": False}
    scores: dict[str, float] = {}
    rows: dict[str, dict] = {}
    for word in words:
        for rank, row in enumerate(find_ranked(run_dir, word, limit=25, catalog=catalog)["results"]):
            scores[row["id"]] = scores.get(row["id"], 0.0) + 1.0 / (rank + 3)
            rows.setdefault(row["id"], row)
    order = sorted(rows, key=lambda sid: -scores[sid])
    return {"results": [rows[sid] for sid in order[:limit]], "total": len(order), "folded": 0, "partial": True}


def _first_range(row: dict) -> tuple[str, int, int] | None:
    match = re.match(r"([^,]+?):L(\d+)-L(\d+)", row.get("location", ""))
    return (match.group(1), int(match.group(2)), int(match.group(3))) if match else None


def likely(rows: list[dict], count: int = LIKELY) -> list[dict]:
    """The first ``count`` hits that are not tests and do not repeat a range; tests only if nothing else."""
    picked, seen = [], set()
    for want_tests in (False, True):
        for row in rows:
            where = _first_range(row)
            if where is None or where in seen or is_test_path(where[0]) != want_tests:
                continue
            seen.add(where)
            picked.append(row)
            if len(picked) == count:
                return picked
        if picked:
            break
    return picked


def _pointer(row: dict) -> str:
    path, start, end = _first_range(row)
    return f"{path}:L{start}-L{end} ({row['name']})"


def text_hits(root: Path | None, term: str, limit: int = TEXT_HITS) -> list[str]:
    """``path:Lline: text`` lines of the checkout that hold the whole term (case-insensitive)."""
    if root is None or not term.strip():
        return []
    needle, hits = term.strip().casefold(), []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in third_party.SKIP_DIRS and not d.startswith(".")
                         and not REGION_LOCALE.match(d))
        for name in sorted(files):
            path = Path(base) / name
            if path.suffix.lower() not in TEXT_SUFFIXES or name in LOCKFILES:
                continue
            text = third_party._read(path)
            if needle not in text.casefold():
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if needle in line.casefold():
                    hits.append(f"{path.relative_to(root).as_posix()}:L{number}: {line.strip()[:120]}")
                    break
            if len(hits) >= limit:
                return hits
    return hits


def _package_lines(root: Path | None, term: str) -> list[str]:
    name, places = third_party.importers(root, term)
    if not name:
        return []
    declared = third_party.declared_version(root, name)
    return [f"`{name}` is a third-party package: its code is not in this checkout, so do not search the disk "
            f"for it. This repository imports it at {', '.join(places)}"
            + (f" ({declared})" if declared else "") + "; answer from how that code calls it."]


def find_report(run_dir: Path, term: str, repo: Path | None = None, limit: int = 10,
                catalog: dict[str, Any] | None = None) -> str:
    """The text of ``cbe ask --list``: one line per hit, the likely answer places, then what to do next."""
    catalog = query_catalog(run_dir) if catalog is None else catalog
    found = ranked(run_dir, term, limit, catalog)
    rows = found["results"]
    root = live_root(run_dir, repo, catalog)
    lines = [f"{r['id']} | {_short_location(r)} | {r['summary']}" for r in rows]
    package = _package_lines(root, term)
    lines += package
    if not rows:
        hits = [] if package else text_hits(root, term)
        if hits:
            lines.append(f'no map entry for "{term}"; the checkout\'s text holds it here:')
            lines += hits
        elif not lines:
            lines.append(f'no match for "{term}" in the map or the checkout. Try another identifier or word '
                         "(a function, class, option, environment variable or file name). Third-party packages are not "
                         "in this checkout.")
        return "\n".join(lines) + "\n"
    if found.get("partial"):
        lines.insert(0, f'(no entry holds every word of "{term}"; these hold some of them)')
    picks = likely(rows)
    if picks:
        lines.append("Likely answer: " + " · ".join(_pointer(r) for r in picks) + f'. `cbe ask {term}` prints '
                     "that code in one call; if it answers the question, answer without opening more.")
    more = found["total"] - len(rows)
    lines.append(f"({len(rows)} shown, best first" + (f"; {more} more with --limit" if more > 0 else "")
                 + ". cbe source --id ID prints one unit's code; cbe query ID adds its explanation, callers "
                 "and callees.)")
    return "\n".join(lines) + "\n"


def ask_report(run_dir: Path, term: str, repo: Path | None = None, count: int = LIKELY,
               *, slice_lines: int = SLICE_LINES) -> str:
    """The text of ``cbe ask``: the likely answer places, their numbered live code, and the next step.

    ``slice_lines`` (the CLI's ``--lines``) caps each place's code."""
    catalog = query_catalog(run_dir)
    found = ranked(run_dir, term, 12, catalog)
    rows = found["results"]
    root = live_root(run_dir, repo, catalog)
    picks = likely(rows, count)
    if not picks:
        return find_report(run_dir, term, repo, catalog=catalog)
    lines = [f'Most likely answer locations for "{term}", best first:']
    lines += [f"{n}. {r['id']} | {r['location'].split(', ')[0]} | {r['summary']}" for n, r in enumerate(picks, 1)]
    lines.append("Read the code below; if it answers the question, answer without searching further.")
    lines += _package_lines(root, term)
    paths: list[str] = []
    for n, row in enumerate(picks, 1):
        path, start, end = _first_range(row)
        paths.append(path)
        code = ""
        if root is not None:
            try:
                live = query(run_dir, row["id"], repo=root, context_lines=0, catalog=catalog).get("live_source") or []
                code = "\n".join(item.get("numbered_text") or "" for item in live[:1])
            except (SourceUnavailableError, ValueError, KeyError, OSError):
                code = ""
        body = code.splitlines()
        if body and body[0].startswith("# "):
            body = body[1:]
        lines.append(f"--- {n}. {path}:L{start}-L{end}")
        if not body:
            lines.append(f"(code not readable here; print it with sed -n '{start},{end}p' {path})")
            continue
        lines += body[:slice_lines]
        if len(body) > slice_lines:
            lines.append(f"… {len(body) - slice_lines} more lines: cbe source --id {row['id']}")
    rest = [r for r in rows if r not in picks][:5]
    if rest:
        lines.append("Also matching: " + " · ".join(f"{r['id']} | {_short_location(r)}" for r in rest))
    tail = third_party.note(root, paths)
    if tail:
        lines.append(tail)
    lines.append("Next, only if needed: one caller or callee with `cbe source --id ID`, or one range with "
                 "sed -n 'A,Bp' FILE.")
    return "\n".join(lines) + "\n"
