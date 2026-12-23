"""What each task's author is told: the rules and task bodies for every task kind."""

from __future__ import annotations

import json
from pathlib import Path

from cbe import guidance, parts, symbols
from cbe.token_budget import count_text_tokens


TOOL_FREE_RULES = """You document source code in one response. Use only supplied source and signatures. Never use tools or ask to read files. Return exactly one JSON object, no Markdown fences. Separate observed syntax from inferred behavior; state uncertainty instead of inventing runtime facts. Be concise. Paths identify files; do not repeat source passages."""

FILE_TASK_RULES = (
    "Read every listed source file completely with your file-reading tool; page through long files. "
    "Use only those source files and the supplied signatures. "
    "Do not open other source files, execute repository code, search the web, or modify the repository. "
    "Use your file-reading tool for the listed files and your file-writing tool for the result file. "
    "Do not run shell commands, scripts, or interpreters, not even to assemble or check the JSON: "
    "in the user's harness each one asks for permission, and this task does not need them. "
    "(If your harness has no file-reading or file-writing tool, use the plainest command that reads or writes that one file.) "
    "Separate observed syntax from inferred behavior; state uncertainty instead "
    "of inventing runtime facts. Be concise.")
#: A part of a long file: only the listed line spans are read, never the whole file.
PART_TASK_RULES = FILE_TASK_RULES.replace(
    "Read every listed source file completely with your file-reading tool; page through long files. ",
    "Read only the listed line spans of the listed file with your file-reading tool. ")
NO_FILE_RULES = (
    "Everything you need is in this file. Do not read source files, run code, search the web, or modify "
    "the repository. Do not invent details that the supplied material does not show.")

#: The writing rules of a detail answer (Module 4 ``guidance.py``): methods and
#: judgment criteria first, 4 explanation forms, soft token signals last (no hard truncation).
DETAIL_STYLE = guidance.get_role_guidance("detail_author").render_instructions(heading="DETAIL STYLE:")


def symbol_lines(paths: list[str], inventory: dict[str, dict], table: list[dict],
                 part: dict | None = None) -> list[str]:
    """The numbered symbol list: one line per symbol, grouped by file."""
    rows_by_path: dict[str, list[dict]] = {}
    for row in table:
        rows_by_path.setdefault(row["path"], []).append(row)
    lines = []
    for path in paths:
        entry = inventory[path]
        shown = f"part {part['index']} of {part['count']}, " if part else ""
        lines.append(f"== {path} ({shown}{entry.get('tokens', 0)} tokens)"
                     + (" [empty file: no symbols]" if entry.get("known_empty") else ""))
        for row in rows_by_path.get(path, []):
            spans = ",".join(f"{a}-{b}" for a, b in row["lines"])
            lines.append(f"{row['n']} {row['kind']} {row['name']} L{spans}")
    return lines


def gap_note(gaps: list[dict], invalid: list[dict], problem: str | None = None) -> str:
    """The text a gap-fill ask carries: only what is still missing."""
    lines = ["", "FOLLOW-UP: the units returned earlier for this batch were accepted and are kept. "
             "Do not repeat them."]
    if problem:
        lines.append(f"The last answer could not be used: {problem}")
    if invalid:
        lines.append("These units were rejected; return each again, corrected:")
        lines += [f"- h={row['h']}: {row['why']}" for row in invalid]
    if gaps:
        lines.append("These functions, methods or classes still have no detail:")
        lines += [f"{row['n']} {row['kind']} {row['name']} ({row['path']})" for row in gaps]
    lines.append("Return the same JSON shape with only these units, using the same symbol numbers.")
    return "\n".join(lines)


def _detail_header() -> list[str]:
    return [
        "You build short structured detail units for a code-documentation pipeline. "
        "Use ONLY the supplied source; never invent runtime behavior.",
        "",
        "OUTPUT: exactly one JSON object, no Markdown fences, no commentary:",
        '{"units":[{"h":[12],"explain":"..."},{"h":[20,21,22],"title":"parse entrypoints","explain":"..."}],'
        '"notes":"optional"}',
        "",
        "SYMBOLS below are numbered. Refer to a symbol only by its number; never write a name or "
        "path where a number is asked for.",
        "",
        "units: objects with these fields",
        "  h (list of symbol numbers): the symbols this unit explains. One number: the unit is that "
        "symbol. Several numbers: one grouped unit that explains them together; give it a short "
        "'title'. A number may appear in one unit only.",
        "  title (string, grouped units only): a short name for the group.",
        "  explain (string): the detail, written as DETAIL STYLE below requires.",
        "Do NOT emit 'source', a kind, an id or any line-range field: the program derives them from "
        "the numbered symbols.",
        "",
        DETAIL_STYLE,
    ]


