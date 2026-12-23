"""Build facts read by the program alone (``cbe build-facts``, ``--build-facts``): no model.

The knowledge a reader needs to install, build, package, release, integrate and configure a
project mostly sits outside its functions, in files whose meaning is fixed by the tool that
reads them: a ``package.json`` ``bin`` is a command, an ``electron-builder.yml`` ``linux.target``
is a packaging format, a workflow ``on.release`` is a release trigger. Package scanners
(ScanCode ``packagedcode``, Renovate managers, Syft catalogers) read these files with one small
handler per file kind; this module does the same for the facts a reader asks about and keeps
the file and line of every fact.

Each handler turns one file into ``Fact`` rows (topic, label, value, path, line). The page
groups them under the topics of the model-written build page (``build_page.TOPICS``), so the
two can be compared or combined. Nothing here guesses: a fact is a value some file states, and
a row the program cannot place on a line carries no line.

``brief_prompt`` is the one optional model call: it shows the facts (not the files) and asks
for a few cited sentences on how the steps fit together. The program never sends it; callers
use ``brief_tokens`` to price it.
"""
from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from cbe import build_page
from cbe.tested import is_test_path
from cbe.token_budget import count_text_tokens

TOPIC_ORDER = tuple(build_page.TOPICS)          # install, build, test, package, release, integrate, configure, migrate
MAX_PER_FILE = 40                                # facts one file may give (a fence against generated files)
MAX_RUN_LINES = 14                               # commands one CI workflow may give
MAX_NOTES = 18                                   # change-note lines one file may give
MAX_ENV = 40                                     # environment variables read by the source
SOURCE_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".cs", ".go", ".rs", ".java",
                   ".kt", ".rb", ".php", ".sh", ".ps1"}
#: Libraries and tools whose presence in a manifest is itself integration or toolchain knowledge.
FRAMEWORKS = ("react", "vue", "@angular/core", "svelte", "next", "nuxt", "electron", "express", "fastify",
              "jquery", "element-ui", "vuex", "vue-router", "redux", "d3", "three", "luxon", "moment",
              "date-fns", "dayjs", "chart.js", "fastapi", "flask", "django", "typer", "click", "pydantic",
              "openai", "azure-identity", "azure-search-documents", "azure-storage-blob", "azure-cosmos",
              "lancedb", "networkx", "pandas", "pyarrow", "litellm", "tiktoken", "graspologic",
              "Microsoft.AspNetCore.App", "Microsoft.Extensions.DependencyInjection",
              "Microsoft.Extensions.DependencyInjection.Abstractions", "Microsoft.AspNetCore.Mvc")
TOOLCHAIN = ("typescript", "webpack", "rollup", "vite", "esbuild", "tsup", "@swc/core", "@babel/core",
             "electron-builder", "electron-forge", "electron-rebuild", "@electron/rebuild", "karma", "jest",
             "vitest", "mocha", "playwright", "@playwright/test", "eslint", "prettier", "pnpm", "lerna")
PUBLISH_WORDS = re.compile(r"\b(npm publish|pnpm publish|yarn publish|twine upload|uv publish|poetry publish|"
                           r"python -m build|uv build|dotnet pack|dotnet nuget push|nuget push|dotnet publish|"
                           r"docker (?:build|push)|gh release|git tag|electron-builder\b[^\n]*|"
                           r"semversioner [a-z]+|git push[^\n]*|az webapp[^\n]*)", re.IGNORECASE)
BUILD_WORDS = re.compile(r"\b(dotnet (?:build|test|restore|run)|npm (?:ci|install|run \S+|test)|"
                         r"pnpm (?:install|run \S+|test|build)|yarn(?: \S+)?|pip install[^\n]*|uv sync[^\n]*|"
                         r"poetry install|make\b[^\n]*|cmake\b[^\n]*|cargo (?:build|test)|go (?:build|test))",
                         re.IGNORECASE)
NOTE_KEYS = re.compile(r"\b(breaking|deprecat\w*|remov\w*|renam\w*|moved?\b|no longer|drops?\b|dropped|"
                       r"replaced? (?:by|with)|migrat\w*|minimum supported|now requires?|supports? \.net|"
                       r"integration|separate package|own package|split into|swap\w*|switch\w* (?:from|to))",
                       re.IGNORECASE)
INTEGRATION_WORDS = re.compile(r"\b(integration|adapters?|ASP\.NET|AspNetCore|MVC\d?|Web ?API|Blazor|Razor|"
                               r"Minimal API|client-?side|React|Vue|Angular|Svelte|webpack|Django|Flask|FastAPI|"
                               r"Electron|dependency injection|service provider|plugin API)\b", re.IGNORECASE)
MAX_INTEGRATION_NOTES = 12
SHELL_CONTROL = re.compile(r"^(if|elif|else|fi|then|do|done|for|while|case|esac|exit|function|\}|\{|set -e|"
                           r"[A-Z_]+=)\b|^\S+\s*\(\)\s*\{|^[A-Za-z_]+='[^']*'$|^[a-z_]+ \$\w+$")
VERSION_LINE = re.compile(r"^\s*(?:#+\s*)?\[?v?(\d+\.\d+(?:\.\d+)?(?:[-.][0-9A-Za-z.]+)?)\]?(?:\s|$|[-–(:])")


@dataclass(frozen=True)
class Fact:
    topic: str
    label: str
    value: str
    path: str
    line: int | None = None

    def cite(self) -> str:
        return f"{self.path}:L{self.line}" if self.line else self.path

    def as_dict(self) -> dict[str, Any]:
        return {"topic": self.topic, "label": self.label, "value": self.value, "path": self.path,
                "line": self.line}


