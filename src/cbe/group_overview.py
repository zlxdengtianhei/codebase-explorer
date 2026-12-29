"""The overviews of a ``--groups files`` run: one per page, per section, and the repository's.

The pages follow the code's own folders and files (``file_groups``); the model only names a
page and writes its overview. What it sees for a page is what generation already holds, so it
does not have to guess: every unit on the page in file and line order with the explanation
already written for it (checked against the source when it was made), the calls into, out of
and inside the page and the imports between its files (from the code graph), and the numbered
source of the entry units (``page_entries.entries``). A folder cut into several pages (a
section) gets an overview from its pages' overviews, and the repository's overview on INDEX.md
is written from the sections' (a parent is written from its children).

Every sentence names its support: unit handles (``u3``, ``x2`` for a unit on another page) or a
handle with lines (``u3:L40-L52``); page handles (``p1``) for a section, section handles (``s1``)
for the repository. ``check`` keeps a sentence only when each handle exists, each line range
sits inside that unit, and each backticked name in it is a unit, file or page name shown, or
appears in the page's source; it reports what it dropped. The model never writes a link.

Answers are kept in ``host/forms.json`` under the digest of the prompt that asked for them, so
a resumed run asks only what has no answer, and an ``--update`` run asks again only for the
pages whose units, calls or source changed (a page's key also covers its units' source), then for
the sections and the repository whose inputs those answers change.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from cbe.limits import (
    LABEL_MAX_TOKENS,
    OVERVIEW_CAPABILITY_MAX_TOKENS,
    OVERVIEW_ENTRY_MAX_TOKENS,
    OVERVIEW_EXPLAIN_MAX_TOKENS,
    OVERVIEW_MAX_TOKENS,
    OVERVIEW_SOURCE_MAX_TOKENS,
    REPO_OVERVIEW_MAX_TOKENS,
    SECTION_OVERVIEW_MAX_TOKENS,
    TITLE_MAX_TOKENS,
    numbered_by_tokens,
    truncate_tokens,
)
from cbe.page_entries import call_edges, entries, is_side_unit
from cbe.records import summary_and_remainder

SCHEMA = "cbe-forms/1"
MAX_EXPLAIN_TOKENS = OVERVIEW_EXPLAIN_MAX_TOKENS
MAX_CROSS_ROWS = 30
MAX_INNER_ROWS = 60
MAX_IMPORT_ROWS = 40
MAX_ENTRY_TOKENS = OVERVIEW_ENTRY_MAX_TOKENS
MAX_SOURCE_TOKENS = OVERVIEW_SOURCE_MAX_TOKENS
MAX_SENTENCES = 8
MAX_TOKENS = OVERVIEW_MAX_TOKENS
ATTEMPTS = 2
LIMIT_PAUSE_SECONDS = 30.0
LIMIT_TRIES = 6

INSTRUCTIONS = """You are writing the overview of one page in the documentation of the repository {repo}.
The page follows the repository's own layout: it is the folder or file `{path}`. Below are every
unit on the page (with the explanation already written for each, checked against the source), the
calls into and out of the page from the code graph, the calls among its units, the imports between
its files, and the numbered source of its entry units.

Write for an engineer who has not opened this folder:
1. "name": a plain name for what this folder or file is (at most {title_tokens} tokens), the way its engineers would
   say it (do not repeat the path; no "module", "utilities" alone).
2. "capability": one sentence, at most {capability_tokens} tokens: what this folder or file does for the rest of the
   repository.
3. "overview": 3 to {max_sentences} sentences, at most {max_tokens} tokens in all: what the part is for,
   how its files divide the work, the main flow (where calls enter from other pages, what is called
   next, where control leaves), and the key values and conditions (defaults, limits, errors) taken
   from the numbered source.
4. "files": one sentence per entry listed under FILES, saying what that file (or class) does here.

