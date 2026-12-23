"""The Markdown subset CBE writes, as HTML: headings, paragraphs, lists, fenced code, pipe tables,
code spans, bold and links.

CBE's own text (unit explanations, overviews, BUILD.md) uses only this subset, so the site needs no
Markdown dependency. Anything outside it prints as escaped text, never as raw HTML.
"""

from __future__ import annotations

import html
import re
from typing import Callable

_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)
_LINK = re.compile(r"\[((?:\\.|[^\]\\])+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ESCAPED = re.compile(r"\\([\\`*_{}\[\]()#+\-.!<>|])")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")

Href = Callable[[str], str]


def inline(text: str, href: Href | None = None) -> str:
    """One line or paragraph of Markdown as inline HTML. ``href`` maps a link target (the
    run's ``nodes/<id>.md`` links become site links); without it links keep their target."""
    out, start = [], 0
    for match in _CODE.finditer(text):
        out.append(_prose(text[start:match.start()], href))
        out.append(f"<code>{html.escape(match.group(2).strip(' ') or match.group(2))}</code>")
        start = match.end()
    out.append(_prose(text[start:], href))
    return "".join(out)


def _prose(text: str, href: Href | None) -> str:
    links: list[str] = []

    def keep(match: re.Match) -> str:
        target = href(match.group(2)) if href else match.group(2)
        label = _unescape(match.group(1))
        links.append(f'<a href="{html.escape(target, quote=True)}">{_bold(html.escape(label))}</a>')
        return f"\x00{len(links) - 1}\x00"

    text = _LINK.sub(keep, text)
    text = _bold(html.escape(_unescape(text), quote=False))
    return re.sub(r"\x00(\d+)\x00", lambda m: links[int(m.group(1))], text)


def _unescape(text: str) -> str:
    return _ESCAPED.sub(r"\1", text)


def _bold(text: str) -> str:
    return _BOLD.sub(r"<strong>\1</strong>", text)


def block(text: str, href: Href | None = None, shift: int = 0, ids: Callable[[str], str] | None = None) -> str:
    """A Markdown document or fragment as HTML. Headings move down ``shift`` levels (at most h6);
    ``ids(heading text)`` gives a heading its id."""
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE.match(line)
        if fence:
            body = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence.group(1)):
                body.append(lines[i])
                i += 1
            out.append("<pre><code>" + html.escape("\n".join(body)) + "</code></pre>")
            i += 1
            continue
        heading = _HEADING.match(line)
        if heading:
            level = min(6, len(heading.group(1)) + shift)
            hid = ids(heading.group(2)) if ids else ""
            attr = f' id="{html.escape(hid, quote=True)}"' if hid else ""
            out.append(f"<h{level}{attr}>{inline(heading.group(2), href)}</h{level}>")
            i += 1
            continue
        if _ITEM.match(line):
            i = _list(lines, i, out, href)
            continue
        if line.lstrip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{3,}", lines[i + 1]):
            i = _table(lines, i, out, href)
            continue
        if not line.strip():
            i += 1
            continue
        para = [line.strip()]
        i += 1
        while i < len(lines) and lines[i].strip() and not (_FENCE.match(lines[i]) or _HEADING.match(lines[i])
                                                           or _ITEM.match(lines[i])):
            para.append(lines[i].strip())
            i += 1
        out.append(f"<p>{inline(' '.join(para), href)}</p>")
    return "\n".join(out)


def _list(lines: list[str], i: int, out: list[str], href: Href | None) -> int:
    """Nested bullet or numbered list; deeper indentation opens a nested list."""
    stack: list[tuple[int, str]] = []
    while i < len(lines):
        item = _ITEM.match(lines[i])
        if not item:
            if lines[i].strip() and lines[i].startswith(" ") and out[-1].endswith("</li>"):  # a wrapped item line
                out[-1] = out[-1][:-5] + " " + inline(lines[i].strip(), href) + "</li>"
                i += 1
                continue
            break
        indent = len(item.group(1).expandtabs(4))
        tag = "ol" if re.match(r"\s*\d", lines[i]) else "ul"
        while stack and indent < stack[-1][0]:
            out.append(f"</{stack.pop()[1]}>" + ("</li>" if stack else ""))
        if not stack or indent > stack[-1][0]:
            if stack:
                out[-1] = out[-1][:-5]  # the nested list goes inside the open item
            out.append(f"<{tag}>")
            stack.append((indent, tag))
        out.append(f"<li>{inline(item.group(2), href)}</li>")
        i += 1
    while stack:
        indent, tag = stack.pop()
        out.append(f"</{tag}>" + ("</li>" if stack else ""))
    return i


def _table(lines: list[str], i: int, out: list[str], href: Href | None) -> int:
    def cells(row: str) -> list[str]:
        return [cell.strip() for cell in row.strip().strip("|").split("|")]

    head = cells(lines[i])
    rows = ["<table><thead><tr>" + "".join(f"<th>{inline(c, href)}</th>" for c in head) + "</tr></thead><tbody>"]
    i += 2
    while i < len(lines) and lines[i].lstrip().startswith("|"):
        rows.append("<tr>" + "".join(f"<td>{inline(c, href)}</td>" for c in cells(lines[i])) + "</tr>")
        i += 1
    out.append("".join(rows) + "</tbody></table>")
    return i
