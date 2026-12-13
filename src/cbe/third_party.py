"""Which packages the code imports that are not in the checkout, and where the checkout imports them.

Why: a reader who meets ``import rolldown`` or ``github.com/pocketbase/pocketbase`` in a slice goes
looking for that package's code on disk. It is not there (a checkout carries no installed
dependencies), and the search is a slow scan of the whole filesystem that answers nothing. The
lookup commands therefore name such packages as "not in this checkout" next to the code that
imports them, and ``cbe ask --list`` points at the lines that import it.

How: one regular expression per language over the live files; a module is local when the checkout
holds it (a top-level directory or file, a workspace package, the Go module path, a workspace
crate). No model call and no graph: the catalog keeps resolved edges only.
"""
from __future__ import annotations

import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", "dist", "build", "vendor", "target", ".venv", "venv", "__pycache__",
             ".tox", ".mypy_cache", ".pytest_cache", "site-packages", ".next", "coverage"}
PY = {".py", ".pyi"}
JS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"}
MAX_FILES = 6000
MAX_BYTES = 400_000

PY_IMPORT = re.compile(r"^[ \t]*(?:from[ \t]+([A-Za-z_]\w*)[\w.]*[ \t]+import\b|import[ \t]+([A-Za-z_]\w*))", re.M)
JS_IMPORT = re.compile(r"""(?:\bfrom\s*|^\s*import\s*|\bimport\s*\(\s*|\brequire\s*\(\s*)['"]([^'"\s]+)['"]""", re.M)
GO_IMPORT = re.compile(r'^import\s*\(([^)]*)\)|^import\s+(?:[\w.]+\s+)?"([^"]+)"', re.M)
RS_IMPORT = re.compile(r"^\s*(?:pub(?:\([\w\s]+\))?\s+)?(?:use\s+(?:::)?([A-Za-z_]\w*)::|extern\s+crate\s+([A-Za-z_]\w*))", re.M)
NODE_BUILTINS = {"assert", "buffer", "child_process", "cluster", "crypto", "dgram", "dns", "events", "fs", "http",
                 "http2", "https", "module", "net", "os", "path", "perf_hooks", "process", "querystring",
                 "readline", "stream", "string_decoder", "timers", "tls", "tty", "url", "util", "v8", "vm",
                 "worker_threads", "zlib", "async_hooks", "inspector", "constants", "diagnostics_channel"}
RS_LOCAL = {"std", "core", "alloc", "crate", "self", "super", "proc_macro", "test"}


def _code_files(root: Path):
    count = 0
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            suffix = os.path.splitext(name)[1]
            if suffix in PY or suffix in JS or suffix in {".go", ".rs"}:
                yield Path(base) / name
                count += 1
                if count >= MAX_FILES:
                    return


