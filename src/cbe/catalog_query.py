"""Read-side queries over a rendered run's ``catalog.json``.

``find``, ``query`` and ``source`` back the CLI lookup commands;
``layer_metrics`` measures the storage layers of a run.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from cbe import guidance, impact, live_slice, verify_facts
from cbe.live_slice import LiveSlice, SourceUnavailableError
from cbe.symbols import SemanticError
from cbe.tested import is_test_path

RUN_VERSION_ERROR = "this run directory was made by a different version of cbe; start a new plan"


def snapshot_metadata(run_dir: Path, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read document snapshot commit, planned_at timestamp, and recorded repo path."""
    snap: dict[str, Any] = {}
    if isinstance(catalog, dict) and isinstance(catalog.get("snapshot"), dict):
        snap.update(catalog["snapshot"])
    state_path = run_dir / "host" / "state.json"
    if state_path.is_file():
        try:
            st = json.loads(state_path.read_text(encoding="utf-8"))
            snap.setdefault("repo", st.get("repo"))
            snap.setdefault("planned_at", st.get("created_at"))
            if not snap.get("snapshot_commit") and st.get("snapshot_commit"):
                snap["snapshot_commit"] = st.get("snapshot_commit")
        except (OSError, ValueError):
            pass
    snap.setdefault("repo", None)
    snap.setdefault("planned_at", None)
    snap.setdefault("snapshot_commit", None)
    return snap


def _resolve_live_repo(run_dir: Path, repo: Path | None, snap: dict[str, Any]) -> Path:
    """Resolve and validate the live workspace repository path; never fall back to context.json."""
    if repo is not None:
        candidate = Path(repo).expanduser()
        if not candidate.is_dir():
            raise SourceUnavailableError(
                f"live repository directory not found or inaccessible: {candidate}",
                repo_root=str(candidate),
                snapshot_commit=snap.get("snapshot_commit"),
                planned_at=snap.get("planned_at"),
                reason="repo_not_found",
            )
        return candidate.resolve()
    recorded = snap.get("repo")
    if not recorded:
        raise SourceUnavailableError(
            f"no live repository path configured for run {run_dir}",
            repo_root=None,
            snapshot_commit=snap.get("snapshot_commit"),
            planned_at=snap.get("planned_at"),
            reason="repo_not_configured",
        )
    candidate = Path(recorded).expanduser()
    if not candidate.is_dir():
        raise SourceUnavailableError(
            f"recorded live repository directory not found or inaccessible: {candidate}",
            repo_root=str(candidate),
            snapshot_commit=snap.get("snapshot_commit"),
            planned_at=snap.get("planned_at"),
            reason="repo_not_found",
        )
    return candidate.resolve()


def _resolve_member_target(catalog: dict[str, Any], raw_target: str) -> tuple[str, str] | None:
    """Resolve ``Class.attr`` or ``path::variable::Class.attr`` to ``(owner_class_id, member_name)``.

    Enables single-hop live AST slicing for class attributes (such as ``Flask.default_config``)
    even when the underlying code graph only indexed the enclosing ``class Flask`` node.
    """
    term = raw_target.strip().strip("`").strip()
    if not term:
        return None
    if "::" in term:
        parts = term.split("::")
        if len(parts) >= 3 and "." in parts[2]:
            rel, _, scope = parts[0], parts[1], parts[2]
            owner_cls, member = scope.rsplit(".", 1)
            for candidate_kind in ("class", "interface", "type"):
                owner_id = f"{rel}::{candidate_kind}::{owner_cls}"
                for owner in (owner_id, f"{owner_id}::s0"):  # a long class is cut into segments
                    if owner in catalog.get("symbols", {}):
                        return owner, member
            if rel in catalog.get("files", {}):
                return rel, scope
        return None
    if "." in term:
        owner_name, member = term.rsplit(".", 1)
        if owner_name and member:
            try:
                owner_id = resolve_name(catalog, owner_name)
            except SemanticError:
                owner_id = None
            if owner_id and owner_id in catalog.get("symbols", {}):
                return owner_id, member
    return None


def catalog_symbols(catalog: dict) -> dict[str, dict]:
    """Resolve the current catalog's public search view.

    Inventory IDs retain their names/facts. The semantic index supplies their
    disposition and primary page; synthetic units are also first-class query
    targets.
    """
    records = {key: dict(row) for key, row in (catalog.get("symbols") or {}).items()}
    for uid, unit in (catalog.get("units") or {}).items():
        record = {**records.get(uid, {}), **unit}
        record.setdefault("name", (catalog.get("short_names") or {}).get(uid, uid))
        paths = sorted({row["path"] for row in unit.get("ranges") or [] if row.get("path")})
        record.setdefault("files", paths)
        if len(paths) == 1:
            record.setdefault("file", paths[0])
        records[uid] = record
    for sid, resolution in catalog["symbol_index"].items():
        records[sid] = {**records.get(sid, {}),
                        **(catalog.get("dispositions") or {}).get(sid, {}),
                        **resolution}
    for sid, record in records.items():
        target = record.get("unit") or (sid if sid in (catalog.get("units") or {}) else None)
        detail = (catalog.get("units") or {}).get(target)
        if detail is not None:
            records[sid] = {**detail, **record, "id": sid,
                            "unit_id": target, "unit_ranges": detail.get("ranges", [])}
        else:
            record.setdefault("explain", record.get("reason", ""))
            for field in ("signatures", "relations", "reverse_relations", "outgoing", "incoming"):
                record.setdefault(field, [])
    edge_table = catalog.get("edges") or {}
    for sid, record in records.items():
        record["display_name"] = (catalog.get("short_names") or {}).get(sid, record.get("name", sid))
        for direction in ("outgoing", "incoming"):
            record[direction] = [edge_table[e] if isinstance(e, str) else e
                                 for e in record.get(direction) or []]
    return records


def read_catalog_text(run_dir: Path) -> str:
    """``catalog.json``, or the ``catalog.json.gz`` that published examples ship instead."""
    path = run_dir / "catalog.json"
    if not path.is_file() and (run_dir / "catalog.json.gz").is_file():
        import gzip

        return gzip.decompress((run_dir / "catalog.json.gz").read_bytes()).decode("utf-8")
    if not path.is_file():
        raise FileNotFoundError(f"no catalog.json in {run_dir}: give the directory that holds "
                                "catalog.json (a run directory or a published example)")
    return path.read_text(encoding="utf-8")


