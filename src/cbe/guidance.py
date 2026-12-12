"""Full-pipeline role-specific context construction and guidance (Module 4).

Separates what each agent role needs to know — its judgment criteria, methods,
hard boundaries, and diagnostic soft signals — into one extensible registry so
``prompts.py``, ``layers.py``, and ``catalog_query.py`` share a single source of
truth instead of scattering contradictory hard-limit prose across files.

Design principles (R-21, R-22, R-23):
- Concrete methods and judgment criteria ALWAYS precede numeric signals.
- Numeric bounds (length, group size, balance ratio) are soft diagnostic signals,
  never silent truncation rules or crash thresholds.
- New agent roles can be registered through ``GuidanceRegistry`` without editing
  core pipeline modules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class RoleGuidance:
    """Structured guidance contract for one agent role in the CBE pipeline."""

    role: str
    purpose: str
    methods_and_criteria: tuple[str, ...]
    format_types: tuple[tuple[str, str], ...] = ()
    hard_boundaries: tuple[str, ...] = ()
    soft_signals: tuple[str, ...] = ()
    output_contract: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def render_instructions(self, *, heading: str | None = None, extra_context: str = "") -> str:
        """Render guidance in strict order: Purpose -> Methods/Criteria -> Forms -> Boundaries -> Soft Signals -> Output."""
        lines: list[str] = []
        if heading:
            lines.append(heading)
        lines.append(f"Role ({self.role}): {self.purpose}")
        lines.append("")
        lines.append("Methods and judgment criteria:")
        for item in self.methods_and_criteria:
            lines.append(f"- {item}")
        if self.format_types:
            lines.append("")
            lines.append("Explanation forms (choose the form that matches the unit's role):")
            for label, desc in self.format_types:
                lines.append(f"- {label}: {desc}")
        if self.hard_boundaries:
            lines.append("")
            lines.append("Hard boundaries:")
            for item in self.hard_boundaries:
                lines.append(f"- {item}")
        if self.soft_signals:
            lines.append("")
            lines.append("Soft signals (diagnostic guidelines, never hard truncation limits):")
            for item in self.soft_signals:
                lines.append(f"- {item}")
        if self.output_contract:
            lines.append("")
            lines.append("Output contract:")
            lines.append(self.output_contract)
        if extra_context:
            lines.append("")
            lines.append(extra_context)
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "purpose": self.purpose,
            "methods_and_criteria": list(self.methods_and_criteria),
            "format_types": [{"name": k, "description": v} for k, v in self.format_types],
            "hard_boundaries": list(self.hard_boundaries),
            "soft_signals": list(self.soft_signals),
            "output_contract": self.output_contract,
            "metadata": dict(self.metadata),
        }


ContextBuilder = Callable[..., dict[str, Any]]


class GuidanceRegistry:
    """Extensible registry of role guidance specs and context builders (R-22)."""

    def __init__(self) -> None:
        self._guidance: dict[str, RoleGuidance] = {}
        self._builders: dict[str, ContextBuilder] = {}

    def register(
        self,
        guidance: RoleGuidance,
        *,
        builder: ContextBuilder | None = None,
        replace: bool = True,
    ) -> None:
        if not replace and guidance.role in self._guidance:
            raise ValueError(f"role guidance already registered: {guidance.role!r}")
        self._guidance[guidance.role] = guidance
        if builder is not None:
            self._builders[guidance.role] = builder

    def get(self, role: str) -> RoleGuidance:
        if role not in self._guidance:
            available = ", ".join(sorted(self._guidance)) or "(none)"
            raise KeyError(f"unknown guidance role {role!r}; registered: {available}")
        return self._guidance[role]

    def roles(self) -> list[str]:
        return sorted(self._guidance)

    def build_context(self, role: str, **kwargs: Any) -> dict[str, Any]:
        guidance = self.get(role)
        builder = self._builders.get(role)
        if builder is not None:
            return builder(guidance, **kwargs)
        return {
            "role": guidance.role,
            "guidance": guidance.to_dict(),
            "instructions": guidance.render_instructions(),
            "payload": kwargs,
        }


# ------------------------------------------------------------------ Built-in 3 Core Roles

DETAIL_AUTHOR_GUIDANCE = RoleGuidance(
    role="detail_author",
    purpose=(
        "Write feature-grain explanations for code units so downstream readers understand "
        "what capability each unit delivers and how units combine, without repeating raw implementation lines."
    ),
    methods_and_criteria=(
        "Write one detail for every function, method and class in the list. A tiny one "
        "(a getter, a setter, a one-line predicate) gets one short phrase; do not skip it.",
        "Start with the subject: \"`parse_config` reads the file and ...\". The first sentence "
        "states the feature-level responsibility and what it returns or changes.",
        "Only if this unit's own source has a branch or caller prerequisite, add the one or two "
        "that matter most as \"when X, it does Y\": an if/elif/else or except case, a match arm, "
        "a conditional expression, a default value, or something the caller must already hold "
        "(an app context, a lock, an unprocessed input). Name the condition, not the statement.",
        "When the same step runs over two sets under different conditions or in different orders, "
        "write one clause for each set. Do not merge two different rules into one phrase.",
        "Key constants, configuration defaults, and limits may be written naturally when they clarify "
        "behavior; `verify_facts` checks them against live workspace source on sync and query.",
        "A run of trivial members of one class may share one grouped unit. A grouped unit needs a short `title` "
        "(2 to 6 words) and one `explain`; the sentence must name every symbol it covers.",
        "A file-level entry (its name ends in \"module code\") covers everything in the file outside "
        "functions, methods and classes in one sentence; a type alias or interface gets one short phrase.",
    ),
    format_types=(
        ("Step & Condition Branch Card",
         "Multi-branch functions or workflows: state the main goal, then explicit 'when X, it does Y' decision branches and caller prerequisites."),
        ("Interface Contract & Key-Value Table",
         "Public entrypoints, configuration maps, or schemas: state contract, key defaults/constants (checked by verify_facts), and failure modes."),
        ("Cross-Unit Feature Flow",
         "Orchestrators or stateful methods: explain how the unit coordinates collaborators or state transitions without retelling code line by line."),
        ("Simple Helper One-Liner",
         "Trivial getters, setters, wrappers, or predicates: one crisp sentence naming subject and return value."),
    ),
    hard_boundaries=(
        "Use ONLY the supplied source; never invent runtime behavior.",
        "Do not restate the signature, parameter names or types, and do not retell the statements line by line.",
        "Do not write call relations: call edges come from the program's graph, never from you.",
        "Do NOT emit 'source', a kind, an id or any line-range field: the program derives them from the numbered symbols.",
        "`uncertainties` (optional list of strings): only a real boundary the source does not settle.",
        '`extras` (optional list): {"topic": condition|failure|side_effect|field|contract, "note": one statement} only when the explain cannot carry it.',
    ),
    soft_signals=(
        "Typical length signal: 1 to 3 sentences, about 25 to 60 tokens (up to ~100 tokens for branching units; "
        "a unit whose source has no branch usually fits within ~60 tokens).",
        "Do not drop a condition to fit the length: a shorter answer that loses the branch is worse than a longer "
        "one that keeps it. Exceeding the signal emits a diagnostic only and is never silently truncated.",
    ),
    output_contract=(
        'Return exactly one JSON object, no Markdown fences, no commentary: '
        '{"units":[{"h":[12],"explain":"..."},{"h":[20,21,22],"title":"parse entrypoints","explain":"..."}],"notes":"optional"}'
    ),
    metadata={"forms_count": 4, "signal_tokens_plain": 60, "signal_tokens_branching": 100},
)


LAYER_ARCHITECT_GUIDANCE = RoleGuidance(
    role="layer_architect",
    purpose=(
        "Organize code units and lower-layer summaries into a coherent, top-down functional tree "
        "so readers navigate from broad capabilities to concrete units in minimal hops."
    ),
    methods_and_criteria=(
        "Group by functional cohesion (follow the work, not directory names): "
        "units -> modules asks what they do together; modules -> systems asks what they provide outside; "
        "systems -> whole asks what the system offers and depends on.",
        "Organize from broad to deep: only split a group or add a layer when reading the upper summary alone "
        "lets a reader either stop with the answer or choose the exact right child.",
        "On incremental updates, preserve existing group boundaries wherever unaffected and recompute only "
        "directly affected parents; stop upward propagation when a parent's semantic summary does not change.",
        "Treat candidate groups as hints only: split, merge, or move members whenever functional cohesion improves.",
        'A candidate group headed "keep N linked set(s) in one group" holds units linked in source '
        "(declaration+implementation, test+target, header+source): keep those linked units together when coherent.",
        "A function called from 20 or more places may go into a shared-utilities group.",
        "Write prose, not a listing: no call counts, symbols, file paths or generated labels in the sentences.",
    ),
    hard_boundaries=(
        "Every listed member must appear in exactly one group of your answer (complete, disjoint partition).",
        "Each group must provide non-empty `title`, `capability`, `summary`, and `members`.",
        "Titles within the same layer must be distinct.",
    ),
    soft_signals=(
        "Group size signal: typically 2 to 12 members per group (merge lone items with their closest neighbor "
        "and divide >12-member groups by function when natural; deviations emit quality signals rather than crashing).",
        "Chunk prompt_tokens balance signal: target max/min <= 1.8x across sibling layer tasks.",
        "Summary conciseness signal: title 2 to 6 words; capability one sentence (~25 words); summary 2 or 3 sentences.",
    ),
    output_contract=(
        'Answer with one JSON object and nothing else: '
        '{"groups": [{"title": "...", "capability": "...", "summary": "...", "members": ["u1", "u2"], "why": "..."}]}'
    ),
    metadata={"signal_min_group": 2, "signal_max_group": 12, "signal_balance_ratio": 1.8},
)


QUERY_CONSUMER_GUIDANCE = RoleGuidance(
    role="query_consumer",
    purpose=(
        "Consume a bounded, high-precision context package combining feature-level explanation, "
        "live workspace source slices, fact-verification status, and 1-hop graph neighbors."
    ),
    methods_and_criteria=(
        "Read in order: (1) functional location and concise explanation to grasp role and intent -> "
        "(2) live workspace source slice as ground truth for exact defaults, constants, and control flow -> "
        "(3) 1-hop graph neighbors only when execution or data flow leaves this slice.",
        "Stop as soon as the live slice and explanation settle your question; do not dump whole files "
        "or follow unrelated neighbors.",
        "If `fact_check.stale_recommended` is true or `fact_check.drifted_facts` is non-empty, trust the "
        "live workspace source slice over the cached explanation and note the drifted value.",
        "Use `neighbors` (outgoing/incoming 1-hop edges) to pick the single next symbol to query when "
        "cross-unit behavior is needed.",
    ),
    hard_boundaries=(
        "Never substitute frozen historical snapshots when live workspace source is unreachable; "
        "surface the unavailability and snapshot commit explicitly.",
        "Cite exact live line ranges from `live_source` rather than stale catalog line numbers.",
    ),
    soft_signals=(
        "Precision-first signal: keep injected slices tightly scoped to the requested symbol or class attribute "
        "(e.g., slice `Flask.default_config` alone rather than dumping the whole class).",
        "Follow-up budget signal: expand at most 1 hop at a time and stop once evidence is sufficient.",
    ),
    output_contract=(
        "Context package schema: {role, guidance, location, explanation, live_source, fact_check, neighbors, snapshot_meta}"
    ),
)


def _build_detail_author_context(
    guidance: RoleGuidance,
    *,
    paths: list[str] | None = None,
    symbols_block: str = "",
    source_block: str = "",
    issues: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "role": guidance.role,
        "guidance": guidance.to_dict(),
        "instructions": guidance.render_instructions(heading="DETAIL STYLE:"),
        "paths": list(paths or []),
        "symbols_block": symbols_block,
        "source_block": source_block,
        "issues": list(issues or []),
    }


def _build_layer_architect_context(
    guidance: RoleGuidance,
    *,
    level: int = 1,
    member_noun: str = "units",
    blocks: list[str] | None = None,
    member_count: int | None = None,
    expected_groups: int | None = None,
) -> dict[str, Any]:
    return {
        "role": guidance.role,
        "guidance": guidance.to_dict(),
        "instructions": guidance.render_instructions(),
        "level": level,
        "member_noun": member_noun,
        "member_count": member_count,
        "expected_groups": expected_groups,
        "blocks": list(blocks or []),
    }


def _build_query_consumer_context(
    guidance: RoleGuidance,
    *,
    record: dict[str, Any],
    live_slices: list[dict[str, Any]] | None = None,
    fact_check: dict[str, Any] | None = None,
    neighbors: dict[str, Any] | None = None,
    snapshot_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    location = {
        "id": record.get("id"),
        "display_name": record.get("display_name") or record.get("name") or record.get("id"),
        "kind": record.get("kind"),
        "node": record.get("node"),
        "page": record.get("page"),
        "ranges": record.get("ranges") or [],
    }
    explanation = {
        "summary": record.get("summary") or "",
        "explain": record.get("explain") or "",
        "extras": record.get("extras") or [],
        "uncertainties": record.get("uncertainties") or [],
    }
    neighbor_view = neighbors if neighbors is not None else {
        "outgoing": list(record.get("outgoing") or [])[:12],
        "incoming": list(record.get("incoming") or [])[:12],
    }
    freshness = dict(snapshot_meta or {})
    if fact_check and fact_check.get("stale_recommended"):
        freshness["status"] = "explanation_drifted_live_source_authoritative"
    elif live_slices:
        freshness.setdefault("status", "live_source_verified")
    else:
        freshness.setdefault("status", "docs_only")

    action_hint = (
        "Explanation contains drifted facts relative to live source — rely on `live_source` as ground truth."
        if (fact_check and fact_check.get("stale_recommended"))
        else "Live source matches explanation. Stop if sufficient; inspect `neighbors` only for cross-unit calls."
        if live_slices
        else "Docs-only mode (no live workspace source loaded). Pass `--repo` for live code details."
    )
    return {
        "role": guidance.role,
        "guidance": {
            "purpose": guidance.purpose,
            "methods_and_criteria": list(guidance.methods_and_criteria),
            "soft_signals": list(guidance.soft_signals),
            "action_hint": action_hint,
        },
        "location": location,
        "explanation": explanation,
        "live_source": list(live_slices or []),
        "fact_check": fact_check,
        "neighbors": neighbor_view,
        "snapshot_meta": freshness,
    }


DEFAULT_GUIDANCE_REGISTRY = GuidanceRegistry()
DEFAULT_GUIDANCE_REGISTRY.register(DETAIL_AUTHOR_GUIDANCE, builder=_build_detail_author_context)
DEFAULT_GUIDANCE_REGISTRY.register(LAYER_ARCHITECT_GUIDANCE, builder=_build_layer_architect_context)
DEFAULT_GUIDANCE_REGISTRY.register(QUERY_CONSUMER_GUIDANCE, builder=_build_query_consumer_context)


def get_role_guidance(role: str, *, registry: GuidanceRegistry | None = None) -> RoleGuidance:
    return (registry or DEFAULT_GUIDANCE_REGISTRY).get(role)


def register_role_guidance(
    guidance: RoleGuidance,
    *,
    builder: ContextBuilder | None = None,
    registry: GuidanceRegistry | None = None,
) -> None:
    (registry or DEFAULT_GUIDANCE_REGISTRY).register(guidance, builder=builder)


def build_query_context(
    record: dict[str, Any],
    *,
    live_slices: list[dict[str, Any]] | None = None,
    fact_check: dict[str, Any] | None = None,
    neighbors: dict[str, Any] | None = None,
    snapshot_meta: dict[str, Any] | None = None,
    registry: GuidanceRegistry | None = None,
) -> dict[str, Any]:
    """Construct the closed-loop query consumer context package (R-13, R-23)."""
    return (registry or DEFAULT_GUIDANCE_REGISTRY).build_context(
        "query_consumer",
        record=record,
        live_slices=live_slices,
        fact_check=fact_check,
        neighbors=neighbors,
        snapshot_meta=snapshot_meta,
    )
