---
name: codebase-explorer
description: Read and query a repository's Codebase Explorer map, or generate one. A map is a source-grounded documentation set (INDEX, a module tree, pages with explanations and program-derived source ranges, and a symbol catalogue). Use it when a repository has a `.codebase-analysis/` directory or its AGENTS.md or CLAUDE.md names a map, to look up symbols and source with `cbe find`, `cbe query` and `cbe source`, and to check which pages are stale. To generate inside Claude Code, Codex, or another agent harness with subagents, the host agent runs `cbe host` and dispatches one subagent per reading task on the user's own subscription; with an OpenAI-compatible endpoint, run `cbe generate`. Also use it to resume an interrupted run or report a run's token usage and cost.
---

# Codebase Explorer

## When the repository already has a map

A map is a run directory that holds `docs/INDEX.md` and `catalog.json`: the one the repository's AGENTS.md or CLAUDE.md names, or else the newest directory under `.codebase-analysis/runs/`. `RUN` below is that directory; `find`, `query`, `source` and `stale` accept it relative to where you are.

1. Read `RUN/docs/INDEX.md`, then the page that fits the question.
2. Look up exact facts with `cbe find --run-dir RUN --term NAME`, `cbe query` and `cbe source` ([Read and query the result](#read-and-query-the-result)). Where an explanation and the source disagree, the source is right.
3. `cbe stale --repo . --run-dir RUN` lists the pages that describe code changed since the map was made (exit 3); for those, read the source. To bring the map up to date, plan with `--update RUN` ([Update a map](#update-a-map-after-the-code-changed)).

## Generate a map

The CLI does every deterministic step: it freezes one source snapshot (and checks an optional graph against it), builds the symbol inventory and reading batches, hands out tasks, checks each JSON result, and renders the pages and the catalogue. Models write in two stages only: one short detail per function, method and class (source is read once, and no task after the detail reads source again), then the module tree, grouped layer by layer from that detail alone (`layer_<n>_<k>` tasks, then one `overview` page). How many layers exist follows from the answers. A separate reviewer and rewriter exist but are off unless the user asks (`--review`). The program, never the model, writes the published line ranges and call edges.

Pick the path by where you run:

| You are | Use | Model work runs on |
|---|---|---|
| Claude Code, Codex, or another harness that can start subagents | `cbe host ...` (below) | your subagents, on the user's subscription |
| A shell or service that reaches an OpenAI-compatible endpoint, with no harness login | `cbe generate` (end of this file) | that endpoint, one tool-free request per task |

## Runtime

Use the absolute `cbe` command from the "Installed runtime" note if `cbe-install` added one above. Otherwise try `cbe --version`, then `"$(uv tool dir --bin)/cbe" --version`. If CBE is missing, ask the user before installing it.

The `cbe` CLI and this Skill are **one build**: the task protocol below exists only in a build that ships with this Skill. An older `cbe` will plan a different run and reject new flags, so install a build matching this Skill, not a remembered version number.

From a checkout, point `uv` at it so the CLI and this Skill come from the same commit:

```sh
uv tool install --python 3.13 /path/to/codebase-explorer
```

After installing, confirm `cbe --version` and that the newest surface is present, for example `cbe context --help` and `cbe graph capabilities --help`; a CLI without those commands predates this Skill.

## Host-driven generation

Build the code graph, if you want one, before you plan: a plan cannot take a graph later. Run `cbe graph build . --output /abs/path/graph.json`. It uses `codegraph` when it finds it (`CBE_CODEGRAPH_BIN`, `--codegraph-bin` or `PATH`), then `codebase-memory-mcp`, else a smaller built-in tree-sitter graph; `cbe graph setup --check` says which it found and downloads nothing. codegraph keeps its index in `.codegraph/` in the repository. Do not install a backend for the user unless they ask. Without a graph the run still completes and records that no graph was given.

1. **Plan.** From the repository root:

   ```sh
   cbe host plan . --jobs 4 --host claude-code   # or --host codex; add --review to also review
   cbe host plan . --graph /abs/path/graph.json                  # analyzed graph for the same source
   ```

   `.` is the repository root; the CLI turns it into an absolute path. `--run-dir`, `--repo`, and `--graph` need absolute paths. The command freezes `context.json` (the source snapshot), builds the symbol inventory and reading batches, and prints `run_dir`, `run_tag`, and the file, token, module, and task counts. `RUN` in the commands below is that `run_dir`, written out in full. Tell the user these counts before dispatching, and that the `tasks` count is only the planned tasks: each review finding queues one more repair task later, so the run can finish with more. `--review` is off by default; a bare `--review` samples one batch (the largest), and `--review all` reviews every batch (each finding queues one repair). Review and repair read source again, so they count against the read budget. `--jobs` caps concurrent subagents; keep it within the user's subscription capacity. `--graph` is optional: without it the run records the graph as not provided; with it, CBE rejects a graph whose `source_manifest` does not match the frozen source. `--build-page` is off by default; with it the plan also freezes the files that carry the build story, never source: the README, build manifests at the root and in sub-packages (`package.json`, `pyproject.toml`, `CMakeLists.txt`, `*.csproj`, `*.sln` and similar), packaging, bundler and container configuration, CI and release workflows, change and migration notes, and `docs/` (at most 48,000 tokens, or the number given). It queues one `build` task that writes `docs/BUILD.md`, how to install, build, test, package, release, integrate, configure and migrate, with every point citing the lines it comes from. On an existing run, `cbe generate . --run-dir RUN --resume --build-page --model MODEL` redoes only this page. Offer it when the user asks how to build or embed the project, or about versions; the plan prints `build_page_tokens`.

2. **Dispatch.** Run `cbe host next --run-dir RUN`. It leases every task it returns to you, including a re-ask of a task whose answer `submit` rejected. Start one fresh subagent for each returned task, re-asks included, whose whole prompt is the task's `dispatch_message`. Start detail subagents at the lowest reasoning effort the host offers, without thinking where the host allows that; the `layer_*` and `overview` tasks choose something, so give them the host's low level instead of the lowest. In Claude Code pass `effort: "low"` for both kinds (`low` is the lowest level; there is no `none` or `off`, and setting one is ignored with a warning) and leave the model at `sonnet` unless the user chose another. In Codex pass `reasoning_effort: "none"` for a detail task whose model offers it, or `"low"` otherwise and for every layer and overview task, together with `fork_turns: "none"`; without `fork_turns: "none"` Codex ignores the override. In OpenCode set the subagent's `variant` (`none` only if the model metadata lists it). On the API path a DeepSeek model writes detail in its non-thinking mode through the `thinking` switch, and its layer and overview tasks send `reasoning_effort: "low"` instead (CBE does this itself in `cbe generate`). `docs/running.md` has the per-host table with sources. Label it with the task's `description` (Claude Code) or `codex_task_name` (Codex), copied exactly; the label lets CBE find that subagent's exact usage later. Attempts at one task share its label, and `import-usage` adds them together. Start the subagents for one `next` batch concurrently. The host page says how you learn that a subagent has finished: in Claude Code its hand-back message starts your next turn, in Codex you wait with `wait_agent`. Do not poll the run directory or sleep in a loop while subagents run. The host-specific calls are in [claude-code.md](references/claude-code.md), [codex.md](references/codex.md) and [opencode.md](references/opencode.md).

3. **Submit.** When a subagent has finished, run `cbe host submit --run-dir RUN --task TASK` (only after the subagent has written its result file: a submit before that counts as one of the task's answers and sends the task back to the queue), adding the usage numbers the harness showed for that subagent when it shows any. Do not wait for usage that arrives later: a task submitted without usage still gets exact usage from `import-usage`. Submit every finished task before you call `next` again: `next` counts a task as running until `submit` settles it, and a free slot appears only then. The CLI reads the JSON file that the subagent wrote. Module and repair detail tasks allow 3 answers; other tasks allow 2. A detail answer names symbols by the short numbers in its instruction file. Every function, method and class gets a detail; CBE keeps every usable unit and re-asks with only the gaps (and only their source blocks): functions, methods or classes that no unit explains, and rejected units. After the last answer, symbols that are still unexplained are indexed without prose and flagged `unexplained` (STATUS, summary and RUN.md list them), and the task still completes. Other tasks go back to the queue with the exact error and a correction request; on their final invalid answer, usable content is normalized, accepted, and flagged, or the task is marked `failed`. If no answer of a detail task is a JSON object with a `units` list, the task fails and requires resume; the rest of the run continues.

   `submit` prints one JSON object and exits 0 whether it accepts or rejects, so read `accepted` first. With `accepted: true`, `normalized` and `flags` say whether CBE corrected the answer; a repeated submit of a finished task returns `already: true` and neither key. With `accepted: false` there is no `normalized` or `flags`: `error` holds the checker's message, `attempts` counts the answers so far, and `task_status` is `pending` (a re-ask is queued and `next` returns it) or `failed` (the attempts are used up; see step 4). Both outcomes also add a line to `RUN/progress.log`. The `error` text and that log line are enough to tell the user why an answer was rejected; do not open the instruction files for it. The re-asked subagent finds the same error in its own instruction file.

4. **Repeat** `next` and `submit` until `status` is `complete` or `partial`. Detail batches come first. Reviews, if asked for, may run as their batches finish; findings queue repairs. When all detail and review has settled, layer 1 grouping tasks appear (`layer_1_<k>`: functions into modules). Some candidate blocks are headed `keep N linked set(s) in one group`: the program linked those units in the source (a declaration and its implementation, a test and what it tests, or a header and its source), so keep each linked set in one group; the rest of that block can be split, merged or moved as the work needs. When every task of a layer is done, the next layer appears, and so on; a layer with at most eight groups is the top, and one `overview` task writes the whole-repository page. Every member must be in exactly one group: an answer that does not partition its members is asked again once, and when the last answer still leaves some out, the groups it did place are kept and the leftovers join their candidate group. Group size (2 to 12), a split linked set and a long summary are quality signals, not rejections: CBE keeps the answer and lists them in `summary.json`, so a re-ask never happens for them. Detail length works the same way: a long explanation is kept, never sent back. `docs/RUN.md` lists the layers and whether the run had a graph; without a graph the grouping blocks carry no call counts. An accepted repair or late detail batch makes the grouping again. Follow `next` for the current dependency order. CBE renders the docs when the overview arrives or when nothing more can run. With `partial`, every finished batch is rendered, the pending work is named in the notes of `docs/RUN.md`, and failed parts stay pending. Report the failed tasks and their errors to the user (the `failed` list in `next`, `submit`, and `status` output names each task with its last error); after the cause is fixed, `cbe host resume` gives them fresh attempts.

5. **Verify.** `cbe host verify --run-dir RUN` runs the deterministic structural and coverage checks: every task is done, the sources did not change, every file is in exactly one reading batch, every detail unit has exactly one primary owner, the module tree is single-rooted and acyclic, no tree node is empty (group sizes outside 2 to 12 are recorded as signals, not failures), every unit's published range is present and in bounds (and in a page), relative links resolve, the catalogue covers every file, symbol/unit queries resolve to their primary page (or explicitly explain an index-only disposition), and the published pages stay within the source-token budget on repositories of 20,000 tokens or more. These checks do not judge whether an explanation is true. Truth of the prose stays with the separate `review_*` task (one fresh subagent) and the final independent verification, so a run that reports `complete` with passing checks is structurally sound, not thereby semantically reviewed. Report any failed check and say which of the three states applies: run finished, structure valid, semantic review done.

6. **Point later agents at the map.** When the checks pass, the `verify` output's `agents_md.lines` are three lines with repository-relative paths. Ask the user once whether you should add them to the repository's AGENTS.md or CLAUDE.md. Yes: later sessions in this repository read the map before they search the code. No: the map is used only when someone asks for this skill.

Rules for the host agent:
- Do not read the instruction files or the source yourself, and do not write or edit result JSON. The subagent does that work; the CLI checks it. This keeps your own context and cost small.
- Do not run more than `--jobs` subagents at once. `next` never hands out more.
- Never mark a task done by hand. Only `submit` accepts work.

## Progress and resume

The run records where it is while it runs: `RUN/progress.log` (one line per claim, acceptance, re-ask, normalization, failure, retry, and render, with timings), `RUN/STATUS.md` (every task's state, attempts, seconds, and output path), and `RUN/host/state.json`. `cbe host status` prints the same table. Any host can continue from these records: `cbe host resume --run-dir RUN` (or `--repo /abs/path/to/repo`, which picks the repository's latest run) accepts results that subagents finished writing before an interruption, returns lost leases to the queue, gives failed tasks fresh attempts (`--keep-failed` skips that), and prints the next action. Then continue at step 2. If it reports changed sources, `cbe stale --run-dir RUN` lists the affected units and pages; update the map as below.

## Test code

Test code is indexed, not explained: `find` and `source` reach it, no page holds it, and `cbe query` lists the tests that reach a symbol as `tested_by:` lines. `host plan` prints how many test files it left out (`tests_skipped`) and writes the list, `RUN/docs/SKIPPED_TESTS.md`; tell the user both before you dispatch the first task. When the user wants the tests explained too, or a file in that list is not a test, add `--explain-tests` to `host plan` or `generate`. Skipping is a convenience default: for a comparison with a tool that explains test code, use `--explain-tests` and report which mode every number is from.

## Update a map after the code changed

Plan a new run from the earlier one: `cbe host plan . --jobs 4 --host claude-code --update RUN` (the API path takes the same `--update RUN` on `cbe generate`). The plan keeps every detail whose symbols have the same source text (symbol IDs carry no byte offset, so lines added above a function do not count as a change) and the earlier grouping layers and overview. `plan` prints an `update` object: `units_kept` of `units_before`, `modules_done` (reading batches that need no subagent), `modules_gap_only` (batches that ask only for changed or new symbols, with only their source) and `layer_tasks_kept`. Then run steps 2 to 6 as usual: `next` hands out only that work, and once the detail settles it asks again only about the groups that hold a changed unit, then about a parent only when a child's text changed. Kept units and untouched groups keep their text word for word, and every group keeps its page address. Pages are packed again at render time, so a small group can still move to another page; say so rather than promising unchanged pages. A run with nothing changed needs no subagent at all: the first `next` renders the same pages. Tell the user how much was kept, from the `update` object.

## Cost and usage

Report cost after every run. The rule: **use the harness's exact numbers when it records them; otherwise estimate, and say clearly that it is an estimate.**

1. Run `cbe host import-usage --run-dir RUN --harness claude-code` (or `codex`). It reads the per-subagent usage that the harness already wrote to disk.
2. Run `cbe host cost --run-dir RUN`. Rows with imported usage are `exact` and are priced by the model recorded in their transcript; the rest are `estimate`, computed from instruction, source, and result sizes. Add `--model MODEL` (for example `claude-sonnet-5-5`) only when `import-usage` listed `tasks_without_exact_usage`: it prices those estimated rows, which otherwise show `null` dollars. Token certainty and pricing are separate: unknown model prices produce `null` dollar values in JSON and `unknown` in the report. Supply current rates with `--price INPUT,OUTPUT,CACHE_WRITE,CACHE_READ` when needed; CBE does not silently substitute a comparison price. It writes `host/COST.md` and `host/cost.json`.
3. Tell the user: the number of subagent runs, the wall time (from the `plan` line to the last `render` line in `RUN/progress.log`), the token totals and whether they are exact or estimated, and the API-list-price equivalent. Say that the dollar figure is not a bill: a subscription spends plan quota. Your own orchestration turns are not included. The harness shows their total with a command that only the user can type (`/usage` in Claude Code, `/status` in Codex); ask the user to run it if they want that total.

## Read and query the result

`INDEX.md` gives the overview, the module tree with one responsibility line per node, and the three lookup commands (once). Pages hold prose only: the program cuts them by a 2,500-token budget at render time, so one page may print several groups as sections, each with its responsibility, its summary, the children the page does not print (one sentence each) and each function's detail under its name; a node that is a section of a larger page has no page file of its own, so find it by its heading or with `cbe query --id`. Signatures, source links, anchors and relation rows are not printed; `DEPENDENCIES.md` and `catalog.json` carry the call-edge structure, and `RUN.md` records graph coverage, the read budget and how the run was made.

Find an ID, then retrieve its complete explanation and evidence:

```sh
cbe find --run-dir RUN --term SEARCH_TERM
cbe query --run-dir RUN --id ID
cbe query --run-dir RUN --id ID --json
cbe query --run-dir RUN --id ID --docs-only
cbe query --run-dir RUN --id ID --edges all --json
cbe source --run-dir RUN --id ID --context 2
```

`ID` can be a unit ID, inventory symbol ID, or file path. `query` returns explanation text, full signatures, all source ranges, folded members, relation evidence, and incoming and outgoing call/import edges with their original statuses. Use `--edges all` (or a list such as `--edges call,import`) to expand the original outgoing edges from the frozen graph. The current graph backends export no CFG or dataflow; maps made by CBE 3.x can still hold them, counted in `internal_edge_counts`. `query` also prints the unit's live source slice and checks the constants and defaults its explanation names against it; `--docs-only` skips the source. Use `--json` for the machine-readable object. A grouped symbol retains its own source range; take `unit_id` from `query --json` and query that ID for the owning unit and all its ranges. A file query lists its symbols and associated units. An index-only symbol returns its recorded reason instead of invented prose.

Two optional lookups: `cbe ask --run-dir RUN WORDS` prints the few places most likely to answer a question, with their numbered code, in one call; `cbe ask --list` lists the matches instead, name and ID hits first, matches every word of a term no entry holds whole, and ends with the likely answer places. Plain `find` is unchanged.

`source` prints numbered code from the working tree as it is now: the repository recorded in the run, or `--repo PATH`. It parses the file again to find the symbol, so moved lines are followed, and it never falls back to the frozen copy: when the file cannot be read it says so and prints nothing. `--context N` adds N surrounding lines. If the code changed after the map was made, the explanation can describe older code; `cbe stale` lists where. A published example prints source only with `--repo` pointing at a checkout of that repository. Graph evidence describes static analysis; it does not prove runtime behavior.

## Script-driven generation (OpenAI-compatible API)

```sh
cbe generate . --model gpt-oss-120b \
  --base-url https://api.example.com/v1 --api-key-env MY_API_KEY
```

`cbe generate` speaks the OpenAI-compatible `POST {base-url}/chat/completions` shape. For a DeepSeek model, detail tasks run with thinking disabled: CBE sends `thinking: {"type": "disabled"}` and no `reasoning_effort`, because a detail is written from source. The `layer_*` and `overview` tasks decide the tree and the whole page, so they send `reasoning_effort: "low"` and no `thinking` switch instead (DeepSeek has no `none` effort level; its levels are `low`, `high` and `max`). `--effort` sets `reasoning_effort` for models that accept one. The API key comes from the named environment variable (default `OPENAI_API_KEY`) or a standard config file, never from a flag, and CBE never writes it to the run log or any durable artifact. The command runs every completion itself on the same run state as `cbe host`, prints `run_dir`, `index`, status, token totals, and elapsed time, and records each physical call in `calls.csv`. It exits 0 when complete and 3 when the docs are rendered with pending parts; continue with `cbe generate . --resume`. Review is off by default: a bare `--review` samples one batch and `--review all` reviews every batch. `summary.json` records the read budget (`read_tokens`, `source_read_tokens`, `read_ratio`, plus the provider's own `provider_read_tokens` as a second reading and the output tokens per task kind) and the page-token ratio.

