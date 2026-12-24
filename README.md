<h1 align="center"><img src="docs/media/logo.svg" width="40" height="40" alt="" align="absmiddle">&nbsp;Codebase Explorer</h1>
<p align="center">Codebase Explorer turns a repository into a layered module map: a document people read top down and coding agents look things up in.</p>
<p align="center"><b>English</b> | <a href="README.zh-CN.md">简体中文</a></p>
<p align="center">
<a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
<a href="pyproject.toml"><img alt="Python 3.12 and 3.13" src="https://img.shields.io/badge/python-3.12%20%7C%203.13-blue.svg"></a>
<a href="https://github.com/zlxdengtianhei/codebase-explorer/actions/workflows/wheel-install.yml"><img alt="CI" src="https://github.com/zlxdengtianhei/codebase-explorer/actions/workflows/wheel-install.yml/badge.svg"></a>
</p>

<!-- The 3.0 film. The release asset is uploaded when this README is published; the file is walkthrough-tsdown-3.0.mp4. -->
https://github.com/zlxdengtianhei/codebase-explorer/releases/download/walkthrough-3.0.0.dev0/walkthrough-tsdown-3.0.mp4

<p align="center">2 minutes 25 seconds, narrated, made by one command and no model call: the map of tsdown from its explanations, its six systems, one module taken down to two of its functions, then <code>cbe find</code>, <code>cbe query</code> and <code>cbe source</code>.<br><a href="https://zlxdengtianhei.github.io/codebase-explorer/?data=flask">Interactive map (v4.2.2)</a> · <a href="https://zlxdengtianhei.github.io/codebase-explorer/reader/flask/">Two-pane Flask reader</a> · <a href="https://zlxdengtianhei.github.io/codebase-explorer/reader/cjson/">cJSON reader</a> · <a href="docs/videos.md">All films and how each is made</a></p>

A file tree shows where files are, not what each part is for. CBE reads a repository once, writes one short explanation for every function, method and class, and then groups those explanations into a tree, one layer at a time: what the repository is for, its systems, their modules, and the functions under them. The pages hold prose. Signatures, call edges and source lines are looked up with three commands, so the pages stay short and the facts stay exact. A person reads the map from the top. A coding agent starts at `docs/INDEX.md` and looks up names.

