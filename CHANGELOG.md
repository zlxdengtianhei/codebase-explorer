# Changelog

## 4.7.0 (2026-12-30)

Closes the remaining update-stability verification gaps from 4.6.1, tracks same-page heading anchor changes, protects carried-over page trees when a detail batch fails transiently before `--resume`, and removes the six options and commands deprecated in 4.6.1.

### Fixed

- **Surviving declarations that lose an explanation now fail verification.** When a previously published named declaration still exists in non-skipped production source and loses its explanation on `--update`, flagging it `unexplained` leaves the run `partial` and `cbe host verify` exits with code 3 instead of marking the symbol `deleted` and passing. Deleted declarations and tests moved to index-only remain excluded.
- **New named declarations are checked in new files as well as existing files.** `--update` asks for and verifies new named declarations (outside gap kinds) across both existing and newly added files, including full-batch re-reads, while keeping zero model calls for unchanged batches (including unchanged index-only batches).
- **Historical address verification checks every published `(page, anchor)` address across every round, including same-page anchor changes.** `cbe host verify` tracks `(page, anchor)` history across all prior published rounds (`C0..C(k-1) -> Ck`), records same-page heading anchor changes when grouped units split or merge in `docs/symbol_moves.json` and under `## Moved Symbols`, checks that each surviving bookmark lands on the destination unit's real Markdown heading anchor with visible body text (or has a matching redirect/moved link), and aligns absorbed sub-group heading anchors (`treename._heading_anchor`) with GitHub Flavored Markdown slugs.
- **Failed detail batches during `--update` no longer drop carried-over layers before `--resume`.** When a detail batch exhausts its retries during an update, `host_run` holds the carried-over grouping layers and overview intact until `--resume` completes all detail batches, avoiding premature regrouping and unnecessary address churn.

Measured on four upstream repositories (`walker` Rust, `tsdown` TypeScript, `docker-py` Python, `tox` Python; `explain-tests=off`, `codegraph 1.6.7`, DeepSeek V4.1 Flash, five consecutive commits `C0..C5` each, 24 steps total; Linux x86_64). Run provenance: `walker` ran twice—a first pass before the failed-batch layer-hold fix hit an upstream provider error on `C5` and exposed that bug (`C0 -> C5` named page-address retention fell to `5.78%`, `27/467`), and after fixing it `walker` re-ran from `C0` with zero provider errors (so failed-batch recovery is proven by regression tests rather than that second pass); model generation for `tsdown`, `docker-py`, and `tox` ran on the pre-fix commit with zero failed update batches and zero update resumes (execution path identical to the fixed code; initial `C0` resumed three times on `docker-py`—two retries ended with `rc=91` before a relaunched resume succeeded—and once on `tox`); after adding same-page anchor tracking, the 20 update steps (`C1..C5`) across all four repositories were re-rendered without model calls and all 24 steps (`C0..C5`) were re-verified on the final 4.7.0 code. Results: `24/24` steps passed `cbe host verify`; independent multi-round Markdown landing verification across all published `(page, anchor)` bookmarks `C0..C4 -> C5` (including same-page anchor changes) passed `19,778/19,778` named bookmarks (`22,452/22,452` including anonymous module residuals) with `0/2,339` dead links; `49/49` newly added named production declarations (`batch_table` units, excluding tests and folding two continuation slices of pre-existing `CssPlugin`: `23` in existing files and `26` in new files; `33` functions/methods and `16` non-gap declarations such as structs, modules, impl blocks, and named constants) were explained with `0` unexplained and `0` silent omissions; cumulative `C0 -> C5` named page-address retention was `92.96%` (`tsdown`, `383/412`), `95.50%` (`walker`, `446/467`), `100.00%` (`docker-py`, `854/854`), and `100.00%` (`tox`, `2,209/2,209`); five-step comparable-page unjust rewrite was `0` on `walker` (`0/256,591`, `37/55` comparable page-steps), `tsdown` (`0/268,754`, `39/61`), and `docker-py` (`0/728,537`, `101/115`), and `957/1,848,499` characters (`0.052%`) on `tox` (`345/355`, including same-page `## Moved Symbols` links). Limits: `explain-tests=off` (not a cross-tool benchmark); browser-side `moved.js` interaction, `pyright-langserver` overlay, and macOS/Windows were not part of this run.

### Removed

The six options and commands deprecated in 4.6.1 have been removed (net `src/` reduction of 2,420 lines to 27,842).

- Use `--pages sections` in place of `--pages sections-checked` and `cbe host name-check`.
- Use `--pages budget` in place of `--pages wide`. Rendering migrates both retired page settings automatically and reports the change on stderr.
- Replace `cbe host update-graph` with `cbe graph build REPO --output GRAPH` followed by `cbe generate REPO --model MODEL --update RUN --graph GRAPH`.
- Omit `--explain-depth`. Rendering uses the original explanations.
- Use `--build-page` for a build guide in place of `--build-facts` or `cbe build-facts`. This adds a model task.
- Use `cbe query` for an explanation and source or `cbe find` for ranked matches in place of `cbe ask` and `cbe ask --list`.

## 4.6.1 (2026-12-24)

Fixes to `--update`, most of them found by going through a five-commit update of tsdown symbol by symbol. Of a full run only the list of unexplained symbols changes, and only when a review had a batch written again. No command or option is removed. Six features that were hardly used or not shown to help now print a deprecation line on stderr when you use them, and the next release removes them.

### Fixed

- **An update no longer drops types and module code without saying so.** When a changed symbol shared one explanation with others (`ExeOptions` and `SeaConfig` in tsdown, the modules of a `mod.rs` in walker), the interfaces, type aliases, modules and constants among them were not asked for again and left the pages. A declaration of these kinds that was new to a file the map already had (`declare module '*?inline'`) was not asked for either. Both now get a unit, or are listed as unexplained when no answer explains them; so does what the update had kept when a `--review` has the batch written again. This can add a follow-up question to an update that adds or changes such code, or whose review asks for a repair. An update planned by 4.6.0 and finished by 4.6.1 asks for what the earlier run had explained, but not for every new declaration.
- **`cbe host verify` checks this** as `earlier_symbols_explained` and names the symbols. On an update made by 4.6.0 it finds the symbols that lost their explanation; to get them back, update again from the run before it. It does not find a new declaration that 4.6.0 left out: such a run did not note which symbols and files the earlier one had without an explanation.
- **Code the earlier run only indexed is not read again while it is the same.** A batch of nothing but types or constants that the model had left without a unit was read again by every update. When no code changed, an update now has a model read code only for a review you ask for, for the pieces of a symbol cut for length, and for functions, methods and classes the earlier run left unexplained.
- **A repair replaces the list of what its batch left unexplained.** `summary.json` and `STATUS.md` also listed the symbols that only the replaced answer had left out.
- **Dividing a group keeps a function or class together with what is declared inside it.** An update that divided a group could leave `CssPlugin` on one page and its `handler` hooks on another. The members are now marked in the question and an answer that separates them is asked again; if the last answer still does, the group stays whole. The same holds one layer up, for groups that hold parts of one function. A class or namespace too large for one group may still be divided; a class inside such a namespace then stays with its methods. An answer whose `members` is not a list of labels is asked again; a number there ended `cbe host submit` with a traceback.
- **The leftover code of a new file is not taken for code that moved.** Every file's code outside its declarations has the same internal name, so a new file could be pulled into the group of an older file whose imports had changed, and push unchanged functions out of it. Named constants that move to another file still keep their group.

### Deprecated

These work as they did in 4.6.0, with the same stdout, files and exit codes. Each use prints one line on stderr: `warning: ... is deprecated and will be removed in the next release; use ... instead`. A command line without them prints nothing new.

- **`cbe host render --pages sections-checked` and `cbe host name-check`.** Use `--pages sections`. `sections-checked` did worse than `sections` in our tree test (readings under 4.1.0).
- **`cbe host render --pages wide`.** Use `--pages budget`, the default, or `--pages sections`.
- **`cbe host update-graph`.** Build the graph again with `cbe graph build REPO --output GRAPH`, then `cbe generate REPO --model MODEL --update RUN --graph GRAPH` or `cbe host plan REPO --update RUN --graph GRAPH`. It replaced the dataflow of graphs made with 3.x; no backend has exported dataflow since 4.0.
- **`cbe generate --explain-depth`.** Leave it out. Its scores could not be told apart from the default, at 1.31 times the generation cost.
- **`cbe build-facts`, and `--build-facts` on `cbe generate` and `cbe host plan`.** Use `--build-page`, which is one model task; `--build-facts` asks no model. `cbe build-facts --brief-tokens` without `--json` still prints its JSON line on stderr, now after the warning; with `--json` the count is in the output.
- **`cbe ask`.** Use `cbe query WORDS`; for `cbe ask --list`, use `cbe find WORDS`. The warning takes the place of the line about `cbe query` that `cbe ask` printed on stderr.

A run that was rendered with `--pages wide` or `--pages sections-checked` keeps that setting when it is rendered again, without a warning. The next release will render such a run with `budget` or `sections`; `cbe host render --run-dir RUN --pages budget` (or `sections`) changes it now.

## 4.6.0 (2026-12-24)

Updates keep earlier page and symbol addresses reachable on the reading site (in one hop, or with links when a group splits), Python graphs resolve names by type by default when pyright is installed, and the query card, `stale` list and reading site expose exact relationships without touching unchanged Markdown pages.

### Added