def _short(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _line_of(text: str, needle: str, start: int = 1) -> int | None:
    """First line at or after ``start`` that contains ``needle``."""
    for number, line in enumerate(text.splitlines()[start - 1:], start):
        if needle in line:
            return number
    return None


# --- a small YAML reader: enough for CI, electron-builder and compose files, no dependency ---

class YMap(dict):
    """A YAML mapping that remembers the line of each key."""
    def __init__(self) -> None:
        super().__init__()
        self.lines: dict[str, int] = {}


class YList(list):
    """A YAML sequence that remembers the line of each item."""
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[int] = []


class YText(str):
    """A YAML block scalar that remembers the line of each of its lines."""
    lines: list[int]


_YKEY = re.compile(r"""^(["']?)([^"'#:][^#:]*?|[^"'#]+?)\1\s*:(?:\s+(.*?))?\s*$""")


def _yscalar(raw: str) -> Any:
    raw = re.sub(r"\s+#.*$", "", raw).strip()
    if raw[:1] in "\"'" and raw[-1:] == raw[:1] and len(raw) > 1:
        return raw[1:-1]
    if raw.startswith("[") and raw.endswith("]"):
        return [_yscalar(part) for part in raw[1:-1].split(",") if part.strip()]
    return raw


def yaml_tree(text: str) -> Any:
    """Nested YMap/YList/str for the block YAML of CI and packaging files, with line numbers.

    Indentation decides nesting; ``- key: value`` opens a mapping inside a sequence; block
    scalars (``|``, ``>``) become one string with their line breaks; flow lists are split on
    commas. Anchors, tags and multi-document files are not handled: it is not a YAML parser."""
    raw = text.splitlines()
    rows = [(len(line) - len(line.lstrip(" ")), line.strip(), number)
            for number, line in enumerate(raw, 1)]
    keep = [row for row in rows if row[1] and not row[1].startswith("#") and row[1] not in ("---", "...")]

    def block_text(index: int, indent: int) -> tuple[str, int]:
        lines: list[str] = []
        numbers: list[int] = []
        while index < len(keep) and keep[index][0] > indent:
            lines.append(keep[index][1])
            numbers.append(keep[index][2])
            index += 1
        text = YText("\n".join(lines))
        text.lines = numbers
        return text, index

    def parse(index: int, indent: int) -> tuple[Any, int]:
        if index >= len(keep):
            return "", index
        if keep[index][1].startswith("- ") or keep[index][1] == "-":
            return parse_list(index, keep[index][0])
        return parse_map(index, keep[index][0])

    def value_after(index: int, indent: int, rest: str | None) -> tuple[Any, int]:
        if rest is None or rest == "" or rest.startswith("&"):
            if index < len(keep) and (keep[index][0] > indent or
                                      (keep[index][0] == indent and keep[index][1].startswith("- "))):
                return parse(index, keep[index][0])
            return "", index
        if rest[:1] in ("|", ">"):
            return block_text(index, indent)
        return _yscalar(rest), index

    def parse_map(index: int, indent: int, first: str | None = None) -> tuple[YMap, int]:
        node = YMap()
        while index < len(keep):
            row_indent, content, number = keep[index]
            if first is not None:
                content, first, row_indent = first, None, indent
            elif row_indent != indent or content.startswith("- "):
                break
            match = _YKEY.match(content)
            if not match:
                index += 1
                continue
            key = match.group(2).strip()
            node.lines.setdefault(key, number)
            node[key], index = value_after(index + 1, row_indent, match.group(3))
        return node, index

    def parse_list(index: int, indent: int) -> tuple[YList, int]:
        node = YList()
        while index < len(keep) and keep[index][0] == indent and (keep[index][1].startswith("- ")
                                                                  or keep[index][1] == "-"):
            _, content, number = keep[index]
            rest = content[1:].strip()
            node.lines.append(number)
            if not rest:
                value, index = value_after(index + 1, indent, None)
            elif re.match(r"""^[^\s'"\[{][^:]*:(\s|$)""", rest):
                value, index = parse_map(index, indent + 2, first=rest)
            else:
                value, index = _yscalar(rest), index + 1
            node.append(value)
        return node, index

    tree, _ = parse(0, 0)
    return tree


def yaml_rows(text: str) -> list[tuple[tuple[str, ...], str, int]]:
    """(key path, scalar, line) for every scalar of ``yaml_tree`` (sequence positions are not in the
    path); a block scalar gives one row per line."""
    rows: list[tuple[tuple[str, ...], str, int]] = []

    def walk(node: Any, path: tuple[str, ...], line: int) -> None:
        if isinstance(node, YMap):
            if not node:
                rows.append((path, "", line))
            for key, value in node.items():
                walk(value, (*path, key), node.lines.get(key, line))
        elif isinstance(node, list):
            lines = node.lines if isinstance(node, YList) else []
            for position, value in enumerate(node):
                walk(value, path, lines[position] if position < len(lines) else line)
        else:
            if isinstance(node, YText):
                for part, number in zip(str(node).split("\n"), node.lines):
                    rows.append((path, part, number))
            else:
                rows.append((path, str(node), line))

    walk(yaml_tree(text), (), 1)
    return rows


# --- handlers: one file kind each ---

def _scripts_topic(name: str) -> str:
    lower = name.lower()
    if re.search(r"release|publish|deploy|version|semver|changelog", lower):
        return "release"
    if re.search(r"test|lint|e2e|unit|spec|cover|check|format|dev|start|serve|watch|debug|docs", lower):
        return "test"
    if re.search(r"pack|dist|bundle", lower):
        return "package"
    return "build"


def _package_json(path: str, text: str, facts: list[Fact]) -> None:
    data = json.loads(text)
    at = build_page._json_key_lines(text)

    def add(topic: str, label: str, value: Any, keys: tuple[str, ...]) -> None:
        line = at.get(keys) or _line_of(text, f'"{keys[-1]}"')
        facts.append(Fact(topic, label, _short(value), path, line))

    private = data.get("private") is True
    if isinstance(data.get("name"), str):
        add("install", "npm package name (private, not published)" if private else "npm package name",
            data["name"], ("name",))
    for key in ("version", "description"):
        if isinstance(data.get(key), str):
            add("install", f"package `{key}`", data[key], (key,))
    for key, label in (("main", "CommonJS entry (`main`)"), ("module", "ES module entry (`module`)"),
                       ("types", "type definitions (`types`)"), ("typings", "type definitions (`typings`)"),
                       ("browser", "browser entry (`browser`)"), ("unpkg", "CDN file (`unpkg`)"),
                       ("jsdelivr", "CDN file (`jsdelivr`)"), ("type", "module type (`type`)")):
        if isinstance(data.get(key), str):
            add("package", label, data[key], (key,))
    if "sideEffects" in data:
        add("integrate", "bundler hint `sideEffects` (tree-shaking)", json.dumps(data["sideEffects"]),
            ("sideEffects",))
    exports = data.get("exports")
    if isinstance(exports, dict):
        for entry, target in list(exports.items())[:20]:
            if entry.startswith("."):
                conditions = ", ".join(target) if isinstance(target, dict) else str(target)
                add("package", f"export subpath `{entry}`", conditions, ("exports", entry))
    if isinstance(data.get("files"), list):
        add("package", "published files (`files`)", ", ".join(map(str, data["files"][:12])), ("files",))
    binaries = data.get("bin")
    if isinstance(binaries, str):
        add("install", "command (`bin`)", binaries, ("bin",))
    elif isinstance(binaries, dict):
        for command, target in list(binaries.items())[:20]:
            add("install", f"command `{command}` (`bin`)", target, ("bin", command))
    for engine, version in list((data.get("engines") or {}).items())[:10]:
        add("build", f"engine `{engine}`", version, ("engines", engine))
    if isinstance(data.get("packageManager"), str):
        add("build", "package manager", data["packageManager"], ("packageManager",))
    if isinstance(data.get("workspaces"), (list, dict)):
        add("package", "workspaces", json.dumps(data["workspaces"])[:160], ("workspaces",))
    for script, command in list((data.get("scripts") or {}).items())[:40]:
        add(_scripts_topic(script), f"script `{script}` runs", command, ("scripts", script))
    for package, version in list((data.get("peerDependencies") or {}).items())[:20]:
        add("integrate", f"peer dependency `{package}`", version, ("peerDependencies", package))
    for group, topic in (("dependencies", "integrate"), ("optionalDependencies", "integrate"),
                         ("devDependencies", "build")):
        for package, version in (data.get(group) or {}).items():
            known = package in FRAMEWORKS or package in TOOLCHAIN or package.startswith(("@angular/", "@vue/"))
            if known:
                label = "toolchain" if package in TOOLCHAIN else "uses"
                add(topic if label == "uses" else "build", f"{label} `{package}` ({group})", version,
                    (group, package))
    if isinstance(data.get("publishConfig"), dict):
        add("release", "publishConfig", json.dumps(data["publishConfig"]), ("publishConfig",))
    if isinstance(data.get("build"), dict):                 # electron-builder config inside package.json
        _electron_builder_tree(path, data["build"], lambda keys: at.get(("build", *keys)), facts)
    if isinstance(data.get("browserslist"), (list, str)):
        add("install", "supported browsers (`browserslist`)", json.dumps(data["browserslist"]), ("browserslist",))


def _composer_json(path: str, text: str, facts: list[Fact]) -> None:
    data = json.loads(text)
    at = build_page._json_key_lines(text)
    if isinstance(data.get("name"), str):
        facts.append(Fact("install", "Composer (PHP) package name", data["name"], path, at.get(("name",))))
    for package, version in list((data.get("require") or {}).items())[:10]:
        facts.append(Fact("integrate", f"Composer requirement `{package}`", str(version), path,
                          at.get(("require", package))))


def _toml_lines(text: str) -> dict[tuple[str, ...], int]:
    return build_page._table_key_lines(text)


def _pyproject(path: str, text: str, facts: list[Fact]) -> None:
    data = tomllib.loads(text)
    at = _toml_lines(text)
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    poetry = ((data.get("tool") or {}).get("poetry") or {})
    meta = project or poetry

    def line(*keys: str) -> int | None:
        return at.get(keys)

    def where(table: tuple[str, ...], key: str) -> int | None:
        return at.get((*table, key)) or at.get(table) if table else at.get((key,))

    table = ("project",) if project else ("tool", "poetry")
    for key in ("name", "version", "description", "requires-python"):
        if isinstance(meta.get(key), str):
            topic = "build" if key == "requires-python" else "install"
            label = "PyPI package name" if key == "name" else f"`{key}`"
            facts.append(Fact(topic, label, _short(meta[key]), path, line(*table, key)))
    for classifier in (meta.get("classifiers") or [])[:30]:
        if classifier.startswith(("Programming Language :: Python ::", "Operating System", "Framework",
                                  "Environment")):
            facts.append(Fact("install", "classifier", classifier, path, _line_of(text, classifier)))
    deps = meta.get("dependencies")
    if isinstance(deps, list):
        names = [re.split(r"[\s<>=!~;\[]", dep, maxsplit=1)[0] for dep in deps]
        facts.append(Fact("install", f"runtime dependencies ({len(deps)})", ", ".join(names[:40]), path,
                          line(*table, "dependencies")))
        for dep in deps:
            name = re.split(r"[\s<>=!~;\[]", dep, maxsplit=1)[0]
            if name in FRAMEWORKS:
                facts.append(Fact("integrate", f"uses `{name}`", dep, path, _line_of(text, dep)))
    elif isinstance(deps, dict):
        facts.append(Fact("install", f"runtime dependencies ({len(deps)})", ", ".join(list(deps)[:40]), path,
                          line(*table, "dependencies")))
    for extra, members in (meta.get("optional-dependencies") or poetry.get("extras") or {}).items():
        facts.append(Fact("install", f"optional extra `{extra}` (`pip install <name>[{extra}]`)",
                          ", ".join(map(str, members))[:160], path,
                          line(*table, "optional-dependencies", extra) or _line_of(text, f"{extra} =")))
    for script, target in (meta.get("scripts") or {}).items():
        facts.append(Fact("install", f"console command `{script}`", str(target), path,
                          line(*table, "scripts", script)))
    for group, entries in (meta.get("entry-points") or meta.get("plugins") or {}).items():
        for name, target in list(entries.items())[:10]:
            facts.append(Fact("integrate", f"entry point group `{group}`: `{name}`", str(target), path,
                              line(*table, "entry-points", group, name) or _line_of(text, f"{name} =")))
    for key, value in (meta.get("urls") or {}).items():
        facts.append(Fact("install", f"project URL `{key}`", str(value), path, line(*table, "urls", key)))
    backend = (data.get("build-system") or {})
    if backend.get("build-backend"):
        facts.append(Fact("build", "build backend", backend["build-backend"], path,
                          line("build-system", "build-backend")))
    if backend.get("requires"):
        facts.append(Fact("build", "build requires", ", ".join(backend["requires"]), path,
                          line("build-system", "requires")))
    groups = data.get("dependency-groups") or {}
    for group, members in groups.items():
        facts.append(Fact("test", f"dependency group `{group}`", f"{len(members)} package(s)", path,
                          line("dependency-groups", group)))
    tools = data.get("tool") or {}
    for task, spec in list(((tools.get("poe") or {}).get("tasks") or {}).items())[:40]:
        if task.startswith("_"):
            continue
        body = spec if isinstance(spec, str) else (spec.get("cmd") or spec.get("shell") or spec.get("sequence")
                                                   if isinstance(spec, dict) else
                                                   spec[0].get("sequence") if isinstance(spec, list) and spec
                                                   and isinstance(spec[0], dict) else spec)
        facts.append(Fact(_scripts_topic(task), f"task `poe {task}` runs", _short(body), path,
                          line("tool", "poe", "tasks", task) or _line_of(text, f"[[tool.poe.tasks.{task}]]")
                          or _line_of(text, f"{task} =")))
    named = sorted(name for name in tools if name != "poe")
    if named:
        facts.append(Fact("test", "tools configured here", ", ".join(named), path, None))


def _setup_py(path: str, text: str, facts: list[Fact]) -> None:
    for pattern, topic, label in ((r"name\s*=\s*['\"]([^'\"]+)", "install", "PyPI package name"),
                                  (r"python_requires\s*=\s*['\"]([^'\"]+)", "build", "`python_requires`"),
                                  (r"['\"]console_scripts['\"]\s*:\s*\[([^\]]+)\]", "install", "console commands")):
        if match := re.search(pattern, text):
            facts.append(Fact(topic, label, _short(match.group(1)), path, text.count("\n", 0, match.start()) + 1))
    if match := re.search(r"extras_require\s*=\s*\{([^}]+)\}", text, re.S):
        for extra in re.findall(r"['\"]([\w.-]+)['\"]\s*:", match.group(1)):
            facts.append(Fact("install", f"optional extra `{extra}`", extra, path, _line_of(text, f"'{extra}'")
                              or _line_of(text, f'"{extra}"')))


_XML_PROPS = re.compile(r"<(TargetFrameworks?|PackageId|AssemblyName|Version|VersionPrefix|OutputType|IsPackable|"
                        r"PackageTags|Description|PackageDescription|RootNamespace|LangVersion|Nullable|"
                        r"GeneratePackageOnBuild|SignAssembly|PackageProjectUrl|Title|Product|"
                        r"SupportedOSPlatform|RuntimeIdentifiers?)>\s*([^<]+?)\s*</\1>", re.S)
_XML_REFS = re.compile(r'<(PackageReference|ProjectReference|FrameworkReference)\s+Include="([^"]+)"'
                       r'(?:\s+Version="([^"]+)")?')


def _msbuild(path: str, text: str, facts: list[Fact]) -> None:
    project = Path(path).stem
    sdk = re.search(r'<Project\s+Sdk="([^"]+)"', text)
    if sdk:
        facts.append(Fact("build", f"`{project}` project SDK", sdk.group(1), path, text.count("\n", 0, sdk.start()) + 1))
    packable = re.search(r"<IsPackable>\s*false", text, re.I) is None
    if path.endswith(("proj",)) and packable and not re.search(r"test|bench|sample|example", project, re.I) \
            and "<PackageId>" not in text:
        facts.append(Fact("install", "NuGet package id (MSBuild default: the project name)",
                          f"{project} (`dotnet add package {project}`)", path, None))
    for match in list(_XML_PROPS.finditer(text))[:20]:
        name, value = match.group(1), _short(match.group(2))
        topic = ("build" if name in ("TargetFramework", "TargetFrameworks", "LangVersion", "Nullable",
                                     "SupportedOSPlatform", "RuntimeIdentifier", "RuntimeIdentifiers")
                 else "package")
        if name.startswith("TargetFramework"):
            label = f"`{project}` targets (supported .NET frameworks)"
        elif name == "PackageId":
            label = f"`{project}` NuGet package id (`dotnet add package`)"
        else:
            label = f"`{project}` MSBuild `{name}`"
        facts.append(Fact(topic, label, value, path, text.count("\n", 0, match.start()) + 1))
    for match in list(_XML_REFS.finditer(text))[:20]:
        kind, target, version = match.groups()
        topic = "integrate" if kind != "ProjectReference" else "package"
        label = {"PackageReference": f"`{project}` depends on package", "ProjectReference":
                 f"`{project}` references project", "FrameworkReference": f"`{project}` uses framework"}[kind]
        facts.append(Fact(topic, label, target + (f" {version}" if version else ""), path,
                          text.count("\n", 0, match.start()) + 1))


def _solution(path: str, text: str, facts: list[Fact]) -> None:
    for match in re.finditer(r'^Project\("[^"]+"\)\s*=\s*"([^"]+)",\s*"([^"]+)"', text, re.M):
        name, where = match.groups()
        if where.endswith(("proj",)):
            facts.append(Fact("package", "solution project", f"{name} ({where.replace(chr(92), '/')})", path,
                              text.count("\n", 0, match.start()) + 1))


def _global_json(path: str, text: str, facts: list[Fact]) -> None:
    data = json.loads(text)
    at = build_page._json_key_lines(text)
    sdk = data.get("sdk") or {}
    if isinstance(sdk, dict) and sdk.get("version"):
        facts.append(Fact("build", ".NET SDK version (global.json)", f"{sdk['version']}"
                          + (f", rollForward {sdk['rollForward']}" if sdk.get("rollForward") else ""), path,
                          at.get(("sdk", "version"))))


def _ci(path: str, text: str, facts: list[Fact]) -> None:
    """A CI workflow: its name, triggers, runners, language versions, actions, commands, secrets."""
    rows = yaml_rows(text)
    lower = path.lower()
    name = next((value for keys, value, _ in rows if keys == ("name",)), Path(path).stem)
    release = bool(re.search(r"release|publish|deploy|pages", lower + " " + name.lower()))
    #: a workflow that only checks (tests, lint, spelling, issue bots) gives triggers, runners and versions only
    checks_only = not release and bool(re.search(r"test|lint|spell|smoke|notebook|issue|lock|stale|label|size|"
                                                 r"semver|codeql|draft", lower + " " + name.lower()))
    topic = "release" if release else "build"
    triggers: list[tuple[str, int]] = []
    for keys, value, number in rows:
        if keys[:1] in (("on",), ("true",), ("trigger",), ("pr",)) and len(keys) <= 3:
            triggers.append((".".join(keys[1:]) + (f": {value}" if value else "") if len(keys) > 1
                             else value, number))
    if triggers:
        facts.append(Fact(topic, f"workflow `{name}` runs on", _short("; ".join(t for t, _ in triggers if t), 200),
                          path, triggers[0][1]))
    seen: set[str] = set()
    runs = 0
    for keys, value, number in rows:
        last = keys[-1] if keys else ""
        for secret in re.findall(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)", value):
            if f"secret:{secret}" not in seen:
                seen.add(f"secret:{secret}")
                facts.append(Fact("release" if release else "configure", f"workflow `{name}` needs secret",
                                  secret, path, number))
        if not value or (value.startswith("${{") and last not in ("run", "script")):
            continue
        if last in ("runs-on", "vmImage", "image", "os") and value not in seen:
            seen.add(value)
            facts.append(Fact(topic, f"workflow `{name}` runner", value, path, number))
        elif re.search(r"(node|python|dotnet|java|go|ruby)-version$", last) or (len(keys) >= 2 and keys[-2] in
                                                                                ("node-version", "python-version",
                                                                                 "dotnet-version", "os")):
            label = keys[-2] if last not in ("node-version", "python-version", "dotnet-version") else last
            if f"{label}={value}" not in seen:
                seen.add(f"{label}={value}")
                facts.append(Fact("build", f"workflow `{name}` `{label}`", value, path, number))
        elif last == "task" and not checks_only:                     # Azure Pipelines step
            facts.append(Fact("release" if re.search(r"docker|azure|publish|deploy|nuget|npm|twine|release", value,
                                                     re.I) else "build", f"workflow `{name}` runs task", value,
                              path, number))
        elif len(keys) >= 2 and keys[-2] == "inputs" and last in ("command", "Action", "versionSpec", "tags",
                                                                   "repository", "Dockerfile") and not checks_only:
            facts.append(Fact("release" if last != "versionSpec" else "build", f"workflow `{name}` task input `{last}`",
                              value, path, number))
        elif checks_only and last in ("uses", "run", "script", "bash", "pwsh", "powershell", "inlineScript"):
            continue
        elif last == "uses" and value not in seen:
            seen.add(value)
            if re.search(r"publish|release|deploy|upload|pages|docker", value, re.I):
                facts.append(Fact("release", f"workflow `{name}` uses action", value, path, number))
            elif re.search(r"setup-|install", value, re.I):
                facts.append(Fact("build", f"workflow `{name}` uses action", value, path, number))
        elif last in ("run", "script", "bash", "pwsh", "powershell", "inlineScript") and runs < MAX_RUN_LINES:
            command = value.strip()
            if not command or command.startswith(("echo ", "#")) or command in seen or SHELL_CONTROL.match(command):
                continue
            seen.add(command)
            runs += 1
            cmd_topic = ("release" if PUBLISH_WORDS.search(command) else
                         "test" if re.search(r"\b(test|lint|check|pytest|coverage|spell|e2e|karma)\b", command, re.I)
                         else "build")
            facts.append(Fact(cmd_topic, f"workflow `{name}` runs", _short(command), path, number))


_EB_PLATFORMS = ("mac", "dmg", "mas", "pkg", "win", "nsis", "portable", "appx", "msi", "squirrelWindows",
                 "linux", "appImage", "snap", "flatpak", "deb", "rpm", "pacman", "freebsd")


def _electron_builder_tree(path: str, data: dict, line: Callable[[tuple[str, ...]], int | None],
                           facts: list[Fact]) -> None:
    for key in ("appId", "productName", "artifactName", "asar", "compression"):
        if key in data and not isinstance(data[key], (dict, list)):
            facts.append(Fact("package", f"electron-builder `{key}`", str(data[key]), path, line((key,))))
    for platform in _EB_PLATFORMS:
        section = data.get(platform)
        if not isinstance(section, dict):
            continue
        target = section.get("target")
        if target is not None:
            names = [t.get("target") if isinstance(t, dict) else t for t in (target if isinstance(target, list)
                                                                             else [target])]
            arches = sorted({a for t in (target if isinstance(target, list) else [target]) if isinstance(t, dict)
                             for a in (t.get("arch") or [])})
            first = target.lines[0] if isinstance(target, YList) and target.lines else line((platform, "target"))
            facts.append(Fact("package", f"`{platform}` packaging formats (electron-builder targets)",
                              ", ".join(map(str, names)) + (f" for {', '.join(arches)}" if arches else ""), path,
                              first))
        for key, value in section.items():
            if key in ("target", "icon", "artifactName") or isinstance(value, dict) or (
                    isinstance(value, list) and value and isinstance(value[0], dict)):
                continue
            if isinstance(value, list):
                value = ", ".join(map(str, value))
            topic = ("integrate" if key in ("mimeTypes", "category", "desktop", "darkModeSupport",
                                            "requestedExecutionLevel", "executableName") else "package")
            facts.append(Fact(topic, f"`{platform}.{key}`", _short(value), path, line((platform, key))))
        desktop = section.get("desktop")
        if isinstance(desktop, dict):
            for key, value in desktop.items():
                facts.append(Fact("integrate", f"`{platform}` desktop entry `{key}`", _short(value), path,
                                  line((platform, "desktop", key))))
    associations = data.get("fileAssociations")
    associations = associations if isinstance(associations, list) else [associations] if associations else []
    for position, association in enumerate(associations[:12]):
        if isinstance(association, dict):
            ext = association.get("ext")
            ext = ", ".join(ext) if isinstance(ext, list) else ext
            at = (associations.lines[position] if isinstance(associations, YList) and position < len(associations.lines)
                  else line(("fileAssociations",)))
            facts.append(Fact("integrate", "file association (`ext` opened by the app)",
                              f"{ext} — {association.get('name', '')} {association.get('role', '')}".strip(),
                              path, at))
    for protocol in (data.get("protocols") or []) if isinstance(data.get("protocols"), list) else []:
        if isinstance(protocol, dict):
            facts.append(Fact("integrate", "URL protocol", json.dumps(protocol), path, line(("protocols",))))
    publish = data.get("publish")
    if publish:
        facts.append(Fact("release", "electron-builder `publish`", json.dumps(publish)[:160], path,
                          line(("publish",))))


def _electron_builder_yaml(path: str, text: str, facts: list[Fact]) -> None:
    tree = yaml_tree(text)
    if not isinstance(tree, YMap):
        return

    def line(keys: tuple[str, ...]) -> int | None:
        node: Any = tree
        found = None
        for key in keys:
            if not isinstance(node, YMap) or key not in node:
                return found
            found = node.lines.get(key, found)
            node = node[key]
        return found

    _electron_builder_tree(path, tree, line, facts)


def _desktop_entry(path: str, text: str, facts: list[Fact]) -> None:
    for number, line in enumerate(text.splitlines(), 1):
        key, _, value = line.partition("=")
        if key in ("Name", "Exec", "MimeType", "Categories", "StartupWMClass", "Keywords"):
            facts.append(Fact("integrate", f"Linux desktop entry `{key}`", _short(value), path, number))
        elif line.startswith("[Desktop Action"):
            facts.append(Fact("integrate", "Linux desktop action", line.strip("[]"), path, number))


def _appdata(path: str, text: str, facts: list[Fact]) -> None:
    if match := re.search(r"<id>([^<]+)</id>", text):
        facts.append(Fact("package", "AppStream (Linux software centre) id", match.group(1), path,
                          text.count("\n", 0, match.start()) + 1))
    releases = re.findall(r'<release\s+version="([^"]+)"', text)
    if releases:
        facts.append(Fact("release", "AppStream release list", f"{len(releases)} releases, newest {releases[0]}",
                          path, _line_of(text, f'version="{releases[0]}"')))


def _dockerfile(path: str, text: str, facts: list[Fact]) -> None:
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r"\s*(FROM|EXPOSE|CMD|ENTRYPOINT|RUN|ENV)\s+(.*)", line, re.I)
        if not match:
            continue
        verb, rest = match.group(1).upper(), match.group(2)
        if verb == "RUN" and not re.search(r"install|sync|build|pip|uv|npm|poetry", rest):
            continue
        facts.append(Fact("release" if verb in ("FROM", "EXPOSE", "CMD", "ENTRYPOINT") else "build",
                          f"container `{verb}`", _short(rest), path, number))


