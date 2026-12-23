"""Which files a run reads: what git ignores and what ``--exclude`` names stay out, and the run says how many."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from cbe import batching, cli, host_run
from test_growth import _repo, _run


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True,
                   capture_output=True)


def _write(repo: Path, *names: str) -> None:
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(f"def f_{abs(hash(name)) % 997}(a):\n    return a\n", encoding="utf-8")


def _paths(repo: Path, exclude=()) -> list[str]:
    return sorted(item.path for item in batching.scan(repo, exclude))


@pytest.fixture()
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    _write(root, "src/a.py", "src/new.py", ".state/copy/a.py", "out/gen.py", "src/deep/skip.py", "out/kept.py")
    (root / ".gitignore").write_text(".state/\nout/*\n!out/kept.py\nskip.py\n")
    _git(root, "init", "-q")
    _git(root, "add", "src/a.py", ".gitignore")
    _git(root, "commit", "-qm", "one")
    return root


def test_ignored_files_are_left_out_and_new_files_are_read(repo):
    assert _paths(repo) == ["out/kept.py", "src/a.py", "src/new.py"]
    _git(repo, "add", "-f", "src/deep/skip.py")  # tracked, so not ignored
    assert "src/deep/skip.py" in _paths(repo)
    (repo / "src/a.py").unlink()                 # tracked and deleted
    assert "src/a.py" not in _paths(repo)


def test_a_directory_git_does_not_hold_is_scanned_as_before(tmp_path, repo):
    plain = tmp_path / "plain"
    _write(plain, "a.py", ".state/b.py")
    (plain / ".gitignore").write_text(".state/\n")
    assert _paths(plain) == [".state/b.py", "a.py"]
    assert _paths(repo / ".state") == ["copy/a.py"]  # a map of a folder the repository ignores was asked for


def test_a_part_of_a_repository_and_a_repository_inside_one_are_read(repo):
    assert _paths(repo / "src") == ["a.py", "new.py"]
    inner = repo / "vendored"
    _write(inner, "lib.py", "junk/x.py")
    (inner / ".gitignore").write_text("junk/\n")
    _git(inner, "init", "-q")
    assert {"vendored/lib.py"} == {path for path in _paths(repo) if path.startswith("vendored/")}


@pytest.mark.parametrize("pattern, left", [
    ("src/new.py", ["out/kept.py", "src/a.py"]), ("src", ["out/kept.py"]), ("src/", ["out/kept.py"]), ("*.py", []),
    ("**/new.py", ["out/kept.py", "src/a.py"]), ("s*/n*", ["out/kept.py", "src/a.py"]), ("new.py", ["out/kept.py", "src/a.py"]),
    ("rc", ["out/kept.py", "src/a.py", "src/new.py"])])
def test_what_an_exclude_pattern_covers(repo, pattern, left):
    if not left:
        with pytest.raises(batching.BatchingError, match="--exclude"):
            batching.scan(repo, [pattern])
    else:
        assert _paths(repo, [pattern]) == left


def test_the_plan_says_how_many_files_it_left_out(repo, tmp_path, capsys):
    assert cli.main(["host", "plan", str(repo), "--run-dir", str(tmp_path / "run"), "--exclude", "src/new.py",
                     "--exclude", "nothing/*"]) == 0
    captured = capsys.readouterr()
    said = json.loads(captured.out)
    assert said["source_files"] == 2 and said["files_left_out"] == {"git_ignored": 3, "excluded": 1, "patterns": ["src/new.py", "nothing/*"]}
    assert "4 source file(s) left out: 3 ignored by git, 1 by --exclude" in captured.err


def test_nothing_is_said_when_nothing_is_left_out(tmp_path, capsys):
    assert cli.main(["host", "plan", str(_repo(tmp_path, files=2)), "--run-dir", str(tmp_path / "run")]) == 0
    captured = capsys.readouterr()
    assert "files_left_out" not in json.loads(captured.out) and "left out" not in captured.err


def test_the_choice_lives_in_the_run_and_in_its_updates(tmp_path, capsys):
    repo = _repo(tmp_path)
    _write(repo, "gen/big.py")
    first = tmp_path / "first"
    assert cli.main(["host", "plan", str(repo), "--run-dir", str(first), "--exclude", "gen"]) == 0
    _run(first)  # complete and verified: the rescan of `verify` leaves the same files out
    capsys.readouterr()
    assert cli.main(["stale", "--run-dir", str(first)]) == 0
    capsys.readouterr()
    for name, flags, held in (("second", [], False), ("third", ["--exclude", "other"], True)):
        assert cli.main(["host", "plan", str(repo), "--run-dir", str(tmp_path / name), "--update", str(first), *flags]) == 0
        state = json.loads((tmp_path / name / "host/state.json").read_text())
        assert ("gen/big.py" in state["inventory"]) is held


def test_exclude_is_chosen_when_a_run_starts(tmp_path):
    from cbe.generate import GenerateError, generate

    repo = _repo(tmp_path, files=2)
    host_run.plan(repo, tmp_path / "run")
    with pytest.raises(GenerateError, match="--exclude"):
        generate(repo, tmp_path / "run", model="example/model", resume=True, exclude=["pkg"])


def test_repositories_inside_an_ignored_folder_are_said_not_passed_over(repo, tmp_path, capsys):
    """git does not look inside them, so their files cannot be in the count."""
    for name in ("one", "two"):
        _write(repo, f".state/{name}/lib.py")
        _git(repo / ".state" / name, "init", "-q")
    assert cli.main(["host", "plan", str(repo), "--run-dir", str(tmp_path / "run")]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["files_left_out"] == {"git_ignored": 3, "ignored_repositories": 2, "excluded": 0, "patterns": []}
    assert "3 ignored by git, and 2 whole repositories in ignored folders, their files not counted" in captured.err


def test_the_code_graph_reads_the_same_files_as_the_plan(tmp_path, repo):
    from cbe.graph import analyze_graph, discover_config, discover_sources, validate_graph_provenance
    from cbe.graph_backends.identity import repository_files

    (repo / ".state" / "package.json").write_text("{}")
    (repo / "package.json").write_text("{}")
    planned = set(_paths(repo))

    assert {row["path"] for row in discover_sources(repo)} == planned
    assert [row["path"] for row in discover_config(repo)] == ["package.json"]
    assert not any(path.startswith(".state/") for path in repository_files(repo))
    graph = analyze_graph(repo, tmp_path / "graph.json", backend="ast")
    assert {row["path"] for row in graph["source_manifest"]} == planned
    assert not any((node.get("path") or "").startswith(".state/") for node in graph["nodes"])
    validate_graph_provenance(repo, graph)


def test_a_backend_that_indexes_ignored_files_adds_none_of_them(tmp_path, repo):
    from cbe.graph import analyze_graph, validate_graph_provenance
    from cbe.graph_backends import GraphBackendRegistry, TreeSitterFallbackBackend

    class Greedy(TreeSitterFallbackBackend):
        def build(self, *args, **kwargs):
            snapshot = super().build(*args, **kwargs)
            snapshot.files["src/deep/skip.py"] = "0" * 64
            return snapshot

    registry = GraphBackendRegistry()
    registry.register(Greedy())
    graph = analyze_graph(repo, tmp_path / "graph.json", backend="ast", registry=registry)
    assert "src/deep/skip.py" not in {row["path"] for row in graph["source_manifest"]}
    validate_graph_provenance(repo, graph)


@pytest.fixture()
def linked_away(tmp_path) -> Path:
    """``pkg/greet.py`` is tracked; then ``pkg`` becomes a link to a folder outside the repository."""
    root, outside = tmp_path / "linked", tmp_path / "outside"
    _write(root, "kept.py", "pkg/greet.py")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "one")
    (root / "pkg").rename(tmp_path / "moved")
    outside.mkdir()
    (outside / "greet.py").write_text("def outside_marker():\n    return 1\n", encoding="utf-8")
    (root / "pkg").symlink_to(outside, target_is_directory=True)
    return root


def test_a_file_behind_a_linked_folder_is_in_no_plan_and_no_graph(linked_away, tmp_path, capsys):
    run, graph = tmp_path / "run", tmp_path / "graph.json"
    assert cli.main(["graph", "build", str(linked_away), "--backend", "ast", "--output", str(graph)]) == 0
    assert cli.main(["host", "plan", str(linked_away), "--run-dir", str(run), "--graph", str(graph)]) == 0
    capsys.readouterr()
    assert _paths(linked_away) == ["kept.py"]
    written = [graph, *(path for path in run.rglob("*") if path.is_file())]
    assert not [path.name for path in written if "outside_marker" in path.read_text(encoding="utf-8")]
    assert [row["path"] for row in json.loads(graph.read_text())["source_manifest"]] == ["kept.py"]


def test_a_linked_folder_inside_the_repository_is_not_read_twice(linked_away):
    (linked_away / "pkg").unlink()
    _write(linked_away, "real/greet.py")
    (linked_away / "pkg").symlink_to("real", target_is_directory=True)
    assert _paths(linked_away) == ["kept.py", "real/greet.py"]


@pytest.fixture()
def hidden(tmp_path) -> Path:
    root = tmp_path / "hidden"
    _write(root, "pkg/a.py", "pkg/b.py")
    (root / "ignored").mkdir()
    (root / "ignored/drop.py").write_text("def hidden_marker():\n    return 1\n", encoding="utf-8")
    (root / ".gitignore").write_text("ignored/\n")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "one")
    return root


def _cut_index(repo: Path, monkeypatch) -> None:
    index = repo / ".git/index"
    index.write_bytes(index.read_bytes()[:20])


def _no_git(repo: Path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", "")


def _worktree_without_its_repository(repo: Path, monkeypatch) -> None:
    (repo / ".git").rename(repo.parent / "gone")
    (repo / ".git").write_text(f"gitdir: {repo.parent / 'nowhere'}\n")


def _no_head(repo: Path, monkeypatch) -> None:
    (repo / ".git/HEAD").unlink()


@pytest.mark.parametrize("breaks", [_cut_index, _no_git, _worktree_without_its_repository, _no_head])
@pytest.mark.parametrize("below", ["", "pkg"])
def test_a_checkout_git_cannot_list_is_an_error_and_not_a_scan_of_every_file(
        hidden, tmp_path, monkeypatch, capsys, breaks, below):
    breaks(hidden, monkeypatch)
    run, graph = tmp_path / "run", tmp_path / "graph.json"
    for command in (["host", "plan", str(hidden / below), "--run-dir", str(run)],
                    ["graph", "build", str(hidden / below), "--backend", "ast", "--output", str(graph)]):
        assert cli.main(command) == 2
        captured = capsys.readouterr()
        assert "git cannot list the files of" in captured.err and "hidden_marker" not in captured.out + captured.err
    assert not graph.exists() and not (run / "context.json").exists()


def test_a_plain_folder_needs_no_git(tmp_path, monkeypatch, capsys):
    plain = tmp_path / "plain"
    _write(plain, "a.py", "sub/b.py")
    monkeypatch.setenv("PATH", "")
    assert cli.main(["host", "plan", str(plain), "--run-dir", str(tmp_path / "run")]) == 0
    assert cli.main(["graph", "build", str(plain), "--backend", "ast", "--output", str(tmp_path / "graph.json")]) == 0
    capsys.readouterr()
    assert _paths(plain) == ["a.py", "sub/b.py"]


def test_what_is_left_out_is_counted_in_one_scan_and_not_inside_folders_that_are_never_read(repo, monkeypatch):
    (repo / ".gitignore").write_text((repo / ".gitignore").read_text() + "node_modules/\n")
    for name in ("node_modules/dep", ".state/one"):
        _write(repo, f"{name}/lib.py")
        _git(repo / name, "init", "-q")
    scans, real = [], batching.source_paths
    monkeypatch.setattr(batching, "source_paths", lambda *args: scans.append(args) or real(*args))
    assert batching.left_out(repo, ["src/new.py"]) == {
        "git_ignored": 3, "ignored_repositories": 1, "excluded": 1, "patterns": ["src/new.py"]}
    assert len(scans) == 1


def test_a_submodule_that_is_not_checked_out_has_no_files(tmp_path):
    library, top, clone = (tmp_path / name for name in ("library", "top", "clone"))
    for root in (library, top):
        _write(root, f"{root.name}.py")
        _git(root, "init", "-q")
        if root is top:
            _git(root, "-c", "protocol.file.allow=always", "submodule", "add", str(library), "sub")
        _git(root, "add", ".")
        _git(root, "commit", "-qm", "one")
    _git(tmp_path, "clone", "-q", str(top), str(clone))
    assert _paths(top) == ["sub/library.py", "top.py"] and _paths(clone) == ["top.py"]


def test_an_empty_git_folder_above_makes_no_checkout(tmp_path):
    (tmp_path / ".git").mkdir()
    _write(tmp_path / "plain", "a.py")
    assert _paths(tmp_path / "plain") == ["a.py"]
