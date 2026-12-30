"""The addresses an earlier run published, and where what they named is now.

``--update`` renders into a new run directory. What the earlier one published is copied into the new
one at plan time (``host/earlier_docs.json``), so every render of the new run can send a reader of an
old address on, and ``verify`` can check that it does, also when the earlier directory is gone.

A page that is gone gets a redirect (``docs/redirects.json``, ``cbe.treename``). A symbol that is explained
on another page than before gets a row in ``docs/symbol_moves.json`` for every page it was on, always with
the page it is on now, and a line on the old page. A page nothing left has no such line."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Collection

from cbe import checks, symbols as inventory, tested, treename

EARLIER = "earlier_docs.json"
SYMBOLS = "symbol_map.json"
MOVES = "symbol_moves.json"
SECTION = "## Moved Symbols"


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def is_update(run_dir: Path) -> bool:
    """Whether a run updates another one; one planned before 4.6 says so in its state only."""
    return (run_dir / "host" / EARLIER).is_file() or bool(_read(run_dir / "host" / "state.json").get("update_from"))


def snapshot(previous: Path) -> dict[str, Any]:
    """What a finished run published, for the run that updates it, and which files and symbols it knew without
    explaining them. A run made before ``docs/symbol_map.json`` is read from its catalog and its pages."""
    from cbe.site.moved import site_pages

    docs, catalog = previous / "docs", _read(previous / "catalog.json")
    symbols = _read(docs / SYMBOLS).get("symbols")
    if symbols is None:
        texts = {f"nodes/{path.name}": path.read_text(encoding="utf-8") for path in (docs / "nodes").glob("*.md")}
        names = {sid: row.get("name") for sid, row in (catalog.get("symbols") or {}).items()}
        symbols = symbol_map(catalog.get("symbol_index") or {}, texts, names, catalog.get("short_names") or {})
    before = _read(previous / "host" / EARLIER)
    files = _read(previous / "host" / "state.json").get("inventory") or {}
    known = {*(catalog.get("symbol_index") or {}), *inventory.inventory_ids(files)}
    # Store only page and anchor changes needed to walk back one publication, not another full map per update.
    history = before.get("page_history") or []
    anchor_history = before.get("anchor_history") or []
    if "symbols" in before:
        older = before["symbols"]
        keys = sorted(older.keys() | symbols.keys())
        history.append({sid: older.get(sid, {}).get("page") for sid in keys
                        if older.get(sid, {}).get("page") != symbols.get(sid, {}).get("page")})
        anchor_history.append({sid: older.get(sid, {}).get("anchor") for sid in keys
                               if older.get(sid, {}).get("anchor") != symbols.get(sid, {}).get("anchor")})
    return {"page_history": history, "anchor_history": anchor_history, "slug_map": _read(docs / "slug_map.json"),
            "redirects": _read(docs / "redirects.json"),
            "symbols": symbols, "unexplained": sorted(known - set(symbols)), "files": sorted(files),
            "moves": _read(docs / MOVES).get("moves") or [],
            "unit_members": _unit_members(symbols, before.get("unit_members") or {}),
            "site": site_pages(previous, before.get("site") or {})}


def _unit_members(symbols: dict[str, dict], before: dict[str, list[str]]) -> dict[str, list[str]]:
    """``{unit: the symbols it explained}`` of a run and, from ``before``, of every run it goes back to. The
    reading site gives each unit an address, so it has to know them also when no Markdown page changed."""
    members = {unit: set(sids) for unit, sids in before.items()}
    for sid, row in symbols.items():
        members.setdefault(row["unit"], set()).add(sid)
    return {unit: sorted(sids) for unit, sids in sorted(members.items())}


def _published(slug_map: dict[str, Any], redirects: dict[str, Any]) -> set[str]:
    """Every page address a run answered at: its pages and its redirects."""
    return {row["page_root"] for row in (slug_map.get("nodes") or {}).values()} | set(redirects.get("redirects") or {})


def before_render(run_dir: Path, current: Collection[str]) -> tuple[dict[str, Any], dict[str, Any], set[str]]:
    """The slug map, the redirects and the page addresses this render must answer for: those of the run
    being updated, then those of an earlier render into this directory. ``current`` names the tree's nodes."""
    kept, docs = _read(run_dir / "host" / EARLIER), run_dir / "docs"
    old_map, old_redirects = kept.get("slug_map") or {}, kept.get("redirects") or {}
    here_map, here_redirects = _read(docs / "slug_map.json"), _read(docs / "redirects.json")
    # The updated run comes first: a render of a half-finished run may have sent a page to INDEX.md.
    nodes = {**(here_map.get("nodes") or {}), **(old_map.get("nodes") or {})}
    redirects = {**(here_redirects.get("redirects") or {}), **(old_redirects.get("redirects") or {})}
    for slug, entry in redirects.items():
        # The page a redirect led to is gone as well: look for the units of that page.
        target = Path(str(entry.get("target_page") or "")).stem
        if target not in current and target in nodes and slug not in nodes:
            nodes[slug] = {"units": nodes[target].get("units") or [], "absorbed": True}
    return ({**here_map, "nodes": nodes}, {**here_redirects, "redirects": redirects},
            _published(old_map, old_redirects) | {path.stem for path in (docs / "nodes").glob("*.md")})


