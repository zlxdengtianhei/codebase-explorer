# Reference: install, languages, code graph, find / query / source / stale

This page holds the command-level detail that the [README](../README.md) leaves out. For running a generation, resuming it and reading the run directory, see [running.md](running.md). Sections:

- [Install and inspect a repository](#install-and-inspect-a-repository)
- [Code graph backends](#code-graph-backends)
- [Generate and query code graphs](#generate-and-query-code-graphs)
- [Find and query](#find-and-query)
- [Command details](#command-details)
- [Named declaration coverage](#named-declaration-coverage)
- [Worked example: cJSON, step by step](#worked-example-cjson-step-by-step)

## Install and inspect a repository

Install CBE from PyPI, or from a checkout of this repository:

```sh
uv tool install codebase-explorer        # or: pipx install codebase-explorer
uv tool install --python 3.13 .          # from a checkout
cbe --version
cbe languages
```

`cbe --version` prints `cbe 4.6.1`. When `cbe` runs from a source tree without installed package metadata, it prints `cbe source` instead.

The standard installation includes Tree-sitter grammars for C, C++, Python, JavaScript, TypeScript/TSX, Java, and Go. The `languages` extra adds Ruby, Rust, PHP, and C#; `languages-community` adds the community grammars for Kotlin and Swift:

```sh
uv tool install --python 3.13 '.[languages,languages-community]'
cbe languages
```

All use the same context interface. `cbe languages` reports extensions, grammar versions, provenance, availability, and plugin errors. Missing grammars and parse errors remain visible in diagnostics. ABAP, Jimple bytecode, and Ghidra output do not currently have a matching source grammar in this interface. A `.h` file defaults to C with an ambiguity diagnostic. Pass `--header-language cpp` to `context build`, `graph build`, `host plan`, or `generate` for C++ headers (`c` also selects C explicitly). A resumed run keeps its original language choice.

Build a source context without making a model call:

```sh
cbe context build /absolute/path/to/repo --output /absolute/path/to/context.json
cbe context query --context /absolute/path/to/context.json --path src/example.py
```

Chunks have stable identifiers within a snapshot, original byte and line ranges, source text, hashes, and declaration context. Nested declarations do not duplicate their parent's source. Joining a file's chunks in byte order reconstructs that file. Large declarations are segmented at syntax boundaries; indivisible large tokens and unsupported inputs are reported explicitly.

### Code graph backends

Context building and generation work without a graph. With one, the reading batches follow calls and imports, the grouping tasks see how many links join two groups, and the dependency view, `cbe query`, the list of users in `cbe stale` and the panels of `cbe site` come from it. The tasks that explain code do not get it: each reads only its own source. Without a graph, the run records that no graph was supplied, and no dependency pair can be graph-confirmed.

CBE does not analyze code itself beyond tree-sitter: `cbe graph build` runs one backend and translates its output into CBE's graph file. It picks the first available backend in this order, or the one `--backend` names:

| Backend | What it is | How to install | How CBE finds it |
|---|---|---|---|
| `codegraph` (default) | [colbymchenry/codegraph](https://github.com/colbymchenry/codegraph), MIT license; CBE is tested with 1.6.7. CBE runs `codegraph init <repo> -y --local-only` the first time and `codegraph sync <repo>` after that, then reads `.codegraph/codegraph.db` read-only. | `curl -fsSL https://raw.githubusercontent.com/colbymchenry/codegraph/main/install.sh \| sh` (macOS and Linux; the bundle carries its own Node.js runtime) or `npm i -g @colbymchenry/codegraph`. Release archives with `SHA256SUMS` are on its [releases page](https://github.com/colbymchenry/codegraph/releases). CBE needs only the CLI; `codegraph install`, which wires codegraph into coding agents, is not needed. | `--codegraph-bin PATH`, then `CBE_CODEGRAPH_BIN`, then `codegraph` on `PATH`, then `$XDG_CACHE_HOME/cbe/tools/codegraph/bin/codegraph` (default `~/.cache/...`) |
| `cbm` | [DeusData/codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp), MIT license; CBE is tested with 0.13.0. CBE runs `codebase-memory-mcp cli --quiet index_repository` with its index in `$XDG_CACHE_HOME/cbe/cbm-cache`. | `curl -fsSL https://raw.githubusercontent.com/DeusData/codebase-memory-mcp/main/install.sh \| bash -s -- --skip-config` installs the binary into `~/.local/bin` (`--dir PATH` for another place); without `--skip-config` the installer also configures the coding agents it finds. Or download a release archive from its [releases page](https://github.com/DeusData/codebase-memory-mcp/releases). | `--cbm-bin PATH`, then `CBE_CBM_BIN`, then `codebase-memory-mcp` on `PATH`, then `$XDG_CACHE_HOME/cbe/tools/cbm/codebase-memory-mcp` |
| `ast` | Built in. A small graph from the tree-sitter grammars CBE installs. | Nothing to install. | Always available |

`cbe graph setup` downloads nothing. It prints the backends, whether each is available, and its version; `--check` makes it exit 2 when neither `codegraph` nor `cbm` is found. `--codegraph-bin`, `--cbm-bin` and `--pyright-bin` check a binary at another path. `overlays` says whether the [pyright overlay](#pyright-for-python) can run, and if not, why; it does not change the exit code:

```text
$ cbe graph setup --check
{
  "default_backend": "codegraph",
  "backends": {
    "codegraph": {"available": true, "version": "1.6.7"},
    "cbm": {"available": true, "version": "codebase-memory-mcp 0.13.0"},
    "ast": {"available": true, "version": "tree-sitter-fallback/1"}
  },
  "overlays": {"pyright": {"available": true}},
  "missing": []
}
```

What a missing backend costs:

- **No codegraph and no cbm:** `auto` uses `ast` and adds the diagnostic `fallback_backend_used` ("external codegraph/cbm binaries not found; used tree-sitter fallback backend"). The `ast` graph links a call to a declaration of the same name in the repository and an import by the module or path written in it (Python imports, JavaScript and TypeScript `from` and `require`, C and C++ `#include`). It has no `contains`, `references` or `extends` edges.
- **A named backend that is missing:** `--backend codegraph` (or `cbm`) exits 2 with `requested graph backend 'codegraph' is not available in this environment`; it does not fall back.

On one small Python repository (`responses`, 4 source files) the three backends gave, by edge kind: codegraph 531 calls, 11 imports, 329 contains, 52 references, 3 extends (1.3 s); codebase-memory-mcp 150 calls, 0 imports, 45 contains, 123 references, 7 extends (5.0 s); `ast` 221 calls, 1 import (0.5 s).

### pyright for Python

With pyright installed, `cbe graph build REPO --output GRAPH` refines the graph of a Python repository. codegraph links names by spelling and imports, so it misses most type annotations and many methods and properties, and it can pick the wrong one of two methods with the same name. The overlay asks pyright's language server where each such name is defined. Where pyright names a symbol of the graph, its answer replaces the backend's edges for that name on that line; where it has none (a test argument without a type, for example), the backend's edge stays. A method that a class only declares under `if TYPE_CHECKING:` stands for the member that runs: the first one with a body among its base classes.

| Option | What it does |
|---|---|
| `--overlay auto` (default) | Runs when the graph has Python files, `pyright-langserver` is found and there are at most 100,000 names to ask about; stops after 180 seconds. When it does not run or does not finish, the backend's graph is written, the exit code is 0, one `cbe: note:` line on stderr says why with the numbers, and the graph has the diagnostic `overlay_left_out`. |
| `--overlay pyright` | Runs without these two limits. |
| `--no-overlay` (or `--overlay none`) | Leaves the backend's graph as it is; pyright is not looked for. |

`cbe host plan` and `cbe generate` take the same options for their `--graph`. There `auto` refines only a graph from before 4.6; it leaves one alone whose build had the choice. An update with a more precise graph asks for no explanation again when the source is the same.

Every edge says how it was found: `verification` is `typed` when pyright named that target, also for an edge the backend had, and `name` when only spelling and imports speak for it. `relation` is `calls`, `instantiates`, `decorates`, `extends`, `implements`, `references`, `imports` or `contains`; `lines` holds the lines of the source on which the backend or pyright found this use, and `line` the first; the built-in `ast` backend gives none by itself. `backend.overlay_versions` and the graph's `fingerprint` name the pyright version.

- **Install:** `npm install -g pyright` (needs Node.js; tested with pyright 1.1.414). CBE looks at `--pyright-bin PATH` only when it is given, else at `CBE_PYRIGHT_BIN`, then at `pyright-langserver` on `PATH`.
- **The repository is only read.** Its dependencies need not be installed, and installed packages are not looked at, so the edges do not depend on what is installed on the machine.
- **When it was asked for by name and cannot run,** or its server stops, reports an error, stays silent or sends an answer CBE cannot read, the graph is written without it: the command prints a warning that says why and exits 0, the graph has the diagnostic `overlay_unavailable` or `overlay_failed`, and `backend.overlay_sources` is empty. CBE checks that it can read pyright's answers, not that they are right.
- **Limits:** Python only. It is for Linux and macOS (tested on Linux); on Windows the graph is written without it. It adds edges, not nodes, so a name the backend has no node for (a `type X = ...` alias, an instance attribute) gets no edge.

On flask, pint and tox, 163 of 168 cross-file references that one person had marked by hand in 48 sampled functions were in the graph with the overlay, against 81 without it, and none of the edges it had in those functions was wrong. Other repositories can differ.

The other readings on the same three repositories (codegraph 1.6.7, pyright 1.1.414, their dependencies not installed):

- **Which tests reach a symbol.** Compared with what running the tests reached:

  | Repository | Wrong links, without → with | Missed links, without → with |
  |---|---|---|
  | tox | 111 → 10 | 199 → 4 |
  | flask | 19 → 21 | 43 → 16 |
  | pint | 59 → 61 | 406 → 287 |

- **Time:** about 8 s and 1 s more for every thousand names, on five repositories of 7,000 to 301,000 names (flask 16 s, pint 29 s, django 322 s), on a machine with other work.
- **Not measured:** whether explanations, or answers given with the map, get better with it.

## Generate and query code graphs

Tree-sitter provides syntax and code boundaries. Calls, imports, inheritance and references come from the graph backend. Each graph records the backend and its version, input hashes, capabilities and diagnostics. A graph that does not match the current source is rejected when building a context.

`cbe languages` reports `call_graph: {"status": "works", "backend": "codegraph"}` only for the languages we have checked, and `"status": "untested"` for the rest of codegraph's own language list (C++, Java, Ruby, PHP, Kotlin, Swift, TSX). We have built codegraph graphs with no diagnostics on real repositories in Python, JavaScript, TypeScript, Go, Rust and C# (13 repositories, 375 to 15,636 graph nodes), and on four C files of cJSON ([worked example](#worked-example-cjson-step-by-step)). We have not checked C++, Java, Ruby, PHP, Kotlin, Swift or TSX on a real repository with codegraph. Source parsing and chunking support every language in the table of [Install and inspect a repository](#install-and-inspect-a-repository) whatever the graph backend.

```sh
cbe graph setup --check
cbe graph build /absolute/path/to/repo --output /absolute/path/to/graph.json
cbe graph build /absolute/path/to/repo --output /absolute/path/to/graph.json --backend ast
cbe graph capabilities --graph /absolute/path/to/graph.json
cbe graph query --graph /absolute/path/to/graph.json --path src/example.py --kind call
cbe context build /absolute/path/to/repo \
  --graph /absolute/path/to/graph.json --output /absolute/path/to/context.json
```

`graph build` options: `--backend auto|codegraph|cbm|ast` (default `auto`); `--codegraph-bin PATH` and `--cbm-bin PATH`; `--overlay auto|pyright|none`, `--no-overlay` and `--pyright-bin PATH` ([pyright for Python](#pyright-for-python)); `--language NAME` (repeatable) to limit the languages; `--full` to rebuild the backend's index instead of syncing it (for codegraph it deletes `.codegraph/` first); `--timeout SECONDS` for the backend run (default 300); `--header-language c|cpp` for `.h` files. It prints a compact result (backend, file, node and edge counts, the `quality` audit, capabilities and diagnostics); the full graph is in the output file. A backend failure keeps its cause in the diagnostics, prints a line to stderr and exits 2.

codegraph keeps its index in `.codegraph/` at the repository root; it writes its own `.gitignore` there, so `git status` stays clean. CBE runs both external backends with a reduced environment (`PATH`, `HOME`, locale and temporary-directory variables) and with codegraph's telemetry off (`CODEGRAPH_TELEMETRY=0`, `DO_NOT_TRACK=1`). Backend-native IDs are never stored: every node gets a CBE `canonical_key` from its path, kind and qualified name, so the same symbol has the same key whichever backend indexed it.

Every edge in a graph is one the backend linked to a target in the repository, recorded with status `resolved`. A call the backend could not link is left out, not stored as `unresolved`, so a missing edge does not prove that there is no call. None of the three backends exports control flow (CFG) or data flow; the `cfg` and `dataflow` kinds of `graph query` and `cbe query --edges` find edges only in graphs and runs made by CBE 3.x.

The graph's `quality` audit reports edge status counts, integrity issues, and incomplete capabilities; `cbe graph capabilities --graph /absolute/path/to/graph.json --repo /absolute/path/to/repo` refreshes the audit against current repository files. A graph without this audit is refused, whatever made it; build the graph with the current `cbe graph build`.

Graphs produced by CBE record the registered source set and recognized repository configuration files. Context building and generation check their hashes and reject additions, removals, edits, or unstable builds. These checks run before and after analysis of the repository; they do not create an isolated filesystem snapshot. A `cbe-graph/1` file made by another tool is not a supported input: it is read only if it carries the same `quality` audit, and no command adds one.

Graph kinds have different meanings:

- **Call** edges are static analysis results. Dynamic dispatch, reflection, callbacks and external code can leave a call without an edge.
- **Import** edges identify module, package, or include dependencies that the backend resolved to a file in the repository.
- **Contains**, **references** and **extends** (and, where the backend reports them, `implements`) describe declarations inside declarations, uses of a name, and inheritance.

C/C++ include paths, macros, build configuration, and generated sources affect analysis. Dynamic languages also require explicit uncertainty. Consult the generated `capabilities` and `diagnostics` instead of treating a nonempty graph as complete coverage.

## Find and query

`find` searches the catalogue and `query` returns one entry by exact ID. `find` reads only `catalog.json`, so it works on any rendered run, complete or partial, and on a published example, without a model call. `query` reads the catalogue too and adds the live source slice described below. `--run-dir` may be relative.

`cbe find --run-dir RUN --term TEXT [--limit N] [--json]` matches TEXT (also given as plain words after the options, quoted or not: `find request context` is `--term "request context"`), ignoring case, against every catalogue field of each symbol: its ID, name, explanation, signatures, relations and graph edges. The likeliest match comes first: an exact name or ID, then a hit in a name or ID, then one in a signature, summary or explanation, then one only in a neighbour's edges; test code comes just below the code it tests. When no entry holds the whole term, entries that hold every word are listed, then, with a line on stderr that says so, entries that hold some of the words. A unit shows once: a match whose symbol belongs to a unit already listed (another `::sN` segment of the same class, a member folded into it) is left out. `--limit` defaults to 25. A search without a match prints nothing and exits 0. For Python files it also matches the concrete facts the program reads from the syntax tree (parameter defaults, named constants, option tables, format templates, literal raises); a hit there shows `match: facts`, and `cbe query` prints the facts of a symbol. Other languages have no facts table. On a 4.0 run of cJSON (the [worked example](#worked-example-cjson-step-by-step) below; DeepSeek V4.1 Flash, codegraph graph):

```text
$ cbe find --run-dir /absolute/path/to/run --term cJSON_Parse --limit 3
cJSON_Parse | cJSON.c::function::cJSON_Parse | function | cJSON.c:L1227-L1230 | `cJSON_Parse` parses a NUL-terminated string with default options. | match: id,explain,summary,signatures,signature,outgoing,incoming,name,unit,unit_id,display_name
cJSON.c module code | cJSON.c::module_residual::residual::f7a000be | module_residual | cJSON.c:L1-L27 | `cJSON.c` is the implementation of a C JSON parser and printer: it defines the internal error state, allocation hooks, parse and print buffers, and the… | match: outgoing
global_error | cJSON.c::module_region::global_error | module_region | cJSON.c:L92-L92 | `global_error` is the file-scope error record holding the last parse failure's input pointer and offset. | match: incoming
```

Each line is `name | id | kind | location | summary | match: fields`. Only the first row is `cJSON_Parse` itself. The file's module code and `global_error` match only in `outgoing` and `incoming`: they are neighbors, not the symbol you searched for. Since 4.0 an ID is the path, the kind and the qualified name (`cJSON.c::function::cJSON_Parse`); it no longer ends in a byte offset, so it stays the same when code above the symbol moves. Two declarations with the same name in one scope get a short hash suffix. `--json` prints the same rows as objects with `id`, `name`, `kind`, `location`, `summary` and `matched_fields`.

`cbe ask --list` (deprecated in 4.6.1: use `cbe find`) ranks as `find` does and prints a pointer to each place: a hit in a name or ID counts above one in a signature, summary or explanation, and a hit only in a neighbour's edge list counts least; an exact name or ID comes first and test code just below the code it tests. When no entry holds the whole term and it has several words, an entry matches when it holds every word, then entries holding some of the words rank by how high each word ranks them (the output says so), and with no entry at all the checkout's own text is searched. Module-code pieces of one file with one summary are folded. Each line is `id | lines | summary`; the text ends with up to three likely answer places (not tests, best first) and a next step. It prints 10 lines unless `--limit` says otherwise. A term that names a third-party package the code imports gets a line saying where it is imported and that its code is not in this checkout.

`cbe ask --run-dir RUN WORDS [--repo PATH] [--count N] [--lines N]` (deprecated in 4.6.1: use `cbe query WORDS`) takes the words of a question, quoted or not, finds the places as `ask --list` does and prints the first `--count` (default 3) with up to `--lines` (default 40) numbered lines of live code each, then other matches, a line naming the third-party packages the printed code imports, and a next step. When no place has a line range it prints what `ask --list` prints. Plain `find`, `query` and `source` print as before.

`cbe query --run-dir RUN --id ID [--json] [--repo PATH | --docs-only] [--context N] [--edges all|import,call,cfg,dataflow] [--units [--depth N]]` takes an ID, a name, or words. Several words that are no name (`cbe query config file discovery`) print the likeliest entry by the ranking of `find` and name the next five (`also matching:`; `also_matching` in `--json`). An ID is an inventory symbol ID or unit ID from `find`, a `grp:` group ID, a file path, or a responsibility-node ID (a tree node's ID, for example `core-parsing`; a node that a page prints as a section has no page file of its own, so `catalog.json` `pages.root_of` names the page that prints it, where you find the node by its heading). It also takes the names a page shows, tried in this order: a group unit's heading without the `grp:` prefix; a unit heading or its anchor (`u-…`, with or without `#`); a symbol name. When one ID matches, the output starts with `resolved: NAME -> ID`; when several match, it lists them and exits 2 without choosing. `cbe source` resolves names the same way. The text view prints the explanation once, then one line per relation or edge:

```text
$ cbe query --run-dir /absolute/path/to/run --id 'cJSON.c::function::cJSON_Parse'
cJSON_Parse  cJSON.c::function::cJSON_Parse
signature: CJSON_PUBLIC(cJSON *) cJSON_Parse(const char *value)
ranges: cJSON.c:L1227-L1230
explain: `cJSON_Parse` parses a NUL-terminated string with default options.
internal_edge_counts: {'cfg': 0, 'dataflow': 0}
calls: 1 place(s), 1 link(s)
outgoing: call cJSON_ParseWithOpts cJSON.c::function::cJSON_ParseWithOpts [resolved] cJSON.c:L1229 id=cJSON.c::function::cJSON_Parse->calls->cJSON.c::function::cJSON_ParseWithOpts
incoming: contains cJSON.c cJSON.c::module_residual::residual::f7a000be [resolved] cJSON.c:L id=cJSON.c::module::cJSON.c->contains->cJSON.c::function::cJSON_Parse
live_source:
# cJSON.c:L1227-L1230
1227: CJSON_PUBLIC(cJSON *) cJSON_Parse(const char *value)
1228: {
1229:     return cJSON_ParseWithOpts(value, 0, 0);
1230: }
```

Each edge line gives its kind, the other end's name and ID, its status, and every line that uses it. Calls come first, then uses as a type, a base class or a value, each under its own heading. When pyright checked the links by type, `links:` says so at the end and a `?` marks the ones it had no answer for; a map without that check says once that its links are by name and imports. A 4.0 graph stores only edges the backend linked, so every status is `resolved`; maps made with 3.x keep their `unresolved`, `external` and `ambiguous` edges. CFG and dataflow edges inside the unit are only counted in `internal_edge_counts`; the 4.0 backends export none, so the counts are 0. `--edges all` (or a list such as `--edges call,import`) lists the unit's raw outgoing edges from the frozen graph in `context.json`.

**Live source and fact check.** `live_source` is the unit's code as the working tree has it now, not the frozen copy: `query` reads the repository recorded in the run (or `--repo PATH`), parses the file again with tree-sitter and finds the symbol by its name and scope, so lines inserted above it do not shift the slice. A class attribute or a top-level constant (for example `Flask.default_config`) prints as its own assignment lines. `--context N` adds N lines on each side. `--json` adds `live_ranges`, and a `fact_check` that compares the constants, defaults and literal values the explanation names with the same live source (Python, JavaScript, TypeScript, TSX, Go, Java, C and C++), so a drifted value shows up. If the repository or the file cannot be read, `query` stops with `SourceUnavailableError` and never falls back to the frozen copy; `--docs-only` returns the explanation and catalogue fields without reading the working tree. A published example has no reachable repository: use `--docs-only`, or `--repo` with a checkout of that repository.

**A whole node.** `cbe query --run-dir RUN --id NODE --units [--depth N]` prints the unit explanations of a tree node and of the nodes below it, in the pages' format: a heading per node, the files its units live in, its summary, then one block per unit. It reads `catalog.json` and calls no model. `--depth 0` prints the node alone, `--depth 1` adds its children, and with no `--depth` the whole subtree is printed; children the depth cuts off are listed under **Children.** NODE is a tree node's ID (a page's Children list gives it as the link name, and `catalog.json` lists it under `nodes`); it works for a node that a page prints as a section too. `--units` prints text only, so `--json` and `--edges` are refused. This is the way to take one group out of a large page without opening the page (this node has 12 units; the first is shown, from a Flask run):

```text
$ cbe query --run-dir /absolute/path/to/run --id request-lifecycle-hooks --units --depth 0
# Request Lifecycle Hooks

Files: `tests/test_basic.py`.

Groups tests for request preprocessing, teardown hooks, routing errors, and registration timing.

This group covers when request hooks run and how early returns, errors, and teardown callbacks interact. It also includes routing registration timing and request-local behavior.

### `test-before-after-request-order-and-before1`

`test_before_after_request_order` registers `before1`, `before2`, `after1`, `after2`, `finish1`, and `finish2` and asserts the call order.
```

**Grouped symbols.** The text view does not print a symbol's disposition, owning unit or page. In the run above, `internal_free` has no unit of its own: the model folded it with the two `CJSON_CDECL` wrappers into a group. `--json` shows this (excerpt):

```text
"node": "header-guards-and-fallbacks",
"page": "nodes/cjson.md",
"anchor": "#u-842a88aba527",
"how": "grouped",
"unit": "grp:cjson-cdecl-and-internal-free",
"reason": null,
"unit_id": "grp:cjson-cdecl-and-internal-free",
```

Query the `unit_id` to get the whole group, with all three members' ranges (`cJSON.c:L165-L168, cJSON.c:L169-L172, cJSON.c:L173-L176`). `grp:` IDs also appear in `find` results.

**Index-only symbols.** A symbol with `"how": "index_only"` has no explanation page: no unit lists it, so CBE indexes it without prose and records a `reason` (for example `not explained; indexed without prose`). The text view prints that reason as `explain:`, and the JSON view has `"page": null` and the same `reason`. The 4.0 cJSON run above has no index-only symbol; this example is from a 4.0 run of docker-py (DeepSeek V4.1 Flash):

```text
$ cbe query --run-dir /absolute/path/to/run --docs-only --id 'tests/integration/client_test.py::module_region::ClientTest.client'
client  tests/integration/client_test.py::module_region::ClientTest.client
signature: client = docker.from_env(version=TEST_API_VERSION)
ranges: tests/integration/client_test.py:L13-L13
explain: not explained; indexed without prose
...
```

`STATUS.md` and `summary.json` list the symbols that stayed unexplained after the last answer (`unexplained_count`, `unexplained`).

**Answer-time grounding.** When an explanation answer arrives, CBE takes the identifiers each explanation names: words in backticks, code-like words (snake_case, camelCase, a word followed by `(`) and words equal to a symbol name of the repository. An explanation is suspect when it names at least one identifier and none of them occurs, ignoring case, in the unit's own frozen source, its file path or its IDs. One suspect explanation is not acted on. When at least three explanations of one answer, and at least 30% of them, are suspect, the answer is refused as a whole and asked again: this is the pattern of explanations attached to the wrong symbol numbers. If the last allowed answer is still like that, CBE keeps it and marks each suspect unit: `ungrounded` on the unit in `catalog.json`, a `check:` line in `cbe query` and on the node page, a task flag, and `ungrounded_count` in `summary.json`. A run without such units has none of these.

What it catches and what it does not, from a replay on the seven example runs (no model call): in the one run where a model had attached explanations to the wrong symbols (27 wrong out of 46), 22 of the 37 explanations of that answer were suspect (21 of the 27 wrong ones), so the answer would have been refused; in the 56 answers of the other six runs at most 14% were suspect, so none would have been refused. Taken one at a time, 53 of the 1,790 explanations in those six runs (3.0%) were suspect, which is why a single suspect is not acted on. The check does not catch an explanation that uses the right names and describes the behaviour wrongly, and it has been measured on one wrong answer only.

`cbe query ID --brief` prints one short card instead: the place, the explanation with its open points, production callers by file (at most 4 lines each), uses as a type, base or value by file, callees by name, tests by file, and up to 60 lines of code. Every list has a limit and every cut says how much it leaves out. `--full` names the complete text, which is the default.

Two instructions to an agent were compared once: use the card (and `--full` when needed), or use `--full`. Claude Sonnet 5.6 answered the same 44 questions on tox, pint, walker and flask with each. Told to use the card, it did so in 24 of the 44 sessions; on the 12 questions about who calls a symbol it chose `--full` every time. Its sessions used 8.9% fewer new input and output tokens (input not read from the cache, plus output; 95% interval −16.0% to −1.4%). With cache reads counted too, the total was 1.7% higher, not clearly different (−12.1% to +17.1%). That the answers are as good was not shown by the line set beforehand, so the full text stays the default and the card an option. Maps: `explain-tests=on` for 35 questions (0 test files skipped), `explain-tests=off` for 9 (skipped: 141 test files in tox, 45 in pint, the tests inside one file in walker). More in the [changelog](../CHANGELOG.md).

**Common mistakes.** Each of these exits 2 and prints the error on stderr (the message text is shortened here):

| You wrote | Error | Write instead |
|---|---|---|
| `cbe query --run-dir RUN --id cJSON_Pars` | `unknown unit, symbol or file: cJSON_Pars; first use cbe find --run-dir RUN --term cJSON_Pars`, then the nearest entries | Take one of the entries, or run `find` first and copy the ID from its second column. |
| `cbe query --run-dir RUN --id parse` (a name several symbols share) | `parse matches 2 IDs; query one of them:` and up to twelve IDs, one per line, production code first | Query one of the listed IDs. |
| `cbe find --run-dir runs/cjson --term x` (a directory without a catalog) | `no catalog.json in /…/runs/cjson: give the directory that holds catalog.json (a run directory or a published example)` | Give the run directory itself; `find`, `query` and `source` accept a relative path. |

`find` and `query` also accept the search term or the ID as a bare argument; the flag forms `--term` and `--id` stay the stable interface.

In the curl evaluation, at an earlier version that required the flag forms, all 5 failed `find`/`query` commands of the answering agent returned 2: 4 passed the search term or unit ID as a positional argument, and 1 named an unknown unit ([Q-A: curl](../evaluation/README.md#q-a-curl-e5)).

`cbe source --run-dir RUN --id ID [--repo PATH] [--context N] [--whole-file]` prints the source behind an ID as the working tree has it now. Like `query`, it reads the repository recorded in the run (or `--repo PATH`). While the file is byte for byte the one the map was made from, it prints the lines the map recorded for the ID; when the file changed, it parses the file again and finds the symbol by name and scope, so the printed lines follow the code when lines above it moved. A long class is cut into segments (IDs ending in `::s0`, `::s1`, …); a segment ID prints that segment's lines, never the whole class, and after a change it moves with its class. A file path prints the file's units with their lines, one per line, not the file (a file with a single unit prints that unit); `--whole-file` prints the whole file. `query` on a file path lists the same units and does not print the file either. It never falls back to the frozen copy in `context.json`: when the repository or the file cannot be read it prints the reason and exits 2. On the cJSON run above:

```text
$ cbe source --run-dir /absolute/path/to/run --id 'cJSON.c::function::cJSON_Parse'
# cJSON.c:L1227-L1230
1227: CJSON_PUBLIC(cJSON *) cJSON_Parse(const char *value)
1228: {
1229:     return cJSON_ParseWithOpts(value, 0, 0);
1230: }
```

After the code changed, `source` prints the new lines while the explanation still describes the old ones; `cbe stale` lists where that happened. With a wrong `--repo`:

```text
$ cbe source --run-dir /absolute/path/to/run --repo /absolute/path/to/missing --id 'cJSON.c::function::cJSON_Parse'
live repository directory not found or inaccessible: /absolute/path/to/missing [snapshot_commit=…, planned_at=…]. No fallback to frozen context.json was performed; pass a valid --repo path or use --docs-only.
```

`cbe stale --run-dir RUN [--repo REPO] [--json]` (or `cbe stale --repo REPO` for the repository's newest finished run; a newer run that is planned but not finished is passed over and named on stderr) says which parts of a generated map no longer match the source. It calls no model. It compares each planned file's SHA-256 with the checkout and lists source files added since the plan (by the same rules `plan` uses). Inside a changed file it compares every symbol by three hashes: its signature, its body with comments and whitespace removed (the bodies of nested declarations excluded), and its outgoing calls. Only the symbols whose hashes changed are stale, with the units that hold them and those units' pages; a comment or blank line added at the top of a file marks nothing, and a moved or renamed symbol is reported as moved (`moved_symbols` in `--json`), not as removed and added. It exits 0 when the map is fresh and 3 when something is stale; published examples carry no run state, so it cannot run on them.

With a code graph it ends with who directly uses the changed code (`possibly_affected` in the JSON): for each changed or removed function, method, class or constant, who calls it, who uses it as a type, a base class or a value, who imports it and which tests reach it, each with its lines, its page and, after a `?`, whether the link was made by name only. The links are those of the graph frozen with the run. These users are not stale: they are not in `stale_units`, do not change the exit code, and `--update` does not ask for them again. `users_known` is false for a map without a graph.

After one function body in a 4-file Python repository changed and a comment line was added at the top of its file:

```text
$ cbe stale --run-dir /absolute/path/to/run --repo /absolute/path/to/repo
map: planned 2026-12-12T08:10:44Z from 4 files of /absolute/path/to/repo
files: 1 changed, 0 removed, 0 new
units: 1 stale (judged per symbol via triple-hash delta)
pages: 1 page(s) describe changed code; trust the source there
changed: responses/__init__.py
page: docs/nodes/responses.md
unit: grp:requestsmock-and-delete-and-init
```

To refresh the stale parts, plan with `--update RUN` ([running.md](running.md#update-a-map-after-the-code-changed)): it asks again only for the changed and new code and the groups above it.

## Command details

`cbe --help` lists the commands of daily use. These work the same and have their own `--help`, but are not in that list: `cbe ask`, `cbe context`, `cbe build-facts`, `cbe graph query`, `cbe graph capabilities`, `cbe host name-check` and `cbe host update-graph`.

These are deprecated in 4.6.1 and removed in the next release. Until then they work as before, and each use prints one line on stderr that names what to use instead:

| Deprecated | Use instead |
|---|---|
| `cbe host render --pages sections-checked`, `cbe host name-check` | `cbe host render --pages sections` |
| `cbe host render --pages wide` | `cbe host render --pages budget` (the default) or `--pages sections` |
| `cbe host update-graph` | `cbe graph build REPO --output GRAPH`, then `cbe generate REPO --model MODEL --update RUN --graph GRAPH` or `cbe host plan REPO --update RUN --graph GRAPH` |
| `cbe generate --explain-depth` | `cbe generate` without it |
| `cbe build-facts`, `--build-facts` on `cbe generate` and `cbe host plan` | `--build-page` on `cbe generate` and `cbe host plan` (one model task) |
| `cbe ask WORDS` | `cbe query WORDS` |
| `cbe ask --list WORDS` | `cbe find WORDS` |

| Host command | Purpose |
|---|---|
| `cbe host update-graph --run-dir RUN --graph GRAPH` | Deprecated in 4.6.1. Replace the dataflow layer of a completed run's frozen graph without rerunning model tasks. Kept for runs made with 3.x graphs; the 4.0 backends export no dataflow. |
| `cbe host plan REPO --exclude GLOB` (also on `cbe generate`, repeatable) | Leave source files out by path, folder or name. Files git ignores are left out without it ([running.md](running.md#which-files-are-read)). |
| `cbe host plan REPO --explain-tests` (also on `cbe generate`) | Explain test code like the rest. Without it a test file is indexed, linked to the code it reaches (`tested_by` in `cbe query`) and named in `docs/SKIPPED_TESTS.md`, which the plan writes before any model is called. An update keeps what the earlier run did. Use it when comparing CBE with a tool that explains test code ([running.md](running.md#test-code)). |

`cbe video --run-dir RUN --out DIR` makes a narrated film from a finished run's map: no model call, the script assembled from the map's own text. Options and outputs are in [videos.md](videos.md).

`cbe site --run-dir RUN --out DIR` writes a static HTML site for people from a finished run or a published example: no model call, and the Markdown pages agents read are not changed. Pages sit two levels under the top groups: a section page per group one level above the page level and a page per group at it; the groups below print as sections inside their page. The page level is the shallowest level from 2 down whose groups, at the median, fit `--page-budget` tokens (default 2,500; `--page-level N` sets it); a run made with `generate --groups files` brings its own sections and pages (its cut folders and its folder and file pages), so the budget does not move them, and each page prints its cited overview, its file roles and why it is one page. Every page has a sidebar listing every section and page (sections that are mostly test code fold into "Tests and fixtures"), a name search over pages, units, files and catalog symbols, a Where line, and the pages it uses and is used by, with calls, type uses and imports counted apart. Under each unit a folded panel lists who uses it, what it uses and the tests that reach it; `by name` marks a link that was not checked by type. The panels read `relations-data.js`, so a new caller elsewhere does not change the page of the code it calls. Each unit is printed on exactly one page. Two buttons on the top band fold the sidebar and the calls rail; the sidebar starts folded on a portrait screen (a phone, a tablet held upright) or one 760 px wide or less, the rail starts folded, and the browser keeps each choice. `DIR` must be new, empty, or one an earlier `cbe site` wrote (its `.cbe-site.json` lists the files it replaces). The site of an `--update` run also has a short page for every page the sites of the earlier runs had and this one has not, which leads to its successor, in a new folder too; pages that only another `--page-budget` or `--page-level` gave are known only in the folder that has them.

`update-graph` (deprecated in 4.6.1) swaps only the dataflow layer of a run made with a 3.x Joern graph. The run must be complete, planned with a graph, with an intact frozen context; the new graph must pass the source and quality checks, have the same `source_manifest`, and, after its dataflow nodes and edges are removed, have exactly the same nodes and edges as the old one. Otherwise the command exits 2 without changing the run. An identical graph prints `nothing to update`. Since 4.0 no backend exports dataflow, so for a new run there is nothing to swap; build a new graph and plan again (or plan with `--update RUN`).

`--build-page [TOKENS]` on `cbe generate` and `cbe host plan` (or `"build_page": true` or a token
count in the API config file) adds `docs/BUILD.md`, how to install, build, test, package,
release, integrate, configure and migrate. It is off by default, and a run without it is
unchanged. The plan reads, never from source, files up to three directories below the root
(`docs/` to any depth), skipping dependency, cache, build-output, test, fixture and example
directories and lock files, in this order and with this most per file: the root README (half of
TOKENS); build manifests at the root (`package.json`, `pyproject.toml`, `setup.cfg`, `setup.py`,
`Cargo.toml`, `go.mod`, `CMakeLists.txt`, `Makefile`, `meson.build`, `pom.xml`,
`build.gradle(.kts)`, `composer.json`, `Gemfile`, `Directory.Build.props`, `global.json`,
`nuget.config`, workspace files, `*.csproj`, `*.sln`, `*.nuspec` and similar; 4,000 tokens);
packaging, bundler and container files (`electron-builder.*`, `rollup.config.*`,
`webpack*.config.*`, `vite.config.*`, `Dockerfile*`, `docker-compose*`, `*.desktop`,
`*.appdata.xml`, Flatpak, Snap and installer scripts, `build.sh`, `build.ps1`, `publish.*`,
`release.*`; 3,000); CI and release workflows (`.github/workflows/*.yml` with release, publish
and deploy first, `.gitlab-ci.yml`, `azure-pipelines.yml` and similar; 2,500); change and
contributor notes at the root or in `.github/` (`CHANGELOG*`, `breaking-changes*`, `MIGRATING*`,
`CONTRIBUTING*`, `DEVELOPING*`, `MAINTAINING*` and similar; 6,000); manifests of sub-packages
(2,500); then Markdown, reStructuredText, AsciiDoc and text files under `docs/` or `doc/`, taken
in turn by topic (a quarter of TOKENS). A file over its share is cut after a whole line. TOKENS
defaults to 48,000 and counts the numbered lines the task sees. The text is frozen in
`host/build_inputs.json`. One `build` task, queued first and run beside the detail, writes
points under fixed topics; each point cites `PATH:START-END` line ranges of the files it was
shown, and the program refuses a citation that names another file or a line outside the shown
range (re-asked once, then the point is dropped and flagged). The facts at the top of the page
(name, version, entry points, export subpaths, `bin` commands, engines, scripts, peer
dependencies and requirements, console scripts, extras, CMake and Make targets, MSBuild target
frameworks, package ids and package or project references) are read by the program from the
manifests it parses (`package.json`, `composer.json`, `pyproject.toml`, `Cargo.toml`,
`setup.cfg`, `go.mod`, `CMakeLists.txt`, `Makefile`, `*.csproj`, `*.fsproj`, `*.vbproj`,
`*.props`, `*.nuspec`, at the root and in sub-packages); a manifest it does not parse is read
into the task's input only, and the page then says which manifests it read the facts from, or
that it has none. Each bullet names the line of the key it came from, and only a key of the same
table or object as the value: the `types` inside `exports` in `package.json` never stands for
the top-level `types`. The page ends with the files read and those it skipped, and says so when
the budget left room for none. `INDEX.md` links to it, `summary.json` has a `build_page` entry,
and the read budget counts the task under `build`. `cbe generate RUN_REPO --run-dir RUN --resume
--build-page --model MODEL` (with the run's `--base-url` and `--api-key-env`) on an existing run re-reads these files and reruns only the `build` task; every
other page renders as before.

`cbe host render --pages sections` (off by default) cuts pages as `budget` does, except that a section group, a node whose children are all leaves and at most 15, is never split into child pages: its page prints every child as a section in tree order, even past the budget, and such a page is marked `sectioned_group_kept_whole` in `RUN.md` when it is over. `--pages sections-checked` (deprecated in 4.6.1, with `cbe host name-check`: use `--pages sections`) keeps that rule except for children that passed `cbe host name-check --run-dir RUN --model MODEL [--config FILE] [--sample 10] [--threshold 0.8] [--seed N] [--workers 4]`: for each section group a `sections` render kept whole past the budget, a model is shown the subgroups' names and sampled units and sorts each unit back into a subgroup; a subgroup with at least the threshold sorted right may stand as its own page (`name_check.json` in the run directory). Use a model from another family than the one that wrote the group names.

`--explain-depth [SHARE]` on `cbe generate` (deprecated in 4.6.1: leave it out; off by default;
bare: 0.10, at most 0.15) adds one
pass after the run renders. It picks the key units, those used by the most other units in other
files, then those used at all, imported, and public; test, fixture and example files never count;
each page's most used unit comes first. At most SHARE of all units are picked. For each, the model
sees the numbered source, the units that use it and those it uses, and (Python) the facts read
from the syntax tree, and rewrites the explanation: what it does and why it exists, its key values
and conditions with line numbers `(L123)`, and how it works with those partners. A citation
outside the lines shown is removed, and a unit whose answer fails twice keeps its stored
explanation. Rewrites are stored in `host/deepen.json` and printed after the page boundary is cut,
so groups, pages, anchors and URLs stay those of the run without the pass; `RUN.md` says how many
units were rewritten, the calls are `deepen_N` rows in `calls.csv`, and `summary.json` has an
`explain_depth` entry. `cbe generate RUN_REPO --run-dir RUN --resume --explain-depth --model MODEL`
adds the pass to an existing run.

`--groups files` on `cbe generate` (off by default; the default is `--groups layers`) makes the
pages follow the repository's own folders and files, and the model no longer groups the units:
no `layer_N_K` or `overview` task is asked. A folder whose unit explanations fit 5,000 tokens is
one page, with a heading per file (and per small subfolder); a bigger folder is a section, its
subfolders are cut the same way, and the files directly in it are one page. When those files are
still over 5,000 tokens they are cut where few calls, imports, references and inheritance edges
cross between them, and only where the cut is clean: a part whose links to the folder's other
parts are not under a third of its links inside is merged back, so a folder whose files all
depend on one hub stays one long page with a heading per file. One file over 5,000 tokens is a
page of its own with its classes as headings. Every page and section says why it is one ("Why
this is one page"), with the token counts and, for a cut, the links inside and across. After the
run, one call per page asks the model for the page's name (printed as `name · path`), a
one-sentence capability, an overview of 3 to 8 sentences and one sentence per file or class; it
is shown every unit of the page with its stored explanation, the calls into, out of and inside
the page and the imports between its files from the code graph, and the numbered source of the
entry units. Every sentence cites unit handles (with a line range for a value), and the program
prints a sentence only when every handle exists, every range lies inside its unit and every
name in backticks is a unit, file or page shown or appears in the page's source; the rest are
listed in `host/forms.json` with the reason. A folder cut into several pages gets an overview
written from its pages', and the overview at the top of INDEX.md is written from the sections'.
Markdown pages name a cited unit as code with its lines (`cbe find` takes the name); `cbe site`
links it. Answers are stored in `host/forms.json` under a digest of the prompt and of the page's
source, so `--resume` asks only what has no answer and `--update` (which keeps the setting of the
run it starts from) asks again only for the pages whose units, calls or source changed, then for
the sections and the INDEX.md overview those answers change. `cbe generate RUN_REPO --run-dir RUN
--resume --groups files --model MODEL` switches a finished run to these pages without reading
the source again. `--explain-depth` still applies. The
overview calls are `forms_<page>` rows in `calls.csv` and keep the model's own thinking setting.

`--build-facts` (deprecated in 4.6.1: use `--build-page`; off unless given) is the program-only alternative to
`--build-page`: BUILD.md lists the facts the program reads, with one handler per file kind, from
`package.json`, `pyproject.toml`, `setup.py`, MSBuild project, props and solution files,
`global.json`, CI workflows (GitHub Actions, Azure Pipelines and the other names `--build-page`
reads), `electron-builder` configuration, Linux desktop and AppStream files, Dockerfiles,
bundler configs, build and publish scripts, change and migration notes, and README install
commands; it also lists the environment variables and configuration file names the source reads.
Every fact cites its file and line; no model is asked and no task is queued. The two cannot be
combined: `generate --build-facts` stops with an error when `--build-page` is given or the config
file sets `build_page`. `cbe build-facts REPO [--json] [--brief-tokens]` prints the same page (or
its facts) without a run; `--brief-tokens` reports the input of the one optional model call
that would turn the facts into a few cited sentences (`build_facts.brief_prompt`; not sent): in
the output with `--json`, else as the last line on stderr, after the deprecation line.

`cbe find --run-dir "$RUN" LIMIT` accepts the same search term as `--term LIMIT`.
`cbe query --run-dir "$RUN" "$ID"` accepts the same ID as `--id "$ID"`.
The flag forms and JSON output remain compatible. If both forms are supplied,
their values must match; omitting both is an error. Inside a mapped repository, or with `--repo REPO`, `--run-dir` can be left out: the newest finished run is read. An unknown query ID suggests
using `cbe find` first.

`summary.json` has a `basis` object, also printed under `Generation basis` in `RUN.md`.
It records the CBE version and the distinct model names found in task usage or API call records.
The model list is empty when no actual model was recorded. `source` contains the file count and
the SHA-256 of the canonical JSON list of ordered `path` and `digest` records from the plan.
`graph` is null without a graph. Otherwise it contains the frozen graph digest, backend record,
edge counts by kind, whether the graph was replaced, and the latest replacement time.

For script generation, `summary.json` records `wall_seconds` as the cumulative
running time of all process segments, excluding idle time between segments.
Each plan and resume appends a record to `runtime_environments` in
`host/state.json`: UTC time, Python version, platform, CBE version, and installed
versions of the runtime dependencies declared by the package, including extras.
An optional dependency that is not installed has a null version.
`cbe --version` prints `cbe <version>`.

A resumed detail answer can introduce a grouped unit before the responsibility
tree has been rebuilt. Flow steps for these units link to the catalog and say
`not assigned to a node`; resume the tree/system tasks to complete navigation.
Until a new system answer is accepted, rendering keeps the last accepted overview,
dependency descriptions and key flows. RUN.md notes that this overview predates
some completed modules and will update when the resumed system task completes.
Without an accepted system answer, rendering uses a mechanical overview.

## Named declaration coverage

Newly built source contexts index these declarations as `module_region` candidates, so `cbe find` can locate their names, `cbe query` can inspect their ids and ranges, and `cbe source` can print their source:

| Language | Additional named declarations |
|---|---|
| C / C++ | Object and function macros, including continuations and conditional branches; file and namespace variables (`static`, `extern`, globals, `constexpr`); C/C++ `typedef` and C++ `using` aliases |
| Go | Every name in grouped `type` declarations; package `var` and `const`, including groups |
| JavaScript / TypeScript / TSX | Ordinary top-level `const`, `let` and `var`, including exports |
| Java | Class fields and interface constants |
| Ruby | Constant assignments at file, module and class scope |

Adjacent value declarations of the same category and scope share one region when only whitespace or comments separate them. The region's name, qualified name and canonical id use the first declared name and its anchor; the other names remain searchable through the existing signature metadata, without repeating a name list in the prompt inventory or published query signature. Querying the shared id returns the run's source. A declaration with several variable names also exposes every name. JavaScript and TypeScript destructuring exposes bound names, excluding property keys and default-value expressions. Function prototypes and macro-prefixed functions do not become variable regions; function pointer variables remain eligible. An ordinary declaration enclosing an existing function, type or other declaration yields to that unit and the residual source. Type aliases are not coalesced with adjacent declarations. A typedef enclosing a struct, union or enum definition adds its alias names to that existing type unit's searchable signature instead of creating a separate region. The type keeps its original id and full byte range, including for `typedef struct { int x; } Point;`. Typedefs without a definition, such as `typedef unsigned long Size;` or `typedef struct Foo Foo;`, remain separate named regions.

Macros are indexed as written, including definitions inside functions: CBE does not expand them, evaluate conditions or synthesize calls. Ordinary C/C++ declarations require a confirmed file or namespace scope; error nodes, function bodies, parameter lists and type bodies exclude them. For ambiguous C++ `.h` files parsed as C, a C++ tree confirms declaration scope when the C tree has syntax errors; declarations whose scope cannot be confirmed remain residual source. When C++ header parsing has syntax errors, individual declarations can be assigned the wrong scope, including with `--header-language cpp`. Function-local variables (including local `static` variables), C/C++ function prototypes, C/C++ struct fields and enum members do not become additional named regions. Python assignment behavior is unchanged. A mixed JavaScript declaration such as `export const value=1, helper=()=>2` keeps the existing function unit's id and range; `value` is searchable through that unit's signature rather than receiving a separate region. New child regions can change a containing namespace/class/module's exclusive source ranges and segment ids; existing declaration canonical ids and full spans remain stable when rebuilding the same source.

## Units and the scope a name is declared in

A unit is a declaration's own line range, and the unit table (the numbered list the model reads, and the plan) has one row per symbol. CBE merges chunks into one row only when they are one declaration of one name in one scope: the overload signatures of a TypeScript function and its implementation, a Python property getter and setter, a JavaScript or TypeScript getter and setter, C++ overloads, the `::sN` segments of one long declaration (`max_segment_bytes`), and a static method with an instance method of the same name in one class. The merge key is (kind, qualified name, anonymous scope).

A declaration's qualified name is the name of what holds it, then its own name. The holder is declared in the grammar table (`GrammarSpec` in `grammars.py`), not by file or name:

| Holder | Grammars | Qualified name |
|---|---|---|
| Class, interface, struct, enum, trait, module, namespace (a block) | all | `Holder.name`, nested holders chained |
| Receiver type of a method | Go (`receiver_field`) | `A.Run` for `func (a *A) Run()`; `*` and type parameters dropped |
| `Scope::` of a definition outside its class | C, C++ (`scoped_name_kinds`) | `A.run` for `int A::run() {...}` |
| Type an impl is for | Rust (`name_fields`) | impl named `Trait for Type` (`Type` for an inherent impl) |
| Object literal, TypeScript object type | JavaScript, TypeScript, TSX (`object_kinds`) | no name; told apart by the byte where the literal starts |
| Anonymous class, enum constant or entry body | Java, PHP, Kotlin (`object_kinds`) | same |
| Unnamed class (`const A = class {...}`, `export default class {...}`) | JavaScript, TypeScript | same |
| Ruby `do ... end` or `{ ... }` block, `class << self` | Ruby | same |

In JavaScript, TypeScript and TSX an object-literal property whose value is a function (`name: () => {...}`, `name: function () {...}`) is a method unit with its own range (`property_kinds`); the literal's own lines stay with the file's module code. A TypeScript `namespace`, `module` or `declare module` block is a holder with a body (`bodied_kinds`); the statement forms PHP `namespace N;` and C# `namespace N;` are not holders, so two statement-form namespaces of one PHP file that declare one name are one unit. Two declarations of one name that this table does not separate stay one unit. A run frozen before these fields existed has no anonymous-scope field and, for Go, C++ and Rust, the old names; it keeps the units it was made with.

## Worked example: cJSON, step by step

Four files of [cJSON](https://github.com/DaveGamble/cJSON) at commit `6d9f244`, run with CBE 4.0 on Linux x86_64. Steps 1–4 run locally and make no model call. Step 5 needs a model. The outputs shown are from that run; summaries, explanations and `grp:` group IDs come from the model, so yours will differ.

1. Install CBE and check the grammars:

   ```sh
   uv tool install codebase-explorer      # or: pipx install codebase-explorer; from a checkout: uv tool install --python 3.13 .
   cbe --version    # prints: cbe 4.6.1
   cbe languages    # c, cpp, python, javascript, typescript, tsx, java and go show "available": true
   ```

2. Get the input:

   ```sh
   git clone https://github.com/DaveGamble/cJSON.git "$HOME/cbe-demo/cJSON"
   mkdir -p "$HOME/cbe-demo/cjson"
   git -C "$HOME/cbe-demo/cJSON" archive 6d9f2443ab071f86e5d9b43025a40929ec41c46c \
     cJSON.c cJSON.h cJSON_Utils.c cJSON_Utils.h | tar -x -C "$HOME/cbe-demo/cjson"
   ```

3. Check how CBE reads the source. This takes under a second here:

   ```sh
   cbe context build "$HOME/cbe-demo/cjson" --output "$HOME/cbe-demo/context.json"
   ```

   The result reports 4 files and 396 chunks, and five diagnostics: `syntax_error` for `cJSON.c`, `cJSON.h` and `cJSON_Utils.h`, and `ambiguous_language` for both headers (`'.h' is valid in c, cpp; parsed with c`). The `syntax_error` entries come from cJSON's macros; see [Known limitations](../README.md#known-limitations). Generation does not need this file, because `generate` and `host plan` freeze their own copy. Use it to see the file list, chunk count and diagnostics before you spend model calls.

4. Optional: build a code graph. With codegraph installed ([Code graph backends](#code-graph-backends)):

   ```sh
   cbe graph setup --check     # "default_backend": "codegraph"
   cbe graph build "$HOME/cbe-demo/cjson" --output "$HOME/cbe-demo/graph.json"
   cbe graph capabilities --graph "$HOME/cbe-demo/graph.json"
   ```

   The build took 3.3 seconds here and makes no model call. The graph has 192 nodes and 595 edges, its capabilities report C calls and imports `resolved`, and its diagnostics are empty. codegraph left its index in `$HOME/cbe-demo/cjson/.codegraph/`. Without codegraph or codebase-memory-mcp, the same command builds the smaller built-in `ast` graph and says so in the diagnostics (`fallback_backend_used`).

5. Generate the documents. This needs one of the following:

   - **A host agent with subagents (Claude Code or Codex).** The subagents run on your own subscription. Run `cbe-install install --host claude-code` (or `--host codex`) in `$HOME/cbe-demo/cjson`, start the agent there, and ask: "Use the codebase-explorer skill to generate documentation for this repository." The agent plans the run first and prints the file, token, module and task counts; each review finding adds one repair task later. See [Generate through a host agent](running.md#generate-through-a-host-agent).
   - **An OpenAI-compatible endpoint, an API key and a model ID.** `cbe generate` talks only to such an endpoint.

     ```sh
     cbe generate "$HOME/cbe-demo/cjson" \
       --base-url https://your-endpoint.example/v1 --api-key-env CBE_API_KEY \
       --model your-model-id --graph "$HOME/cbe-demo/graph.json" \
       --run-dir "$HOME/cbe-demo/run"
     ```

     With DeepSeek V4.1 Flash, two runs each made 6 model calls (2 reading batches, 3 grouping tasks, 1 overview) in 150 and 162 seconds and finished `complete` with `verify ok`: 199 and 175 units (the model decides which symbols to fold into one unit), 35 and 32 pages, read ratio 1.5 (the model read 1.5 times the source's tokens, the source itself once). [What a run costs](running.md#what-a-run-costs-the-earlier-table) lists larger repositories.

6. Read the result. Open `$HOME/cbe-demo/run/docs/INDEX.md`, then look up a symbol:

   ```sh
   cbe find --run-dir "$HOME/cbe-demo/run" --term cJSON_Parse --limit 3
   cbe query --run-dir "$HOME/cbe-demo/run" --id 'cJSON.c::function::cJSON_Parse'
   cbe source --run-dir "$HOME/cbe-demo/run" --id 'cJSON.c::function::cJSON_Parse'
   ```

   [Find and query](#find-and-query) shows the output of this run. Inventory IDs such as `cJSON.c::function::cJSON_Parse` come from the source, so the same four files give the same IDs.
