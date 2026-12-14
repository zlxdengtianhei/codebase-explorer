"""Groups that follow the code's own layout: folder -> file -> class (``--groups files``).

The model does not decide which units sit together: the program keeps the folder and file
every unit already lives in, the way the repository's authors organised it. Only size decides
where a page starts, and every cut is written on the page with its reason (``why``):

* a folder whose unit explanations fit ``page_max`` tokens is one page; its files (and
  subfolders) are the headings on that page, in the repository's own order;
* a bigger folder is a section: each subfolder is cut the same way, a subfolder under
  ``SMALL_FOLDER`` tokens rides as a heading on the page of its parent's own files, and the
  files that sit directly in the folder are one page;
* when those files are still over ``page_max``, they are cut where few calls and imports cross
  between them, and only where the cut is clean: a part whose links to the folder's other
  parts reach a third of its links inside is merged back, so a hub folder (one file linked to
  all the others) stays one long page with a heading per file instead of being cut;
* one file over ``page_max`` is a page of its own, with its classes as the headings.

Nothing here calls a model or reads source. The tree has the shape ``layers.assemble`` returns
(``nodes`` with id, parent, title, capability, summary, unit_ids; ``depends_on``) plus ``fg``
(root, section, page or heading), ``path``, ``files`` and ``why``, so the renderer, the catalog,
``cbe find`` and ``cbe site`` read it like the layer tree. ``page_plan`` turns it into the
renderer's page plan: one page per root, section and page node, headings printed on their page.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence

from cbe import page_budget, treename

MODE = "files"
PAGE_MAX = 5000
#: A subfolder under this many tokens is a heading on its parent folder's page, not a page.
SMALL_FOLDER = 400
#: A cut is clean when the links that cross it are fewer than this share of the links inside.
CLEAN_SHARE = 1 / 3
#: Edge kinds that say two files work together (calls, imports, references, inheritance).
LINK_KINDS = ("call", "import", "references", "extends", "implements")
#: Edge kinds that say one unit uses another (what a page's calls in and out count).
USE_KINDS = ("call", "references", "extends")
CALL_ROWS = 4
#: Why a page in the plan is over ``page_max`` (``page_budget.Page.over_budget``).
KEPT_WHOLE = "folder_kept_whole_no_clean_cut"
FILE_OVER = "single_file_over_page"
TEXT_OVER = "headings_and_overview_over_page"
CLASS_KINDS = ("class", "interface", "struct", "type", "enum")


def unit_file(uid: str, record: dict) -> str:
    where = record.get("primary_range") or (record.get("ranges") or [{}])[0]
    if where.get("path"):
        return where["path"]
    for member in record.get("members") or []:
        if isinstance(member, str) and "::" in member:
            return member.split("::", 1)[0]
    return uid.split("::", 1)[0]


def _first_line(record: dict) -> int:
    where = record.get("primary_range") or (record.get("ranges") or [{}])[0]
    lines = where.get("lines") or [[0, 0]]
    return int(lines[0][0])


def unit_name(uid: str, record: dict) -> str:
    """The declared name (``Chart.register``), without the file, kind or segment suffix."""
    if uid.startswith("grp:"):
        member = next((m for m in record.get("members") or [] if isinstance(m, str) and "::" in m), "")
        return unit_name(member, {}) if member else uid[4:]
    parts = uid.split("::")
    return parts[2] if len(parts) >= 3 else parts[-1]


def unit_name_of(records: Mapping[str, dict]) -> Callable[[str], str]:
    return lambda uid: unit_name(uid, records.get(uid) or {})


@dataclass
class Folder:
    path: str
    files: dict[str, list[str]] = field(default_factory=dict)   # file path -> unit ids in line order
    subs: dict[str, "Folder"] = field(default_factory=dict)

    def all_files(self) -> list[str]:
        out = list(self.files)
        for sub in self.subs.values():
            out += sub.all_files()
        return out


def folder_tree(records: Mapping[str, dict]) -> Folder:
    root = Folder("")
    by_file: dict[str, list[str]] = defaultdict(list)
    for uid, record in records.items():
        by_file[unit_file(uid, record)].append(uid)
    for path, uids in sorted(by_file.items()):
        uids.sort(key=lambda u: (_first_line(records[u]), u))
        parts = path.split("/")
        node = root
        for i in range(len(parts) - 1):
            node = node.subs.setdefault(parts[i], Folder("/".join(parts[: i + 1])))
        node.files[path] = uids
    return _collapse(root)


def _collapse(folder: Folder) -> Folder:
    """A folder that holds nothing but one subfolder is read as that subfolder (``src`` alone)."""
    folder.subs = {k: _collapse(v) for k, v in folder.subs.items()}
    if not folder.files and len(folder.subs) == 1 and folder.path:
        return next(iter(folder.subs.values()))
    return folder


@dataclass
class Page:
    key: str                     # folder path, file path, or folder path + "#files" / "#n"
    title: str                   # the program's title (the path); the model's name is added later
    files: list[str]
    home: str                    # the folder that was cut to make this page ("" = the root)
    why: str
    tokens: int
    by_class: bool = False       # a single big file: its classes are the headings
    over: str | None = None      # why the page is over page_max, when it is


class Grouper:
    def __init__(self, records: Mapping[str, dict], edges: Sequence[dict], size_of: Callable[[str], int],
                 page_max: int = PAGE_MAX):
        self.page_max = page_max
        self.root = folder_tree(records)
        self.file_units: dict[str, list[str]] = {}
        self._index(self.root)
        self.file_tokens = {f: sum(size_of(u) for u in us) for f, us in self.file_units.items()}
        self.file_of = {u: f for f, us in self.file_units.items() for u in us}
        self.links: dict[tuple[str, str], int] = defaultdict(int)
        for edge in edges:
            fa, fb = self.file_of.get(edge.get("from") or ""), self.file_of.get(edge.get("to") or "")
            if edge.get("kind") in LINK_KINDS and fa and fb and fa != fb:
                self.links[tuple(sorted((fa, fb)))] += int(edge.get("count") or 1)
        self.riders: dict[str, list[str]] = {}

    def _index(self, folder: Folder) -> None:
        self.file_units.update(folder.files)
        for sub in folder.subs.values():
            self._index(sub)

    def tokens(self, files: Sequence[str]) -> int:
        return sum(self.file_tokens[f] for f in files)

    def pages(self) -> list[Page]:
        return self._cut(self.root, "")

    def _cut(self, folder: Folder, home: str) -> list[Page]:
        files = folder.all_files()
        size = self.tokens(files)
        label = folder.path or "(repository root)"
        if size <= self.page_max:
            return [Page(folder.path or ".", f"{label}/" if folder.path else label, files, home,
                         f"`{label}` holds {size:,} tokens of explanations, within the {self.page_max:,}-token "
                         "page: one page, its files as headings", size)]
        out: list[Page] = []
        own = sorted(folder.files)
        small = [n for n in sorted(folder.subs) if self.tokens(folder.subs[n].all_files()) < SMALL_FOLDER]
        riding = [f for n in small for f in folder.subs[n].all_files()]
        alone = [f for f in own if self.file_tokens[f] > self.page_max]   # pages of their own anyway
        if small and self.tokens([f for f in own if f not in alone] + riding) <= self.page_max:
            self.riders[folder.path] = small
            own = own + riding
        else:
            small = []
        for name in sorted(folder.subs):
            if name not in small:
                out += self._cut(folder.subs[name], folder.path)
        if own:
            out += self._own_files(folder, own, whole=not out)
        return out

    def _own_files(self, folder: Folder, own: list[str], whole: bool = False) -> list[Page]:
        label = folder.path or "(repository root)"
        size = self.tokens(own)
        top = f"files directly in `{label}`" if folder.path else "files at the repository root"
        key = folder.path or "."
        ride = self.riders.get(folder.path) or []
        note = f"; small subfolders {', '.join(r + '/' for r in ride)} ride along as headings" if ride else ""
        if size <= self.page_max:
            return [Page(key + "#files", f"{label}/ (files)" if folder.path else label, own,
                         folder.path, f"{top}: {size:,} tokens, one page{note}", size)]
        out: list[Page] = []
        rest = []
        for f in own:
            if self.file_tokens[f] > self.page_max:
                out.append(Page(f, f.rsplit("/", 1)[-1], [f], folder.path,
                                f"`{f}` alone holds {self.file_tokens[f]:,} tokens, over the {self.page_max:,}-token "
                                "page: a page of its own, its classes as headings", self.file_tokens[f],
                                by_class=True, over=FILE_OVER))
            else:
                rest.append(f)
        if rest and self.tokens(rest) <= self.page_max:
            tokens = self.tokens(rest)
            out.append(Page(key + "#files", f"{label}/ (files)" if folder.path else label, rest, folder.path,
                            f"the other {top}: {tokens:,} tokens, one page{note}", tokens))
            return out
        groups = self.clean_groups(rest)
        if len(groups) == 1 and groups[0][0]:
            files, note = groups[0]
            tokens = self.tokens(files)
            alone = whole and not out and folder.path    # the page holds the whole folder: named as the folder
            out.append(Page(folder.path if alone else key + "#files",
                            f"{label}/" if alone else f"{label}/ (files)" if folder.path else label, files, folder.path,
                            f"{top} hold {tokens:,} tokens, over the {self.page_max:,}-token page; {note}",
                            tokens, over=KEPT_WHOLE if tokens > self.page_max else None))
            return out
        for n, (files, note) in enumerate(groups, 1):
            names = ", ".join(f.rsplit("/", 1)[-1] for f in files[:2]) + (", …" if len(files) > 2 else "")
            out.append(Page(f"{key}#{n}", f"{label}/ ({names})", files, folder.path,
                            f"{top} hold {size:,} tokens, over the {self.page_max:,}-token page; {note}",
                            self.tokens(files)))
        return out

    # ---- cutting sibling files ----
    def _inside(self, group: Sequence[str]) -> int:
        members = set(group)
        return sum(w for (a, b), w in self.links.items() if a in members and b in members)

    def _across(self, group: Sequence[str], pool: set[str]) -> int:
        members = set(group)
        return sum(w for (a, b), w in self.links.items() if a in pool and b in pool and (a in members) != (b in members))

    def _clean(self, group: Sequence[str], pool: set[str]) -> bool:
        across = self._across(group, pool)
        return across == 0 or across < CLEAN_SHARE * self._inside(group)

    def clean_groups(self, files: list[str]) -> list[tuple[list[str], str]]:
        """Sibling files cut into parts, each with the sentence that says why it is one.

        First the files are grouped as a page allows (``_by_links``); then a part whose cut is
        not clean (``_clean``) is merged with the part it shares most links with, until every
        part is clean or one part is left. One part left means the folder is not cut."""
        if not files:
            return []
        pool = set(files)
        groups = self._by_links(files)
        while len(groups) > 1:
            bad = next((g for g in groups if not self._clean(g, pool)), None)
            if bad is None:
                break
            others = [g for g in groups if g is not bad]
            mate = max(others, key=lambda g: (self._shared(bad, g), -others.index(g)))
            groups = [sorted(bad + mate) if g is mate else g for g in others]
        if len(groups) == 1:
            inside = self._inside(groups[0])
            return [(sorted(groups[0]), f"no clean cut: a cut between these {len(groups[0])} files would cross "
                     f"at least a third as many calls and imports as stay inside ({inside} inside), so they stay "
                     "one page with a heading per file")]
        out = []
        for g in groups:
            inside, across = self._inside(g), self._across(g, pool)
            if inside:
                out.append((sorted(g), f"cut where calls and imports between files are fewest: these {len(g)} files "
                                       f"share {inside} calls and imports among themselves and {across} with the "
                                       "other files of this folder (fewer than a third)"))
            else:
                prefixes = sorted({re.split(r"[._-]", f.rsplit('/', 1)[-1], maxsplit=1)[0] for f in g})
                out.append((sorted(g), "these files call or import no sibling file on another page; kept together "
                                       f"by their file-name prefix ({', '.join(prefixes[:4])})"))
        return out

    def _shared(self, a: Sequence[str], b: Sequence[str]) -> int:
        sa, sb = set(a), set(b)
        return sum(w for (x, y), w in self.links.items() if (x in sa and y in sb) or (x in sb and y in sa))

    def _by_links(self, files: list[str]) -> list[list[str]]:
        """Merge the two groups with the most calls and imports between them while they fit
        ``page_max``; then the files that link to nothing, by file-name prefix in name order, share
        pages while they fit (no page of one or two small files)."""
        group_of = {f: i for i, f in enumerate(files)}
        groups: dict[int, list[str]] = {i: [f] for i, f in enumerate(files)}
        while True:
            weight: dict[tuple[int, int], int] = defaultdict(int)
            for (a, b), w in self.links.items():
                if a in group_of and b in group_of and group_of[a] != group_of[b]:
                    weight[tuple(sorted((group_of[a], group_of[b])))] += w
            best = next(((i, j) for (i, j), _ in sorted(weight.items(), key=lambda kv: (-kv[1], kv[0]))
                         if self.tokens(groups[i] + groups[j]) <= self.page_max), None)
            if best is None:
                break
            i, j = best
            groups[i] += groups.pop(j)
            for f in groups[i]:
                group_of[f] = i
        linked = [sorted(g) for g in groups.values() if len(g) > 1]
        alone = sorted(f for g in groups.values() if len(g) == 1 for f in g)
        by_prefix: dict[str, list[str]] = defaultdict(list)
        for f in alone:
            by_prefix[re.split(r"[._-]", f.rsplit("/", 1)[-1], maxsplit=1)[0].lower()].append(f)
        packed: list[list[str]] = []
        for _, fs in sorted(by_prefix.items()):
            cur: list[str] = []
            for f in fs:
                if cur and self.tokens(cur + [f]) > self.page_max:
                    packed.append(cur)
                    cur = []
                cur.append(f)
            packed.append(cur)
        merged: list[list[str]] = []
        for g in sorted(packed, key=lambda g: g[0]):
            if merged and self.tokens(merged[-1] + g) <= self.page_max and not self._shared(merged[-1], g):
                merged[-1] += g
            else:
                merged.append(g)
        return sorted(linked, key=lambda g: g[0]) + merged


# ---- the tree ----
def class_parts(records: Mapping[str, dict], uids: list[str]) -> list[tuple[str, list[str]]]:
    """A big file's units under its classes (``Class`` and ``Class.member``), then the rest."""
    classes: dict[str, list[str]] = {}
    for uid in uids:
        name = unit_name(uid, records[uid])
        if records[uid].get("kind") in CLASS_KINDS and "." not in name:
            classes.setdefault(name, [])
    rest: list[str] = []
    for uid in uids:
        head = unit_name(uid, records[uid]).split(".", 1)[0]
        (classes[head] if head in classes else rest).append(uid)
    parts = [(f"{records[classes[c][0]].get('kind') or 'class'} {c}", classes[c]) for c in classes if classes[c]]
    if rest:
        parts.append(("top-level declarations", rest))
    return parts