def unchanged_or(new: dict[str, Any], path: Path) -> dict[str, Any]:
    """The redirects on disk when ``new`` says the same but for its stamps, so a second render writes the same file."""
    def said(doc: dict[str, Any]) -> dict[str, Any]:
        return {slug: {**row, "updated_at": None} for slug, row in (doc.get("redirects") or {}).items()}
    here = _read(path)
    return here if here and said(here) == said(new) else new


def check_pages(run_dir: Path, page_texts: dict[str, str]) -> tuple[bool, dict[str, Any]] | None:
    """Whether every page address of the updated run is a page now or one hop from one; ``None`` when
    this run updates none."""
    path = run_dir / "host" / EARLIER
    if not path.is_file():
        return None
    kept = _read(path)
    if not (kept.get("slug_map") or {}).get("nodes"):
        return True, {"skipped": "the earlier run has no docs/slug_map.json, so its page addresses were not checked"}
    live = {name for name, text in page_texts.items() if not treename.is_redirect_stub(text)}
    table = _read(run_dir / "docs" / "redirects.json").get("redirects") or {}
    old = _published(kept["slug_map"], kept.get("redirects") or {})
    lost = sorted(slug for slug in old if f"nodes/{slug}.md" not in live
                  and (table.get(slug) or {}).get("target_page") not in live)
    return not lost, {"pages": len(old), "lost": lost[:12]}


@lru_cache(maxsize=1024)
def page_anchors(text: str) -> dict[str, str]:
    """``{heading: anchor}`` of a Markdown page, as a viewer such as GitHub makes them: lower case, no
    punctuation, a number after an anchor that is taken."""
    anchors: dict[str, str] = {}
    seen: dict[str, int] = {}
    fenced = False
    for line in text.splitlines():
        fenced ^= line.lstrip().startswith("```")
        heading = re.match(r"#{1,6} (.+)", line)
        if heading and not fenced:
            slug = re.sub(r"[^\w\- ]", "", heading[1].strip().lower()).replace(" ", "-")
            count = seen[slug] = seen.get(slug, -1) + 1
            anchors.setdefault(heading[1].strip(), f"{slug}-{count}" if count else slug)
    return anchors


def symbol_map(index: dict[str, dict], texts: dict[str, str], names: dict[str, str],
               headings: dict[str, str]) -> dict[str, dict]:
    """``{symbol id: {name, unit, page, anchor}}`` for every symbol a page explains. ``index`` is the
    catalog's ``symbol_index``, ``headings`` the name each unit is printed under."""
    return {sid: {"name": headings.get(sid) or names.get(sid) or sid, "unit": row["unit"], "page": row["page"],
                  "anchor": page_anchors(texts.get(row["page"], "")).get(f"`{headings.get(row['unit'])}`", "")}
            for sid, row in sorted(index.items()) if row.get("page")}


def live_ids(symbols: dict[str, dict], dispositions: dict[str, dict]) -> set[str]:
    """Named declarations that still need prose if they had it, excluding tests now only indexed."""
    return {sid for sid, row in symbols.items() if inventory.is_named(row["kind"], row["name"])
            and dispositions.get(sid, {}).get("reason") != tested.NOT_EXPLAINED}


def _addresses(kept: dict) -> dict[tuple[str, str, str], dict]:
    """Each published ``(symbol, page, anchor)`` address, including those carried through previous moves."""
    was = {(row["symbol_id"], row["old_page"], row.get("old_anchor") or ""): {
               "old_anchor": row.get("old_anchor") or "", "old_unit": row.get("old_unit") or "", "name": row.get("name") or ""}
           for row in kept.get("moves") or []}
    was |= {(sid, row["page"], row.get("anchor") or ""): {
                "old_anchor": row.get("anchor") or "", "old_unit": row["unit"], "name": row["name"]}
            for sid, row in (kept.get("symbols") or {}).items()}
    return was


