"""An update may not lose, without a word, a symbol the earlier run explained or a declaration it is the first to see."""
from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

import pytest

from cbe import cli, host_run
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
        sent = max(500, len(prompt) // 3)
        _csv_row(kw["csv_path"], {"task": kw["task"], "attempt": kw["attempt"], "input_tokens": sent,
                                  "output_tokens": 2, "cache_tokens": 0, "result": "ok", "seconds": .01})
        return Completion(value, None, json.dumps(value), {"input": sent, "output": 2, "cache": 0}, .01)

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


def test_a_batch_read_from_the_start_is_asked_again_for_what_its_answer_left_out(tmp_path, monkeypatch, capsys):
    # Nothing of the batch could be kept, so the whole of it is asked; an answer may leave types out, but not
    # those the earlier run explained. When no answer explains them, the old address is lost.
    repo = _repo(tmp_path, exe__ts=EXE)
    _play(monkeypatch, {"ExeOptions", "SeaConfig", "Platform", "buildExe", "cleanExe"})
    _run(tmp_path, "run1")
    path = repo / "src" / "exe.ts"
    path.write_text(EXE.replace("  main?: string\n", "  main?: string\n  assets?: string\n"), encoding="utf-8")
    prompts = _play(monkeypatch, silent={"ExeOptions"})
    assert _run(tmp_path, "run2", "run1")["status"] == "partial"
    assert len(prompts) > 1 and "ExeOptions" in prompts[1].split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1]
    assert "Platform" not in prompts[1]
    tasks = json.loads((tmp_path / "run2/host/state.json").read_text(encoding="utf-8"))["tasks"]
    assert [flag for task in tasks.values() for flag in task["flags"] if flag.startswith("unexplained: ")] == \
        ["unexplained: src/exe.ts::interface::ExeOptions"]
    run = tmp_path / "run2"
    sid = "src/exe.ts::interface::ExeOptions"
    capsys.readouterr()
    assert cli.main(["host", "verify", "--run-dir", str(run)]) == 3
    report = json.loads(capsys.readouterr().out)
    assert not report["ok"] and _state(run)["status"] == "partial"
    checks = {row["check"]: row for row in report["checks"]}
    assert not checks["earlier_symbols_explained"]["ok"]
    assert checks["earlier_symbols_explained"]["detail"]["lost"] == [sid]
    assert not checks["moved_symbols_reachable"]["ok"]
    moves = json.loads((run / "docs/symbol_moves.json").read_text())["moves"]
    move, = [row for row in moves if row["symbol_id"] == sid]
    assert move["unexplained"] and "deleted" not in move and "new_page" not in move
    _play(monkeypatch)
    assert _run(tmp_path, "fixed", "run1")["status"] == "complete"
    assert sid in _on_a_page(tmp_path / "fixed") and host_run.verify(tmp_path / "fixed")["ok"]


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


@pytest.mark.parametrize("review", ["all", "sample"])
@pytest.mark.parametrize("grouped, change, left_out", [
    ((), ("main?: string", "main?: number"), {"ExeOptions"}),                      # another symbol of the batch changed
    ((), ("", ""), {"ExeOptions", "Platform"}),                                    # nothing changed: the review alone asks
    ({"ExeOptions", "SeaConfig"}, ("return options.fileName", "return options"), {"ExeOptions", "SeaConfig"}),
    ((), ("export type Platform", "export interface SignOptions {\n  key?: string\n}\n\nexport type Platform"), {"ExeOptions", "SignOptions"}),
])
def test_a_repair_may_not_drop_what_the_update_had_kept(tmp_path, monkeypatch, review, grouped, change, left_out):
    # A repair writes the whole batch again, so the units the update kept are not there to fall back on.
    repo = _repo(tmp_path, exe__ts=EXE, utils__ts=UTILS)
    _play(monkeypatch, grouped)
    _run(tmp_path, "run1")
    explained = {sid for sid in _on_a_page(tmp_path / "run1") if not sid.startswith("grp:")}
    (repo / "src" / "exe.ts").write_text(EXE.replace(*change, 1), encoding="utf-8")
    prompts = _play(monkeypatch, not_in_repair=left_out)
    assert _run(tmp_path, "run2", "run1", review=review)["status"] == "complete"
    repair = next(index for index, prompt in enumerate(prompts) if "Correct these review findings" in prompt)
    asked = prompts[repair + 1].split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1]
    assert all(name in asked for name in left_out) and "cleanExe" not in asked
    assert not any("ExeOptions" in prompt.split("SOURCE", 1)[0] for prompt in prompts[:repair])  # the update itself had kept it
    assert explained <= _on_a_page(tmp_path / "run2") and _check(tmp_path / "run2")["ok"]