Every sentence carries "cite": the handles of the units that support it (u1, u2, or x1 for a unit on
another page), and a line range when the sentence states a value or condition from the numbered
source, written like "u3:L40-L52" with lines inside that unit. Name only units, files and values
that appear below; keep identifiers in backticks. Do not invent calls, values or line numbers. If
the material does not support a claim, leave the claim out.

Answer with one JSON object only:
{{"name": "...", "capability": "...", "capability_cite": ["u1"],
  "overview": [{{"s": "...", "cite": ["u1", "u2:L10-L20"]}}],
  "files": [{{"file": "<as listed>", "s": "...", "cite": ["u4"]}}]}}
"""

SECTION_INSTRUCTIONS = """You are writing the overview of the folder `{path}` in the documentation of the
repository {repo}. The folder was too big for one page, so its subfolders and files are on the
pages listed below (handles p1, p2, ...), each with what its overview already says and the files it
holds. Calls between the pages come from the code graph.

Write "overview": 2 to 5 sentences, at most {section_tokens} tokens: what this folder does for the repository,
how its pages divide the work, and which page a reader should open first for the main flow. Each
sentence carries "cite": the page handles it rests on. Name only pages, files and identifiers that
appear below; keep identifiers in backticks.

Answer with one JSON object only: {{"overview": [{{"s": "...", "cite": ["p1"]}}]}}
"""

REPO_INSTRUCTIONS = """You are writing the overview at the top of the entry page of the documentation of
the repository {repo}. The documentation follows the repository's own folders; its sections
(handles s1, s2, ...) are listed below, each with its folder overview or, for a section of one
page, that page's name and what it does. Calls between the sections come from the code graph.

Write "overview": 3 to 6 sentences, at most {repo_tokens} tokens: what the repository does, how its top
folders divide the work, the main path through it (where a caller enters, which sections the work
passes through), and where a reader should start. Each sentence carries "cite": the section
handles it rests on. Name only sections, folders and identifiers that appear below; keep
identifiers in backticks.

