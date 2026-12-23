"""What a run leaves out is said on stderr, and listed in a file, before a model is paid."""
from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from cbe import cli, grammars, host_run
from cbe.api_completion import Completion
from cbe.token_budget import count_text_tokens
from test_growth import _repo, _run
from test_tested import RUST, _tests


def _plan(capsys, repo: Path, run: Path, *flags: str) -> tuple[dict, str]:
    assert cli.main(["host", "plan", str(repo), "--run-dir", str(run), *flags]) == 0
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err


def test_the_plan_writes_the_list_it_names(tmp_path, capsys):
    repo = _repo(tmp_path)
    _tests(repo)
    said, err = _plan(capsys, repo, tmp_path / "run")
    listing = tmp_path / "run/docs/SKIPPED_TESTS.md"
    assert str(listing) in said["tests_skipped"] and "- `tests/test_part_00.py`" in listing.read_text()
    planned = listing.read_text()
    _run(tmp_path / "run")
    assert listing.read_text() == planned


def test_the_plan_says_on_stderr_what_it_skipped_and_what_that_saved(tmp_path, capsys):
    repo = _repo(tmp_path)
    _tests(repo)
    _, err = _plan(capsys, repo, tmp_path / "run")
    tokens = count_text_tokens((repo / "tests/test_part_00.py").read_text())
    assert "1 test file(s)" in err and f"{tokens:,} source tokens" in err
    assert str(tmp_path / "run/docs/SKIPPED_TESTS.md") in err and "--explain-tests" in err


def test_nothing_is_said_or_written_when_nothing_is_skipped(tmp_path, capsys):
    repo = _repo(tmp_path)
    _, bare = _plan(capsys, repo, tmp_path / "bare")
    _tests(repo)
    _, explained = _plan(capsys, repo, tmp_path / "explained", "--explain-tests")
    assert "test" not in bare + explained
    assert not list(tmp_path.glob("*/docs/SKIPPED_TESTS.md"))


def test_generate_says_it_before_the_first_model_call(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path, files=2)
    _tests(repo)
    heard: list[str] = []

    def invoke(**_):
        heard.append(capsys.readouterr().err)
        return Completion(None, "provider_auth", "", None, 0.01)

    generator = importlib.import_module("cbe.generate")
    monkeypatch.setattr(generator, "invoke", invoke)
    generator.generate(repo, tmp_path / "run", model="example/model", jobs=1)
    assert "1 test file(s)" in heard[0] and "SKIPPED_TESTS.md" in heard[0]


def test_an_update_that_goes_on_explaining_tests_says_so(tmp_path, capsys):
    repo = _repo(tmp_path)
    _tests(repo)
    _plan(capsys, repo, tmp_path / "first", "--explain-tests")
    _run(tmp_path / "first")
    _, err = _plan(capsys, repo, tmp_path / "second", "--update", str(tmp_path / "first"))
    assert "1 test file(s)" in err and "explained" in err and "earlier run" in err


def test_a_missing_parser_is_named_with_its_files_and_its_package(tmp_path, capsys, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src/walk.rs").write_text(RUST)
    (repo / "src/plain.rs").write_text("pub fn plain() -> u32 {\n    2\n}\n")
    load = grammars._load_language

    def without_rust(spec):
        if spec.name == "rust":
            raise ModuleNotFoundError("No module named 'tree_sitter_rust'")
        return load(spec)

    monkeypatch.setattr(grammars, "_load_language", without_rust)
    _, err = _plan(capsys, repo, tmp_path / "run")
    assert "rust" in err and "2 file(s)" in err and "codebase-explorer[languages]" in err and "test code inside" in err


@pytest.mark.parametrize("name, extra", [("rust", "[languages]"), ("kotlin", "[languages-community]"), ("python", "")])
def test_the_package_named_is_the_one_that_holds_the_parser(name, extra):
    assert host_run.run_report.parser_package(name) == f"codebase-explorer{extra}"