def detail_prompt(paths: list[str], inventory: dict[str, dict], *,
                  chunks: list[dict] | None = None,
                  source_root: Path | None = None,
                  context_diagnostics: list[dict] | None = None,
                  issues: list[str] | None = None,
                  embed: bool = True, part: dict | None = None) -> str:
    """One detail task for a reading batch (``part``: one part of a file over the limit).

    ``embed=True`` is the tool-free script driver: each file's source is inlined
    once. ``embed=False`` is the host-agent driver: the prompt lists the absolute
    file paths and chunk line ranges instead, so the text is not sent twice."""
    table = symbols.batch_table(paths, inventory, only=part["ids"] if part else None)
    header = _detail_header()
    if issues:
        header.append("Correct these review findings without broadening claims: "
                      + json.dumps(issues, ensure_ascii=False))
    body: list[str] = ([part["note"].rstrip("\n"), ""] if part else [])
    body += ["SYMBOLS (this batch; number, kind, name, source lines):",
             *symbol_lines(paths, inventory, table, part), ""]
    if context_diagnostics:
        body += ["SOURCE CONTEXT NOTES (program diagnostics, not model evidence):",
                 json.dumps(context_diagnostics[:10], ensure_ascii=False), ""]
    body += _source_blocks(paths, inventory, chunks, source_root, embed,
                           only=set(part["ids"]) if part else None, part=part)
    return "\n".join(header + body)


def gap_detail_prompt(paths: list[str], inventory: dict[str, dict], gaps: list[dict],
                      *, chunks: list[dict] | None = None,
                      source_root: Path | None = None,
                      invalid: list[dict] | None = None,
                      problem: str | None = None,
                      embed: bool = True) -> str:
    """A gap-fill ask: the missing symbols only, with only their own source blocks.

    Design 2.2: a re-ask never resends the whole batch, and a fresh, short
    instruction keeps the fixed overhead small. The numbers stay the batch's
    numbers, so the answer decodes against the same table."""
    by_id = {chunk["id"]: chunk for chunk in chunks or []}
    header = [
        "You write the detail that is still missing for a code-documentation pipeline. "
        "Use ONLY the supplied source; never invent runtime behavior.",
        "",
        'OUTPUT: exactly one JSON object, no Markdown fences: '
        '{"units":[{"h":[12],"explain":"..."},{"h":[20,21],"title":"...","explain":"..."}]}',
        "Name symbols by the numbers below only. One unit per symbol, or one grouped unit whose "
        "sentence names every symbol in it.",
        "Soft signal: 1 to 3 sentences, about 25 to 60 tokens (around 100 when the source branches; "
        "around 60 without a branch). Never drop a condition to fit a length number. "
        "First sentence: what the symbol does and what it returns or changes; then the one "
        "or two conditions that matter most, as 'when X, it does Y'. Start with the subject; do not "
        "restate the signature or parameter types. Do not write call relations.",
        "",
        "SYMBOLS STILL WITHOUT A DETAIL (number, kind, name):",
    ]
    body = list(header)
    for row in gaps:
        body.append(f"{row['n']} {row['kind']} {row['name']}")
    body.append("")
    body += gap_note(gaps, invalid or [], problem).splitlines()[1:]
    body.append("")
    if embed:
        body.append("SOURCE OF THESE SYMBOLS (verbatim):")
        for row in gaps:  # every chunk of the symbol: a long declaration is cut into ``::s<N>`` segments
            text = "".join((by_id.get(sid) or {}).get("text") or "" for sid in row.get("ids") or [row["id"]])
            body += [f"==== {row['path']} :: {row['name']} ====",
                     text or "(source text was not available; describe only the listed symbol)"]
    else:
        body.append("SOURCE FILES AND LINES (read only these spans):")
        for row in gaps:  # every segment's span, as the embedded branch carries every segment's text
            found = [by_id[sid] for sid in row.get("ids") or [row["id"]] if sid in by_id]
            target = str((source_root or Path(".")) / row["path"])
            span = ",".join([f"L{chunk['start_line']}-L{chunk['end_line']}" for chunk in found]
                            or [f"L{a}-L{b}" for a, b in row["lines"]])
            body.append(f"- {target} ({span})")
    return "\n".join(body)


