"""Wave 2 Module 6 tests: live AST slicing (incl. class attributes), no frozen fallback, hard errors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import catalog_query, cli, docs, live_slice, source_context, symbols


def _make_flask_like_run(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "flask_mini"
    (repo / "src" / "flask").mkdir(parents=True)
    app_py = '''from datetime import timedelta

class Flask:
    """Mini Flask app with large body to verify attribute-only slicing."""

    default_config = {
        "DEBUG": None,
        "PERMANENT_SESSION_LIFETIME": timedelta(days=31),
        "SESSION_COOKIE_NAME": "session",
    }

    def make_response(self, rv):
        return rv
''' + "\n".join(f"    def helper_{i}(self):\n        return {i}\n" for i in range(60))
    (repo / "src" / "flask" / "app.py").write_text(app_py, encoding="utf-8")

    run = tmp_path / "run"
    run.mkdir()
    ctx = source_context.build_context(repo, ["src/flask/app.py"])
    (run / "context.json").write_text(json.dumps(ctx), encoding="utf-8")
    inv = symbols.inventory_from_context(ctx, ["src/flask/app.py"])
    # Simulate codegraph v1.6.7 (VERDICT Risk 2): only `class Flask` is in the catalog,
    # NOT `Flask.default_config` as a standalone node!
    inv["src/flask/app.py"]["symbols"] = [
        row for row in inv["src/flask/app.py"]["symbols"]
        if "default_config" not in row["id"]
    ]
    flask_cls_id = next(row["id"] for row in inv["src/flask/app.py"]["symbols"] if "::class::Flask" in row["id"])
    units = {
        flask_cls_id: {
            "id": flask_cls_id,
            "kind": "class",
            "explain": "Flask defines default_config with PERMANENT_SESSION_LIFETIME set to 31 days.",
        }
    }
    dispositions = {row["id"]: {"how": "index_only", "unit": None, "reason": "indexed"}
                    for row in inv["src/flask/app.py"]["symbols"]}
    dispositions[flask_cls_id] = {"how": "unit", "unit": flask_cls_id}
    tree = {
        "nodes": [{
            "id": "app-core", "parent": None, "title": "App Core",
            "capability": "Core Flask app.", "summary": "Flask app.", "unit_ids": [flask_cls_id],
        }],
        "depends_on": [],
    }
    (run / "host").mkdir()
    (run / "host" / "state.json").write_text(json.dumps({
        "repo": str(repo),
        "created_at": "2026-12-04T12:00:00Z",
        "snapshot_commit": "deadbeef1234",
    }), encoding="utf-8")
    docs.render(
        run_dir=run, source_root=repo, inventory=inv, units=units,
        dispositions=dispositions, tree=tree, languages={"src/flask/app.py": "python"},
        context=ctx,
    )
    return repo, run


def test_single_hop_live_slice_class_attribute_detects_live_edit_and_drift(tmp_path: Path, capsys) -> None:
    repo, run = _make_flask_like_run(tmp_path)
    app_file = repo / "src" / "flask" / "app.py"
    # Insert 10 header lines AND change 31 -> 7 in live workspace (context.json still holds 31!)
    updated = ("\n" * 10) + app_file.read_text(encoding="utf-8").replace("days=31", "days=7")
    app_file.write_text(updated, encoding="utf-8")

    code = cli.main(["query", "--run-dir", str(run), "--repo", str(repo), "--json", "Flask.default_config"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["live_source"]
    slc = payload["live_source"][0]
    assert slc["match_kind"] == "class_attribute"
    assert "days=7" in slc["text"]
    assert "days=31" not in slc["text"]
    # Must slice ONLY the default_config attribute block (~5 lines), NEVER dump the 180+ line class!
    assert slc["line_count"] <= 10
    # Line number tracks the 10 inserted lines live!
    assert slc["start_line"] >= 16
    # Real-time verify_facts detects 31 -> 7 drift and recommends stale rewrite!
    assert payload["fact_check"]["stale_recommended"] is True
    assert any(d["name"] == "PERMANENT_SESSION_LIFETIME" and d["claimed_value"] == "31"
               for d in payload["fact_check"]["drifted_facts"])
    assert payload["consumer_context"]["role"] == "query_consumer"


def test_source_unavailable_hard_error_never_falls_back_to_frozen_context(tmp_path: Path, capsys) -> None:
    repo, run = _make_flask_like_run(tmp_path)

    # Case 1: --repo points to nonexistent directory -> non-zero exit code & explicit snapshot info
    bad_repo = tmp_path / "does_not_exist"
    code = cli.main(["query", "--run-dir", str(run), "--repo", str(bad_repo), "Flask.default_config"])
    out = capsys.readouterr()
    assert code == 2 and out.out == ""
    assert "No fallback to frozen context.json" in out.err
    assert "deadbeef1234" in out.err
    assert "2026-12-04T12:00:00Z" in out.err

    # Case 2: target source file deleted from live repo -> both query and source MUST fail hard!
    (repo / "src" / "flask" / "app.py").unlink()
    with pytest.raises(live_slice.SourceUnavailableError) as exc_info:
        catalog_query.query(run, "Flask", repo=repo)
    assert "deadbeef1234" in str(exc_info.value)
    assert "No fallback to frozen context.json" in str(exc_info.value)

    code_src = cli.main(["source", "--run-dir", str(run), "--repo", str(repo), "--id", "Flask"])
    out_src = capsys.readouterr()
    assert code_src == 2 and out_src.out == ""
    assert "No fallback to frozen context.json" in out_src.err

    # Case 3: explicit --docs-only succeeds without touching live workspace
    code_docs = cli.main(["query", "--run-dir", str(run), "--docs-only", "--json", "Flask"])
    assert code_docs == 0
    docs_payload = json.loads(capsys.readouterr().out)
    assert docs_payload["snapshot_meta"]["mode"] == "docs_only"
    assert "live_source" not in docs_payload


def test_direct_class_attr_falls_back_to_exact_enclosing_class_not_prefix_collision(tmp_path: Path, capsys) -> None:
    """Direct query on an unexplained module_region::Flask.default_config must match class::Flask, not class::FlaskConfig."""
    repo, run = _make_flask_like_run(tmp_path)
    cat_path = run / "catalog.json"
    cat = json.loads(cat_path.read_text(encoding="utf-8"))
    # Insert a prefix-colliding class FlaskConfig BEFORE Flask and add an empty module_region entry
    new_symbols = {
        "src/flask/app.py::class::FlaskConfig": {
            "id": "src/flask/app.py::class::FlaskConfig",
            "name": "FlaskConfig",
            "kind": "class",
            "file": "src/flask/app.py",
            "ranges": [{"path": "src/flask/app.py", "lines": [[1, 2]]}],
            "explain": "Unrelated config helper with no lifetime constant.",
        },
        "src/flask/app.py::module_region::Flask.default_config": {
            "id": "src/flask/app.py::module_region::Flask.default_config",
            "name": "Flask.default_config",
            "kind": "module_region",
            "file": "src/flask/app.py",
            "ranges": [{"path": "src/flask/app.py", "lines": [[4, 8]]}],
            "explain": "",
        },
        **cat["symbols"],
    }
    cat["symbols"] = new_symbols
    cat["symbol_index"]["src/flask/app.py::class::FlaskConfig"] = {"unit": "src/flask/app.py::class::FlaskConfig"}
    cat["symbol_index"]["src/flask/app.py::module_region::Flask.default_config"] = {
        "unit": "src/flask/app.py::module_region::Flask.default_config"
    }
    cat_path.write_text(json.dumps(cat), encoding="utf-8")

    # Mutate live source 31 -> 7
    app_py = repo / "src" / "flask" / "app.py"
    app_py.write_text(app_py.read_text(encoding="utf-8").replace("days=31", "days=7"), encoding="utf-8")

    code = cli.main(["query", "--run-dir", str(run), "--repo", str(repo), "--json", "Flask.default_config"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    fc = payload["fact_check"]
    assert fc is not None and fc["stale_recommended"] is True
    assert fc["fact_check_source"].startswith("enclosing_class:src/flask/app.py::class::Flask")
    assert "FlaskConfig" not in fc["fact_check_source"]


def test_stale_maps_section_suffixed_unit_ids(tmp_path: Path) -> None:
    """Section-split unit IDs (e.g. `::class::Flask::s0`) must still map into `stale_units` and `stale_pages`."""
    from cbe import catalog_query, host_run

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    app_py = repo / "src" / "app.py"
    orig_src = "class Flask:\n    default_config = {'DAYS': 31}\n"
    app_py.write_text(orig_src, encoding="utf-8")

    run_dir = tmp_path / "run"
    host_run.plan(repo, run_dir, review="none", jobs=1)
    (run_dir / "catalog.json").write_text(json.dumps({
        "units": {
            "src/app.py::class::Flask::s0": {
                "id": "src/app.py::class::Flask::s0",
                "page": "nodes/app-core.md",
                "ranges": [{"path": "src/app.py", "lines": [[1, 2]]}],
            }
        },
        "symbol_index": {},
    }), encoding="utf-8")

    # Mutate class body + insert top line
    app_py.write_text("import os\nclass Flask:\n    default_config = {'DAYS': 7}\n", encoding="utf-8")
    report = catalog_query.stale(run_dir, repo)
    assert report["fresh"] is False
    assert "src/app.py::class::Flask::s0" in report["stale_units"]
    assert "nodes/app-core.md" in report["stale_pages"]