Answer with one JSON object only: {{"overview": [{{"s": "...", "cite": ["s1"]}}]}}
"""


class FormsError(ValueError):
    pass


def overlay_path(run_dir: Path) -> Path:
    return run_dir / "host" / "forms.json"


def load(run_dir: Path) -> dict[str, Any] | None:
    path = overlay_path(run_dir)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if data.get("schema") == SCHEMA else None


def units_digest(uids: list[str]) -> str:
    return hashlib.sha256("\n".join(uids).encode("utf-8")).hexdigest()[:16]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---- the tree as the catalog holds it ----
def subtree(nodes: dict, nid: str) -> list[str]:
    out = [nid]
    for kid in nodes[nid].get("children") or []:
        out += subtree(nodes, kid)
    return out


def page_unit_ids(nodes: dict, pid: str) -> list[str]:
    return [u for n in subtree(nodes, pid) for u in nodes[n].get("unit_ids") or []]


def program_title(node: dict) -> str:
    return str(node.get("fg_title") or node.get("title") or "")


def _place(unit: dict) -> str:
    where = unit.get("primary_range") or (unit.get("ranges") or [{}])[0]
    lines = where.get("lines") or []
    return (where.get("path") or "?") + (f" L{lines[0][0]}-L{lines[-1][-1]}" if lines else "")


def _path(unit: dict) -> str:
    where = unit.get("primary_range") or (unit.get("ranges") or [{}])[0]
    return where.get("path") or ""


def file_imports(catalog: dict, file_of: dict[str, str]) -> dict[tuple[str, str], int]:
    owner = {sid: row.get("unit") for sid, row in (catalog.get("symbols") or {}).items()}
    out: dict[tuple[str, str], int] = {}
    for edge in (catalog.get("edges") or {}).values():
        if edge.get("kind") != "import":
            continue
        a = owner.get(edge.get("source_symbol") or "") or ""
        b = owner.get(edge.get("target_symbol") or "") or ""
        fa, fb = file_of.get(a) or edge.get("path"), file_of.get(b)
        if fa and fb and fa != fb:
            out[(fa, fb)] = out.get((fa, fb), 0) + 1
    return out


class Graph:
    """What every page input shares: the catalog, who prints which unit, calls, imports, source."""

    def __init__(self, catalog: dict, sources: dict[str, str], repo: str):
        self.catalog, self.sources, self.repo = catalog, sources, repo
        self.nodes = catalog["nodes"]
        self.units = catalog["units"]
        names = catalog.get("short_names") or {}
        self.name = lambda u: names.get(u) or u.rsplit("::", 1)[-1]
        self.pages = [n for n, row in self.nodes.items() if row.get("fg") == "page"]
        self.page_of = {u: p for p in self.pages for u in page_unit_ids(self.nodes, p)}
        self.edges = call_edges(catalog)
        self.imports = file_imports(catalog, {u: _path(self.units[u]) for u in self.units})


class PageInput:
    """The prompt for one page and what ``check`` needs to judge the answer."""

    def __init__(self, graph: Graph, pid: str):
        self.pid = pid
        nodes, units, name = graph.nodes, graph.units, graph.name
        node = nodes[pid]
        self.units, self.name = units, name
        self.path = node.get("path") or program_title(node)
        self.uids = [u for u in page_unit_ids(nodes, pid) if u in units]
        inside = set(self.uids)
        self.handle = {u: f"u{i}" for i, u in enumerate(self.uids, 1)}
        heads = [n for n in subtree(nodes, pid)[1:] if nodes[n].get("unit_ids")]
        self.heads = {program_title(nodes[h]): h for h in heads}
        rows = []
        for n in subtree(nodes, pid)[1:]:
            if nodes[n].get("unit_ids"):
                rows.append(f"-- {program_title(nodes[n])}")
            for u in nodes[n].get("unit_ids") or []:
                if u not in units:
                    continue
                summary, rest = summary_and_remainder(units[u])
                text, _ = truncate_tokens(" ".join(f"{summary} {rest}".split()), MAX_EXPLAIN_TOKENS, ellipsis="…")
                rows.append(f"[{self.handle[u]}] `{name(u)}` ({units[u].get('kind')}, {_place(units[u])}): {text}")
        self.rows = rows
        self.far: dict[str, str] = {}
        came, went, inner = [], [], []
        for a, b in sorted(graph.edges):
            if a in inside and b in inside:
                inner.append(f"{self.handle[a]} `{name(a)}` -> {self.handle[b]} `{name(b)}`")
            elif b in inside and a in units and not is_side_unit(units[a]):
                came.append((graph.page_of.get(a, "?"), a, b))
            elif a in inside and b in units:
                went.append((graph.page_of.get(b, "?"), a, b))
        title = lambda p: program_title(nodes.get(p) or {}) or p  # noqa: E731
        self.came = [f"{self._far(a)} `{name(a)}` ({_place(units[a])}, page {title(p)}) -> {self.handle[b]} "
                     f"`{name(b)}`" for p, a, b in came[:MAX_CROSS_ROWS]]
        self.went = [f"{self.handle[a]} `{name(a)}` -> {self._far(b)} `{name(b)}` ({_place(units[b])}, page "
                     f"{title(p)})" for p, a, b in went[:MAX_CROSS_ROWS]]
        self.more = (max(0, len(came) - MAX_CROSS_ROWS), max(0, len(went) - MAX_CROSS_ROWS))
        self.inner = inner[:MAX_INNER_ROWS]
        files = set(node.get("files") or [])
        self.imports = [f"{a} imports {b}" + (f" ({w}x)" if w > 1 else "")
                        for (a, b), w in sorted(graph.imports.items()) if a in files or b in files][:MAX_IMPORT_ROWS]
        picked = entries(graph.catalog, self.uids, graph.page_of, graph.edges)
        blocks, total = [], 0
        for u in picked:
            if total >= MAX_SOURCE_TOKENS:
                break
            for row in units[u].get("ranges") or []:
                text, got, _ = numbered_by_tokens(graph.sources.get(row["path"], ""), row.get("lines") or [],
                                         min(MAX_ENTRY_TOKENS, MAX_SOURCE_TOKENS - total))
                if text:
                    blocks.append(f"--- {self.handle[u]} `{name(u)}` in {row['path']}\n{text}")
                    total += got
                break
        self.source = "\n".join(blocks)
        known: set[str] = set()
        for u in list(inside) + list(self.far):
            nm = name(u)
            known |= {nm, nm.split(".")[-1], nm.split(".")[0]}
        for f in files:
            known |= {f, f.rsplit("/", 1)[-1]}
        known |= set(self.heads)
        self.known = known
        self.source_text = "\n".join(graph.sources.get(p, "") for p in sorted({_path(units[u]) for u in self.uids}))
        self.repo = graph.repo
        # The page's own source, line by line: a unit whose code changed asks again even when its
        # explanation reads the same (the prompt shows only the entry units' source).
        self.basis = _digest("\n".join(f"{u}:{numbered_by_tokens(graph.sources.get(r['path'], ''), r.get('lines') or [], 10**6)[0]}"
                                       for u in self.uids for r in units[u].get("ranges") or []))

    def _far(self, uid: str) -> str:
        if uid not in self.far:
            self.far[uid] = f"x{len(self.far) + 1}"
        return self.far[uid]

    def prompt(self) -> str:
        parts = [INSTRUCTIONS.format(repo=self.repo, path=self.path, max_sentences=MAX_SENTENCES,
                                     max_tokens=MAX_TOKENS, title_tokens=TITLE_MAX_TOKENS,
                                     capability_tokens=OVERVIEW_CAPABILITY_MAX_TOKENS),
                 f"PAGE: {self.path}", "FILES:", *(f"- {f}" for f in self.heads),
                 "UNITS (handle, name, kind, file and lines: explanation):", *self.rows]
        for label, rows, more in (("CALLS INTO THIS PAGE (caller on another page -> unit here):", self.came, self.more[0]),
                                  ("CALLS OUT OF THIS PAGE (unit here -> unit on another page):", self.went, self.more[1])):
            if rows:
                parts += [label, *rows] + ([f"... {more} more"] if more else [])
        if self.inner:
            parts += ["CALLS AMONG THIS PAGE'S UNITS:", *self.inner]
        if self.imports:
            parts += ["IMPORTS BETWEEN FILES:", *self.imports]
        if self.source:
            parts += ["NUMBERED SOURCE OF THE ENTRY UNITS:", self.source]
        return "\n".join(parts) + "\n"


_CITE = re.compile(r"^([ux])(\d+)(?::L(\d+)(?:\s*-\s*L?(\d+))?)?$")
_TICK = re.compile(r"`([^`]+)`")


def _report() -> dict[str, Any]:
    return {"sentences": 0, "kept": 0, "dropped": [], "bad_cites": 0, "unknown_names": []}


def check(answer: Any, item: PageInput) -> dict:
    """Keep the sentences whose every citation resolves and whose names are known; report the rest."""
    if not isinstance(answer, dict):
        raise FormsError("answer is not a JSON object")
    by_handle = {h: u for u, h in item.handle.items()}
    by_far = {h: u for u, h in item.far.items()}
    ranges: dict[str, list[tuple[int, int]]] = {}
    for u in item.uids:
        for row in item.units[u].get("ranges") or []:
            ranges.setdefault(u, []).extend((int(a), int(b)) for a, b in row.get("lines") or [])
    report = _report()

    def resolve(cites: Any) -> tuple[list[dict], int]:
        good, bad = [], 0
        for c in cites if isinstance(cites, list) else []:
            m = _CITE.match(str(c).strip())
            uid = m and (by_handle if m.group(1) == "u" else by_far).get(m.group(1) + m.group(2))
            if not uid:
                bad += 1
                continue
            if m.group(3):
                lo, hi = int(m.group(3)), int(m.group(4) or m.group(3))
                if m.group(1) != "u" or not any(x <= lo <= hi <= y for x, y in ranges.get(uid, [])):
                    bad += 1
                    continue
                good.append({"unit": uid, "lines": [lo, hi]})
            elif all(g["unit"] != uid for g in good):
                good.append({"unit": uid})
        return good, bad

    def unknown(text: str) -> list[str]:
        out = []
        for name in _TICK.findall(text):
            core = name.strip().rstrip("()")
            if core in item.known or core.split(".")[-1] in item.known or (core and core in item.source_text):
                continue
            out.append(name)
        return out

    def handle_name(m: re.Match) -> str:
        uid = (by_handle if m.group(1) == "u" else by_far).get(m.group(1) + m.group(2))
        return f"`{item.name(uid)}`" if uid else m.group(0)

    def one(text: Any, cites: Any) -> dict | None:
        report["sentences"] += 1
        text = re.sub(r"`?\b([ux])(\d+)\b`?", handle_name, " ".join(str(text or "").split()))
        good, bad = resolve(cites)
        report["bad_cites"] += bad
        missing = unknown(text)
        report["unknown_names"] += missing
        if not text or not good or bad or missing:
            report["dropped"].append({"s": text, "cite": cites, "why": "no valid cite" if not good else
                                      f"{bad} cite(s) do not resolve" if bad else
                                      f"names not in the page or its source: {missing}"})
            return None
        report["kept"] += 1
        return {"s": text, "cite": good}

    name_text, _ = truncate_tokens(" ".join(str(answer.get("name") or "").split()), LABEL_MAX_TOKENS)
    out: dict[str, Any] = {"name": name_text.strip()}
    out["capability"] = one(answer.get("capability"), answer.get("capability_cite") or [])
    out["overview"] = [s for s in (one(r.get("s"), r.get("cite")) for r in (answer.get("overview") or [])[:MAX_SENTENCES]
                                   if isinstance(r, dict)) if s]
    roles: dict[str, dict] = {}
    for r in answer.get("files") or []:
        if not isinstance(r, dict) or not r.get("file"):
            continue
        label = str(r["file"]).strip().strip("`")
        head = item.heads.get(label) or next((h for t, h in item.heads.items()
                                              if t.rsplit("/", 1)[-1] == label.rsplit("/", 1)[-1]), None)
        got = one(r.get("s"), r.get("cite"))
        if got and head and head not in roles:
            roles[head] = got
    out["roles"] = roles
    out["report"] = report
    return out


def _check_parents(answer: Any, rows: list[dict], letter: str, known_text: str) -> dict:
    """Check a section's or the repository's sentences: each cites ``<letter><n>`` handles."""
    report = _report()
    out = []
    for row in (answer or {}).get("overview") or [] if isinstance(answer, dict) else []:
        if not isinstance(row, dict):
            continue
        report["sentences"] += 1
        text = re.sub(rf"`?\b{letter}(\d+)\b`?", lambda m: (f"“{rows[int(m.group(1)) - 1]['title']}”"
                      if 1 <= int(m.group(1)) <= len(rows) else m.group(0)), " ".join(str(row.get("s") or "").split()))
        good, bad = [], 0
        for c in row.get("cite") or []:
            m = re.match(rf"^{letter}(\d+)$", str(c).strip())
            if m and 1 <= int(m.group(1)) <= len(rows):
                good.append(rows[int(m.group(1)) - 1]["id"])
            else:
                bad += 1
        report["bad_cites"] += bad
        missing = [n for n in _TICK.findall(text) if n.strip().rstrip("()") not in known_text]
        report["unknown_names"] += missing
        if not text or not good or bad or missing:
            report["dropped"].append({"s": text, "cite": row.get("cite"), "why": "no valid cite" if not good else
                                      f"{bad} cite(s) do not resolve" if bad else f"names not shown: {missing}"})
            continue
        report["kept"] += 1
        out.append({"s": text, "cite": [{"node": n} for n in dict.fromkeys(good)]})
    return {"overview": out, "report": report}


def _page_row(nodes: dict, pid: str, got: dict) -> dict:
    roles = [(program_title(nodes[h]), r["s"]) for h, r in (got.get("roles") or {}).items() if h in nodes]
    return {"id": pid, "title": display_title(nodes, pid, got), "capability": (got.get("capability") or {}).get("s", ""),
            "roles": roles[:12]}


def section_prompt(repo: str, path: str, pages: list[dict], links: list[str]) -> str:
    parts = [SECTION_INSTRUCTIONS.format(repo=repo, path=path, section_tokens=SECTION_OVERVIEW_MAX_TOKENS), "PAGES:"]
    for i, p in enumerate(pages, 1):
        parts.append(f"[p{i}] {p['title']}: {p['capability']}")
        parts += [f"    - {f}: {r}" for f, r in p["roles"]]
    if links:
        parts += ["CALLS BETWEEN PAGES (count):", *links]
    return "\n".join(parts) + "\n"


def repo_prompt(repo: str, sections: list[dict], links: list[str]) -> str:
    parts = [REPO_INSTRUCTIONS.format(repo=repo, repo_tokens=REPO_OVERVIEW_MAX_TOKENS), "SECTIONS:"]
    for i, s in enumerate(sections, 1):
        parts.append(f"[s{i}] {s['title']}: {s['text']}")
    if links:
        parts += ["CALLS BETWEEN SECTIONS (count):", *links]
    return "\n".join(parts) + "\n"


def _known(rows: list[dict]) -> str:
    return " ".join(r["title"] + " " + r.get("capability", "") + " " + r.get("text", "") + " " +
                    " ".join(f + " " + s for f, s in r.get("roles", [])) for r in rows)


def display_title(nodes: dict, nid: str, got: dict | None) -> str:
    """``<model name> · <where in the repository>``; the program's title when there is no name."""
    node = nodes[nid]
    base = program_title(node)
    name = (got or {}).get("name") or ""
    if not name:
        return base
    path = str(node.get("path") or "")
    if path.endswith("#files"):
        where = (path[:-6] + "/ (files)") if path != ".#files" else "repository root files"
    elif "#" in path:
        home, n = path.split("#")
        parts = [p for p in nodes[node["parent"]].get("children") or []
                 if str(nodes[p].get("path") or "").split("#")[0] == home and str(nodes[p].get("path")).split("#")[-1].isdigit()]
        where = f"{home}/ (part {n} of {len(parts)})"
    else:
        where = path + ("" if (node.get("files") or []) == [path] else "/") if path not in ("", ".") else base
    return f"{name} · {where}"