def _read(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


@lru_cache(maxsize=8)
def _local_names(root: Path) -> dict[str, frozenset[str]]:
    """Names the checkout itself provides, per language family."""
    py = {p.stem if p.suffix == ".py" else p.name for base in (root, root / "src", root / "lib")
          if base.is_dir() for p in base.iterdir() if p.is_dir() or p.suffix == ".py"}
    js, rs, go = set(), set(), set()
    for manifest in ("package.json", "Cargo.toml", "go.mod"):
        for path in [root / manifest, *sorted(root.glob(f"*/{manifest}")), *sorted(root.glob(f"*/*/{manifest}"))]:
            if any(part in SKIP_DIRS for part in path.relative_to(root).parts) or not path.is_file():
                continue
            text = _read(path)
            if manifest == "package.json":
                try:
                    name = json.loads(text).get("name")
                except (ValueError, AttributeError):
                    name = None
                if isinstance(name, str):
                    js.add(name)
            elif manifest == "Cargo.toml":
                match = re.search(r'^\[package\][^\[]*?^name\s*=\s*"([^"]+)"', text, re.M | re.S)
                if match:
                    rs.add(match.group(1).replace("-", "_"))
            else:
                match = re.search(r"^module\s+(\S+)", text, re.M)
                if match:
                    go.add(match.group(1))
    return {"py": frozenset(py), "js": frozenset(js), "rs": frozenset(rs), "go": frozenset(go)}


def _package(spec: str) -> str:
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") and len(parts) > 1 else parts[0]


def imports_of(root: Path, rel_path: str) -> list[tuple[str, int]]:
    """Third-party packages one file imports, with the line of the first import, in file order."""
    path = root / rel_path
    suffix = path.suffix
    text = _read(path)
    if not text:
        return []
    local = _local_names(root)
    found: dict[str, int] = {}

    def add(name: str, offset: int) -> None:
        if name and name not in found:
            found[name] = text.count("\n", 0, offset) + 1

    if suffix in PY:
        stdlib = sys.stdlib_module_names
        for match in PY_IMPORT.finditer(text):
            name = match.group(1) or match.group(2)
            if name not in stdlib and name not in local["py"]:
                add(name, match.start())
    elif suffix in JS:
        for match in JS_IMPORT.finditer(text):
            spec = match.group(1)
            if spec.startswith((".", "/", "#", "~", "@/", "node:", "virtual:", "\0")) or "${" in spec:
                continue
            name = _package(spec)
            if name not in NODE_BUILTINS and name not in local["js"] and not name.startswith("$"):
                add(name, match.start())
    elif suffix == ".go":
        for match in GO_IMPORT.finditer(text):
            specs = re.findall(r'"([^"]+)"', match.group(1)) if match.group(1) is not None else [match.group(2)]
            for spec in specs:
                if "." in spec.split("/")[0] and not any(spec == m or spec.startswith(m + "/") for m in local["go"]):
                    add("/".join(spec.split("/")[:3]), match.start())
    elif suffix == ".rs":
        for match in RS_IMPORT.finditer(text):
            name = match.group(1) or match.group(2)
            if name not in RS_LOCAL and name not in local["rs"]:
                add(name, match.start())
    return list(found.items())


def external_packages(root: Path | None, rel_paths: list[str], limit: int = 8) -> list[str]:
    """Third-party packages imported by these files, first seen first."""
    if root is None:
        return []
    names: list[str] = []
    for rel in dict.fromkeys(rel_paths):
        for name, _ in imports_of(root, rel):
            if name not in names:
                names.append(name)
    return names[:limit]


def note(root: Path | None, rel_paths: list[str]) -> str:
    """One line for the end of a lookup result; empty when the code imports nothing third-party."""
    names = external_packages(root, rel_paths)
    if not names:
        return ""
    return ("Third-party packages this code imports (" + ", ".join(names) + ") are not in this checkout: "
            "do not search the disk for them; answer from how this code calls them.")


def importers(root: Path | None, term: str, limit: int = 5) -> tuple[str, list[str]]:
    """When ``term`` names a third-party package the checkout imports: its name and up to ``limit``
    ``path:Lline`` places that import it. ``("", [])`` otherwise."""
    if root is None or not term.strip() or " " in term.strip():
        return "", []
    wanted = term.strip().casefold()
    places: list[str] = []
    name_found = ""
    for path in _code_files(root):
        rel = path.relative_to(root).as_posix()
        for name, line in imports_of(root, rel):
            folded = name.casefold()
            if folded == wanted or folded.rsplit("/", 1)[-1] == wanted:
                name_found = name_found or name
                places.append(f"{rel}:L{line}")
                break
        if len(places) >= limit:
            break
    return name_found, places


def declared_version(root: Path | None, name: str) -> str:
    """``package.json: ^1.2.3`` style, from the top-level manifest; empty when not declared there."""
    if root is None:
        return ""
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(_read(pkg))
        except ValueError:
            data = {}
        for field in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            version = (data.get(field) or {}).get(name)
            if isinstance(version, str):
                return f"package.json {field}: {version}"
    for manifest in ("go.mod", "pyproject.toml", "Cargo.toml", "setup.cfg", "setup.py"):
        path = root / manifest
        if path.is_file():
            match = re.search(rf"(?<![\w./-]){re.escape(name)}(?![\w./-])[^\n,\]]*", _read(path), re.I)
            if match:
                return f"{manifest}: {match.group(0).strip().strip(chr(34) + chr(39))[:80]}"
    return ""