_BUNDLER_KEYS = re.compile(r"""\b(format|file|dir|name|input|entry|target|libraryTarget|library|"""
                           r"""platform|outfile|outdir)\s*:\s*(['"][^'"]+['"]|\{[^}\n]{0,120}\}|\[[^\]\n]{0,120}\])""")


def _bundler(path: str, text: str, facts: list[Fact]) -> None:
    tool = Path(path).name.split(".")[0]
    seen: set[str] = set()
    for match in _BUNDLER_KEYS.finditer(text):
        key, value = match.group(1), match.group(2).strip("'\"")
        if key == "name" and not re.match(r"^[A-Z]", value):
            continue                                   # a UMD global is capitalised; skip plugin names
        if (key, value) in seen:
            continue
        seen.add((key, value))
        facts.append(Fact("package", f"{tool} output `{key}`" if key in ("format", "file", "dir", "name",
                                                                          "libraryTarget", "library", "outfile",
                                                                          "outdir")
                          else f"{tool} `{key}`", _short(value), path, text.count("\n", 0, match.start()) + 1))


def _script(path: str, text: str, facts: list[Fact]) -> None:
    seen: set[str] = set()
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "//", "REM ", "::", "echo ", "Write-Host")) \
                or SHELL_CONTROL.match(stripped):
            continue
        hit = PUBLISH_WORDS.search(stripped) or BUILD_WORDS.search(stripped)
        if hit and stripped not in seen and len(seen) < 12:
            seen.add(stripped)
            topic = "release" if PUBLISH_WORDS.search(stripped) else "build"
            facts.append(Fact(topic, f"script `{Path(path).name}` runs", _short(stripped), path, number))


