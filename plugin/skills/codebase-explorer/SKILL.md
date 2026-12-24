---
name: codebase-explorer
description: Read and query a repository's Codebase Explorer map, or generate one. A map is a source-grounded documentation set (INDEX, a module tree, pages of explanations, a symbol catalogue). Use it when a repository has a `.codebase-analysis/` directory or its AGENTS.md or CLAUDE.md names a map, to look up symbols and source with `cbe find`, `cbe query` and `cbe source`, and to check which pages are stale. To generate inside Claude Code, Codex, or another harness with subagents, run `cbe host` and dispatch one subagent per reading task on the user's subscription; with an OpenAI-compatible endpoint, run `cbe generate`. Also use it to resume a run or report its token usage and cost.
---

# Codebase Explorer

A map is a run directory that holds `docs/INDEX.md` and `catalog.json`: the one the repository's AGENTS.md or CLAUDE.md names, or else the newest finished one under `.codebase-analysis/runs/`. Use the absolute `cbe` command from an "Installed runtime" note above, if any.

## When the repository already has a map

**Before you change a function, method or class,** ask for it by name, from any folder of the repository:

```sh
cbe query NAME
```

It prints its place, summary, tests, code, and (with a graph) callers, type/base/value uses and callees. `cbe query --brief NAME` puts the same on one short card; every cut says how much is left. `?` marks a link that was not checked by type. When several symbols share the name, the command lists their IDs: ask again with one.

**When you do not know the name,** give words:

```sh
cbe query config file discovery
cbe find config file discovery
```

`query` prints the likeliest entry and names the next few; `find` lists the top 25 matches, likeliest first (`--limit` raises it). Read the entry before you trust the choice.

**To learn how the repository is built up,** read `docs/INDEX.md` in the map, then the page that fits the question.

- `cbe` finds the newest finished map itself. To read another one, or a map outside the repository, add `--run-dir RUN`.
- `cbe source --id ID` prints a symbol's code (for a multi-unit file ID, it lists units; add `--whole-file` for the file). `query` and `source` read the working tree as it is now; an explanation is as old as the map. Where the two disagree, the source is right.
- `cbe stale` lists changed units and pages since the map was made (exit 3 when any); read their source. With a graph, it also lists direct users of changed code.
- Callers come from static analysis. "No caller found" does not prove that nothing calls it: search the text before you delete or rename.
- Test code is indexed, not explained, unless the map was made with `--explain-tests`: `find` and `source` reach it, and `query` lists the tests of a symbol. To compare with a tool that explains test code, use `--explain-tests` and say which mode every number is from.

## Make a map, or bring one up to date

Read [references/generate.md](references/generate.md) first and follow it: every step, the checks on each answer, how to resume and report the cost. In short:

| You want | Start with |
|---|---|
| A map, and you can start subagents (Claude Code, Codex, OpenCode) | `cbe host plan . --jobs 4`, then the `next` and `submit` loop, on the user's subscription |
| A map through an OpenAI-compatible endpoint | `cbe generate . --model MODEL` |
| A map brought up to date | same command with `--update RUN`: keeps unchanged units; re-reads changed units and new symbols |
| To go on after an interruption | `cbe host resume --run-dir RUN` |

For a graph (`cbe graph build . --output GRAPH`, then `--graph GRAPH`), Python names are resolved by type where pyright is installed (`--overlay auto`). `--overlay pyright` drops its limits; `--no-overlay` turns it off.

Tell the user the planned counts, and how many test files are left out (`docs/SKIPPED_TESTS.md`), before the first model call. If `cbe` is missing, ask the user before installing it.