def query_catalog(run_dir: Path) -> dict[str, Any]:
    catalog = json.loads(read_catalog_text(run_dir))
    if "symbol_index" not in catalog:
        raise SemanticError(RUN_VERSION_ERROR)
    catalog["symbols"] = catalog_symbols(catalog)
    return catalog


def stale(run_dir: Path, repo: Path | None = None) -> dict[str, Any]:
    """Which files, symbols, units and pages of a run no longer match the source; no model call.

    Uses ``cbe.delta`` triple-hash comparison (``sig_hash``, ``norm_body_hash``,
    ``out_calls_hash``) plus Git/content move reconciliation so modifying one
    function marks ONLY that function stale rather than the whole file, and
    file moves are reported as ``moved_symbols`` instead of destructive churn.

    ``possibly_affected`` lists the direct users of what changed, from the run's frozen graph
    (``cbe.impact``). It is for the reader: it adds nothing to ``stale_units`` and does not make a map stale.
    """
    from cbe.batching import source_paths
    from cbe.delta import compute_source_delta
    from cbe.host_run import HostRunError, _drift, state_dir
    from cbe.records import frozen_sources

    state_path = state_dir(run_dir) / "state.json"
    if not state_path.is_file():
        raise HostRunError(f"no run state at {state_path}; cbe stale needs the run directory "
                           "of a generation (published examples do not carry one)")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    root = (repo or Path(state["repo"])).resolve()
    planned = {row["path"] for row in state["files"]}
    drifted = _drift({**state, "repo": str(root)})
    removed = sorted(path for path in drifted if not (root / path).is_file())
    changed = sorted(set(drifted) - set(removed))
    added = sorted(rel for rel in (path.relative_to(root).as_posix() for path in source_paths(root, state.get("exclude") or ()))
                   if rel not in planned)
    catalog = json.loads(read_catalog_text(run_dir))

    # Build symbol-level delta over changed/removed/added files
    old_sources: dict[str, str] = {}
    new_sources: dict[str, str] = {}
    context_path, frozen_context = run_dir / "context.json", {}
    if context_path.is_file() and (changed or removed or added):
        try:
            frozen_context = json.loads(context_path.read_text(encoding="utf-8"))
            frozen = frozen_sources(frozen_context)
        except Exception:
            frozen = {}
        for rel in changed + removed:
            if rel in frozen:
                old_sources[rel] = frozen[rel]
        for rel in changed + added:
            full = root / rel
            if full.is_file():
                try:
                    new_sources[rel] = full.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    pass

    delta_report = compute_source_delta(old_sources, new_sources, repo_root=root) if (old_sources or new_sources) else None

    if delta_report is not None:
        dirty_set = set(delta_report.dirty_keys) | set(delta_report.removed)
        moved_old_keys = {m.old_key for m in delta_report.moved}
        # Only fall back to file-level matching for files with no parsed declarations
        parsed_files = {
            k.split("::", 1)[0]
            for k in (set(delta_report.unchanged) | set(delta_report.dirty_keys) | set(delta_report.removed) | moved_old_keys)
            if "::" in k
        }
        fallback_files = (set(changed) | set(removed)) - parsed_files

        # Map symbol_index entries (e.g. merged overload IDs) back to their owning unit
        unit_extra_keys: dict[str, set[str]] = {}
        for sid, res in (catalog.get("symbol_index") or {}).items():
            owner = res.get("unit") if isinstance(res, dict) else None
            if owner:
                unit_extra_keys.setdefault(str(owner), set()).add(str(sid))

        units: list[str] = []
        for uid, unit in (catalog.get("units") or {}).items():
            raw_keys = {uid} | {str(m) for m in (unit.get("members") or [])} | unit_extra_keys.get(uid, set())
            # Strip section split suffixes (e.g. `src/flask/app.py::class::Flask::s0` -> `src/flask/app.py::class::Flask`)
            # so delta canonical keys map back to sliced multi-section units accurately.
            unit_keys = set(raw_keys)
            for k in raw_keys:
                base_k = re.sub(r"::s\d+$", "", k)
                if base_k != k:
                    unit_keys.add(base_k)
            unit_paths = {row.get("path") for row in (unit.get("ranges") or []) if row.get("path")}
            if unit_keys & dirty_set:
                units.append(uid)
            elif unit_paths & fallback_files:
                units.append(uid)
        units.sort()
        moved_payload = [m.to_dict() for m in delta_report.moved]
        delta_payload = delta_report.to_dict()
        # A file whose only edit was comments / blank lines / unrelated imports
        # produces 0 dirty symbols; keep fresh=True if no dirty/added/removed symbols exist.
        effective_changed = sorted((set(delta_report.dirty_files) & set(changed)) | (set(changed) - parsed_files))
        is_fresh = not (units or removed or added or delta_report.dirty_keys or delta_report.removed)
    else:
        affected = set(changed) | set(removed)
        units = sorted(uid for uid, unit in (catalog.get("units") or {}).items()
                       if any(row.get("path") in affected for row in unit.get("ranges") or []))
        moved_payload = []
        delta_payload = None
        effective_changed = changed
        is_fresh = not (changed or removed or added)

    pages = sorted({catalog["units"][uid]["page"] for uid in units if catalog["units"][uid].get("page")})
    graph = frozen_context.get("graph")
    return {
        "fresh": is_fresh,
        "repo": str(root),
        "snapshot": {"planned_at": state.get("created_at"), "files": len(planned)},
        "judged_by": "symbol triple-hash delta (sig_hash, norm_body_hash, out_calls_hash) with Git move reconciliation",
        "changed_files": effective_changed,
        "removed_files": removed,
        "new_files": added,
        "stale_units": units,
        "stale_pages": pages,
        "moved_symbols": moved_payload,
        "new_symbols": [key for key in (delta_report.added if delta_report is not None else ())
                        if "::" in key and "::module::" not in key],
        "possibly_affected": impact.users_of_changed(frozen_context, catalog, delta_payload, old_sources, new_sources)
                             if graph and delta_payload else [],
        "users_known": bool(graph) or not frozen_context,
        **({"delta": delta_payload} if delta_payload is not None else {}),
    }


#: New symbols ``cbe stale`` prints; a new large file alone can bring hundreds.
STALE_NEW_SHOWN = 40