- **Earlier page addresses stay reachable across updates.** `--update` carries `slug_map.json` and `redirects.json` forward into the new run (`host/earlier_docs.json`), flattens chained redirects (`A -> B -> C` becomes `A -> C`), drops redirects for pages that reappear, and routes loops to `INDEX.md`. `cbe host verify` adds `earlier_pages_reachable` (skips with a note when updating a pre-4.6 run without `slug_map.json`). Replaying the five-commit stress chains where pages disappeared (no page-split carry-over), redirects covered 5 of 5 vanished pages on tox and 1 of 1 on pint (`explain-tests=on`, zero-model replay).
- **Symbol-level move table and one-hop site redirects.** `--update` writes `docs/symbol_map.json` and `docs/symbol_moves.json` (one row per symbol and earlier page, pointing directly to each surviving symbol's current page; removed symbols are marked `deleted`), lists moved-out symbols in a `## Moved Symbols` section only on pages that actually lost symbols (leaving pages with no moved-out symbols byte-identical), and adds `moved.js` to the static reading site. An old `#anchor` there leads in one hop to the unit that now explains what the old one did, on another Markdown page, another page of the site or the same one; when a group was divided and several units explain its parts, the top of the page lists a link to each (`host/earlier_docs.json` keeps what every earlier unit explained). Without JavaScript only the symbols that left their Markdown page have a link, at the end of the old page. Known limit: group IDs use the first three member names, so if the same group ID is reused with different members across updates, the old anchor can show a list of links instead of jumping directly, or follow the active group if that ID is still live elsewhere (0 occurrences across the 96,608 five-commit symbol-steps checked below). The plan of an update also writes down which pages the reading site of every earlier run has at the default page budget, so those addresses answer when the site is built into a new, empty folder; pages that only another `--page-budget` or `--page-level` gave are known only in the folder that has them. `cbe host verify` adds `moved_symbols_reachable`. On five-commit zero-model replays of walker, tox and pint (`explain-tests=on`), each symbol still explained at the end was reached from its first address, with the page cuts kept and with the pages cut anew: in Markdown 556/556, 5,934/5,934 and 3,131/3,131; on the reading site, of the same 9,621, 9,560 had the address they had, 40 were one hop away and 21, from groups that were divided, were in the list of links. An earlier check followed 5 of 5 old anchors in headless Chrome.
- **Python type resolution runs by default when available (`--overlay auto`).** `cbe graph build` runs the pyright overlay automatically when Python files exist, `pyright-langserver` is installed, and the repository has at most 100,000 query sites, under a 180-second total time limit; when skipped or timed out, it keeps the base graph, leaves zero orphan processes, and prints one stderr note with `--overlay pyright` (no site limit) and `--no-overlay`. `cbe host plan` and `cbe generate` refine pre-4.6 `--graph` files under the same rule without silently overriding `--no-overlay`. Graph fingerprints include the overlay version.
- **Per-edge verification, relation kind and all call-site lines.** Edges carry `verification` (`typed` or `name`, including base edges confirmed by pyright) and `lines` (every line pyright confirmed or the backend recorded; the built-in `ast` backend records none by itself, and its edge gives way to pyright's for the same relation), so that on flask (`49943b5`, codegraph 1.6.7, pyright 1.1.414) the graph has the line of every one of the 1,971 places where pyright finds a call or another use of a symbol of another file (user, symbol and line; 1,681 before). In the same `graph.json` the call edges alone, within a file too, are 1,898 with 2,050 lines (1,702 with 1,702 under `--no-overlay`); `catalog.json` joins those between the same two symbols into 1,536 (1,340) and keeps every line. On pint 2,365 cross-file edges of the backend are marked `typed`. The marks and lines are copied into `catalog.json` with zero byte change to rendered Markdown pages.
- **`cbe stale` impact list (`possibly_affected`).** `cbe stale` uses the run's frozen graph to list direct callers, type users and tests of changed symbols alongside their page and verification state, without adding them to `stale_units`, changing the exit code, or triggering rewrites (21 of 21 affected files listed across three Python test suites).
- **Reading-site relationship panel.** `cbe site` writes `relations-data.js` separately from Markdown pages so adding a caller elsewhere does not disturb unchanged pages, adds a folded "Used by / Uses / Tests" panel under each unit (marking name-only links), and counts calls apart from type/value uses and imports in the right rail.

### Changed

- **Existing pages kept by an update tolerate up to 1.2x page budget before splitting.** Pages carried over from an earlier run stay whole up to 1.2x the budget (3,000 tokens at the default 2,500; new pages still keep 1.0x), and `cbe host verify` accepts `grown_within_band` (up to 1.2x) and `moved_symbols_listed` on a run that updates another one only; a reason it does not know is no reason. Zero-model five-commit replays (`explain-tests=on`, exploration chains used to pick 1.2x; held-out validation tracked separately): walker 500/500 (from 447/500), tox 2,481/2,488 (from 2,468/2,488), pint 1,386/1,418 (from 1,382/1,418), with unchanged pages byte-identical on 1,275 of 1,279 page-steps.
- **Type-checking stubs resolve to runtime implementations.** When pyright lands on a stub declaration inside `if TYPE_CHECKING:`, the overlay follows the base classes that are in the graph, as written in the source and in Python's method resolution order (C3), to the first implementation body, cutting pint `tested_by` wrong links from 82 to 61 and missed links from 309 to 287 while keeping all 168 hand-marked cross-file edges identical on flask, pint and tox.
- **`cbe query` separates calls from type/base/value uses.** The full text (the default, `--full`) lists every incoming and outgoing edge with all its recorded lines. The `--brief` card names at most 4 lines per caller and says how many more there are, lists what the symbol uses by name without lines, and points to `--full` when it cuts something. `?` marks an entry that was not checked by type when others were (26/26 callers across 15 sampled Python symbols, 0 type references mixed under `called from`).
- **Docs and skill aligned with actual behaviour.** Removed the inaccurate README sentence claiming detail tasks receive graph evidence, added `--overlay` usage to `SKILL.md` (998 tokens for the whole file, 827 without its header), and documented the new update files and `verify` checks. `docs/reference.md` made the same claim and no longer does, and `cbe host cost` says what its estimate counts instead of naming graph files that no task gets.

### Fixed

- **Repository paths containing `#` or `?`** could not be indexed by `codegraph` or `cbm` because SQLite `file:` URIs were assembled without escaping; now built with `Path.as_uri()`.
- **Pyright overlay hardening and speed.** Replaced hand-rolled URI checks with lookup against the graph's own file URI table, rejected non-standard JSON constants (`NaN`, `Infinity`) via `parse_constant`, and hoisted per-file cross-file symbol set construction out of the per-file loop.

## 4.5.0 (2026-12-23)

Looking up one function takes one short command, a run says before it starts what it leaves out, and the
graph of a Python repository can be corrected by type.

### Changed

- **`cbe find` lists the likeliest match first** and matches the words of a term that no entry holds
  whole; it kept the catalogue's order and searched for the whole term only. On 24 lookup questions over
  tox, pint, flask and walker the right entry came first for 16 of 16 names and 6 of 8 word questions.
  The questions were written before this change, by us, so this is a check, not a benchmark. The maps:
  tox and pint `explain-tests=off` (141 and 45 test files skipped), walker off (the tests
  inside one file), flask on (0 skipped).
- **Files git ignores are not read.** In a git checkout the files come from `git ls-files`; elsewhere
  nothing changes. `cbe graph build` reads the same list. The plan says how many were left out
  (`files_left_out`), and how many whole repositories lie in ignored folders: git does not list the files
  of those. When git cannot list the files of a checkout (a damaged index, no `git`), both commands stop
  with an error. Files behind a linked folder are not read.
- **An update cuts pages where the earlier run cut them.** Replaying five commits, the units still on
  their page address after the last were 447 of 500 instead of 377 on walker, 2,468 of 2,488 instead of
  2,435 on tox and 1,382 of 1,418 instead of 1,377 on pint, with no page over its budget
  (`explain-tests=on`, 0 files skipped; one chain each, rendered again without a model). On walker one of
  the five steps kept fewer than before, 466 of 515 instead of all.
- **A test is linked by name in fewer cases.** Names that stand only in a comment, a string or the text of a
  template, and attribute calls that cannot reach the function, now make fewer false links. Some are left:
  outside Python, comments and strings are found by rules, not by a parser. A name still counts, for example,
  after a block comment inside another one (Rust, Kotlin, Swift), in a raw string with quotes in it (Rust, C++),
  in a here-document or in a PHP `#` comment. This is about the `[name]` links, made where the code
  graph did not resolve the call; the `[call]` links are the same. On tox 700 are left of 759, on pint 516 of
  535. A wider text check found a little less: the functions for which every test file that names them in a
  call is linked went from 103 to 102 of 114 on tox and from 66 to 64 of 68 on pint. Which of the links that
  went were wrong was not counted. Maps with a codegraph graph, `explain-tests=off` (141 test files skipped
  in tox, 45 in pint).
- `cbe --help` no longer lists `ask`, `context`, `build-facts`, `graph query`, `graph capabilities`,
  `host name-check` and `host update-graph`. All seven work as before. `ask` prints one more line, on stderr.
- `docs/SKIPPED_TESTS.md` is written by the plan, not only by the render, and the plan prints a line about
  it on stderr; it marks a skipped file that production code references. Languages without their parser
  are named there too.
- `cbe stale` names symbols that are new since the map. `cbe find` with no match says so on stderr.
- The skill an agent loads for a lookup is 744 tokens; the generation procedure is a page of its own.

### Added

- `cbe query --brief`: one card with the place, the explanation, production callers and tests by file,
  callees and code. The median on the 24 questions is 613 tokens; the full text, still the default
  (`--full`), has 1,940. **The full text stays the default, because the card did not pass the line set
  before it was measured.** Claude Sonnet 5.6 answered 44 questions on tox, pint, walker and flask, once told
  to use each form; told to use the card, it did so in 24 of 44 sessions. Those 44 sessions used 8.9% fewer
  new and output tokens (95% interval -16.0% to -1.4%). With cache reads counted too it was 1.7% more, not
  clearly different (-12.1% to +17.1%), like model calls (+5.7%, -1.7% to +13.8%) and time (-0.1%, -5.8% to
  +6.3%). Two judges, neither a Claude model, scored the answers +0.001 (-0.041 to +0.041) and +0.041
  (-0.006 to +0.090) on a scale of 0 to 1; both lower ends had to be at least -0.03. On the 12 questions
  that ask who calls a symbol, the agent chose `--full` every time, so what the cuts of the card cost there
  is not known. Maps: `explain-tests=on` for 35 questions (no file skipped), off for 9 (skipped: 141 test
  files in tox, 45 in pint, the tests inside one file in walker).
- `cbe query` takes words, prints the likeliest entry and names the next five.
- `find`, `query`, `ask`, `source` and `stale` find the newest finished run when `--run-dir` is left out:
  that of the folder you are in, or of `--repo REPO`. A newer run that is not finished is passed over and named.
- `--exclude GLOB` on `host plan` and `generate`, kept by updates.
- `--update` from another worktree of the same repository, and `--update RUN --no-explain-tests`, which
  takes a map that explained its tests to one that indexes them. Run once with DeepSeek V4.1 Flash on a
  copy of a pint map made with the 4.3.0 code (`explain-tests=on`): 45 test files and 1,071 units left the
  map, the other 963 units kept their explanation word for word, and `cbe host verify` passed. The grouping
  was written again: 12 calls, 62k input and 58k output tokens. One repository, one run; nobody judged the
  new grouping.
- `cbe graph build --overlay pyright`, optional and off by default, for Python, on Linux and macOS: pyright's
  language server resolves names by type and corrects the backend's edges. On flask, pint and tox, without their
  dependencies installed, 0.970 of 168 cross-file references marked by hand were in the graph instead of
  0.482 with codegraph 1.6.7 alone, and precision was 1.000 instead of 0.988 (one annotator, 48 sampled
  functions). Links from tests: tox wrong 111 to 10 and missed 199 to 4, flask wrong 19 to 21 and missed
  43 to 16, pint missed 407 to 309 but **wrong 64 to 87**. The build took 18 to 34 s instead of 2 to 4 s.
  Whether explanations or answers get better was not measured. The option changes nothing in a graph built
  without it.

### Fixed

- With the `cbm` backend, a call lost its line number. It is kept now: the callers of 25 symbols in five
  repositories (flask, pint, tox, walker, tsdown; hand-made list of 50) went from 10 found to 47, and wrong
  ones from 3 to 6, with codebase-memory-mcp 0.13.0.
- One `cbe ask` parsed the catalogue several times; it reads it once: 1,176 ms of CPU time instead of 3,477 on
  a map of tox (`explain-tests=off`, 141 test files skipped; median of 6 lookups).
- `#[cfg(test)]` followed by further attributes left those attributes in the production text of a Rust file.

## 4.4.0 (2026-12-23)

4.4.0 explains production code only. Test code is indexed and linked to the code it reaches, and
every run says which files it skipped. `--explain-tests` brings the earlier behaviour back.

### Changed

- **Test code is not explained by default.** Test files go to no model, are on no page and do not
  change how production code is grouped; the same holds for what `#[cfg(test)]` or `#[test]` marks
  inside a Rust file, when the Rust parser is installed (`codebase-explorer[languages]`). `cbe find`
  and `cbe source` still reach them. Which paths count as tests is in `docs/running.md`; names that
  only look like tests (`response_spec.py`, `app/spec/schema.py`, `src/fixtures/loader.py`,
  `test_runner.py`) are production code.
- **An update keeps the choice of the run it starts from.** A run made before 4.4 explained its
  tests, and its updates still do. To leave them out, make a new run.
- **Measured on 3 repositories**, one run each, DeepSeek V4.1 Flash, against 4.2.1 on the same
  commits: the first map used 59% fewer tokens on tox and 65% fewer on pint, two Python repositories
  with many tests. Walker, a Rust program that had no test code at that commit, has nothing to skip:
  128k tokens against 124k. Two first maps of one later walker commit, equally without tests, used
  173k and 127k, so a single run can be off by that much. A commit that changed only tests cost no
  model call on tox and pint. This is no promise for other repositories, and nobody judged the
  quality of the explanations in this test.

### Added

- `--explain-tests` on `cbe generate` and `cbe host plan`.
- **The list of what was skipped.** The plan prints the number of files, `summary.json` has
  `explain_tests`, `tests_skipped_count`, `tests_skipped_files` and `tests_skipped_inside_files`,
  and `INDEX.md` and the entry page of `cbe site` link `docs/SKIPPED_TESTS.md`, which names every
  file.
- **`cbe query` lists the tests that reach a symbol** as `tested_by:` lines: `[call]` when the code
  graph resolved the call, `[name]` when the test calls a name that one production symbol has. A
  `[name]` link can be wrong; in 40 that we read, 2 were.

### Fixed

- Units that an older file gained in the same update now count when a new file joins its group, so
  the group no longer grows past its limit unseen.
- The token report shows the `layer_route` task as `route`, not as part of `layer`.
- The version in `plugin/.claude-plugin/plugin.json` had stayed at 2.2.0. It is the package's
  version now, and a test keeps the two equal.

### Removed

- **`cbe generate --page-briefs`** and its "How it works" sections and main flows. It was off by
  default and never showed a gain measured on its own; `--groups files` writes page overviews. A run
  made with it still renders and still makes a site, without those sections.

### Size budget

- `total_lines` goes down from 28,501 to the measured 28,199. The limits on file length, function
  length and the number of long functions do not change.

## 4.3.0 (2026-12-23)

4.3.0 changes how `--update` treats the groups of a finished map: it changes them where the code
changed instead of asking for the layers again. A first run writes what it wrote before.

### Changed

- **An update changes the grouping in place.** A new unit joins an existing group by rule, without a
  model: the group of its class or kind in its file, of its declaration, implementation or test, of
  most of what it calls and is called by, of its directory. A deleted unit leaves its group. Only the
  groups so touched go back to the model, with the text they have. A parent is asked again only when
  the text or the list of its children changed, and the overview only when a top-level group did.
  4.2 put new units in the first grouping task that had a change, and asked for every
  layer above again whenever a unit was added or removed. When more than a third of the units came
  or went, everything is still grouped again.
- **A group keeps its page address through an update**, even under a new title. Pages are still cut
  again by the token budget, so a small group can move to another page.
- **The parts of a new file share one parent group.** When only the file's directory says where it
  belongs, one short task (`layer_route`) picks the parent from the groups' titles.
- **Measured on 3 repositories** (walker, tox and pint), five consecutive real upstream commits each,
  one run, DeepSeek V4.1 Flash, both versions from the same map: after the five updates 97.1% of the
  unchanged production symbols were still at their first page address (median of the three
  repositories; lowest was walker at 75.4%), against 9.6% with 4.2.1 (lowest walker at 0%), and the 15 updates used 7.3% of the tokens 4.2.1 used. This
  does not show that new code is grouped better, and nobody judged
  the quality of the explanations in this test.
- An update can start from a run made by 4.2.

### Fixed

- **An overview that has to be rewritten and gets no answer stays the earlier one.** `INDEX.md` used
  to lose its overview; now it keeps the earlier text and `RUN.md` says so. The run stays `partial`
  until the overview is written.
- **A missing code graph tool is said on stderr.** When `cbe graph build` finds neither codegraph nor
  codebase-memory-mcp and uses the built-in parser, it prints one warning line, and so does a plan
  made with that graph. Standard output and the exit code do not change.
- `docs/videos.md` shows the film of Flask's code as a player instead of a link that asked for a
  login.

### Removed

- The two-level early stop that the in-place update replaces (`EarlyStopStats`,
  `classify_level1_delta` and `evaluate_early_stop` in `cbe.layers`), and the `slice_tokens`
  parameter of `cbe.ask.ask_report`, which nothing used. `cbe ask --lines` works as before.

### Size budget

- `total_lines` is pinned at the measured 28,501, 416 more than 4.2.2: 352 old lines are removed,
  536 lines are the new modules `placement.py` and `group_update.py`, and 232 are wiring. The limits
  on file length, function length and the number of long functions do not change.

## 4.2.2 (2026-12-23)

4.2.2 fixes a regression that 4.2.1 brought into `cbe ask`, makes the release chain test before it
publishes, and corrects what both READMEs say about other tools. Generated documents do not change.

### Fixed

- **`cbe ask` prints up to `--lines` lines of code per place again.** 4.2.1 passed the line count
  (default 40) as a token budget, so each place showed two or three lines. `--lines` is again the
  only cap on the command line, as in 4.2.0.
- **`cbe find` takes several words without quotes.** `cbe find --run-dir RUN request context` is
  the same as `--term "request context"`; it used to stop with `unrecognized arguments`. The words
  are matched as one term, as before; `cbe ask --list` matches them one by one.

### Changed

- **The benchmark adapters are no longer in the package.** `cbe eval` is now
  `python -m evaluation.adapters` in a checkout, with the same subcommands and options. The wheel
  and the source distribution no longer contain `cbe/eval`, and CI checks that.
- **A release is tested before it is published.** Pushing a version tag runs the full test suite,
  the size budget and the group-quality check, then builds, publishes to PyPI and creates the
  GitHub Release with the wheel and the source distribution attached. `scripts/cut_release.sh`
  checks a version and pushes its tag.
- **Both READMEs report the 115-question comparison and RepoDoc.** On 11 repositories the scores
  showed no difference, "no worse than CodeWiki 2.0" was not shown, and one of two readers read
  1.22 times [1.10, 1.35] the input tokens with CBE. Generation on those repositories cost US$2.24
  with CBE, US$2.52 with RepoDoc and US$22.09 with CodeWiki 2.0 (one assumed price table). They
  also say which hosts and languages are not tested, and which score goes with which cost;
  `docs/videos.md` now gives the README film's real length and size.

## 4.2.1 (2026-12-22)

4.2.1 is a maintenance release cut directly from 4.2.0 (`956b244`): it unifies model-facing length
limits on `o200k_base` tokens, fixes a self-loop weight bug in Leiden and unifies `cbe.skeleton` on
Leiden while keeping `w_dir=0.5`, normalizes a single-character dropped prefix in layer decoding
while surfacing top-level `program-made` fallbacks during verification, and updates both READMEs
with measured follow-up limits. No fresh 4-repository B1 LLM generation was re-run for 4.2.1, and
nothing here is claimed to answer better or run faster than 4.2.0.

### Changed

- **Unified model-read and model-write length limits to `o200k_base` tokens.** Model-facing limits
  now live in `src/cbe/limits.py`, calibrated on 11 repositories with `o200k_base`. Default byte,
  character, word, and numbered-line limits were replaced across `source_context`, `grammars`,
  `declarations`, `concrete_facts`, `layers`, `treename`, `group_overview`, `page_briefs`,
  `deepen`, and `ask` (for example `DEFAULT_MAX_SEGMENT_TOKENS = 8_000` in place of 32 KiB,
  `SIGNATURE_MAX_TOKENS = 100` in place of 400 characters, and `TITLE_MAX_TOKENS = 12`). Pre-decode
  and wire safety gates (`MAX_FILE_BYTES`, `MAX_RESPONSE_BYTES`, `third_party.MAX_BYTES`,
  `video.MAX_BYTES`), diagnostic HTTP log slices, narration speech-rate constants, and structural
  item counts keep their native units. Legacy `max_segment_bytes` and `slice_lines` keyword
  arguments remain accepted. On 11 frozen repositories (1,283 files), total chunks moved from
  39,014 to 39,018 (+4 chunks); only 5 files changed split points (dense lookup tables, embedded
  JSON migrations, and a long CSS test), and 1 file (`sanic/app.py`) changed overload signature
  fingerprints without moving byte boundaries.
- **Documentation synced with measured limits (`README.md`, `README.zh-CN.md`).** Both READMEs now
  report the follow-up evaluation boundaries: `--groups files` stays off by default because its
  unsupported-claim rate difference vs. baseline had a 95% upper bound of +5.625 percentage points
  (3.75% vs. 1.875%, above the +3 pp gate); 45 large-repository localization tasks and 115
  questions across 11 repositories at a 4k-token budget were both inconclusive and did not show
  token or wall-clock savings (1.22x non-cached input tokens, +40.2% median wall-clock time on the
  4k check); and the 8-repository, 64-question byte-identical-unit tree-walk ablation comparing
  `w_dir=0` against `w_dir=0.5` finished 4 wins and 4 losses (held-out 5 repositories: −1.67 pp,
  inconclusive), so default `w_dir=0.5` stays in place.

### Fixed

- **Leiden self-loop total weight and `cbe.skeleton` algorithm unification.** In
  `cbe.cluster.leiden_communities`, `total_w2` now counts self-loops as `2 * weight` so that
  `total_w2 == sum(deg.values())` (previously self-loops were counted once, inflating the null
  penalty after coarsening). `cbe.skeleton` now delegates community detection to
  `cbe.cluster.leiden_communities` instead of NetworkX Louvain, keeping default
  `Weights(w_file=1.0, w_dir=0.5, w_text=0.5, text_floor=0.25)` and `GRAIN=(5, 30)` unchanged. In
  11-repository offline checks, self-loop-fixed Leiden passed 5/5 parity checks against Louvain;
  across 8 repositories in 19/19 live default runs (`--groups layers`), `cbe host verify` exited 0
  with byte-identical unit explanations across arms.
- **Dropped unique single-letter member prefix recovery and fallback reporting.** When every member
  label in a layer task shares a single-letter prefix (for example `g1`..`g32`) and the model emits
  the bare digits (for example `"30"` or `30`) whose prefixed form uniquely exists, `layers.decode`
  now normalizes it to `"g30"` and records a flag instead of discarding the entire layer. Unknown
  IDs, booleans, mixed prefixes, cross-group duplicates, and missing members still raise
  `LayerError`. `docs.verify` and `host_run.verify_state` now explicitly report top-level
  `program-made` fallback groups via `program_made_top_level`, `warnings`, and the
  `top_level_program_made_groups_reported` check detail while keeping `ok=True` for backward
  compatibility.

### Verification notes

- **Re-checked against 4.2.0 (`956b244`) without model calls.** On B1 4-repository re-renders
  (default, `--pages wide`, `--pages group`), all `docs/*.md` pages matched 4.2.0 with zero
  differences (`RUN.md` and `--pages wide` wall-clock `updated_at` stamps behave identically to
  4.2.0 against itself); only `graphrag`'s `catalog.json` differed (114 hunks, solely
  `concrete_facts` `text`/`truncated`/`line` fields from `CONCRETE_FACT_MAX_TOKENS = 48` replacing
  160 characters). `summary.json` and `calls.csv` are not part of that render comparison. All
  50/50 sampled `::sN` `cbe source` lookups (26,444 bytes total) and 930/930 replayed CLI
  invocations (3,376,646 bytes total, 0 unequal) matched 4.2.0 byte for byte. On 12 frozen
  real-repository `skeleton.build()` runs (`q14` 8 + `B1` 4), 4.2.1 gave 12/12 exact cover and
  determinism, mean `modularity_dep_text` 0.5627 vs 0.5594 in 4.2.0, mean `in_grain_5_30_frac`
  0.8892 vs 0.8941, 4 disconnected leaves with anchors in both 4.2.0 and 4.2.1 (`1` `tox`, `1`
  `tsdown`, `2` `marktext`), and 178 vs 180 unit-only disconnected leaves. Both pytest entry points
  (1,002 passed), local CI, and `evaluation/size_budget.py --check` passed.
- **Not re-run.** Fresh B1 4-repository LLM generation was not re-run for 4.2.1.
- **Size budget.** `total_lines` is pinned at 28,909 (+374 over 4.2.0's 28,535): +279 for unified
  token limits (`src/cbe/limits.py` and module wiring), +0 net for Leiden unification, and +95 for
  prefix normalization and top-level fallback reporting (`_emit_group_signals` was extracted from
  `layers.decode` so `long_function_count` stays at 12). File and function limits are unchanged.

## 4.2.0 (2026-12-14)

4.2.0 adds two things, both off unless you ask for them: `cbe site`, a static HTML site for people
made from a finished run, and `cbe generate --groups files`, pages that follow the repository's
folders and files, each with an overview whose every sentence cites the code. `cbe site` uses the
`--groups files` sections and pages when the run has them. Without the two, runs, renders and
lookups write and print the same bytes as 4.1.1 apart from clock stamps and the help text that
lists the new command and option (see "Other changes"). Neither is on by default. Not measured
yet: how well people read with the site, and whether agents answer better with the
`--groups files` pages; what is measured is given in each entry, and nothing here is reported as
better than 4.1.1.

### New, off by default

- **`cbe site --run-dir RUN --out DIR`.** Writes a static HTML site for people to read from a
  finished run or a published example; no model call, and nothing is written outside `--out`.
  The Markdown pages agents read do not change. The site is a two-level wiki with the whole
  contents on the left: a section page per group one level above the page level and a page per
  group at it, the groups below printed as sections inside their page, sections that are mostly
  test code folded into "Tests and fixtures", a name search over pages, units, files and catalog
  symbols, a Where line, and the pages a page calls into and is called from in a rail on the
  right. The page level is the shallowest level from 2 down whose groups, at the median, fit
  `--page-budget` tokens (default 2,500; `--page-level N` sets it); the first site written into
  a folder records its level and later renders into that folder keep it unless `--page-level` is
  given. Not measured yet: how well people read with it. It is not run unless asked for.
- **The contents and the rail fold.** Two buttons on the top band fold and open the contents
  column and the calls rail, and the browser keeps each choice. The rail starts folded. The
  contents start folded on a portrait screen (as tall as wide or taller) or one 760 px wide or
  less, and open on a landscape screen wider than that. Checked in headless Chrome with an empty
  browser profile on a page with a calls rail, in a site of 75 HTML files: at
  390x844, 768x1024, 834x1194 and 1024x1366 the contents started folded (before this change only
  390x844 did); at 1440x900, 1024x768 and 1920x1080 they started open. At every size a click on
  Contents followed by a reload kept the choice, and turning a 1024x1366 screen to 1366x1024
  opened the contents without a reload. A portrait screen keeps its own choice, so a choice made
  on a desktop does not open the contents on a phone. With JavaScript off both stay open and the
  buttons do nothing.

- **`cbe generate --groups files`.** The pages follow the repository's own folders and files,
  and the model no longer groups the units: no `layer_N_K` or `overview` task is asked. A folder
  whose unit explanations fit 5,000 tokens is one page with a heading per file; a bigger folder
  is a section whose subfolders are cut the same way. The files directly in it are cut where few
  calls and imports cross between them, and only where the cut is clean (a part's links to the
  folder's other parts are under a third of its links inside); otherwise they stay one long page
  with a heading per file. One file over 5,000 tokens is a page with its classes as headings.
  Every page and section prints "Why this is one page" with its numbers. After the run the model
  names each page and writes its overview: one call per page, one per cut folder (written from
  its pages' overviews) and one for the repository (written from the sections'). A page's call
  shows every unit on it with its stored explanation, the calls into, out of and inside the page,
  the imports between its files and the entry units' numbered source. A sentence is printed only
  when every citation and every name in backticks resolves; `host/forms.json` lists the rest.
  `--resume` asks only what has no answer, `--resume --groups files` switches a finished run
  without reading the source again, and `--update` keeps the setting and asks again only for the
  pages whose units or source changed. It cannot be combined with `--page-briefs`. Off unless
  given; the default stays `--groups layers`.
  - For people (`cbe site` on such a run): the sections are the cut folders and the pages are
    folders, a folder's own files, or one big file, titled `<name> · <path>`. Each page prints its
    overview with every cited unit linked to where it is printed, one sentence per file or class,
    and why it is one page. A run without the option gets the same site as before.
  - For agents (the Markdown pages): one page per folder or file, `# <name> · <path>`, the Files
    line, the cited capability and overview (cited units as code names with their lines, which
    `cbe find` takes), "Why this is one page", the four pages it is most called from and calls
    into, then a heading per file, subfolder or class with its cited role, then the unit
    explanations, which are the same text as without the option. INDEX.md opens with the
    repository overview, its citations linking the sections. `catalog.json` nodes carry the
    path, files, reason and overviews.
  - Measured on one run each of two repositories of the benchmark (with README and docs removed,
    DeepSeek V4.1 Flash), against the 4.1.1 default run of the same snapshot: A, a JavaScript and
    TypeScript charting library (731 source files, 513k source tokens, 2,926 units), and B, a Python
    retrieval-augmented generation pipeline (439 files, 283k tokens, 2,139 units). Of the sentences
    the model wrote for pages, 95.1% (1,038 of 1,092, A) and 92.1% (722 of 784, B) passed the
    citation check and were printed; the section and INDEX.md overviews kept 25 of 25 and 28 of 28
    (the same answers checked again after the check was made to drop a sentence with any citation
    that does not resolve; on B that changed four section and repository prompts, which were asked
    again). A page holds one folder at the median (default pages: 2); the pages that show more than
    one folder show subfolders of their own folder as headings. No folder was cut by links on either
    repository: A's core folder (21 files, 15,964 tokens of explanations) and two others had no
    clean cut and are one page each with a heading per file. A has 32 pages in 6 sections (default:
    119 pages) and B 46 in 7 (default: 67). The pages are longer: Markdown per page at the median
    4,008 tokens, the largest 18,152 on A (default 595 and 2,484) and 2,299 and 6,496 on B (default
    1,226 and 2,498); all pages together 165,117 against 125,173 and 128,056 against 82,788. The
    overview pass of a fresh run took 264k input and 262k output tokens on A (197k of the output is
    thinking) and 308k and 267k (215k thinking) on B, where the default run's layer and overview
    tasks took 160k and 193k, and 104k and 113k (the default runs went through another route first,
    so the token counts are close but not on the same provider).
  - Not measured yet: whether agents answer better or worse with these pages, whether the pages
    cover less, whether the overviews are wrong less or more often than `--page-briefs`, and
    whether people find things faster. That measurement decides whether it becomes the default.

### Other changes

- Without `cbe site` and `--groups files`, the other commands print and write the same bytes as
  4.1.1. A run of FluentValidation made with 4.1.1 was put through `cbe host render`, `host render
  --pages sections`, `host render` again, `host verify`, `host status`, `cbe find`, `cbe ask` and
  `cbe stale`, once with 4.1.1 and once with this version, from the same copy of the run at the
  same path: of the 309 files of the run folder after that (docs/, catalog.json, summary.json,
  calls.csv and the host records), 303 matched byte for byte and 6 differed only in wall-clock
  stamps (`updated_at` in catalog.json and docs/redirects.json; times in STATUS.md, progress.log,
  host/events.jsonl and host/state.json). The printed output of those eight commands was the
  same, and so was every `--help` except the top-level one, which lists `site`, and
  `generate --help`, which lists `--groups`. One whole `cbe generate` with the same stand-in model
  answers on a small repository wrote 33 files: 26 the same bytes, 6 differing only in clock
  stamps and `summary.json` in its wall-clock seconds. `cbe site` on that run wrote the same 59
  files byte for byte before `--groups files` was added and after.
- Re-rendered with 4.1.1 and with 4.2.0 (default, `--pages wide` and `--pages group`), four
  finished runs of the benchmark wrote the same `docs/` and `catalog.json` byte for byte, apart
  from the render time that `--pages wide` writes into two files on every render (4.1.1 against
  itself differs the same way); summary.json, calls.csv and the files that carry wall-clock times
  were not part of this comparison. `cbe source` printed the same bytes for 50 sampled segment IDs.
  Of 930 replayed `cbe` lookups from agent sessions, 905 printed the same bytes; the other 25 (23
  distinct) were usage errors whose message lists the subcommands, which now include `site`.
- Size budget: the `total_lines` limit is pinned at 28,535 (+2,204 over 4.1.1's 26,331): +757
  for `cbe site` (`src/cbe/site/` and 6 lines of wiring in `cli.py`) and +1,447 for
  `--groups files` (`src/cbe/file_groups.py` 498 lines, `src/cbe/group_overview.py` 612, the
  rest wiring in `docs.py`, `host_run.py`, `generate.py`, `run_report.py`, `model_settings.py`,
  `cbe site` and `cli.py`). The file and function limits are unchanged, and no new or changed
  function passes the 120-line threshold (the count of such functions stays at 4.1.1's 12).

## 4.1.1 (2026-12-14)

4.1.1 fixes a stop in `cbe generate --resume`, the line ranges in one `cbe host next` prompt and
the grouping prompts, and corrects two descriptions. The grouping prompt fix changes the default
grouping prompts; measured against 4.1.0, we cannot tell the two apart (see its entry).

### Fixed

- **`cbe generate --resume` no longer stops with `internal error: missing key`** after a grouping
  task that had failed, and had been replaced by a program-made grouping, is answered on a later
  run. The answer brings new group IDs while the layers above and the overview still point at the
  program-made groups. When a layer changes under layers that were already built, those layers and
  the overview are now dropped and asked again (the run log records it), and no layer is rendered
  above one whose tasks are still out. Seen on one repository (jsonargparse); a copy of that
  stopped run, replayed without a model, now goes past the step where it stopped.
- `cbe host next`: the gap-fill prompt lists the line range of every segment of a long symbol, not
  only the first.
- **The grouping prompts now print the call counts they were built to carry:** on the first layer,
  the calls inside each candidate; from the second layer on, each group's calls out and calls in
  from the other groups in the same task. 4.0 and 4.1.0 computed these lines but never printed
  them. This changes the default grouping prompts (rebuilt from one finished run, the text of all
  its grouping prompts grew by 12%). Measured on CodeWikiBench (the four repositories the README
  names, README and `docs/` removed; one generation per version with DeepSeek V4.1 Flash; judges
  GLM 5.3 Flash and MiMo v2.6 Flash, one pass each; 0–100), 4.1.1 minus 4.1.0: +0.70 [−1.43,
  +2.70] for the mean of the two judges (GLM −0.96 [−4.18, +2.23], MiMo +2.36 [−0.31, +5.42]),
  cannot tell apart. We had set beforehand that the change would be left out if it scored worse
  (the 95% interval below zero and the point estimate below −2); it did not. A rubric score says
  which topics a page covers, not that the page is better written.
- `RUN.md` no longer says that a group with no calls inside is noted. The `mustlink.py` docstring
  and one test now describe a split of a must-group set as handled since 4.0: the answer is
  accepted and the split is kept as a `split_mustlink` signal.
- Size budget: the total of `src/` is pinned at 26,331 lines for these fixes.

## 4.1.0 (2026-12-13)

4.1 adds optional page modes, two optional generation passes, a program-only build page and an
optional lookup command, and fixes a stop in `cbe generate` (see "Fixed"). Every addition is off
unless you give it. Without them, re-rendered
pages and catalogue and the replayed lookups matched 4.0.1 byte for byte except for two kinds of
difference, both listed with their counts at the end of this section. None of them is on by
default because none of them passed the line we set before measuring it; each entry gives its
reading, and "cannot tell apart" means the reading did not pass that line (for most, the 95%
interval crosses zero). `host_run.py` is split into smaller modules with no change in behaviour.

### New, off by default

- **`cbe host render --pages sections` and `--pages sections-checked`.** `sections` keeps a group
  whose children all hold the code (at most 15 of them) on one page, one section per child in
  reading order, even past the page budget; other pages are cut as before. `sections-checked`
  first runs `cbe host name-check --model MODEL`, where a model sorts sampled units back into the
  subgroups by their names, and lets a subgroup whose name sorted at least 80% of its units right
  stand as its own page. Measured with a tree test (a model walks the page tree to the page that
  prints a target unit; DeepSeek V4.1 Flash, 3 passes; 40 tasks on the 5 repositories the mode was
  designed on, 24 on 3 held-out ones): `sections` minus the default +3.3 points [−4.2, +11.7] and
  +6.9 [−1.4, +15.3] held out, cannot tell apart; `sections-checked` minus `sections` −10.0
  [−18.3, −3.3] and −9.7 [−18.1, −2.8], worse. Mean page tokens of a `sections` render against the
  default render: 1.3 to 2.1 times on the 7 of the 8 repositories that have a section group over
  the budget, 1.0 on the eighth.
- **`cbe generate --explain-depth [SHARE]`.** After the run, rewrite the key units (most used from
  other files, at most SHARE of all units; bare: 0.10, cap 0.15) with their values, conditions and
  partners, citing line numbers; groups and page boundaries do not change. On CodeWikiBench
  (the four repositories the README names, README and `docs/` removed; DeepSeek V4.1 Flash; judges
  GLM 5.3 Flash and MiMo v2.6 Flash; 0–100), against the same runs without it: +0.09 [−1.76, +2.30]
  and +1.46 [−0.33, +3.61], cannot tell apart; 1.31 times the generation cost. The pass was
  designed on these four repositories; no held-out repository was measured. A rubric score says
  which topics a page covers, not that the page is better written.
- **`--build-facts` and `cbe build-facts REPO` (experimental).** BUILD.md from facts the program
  reads in build manifests, packaging, CI and change-note files, each with its file and line, with
  no model call; the alternative to `--build-page`, not a layer on it: `generate --build-facts`
  stops with an error when `--build-page` is given or the config file sets `build_page`. Not
  judged on its own; it was measured together with `--page-briefs` (next entry).
- **`cbe generate --page-briefs`.** After the run, a short "How it works" section on each page
  (what the part is for, the flow across its units from the call graph, key values and conditions
  with line numbers from its entry units) and a "Main flows" section on INDEX.md; groups, page
  boundaries and unit explanations do not change. With `--build-facts`, on the same CodeWikiBench
  setup, against the same runs without both: on the four repositories it was designed on, +0.58
  [−0.74, +1.91] (GLM) and +3.53 [+0.92, +6.57] (MiMo); on three held-out repositories
  (git-credential-manager, ml-agents, puppeteer), +2.97 [+0.27, +6.20] and +0.50 [−2.55, +3.64].
  We had set beforehand that both judges' lower bounds must be above zero on the four; GLM's is
  not, so we cannot tell the two apart. Against CodeWiki 2.0 in the same judging batch (the four
  repositories), CBE was −4.54 [−6.89, −2.46] without the passes and −2.48 [−4.22, −1.01] with
  them: a smaller gap, still behind. Generation cost: 1.20 times over all seven repositories
  (1.16 on the four). As above, the rubric score
  says which topics are covered, not that the page is better written.
- **`cbe ask WORDS` and `cbe ask --list`.** `ask` prints the few places most likely to answer,
  with their numbered code, in one call, and names the third-party packages the printed code
  imports as not in this checkout. `ask --list` prints the matches without code: name and ID hits
  rank above prose and edge hits, a term no entry holds whole matches entries holding every word,
  module-code pieces with one summary are folded, and the list ends with the likely answer places
  and a next step. `cbe find`, `cbe source` and `cbe query` print as in 4.0.1. Measured only as
  part of a larger change that also altered plain `find`, INDEX.md and the output of `source` and
  `query` (4.1 does not ship those parts; `ask` alone was not measured): on the 87-question reader
  benchmark, reader input tokens without cache reads, that change divided by 4.0.1, were 0.974
  [0.925, 1.023] (Mistral Large 4) and 0.881 [0.824, 0.943] (Qwen3.8 Flash); answer score
  differences +0.0016 [−0.0251, +0.0306] and −0.0005 [−0.0286, +0.0261]. We had set an upper bound below 0.85 as the line; neither reader reached it.

### Fixed

- **`cbe generate` no longer stops with `partial: source_not_embedded` when a batch that holds no
  function, method or class is judged ungrounded.** 4.0.1 then built a gap-fill prompt with no gaps
  and no source; its own check before sending refused that prompt, and every `--resume` took the
  same path. This stopped runs on three public repositories (mermaid, nlohmann/json, x64dbg),
  most often on header-file segments that hold only declarations. Such a batch is now
  asked again whole, with its source. If a gap-fill prompt still carries no source, that one task
  is closed with its remaining gaps marked unexplained and listed under `gap_fill_unsourced` in
  `STATUS.md`, and the run goes on. On copies of the three stopped runs, the rebuilt prompts carry
  15,630 to 20,081 source tokens where 4.0.1 carried 0; a resumed x64dbg run went past the batch
  where it had stopped.
- A gap-fill prompt that `cbe generate` builds for a symbol long enough to be cut into segments now
  carries every segment, not only the first. (`cbe host next` still lists only the first segment
  line range in that case, as in 4.0.1.)

### Other changes

- `host_run.py` is split by what changes on its own into `run_records.py`, `layer_tree.py`,
  `carry_over.py`, `detail_answers.py` and `run_report.py`; long functions in `delta.py`, `cli.py`
  and elsewhere are split; 51 lines of code nothing called are removed. Help texts, re-renders and
  a replayed `--update` were compared before and after: no change.
- Size budget: the file and function limits are back at the 3.3.0 budget (2,320 lines a file, 220
  a function, at most 12 functions over 120 lines; 4.0.x had 2,705, 275 and 23); the total of
  `src/` is pinned at 26,304 lines (4.0.1: 23,300) for the optional modules above and the fix.
- **Without the new options, compared with 4.0.1:** the runs of the four repositories above were
  re-rendered with both versions. Default pages and `--pages group`: every page, the catalogue and
  `RUN.md` byte-identical (8 of 8 renders). `--pages wide`: `catalog.json` and `docs/redirects.json`
  differ in their `updated_at` render time, as they do when 4.0.1 renders the same run twice;
  with that field masked, all 4 renders are identical. The 50 segment IDs of the 4.0.1 check:
  50 of 50 byte-identical. The 930 replayed `cbe` calls of that check: 905 byte-identical; the
  other 25 (23 distinct calls) are `find` calls that 4.0.1 also rejects (24 multi-word, 1 with
  the unknown option `--exact`), with the same exit code and error sentence, and differ only in
  argparse's top-level usage line, whose list of subcommands now includes `build-facts` and `ask`.

## 4.0.1 (2026-12-12)

A fix release: `cbe source` and `cbe query` printed far more code than the ID asked for. A lookup
prints the lines 3.3.0 printed again; the one new switch, `--whole-file`, keeps the old whole-file
output reachable.

### What 4.0.0 did wrong, and what it cost

- **A segment ID printed its whole class.** A long class is cut into segments (IDs ending in
  `::s0`, `::s1`, …). 4.0.0 parsed the live file again, found the declaration by name and
  printed all of it: on a benchmark repository, `src/core/core.controller.js::class::Chart::s0` (lines
  103–112 in the map) printed the whole 1,160-line class with `source` and 1,241 lines with
  `query`; 3.3.0 printed lines 103–112. Now a segment prints its own lines. While the file is
  unchanged since the map was made (same SHA-256 as in the catalogue), any ID prints
  exactly the lines the map recorded, as 3.3.0 did; when the file changed, the symbol is found
  again in the live file as in 4.0.0, and a segment moves with its class.
- **A file path printed the whole file.** `cbe source --id FILE` and `cbe query FILE` now list
  the file's units with their lines; `cbe source --id FILE --whole-file` prints the file. A
  file with a single unit prints that unit. The live file must exist either way.
- **A member of a long class fell back to its file.** `cbe query path::method::Class.member`
  for a class cut into segments did not find the class (its ID ends in `::s0`) and answered
  with the whole file's list of units around the member's lines (44 KB on one tox query). Now
  it answers with the class's explanation and the member's lines.
- **A range outside the live file printed the whole file.** When a recorded range no longer
  fits a file that shrank, `source` and `query` now stop with an error that points to
  `cbe stale`.
- **Effect on 4.0.0 users:** readers and coding agents that looked code up through `cbe` read
  whole classes and files where they asked for a few lines. Replaying the 930 `cbe` calls of the
  first round of our 87-question reader benchmark (no model call): 6 printed more than 20 KB
  with 4.0.0 (the largest 44 KB) and 2 with 4.0.1, both a `query` of a long function or of one
  with many callers; in all, 4.0.1 printed 10% fewer bytes. On 50 random segment IDs from 12
  repositories, 4.0.1 printed the same lines as 3.3.0 for all 50 (685 lines), 4.0.0 for 1
  (8,474 lines). The maps themselves (pages, catalogue, explanations) are unchanged and need no
  regeneration.

### Other changes

- `cbe find` shows a unit once: a match whose symbol belongs to a unit already listed (another
  segment of the same class, a member folded into it) is left out.
- `cbe languages` reports `call_graph: works` only for the languages whose codegraph graphs we
  have checked on real repositories (C, Python, JavaScript, TypeScript, Go, Rust, C#) and
  `untested` for the rest of codegraph's list (C++, Java, Ruby, PHP, Kotlin, Swift, TSX).
- README: CodeWiki 2.0 also updates incrementally; CBE's update is smaller in absolute tokens.
  The −3.8-point result against CodeWiki 2.0 on the four rubric-scored repositories is for CBE
  without `--build-page`. `docs/reference.md` no longer shows a 3.x ID. Two source comments that
  pointed at an internal review file are gone.

## 4.0.0 (2026-12-12)

4.0 replaces the code graph, reads source for lookups from the working tree, and updates a map
after a commit instead of regenerating it. Measured against CodeWiki 2.0 with the same model
(DeepSeek V4.1 Flash) on the same 12 repositories: about 1/12 of the generation cost
(US$2.65 against US$31.00, both priced from one assumed price table, not invoices) and
4 to 25 minutes per repository against 38 minutes to 4 hours 18 minutes. Readers' answer
scores could not be told apart from CodeWiki 2.0's or from source alone, and on CodeWikiBench
CBE scored 3.8 points lower (95% interval −6.65 to −1.37 on 0–100); see the README, "How well
it works", for the conditions.

Against 3.3.0 on the same four CodeWikiBench repositories (two judges, 0–100), 4.0 scored +2.23
(95% interval −0.80 to +5.60): no measurable difference either way. 3.3.0 built its graph with
Joern (marktext without a graph), and each side was generated once.

### Breaking changes

- **Joern, Grimp and dependency-cruiser are gone; the graph comes from codegraph,
  codebase-memory-mcp or a built-in tree-sitter graph.** `cbe graph build --backend
  auto|codegraph|cbm|ast` (default `auto`: codegraph, then codebase-memory-mcp, then `ast`).
  codegraph is found through `--codegraph-bin`, `CBE_CODEGRAPH_BIN`, `PATH` or the CBE cache;
  codebase-memory-mcp through `--cbm-bin`, `CBE_CBM_BIN`, `PATH` or the cache. Neither is
  bundled or downloaded: install them yourself (README, "Code graph").
  - Removed options: `cbe graph setup --force` and `--with-java`; `cbe graph build --joern-home`,
    `--joern-heap`, `--depcruise-bin`, `--max-methods`, `--with-dataflow`,
    `--max-reaching-defs`, `--max-paths-per-method` and `--dataflow-path-method`. Removed
    environment variables: `CBE_JOERN_HOME`, `CBE_DEPCRUISE_BIN`. Removed extra: `graphs`
    (Grimp); installing `codebase-explorer[graphs]` now only warns that the extra is unknown.
  - `cbe graph setup` downloads nothing any more. It reports which backends are available and
    their versions; `--check` exits 2 when neither codegraph nor codebase-memory-mcp is found.
    New: `--codegraph-bin`, `--cbm-bin`; `cbe graph build --full` rebuilds the backend's index.
  - New graphs have call, import, contains, references and extends (and `implements`) edges,
    and no CFG or dataflow. Every stored edge is one the backend linked (`resolved`); a call it
    could not link is left out rather than stored as `unresolved`. `cbe query --edges cfg,dataflow`
    and `cbe host update-graph` still work on runs made with 3.x graphs.
  - codegraph keeps its index in `.codegraph/` at the repository root (with its own
    `.gitignore`); CBE runs it with telemetry off.
- **Symbol IDs no longer end in a byte offset.** An ID is now the path, kind and qualified name
  (`cJSON.c::function::cJSON_Parse`, was `cJSON.c::function::cJSON_Parse::33515`), so it does not
  change when code above it moves; same-named declarations in one scope get a short hash suffix.
  IDs saved from 3.x runs do not resolve in a 4.0 run of the same code. Existing runs keep their
  own IDs.
- **`cbe source` and `cbe query` read the working tree, not the frozen snapshot.** They parse
  the file again with tree-sitter and find the symbol by name and scope, so the printed lines
  follow code that moved. They no longer check the frozen SHA-256 and never fall back to
  `context.json`: when the recorded repository (or `--repo PATH`) cannot be read they exit 2
  with `SourceUnavailableError`. New: `--repo PATH` on both, `--docs-only` and `--context N` on
  `query`. `query` prints a `live_source` slice and, in `--json`, `live_ranges` and a
  `fact_check` of the values its explanation names. A published example prints source only
  with `--repo` pointing at a checkout.
- **Reading batches are planned differently.** Files are grouped into reading batches by Leiden
  community detection on the graph's call, import and inheritance edges (on import lines and
  directories without a graph), tiny batches are merged into their closest neighbor, and the
  batches of one layer are balanced by prompt tokens. A new plan of the same repository gives
  different batches and task counts than 3.3.0.
- **Machine-readable output changed.**
  - `cbe languages`: each language no longer has `joern_frontends`, and `call_graph` is
    `{"status": "works", "backend": "codegraph"}` for every language (was a Joern-measured
    status: `works`, `partial` for C#, `known_failure` for Kotlin, `needs_tool` for PHP and Rust,
    `untested` otherwise, some with a `note`).
  - `summary.json` and `state.json`: `explain_length` has `over_signal` and `truncated`;
    `asked_again` and `units_asked_again` are gone, because a long explanation is no longer
    asked again.
  - `cbe graph setup`: the JSON has `default_backend`, `backends` (each with `available` and
    `version`), `overlays` and `missing`, instead of `platform`, `joern`, `java`,
    `java_rejected`, `missing`, `cache_dir` and the pinned versions. It exits 2 only with
    `--check` when neither codegraph nor codebase-memory-mcp is found; it used to exit 2 whenever
    Joern or Java was missing, and on a failed download.
- **`cbe stale` judges per symbol, not per file.** It compares each symbol's signature, body
  (comments and whitespace ignored) and outgoing calls, reports moved symbols as moved, and
  its summary line now reads `judged per symbol via triple-hash delta`.

### Added

- **Build page reads what carries the build story when there is no README or `docs/`.**
  `--build-page` now also reads sub-package manifests, .NET project files (`*.csproj`,
  `*.sln`, `Directory.Build.props`), packaging and bundler configuration (`electron-builder.yml`,
  `rollup.config.js`, `webpack*.config.js`, `Dockerfile`, `*.desktop`), CI and release
  workflows, and change and migration notes (`CHANGELOG`, `breaking-changes`, `MAINTAINING`).
  The page gains "Release and deploy" and "Configure" topics; the program also reads export
  subpaths, `bin` commands, engines and MSBuild target frameworks, package ids and references.
  The default budget is 48,000 tokens. `cbe generate REPO --run-dir RUN --resume --build-page
  --model MODEL` (with the run's endpoint options) redoes only this
  page on an existing run. On four benchmark repositories with README and `docs/` removed
  (generation with DeepSeek V4.1 Flash), the old page read 0–5,748 of its 24,000 tokens (none on
  the .NET repository). On CodeWikiBench there (0–100), adding the 4.0 page to the same run,
  against the run without a build page, scored +2.85 [+0.46, +5.94] (GLM 5.3 Flash) and
  +1.30 [−2.12, +4.75] (MiMo v2.6 Flash); the old page against no page had scored −0.13
  [−1.28, +0.84] (GLM 5.3 Flash) and +2.44 [−1.02, +6.17] (Mistral Large 4). We set beforehand
  that both lower bounds must be above 0, so we cannot tell the run with the page from the run
  without it, and `--build-page` stays off by default. Of the 10
  newly scored items checked against the source, 7 were right, 2 partly right and 1 wrong.
  The rubric is written from each project's own documentation, so a higher score shows that
  those topics are covered, not that the page is better written.
- **Update a map after the code changed.** `cbe host plan . --update RUN` (and `cbe generate .
  --model MODEL --update RUN`) plans a new run from an earlier one. A detail unit is kept when every id it
  covers has the same source text; a reading batch whose units are all kept needs no subagent,
  and a batch with some kept asks only for its changed and new symbols (and changed module code)
  with only their source. The earlier grouping layers and overview are kept; once every detail
  batch is back, only the layer-1 chunks whose units changed and the layers above them are asked
  again. A run with nothing changed calls no model. Kept tasks carry no usage into the new run.
  Measured on 8 repositories with their next 1 or 2 real upstream commits (DeepSeek V4.1 Flash,
  one update and one full regeneration each): a median of 0.217 of the full run's tokens
  (95% interval 0.115 to 0.335) and 0.486 of its wall clock (0.354 to 0.583); every updated run passed
  `cbe host verify` and 96% to 99.9% of explanations were carried over.
- **`--pages wide`** for `cbe host render`: pages cut by the same token budget with fewer
  navigation levels. `default` and `group` pages are byte-for-byte unchanged (pinned by a test).
- **Redirects for renamed pages.** When a re-render or an update renames or removes a page,
  `docs/redirects.json` and a stub at the old path point to the new page. A re-render that changes no
  redirect writes the same file.
- **Fact check across languages.** Constants, class attributes, dictionary and object defaults
  and parameter defaults are read from live source in Python, JavaScript, TypeScript, TSX, Go,
  Java, C and C++ (was Python only) and compared with the values an explanation names.
- **`cbe eval`**: `cbe eval contextbench` scores File, AST-block and line F1 against
  ContextBench Verified with no judge model; `cbe eval l0` records tool calls, source-open rate
  and hit rates for a fixed question set; `cbe eval list` lists the adapters.

### Changed

- **Detail length is a signal.** A long explanation is kept as written and counted
  (`explain_length.over_signal`); it is never sent back for a shorter one and never cut.
- **Group size, linked sets split across groups, and summary and title length are signals too.**
  A layer answer is asked again only when it does not partition its members; the other shape
  findings are recorded, not re-asked.
- Prompts for each role (detail, layer, overview, query) come from one guidance table, so the
  methods and judgment criteria they state no longer contradict each other.
- Docs, the skill and the `cbe-writer` agent describe the soft signals the program applies
  (group size, split linked sets, summary and detail length) instead of re-asks it no longer makes.

### Fixed

- **`--update` asks for the module code of a file the earlier run did not have.** Before, new
  files' module-level code stayed unexplained after an update (6 module-level code units in new
  files on walker and 30 on beszel in our measurement), while a full run explained them.
- `--update` compares with the earlier layers only once every changed batch is back, and
  compares every id a unit covers.
- **Tree: a group of one beside other groups no longer crashes `submit`** (`internal error:
  missing key <unit id>`); the promoted group keeps its units.
- **Status: `submit` no longer reports `complete` while grouping layers or the overview are still
  to come.**
- `cbe stale` maps section-suffixed unit IDs (`::s0`, `::s1`) to their units; answer-time
  grounding skips file names written in backticks.

## 3.3.0 (2026-11-28)

- **Units: function-valued object properties, and the scope a name is declared in.**
  - *Now a unit:* in JavaScript, TypeScript and TSX, an object-literal property whose value is a
    function (`name: (a) => {...}`, `name: function () {...}`) is a method unit with its own line
    range, the same as the shorthand `name(a) {...}`. The literal's own lines stay with the
    file's module code, so the first shorthand method of a literal no longer takes the
    `export default {` head and no longer covers the whole literal (`chartjs`,
    `src/plugins/plugin.decimation.js`: `destroy` was L197-286 and `beforeElementsUpdate` was no unit).
    Also new as declarations: TypeScript `namespace`, `module` and `declare module` blocks
    (as in C++ and C#, the block's own lines are `module_region` rows between its members), and
    TypeScript `class` expressions (as in JavaScript).
  - *No longer folded:* the inventory used to merge chunks by bare name, so two declarations of
    one name in different scopes were one unit, explained once (flask: `open_session` of
    `SessionInterface` and of `SecureCookieSessionInterface`). The merge key is now
    (kind, qualified name, anonymous scope), and a declaration is named under what holds it: a
    class, interface, struct, enum, trait, module or namespace (all grammars); an object
    literal, a TypeScript object type, an anonymous class (`new X() {...}` in Java, `new class`
    in PHP, `object : T {...}` in Kotlin), an enum constant or entry body (Java, Kotlin), an
    unnamed class (`const A = class {...}`, `export default class {...}`), a Ruby block
    (`describe ... do`) and a Ruby `class << self`, each told apart by where it starts; the
    receiver type of a Go method (`func (a *A) Run()` is `A.Run`; pointer and type parameters
    are dropped); the `A::` of a C or C++ out-of-class definition (`int A::run()` is `A.run`;
    it used to be named `A`, so `A::run` and `A::stop` were one unit); and the type an impl is
    for in Rust (an impl is named `Trait for Type`, it was named after the trait only, so
    `impl Display for A` and `impl Display for B` were one unit). The rule is in the grammar
    table (`GrammarSpec`: `object_kinds`, `property_kinds`, `bodied_kinds`, `receiver_field`,
    `name_fields`, `scoped_name_kinds`), not in the code that merges. Unit ids of Go methods,
    C++ out-of-class definitions and Rust impls change with it (`a.go::method::A.Run::44`).
  - *Still merged:* chunks of one name in one scope: a TypeScript overload signature and its
    implementation, a Python property getter and setter, a JavaScript or TypeScript getter and
    setter, C++ overloads in one scope, the `::sN` parts of one long declaration, and a
    static method with an instance method of the same name in one class (JavaScript, Ruby).
    Not told apart: declarations after a `namespace N;` statement in PHP or C#. The statement is
    not a block, so a later declaration is a sibling of it, not inside it; a PHP file that
    declares two statement-form namespaces and one name in both keeps them as one unit.
  - *Existing runs:* a run frozen before this change has no scope fields in its inventory and
    keeps its units: the unit table of the three frozen runs we compared (`flask` and `chartjs`
    made at 3.1.0, `openworkflow` at 3.2.0) is the same row for row. A new `cbe host plan` makes
    more units. Counted on four repositories (`chartjs` is the name of the clone directory), the
    unit table has, at 3.2.0 and now: `flask` 1,497 and 1,776; `chartjs` 2,658 and 3,151;
    `openworkflow` 1,108 and 1,192; `lodash` 516 and 525. The counted checkouts are `flask`
    49943b5a, `chartjs` ff1bdc38, `openworkflow` 71778a8 and `lodash` 4.17.21 (`lodash.js` and
    its `fp/` files, a copy of the npm release, not a git checkout); for `flask` and `chartjs`
    the files are the 85 and 746 of an earlier run's file list, for the other two the default
    file selection. By file path (a `test`, `tests`, `spec` or `fixtures` directory, or a
    `*.test.*` file), most of the extra units are in tests and fixtures: `flask` +228 of +279,
    `chartjs` +342 of +493, `openworkflow` +46 of +84, `lodash` 0 of +9. The extra units include
    three kinds of declaration: same-name declarations that were folded (`flask`: 121
    folded rows, 102 now apart); declarations made from a function-valued property (`chartjs`
    413, `openworkflow` 66, `lodash` 6); and `module_region` rows of TypeScript namespaces and
    `declare module` blocks (`chartjs` +2 and `openworkflow` +14 over the units of the commit
    before this one). A one-line unit counts as a unit like any other.
- A source file over the reading-batch maximum (`batch_max_tokens`, 25,000) is no longer an
  error above 60,000 tokens and no longer one oversized batch between 25,000 and 60,000. It is
  cut into parts of about equal size, one reading batch each: whole units go together, a unit
  that alone is over the limit is cut at slice boundaries and then at line ends, and its pieces
  are units named `<name> (part k of N)`; pieces of one unit that land in the same part are one
  unit, `<name> (part k-j of N)`. Each part's prompt starts with a fixed one-line note (file,
  part number) that counts against the same limit. `cbe host plan` stores the part in each
  batch of `state.json` (`modules[].part`). A file within the limit is planned and prompted
  exactly as before.
- When every piece of a cut unit is explained, one more `whole_N` task writes that unit's own
  short explanation from the pieces' explanations alone (no source). It appears as a group
  unit `grp:<name>-whole`, titled `<name>` on pages, whose `pieces` are the pieces; the pieces
  keep their own units. A piece's record in `catalog.json` carries `piece` (`of`, `name`,
  `first`, `last`, `count`), `piece_of` (the whole's id) and `siblings` (the other pieces), and
  `cbe query` prints them. Calls into a cut function are attached to the whole (its `incoming`;
  a piece has none, and the dependency edges between units end at the whole); a call made
  inside a cut unit stays with the piece it is in. The raw edge table is unchanged.

## 3.2.0 (2026-11-24)

- Pages are now cut by a token budget at render time instead of one page per tree node.
  The tree and the unit explanations are not touched and no model is called: a node whose
  whole subtree fits 2,500 tokens becomes one page that prints its descendants as sections;
  otherwise its children's pages are packed in tree order while they fit, and the rest keep
  pages of their own. A page whose own explanations exceed the budget is flagged in `RUN.md`
  and `catalog.json` (`pages`) instead of growing silently. `cbe host render` takes
  `--pages {budget,group}` and `--page-budget TOKENS`; the choice is stored in the run state.
  **Default changed:** the default was one page per tree node and is now `budget`. A run made
  before this change has no `pages` field in its state, so `cbe host render` re-renders it by
  the budget; `cbe host render --pages group` gives its old one-page-per-node shape. A node
  printed as a section of a bigger page has no `nodes/<id>.md` file of its own; `catalog.json`
  `pages.root_of` names the page that prints it, and `cbe find` and `cbe query` already return
  that page.
- A page's `Files:` line names every file its units live in (it used to name five and count
  the rest). `cbe host verify` has two new checks: `catalog_pages_match_plan` and
  `pages_respect_budget`, and a third, `source_files_named_on_a_page`: every source file that
  has a unit printed on a page is named on at least one page. A run rendered before this
  change can fail that check until it is rendered again: run `cbe host render` before
  `cbe host verify` on an older run.
- The README install steps point at PyPI (`uv tool install codebase-explorer`); they still
  named 2.3.0 as the newest release there and installed 3.x from GitHub.
- `cbe query --id NODE --units [--depth N]` prints the unit explanations of one tree node and
  the nodes below it, in the pages' format, from `catalog.json` and without a model call.
  `--units` takes text only (`--json` and `--edges` are refused).

## 3.1.0 (2026-11-23)

- Optional build page: `--build-page [TOKENS]` on `cbe generate` and `cbe host plan`, or
  `"build_page"` in the API config, adds `docs/BUILD.md`, how to install, build, test,
  package, integrate and migrate. One extra task reads the README, part of `docs/` and the
  build manifests (never source, at most 24,000 tokens by default); every point cites the
  lines it comes from and the program checks each citation. Facts the program reads from a
  manifest it parses (name, version, scripts, dependencies, targets) sit at the top of the
  page, each with the line of its own key, and the page names the manifests they came from;
  one it does not parse (`pom.xml`, `build.gradle(.kts)`, `Gemfile`, `setup.py`,
  `meson.build`) is read into the task's input only. Off by default, and a run without it is
  byte for byte unchanged: on tsdown and on flask, every prompt and every output file under
  `docs/`, `catalog.json`, `context.json`, `DEPENDENCIES.md` and `summary.json` (its
  wall-clock field aside) compared the same, with the run's task names; `calls.csv` and
  `progress.log` carry timings and were not compared. On Chart.js the task read 13 files,
  23,967 of the 24,000 tokens, in a prompt of 24,591 (the extra 624 are the task
  instruction), and wrote 7,275: 7.6% of the run's 325,137 prompt tokens. CodeWikiBench's
  "Development and Integration" item rose from 0.27 to 0.87 (DeepWiki 0.67 to 0.87) — one
  repository, one run, 61 rubric items — and the rubric was written from Chart.js's own
  documentation, which this page now reads, so the item shows that those topics are covered,
  not that the page is better written.
- A Joern graph of a JavaScript or TypeScript repository with `package.json` at its root is
  no longer refused at plan time ("graph anchors repo source not covered by
  source_manifest: package.json"). Joern makes a file node for `package.json`; it is in the
  graph's configuration manifest, whose hashes are checked against the disk, so it now counts
  as covered, and a changed `package.json` is still refused as configuration drift. A name that
  the source reader also takes (`setup.py` is in both lists) is not covered this way: it still
  goes through the source manifest and the frozen hash, so a graph cannot mix snapshots.

## 3.0.0 (2026-11-22)

3.0 re-run end to end on six repositories before release: Python (flask, requests),
TypeScript with JavaScript (tsdown, Chart.js) and C (cJSON, zlib), two runs each with the
default flow. All twelve runs finished `complete` with no unexplained unit and passed
`cbe host verify`. Reads were 1.40 to 1.68 times the source, embedded source 1.00 to 1.11
times, and entry pages 613 to 1,455 tokens, all inside the existing limits.

- A unit split into several chunks is re-asked with every chunk when its explanation is
  too long; before, only the first chunk was embedded and the delivery check refused the
  answer, so cJSON ended `partial` (#18).
- JavaScript and TypeScript: a multi-line `import { … } from '…'` is read to its
  specifier, and a `.js` import may name a `.d.ts` file. Unresolved import edges fell
  from 88 to 2 on tsdown and from 74 to 1 on Chart.js (#19).
- Measured on Chart.js with CodeWikiBench (61 rubric items, DeepSeek V4.1 Flash, same
  judges for all): coverage 0.917 for CBE, 0.896 to 0.921 for DeepWiki and 0.927 for
  CodeWiki 2.0; the difference is inside the judges' noise. With the same model and input
  as CodeWiki 2.0, CBE used about 2% of the prompt tokens, about a quarter of the cost and
  about a tenth of the wall time. CBE explains the source only, so build, packaging and
  framework-integration topics score low (0.27).

## 3.0.0rc2 (2026-11-22, pre-release)

A release candidate: install it with `pip install --pre codebase-explorer` or
`pip install codebase-explorer==3.0.0rc2`. (The 3.0.0rc1 tag was never published: the PyPI
long description still had a relative `docs/` link; rc2 rewrites those links too.) 3.0.0 follows after a full re-run of the
examples.

- An explicit `--effort` (or `effort`/`thinking` in `--config`) now wins over the
  per-task defaults (#17).
- The flask and gson example READMEs quote `cbe find` output from the current ranking
  again (#16); a test runs the README commands and compares the quoted lines by position (#14).
- CI checks: a size budget for source lines, file length and function length (#12), and a
  group-quality check that no example gets worse than its frozen baseline (#13).


Detail first, then the model groups only the detail, one layer at a time. The source
is read once; the read budget is recorded and enforced.

- One detail for every function, method and class: the 40-token "index only" rule is
  gone, and a tiny member gets one phrase. A detail is 1 to 3 sentences, about 25 to
  60 tokens: the first sentence says what it does and what it returns or changes, then
  only a unit whose source branches or has a caller prerequisite writes the one or two
  conditions that matter most ("when X, it does Y"). The ceiling is 60 tokens when the
  unit's own source shows no branch and 100 when it does (per-language pattern table;
  an unlisted language keeps 100). A unit over its ceiling is asked again once, alone and
  with only its own source, for a shorter answer that keeps the conditions; a second
  over-long answer is cut at the last complete sentence that fits, never ending in "…".
  The rewrite counts are in `summary.json` (`explain_length`) and `RUN.md`. One symbol is
  one detail: the chunks a grammar cut out of one declaration (overloads, a long
  function) are merged into one numbered row before the model sees them, and a file's
  leftover regions become one file-level entry. A type alias or an interface gets one
  short phrase.
- The read budget is in `summary.json`: `read_tokens`, `source_read_tokens`,
  `read_ratio`, `source_read_ratio`, with a breakdown by task kind and the basis of the
  count. A re-ask sends only the missing symbols' source blocks. A run stops asking for
  gaps once the embedded source would pass 1.5 times the source; the rest is listed as
  unexplained.
- The module tree is made by the model from the detail alone: `layer_<n>_<k>` tasks
  group it, the layer count follows from the answers (a layer with at most eight groups
  is the top), and one `overview` task writes the L0 page. A leaf chunk holds about
  12,000 tokens of detail and at most about 120 members, and its task says how many
  groups to expect (about one per eight members). The program checks each answer (every
  member once, 2 to 12 members, a summary at most as long as its cap: 150 tokens at the
  leaves, 300 above them, 500 for the overview). A group above twelve members, or a
  group of one, is asked again once; when the answer comes back wrong again the program
  cuts an oversized group along the `skeleton` candidate grouping (never by member order)
  and writes each cut part's responsibility line and summary from that part's own
  members, and puts a group of one into the group its call edges tie it to (same
  candidate group without a graph; answer order only as the last tie-break), then writes
  that group's line and summary again as "also holds `<title>`" instead of pretending the
  author's sentence covered the newcomer. `summary.json.tree.program_merged` and the
  `RUN.md` Clustering block count every merge, next to `program_made_groups`. When the
  last answer leaves
  members out, the groups it placed are kept and the leftovers join their candidate
  group, whose line names them. `docs/RUN.md` lists the layers, every cut and merge the
  program made, and
  whether the run had a graph; without a graph the layer blocks carry no call counts.
  `tree_name_<k>` and `tree_top`, the Louvain tree that served them, and the
  model-written relations (and the `model-inferred` dependency label) are removed.
- Review and repair are off by default: `--review` (bare = sample) or `--review all`
  turns them on for `cbe host plan` and `cbe generate`.
- Pages are prose only: signature lines, source links and their definitions, anchors,
  relation rows and the repeated footer are gone from node pages; INDEX writes the three
  commands once. A function's heading is its symbol name (never `path:symbol`, never a
  line range); a file's leftover regions are one `X module code` heading. `find`,
  `query` and `source` still resolve names from the pages.
  `summary.json` records the page-token ratio; a run on a repository of 20,000 tokens or
  more is checked against 0.7x the source.
- A leaf page names the files its members live in, on one line under the title, most
  members first: five names at most, then the count. The 3.0 locator experiment had a
  model guess a wrong file path on pages that carried none. `INDEX.md` shows two levels,
  every system and each module's one line, and keeps to 1,500 tokens; when two levels
  pass that, it lists the top level only and says so.
- `cbe video --run-dir RUN --out DIR` films one finished run's map: the overall purpose,
  every system, two modules taken down to their functions, then the three look-up
  commands. The script is assembled from the map's own text, so no model is called and the
  same run gives the same film. Slides are one HTML page shot by headless Chrome, the voice
  is Kokoro-82M, `ffmpeg` encodes the result; `--plan-only` writes the script and the deck
  only. See `docs/videos.md`.
- Subagents default to the lowest reasoning effort their host offers for detail writing,
  written per host in the Skill and its Claude Code, Codex and OpenCode pages. The two
  tasks that decide something get a level instead of thinking off: on the API path CBE
  writes DeepSeek detail with `thinking: {"type": "disabled"}` and sends
  `reasoning_effort: "low"` for `layer_*` and `overview` (DeepSeek has no `none` effort
  level), and `--effort` sets `reasoning_effort` for models that accept one.
- `summary.json` records a second read-budget reading: `provider_read_tokens` (the
  provider's own input + cache total) and `provider_read_ratio`, next to the program
  count, plus `output_tokens` per task kind. `RUN.md` prints both. The detail length
  statistics are split into functions/methods and the rest, because design §4 gives
  regular functions the 25-60 target and lets types and file remnants be shorter.
- A grouped unit's id reads as its members' symbol names (`grp:debounce-and-debounced`),
  not as a file-stem slug (`grp:general.ts-debounce-helpers`). `cap_details` no longer
  false-flags a group that names every member (it compared against character-spaced
  text), and a group's length cap follows the summed source of its members.
- The two judgement tasks, `layer_*` and `overview`, run at the host's low level instead
  of thinking off, because they decide the tree and the whole page; detail writing stays
  at the lowest effort the host offers.
- A group of one joins the group its call edges tie it to (the same candidate group when
  the run has no graph), and the program writes that group's line and summary again.

## 2.3.0 (2026-11-13)

- `cbe stale --run-dir RUN` (or `--repo REPO`) lists the files, units and module pages
  that no longer match the source, without a model call; exit 3 when something is stale.
  It judges per file.
- `cbe host verify`, when it passes, prints `agents_md.lines`: three lines with
  repository-relative paths for the repository's AGENTS.md or CLAUDE.md, so later agents
  read the map first. `cbe-install install` prints them in a generic form. The skill opens
  with how to use an existing map and asks the user once whether to add the lines.
- `find`, `query` and `source` accept a relative `--run-dir` and read `catalog.json.gz`,
  so the commands in the example READMEs run as written.
- `cbe host import-usage` writes the models it finds into `summary.json` and `RUN.md`.
- `cbe languages` reports C# as `partial` (it builds; overloaded calls resolve to the
  overload set) instead of `known_failure`.
- New page `docs/code-graphs.md` (and Chinese): graph kinds, how others build code
  graphs, what CBE uses and why, and per-language known errors.
- C# column numbers, which Joern counts from 0 like its C# line numbers, now count from 1, as
  in the C frontend and the rest of cbe. A call's column picks the symbol that makes the call.

## 2.2.0 (2026-11-12)

- First release on PyPI: `uv tool install codebase-explorer`.
- Python module-level and class-level variables are named entries of the symbol list, as
  the constants, variables and fields of C, C++, JavaScript, TypeScript, Java, Go and Ruby
  already were: `cbe find NAME` finds them and `cbe query` prints the declaration and its lines.
  Only a single name on the left of an assignment directly in a module or class body counts.
- C#: calls to repository methods resolve. Joern's C# frontend writes repository types without
  their namespace in a call's full name and with it in the method's own, so C# calls are also
  matched with the namespaces inside the signature removed; a name with overloads gives an
  ambiguous edge to all of them. On ardalis/GuardClauses: resolved 0 -> 689, ambiguous 0 -> 394,
  unresolved 2,076 -> 993 of 2,322. C# line numbers, which Joern counts from 0, now count from 1.
- Node pages no longer repeat the `find`/`query`/`source` command block; it stays in `INDEX.md`
  under "Read further", and each node page ends with one line pointing there. On flask the
  pages are 1,550 tokens shorter (2.6%). The seven published examples are re-rendered from
  their runs with the new footer (no model call; only node pages and the token counts in
  `summary.json` change).
- `cbe query` and `cbe source` take the names the pages show: a group unit's heading without
  `grp:`, a unit heading or anchor, or a symbol name. One match is used and named on the first
  output line (`resolved: NAME -> ID`); several matches are listed and nothing is chosen.
- `--review sample` escalates: when the sampled batch has any finding, every other batch is
  reviewed in the same run (`summary.json` `semantic_review.escalated`). `RUN.md` gets one
  `Review:` line saying which batches a second model read and what it found.
- Examples: cJSON, fmt, gson, polyglot, ruby_llm and tsdown had a sampled review with findings,
  so, as the rule above now does, every other batch was reviewed and the flagged explanations
  rewritten (DeepSeek; GLM-5.3-flash wrote the explanations). The rewritten batches were then
  reviewed once more and rewritten once more where that review still found errors, and not
  read again. Rewrites regroup the map, so these examples have new module pages. Each example
  README gives the counts. flask (sampled review clean) is unchanged.
- The explanation prompt asks for direct writing instead of compression: three or more
  conditions go on their own `- condition: outcome` lines, the signature is not restated, and
  failure paths and side effects come first. On flask the explanation total stayed the same
  (13,878 and 13,712 tokens) and the sampled review reported 5 and 0 issues (one run each).
- The skill's metadata is checked against the Agent Skills specification: an offline test, and
  `agentskills validate` (`skills-ref` 0.1.1) in the wheel-installation workflow.
- C#: the graph build no longer stops on calls that Joern records without a containing
  method (attribute operators); they are left out and counted in the
  `calls_without_owner_omitted` diagnostic. On a 55-file repository the build now completes, but
  no call resolves to a repository method yet.
- `cbe host update-graph` can add or remove dataflow in a completed run without rerunning model
  tasks. It requires the same source manifest and exactly the same non-dataflow nodes and edges.
- `summary.json` and `RUN.md` record their generation basis: CBE version, recorded models, source
  fingerprint, graph backend and digest, edge counts, and graph replacement time.

- `cbe-install` has a `pi` target: `.pi/skills/` in a project, `~/.pi/agent/skills/` for the user.
- `cbe find`, `cbe query` and `cbe source` on a catalogue from another CBE version exit with
  the same one-sentence version error as `cbe host render`. Before, they still read catalogues
  without `symbol_index`.
- Package metadata (licence file, classifiers, project links) and a workflow that builds,
  checks and publishes to PyPI when a `v<version>` tag is pushed.
- `docs.render` is one short function that calls a shared preparation step and one writer per
  document; the catalogue lookups (`find`, `query`, `source`, `layer_metrics`) live in
  `cbe.catalog_query`; `source_context` is split into `grammars`, `declarations` and
  `source_context`, and the graph-versus-source check moved to `graph`. Import these names from
  their owning modules: the compatibility re-exports and `_ORDINARY_DECLARATIONS` are removed.
- Rendering a complete host run again (`cbe host render`) keeps the `wall_seconds` it finished
  with. Before, every later render replaced it with the time since the plan.
- Python concrete facts are back in `catalog.json`: parameter defaults, named constants,
  option tables, format templates and literal raises, taken from the syntax tree at render
  time. `cbe find` matches them (`match: facts`) and `cbe query` prints them. Node pages do
  not show them. Other languages have no such table.
- Remove the advisory cohesion, granularity and `introduction_length` readings. `summary.json`
  no longer has `aggregation_principles`, and `RUN.md` no longer has a `Checks` section.
- In a directory without the frozen source (`context.json`), such as a published example,
  `cbe source`, `cbe query --edges` and `cbe host verify/render/status/cost` say so in one
  sentence and exit with code 2. `find` and `query` work there. Node pages of published
  examples link to `catalog.json.gz`, the file that is in the repository.
- Model defaults follow the model name across gateway prefixes: `group/glm-5.3-flash` now gets the
  same defaults as `zai/glm-5.3-flash`. Before, any other prefix silently ran without the low
  reasoning effort, JSON mode and batch sizes.
- `cbe graph setup` installs Joern 4.0.654 and a Temurin 21 JRE into the user cache directory
  (`--check`, `--force`, `--with-java`). `graph build` finds Joern through `--joern-home`,
  `CBE_JOERN_HOME`, the cache, then `PATH`; a `--joern-home` or `CBE_JOERN_HOME` that is not a
  Joern directory is now an error instead of a silent fall-through. `cbe languages` reports
  `call_graph` per language.
- Dataflow is exported only with `--with-dataflow` (or `--max-reaching-defs`,
  `--dataflow-path-method`). Otherwise its capability is `not_requested`, `internal_edge_counts`
  has no `dataflow` entry, and `query --edges dataflow` / `graph query --kind dataflow` say to rebuild.

- The program builds the module tree; the model only names it. After all detail and
  review has settled, `skeleton.build` freezes the structure in the run state and
  `tree_name_<k>` tasks (leaf modules, in batches of about 12,000 prompt tokens, in
  parallel) and one `tree_top` task (all groups above them) name it. Answers are decoded
  node by node with short numbers; a re-ask lists only the rejected nodes; a node still
  unnamed after the last answer gets a program-made title (no numbering) and a `note`.
  Three hard rules hold for every tree: no node without units and children and distinct
  sibling titles (both checked by `cbe host verify`), and evidence units inside the node
  (enforced when the names are decoded). Removed: the region tasks and merge
  (`partition`, `compose`, `merge_inputs`, `Limits`, `CBE_TREE_*` variables), the
  `names` task and the mechanical batch tree; the model can no longer add, drop or move
  nodes or units. Run directories from another CBE version are refused with one
  version-mismatch error; catalog lookups no longer support catalogs without `symbol_index`.
- Entry page. `docs/INDEX.md` is the overview, the module tree to its leaves with one
  capability line per node, key flows and the three lookup commands, within
  max(2,000 tokens, 3% of the source tokens): the deepest level folds first, then each
  node shows one file instead of three. The dependency view moves to
  `docs/DEPENDENCIES.md`; reading stats, graph coverage and generation notes move to
  `docs/RUN.md`. The system overview no
  longer carries `maintenance_navigation`.
- An explanation answer whose explanations look attached to the wrong symbols is refused and
  asked again: at least three explanations, and at least 30% of the answer, name only
  identifiers that are not in their own unit's source. If the last answer is still like that,
  it is kept and each such unit is marked (`ungrounded` in `catalog.json`, a `check:` line in
  `cbe query` and on the node page, `ungrounded_count` in `summary.json`). The model review
  (`--review`) is unchanged. See "Answer-time grounding" in `docs/reference.md`.
- Change the detail answer contract. Symbols are named by short numbers from a
  numbered list in the prompt (`{"units":[{"h":[12],"explain":"..."}]}`); the
  program derives ids, kinds, groups and the full `dispositions` map. Usable units
  of an answer are kept; a re-ask repeats the first ask and lists only the gaps
  (functions, methods and classes of 40 tokens or more that no unit explains,
  and rejected units). After the last answer the rest is indexed without prose and
  flagged `unexplained`. Removed: id correction (`id_corrected`, correction notices
  in pages and `query`), the bounded `index_only` fill, and the `answer_fallback`
  replay of earlier answers. Run schema is now `cbe-host-run/3`; a run planned
  before this change must be planned again.
- HTTP 429, 502, 503 and 504 are waited out inside the call (`Retry-After`, else 5 s doubling
  to 120 s, up to 6 repeats), use no answer attempt and are logged as `rate_limited`
  rows. A call still refused returns its task to the queue and pauses the run; the
  run stops only after 3 such calls in a row.
- Remove the OpenCode and Devin completion paths. `cbe generate` now talks only
  to an OpenAI-compatible endpoint and requires `--model`; the compatibility-only
  `--host api` option is removed. The built-in Z.AI and Devin
  default models are gone.
  Rename the hidden plugin directory to `plugin/` so the skill is easy to find.
- Remove the Python-only concrete-facts layer: `catalog.json` no longer carries
  `facts`, and `cbe find` no longer matches Python defaults, constants or raise
  text (read them with `cbe source`). Planning builds one inventory, from the
  Tree-sitter chunks, for every language. Remove the unused `test_repos/`
  submodules and the reader for dict-shaped graph capabilities.
- Accept positional search terms and query IDs alongside `--term`/`--id`, with
  conflict checks and examples for missing arguments; unknown IDs suggest `find`.
  Version and usage output identify the command as `cbe`.
- Preserve the latest physical call's result label when resumed attempts repeat,
  accumulate script wall time across active segments, and append interpreter,
  platform and declared dependency versions on every plan and resume.
- Report external graphs with only failed capabilities as failed. Joern nodes
  whose filenames are outside the source manifest keep an unknown location and
  a diagnostic instead of a false file anchor.
- Resume newly grouped units without crashing when the previous tree does not
  own them yet; retain catalog links while navigation is pending. Preserve the
  last accepted overview, dependency descriptions and key flows while the system
  task is queued again, with an INDEX note that the overview will update.
  Unhandled missing keys now print an English internal-error message.
- Index C/C++ macros, file/namespace variables and type aliases, grouped Go
  types and package values, JS/TS top-level variables, Java fields and Ruby
  constants by name using existing module regions. Coalesce adjacent value
  declarations under the first name and stable anchor, keeping every name
  searchable through signature metadata. A typedef enclosing a type definition
  adds searchable aliases to the existing type unit, without fragment regions;
  typedefs without definitions remain individual regions. Keep adjacent `using`
  aliases separate even when headers use the C grammar, and confirm uncertain
  header declaration scopes from C++ identifier ancestors. C++ header syntax
  recovery can still assign individual declarations the wrong scope. Preserve existing
  callable and type identities, full byte ranges and byte-exact source.

- Add a shared Tree-sitter source context with declaration metadata, original
  byte ranges, hashes, diagnostics, and optional analyzed graph evidence.
- Integrate structured detail, unique primary ownership in a semantic module
  tree, source anchors, and catalogue queries into the existing host/script
  generation state machine.
- Add `graph build/query/capabilities`, `context build/query`, and `languages`
  commands. External graph analyzers report capabilities and unresolved scope
  independently for each language and graph kind.
- Add an OpenAI-compatible API driver with configurable endpoint, model, and
  credential environment variable, using the same tasks and recovery path.
- Report operational completion, deterministic structural checks, and semantic
  review separately. Normalize API cache usage without counting it twice.
- Preserve exact source bytes across syntax chunks, support optional additional
  grammars, and keep known-empty files in the index without model calls.
- Validate frozen context, source and recognized configuration identities when
  context and generation consume graph evidence. Expose graph expansion from
  the same frozen context, using the installed interpreter without requiring PATH.
- Preserve bounded, redacted failed API responses and available finish/usage
  metadata. Repairs rebuild ownership and may retain their own existing group IDs.
- Keep unknown model prices unknown even when token counts are exact; accept
  explicit finite, nonnegative rates without silently substituting comparison prices.
- Resolve grouped inventory IDs and synthetic `grp:` units in `find`/`query`,
  including existing semantic catalogues. Verify primary page anchors and expose
  index-only reasons. Do not label a graph with no completed backend as successfully empty.
- The script driver embeds CRLF source files byte for byte; it no longer stops
  with `SourceNotEmbedded` on them.
- Catalogue file languages are the ones frozen in the source context: `.tsx` is
  `tsx`, Ruby, PHP, C#, Kotlin and Swift files are no longer `unknown`, and a
  plan made with `--header-language cpp` lists headers as `cpp`.
- One source-discovery rule for planning, context and graphs: `cbe generate` and
  `cbe host plan` now also skip `.hg`, `.svn`, `.mypy_cache`, `.pytest_cache` and
  `.tox`. A source checkout without package metadata reports version `source`.
- A frozen graph that no longer matches the planned source stops a run with
  "frozen graph does not match the planned source: …"; `context build` and the
  run use the same check.
- Code that imports CBE modules directly needs new import paths. The package is
  organized by responsibility: `batching`, `symbols`, `checks`,
  `projection`, `prompts`, `docs`, `records`, `usage`, `model_settings`,
  `aggregation` sits beside `host_run` (run state) and
  `generate` (script driver). The `ir`, `parser`, `inventory`, `semantic`,
  `syntax_facts`, `callable_contracts` and `adapters` modules are removed.
- `graph build --joern-heap SIZE` sets the Joern JVM maximum heap. A backend
  failure keeps its cause in the graph diagnostics and prints one line to stderr.
- `graph build --max-methods` limits only CFG export and is unlimited by
  default. Omitted methods are counted, and the CFG capability is `partial`
  when any are omitted. Truncated dataflow is `partial` with its omitted edge
  count.
- Graph output includes a `quality` audit: edge counts by status, dangling
  edges, nodes outside the manifest or with missing files, and incomplete
  capabilities. `graph capabilities --repo` recomputes it against the current
  files, and INDEX shows it under "Graph coverage". Graphs without the audit are
  rejected with a request to rebuild them; the legacy audit-computation path is removed.
- Import and call targets are `resolved` only with repository evidence. Joern
  include declarations resolve per language to repository files; an angle
  include that matches several files stays `unresolved` with its candidates;
  guessed Python call targets stay `unresolved`; Grimp modules map to existing
  files.
- Detail tasks receive a bounded graph excerpt for their batch (outgoing and
  incoming calls, ambiguous, external and unresolved targets, package outline,
  CFG summary) with omitted counts. Host tasks also get the batch's complete
  graph evidence as a file.
- Detail prompts size each explanation by the unit's source size (as a
  reference, not a ceiling), ask for every behavior-changing branch and failure
  path, and keep members that have their own units out of the class explanation.
- The responsibility tree is built bottom-up from accepted detail units: their
  summaries, source locations and counted unit edges. Large runs split into
  program-chosen `tree_region-*` tasks and a `tree` merge (defaults 300 units
  and 64,000 input tokens; `CBE_TREE_MAX_UNITS`, `CBE_TREE_MAX_TOKENS`). The
  tree task waits until reviews and repairs settle; detail tasks start beside
  the naming task. Model-written relations are a separate `kind=relation`,
  `provenance=model_inferred` category. Advisory P1–P7 checks appear in
  `summary.json` and INDEX.
- INDEX publishes the system overview, maintenance navigation, a dependency view
  and key flows. Dependency pairs are labelled graph-confirmed, model-inferred
  or graph-only, each with its own Mermaid line style; containment rows stay
  separate and out of Mermaid. Key flows link unit IDs; when the model gives
  none, INDEX lists five program candidates and says that the model did not
  select them.
- Program-written text in the generated documents is English: labels, the
  INDEX introduction and notes, dependency source labels and generation notes.
  Model prose keeps its own language.
- New `cbe source --run-dir RUN --id ID [--context N]` prints numbered frozen
  source after checking each file's SHA-256.
- `cbe find` prints one line per match (name, ID, kind, location, short
  summary, matched fields), exact name or ID matches first; `--json` prints the
  same rows as objects. A unit whose ID CBE corrected is marked.
- `cbe query` prints compact text by default: the explanation once, one line
  per relation or edge, ranges as `path:Lstart-Lend`. `--json` returns the full
  record, including disposition, owning unit and page anchor. Tree node IDs
  are accepted. `catalog.json` stores symbol-level call and import edges once
  and only counts CFG and dataflow edges; `query --edges all` (or a list of
  kinds) expands them from the frozen graph.
- INDEX and every node page give ready-to-run `find`, `query` and `source`
  commands.
- `summary.json` splits the published Markdown tokens into seven additive parts
  and reports model-written unit text ÷ source and published Markdown ÷ source
  (o200k). The frozen graph is reported in bytes.
- API runs with the exact model `zai/glm-5.3-flash` use tuned defaults: 1,800 s
  per call, 49,152 output tokens, low reasoning effort, JSON mode and
  8,000/10,000-token reading batches. Other models keep the previous defaults.
  `--config` overrides them, `--timeout` overrides the config, and
  `generate --help` prints the table.
- API config is validated before planning: malformed JSON, unknown keys and
  invalid values exit 2. `price_per_million` prices a run. A response that ends
  at the output limit fails with `output_limit` and is never accepted by
  normalization. The raw API record keeps the provider's `actual_model`.
- Module and repair detail tasks allow 3 answers; other tasks allow 2. After the
  last invalid detail answer, CBE tries earlier answers from newest to oldest
  and accepts the first that passes the strict checks, flagged
  `answer_fallback`; if none passes, the task fails and the run stays partial
  for resume.
- A detail unit ID that differs from a batch inventory ID only in a suffix or
  offset is corrected when the match is unique; the page, `query`, `find`,
  STATUS and `summary.json` show the correction (`id_corrected`). Unit IDs that
  match nothing are rejected. One missing or invalid disposition (two in a
  batch of 40 or more symbols) is filled as `index_only` (`index_only_filled`);
  an answer that needs more is rejected.
- Model prose shaped like a Markdown link renders as literal text; code spans
  stay verbatim.
- `cbe host verify` exits 3 when a check fails and marks the run `partial`;
  `cbe generate` exits 3 for a partial run. Status output names each failed
  task and the resume command for the driver that ran it.
- Before model work is planned, each file's chunks must cover it without gaps
  and reassemble to its SHA-256; a file that fails becomes one verified
  whole-file region (`source_reassembly_fallback`). A whole-file fallback for a
  missing grammar is reported per file as `context_fallback` with its cause, in
  diagnostics, STATUS and summaries. A non-UTF-8 file gets `decode_error` and
  no chunks while the rest of the build continues. TypeScript declarations
  inside nested wrappers no longer get overlapping chunks.
- `cbe-install --host claude-code` also installs the `cbe-writer` subagent
  (Read and Write tools only) in `.claude/agents/`; `doctor` and `uninstall`
  cover it, and it never overwrites a file it did not install.
- The skill follows how Claude Code runs subagents: example commands avoid
  quoted shell variables, so an allow-listed `cbe` runs without prompts;
  subagents only read and write files; the host submits each task on its
  `DONE` hand-back without usage, and `cbe host import-usage` adds exact usage
  later. `cbe host cost --model` prices only the rows that are still estimates.

## 2.1.1

- **2.1.0 withdrawn.** The script driver (`cbe generate`) rebuilt modules from
  run state that keeps digests, not text, so every prompt named the files but
  carried empty bodies. The model documented file names, and the run still
  reported "complete".
- 2.1.1 inlines the source: prompt building reads each file back from disk and
  accepts it only when its digest matches the plan.
- Two hard delivery checks were added so the failure is caught before money is
  spent and per call, not only at the end of a run:
  - **Pre-flight** (before each script-driver model call): every non-empty
    source file the task's prompt must embed is present in the prompt with its
    full body, or the run stops with `SourceNotEmbedded`, naming the file,
    before the model is called. progress.log and STATUS.md record it. Host-mode
    tasks (`cbe host`) list paths on purpose; their dispatch refuses any listed
    path that is missing, unreadable, or changed since the plan.
  - **Per call** (after each script-driver call): the model-reported input
    tokens (input + cache-read) must reach 50% of the source tokens embedded in
    that prompt, or the answer is rejected with `source_not_delivered` and is
    never published, even by the normalize-and-salvage path; the module ends
    failed or partial. Calls whose host reports no usage at all are recorded as
    `usage_unknown` instead of failing, and STATUS.md says the per-call check
    could not be verified.
  - The run-level backstop stays: total reported input under 50% of all source
    sent marks the run partial (`source_not_delivered`).
- Deterministic concrete-facts layer: defaults, constants, option tables,
  templates, and raise statements extracted mechanically at render time and
  attached to pages and the catalogue.
- The concrete facts moved off the module pages into the index: pages no
  longer render the "Constants and defaults (mechanical)" section (and the
  page-cap logic is gone), while `catalog.json` keeps every fact on its
  symbol and file entries and `cbe find` / `cbe query` still retrieve them.
  INDEX.md's "Maintenance navigation" says so in one line.
