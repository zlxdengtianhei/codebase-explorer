"""The help lists what is used every day; the commands it leaves out go on working."""
from __future__ import annotations

import re

import pytest

from cbe import cli

HIDDEN = {(): ["context"], ("graph",): ["query", "capabilities"], ("host",): []}
SHOWN = {(): ["generate", "host", "graph", "languages", "find", "query", "source", "stale", "site", "video"],
         ("graph",): ["setup", "build"], ("host",): ["plan", "next", "submit", "resume", "retry", "render", "verify", "cost"]}


def _help(capsys, *words: str) -> str:
    with pytest.raises(SystemExit) as exc:
        cli.main([*words, "--help"])
    assert exc.value.code == 0
    return capsys.readouterr().out


@pytest.mark.parametrize("parent", list(HIDDEN), ids=lambda parent: parent[0] if parent else "cbe")
def test_the_list_holds_the_daily_commands_only(capsys, parent):
    listed = re.findall(r"(?m)^    ([a-z][a-z-]*)(?:\s|$)", _help(capsys, *parent))
    assert set(SHOWN[parent]) <= set(listed) and not set(HIDDEN[parent]) & set(listed)
    head = _help(capsys, *parent).split("positional arguments")[0]
    assert not [name for name in HIDDEN[parent] if re.search(rf"[{{,]{name}[,}}]", head)]


@pytest.mark.parametrize("words", [(*parent, name) for parent, names in HIDDEN.items() for name in names], ids=" ".join)
def test_a_command_that_is_not_listed_still_has_its_help(capsys, words):
    text = _help(capsys, *words)
    assert text.startswith("usage: cbe " + " ".join(words)) and "\n\n" in text


def test_the_help_says_where_the_rest_is(capsys):
    assert "docs/reference.md" in _help(capsys)