class _Ids:
    def __init__(self) -> None:
        self.used: set[str] = set()

    def __call__(self, text: str) -> str:
        base = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()[:60].strip("-") or "root"
        nid, n = base, 2
        while nid in self.used:
            nid, n = f"{base}-{n}", n + 1
        self.used.add(nid)
        return nid


def build_tree(records: Mapping[str, dict], edges: Sequence[dict], size_of: Callable[[str], int],
               page_max: int = PAGE_MAX, repo: str = "repository") -> dict:
    """The folder and file tree of a run's units, cut into sections, pages and headings."""
    if not records:
        return treename.empty_tree()
    grouper = Grouper(records, edges, size_of, page_max)
    pages = _lift(grouper.pages())
    ids = _Ids()
    nodes: dict[str, dict] = {}

    def add(nid: str, parent: str | None, title: str, fg: str, **extra) -> str:
        nodes[nid] = {"id": nid, "parent": parent, "title": title, "capability": "", "summary": "",
                      "unit_ids": [], "fg": fg, **extra}
        return nid

    root = add(ids("map-root"), None, repo, "root", path="", why="the repository")
    section_of: dict[str, str] = {}
    if sum(1 for page in pages if page.home == "") == 1:
        section_of[""] = root    # one page at the top: no section of one page
    for page in pages:
        if page.home not in section_of:
            section_of[page.home] = add(ids("sec " + (page.home or "root")), root,
                                        (page.home + "/") if page.home else "Repository root", "section",
                                        path=page.home, why=f"`{page.home or '(root)'}` is over the {page_max:,}-token "
                                        "page, so it is a section and its subfolders and files are pages")
    for page in pages:
        pid = add(ids(page.key.replace("#", " ")), section_of[page.home], page.title, "page", path=page.key,
                  files=page.files, why=page.why, tokens=page.tokens, **({"over": page.over} if page.over else {}))
        if page.by_class:
            for label, uids in class_parts(records, grouper.file_units[page.files[0]]):
                add(ids(pid + " " + label), pid, label, "heading", unit_ids=uids, path=page.files[0])
        else:
            _hang_files(add, ids, pid, page, grouper)
    _distinct_titles(nodes)
    _calls(nodes, records, edges)
    tree_nodes = list(nodes.values())
    return {"nodes": tree_nodes, "depends_on": treename.dependencies(treename.Tree(tree_nodes), list(edges))}


