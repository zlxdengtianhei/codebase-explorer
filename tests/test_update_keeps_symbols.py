"""An update may not lose, without a word, a symbol the earlier run explained or a declaration it is the first to see."""
from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

import pytest

from cbe import host_run
from cbe.api_completion import Completion, _csv_row
from test_generate import _semantic_answer

generator = importlib.import_module("cbe.generate")

EXE = ("export interface ExeOptions {\n  fileName?: string\n}\n\nexport interface SeaConfig {\n  main?: string\n}\n\n"
       "export type Platform = 'linux' | 'mac'\n\n"
       "export function buildExe(options: ExeOptions) {\n  return options.fileName\n}\n\n"
       "export function cleanExe(path: string) {\n  return path.trim()\n}\n")
CLIENT = ("export interface ClientOptions {\n  url: string\n}\n\nexport type Mode = 'dev' | 'build'\n\n"
          "export declare function connect(options: ClientOptions): Mode\n")
INLINE = "\ndeclare module '*?inline' {\n  const css: string\n  export default css\n}\n"
MOD = "pub mod walk;\npub mod filter;\npub mod types;\n\npub fn root() -> u32 {\n    1\n}\n"
UTILS = "export function toArray(value: unknown) {\n  return [value]\n}\n\nexport function noop() {\n  return undefined\n}\n"


def _play(monkeypatch, grouped=(), silent=(), not_in_repair=()) -> list[str]:
    """A model that explains every symbol it is shown but those named in ``silent``; the names in ``grouped``
    share one unit in a first reading. With ``not_in_repair`` its review asks for a repair, and the repair
    leaves those names out. Returns the detail prompts it gets."""
    prompts: list[str] = []

    def fake(**kw):
        prompt = kw["prompt"]
        value = _semantic_answer(prompt)
        if not_in_repair and "TASK: Check these structured detail units" in prompt:
            value = {"decision": "needs_repair", "issues": ["say what it returns"]}
        left_out = not_in_repair if "Correct these review findings" in prompt else silent
        if "SYMBOLS" in prompt and "units" in value:
            prompts.append(prompt)
            listed = prompt.split("SYMBOLS", 1)[1].split("FOLLOW-UP", 1)[0].split("SOURCE", 1)[0]
            rows = [(int(number), name) for number, name in
                    re.findall(r"(?m)^(\d+) [a-z_]+ (.+?)(?: L[\d,-]+)?$", listed) if name not in left_out]
            together = [number for number, name in rows if name in grouped] if "STILL WITHOUT" not in prompt else []
            value = {"units": [{"h": [number], "explain": "It does one job of this file."}
                               for number, _ in rows if number not in together]
                     + ([{"h": together, "title": "shared types", "explain": "They hold what the file shares."}] if together else [])}
        _csv_row(kw["csv_path"], {"task": kw["task"], "attempt": kw["attempt"], "input_tokens": 500,
                                  "output_tokens": 2, "cache_tokens": 0, "result": "ok", "seconds": .01})
        return Completion(value, None, json.dumps(value), {"input": 500, "output": 2, "cache": 0}, .01)

    monkeypatch.setattr(generator, "invoke", fake)
    return prompts


def _repo(tmp_path: Path, **files: str) -> Path:
    for name, text in files.items():
        path = tmp_path / "repo" / "src" / name.replace("__", ".")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path / "repo"


def _run(tmp_path: Path, name: str, before: str | None = None, **options) -> dict:
    return generator.generate(tmp_path / "repo", tmp_path / name, model="m", review=options.pop("review", "none"), jobs=1,
                              update_from=tmp_path / before if before else None, **options)


def _index(run: Path) -> dict[str, dict]:
    return json.loads((run / "catalog.json").read_text(encoding="utf-8"))["symbol_index"]


def _on_a_page(run: Path) -> set[str]:
    return {sid for sid, row in _index(run).items() if row["page"]}


def _check(run: Path, name: str = "earlier_symbols_explained") -> dict:
    rows = [row for row in host_run.verify(run)["checks"] if row["check"] == name]
    assert rows, f"verify has no check {name}"
    return rows[0]


@pytest.mark.parametrize("name, text, grouped, change", [
    ("exe__ts", EXE, {"ExeOptions", "SeaConfig"}, ("  fileName?: string\n", "  fileName?: string\n  outDir?: string\n")),
    ("mod__rs", MOD, {"walk", "filter", "types"}, ("pub mod filter;", "pub(crate) mod filter;")),
])
def test_a_changed_member_of_a_group_unit_does_not_lose_the_group(tmp_path, monkeypatch, name, text, grouped, change):
    # tsdown C4->C5: ``ExeOptions`` got a field, its unit with ``SeaConfig`` was dropped, and neither was on any
    # page after the update. walker lost 14 modules of its ``mod.rs`` files in the same way.
    if name.endswith("rs"):
        pytest.importorskip("tree_sitter_rust")
    repo = _repo(tmp_path, **{name: text, "utils__ts": UTILS})
    prompts = _play(monkeypatch, grouped)
    assert _run(tmp_path, "run1")["status"] == "complete"
    explained = _on_a_page(tmp_path / "run1")
    assert {row["unit"] for sid, row in _index(tmp_path / "run1").items() if sid.split("::")[-1] in grouped} != {None}
    path = repo / "src" / name.replace("__", ".")
    path.write_text(path.read_text(encoding="utf-8").replace(*change), encoding="utf-8")
    prompts.clear()
    assert _run(tmp_path, "run2", "run1")["status"] == "complete"
    assert len(prompts) == 1
    asked = prompts[0].split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1]
    assert all(symbol in asked for symbol in grouped) and "noop" not in asked
    assert {sid for sid in explained if not sid.startswith("grp:")} <= _on_a_page(tmp_path / "run2")
    assert _check(tmp_path / "run2")["ok"]


