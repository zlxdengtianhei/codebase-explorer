"""Names a test only mentions, and functions it cannot have called that way, link no test."""
from __future__ import annotations

import re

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


JS = {"src/amount.js": [("function", "computeAmount")]}
REACHED = ["src/amount.js::function::computeAmount"]


@pytest.mark.parametrize("comment", [
    "/* computeAmount(7) */", "/*\n * computeAmount(7)\n */", "/** see computeAmount(7) */", "/* it's \"x */ /* computeAmount(7) */",
    "// computeAmount(7)", "done();// computeAmount(7)", "// src/*.js\n  /* computeAmount(7) */", "const x = 1// computeAmount(7)",
    "done()// computeAmount(7)", "const x = y// computeAmount(7)", "const x = a[0]// computeAmount(7)",
    "const x = 'a'// computeAmount(7)", "const x = `a`// computeAmount(7)", "const x = /a/// computeAmount(7)",
    "const s = 'a \\\n computeAmount(7)';"])
def test_a_name_inside_a_comment_of_another_language_links_nothing(comment):
    assert _links(JS, f"it('x', () => {{\n  {comment}\n  return 3;\n}});\n", "src/amount.test.js") == []


@pytest.mark.parametrize("before", [
    "", "/* a */ ", "glob('src/*.js'); ", 'glob("/*"); ', "glob(`${dir}/*.js`); ", "const half = total / 2 / count; ",
    "const slashes = /[/*]+/g; ", "const star = /\\/*x/; ", "const url = 'http://x/*'; ", "f(`${computeAmount(7)} text`); // ",
    'const url = "https://example.com"; ', "const url = `https://example.com/${path}`; ", "const ratio = a / b; ",
    "const ratio = a/b/c; ", "const isUrl = (s) => /^https?:\\/\\//.test(s); ", "const tick = /`/; ", "f(`a \\` ${b} \\${`); "])
def test_a_call_beside_what_looks_like_a_comment_still_links(before):
    """Every body ends in a real comment, so an opening that is none would swallow the call."""
    body = f"it('x', () => {{\n  {before}computeAmount(7);\n  /* end */\n}});\n"
    assert _links(JS, body, "src/amount.test.js") == REACHED


def test_the_text_of_a_template_is_no_code_and_its_expressions_are():
    assert _links(JS, "it('x', () => { say(`computeAmount(7)`); });\n", "src/amount.test.js") == []
    assert _links(JS, "it('x', () => { say(`a\n ${computeAmount(7)} b`); });\n", "src/amount.test.js") == REACHED


@pytest.mark.parametrize("inside", [
    "1 /* computeAmount(7) */", '"computeAmount(7)"', "'computeAmount(7)'", "1 // computeAmount(7)\n", "1// computeAmount(7)\n",
    "`computeAmount(7)`", "`a ${1 /* computeAmount(7) */} computeAmount(7)`", "{ a: { b: 1 } } /* computeAmount(7) */",
    "'}' + 'computeAmount(7)'", "a /* } computeAmount(7) */", "/}/.test(a) /* computeAmount(7) */", "a} computeAmount(7) ${b"])
def test_a_comment_or_string_inside_the_expression_of_a_template_is_no_code(inside):
    assert _links(JS, f"it('x', () => {{ say(`x ${{{inside}}}`); }});\n", "src/amount.test.js") == []


@pytest.mark.parametrize("inside", [
    "computeAmount(7)", "f({ a: { b: 1 } }, computeAmount(7))", "'}' + computeAmount(7)", "/* } */ computeAmount(7)",
    "`a ${`b ${computeAmount(7)}`}`", "`a ${1}` + computeAmount(7)", "// }\n computeAmount(7)", "() => { return computeAmount(7); }",
    "a}` + computeAmount(7) + `${b", "/[`}]/.test(a) + computeAmount(7)"])
def test_a_call_inside_the_expression_of_a_template_still_links(inside):
    assert _links(JS, f"it('x', () => {{ say(`x ${{{inside}}} y`); }});\n", "src/amount.test.js") == REACHED


def test_a_template_with_many_levels_is_read_to_its_end():
    deep = "`${" * 3000 + "'computeAmount(7)'" + "}`" * 3000
    assert _links(JS, f"it('x', () => {{ say({deep}); }});\n", "src/amount.test.js") == []
    assert _links(JS, f"it('x', () => {{ say({deep}); computeAmount(7); }});\n", "src/amount.test.js") == REACHED