def _lift(pages: list[Page]) -> list[Page]:
    """A section holds at least two pages: the one page of a cut folder (a folder kept whole as one
    long page) hangs in the nearest enclosing section instead, deepest folders first."""
    count: dict[str, int] = defaultdict(int)
    for page in pages:
        count[page.home] += 1
    for home in sorted(count, key=lambda h: -h.count("/") - bool(h)):
        if not home or count[home] != 1:
            continue
        up = home
        while up:
            up = up.rsplit("/", 1)[0] if "/" in up else ""
            if up in count:
                break
        for page in pages:
            if page.home == home:
                page.home = up
        count[up] += 1
        count[home] -= 1
    return sorted(pages, key=lambda p: (p.home != "", p.home))


def _hang_files(add, ids, pid: str, page: Page, grouper: Grouper) -> None:
    """Files as headings under their page; files of a subfolder under one heading per subfolder."""
    base = page.key.split("#", 1)[0]
    base = "" if base == "." else base

    def rel(path: str) -> str:
        if not base:
            return path
        return path[len(base) + 1:] if path.startswith(base + "/") else path.rsplit("/", 1)[-1]
    by_sub: dict[str, list[str]] = defaultdict(list)
    for f in page.files:
        r = rel(f)
        by_sub[r.split("/", 1)[0] if "/" in r else ""].append(f)
    for sub in sorted(by_sub, key=lambda s: (s != "", s)):
        parent = pid
        if sub:
            parent = add(ids(pid + " " + sub), pid, sub + "/", "heading", path=(base + "/" + sub) if base else sub)
        for f in sorted(by_sub[sub]):
            add(ids(pid + " " + f.rsplit("/", 1)[-1]), parent, rel(f), "heading",
                unit_ids=list(grouper.file_units[f]), path=f)


