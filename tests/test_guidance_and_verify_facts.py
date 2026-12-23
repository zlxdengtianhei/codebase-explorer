"""Wave 2 Module 4 tests: role-specific guidance, multi-language verify_facts."""

from __future__ import annotations

from cbe import guidance, verify_facts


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
