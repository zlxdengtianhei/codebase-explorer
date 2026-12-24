"""The addresses an earlier run published, and where what they named is now.

``--update`` renders into a new run directory. What the earlier one published is copied into the new
one at plan time (``host/earlier_docs.json``), so every render of the new run can send a reader of an
old address on, and ``verify`` can check that it does, also when the earlier directory is gone."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Collection

from cbe import treename

EARLIER = "earlier_docs.json"


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def snapshot(previous: Path) -> dict[str, Any]:
    """What a finished run published, for the run that updates it."""
    docs = previous / "docs"
    return {"slug_map": _read(docs / "slug_map.json"), "redirects": _read(docs / "redirects.json")}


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
