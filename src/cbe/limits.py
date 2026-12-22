"""Unified o200k_base token limits for model-read and model-write surfaces.

All numeric limits here are measured in ``o200k_base`` tokens (the offline
tokenizer in :mod:`cbe.token_budget`).  Pre-decode/wire-size safety gates
(``grammars.MAX_FILE_BYTES``, ``api_completion.MAX_RESPONSE_BYTES``,
``third_party.MAX_BYTES``, ``video.MAX_BYTES``), diagnostic HTTP log slices,
non-LLM speech-rate constants (``video.py``), and structural item counts stay
in their native units.

Calibration basis (11 repositories, ``o200k_base``):
- Source code (n=1,209 files, 10.79 MB, 329,539 lines): P50 0.2470 tok/byte
  (weighted 0.2510), P50 7.25 / P75 8.21 / weighted 8.22 tok/line; numbered
  lines add ~2 tok/line prefix -> ~10 tok/numbered line.
- Signatures (n=24,530): P50 0.2353 / P75 0.2609 / weighted 0.2422 tok/char.
- Model prose (n=18,445): P50 1.5333 / P75 1.7222 tok/word; P50 0.2113 /
  P75 0.2283 / weighted 0.2120 tok/char.
- Group titles (n=2,817): P50 1.0000 / P75 1.2500 / P90 1.4000 tok/word.
- Capabilities (n=2,817): P50 1.4167 / P75 1.5385 / weighted 1.4222 tok/word.
- Concrete facts (n=4,056): P50 0.2703 / P75 0.3750 / weighted 0.2888 tok/char.
"""

from __future__ import annotations

from cbe.token_budget import _encoding, count_text_tokens

#: Empirical tokens per numbered source line (weighted 8.22 raw + ~2 line-number prefix).
TOKENS_PER_NUMBERED_LINE = 10

# --- Source chunking & declaration metadata (model-read) ---
DEFAULT_MAX_SEGMENT_TOKENS = 8_000   # 32 KiB * 0.2470 P50 tok/byte = 8,094
SIGNATURE_MAX_TOKENS = 100           # 400 chars * 0.2422 weighted tok/char = 96.9
CONCRETE_FACT_MAX_TOKENS = 48        # 160 chars * 0.2888 weighted tok/char = 46.2

# --- Shared titles, labels & layer tree (model-write) ---
#: Unified title ceiling (previously 9 words in layers and treename).
TITLE_MAX_TOKENS = 12                # 9 words * 1.25 P75 = 11.25
CAPABILITY_MAX_TOKENS = 65           # 45 words * 1.4222 weighted tok/word = 64.0
LABEL_MAX_TOKENS = 20                # 80 chars * ~0.24 tok/char = 19.2

# --- Folder / file group overviews (group_overview.py) ---
OVERVIEW_EXPLAIN_MAX_TOKENS = 130    # 600 chars * 0.2120 weighted tok/char = 127.2
OVERVIEW_ENTRY_MAX_TOKENS = 800      # 80 numbered lines * 10 tok/line
OVERVIEW_SOURCE_MAX_TOKENS = 2_000   # 200 numbered lines * 10 tok/line
OVERVIEW_MAX_TOKENS = 310            # 200 words * 1.5333 P50 tok/word = 306.7
OVERVIEW_CAPABILITY_MAX_TOKENS = 45  # 30 words * 1.4167 P50 tok/word = 42.5
SECTION_OVERVIEW_MAX_TOKENS = 185    # 120 words * 1.5333 P50 tok/word = 184.0
REPO_OVERVIEW_MAX_TOKENS = 230       # 150 words * 1.5333 P50 tok/word = 230.0

# --- Page briefs & main flows (page_briefs.py) ---
BRIEF_ENTRY_MAX_TOKENS = 800         # 80 numbered lines * 10 tok/line
BRIEF_PAGE_SOURCE_MAX_TOKENS = 1_700 # 170 numbered lines * 10 tok/line
BRIEF_FIELD_MAX_TOKENS = 700         # 70 numbered lines * 10 tok/line
BRIEF_FIELD_LINE_MAX_TOKENS = 40     # 160 chars * 0.2470 P50 tok/char = 39.5
BRIEF_SUMMARY_MAX_TOKENS = 32        # 140 chars * 0.2283 P75 tok/char = 32.0
BRIEF_CALL_MAX_TOKENS = 4_000        # 16,000 prompt chars * 0.25 tok/char = 4,000
BRIEF_MAX_TOKENS = 240               # 1,100 chars * 0.218 tok/char = 240
BRIEF_MIN_TOKENS = 16                # 80 chars * 0.2113 P50 tok/char = 16.9
FLOWS_MAX_TOKENS = 480               # 2,200 chars * 0.218 tok/char = 480
FLOWS_OVERVIEW_MAX_TOKENS = 320      # 1,500 chars * 0.2120 tok/char = 318
FLOWS_SNIPPET_MAX_TOKENS = 70        # 320 chars * 0.2120 tok/char = 67.8
FLOW_ITEM_MAX_TOKENS = 130           # 600 chars * 0.2120 tok/char = 127.2
FLOW_ITEM_MIN_TOKENS = 8             # 40 chars * 0.2120 tok/char = 8.5