def test_what_no_answer_of_a_repair_explains_is_listed_once(tmp_path, monkeypatch):
    repo = _repo(tmp_path, exe__ts=EXE, utils__ts=UTILS)
    _play(monkeypatch)
    _run(tmp_path, "run1")
    (repo / "src" / "exe.ts").write_text(EXE + "\nexport interface SignOptions {\n  key?: string\n}\n", encoding="utf-8")
    _play(monkeypatch, silent={"SignOptions", "ExeOptions"}, not_in_repair={"SignOptions", "ExeOptions"})
    result = _run(tmp_path, "run2", "run1", review="all")
    assert result["status"] == "partial"
    assert _check(tmp_path / "run2")["detail"]["lost"] == ["src/exe.ts::interface::ExeOptions"]
    # module_1 did not explain SignOptions either, but it is the repair's answer that stands.
    assert result["unexplained"] == [{"task": "repair_1", "symbol": f"src/exe.ts::interface::{name}"} for name in ("ExeOptions", "SignOptions")]


def _drop(run: Path, task: str, lost: str) -> None:
    """Take a symbol's unit out of an accepted answer, as if the answer had never named it."""
    path = run / "host" / "accepted" / f"{task}.json"
    answer = json.loads(path.read_text(encoding="utf-8"))
    answer["units"] = [unit for unit in answer["units"] if unit["id"] != lost]
    answer["dispositions"][lost] = {"how": "index_only", "unit": None, "reason": "not explained; indexed without prose"}
    path.write_text(json.dumps(answer), encoding="utf-8")


def _state(run: Path, change=None) -> dict:
    path = run / "host" / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    if change is not None:
        change(state)
        path.write_text(json.dumps(state), encoding="utf-8")
    return state


def test_a_flag_of_the_answer_a_repair_replaced_excuses_nothing(tmp_path, monkeypatch):
    lost = "src/exe.ts::interface::SignOptions"
    repo = _repo(tmp_path, exe__ts=EXE, utils__ts=UTILS)
    _play(monkeypatch)
    _run(tmp_path, "run1")
    (repo / "src" / "exe.ts").write_text(EXE + "\nexport interface SignOptions {\n  key?: string\n}\n", encoding="utf-8")
    _play(monkeypatch, silent={"SignOptions"}, not_in_repair={"cleanExe"})  # the repair explains it
    result = _run(tmp_path, "run2", "run1", review="all")
    assert f"unexplained: {lost}" in _state(tmp_path / "run2")["tasks"]["module_1"]["flags"]
    assert lost in _on_a_page(tmp_path / "run2") and result["unexplained"] == []
    _drop(tmp_path / "run2", "repair_1", lost)
    row = _check(tmp_path / "run2")
    assert not row["ok"] and row["detail"]["lost"] == [lost]


def _as_460_planned(run: Path) -> None:
    """What 4.6.0 wrote for the same plan: the symbols to ask for beside the kept units, only for a batch that keeps
    some, and neither the symbols without prose nor the files of the earlier run."""
    ask = []
    _state(run, lambda state: ask.extend(state["update_from"].pop("ask")))
    path = run / "host" / "partial" / "module_1.json"
    if path.is_file():
        partial = json.loads(path.read_text(encoding="utf-8"))
        kept = {sid for unit in partial["units"] for sid in [unit["id"], *(unit.get("members") or [])]}
        path.write_text(json.dumps({**partial, "ask": [sid for sid in ask if sid not in kept]}), encoding="utf-8")
    path = run / "host" / "earlier_docs.json"
    kept = {key: value for key, value in json.loads(path.read_text(encoding="utf-8")).items() if key not in {"unexplained", "files"}}
    path.write_text(json.dumps(kept), encoding="utf-8")


