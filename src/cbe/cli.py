"""CLI unique entry. Schema is the argparse surface below."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _abs(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise argparse.ArgumentTypeError(f"expected an absolute path, got {value}")
    return path


def _build_page_option(parser: argparse.ArgumentParser, *, on_resume: bool = False) -> None:
    from cbe.build_page import DEFAULT_TOKENS

    parser.add_argument("--build-page", nargs="?", const=DEFAULT_TOKENS, type=int, default=None,
                        metavar="TOKENS",
                        help="also write docs/BUILD.md, how to build and integrate, from the README, docs/, "
                             "build manifests, packaging and CI configuration and change notes (not source), "
                             f"reading at most TOKENS (bare: {DEFAULT_TOKENS}); off unless given"
                             + ("; with --resume, redo only that page on the existing run" if on_resume else ""))


def _explain_tests_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--explain-tests", action=argparse.BooleanOptionalAction, default=None,
                        help="explain test code like the rest of the repository; by default a test file is indexed "
                             "(find, source) and linked to the code it reaches (`tested_by` in query), with no model "
                             "call and no page; --update keeps what the earlier run did, and --update RUN "
                             "--no-explain-tests drops the explained tests and keeps the rest")


def _exclude_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--exclude", action="append", default=None, metavar="GLOB",
                        help="leave these source files out (repeatable): a path, a folder, or a name such as '*.min.js'; "
                             "files git ignores are always left out; --update keeps the earlier run's patterns unless "
                             "given its own")


def _overlay_options(parser: argparse.ArgumentParser, what: str) -> None:
    parser.add_argument("--overlay", choices=("auto", "pyright", "none"), default="auto",
                        help=f"{what}: resolve names in Python files by type. auto (default): where pyright-langserver "
                             "is installed and the repository is not too large; pyright: whatever the size")
    parser.add_argument("--no-overlay", action="store_const", const="none", dest="overlay",
                        help="leave the graph as its backend made it")
    parser.add_argument("--pyright-bin", type=_abs, default=None,
                        help="explicit path to the pyright-langserver binary")


def _build_facts_option(parser: argparse.ArgumentParser, *, on_resume: bool = False) -> None:
    parser.add_argument("--build-facts", action="store_true",
                        help="write docs/BUILD.md from facts the program reads in build manifests, packaging, "
                             "CI and change-note files, with no model call; the alternative to --build-page "
                             "(not both); off unless given"
                             + ("; with --resume, re-read them on the existing run" if on_resume else ""))


def _run_dir(value: str) -> Path:
    """Read-only lookups (find, query, source, stale) accept a relative run directory."""
    return Path(value).expanduser().resolve()


def _require_frozen_context(run_dir: Path, action: str, *, published_only: bool = False) -> None:
    """Say why a published example cannot do this. With ``published_only`` a directory that holds
    no catalog either (empty, mistyped) keeps the command's own error."""
    published = (run_dir / "catalog.json").is_file() or (run_dir / "catalog.json.gz").is_file()
    if not (run_dir / "context.json").is_file() and (published or not published_only):
        raise ValueError(
            f"this directory has no frozen source snapshot (context.json), so {action}; "
            "published examples ship only docs and the catalog — run cbe on a checkout to get a full run directory"
        )


class _UsageParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        command = getattr(self, "example_command", self.prog.rsplit(" ", 1)[-1])
        if command in {"find", "query", "ask"} and "example:" not in message:
            value = "ID" if command == "query" else "NAME"
            message += f"; example: cbe {command} --run-dir RUN_DIR {value}"
        super().error(message)


