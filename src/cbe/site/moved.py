"""Old addresses of the reading site: where a page or a unit of an earlier site is now.

Only for a run that updates another one (it has ``docs/symbol_moves.json``). A page that is gone stays as a
short page that links to its successor, also in a new folder: the site cuts its pages by a rule of its own, so
the plan of an update writes down which pages the sites of the earlier runs had (``site_pages``). ``moved.js``
on every page takes a reader whose ``#anchor`` is not on the page straight to the page that has it: a unit keeps
its anchor for life, so the search index knows its place. ``moved-symbols.js`` adds the anchors of the units
that are gone, from what each of them explained in any earlier run (``unit_members``) and where that is now:
one place is gone to, and several are listed at the top of the page for the reader to choose. Without JavaScript
the list at the end of a page leads to the symbols that left its Markdown page. Nothing here changes what the
other pages say."""

from __future__ import annotations

import html
import json
from importlib import resources
from pathlib import Path

from cbe import docs
from cbe.catalog_query import read_catalog_text
from cbe.old_addresses import EARLIER, MOVES, _read
from cbe.page_budget import DEFAULT_PAGE_BUDGET
from cbe.site.pages import Pages


def site_pages(run_dir: Path, before: dict) -> dict:
    """``{page_level, pages}``: the pages `cbe site` gives this run, and those in ``before``, the same table of
    the run it updates. Both in a new folder and in one that has kept its page level since the first site."""
    from cbe.site import plan_site, read_text

    try:
        catalog = json.loads(read_catalog_text(run_dir))
        text = read_text(run_dir, catalog, [])
        plans = [plan_site(catalog, text, DEFAULT_PAGE_BUDGET, None)]
        level = before.get("page_level", plans[0].page_level)
        if level != plans[0].page_level:
            plans.append(plan_site(catalog, text, DEFAULT_PAGE_BUDGET, level))
    except (OSError, ValueError, KeyError):  # `cbe site` makes no site of such a run
        return before
    return {"page_level": level, "pages": sorted({*(before.get("pages") or ()), *(nid for plan in plans for nid in plan.pages())})}


def _gone_units(members: dict[str, list[str]], moves: list[dict], pages: Pages) -> tuple[dict[str, str], dict[str, list[dict]]]:
    """Where a reader of a unit that is on no page now finds what it explained: ``{old anchor: href}`` when one unit
    explains all that is left of it, ``{old anchor: [{href, label}, ...]}`` when several do. Every ``href`` is a
    heading this site prints. ``moves`` is all there is to go by in a run without ``host/``."""
    placed, index = pages.placed(), pages.text.symbols
    order = {unit: number for number, unit in enumerate(placed)}
    now = {unit: {(index.get(sid) or {}).get("unit") for sid in sids} for unit, sids in members.items() if unit not in placed}
    for row in moves:
        if row["old_unit"] not in placed:
            now.setdefault(row["old_unit"], set()).add(row.get("new_unit"))
    moved: dict[str, str] = {}
    divided: dict[str, list[dict]] = {}
    for old, units in sorted(now.items()):
        found = sorted((unit for unit in units if unit in placed), key=order.__getitem__)
        if len(found) == 1:
            moved[docs.anchor(old)] = placed[found[0]]
        elif found:
            divided[docs.anchor(old)] = [{"href": placed[unit], "label": pages.name_of(unit)} for unit in found]
    return moved, divided


def add_old_addresses(files: dict[str, str], run_dir: Path, catalog: dict, pages: Pages, earlier: dict | None) -> None:
    table = run_dir / "docs" / MOVES
    if not table.is_file():
        return
    plan, redirects = pages.plan, catalog.get("redirects") or {}
    kept = _read(run_dir / "host" / EARLIER)
    old = {Path(rel).stem for rel in (earlier or {}).get("files") or [] if rel.startswith("pages/")} | set(redirects)
    old |= set((kept.get("site") or {}).get("pages") or ())
    for slug in sorted(old):
        if f"pages/{slug}.html" not in files:
            to = slug if slug in plan.nodes else Path((redirects.get(slug) or {}).get("target_page") or "").stem
            to = to if to in plan.nodes else plan.root
            files[f"pages/{slug}.html"] = pages.shell(
                "Moved", f'<h1>This page moved</h1><p>It is now part of <a id="pf-moved-to" href="{plan.href(to, False)}">'
                         f"{html.escape(plan.label(to))}</a>.</p>", False, None)
    moves = json.loads(table.read_text(encoding="utf-8"))["moves"]
    moved, divided = _gone_units(kept.get("unit_members") or {}, moves, pages)
    left: dict[str, dict[str, None]] = {}
    for row in moves:
        unit, slug = row.get("new_unit"), Path(row["old_page"]).stem
        if unit not in pages.owner:
            continue
        page, was = plan.page_of(pages.owner[unit]), plan.page_of(slug) if slug in plan.nodes else None
        href = (f"pages/{page}.html" if page else "index.html") + f"#{docs.anchor(unit)}"
        if was and was != page and not row["symbol_id"].startswith("grp:"):
            link = href.removeprefix("pages/") if page else f"../{href}"
            left.setdefault(f"pages/{was}.html", {})[f'<li><a href="{link}"><code>{html.escape(row["name"])}</code></a></li>'] = None
    for rel, items in left.items():
        files[rel] = files[rel].replace("</main>", f"<h2>Moved Symbols</h2><ul>{''.join(items)}</ul></main>")
    for rel, text in files.items():
        if rel.endswith(".html"):
            up = "../" if rel.startswith("pages/") else ""
            files[rel] = text.replace("</body></html>", f'<script src="{up}moved-symbols.js"></script>'
                                      f'<script src="{up}moved.js"></script>\n</body></html>')
    files["moved-symbols.js"] = (f"window.CBE_SITE_MOVED={json.dumps(moved, separators=(',', ':'))};\n"
                                 f"window.CBE_SITE_SPLIT={json.dumps(divided, separators=(',', ':'))};\n")
    files["moved.js"] = (resources.files("cbe") / "data" / "site_moved.js").read_text(encoding="utf-8")
