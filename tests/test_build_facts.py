"""--build-facts / `cbe build-facts`: build knowledge read by the program, every fact on its line, no model."""

from __future__ import annotations

import json

import pytest

from cbe import build_facts, host_run

ELECTRON_BUILDER = """productName: Reserve
appId: com.example.reserve
fileAssociations:
  - ext:
      - md
      - markdown
    name: Markdown
    role: Editor
mac:
  darkModeSupport: true
  target:
    - target: dmg
      arch: [x64, arm64]
linux:
  mimeTypes:
    - text/markdown
  target:
    - target: AppImage
    - target: deb
publish:
  provider: github
"""

WORKFLOW = """name: Release
on:
  release:
    types: [published]
jobs:
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/setup-node@v4
        with:
          node-version: 18
      - name: Build
        run: |
          pnpm install
          if [ "$X" == "1" ]; then
          pnpm run build
          fi
      - name: Publish
        run: npm publish --tag latest
        env:
          NODE_AUTH_TOKEN: ${{ secrets.NPM_TOKEN }}
"""

LINT = """name: Lint
on: [push]
jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - run: pnpm lint
"""

PACKAGE = {"name": "reserve", "version": "1.2.0", "main": "dist/index.cjs", "module": "dist/index.js",
           "unpkg": "dist/reserve.umd.min.js", "sideEffects": False, "bin": {"reserve": "bin/cli.js"},
           "exports": {".": {"import": "./dist/index.js"}, "./helpers": "./helpers.js"},
           "engines": {"node": ">=18"},
           "scripts": {"build": "rollup -c", "test": "vitest", "release": "changeset publish"},
           "peerDependencies": {"react": "^18"}, "devDependencies": {"rollup": "^4", "left-pad": "1"}}

PYPROJECT = """[project]
name = "reserve"
version = "2.0.0"
requires-python = ">=3.10"
classifiers = [
    "Programming Language :: Python :: 3.11",
    "Topic :: Utilities",
]
dependencies = ["fastapi>=0.110", "left-pad"]

[project.optional-dependencies]
azure = ["azure-identity"]

[project.scripts]
reserve = "reserve.cli:app"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
"""

CSPROJ = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFrameworks>net8.0;netstandard2.0</TargetFrameworks>
    <Description>Reserve for .NET</Description>
  </PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Microsoft.Extensions.DependencyInjection.Abstractions" Version="8.0.0" />
  </ItemGroup>
</Project>
"""

CHANGELOG = """# Changelog

## 2.0.0

**Breaking Changes:**

- Renamed `run` to `start`.
- Something plain that only a breaking heading makes count.

**Features**

- Added a colour picker.
- ASP.NET Core integration gains client-side adapters.

## 1.5.0