def moves(run_dir: Path, now: dict[str, dict], live: set[str]) -> list[dict[str, Any]] | None:
    """One row per symbol and published ``(page, anchor)`` address it no longer occupies, ``None`` when this
    run updates none. A symbol that is gone is kept as ``deleted``: it may come back on another page."""
    path = run_dir / "host" / EARLIER
    if not path.is_file():
        return None
    kept = _read(path)
    was = _addresses(kept)
    rows = []
    for (sid, page, old_anchor), old in sorted(was.items()):
        new = now.get(sid)
        if new is not None and new["page"] == page and (not old_anchor or new["anchor"] == old_anchor):
            continue
        rows.append({"symbol_id": sid, "name": (new or old)["name"], "old_page": page,
                     "old_anchor": old["old_anchor"], "old_unit": old["old_unit"],
                     **({"new_page": new["page"], "new_anchor": new["anchor"], "new_unit": new["unit"]}
                        if new is not None else {"unexplained" if sid in live else "deleted": True})})
    return rows


def moved_section(rows: list[dict[str, Any]], page: str, titles: dict[str, str], otherwise: str = "") -> str:
    """What a page says about the symbols that left it, one line per page they are on now; "" when none did.
    ``otherwise`` is the page its reader is sent to anyway (a redirect)."""
    left = [row for row in rows if row["old_page"] == page and row.get("new_page") and row["new_page"] != otherwise]
    lines: dict[str, dict[str, None]] = {}
    for row in left:
        file = row["new_page"].removeprefix("nodes/")
        lines.setdefault(file, {})[f"[`{row['name']}`]({file}#{row['new_anchor']})"] = None
    return "\n".join(["", SECTION, "", *(f"- To [{titles[file.removesuffix('.md')]}]({file}): " + ", ".join(links)
                                        for file, links in sorted(lines.items()))]) + "\n" if lines else ""


def write_moves(docs_dir: Path, now: dict[str, dict], rows: list[dict[str, Any]] | None) -> None:
    """The map of this run, for the update after it, and the moves when this run is an update itself."""
    for name, value in ((SYMBOLS, {"schema": "cbe-symbol-map/1", "symbols": now}),
                        (MOVES, None if rows is None else {"schema": "cbe-symbol-moves/1", "moves": rows})):
        if value is not None:
            (docs_dir / name).write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _rounds(kept: dict):
    """Yield the most recent publication first. Older plans have just one dated snapshot."""
    pages = {sid: row["page"] for sid, row in kept.get("symbols", {}).items()}
    yield dict(pages)
    for changes in reversed(kept.get("page_history") or []):
        for sid, page in changes.items():
            if page is None:
                pages.pop(sid, None)
            else:
                pages[sid] = page
        yield dict(pages)


def _round_addresses(kept: dict):
    """Yield ``{sid: (page, anchor)}`` most recent publication first; anchor is ``None`` when unrecorded."""
    pages = {sid: row["page"] for sid, row in (kept.get("symbols") or {}).items()}
    anchors = {sid: row.get("anchor") or "" for sid, row in (kept.get("symbols") or {}).items()}
    page_hist = kept.get("page_history") or []
    anc_hist = kept.get("anchor_history") or []
    has_anc = len(anc_hist) == len(page_hist) and (bool(anc_hist) or not page_hist)
    yield {sid: (page, anchors.get(sid, "")) for sid, page in pages.items()}
    for idx in range(len(page_hist) - 1, -1, -1):
        for sid, page in page_hist[idx].items():
            pages.pop(sid, None) if page is None else pages.__setitem__(sid, page)
        if has_anc:
            for sid, anc in anc_hist[idx].items():
                anchors.pop(sid, None) if anc is None else anchors.__setitem__(sid, anc)
        yield {sid: (page, anchors.get(sid, "") if has_anc else None) for sid, page in pages.items()}


def _links(text: str) -> set[tuple[str, str]]:
    """Only links in the final move list count, never an example or a navigation link."""
    section = text.rpartition(f"\n{SECTION}\n")[2]
    return set(re.findall(r"\[`([^\n]*?)`\]\(([^)]+)\)", section))