@pytest.mark.parametrize("review, silent, lost", [
    ("none", {"SeaConfig"}, ["SeaConfig"]),        # changed, and explained before
    ("none", {"SignOptions"}, ["SignOptions"]),    # new: only the list 4.6.0 had made names it
    ("all", {"ExeOptions"}, ["ExeOptions"]),       # a kept one the repair leaves out: on no list of 4.6.0
])
def test_an_update_planned_by_460_goes_on_with_its_questions(tmp_path, monkeypatch, review, silent, lost):
    repo = _repo(tmp_path, exe__ts=EXE, utils__ts=UTILS)
    _play(monkeypatch)
    _run(tmp_path, "run1")
    (repo / "src" / "exe.ts").write_text(EXE.replace("main?: string", "main?: number")
                                         + "\nexport interface SignOptions {\n  key?: string\n}\n", encoding="utf-8")
    plan = host_run.plan
    monkeypatch.setattr(host_run, "plan", lambda *args, **kw: [plan(*args, **kw), _as_460_planned(tmp_path / "run2")][0])
    prompts = _play(monkeypatch, silent=silent, not_in_repair=silent if review == "all" else ())
    result = _run(tmp_path, "run2", "run1", review=review)
    assert "SeaConfig" in prompts[0].split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1]
    new_only = silent == {"SignOptions"}
    assert result["status"] == ("complete" if new_only else "partial")
    assert _check(tmp_path / "run2")["ok"] is new_only
    assert [row["symbol"] for row in result["unexplained"]] == [f"src/exe.ts::interface::{name}" for name in lost]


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
    _drop(tmp_path / "run2", next(tid for tid in ("module_1", "module_2") if lost in json.loads(
        (tmp_path / f"run2/host/accepted/{tid}.json").read_text(encoding="utf-8"))["dispositions"]), lost)
    row = _check(tmp_path / "run2")
    assert not row["ok"] and row["detail"]["lost"] == [lost]


@pytest.mark.parametrize("before", ["\n", CLIENT])
def test_verify_names_the_first_declaration_of_a_file_that_was_empty(tmp_path, monkeypatch, before):
    lost = "src/client.d.ts::module::'*?inline'"
    repo = _repo(tmp_path, exe__ts=EXE, client__d__ts=before)
    _play(monkeypatch)
    _run(tmp_path, "run1")
    assert _state(tmp_path / "run1")["inventory"]["src/client.d.ts"]["known_empty"] is (before == "\n")
    (repo / "src" / "client.d.ts").write_text(before + INLINE, encoding="utf-8")
    (repo / "src" / "fresh.d.ts").write_text(INLINE.replace("inline", "url"), encoding="utf-8")
    _play(monkeypatch, silent={"'*?inline'", "'*?url'"})
    assert _run(tmp_path, "run2", "run1")["status"] == "complete" and _check(tmp_path / "run2")["ok"]
    unflagged = lambda state: [task.update(flags=[flag for flag in task["flags"] if not flag.startswith("unexplained: ")])
                               for task in state["tasks"].values()]
    _state(tmp_path / "run2", unflagged)
    row = _check(tmp_path / "run2")
    assert not row["ok"] and row["detail"]["lost"] == [lost, "src/fresh.d.ts::module::'*?url'"]
    # The notes of an update made by 4.6.0 name no files: its new declarations are not looked at.
    _as_460_planned(tmp_path / "run2")
    assert _check(tmp_path / "run2")["ok"]


KEYS = "export interface Key {\n  value: string\n}\n\nexport type Name = string\n"