- Deprecated the `legacy` option.
- Fixed a crash.
"""


def _repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / "src" / "Reserve").mkdir(parents=True)
    (repo / "src" / "Reserve.Tests").mkdir(parents=True)
    (repo / "lib").mkdir()
    (repo / "tests").mkdir()
    (repo / "package.json").write_text(json.dumps(PACKAGE, indent=2) + "\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (repo / "electron-builder.yml").write_text(ELECTRON_BUILDER, encoding="utf-8")
    (repo / ".github" / "workflows" / "release.yml").write_text(WORKFLOW, encoding="utf-8")
    (repo / ".github" / "workflows" / "lint.yml").write_text(LINT, encoding="utf-8")
    (repo / "src" / "Reserve" / "Reserve.csproj").write_text(CSPROJ, encoding="utf-8")
    (repo / "src" / "Reserve.Tests" / "Reserve.Tests.csproj").write_text(CSPROJ, encoding="utf-8")
    (repo / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    (repo / "lib" / "config.py").write_text(
        'import os\nKEY = os.environ.get("RESERVE_API_KEY")\nPATH = "settings.yaml"\n', encoding="utf-8")
    (repo / "tests" / "test_config.py").write_text('import os\nos.getenv("ONLY_IN_TESTS")\n', encoding="utf-8")
    return repo


def _facts(repo):
    return build_facts.extract(repo)["facts"]


def _find(facts, label_part, value_part=""):
    return [f for f in facts if label_part in f["label"] and value_part in f["value"]]


def test_yaml_tree_nests_lists_of_maps_and_keeps_lines() -> None:
    tree = build_facts.yaml_tree(ELECTRON_BUILDER)
    assert tree["fileAssociations"][0]["ext"] == ["md", "markdown"]
    assert tree["mac"]["target"][0] == {"target": "dmg", "arch": ["x64", "arm64"]}
    assert [item["target"] for item in tree["linux"]["target"]] == ["AppImage", "deb"]
    assert tree.lines["publish"] == 20 and tree["mac"].lines["target"] == 11
    rows = build_facts.yaml_rows(WORKFLOW)
    assert (("jobs", "publish", "steps", "run"), "npm publish --tag latest", 19) in rows
    assert (("jobs", "publish", "steps", "run"), "pnpm run build", 16) in rows    # block scalar, one row a line


def test_every_cited_line_states_its_fact(tmp_path) -> None:
    repo = _repo(tmp_path)
    facts = _facts(repo)
    assert facts
    for fact in facts:
        if fact["line"] is None:
            continue
        line = (repo / fact["path"]).read_text(encoding="utf-8").splitlines()[fact["line"] - 1]
        words = [w for w in fact["value"].replace("`", "").replace(",", " ").split() if len(w) > 2]
        keys = [w.strip("`()") for w in fact["label"].split("`")[1::2]]
        keys += [key.rsplit(".", 1)[-1] for key in keys]
        assert any(w in line for w in words[:3] + keys) or fact["topic"] == "configure", (fact, line)


def test_packaging_targets_associations_and_release_are_read(tmp_path) -> None:
    facts = _facts(_repo(tmp_path))
    assert _find(facts, "`mac` packaging formats", "dmg for arm64, x64")[0]["line"] == 12
    assert _find(facts, "`linux` packaging formats", "AppImage, deb")
    association = _find(facts, "file association", "md, markdown")[0]
    assert association["topic"] == "integrate" and association["line"] == 4
    assert _find(facts, "`linux.mimeTypes`", "text/markdown")
    assert _find(facts, "electron-builder `publish`", "github")[0]["topic"] == "release"


def test_ci_gives_triggers_publish_commands_and_secrets_but_no_shell_control(tmp_path) -> None:
    facts = _facts(_repo(tmp_path))
    trigger = _find(facts, "workflow `Release` runs on", "release.types")[0]
    assert trigger["topic"] == "release" and trigger["line"] == 4
    publish = _find(facts, "workflow `Release` runs", "npm publish")[0]
    assert publish["topic"] == "release" and publish["line"] == 19
    assert _find(facts, "workflow `Release` `node-version`", "18")[0]["topic"] == "build"
    assert _find(facts, "needs secret", "NPM_TOKEN")
    assert not _find(facts, "workflow `Release` runs", "if [")
    assert not _find(facts, "workflow `Release` runs", "fi")
    assert _find(facts, "workflow `Lint` runs on") and not _find(facts, "workflow `Lint` runs", "pnpm lint")


def test_manifests_give_entries_commands_extras_and_frameworks(tmp_path) -> None:
    facts = _facts(_repo(tmp_path))
    assert _find(facts, "command `reserve` (`bin`)")[0]["topic"] == "install"
    assert _find(facts, "CDN file (`unpkg`)")[0]["line"] == 6
    assert _find(facts, "sideEffects")[0]["topic"] == "integrate"
    assert {f["label"] for f in _find(facts, "export subpath")} == {"export subpath `.`", "export subpath `./helpers`"}
    assert _find(facts, "script `release` runs")[0]["topic"] == "release"
    assert _find(facts, "peer dependency `react`")[0]["topic"] == "integrate"
    assert _find(facts, "toolchain `rollup`") and not _find(facts, "left-pad")
    assert _find(facts, "optional extra `azure`", "azure-identity")[0]["line"] == 12
    assert _find(facts, "console command `reserve`")[0]["line"] == 15
    assert _find(facts, "`requires-python`", ">=3.10")[0]["line"] == 4
    assert _find(facts, "classifier", "3.11") and not _find(facts, "classifier", "Utilities")
    assert _find(facts, "uses `fastapi`")[0]["topic"] == "integrate"


def test_msbuild_frameworks_package_ids_and_references(tmp_path) -> None:
    facts = _facts(_repo(tmp_path))
    assert _find(facts, "`Reserve` targets", "net8.0;netstandard2.0")[0]["line"] == 3
    ids = _find(facts, "NuGet package id")
    assert [f["value"].split()[0] for f in ids] == ["Reserve"]                     # the test project is not one
    assert _find(facts, "`Reserve` depends on package", "DependencyInjection.Abstractions 8.0.0")


def test_change_notes_keep_breaking_bullets_and_integration_lines(tmp_path) -> None:
    facts = _facts(_repo(tmp_path))
    migrate = [f for f in facts if f["topic"] == "migrate"]
    assert [f["value"][:20] for f in migrate] == ["Renamed `run` to `st", "Something plain that",
                                                  "Deprecated the `lega"]
    assert migrate[0]["label"] == "in `2.0.0` (breaking)" and migrate[2]["label"] == "in `1.5.0`"
    assert _find(facts, "change note on an integration", "ASP.NET Core")[0]["topic"] == "integrate"
    assert not _find(facts, "", "colour picker") and not _find(facts, "", "Fixed a crash")


def test_source_scan_finds_env_vars_and_config_names_outside_tests(tmp_path) -> None:
    facts = _facts(_repo(tmp_path))
    assert _find(facts, "environment variable", "RESERVE_API_KEY")[0]["line"] == 2
    assert _find(facts, "configuration file name", "settings.yaml")
    assert not _find(facts, "environment variable", "ONLY_IN_TESTS")


def test_render_groups_by_topic_and_the_brief_cites_facts_only(tmp_path) -> None:
    repo = _repo(tmp_path)
    extracted = build_facts.extract(repo)
    page = build_facts.render("repo", extracted)
    assert page.index("## Install and first use") < page.index("## Release and deploy") \
        < page.index("## Migrate between versions")
    assert "No model wrote this page." in page and "## Files read" in page
    prompt = build_facts.brief_prompt("repo", extracted)
    assert "F1 [" in prompt and "rollup -c" in prompt and "ELECTRON" not in prompt
    tokens = build_facts.brief_tokens("repo", extracted)
    assert 0 < tokens["input"] < 4000 and tokens["output_cap"] == build_facts.BRIEF_ANSWER_TOKENS
    brief = build_facts.check_brief({"points": [{"text": "Publish with npm.", "cite": ["F1", "F999"]},
                                                {"text": "No citation.", "cite": []}]}, extracted)
    assert len(brief["points"]) == 1 and len(brief["points"][0]["cite"]) == 1


def test_plan_with_build_facts_writes_the_page_without_a_task(tmp_path) -> None:
    from cbe.cli import build_parser

    repo = _repo(tmp_path)
    run_dir = tmp_path / "run"
    host_run.plan(repo, run_dir, build_facts_page=True)
    state = json.loads((run_dir / "host" / "state.json").read_text(encoding="utf-8"))
    assert state["build_facts"]["facts"] > 20 and "build" not in state["tasks"] and "build_page" not in state
    page = host_run._build_markdown(run_dir, state)
    assert page is not None and "No model wrote this page." in page
    off = tmp_path / "off"
    host_run.plan(repo, off)
    off_state = json.loads((off / "host" / "state.json").read_text(encoding="utf-8"))
    assert "build_facts" not in off_state and host_run._build_markdown(off, off_state) is None
    with pytest.raises(ValueError, match="alternative"):
        host_run.plan(repo, tmp_path / "both", build_tokens=400)
        host_run.refresh_build_facts(tmp_path / "both")
    args = build_parser().parse_args(["generate", str(repo), "--build-facts"])
    assert args.build_facts is True and args.build_page is None
    assert build_parser().parse_args(["generate", str(repo)]).build_facts is False


def test_generate_refuses_build_facts_with_the_build_page_config_key(tmp_path) -> None:
    from cbe import generate
    from cbe.model_settings import DEFAULT_API_CONFIG

    repo = _repo(tmp_path)
    config = tmp_path / "api.json"
    config.write_text(json.dumps({**DEFAULT_API_CONFIG, "build_page": True}), encoding="utf-8")
    run_dir = tmp_path / "run"
    with pytest.raises(generate.GenerateError, match="build_page are alternatives"):
        generate.generate(repo, run_dir, model="example/model", config=config, build_facts=True)
    assert not (run_dir / "host" / "state.json").exists()
