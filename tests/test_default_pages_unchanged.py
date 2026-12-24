"""The default page modes keep their bytes when a new page mode is added.

``fixtures/default_pages_golden.json`` was written by ``snapshot`` at fed2b9c, before the
``wide`` mode existed. Each case renders a frozen tree with the current code and compares
every published file byte for byte; only the render clock and the temporary path differ
between runs, and both are replaced by fixed strings first.

Regenerate only when a change to the default output is intended:
``python -c "import test_default_pages_unchanged as t; t.write_golden()"`` from ``tests/``.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

import pytest

from cbe import docs

GOLDEN = Path(__file__).parent / "fixtures" / "default_pages_golden.json"
CLOCK = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")

LONG = ("It reads the incoming value, checks the boundary, and returns the result "
        "to the caller. ")


def _layered_case() -> dict:
    """Four levels; only the leaves own units, as in the real v4 runs."""
    rows = [("root", None, 0)]
    rows += [(top, "root", 0) for top in ("t1", "t2")]
    rows += [(f"{top}m{mid}", top, 0) for top in ("t1", "t2") for mid in (1, 2)]
    rows += [(f"{top}m{mid}l{leaf}", f"{top}m{mid}", 3 + leaf)
             for top in ("t1", "t2") for mid in (1, 2) for leaf in (1, 2, 3)]
    units: dict[str, dict] = {}
    nodes = []
    for nid, parent, repeat in rows:
        ids = [f"grp:{nid}-{index}" for index in range(2)] if repeat else []
        for uid in ids:
            units[uid] = {"id": uid, "kind": "group", "summary": "", "explain": LONG * repeat}
        nodes.append({"id": nid, "parent": parent, "title": nid.upper(),
                      "summary": f"{nid} groups related work." if not repeat else "",
                      "capability": f"{nid} is responsible for one thing.", "unit_ids": ids})
    return {"units": units, "tree": {"nodes": nodes, "depends_on": []}}


def _graph_case(tmp: Path) -> dict:
    """The small graph-backed run of the relationship tests: real inventory and one call edge."""
    from test_semantic import SRC, _good_payload, _inventory
    from cbe.graph import graph_quality

    repo = tmp / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg/jobs.py").write_text(SRC)
    inventory = _inventory()
    payload = _good_payload(inventory)
    units = {u["id"]: u for u in payload["units"]}
    a = "pkg/jobs.py::Pool.submit"
    tree = {"nodes": [dict(id="top", parent=None, title="Top", unit_ids=[]),
                      dict(id="root", parent="top", title="Submit", unit_ids=[a]),
                      dict(id="helper", parent="top", title="Reserve",
                           unit_ids=sorted(set(units) - {a}))],
            "depends_on": []}
    evidence = {"schema": "cbe-graph/1", "nodes": [
        dict(id="submit", path="pkg/jobs.py", start_line=11, kind="method"),
        dict(id="reserve", path="pkg/jobs.py", start_line=5, kind="method")],
        "edges": [dict(id="call", kind="call", status="resolved", source="submit", target="reserve",
                       path="pkg/jobs.py", line=12, column=16)]}
    evidence["quality"] = graph_quality(evidence)
    return {"repo": repo, "inventory": inventory, "units": units, "tree": tree,
            "dispositions": payload["dispositions"], "languages": {"pkg/jobs.py": "python"},
            "graph": evidence, "overview": {"overview": "A small pool."}}


CASES = {
    "layered_default": ("layered", {}),
    "layered_budget_600": ("layered", {"page_budget_tokens": 600}),
    "layered_group": ("layered", {"pages": "group"}),
    "graph_default": ("graph", {}),
    "graph_budget_80": ("graph", {"page_budget_tokens": 80}),
}


def _render_case(tmp: Path, name: str) -> dict[str, str]:
    kind, options = CASES[name]
    run = tmp / name / "run"
    if kind == "layered":
        case = _layered_case()
        run.mkdir(parents=True)
        docs.render(run_dir=run, source_root=tmp / name, inventory={}, units=case["units"],
                    dispositions={}, tree=case["tree"], languages={},
                    overview={"overview": "A layered fixture."}, **options)
    else:
        case = _graph_case(tmp / name)
        docs.render(run_dir=run, source_root=case["repo"], inventory=case["inventory"],
                    units=case["units"], dispositions=case["dispositions"], tree=case["tree"],
                    languages=case["languages"], graph=case["graph"], overview=case["overview"],
                    **options)
    files = {}
    for path in sorted([run / "catalog.json", *(run / "docs").rglob("*")]):
        if path.is_file():
            text = path.read_text(encoding="utf-8").replace(str(tmp), "<TMP>")
            files[path.relative_to(run).as_posix()] = CLOCK.sub("<CLOCK>", text)
    return files


def snapshot() -> dict[str, dict[str, str]]:
    with tempfile.TemporaryDirectory() as folder:
        return {name: _render_case(Path(folder), name) for name in CASES}


def write_golden() -> None:
    GOLDEN.write_text(json.dumps(snapshot(), indent=1, sort_keys=True) + "\n", encoding="utf-8")


@pytest.mark.parametrize("name", sorted(CASES))
def test_default_and_group_pages_match_the_pre_wide_bytes(tmp_path: Path, name: str) -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))[name]
    current = _render_case(tmp_path, name)
    # 4.6 writes one more file, the map the next update reads; every file from before keeps its bytes.
    assert sorted(current) == sorted([*golden, "docs/symbol_map.json"])
    for path, text in golden.items():
        assert current[path] == text, f"{name}: {path} changed"