def _makefile(path: str, text: str, facts: list[Fact]) -> None:
    for match in list(re.finditer(r"^([A-Za-z0-9][\w.-]*)\s*:(?!=)", text, re.M))[:20]:
        facts.append(Fact(_scripts_topic(match.group(1)), "make target", match.group(1), path,
                          text.count("\n", 0, match.start()) + 1))


def _notes(path: str, text: str, facts: list[Fact]) -> None:
    """Change and migration notes: what breaks, moves or is removed, with the version it happens in.

    Every bullet under a "breaking changes" heading counts; elsewhere a line counts when it uses
    one of ``NOTE_KEYS``. Newest first, as change logs are written, up to ``MAX_NOTES``."""
    version, kept, breaking, integration = None, 0, False, 0
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip(" -*\t")
        if match := VERSION_LINE.match(line):
            version, breaking = match.group(1), False
            continue
        if line.startswith("#") and len(line) < 100:
            heading = line.strip("# ").strip()
            breaking = bool(re.search(r"breaking|migrat|upgrad", heading, re.I))
            if re.search(r"\bv?\d+(\.\d+)*\b", heading) and not breaking:
                version = heading
            continue
        if re.fullmatch(r"\*\*[^*]+\*\*:?|[A-Za-z:][^-*].{0,60}:", line.strip()):      # a bold or colon sub-heading
            breaking = bool(re.search(r"breaking|migrat|upgrad|removed", line, re.I))
            continue
        if not stripped:
            continue
        if breaking and not line.startswith((" ", "\t", "-", "*")) and not line[:1].isalnum():
            breaking = False
        if len(stripped) < 12 or not (breaking or NOTE_KEYS.search(stripped) or INTEGRATION_WORDS.search(stripped)):
            continue
        if re.match(r"(fix(ed|es)?|bump(ed)?|update[sd]?)\b", stripped, re.I) and not breaking:
            continue
        if INTEGRATION_WORDS.search(stripped) and not breaking:
            if integration < MAX_INTEGRATION_NOTES:
                integration += 1
                facts.append(Fact("integrate", f"change note on an integration, `{version}`" if version
                                  else "change note on an integration", _short(stripped, 200), path, number))
            continue
        if kept >= MAX_NOTES:
            continue
        facts.append(Fact("migrate", f"in `{version}`" + (" (breaking)" if breaking else "") if version
                          else "change note", _short(stripped, 200), path, number))
        kept += 1