def _counts(graph: Graph, group_of: dict[str, str]) -> dict[tuple[str, str], int]:
    out: dict[tuple[str, str], int] = {}
    for a, b in graph.edges:
        ga, gb = group_of.get(graph.page_of.get(a, "")), group_of.get(graph.page_of.get(b, ""))
        if ga and gb and ga != gb:
            out[(ga, gb)] = out.get((ga, gb), 0) + 1
    return out


# ---- the pass ----
class _Asker:
    """Ask the model once per distinct prompt: answers are kept by the prompt's digest, and each new
    one is written to ``host/forms.json`` at once, so a stopped pass loses no answer it was given."""

    def __init__(self, run_dir: Path, invoke: Callable[..., Any], model: str, config: Path, timeout: int,
                 overrides: dict[str, Any] | None, answers: dict[str, dict], previous: dict[str, Any]):
        self.run_dir, self.invoke, self.model, self.config = run_dir, invoke, model, config
        self.timeout, self.overrides, self.answers, self.previous = timeout, overrides, answers, previous
        self.asked = 0
        self.limit_tries = 0
        self.log: list[dict] = []
        self.lock = threading.Lock()

    def _keep(self, key: str, row: dict) -> None:
        with self.lock:
            self.answers[key] = row
            _write(self.run_dir, {"schema": SCHEMA, **{k: v for k, v in self.previous.items() if k != "schema"},
                                  "answers": self.answers})

    def __call__(self, task: str, prompt: str, judge: Callable[[Any], Any], basis: str = "") -> Any:
        key = _digest(prompt + basis)
        kept = self.answers.get(key)
        if kept is not None:
            try:
                return judge(kept["answer"])
            except (FormsError, ValueError, TypeError, AttributeError):
                pass
        attempt = 1
        while attempt <= ATTEMPTS:
            done = self.invoke(task=task, attempt=attempt, prompt=prompt, run_dir=self.run_dir, model=self.model,
                               config=self.config, timeout=self.timeout, csv_path=self.run_dir / "calls.csv",
                               overrides=self.overrides)
            self.log.append({"task": task, "attempt": attempt, "error": done.error, "usage": done.usage})
            if done.error == "provider_limit" and self.limit_tries < LIMIT_TRIES:
                self.limit_tries += 1
                time.sleep(LIMIT_PAUSE_SECONDS)
                continue
            self.asked += 1
            if not done.error:
                try:
                    got = judge(done.value)
                except (FormsError, ValueError, TypeError, AttributeError):
                    got = None
                if got is not None:
                    self._keep(key, {"task": task, "answer": done.value, "usage": done.usage})
                    return got
            attempt += 1
        return None