def _source_blocks(paths: list[str], inventory: dict[str, dict], chunks: list[dict] | None,
                   source_root: Path | None, embed: bool,
                   only: set[str] | None = None, part: dict | None = None) -> list[str]:
    """The source part of a detail prompt: whole files, or listed paths and spans."""
    if embed and part:
        return ["SOURCE (verbatim; the program derives all line ranges, so the model never needs to emit one):",
                parts.source_text(paths[0], chunks or [], set(part["ids"]))]
    if embed:
        out = ["SOURCE (verbatim; the program derives all line ranges, so the model "
               "never needs to emit one):"]
        for path in paths:
            text = parts.without_tests(path, chunks or []) or ""
            if source_root is not None and not text:
                try:
                    text = (source_root / path).read_bytes().decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    pass
            if not text:
                rows = sorted((c for c in (chunks or []) if c.get("path") == path),
                              key=lambda c: (c.get("start_byte") or 0, c.get("start_line") or 0))
                text = "".join(c.get("text") or "" for c in rows)
            note = text or ("(this file is empty: it has no source text, no inventory id and needs no unit)"
                            if inventory.get(path, {}).get("known_empty")
                            else "(source text was not available; describe only the listed symbols)")
            out += [f"==== FILE {path} ====", note]
        return out
    out = ["SOURCE FILES (read each listed file completely; read no other file):"
           if not part else "SOURCE FILES (one part of a long file: read only the listed line spans, not the whole file; read no other file):"]
    for path in paths:
        rows = [chunk for chunk in (chunks or []) if chunk.get("path") == path
                and (only is None or chunk["id"] in only)]
        shown = [chunk for chunk in rows if not chunk.get("index_only")]
        target = str((source_root or Path(".")) / path)
        if rows:
            spans = ", ".join(f"L{chunk['start_line']}-L{chunk['end_line']}" for chunk in shown)
            out.append(f"- {target} ({spans})" + ("" if part or len(shown) == len(rows) else
                       ": read only these lines; the rest of the file is test code, which is not explained"))
        else:
            out.append(f"- {target}")
    return out


def embedded_source_tokens(paths: list[str], chunks: list[dict] | None,
                           source_root: Path | None, only: set[str] | None = None,
                           part: dict | None = None) -> int:
    """Program count of the source text a prompt puts in front of the model."""
    if part and only is None:
        return count_text_tokens(parts.source_text(paths[0], chunks or [], set(part["ids"])))
    total = 0
    for path in paths:
        text = (parts.without_tests(path, chunks or []) or "") if only is None else ""
        if source_root is not None and not text:
            try:
                text = (source_root / path).read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                pass
        if not text:
            text = "".join(c.get("text") or "" for c in (chunks or [])
                           if c.get("path") == path
                           and (only is None or c.get("id") in only))
        elif only is not None:
            text = "".join(c.get("text") or "" for c in (chunks or [])
                           if c.get("path") == path and c.get("id") in only)
        total += count_text_tokens(text)
    return total


LAYER_INSTRUCTIONS = guidance.get_role_guidance("layer_architect").render_instructions()


def layer_prompt(level: int, blocks: list[str], member_noun: str,
                 member_count: int | None = None, expected_groups: int | None = None) -> str:
    """One layer task: the instruction plus this chunk's member blocks."""
    hint = ""
    if member_count and expected_groups:
        hint = (f"\nThis chunk has {member_count} members; expect about {expected_groups} groups "
                f"of 2 to 12 members each.\n")
    return (LAYER_INSTRUCTIONS + f"\nThis is layer {level}; its members are {member_noun}.{hint}\n\nMEMBERS:\n\n"
            + "\n\n".join(blocks))