def _readme_commands(path: str, text: str, facts: list[Fact]) -> None:
    """Install and run commands shown in a README or guide (fenced or indented code)."""
    pattern = re.compile(r"^\s*(?:\$\s*)?((?:npm (?:i|install)|yarn add|pnpm add|pip install|uv add|uv pip install|"
                         r"poetry add|dotnet add package|Install-Package|cargo add|go get|brew install|"
                         r"docker run|npx)\b[^\n`]*)")
    seen: set[str] = set()
    for number, line in enumerate(text.splitlines(), 1):
        if match := pattern.match(line):
            command = match.group(1).strip()
            if command not in seen and len(seen) < 10:
                seen.add(command)
                facts.append(Fact("install", "documented command", _short(command), path, number))
        for src in re.findall(r"<script[^>]+src=\"([^\"]+)\"", line)[:2]:
            facts.append(Fact("install", "documented script tag", src, path, number))


def _browserslist(path: str, text: str, facts: list[Fact]) -> None:
    queries = [(n, l.strip()) for n, l in enumerate(text.splitlines(), 1) if l.strip() and not l.startswith("#")]
    if queries:
        facts.append(Fact("install", "supported browsers (`.browserslistrc`)", ", ".join(q for _, q in queries),
                          path, queries[0][0]))