def _pool_map(jobs: int, fn: Callable[[str], Any], items: list[str]) -> list[Any]:
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        return list(pool.map(fn, items))


def run(run_dir: Path, *, invoke: Callable[..., Any], model: str, config: Path, timeout: int,
        overrides: dict[str, Any] | None, jobs: int = 4) -> dict[str, Any]:
    """Ask, check and store every page's, section's and the repository's overview.

    Pages first (in parallel), then the sections from their pages, then the repository from
    the sections. A prompt answered before (this run, or the ``--update`` source run) is not
    asked again; a page whose answer fails twice has no overview and keeps its path as title."""
    from cbe.records import frozen_sources

    catalog_path = run_dir / "catalog.json"
    if not catalog_path.is_file():
        raise FormsError("the overviews need a rendered run (catalog.json is missing)")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    nodes = catalog["nodes"]
    if not any(row.get("fg") == "page" for row in nodes.values()):
        raise FormsError("the overviews are written for a --groups files run; this run has no file pages")
    state = json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))
    repo = Path(state.get("repo") or run_dir).name
    context = json.loads((run_dir / "context.json").read_text(encoding="utf-8"))
    paths = sorted({_path(u) for u in catalog["units"].values()} - {""})
    graph = Graph(catalog, frozen_sources(context, [p for p in paths if p in catalog.get("files", {})]), repo)
    previous = load(run_dir) or {}
    answers = dict(_earlier_answers(state))
    answers.update(previous.get("answers") or {})
    ask = _Asker(run_dir, invoke, model, config, timeout, overrides, answers, previous)
    items = {pid: PageInput(graph, pid) for pid in graph.pages}
    got_pages = dict(zip(graph.pages, _pool_map(jobs, lambda p: ask(f"forms_{p}", items[p].prompt(),
                                                                    lambda a, p=p: check(a, items[p]), items[p].basis),
                                                graph.pages)))
    pages = {p: {**g, "units": units_digest(items[p].uids)} for p, g in got_pages.items() if g is not None}
    sections = _sections(graph, pages, ask, jobs)
    repo_view = _repository(graph, pages, sections, ask)
    data = {"schema": SCHEMA, "model": model, "pages_total": len(graph.pages), "pages": pages, "sections": sections,
            "repo": repo_view, "answers": answers, "calls": (previous.get("calls") or []) + ask.log}
    path = _write(run_dir, data)
    totals = totals_of(data)
    return {"pages": len(graph.pages), "written": len(pages), "sections": len(sections),
            "repo_overview": bool((repo_view or {}).get("overview")), "asked": ask.asked,
            "kept_sentences": totals["kept"], "sentences": totals["sentences"], "path": str(path)}


