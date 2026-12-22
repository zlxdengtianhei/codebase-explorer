"""Regression tests for K-02: unique single-letter member prefix normalization and verify warnings."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import docs, host_run, layers
from cbe.layers import LayerError


def _make_group_labels(count: int = 32, prefix: str = "g") -> dict[str, str]:
    return {f"mod_{i}": f"{prefix}{i}" for i in range(1, count + 1)}


def test_decode_normalizes_dropped_unique_single_letter_prefix() -> None:
    labels = _make_group_labels(32, prefix="g")
    # Reproduce the tsdown Q0 layer_2_1 single-character typo where "g30" became "30".
    answer = {
        "groups": [
            {
                "title": "First Group",
                "capability": "Handles first half of the modules.",
                "summary": "Groups modules 1 through 16.",
                "members": [f"g{i}" for i in range(1, 17)],
            },
            {
                "title": "Second Group",
                "capability": "Handles second half of the modules.",
                "summary": "Groups modules 17 through 32.",
                "members": [f"g{i}" if i != 30 else "30" for i in range(17, 33)],
            },
        ]
    }
    groups, flags = layers.decode(answer, {"members": list(labels)}, labels, 2, {})
    assert len(groups) == 2
    assert "mod_30" in groups[1]["members"]
    assert any("normalized member label '30' to 'g30'" in flag for flag in flags)


def test_decode_normalizes_integer_when_prefix_is_unique() -> None:
    labels = _make_group_labels(4, prefix="u")
    answer = {
        "groups": [
            {
                "title": "Pair A",
                "capability": "First pair.",
                "summary": "Handles u1 and u2.",
                "members": ["u1", 2],
            },
            {
                "title": "Pair B",
                "capability": "Second pair.",
                "summary": "Handles u3 and u4.",
                "members": ["u3", "u4"],
            },
        ]
    }
    groups, flags = layers.decode(answer, {"members": list(labels)}, labels, 1, {})
    assert groups[0]["members"] == ["mod_1", "mod_2"]
    assert any("normalized member label 2 to 'u2'" in flag for flag in flags)


@pytest.mark.parametrize("bad_label", ["999", True, "grp2", "02"])
def test_decode_rejects_unknown_bool_or_unmatched_member_labels(bad_label) -> None:
    labels = _make_group_labels(4, prefix="g")
    answer = {
        "groups": [
            {
                "title": "All",
                "capability": "All modules.",
                "summary": "Contains an invalid label.",
                "members": ["g1", bad_label, "g3", "g4"],
            }
        ]
    }
    with pytest.raises(LayerError):
        layers.decode(answer, {"members": list(labels)}, labels, 2, {})


def test_decode_rejects_numeric_label_when_prefixes_are_mixed() -> None:
    labels = {"m1": "g1", "m2": "u2"}
    answer = {
        "groups": [
            {
                "title": "Mixed",
                "capability": "Mixed prefixes.",
                "summary": "Should not guess between g and u.",
                "members": ["g1", "2"],
            }
        ]
    }
    with pytest.raises(LayerError, match="unknown member '2'"):
        layers.decode(answer, {"members": list(labels)}, labels, 2, {})


def test_decode_rejects_duplicate_after_normalization() -> None:
    labels = {"m1": "g1", "m2": "g2", "m3": "g3"}
    answer = {
        "groups": [
            {
                "title": "Dup A",
                "capability": "First group.",
                "summary": "Includes g2.",
                "members": ["g1", "g2"],
            },
            {
                "title": "Dup B",
                "capability": "Second group.",
                "summary": "Also includes g2 via bare '2'.",
                "members": ["2", "g3"],
            },
        ]
    }
    with pytest.raises(LayerError, match="more than one group"):
        layers.decode(answer, {"members": list(labels)}, labels, 2, {})


def test_program_made_top_level_reported_in_docs_verify_and_host_run(tmp_path: Path, monkeypatch) -> None:
    tree = {
        "nodes": [
            {"id": "root", "parent": None, "title": "Root"},
            {
                "id": "top-pm",
                "parent": "root",
                "title": "Fallback Group",
                "note": "program-made group (no usable layer answer)",
                "capability": "Units around foo (program-made description).",
                "unit_ids": ["u1"],
            },
            {
                "id": "top-part",
                "parent": "root",
                "title": "Split Part",
                "note": "program-made part (the group exceeded the member limit twice)",
                "unit_ids": ["u2"],
            },
            {
                "id": "nested-pm",
                "parent": "top-part",
                "title": "Nested Fallback",
                "note": "program-made group (no usable layer answer)",
                "unit_ids": ["u3"],
            },
        ]
    }
    top = docs.program_made_top_level(tree)
    assert [item["id"] for item in top] == ["top-pm"]

    run_dir = tmp_path / "run"
    (run_dir / "docs" / "nodes").mkdir(parents=True)
    (run_dir / "docs" / "INDEX.md").write_text("# Index\n", encoding="utf-8")
    (run_dir / "docs" / "nodes" / "root.md").write_text("# Root\n", encoding="utf-8")
    (run_dir / "docs" / "nodes" / "top-pm.md").write_text("# Fallback\n", encoding="utf-8")
    (run_dir / "docs" / "nodes" / "top-part.md").write_text("# Split Part\n", encoding="utf-8")
    (run_dir / "docs" / "nodes" / "nested-pm.md").write_text("# Nested\n", encoding="utf-8")
    (run_dir / "catalog.json").write_text(
        json.dumps({"symbol_index": {}, "symbols": {}, "files": {}, "pages": {}, "nodes": {}, "redirects": {}}),
        encoding="utf-8",
    )
    checks = docs.verify(run_dir, {}, {}, {}, tree)
    pm_check = next(row for row in checks if row["check"] == "top_level_program_made_groups_reported")
    assert pm_check["ok"] is True
    assert pm_check["detail"]["warning"] is True
    assert pm_check["detail"]["count"] == 1
    assert pm_check["detail"]["nodes"][0]["id"] == "top-pm"

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    state = {"repo": str(repo_dir), "tasks": {}, "files": [], "modules": [], "inventory": {}}
    monkeypatch.setattr(host_run, "verified_context", lambda *a, **kw: None)
    monkeypatch.setattr(host_run, "_drift", lambda *a, **kw: [])
    monkeypatch.setattr(host_run.parts, "covered_files", lambda *a, **kw: [])
    monkeypatch.setattr(host_run.batching, "scan", lambda *a, **kw: [])
    monkeypatch.setattr(host_run, "semantic_units", lambda *a, **kw: ({}, {}))
    monkeypatch.setattr(host_run, "semantic_tree", lambda *a, **kw: tree)

    report = host_run.verify_state(run_dir, state)
    assert report["ok"] is True
    assert [item["id"] for item in report["program_made_top_level"]] == ["top-pm"]
    assert report["warnings"] and "top-pm" in report["warnings"][0]
