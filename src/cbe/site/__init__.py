"""`cbe site`: a static HTML reading site for people, made from a finished run (off unless asked).

Two levels of pages under the top groups (``plan``), a sidebar with every page and a name
search, a Where line and calls-into / called-from on each page (``pages``). It reads only what
the run already holds (catalog.json or catalog.json.gz, docs/INDEX.md, docs/BUILD.md,
host/briefs.json) and writes only into ``--out``. No model call; the Markdown pages agents read
are not touched.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

from cbe import docs, page_briefs
from cbe.catalog_query import read_catalog_text
from cbe.page_budget import DEFAULT_PAGE_BUDGET
from cbe.site.pages import Pages, SiteText
from cbe.site.plan import SitePlan, build_plan
from cbe.token_budget import count_text_tokens

MANIFEST = ".cbe-site.json"
ASSETS = {"site.css": "site.css", "search.js": "site_search.js", "panels.js": "site_panels.js"}


def read_text(run_dir: Path, catalog: dict) -> SiteText:
    index = run_dir / "docs" / "INDEX.md"
    index_text = index.read_text(encoding="utf-8") if index.is_file() else ""
    title, _, body = index_text.partition("\n")
    project = re.sub(r":\s*code map\s*$", "", title.lstrip("# ").strip()) or \
        Path(str((catalog.get("snapshot") or {}).get("repo") or run_dir.name)).name
    build, skipped = run_dir / "docs" / "BUILD.md", run_dir / "docs" / docs.SKIPPED_TESTS
    by_files = any(isinstance(row, dict) and row.get("fg") for row in (catalog.get("nodes") or {}).values())
    return SiteText(
        project=project,
        overview=re.split(r"^## ", body, maxsplit=1, flags=re.MULTILINE)[0].strip(),
        briefs={} if by_files else page_briefs.briefs(run_dir),
        flows=[] if by_files else list(((page_briefs.load(run_dir) or {}).get("flows")) or []),
        build=build.read_text(encoding="utf-8") if build.is_file() else "",
        skipped=skipped.read_text(encoding="utf-8") if skipped.is_file() else "",
        short_names=catalog.get("short_names") or {},
        dependencies=catalog.get("node_dependencies") or [],
        symbols=catalog.get("symbol_index") or {},
    )


def plan_site(catalog: dict, text: SiteText, budget: int, page_level: int | None) -> SitePlan:
    nodes, units = catalog.get("nodes") or {}, catalog.get("units") or {}

    def size_of(nid: str, uids: list[str]) -> int:
        node = nodes[nid]
        parts = [str(node.get(key) or "") for key in ("title", "capability", "summary")]
        parts.append(text.briefs.get(nid, ""))
        parts += [docs._build_unit_block(uid, units, lambda u: text.short_names.get(u) or docs.short_name(u))
                  for uid in uids]
        return count_text_tokens("\n".join(parts))

    return build_plan(catalog, size_of, budget, page_level)


def _earlier(out: Path) -> dict | None:
    """What an earlier `cbe site` wrote here (its manifest), ``None`` for a new or empty folder;
    a folder that holds anything else is refused before any work."""
    if not out.exists():
        return None
    manifest = out / MANIFEST
    if manifest.is_file():
        return json.loads(manifest.read_text(encoding="utf-8"))
    if any(out.iterdir()):
        raise ValueError(f"{out} is not empty and was not written by `cbe site`; give a new or empty folder")
    return None


def _clear(out: Path, earlier: dict | None) -> None:
    """Remove only the files the earlier site listed."""
    for rel in (earlier or {}).get("files") or []:
        path = (out / rel).resolve()
        if path.is_file() and out.resolve() in path.parents:
            path.unlink()


def _level_note(kept: int | None, asked: int | None, used: int, budget: int) -> str:
    if asked is not None:
        if kept is not None and kept != used:
            return f"changed page level from {kept} to {used} (--page-level)"
        return f"page level {used} set by --page-level"
    if kept is None:
        return (f"page level {used} chosen by the {budget:,}-token page budget; later renders into "
                "this folder keep it unless --page-level is given")
    if kept != used:
        return f"page level {kept} of the earlier site is deeper than this tree; used {used}"
    return f"kept page level {used} from the earlier site in this folder"


def build_site(run_dir: Path, out: Path, *, budget: int = DEFAULT_PAGE_BUDGET,
               page_level: int | None = None) -> dict:
    """Write the site. The page level is chosen once, when a folder gets its first site, and kept
    in ``.cbe-site.json``: a grown tree does not move every page and address on the next render
    (people read this site; only ``page_level`` changes it)."""
    earlier = _earlier(out)
    kept = (earlier or {}).get("page_level")
    kept = kept if isinstance(kept, int) else None
    catalog = json.loads(read_catalog_text(run_dir))
    text = read_text(run_dir, catalog)
    plan = plan_site(catalog, text, budget, page_level if page_level is not None else kept)
    pages = Pages(plan, text)
    files: dict[str, str] = {"index.html": pages.entry()}
    for nid in plan.pages():
        files[f"pages/{nid}.html"] = pages.section(nid) if plan.kind[nid] == "section" else pages.page(nid)
    for name, body in (("BUILD.html", text.build), ("SKIPPED_TESTS.html", text.skipped)):
        if body:
            files[name] = pages.document(body)
    index = pages.search_index()
    files["search-index.js"] = "window.CBE_SITE_INDEX=" + json.dumps(index, ensure_ascii=False,
                                                                       separators=(",", ":")) + ";\n"
    data = resources.files("cbe") / "data"
    for name, source in ASSETS.items():
        files[name] = (data / source).read_text(encoding="utf-8")
    _clear(out, earlier)
    (out / "pages").mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        (out / rel).write_text(body, encoding="utf-8")
    (out / MANIFEST).write_text(json.dumps({"page_level": plan.page_level, "files": sorted(files)}, indent=1) + "\n",
                                encoding="utf-8")
    kinds = list(plan.kind.values())
    return {"out": str(out), "page_level": plan.page_level,
            "page_level_note": ("sections and pages set by the run's --groups files tree"
                                if any(row.get("fg") for row in plan.nodes.values())
                                else _level_note(kept, page_level, plan.page_level, budget)),
            "sections": kinds.count("section"),
            "pages": kinds.count("page"), "headings": kinds.count("heading"),
            "html_files": sum(rel.endswith(".html") for rel in files),
            "units": sum(len(plan.own_units(n)) for n in plan.nodes), "search_rows": len(index),
            "test_sections_folded": len(plan.tests), "briefs": len(text.briefs), "flows": len(text.flows)}


def add_parser(sub) -> None:
    site_p = sub.add_parser("site", help="Write a static HTML site for people from a finished run: a sidebar "
                            "with every page, section and group pages, name search, calls into and from "
                            "(no model call; the Markdown pages stay as they are)")
    site_p.add_argument("--run-dir", type=lambda v: Path(v).expanduser().resolve(), required=True,
                        help="a run directory or published example holding catalog.json")
    site_p.add_argument("--out", type=lambda v: Path(v).expanduser().resolve(), required=True,
                        help="a new or empty folder (or one an earlier `cbe site` wrote)")
    site_p.add_argument("--page-budget", type=int, default=DEFAULT_PAGE_BUDGET, metavar="TOKENS",
                        help="for a folder's first site: pages sit at the shallowest level whose groups, at the "
                             f"median, fit TOKENS (default {DEFAULT_PAGE_BUDGET}); later renders into the "
                             "folder keep that level")
    site_p.add_argument("--page-level", type=int, default=None, metavar="N",
                        help="put pages at tree level N instead (1 = the root's children); the only way to "
                             "change the level an earlier site in this folder chose")


def run(args) -> dict:
    return build_site(args.run_dir, args.out, budget=args.page_budget, page_level=args.page_level)