def _found_run_option(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(usage_parser=parser)
    parser.add_argument("--run-dir", type=_run_dir, default=None,
                        help="run directory (default: the newest finished run of --repo, else of the repository you are in)")


def _find_run(args: argparse.Namespace) -> Path:
    """The run a lookup without ``--run-dir`` reads: the newest finished one of ``--repo``, else of the folder it
    runs in. ``stale`` takes that of ``--repo`` only. A newer run that was passed over is named on stderr."""
    from cbe.host_run import latest_finished

    given = getattr(args, "repo", None)
    places = [place for place in (given, None if given and args.command == "stale" else Path.cwd()) if place]
    run, unfinished, home = next((found for found in map(latest_finished, places) if found[0]), (None, "", None))
    if run is None:
        args.usage_parser.error(f"no finished map in {' or '.join(map(str, places))} or a folder above it; give --run-dir RUN_DIR")
    if given and home in given.resolve().parents:
        args.repo = home  # a folder inside the mapped repository was named
    if unfinished:
        print(f"cbe: reading {run}; the newer run {unfinished} is not finished", file=sys.stderr)
    return run


def _lookup_parsers(sub) -> None:
    """The read-side commands: find, ask, query, stale and source."""
    from cbe.ask import SLICE_LINES

    find_p = sub.add_parser("find", help="Search the generated symbol catalogue")
    _found_run_option(find_p)
    find_p.add_argument("term_pos", nargs="*", metavar="TERM",
                        help="text to find; several words are one term, quoted or not")
    find_p.add_argument("--term")
    find_p.add_argument("--limit", type=int, default=25)
    find_p.add_argument("--json", action="store_true", help="machine-readable locator fields")

    ask_p = sub.add_parser("ask", description="Print the few places most likely to answer, with their numbered code")
    _found_run_option(ask_p)
    ask_p.add_argument("term_pos", nargs="*", metavar="WORDS", help="identifiers or words from the question")
    ask_p.add_argument("--term")
    ask_p.add_argument("--repo", type=lambda value: Path(value).expanduser(), default=None,
                       help="live workspace repository path (default: the one recorded in the run)")
    ask_p.add_argument("--count", type=int, default=3, help="places to print with code (default: 3)")
    ask_p.add_argument("--lines", type=int, default=SLICE_LINES, help=f"most lines of code per place (default: {SLICE_LINES})")
    ask_p.add_argument("--list", action="store_true",
                       help="list the matches instead, best first (name and ID hits above prose and edge hits; "
                            "every word of a term no entry holds whole), with the likely places and no code")
    ask_p.add_argument("--limit", type=int, default=10, help="matches to list with --list (default: 10)")

    query_p = sub.add_parser("query", help="Return explanation, live workspace source slice, fact check and 1-hop neighbors")
    _found_run_option(query_p)
    query_p.add_argument("id_pos", nargs="*", metavar="ID", help="an ID, a name, or words: words print the likeliest "
                         "entry and name the next few")
    query_p.add_argument("--id")
    query_p.add_argument("--repo", type=lambda value: Path(value).expanduser(), default=None,
                         help="live workspace repository path for AST source slicing (never falls back to frozen context.json)")
    query_p.add_argument("--docs-only", action="store_true",
                         help="explicitly return explanation/catalog only without reading live workspace source")
    query_p.add_argument("--context", type=int, default=0, metavar="N",
                         help="include N surrounding lines in the live source slice (default: 0)")
    query_p.add_argument("--json", action="store_true", help="machine-readable object (no duplicate detail)")
    form = query_p.add_mutually_exclusive_group()
    form.add_argument("--brief", action="store_true",
                      help="one short card: place, explanation, production callers by file, callees, tests by file, code; "
                           "every cut says how much is left")
    form.add_argument("--full", action="store_true", help="everything, one line for each edge and test (the default)")
    query_p.add_argument("--edges", default=None, help="expand frozen raw edges: all or comma-separated kinds")
    query_p.add_argument("--units", action="store_true",
                         help="print every unit explanation of a tree node and the nodes below it, "
                              "in the pages' format (no model call)")
    query_p.add_argument("--depth", type=int, default=None, metavar="N",
                         help="with --units: levels below the node to print (0 is the node alone)")
    stale_p = sub.add_parser("stale", help="List the files, units and pages that no longer match the "
                             "source (no model call); exit 3 when something is stale")
    _found_run_option(stale_p)
    stale_p.add_argument("--repo", type=_run_dir, default=None,
                         help="use this repository's newest finished run, unless --run-dir is given, and compare against this checkout")
    stale_p.add_argument("--json", action="store_true", help="machine-readable report")
    source_p = sub.add_parser("source", help="Print live workspace source slice by unit ID, symbol ID, class attribute, or file path")
    _found_run_option(source_p)
    source_p.add_argument("--id", required=True)
    source_p.add_argument("--repo", type=lambda value: Path(value).expanduser(), default=None,
                          help="live workspace repository path (never falls back to frozen context.json)")
    source_p.add_argument("--context", type=int, default=0, metavar="N",
                          help="include N surrounding lines (nonnegative; default: 0)")
    source_p.add_argument("--whole-file", action="store_true",
                          help="with a file path: print the whole file (without it, a file path lists "
                               "the file's units and their lines)")


def _host_parsers(sub) -> argparse.ArgumentParser:
    """`cbe host` and its subcommands; returns the `host plan` parser (it also takes --header-language)."""
    from cbe.host_run import DEFAULT_REVIEW, DETAIL_MAX_ATTEMPTS, MAX_ATTEMPTS, REVIEW_MODES
    from cbe import page_budget

    host_p = sub.add_parser("host", help="Host-agent driven generation: the CLI plans and checks, "
                            "the host agent (Claude Code, Codex) dispatches one subagent per task")
    host_sub = host_p.add_subparsers(dest="host_command", required=True, metavar="COMMAND")
    host_plan = host_sub.add_parser("plan", help="Freeze source and graph context and plan semantic generation")
    host_plan.add_argument("repo", type=lambda value: Path(value).expanduser().resolve())
    host_plan.add_argument("--run-dir", type=_abs, default=None)
    host_plan.add_argument("--graph", type=_abs, default=None, help="analyzed graph matching this source snapshot")
    host_plan.add_argument("--review", nargs="?", const="sample", choices=REVIEW_MODES,
                           default=DEFAULT_REVIEW,
                           help="separate reviewer and rewriter; off unless given (bare --review = sample)")
    host_plan.add_argument("--jobs", type=int, default=4, help="maximum concurrently dispatched subagents")
    host_plan.add_argument("--host", default="other", help="label only, e.g. claude-code or codex")
    host_plan.add_argument("--update", type=_abs, default=None, metavar="RUN_DIR",
                           help="an earlier run of this repository: keep the detail and grouping the code "
                                "change did not touch, and ask only for changed or new code")
    _build_page_option(host_plan)
    _build_facts_option(host_plan)
    _explain_tests_option(host_plan)
    _exclude_option(host_plan)
    _overlay_options(host_plan, "refine a --graph that was built before this option was the default")
    for name, text in (("next", "Lease ready tasks up to the concurrency limit and write their instruction files"),
                       ("submit", f"Check one subagent result: detail (module/repair) allows {DETAIL_MAX_ATTEMPTS} answers, "
                                  f"others {MAX_ATTEMPTS}; a detail re-ask lists only the gaps and the last detail answer "
                                  "indexes what stays unexplained; on the final invalid answer of other tasks "
                                  "normalize usable content or fail"),
                       ("status", "Show every task's state, attempts, timing, output, and the next action"),
                       ("resume", "Continue from the run records: adopt finished results, release lost "
                        "leases, retry failed tasks"),
                       ("retry", "Give a failed task (or `all`) fresh answers: detail (module/repair) allows "
                                 f"{DETAIL_MAX_ATTEMPTS}, others {MAX_ATTEMPTS}"),
                       ("release", "Return leased tasks to the queue"),
                       ("render", "Render docs now; pending parts get placeholder pages"),
                       ("verify", "Coverage, link, catalogue, and source-drift checks"),
                       ("name-check", "Group-name check for `--pages sections-checked`: a model sorts sampled "
                                      "units back into the subgroups of each section group a `sections` render "
                                      "kept whole past the budget; writes name_check.json"),
                       ("import-usage", "Read exact per-subagent usage recorded by Claude Code or Codex"),
                       ("cost", "Write the cost report: exact where imported, otherwise labelled estimates")):
        part = host_sub.add_parser(name, **({"description": text} if name == "name-check" else {"help": text}))
        part.add_argument("--run-dir", type=_abs, default=None)
        part.add_argument("--repo", type=_abs, default=None, help="use the latest run of this repository")
        if name == "render":
            part.add_argument("--pages", choices=page_budget.PAGE_MODES, default=None,
                              help="page boundary: `budget` (default) cuts pages from the frozen unit "
                                   "explanations by --page-budget tokens; `group` is one page per tree node; "
                                   "`wide` cuts by the budget with fewer navigation levels; `sections` keeps "
                                   "a group of code-holding subgroups on one page as sections; "
                                   "`sections-checked` does so unless a subgroup passed `host name-check`")
            part.add_argument("--page-budget", type=int, default=None, metavar="TOKENS",
                              help="tokens one page may use before it is split (default: 2500)")
        if name == "name-check":
            part.add_argument("--model", required=True, help="model id at the endpoint; best not the "
                              "model family that wrote the group names")
            part.add_argument("--config", type=_abs, default=None,
                              help="API configuration file (base_url, api_key_env), as for generate")
            part.add_argument("--sample", type=int, default=10, help="units sampled per subgroup (default 10)")
            part.add_argument("--threshold", type=float, default=0.8,
                              help="share sorted back that lets a subgroup stand as its own page (default 0.8)")
            part.add_argument("--seed", type=int, default=20261212)
            part.add_argument("--workers", type=int, default=4)
        if name == "next":
            part.add_argument("--max", type=int, default=None)
            part.add_argument("--owner", default=None)
            part.add_argument("--reclaim-after", type=int, default=None,
                              help="release leases older than this many seconds first")
        if name in ("submit", "retry", "release"):
            part.add_argument("--task", required=name != "release",
                              help="task id" + ("; `all` retries every failed task" if name == "retry" else ""))
        if name == "submit":
            part.add_argument("--result", type=_abs, default=None)
            part.add_argument("--usage-tokens", type=int, default=None,
                              help="token total the harness reported for this subagent")
            part.add_argument("--tool-uses", type=int, default=None)
            part.add_argument("--duration-ms", type=int, default=None)
            part.add_argument("--usage-source", default=None)
        if name == "resume":
            part.add_argument("--owner", default=None)
            part.add_argument("--keep-failed", action="store_true",
                              help="do not give failed tasks fresh attempts")
        if name == "import-usage":
            part.add_argument("--harness", choices=("claude-code", "codex"), required=True)
            part.add_argument("--root", type=_abs, default=None,
                              help="Claude projects/session directory or Codex sessions directory")
        if name == "cost":
            part.add_argument("--model", default=None, help="model used for estimated tasks, e.g. claude-sonnet-5-5")
            part.add_argument("--price", default=None,
                              help="USD per million tokens: input,output,cache_write,cache_read")
            part.add_argument("--overhead", type=int, default=None,
                              help="estimated harness tokens per subagent turn context")

    update_graph = host_sub.add_parser(
        "update-graph", description="Replace a completed run's graph when only its dataflow layer changed")
    update_graph.add_argument("--run-dir", type=_abs, required=True)
    update_graph.add_argument("--graph", type=_abs, required=True, help="rebuilt graph for the same source snapshot")
    return host_plan


def build_parser() -> argparse.ArgumentParser:
    from cbe.host_run import DEFAULT_REVIEW, REVIEW_MODES
    from cbe.model_settings import MODEL_DEFAULTS

    parser = _UsageParser(
        prog="cbe",
        description="Codebase Explorer: a navigable, source-grounded documentation map of a repository",
        epilog="Each command has its own --help. docs/reference.md in the repository also names the less used commands.",
    )
    from cbe import __version__

    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    # A parser made without `help` is left out of the list above it and works as before: the commands that
    # few runs use have a `description` only, and docs/reference.md names them.
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    generate_p = sub.add_parser("generate", help="Generate documentation through an OpenAI-compatible API")
    generate_p.add_argument("repo", type=lambda value: Path(value).expanduser().resolve())
    generate_p.add_argument("--run-dir", type=_abs, default=None)
    generate_p.add_argument("--model", default=None)
    generate_p.add_argument("--config", type=_abs, default=None,
                            help="optional API configuration file")
    generate_p.add_argument("--graph", type=_abs, default=None, help="analyzed graph matching this source snapshot")
    generate_p.add_argument("--base-url", default=None, help="OpenAI-compatible API base URL")
    generate_p.add_argument("--api-key-env", default=None, help="environment variable containing the API key")
    generate_p.add_argument("--jobs", type=int, default=4)
    generate_p.add_argument("--effort", default=None,
                            help="reasoning effort for models that accept one (low, high or max), "
                                 "sent as reasoning_effort on every task; it wins over the API config and "
                                 "the per-task defaults, and replaces DeepSeek's default thinking switch "
                                 "unless the API config sets thinking. When neither sets an effort or thinking, "
                                 "DeepSeek detail tasks send thinking disabled and layer/overview tasks "
                                 "reasoning_effort low")
    generate_p.add_argument("--review", nargs="?", const="sample", choices=REVIEW_MODES,
                            default=DEFAULT_REVIEW,
                            help="separate reviewer and rewriter; off unless given (bare --review = sample)")
    _build_page_option(generate_p, on_resume=True)
    from cbe.deepen import DEFAULT_SHARE, MAX_SHARE
    generate_p.add_argument("--explain-depth", nargs="?", const=DEFAULT_SHARE, type=float, default=None,
                            metavar="SHARE",
                            help="after the run, rewrite the key units (most used from other files, then "
                                 "public; at most SHARE of all units, bare: "
                                 f"{DEFAULT_SHARE}, cap {MAX_SHARE}) with their values, conditions and "
                                 "partners, citing line numbers; grouping and page boundaries stay as they "
                                 "are; with --resume, add the pass to an existing run; off unless given")
    _build_facts_option(generate_p, on_resume=True)
    _explain_tests_option(generate_p)
    _exclude_option(generate_p)
    _overlay_options(generate_p, "refine a --graph that was built before this option was the default")
    generate_p.add_argument("--groups", choices=("layers", "files"), default=None,
                            help="files: pages follow the repository's folders and files (a big folder is a "
                                 "section, a big file a page with its classes as headings) and the model writes "
                                 "each page's name and cited overview instead of grouping the units layer by "
                                 "layer; --update keeps it; with --resume, switch an existing run; default layers")
    generate_p.add_argument("--resume", action="store_true",
                            help="continue the run in --run-dir (default: the repository's latest run)")
    generate_p.add_argument("--update", type=_abs, default=None, metavar="RUN_DIR",
                            help="an earlier run of this repository: keep the detail and grouping the code "
                                 "change did not touch, and ask only for changed or new code")
    generate_p.add_argument("--timeout", type=int, default=None,
                            help="seconds per call; overrides API config/model default (otherwise 420). "
                                 "API model defaults: " + json.dumps(MODEL_DEFAULTS, sort_keys=True) +
                                 "; override via --config JSON keys timeout,output_max_tokens,reasoning_effort,thinking,"
                                 "response_format,batch_target_tokens,batch_max_tokens,price_per_million")

    host_plan = _host_parsers(sub)

    facts_p = sub.add_parser("build-facts", description="Print the build, packaging, release and integration facts "
                             "the program reads from a repository's manifests, CI and change notes (no model)")
    facts_p.add_argument("repo", type=_abs)
    facts_p.add_argument("--json", action="store_true", help="print the facts as JSON instead of BUILD.md text")
    facts_p.add_argument("--brief-tokens", action="store_true",
                         help="also report the input tokens of the one optional model call over these facts")
    sub.add_parser("languages", help="Show source grammars, extensions, and availability")

    graph_p = sub.add_parser("graph", help="Build and query source-linked code graphs")
    graph_sub = graph_p.add_subparsers(dest="graph_command", required=True, metavar="COMMAND")
    graph_setup = graph_sub.add_parser(
        "setup", help="Inspect available Code Graph backends (codegraph, cbm, ast) and overlays")
    graph_setup.add_argument("--check", action="store_true",
                             help="report which backends are available and exit 2 if no external backend is found")
    graph_setup.add_argument("--codegraph-bin", type=_abs, default=None,
                             help="explicit path to the codegraph binary")
    graph_setup.add_argument("--cbm-bin", type=_abs, default=None,
                             help="explicit path to the codebase-memory-mcp binary")
    graph_setup.add_argument("--pyright-bin", type=_abs, default=None,
                             help="explicit path to the pyright-langserver binary")
    graph_build = graph_sub.add_parser("build", help="Index the repository via the configured Code Graph backend")
    graph_build.add_argument("repo", type=lambda value: Path(value).expanduser().resolve())
    graph_build.add_argument("--output", type=_abs, required=True, help="graph JSON output path")
    graph_build.add_argument("--backend", default="auto",
                             help="backend selection: auto (default: codegraph -> cbm -> ast), codegraph, cbm, ast")
    graph_build.add_argument("--language", action="append", dest="languages", default=None)
    graph_build.add_argument("--codegraph-bin", type=_abs, default=None,
                             help="explicit path to the codegraph binary")
    graph_build.add_argument("--cbm-bin", type=_abs, default=None,
                             help="explicit path to the codebase-memory-mcp binary")
    _overlay_options(graph_build, "refine the graph")
    graph_build.add_argument("--full", action="store_true",
                             help="force full re-index instead of incremental sync")
    graph_build.add_argument("--timeout", type=int, default=300)
    graph_query = graph_sub.add_parser("query", description="Select relations and their boundary nodes")
    graph_query.add_argument("--graph", type=_abs, required=True,
                             help="cbe-graph/1 or cbe-graph/2 JSON or a frozen context.json containing a graph")
    graph_query.add_argument("--path", action="append", dest="paths", default=None)
    graph_query.add_argument("--kind", default=None)
    graph_query.add_argument("--direction", choices=("both", "in", "out"), default="both")
    graph_query.add_argument("--node", dest="node_id", default=None)
    graph_caps = graph_sub.add_parser("capabilities", description="Read the analyzed language/type coverage")
    graph_caps.add_argument("--graph", type=_abs, required=True)
    graph_caps.add_argument("--repo", type=_abs, help="Recompute quality with a live repository-file snapshot")

    context_p = sub.add_parser("context", description="Build or select frozen code chunks with graph evidence")
    context_sub = context_p.add_subparsers(dest="context_command", required=True)
    context_build = context_sub.add_parser("build", help="Parse source and validate an optional graph snapshot")
    context_build.add_argument("repo", type=lambda value: Path(value).expanduser().resolve())
    context_build.add_argument("--output", type=_abs, required=True)
    context_build.add_argument("--graph", type=_abs, default=None)
    context_build.add_argument("--path", action="append", dest="paths", default=None)
    context_query = context_sub.add_parser("query", help="Select code chunks and their graph boundary")
    context_query.add_argument("--context", type=_abs, required=True)
    context_query.add_argument("--path", action="append", dest="paths", required=True)

    _lookup_parsers(sub)

    from cbe.video import DEFAULT_MODULES as VIDEO_MODULES, DEFAULT_SECONDS as VIDEO_SECONDS

    video_p = sub.add_parser("video", help="Make a narrated short film from a completed run's map: "
                            "overall purpose, the systems, then two modules down to their functions")
    video_p.add_argument("--run-dir", type=_abs, required=True, help="a run directory holding catalog.json")
    video_p.add_argument("--out", type=_abs, required=True, help="directory for the script, deck, slides, video")
    video_p.add_argument("--modules", type=int, default=None,
                         help=f"modules taken down to functions (default {VIDEO_MODULES})")
    video_p.add_argument("--seconds", type=int, default=None,
                         help="target length; later function lines are dropped to fit "
                              f"(default {VIDEO_SECONDS})")
    video_p.add_argument("--speed", type=float, default=1.06, help="speech speed passed to make_audio.py")
    video_p.add_argument("--plan-only", action="store_true",
                         help="write the script and the deck, then stop (no Chrome, no speech, no ffmpeg)")
    video_p.add_argument("--showcase", type=_abs, default=None,
                         help="showcase directory holding fonts/ and tour/make_audio.py (default: this checkout)")
    video_p.add_argument("--chrome", default=None, help="browser binary for the slides; default: CHROME, then google-chrome")
    video_p.add_argument("--ffmpeg", default="ffmpeg")
    video_p.add_argument("--kokoro-model", type=_abs, default=None, help="Kokoro ONNX model (default: $KOKORO_MODEL)")
    video_p.add_argument("--kokoro-voices", type=_abs, default=None, help="Kokoro voices file (default: $KOKORO_VOICES)")
    video_p.add_argument("--kokoro-python", default=None,
                         help="Python that imports kokoro_onnx, numpy and soundfile (default: $KOKORO_PYTHON)")
    from cbe.site import add_parser as _site_parser
    _site_parser(sub)
    for source_parser in (generate_p, host_plan, context_build, graph_build):
        source_parser.add_argument("--header-language", choices=("c", "cpp"), default=None,
                                   help="interpret .h files as C or C++ when planning source context")

    return parser


def _facts_wanted(args: argparse.Namespace) -> bool:
    if getattr(args, "build_facts", False) and args.build_page is not None:
        raise ValueError("--build-facts and --build-page are alternatives; give one")
    return bool(getattr(args, "build_facts", False))


def _host(args: argparse.Namespace):
    from cbe import host_run, usage

    command = args.host_command
    if command == "plan":
        return host_run.plan(args.repo, args.run_dir, review=args.review, jobs=args.jobs, host=args.host,
                             graph_path=args.graph, build_tokens=args.build_page, update_from=args.update,
                             build_facts_page=_facts_wanted(args), explain_tests=args.explain_tests,
                             exclude=args.exclude, overlay=args.overlay, pyright_bin=args.pyright_bin,
                             say=host_run.run_report.stderr_line)
    if command == "update-graph":
        return host_run.update_graph(args.run_dir, args.graph)
    run_dir = args.run_dir or (host_run.latest_run(args.repo) if args.repo else None)
    if run_dir is None:
        raise host_run.HostRunError("pass --run-dir, or --repo to use the repository's latest run")
    context_actions = {
        "verify": "host verification cannot run",
        "render": "host documents cannot be rendered",
        "status": "host run status cannot be read",
        "cost": "host run cost cannot be reported",
    }
    if command in context_actions:
        _require_frozen_context(run_dir, context_actions[command], published_only=True)
    if command == "next":
        return host_run.next_tasks(run_dir, limit=args.max, owner=args.owner, reclaim_after=args.reclaim_after)
    if command == "submit":
        reported = {"total_tokens": args.usage_tokens, "tool_uses": args.tool_uses,
                    "duration_ms": args.duration_ms, "source": args.usage_source}
        return host_run.submit(run_dir, args.task, result=args.result, usage=reported)
    if command == "status":
        return host_run.status(run_dir)
    if command == "resume":
        return host_run.resume(run_dir, owner=args.owner, retry_failed=not args.keep_failed)
    if command == "retry":
        return host_run.retry(run_dir, args.task)
    if command == "release":
        return host_run.release(run_dir, args.task)
    if command == "render":
        return host_run.render(run_dir, pages=args.pages, page_budget_tokens=args.page_budget)
    if command == "name-check":
        from cbe import group_check
        return group_check.run(run_dir, model=args.model, config=args.config, sample=args.sample,
                               threshold=args.threshold, seed=args.seed, workers=args.workers)
    if command == "verify":
        return host_run.verify(run_dir)
    if command == "import-usage":
        return usage.import_usage(run_dir, args.harness, args.root)
    price = None
    if args.price:
        parts = [float(value) for value in args.price.split(",")]
        if len(parts) != 4:
            raise host_run.HostRunError("--price needs input,output,cache_write,cache_read")
        price = tuple(parts)
    return usage.cost(run_dir, model=args.model, price=price,
                         overhead=args.overhead or usage.DEFAULT_OVERHEAD_TOKENS)


def _graph(args: argparse.Namespace) -> tuple[dict, int]:
    """Run a ``cbe graph`` subcommand; return what to print and the exit code."""
    from cbe.graph import (
        BACKEND_FAILURE_CODES,
        GraphError,
        SUPPORTED_GRAPH_SCHEMAS,
        analyze_graph,
        default_registry,
        query_graph,
        read_graph_quality,
    )
    from cbe.graph_backends.registry import fallback_warning, overlay_warnings

    build_error = None
    if args.graph_command == "setup":
        value = default_registry(codegraph_bin=args.codegraph_bin, cbm_bin=args.cbm_bin,
                                 pyright_bin=args.pyright_bin).status_report()
        return value, 2 if (args.check and value["missing"]) else 0
    if args.graph_command == "build":
        try:
            graph = analyze_graph(
                args.repo,
                args.output,
                backend=args.backend,
                languages=args.languages,
                incremental=not args.full,
                timeout=args.timeout,
                codegraph_bin=args.codegraph_bin,
                cbm_bin=args.cbm_bin,
                overlays=[] if args.overlay == "none" else [args.overlay],
                pyright_bin=args.pyright_bin,
            )
        except GraphError as exc:
            if exc.graph is None:
                raise
            graph, build_error = exc.graph, str(exc)
        quality = read_graph_quality(graph)
        if warning := fallback_warning(graph):
            print(warning, file=sys.stderr)
        for warning in overlay_warnings(graph):
            print(f"cbe: {warning}", file=sys.stderr)
        failures = [d["message"] for d in graph["diagnostics"]
                    if d.get("code") in BACKEND_FAILURE_CODES]
        failures += [f"{c.get('language')}/{c.get('graph')}: {c.get('status')}"
                     for c in quality["incomplete_capabilities"] if c.get("status") == "failed"]
        if quality["dangling_edges"]["count"]:
            failures.append(f"dangling edges: {quality['dangling_edges']['count']} "
                            f"{quality['dangling_edges']['examples']}")
        if build_error:
            failures.append(build_error)
        if failures:
            print("cbe graph build: " + "; ".join(failures), file=sys.stderr)
        value = {"output": str(args.output), "schema": graph["schema"],
                 "backend": graph["backend"], "files": len(graph["source_manifest"]),
                 "nodes": len(graph["nodes"]), "edges": len(graph["edges"]),
                 "quality": quality,
                 "capabilities": graph["capabilities"], "diagnostics": graph["diagnostics"]}
    else:
        graph = json.loads(args.graph.read_text(encoding="utf-8"))
        if isinstance(graph, dict) and graph.get("schema") == "cbe-context/1":
            graph = graph.get("graph")
        if not isinstance(graph, dict):
            raise ValueError("input contains no graph; this run may have been planned without one")
        if args.graph_command == "capabilities":
            if graph.get("schema") not in SUPPORTED_GRAPH_SCHEMAS:
                raise ValueError("expected a cbe-graph/1 or cbe-graph/2 file")
            if args.repo is not None:
                from cbe.graph_backends.identity import repository_files
                quality = read_graph_quality(graph, existing_paths=repository_files(args.repo))
            else:
                quality = read_graph_quality(graph)
            value = {"backend": graph.get("backend"), "quality": quality,
                     "capabilities": graph.get("capabilities", []),
                     "diagnostics": graph.get("diagnostics", [])}
        else:
            value = query_graph(graph, paths=args.paths, kind=args.kind,
                                direction=args.direction, node_id=args.node_id)
    return value, 2 if build_error else 0


def _warn_deprecated(what: str, replacement: str) -> None:
    print(f"warning: {what} is deprecated and will be removed in the next release; use {replacement} instead", file=sys.stderr)


def _warn_deprecated_uses(args: argparse.Namespace) -> None:
    """One line for each thing on this command line that the next release removes (CHANGELOG, 4.6.1). It reads what
    was given, not what the run holds, so a run made with one of them says nothing until it is asked for again."""
    given = vars(args)
    command = " ".join(filter(None, (args.command, given.get("host_command"))))
    for used, what, replacement in (
            (given.get("pages") == "sections-checked", "`--pages sections-checked`", "`--pages sections`"),
            (given.get("pages") == "wide", "`--pages wide`", "`--pages budget` (the default) or `--pages sections`"),
            (command == "host name-check", "`cbe host name-check`", "`cbe host render --pages sections`"),
            (command == "host update-graph", "`cbe host update-graph`",
             "`cbe graph build REPO --output GRAPH`, then `cbe generate REPO --model MODEL --update RUN --graph GRAPH` "
             "or `cbe host plan REPO --update RUN --graph GRAPH`"),
            (given.get("explain_depth") is not None, "`--explain-depth`", "`cbe generate` without it"),
            (given.get("build_facts"), "`--build-facts`", "`--build-page`"),
            (command == "build-facts", "`cbe build-facts`", "`cbe generate --build-page` or `cbe host plan --build-page`"),
            (command == "ask" and not given["list"], "`cbe ask`", "`cbe query`"),
            (command == "ask" and given["list"], "`cbe ask --list`", "`cbe find`")):
        if used:
            _warn_deprecated(what, replacement)


def main(argv: list[str] | None = None) -> int:
    from cbe.grammars import ContextError

    parser = build_parser()
    argv = sys.argv[1:] if argv is None else argv
    parser.example_command = argv[0] if argv else ""
    args = parser.parse_args(argv)
    _warn_deprecated_uses(args)
    if args.command in {"find", "query", "ask"}:
        field = "id" if args.command == "query" else "term"
        positional, flagged = getattr(args, field + "_pos"), getattr(args, field)
        if isinstance(positional, list):  # several words, quoted or not
            positional = " ".join(positional) or None
        if positional is None and flagged is None:
            args.usage_parser.error(f"missing {field}")
        if positional is not None and flagged is not None and positional != flagged:
            args.usage_parser.error(f"positional {field} conflicts with --{field}")
        setattr(args, field, flagged if flagged is not None else positional)
    if args.command in {"find", "query", "ask", "source", "stale"}:
        args.run_dir = args.run_dir or _find_run(args)
    try:
        header_language = getattr(args, "header_language", None)
        if header_language:
            from dataclasses import replace
            from cbe.grammars import GRAMMARS, register_language

            spec = next(spec for spec in GRAMMARS if spec.name == header_language)
            register_language(replace(spec, suffixes=tuple(dict.fromkeys((*spec.suffixes, ".h")))))
        if args.command == "build-facts":
            from cbe import build_facts
            extracted = build_facts.extract(args.repo)
            if args.json:
                if args.brief_tokens:
                    extracted["brief_tokens"] = build_facts.brief_tokens(args.repo.name, extracted)
                print(json.dumps(extracted, ensure_ascii=False, indent=2))
            else:
                print(build_facts.render(args.repo.name, extracted), end="")
                if args.brief_tokens:
                    print(json.dumps(build_facts.brief_tokens(args.repo.name, extracted)), file=sys.stderr)
            return 0
        if args.command == "languages":
            from cbe.grammars import available_languages

            print(json.dumps(available_languages(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "graph":
            value, code = _graph(args)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return code
        if args.command == "context":
            from cbe.source_context import build_context, context_for_paths

            if args.context_command == "build":
                value = build_context(args.repo, args.paths, graph_path=args.graph)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                result = {"output": str(args.output), "schema": value["schema"],
                          "files": len(value["files"]), "chunks": len(value["chunks"]),
                          "diagnostics": value["diagnostics"]}
            else:
                value = json.loads(args.context.read_text(encoding="utf-8"))
                result = context_for_paths(value, args.paths)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "generate":
            from datetime import datetime, timezone
            from uuid import uuid4
            from cbe.generate import generate

            repo = args.repo.resolve()
            if args.resume and args.run_dir is None:
                from cbe.host_run import latest_run
                args.run_dir = latest_run(repo)
            run_dir = args.run_dir or (repo / ".codebase-analysis" / "runs" /
                (datetime.now(timezone.utc).strftime("generate-%Y%m%dT%H%M%SZ-") + uuid4().hex[:8]))
            if not args.model:
                raise ValueError("generate requires --model (the model ID at your endpoint); "
                                 "set the endpoint with --base-url and the key variable with --api-key-env")
            if args.resume and header_language:
                frozen = json.loads((run_dir / "context.json").read_text(encoding="utf-8"))
                if any(row["language"] != header_language for row in frozen["files"]
                       if Path(row["path"]).suffix.lower() == ".h"):
                    raise ValueError("header language differs from the frozen context; start a new plan")
            value = generate(repo, run_dir, model=args.model, config=args.config,
                             jobs=args.jobs, review=args.review, timeout=args.timeout, default_timeout=420,
                             effort=args.effort,
                             resume=args.resume, graph_path=args.graph, build_tokens=args.build_page,
                             api_base_url=args.base_url, api_key_env=args.api_key_env, update_from=args.update,
                             explain_depth=args.explain_depth,
                             build_facts=_facts_wanted(args), groups=args.groups, explain_tests=args.explain_tests,
                             exclude=args.exclude, overlay=args.overlay, pyright_bin=args.pyright_bin)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            # 3 means docs were rendered but some tasks are still pending.
            return 0 if value.get("status") == "complete" else 3
        if args.command == "video":
            from cbe.video import DEFAULT_MODULES, DEFAULT_SECONDS, make_film

            value = make_film(args.run_dir, args.out, showcase=args.showcase,
                              modules=args.modules or DEFAULT_MODULES,
                              seconds=args.seconds or DEFAULT_SECONDS, speed=args.speed,
                              chrome=args.chrome, ffmpeg=args.ffmpeg, kokoro_python=args.kokoro_python,
                              model=args.kokoro_model, voices=args.kokoro_voices, plan_only=args.plan_only)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return 0
        if args.command == "site":
            from cbe.site import run as site_run
            print(json.dumps(site_run(args), ensure_ascii=False, indent=2))
            return 0
        if args.command == "host":
            value = _host(args)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return 3 if args.host_command == "verify" and not value["ok"] else 0
        from cbe.catalog_query import (find_text, no_match_text, node_units_text, query, query_text, ranked, source,
                                       stale, stale_text)

        if args.command == "stale":
            report = stale(args.run_dir, args.repo)
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else stale_text(report), end="")
            return 0 if report["fresh"] else 3

        if args.command == "source":
            print(source(args.run_dir, args.id, context=args.context, repo=args.repo,
                         whole_file=args.whole_file), end="")
            return 0

        if args.command == "ask":
            from cbe import ask
            print(ask.find_report(args.run_dir, args.term, args.repo, max(args.limit, 1)) if args.list else
                  ask.ask_report(args.run_dir, args.term, args.repo, max(args.count, 1),
                                 slice_lines=max(args.lines, 1)), end="")
            return 0
        if args.command == "find":
            found = ranked(args.run_dir, args.term, args.limit)
            results = found["results"]
            if not results:
                print(no_match_text(args.run_dir, args.term), file=sys.stderr)
            elif found["partial"]:
                print(f'cbe: no entry holds every word of "{args.term}"; these hold some of them', file=sys.stderr)
            print(json.dumps(results, ensure_ascii=False, indent=2) if args.json else find_text(results),
                  end="\n" if args.json else "")
            return 0
        if args.brief and (args.json or args.units or args.edges):
            raise ValueError("cbe query --brief prints the card; drop --json, --units and --edges")
        if args.units:
            if args.json or args.edges:
                raise ValueError("cbe query --units prints text; drop --json and --edges")
            print(node_units_text(args.run_dir, args.id, args.depth), end="")
            return 0
        if args.depth is not None:
            raise ValueError("cbe query: --depth goes with --units")
        if args.edges:
            _require_frozen_context(args.run_dir, "raw edges cannot be expanded")
        record = query(args.run_dir, args.id, edges=args.edges, repo=args.repo,
                       docs_only=args.docs_only, context_lines=args.context)
        from cbe.card import brief_text
        print(json.dumps(record, ensure_ascii=False, indent=2) if args.json else
              brief_text(record) if args.brief else query_text(record),
              end="\n" if args.json else "")
        return 0
    except ContextError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False), file=sys.stderr)
        return 2
    except KeyError as exc:
        print(f"cbe: internal error: missing key {exc.args[0]}", file=sys.stderr)
        return 2
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