def check_moves(run_dir: Path, page_texts: dict[str, str], catalog: dict | None = None) -> tuple[bool, dict[str, Any]] | None:
    """Check all published ``(page, anchor)`` addresses against unit headings and the links readers follow."""
    path = run_dir / "host" / EARLIER
    if not path.is_file():
        return None
    kept = _read(path)
    rows = _read(run_dir / "docs" / MOVES).get("moves") or []
    now = _read(run_dir / "docs" / SYMBOLS).get("symbols") or {}
    if catalog is None:
        catalog = _read(run_dir / "catalog.json")
    symbols, index = catalog.get("symbols", {}), catalog.get("symbol_index", {})
    live = live_ids(symbols, index)
    actual = symbol_map(index, page_texts, {sid: row.get("name") for sid, row in symbols.items()},
                        catalog.get("short_names", {}))
    redirects = _read(run_dir / "docs" / "redirects.json").get("redirects") or {}
    links = {page: _links(text) for page, text in page_texts.items() if SECTION in text}
    published = set(_addresses(kept))
    table, broken = {}, {}
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("symbol_id", "old_page")):
            broken["?", "?", ""] = "invalid move"
            continue
        key = row["symbol_id"], row["old_page"], row.get("old_anchor") or ""
        if key in table:
            broken[key] = "duplicate move"
        table[key] = row

    def problem(sid, page, old_anchor):
        row, target = table.get((sid, page, old_anchor)), now.get(sid)
        if not target:
            if sid in live or sid in actual or (row and not row.get("deleted")):
                return "missing explanation"
            return None
        if (target != actual.get(sid) or not target.get("anchor")
                or treename.is_redirect_stub(page_texts.get(target["page"], ""))):
            return "wrong unit heading"
        if row and (row.get("deleted") or row.get("unexplained")):
            return "still present"
        if target["page"] == page and (not old_anchor or target["anchor"] == old_anchor) and not row:
            return None
        if not row:
            return "left without a word"
        if any(row.get("new_" + field) != target[field] for field in ("page", "anchor", "unit")):
            return "wrong move destination"
        text = page_texts.get(page, "")
        if treename.is_redirect_stub(text):
            redirect = redirects.get(Path(page).stem, {})
            if (redirect.get("target_page") == target["page"]
                    and redirect.get("relative_target") == target["page"].removeprefix("nodes/")
                    and text.startswith(treename.render_redirect_stub(Path(page).stem, redirect))):
                return None
        href = target["page"].removeprefix("nodes/") + "#" + target["anchor"]
        if (target["name"], href) not in links.get(page, ()):
            return f"missing link to {href}"
        return None

    for key in sorted(published | table.keys()):
        if why := problem(*key):
            broken[key] = why
    rounds = []
    published_pages = {(sid, page) for sid, page, _ in published}
    broken_pages = {(sid, page) for sid, page, _ in broken}
    for entries in _round_addresses(kept):
        addresses = [(sid, page, anc) for sid, (page, anc) in entries.items() if sid in live]
        reached = 0
        for sid, page, anc in addresses:
            if anc is not None:
                key = (sid, page, anc)
                if key not in published:
                    broken[key] = "missing historical address"
                elif key not in broken:
                    reached += 1
            else:
                if (sid, page) not in published_pages:
                    broken[(sid, page, "")] = "missing historical address"
                elif (sid, page) not in broken_pages:
                    reached += 1
        rounds.append({"checked": len(addresses), "reached": reached})
    errors = [f"{sid}: {page}#{anc}: {why}" if anc and (now.get(sid) or {}).get("page") == page else f"{sid}: {page}: {why}"
              for (sid, page, anc), why in broken.items()]
    return not broken, {"moved": sum(bool(row.get("new_page")) for row in table.values()), "broken": errors[:12],
                        "published_rounds": rounds[::-1], "all_published_old_link_ok": not broken}


def new_declaration(row: dict, known: Collection[str]) -> bool:
    """A named declaration the previous inventory did not contain, in any file."""
    return (row["kind"] not in checks.GAP_KINDS and inventory.is_named(row["kind"], row["name"])
            and not any(sid in known for sid in row["ids"]))


def _required(run_dir: Path, rows: list[dict]) -> dict[str, bool] | None:
    """Map each required row to whether it already had a published address."""
    path = run_dir / "host" / EARLIER
    if not path.is_file():
        return None
    kept = _read(path)
    explained = set(kept.get("symbols") or {})
    # Before 4.6.1 plans did not distinguish an indexed declaration from a new one.
    known = explained | set(kept["unexplained"]) if "unexplained" in kept and "files" in kept else None
    required = {}
    for row in rows:
        if not explained.isdisjoint(row["ids"]) and inventory.is_named(row["kind"], row["name"]):
            required[row["id"]] = True
        elif known is not None and new_declaration(row, known):
            required[row["id"]] = False
    return required


def owed(run_dir: Path, rows: list[dict]) -> list[str] | None:
    """Named symbols explained before and new declarations, including those in new files."""
    required = _required(run_dir, rows)
    return list(required) if required is not None else None


def check_explained(run_dir: Path, rows: list[dict], dispositions: dict[str, dict],
                    flagged: Collection[str]) -> tuple[bool, dict[str, Any]] | None:
    """Only a declaration without a published address may be flagged instead of explained."""
    if (required := _required(run_dir, rows)) is None:
        return None
    now = _read(run_dir / "docs" / SYMBOLS).get("symbols") or {}
    lost = [sid for sid, published in required.items() if (published or sid not in flagged)
            and (sid not in now or dispositions.get(sid, {}).get("how") not in {"unit", "grouped"})]
    return not lost, {"checked": len(rows), "lost": lost[:12]}
