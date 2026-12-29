"""Rendering a saved run migrates its page mode without another model call."""
import json

import pytest

from cbe import cli, host_run
from test_host_run import _drive, _repo


@pytest.mark.parametrize("old, new", [("wide", "budget"), ("sections-checked", "sections"), ("group", "group")])
def test_render_and_lookup_with_retired_settings(tmp_path, capsys, old, new):
    run = tmp_path / "run"
    host_run.plan(_repo(tmp_path), run, review="none")
    _drive(run)
    path = run / "host/state.json"
    state = json.loads(path.read_text())
    state.update(pages={"mode": old, "budget": 1700}, build_facts={"facts": 1})
    path.write_text(json.dumps(state))
    (run / "host/deepen.json").write_text('{"schema":"cbe-deepen/1","units":{}}')
    capsys.readouterr()
    assert cli.main(["host", "render", "--run-dir", str(run)]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["verify"]["ok"]
    if old != new:
        assert len(err.splitlines()) == 1 and old in err and new in err
    else:
        assert not err
    assert json.loads(path.read_text())["pages"] == {"mode": new, "budget": 1700}
    assert json.loads((run / "catalog.json").read_text())["pages"]["mode"] == new
    assert cli.main(["host", "render", "--run-dir", str(run)]) == 0
    assert not capsys.readouterr().err
    for cmd in (["query", "main"], ["find", "reserve"], ["source", "--id", "src/pkg/cli.py::function::main"]):
        assert cli.main([*cmd, "--run-dir", str(run)]) == 0
        assert capsys.readouterr().out