def test_new_file_in_a_fully_reread_batch_needs_an_explanation_or_a_flag(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path, keys__d__ts=KEYS)
    _play(monkeypatch, silent={"Key", "Name"})
    _run(tmp_path, "first")
    assert not _on_a_page(tmp_path / "first")
    (repo / "src/more.d.ts").write_text(KEYS, encoding="utf-8")
    prompts = _play(monkeypatch, silent={"Key", "Name"})
    result = _run(tmp_path, "next", "first")
    run = tmp_path / "next"
    sid = "src/more.d.ts::interface::Key"
    assert result["status"] == "complete" and _check(run)["ok"]
    assert _index(run)[sid]["how"] == "index_only"
    assert "STILL WITHOUT" not in prompts[0]
    flags = [row["symbol"] for row in result["unexplained"]]
    _state(run, lambda state: [task["flags"].remove(f"unexplained: {sid}") for task in state["tasks"].values()
                               if f"unexplained: {sid}" in task["flags"]])
    capsys.readouterr()
    assert cli.main(["host", "verify", "--run-dir", str(run)]) == 3
    assert not json.loads(capsys.readouterr().out)["ok"]
    assert _check(run)["detail"]["lost"] == [sid]
    assert sid in flags and all(flag.startswith("src/more.d.ts::") for flag in flags)
    assert "Key" in prompts[1].split("SYMBOLS STILL WITHOUT A DETAIL", 1)[1]


def _answer_not_done(run: Path) -> None:
    _state(run, lambda state: state["tasks"]["module_1"].update(status="failed"))


@pytest.mark.parametrize("name, after, asked", [
    ("unchanged", {}, 0),
    ("moved down", {"keys.d.ts": "\n\n" + KEYS}, 0),
    ("changed", {"keys.d.ts": KEYS.replace("value: string", "value: number")}, 1),
    ("one gone", {"keys.d.ts": KEYS.split("\n\n")[0] + "\n"}, 1),
    ("a new file", {"more.d.ts": KEYS}, 1),
    ("no answer before", _answer_not_done, 1),
])
def test_a_batch_the_earlier_run_only_indexed_is_not_read_again_while_it_is_the_same(tmp_path, monkeypatch, name, after, asked):
    # The model may answer {"units": []} for types and constants. That is an answer: the same code is not asked about again.
    repo = _repo(tmp_path, keys__d__ts=KEYS)
    _play(monkeypatch, silent={"Key", "Name"})
    assert _run(tmp_path, "run1")["status"] == "complete" and _on_a_page(tmp_path / "run1") == set()
    if callable(after):
        after(tmp_path / "run1")
    else:
        for path, text in after.items():
            (repo / "src" / path).write_text(text, encoding="utf-8")
    prompts = _play(monkeypatch, silent={"Key", "Name"})
    result = _run(tmp_path, "run2", "run1")
    assert result["status"] == "complete" and _check(tmp_path / "run2")["ok"]
    assert (len(prompts) >= 1) == bool(asked) and (asked or result["calls"] == 0)
    index = _index(tmp_path / "run2")
    assert all(index[sid]["how"] == "index_only" for sid in index) and len(index) >= 1


def test_only_the_indexed_batch_that_changed_is_read_again(tmp_path, monkeypatch):
    # Batches without a unit beside one that has units: a change in one of them leaves the others alone.
    repo = _repo(tmp_path, exe__ts=EXE)
    rows = [f"Row{number}" for number in range(8)]
    text = "".join(f"export interface {row} {{\n" + "".join(f"  field_{at}: string  // what column {at} holds\n" for at in range(60)) + "}\n\n"
                   for row in rows)
    for folder in ("east", "north", "west"):
        (repo / folder).mkdir()
        (repo / folder / "rows.d.ts").write_text(text, encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"batch_target_tokens": 5000, "batch_max_tokens": 9000}), encoding="utf-8")
    _play(monkeypatch, silent=set(rows))
    assert _run(tmp_path, "run1", config=config)["status"] == "complete"
    (repo / "west" / "rows.d.ts").write_text(text.replace("field_7: string", "field_7: number", 1), encoding="utf-8")
    prompts = _play(monkeypatch, silent=set(rows))
    assert _run(tmp_path, "run2", "run1", config=config)["status"] == "complete"
    assert prompts and all("west/rows.d.ts" in prompt and "north/" not in prompt and "east/" not in prompt for prompt in prompts)
    flags = [flag for task in _state(tmp_path / "run2")["tasks"].values() if task["kind"] == "module" for flag in task["flags"]]
    assert any(flag.endswith("indexed without a unit") for flag in flags)