**What it costs, and what it does not do better.** With the same model (DeepSeek V4.1 Flash) on the same 11 repositories (CBE before 4.4, `explain-tests=on`: test code explained, 0 files skipped), making the documents cost US$2.24 with CBE, US$2.52 with [RepoDoc](https://github.com/SYSUSELab/RepoDoc) and US$22.09 with CodeWiki 2.0, priced from one assumed price table, not an invoice: about the same as RepoDoc, the cheaper of the two similar tools we ran, and about one-tenth of CodeWiki 2.0. Generation took 4 to 25 minutes per repository, against 38 minutes to 4 hours 18 minutes for CodeWiki 2.0 (12 repositories). After a commit, `--update` refreshes the map for a median of 22% of the tokens of a full regeneration (8 repositories, real upstream commits); CodeWiki 2.0 also updates incrementally, at a similar share of its own full run. The map is not shown to make answers better: on 115 questions about 11 repositories, the scores showed no difference between CBE, CodeWiki 2.0, RepoDoc and the source alone, the test did not show that CBE is no worse than CodeWiki 2.0 either, and one of the two reader models read 22% more input tokens with CBE than with CodeWiki 2.0. On CodeWikiBench CBE scored lower than CodeWiki 2.0 (0–100 scale): 3.8 points without `--build-page` and 2.65 with it, mostly on building, packaging and installing. The conditions of every number are in [How well it works](#how-well-it-works) and [What it costs](#what-it-costs).

**To try it:** `uv tool install codebase-explorer` (Python 3.12 or 3.13). Then generate inside Claude Code on your own subscription, or from the command line with any OpenAI-compatible endpoint (you name the model with `--model`). The steps are in [Quickstart](#quickstart).

## What you get

- **A map you can read in one sitting.** `docs/INDEX.md` lists every system, and under it each module with one line on what it is responsible for. The page keeps to about 1,500 tokens; when two levels would pass that, it lists the top level only and says so.
- **Pages cut by a token budget, prose only.** The tree and the explanations are written once; the program then cuts them into pages at render time, by a 2,500-token budget, printing a group's children as sections of the same page while they fit. A page carries its responsibility line, a short summary, links to the children it does not print, and one paragraph per function, method and class. A page also names the files its members live in, on one line under the title, most members first: after a 3.0 experiment, a model that read pages without paths guessed a wrong file path.
- **A tree built from the explanations, layer by layer.** A model groups the detail, not the source; the program checks every answer. How many layers exist follows from the answers: a layer with at most eight groups is the top.
- **Facts from commands, not from the model.** `cbe find`, `cbe query` and `cbe source` resolve names from the pages. `cbe source` and `cbe query` print the symbol's lines from the working tree as it is now, not from a stored copy: CBE parses the file again with tree-sitter, so a symbol is still found after lines above it moved, and a class attribute such as `Flask.default_config` prints as its own assignment, not as the whole class. When the working tree cannot be read, the command says so and prints nothing; it never falls back to old text. `cbe query` also checks the constants and defaults an explanation names against that live source.
- **An update after a commit, not a new run.** `--update RUN` keeps every explanation whose code did not change and re-explains changed and new units. A new unit joins a group the map already has, and only the groups the change touched are asked again; a group above them is asked again only when the text or the list of its children changed.
- **A narrated film in one command.** `cbe video` turns a finished run into a two-to-three-minute film with voice and slides. The program assembles the script from the map's own text, so the film calls no model and the same run gives the same film.

The `Modules` section of a real `docs/INDEX.md`, generated for tsdown by the final 3.0 run (unedited):

```markdown
## Modules

- [**Build execution and output**](nodes/build-execution-and-output.md) — Coordinates build orchestration, hooks, option and plugin assembly, output naming and addons, reports, and executable packaging workflows.
- [**Configuration resolution and types**](nodes/configuration-resolution-and-types.md) — Resolves user and workspace configuration, loads files, merges defaults, and defines public and resolved configuration models.
- [**Package dependencies and validation**](nodes/package-dependencies-and-validation.md) — Classifies dependency externalization, coordinates package bundles, generates exports, reads metadata, and runs lint and type validation.
- [**Filesystem and asset pipeline**](nodes/filesystem-and-asset-pipeline.md) — Handles entry resolution, watch-mode chunks, output cleaning, shared filesystem helpers, and asset copy rules.
- [**Shared utilities and logging**](nodes/shared-utilities-and-logging.md) — Provides reusable general helpers, shared utility types, and logger construction, formatting, and output behavior.
- [**Command and interactive UI**](nodes/command-and-interactive-ui.md) — Exposes command-line entry and debug controls, starts the optional devtools UI, and handles watch-interface shortcuts.
```

That page stops at the top level and says why: two levels would take about 2,014 tokens, over its 1,500-token budget. When two levels fit, the page lists each module under its system; a page lists the children it does not print itself.

Full online v4.2.2 example: [Flask two-pane reader](https://zlxdengtianhei.github.io/codebase-explorer/reader/flask/) (frozen v2.2 archive in [examples/flask](examples/flask/docs/INDEX.md)). More in [Examples and docs](#examples-and-docs).

## Quickstart

CBE is on PyPI as `codebase-explorer`. CBE needs Python 3.12 or 3.13. There are two ways to run it. Both end in the same `docs/` folder. The usual one is A: your coding agent loads the skill and does the work on your own subscription. B is for scripts and batch runs.

**A. The usual way: inside your coding agent, on your own subscription.** The steps below use Claude Code; the skill makes its subagents write the explanations at the lowest reasoning effort their host offers, with thinking off where the host allows it. The layer and overview tasks decide something (the tree, the whole-repository page), so they get the host's low level instead of thinking off.

1. Install CBE: `uv tool install codebase-explorer` (or `pipx install codebase-explorer`). A relative `--run-dir` for `find`, `query` and `source`, and `cbe stale`, need 2.3.0 or newer.
2. Optional, for a better call graph: install [codegraph](https://github.com/colbymchenry/codegraph) (MIT; `npm i -g @colbymchenry/codegraph`, or its standalone installer, see [Code graph](#code-graph)). `cbe graph setup --check` says which graph backends CBE finds. Without one, CBE builds a smaller graph itself.
3. In your project, install the skill: `cbe-install install --host claude-code`.
4. Start Claude Code there and ask: "Use the codebase-explorer skill to generate documentation for this repository."
5. The agent prints the planned file, token, module and task counts, runs the subagents, and verifies the result. Test files are skipped by default: the plan says how many and lists them in `<run_dir>/docs/SKIPPED_TESTS.md`. To have them explained too, ask for `--explain-tests`.
6. Open `<run_dir>/docs/INDEX.md`. The agent reports `run_dir`.
7. The agent offers to add three lines (2.3.0 or newer) to the repository's `AGENTS.md` or `CLAUDE.md`. With them, later agents in the repository read `INDEX.md` first (three fresh Claude Code sessions did so; see [docs/running.md](docs/running.md#use-the-generated-docs-from-an-agent)).

Other agents load the same skill: `cbe-install install --host` takes `claude-code`, `opencode`, `pi`, `codex` and `dsh`. What has run end to end: Claude Code (see [What it costs](#what-it-costs)); OpenCode and Pi, once each on a 22-file sample repository (in the Pi run the tasks were handed to separate Pi sessions by a dispatch skill on our machine; Pi has no subagents of its own); OpenCode also ran the 3.0 comparison in [How well it works](#how-well-it-works). For `codex` and `dsh` we have checked only that the skill installs, not a run end to end. Devin has no `--host` value, and we have not tested it end to end. Details: [docs/running.md](docs/running.md#generate-through-a-host-agent).

**B. For scripts and batch runs: from the command line, with any OpenAI-compatible endpoint.** There is no default model: you must pass `--model`.

1. Install CBE as in step 1 above.
2. Put the key in an environment variable: `export CBE_API_KEY=...`
3. Optional: build the call graph (`cbe graph build /abs/repo --output /abs/graph.json`; it uses codegraph when it finds it, see [Code graph](#code-graph)).
4. Generate. Paths must be absolute:

   ```sh
   cbe generate /abs/repo --model MODEL --base-url https://your-endpoint.example/v1 \
     --api-key-env CBE_API_KEY --graph /abs/graph.json --run-dir /abs/run
   ```

5. Open `/abs/run/docs/INDEX.md`. Drop `--graph` to run without a call graph. Test files are skipped by default (named in `/abs/run/docs/SKIPPED_TESTS.md` before the first model call); add `--explain-tests` to explain them too.

Then look things up. Before you change a function, ask for it by name from inside the repository; the newest finished run is found for you:

```sh
cbe query url_for                                 # what it does, who calls it, its tests, its code
cbe query config file discovery                   # words, when you do not know the name
cbe query --brief url_for                         # the same on one short card; every cut says how much is left
```

For a run somewhere else, `RUN` is the absolute run directory, and the ID is the second column of the `find` output:

```sh
cbe find   --run-dir "$RUN" --term url_for
cbe query  --run-dir "$RUN" --id 'src/flask/helpers.py::function::url_for'
cbe source --run-dir "$RUN" --id 'src/flask/helpers.py::function::url_for' --context 2
```

Every other command and option is in [docs/reference.md](docs/reference.md).

## How it works

```mermaid
flowchart TD
  A["Freeze the source: a hashed copy"] --> B["Tree-sitter splits every file at syntax boundaries"]
  B --> C["codegraph, codebase-memory-mcp or the built-in<br/>tree-sitter graph: calls and imports (optional)"]
  C --> D["Model writes one short detail for each function,<br/>method and class, batch by batch"]
  D -->|"symbols skipped"| D2["Program asks again, only for those;<br/>the source read stays under 1.5 times"]
  D2 --> D
  D --> F["Model groups the detail, one layer at a time;<br/>it reads no source, only the detail<br/>and the layer below"]
  F --> E["Program checks the layer: every member once;<br/>size and summary length are signals"]
  E -->|"next layer"| F
  E -->|"at most eight groups: the top"| G["Model writes the whole-repository page<br/>from the top groups"]
  G --> H["Program renders INDEX.md, pages, catalog.json"]
  classDef program fill:#dff7f3,stroke:#0f9b8e,color:#0f1b2d
  classDef model fill:#fff0cc,stroke:#c98a00,color:#0f1b2d
  class A,B,C,D2,E,H program
  class D,F,G model
```

Teal steps are ordinary code and make no model call. Amber steps are model calls.

- **Freeze.** CBE keeps a hashed copy of the source the model read, so `cbe stale` and `--update` can tell later what changed.
- **Split.** Tree-sitter cuts each file at syntax boundaries. Every byte lands in some chunk.
- **Batch.** Files are put into reading batches by how strongly they call, import and extend each other (Leiden community detection on the graph, or on import lines and directories without one), so a batch holds code that belongs together.
- **Explain.** This is the only step that reads source. The model writes one detail for each function, method and class, sized to what it does: one phrase for a getter, the steps and conditions for an orchestrator. Length is a recorded signal, never a reason to ask again. It names symbols by the short numbers in a list, so it cannot invent an ID. The program asks again only for the symbols the model skipped. Test code is not explained unless you ask with `--explain-tests`; it is indexed, and `cbe query` lists the tests that reach a symbol. A run stops asking for gaps once the embedded source would pass 1.5 times the source; the rest is listed as unexplained.
- **Group.** The model reads the detail, never the source, and groups it into modules: each group gets a two-to-six-word title, one line of responsibility and a two-to-three-sentence summary. It also sees a candidate grouping and call counts from the program, and may split, merge or move candidates, except a linked set: a declaration and its implementation, a test and the code it tests (when `--explain-tests` is set), or a header and its source stay in one group (the program joins them before the leaf chunks are cut). The next layer groups those modules the same way, and so on. The program checks every answer: each member in exactly one group. Group size (2 to 12) and summary length are recorded signals; the answer is kept as written. A layer with at most eight groups is the top.
- **Sum up.** The model writes the whole-repository page from the top groups: who uses the code, what it solves, and where to start reading.
- **Render.** The program writes `docs/INDEX.md`, the pages, `DEPENDENCIES.md` and `RUN.md`, and the `catalog.json` that `find`, `query` and `source` read. Pages are cut at render time from the frozen explanations by a 2,500-token budget: the same run re-renders with another budget, with `--pages group` (one page per tree node) or with `--pages wide` (the same budget, fewer navigation levels; deprecated in 4.6.1) without a model call, and `RUN.md` records the boundary it used. When a re-render or an update renames or removes a page, `docs/redirects.json` and a short stub at the old path point to the new page, so old links do not break. `RUN.md` lists the layers, every cut and merge the program made, and the read budget.

Reviewing the explanations is optional and off by default: `--review` (bare = a sample of the largest batch, every batch if that one has a finding) or `--review all` asks a second model to check explanations against the source and rewrites each flagged batch once. On flask a sampled review was 14% of the run's input tokens, and reading every batch adds about 80% (both measured on 2.3.0, `explain-tests=on`, 0 test files skipped; the review code did not change). `RUN.md` says which batches were read and what was found.

After a run, a person or a coding agent reads the result like this:

```mermaid
flowchart LR
  A["A: your coding agent loads the skill;<br/>its subagents write the explanations<br/>and group them"] --> D["docs/ in the run directory"]
  B["B: cbe generate with an<br/>OpenAI-compatible endpoint"] --> D
  D --> I["INDEX.md: the systems, and each module<br/>with its one line"]
  I -->|"open a page"| M["Page: one or more groups,<br/>and each function's explanation"]
  I -->|"look up a name"| N["cbe find: the symbol's ID"]
  M -->|"need the fact, not the prose"| N
  N --> Q["cbe query: signature and calls"]
  N --> S["cbe source: the lines as they are now,<br/>found again by parsing the working tree"]
```

## Make a narrated film

```sh
cbe video --run-dir "$RUN" --out /abs/film [--modules 2] [--seconds 175] [--plan-only]
```

The film follows the map's reading path: the overall purpose, then every system, then up to two modules taken down to their functions, then one page for the three look-up commands. It reads one finished run and nothing else; the script is assembled from that run's own text, so no model is called and the same run with the same options gives the same film. Slides are one HTML page shot by headless Chrome; the voice is Kokoro-82M, and ffmpeg encodes the result. `--plan-only` stops after the script and the slides. Options for model files, browser and ffmpeg, and what each output is: [docs/videos.md](docs/videos.md).

The film at the top of this page is tsdown's final 3.0 run: 12 lines of narration, 2 minutes 25 seconds, 2.98 MB, and no model call.

## Test code is indexed, not explained

```sh
cbe generate /abs/repo --model MODEL --explain-tests   # explain test code too
```

From 4.4 a map explains production code. Test files, and the `#[cfg(test)]` parts of Rust files, go to no model and appear on no page. (For the Rust parts CBE needs its Rust parser: install `codebase-explorer[languages]`. Without it a Rust file is read whole, tests included.) The program links each test to the code it reaches: `cbe query` prints those tests as `tested_by:` lines, and `cbe find` and `cbe source` still reach the tests themselves. Links made by name alone can be wrong; they are marked `[name]`.

What counts as a test is decided by path and file name, so it can be wrong too. The plan prints how many files it skipped and writes `docs/SKIPPED_TESTS.md`, which names every one of them, before any model is called; `INDEX.md` links it. `--explain-tests` explains them like the rest, and updates keep the choice. To leave the tests out of a map that explained them, add `--no-explain-tests`: checked on a copy of one pint map made with the 4.3.0 code (`explain-tests=on`, 0 test files skipped), with DeepSeek V4.1 Flash, one repository and one run, and it passed `cbe host verify` ([details](docs/running.md#test-code)). The rules: [docs/running.md](docs/running.md#test-code).

**Comparing CBE with another tool.** Skipping tests is a convenience default, not a fair basis for comparing tools. When the other tool explains test code, run CBE with `--explain-tests`. Label every CBE number `explain-tests=on` or `explain-tests=off`, with the number of files skipped.

Measured for 4.4.0 (`explain-tests=off`), one run each, DeepSeek V4.1 Flash, against 4.2.1 (`explain-tests=on`, 0 files skipped) on the same commits; this compares CBE with itself, not with another tool: the first map of tox used 59% fewer tokens and that of pint 65% fewer. Both are Python repositories with many tests (141 and 44 test files skipped); walker, a Rust program that had no test code at that commit, has nothing to skip: 128k tokens against 124k. Two first maps of one later walker commit, equally without tests, used 173k and 127k, so a single run can be off by that much. Expect a saving only where tests are a large part of the code. An update for a commit that changed only tests called no model on either Python repository; 4.2.1 used 372k and 207k tokens for the same two commits. Nobody judged the quality of the explanations in this test.

## Update a map after the code changed

```sh
cbe stale --repo /abs/repo                       # which units and pages no longer match (no model call)
cbe generate /abs/repo --model MODEL --base-url URL --api-key-env CBE_API_KEY --update /abs/old-run
cbe host plan . --update /abs/old-run            # the same in your coding agent
```

`cbe stale` compares each symbol's signature, body (comments and whitespace ignored) and outgoing calls with the run, so a change inside one function marks that function, not its file, and a moved file is reported as moved. With a code graph it also lists who directly uses each changed symbol; those are for you to look at and do not count as stale. `--update RUN` plans a new run from the earlier one: an explanation is kept word for word when every symbol it covers has the same source text; a reading batch with nothing changed needs no model call, and a batch with some changes asks only for its unkept units (changed units, including unchanged co-members of a changed group, and new symbols), with only their source. The earlier grouping and overview are kept too. A new unit joins an existing group by rule (its class or file, its declaration or test, what it calls, its directory), a deleted unit leaves its group, and only the groups so touched are asked again. A group above them is asked again only when the text or the list of its children changed, and the overview only when a top-level group did. When more than a third of the units came or went, everything is grouped again. Pages are cut where the earlier map cut them, so a group that is kept keeps its page and its address; only a page that has grown past 1.2 times the token budget is cut again (a new page keeps to the budget itself), and then a group on it can move to another page. The addresses of the earlier runs stay good across updates: a page that is gone leads to its successor, and a page that lost a symbol says where it is now (`docs/symbol_moves.json`). A run with nothing changed calls no model.

Measured for 4.3.0 (`explain-tests=on`, 0 files skipped) on 3 repositories (walker, tox and pint), five consecutive real upstream commits each, updated one after the other, one run, DeepSeek V4.1 Flash; both versions started from the same map. After the five updates, 97.1% of the unchanged production symbols were still at the page address they started with (median of the three repositories; lowest was walker at 75.4%), against 9.6% with 4.2.1 (lowest walker at 0%). The 15 updates used 7.3% of the tokens 4.2.1 used for them. This does not show that new code is grouped better, and nobody judged the quality of the explanations in this test.

Measured before 4.3.0 (`explain-tests=on`, 0 files skipped), on 8 repositories (Python, TypeScript, Go and Rust; 3 to 19 changed source files, 16 to 1,114 changed lines, each the next 1 or 2 real upstream commits), DeepSeek V4.1 Flash, one update and one full regeneration of the same commit each: the update used a median of 0.217 of the full run's tokens (input including cache reads, plus output; 95% interval 0.115 to 0.335 by bootstrap over repositories), and 0.486 of its wall clock (95% interval 0.354 to 0.583). On 3 of these repositories CodeWiki 2.0 was updated over the same commits, once each: CBE used 42k, 33k and 81k tokens, CodeWiki 2.0 248k, 1.59M and 5.91M; three single runs do not give a general ratio. Every updated run passed `cbe host verify`, every unit the diff touched was explained again, and 96% to 99.9% of the explanations were carried over unchanged. Two full regenerations of the same commit differed by −8% to +13% in tokens, much less than the 78% saved.

## Optional: a page on building and integrating

```sh
cbe generate /abs/repo --model MODEL --base-url URL --api-key-env CBE_API_KEY --build-page
cbe host plan . --build-page        # the same in your coding agent
```

CBE explains the source, and the source rarely says how to install the project, build it, embed it in a framework or move to the next major version; the README, `docs/` and the build manifests do. `--build-page` (or `"build_page": true` in the API config file) adds one model task that reads those files, never the source, and writes `docs/BUILD.md`; `INDEX.md` links to it. Besides the README and `docs/`, it reads the files that carry the build story when those are missing: sub-package manifests, .NET project files, packaging and bundler configuration (`electron-builder.yml`, `rollup.config.js`, `Dockerfile`, `*.desktop`), CI and release workflows, and change and migration notes. The facts at the top of the page (name, version, entry points, export subpaths, commands, engines, scripts, peer dependencies, console scripts, extras, CMake and Make targets, MSBuild target frameworks and package references) are read by the program from the manifests it parses (`package.json`, `composer.json`, `pyproject.toml`, `Cargo.toml`, `setup.cfg`, `go.mod`, `CMakeLists.txt`, `Makefile`, `*.csproj` and other MSBuild files), and each fact names the line of the key it came from; a manifest it does not parse (`pom.xml`, `build.gradle(.kts)`, `Gemfile`, `setup.py`, `meson.build`) is read into the task's input only, and the page then says which manifests the facts came from. Each point the model writes cites the file and lines it comes from, and the program refuses a citation to a file or line the task was not shown. The task reads at most 48,000 tokens by default (`--build-page 60000` sets another budget), and the page lists what was read and what was skipped. `cbe generate --resume --build-page` redoes only this page on an existing run. It is off by default; without it a run reads and writes exactly what it did before.

Measured at 3.0, with the earlier 24,000-token default and the earlier file selection, on Chart.js (`src/` as in the 3.0 re-run, plus its README, `package.json`, `composer.json` and the Markdown under `docs/`; DeepSeek V4.1 Flash; one run; every CBE run in this paragraph is `explain-tests=on`, 0 test files skipped): the task read 13 files, 23,967 tokens of its 24,000-token budget (the README, two manifests and 10 documentation files; it left 128 more of its candidate inputs, documents and configuration, unread, which has nothing to do with skipped test files) and wrote 7,275. The prompt the task was given was 24,591 tokens, the extra 624 being the task instruction; that read is 7.6% of the run's 325,137 prompt tokens. It runs beside the explanation batches; this one took 65 seconds. The read ratio was 1.78 against 1.67 and 1.68 without the page. With CodeWikiBench (61 rubric items, two judges, DeepSeek V4.1 Flash and GLM 5.3 Flash; one repository, one run) the "Development and Integration" item rose from 0.27 to 0.87, both when the page was added to an earlier run's pages and in the new run; DeepWiki scored 0.67 and 0.87 on the same item. Its framework-integration and migration leaves went from 0 to 1, and accessibility stayed at 0: the page does not cover it. The rubric was written from Chart.js's own documentation, which the page now reads, so the item shows that those topics are covered, not that the page is better written. The budget is fixed, so it weighs more on a small repository: 24,000 tokens is 0.7 times cJSON's source.

On CodeWikiBench across four repositories whose README and `docs/` were removed before generation (Chart.js, graphrag, marktext, FluentValidation; generation with DeepSeek V4.1 Flash; every CBE run `explain-tests=on`, 0 test files skipped), adding the 4.0 page to the same CBE run, against the same run without a build page, scored +2.85 [+0.46, +5.94] points with one judge (GLM 5.3 Flash) and +1.30 [−2.12, +4.75] with the other (MiMo v2.6 Flash), on the 0–100 scale. We had set beforehand that both lower bounds must be above 0; one is not, so we cannot tell the run with the page from the run without it, and the page stays off by default. On the same scale the earlier, narrower page against no page was −0.13 [−1.28, +0.84] (GLM 5.3 Flash) and +2.44 [−1.02, +6.17] (Mistral Large 4). The items the 4.0 page added were build topics (on marktext, file associations, Linux package formats and releasing went from 0 to 1 with both judges). Of the 10 newly scored items checked against the source, 7 were right, 2 partly right and 1 wrong (an ASP.NET Core integration assembly named wrongly on FluentValidation). The page costs about US$0.008 per repository at the same assumed price table.

## Optional in 4.1: section pages, deeper passes, build facts, `cbe ask`

```sh
cbe host render --run-dir RUN --pages sections            # a group of code-holding subgroups on one page
cbe generate /abs/repo --model MODEL --explain-depth      # rewrite the key units with values and conditions
cbe generate /abs/repo --model MODEL --build-facts        # BUILD.md from facts, no model call
cbe ask --run-dir RUN WORDS FROM THE QUESTION             # the likely places with their code, in one call
```

**Deprecated in 4.6.1, removed in the next release:** `--explain-depth`, `--build-facts` (use `--build-page`), `cbe ask` (use `cbe query`; for `cbe ask --list`, `cbe find`) and `--pages sections-checked` (use `--pages sections`). `--pages wide` and `cbe host update-graph` go too. They still work and print one line on stderr; [docs/reference.md](docs/reference.md#command-details) lists what to use instead.

Each is off unless you give it; without them, runs and lookups of 4.1 compared with 4.0.1 printed the same bytes, apart from the render time that `--pages wide` writes on every render and the subcommand list in a usage error (counts in the changelog). `--pages sections` (and `sections-checked`, which first runs `cbe host name-check`) changes only how a render cuts pages. `--explain-depth` is a pass after the run; `generate --resume` adds it to an existing run, and the page boundaries stay. `--build-facts` (experimental) writes `docs/BUILD.md` from facts the program reads in manifests, CI and change notes, with no model call, instead of `--build-page`. `cbe ask` (and `cbe ask --list`, the ranked matches without code) is a read-only lookup; `cbe query` now takes words too, and `cbe find` ranks as `cbe ask --list` does. Details are in [docs/reference.md](docs/reference.md).

None of them is on by default because none passed the line set before measuring it; the readings are in the [changelog](CHANGELOG.md). All of them are `explain-tests=on`, 0 test files skipped. In short: on CodeWikiBench (four repositories, two judges, 0–100) `--build-facts` together with `--page-briefs`, a pass 4.4 removed, scored +0.58 [−0.74, +1.91] and +3.53 [+0.92, +6.57] against the same runs without them, and against CodeWiki 2.0 in the same judging batch the gap went from −4.54 to −2.48 [−4.22, −1.01]: smaller, still behind, at 1.16 times the generation cost on those four repositories (1.20 over the seven measured). `--explain-depth` and `--pages sections` could not be told apart from the default; `sections-checked` did worse than `sections`; `cbe ask` was measured only inside a larger change, which did not reach its token line.

## Optional in 4.2: an HTML site for people, pages by folders and files

```sh
cbe site --run-dir RUN --out DIR                          # a static HTML site from a finished run
cbe generate /abs/repo --model MODEL --groups files       # pages follow folders and files, cited overviews
```

`cbe site` writes a static HTML site for people from a finished run: no model call, nothing written outside `--out`, and the Markdown pages agents read do not change. The whole contents are in a column on the left and the pages a page uses and is used by, with calls, type uses and imports counted apart, in a rail on the right. Under each unit a folded panel lists who uses it, what it uses and its tests. The two columns fold, and the browser keeps the choice; the rail starts folded, and the contents start folded on a portrait screen or one 760 px wide or less. A name search covers pages, units, files and catalog symbols.

`--groups files` makes the pages follow the repository's own folders and files instead of asking the model to group the units: a big folder is a section, a big file a page with its classes as headings, and files are cut apart only where few calls cross the cut. The model then names each page and writes its overview; a sentence is printed only when every citation in it resolves. `cbe site` uses these sections and pages when a run has them. It is off unless you give it, and `generate --resume --groups files` switches a finished run. Without the two, runs, renders and lookups write the same bytes as 4.1.1 apart from clock stamps and the help text (counts in the changelog). In follow-up evaluation (`explain-tests=on`, 0 test files skipped) across 11 repositories (115 questions, two readers) and 4 benchmark repositories (320 overview sentences, 20 blind-checked), `--groups files` stayed off by default because the unsupported-claim rate difference vs. the baseline had a 95% upper bound of +5.625 percentage points (3.75% vs. 1.875%), above the +3 pp gate.

## What it costs

All CBE readings in this section are `explain-tests=on`, 0 files skipped: they are from versions before 4.4, which explained test code too.

**Against CodeWiki 2.0, same model, same repositories.** Each tool generated once per repository through its own API path with DeepSeek V4.1 Flash; every call went through a counting proxy. CBE ran with a codegraph graph (and, on the four CodeWikiBench repositories, `--build-page`). Dollars are nominal: both sides are priced from one assumed table (US$0.28 per million uncached input tokens, 0.028 cached, 0.42 output), not from an invoice.

| Repositories | CBE: input / output tokens, US$ | CodeWiki 2.0: input / output tokens, US$ | Wall clock per repository, CBE / CodeWiki 2.0 |
|---|---|---|---|
| 8 (beszel, docker-py, jsonargparse, pint, sanic, tox, tsdown, walker) | 3.15 M / 1.43 M, 1.47 | 276 M / 5.44 M, 17.63 | 4–25 min / 38 min–3 h 45 min |
| 4 (Chart.js, graphrag, marktext, FluentValidation; CBE with `--build-page`) | 2.34 M / 1.33 M, 1.18 | 217 M / 4.06 M, 13.37 | 12–22 min / 1 h 47 min–4 h 18 min |

CBE read about 1/90 of CodeWiki 2.0's input tokens; most of CodeWiki 2.0's input was cache reads, which the table prices at a tenth, so the dollar ratio is about 1/12. One regeneration of jsonargparse moved CBE's tokens by 5% and CodeWiki 2.0's by 21%. CBE sends each source file to the model once and asks again only for what was skipped. On the four repositories CodeWiki 2.0 made 3,931 calls against CBE's 164, and about 90% of its input tokens were cache reads. The US$1.18 includes the `--build-page` page (one call per repository, at most about 2% of the output tokens); the score that goes with it is 2.65 points below CodeWiki 2.0, and the 3.80 points are for the same run without that page ([How well it works](#how-well-it-works)).

**With RepoDoc, on 11 repositories.** The 8 repositories above plus geopandas, glance and seaborn; the same model and the same price table, one generation per tool and repository. CBE 4.0 ran with its defaults and a codegraph graph, without `--build-page`:

| Tool | Model calls | Input / output tokens | US$ |
|---|---:|---:|---:|
| CBE | 347 | 4.74 M / 2.30 M | 2.24 |
| RepoDoc | 510 | 4.24 M / 3.28 M | 2.52 |
| CodeWiki 2.0 | 7,493 | 344 M / 7.02 M | 22.09 |

With one run each, 2.24 against 2.52 is not a difference we would claim. RepoDoc ran at commit `f2b1a7e` with a higher output-token limit than its default, and on jsonargparse with its hierarchical clustering, because its defaults stopped there.

**Earlier measurements (3.0).** Two runs through the API path, `cbe generate` with DeepSeek V4.1 Flash, one run each and no review:

| Measure | tsdown (43 files, 38.7k source tokens) | cJSON (4 files, 34.4k source tokens) |
|---|---:|---:|
| Model input tokens ÷ source tokens (the program's count) | 1.61 | 1.51 |
| Source tokens read by the model ÷ source tokens (the source is read once) | 1.00 | 1.00 |
| Page tokens ÷ source tokens | 0.45 | 0.45 |
| Wall clock | 239 s | 191 s |

On this path the model sees only what CBE sends, so `read_ratio` is the whole input. The provider's own receipt, a second reading from a different tokenizer, puts the same runs at 1.68 and 1.60 times the source. Both runs finished `complete` with the deterministic checks passing. The 1.5-times-sources cap on embedded source was never reached.

Against 2.3.0, on flask and tsdown through OpenCode with DeepSeek V4.1 Flash (the same model for both versions, subagents at the host's default effort, no call graph):

| Measure | 2.3.0, flask / tsdown | 3.0.0.dev0, flask / tsdown |
|---|---|---|
| Wall clock, plan to last page | 2,765 s / 1,986 s | 888 s / 662 s |
| Subagent tasks | 19 / 15 | 10 / 8 |
| Prompt tokens the host recorded (main session + all subagents) | 8.92 M / 4.80 M | 3.77 M / 2.78 M |
| Page tokens ÷ source tokens | 0.59 / 0.75 | 0.37 / 0.47 |

The 3.0 column comes from the 3.0 build before its last round of fixes; that comparison was not re-run on the final build. It shows a build about three times faster, about half the host-side prompt tokens, and pages about half the size of the source. The `cbe host verify` checks passed on all four runs. Prompt tokens count cache reads again on every turn, so compare them within this table, not with the API table above.

Building the graph makes no model call. An older cost table for repositories up to 1.7 million tokens and the 2.3.0 numbers are in [docs/running.md](docs/running.md#what-a-run-costs-the-earlier-table) and [CHANGELOG.md](CHANGELOG.md).

## How well it works

All CBE readings in this section are `explain-tests=on`, 0 files skipped: they are from versions before 4.4, which explained test code too. Nothing here was measured with test code skipped; see [Comparing CBE with another tool](#test-code-is-indexed-not-explained).

**4.0, against CodeWiki 2.0 and against no map.** Both generators used DeepSeek V4.1 Flash, on the same repositories, and every comparison is paired question by question with 95% intervals from 10,000 bootstrap draws stratified by repository. Where an interval crosses zero we say we cannot tell the two apart.

- **Readers answering questions: no score difference shown, and one reader read 22% more.** 115 questions on 11 repositories, each answered twice in fresh sessions by two reader models (Mistral Large 4 and Qwen3.8 Flash, at most 20 tool calls) that could read the source and, depending on the arm, CBE's pages and commands, CodeWiki 2.0's pages or RepoDoc's pages; two judge models (GLM 5.3 Flash and MiMo v2.6 Flash) scored each answer against its key points.

  | CBE against | Score difference, 0 to 1 (Mistral; Qwen) | Reader input tokens, CBE ÷ other (Mistral; Qwen) |
  |---|---|---|
  | CodeWiki 2.0 | −0.019 [−0.040, +0.003]; +0.002 [−0.017, +0.021] | 0.97 [0.83, 1.10]; **1.22 [1.10, 1.35]** |
  | RepoDoc | +0.002 [−0.023, +0.028]; +0.007 [−0.014, +0.028] | 1.07 [0.96, 1.20]; **1.18 [1.08, 1.31]** |
  | Source only | −0.017 [−0.038, +0.003]; −0.013 [−0.033, +0.006] | 1.09 [0.95, 1.24]; 1.04 [0.93, 1.19] |

  No difference shown is not "as good as": we had set beforehand that "no worse than CodeWiki 2.0" needs both readers' lower bounds above −0.03, on the 87 older and the 28 newer questions separately, and neither set passed. Against RepoDoc the 87 passed and the 28 did not.
- **The first round, 87 of those questions on 8 repositories** (45 from SWE-QA-Pro, 26 from RepoProbe, 16 written for this test), showed no difference in score or tokens. CBE minus CodeWiki 2.0: +0.010 [−0.030, +0.053] and −0.002 [−0.037, +0.031]; CBE minus source only: +0.020 [−0.017, +0.060] and +0.008 [−0.031, +0.045]; pages only, without the commands, minus CodeWiki 2.0: +0.019 [−0.015, +0.057] and −0.023 [−0.056, +0.011]; reader input tokens, CBE ÷ CodeWiki 2.0: 0.98 [0.85, 1.14] and 1.10 [0.93, 1.32]. One likely reason: the readers opened source files in 97% to 100% of sessions whatever they were given, and the pages were a small part of what they read. A second round with shorter `cbe find` output and a "locate with `cbe`, read the slice" instruction in the entry page did not change this either.
- **CodeWikiBench: CBE scored lower than CodeWiki 2.0.** On Chart.js, graphrag, marktext and FluentValidation, with README and `docs/` removed from both inputs, CBE's pages without the `--build-page` page, and two judges (GLM 5.3 Flash and Mistral Large 4), CBE minus CodeWiki 2.0 was −3.80 [−6.65, −1.37] points on the 0–100 scale (−2.82 and −4.78 per judge), larger than the judges' re-scoring noise (1.7) and the regeneration noise (0.75). The same run with its `--build-page` page was −2.65 [−5.23, −0.53]. The missed rubric items are mostly about building, packaging, publishing, installing and integrating, then some retrieval strategies and prompts in graphrag and async and localization in FluentValidation. Of 20 CBE items a judge marked as covered, 17 were right when checked against the source.
- **Updating after a commit** costs a median of 0.217 of a full regeneration's tokens; see [Update a map after the code changed](#update-a-map-after-the-code-changed). Whether an updated map gives better answers than an outdated one is not shown: on 26 questions about changed code every arm scored 0.94 to 0.99, the outdated pages included, so the test could not separate them.
- **Against 3.3.0: no measurable difference either way.** On the same four CodeWikiBench repositories (README and `docs/` removed; DeepSeek V4.1 Flash; judges GLM 5.3 Flash and MiMo v2.6 Flash, 0–100), 4.0 minus 3.3.0 was +2.23 [−0.80, +5.60] averaged over the two judges (GLM +2.11, MiMo +2.34). 3.3.0 built its graph with Joern (marktext without a graph after the Joern graph failed there), and each side was generated once. With readers, 4.0 minus 3.3.0 on the 87 questions was +0.016 [−0.022, +0.057] (Mistral Large 4) and −0.005 [−0.043, +0.033] (Qwen 3.8 Flash).

The 4.0 readings do not support "better answers than CodeWiki", "no worse than CodeWiki" or "fewer reader tokens"; we claim none of them.

**3.0 and earlier.** Everything here was measured on this machine; the tables are in the task records of the 3.0 round and the older ones in [`evaluation/tree/results/`](evaluation/tree/results/).

- **The tree.** Both 3.0 runs above finished with no empty nodes and no duplicate page titles, each tree 2 layers deep with 6 groups at the top. Layer count is not a target: it follows from how many groups the model makes and stops at eight or fewer.
- **Finding the functions to change.** 10 real questions per repository ("where does X happen"), answerable with `cbe find`, `cbe query` and `cbe source`, asked in one clean session each for 2.3.0 and for 3.0.0.dev0 on the same model (the 3.0 session ran on the build before its last round of fixes). Hits: 3.0 found 25 of 29 expected functions on flask and 27 of 27 on tsdown; 2.3.0 found 23 of 29 and 25 of 27. The 3.0 answers also listed more related functions (45 vs 32, 43 vs 34), so they hit more and are less precise. Reading tokens: 3.0 used half on flask and 2.5 times as much on tsdown. The two repositories point in opposite directions, so **we cannot tell the two versions apart on either hits or tokens**. One measured cost of prose-only pages: one 3.0 answer guessed a wrong file path, which one `cbe find` would have corrected.
- **From 2.3.0, unchanged this round.** The 2.3.0 trees had no empty nodes on the three repositories measured then; sampled call-labelled edges matched the source; and 30 real commits per repository did not show that the program-built tree finds the code better than a plain directory listing except where directories are flat. Those readings, with their conditions, are in [evaluation/README.md](evaluation/README.md).

What we do not claim: that grouping by function lets an agent locate code better than a directory tree does, or that CBE improves an agent's answers. The measurements above do not show either.

## Code graph

Without a graph, CBE still works. With one, the reading batches follow calls and imports, the grouping tasks see how many links join two groups, and the page dependencies, `cbe query` (callers, callees, types, tests) and the list of users in `cbe stale` come from it. The tasks that explain code do not get it: each reads only its own source. `cbe graph build` writes the graph file that `--graph` takes. It picks the first backend it finds, in this order:

| Backend | What it is | How to get it | How CBE finds it |
|---|---|---|---|
| `codegraph` (default) | [colbymchenry/codegraph](https://github.com/colbymchenry/codegraph), MIT. A local code index with a Rust parsing kernel; CBE reads its SQLite database. Tested with 1.6.7. | `curl -fsSL https://raw.githubusercontent.com/colbymchenry/codegraph/main/install.sh \| sh` (macOS, Linux; bundles its own runtime), or `npm i -g @colbymchenry/codegraph`. CBE needs only the CLI: you do not need `codegraph install`, which wires it into coding agents. | `--codegraph-bin PATH`, then `CBE_CODEGRAPH_BIN`, then `codegraph` on `PATH`, then `~/.cache/cbe/tools/codegraph/bin/codegraph` |
| `cbm` | [DeusData/codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp), MIT. A single static binary. Tested with 0.13.0. | `curl -fsSL https://raw.githubusercontent.com/DeusData/codebase-memory-mcp/main/install.sh \| bash -s -- --skip-config` (installs to `~/.local/bin`; `--skip-config` keeps it from configuring your coding agents), or a release archive from its GitHub releases page. | `--cbm-bin PATH`, then `CBE_CBM_BIN`, then `codebase-memory-mcp` on `PATH`, then `~/.cache/cbe/tools/cbm/codebase-memory-mcp` |
| `ast` | Built into CBE: a small graph from the tree-sitter grammars CBE already installs. No download. | Nothing to install. | Always available |

`cbe graph setup --check` downloads nothing: it prints which backends it found, with versions, and exits 2 when neither codegraph nor cbm is found. `cbe graph build --backend codegraph` (or `cbm`, `ast`) asks for one backend and fails if it is missing; the default `auto` falls back down the list and records `fallback_backend_used` in the graph's diagnostics when it ends at `ast`; the build, and a plan with that graph, then print one warning line on stderr.

**More precise for Python, where pyright is installed.** pyright's language server resolves names by type and corrects the backend's edges. `cbe graph build` asks it by itself (`--overlay auto`) when it finds `pyright-langserver` and there are at most 100,000 names to ask about, and gives up after 180 seconds; when it does not run, one line on stderr says why and the backend's graph is written. `--overlay pyright` runs it whatever the size, `--no-overlay` turns it off. It is for Linux and macOS (tested on Linux), not for Windows, needs Node.js and `npm install -g pyright`, and reads the repository only. On flask, pint and tox, without their dependencies installed, codegraph 1.6.7 alone found 0.482 of 168 cross-file references marked by hand (precision 0.988); with the overlay (pyright 1.1.414) it was 0.970 (precision 1.000). One person marked them, in 48 sampled functions. Of the tests that reach each symbol, missed links went from 199 to 4 on tox, from 406 to 287 on pint and from 43 to 16 on flask; wrong ones from 111 to 10, from 59 to 61 and from 19 to 21. It took about 8 s and 1 s more for every thousand names. Whether explanations or answers get better with it was not measured ([details](docs/reference.md#pyright-for-python)).

What each backend gave on one small Python repository (`responses`, 4 source files; edges by kind):

| Backend | Calls | Imports | Contains | References | Extends | Build time |
|---|---:|---:|---:|---:|---:|---:|
| codegraph 1.6.7 | 531 | 11 | 329 | 52 | 3 | 1.3 s |
| codebase-memory-mcp 0.12.1 | 150 | 0 | 45 | 123 | 7 | 5.0 s |
| `ast` (built in) | 221 | 1 | 0 | 0 | 0 | 0.5 s |

The `ast` fallback links a call to a declaration of the same name in the repository, and an import by the module or path written in it (Python imports, JavaScript and TypeScript `from` and `require`, C and C++ `#include`); it has no containment, reference or inheritance edges. Use codegraph when you can.

Things to know:

- **codegraph writes into your repository.** It keeps its index in `.codegraph/` at the repository root (with its own `.gitignore`); `--full` deletes and rebuilds it. CBE runs it with telemetry off (`CODEGRAPH_TELEMETRY=0`, `DO_NOT_TRACK=1`) and with a reduced environment. codebase-memory-mcp keeps its index in `~/.cache/cbe/cbm-cache`, outside the repository.
- **Every edge is one the backend linked.** A call it could not link to a target in the repository is left out rather than marked unresolved, so a missing edge does not mean there is no call. None of the three backends exports control flow or data flow.
- **Languages.** `cbe languages` reports `call_graph: works` with backend `codegraph` only for the languages below that we have checked, and `untested` for the rest of codegraph's own language list. We have built codegraph graphs with no diagnostics on real repositories in Python, JavaScript, TypeScript, Go, Rust and C# (13 repositories), and on four C files of cJSON (the worked example in [docs/reference.md](docs/reference.md#worked-example-cjson-step-by-step)). C++, Java, Ruby, PHP, Kotlin, Swift and TSX we have not checked on a real repository with codegraph.

Source parsing and chunking work for every language whatever the graph backend. Tree-sitter grammars for 13 languages come with the default install and two extras. More on graph commands and options: [docs/reference.md](docs/reference.md#code-graph-backends). What code graphs are, which ones CBE uses and why: [docs/code-graphs.md](docs/code-graphs.md).

## Known limitations

- **We cannot show that the map makes answers better or saves reader tokens.** Against CodeWiki 2.0, RepoDoc and the source alone, 115 questions showed no difference in readers' answer scores, and one of two readers read 22% more input tokens with CBE than with CodeWiki 2.0 (see [How well it works](#how-well-it-works)). On CodeWikiBench CBE scored 3.8 points lower than CodeWiki 2.0 (2.65 with `--build-page`), mostly on building, packaging and installing. All CBE readings in this item are `explain-tests=on`, 0 test files skipped. Follow-up evaluations in 4.2.x confirmed these limits: on 45 large-repository localization tasks (django, matplotlib, logstash) with causal ancestor maps, results were inconclusive and did not show token savings; on 115 questions across 11 repositories with a 4k-token budget, held-out 85-question results were inconclusive while non-cached input tokens were 1.22x and median wall-clock time was +40.2% vs. source-only; on 8 repositories (64 questions, byte-identical unit explanations) comparing `w_dir=0` against default `w_dir=0.5`, results were 4 wins and 4 losses (held-out 5 repositories: −1.67 percentage points, inconclusive), so `w_dir=0.5` remains the default.
- **No human-reader study yet.** All evaluation readings above come from model readers; human readability and onboarding speed have not been measured with real developers.
- **Not tested.** Codex and dsh: only the installation of the skill. Devin: not tested end to end. Code graphs for C++, Java, Ruby, PHP, Kotlin, Swift and TSX: not checked systematically on real repositories.
- **The host path reads source twice.** Through a coding agent, the subagents read the source files themselves to write the detail, and CBE counts only its own prompts; the 1.61 and 1.51 above are API-path readings (`explain-tests=on`, 0 test files skipped, as for the 3.0 and 2.3.0 host runs here). The 3.0 host runs wrote no `source_read_tokens` for that reason. The host-side prompt total is the honest number there, and it halved against 2.3.0.
- **The effect of thinking off on explanation quality is not measured.** CBE writes detail at the lowest reasoning effort the host offers, with thinking off where the host allows it, and its layer and overview tasks get the host's low level. We have no A/B reading of detail quality with thinking on.
- **`cbe source` and `cbe query` read the working tree.** They print what the file says now, found again by parsing it; if the code changed since the run, the explanation can describe older code (`cbe stale` lists where). They need the repository on disk: a published example prints source only when you pass `--repo` with a checkout of that repository; `cbe query --docs-only` reads only the catalog.
- Graph edges come from codegraph, codebase-memory-mcp or a small built-in fallback, not from a compiler. Calls through dynamic dispatch, reflection or callbacks can be missing, and a call the backend could not link is left out, not marked.
- C and C++ files are not preprocessed. A header with many macros is cut into coarse chunks, and a macro can be taken for a function name.
- A model writes the explanations. `cbe host verify` passing shows that the structure and references are consistent. It does not show that an explanation is correct. Check explanations against the source (`cbe source`).
- `docs/BUILD.md` (`--build-page`) is written from documentation, which can be older than the code. The program checks that every cited file and line exists, not that the lines say what the point says, and CBE does not run the commands the page names.
- `--update` keeps an explanation when its symbols' source text is unchanged, even if code it calls changed; the groups above a changed unit are asked again, the explanations of unchanged callers are not.
- `cbe video` needs headless Chrome, the Kokoro-82M model and its voices file, and ffmpeg. The script is assembled from the map's text rather than rewritten, so its wording is only as good as the map's.

## Watch it explain Flask's code

https://github.com/user-attachments/assets/87b5b1c1-452e-48e0-af29-2e520391093a

<p align="center">Two minutes on Flask's own code, built from these explanations: one request from <code>wsgi_app</code> to the response, the two contexts and the <code>current_app</code>/<code>request</code> proxies, blueprints, configuration. Every line on screen is Flask's source at the lines the explanation cites (details in <a href="docs/videos.md">docs/videos.md</a>).</p>

## Examples and docs

- Online v4.2.2 examples (`codegraph 1.6.7`, interactive map + two-pane `cbe site` reader): [Flask map](https://zlxdengtianhei.github.io/codebase-explorer/?data=flask) / [Flask reader](https://zlxdengtianhei.github.io/codebase-explorer/reader/flask/) · [cJSON map](https://zlxdengtianhei.github.io/codebase-explorer/?data=cjson) / [cJSON reader](https://zlxdengtianhei.github.io/codebase-explorer/reader/cjson/).
- Frozen v2.2 regression archives in `examples/`: [flask](examples/flask/docs/INDEX.md), [cJSON](examples/cjson/), [fmt](examples/fmt/), [gson](examples/gson/), [ruby_llm](examples/ruby_llm/), [tsdown](examples/tsdown/), [polyglot](examples/polyglot/). Each example's README names the CBE commit that generated it. All were generated by earlier versions, with the Joern graph that 4.0 no longer uses, so their `RUN.md` and edge IDs (`cpg:...`) differ from a 4.0 run; `find` and `query` read them as before.
- [docs/reference.md](docs/reference.md): install options, languages, graph backends, `find`, `query`, `source`, named declaration coverage.
- [docs/running.md](docs/running.md): host-agent and API runs, the run directory, resume and verify, cost details, troubleshooting.
- [docs/videos.md](docs/videos.md): the films, and how `cbe video` makes one.
- [evaluation/README.md](evaluation/README.md) and [CHANGELOG.md](CHANGELOG.md).

## Development and license

```sh
uv sync --python 3.13 --group dev
uv run pytest -q
```

Tests that need a real analyzer need that analyzer configured. The product license is [MIT](LICENSE); external analyzers and grammar packages keep their own licenses.