def stale_text(report: dict[str, Any]) -> str:
    snapshot = report["snapshot"]
    lines = [f"map: planned {snapshot['planned_at']} from {snapshot['files']} files of {report['repo']}"]
    if report["fresh"]:
        return "\n".join(lines + ["fresh: every planned symbol matches its triple-hash fingerprint and no new source file appeared"]) + "\n"
    lines += [f"files: {len(report['changed_files'])} changed, {len(report['removed_files'])} removed, "
              f"{len(report['new_files'])} new",
              f"units: {len(report['stale_units'])} stale (judged per symbol via triple-hash delta)",
              f"pages: {len(report['stale_pages'])} page(s) describe changed code; trust the source there"]
    if report.get("moved_symbols"):
        lines.append(f"moved: {len(report['moved_symbols'])} symbol(s) reconciled across move/rename")
    new = report.get("new_symbols") or []
    if new:
        lines.append(f"symbols: {len(new)} new, not in the map")
    for label, key, prefix in (("changed", "changed_files", ""), ("removed", "removed_files", ""),
                               ("new", "new_files", ""), ("page", "stale_pages", "docs/"),
                               ("unit", "stale_units", "")):
        lines += [f"{label}: {prefix}{value}" for value in report[key]]
    lines += [f"new symbol: {key}" for key in new[:STALE_NEW_SHOWN]]
    if len(new) > STALE_NEW_SHOWN:
        lines.append(f"({len(new) - STALE_NEW_SHOWN} more new symbols: --json lists them all)")
    lines += impact.lines(report)
    return "\n".join(lines) + "\n"


def format_ranges(ranges: list[dict]) -> str:
    """Compact, unambiguous source coordinates for agent-facing text."""
    return ", ".join(f"{row['path']}:L{start}-L{end}"
                     for row in ranges for start, end in row.get("lines", []))


#: How much a match in each field says about relevance. Name and ID hits are what a reader looks
#: for; a hit only in a neighbour's edge list (``incoming``, ``outgoing``) is the weakest evidence.
FIND_WEIGHTS = {"name": 10.0, "display_name": 10.0, "id": 8.0, "file": 6.0, "files": 6.0, "signature": 5.0,
                "signatures": 5.0, "summary": 4.0, "explain": 3.0, "facts": 3.0}
FIND_NEIGHBOUR_FIELDS = {"outgoing", "incoming", "relations", "reverse_relations", "unit_ranges"}
FIND_DEFAULT_LIMIT = 10


def _find_weight(field: str) -> float:
    return FIND_WEIGHTS.get(field, 0.5 if field in FIND_NEIGHBOUR_FIELDS else 1.0)


def _find_candidates(catalog: dict) -> tuple[dict, list[tuple[str, dict, bool]]]:
    """The inventory by symbol ID, and what ``find`` searches: every symbol, then files with facts."""
    inventory = {s["id"]: (path, s) for path, entry in catalog.get("inventory", {}).items()
                 for s in entry.get("symbols", [])}
    candidates = [(sid, record, False) for sid, record in catalog["symbols"].items()]
    candidates += [(path, record, True) for path, record in catalog["files"].items() if record.get("facts")]
    return inventory, candidates


def _locator(catalog: dict, inventory: dict, sid: str, record: dict, is_file: bool,
             matched: list[str]) -> dict[str, Any]:
    """One ``find`` row: ID, name, kind, line ranges and the first sentence (25 words at most)."""
    from cbe.records import summary_sentence

    path, symbol = inventory.get(sid, (record.get("file"), {}))
    ranges = ([{"path": path, "lines": symbol["lines"]}] if symbol.get("lines") else
              record.get("ranges") or [])
    if is_file and not ranges:
        ranges = [{"path": sid, "lines": [[1, max(1, catalog.get("inventory", {}).get(sid, {}).get("nlines", 1))]]}]
    name = record.get("display_name") or record.get("name") or sid
    if "::" in name:
        name = symbol.get("name") or name
    summary = summary_sentence(record) or summary_sentence({"explain": record.get("reason", "")})
    words = summary.split()
    summary = " ".join(words[:25]) + ("…" if len(words) > 25 else "")
    return {"id": sid, "name": name, "kind": symbol.get("kind") or record.get("kind") or
            ("file" if is_file else "symbol"), "location": format_ranges(ranges),
            "summary": summary, "matched_fields": matched}


def _searched(catalog: dict) -> tuple[dict, list[tuple[str, dict, bool]], list[dict[str, str]]]:
    """``_find_candidates`` and the case-folded text of every field of each candidate; made once for a
    catalogue, because one question can search it several times."""
    if "_searched" not in catalog:
        inventory, candidates = _find_candidates(catalog)
        catalog["_searched"] = inventory, candidates, [
            {field: json.dumps(value, ensure_ascii=False).casefold()
             for field, value in ({"facts": record["facts"]} if is_file else {"id": sid, **record}).items()}
            for sid, record, is_file in candidates]
    return catalog["_searched"]