def test_a_declaration_new_to_a_known_file_is_asked_about(tmp_path, monkeypatch):
    # tsdown C0->C1: ``client.d.ts`` got ``declare module '*?inline'`` and the update called no model for it.
    repo = _repo(tmp_path, client__d__ts=CLIENT, utils__ts=UTILS)
    prompts = _play(monkeypatch)
    _run(tmp_path, "run1")
    (repo / "src" / "client.d.ts").write_text(CLIENT + INLINE, encoding="utf-8")
    prompts.clear()
    assert _run(tmp_path, "run2", "run1")["status"] == "complete"
    assert len(prompts) == 1 and "'*?inline'" in prompts[0].split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1]
    assert "src/client.d.ts::module::'*?inline'" in _on_a_page(tmp_path / "run2")


def test_a_batch_read_from_the_start_is_asked_again_for_what_its_answer_left_out(tmp_path, monkeypatch):
    # Nothing of the batch could be kept, so the whole of it is asked; an answer may leave types out, but not
    # those the earlier run explained. When no answer explains them, the run says so and verify accepts it.
    repo = _repo(tmp_path, exe__ts=EXE)
    _play(monkeypatch, {"ExeOptions", "SeaConfig", "Platform", "buildExe", "cleanExe"})
    _run(tmp_path, "run1")
    path = repo / "src" / "exe.ts"
    path.write_text(EXE.replace("  main?: string\n", "  main?: string\n  assets?: string\n"), encoding="utf-8")
    prompts = _play(monkeypatch, silent={"ExeOptions"})
    assert _run(tmp_path, "run2", "run1")["status"] == "complete"
    assert len(prompts) > 1 and "ExeOptions" in prompts[1].split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1]
    assert "Platform" not in prompts[1]
    tasks = json.loads((tmp_path / "run2/host/state.json").read_text(encoding="utf-8"))["tasks"]
    assert [flag for task in tasks.values() for flag in task["flags"] if flag.startswith("unexplained: ")] == \
        ["unexplained: src/exe.ts::interface::ExeOptions"]
    assert _check(tmp_path / "run2")["ok"]


def test_a_repair_is_asked_again_for_what_it_left_out(tmp_path, monkeypatch):
    repo = _repo(tmp_path, exe__ts=EXE, utils__ts=UTILS)
    _play(monkeypatch)
    _run(tmp_path, "run1")
    (repo / "src" / "exe.ts").write_text(EXE.replace("  main?: string\n", "  main?: string\n  assets?: string\n"), encoding="utf-8")
    prompts = _play(monkeypatch, not_in_repair={"SeaConfig"})
    assert _run(tmp_path, "run2", "run1", review="all")["status"] == "complete"
    assert any("Correct these review findings" in prompt for prompt in prompts)
    assert "src/exe.ts::interface::SeaConfig" in _on_a_page(tmp_path / "run2")
    assert _check(tmp_path / "run2")["ok"]


def test_code_the_earlier_run_left_without_prose_is_not_asked_about_when_nothing_changed(tmp_path, monkeypatch):
    # The earlier run explained two of the three types, two of them in a group. The third is the same as before.
    _repo(tmp_path, exe__ts=EXE, client__d__ts=CLIENT)
    prompts = _play(monkeypatch, {"ExeOptions", "buildExe"}, silent={"SeaConfig", "Mode"})
    _run(tmp_path, "run1")
    assert "src/exe.ts::interface::SeaConfig" not in _on_a_page(tmp_path / "run1")
    prompts.clear()
    assert _run(tmp_path, "run2", "run1")["status"] == "complete"
    assert prompts == [] and _on_a_page(tmp_path / "run2") == _on_a_page(tmp_path / "run1")
    assert _check(tmp_path / "run2")["ok"]


@pytest.mark.parametrize("lost", ["src/exe.ts::interface::SeaConfig", "src/exe.ts::interface::SignOptions"])
def test_verify_names_a_symbol_the_update_lost(tmp_path, monkeypatch, lost):
    repo = _repo(tmp_path, exe__ts=EXE, utils__ts=UTILS)
    _play(monkeypatch)
    _run(tmp_path, "run1")
    (repo / "src" / "exe.ts").write_text(EXE + "\nexport interface SignOptions {\n  key?: string\n}\n", encoding="utf-8")
    _run(tmp_path, "run2", "run1")
    assert _check(tmp_path / "run2")["ok"]
    # What 4.6.0 did: the accepted answer has no unit for the symbol, and no flag says so.
    for path in (tmp_path / "run2/host/accepted").glob("module_*.json"):
        answer = json.loads(path.read_text(encoding="utf-8"))
        if lost in answer["dispositions"]:
            answer["units"] = [unit for unit in answer["units"] if unit["id"] != lost]
            answer["dispositions"][lost] = {"how": "index_only", "unit": None, "reason": "not explained; indexed without prose"}
            path.write_text(json.dumps(answer), encoding="utf-8")
    row = _check(tmp_path / "run2")
    assert not row["ok"] and row["detail"]["lost"] == [lost]