def _workspace_yaml(path: str, text: str, facts: list[Fact]) -> None:
    items = [(value, number) for keys, value, number in yaml_rows(text) if keys[:1] == ("packages",) and value]
    if items:
        facts.append(Fact("package", "workspace packages (pnpm)", ", ".join(v for v, _ in items), path, items[0][1]))


def handler(rel: str) -> Callable[[str, str, list[Fact]], None] | None:
    """The handler for one repository path, by file name alone; None when no handler reads it."""
    name = rel.rsplit("/", 1)[-1]
    lower = name.lower()
    parts = rel.split("/")
    if lower in build_page.LOCKS:
        return None
    if name == "package.json":
        return _package_json
    if name == "composer.json":
        return _composer_json
    if name == "pyproject.toml":
        return _pyproject
    if name == "setup.py":
        return _setup_py
    if lower.endswith((".csproj", ".fsproj", ".vbproj", ".props", ".targets", ".nuspec")):
        return _msbuild
    if lower.endswith(".sln"):
        return _solution
    if name == "global.json":
        return _global_json
    if (parts[:2] == [".github", "workflows"] and lower.endswith((".yml", ".yaml"))) or lower in build_page.CI_NAMES \
            or (parts[0] == ".circleci" and lower == "config.yml"):
        return _ci
    if lower.startswith("electron-builder.") and lower.endswith((".yml", ".yaml")):
        return _electron_builder_yaml
    if lower.startswith("electron-builder.") and lower.endswith(".json"):
        return lambda p, t, f: _electron_builder_tree(p, json.loads(t), lambda k: None, f)
    if lower.endswith(".desktop"):
        return _desktop_entry
    if lower.endswith((".appdata.xml", ".metainfo.xml")):
        return _appdata
    if lower.startswith("dockerfile") or lower.endswith(".dockerfile"):
        return _dockerfile
    if lower.split(".")[0] in build_page.BUNDLERS and ".config." in lower or lower.startswith(
            ("rollup.config.", "webpack.config.", "vite.config.", "tsup.config.", "esbuild.config.")):
        return _bundler
    if lower.endswith((".sh", ".ps1", ".cmd", ".bat")) and (len(parts) == 1 or parts[0] in ("scripts", "build",
                                                                                           "tools", ".electron-vue")):
        return _script
    if name in ("Makefile", "justfile"):
        return _makefile
    if lower == ".browserslistrc":
        return _browserslist
    if lower == "pnpm-workspace.yaml":
        return _workspace_yaml
    stem = lower.rsplit(".", 1)[0]
    if Path(lower).suffix in build_page.DOC_SUFFIXES | {""} and re.search(
            r"changelog|changes|history|breaking|migrat|upgrad|releases?$|news", stem):
        return _notes
    if Path(lower).suffix in build_page.DOC_SUFFIXES and (stem.startswith("readme") or parts[0] in build_page.DOC_DIRS
                                                          or re.search(r"install|getting|quick|usage|contribut|"
                                                                       r"develop|maintain", stem)):
        return _readme_commands
    return None


