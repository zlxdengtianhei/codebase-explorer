"""Check the update examples in the documentation against the CLI."""
import re
import shlex
from pathlib import Path

import pytest

from cbe import cli


ROOT = Path(__file__).resolve().parent.parent
PAGES = ["CHANGELOG.md", "README.md", "README.zh-CN.md", *(str(path.relative_to(ROOT)) for path in sorted((ROOT / "docs").glob("*.md"))),
         *(str(path.relative_to(ROOT)) for path in sorted((ROOT / "plugin").rglob("*.md")))]


def _commands(text: str) -> list[str]:
    """The ``cbe generate`` lines of a text that name a repository: in backquotes, or a line of a code block."""
    text = re.sub(r"\\\n\s*", " ", text)  # a command written over several lines
    found = re.findall(r"(?s)`(cbe generate [^`]+)`", re.sub(r"(?ms)^\s*```.*?^\s*```", "", text))
    found += re.findall(r"(?m)^\s*(cbe generate [^#\n]+)", "\n".join(re.findall(r"(?ms)^\s*```\w*\n(.*?)^\s*```", text)))
    return [" ".join(command.split()) for command in found if not command.split()[2].startswith("-")]


@pytest.mark.parametrize("page", PAGES)
def test_every_update_command_of_the_docs_can_be_run_as_it_is_written(page):
    commands = [command for command in _commands((ROOT / page).read_text(encoding="utf-8")) if "--update" in command]
    parser = cli.build_parser()
    for command in commands:
        words = [f"/abs/{word}" if word in {"RUN", "GRAPH"} else word for word in shlex.split(command)[1:]]
        args = parser.parse_args(words)
        assert args.command == "generate" and args.model, f"{page}: {command}"
    assert commands or page not in {"CHANGELOG.md", "README.md", "README.zh-CN.md", "docs/reference.md", "docs/running.md"}