def find_ranked(run_dir: Path, term: str, limit: int = 25, *, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    """Matches for ``term``, best first, with the count before ``limit``.

    The whole term is matched first. When nothing holds it and it has several words, a record
    matches when every word occurs in it (fields may differ). Score: the weight of the best field
    each word hits; an exact name or ID wins outright. A unit shows once: a match whose symbol
    belongs to a unit already listed (another segment of the same class, a member folded into it)
    is folded into it, and so are module-code pieces of one file that share a summary. ``catalog`` is
    the run's catalogue when the caller has read it."""
    catalog = query_catalog(run_dir) if catalog is None else catalog
    inventory, candidates, texts = _searched(catalog)
    needle = term.casefold().strip()
    words = [word for word in re.split(r"\s+", needle) if word]

    def scored(groups: list[str]) -> list[tuple[float, int, list[str]]]:
        hits = []
        for order, fields in enumerate(texts):
            score, matched = 0.0, []
            for word in groups:
                found = [field for field, text in fields.items() if word in text]
                if not found:
                    break
                score += max(_find_weight(field) for field in found)
                matched += [field for field in found if field not in matched]
            else:
                hits.append((score, order, matched))
        return hits

    hits = scored([needle]) if needle else []
    if not hits and len(words) > 1:
        hits = scored(words)
    results = []
    for score, order, matched in hits:
        sid, record, is_file = candidates[order]
        row = _locator(catalog, inventory, sid, record, is_file, matched)
        display = str(catalog["symbols"].get(sid, {}).get("display_name", "")).casefold()
        if needle and needle in {sid.casefold(), str(row["name"]).casefold(), display}:
            score += 100.0
        if "residual" in str(row["kind"]):
            score -= 1.0
        if is_test_path(sid.split("::", 1)[0]):
            score -= 2.0  # test code ranks just below the code it tests (readers ask about behaviour)
        results.append(((-score, order), row))
    results.sort(key=lambda row: row[0])
    rows, folded, seen, units_seen = [], 0, set(), set()
    for _, row in results:
        unit = (catalog["symbols"].get(row["id"]) or {}).get("unit") or row["id"]
        if unit in units_seen:
            folded += 1
            continue
        units_seen.add(unit)
        if "residual" in str(row["kind"]):
            key = (row["location"].split(":L", 1)[0], row["summary"])
            if key in seen:
                folded += 1
                continue
            seen.add(key)
        rows.append(row)
    return {"results": rows[:max(limit, 0)], "total": len(rows), "folded": folded}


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


def likely(rows: list[dict], count: int = 3) -> list[dict]:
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


def find(run_dir: Path, term: str, limit: int = 25) -> list[dict[str, Any]]:
    """The matches for ``term``, the likeliest first (``ranked``); detailed evidence stays behind query."""
    return ranked(run_dir, term, limit)["results"]


def no_match_text(run_dir: Path, term: str) -> str:
    """What ``cbe find`` says on stderr when nothing holds the term."""
    return (f'cbe: nothing in the map holds "{term}". Try one word of it, an identifier or a file name: '
            f"cbe find --run-dir {run_dir} WORD. Code newer than the map: cbe stale --run-dir {run_dir}")


def find_text(results: list[dict]) -> str:
    return "".join(f"{r['name']} | {r['id']} | {r['kind']} | {r['location']} | "
                   f"{r['summary']} | match: {','.join(r['matched_fields'])}\n"
                   for r in results)


def _short_location(row: dict) -> str:
    """``L26-L52`` when the ID already names the one file; the full coordinates otherwise."""
    location = row["location"]
    path = row["id"].split("::", 1)[0]
    if "::" in row["id"] and location.startswith(path + ":L") and ", " not in location:
        return location[len(path) + 1:]
    return location


#: IDs printed when many symbols share a name, and matches named beside the one that words chose.
NAMESAKES, ALSO = 12, 5


def _by_words(run_dir: Path, words: str, catalog: dict[str, Any]) -> tuple[str | None, list[dict[str, str]]]:
    """The likeliest entry for several words, and the next few."""
    rows = ranked(run_dir, words, 25, catalog)["results"]
    if not rows:
        return None, []
    first = (likely(rows, 1) or rows)[0]
    return first["id"], [{"id": row["id"], "location": _short_location(row)} for row in rows if row is not first][:ALSO]


def resolve_name(catalog: dict[str, Any], name: str) -> str | None:
    """The one ID a name copied from a page stands for; None when it is no page name.

    Tried in order: a group unit's name without its ``grp:`` prefix; a unit heading or
    anchor as the page prints it; a symbol name. A step that matches several IDs raises
    with all of them: the caller picks, the program does not guess."""
    term = name.strip().strip("`").strip()
    if not term:
        return None
    units, names = catalog.get("units", {}), catalog.get("short_names", {})
    anchor = term.lstrip("#")
    raw_sym_matches = sorted(
        sid for sid, record in catalog["symbols"].items()
        if term in {record.get("name"), record.get("display_name"),
                    sid.split("::")[2] if sid.count("::") >= 2 else None}
    )
    # Collapse chunk segments (``...::s0``, ``...::s1``) belonging to the same canonical symbol
    # so a multi-segment class like ``Flask`` resolves unambiguously instead of colliding with itself.
    if len(raw_sym_matches) > 1:
        grouped_by_base: dict[str, list[str]] = {}
        for sid in raw_sym_matches:
            parts = sid.split("::")
            base = "::".join(parts[:-1]) if (len(parts) >= 4 and parts[-1].startswith("s") and parts[-1][1:].isdigit()) else sid
            grouped_by_base.setdefault(base, []).append(sid)
        if len(grouped_by_base) == 1:
            base_key, group_sids = next(iter(grouped_by_base.items()))
            raw_sym_matches = [base_key] if base_key in group_sids else [group_sids[0]]

    steps = [
        [f"grp:{term}"] if f"grp:{term}" in catalog["symbols"] else [],
        sorted(uid for uid, unit in units.items()
               if names.get(uid) == term or (unit.get("anchor") or "").lstrip("#") == anchor),
        sorted(nid for nid, node in (catalog.get("nodes") or {}).items()
               if term in {nid, node.get("title")}),
        raw_sym_matches,
    ]
    for ids in steps:
        if len(ids) == 1:
            return ids[0]
        if ids:
            shown = sorted(ids, key=lambda sid: is_test_path(sid.split("::", 1)[0]))[:NAMESAKES]
            more = [f"… {len(ids) - len(shown)} more: cbe find {name} --limit {len(ids)}"] if len(ids) > len(shown) else []
            raise SemanticError(f"{name} matches {len(ids)} IDs; query one of them:\n" + "\n".join(shown + more))
    return None


def _slice_record_live(
    live_repo: Path,
    symbol_id: str,
    record: dict[str, Any],
    *,
    member_name: str | None = None,
    context_lines: int = 0,
    snap: dict[str, Any] | None = None,
    inventory: dict[str, Any] | None = None,
) -> list[LiveSlice]:
    """Slice live workspace source for ``record`` (supports class attributes, declarations, files).

    ``inventory`` is the catalogue's per-file inventory: its SHA-256 tells whether the live
    file is the one the map was made from, and its symbol lines give a segment's origin."""
    snap = snap or {}
    inventory = inventory or {}
    ranges = record.get("ranges") or []
    slices: list[LiveSlice] = []
    if not ranges:
        if record.get("file"):
            ranges = [{"path": record["file"], "lines": []}]
        elif "::" in symbol_id:
            ranges = [{"path": symbol_id.split("::", 1)[0], "lines": []}]
        else:
            return []

    # When querying a specific class attribute (e.g. Flask.default_config), slice ONLY that member
    if member_name:
        first_path = ranges[0]["path"]
        owner_sym = record.get("display_name") or record.get("name") or symbol_id
        if "::" in str(owner_sym):
            parts = str(owner_sym).split("::")
            owner_sym = parts[2] if len(parts) >= 3 else owner_sym
        target_member = member_name.rsplit(".", 1)[-1] if "." in member_name else member_name
        target_owner = member_name.rsplit(".", 1)[0] if "." in member_name else str(owner_sym)
        live = live_slice.slice_live_source(
            live_repo,
            first_path,
            canonical_key=None,
            symbol_name=f"{target_owner}.{target_member}" if target_owner else target_member,
            member_name=target_member,
            fallback_lines=None,
            context_lines=context_lines,
            snapshot_commit=snap.get("snapshot_commit"),
            planned_at=snap.get("planned_at"),
        )
        return [live]

    # Regular symbol, group unit, or file query
    is_file_query = "::" not in symbol_id and not symbol_id.startswith("grp:") and "units" in record
    for row in ranges:
        rel_path = row["path"]
        raw_lines = [(int(a), int(b)) for a, b in (row.get("lines") or [])]
        if is_file_query:  # --whole-file: the live file as it is now, however long
            live = live_slice.slice_live_source(
                live_repo,
                rel_path,
                fallback_lines=None,
                context_lines=context_lines,
                snapshot_commit=snap.get("snapshot_commit"),
                planned_at=snap.get("planned_at"),
            )
            slices.append(live)
        elif symbol_id.startswith("grp:"):
            # Group unit may cover multiple members or multiple line ranges
            if raw_lines:
                for start_line, end_line in raw_lines:
                    slices.append(live_slice.slice_live_source(
                        live_repo,
                        rel_path,
                        fallback_lines=[(start_line, end_line)],
                        context_lines=context_lines,
                        snapshot_commit=snap.get("snapshot_commit"),
                        planned_at=snap.get("planned_at"),
                    ))
            else:
                slices.append(live_slice.slice_live_source(
                    live_repo,
                    rel_path,
                    context_lines=context_lines,
                    snapshot_commit=snap.get("snapshot_commit"),
                    planned_at=snap.get("planned_at"),
                ))
        else:
            entry = inventory.get(rel_path) or {}
            origin = None
            if live_slice.SEGMENT_SUFFIX.search(symbol_id):
                base = live_slice.SEGMENT_SUFFIX.sub("", symbol_id)
                starts = [int(lines[0][0]) for sym in entry.get("symbols") or []
                          if live_slice.SEGMENT_SUFFIX.sub("", str(sym.get("id", ""))) == base
                          for lines in [sym.get("lines") or []] if lines]
                origin = min(starts) if starts else None
            # One slice per recorded span (3.3.0 printed each span, not the gap between them);
            # a changed file can resolve several spans to one declaration, printed once.
            for span in [[span] for span in _merged_spans(raw_lines)] or [[]]:
                live = live_slice.slice_live_source(
                    live_repo,
                    rel_path,
                    canonical_key=symbol_id,
                    symbol_name=record.get("display_name") or record.get("name"),
                    fallback_lines=span or None,
                    context_lines=context_lines,
                    snapshot_commit=snap.get("snapshot_commit"),
                    planned_at=snap.get("planned_at"),
                    recorded_sha256=entry.get("sha256"),
                    segment_origin=origin,
                )
                if not any((s.rel_path, s.start_line, s.end_line) == (live.rel_path, live.start_line, live.end_line)
                           for s in slices):
                    slices.append(live)
    return slices


def _merged_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sorted spans with overlapping or adjacent ones joined."""
    merged: list[list[int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged]


def query(
    run_dir: Path,
    symbol_id: str,
    edges: str | None = None,
    *,
    repo: Path | None = None,
    docs_only: bool = False,
    context_lines: int = 0,
    whole_file: bool = False,
    catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Single-hop closed-loop query: explanation + live workspace source slice + fact check + 1-hop neighbors.

    Pass ``repo`` to slice live workspace source (or omit to use the run's recorded repo).
    Pass ``docs_only=True`` to inspect explanations without touching the workspace.
    A file ID lists the file's units and symbols with their lines; its whole text is read
    only with ``whole_file=True``.
    NEVER silently falls back to frozen ``context.json`` source text: missing/inaccessible
    repo or source files raise ``SourceUnavailableError``. ``catalog`` is the run's catalogue when the
    caller has read it.
    """
    if edges is not None and edges != "all" and (
            not edges or set(edges.split(",")) - {"import", "call", "cfg", "dataflow"}):
        raise SemanticError("--edges must be all or comma-separated import,call,cfg,dataflow")
    catalog = query_catalog(run_dir) if catalog is None else catalog
    snap = snapshot_metadata(run_dir, catalog)
    asked = symbol_id
    member_name: str | None = None
    also: list[dict[str, str]] = []

    if not any(symbol_id in catalog.get(table, {}) for table in ("nodes", "symbols", "files")):
        resolved = resolve_name(catalog, symbol_id)
        if resolved is not None:
            symbol_id = resolved
        else:
            member_hit = _resolve_member_target(catalog, symbol_id)
            if member_hit is not None:
                symbol_id, member_name = member_hit
            elif len(symbol_id.split()) > 1:
                best, also = _by_words(run_dir, symbol_id, catalog)
                symbol_id = best or symbol_id

    table = catalog.get("edges") or {}
    if symbol_id in catalog.get("nodes", {}):
        if not docs_only and repo is not None:
            _resolve_live_repo(run_dir, repo, snap)
        return {"id": symbol_id, "name": catalog["nodes"][symbol_id]["title"],
                **catalog["nodes"][symbol_id],
                "dependencies": [e for e in catalog.get("node_dependencies", []) if e["from"] == symbol_id],
                "depended_on_by": [e for e in catalog.get("node_dependencies", []) if e["to"] == symbol_id],
                "snapshot_meta": {**snap, "mode": "docs_only" if docs_only else "node"}}
    if symbol_id in catalog["symbols"]:
        record = {"id": symbol_id, **catalog["symbols"][symbol_id]}
        for direction in ("outgoing", "incoming"):
            record[direction] = [table[e] if isinstance(e, str) else e
                                 for e in record.get(direction) or []]
    elif symbol_id in catalog["files"]:
        def listing(uid, row):
            return {"id": uid, "name": catalog.get("short_names", {}).get(uid, row.get("name", uid)),
                    "ranges": row.get("ranges", []), "summary": row.get("summary", row.get("reason", ""))}
        record = {"id": symbol_id, "ranges": catalog["files"][symbol_id].get("ranges", []),
                  **{key: catalog["files"][symbol_id][key] for key in ("tokens", "language", "known_empty")
                     if key in catalog["files"][symbol_id]},
                  "units": [listing(uid, u) for uid, u in catalog.get("units", {}).items()
                            if any(r["path"] == symbol_id for r in u.get("ranges") or [])],
                  "symbols": [listing(sid, s) for sid, s in catalog["symbols"].items()
                              if s.get("file") == symbol_id and sid not in catalog.get("units", {})],
                  "facts": catalog["files"][symbol_id].get("facts", {}),
                  "imports": [e for e in table.values() if e.get("kind") == "import"
                              and e.get("path") == symbol_id]}
    else:
        near = [f"  {row['id']}" for row in ranked(run_dir, symbol_id, ALSO, catalog)["results"]]
        raise SemanticError(f"unknown unit, symbol or file: {symbol_id}; "
                            f"first use cbe find --run-dir {run_dir} --term {symbol_id}"
                            + ("\n".join(["\nnearest entries:", *near]) if near else ""))
    _add_tests(catalog, record)
    record.setdefault("name", symbol_id)
    record["display_name"] = catalog.get("short_names", {}).get(symbol_id, record["name"])
    if asked != symbol_id or member_name:
        record["resolved_from"] = asked
    if also:
        record["also_matching"] = also
    if member_name:
        record["member_target"] = asked

    if edges:
        from cbe.records import SourceOwnership, frozen_sources

        context = json.loads((run_dir / "context.json").read_text(encoding="utf-8"))
        graph = context.get("graph") or catalog.get("graph") or {}
        nodes = {n["id"]: n for n in graph.get("nodes") or []}
        ownership = SourceOwnership(frozen_sources(context), context.get("chunks") or [],
                                    catalog["symbols"])
        members = ({symbol_id, *record.get("folded_members", [])}
                   if symbol_id in catalog.get("units", {}) else {symbol_id})
        def matches(edge):
            if symbol_id in catalog["files"]:
                node = nodes.get(edge.get("source"), {})
                owner = nodes.get(node.get("owner"), node)
                return (edge.get("path") or owner.get("path")) == symbol_id
            return ownership.edge_source(edge, nodes) in members
        from cbe.graph import NO_DATAFLOW_MESSAGE, built_without_dataflow

        if built_without_dataflow(graph) and "dataflow" in edges.split(","):
            if edges == "dataflow":
                raise SemanticError(NO_DATAFLOW_MESSAGE)
            record["notice"] = NO_DATAFLOW_MESSAGE
        record["raw_edges"] = [e for e in graph.get("edges") or []
                               if (edges == "all" or e.get("kind") in edges.split(",")) and matches(e)]

    # Single-hop live workspace source slice + verify_facts + query_consumer guidance
    has_source_target = bool(record.get("ranges") or record.get("file") or member_name)
    is_file = symbol_id in catalog["files"] and symbol_id not in catalog["symbols"] and not member_name
    if is_file and not whole_file:
        nlines = (catalog.get("inventory", {}).get(symbol_id) or {}).get("nlines")
        record["source_hint"] = (f"whole file not printed{f' ({nlines} lines)' if nlines else ''}; "
                                 f"cbe source --id ID prints one listed unit; "
                                 f"cbe source --id {symbol_id} --whole-file prints the file")
        has_source_target = False
    is_published_catalog_only = (
        repo is None
        and not snap.get("repo")
        and not (run_dir / "host" / "state.json").is_file()
        and not (run_dir / "context.json").is_file()
    )
    if docs_only or is_published_catalog_only:
        mode_label = "docs_only" if docs_only else "published_catalog_docs_only"
        ctx = guidance.build_query_context(
            record,
            live_slices=[],
            fact_check=None,
            snapshot_meta={**snap, "mode": mode_label},
        )
        record["snapshot_meta"] = ctx["snapshot_meta"]
        record["neighbors"] = ctx["neighbors"]
        record["consumer_context"] = ctx
        return record

    if has_source_target or (repo is not None and not is_file):
        live_repo = _resolve_live_repo(run_dir, repo, snap)
        slices = _slice_record_live(
            live_repo,
            symbol_id,
            record,
            member_name=member_name,
            context_lines=context_lines,
            snap=snap,
            inventory=catalog.get("inventory") or {},
        )
        slice_dicts = [s.to_dict() for s in slices]
        fact_dict: dict[str, Any] | None = None
        if slices:
            combined_live = "\n\n".join(s.text for s in slices)
            lang = slices[0].language
            explain_text = str(record.get("explain") or record.get("summary") or "")
            fact_check_source = "unit"
            if not explain_text:
                dotted_candidates = [
                    member_name,
                    symbol_id.split("::")[2] if symbol_id.count("::") >= 2 else None,
                    str(record.get("display_name") or ""),
                    asked,
                ]
                owner_cls = next(
                    (c.rsplit(".", 1)[0] for c in dotted_candidates if isinstance(c, str) and "." in c),
                    None,
                )
                if owner_cls:
                    rel_p = slices[0].rel_path
                    exact_cls = f"{rel_p}::class::{owner_cls}"
                    prefix_cls = f"{exact_cls}::"
                    for cand_sid, cand_rec in (catalog.get("symbols") or {}).items():
                        if (
                            (cand_sid == exact_cls or cand_sid.startswith(prefix_cls))
                            and (cand_rec.get("explain") or cand_rec.get("summary"))
                        ):
                            explain_text = str(cand_rec.get("explain") or cand_rec.get("summary") or "")
                            fact_check_source = f"enclosing_class:{cand_sid}"
                            break
            if explain_text and lang != "unknown":
                from cbe import grounding as _grounding

                rnames = _grounding.repo_names(
                    row.get("name", "") for row in (catalog.get("symbols") or {}).values()
                )
                fact_res = verify_facts.verify_explanation_facts(
                    explain_text, combined_live, lang, repo_names=rnames
                )
                fact_dict = fact_res.to_dict()
                if fact_check_source != "unit":
                    fact_dict["fact_check_source"] = fact_check_source
        ctx = guidance.build_query_context(
            record,
            live_slices=slice_dicts,
            fact_check=fact_dict,
            snapshot_meta={**snap, "live_repo": str(live_repo), "mode": "live"},
        )
        record["live_source"] = slice_dicts
        record["live_ranges"] = [
            {"path": s.rel_path, "lines": [[s.start_line, s.end_line]]} for s in slices
        ]
        record["fact_check"] = fact_dict
        record["neighbors"] = ctx["neighbors"]
        record["snapshot_meta"] = ctx["snapshot_meta"]
        record["consumer_context"] = ctx
    return record


def _add_tests(catalog: dict[str, Any], record: dict[str, Any]) -> None:
    """``tested_by``: the tests that reach this symbol, or any symbol of this unit or file.
    ``tests``: for test code, the symbols it reaches."""
    index = catalog.get("tested_by") or {}
    own = {record["id"], *(record.get("folded_members") or []), *(row["id"] for row in record.get("symbols") or []),
           *(row["id"] for row in record.get("units") or [])}
    covering = {row["test"]: row["by"] for sid in sorted(own) for row in reversed(index.get(sid) or [])}
    if covering:
        record["tested_by"] = [{"test": test, "by": by} for test, by in sorted(covering.items())]
    reaches = [{"id": sid, "by": row["by"]} for sid, rows in index.items() for row in rows if row["test"] in own]
    if reaches:
        record["tests"] = reaches


def node_units_text(run_dir: Path, node: str, depth: int | None = None) -> str:
    """Every unit explanation of one tree node and the nodes below it, in the pages' format.

    ``node`` is a node ID or a name ``query`` resolves; ``depth`` limits how many levels
    below it are printed (0 is the node alone). No model call."""
    from cbe import docs

    catalog = query_catalog(run_dir)
    nid = node if node in catalog["nodes"] else resolve_name(catalog, node)
    if nid not in catalog["nodes"]:
        raise SemanticError(f"{node} is not a tree node; --units takes a node ID, for example one "
                            f"in a page's Children list or from cbe find --run-dir {run_dir} --term {node}")
    return docs.subtree_text(catalog, nid, depth)


def link_check(edges: list[dict]) -> tuple[str | None, set[str]]:
    """What a reader is told about how the uses in ``edges`` were found, and the IDs of those to mark with ``?``:
    the exceptions among links that were checked by type. A map made before 4.6 does not say."""
    from cbe.records import edge_use

    states = {edge["id"]: edge["verification"] for edge in edges
              if edge.get("verification") and edge_use(edge) in {"call", "type"}}
    if "typed" not in states.values():
        return ("links: by name and imports, not checked by type" if states else None), set()
    doubtful = {eid for eid, state in states.items() if state != "typed"}
    return "links: checked by type" + (", except those marked ?" if doubtful else ""), doubtful


#: The heading over each kind of edge in ``query --full``, by direction.
EDGE_HEADINGS = {("incoming", "call"): "called from", ("incoming", "type"): "used as type/base or value in",
                 ("outgoing", "call"): "calls", ("outgoing", "type"): "uses type/base or value"}


def _edge_rows(record: dict, doubtful: set[str]) -> list[str]:
    """One line for each edge with all its lines of source: calls, then types and bases, then the others."""
    from cbe.records import edge_lines, edge_use

    rows = []
    for direction in ("outgoing", "incoming", "imports", "raw_edges"):
        endpoint, uses = "source" if direction == "incoming" else "target", {}
        for edge in record.get(direction) or []:
            uses.setdefault(edge_use(edge), []).append(edge)
        for use in sorted(uses, key=lambda use: ("call", "type").index(use) if use in ("call", "type") else 2):
            edges = uses[use]
            if heading := EDGE_HEADINGS.get((direction, use)):
                places = sum(len(edge_lines(edge)) or 1 for edge in edges)
                rows.append(f"{heading}: {places} place(s), {len(edges)} link(s)")
            rows += [f"{direction}: {edge.get('kind')} {edge.get(endpoint + '_name', edge.get(endpoint))} "
                     f"{edge.get(endpoint + '_symbol') or edge.get(endpoint)} [{edge.get('status', 'structural')}]"
                     f"{' ?' if edge['id'] in doubtful else ''} {edge.get('path', '')}:"
                     f"{','.join(f'L{line}' for line in edge_lines(edge)) or 'L'} id={edge['id']}" for edge in edges]
    return rows


def also_lines(record: dict) -> list[str]:
    """The other entries the words of a query match, for a reader who meant one of those."""
    return [f"also matching: {row['id']} | {row['location']}" for row in record.get("also_matching") or []]


def query_text(record: dict) -> str:
    """Agent view: prose once, one line per relation or graph edge."""
    from cbe.records import summary_and_remainder

    summary, remainder = summary_and_remainder(record)
    lines = [f"resolved: {record['resolved_from']} -> {record['id']}"] if record.get("resolved_from") else []
    lines.append(f"{record.get('display_name', record['name'])}  {record['id']}")
    if record.get("ungrounded"):
        lines.append(f"check: names {', '.join(record['ungrounded'])}, not found in this unit's source")
    for field in ("dependencies", "depended_on_by", "signature", "signatures", "ranges", "summary", "explain", "extras",
                  "uncertainties", "relations", "reverse_relations", "piece_of", "siblings", "pieces", "folded_members",
                  "internal_edge_counts", "facts", "units", "symbols", "notice", "source_hint"):
        value = record.get(field)
        if not value or (field == "summary" and remainder != (record.get("explain") or "").strip()):
            continue
        if field == "signatures" and len(value) == 1 and value[0]["signature"] == record.get("signature"):
            continue
        if field == "ranges":
            lines.append(f"ranges: {format_ranges(value)}")
        elif field in {"units", "symbols"}:
            lines.extend(f"{field}: {row['name']} | {row['id']} | {format_ranges(row['ranges'])} | {row['summary']}"
                         for row in value)
        elif isinstance(value, list):
            lines.extend(f"{field}: {json.dumps(row, ensure_ascii=False)}" for row in value)
        else:
            lines.append(f"{field}: {value}")
    lines += [f"tested_by: {row['test']} [{row['by']}]" for row in record.get("tested_by") or []]
    lines += [f"tests: {row['id']} [{row['by']}]" for row in record.get("tests") or []]
    checked, doubtful = link_check([*(record.get("outgoing") or []), *(record.get("incoming") or [])])
    lines += _edge_rows(record, doubtful) + ([checked] if checked else [])
    fact_check = record.get("fact_check")
    if isinstance(fact_check, dict) and fact_check.get("drifted_facts"):
        for drift in fact_check["drifted_facts"]:
            lines.append(f"fact_drift: {drift.get('reason')}")
    lines += also_lines(record)
    live_slices = record.get("live_source") or []
    if live_slices:
        lines.append("live_source:")
        for item in live_slices:
            lines.append(item.get("numbered_text") or "")
    return "\n".join(lines) + "\n"


def source(run_dir: Path, object_id: str, context: int = 0, *, repo: Path | None = None,
           whole_file: bool = False, catalog: dict[str, Any] | None = None) -> str:
    """Return numbered live workspace source slices (NEVER falls back to frozen ``context.json``).

    A file ID prints the file's units with their lines, not the file; ``whole_file`` prints
    the file. A file with one unit or symbol in the map prints that one; a file with none
    prints whole: there is nothing to list. The live file must exist in every case."""
    if context < 0:
        raise SemanticError("--context must be nonnegative")
    catalog = query_catalog(run_dir) if catalog is None else catalog
    snap = snapshot_metadata(run_dir, catalog)
    live_repo = _resolve_live_repo(run_dir, repo, snap)
    record = query(run_dir, object_id, repo=live_repo, docs_only=False, context_lines=context,
                   whole_file=whole_file, catalog=catalog)
    if record.get("source_hint"):
        rows = record.get("units") or record.get("symbols") or []
        if not (live_repo / record["id"]).is_file():
            raise SourceUnavailableError(
                f"live source file not found in workspace: {live_repo / record['id']}",
                repo_root=str(live_repo), rel_path=record["id"],
                snapshot_commit=snap.get("snapshot_commit"), planned_at=snap.get("planned_at"),
                reason="file_not_found")
        if len(rows) == 1:
            return source(run_dir, rows[0]["id"], context, repo=live_repo, catalog=catalog)
        if rows:
            head = [f"# resolved: {record['resolved_from']} -> {record['id']}"] if record.get("resolved_from") else []
            head.append(f"# {record['id']}: {record['source_hint']}")
            return "\n".join(head + [f"{row['id']} | {format_ranges(row['ranges'])} | {row['summary']}"
                                     for row in rows]) + "\n"
        record = query(run_dir, object_id, repo=live_repo, docs_only=False, context_lines=context,
                       whole_file=True, catalog=catalog)
    live_slices = record.get("live_source") or []
    if not live_slices:
        raise SemanticError(f"no source ranges for: {object_id}")
    output = [f"# resolved: {record['resolved_from']} -> {record['id']}"] if record.get("resolved_from") else []
    for item in live_slices:
        output.append(item["numbered_text"])
    return "\n".join(output) + "\n"


def layer_metrics(run_dir: Path) -> dict:
    """One storage-based token measure.

    Markdown includes page metadata, navigation, signatures and usage examples.
    Catalog JSON includes its preserved copies of prose. Frozen graph evidence
    is reported as UTF-8 JSON bytes, excluded from token ratios.
    These are storage layers, not disjoint semantic content classifications.
    The denominator counts each complete frozen source file exactly once.
    """
    from cbe.records import frozen_sources, summary_and_remainder
    from cbe.token_budget import count_text_tokens, count_section_tokens

    context = json.loads((run_dir / "context.json").read_text(encoding="utf-8"))
    source_tokens = sum(count_text_tokens(text) for text in frozen_sources(context).values())
    semantic = sum(count_text_tokens(path.read_text(encoding="utf-8"))
                   for path in sorted((run_dir / "docs").rglob("*.md")))
    catalog_text = (run_dir / "catalog.json").read_text(encoding="utf-8")
    catalog = json.loads(catalog_text)
    catalog_tokens = count_text_tokens(catalog_text)
    body_lines = set()
    for unit in catalog.get("units", {}).values():
        for field in ("explain", "summary"):
            body_lines.update(line.strip() for line in (unit.get(field) or "").splitlines() if line.strip())
        _, remainder = summary_and_remainder(unit)
        body_lines.update(line.strip() for line in remainder.splitlines() if line.strip())
        for extra in unit.get("extras") or []:
            if isinstance(extra, dict):
                body_lines.update(line.strip() for line in
                                  f"- {extra.get('topic')}: {str(extra.get('note', '')).strip()}".splitlines()
                                  if line.strip())
        for item in unit.get("uncertainties") or []:
            body_lines.update(line.strip() for line in f"- {item}".splitlines() if line.strip())
    breakdown = dict.fromkeys(("model_body", "heading_anchor", "signature_location", "relations",
                               "footer", "index", "node_text"), 0)
    for path in sorted((run_dir / "docs").rglob("*.md")):
        sections = []
        in_units = False
        for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
            stripped = line.strip()
            if stripped.startswith("### "):
                in_units = True
            if path.parent == run_dir / "docs":
                category = "index"
            elif stripped.startswith("### "):
                category = "heading_anchor"
            elif in_units and stripped in body_lines:
                category = "model_body"
            else:
                category = "node_text"
            sections.append((category, line))
        for category, count in count_section_tokens(sections).items():
            breakdown[category] += count
    graph = context.get("graph") or catalog.get("graph")
    graph_bytes = (len(json.dumps(graph, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                   if graph else 0)
    if catalog.get("graph"):
        catalog_tokens = count_text_tokens(json.dumps({**catalog, "graph": None}, ensure_ascii=False, indent=2) + "\n")
    graph_tokens = 0
    deterministic = catalog_tokens
    return {"tokenizer": "o200k_base", "source_tokens": source_tokens,
            "semantic_tokens": semantic, "semantic_breakdown": breakdown,
            "model_body_tokens": breakdown["model_body"],
            "model_body_source_ratio": breakdown["model_body"] / source_tokens if source_tokens else None,
            "published_markdown_source_ratio": semantic / source_tokens if source_tokens else None,
            "page_tokens": semantic,
            "page_source_ratio": semantic / source_tokens if source_tokens else None,
            "deterministic_tokens": deterministic,
            "catalog_tokens": catalog_tokens, "frozen_graph_tokens": graph_tokens,
            "frozen_graph_bytes": graph_bytes,
            "semantic_source_ratio": semantic / source_tokens if source_tokens else None,
            "deterministic_source_ratio": deterministic / source_tokens if source_tokens else None,
            "scope": "Breakdown partitions full Markdown BPE tokens by the first byte's line: model_body "
                     "is published unit explain, summary, extras and uncertainties; heading_anchor is the "
                     "'### name' line of a unit; INDEX and node_text (labels, headings, whitespace) partition "
                     "the rest. signature_location, relations and footer are kept for older runs and are zero "
                     "on 3.0 pages. model_body/source and published_markdown/source use complete frozen files. "
                     "semantic: all published Markdown (node pages + INDEX, including navigation, "
                     "signatures and commands); deterministic: catalog.json as serialized, including "
                     "preserved prose copies and edge references, excluding the graph field; frozen graph "
                     "is excluded from token ratios (frozen_graph_tokens=0), reported separately as frozen_graph_bytes "
                     "using UTF-8 JSON with ensure_ascii=False and compact separators; complete "
                     "graph evidence is expanded only with query --edges; source: complete frozen files counted once; "
                     "context source chunks, host prompts, raw answers and summary.json excluded; layers are "
                     "storage measures, not disjoint content classes"}