def _write(run_dir: Path, data: dict) -> Path:
    path = overlay_path(run_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    temporary.replace(path)
    return path


def _earlier_answers(state: dict[str, Any]) -> dict[str, dict]:
    """The answers of the run ``--update`` started from: a prompt that did not change is not asked again."""
    source = (state.get("update_from") or {}).get("run_dir")
    data = load(Path(source)) if source and Path(source).is_dir() else None
    return (data or {}).get("answers") or {}


def _sections(graph: Graph, pages: dict, ask: _Asker, jobs: int) -> dict[str, dict]:
    nodes = graph.nodes
    multi = [s for s, row in nodes.items() if row.get("fg") == "section" and len(row.get("children") or []) >= 2]
    counts = _counts(graph, {p: p for p in graph.pages})

    def one(sid: str) -> tuple[str, dict | None]:
        kids = [k for k in nodes[sid]["children"] if nodes[k].get("fg") == "page"]
        rows = [_page_row(nodes, k, pages.get(k) or {}) for k in kids]
        links = [f"p{kids.index(x) + 1} -> p{kids.index(y) + 1}: {c}" for (x, y), c in sorted(counts.items())
                 if x in kids and y in kids]
        text = section_prompt(graph.repo, nodes[sid].get("path") or "(root)", rows, links)
        return sid, ask(f"forms_{sid}", text, lambda a: _check_parents(a, rows, "p", _known(rows)))
    return {sid: got for sid, got in _pool_map(jobs, one, multi) if got is not None}


def _repository(graph: Graph, pages: dict, sections: dict, ask: _Asker) -> dict | None:
    nodes = graph.nodes
    root = next(n for n, row in nodes.items() if row.get("fg") == "root")
    secs = [s for s in nodes[root].get("children") or [] if nodes[s].get("fg") == "section"]
    if not secs:
        return None
    rows = []
    for sid in secs:
        if sid in sections and sections[sid]["overview"]:
            text = " ".join(r["s"] for r in sections[sid]["overview"])
        else:
            kids = nodes[sid].get("children") or []
            text = " ".join(f"{display_title(nodes, k, pages.get(k))}: {((pages.get(k) or {}).get('capability') or {}).get('s', '')}"
                            for k in kids[:6])
        rows.append({"id": sid, "title": program_title(nodes[sid]), "text": text})
    group_of = {p: nodes[p]["parent"] for p in graph.pages}
    counts = _counts(graph, group_of)
    links = [f"s{secs.index(x) + 1} -> s{secs.index(y) + 1}: {c}" for (x, y), c in sorted(counts.items())
             if x in secs and y in secs]
    return ask("forms_repository", repo_prompt(graph.repo, rows, links),
               lambda a: _check_parents(a, rows, "s", _known(rows)))


def totals_of(data: dict) -> dict[str, int]:
    reports = [p.get("report") or {} for p in (data.get("pages") or {}).values()]
    reports += [s.get("report") or {} for s in (data.get("sections") or {}).values()]
    reports += [(data.get("repo") or {}).get("report") or {}]
    return {"sentences": sum(r.get("sentences", 0) for r in reports), "kept": sum(r.get("kept", 0) for r in reports)}
