"""Source scan and reading batches: which files are read together by one detail author.

A batch (``Module``) is a reading unit, not a semantic module. Batches keep a
subsystem and its tests apart, keep fitting directory subtrees whole, and join
files linked by imports first, within a token target per batch. A file over the
limit is a batch of its own here; ``cbe.parts`` then cuts it into parts.
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
import subprocess
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Iterable

from cbe import grammars
from cbe.tested import is_test_path
from cbe.token_budget import count_text_tokens


class BatchingError(ValueError):
    """The repository cannot be split into reading batches."""


TARGET_TOKENS = 20_000
MAX_TOKENS = 25_000


@dataclass
class SourceFile:
    path: str
    source: str
    tokens: int
    digest: str
    imports: set[str] = field(default_factory=set)

    @property
    def is_test(self) -> bool:
        return is_test_path(self.path)


@dataclass
class Module:
    number: int
    files: list[SourceFile]
    bucket: str
    title: str = ""
    part: dict | None = None  # one part of a file over the limit (see ``cbe.parts``)

    @property
    def tokens(self) -> int:
        return self.part["tokens"] if self.part else sum(item.tokens for item in self.files)

    @property
    def is_test(self) -> bool:
        return all(item.is_test for item in self.files)


def _imports(path: str, source: str) -> set[str]:
    names: set[str] = set()
    if path.endswith(".py"):
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return names
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
                names.update(node.module + "." + alias.name for alias in node.names)
    else:
        names.update(re.findall(r"#include\s*[\"<]([^\">]+)[\">]", source))
        names.update(re.findall(r"\bfrom\s*[\"']([^\"']+)[\"']", source))
        names.update(re.findall(r"\brequire\s*\(\s*[\"']([^\"']+)[\"']", source))
    return names


def _git(repo: Path, *arguments: str) -> tuple[list[str] | None, str]:
    """The NUL-separated paths a read-only git command prints; or ``None``, and why git cannot answer."""
    environment = {key: value for key, value in os.environ.items() if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}}
    try:
        done = subprocess.run(["git", "-C", str(repo), *arguments], capture_output=True, env=environment, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    if done.returncode != 0:
        return None, done.stderr.decode("utf-8", "replace").strip()
    return [os.fsdecode(path) for path in done.stdout.split(b"\0") if path], ""


def git_lines(repo: Path, *arguments: str) -> list[str] | None:
    """The lines a read-only git command prints; ``None`` when git cannot answer."""
    said, _ = _git(repo, *arguments)
    return None if said is None else [line for text in said for line in text.splitlines()]


def _has_git(folder: Path) -> bool:
    """Whether ``folder`` is the top of a checkout, a damaged one too: its ``.git`` is a file or a link, or
    cannot be read, or holds a part of a repository. An empty ``.git`` never was one."""
    mark = folder / ".git"
    return os.path.lexists(mark) and (not mark.is_dir() or not os.access(mark, os.R_OK | os.X_OK) or any(
        os.path.exists(mark / part) for part in ("HEAD", "objects", "refs", "index", "config")))


def _git_files(repo: Path, *which: str) -> list[str] | None:
    """What ``git ls-files`` lists; ``None`` where git has no say: outside a checkout, and in a folder that git
    itself ignores (a map of it was asked for by name). In a checkout git must answer: without it nobody knows
    which files are ignored, and reading them all would put them into the map unnoticed."""
    if _git(repo, "check-ignore", ".")[0]:
        return None
    listed, why = _git(repo, "ls-files", "-z", *which, "--exclude-standard")
    if listed is None and any(_has_git(folder) for folder in (repo.resolve(), *repo.resolve().parents)):
        raise BatchingError(f"git cannot list the files of {repo}, so it is not known which ones it ignores: {why}")
    return listed


def candidate_files(repo: Path) -> Iterable[Path]:
    """Every file that may be source: in a git checkout the tracked files and the new ones git does not
    ignore, also those of repositories inside it; elsewhere every file. Nothing behind a linked folder:
    git still names the tracked files of a folder that a link, perhaps out of the repository, has replaced."""
    listed = _git_files(repo, "-co")
    if listed is None:
        for folder, inner, names in os.walk(repo):
            inner[:] = [name for name in inner if name not in grammars.DEFAULT_EXCLUDE_DIR_NAMES]
            yield from (Path(folder, name) for name in names)
        return
    root, real = repo.resolve(), {}
    for path in (repo / name for name in dict.fromkeys(listed) if name != "./"):  # a submodule not checked out names itself
        folder = path.parent
        if folder not in real:
            real[folder] = folder.resolve() == root / folder.relative_to(repo)
        if not real[folder]:
            continue
        if path.is_dir() and not path.is_symlink():
            yield from candidate_files(path)
        else:
            yield path


def _is_source(path: Path, repo: Path, suffixes: frozenset[str]) -> bool:
    return (path.suffix.lower() in suffixes and path.is_file() and not path.is_symlink()
            and not any(part in grammars.DEFAULT_EXCLUDE_DIR_NAMES for part in path.relative_to(repo).parts))


def excluded(path: str, patterns: Iterable[str]) -> bool:
    """Whether a ``--exclude`` pattern covers ``path``: the whole path, a folder above it, or, for a pattern
    without a slash, any one name in it. ``*`` crosses folders."""
    for pattern in (pattern.rstrip("/") for pattern in patterns):
        shapes = (pattern, pattern.removeprefix("**/"))
        if any(fnmatchcase(path, shape) or fnmatchcase(path, shape + "/*") for shape in shapes):
            return True
        if "/" not in pattern and any(fnmatchcase(name, pattern) for name in path.split("/")):
            return True
    return False


def source_paths(repo: Path, exclude: Iterable[str] = ()) -> list[Path]:
    """Every regular source file outside the excluded directories, what git ignores and ``exclude``;
    symlinks are never followed."""
    suffixes, exclude = grammars.registered_suffixes() | grammars.FALLBACK_SUFFIXES, list(exclude)
    return sorted(path for path in candidate_files(repo) if _is_source(path, repo, suffixes)
                  and not excluded(path.relative_to(repo).as_posix(), exclude))


def left_out(repo: Path, exclude: Iterable[str]) -> dict[str, Any]:
    """How many source files git ignores and how many ``exclude`` covers; empty when there are none. git names a
    repository inside an ignored folder as one entry and not its files, so those are counted as repositories."""
    suffixes, exclude = grammars.registered_suffixes() | grammars.FALLBACK_SUFFIXES, list(exclude)
    ignored = _git_files(repo, "-oi") or []
    inside = sum(name.endswith("/") and grammars.DEFAULT_EXCLUDE_DIR_NAMES.isdisjoint(name.split("/")) for name in ignored)
    counts = {"git_ignored": sum(_is_source(repo / name, repo, suffixes) for name in ignored),
              **({"ignored_repositories": inside} if inside else {}),
              "excluded": sum(excluded(path.relative_to(repo).as_posix(), exclude) for path in source_paths(repo)) if exclude else 0}
    return {**counts, "patterns": exclude} if any(counts.values()) else {}


def scan(repo: Path, exclude: Iterable[str] = ()) -> list[SourceFile]:
    """Read and measure every file of ``source_paths``."""
    files: list[SourceFile] = []
    for path in source_paths(repo, exclude):
        raw = path.read_bytes()
        try:
            source = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BatchingError(f"source is not UTF-8: {path.relative_to(repo)}") from exc
        rel = path.relative_to(repo).as_posix()
        files.append(SourceFile(rel, source, count_text_tokens(source), hashlib.sha256(raw).hexdigest(),
                                _imports(rel, source)))
    if not files:
        raise BatchingError("no supported source files" + (" are left after --exclude" if exclude else ""))
    return files


def _subsystem(item: SourceFile, production_areas: set[str],
               production_files: list[SourceFile], primary_root: str) -> str:
    parts = Path(item.path).parts
    if not item.is_test:
        if parts[0] != primary_root:
            return parts[0]
        return parts[1] if len(parts) > 2 else "core"

    # A test's physical directory remains its packing boundary. The matching
    # source subsystem only decides where its page appears in the index.
    ignored = {"t", "test", "tests", "unit", "integration", "smoke", "benchmarks"}
    for part in parts[1:-1]:
        if part in ignored:
            continue
        if part in production_areas:
            return part
        for area in sorted(production_areas):
            if part.rstrip("s") == area.rstrip("s"):
                return area
    local_area = next((part for part in parts[1:-1] if part not in ignored), "core")
    stem = Path(item.path).stem.removeprefix("test_").removesuffix("_test")
    if stem in {"__init__", "conftest"}:
        return local_area
    words = set(stem.split("_"))
    for area in sorted(production_areas):
        if area.rstrip("s") in {word.rstrip("s") for word in words}:
            return area
    matches = [(len(Path(source.path).parts),
                _subsystem(source, production_areas, [], primary_root))
               for source in production_files
               if Path(source.path).stem == stem or
               Path(source.path).stem.rstrip("s") == stem.rstrip("s")]
    if matches:
        # A top-level implementation is a better default than an equally
        # named CLI adapter or example nested several directories below it.
        return min(matches)[1]
    return local_area


def _pack_directory(files: list[SourceFile], *, strict: bool = False,
                    target_tokens: int = TARGET_TOKENS, max_tokens: int = MAX_TOKENS) -> list[list[SourceFile]]:
    """Join imports first, then fill only within a specific source directory."""
    groups = {i: [item] for i, item in enumerate(sorted(files, key=lambda item: item.path))}
    tokens = {i: group[0].tokens for i, group in groups.items()}
    candidates: dict[str, set[int]] = {}
    for i, group in groups.items():
        path = Path(group[0].path)
        for name in {group[0].path, path.name, path.stem, ".".join(path.with_suffix("").parts),
                     ".".join(path.with_suffix("").parts[1:])}:
            candidates.setdefault(name, set()).add(i)
    links: dict[int, dict[int, int]] = {i: {} for i in groups}
    for i, group in groups.items():
        targets: set[int] = set()
        for ref in group[0].imports:
            # Exact names and nonempty dotted suffixes implement the original
            # candidate match; a set counts each directed file pair just once.
            keys = {ref} | {ref[pos + 1:] for pos, char in enumerate(ref)
                            if char == "." and ref[pos + 1:]}
            for key in keys:
                targets.update(candidates.get(key, ()))
        for j in targets - {i}:
            links[i][j] = links[i].get(j, 0) + 1
            links[j][i] = links[j].get(i, 0) + 1
    while True:
        pairs = []
        ids = list(groups)
        for offset, left in enumerate(ids):
            for right in ids[offset + 1:]:
                combined_tokens = tokens[left] + tokens[right]
                if combined_tokens > max_tokens:
                    continue
                weight = links[left].get(right, 0)
                if weight:
                    # Stable ids retain group order after removals, hence the
                    # same left/right tie break as the original list indices.
                    pairs.append((weight, -abs(target_tokens - combined_tokens),
                                  -left, -right, left, right))
        if not pairs:
            break
        *_, left, right = max(pairs)
        groups[left].extend(groups.pop(right))
        tokens[left] += tokens.pop(right)
        for other in groups:
            if other == left:
                continue
            weight = links[left].get(other, 0) + links[right].get(other, 0)
            if weight:
                links[left][other] = links[other][left] = weight
            links[other].pop(right, None)
        links[left].pop(right, None)
        links.pop(right)
    if strict:
        return list(groups.values())
    packed: list[list[SourceFile]] = []
    for group in sorted(groups.values(), key=lambda group: (-sum(item.tokens for item in group), group[0].path)):
        candidates = [existing for existing in packed
                      if sum(item.tokens for item in existing + group) <= max_tokens]
        if candidates:
            chosen = max(candidates, key=lambda existing: (
                min(sum(item.tokens for item in existing + group), target_tokens),
                -packed.index(existing)))
            chosen.extend(group)
        else:
            packed.append(group)
    return packed


def _directory_groups(files: list[SourceFile], *, strict_root: Path | None = None,
                      target_tokens: int = TARGET_TOKENS, max_tokens: int = MAX_TOKENS) -> list[list[SourceFile]]:
    """Keep fitting subtrees whole; recurse only when a subtree is oversized."""
    if sum(item.tokens for item in files) <= max_tokens:
        return [files]
    parents = {Path(item.path).parent for item in files}
    common = Path(os.path.commonpath([str(parent) for parent in parents]))
    direct = [item for item in files if Path(item.path).parent == common]
    children: dict[str, list[SourceFile]] = {}
    for item in files:
        if item in direct:
            continue
        relative = Path(item.path).relative_to(common)
        children.setdefault(relative.parts[0], []).append(item)
    groups = _pack_directory(direct, strict=common == strict_root,
                             target_tokens=target_tokens, max_tokens=max_tokens)
    child_groups = [_directory_groups(children[name], strict_root=strict_root,
                                     target_tokens=target_tokens, max_tokens=max_tokens)
                    for name in sorted(children)]
    # Small sibling directories may share one module, but never cross an area
    # or a test/production boundary (the caller already partitioned both).
    small = [group for sibling in child_groups for group in sibling
             if sum(item.tokens for item in group) < 4_000]
    groups.extend(group for sibling in child_groups for group in sibling
                  if sum(item.tokens for item in group) >= 4_000)
    if small:
        groups.extend(_pack_directory([item for group in small for item in group],
                                      target_tokens=target_tokens, max_tokens=max_tokens))
    return groups


def _resolve_import_links(files: list[SourceFile]) -> dict[str, set[str]]:
    """Resolve ``SourceFile.imports`` strings to repo-relative file paths."""
    candidates: dict[str, set[str]] = {}
    for item in files:
        p = Path(item.path)
        for name in {
            item.path,
            p.name,
            p.stem,
            ".".join(p.with_suffix("").parts),
            ".".join(p.with_suffix("").parts[1:]) if len(p.parts) > 1 else p.stem,
        }:
            if name:
                candidates.setdefault(name, set()).add(item.path)
    links: dict[str, set[str]] = {}
    for item in files:
        targets: set[str] = set()
        for ref in item.imports:
            keys = {ref} | {ref[pos + 1:] for pos, ch in enumerate(ref) if ch == "." and ref[pos + 1:]}
            for key in keys:
                targets.update(candidates.get(key, ()))
        targets.discard(item.path)
        if targets:
            links[item.path] = targets
    return links


def plan_with_graph(
    files: list[SourceFile],
    snapshot=None,
    *,
    target_tokens: int = TARGET_TOKENS,
    max_tokens: int = MAX_TOKENS,
    min_batch_tokens: int = 4_000,
    fixed_prompt_tokens: int = 2_000,
    balance_ratio_signal: float = 1.8,
    separate_tests: bool = True,
):
    """Plan reading batches using Module 3 Leiden affinity clustering, floor merging,
    and ``prompt_tokens`` layer balance.

    Returns ``(modules, cluster_plan)``.
    """
    from cbe.cluster import plan_affinity_batches

    if target_tokens < 1 or max_tokens < target_tokens:
        raise BatchingError("batch limits require 0 < target_tokens <= max_tokens")

    by_path = {item.path: item for item in files}
    file_tokens = {item.path: item.tokens for item in files}
    import_links = _resolve_import_links(files) if snapshot is None else None
    cluster_plan = plan_affinity_batches(
        file_tokens,
        snapshot,
        import_links=import_links,
        target_tokens=target_tokens,
        max_tokens=max_tokens,
        min_batch_tokens=min_batch_tokens,
        fixed_prompt_tokens=fixed_prompt_tokens,
        balance_ratio_signal=balance_ratio_signal,
        separate_tests=separate_tests,
    )

    production = [item for item in files if not item.is_test]
    root_tokens: dict[str, int] = {}
    for item in production:
        root = Path(item.path).parts[0]
        root_tokens[root] = root_tokens.get(root, 0) + item.tokens
    primary_root = max(root_tokens, key=root_tokens.get) if root_tokens else ""
    production_areas = {_subsystem(item, set(), [], primary_root) for item in production}

    modules: list[Module] = []
    for batch in cluster_plan.batches:
        group_files = sorted((by_path[p] for p in batch.files if p in by_path), key=lambda f: f.path)
        if not group_files:
            continue
        area_counts: dict[str, int] = {}
        for item in group_files:
            area = _subsystem(item, production_areas, production, primary_root)
            area_counts[area] = area_counts.get(area, 0) + item.tokens + 1
        bucket = max(area_counts, key=lambda a: (area_counts[a], a))
        modules.append(Module(len(modules), group_files, bucket))
    return modules, cluster_plan


def plan(
    files: list[SourceFile],
    *,
    target_tokens: int = TARGET_TOKENS,
    max_tokens: int = MAX_TOKENS,
    graph_snapshot=None,
    min_batch_tokens: int | None = None,
) -> list[Module]:
    if target_tokens < 1 or max_tokens < target_tokens:
        raise BatchingError("batch limits require 0 < target_tokens <= max_tokens")
    if graph_snapshot is not None or min_batch_tokens is not None:
        modules, _ = plan_with_graph(
            files,
            graph_snapshot,
            target_tokens=target_tokens,
            max_tokens=max_tokens,
            min_batch_tokens=4_000 if min_batch_tokens is None else min_batch_tokens,
        )
        return modules
    production = [item for item in files if not item.is_test]
    root_tokens: dict[str, int] = {}
    for item in production:
        root = Path(item.path).parts[0]
        root_tokens[root] = root_tokens.get(root, 0) + item.tokens
    primary_root = max(root_tokens, key=root_tokens.get) if root_tokens else ""
    production_areas = {(_subsystem(item, set(), [], primary_root)) for item in production}
    partitions: dict[tuple[str, bool], list[SourceFile]] = {}
    for item in files:
        area = _subsystem(item, production_areas, production, primary_root)
        partitions.setdefault((area, item.is_test), []).append(item)
    bins: list[Module] = []
    for (area, is_test), members in sorted(partitions.items()):
        strict_root = Path(primary_root) if area == "core" and not is_test else None
        for group in _directory_groups(members, strict_root=strict_root,
                                       target_tokens=target_tokens, max_tokens=max_tokens):
            bins.append(Module(len(bins), sorted(group, key=lambda item: item.path), area))
    return bins


def fallback_title(module: Module) -> str:
    """A batch label a person can recognise in the progress log: directory plus its first files."""
    directory = primary_directory(module)
    names = sorted(Path(item.path).name for item in module.files)
    more = f" (+{len(names) - 2})" if len(names) > 2 else ""
    tail = f" (part {module.part['index']} of {module.part['count']})" if module.part else ""
    return f"{directory or '.'}: {', '.join(names[:2])}{more}"[:80 - len(tail)] + tail


def primary_directory(module: Module) -> str:
    counts: dict[str, int] = {}
    for item in module.files:
        directory = Path(item.path).parent.as_posix()
        counts[directory] = counts.get(directory, 0) + 1
    return min(counts, key=lambda path: (-counts[path], path))