# --- Explain-depth rewrites (deepen.py) ---
DEEPEN_UNIT_MAX_TOKENS = 1_600       # 160 numbered lines * 10 tok/line
DEEPEN_BATCH_MAX_TOKENS = 6_000      # 600 numbered lines * 10 tok/line
DEEPEN_EXPLAIN_MAX_TOKENS = 520      # 2,400 chars * 0.218 tok/char = 523
DEEPEN_EXPLAIN_MIN_TOKENS = 8        # 40 chars * 0.2120 tok/char = 8.5
DEEPEN_SUMMARY_MAX_TOKENS = 48       # 220 chars * 0.2120 tok/char = 46.6

# --- Live lookup slice shown to reading agents (ask.py) ---
ASK_SLICE_MAX_TOKENS = 400           # 40 numbered lines * 10 tok/line


def truncate_tokens(text: str, max_tokens: int, *, ellipsis: str = "") -> tuple[str, bool]:
    """Return ``(text, truncated)`` capped at ``max_tokens`` o200k_base tokens."""
    if max_tokens <= 0:
        return "", bool(text)
    enc = _encoding()
    tokens = enc.encode_ordinary(text)
    if len(tokens) <= max_tokens:
        return text, False
    ell_tokens = len(enc.encode_ordinary(ellipsis)) if ellipsis else 0
    use_ellipsis = bool(ellipsis) and max_tokens > ell_tokens
    keep = max(1, max_tokens - ell_tokens) if use_ellipsis else max_tokens
    head = enc.decode_bytes(tokens[:keep]).decode("utf-8", errors="ignore")
    out = (head + ellipsis) if use_ellipsis else head
    while keep > 1 and count_text_tokens(out) > max_tokens:
        keep -= 1
        head = enc.decode_bytes(tokens[:keep]).decode("utf-8", errors="ignore")
        out = (head + ellipsis) if use_ellipsis else head
    return out, True


def cut_sentence_tokens(text: str, max_tokens: int) -> str:
    """Cut ``text`` to ``max_tokens`` tokens, preferring a sentence boundary."""
    if count_text_tokens(text) <= max_tokens:
        return text
    head, _ = truncate_tokens(text, max_tokens)
    pos = head.rfind(". ")
    return head[: pos + 1] if pos >= 0 else head


def numbered_by_tokens(
    source: str,
    pairs: list[list[int]],
    max_tokens: int,
) -> tuple[str, int, list[list[int]]]:
    """Format numbered source lines within ``max_tokens`` o200k_base tokens.

    Returns ``(text, used_tokens, shown_line_ranges)``.  Always keeps at least
    one line per non-empty range when ``max_tokens > 0`` and nothing has been
    emitted yet.
    """
    rows = source.splitlines()
    out: list[str] = []
    shown: list[list[int]] = []
    used = 0
    for a, b in pairs:
        if max_tokens <= 0 or used >= max_tokens:
            break
        end_limit = min(b, len(rows))
        if end_limit < a:
            continue
        last_shown = a - 1
        for n in range(a, end_limit + 1):
            formatted = f"{n:>5}  {rows[n - 1]}"
            cost = count_text_tokens(formatted) + (1 if out else 0)
            if out and used + cost > max_tokens:
                break
            out.append(formatted)
            used += cost
            last_shown = n
        if last_shown >= a:
            shown.append([a, last_shown])
            if last_shown < b:
                out.append(f"  ... (lines {last_shown + 1}-{b} not shown)")
    return "\n".join(out), used, shown


def slice_lines_by_tokens(lines: list[str], max_tokens: int) -> tuple[list[str], int]:
    """Keep whole lines from ``lines`` within ``max_tokens`` tokens.

    Returns ``(kept_lines, remaining_count)``.  Always keeps at least the first
    line when ``lines`` is non-empty and ``max_tokens > 0``.
    """
    if not lines or max_tokens <= 0:
        return [], len(lines)
    kept: list[str] = []
    used = 0
    for line in lines:
        cost = count_text_tokens(line) + (1 if kept else 0)
        if kept and used + cost > max_tokens:
            break
        kept.append(line)
        used += cost
    return kept, len(lines) - len(kept)
