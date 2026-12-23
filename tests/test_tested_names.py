"""Names a test only mentions, and functions it cannot have called that way, link no test."""
from __future__ import annotations

import pytest

from cbe import tested
from test_tested import _inventory


def _links(files: dict, body: str, test: str = "tests/test_flow.py") -> list[str]:
    return sorted(tested.index(_inventory({**files, test: [("function", "test_x")]}), {}, {test: body}))


CODE = {"lib/plain.py": [("function", "parse_expression"), ("method", "Quantity.to_base_units")]}


def test_a_name_inside_a_string_links_nothing():
    body = ('def test_x():\n    """Like q.to_base_units() and parse_expression(1)."""\n'
            "    check('parse_expression(2)', \"q.to_base_units()\", r'''x.to_base_units()\n''')\n")
    assert _links(CODE, body) == []


def test_code_inside_an_f_string_and_after_a_string_with_a_hash_is_code():
    assert _links(CODE, "def test_x(q):\n    print(f'{q.to_base_units()} parse_expression(1)')\n") == [
        "lib/plain.py::method::Quantity.to_base_units"]
    assert _links(CODE, "def test_x():\n    say(' # '); parse_expression(1)\n") == ["lib/plain.py::function::parse_expression"]


def test_a_test_file_that_does_not_tokenize_is_still_read():
    assert _links(CODE, "def test_x():\n    say('parse_expression(1)')\n    q.to_base_units()\n    (((\n") == [
        "lib/plain.py::method::Quantity.to_base_units"]


def test_a_name_inside_a_string_of_another_language_links_nothing():
    code = {"src/plain.ts": [("function", "parseExpression")]}
    assert _links(code, 'it("x", () => {\n  say("parseExpression(1)", \'parseExpression(2)\');\n});\n', "src/plain.test.ts") == []
    assert _links(code, 'it("x // y", () => { parseExpression(1); });\n', "src/plain.test.ts") == [
        "src/plain.ts::function::parseExpression"]
    rust = {"src/walk.rs": [("function", "parse_expression")]}
    assert _links(rust, "fn test_x<'a>(s: &'a str) { parse_expression(s); let c: &'a str = s; }\n", "tests/walk.rs") == [
        "src/walk.rs::function::parse_expression"]


def test_an_attribute_call_reaches_a_function_only_through_its_module():
    assert _links(CODE, "def test_x(ureg):\n    ureg.parse_expression('m')\n") == []
    for module in ("plain", "lib"):
        assert _links(CODE, f"def test_x():\n    {module}.parse_expression('m')\n") == ["lib/plain.py::function::parse_expression"]


@pytest.mark.parametrize("word", sorted(word for word in tested._COMMON if len(word) >= tested.TELLING_NAME))
def test_a_long_word_said_of_anything_links_no_test(word):
    code = {"lib/plain.py": [("function", word)], "lib/other.py": [("method", f"Store.{word}_all")]}
    assert _links(code, f"def test_x(thing):\n    {word}(1)\n    thing.{word}(1)\n    plain.{word}(1)\n") == []
    assert {"create", "update", "delete", "execute"} <= tested._COMMON


def test_a_function_a_class_takes_as_its_method_is_reached_by_an_attribute_call():
    sources = {"lib/quantity.py": "from . import plain\n\n\nclass Quantity:\n    parse_expression = plain.parse_expression\n"}
    body = "def test_x(q):\n    q.parse_expression('m')\n"
    files = _inventory({**CODE, "lib/quantity.py": [("class", "Quantity")], "tests/test_flow.py": [("function", "test_x")]})
    assert list(tested.index(files, {}, {**sources, "tests/test_flow.py": body})) == ["lib/plain.py::function::parse_expression"]
    passed_on = {"lib/quantity.py": "def f(plain):\n    g(\n        parse_expression=plain.parse_expression,\n    )\n"}
    assert tested.index(files, {}, {**passed_on, "tests/test_flow.py": body}) == {}


def test_a_module_imported_under_another_name_is_still_that_module():
    for line in ("from lib import plain as p", "import lib.plain as p"):
        assert _links(CODE, f"def test_x():\n    {line}\n    p.parse_expression('m')\n") == ["lib/plain.py::function::parse_expression"]


@pytest.mark.parametrize("line", ["from .plain import parse_expression", "from .plain import (\n    other,\n    parse_expression,\n)"])
def test_a_module_that_passes_the_function_on_reaches_it_too(line):
    files = _inventory({**CODE, "lib/facade.py": [("function", "other_thing")], "tests/test_flow.py": [("function", "test_x")]})
    body = "def test_x():\n    facade.parse_expression('m')\n"
    assert list(tested.index(files, {}, {"lib/facade.py": line + "\n", "tests/test_flow.py": body})) == [
        "lib/plain.py::function::parse_expression"]
