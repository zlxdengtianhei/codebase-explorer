"""The shipped skill's example commands and the output shapes it tells the host agent to read,
checked against the real CLI."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from cbe import cli, host_run, usage
from test_host_run import _answer, _drive, _repo

SKILL_DIR = Path(__file__).resolve().parents[1] / "plugin/skills/codebase-explorer"
GENERATE = SKILL_DIR / "references/generate.md"
PAGES = [SKILL_DIR / "SKILL.md", GENERATE, SKILL_DIR / "references/claude-code.md", SKILL_DIR / "references/codex.md"]
PLACEHOLDERS = {"NAME": "needle", "MODEL": "m", "RUN": "/abs/run", "ID": "unit-id", "TASK": "module_1", "SEARCH_TERM": "needle"}


def test_skill_frontmatter_follows_the_agent_skills_spec() -> None:
    """Keep the offline check aligned with skills-ref's metadata validation."""
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\n")
    frontmatter = text.split("---\n", 2)[1]
    fields = dict(line.split(":", 1) for line in frontmatter.splitlines() if line and not line[0].isspace())
    assert set(fields) <= {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
    assert {"name", "description"} <= set(fields)

    name = fields["name"].strip()
    assert 0 < len(name) <= 64
    assert name == name.lower() == SKILL_DIR.name
    assert not name.startswith("-") and not name.endswith("-") and "--" not in name
    assert all(character.isalnum() or character == "-" for character in name)
    assert 0 < len(fields["description"].strip()) <= 1024
    assert len(fields.get("compatibility", "")) <= 500


def _example_commands() -> list[str]:
    """Commands in sh blocks, plus inline commands that name a run or repository."""
    found = []
    for page in PAGES:
        text = page.read_text(encoding="utf-8")
        for block in re.findall(r"```sh\n(.*?)```", text, re.S):
            for line in re.sub(r"\\\n\s*", " ", block).splitlines():
                if line.strip().startswith("cbe "):
                    found.append(line.strip())
        found += re.findall(r"`(cbe [^`<]*--(?:run-dir|repo)[^`<]*)`", text)
    return found


def test_every_example_command_parses_with_the_real_cli() -> None:
    commands = _example_commands()
    assert {" ".join(c.split()[:3]) for c in commands} >= {
        "cbe host plan", "cbe host next", "cbe host submit", "cbe host import-usage", "cbe host cost",
        "cbe host verify", "cbe host resume", "cbe find --run-dir", "cbe generate ."}
    for line in commands:
        words = [PLACEHOLDERS.get(word, word) for word in shlex.split(line, comments=True)]
        cli.build_parser().parse_args(words[1:])


def test_example_commands_carry_no_quoted_text() -> None:
    """Claude Code asks before running a command whose quoted text it cannot check."""
    for line in _example_commands():
        assert '"' not in line and "'" not in line, line


def test_plan_takes_dot_but_run_lookup_needs_an_absolute_repo(tmp_path: Path, monkeypatch, capsys) -> None:
    repo = _repo(tmp_path)
    monkeypatch.chdir(repo)
    assert cli.main(["host", "plan", ".", "--review", "none", "--jobs", "2", "--host", "claude-code"]) == 0
    planned = json.loads(capsys.readouterr().out)
    assert Path(planned["run_dir"]).is_absolute()
    assert Path(planned["run_dir"]).is_relative_to(repo.resolve())
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["host", "resume", "--repo", "."])
    assert cli.main(["host", "resume", "--repo", str(repo)]) == 0


