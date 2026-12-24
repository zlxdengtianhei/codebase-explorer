# Running a generation: host agent, API, run directory, resume, cost, troubleshooting

This page holds the run-level detail that the [README](../README.md) leaves out. Command and graph details are in [reference.md](reference.md). Sections:

- [Generate through a host agent](#generate-through-a-host-agent)
- [Use the generated docs from an agent](#use-the-generated-docs-from-an-agent)
- [Generate through an API](#generate-through-an-api)
- [What a run costs: the earlier table](#what-a-run-costs-the-earlier-table)
- [Read, resume, and verify](#read-resume-and-verify)
- [Known limitations and troubleshooting](#known-limitations-and-troubleshooting)

## Generate through a host agent

Install the bundled skill in the project where the agent will run:

```sh
cbe-install install --host claude-code   # or --host codex
```

`--host` also accepts `opencode`, `pi` and `dsh`, and `all`. Three paths have been run end to end. Claude Code: first on a small C repository (Claude Code 2.1.301 with Sonnet subagents), then on flask's `src/` (24 files, about 75k tokens) with headless `claude -p` and Sonnet (CBE 2.3.0; the 3.0 task kinds differ): 8 subagent tasks (4 explanation batches, 1 sampled review, 2 tree-naming tasks, 1 overview), every one accepted on the first answer, 293 seconds of wall clock, and `cbe host verify` passed all 15 checks. Token usage was not collected for that run. OpenCode: once, on the 22-file sample repository in `examples/polyglot/source` (1,708 tokens), with headless `opencode run` (OpenCode 1.19.2) and a free GLM-5.3-flash model: 9 subagent tasks, every one accepted on the first answer, 495 seconds, `cbe host verify` passed all 15 checks; no larger repository was tried and usage was not collected. With headless OpenCode, keep `--run-dir` inside the project directory: OpenCode rejects access to directories outside the project when nobody can answer its permission prompt, and the subagents then cannot read their task files. Pi: once, on the same 22-file sample repository, with headless `pi -p --approve` (Pi 1.3.0; a project-level skill loads only with `--approve`) and a GLM model: 10 tasks (5 explanation batches, 1 sampled review, 1 repair, 2 tree-naming tasks, 1 overview), every one accepted on the first answer, 467 seconds, `cbe host verify` passed all 15 checks; usage was not collected. Pi has no subagents of its own: in that run a dispatch skill installed on our machine handed each task to a separate Pi session. On a Pi install without such a skill the main session has to write the answers itself; that case was not tried. No larger repository was tried. The Codex and dsh installs put the skill in place; we have not run them end to end.

For Claude Code this installs two things: the skill in `.claude/skills/` and the `cbe-writer` subagent in `.claude/agents/` (Read and Write tools only, so the subagents that write results cannot run shell commands). `--scope user` installs both under `~/.claude/`. `cbe-install` never overwrites a skill or agent file that it did not install, and `cbe-install uninstall` removes what it installed.

For Codex the skill goes to `.agents/skills/codebase-explorer/` in the project, or to `~/.agents/skills/` with `--scope user`. Codex finds skills in `.agents/skills` from the working directory up to the repository root and in `~/.agents/skills`. Invoke it with `$codebase-explorer`, or let Codex select it. No subagent file is installed for Codex.

Both installs write the absolute path of the Python that runs CBE into the installed `SKILL.md`, so the agent does not need `cbe` on `PATH`. Run `cbe-install upgrade` after you move or reinstall the tool environment. `cbe-install doctor --host claude-code` (or `--host codex`) checks an install. In a scratch project:

```text
$ cbe-install install --host claude-code
installed /path/to/project/.claude/skills/codebase-explorer
installed /path/to/project/.claude/agents/cbe-writer.md
runtime cbe: /path/to/tool-environment/bin/python -m cbe
$ cbe-install install --host codex
installed /path/to/project/.agents/skills/codebase-explorer
runtime cbe: /path/to/tool-environment/bin/python -m cbe
```

Then ask the agent in that project, for example: "Use the codebase-explorer skill to generate documentation for this repository." The agent tells you the planned file, token, module and task counts, dispatches one subagent per task, and reports usage and cost at the end. The Claude Code path has run end to end (see above). The Codex instructions have not been run end to end.

The host uses its existing subagent facility and subscription. It drives the CLI's durable task loop:

```sh
cbe graph build /absolute/path/to/repo --output /absolute/path/to/graph.json   # optional
cbe host plan /absolute/path/to/repo --graph /absolute/path/to/graph.json \
  --run-dir /absolute/path/to/run --review sample --jobs 4 --host claude-code
cbe host next --run-dir /absolute/path/to/run
# Dispatch the returned task instructions to a subagent, then submit its JSON result.
cbe host submit --run-dir /absolute/path/to/run --task TASK
cbe host verify --run-dir /absolute/path/to/run
```

The skill describes the complete loop and the result contracts. `host plan` accepts `.` or any path for the repository; `--run-dir`, `--repo`, and `--graph` need absolute paths. The skill's commands avoid quoted shell variables, because Claude Code asks for confirmation before it runs a command with quoted text it cannot check, even when `cbe` is on the allow list. The `tasks` count that `plan` prints covers the planned tasks only; each review finding adds one repair task later. `next` leases every task it returns, including the re-ask of a rejected task, so each one needs a subagent; attempts at one task share a label and their usage adds up. `submit` prints one JSON object and exits 0 whether it accepts or rejects: `accepted: true` carries `normalized` and `flags`, and `accepted: false` carries `error`, `attempts`, and `task_status` (`pending` for a queued re-ask, `failed` when the attempts are used up). `progress.log` records both.

Detail authors receive their assigned frozen source chunks, and nothing else from the graph: the source is read once, and a call edge never comes from a model prompt. Every function, method and class gets a detail sized to what the unit does: a getter or a one-line predicate gets one phrase, and an orchestrator states its steps and conditions; the first sentence says what it does and what it returns or changes, and only a unit whose own source branches (an if/elif/else or except case, a match arm, a conditional expression, a default value) or has a caller prerequisite adds the one or two conditions that matter most, as "when X, it does Y". Length is a signal, not a limit: about 60 tokens for a unit whose source shows no branch and 100 for one that does (the program counts the branch with a per-language pattern table, `checks.BRANCH_PATTERNS`; a language it has no pattern for gets 100). A longer explanation is kept as written and counted; it is never sent back and never cut, because a second subagent round costs a cold start and the shorter rewrite drops the conditions and steps readers ask about. The whole map stays bounded by the page-token check in `verify`. A re-ask sends only the missing symbols and only their own source blocks; a run stops asking once the embedded source would pass 1.5 times the source (repositories of 20,000 tokens or more), and the rest is listed as unexplained. `summary.json` records `read_tokens`, `source_read_tokens`, `read_ratio` and `source_read_ratio`, with a breakdown by task kind, and `explain_length` with how many explanations are longer than the length signal (`over_signal`); `RUN.md` prints the same reading.

The model also builds the module tree, from the detail alone: `layer_1_<k>` tasks group the units into modules, the next layer groups those modules, and so on. How many layers exist follows from the answers; a layer with at most eight groups is the top, and one `overview` task writes the whole-repository page. The first layer's chunks hold about 12,000 tokens of detail and at most about 120 members, and the task says how many groups to expect (about one per eight members). Before the chunks are cut, the program merges the units that must be grouped together: a type declared in a type-only file (`.d.ts`) and the class, function or method of the same name in the code file that implements it; a unit in a test file and the unit of the same name in the file the test file is named after, or the unit a run's graph shows it calling (a test file whose name is only a generic stem, such as `__init__`, `index` or `main`, is paired by the graph and not by the name, and the test pairing needs a symbol name on at least one side); and a unit declared in `x.h` with the unit of the same name defined in `x.c` (`.hpp` / `.cpp` too). The rules read names and paths only, so they need no model call and no graph, and the same repository gives the same pairs. A set that fits one group is marked in its candidate block ("keep N linked set(s) in one group"); an answer that splits it is kept and the split is recorded as a quality signal. A set above twelve members does not fit one page, so its units are handed to one task but the answer is not checked. The program's `skeleton` grouping is only a hint shown to a layer task, with call counts when the run has a graph. Each layer answer is checked by the program. Every member in exactly one group, and a title, responsibility line and summary for each group, are required: an answer without them is asked again once, and on the last answer the groups it placed are kept and the leftovers join their candidate group. Group size (2 to 12), a split linked set and summary length (150 tokens at the leaves, 300 above them, 500 for the overview) are quality signals: the answer is kept as the model wrote it and each deviation is listed in `summary.json` (`quality_signals`). A group that holds a single lower group is not published as its own level: the lower group takes its place.
An answer that does not partition its members is asked once more; when the last answer still leaves members out, its groups are kept and the leftovers join the group that holds their candidate group, and that group's line names them; a chunk with no such home falls back to the program's candidate grouping, marked with a `note`. `RUN.md` lists the layers, every cut and merge the program made with its count, and whether the run had a graph; without a graph the layer blocks carry no call counts, so the group-internal call note and the shared-utility hint do not apply. A repair or a late reading batch changes the detail, so the layers and the overview are made again.

The dependency view labels pairs as **graph-confirmed** (tree and resolved call/import edges) or **graph-only** (graph only). Graph-confirmed counts edges between subtrees; graph-only counts direct node owners. **Containment** rows show resolved edges between ancestor direct units and a descendant subtree as `→ N / ← M`, relative to the listed pair. **Within containment** rows list direct owner pairs separately. Both containment categories stay out of Mermaid and the two dependency totals. Graph-only and within containment each keep their own top 40 pairs by edge count and report their own omitted count. `summary.json` records the full within containment count in `within_containment`. Program labels and navigation use English; model prose keeps its original language.

`--graph` is optional. Without it the context explicitly records that no analyzed graph was supplied, and no call or import edges are published. `--review` turns on a separate reviewer of explanation batches; it is off by default. A bare `--review` samples `sample`: it checks the batch with the most source tokens and, if that batch has any finding, queues a review of every other batch in the same run; `--review all` checks every batch. Review and repair read source again, so they count against the read budget. Findings go back for one rewrite. Where batches have many errors the rewrites cost more than the reading: on six examples whose sample had findings, reviewing every batch and rewriting the flagged ones added 51–176% to the run's input tokens and made its output tokens 4 to 10 times as large, because a flagged batch is written again in full. The `Review:` line in `RUN.md` and `semantic_review` in `summary.json` say which batches were read, what was found, and whether a sample was escalated. Operational completion, structural validity, and semantic review are separate results. A rewrite after review, like any new run, can regroup the map: pages and their names may change. Symbol IDs (`cbe find`, `cbe query`) depend only on the source, so link to code by ID, not by page name.

### Subagent effort: how low each host can go, and whether thinking can be off

Detail writing, grouping and the overview are short jobs, so the skill starts each subagent at
the lowest effort its host offers. Two of them decide something, though: the layer tasks choose
which members belong together and the overview says what the whole repository is. They keep the
host's low level on purpose, while detail writing (a batch of facts read from source) gets
the lowest setting, thinking off where the host allows it. "Lowest" and "off" are not the same
thing, and the four hosts differ. The table gives what each host documents and what was checked
locally on 2026-11-19 (versions: claude 2.1.326, codex-cli 0.162.0-alpha.17.2, opencode 2.3.0,
pi 1.5.2). The local checks read the CLIs' own help and configuration; they did not measure
answer quality.

| Host or API | Can a subagent set its own effort? | Lowest level | Can thinking be off? | How |
|---|---|---|---|---|
| Claude Code | yes, effort only | `low` | No, not for a subagent: there is no per-subagent thinking switch, and `none`/`off` is not a value (`claude --effort none` warns and keeps the default). On Opus 5.5, Sonnet 5.5, Haiku 5.5 and the Fable models thinking cannot be turned off at all. | `effort: "low"` in the subagent file, or the Agent call's `effort`; `/tasks` shows the level |
| Codex CLI | yes, only with `fork_turns: "none"` | depends on the model | depends on the model: GPT models have no `none`; some DeepSeek, GLM and Qwen entries do | `spawn_agent` with `reasoning_effort` plus `model`; a full-history fork ignores both |
| OpenCode | yes, as a model variant | depends on the model metadata (`none` or `low`) | yes, when the metadata has a `none` variant, or one is added with `capabilities.reasoning.toggle` | agent `variant`, or `model: provider/id#none`; `opencode run --model ...#none` |
| Pi | no built-in subagents; the example extension takes `model` | `off` | yes | `--thinking off`, or `model: provider/id:off` in the subagent file |
| DeepSeek API (V4) | every request | `low` (as an effort level) | yes, through a switch: `thinking: {"type": "disabled"}` (Anthropic shape: `reasoning.effort: "none"`) | request body; with an OpenAI SDK, `thinking` goes in `extra_body` |

DeepSeek's effort levels are `low`, `high` and `max`; it has no `none`. CBE writes detail with
`thinking: {"type": "disabled"}` and no `reasoning_effort`, because a detail is read from
source and thinking only adds output tokens. The two judgement tasks (`layer_*`, `overview`)
get `reasoning_effort: "low"` and no `thinking` switch, so DeepSeek may think a little where
the choice of groups and the shape of the whole page matter. These are defaults: an effort the
user chose wins on every task. `--effort` sets `reasoning_effort` for models that accept one, on
every task, over a `reasoning_effort` in the `--config` file. An explicit `reasoning_effort`
(from `--effort` or `--config`) replaces the built-in thinking switch, so a DeepSeek detail task
sends that effort and no `thinking`, unless the `--config` file sets `thinking` itself; then both
are sent as given. A `thinking` set in `--config` is sent as given on every task, and the
judgement tasks then add no `reasoning_effort: "low"`.

Whether the explanations get worse without thinking was not measured. A run that answers this
needs the same repository and model twice, once with the switch on and once off, compared on the
review findings and the 10 locating questions of the evaluation, not on token counts alone.

Sources (read 2026-11-19): <https://docs.claude.com/en/docs/claude-code/sub-agents>
(`effort` field, "There is no per-subagent thinking setting"),
<https://docs.claude.com/en/docs/claude-code/model-config> (levels per model, where thinking
cannot be turned off), <https://developers.openai.com/codex/config-reference> and
<https://developers.openai.com/codex/agent-configuration/subagents> (`reasoning_effort`,
`fork_turns`, `agents.default_subagent_reasoning_effort`), <https://opencode.ai/docs/models> and
<https://opencode.ai/docs/agents> (variants, `capabilities.reasoning.toggle`), the Pi package's
`docs/models.md` and `examples/extensions/subagent` (`--thinking off`, `:off` suffix),
<https://api-docs.deepseek.com/guides/thinking_mode> (thinking switch and effort mapping) and
<https://api-docs.deepseek.com/quick_start/pricing> (the two current model names).

## Use the generated docs from an agent

Having the commands is not enough: in the evaluation, the agent that had CBE's documents and commands issued `find`/`query` in only 7 of 48 flask questions, executed them in 2 of 48 pytest questions, and ran them in 9 of 40 curl questions ([Q-A: flask](../evaluation/README.md#q-a-flask-e2), [Q-A: pytest](../evaluation/README.md#q-a-pytest-e3), [Q-A: curl](../evaluation/README.md#q-a-curl-e5)). So an agent should be told, when it enters the repository, that the map exists and in which order to use it.

When `cbe host verify` passes, its output carries `agents_md.lines`: three lines with paths relative to the repository root. `cbe-install install` prints the same three lines in a generic form. Put them into the repository's `AGENTS.md` or `CLAUDE.md`; the skill asks the user once whether to do that. For a run in the default place they read:

```text
This repository has a Codebase Explorer map in `.codebase-analysis/runs/RUN_NAME` (if it is gone, the newest directory under `.codebase-analysis/runs/`). Before you search the code, read its `docs/INDEX.md`, then the page that fits the task.
Get exact facts with `cbe find --run-dir .codebase-analysis/runs/RUN_NAME NAME`, then `cbe query` and `cbe source` with the same `--run-dir`. Where an explanation and the source disagree, the source is right.
`cbe stale --repo . --run-dir .codebase-analysis/runs/RUN_NAME` lists the pages that describe code changed after the map was made; for those, read the source.
```

What this was checked on (2026-11-13): a flask checkout at the commit of the published example, with that example's map under `.codebase-analysis/runs/` and only these three lines in `CLAUDE.md`. Three fresh headless Claude Code sessions (Sonnet; no user settings, user skills or MCP servers) were asked where Flask turns a view's return value into a response. In all three the first tool call read `docs/INDEX.md` and the second ran `cbe find`; all three named `Flask.make_response` and `Flask.finalize_request` with correct lines. This shows that the lines lead an agent to the map. It does not show that answers get better than without a map.

A run directory's name changes with every generation, so the lines name a fallback; replace them after you generate again.

## Generate through an API

Use any configured OpenAI-compatible chat-completions endpoint:

```sh
# Supply the credential through the named environment variable using your normal secret setup.
cbe generate /absolute/path/to/repo \
  --base-url https://your-endpoint.example/v1 --api-key-env CBE_API_KEY \
  --model your-model-id --graph /absolute/path/to/graph.json \
  --run-dir /absolute/path/to/run --review sample
```

`--config /absolute/path/to/config.json` provides host configuration. API credentials stay in environment variables or the supported credential-file reference. If no credential is configured, CBE omits the Authorization header for endpoints that allow unauthenticated requests. Do not put credentials in a URL. The API client records returned usage and preserves unknown values when usage is absent. Failed completions retain a bounded, redacted provider response, available usage, and finish reason before text extraction; truncation is explicit. A response with only reasoning and no answer remains a failed attempt. Reported token counts are transport/accounting evidence; they do not prove that a model understood the code.

For the model `glm-5.3-flash` (under any gateway prefix, for example `zai/glm-5.3-flash` or `group/glm-5.3-flash`) selects resource defaults from
`cbe/model_settings.py`: 1,800 seconds per call, `output_max_tokens: 49152` (including
reasoning), `reasoning_effort: "low"`, JSON object response mode, and reading-batch target/max of
8,000/10,000 source tokens. A file over the batch maximum is read in parts
(see the batch maximum below), one reading batch per part. Other API model
IDs retain 420 seconds, no explicit output/reasoning limit, and the original
20,000/25,000 batch sizes.

Set API resource values with `--config`; explicit `--timeout` takes precedence
over the config, which takes precedence over model defaults. For example:

```json
{
  "timeout": 1800,
  "output_max_tokens": 60000,
  "reasoning_effort": "low",
  "response_format": {"type": "json_object"},
  "batch_target_tokens": 8000,
  "batch_max_tokens": 10000
}
```

### API configuration keys

The settings that CBE ships (the table above, for `zai/glm-5.3-flash`) apply only when the `--model` value is exactly that name. A DeepSeek model (any name that contains `deepseek`) writes detail in CBE's non-thinking mode: `thinking: {"type": "disabled"}` and no `reasoning_effort`. Its `layer_*` and `overview` tasks send `reasoning_effort: "low"` instead and no `thinking` switch, because they decide the tree and the whole page. For any other model name, CBE sends no `reasoning_effort`, `thinking`, `response_format` or `output_max_tokens`, uses a 420-second timeout and the 20,000/25,000 batch sizes, and you set what the model needs with `--config`. The file is one JSON object. Any key outside this list is refused with exit code 2. `cbe generate --help` lists eight of these keys (`timeout` through `price_per_million`); the code accepts the others too.

| Key | Meaning | Default for an unknown model name |
|---|---|---|
| `timeout` | Seconds per call (`--timeout` overrides it) | 420 |
| `output_max_tokens` | Cap on output tokens, sent as the provider's `max_tokens`; counts reasoning tokens on most providers | not sent |
| `reasoning_effort` | Sent as given, for example `"low"`; DeepSeek has no `"none"` level (see below) | not sent |
| `thinking` | Sent as given in the request body, for example `{"type": "disabled"}`; this is the switch DeepSeek documents, and on an SDK it belongs in `extra_body` | not sent (DeepSeek detail tasks: `{"type": "disabled"}`; its layer and overview tasks send `reasoning_effort: "low"` instead) |
| `response_format` | Sent as given, for example `{"type": "json_object"}` | not sent |
| `batch_target_tokens` | Target source tokens per reading batch; must not exceed `batch_max_tokens` | 20,000 |
| `batch_max_tokens` | Cap on source tokens per reading batch; a file over it is read in parts that each fit (source plus a fixed one-line note) and no unit is split across two parts unless it alone is over the cap (its pieces are then units of their own, named `<name> (part k of N)`, each pointing to the whole in `piece_of`, and one more task writes the whole unit's explanation from them) | 25,000 |
| `price_per_million` | `[INPUT, OUTPUT, CACHE]` in USD per million tokens; without it the cost is `null` | not set |
| `build_page` | `true` (the default budget, 48,000 tokens) or a positive token budget: write `docs/BUILD.md`, as `--build-page` does | off |
| `top_p` | Sent as given when present | not sent |
| `temperature` | Sent with every request | 0 |
| `base_url`, `api_key_env`, `api_key_file`, `extra_headers` | Endpoint and credential settings; the flags `--base-url` and `--api-key-env` set the first two | OpenAI's URL, `OPENAI_API_KEY` |

The endpoint must support the configured request fields. Batch limits apply to
new plans; `--resume` keeps the frozen batches. A response ending with `length`
(or `max_tokens`/`max_output_tokens`) fails with `output_limit`, even if its JSON
parses. Module and repair detail tasks allow 3 answers; other tasks allow 2.
A detail answer is decoded unit by unit and a re-ask lists only what is missing
(see the answer rules below); for the other tasks each rejection includes the
error, and on the final invalid answer the driver normalizes usable content.
Truncated attempts cannot be accepted by final normalization. HTTP 429, 502, 503 and 504
are waited out inside the call (the server's `Retry-After`, else 5 s doubling to
120 s, at most 6 repeats): they use no answer attempt and each shows as a
`rate_limited` row in `calls.csv`. A call that is still refused goes back to the
queue and the run pauses 60 s; the run stops with `provider_limit` only after 3
such calls in a row with no response in between. Increase
`output_max_tokens` caps API output (sent as the provider's `max_tokens` field);
`batch_max_tokens` caps source input per reading batch.
CLI help reads the model defaults table directly.

API config is parsed and validated before planning or sending model requests.
Malformed JSON or invalid resource settings exit 2 without a generated summary.
Timeout and token limits must be positive integers (numeric strings and zero are
rejected); prices must be three finite nonnegative numbers. An explicit batch
target must not exceed its maximum. For models without a default batch target,
setting only `batch_max_tokens` lowers the fallback target to that maximum when
necessary; unspecified limits use the constants from `batching`.

Timeouts and provider failures remain visible as their own errors. Only a
source-bearing response whose reported input is too small is marked
`source_not_delivered`. The rejected answer is not published; the status names
failed tasks and suggests fixing the cause, then using `--resume`.

API `summary.json` sums observed input/output tokens, including returned failed
calls. Missing-call counters and `usage_complete: false` identify an incomplete
sum; absent usage is never estimated. Cache totals remain unknown when any
cache counter is missing, with the known portion in `observed_cache_tokens`.
API price is unknown (`priced_usd: null`) unless config supplies
`"price_per_million": [INPUT, OUTPUT, CACHE]` in USD per million tokens; missing
usage still prevents pricing. The raw API record includes `actual_model` from
the provider response so gateway fallback can be distinguished from the
requested model.

Choose a model that your own account can use. CBE does not promise that a provider, model, or subscription is free.

## What a run costs: the earlier table

This table was measured before the answer-format and module-tree changes of 2.2.0: the `Generation runs` rows of the evaluation ran at CBE commits `9c6499e` and `a87674d`, when the model also built the module tree. The current cost readings are in the README, section "What it costs". Every row is `explain-tests=on`, 0 test files skipped: those versions explained test code too. The table stays here because it covers repositories up to 1.7 million tokens, and the current readings cover one repository (flask). Do not compare the two directly.

The rows below are copied from the [Generation runs](../evaluation/README.md#generation-runs) table of the evaluation. All runs used `zai/glm-5.3-flash` through the Magpie gateway. `cost_usd` comes from the gateway's own price table, not from a provider's public price list; re-price with a dated public price list before you compare it with other reports. Request and token counts do not depend on prices.

| Repository | Source tokens (o200k) | Gateway requests | `cost_usd` (gateway price table) | First pass complete | Resumes |
|---|---:|---:|---:|---|---:|
| cJSON (4 files) | 34,364 | 13 | 0.084977 | yes | 0 |
| flask | 125,125 | 33 | 0.250453 | yes | 0 |
| svelte r1 / r2 / r3 | 531,705 | 128 / 136 / 144 | 0.828273 / 0.843545 / 1.018638 | no / no / no | 1 / 1 / 1 |
| pytest | 752,827 | 194 | 1.660272 | no | 2 |
| curl | 1,741,311 | 341 (1 HTTP 429) | 2.116713 | no (stopped by HTTP 429) | 2 |

Read the table with these conditions:

- One model, with CBE's defaults for that exact model ID (see above). With another model the counts and costs may differ.
- The figures include the resumes. Most incomplete first passes came from malformed module answers: `schema_error` in 46 / 52 / 57 of 128 / 136 / 144 calls on svelte, 78 of 194 on pytest, and 112 of 341 on curl. The resumes used the same settings, with no code change and no manual repair.
- flask ran at CBE commit `9c6499e`; the other rows at `a87674d`.
- Building the graph makes no model calls and is not in these figures.
- Wall clock was recorded only, on a heavily loaded machine through a shared gateway. For example, the three svelte runs took 2.32, 2.69 and 3.18 hours ([Q-C](../evaluation/README.md#q-c-cost-and-size-e4b-e4c)).
- The evaluation measured only the API path. A host-agent run spends your subscription instead; `cbe host import-usage` and `cbe host cost` report its usage afterwards.

## Which files are read

In a git checkout CBE reads the tracked files and the new ones git does not ignore. `cbe graph build` reads the same files. What `.gitignore` leaves out is left out here too; outside a checkout, and in a folder that git itself ignores, every source file is read. Folders such as `.git`, `node_modules` and `.venv` are never read, nor are linked files and what lies behind a linked folder. When git cannot list the files of a checkout (its index is damaged, or there is no `git` on `PATH`), both commands stop with git's message instead of reading the ignored files too; a folder outside a checkout needs no git.

`--exclude GLOB` on `cbe host plan` and `cbe generate` leaves out more, for example generated code that is tracked: `--exclude showcase/reader --exclude '*.min.js'`. A pattern covers a whole path, a folder with everything below it, or, without a slash, any one name in a path; `*` crosses folders. The plan prints how many source files git ignored and how many the patterns cover (`files_left_out`). An update keeps the earlier run's patterns unless it is given its own.

## Test code

A map explains the production code. Test code is indexed, not explained: no model reads it, it is on no page, and it does not change how the production code is grouped. `cbe find` and `cbe source` still find and print it. The program links each test to the code it reaches, and `cbe query` prints those tests as `tested_by:` lines (`[call]`: the code graph resolved the call; `[name]`: the test calls a name that one production symbol has and that is no common word).

The run says what it left out before any model is called: `cbe host plan` and `cbe generate` print on stderr how many files they skipped and how many source tokens that saved, and write the full list, `docs/SKIPPED_TESTS.md`. After a render `summary.json` lists the files (`explain_tests`, `tests_skipped_count`, `tests_skipped_files`, `tests_skipped_inside_files`), and `docs/INDEX.md` and the entry page of `cbe site` say it and link the list. Look there first when a file you expect is on no page.

Test code is:

- a file under `test/`, `tests/`, `testsuite/`, `testdata/`, `__tests__/` and the like, or under a top-level `e2e/` or `t/`; a top-level `testing/` that holds tests and is not a package;
- a file named the way a test tool finds it: `test_*.py`, `*_test.go`, `conftest.py`, `*.test.ts`, `*.spec.ts`, `*_spec.rb`, `OrderTest.java`, `HTTPTest.java`, `JSONTests.swift`, `OrderIT.java`, `tests.rs`;
- in a Rust file, what `#[cfg(test)]` or `#[test]` marks. The rest of the file is explained. This needs the Rust parser (`codebase-explorer[languages]`); without it the file is read whole, tests included.

`spec/`, `fixtures/`, `response_spec.py`, `test_runner.py`, `test_utils.py` and `PodSpec.java` are ordinary names and count as production code, unless they sit under a test directory. Test code inside production files of other languages is not recognised and is explained.

`--explain-tests` on `cbe generate` or `cbe host plan` explains test code like the rest. An update keeps what the earlier run did, and so does an update of a run made before this setting existed. `--update RUN --no-explain-tests` takes such a map to one that indexes its tests: the explained test units go, production details stay word for word, and the groups that held tests are asked again. Run once with DeepSeek V4.1 Flash on a copy of a pint map made with the 4.3.0 code (`explain-tests=on`, 0 test files skipped), it removed 45 test files and 1,071 units, kept the other 963 explanations word for word, wrote the grouping again with 12 calls (62k input and 58k output tokens) and passed `cbe host verify`; nobody judged how good the new grouping is. A repository that holds only tests is always explained.

Skipping tests is a convenience default, not a fair basis for comparing tools. When the other tool explains test code, run CBE with `--explain-tests`, and label every CBE number `explain-tests=on` or `explain-tests=off` with the number of files skipped ([README](../README.md#test-code-is-indexed-not-explained)).

## Update a map after the code changed

`cbe host plan . --update RUN` (or `cbe generate . --model MODEL --update RUN`) plans a new run of the same repository from an earlier one. A detail unit is kept when every symbol it explains has the same source text in both snapshots and all of them fall in one reading batch of the new plan; IDs are path, kind and qualified name, so moving code down a file is not a change. A reading batch whose units are all kept is done without a subagent, and so is one whose files are the same and which the earlier run answered without a unit (only types and constants, listed in the index). A batch with some kept units asks only for its unkept units (changed units, including unchanged co-members of a changed group, and new symbols), with only their source, through the same gap-fill prompt a re-ask uses. The earlier groups, their text and the overview are kept as well; when the detail is settled, the run compares each unit with the earlier run and touches only the groups that hold a changed one (a unit whose explanation is unchanged stops there). A new unit joins a group by rule, without a model: the group of its class or kind in its file, of its declaration, implementation or test, of most of what it calls and is called by, of its directory; a new file that its group has no room for becomes a group beside it. However many groups the model divides that file into, they share one parent: the parent of the group the rule named. When only the file's directory spoke for that group and no call links the file to code the map had, one short `layer_route` task, which reads a title and one sentence for each group of the file and each candidate parent, picks the parent instead; without a usable answer the rule stands and `RUN.md` lists the task as normalized. Each touched group goes back to the model with the text it has and the members that changed, and the answer is that the text still holds, a corrected text, or, past 12 members, a division. A parent is asked again only when the text or the list of its children changed, and the overview only when a top group did; an overview that gets no answer stays the earlier one, and `RUN.md` says so. Pages are cut where the earlier run cut them, so a group keeps its page and its address, even under a new title; only a page that has grown past 1.2 times its budget is cut again (a new page keeps to the budget itself), and then a group on it can move. When more than a third of the units came or went, everything is grouped again. A long file that was cut into parts is compared unit by unit too; only the pieces of a single unit cut for length are read again. `plan` prints an `update` object with the counts, and `progress.log` has one `update` line.

## Read, resume, and verify

Open the `index` path in the generation result, `RUN/docs/INDEX.md`, where `RUN` is the run directory. The output is a prose module tree whose pages are cut by a token budget, and a machine-readable catalogue; the catalogue is the way to look up signatures, ranges and call edges.

The page boundary is a render-time decision: `--pages group` keeps one page per tree node, `--pages wide` (deprecated in 4.6.1: use `budget` or `sections`) cuts by the same budget but with fewer navigation levels, `--pages sections` (optional) keeps a group whose children all hold the code (at most 15) on one page with a section per child, even past the budget, and `--page-budget N` cuts the same frozen explanations at another size. None of them calls a model, so an existing run re-renders with `cbe host render --run-dir RUN --page-budget N`; `RUN.md` records the boundary used and every page the budget could not fit. A run made before the page budget existed has no page setting in its state, so `cbe host render` cuts it by the 2,500-token budget; add `--pages group` to get its old one-page-per-node shape back. `--pages sections-checked` (deprecated in 4.6.1, with `cbe host name-check`: use `sections`) is `sections` except that a subgroup whose name passed `cbe host name-check --run-dir RUN --model MODEL` may stand as its own page; the check asks a model to sort sampled units back into the subgroups by name (`--sample 10`, `--threshold 0.8`) and writes `name_check.json` in the run directory. In our tree test `sections` could not be told apart from the default and `sections-checked` did worse than `sections`; `sections` stays optional, and `sections-checked` goes in the next release. `cbe query --run-dir RUN --id NODE --units [--depth N]` prints one node's unit explanations, with the nodes below it, without opening a page.

### Run directory layout

Start at `docs/INDEX.md`; the files outside `docs/` serve the commands and scripts. The sizes are from the evaluation's cJSON run (4 files, 34,364 source tokens) and, where stated, from its svelte runs (440 files, 531,705 source tokens; [Q-C](../evaluation/README.md#q-c-cost-and-size-e4b-e4c)).

| Path in `RUN` | What it is | Size |
|---|---|---|
| `docs/INDEX.md` | Start here. The overview, two levels of the module tree (every system, then each module with one responsibility line), and the three lookup commands. Its size is capped at about 1,500 tokens: when two levels pass that, it lists the top level only and says so; deeper levels stay on the pages. | `summary.json` → `tree.index` records the budget, the tokens used and how many levels were shown |
| `docs/DEPENDENCIES.md`, `docs/RUN.md` | Dependency view and list; then reading stats, graph coverage and generation notes. | |
| `docs/nodes/<node>.md` | One page per entry in the page plan, named after the tree node it is rooted at: that node's one-sentence responsibility, its summary and its children (each with one sentence), then a section per other node the page prints and one paragraph per function, method and class. A page starts with one line naming the files all its members live in (most members first, every file named). Pages hold prose only: no signatures, source links, anchors, relation rows or repeated commands. Look facts up with `find`, `query` and `source`; the commands are written once, in `INDEX.md`. | 14 pages, one per tree node (measured before the page budget); `docs/` holds less than the source |
| `catalog.json` | The machine-readable catalogue that `find` and `query` read: units, every inventory symbol with its disposition (`unit`, `grouped` or `index_only`), files, tree nodes, node dependencies, key flows, and one shared table of call and import edges. | 1.1 MB; svelte about 27 MB |
| `context.json` | The frozen source snapshot: every chunk's text, byte and line range and hash, plus the analyzed graph when the run had one. `query --edges`, `stale`, `--update` and verification read it; `source` and `query` print from the working tree instead. | 17.9 MB with the 3.x Joern graph (0.4 MB without); svelte about 250 MB |
| `summary.json` | Status and counts for scripts: `status`, `deterministic_checks_ok`, `pending`, `failed`, unit and page counts, the read budget (`read_tokens`, `source_read_tokens`, `read_ratio`), the page-token ratio in `pages`, `detail_tokens` and the layer shape; token usage (`input_tokens`, `output_tokens`, `usage_complete`, `priced_usd`) and the storage ratios in `layers`. | 13 KB |
| `STATUS.md` | One table row per task with its state, attempts, seconds and output, plus lists of normalized, ID-corrected and `index_only`-filled answers. | 1.4 KB |
| `progress.log` | One line per plan, claim, acceptance, re-ask, failure, retry and render, with timestamps. | 5 KB |
| `host/`, `raw/`, `calls.csv` | Run state (`host/state.json`), task instructions, accepted results and verification; raw model responses; one row per API call. You do not need these to read the documents. | — |


### Resume and verify

An `--update` run carries the earlier run's `docs/slug_map.json`, `docs/redirects.json` and `docs/symbol_map.json` into `host/earlier_docs.json`, with the list of pages the reading site of every earlier run has and what each unit explained in every earlier run, keeps existing pages whole up to 1.2x the page budget (3,000 tokens at the default 2,500; new pages keep 1.0x), and writes `docs/symbol_map.json` plus `docs/symbol_moves.json` (the symbols now on another Markdown page, listed on their old one). On the reading site an old `#anchor` whose unit is gone, on any page, leads in one hop to the unit that now explains what is left of it; when several units do, the top of the page lists a link to each. Both need JavaScript. Because group IDs use the first three member names, if the same group ID is reused with different members across updates, the old anchor can show a list of links instead of jumping directly, or follow the active group if that ID is still live elsewhere. `cbe host verify` checks `earlier_pages_reachable` (every page address from the earlier run stays reachable) and `moved_symbols_reachable` (every moved symbol points to an existing page and heading), and `earlier_symbols_explained` (every named symbol the earlier run explained, and every named declaration new to a file it had, is explained now or listed as unexplained). On an update that 4.6.0 made this check finds the symbols that lost their explanation (update again from the run before it to get them back), but not a new declaration that was left out: such a run did not note which symbols and files the earlier one had without an explanation. `pages_respect_budget` takes a page over the budget only with a reason CBE gives; `grown_within_band` (up to 1.2x) and `moved_symbols_listed` count on a run that updates another one only.

`cbe host status --run-dir /absolute/path/to/run` prints every task's state, attempts, timing, output and the next action.

Run state, task leases, attempts, accepted results, and the frozen context live inside the run directory. `STATUS.md` and `progress.log` expose progress. A failed task does not discard completed work. Continue after an interruption with:

```sh
cbe host resume --run-dir /absolute/path/to/run
# Or use the same script driver and configuration:
cbe generate /absolute/path/to/repo --model your-model-id \
  --base-url https://your-endpoint.example/v1 --api-key-env CBE_API_KEY \
  --run-dir /absolute/path/to/run --resume
```

Source or graph drift is a reason to make a new plan. An old graph cannot silently become evidence for a new source revision. Verification checks the structure, coverage, source references, catalogue navigation to the actual page, group sizes, the page-token budget and recorded review state; independent semantic review remains responsible for whether the explanations are correct and useful.

`cbe host verify --run-dir /absolute/path/to/run` prints JSON and exits 0 only
when `ok` is true; failed checks exit 3. Scripts can use the exit code or inspect
`ok`. Verification updates `summary.json` (`deterministic_checks_ok` and `status`)
and `STATUS.md`; a finished run with failed checks is `partial`, with failing
check names in the status document. `cbe generate` likewise exits 3 for a partial
run. Fix the reported cause and verify again; source drift requires a new plan.

A detail answer never writes an inventory ID. The instruction lists the batch's
symbols as numbered lines (number, kind, name, source lines); the answer names
symbols by number: `{"units":[{"h":[12],"explain":"..."},{"h":[20,21],"title":"parse
entrypoints","explain":"..."}],"notes":"optional"}`. One number makes a unit for
that symbol; several numbers make a group, and CBE generates the `grp:` ID, the
unit kind and the full `dispositions` map. A relation target is a number inside
the batch, or a name string outside it. Model prose that looks like an inline
Markdown link is rendered as literal text, including code such as
`environ['werkzeug.debug.preserve_context'](ctx)`. Code spans and fenced code remain
verbatim; source and navigation links are generated by CBE.

CBE keeps every usable unit of an answer. An unknown number is dropped and noted;
a number that two units list stays with the first; a unit left without a symbol
or without an `explain` is rejected and the other units are kept. Only an answer
that is not a JSON object, or has no `units` list, is refused whole. A symbol that
no unit lists is indexed without prose, unless it is a function, method or class
whose own source is at least 40 tokens (tests included): that is a gap. The prompt asks
for tests to be handed in as groups, one unit per behavior they pin. When an
answer leaves gaps or rejected units, the re-ask repeats the first ask unchanged
and appends only the gaps, so the provider's prefix cache can serve it, and the
model returns only additional units. After the last answer (3 for module and
repair tasks) the symbols that are still unexplained are indexed without prose and
flagged `unexplained`; the task still completes. `STATUS.md` and `summary.json`
(`unexplained_count`, `unexplained`) list them, and the RUN.md notes name the
affected modules. A run directory with an incompatible run format is refused with
`this run directory was made by a different version of cbe; start a new plan`.
Catalog lookups require the current `symbol_index` format.

Usage reports distinguish known counters, estimates, and missing values. Host-agent usage can be imported where the harness provides the corresponding session records. Unknown model prices remain `null` in JSON and `unknown` in the cost report, even when token counts are exact. `cbe host cost --price INPUT,OUTPUT,CACHE_WRITE,CACHE_READ` accepts supplied rates in USD per million tokens. `cbe host cost` prices exact rows by the model recorded in each transcript; `--model MODEL` prices only the rows that are still estimates, which `import-usage` lists as `tasks_without_exact_usage`. In Claude Code, subagents run in the background and their usage arrives only in a later notification, so the skill submits each task when its `DONE` hand-back arrives, without usage; `import-usage` then adds exact usage from the subagent transcripts. Price equivalents are not subscription invoices.

## Known limitations and troubleshooting

The README lists the current limitations. The items below happened in the evaluation runs, which ran at CBE commits `9c6499e` and `a87674d`, before the changes to the answer format and the module tree. They have not been measured again at the current version; where a later change addresses an item, the item says so. The link after it names the section of [evaluation/README.md](../evaluation/README.md) that records it.

- **C and C++ macros produce `syntax_error`.** Tree-sitter parses each file without running the preprocessor. CBE still puts every byte of the file into some chunk, but a macro-heavy region can become one coarse chunk, and a macro can be taken for a name. In curl, 153 of the 485 source files (31.5%) reported `syntax_error` ([Q-A: curl](../evaluation/README.md#q-a-curl-e5)). In cJSON, 3 files reported it, and `internal_malloc` and `internal_realloc` were registered as `function::CJSON_CDECL`, the calling-convention macro. In fmt, 19 files reported it, and the empty macro `FMT_END_EXPORT` was registered as a function that covers lines 928–1755 ([Showcase](../evaluation/README.md#showcase-e6)). Read the `diagnostics` of `cbe context build` before you generate. For C++ headers, pass `--header-language cpp`.
- **A run can stay `partial` after resumes.** fmt stayed partial after two resumes. Both resumes exited 2 with the task still leased, and the root cause was not located. `format.h` and `core.h` (39.663% of the source) have no published unit. After the resumes, 28 node pages lost their dependency notes, and `summary.json` under-counts 6 requests. The first-pass answer for `format.h` had been cut at the 49,152-token output limit ([Showcase](../evaluation/README.md#showcase-e6)). `cbe host status --run-dir RUN` shows which task is leased or failed. The finished parts stay readable, and RUN.md names the pending work.
- **First passes are often incomplete.** With `zai/glm-5.3-flash`, the first passes on svelte, pytest and curl ended incomplete, mostly because of malformed module answers (`schema_error`). The resumes used the same settings ([Showcase](../evaluation/README.md#showcase-e6)). Every svelte run completed within one resume ([Q-C](../evaluation/README.md#q-c-cost-and-size-e4b-e4c)). Continue with `cbe host resume` or `cbe generate ... --resume`.
- **A provider rate limit can still stop a run.** The curl first pass stopped on an HTTP 429 response ([Generation runs](../evaluation/README.md#generation-runs)), before the driver waited out 429, 502, 503 and 504. It now stops only after 3 refused calls in a row, each already repeated 6 times. Resume when the limit allows.
- **A missing optional grammar turns a file into one whole-file chunk.** During the evaluation, the Python environment was rebuilt without all of the optional grammar packages. The polyglot example then had 7 whole-file fallbacks; with the grammars present it had 1 (`src/q.sql`, because CBE has no SQL grammar) ([Showcase](../evaluation/README.md#showcase-e6), [Limitations](../evaluation/README.md#limitations)). `cbe languages` shows each missing grammar as `"available": false` with its import error, and `context build` names each affected file, as here for a Ruby file without the `languages` extra:

  ```text
  {
    "path": "greeter.rb",
    "code": "grammar_unavailable",
    "message": "grammar tree_sitter_ruby is not importable: No module named 'tree_sitter_ruby'"
  },
  {
    "path": "greeter.rb",
    "code": "context_fallback",
    "reason": "grammar_unavailable",
    "message": "grammar_unavailable: grammar tree_sitter_ruby is not importable: No module named 'tree_sitter_ruby'; froze one whole-file source chunk; declaration-level detail is unavailable"
  }
  ```

  Reinstall with the extras that you need, for example `uv tool install --python 3.13 --reinstall '.[languages,languages-community]'`, and run `cbe languages` again.
- **The graph came from the fallback.** `cbe graph build` prints `fallback_backend_used` among the diagnostics when neither codegraph nor codebase-memory-mcp was found; the `ast` graph has call edges by name only. Run `cbe graph setup --check` to see what CBE finds, install codegraph (see [Code graph backends](reference.md#code-graph-backends)) or point `CBE_CODEGRAPH_BIN` at it, and build the graph again before you plan.
- **`requested graph backend 'codegraph' is not available`.** `--backend codegraph` does not fall back. Check the path with `cbe graph setup --check --codegraph-bin /absolute/path/to/codegraph`.
- **`names were not resolved by type`** on stderr: the graph is complete, but its Python links come from names and imports only. The line says why pyright did not run. Install it (`npm install -g pyright`) and build the graph again; for a repository over the limit, add `--overlay pyright` ([pyright for Python](reference.md#pyright-for-python)); `--no-overlay` makes the line go away.
- **A `.codegraph/` directory appeared in the repository.** That is codegraph's index; it carries its own `.gitignore`. Delete it when you no longer build graphs there; `cbe graph build --full` rebuilds it from scratch.
- **`cbe source` says `live repository directory not found`.** `source` and `query` read the working tree recorded in the run and never fall back to the frozen copy. Pass `--repo /absolute/path/to/checkout`, or use `cbe query --docs-only` for the explanation alone.
