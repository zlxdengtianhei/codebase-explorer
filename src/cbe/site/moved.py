"""Old addresses of the reading site: where a page or a unit of an earlier site is now.

Only for a run that updates another one (it has ``docs/symbol_moves.json``). A page that is gone stays as a
short page that links to its successor, also in a new folder: the site cuts its pages by a rule of its own, so
the plan of an update writes down which pages the sites of the earlier runs had (``site_pages``). ``moved.js`` on every page takes a reader whose ``#anchor`` is not
on the page straight to the page that has it: a unit keeps its anchor for life, so the search index knows
its place, and ``moved-symbols.js`` adds the anchors of units that were regrouped. Without JavaScript the
list at the end of the old page leads there. Nothing here changes what the other pages say."""

from __future__ import annotations

import html
import json
from importlib import resources
from pathlib import Path

from cbe import docs
from cbe.catalog_query import read_catalog_text
from cbe.old_addresses import EARLIER, MOVES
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


def add_old_addresses(files: dict[str, str], run_dir: Path, catalog: dict, pages: Pages, earlier: dict | None) -> None:
    table = run_dir / "docs" / MOVES
    if not table.is_file():
        return
    plan, redirects = pages.plan, catalog.get("redirects") or {}
    kept = run_dir / "host" / EARLIER
    old = {Path(rel).stem for rel in (earlier or {}).get("files") or [] if rel.startswith("pages/")} | set(redirects)
    old |= set((json.loads(kept.read_text(encoding="utf-8")).get("site") or {}).get("pages") or ()) if kept.is_file() else set()
    for slug in sorted(old):
        if f"pages/{slug}.html" not in files:
            to = slug if slug in plan.nodes else Path((redirects.get(slug) or {}).get("target_page") or "").stem
            to = to if to in plan.nodes else plan.root
            files[f"pages/{slug}.html"] = pages.shell(
                "Moved", f'<h1>This page moved</h1><p>It is now part of <a id="pf-moved-to" href="{plan.href(to, False)}">'
                         f"{html.escape(plan.label(to))}</a>.</p>", False, None)
    anchors: dict[str, str] = {}
    left: dict[str, dict[str, None]] = {}
    for row in json.loads(table.read_text(encoding="utf-8"))["moves"]:
        unit, slug = row.get("new_unit"), Path(row["old_page"]).stem
        if unit not in pages.owner:
            continue
        page, was = plan.page_of(pages.owner[unit]), plan.page_of(slug) if slug in plan.nodes else None
        href = (f"pages/{page}.html" if page else "index.html") + f"#{docs.anchor(unit)}"
        if row["old_unit"] not in pages.owner:
            anchors.setdefault(docs.anchor(row["old_unit"]), href)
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
    files["moved-symbols.js"] = f"window.CBE_SITE_MOVED={json.dumps(anchors, separators=(',', ':'))};\n"
    files["moved.js"] = (resources.files("cbe") / "data" / "site_moved.js").read_text(encoding="utf-8")
