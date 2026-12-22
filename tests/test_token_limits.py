"""Unified o200k_base token limits across model-read and model-write modules (R-26)."""

from __future__ import annotations

from cbe import (
    ask,
    concrete_facts,
    deepen,
    grammars,
    group_overview,
    layers,
    limits,
    page_briefs,
    source_context,
    treename,
)
from cbe.token_budget import count_text_tokens


def test_unified_title_limit_shared_across_modules() -> None:
    assert layers.TITLE_MAX_TOKENS == treename.TITLE_MAX_TOKENS == limits.TITLE_MAX_TOKENS
    assert grammars.DEFAULT_MAX_SEGMENT_TOKENS == limits.DEFAULT_MAX_SEGMENT_TOKENS == 8_000


def test_truncate_tokens_and_multibyte_safety() -> None:
    text = "alpha beta gamma delta epsilon zeta eta theta iota kappa"
    capped, truncated = limits.truncate_tokens(text, 5, ellipsis="…")
    assert truncated is True
    assert capped.endswith("…")
    assert count_text_tokens(capped) <= 5

    cjk = "测试中文字符分词截断安全性验证" * 8
    capped_cjk, truncated_cjk = limits.truncate_tokens(cjk, 10, ellipsis="…")
    assert truncated_cjk is True
    assert count_text_tokens(capped_cjk) <= 10


def test_source_context_splits_by_token_budget_on_grammar_boundaries(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    stmts = "\n".join(f"    total_{i} = compute_value_{i}(alpha_{i}, beta_{i})" for i in range(30))
    code = f"def compute_all():\n{stmts}\n    return total_0\n"
    (repo / "mod.py").write_text(code, encoding="utf-8")

    ctx = source_context.build_context(repo, paths=["mod.py"], max_segment_tokens=60)
    chunks = [c for c in ctx["chunks"] if c["path"] == "mod.py"]
    fn_chunks = [c for c in chunks if c["name"] == "compute_all"]
    assert len(fn_chunks) > 1
    assert "".join(c["text"] for c in chunks) == code
    assert all(count_text_tokens(c["text"]) <= 60 for c in fn_chunks)


def test_source_context_reports_oversized_token_in_tokens(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    big_literal = " ".join(f"tok_{i}" for i in range(40))
    code = f'def f():\n    return "{big_literal}"\n'
    (repo / "big.py").write_text(code, encoding="utf-8")

    ctx = source_context.build_context(repo, paths=["big.py"], max_segment_tokens=15)
    assert "".join(c["text"] for c in ctx["chunks"]) == code
    flags = [d for d in ctx["diagnostics"] if d["code"] == "oversized_token"]
    assert flags and all("tokens, above the 15-token target" in d["message"] for d in flags)


def test_declaration_signature_capped_in_tokens(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    params = ", ".join(f"param_{i}: int = {i}" for i in range(80))
    (repo / "sig.py").write_text(f"def wide({params}):\n    return 1\n", encoding="utf-8")

    ctx = source_context.build_context(repo, paths=["sig.py"])
    fn = next(c for c in ctx["chunks"] if c["name"] == "wide")
    assert count_text_tokens(fn["signature"]) <= limits.SIGNATURE_MAX_TOKENS


def test_layers_length_signals_use_tokens() -> None:
    long_title = " ".join(f"SubsystemComponent{i}" for i in range(10))
    long_cap = " ".join(f"coordinates_step_{i}" for i in range(40))
    answer = {
        "groups": [{
            "title": long_title,
            "capability": long_cap,
            "summary": "Short summary.",
            "members": ["u1", "u2"],
        }]
    }
    labels = {"a.py::function::f1": "u1", "a.py::function::f2": "u2"}
    groups, flags, sigs = layers.decode_with_signals(answer, {"members": list(labels)}, labels, 1, {})
    assert len(groups) == 1
    codes = {s.code for s in sigs}
    assert {"title_length_signal", "capability_length_signal"} <= codes
    assert all("tokens (soft signal" in f for f in flags if "length_signal:" in f)


def test_deepen_and_page_briefs_and_ask_use_token_budgets() -> None:
    source = "\n".join(f"x_{i} = compute_something({i}, mode='fast')" for i in range(1, 51))
    text, used_tokens, shown = deepen._numbered(source, [[1, 50]], 80)
    assert text and used_tokens <= 80 and shown[0][0] == 1 and shown[0][1] < 50
    assert "not shown" in text

    lines = [f"{i:>5}  val_{i} = func_{i}(a, b)" for i in range(1, 41)]
    kept, more = limits.slice_lines_by_tokens(lines, 50)
    assert kept and more > 0
    assert count_text_tokens("\n".join(kept)) <= 50

    summary = page_briefs._summary({"explain": " ".join(f"detail_word_{i}" for i in range(50))})
    assert count_text_tokens(summary) <= page_briefs.MAX_SUMMARY_TOKENS
    assert concrete_facts.MAX_TEXT_TOKENS == limits.CONCRETE_FACT_MAX_TOKENS
    assert ask.SLICE_TOKENS == limits.ASK_SLICE_MAX_TOKENS