GROUP_UPDATE_INSTRUCTIONS = """BRING THESE GROUPS UP TO DATE. The code changed under a finished code map. Each group below has the text it was published with, and what changed in it: members marked [new], [changed] or [gone]. You see no source code.

For each group, decide whether its text is still true and still covers what the group does.
- It is: answer {"group": "G1", "unchanged": true}. Most small code changes end here.
- It is not: change only the sentences the change made wrong or incomplete, and keep the rest word for word. Keep the title unless it no longer names the work.
- It has no text yet (a new group): write all three.
- A group marked "may be divided" holds more members than one page should. If its members do two or three different jobs, answer with one object per job, each with "members": every member (m1, m2 ...) in exactly one of them, at least two in each; the part that continues the old group keeps its title. If the members do one job, answer with one object and no "members".

Text: title 2 to 6 words; capability one sentence (about 25 words); summary 2 or 3 sentences. Prose, not a listing: no call counts, symbols, file paths or labels in the sentences. Do not say that something was added or changed; describe what the group does now.

Answer with one JSON object and nothing else, every group exactly once unless you divide it:
{"groups": [{"group": "G1", "unchanged": true}, {"group": "G2", "title": "...", "capability": "...", "summary": "..."}]}
"""


def group_update_prompt(level: int, blocks: list[str]) -> str:
    noun = "functions, methods and classes" if level == 1 else "groups from the layer below"
    return (GROUP_UPDATE_INSTRUCTIONS + f"\nThis is layer {level}; the members are {noun}.\n\nGROUPS:\n\n"
            + "\n\n".join(blocks))


ROUTE_INSTRUCTIONS = """CHOOSE THE PART OF THE MAP EACH NEW FILE BELONGS TO. A finished code map got new source files, and the calls it knows do not say where they belong. Below, each new file (F1, F2 ...) has a title and one sentence for each group made of it; each part of the map (P1, P2 ...) has its title and one sentence. You see no source code.

For each file, choose the one part whose job is closest to what the file does. Judge by the work described, not by shared words or folders. A file goes to one part as a whole.

Answer with one JSON object and nothing else, every file exactly once:
{"files": [{"file": "F1", "part": "P2"}]}
"""


def route_prompt(files: list[str], parts: list[str]) -> str:
    return ROUTE_INSTRUCTIONS + "\nNEW FILES:\n\n" + "\n".join(files) + "\n\nPARTS OF THE MAP:\n\n" + "\n".join(parts)


OVERVIEW_INSTRUCTIONS = """You write the whole-repository page of a code map. You see no source code: you see the top-level groups of the map, each with one sentence and a short summary.

Write 3 to 6 sentences, about 300 to 500 tokens, that answer:
- who uses this code and what problem it solves;
- what the top-level groups offer together;
- where a reader should start reading this map, and in what order to go deeper.

Do not list the groups one by one; say how they make up the whole. Do not invent behavior that the supplied summaries do not show.

Answer with one JSON object and nothing else:
{"overview": "..."}
"""


def overview_prompt(repo: str, blocks: list[str], earlier: str | None = None) -> str:
    """``earlier`` is the overview the map has, when groups under it changed since."""
    again = ("" if not earlier else "\nThe map already has the overview below; the groups marked [changed] are new or "
             'changed since it was written. If it is still true and complete, answer {"unchanged": true}. '
             "Otherwise change only what they made wrong or incomplete.\n\nOVERVIEW NOW:\n\n" + earlier + "\n")
    return (OVERVIEW_INSTRUCTIONS + f'\nThe repository is "{repo}".\n{again}\nTOP-LEVEL GROUPS:\n\n'
            + "\n\n".join(blocks))


def review_prompt(units: dict | None, detail_task: str) -> str:
    """An independent reader checks one batch's accepted units against the same source."""
    return ("TASK: Check these structured detail units against the source. Return JSON "
            "{\"decision\":\"accepted\" or \"needs_repair\",\"issues\":[...]} . issues is a list of "
            "strings, not objects: one sentence per issue that names the unit id and the problem, for "
            "example \"flask/app.py::method::Flask.run::123: says X but the code does Y\". Only report "
            "material unsupported or missing behavior, a wrong condition or failure surface, or a "
            "unit attributed to the wrong symbol. Do not judge writing style. For example: "
            '\"issues\": [\"pkg/jobs.py::method::Pool.submit::12: says X but the code does Y\"].\n'
            "DOCUMENTATION (structured units): " + json.dumps(units, ensure_ascii=False) + "\n\n" + detail_task)