def _env_and_config(repo: Path, files: Iterable[str], facts: list[Fact]) -> None:
    """Environment variables and configuration file names the source code reads (one scan, no parse)."""
    env = re.compile(r"""(?:os\.environ(?:\.get)?\s*[\[(]\s*|os\.getenv\(\s*|getenv\(\s*|"""
                     r"""Environment\.GetEnvironmentVariable\(\s*)['"]([A-Z][A-Z0-9_]{2,})['"]"""
                     r"""|process\.env\.([A-Z][A-Z0-9_]{2,})|process\.env\[['"]([A-Z][A-Z0-9_]{2,})['"]\]""")
    config = re.compile(r"""['"`]((?:[\w.-]*/)?(?:settings|config|\.env|preferences?|appsettings)"""
                        r"""[\w.-]*\.(?:ya?ml|json|toml|ini|env)|\.env)['"`]""")
    found_env: dict[str, tuple[str, int, int]] = {}
    found_cfg: dict[str, tuple[str, int, int]] = {}
    for rel in files:
        if Path(rel).suffix not in SOURCE_SUFFIXES:
            continue
        if is_test_path(rel) or any(re.search(r"^(examples?|samples?|benchmarks?)$", part)
                                    for part in rel.lower().split("/")[:-1]):
            continue
        try:
            text = (repo / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for regex, store in ((env, found_env), (config, found_cfg)):
            for match in regex.finditer(text):
                name = next(group for group in match.groups() if group)
                path, line, count = store.get(name, (rel, text.count("\n", 0, match.start()) + 1, 0))
                store[name] = (path, line, count + 1)
    for name, (path, line, count) in sorted(found_env.items(), key=lambda item: (-item[1][2], item[0]))[:MAX_ENV]:
        facts.append(Fact("configure", "environment variable read by the code", f"{name} ({count} place(s))",
                          path, line))
    for name, (path, line, count) in sorted(found_cfg.items(), key=lambda item: (-item[1][2], item[0]))[:15]:
        facts.append(Fact("configure", "configuration file name in the code", f"{name} ({count} place(s))",
                          path, line))


def _walk_all(repo: Path) -> list[str]:
    """Every repository file below the skipped directories, for the source scan."""
    found: list[str] = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = sorted(name for name in dirs if name not in build_page.SKIP_DIRS and not name.startswith("."))
        for name in sorted(files):
            found.append((Path(root) / name).relative_to(repo).as_posix())
    return found


def extract(repo: Path) -> dict[str, Any]:
    """All build facts of ``repo`` and the files they came from. No model, no budget: the
    program reads every file a handler knows, up to ``MAX_PER_FILE`` facts each."""
    facts: list[Fact] = []
    read: list[dict[str, Any]] = []
    problems: list[str] = []
    for rel in build_page._walk(repo):
        read_with = handler(rel)
        if read_with is None:
            continue
        try:
            text = (repo / rel).read_text(encoding="utf-8").lstrip("﻿")
        except (OSError, UnicodeDecodeError):
            problems.append(f"{rel}: not UTF-8 text")
            continue
        found: list[Fact] = []
        try:
            read_with(rel, text, found)
        except (ValueError, tomllib.TOMLDecodeError, AttributeError, TypeError, KeyError, IndexError) as error:
            problems.append(f"{rel}: could not be read ({type(error).__name__})")
            continue
        facts += found[:MAX_PER_FILE]
        read.append({"path": rel, "facts": min(len(found), MAX_PER_FILE), "dropped": max(0, len(found) - MAX_PER_FILE),
                     "lines": len(text.splitlines())})
    _env_and_config(repo, _walk_all(repo), facts)
    return {"facts": [fact.as_dict() for fact in facts], "files": read, "problems": problems}


def _merged(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per (label, file): values joined, the first line cited, so lists read as one fact."""
    out: list[dict[str, Any]] = []
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for fact in rows:
        key = (fact["label"], fact["path"])
        if key in index and len(index[key]["value"]) < 240 and not fact["label"].startswith(("in `", "change note")):
            index[key]["value"] += f"; {fact['value']}"
            continue
        merged = dict(fact)
        index[key] = merged
        out.append(merged)
    return out


def _row(fact: dict[str, Any]) -> str:
    cite = f"{fact['path']}:L{fact['line']}" if fact.get("line") else fact["path"]
    return f"- {fact['label']}: `{fact['value']}` — `{cite}`"


def render(repo: str, extracted: dict[str, Any], brief: dict[str, Any] | None = None) -> str:
    """BUILD.md with no model: the program-read facts by topic, then the files read."""
    facts = extracted["facts"]
    lines = [f"# {repo}: how to build and integrate", "",
             "Every line below was read by the program from the repository's build manifests, packaging and "
             "CI configuration, change notes and (for environment variables and configuration file names) its "
             "source; each cites the file and line it states. No model wrote this page.", ""]
    if brief:
        lines += ["## In short", "", *[f"- {point['text']} ({', '.join(point['cite'])})" for point in brief["points"]],
                  ""]
    for topic in TOPIC_ORDER:
        rows = [fact for fact in facts if fact["topic"] == topic]
        if not rows:
            continue
        lines += [f"## {build_page.TOPICS[topic][0]}", ""]
        lines += [_row(fact) for fact in _merged(rows)]
        lines.append("")
    lines += ["## Files read", "", ", ".join(f"`{row['path']}`" for row in extracted["files"]) + "."]
    if extracted["problems"]:
        lines += ["", "Not read: " + "; ".join(extracted["problems"]) + "."]
    return "\n".join(lines) + "\n"


def brief_prompt(repo: str, extracted: dict[str, Any], max_points: int = 8) -> str:
    """The optional single model call: the numbered facts in, a few cited sentences out.

    The model sees only the facts (never the files), so its input is the facts page; it may
    cite only fact numbers, which the program maps back to file lines."""
    numbered = "\n".join(f"F{number} [{fact['topic']}] {fact['label']}: {fact['value']}"
                         for number, fact in enumerate(extracted["facts"], 1))
    return (f'TASK: Facts below were read by a program from the build, packaging, CI and change-note files of the '
            f'repository "{repo}". Write at most {max_points} points, one or two sentences each, for a developer who '
            "wants to install, build, ship or embed it: how the steps connect (which command produces which "
            "artifact, which workflow publishes it where, which platforms and versions are supported, which "
            "integration lives in another package). Use only the facts; every point cites the fact numbers it "
            'uses. Return JSON {"points":[{"text":"...","cite":["F3","F12"]}]}.\n\nFACTS:\n' + numbered)


BRIEF_ANSWER_TOKENS = 700


def brief_tokens(repo: str, extracted: dict[str, Any]) -> dict[str, int]:
    """Input tokens of ``brief_prompt`` and the answer cap: the price of the one optional call."""
    return {"input": count_text_tokens(brief_prompt(repo, extracted)), "output_cap": BRIEF_ANSWER_TOKENS}


def check_brief(value: Any, extracted: dict[str, Any]) -> dict[str, Any]:
    """Keep brief points whose citations name existing facts; map them to file lines."""
    count = len(extracted["facts"])
    points = []
    for point in (value or {}).get("points") or []:
        cites = [c for c in point.get("cite") or [] if re.fullmatch(r"F(\d+)", str(c))
                 and 1 <= int(str(c)[1:]) <= count]
        text = " ".join(str(point.get("text") or "").split())
        if text and cites:
            mapped = []
            for cite in cites[:4]:
                fact = extracted["facts"][int(cite[1:]) - 1]
                mapped.append(f"`{fact['path']}:L{fact['line']}`" if fact.get("line") else f"`{fact['path']}`")
            points.append({"text": text, "cite": mapped})
    return {"points": points}
