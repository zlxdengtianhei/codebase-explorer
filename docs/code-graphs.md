# Code graphs: what they are and what CBE uses

[简体中文](code-graphs.zh-CN.md)

**In short.**

- A code graph stores facts about code as nodes and edges. Each kind of graph answers one kind of question: which file depends on which, which function calls which, which class extends which, where a name is used.
- Since 4.0, CBE builds call, import, containment, reference and inheritance edges. All are optional; without a graph CBE still writes the map. It no longer builds control flow (CFG) or data flow.
- The edges come from one of three backends: [codegraph](https://github.com/colbymchenry/codegraph) (the default), [codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp), or a small graph CBE builds from its own tree-sitter grammars when neither is installed. Tree-sitter also cuts files into chunks and finds the symbols.
- CBE uses the graph twice: Leiden community detection on it puts files that call and import each other into the same reading batch, and a Louvain grouping of the units is a candidate hint the model may follow or change when it groups the explanations layer by layer.
- CBE does not use SCIP or language-server indexes, CodeQL, or a ranked symbol map. Section 3 gives the reasons where they were recorded.
- Call edges are the weakest part. An edge means the backend linked the call to a target in the repository; it does not prove the link is right, and a call the backend could not link has no edge at all. Section 4 lists what we know.

## 1. Graph kinds

| Kind | Question it answers | In CBE |
|---|---|---|
| Call | Which function calls which? | codegraph, codebase-memory-mcp, or the built-in `ast` graph (by name) |
| Import | Which file or package depends on which? | codegraph (no import edges from codebase-memory-mcp on our Python test); `ast` records an import by the module or path written in it |
| Contains | Which declaration holds which? | codegraph, codebase-memory-mcp |
| References | Where is a name used outside a call? | codegraph, codebase-memory-mcp |
| Extends, implements | Which type inherits from which? | codegraph, codebase-memory-mcp |
| Control flow (CFG), data flow | In what order statements run; which definition reaches which use | Not built since 4.0. Runs made by CBE 3.x with Joern keep theirs, and `cbe query --edges cfg,dataflow` still reads them. |

Every edge is stored with status `resolved`: the backends export only the calls and imports they linked. A call they could not link is left out, not stored as `unresolved`. See [Generate and query code graphs](reference.md#generate-and-query-code-graphs).

## 2. How others build code graphs

**Ranked symbol map (aider).** Tree-sitter finds where names are defined and where they are used. Files become graph nodes, and a ranking picks the most important definitions to fit a token budget (`--map-tokens`, 1k tokens by default) ([docs](https://aider.chat/docs/repomap.html), [design post](https://aider.chat/2023/10/22/repomap.html)). The ranking is PageRank in [aider's code](https://github.com/Aider-AI/aider/blob/main/aider/repomap.py). The aim is a small prompt, not a complete graph.

**Local code indexes for agents (codegraph, codebase-memory-mcp).** Both parse a repository with tree-sitter grammars, resolve names across files, and keep the result in a local database that a coding agent queries through MCP or a CLI. [codegraph](https://github.com/colbymchenry/codegraph) parses 20 languages in a Rust kernel and keeps a SQLite file in `.codegraph/`. [codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp) is a single static binary with its own index store. Both are MIT-licensed. CBE uses them as indexers only: it reads their output and does not run their MCP servers.

**Language servers, LSIF and SCIP.** A language server answers "go to definition" and "find references" precisely, per language. [LSIF](https://microsoft.github.io/language-server-protocol/overviews/lsif/overview/) stores those answers so that tools can use them without a running server. [SCIP](https://github.com/sourcegraph/scip) is Sourcegraph's newer index format for the same purpose ([announcement](https://sourcegraph.com/blog/announcing-scip)). An indexer runs per language, ahead of time, usually on a project that builds.

**Code property graph (Joern).** The [2014 paper](https://mlsec.tu-berlin.de/docs/2014-ieeesp.pdf) merges syntax trees, control flow graphs and program dependence graphs into one graph. [Joern](https://docs.joern.io/) builds such graphs for many languages and lets you query them; the [CPG specification](https://cpg.joern.io/) defines its layers, a call graph among them. CBE 2.x and 3.x used Joern.

**Query-based analysis (CodeQL).** [CodeQL](https://codeql.github.com/docs/codeql-overview/about-codeql/) extracts a relational database from the source (for compiled languages, by watching the build), and you query it in QL.

**Community detection (Louvain, Leiden).** These methods split a graph into dense groups. [Louvain](https://networkx.org/documentation/stable/reference/algorithms/generated/networkx.algorithms.community.louvain.louvain_communities.html) is a modularity heuristic. The [Leiden paper](https://arxiv.org/abs/1810.08473) shows that Louvain can return badly connected groups, even disconnected ones, and that Leiden always returns connected groups. [GraphRAG](https://microsoft.github.io/graphrag/index/default_dataflow/) builds a hierarchy of groups with Leiden and has a model summarize each one.

## 3. What CBE uses, and what it does not

- **Tree-sitter** cuts every file at syntax boundaries and finds the symbols. Every byte lands in a chunk.
- **codegraph** (default) or **codebase-memory-mcp** gives calls, imports, containment, references and inheritance. CBE runs the backend, reads its output, and gives every node its own `canonical_key` from path, kind and qualified name, so the same symbol has the same key whichever backend indexed it and the backend's own IDs are never stored. Install and lookup order: [Code graph backends](reference.md#code-graph-backends).
- **The built-in `ast` graph** is the fallback when neither backend is installed: call edges by name, imports as written.
- **Leiden** (pure Python on networkx) groups files into reading batches by their graph edges (calls, imports, inheritance, decorators), merges batches that are too small into their closest neighbor, and keeps the batches of one layer within a balance signal. Without a graph it uses import lines and directories.
- **Louvain** (networkx, fixed seed) makes a candidate grouping of the units. Edge weights come from calls and imports, shared files and directories, and similar wording. An edge into a unit is divided by `ln(e + in_degree)`, so a helper that everybody calls does not pull everybody into one module (`src/cbe/skeleton.py`). The candidate grouping is a hint for the model's layered clustering; the published tree is the model's answer.

| Route | Used? | Why not |
|---|---|---|
| Joern | No, since 4.0 | It needed Java 21 or newer and about 1.9 GB of downloads, failed on a real Kotlin repository, and its data flow was not read by the generation prompts. codegraph installs as one bundle and gave graphs with no diagnostics on the 13 repositories of our 4.0 measurements. Joern's CFG fed the detail prompts; we have not measured whether dropping it changed the explanations. |
| pyright's language server | Python only, where it is installed | It corrects and completes the backend's edges ([how](reference.md#pyright-for-python)). It needs Node.js and takes several times as long as the backend alone, so by default it runs within limits (100,000 names, 180 seconds). |
| SCIP, LSIF, other language servers | No | Design note (not measured by CBE): each language needs its own preconditions, such as a project that builds, `compile_commands.json` or a given Node version, so on an arbitrary repository the indexer often does not run. More precise where it runs. They can be added behind the same hook as pyright (`register_overlay`). |
| Own name resolution on tree-sitter | Only as the `ast` fallback | Design note: one set of rules per language to maintain; the accuracy figures other tools publish are self-reported. |
| CodeQL | No | Not recorded. |
| Ranked symbol map | No | Different goal: aider cuts a map to a token budget; CBE builds a module tree that covers every unit. |

## 4. Languages

`cbe languages` reports `call_graph: works` with backend `codegraph` for the 7 languages checked on real repositories below and `untested` for the remaining languages CBE parses. What we have checked: codegraph built graphs with no diagnostics on real repositories in Python (7 repositories), JavaScript (2), TypeScript (1), Go (1), Rust (1), C# (1) and C (cJSON, four files). Parsing and chunking work for every language CBE parses, whatever the graph (Ruby, Rust, PHP and C# need the `languages` extra; Kotlin and Swift need `languages-community`).

| Language | Checked with codegraph on a real repository |
|---|---|
| Python | yes: docker-py, jsonargparse, pint, sanic, tox, graphrag, OpenHands |
| JavaScript, TypeScript | yes: Chart.js, marktext; tsdown |
| Go | yes: beszel |
| Rust | yes: walker |
| C# | yes: FluentValidation |
| C | yes: four files of cJSON (the worked example in [reference.md](reference.md#worked-example-cjson-step-by-step)) |
| C++, Java, Ruby, PHP, Kotlin, Swift, TSX | no |

"Checked" means the build finished with no diagnostics and the graph was used in a generation; we have not measured how many calls each backend misses or links wrongly. Static name resolution in general cannot see calls through dynamic dispatch, reflection or callbacks. C and C++ files are not preprocessed by CBE's own chunking: a macro can be taken for a function, and a header with many macros is cut coarsely. Read each graph's `capabilities` and `diagnostics`, not only its size ([reference](reference.md#generate-and-query-code-graphs)). The whole flow is tested on Linux x86_64; codegraph and codebase-memory-mcp publish macOS builds, which we have not run. Other limits: [Known limitations](../README.md#known-limitations).