def test_failed_module_in_update_holds_carried_over_layers_until_resume(tmp_path, monkeypatch):
    # A detail batch that fails during --update must not reconcile layers with its units missing
    # (which would drop the carried-over tree and rewrite page addresses after --resume).
    repo = tmp_path / "repo"
    for pkg in ("alpha", "beta", "gamma"):
        (repo / pkg).mkdir(parents=True)
        body = "".join(
            f"def {pkg}_fn_{i}(x: int) -> int:\n"
            f"    \"\"\"Handle {pkg} stage {i} workflow step.\"\"\"\n"
            f"    return x + {i}\n\n"
            for i in range(10)
        )
        (repo / pkg / "mod.py").write_text(body, encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"batch_target_tokens": 300, "batch_max_tokens": 500}), encoding="utf-8")
    _play(monkeypatch)
    r1 = _run(tmp_path, "run1", config=config)
    assert r1["status"] == "complete"
    before_state = _state(tmp_path / "run1")
    before_layers = {tid for tid, t in before_state["tasks"].items() if t["kind"] == "layer"}
    assert before_layers and len(before_state["modules"]) >= 2
    before_pages = {sid: row["page"] for sid, row in _index(tmp_path / "run1").items() if row.get("page")}

    # Modify one function in alpha and one in beta so two modules must be re-read.
    for pkg in ("alpha", "beta"):
        p = repo / pkg / "mod.py"
        p.write_text(p.read_text(encoding="utf-8").replace("return x + 0", "return x + 100", 1), encoding="utf-8")

    # Fail module_1 on every attempt in the first update pass; module_2 succeeds.
    run2 = tmp_path / "run2"
    host_run.plan(repo, run2, review="none", jobs=4, update_from=tmp_path / "run1",
                  batch_target_tokens=300, batch_max_tokens=500)
    first_pass_handed: list[str] = []
    for _ in range(30):
        batch = host_run.next_tasks(run2)["tasks"]
        if not batch:
            break
        for item in batch:
            first_pass_handed.append(item["task"])
            if item["task"] == "module_1":
                host_run.submit(run2, item["task"], error="provider_error:http_400:transient")
                continue
            prompt = Path(item["prompt_file"]).read_text(encoding="utf-8")
            Path(item["output_file"]).write_text(json.dumps(_semantic_answer(prompt)), encoding="utf-8")
            assert host_run.submit(run2, item["task"])["accepted"]

    mid = _state(run2)
    assert mid["status"] == "partial" and mid["tasks"]["module_1"]["status"] == "failed"
    assert not any(tid.startswith("layer_") or tid == "overview" for tid in first_pass_handed), first_pass_handed
    assert mid["clustering"].get("last_update") is None
    for tid in before_layers:
        assert tid in mid["tasks"] and mid["tasks"][tid]["status"] == "done"
    assert "regrouped:" not in (run2 / "progress.log").read_text(encoding="utf-8")

    # Now resume: module_1 succeeds, reconcile runs once on the complete unit set, pages stay intact.
    resumed = host_run.resume(run2)
    assert "module_1" in resumed["retried"]
    for _ in range(30):
        batch = host_run.next_tasks(run2)["tasks"]
        if not batch:
            break
        for item in batch:
            prompt = Path(item["prompt_file"]).read_text(encoding="utf-8")
            Path(item["output_file"]).write_text(json.dumps(_semantic_answer(prompt)), encoding="utf-8")
            assert host_run.submit(run2, item["task"])["accepted"]

    after = _state(run2)
    assert after["status"] == "complete" and after["verify"]["ok"], after["verify"]
    assert after["clustering"].get("last_update", {}).get("reason") != "regrouped"
    after_pages = {sid: row["page"] for sid, row in _index(run2).items() if row.get("page")}
    kept = sum(1 for sid, page in before_pages.items() if after_pages.get(sid) == page)
    assert kept == len(before_pages), f"lost page addresses after resume: {kept}/{len(before_pages)}"