def test_a_raw_string_of_go_has_no_expressions():
    code, test = {"src/amount.go": [("function", "computeAmount")]}, "src/amount_test.go"
    body = "func TestX(t *testing.T) {{\n\tsay(`foo ${{computeAmount(7)}}`)\n\t{}\n}}\n"
    assert _links(code, body.format("x := 1// computeAmount(7)"), test) == []
    assert _links(code, body.format("computeAmount(7)"), test) == ["src/amount.go::function::computeAmount"]


def test_a_ruby_comment_right_after_code_links_nothing():
    code, test = {"lib/amount.rb": [("function", "compute_amount")]}, "test/amount_test.rb"
    assert _links(code, "def test_x\n  a = 1# compute_amount(7)\nend\n", test) == []
    assert _links(code, "def test_x\n  a =~ /x#{compute_amount(7)}/\nend\n", test) == ["lib/amount.rb::function::compute_amount"]


def test_a_comment_over_several_lines_keeps_the_lines_of_what_follows():
    lines = tested._code_only("src/amount.test.js", "a();\n/* b();\n\n c(); */ d();\ne(`\n`);\nf();\n")
    assert [line.split("(")[0].strip() for line in lines] == ["a", "", "", "d", "e", ");", "f", ""]
    source = "a(`x\n ${b(1 /* c()\n */, `\n${d()}`)\n} y\n`);\ne(); // f()\ng();\n"
    lines = tested._code_only("src/amount.test.js", source)
    assert [re.findall(r"\w(?=\()", line) for line in lines] == [["a"], ["b"], [], ["d"], [], [], ["e"], ["g"], []]


@pytest.mark.parametrize("name, body", [
    ("go", 'func TestX(t *testing.T) {\n\tglob(`src/*.go`)\n\tcomputeAmount(7)\n\t/* end */\n}\n'),
    ("java", 'void testX() {\n  char c = \'"\'; glob("a/*"); computeAmount(7);\n  /* "end" */\n}\n'),
    ("kt", 'fun testX() {\n  val s = """a /* "b\n"""\n  computeAmount(7)\n  /* end */\n}\n'),
    ("rs", "fn test_x<'a>(s: &'a str) { let c = '\"'; computeAmount(s); /* \"end\" */ }\n")])
def test_other_languages_keep_their_calls_and_lose_their_comments(name, body):
    code, test = {f"src/amount.{name}": [("function", "computeAmount")]}, f"tests/amount.{name}"
    assert _links(code, body, test) == [f"src/amount.{name}::function::computeAmount"]
    assert _links(code, body.replace("computeAmount", "/* computeAmount").replace("(7)", "(7) */").replace("(s);", "(s); */"), test) == []


def test_a_ruby_glob_is_no_comment():
    code = {"lib/amount.rb": [("function", "compute_amount")]}
    assert _links(code, "def test_x\n  a = b /*c\n  compute_amount(7)\n  d = %w[x */ y]\nend\n", "test/amount_test.rb") == [
        "lib/amount.rb::function::compute_amount"]


def test_a_comment_or_string_makes_no_tested_by_line_in_a_map(tmp_path, capsys):
    """The whole way: a repository without a graph, a finished run, and what `cbe query` prints."""
    from cbe import cli, host_run
    from test_growth import _run

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "amount.js").write_text("function computeAmount(n) {\n  return n;\n}\n")
    for number, (inside, linked) in enumerate({
            "/* computeAmount(7) */ return 3;": False, "return computeAmount(7);": True,
            "const x = 1// computeAmount(7)\n  return x;": False, "return `x ${1 /* computeAmount(7) */}`;": False,
            'return `x ${"computeAmount(7)"}`;': False, "return `x ${computeAmount(7)}`;": True}.items()):
        (repo / "amount.test.js").write_text(f"function testCase() {{\n  {inside}\n}}\n")
        run = tmp_path / f"run{number}"
        host_run.plan(repo, run, review="none", jobs=8)
        _run(run)
        capsys.readouterr()
        assert cli.main(["query", "--run-dir", str(run), "computeAmount"]) == 0
        assert ("tested_by: amount.test.js::function::testCase [name]" in capsys.readouterr().out) is linked
