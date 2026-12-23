"""Attributes stacked before a Rust test module leave no piece of it in the explained code."""
from __future__ import annotations

import pytest

from cbe import tested
from cbe.source_context import _is_only_test_attribute, build_context

STACKS = ["#[cfg(test)]\n#[allow(dead_code)]\n", "#[allow(dead_code)]\n#[cfg(test)]\n",
          "#[cfg(test)]\n#[allow(\n    clippy::unwrap_used,\n    dead_code\n)]\n", "// Tests.\n#[cfg(test)] #[allow(dead_code)]\n"]


@pytest.mark.parametrize("stack", STACKS)
def test_nothing_of_a_test_module_is_left_to_explain(tmp_path, stack):
    pytest.importorskip("tree_sitter_rust")
    (tmp_path / "a.rs").write_text("pub fn walk(d: u32) -> u32 {\n    d + 1\n}\n\n" + stack
                                   + "mod tests {\n    #[test]\n    fn walks() {\n        assert_eq!(super::walk(1), 2);\n    }\n}\n")
    context = build_context(tmp_path, ["a.rs"])
    tested.leave_out(context)
    explained = "".join(chunk["text"] for chunk in context["chunks"] if not chunk.get("index_only"))
    assert "pub fn walk" in explained and "#[" not in explained and "mod tests" not in explained


@pytest.mark.parametrize("text", ["#[allow(dead_code)]\n#[inline]", "#[cfg(test)]\nuse super::*;", "", "// cfg(test)", "#[cfg(test)",
                                  "#[cfg(not(test))]\n#[allow(dead_code)]"])
def test_other_leftover_regions_stay_in_the_explained_code(text):
    assert not _is_only_test_attribute(text.encode())
