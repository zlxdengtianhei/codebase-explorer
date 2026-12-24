"""What the next release removes says so on stderr in this one, and only when it is used."""
from __future__ import annotations

import importlib
import json
import re
import shlex
from pathlib import Path

import pytest

from cbe import build_facts, cli, group_check, host_run
from cbe.ask import ask_report, find_report
from test_host_run import _drive, _graph_for, _graph_with_dataflow, _repo

RUN, REPO = "{run}", "{repo}"
RENDER = ["host", "render", "--run-dir", RUN]
GENERATE = ["generate", REPO, "--model", "example/model"]
#: name: (command line, what the line on stderr names, what it says to use)
USES = {
    "render wide": ([*RENDER, "--pages", "wide"], "`--pages wide`", "`--pages budget`"),
    "render sections-checked": ([*RENDER, "--pages=sections-checked"], "`--pages sections-checked`", "`--pages sections`"),
    "name-check": (["host", "name-check", "--run-dir", RUN, "--model", "m"], "`cbe host name-check`", "`cbe host render --pages sections`"),
    "update-graph": (["host", "update-graph", "--run-dir", RUN, "--graph", "{graph}"], "`cbe host update-graph`", "`cbe graph build REPO --output GRAPH`"),
    "explain-depth": ([*GENERATE, "--explain-depth"], "`--explain-depth`", "without it"),
    "explain-depth share": ([*GENERATE, "--explain-depth", "0.05"], "`--explain-depth`", "without it"),
    "plan build-facts": (["host", "plan", REPO, "--run-dir", "{new}", "--build-facts"], "`--build-facts`", "`--build-page`"),
    "generate build-facts": ([*GENERATE, "--build-facts"], "`--build-facts`", "`--build-page`"),
    "generate build-facts, shortened": ([*GENERATE, "--build-f"], "`--build-facts`", "`--build-page`"),
    "build-facts": (["build-facts", REPO], "`cbe build-facts`", "`cbe generate --build-page`"),
    "ask": (["ask", "--run-dir", RUN, "reserve"], "`cbe ask`", "`cbe query`"),
    "ask --list": (["ask", "--list", "--run-dir", RUN, "reserve"], "`cbe ask --list`", "`cbe find`"),
}
#: What people run every day, and the options beside the ones that go.
KEPT = [["host", "plan", REPO, "--run-dir", "{new}"], ["host", "plan", REPO, "--run-dir", "{new}", "--update", RUN],
        ["host", "plan", REPO, "--run-dir", "{new}", "--build-page"], ["host", "status", "--run-dir", RUN],
        ["host", "next", "--run-dir", RUN], ["host", "verify", "--run-dir", RUN], RENDER,
        *([*RENDER, "--pages", mode] for mode in ("budget", "group", "sections")), GENERATE, [*GENERATE, "--build-page"],
        ["find", "--run-dir", RUN, "reserve"], ["query", "--run-dir", RUN, "main"], ["stale", "--run-dir", RUN],
        ["source", "--run-dir", RUN, "--id", "src/pkg/cli.py::function::main"], ["languages"]]


@pytest.fixture
def call(tmp_path, monkeypatch, capsys):
    """Run one command line on a finished run; the two that ask a model are replaced by a record of their options."""
    repo = _repo(tmp_path)
    graph = _graph_for(repo, ["src/pkg/jobs.py", "src/pkg/cli.py"])
    (tmp_path / "graph.json").write_text(json.dumps(graph))
    run = tmp_path / "run"
    host_run.plan(repo, run, graph_path=tmp_path / "graph.json")
    _drive(run)
    (run / group_check.NAME_CHECK_FILE).write_text('{"promote": []}')
    (tmp_path / "graph.json").write_text(json.dumps(_graph_with_dataflow(graph)))
    monkeypatch.setattr(importlib.import_module("cbe.generate"), "generate", lambda repo, run_dir, **options: {
        "status": "complete", **{name: options[name] for name in ("explain_depth", "build_facts", "build_tokens")}})
    monkeypatch.setattr(group_check, "run", lambda run_dir, **options: {"checked_with": options["model"]})
    places = {"run": run, "repo": repo, "new": tmp_path / "new", "graph": tmp_path / "graph.json"}
    capsys.readouterr()

    def run_it(words):
        code = cli.main([word.format(**places) for word in words])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    run_it.run, run_it.repo = run, repo
    return run_it


