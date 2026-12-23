"""Tests for Module 2 (``cbe.delta``): triple-hash dirty detection and move reconciliation."""

from __future__ import annotations

import subprocess
from pathlib import Path

from cbe.delta import REASON_OUT_CALLS, REASON_SIGNATURE, compute_delta, compute_source_delta, detect_git_renames
from cbe.graph_backends.treesitter_fallback import TreeSitterFallbackBackend


def test_prepend_import_and_comments_produces_zero_dirty(tmp_path: Path) -> None:
    src_v1 = (
        "def alpha(x):\n"
        "    return x + 1\n\n"
        "def beta(y):\n"
        "    return alpha(y) * 2\n"
    )
    src_v2 = (
        "import os\n"
        "# leading comment\n\n"
        "def alpha(x):\n"
        "    # comment inside body\n"
        "    return x + 1\n\n"
        "def beta(y):\n"
        "    return alpha(y) * 2\n"
    )
    report = compute_source_delta({"pkg/mod.py": src_v1}, {"pkg/mod.py": src_v2})
    assert report.dirty_keys == []
    assert report.added == []
    assert report.removed == []
    assert report.modified == []
    assert "pkg/mod.py::function::alpha" in report.unchanged
    assert "pkg/mod.py::function::beta" in report.unchanged


def test_edit_single_function_marks_only_that_function_dirty() -> None:
    src_v1 = (
        "class Service:\n"
        "    timeout = 30\n\n"
        "    def start(self):\n"
        "        return self.timeout\n\n"
        "    def stop(self):\n"
        "        return 0\n\n"
        "def helper():\n"
        "    return 42\n"
    )
    src_v2 = src_v1.replace("return 0", "return 1")
    report = compute_source_delta({"pkg/svc.py": src_v1}, {"pkg/svc.py": src_v2})
    assert report.dirty_keys == ["pkg/svc.py::method::Service.stop"]
    assert [m.reasons for m in report.modified] == [("body",)]
    assert "pkg/svc.py::method::Service.start" in report.unchanged
    assert "pkg/svc.py::class::Service" in report.unchanged
    assert "pkg/svc.py::function::helper" in report.unchanged


def test_a_changed_signature_is_its_own_reason() -> None:
    old = "def scale(value):\n    return value * 2\n"
    report = compute_source_delta({"a.py": old}, {"a.py": old.replace("(value)", "(value, by=2)")})
    assert report.dirty_keys == ["a.py::function::scale"]
    assert REASON_SIGNATURE in report.modified[0].reasons and REASON_OUT_CALLS not in report.modified[0].reasons


def test_out_calls_change_marks_caller_dirty() -> None:
    old = {
        "a.py": "def f1():\n    return 1\n\ndef f2():\n    return 2\n",
        "b.py": "from a import f1, f2\n\ndef run():\n    return f1()\n",
    }
    new = {
        "a.py": old["a.py"],
        "b.py": "from a import f1, f2\n\ndef run():\n    return f2()\n",
    }
    report = compute_source_delta(old, new)
    assert report.dirty_keys == ["b.py::function::run"]
    reasons = set(report.modified[0].reasons)
    assert "out_calls" in reasons and "body" in reasons


def test_git_mv_reconciled_as_moved_not_delete_plus_add(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)

    f_old = repo / "src" / "alpha.py"
    f_old.write_text("def compute(x):\n    return x * 3\n\ndef verify(y):\n    return compute(y) > 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    backend = TreeSitterFallbackBackend()
    snap_old = backend.index_repo(repo)
    old_overrides = {"src/alpha.py": f_old.read_text(encoding="utf-8")}

    subprocess.run(["git", "mv", "src/alpha.py", "src/beta.py"], cwd=repo, check=True)
    renames = detect_git_renames(repo)
    assert renames.get("src/alpha.py") == "src/beta.py"

    snap_new = backend.index_repo(repo)
    report = compute_delta(snap_old, snap_new, old_source_overrides=old_overrides, new_repo_root=repo)
    assert report.reconciled_from_git is True
    assert report.added == []
    assert report.removed == []
    assert report.dirty_keys == []
    moved_pairs = {(m.old_key, m.new_key) for m in report.moved}
    assert ("src/alpha.py::function::compute", "src/beta.py::function::compute") in moved_pairs
    assert ("src/alpha.py::function::verify", "src/beta.py::function::verify") in moved_pairs


def test_invalidate_clustering_removed_from_source() -> None:
    src_root = Path(__file__).resolve().parents[1] / "src" / "cbe"
    hits = [
        str(p) for p in src_root.rglob("*.py")
        if "_invalidate_clustering" in p.read_text(encoding="utf-8")
    ]
    assert hits == []