def test_submit_output_tells_acceptance_from_rejection(tmp_path: Path, capsys) -> None:
    run_dir = Path(host_run.plan(_repo(tmp_path), tmp_path / "run", review="none", jobs=1)["run_dir"])
    first = host_run.next_tasks(run_dir)["tasks"][0]
    Path(first["output_file"]).write_text(
        json.dumps(_answer({"kind": "module"}, Path(first["prompt_file"]).read_text())))
    accepted = host_run.submit(run_dir, first["task"])
    assert accepted["accepted"] is True and accepted["normalized"] is False and accepted["flags"] == []
    repeated = host_run.submit(run_dir, first["task"])
    assert repeated["accepted"] is True and repeated["already"] is True
    assert "normalized" not in repeated and "flags" not in repeated

    item = host_run.next_tasks(run_dir)["tasks"][0]
    Path(item["output_file"]).write_text('{"summary": ""}')
    assert cli.main(["host", "submit", "--run-dir", str(run_dir), "--task", item["task"]]) == 0
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["accepted"] is False
    assert rejected["error"].startswith("schema_error") and rejected["task_status"] == "pending"
    assert rejected["attempts"] == 1
    assert "normalized" not in rejected and "flags" not in rejected
    assert "reject" in (run_dir / "progress.log").read_text()

    again = host_run.next_tasks(run_dir)["tasks"]
    assert [row["task"] for row in again] == [item["task"]]
    assert again[0]["description"] == item["description"]
    assert again[0]["dispatch_message"] == item["dispatch_message"]
    assert rejected["error"][:60] in Path(again[0]["prompt_file"]).read_text()


def _transcript(directory: Path, name: str, description: str, output_tokens: int) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.meta.json").write_text(json.dumps({"description": description}))
    message = {"id": f"m-{name}", "model": "claude-sonnet-5-5", "usage": {
        "input_tokens": 1, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000,
        "output_tokens": output_tokens}}
    (directory / f"{name}.jsonl").write_text(json.dumps({"message": message}) + "\n")


def test_cost_needs_model_only_for_estimated_rows_and_adds_attempts(tmp_path: Path) -> None:
    run_dir = Path(host_run.plan(_repo(tmp_path), tmp_path / "run", review="none")["run_dir"])
    _drive(run_dir)
    tag = json.loads((run_dir / "host" / "state.json").read_text())["run_tag"]
    subagents = tmp_path / "claude" / "proj" / "session" / "subagents"
    _transcript(subagents, "agent-a1", f"cbe {tag} module_1", output_tokens=10)
    _transcript(subagents, "agent-a2", f"cbe {tag} module_1", output_tokens=30)
    imported = usage.import_usage(run_dir, "claude-code", tmp_path / "claude")
    assert imported["tasks_with_exact_usage"] == 1 and imported["subagent_transcripts"] == 2
    estimated = imported["tasks_without_exact_usage"]
    assert estimated and "module_1" not in estimated

    plain = usage.cost(run_dir)
    rows = {row["task"]: row for row in plain["tasks"]}
    assert rows["module_1"]["basis"] == "exact" and rows["module_1"]["subagents"] == 2
    assert rows["module_1"]["output_tokens"] == 40 and rows["module_1"]["usd_api_equivalent"] > 0
    assert all(rows[task]["basis"] == "estimate" and rows[task]["usd_api_equivalent"] is None
               for task in estimated)
    assert plain["totals"]["usd"] is None

    priced = usage.cost(run_dir, model="claude-sonnet-5-5")
    assert all(row["usd_api_equivalent"] > 0 for row in priced["tasks"])
    assert priced["totals"]["usd"] > 0


def _sentences(page: Path) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", " ".join(page.read_text(encoding="utf-8").split()))


def test_pages_never_tell_the_host_to_wait_for_a_notification() -> None:
    """In some Claude Code sessions the completion notification after a hand-back started no new turn, so no page may tell the host to wait for one."""
    for page in PAGES:
        for sentence in _sentences(page):
            lowered = sentence.lower()
            if "notification" in lowered and "wait" in lowered:
                assert re.search(r"\b(do not|never)\b", sentence, re.I), (page.name, sentence)


def test_claude_code_page_submits_on_the_hand_back_and_ends_the_turn() -> None:
    """Claude Code 2.1.301 backgrounds every Agent call; the DONE hand-back starts the next turn, the later notification may not."""
    page = (SKILL_DIR / "references/claude-code.md").read_text(encoding="utf-8")
    assert "Async agent launched" in page
    assert "After you start the batch, end your turn." in page
    assert "a new message that starts your next turn" in page
    assert "Submit that task at once, without the usage flags" in page
    assert "Do not poll `host/outbox/` or sleep in a loop" in page
    assert "a task notification that also carries a usage block" in page
    assert "Act on the first message that names the task" in page
    assert "Do not set the call to run in the background." not in page
    assert "returns when its subagent has ended" not in page
    skill = GENERATE.read_text(encoding="utf-8")
    assert "Never end your turn" not in skill
    assert "Do not poll the run directory or sleep in a loop" in skill
    assert "Do not wait for usage that arrives later" in skill
    assert "a command that only the user can type" in skill
    assert "the last `render` line in `RUN/progress.log`" in skill