def _distinct_titles(nodes: dict[str, dict]) -> None:
    """Siblings and the headings of one page never share a title (anchors and verify need it)."""
    kids: dict[str | None, list[str]] = defaultdict(list)
    for nid, node in nodes.items():
        kids[node["parent"]].append(nid)
    for group in kids.values():
        used: set[str] = set()
        for nid in group:
            title, n = nodes[nid]["title"], 2
            while treename.normalize_title(title) in used:
                title, n = f"{nodes[nid]['title']} ({n})", n + 1
            nodes[nid]["title"] = title
            used.add(treename.normalize_title(title))


def page_of_units(nodes: Mapping[str, dict]) -> dict[str, str]:
    """``{unit: page node}`` for the page (or section, root) that prints each unit."""
    page_of: dict[str, str] = {}
    for nid, node in nodes.items():
        top = nid
        while nodes[top].get("fg") == "heading":
            top = nodes[top]["parent"]
        for uid in node.get("unit_ids") or []:
            page_of[uid] = top
    return page_of


def _calls(nodes: dict[str, dict], records: Mapping[str, dict], edges: Sequence[dict]) -> None:
    """The pages a page is most called from and calls into (``calls_in``/``calls_out``)."""
    page_of = page_of_units(nodes)
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for edge in edges:
        a, b = page_of.get(edge.get("from") or ""), page_of.get(edge.get("to") or "")
        if edge.get("kind") in USE_KINDS and a and b and a != b:
            counts[(a, b)] += int(edge.get("count") or 1)
    for nid, node in nodes.items():
        if node["fg"] != "page":
            continue
        into = sorted(((c, a) for (a, b), c in counts.items() if b == nid), key=lambda r: (-r[0], r[1]))
        out = sorted(((c, b) for (a, b), c in counts.items() if a == nid), key=lambda r: (-r[0], r[1]))
        node["calls_in"] = [[p, c] for c, p in into[:CALL_ROWS]]
        node["calls_out"] = [[p, c] for c, p in out[:CALL_ROWS]]


# ---- the page plan ----
def page_plan(nodes: Mapping[str, dict], children: Mapping[str, Sequence[str]],
              cost: Callable[[str, tuple[str, ...]], int], page_max: int = PAGE_MAX) -> page_budget.PagePlan:
    """One page per root, section and page node; a page prints its headings as sections."""
    pages: list[page_budget.Page] = []
    root_of: dict[str, str] = {}
    order = [nid for nid, node in nodes.items() if not node.get("parent")]
    seen: list[str] = []
    while order:
        nid = order.pop(0)
        seen.append(nid)
        order[:0] = list(children.get(nid) or [])
    for nid in seen:
        kind = nodes[nid].get("fg")
        if kind == "heading":
            continue
        members = page_budget.descendants(children, nid) if kind == "page" else ()
        tokens = cost(nid, members)
        over = nodes[nid].get("over") or (TEXT_OVER if tokens > page_max else None)
        pages.append(page_budget.Page(root=nid, members=members, tokens=tokens,
                                      over_budget=over if tokens > page_max else None))
        for member in (nid, *members):
            root_of[member] = nid
    return page_budget.PagePlan(mode=MODE, budget=page_max, pages=pages, root_of=root_of)