@pytest.mark.parametrize("name", USES)
def test_each_use_prints_one_line_that_names_what_to_use(call, name):
    words, what, instead = USES[name]
    code, _, err = call(words)
    told = [line for line in err.splitlines() if "deprecated" in line]
    assert code == 0 and len(told) == 1
    assert re.fullmatch(rf"warning: {re.escape(what)} is deprecated and will be removed in the next release; use .+ instead", told[0])
    assert instead in told[0].split("; use ", 1)[1]


def test_two_uses_in_one_call_print_two_lines(call):
    code, out, err = call([*GENERATE, "--explain-depth", "0.1", "--build-facts"])
    assert code == 0 and json.loads(out)["explain_depth"] == 0.1 and json.loads(out)["build_facts"] is True
    assert err.count("is deprecated") == 2


@pytest.mark.parametrize("words", KEPT, ids=lambda words: " ".join(words[:2] + words[4:]))
def test_nothing_else_prints_it(call, words):
    code, _, err = call(words)
    assert code == 0 and "deprecated" not in err


def test_a_run_that_holds_such_a_setting_renders_without_the_line(call):
    call([*RENDER, "--pages", "wide"])
    code, _, err = call(RENDER)
    assert code == 0 and "deprecated" not in err
    assert json.loads((call.run / "catalog.json").read_text())["pages"]["mode"] == "wide"


def test_what_goes_still_does_its_work(call):
    assert call(["ask", "--run-dir", RUN, "reserve"])[1] == ask_report(call.run, "reserve")
    assert call(["ask", "--list", "--run-dir", RUN, "reserve"])[1] == find_report(call.run, "reserve", None, 10)
    assert json.loads(call(USES["name-check"][0])[1]) == {"checked_with": "m"}
    assert json.loads(call(USES["update-graph"][0])[1])["status"] == "updated"
    assert json.loads(call([*GENERATE, "--explain-depth"])[1])["explain_depth"] == 0.10
    for mode in ("wide", "sections-checked"):
        assert json.loads(call([*RENDER, "--pages", mode])[1])["verify"]
        assert json.loads((call.run / "catalog.json").read_text())["pages"]["mode"] == mode
    page = build_facts.render(call.repo.name, build_facts.extract(call.repo))
    assert call(["build-facts", REPO])[1] == page


def test_the_token_line_of_build_facts_stays_whole_and_last(call):
    """`--brief-tokens` without `--json` has always printed its JSON on stderr, so the warning goes before it."""
    facts = build_facts.extract(call.repo)
    tokens = build_facts.brief_tokens(call.repo.name, facts)
    code, out, err = call(["build-facts", REPO, "--brief-tokens"])
    warning, line = err.splitlines()
    assert code == 0 and warning.startswith("warning: ") and json.loads(line) == tokens
    assert out == build_facts.render(call.repo.name, facts)
    code, out, err = call(["build-facts", REPO, "--brief-tokens", "--json"])
    assert code == 0 and json.loads(out)["brief_tokens"] == tokens and err == warning + "\n"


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


def test_the_line_and_the_two_tables_name_the_same_commands_for_update_graph(call):
    told = call(USES["update-graph"][0])[2].split("; use ", 1)[1].removesuffix(" instead\n")
    assert all(command in told for command in ("`cbe graph build REPO --output GRAPH`",
                                               "`cbe generate REPO --model MODEL --update RUN --graph GRAPH`",
                                               "`cbe host plan REPO --update RUN --graph GRAPH`"))
    for page in ("CHANGELOG.md", "docs/reference.md"):
        assert told in (ROOT / page).read_text(encoding="utf-8").replace("Build the graph again with ", "")
