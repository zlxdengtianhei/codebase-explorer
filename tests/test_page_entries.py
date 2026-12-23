"""The units a reader enters a page by, picked from the call graph for a page's overview."""

from __future__ import annotations

from cbe import page_entries


def _catalog(units: dict, edges: list[tuple[str, str]], pages: dict[str, list[str]]) -> dict:
    return {"units": {uid: {"kind": kind, "ranges": [{"path": uid.split("::")[0], "lines": [[1, lines]]}],
                            "explain": f"`{uid.split('::')[-1]}` does one thing."}
                      for uid, (kind, lines) in units.items()},
            "symbols": {uid: {"unit": uid} for uid in units},
            "edges": {f"{s}->{t}": {"kind": "call", "source_symbol": s, "target_symbol": t, "path": s.split("::")[0]}
                      for s, t in edges},
            "nodes": {root: {"title": root.title(), "unit_ids": ids} for root, ids in pages.items()},
            "pages": {"mode": "budget", "pages": [{"root": root, "members": []} for root in pages]},
            "short_names": {uid: uid.split("::")[-1] for uid in units}}


def test_entries_rank_the_head_of_a_mechanism_configuration_and_entry_files_and_skip_tests() -> None:
    head, step, leaf, cfg, cli, test = ("src/a.py::function::run", "src/a.py::function::step",
                                        "src/a.py::function::leaf", "src/a.py::class::RetryConfig",
                                        "src/cli/main.py::function::_serve_cli", "tests/test_a.py::function::test_run")
    other = "src/b.py::function::caller"
    units = {head: ("function", 30), step: ("function", 20), leaf: ("function", 9), cfg: ("class", 40),
             cli: ("function", 25), test: ("function", 30), other: ("function", 10)}
    edges = [(other, head), (head, step), (step, leaf), (test, head), (test, cfg)]
    catalog = _catalog(units, edges, {"core": [head, step, leaf, cfg, cli, test], "rest": [other]})
    page_of = {uid: root for root, node in catalog["nodes"].items() for uid in node["unit_ids"]}
    picked = page_entries.entries(catalog, catalog["nodes"]["core"]["unit_ids"], page_of, page_entries.call_edges(catalog))
    assert picked[0] == head and test not in picked and leaf not in picked and step not in picked
    assert set(picked) == {head, cfg, cli}
