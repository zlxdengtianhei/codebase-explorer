"""Repository file membership and canonical graph identities.

All backends and the merge boundary read the files a plan reads: ``batching.candidate_files``.
A file identity can only be constructed for an inventoried repository file.
"""
from __future__ import annotations

import re
from pathlib import Path

from cbe.batching import candidate_files
from cbe.grammars import DEFAULT_EXCLUDE_DIR_NAMES
from ._paths import canonical_repo_path


def repository_files(repo: Path) -> frozenset[str]:
    """Every regular file outside the excluded directories that git does not ignore, found as for a plan;
    symlinks are never followed."""
    repo = repo.resolve()
    paths = (path for path in candidate_files(repo) if path.is_file() and not path.is_symlink())
    return frozenset(rel.as_posix() for rel in (path.relative_to(repo) for path in paths)
                     if DEFAULT_EXCLUDE_DIR_NAMES.isdisjoint(rel.parts))


def file_id(path: str | None, files) -> str | None:
    return "file:" + path if path and path in files and canonical_repo_path(path) == path else None


def validate_identities(nodes, edges, files):
    """Validate backend identities; import resolution belongs to the resolver."""
    aliases, invalid, diagnostics, result = {}, set(), [], []
    for node in nodes:
        native = node["id"]
        if native.startswith("file:"):
            canonical = file_id(node.get("path"), files)
            if canonical is None:
                invalid.add(native)
                diagnostics.append(dict(path=node.get("path"), code="invalid_file_identity",
                                        message=f"discarded non-repository file identity {native}"))
                continue
            aliases[native] = canonical
            node = {**node, "id": canonical}
        result.append(node)
    unique = {n["id"]: n for n in result}
    repaired = []
    include_evidence = {}
    for edge in edges:
        if edge.get("kind") != "import" or edge.get("status") != "resolved":
            continue
        key = (edge.get("source"), edge.get("target"))
        evidence = include_evidence.setdefault(key, {"angle": set(), "quoted": set()})
        for expression in edge.get("expressions") or [edge.get("expression") or ""]:
            match = re.fullmatch(r'#\s*include\s*([<"])([^>"]+)[>"]\s*', expression)
            if match:
                delimiter, token = match.groups()
                if delimiter == '<' and '/' not in token and not edge.get("resolution_basis"):
                    evidence["angle"].add(token)
                elif delimiter == '"':
                    evidence["quoted"].add(token)
    for (source, target), evidence in include_evidence.items():
        if evidence["angle"] and evidence["quoted"]:
            diagnostics.append(dict(path=source, code="external_header_collision",
                message=f"external header and repository header share target {target}",
                angle_headers=sorted(evidence["angle"]), quoted_headers=sorted(evidence["quoted"])))
    for edge in edges:
        edge = dict(edge)
        degraded = False
        for endpoint in ("source", "target"):
            value = edge.get(endpoint)
            if value in invalid:
                edge[endpoint] = None
                degraded = True
            elif value in aliases:
                edge[endpoint] = aliases[value]
                if endpoint == "target" and edge.get("kind") == "import":
                    edge["status"] = "resolved"
        if degraded:
            edge["status"] = "unresolved"
        if (edge.get("kind") == "import" and edge.get("source") is not None
                and edge.get("source") == edge.get("target")):
            diagnostics.append(dict(path=edge.get("path"), code="self_import_suppressed",
                message=f"discarded self import {edge['source']}", expression=edge.get("expression")))
            continue
        repaired.append(edge)
    return list(unique.values()), repaired, diagnostics
