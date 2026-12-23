---
name: codebase-explorer
description: Read and query a repository's Codebase Explorer map, or generate one. A map is a source-grounded documentation set (INDEX, a module tree, pages with explanations and program-derived source ranges, and a symbol catalogue). Use it when a repository has a `.codebase-analysis/` directory or its AGENTS.md or CLAUDE.md names a map, to look up symbols and source with `cbe find`, `cbe query` and `cbe source`, and to check which pages are stale. To generate inside Claude Code, Codex, or another agent harness with subagents, the host agent runs `cbe host` and dispatches one subagent per reading task on the user's own subscription; with an OpenAI-compatible endpoint, run `cbe generate`. Also use it to resume an interrupted run or report a run's token usage and cost.
---

# Codebase Explorer

A map is a run directory that holds `docs/INDEX.md` and `catalog.json`: the one the repository's AGENTS.md or CLAUDE.md names, or else the newest finished one under `.codebase-analysis/runs/`. Use the absolute `cbe` command from the "Installed runtime" note if there is one above.

## When the repository already has a map

**Before you change a function, method or class,** ask for it by name, from any folder of the repository:

```sh
cbe query --brief NAME
```

One card holds its place, what it does, production callers by file, what it calls, the tests that reach it, and its code. Every cut says how much is left; `cbe query NAME` prints everything, with one line for each call and test. When several symbols share the name, the command lists their IDs: ask again with one.

**When you do not know the name,** give words:

```sh
cbe query --brief config file discovery
cbe find config file discovery
```

`query` prints the likeliest entry and names the next few; `find` lists the matches, likeliest first. Read the entry before you trust the choice: the words can fit another one better.

**To learn how the repository is built up,** read `docs/INDEX.md` in the map, then the page that fits the question.

- `cbe` finds the newest finished map itself. To read another one, or a map outside the repository, add `--run-dir RUN`.
- `cbe source --id ID` prints only the code. `query` and `source` read the working tree as it is now; an explanation is as old as the map. Where the two disagree, the source is right.
- `cbe stale` lists the units and pages whose code changed since the map was made (exit 3 when there are any). For those, read the source.
- Callers come from static analysis. "No caller found" does not prove that nothing calls it: search the text before you delete or rename.
- Test code is indexed, not explained, unless the map was made with `--explain-tests`: `find` and `source` reach it, and the tests of a symbol are on its card. For a comparison with a tool that explains test code, use `--explain-tests` and say which mode every number is from.

## Make a map, or bring one up to date

Read [references/generate.md](references/generate.md) first and follow it; it has every step, the checks on each answer, how to resume, and how to report the cost. In short:

| You want | Start with |
|---|---|
| A map, and you can start subagents (Claude Code, Codex, OpenCode) | `cbe host plan . --jobs 4`, then the `next` and `submit` loop, on the user's subscription |
| A map through an OpenAI-compatible endpoint | `cbe generate . --model MODEL` |
| A map brought up to date | the same command with `--update RUN`: only changed code is read again |
| To go on after an interruption | `cbe host resume --run-dir RUN` |

Tell the user the planned counts, and how many test files are left out (`docs/SKIPPED_TESTS.md`), before the first model call. If `cbe` is missing, ask the user before installing it.
