"""Wave 2 Module 4 tests: role-specific guidance, multi-language verify_facts, two-level early stop."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cbe import delta, guidance, host_run, layers, prompts, verify_facts


def test_guidance_registry_builtin_roles_and_methods_before_signals() -> None:
    roles = guidance.DEFAULT_GUIDANCE_REGISTRY.roles()
    assert {"detail_author", "layer_architect", "query_consumer"} <= set(roles)

    for role in ("detail_author", "layer_architect", "query_consumer"):
        spec = guidance.get_role_guidance(role)
        rendered = spec.render_instructions()
        assert "Methods and judgment criteria:" in rendered
        assert "Soft signals" in rendered
        assert rendered.index("Methods and judgment criteria:") < rendered.index("Soft signals")
        assert "Hard ceiling" not in rendered

    detail_spec = guidance.get_role_guidance("detail_author")
    assert len(detail_spec.format_types) == 4
    form_names = [name for name, _ in detail_spec.format_types]
    assert any("Branch Card" in n for n in form_names)
    assert any("Interface Contract" in n for n in form_names)
    assert any("Feature Flow" in n for n in form_names)
    assert any("One-Liner" in n for n in form_names)
    assert "verify_facts" in detail_spec.render_instructions()

    # Extensibility seam (R-22): registering a custom role does not mutate core
    reg = guidance.GuidanceRegistry()
    custom = guidance.RoleGuidance(
        role="security_auditor",
        purpose="Check authorization boundaries.",
        methods_and_criteria=("Trace entrypoints to privilege checks.",),
        soft_signals=("Keep findings concise.",),
    )
    reg.register(custom)
    ctx = reg.build_context("security_auditor", target="auth.py")
    assert ctx["role"] == "security_auditor"
    assert "Trace entrypoints" in ctx["instructions"]


def test_query_consumer_context_package_flags_drifted_facts() -> None:
    record = {
        "id": "src/flask/app.py::class::Flask",
        "display_name": "Flask",
        "kind": "class",
        "explain": "Flask sets PERMANENT_SESSION_LIFETIME to 31 days.",
        "outgoing": [{"kind": "call", "target": "make_response"}],
        "incoming": [],
    }
    fresh_ctx = guidance.build_query_context(
        record,
        live_slices=[{"rel_path": "src/flask/app.py", "start_line": 211, "end_line": 245, "text": "..."}],
        fact_check={"ok": True, "stale_recommended": False, "drifted_facts": []},
        snapshot_meta={"snapshot_commit": "abc1234", "planned_at": "2026-12-04T00:00:00Z"},
    )
    assert fresh_ctx["role"] == "query_consumer"
    assert fresh_ctx["snapshot_meta"]["status"] == "live_source_verified"

    drifted_ctx = guidance.build_query_context(
        record,
        live_slices=[{"rel_path": "src/flask/app.py", "start_line": 211, "end_line": 245, "text": "..."}],
        fact_check={"ok": False, "stale_recommended": True, "drifted_facts": [{"name": "PERMANENT_SESSION_LIFETIME"}]},
        snapshot_meta={"snapshot_commit": "abc1234"},
    )
    assert drifted_ctx["snapshot_meta"]["status"] == "explanation_drifted_live_source_authoritative"
    assert "drifted" in drifted_ctx["guidance"]["action_hint"].lower()


def test_verify_facts_python_class_attr_dict_drift() -> None:
    live_py = '''
from datetime import timedelta

class Flask:
    default_config = ImmutableDict({
        "DEBUG": None,
        "PERMANENT_SESSION_LIFETIME": timedelta(days=7),
        "MAX_CONTENT_LENGTH": None,
    })

    def run(self, port: int = 5000):
        return port
'''
    stale_explain = "Flask.default_config sets PERMANENT_SESSION_LIFETIME to timedelta(days=31)."
    res = verify_facts.verify_explanation_facts(stale_explain, live_py, "python")
    assert not res.ok and res.stale_recommended is True
    assert any(d.name == "PERMANENT_SESSION_LIFETIME" and d.claimed_value == "31" for d in res.drifted_facts)

    fresh_explain = "Flask.default_config sets PERMANENT_SESSION_LIFETIME to 7 days and run defaults port to 5000."
    ok_res = verify_facts.verify_explanation_facts(fresh_explain, live_py, "python")
    assert ok_res.ok and ok_res.stale_recommended is False
    assert not ok_res.drifted_facts


def test_verify_facts_js_ts_and_other_languages() -> None:
    live_ts = '''
export const DEFAULT_TIMEOUT = 1000;
export const RETRY_CONFIG = {
  retryLimit: 2,
  backoffMs: 250,
};
export class Worker {
  static MAX_BATCH = 16;
  run(attempts: number = 2) {
    return attempts;
  }
}
'''
    stale_ts = "Worker uses DEFAULT_TIMEOUT of 5000 ms and RETRY_CONFIG.retryLimit = 5."
    res_ts = verify_facts.verify_explanation_facts(stale_ts, live_ts, "typescript")
    assert not res_ts.ok and res_ts.stale_recommended is True
    drifted_names = {d.name for d in res_ts.drifted_facts}
    assert "DEFAULT_TIMEOUT" in drifted_names
    assert "retryLimit" in drifted_names

    fresh_ts = "Worker uses DEFAULT_TIMEOUT of 1000 ms and retryLimit = 2 with MAX_BATCH = 16."
    res_ok = verify_facts.verify_explanation_facts(fresh_ts, live_ts, "typescript")
    assert res_ok.ok and res_ok.stale_recommended is False

    live_go = 'package main\nconst MaxWorkers = 8\n'
    res_go = verify_facts.verify_explanation_facts("Pool spawns MaxWorkers = 32.", live_go, "go")
    assert not res_go.ok and res_go.stale_recommended is True
    assert res_go.drifted_facts[0].name == "MaxWorkers"


def test_two_level_early_stop_level1_and_level2(tmp_path: Path) -> None:
    # Level-1: code delta with body-only edit and unchanged semantic contract stops propagation
    old_src = {"a.py": "def calc(x):\n    return x + 1\n"}
    new_src = {"a.py": "def calc(x):\n    y = x + 1\n    return y\n"}
    drep = delta.compute_source_delta(old_src, new_src)
    key = "a.py::function::calc"
    assert key in drep.dirty_keys
    rec_prev = {key: {"explain": "Adds one to x.", "signature": "def calc(x):"}}
    rec_new = {key: {"explain": "Adds  one  to x.", "signature": "def calc(x):"}}
    l1_stats = layers.evaluate_early_stop([], [], delta_report=drep, prev_unit_records=rec_prev, new_unit_records=rec_new)
    assert key in l1_stats.level1_stopped_units
    assert l1_stats.skipped_upper_layers is True

    # Level-2: lower layer recomputed with semantically identical summary stops upper layers
    prev_groups = [{"id": "g1", "title": "Math Helpers", "capability": "Compute values.",
                    "summary": "Holds numeric helpers.", "subtree": [key]}]
    same_groups = [{"id": "g1", "title": "math  helpers", "capability": "Compute   values.",
                    "summary": "Holds numeric helpers.", "subtree": [key]}]
    l2_stop = layers.evaluate_early_stop(prev_groups, same_groups)
    assert l2_stop.skipped_upper_layers is True
    assert l2_stop.propagated_upper_layers is False
    assert l2_stop.level2_stopped_nodes == ["g1"]

    changed_groups = [{"id": "g1", "title": "Network Client", "capability": "Sends HTTP requests.",
                       "summary": "Handles sockets.", "subtree": [key]}]
    l2_prop = layers.evaluate_early_stop(prev_groups, changed_groups)
    assert l2_prop.skipped_upper_layers is False
    assert l2_prop.propagated_upper_layers is True

    # Negative regression: real signature change MUST NOT be stopped by Level-1 early stop
    sig_new_src = {"a.py": "def calc(x, factor=1):\n    return (x + 1) * factor\n"}
    sig_delta = delta.compute_source_delta(old_src, sig_new_src)
    assert any(
        m.canonical_key == key and delta.REASON_SIGNATURE in m.reasons
        for m in sig_delta.modified
    )
    sig_stats = layers.evaluate_early_stop([], [], delta_report=sig_delta, prev_unit_records=rec_prev, new_unit_records=rec_new)
    assert key not in sig_stats.level1_stopped_units
    assert sig_stats.skipped_upper_layers is False
    assert sig_stats.propagated_upper_layers is True

    # Multi-function negative regression 1: untouched sibling `helper` + signature change on `calc`
    multi_old = {"a.py": "def helper(v):\n    return v * 2\n\ndef calc(x):\n    return x + 1\n"}
    multi_sig = {"a.py": "def helper(v):\n    return v * 2\n\ndef calc(x, factor=1):\n    return (x + 1) * factor\n"}
    multi_recs = {
        "a.py::function::helper": {"explain": "Doubles v.", "signature": "def helper(v):"},
        key: {"explain": "Adds one to x.", "signature": "def calc(x):"},
    }
    m1_delta = delta.compute_source_delta(multi_old, multi_sig)
    m1_stats = layers.evaluate_early_stop([], [], delta_report=m1_delta, prev_unit_records=multi_recs, new_unit_records=multi_recs)
    assert m1_stats.skipped_upper_layers is False
    assert m1_stats.propagated_upper_layers is True

    # Multi-function negative regression 2: body-only edit on `helper` + signature change on `calc`
    multi_mixed = {"a.py": "def helper(v):\n    res = v * 2\n    return res\n\ndef calc(x, factor=1):\n    return (x + 1) * factor\n"}
    m2_delta = delta.compute_source_delta(multi_old, multi_mixed)
    m2_stats = layers.evaluate_early_stop([], [], delta_report=m2_delta, prev_unit_records=multi_recs, new_unit_records=multi_recs)
    assert m2_stats.skipped_upper_layers is False
    assert m2_stats.propagated_upper_layers is True

    # Multi-function negative regression 3: body-only edit on `helper` + added new function
    multi_added = {"a.py": "def helper(v):\n    res = v * 2\n    return res\n\ndef calc(x):\n    return x + 1\n\ndef extra():\n    return 0\n"}
    m3_delta = delta.compute_source_delta(multi_old, multi_added)
    m3_stats = layers.evaluate_early_stop([], [], delta_report=m3_delta, prev_unit_records=multi_recs, new_unit_records=multi_recs)
    assert m3_stats.skipped_upper_layers is False
    assert m3_stats.propagated_upper_layers is True