def test_claude_code_page_names_the_agent_that_cbe_install_installs() -> None:
    page = (SKILL_DIR / "references/claude-code.md").read_text(encoding="utf-8")
    shipped = {path.stem for path in (SKILL_DIR.parents[1] / "agents").glob("*.md")}
    assert shipped == {"cbe-writer"}
    assert ".claude/agents/cbe-writer.md" in page
    subagent = next(line for line in page.splitlines() if line.startswith("- `subagent_type`"))
    assert "`cbe-writer` once `cbe-install`" in subagent
    assert "`general-purpose`" in subagent


def test_verify_prints_repository_relative_agents_md_lines(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    run_dir = Path(host_run.plan(repo, review="none", jobs=2)["run_dir"])
    _drive(run_dir)
    result = host_run.verify(run_dir)
    assert result["ok"]
    lines = result["agents_md"]["lines"]
    relative = run_dir.relative_to(repo).as_posix()
    assert len(lines) == 3 and relative in lines[0] and "docs/INDEX.md" in lines[0]
    text = "\n".join(lines)
    assert str(tmp_path) not in text and Path.home().name not in text.replace(relative, "")
    assert "cbe find --run-dir " + relative in text and "cbe stale --repo . --run-dir " + relative in text
    # The pointer is printed, never stored with the checks.
    assert "agents_md" not in json.loads((run_dir / "host" / "verify.json").read_text())


def test_skill_starts_with_using_an_existing_map() -> None:
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert skill.index("## When the repository already has a map") < skill.index("](references/generate.md)")
    assert "1. **Plan.**" not in skill
    text = GENERATE.read_text(encoding="utf-8")
    assert "tree_name" not in text and "tree_top" not in text
    assert "cbe graph setup" in text and text.index("cbe graph setup") < text.index("1. **Plan.**")
    assert "only after the subagent has written its result file" in text
    assert "agents_md.lines" in text


def test_the_part_every_lookup_loads_is_short_and_says_only_what_a_lookup_needs() -> None:
    from cbe.token_budget import count_text_tokens

    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    body = text.split("---\n", 2)[2]
    assert count_text_tokens(text) <= 1_000  # the whole file, with its header
    assert "all matches" not in body
    assert "capabilities" not in body and "cbe ask" not in body
    steps = [f"{number}. **{name}" for number, name in enumerate(
        ("Plan", "Dispatch", "Submit", "Repeat", "Verify", "Point later agents at the map"), 1)]
    text = GENERATE.read_text(encoding="utf-8")
    assert [step for step in steps if step not in text] == []
    assert "graph capabilities" not in text and "cbe context" not in text


def test_the_lookup_commands_of_the_skill_run_inside_a_mapped_repository(tmp_path: Path, monkeypatch, capsys) -> None:
    repo = _repo(tmp_path)
    _drive(Path(host_run.plan(repo, review="none", jobs=2)["run_dir"]))
    monkeypatch.chdir(repo)
    catalog = json.loads(next(repo.glob(".codebase-analysis/runs/*/catalog.json")).read_text())
    name = next(uid.split("::")[2] for uid in catalog["units"] if "::function::" in uid)
    capsys.readouterr()
    body = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    lines = [line for block in re.findall(r"```sh\n(.*?)```", body, re.S) for line in block.splitlines()]
    assert len(lines) == 3
    for line in lines:
        words = line.replace("NAME", name).replace("config file discovery", name).split()
        assert cli.main(words[1:]) == 0 and capsys.readouterr().out


def test_agents_and_readers_are_shown_the_default_lookup_first():
    """The short card is an option: it did not pass the line set for making it the default (CHANGELOG, 4.5.0)."""
    root = Path(__file__).resolve().parents[1]
    for path in ("plugin/skills/codebase-explorer/SKILL.md", "README.md", "README.zh-CN.md"):
        text = (root / path).read_text(encoding="utf-8")
        shown = [line for line in text.splitlines() if line.startswith("cbe query ") and "--run-dir" not in line]
        assert shown and "--brief" not in shown[0], path
        assert "cbe query --brief" in text, path
