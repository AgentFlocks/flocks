"""SessionCompaction — context overflow orchestrator.

Coordinates overflow detection, pruning, summarization, and memory flush
to manage context window limits.  Delegates heavy lifting to sibling modules.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import os
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Awaitable, Callable, List, Optional, Dict, Any, Literal

from flocks.utils.log import Log
from flocks.session.prompt import SessionPrompt
from .policy import CompactionPolicy
from .models import (
    CompactionResult,
    DEFAULT_COMPACTION_PROMPT,
    PRESERVE_LAST_STEPS,
    ITERATIVE_SUMMARY_REBUILD_INTERVAL,
)
from . import pruning, summary

log = Log.create(service="session.compaction")

# Optional progress sink injected by the route layer so the front-end can
# render a multi-stage "Compacting..." panel instead of a 30–60 s opaque
# spinner.  Kept dependency-free: the callback signature is just
# ``(stage, data) -> Awaitable[None]``.  Producers MUST tolerate a
# ``None`` callback (silent / no-op) and any exception raised by the
# sink — progress reporting is observability, never a correctness
# contract for compaction itself.  See ``_emit_progress`` below.
ProgressCallback = Callable[[str, Dict[str, Any]], Awaitable[None]]

# Budget for re-injecting the user's archived requests after an automatic
# compaction (see ``_build_post_compaction_context``), by context tier value.
_POST_COMPACTION_REQUEST_CHARS = {"medium": 4000, "large": 8000, "xlarge": 8000}
_POST_COMPACTION_REQUEST_ITEM_CHARS = 2000

# Share of the usable context the verbatim tail kept by a compaction may use.
# The summary covers everything archived, and a larger tail would leave the
# prompt close enough to the threshold to compact again on the next step.
_PRESERVED_TAIL_CONTEXT_RATIO = 0.30


def _role_of(message: Any) -> str:
    role = getattr(message, "role", "")
    return getattr(role, "value", role) or ""


# ---------------------------------------------------------------------------
# Iterative summary state (E1 — see docs/design/context-compaction-v2.md §E1)
# ---------------------------------------------------------------------------
#
# Process-local cache of the latest summary text + compaction count per
# session.  Used to feed ``DEFAULT_COMPACTION_PROMPT_WITH_PREVIOUS`` so the
# model only has to merge new turns into the prior summary rather than
# rebuilding everything from scratch.
#
# Process-local (not persisted): on worker restart the cache empties and
# the next compaction falls back to the full prompt — exactly the same
# behaviour we want at the periodic "rebuild" milestone.  Keep size bounded
# via a simple FIFO eviction so a long-running worker that has handled many
# sessions does not grow unboundedly.
_SUMMARY_CACHE_MAX = 1024
_iterative_summary_cache: "OrderedDict[str, tuple[str, int]]" = OrderedDict()


def _get_iterative_summary_state(session_id: str) -> tuple[Optional[str], int]:
    """Return ``(previous_summary, compaction_count)`` for the session.

    Returns ``(None, 0)`` when the session has never been compacted in
    this process (or was evicted).
    """
    if not session_id:
        return None, 0
    cached = _iterative_summary_cache.get(session_id)
    if cached is None:
        return None, 0
    previous, count = cached
    # Refresh LRU ordering — keep hot sessions at the tail.
    _iterative_summary_cache.move_to_end(session_id)
    return previous, count


def _store_iterative_summary_state(session_id: str, summary_text: str, count: int) -> None:
    """Persist the latest summary for the next compaction round.

    No-op when ``session_id`` or ``summary_text`` is empty.
    """
    if not session_id or not summary_text:
        return
    _iterative_summary_cache[session_id] = (summary_text, count)
    _iterative_summary_cache.move_to_end(session_id)
    # FIFO eviction once the cache exceeds the cap.
    while len(_iterative_summary_cache) > _SUMMARY_CACHE_MAX:
        _iterative_summary_cache.popitem(last=False)


def _should_force_full_rebuild(count: int) -> bool:
    """True every ``ITERATIVE_SUMMARY_REBUILD_INTERVAL`` compactions.

    The first compaction always rebuilds (count=0 → no cached summary).
    From then on we drop the cache every Nth compaction to bound any
    semantic drift accumulating across iterative updates.
    """
    if count <= 0:
        return False
    return count % ITERATIVE_SUMMARY_REBUILD_INTERVAL == 0


def reset_iterative_summary_cache(session_id: Optional[str] = None) -> None:
    """Test / admin helper to clear cached summaries.

    When ``session_id`` is None, clears the whole cache.  Otherwise drops
    just the entry for that session.
    """
    if session_id is None:
        _iterative_summary_cache.clear()
        return
    _iterative_summary_cache.pop(session_id, None)


# ---------------------------------------------------------------------------
# E4 — Anti-thrashing compaction history
# ---------------------------------------------------------------------------
#
# When pruning + summarisation only frees ~3% of the context window we have
# almost certainly run into an irreducible payload (oversize tool result,
# very long user message...).  Repeating compaction every turn in that case
# wastes provider tokens AND user latency.  We track per-session
# "ineffective" attempts and, after a few in a row, suppress the next K
# compactions to give the conversation a chance to advance on its own.
# ---------------------------------------------------------------------------

# Savings below this fraction are considered "ineffective" (≈ 5%).  Tuned
# so a Stage-3 fallback or a truncate-only round trips the counter while a
# real summarisation (typically 60-90% savings) does not.
INEFFECTIVE_SAVINGS_THRESHOLD = 0.05

# Consecutive ineffective attempts allowed before we enter cooldown.
COOLDOWN_AFTER_INEFFECTIVE = 3

# How many subsequent compaction REQUESTS we silently skip while cooling.
COOLDOWN_SUPPRESS_COMPACTIONS = 5


@dataclass
class CompactionHistory:
    """Per-session anti-thrashing accounting and summary failure tracking.

    ``last_savings_ratio`` is informational; the field that actually
    drives the suppression behaviour is ``cooldown_remaining``: while
    it's positive we silently return ``"continue"`` from ``process()``.

    ``summary_cooldown_until`` (monotonic seconds) mirrors hermes-agent's
    per-session summary failure cooldown so transient provider errors don't
    trigger an LLM call on every compaction attempt until the window expires.
    ``summary_last_error`` is a short description of the triggering failure
    kept for log/debug purposes.
    """
    last_savings_ratio: float = 1.0
    ineffective_count: int = 0
    cooldown_remaining: int = 0
    total_attempts: int = 0
    total_skipped: int = 0
    # Summary-failure cooldown (hermes-style per-error-type backoff)
    summary_cooldown_until: float = 0.0
    summary_last_error: str = ""


_HISTORY_CACHE_MAX = 1024
_compaction_history: "OrderedDict[str, CompactionHistory]" = OrderedDict()


def _get_compaction_history(session_id: str) -> CompactionHistory:
    if not session_id:
        return CompactionHistory()
    history = _compaction_history.get(session_id)
    if history is None:
        history = CompactionHistory()
        _compaction_history[session_id] = history
    _compaction_history.move_to_end(session_id)
    while len(_compaction_history) > _HISTORY_CACHE_MAX:
        _compaction_history.popitem(last=False)
    return history


def reset_compaction_history(session_id: Optional[str] = None) -> None:
    """Test/admin helper to wipe anti-thrashing state."""
    if session_id is None:
        _compaction_history.clear()
        return
    _compaction_history.pop(session_id, None)


# ---------------------------------------------------------------------------
# Background memory-flush task tracking
# ---------------------------------------------------------------------------
#
# Memory flush (``_flush_memory_to_daily`` → ``extract_and_save``) issues a
# second LLM call after the summary has already been generated.  It writes to
# a daily memory file but is NOT required for the session to continue, so we
# run it in the background to avoid blocking the post-compaction continuation.
#
# A module-level set keeps a strong reference to in-flight tasks so they are
# not garbage-collected mid-flight (Python's ``asyncio.create_task`` only
# holds a weak reference).  The done-callback removes finished tasks from the
# set and logs any exception.
#
# Concurrency safety:
#   * ``daily.write_daily(append=True)`` is *not* atomic — it does a
#     read-modify-write on the daily memory file.  When the synchronous flush
#     was inlined into ``process()`` two flushes for the same session could
#     never overlap.  Now that we fire-and-forget, two consecutive
#     compactions on the same session would race and silently drop the older
#     memory.  We restore strict per-session serialisation via
#     ``_session_flush_locks`` while still letting *different* sessions run
#     in parallel.
#   * The background task is wrapped in ``asyncio.wait_for`` so that a stuck
#     provider call cannot hold ``chat_messages`` / ``provider`` references
#     forever.  See ``_DEFAULT_FLUSH_TIMEOUT_SECONDS`` (currently 90s) and
#     override per-deployment via ``FLOCKS_COMPACTION_FLUSH_TIMEOUT``.
#
# Set ``FLOCKS_COMPACTION_FLUSH_BACKGROUND=0`` to fall back to the legacy
# synchronous behaviour (useful for tests or debugging).

_FLUSH_TASK_NAME_PREFIX = "compaction.flush."

# Default upper bound on a single background flush.  ``extract_and_save``
# normally finishes in 5–30s; 90s gives us ~3x slack for cold provider
# starts / large contexts without holding ``chat_messages`` references for
# minutes when the LLM call truly wedges.  Override per deployment via
# ``FLOCKS_COMPACTION_FLUSH_TIMEOUT``.
_DEFAULT_FLUSH_TIMEOUT_SECONDS = 90

_pending_flush_tasks: set[asyncio.Task] = set()
_session_flush_locks: dict[str, asyncio.Lock] = {}


# ---------------------------------------------------------------------------
# Last-error breadcrumb for "stop" returns
# ---------------------------------------------------------------------------
#
# ``SessionCompaction.process`` historically returns the literal "stop" on
# any unrecoverable error, swallowing the underlying provider exception
# (e.g. ``Error code: 529 - {'error': {'message': '模型服务暂时不可用'}}``).
# Callers like ``session_loop`` only need to know whether to halt, but the
# manual ``/compact`` path in ``server/routes/session.py`` raises
# ``RuntimeError("Compaction failed")`` which surfaces to the UI as a
# useless red toast.
#
# We keep ``return "stop"`` to preserve the loop contract, but stash the
# user-facing message here so ``_run_session_compaction`` can raise a
# detailed RuntimeError that the SSE ``session.error`` payload propagates
# verbatim to the toast.  Consumption is single-shot (the manual
# ``/compact`` path ``pop``s on read); the auto-compaction path in
# ``session_loop`` writes but never reads, so we cap the cache size with
# an LRU eviction policy to prevent unbounded growth on long-running
# instances where many sessions fail compaction without ever being
# manually retried.
_LAST_ERROR_MAX_ENTRIES = 256
# Keep the toast readable.  Provider exceptions can embed huge JSON
# payloads or stack traces; the UI shows this verbatim so we cap it.
_LAST_ERROR_MAX_LEN = 500
# Matches a trailing repr-formatted dict at the end of the error string,
# anchored on the dict opening brace.  We use ``re.search`` (not
# ``partition``) so embedded ``" - "`` separators inside the leading
# context (e.g. ``"500 - upstream error - {...}"``) don't fool us.
_PROVIDER_ERROR_PAYLOAD_RE = re.compile(r"(\{.*\})\s*$", re.DOTALL)
# Matches ``Error code: 529`` (or similar) at the start, used as a
# grep-friendly prefix for screenshots.
_PROVIDER_ERROR_CODE_RE = re.compile(r"^\s*Error code:\s*\d+", re.IGNORECASE)

_last_compaction_error: "OrderedDict[str, str]" = OrderedDict()


def _record_compaction_error(session_id: str, error: BaseException) -> None:
    """Stash a user-facing message for the next ``pop_last_compaction_error``.

    Tries to extract the human-readable ``message`` field from JSON-shaped
    provider errors (most OpenAI-compatible SDKs include a literal
    ``{"error": {"message": "..."}}`` block in ``str(exc)``).  Falls back
    to the raw ``str(exc)`` otherwise — *never* fabricates a generic
    "Compaction failed", because the whole point of this helper is to
    avoid that.

    The detail is truncated and the per-session cache is bounded so the
    UI toast stays readable and we never leak memory across thousands of
    failed sessions.
    """
    raw = str(error).strip()
    detail = _extract_provider_message(raw) or raw or type(error).__name__
    if len(detail) > _LAST_ERROR_MAX_LEN:
        # Keep head (carries the HTTP code + start of message) and add a
        # visible truncation marker so users know it's been clipped.
        detail = detail[: _LAST_ERROR_MAX_LEN - 1].rstrip() + "…"
    _last_compaction_error[session_id] = detail
    _last_compaction_error.move_to_end(session_id)
    while len(_last_compaction_error) > _LAST_ERROR_MAX_ENTRIES:
        _last_compaction_error.popitem(last=False)


def pop_last_compaction_error(session_id: str) -> Optional[str]:
    """Return + clear the last error recorded for ``session_id``."""
    return _last_compaction_error.pop(session_id, None)


async def _emit_progress(
    callback: Optional[ProgressCallback],
    stage: str,
    data: Optional[Dict[str, Any]] = None,
) -> None:
    """Best-effort progress emit.

    Swallows any callback exception (and logs WARN) so a flaky SSE sink
    or a disconnected front-end can never cause the compaction itself
    to fail.  Returns immediately when ``callback`` is ``None``.
    """
    if callback is None:
        return
    try:
        await callback(stage, dict(data or {}))
    except Exception as exc:
        log.warn("compaction.progress.emit_error", {
            "stage": stage,
            "error": str(exc),
        })


def _extract_provider_message(text: str) -> Optional[str]:
    """Best-effort: pull the inner ``message`` out of an SDK error string.

    OpenAI-compatible SDKs format errors like
    ``Error code: 529 - {'error': {'message': '模型服务暂时不可用',
    'type': 'SERVICE_UNAVAILABLE'}}``.  The dict is repr-formatted
    (single quotes), so ``json.loads`` won't work directly; we anchor on
    the trailing ``{...}`` payload and run ``ast.literal_eval`` on it.
    Returns ``None`` if the pattern doesn't match — the caller falls
    back to the raw text.

    Anchoring on the trailing dict (rather than splitting on the *first*
    ``" - "``) is deliberate: provider error strings sometimes contain
    stray ``" - "`` separators in the leading context (e.g.
    ``"500 - upstream error - {...}"``) which would otherwise feed
    invalid syntax to ``literal_eval``.
    """
    if not text:
        return None
    match = _PROVIDER_ERROR_PAYLOAD_RE.search(text)
    if not match:
        return None
    try:
        parsed = ast.literal_eval(match.group(1))
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    if not isinstance(parsed, dict):
        return None
    err = parsed.get("error")
    if not isinstance(err, dict):
        return None
    msg = err.get("message")
    if not isinstance(msg, str) or not msg.strip():
        return None
    # Prepend the HTTP code if present so users / ops can still grep for
    # "529" in screenshots.
    head = text[: match.start()].strip().rstrip("-").strip()
    code_prefix = f"{head} — " if _PROVIDER_ERROR_CODE_RE.match(head) else ""
    return f"{code_prefix}{msg.strip()}"


def _flush_in_background_enabled() -> bool:
    raw = os.getenv("FLOCKS_COMPACTION_FLUSH_BACKGROUND", "1").strip().lower()
    return raw not in {"0", "false", "no", "off", ""}


def _flush_timeout_seconds() -> float:
    raw = os.getenv("FLOCKS_COMPACTION_FLUSH_TIMEOUT")
    if raw is None or raw.strip() == "":
        return float(_DEFAULT_FLUSH_TIMEOUT_SECONDS)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        log.warn("compaction.flush.timeout_parse_error", {
            "raw": raw,
            "fallback": _DEFAULT_FLUSH_TIMEOUT_SECONDS,
        })
        return float(_DEFAULT_FLUSH_TIMEOUT_SECONDS)
    if value <= 0:
        log.warn("compaction.flush.timeout_non_positive", {
            "raw": raw,
            "fallback": _DEFAULT_FLUSH_TIMEOUT_SECONDS,
        })
        return float(_DEFAULT_FLUSH_TIMEOUT_SECONDS)
    return value


# ---------------------------------------------------------------------------
# Hermes-style pre-pruning for summarization (see docs comparison §工具处理)
# ---------------------------------------------------------------------------
#
# Before feeding chat_messages to the single-pass LLM, we apply three passes
# that mirror hermes-agent's ``_prune_old_tool_results`` strategy:
#
#   Pass 1 — MD5 dedup: messages with identical content outside the tail are
#             replaced with a 1-line back-reference placeholder.
#   Pass 2 — Large-content compression: messages outside the tail with
#             >``_PRE_PRUNE_THRESHOLD_CHARS`` characters have their tool
#             input/output reduced to a single informative line so the
#             summarizer sees a compact record of every turn rather than raw
#             multi-KB blobs.  User messages and the assistant's own text are
#             kept (see ``_compress_message_for_summary``).
#
# "Tail" = the most recent messages that fit within
# ``overflow_threshold × _PRE_PRUNE_TAIL_RATIO`` tokens; head = first
# ``_PRE_PRUNE_HEAD_N`` messages (always protected regardless of budget).

_PRE_PRUNE_THRESHOLD_CHARS = 200   # messages longer than this are candidates
_PRE_PRUNE_TAIL_RATIO      = 0.20  # fraction of overflow_threshold kept as tail
_PRE_PRUNE_HEAD_N          = 3     # always protect the first N messages (hermes: protect_first_n)
_PRE_PRUNE_NARRATIVE_CHARS = 1200  # own text kept per compressed assistant message
_SUMMARY_INPUT_BUDGET_RATIO = 0.5  # share of usable context the transcript may use
_SUMMARY_INPUT_USER_CHARS  = 1000  # middle user messages shrink to this when over budget

# Start of a ``[tool: name] input: …`` / ``output: …`` block written by
# ``SessionCompaction._extract_chat_messages`` after the message's own text.
_TOOL_BLOCK_START_RE = re.compile(r"^\[tool(?::[^\]]*)?\] (?:input|output): ", re.MULTILINE)


def _md5_short(text: str) -> str:
    """Return a 12-char hex MD5 of ``text`` for cheap content deduplication."""
    return hashlib.md5(text.encode("utf-8", errors="replace")).hexdigest()[:12]


def _summarize_message_to_line(role: str, content: str) -> str:
    """Compress a large message to a single informative line.

    Parses flocks's ``[tool: name] output: ...`` format to produce a hermes-
    style ``[tool_name] preview... (N lines, N chars)`` summary.  Falls back
    to a generic role+preview line for non-tool content.
    """
    char_count = len(content)
    line_count = content.count("\n") + 1

    # Collect all tool names mentioned in the content.
    tool_names = re.findall(r'\[tool:\s*([^\]]+)\]', content)
    if tool_names:
        distinct = list(dict.fromkeys(t.strip() for t in tool_names))
        tools_label = ", ".join(distinct[:3])
        if len(distinct) > 3:
            tools_label += f" +{len(distinct) - 3} more"
        return f"[{role}|tools: {tools_label}] ({line_count} lines, {char_count:,} chars)"

    preview = content.split("\n")[0][:80].strip()
    if len(content) > 80:
        preview += "…"
    return f"[{role}] {preview} ({line_count} lines, {char_count:,} chars)"


def _compress_message_for_summary(role: str, content: str) -> str:
    """Shrink an old message for the summarizer without losing what was said.

    User messages stay verbatim: they carry the requirements, and collapsing
    them to an 80-char preview is how task background went missing after a
    compaction.  For other roles only the bulky tool input/output collapses to
    one line; the model's own text (plans, findings) is kept, capped.
    """
    if role == "user":
        return content
    match = _TOOL_BLOCK_START_RE.search(content)
    narrative = (content if match is None else content[:match.start()]).strip()
    if len(narrative) > _PRE_PRUNE_NARRATIVE_CHARS:
        narrative = narrative[:_PRE_PRUNE_NARRATIVE_CHARS].rstrip() + "…"
    if match is None:
        return narrative
    tool_line = _summarize_message_to_line(role, content[match.start():])
    return f"{narrative}\n{tool_line}" if narrative else tool_line


def _prune_chat_messages_for_summary(
    chat_messages: list,
    policy: Optional["CompactionPolicy"],
) -> list:
    """Apply hermes-style pre-pruning to chat_messages before summarization.

    Returns a new list; the original is never mutated.

    Three passes (all operate on messages *outside* the protected head+tail):
      1. MD5 dedup — older messages with identical content get a 1-line
         back-reference; the most recent copy is preserved intact.
      2. Large-content compression — remaining old messages whose content
         exceeds ``_PRE_PRUNE_THRESHOLD_CHARS`` are shrunk by
         ``_compress_message_for_summary`` (user messages are kept as-is).
      3. Budget — ``_fit_summary_input_budget`` shrinks further if the
         transcript would still outgrow half of the usable context.

    "Tail" budget = ``overflow_threshold × _PRE_PRUNE_TAIL_RATIO`` tokens
    (measured with ``SessionPrompt.count_tokens``).  Head = first
    ``_PRE_PRUNE_HEAD_N`` messages.
    """
    if not chat_messages:
        return chat_messages

    n = len(chat_messages)
    head_n = min(_PRE_PRUNE_HEAD_N, n)

    # Tail budget in tokens (overflow_threshold is 85 % × context_window).
    # Counted with the CJK-aware estimator: sizing it as chars × 4 let an
    # all-Chinese tail grow to roughly four times the intended budget.
    if policy and policy.overflow_threshold > 0:
        tail_budget_tokens = int(policy.overflow_threshold * _PRE_PRUNE_TAIL_RATIO)
    else:
        tail_budget_tokens = 20_000  # ~20 K tokens default when no policy

    # Walk backward to find the tail boundary index
    tail_start = n
    accumulated = 0
    for i in range(n - 1, head_n - 1, -1):
        msg_tokens = SessionPrompt.count_tokens(_content_text(chat_messages[i]))
        if accumulated + msg_tokens > tail_budget_tokens and (n - i) >= 3:
            tail_start = i + 1
            break
        accumulated += msg_tokens
        tail_start = i

    # Ensure at least head_n messages are excluded from pruning
    tail_start = max(tail_start, head_n)
    # Messages from here on are the recent tail proper; anchoring the latest
    # user message below may pull older steps of its turn in front of it.
    recent_tail_start = tail_start

    # CRITICAL: ensure the most recent user message is in the tail.
    # If a huge tool output occupies all of tail_budget_chars, the latest
    # user message can slip into the middle region and get compressed into
    # a one-line summary, effectively erasing the active task.  Mirrors
    # hermes-agent's _ensure_last_user_message_in_tail (#10896 there).
    last_user_idx = -1
    for i in range(n - 1, head_n - 1, -1):
        role = (chat_messages[i].role if hasattr(chat_messages[i], "role") else "")
        if role == "user":
            last_user_idx = i
            break
    if last_user_idx >= 0 and last_user_idx < tail_start:
        log.debug("compaction.pre_prune.anchor_user_msg", {
            "old_tail_start": tail_start,
            "new_tail_start": last_user_idx,
            "user_msg_idx": last_user_idx,
        })
        tail_start = last_user_idx

    # Pass 1: MD5 dedup — walk backward so the *most recent* copy survives
    seen_hashes: dict = {}  # hash → latest index that owns this content
    for i in range(n - 1, -1, -1):
        msg = chat_messages[i]
        content = msg.content if hasattr(msg, "content") else ""
        if not isinstance(content, str):
            content = str(content)
        if len(content) >= _PRE_PRUNE_THRESHOLD_CHARS:
            h = _md5_short(content)
            if h not in seen_hashes:
                seen_hashes[h] = i  # first seen from the tail = the latest

    # Build result applying both passes to the middle region
    result = []
    for i, msg in enumerate(chat_messages):
        in_protected = (i < head_n) or (i >= tail_start)
        content = msg.content if hasattr(msg, "content") else ""
        if not isinstance(content, str):
            content = str(content)

        if in_protected or len(content) < _PRE_PRUNE_THRESHOLD_CHARS:
            result.append(msg)
            continue

        # Pass 1: is this an older duplicate?
        h = _md5_short(content)
        if h in seen_hashes and seen_hashes[h] != i:
            new_content = "[Duplicate message — same content as a more recent message]"
            result.append(_make_chat_message(msg, new_content))
            continue

        # Pass 2: compress large old message
        role = msg.role if hasattr(msg, "role") else "unknown"
        new_content = _compress_message_for_summary(role, content)
        if new_content == content:
            result.append(msg)
        else:
            result.append(_make_chat_message(msg, new_content))

    return _fit_summary_input_budget(
        chat_messages, result, head_n, tail_start, recent_tail_start, policy,
    )


def _content_text(message: Any) -> str:
    content = message.content if hasattr(message, "content") else ""
    return content if isinstance(content, str) else str(content)


def _fit_summary_input_budget(
    original: list,
    result: list,
    head_n: int,
    tail_start: int,
    recent_tail_start: int,
    policy: Optional["CompactionPolicy"],
) -> list:
    """Pass 3: keep the summary transcript within half of the usable context.

    Passes 1-2 keep user messages and the assistant's own text, which on a
    long session (hundreds of steps with reasoning the provider never counted
    in the prompt) can outgrow the model's window and make the summary call
    itself fail.  Over budget, the oldest middle assistant messages go back
    to a single line first, then middle user messages are shortened, then the
    older assistant steps that anchoring the latest user message pulled into
    the tail (the whole current turn on a follow-up turn).  The head, the
    anchored user message and the recent tail are never touched.
    """
    usable = policy.usable_context if policy and policy.usable_context > 0 else 96_000
    budget = int(usable * _SUMMARY_INPUT_BUDGET_RATIO)
    total = sum(SessionPrompt.count_tokens(_content_text(message)) for message in result)
    if total <= budget:
        return result

    for index in range(head_n, tail_start):
        if total <= budget:
            break
        message = result[index]
        role = message.role if hasattr(message, "role") else "unknown"
        if role == "user":
            continue
        current = _content_text(message)
        line = _summarize_message_to_line(role, _content_text(original[index]))
        if len(line) < len(current):
            total -= SessionPrompt.count_tokens(current) - SessionPrompt.count_tokens(line)
            result[index] = _make_chat_message(message, line)

    half = _SUMMARY_INPUT_USER_CHARS // 2
    for index in range(head_n, tail_start):
        if total <= budget:
            break
        message = result[index]
        current = _content_text(message)
        if getattr(message, "role", "") != "user" or len(current) <= _SUMMARY_INPUT_USER_CHARS:
            continue
        shortened = current[:half] + "\n…(truncated)…\n" + current[-half:]
        total -= SessionPrompt.count_tokens(current) - SessionPrompt.count_tokens(shortened)
        result[index] = _make_chat_message(message, shortened)

    # Older steps of the anchored turn: keep their own text first, then
    # collapse them to one line if that is still not enough.
    for shrink in (_compress_message_for_summary, _summarize_message_to_line):
        for index in range(tail_start, recent_tail_start):
            if total <= budget:
                break
            message = result[index]
            role = message.role if hasattr(message, "role") else "unknown"
            if role == "user":
                continue
            current = _content_text(message)
            line = shrink(role, _content_text(original[index]))
            if len(line) >= len(current):
                continue
            total -= SessionPrompt.count_tokens(current) - SessionPrompt.count_tokens(line)
            result[index] = _make_chat_message(message, line)

    if total > budget:
        log.warn("compaction.pre_prune.over_budget", {
            "estimated_tokens": total,
            "budget_tokens": budget,
        })
    return result


def _make_chat_message(original: Any, new_content: str) -> Any:
    """Return a copy of ``original`` with ``new_content``.

    Constructs the same class as ``original`` via ``cls(role=..., content=...)``.
    A broken construction here means the upstream ``ChatMessage`` schema
    changed in a way pre-prune cannot satisfy — we let that fail loudly
    so callers see the schema mismatch instead of silently dropping into a
    SimpleNamespace that downstream consumers (memory flush, model_dump
    calls) would later choke on in confusing ways.
    """
    cls = type(original)
    role = original.role if hasattr(original, "role") else "user"
    return cls(role=role, content=new_content)


def _get_flush_lock(session_id: str) -> asyncio.Lock:
    """Return (lazily creating) the per-session flush serialisation lock."""
    lock = _session_flush_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _session_flush_locks[session_id] = lock
    return lock


def _release_session_lock_if_idle(session_id: str, lock: asyncio.Lock) -> None:
    """Drop ``session_id``'s lock entry if no other task still needs it.

    Called after a background flush finishes.  Without this the
    ``_session_flush_locks`` registry would grow unboundedly across the
    lifetime of a long-running process (each new session_id is unique).

    Safe under asyncio's single-threaded scheduler:
      * we exclude the *current* task (its done-callback hasn't run yet
        so it is still in ``_pending_flush_tasks``);
      * we only pop the entry when it is *still* the same Lock instance
        we acquired, defending against an interleaved dispatch having
        replaced it (cannot happen today but cheap to be safe).

    Best-effort under cancellation: if two same-session tasks are
    cancelled and run their ``finally`` blocks before either is marked
    done, each will see the other as "still pending" and skip cleanup.
    The orphaned entry is bounded (only same-session shutdown races) and
    ``drain_pending_flush_tasks(cancel_on_timeout=True)`` is the
    documented shutdown path, after which the process is expected to
    terminate or the registry can be cleared explicitly.
    """
    current = asyncio.current_task()
    for t in _pending_flush_tasks:
        if t is current:
            continue
        if t.done():
            continue
        if _session_id_from_task(t) == session_id:
            return
    if _session_flush_locks.get(session_id) is lock:
        _session_flush_locks.pop(session_id, None)


def _session_id_from_task(task: asyncio.Task) -> Optional[str]:
    """Return the session_id encoded in a flush task's name, or None."""
    name = task.get_name() or ""
    if name.startswith(_FLUSH_TASK_NAME_PREFIX):
        return name[len(_FLUSH_TASK_NAME_PREFIX):]
    return None


def _on_flush_task_done(task: asyncio.Task) -> None:
    _pending_flush_tasks.discard(task)
    session_id = _session_id_from_task(task)
    payload: Dict[str, Any] = {"task": task.get_name()}
    if session_id is not None:
        payload["session_id"] = session_id
    if task.cancelled():
        log.info("compaction.flush.background.cancelled", payload)
        return
    exc = task.exception()
    if exc is not None:
        # Unexpected exception (network, disk, ...).  TimeoutError is
        # already absorbed inside ``_runner`` and never reaches here, so
        # anything we see is genuinely unplanned and worth ERROR level.
        log.error("compaction.flush.background.error", {
            **payload,
            "error": str(exc),
            "error_type": type(exc).__name__,
        })
    else:
        log.debug("compaction.flush.background.done", payload)


async def drain_pending_flush_tasks(
    timeout: float = 30.0,
    *,
    cancel_on_timeout: bool = False,
) -> int:
    """Await all in-flight background flush tasks.

    Intended for graceful process shutdown / test fixtures so that
    fire-and-forget flushes do not get cancelled with their daily-memory
    writes half-applied.

    Args:
        timeout: Wall-clock seconds to wait for pending tasks.
        cancel_on_timeout: When True, leftover tasks are cancelled and
            briefly awaited so the caller can close the event loop
            cleanly.  Use this from shutdown paths.  When False (default),
            leftover tasks are logged at WARN and left running — the
            caller is expected to keep the loop alive.

    Returns:
        The number of tasks that were *still pending* when the function
        returned (always 0 when ``cancel_on_timeout=True``).

    Note:
        The pending set is snapshotted at function entry; any new
        dispatches that occur *during* drain will NOT be awaited and
        will not be reflected in the returned leftover count.  Callers
        performing a true shutdown should arrange to stop new dispatches
        first (e.g. by flipping a "shutting down" flag the dispatcher
        consults before scheduling).
    """
    if not _pending_flush_tasks:
        return 0
    pending = list(_pending_flush_tasks)
    log.info("compaction.flush.drain.start", {
        "pending": len(pending),
        "timeout": timeout,
        "cancel_on_timeout": cancel_on_timeout,
    })
    done, still_pending = await asyncio.wait(pending, timeout=timeout)

    leftover = len(still_pending)
    if still_pending:
        names = [t.get_name() for t in still_pending]
        if cancel_on_timeout:
            for t in still_pending:
                t.cancel()
            # Absorb CancelledError so the loop can be torn down.
            await asyncio.gather(*still_pending, return_exceptions=True)
            log.warn("compaction.flush.drain.cancelled_pending", {
                "cancelled": leftover,
                "task_names": names,
            })
            leftover = 0
        else:
            log.warn("compaction.flush.drain.timeout_pending", {
                "still_pending": leftover,
                "task_names": names,
            })

    log.info("compaction.flush.drain.complete", {
        "drained": len(done),
        "still_pending": leftover,
    })
    return leftover


class SessionCompaction:
    """Session Compaction namespace.

    Handles context window overflow by:
    1. Checking if context is overflowing (is_overflow)
    2. Pruning old tool call outputs (prune)
    3. Creating summary messages to compress history (process)
    """

    # ------------------------------------------------------------------
    # Overflow detection
    # ------------------------------------------------------------------

    @classmethod
    async def is_overflow(
        cls,
        tokens: Dict[str, Any],
        model_context: int,
        model_input: Optional[int] = None,
        model_output: Optional[int] = None,
        auto_disabled: bool = False,
        policy: Optional[CompactionPolicy] = None,
    ) -> bool:
        """Check if context is overflowing."""
        if auto_disabled:
            return False

        if model_context == 0:
            return False

        # ``input`` is the uncached part of the prompt; cache reads and writes
        # are the rest of it (flocks.provider.token_usage).
        input_tokens = tokens.get("input", 0)
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        cache_read = cache.get("read", 0) or 0
        cache_write = cache.get("write", 0) or 0
        output_tokens = tokens.get("output", 0)
        count = input_tokens + cache_read + cache_write + output_tokens

        if policy is not None:
            is_over = count > policy.overflow_threshold
            if is_over:
                log.info("compaction.overflow_detected", {
                    "count": count,
                    "overflow_threshold": policy.overflow_threshold,
                    "tier": policy.tier.value,
                })
            return is_over

        output_limit = model_output or SessionPrompt.OUTPUT_TOKEN_MAX
        effective_output = min(output_limit, SessionPrompt.OUTPUT_TOKEN_MAX)

        if model_input:
            usable = model_input
        else:
            usable = model_context - effective_output

        return count > usable

    # ------------------------------------------------------------------
    # Pruning (delegates to pruning module)
    # ------------------------------------------------------------------

    @classmethod
    async def prune(
        cls,
        session_id: str,
        prune_disabled: bool = False,
        policy: Optional[CompactionPolicy] = None,
    ) -> None:
        """Prune old tool call outputs from session messages."""
        await pruning.prune(session_id, prune_disabled, policy)

    # ------------------------------------------------------------------
    # Oversized tool output truncation (delegates to pruning module)
    # ------------------------------------------------------------------

    @classmethod
    async def truncate_oversized_tool_outputs(
        cls,
        session_id: str,
        context_window_tokens: int,
    ) -> int:
        """Scan session for oversized tool outputs and truncate in-place."""
        return await pruning.truncate_oversized_tool_outputs(
            session_id, context_window_tokens,
        )

    # ------------------------------------------------------------------
    # Memory flush (delegates to memory module, kept for backward compat)
    # ------------------------------------------------------------------

    @classmethod
    async def _flush_memory_to_daily(
        cls,
        session_id: str,
        summary: str,
        chat_messages: list,
        model_id: str,
        provider: Any,
        ChatMessage: Any,
        policy: Optional[CompactionPolicy] = None,
    ) -> None:
        """Extract key memories and save to daily file.

        Thin wrapper around ``memory.flush.extract_and_save`` so that
        existing test patches on ``SessionCompaction._flush_memory_to_daily``
        continue to work.
        """
        from flocks.memory.flush import extract_and_save

        await extract_and_save(
            session_id=session_id,
            summary=summary,
            chat_messages=chat_messages,
            model_id=model_id,
            provider=provider,
            ChatMessage=ChatMessage,
            policy=policy,
            count_tokens=SessionPrompt.count_tokens,
        )

    @classmethod
    async def _dispatch_memory_flush(
        cls,
        *,
        session_id: str,
        summary_text: str,
        chat_messages: list,
        model_id: str,
        provider_client: Any,
        ChatMessage: Any,
        policy: Optional[CompactionPolicy],
    ) -> None:
        """Run ``_flush_memory_to_daily`` either in the background or inline.

        Background scheduling is the default; the legacy synchronous mode is
        re-enabled by setting ``FLOCKS_COMPACTION_FLUSH_BACKGROUND=0``.

        The background path adds two safety guarantees over a naive
        ``create_task``:

        1. **Per-session serialisation** — the daily memory file is updated
           with a non-atomic read-modify-write, so two overlapping flushes
           for the same session would race.  We acquire a per-session
           ``asyncio.Lock`` so a second compaction's flush is queued behind
           the first.  Different sessions remain fully parallel.
        2. **Hard timeout** — wraps the flush in ``asyncio.wait_for`` so a
           stuck provider call cannot indefinitely retain ``chat_messages``
           / provider references.  Tunable via
           ``FLOCKS_COMPACTION_FLUSH_TIMEOUT`` (default
           ``_DEFAULT_FLUSH_TIMEOUT_SECONDS``, currently 90s).
        """
        from flocks.session.session import Session

        session = await Session.get_by_id_unfiltered(session_id)
        if session is not None and not session.memory_enabled:
            return

        kwargs = dict(
            session_id=session_id,
            summary=summary_text,
            chat_messages=chat_messages,
            model_id=model_id,
            provider=provider_client,
            ChatMessage=ChatMessage,
            policy=policy,
        )

        if not _flush_in_background_enabled():
            await cls._flush_memory_to_daily(**kwargs)
            return

        timeout_s = _flush_timeout_seconds()

        async def _runner() -> None:
            lock = _get_flush_lock(session_id)
            wait_started = time.perf_counter()
            try:
                async with lock:
                    wait_ms = (time.perf_counter() - wait_started) * 1000.0
                    run_started = time.perf_counter()
                    try:
                        await asyncio.wait_for(
                            cls._flush_memory_to_daily(**kwargs),
                            timeout=timeout_s,
                        )
                        duration_ms = (time.perf_counter() - run_started) * 1000.0
                        log.info("compaction.flush.background.completed", {
                            "session_id": session_id,
                            "wait_ms": round(wait_ms, 2),
                            "duration_ms": round(duration_ms, 2),
                        })
                    except asyncio.TimeoutError:
                        duration_ms = (time.perf_counter() - run_started) * 1000.0
                        # Known failure mode that we deliberately bound;
                        # WARN keeps it out of error-rate alerts while
                        # still surfacing in dashboards.
                        log.warn("compaction.flush.background.timeout", {
                            "session_id": session_id,
                            "wait_ms": round(wait_ms, 2),
                            "duration_ms": round(duration_ms, 2),
                            "timeout_s": timeout_s,
                        })
            finally:
                _release_session_lock_if_idle(session_id, lock)

        flush_task = asyncio.create_task(
            _runner(),
            name=f"{_FLUSH_TASK_NAME_PREFIX}{session_id}",
        )
        _pending_flush_tasks.add(flush_task)
        flush_task.add_done_callback(_on_flush_task_done)
        log.info("compaction.flush.scheduled_background", {
            "session_id": session_id,
            "timeout_s": timeout_s,
        })

    # ------------------------------------------------------------------
    # Main compaction process
    # ------------------------------------------------------------------

    @classmethod
    async def process(
        cls,
        session_id: str,
        parent_id: str,
        messages: List[Dict[str, Any]],
        model_id: str,
        provider_id: str,
        auto: bool = True,
        custom_prompt: Optional[str] = None,
        policy: Optional[CompactionPolicy] = None,
        focus_instruction: Optional[str] = None,
        progress_callback: Optional[ProgressCallback] = None,
    ) -> Literal["continue", "stop", "skipped"]:
        """Process compaction by generating a summary message.

        Creates an assistant message with a summary of the conversation
        to reduce token count while preserving context.

        ``focus_instruction`` is a free-form user directive (e.g. from
        ``/compact 专注于未解决的决策``) that is passed through to the
        summariser and injected into BOTH the per-chunk prompts and the
        final merge prompt, biasing what information the model retains.
        It is composed *with* (not in place of) ``custom_prompt`` /
        ``DEFAULT_COMPACTION_PROMPT`` so the structural sections
        (Decisions / Current Task / Open TODOs / Key Files) are still
        produced.

        ``progress_callback`` (optional) receives ``(stage, data)``
        tuples for each pipeline phase so the route layer can mirror
        them onto an SSE channel for live UI updates.  Errors raised
        by the sink are logged and swallowed.
        """
        effective_summary_tokens = policy.summary_max_tokens if policy else 4000

        # ------------------------------------------------------------------
        # E4: anti-thrashing cooldown.  If recent attempts barely freed any
        # tokens we silently skip the next K compactions to let the
        # conversation advance on its own (preventing every-turn churn).
        # ------------------------------------------------------------------
        history = _get_compaction_history(session_id)
        history.total_attempts += 1
        if history.cooldown_remaining > 0:
            history.cooldown_remaining -= 1
            history.total_skipped += 1
            log.info("compaction.skipped_anti_thrashing", {
                "session_id": session_id,
                "cooldown_remaining": history.cooldown_remaining,
                "last_savings_ratio": history.last_savings_ratio,
                "total_skipped": history.total_skipped,
            })
            return "skipped"

        log.info("compaction.process.start", {
            "session_id": session_id,
            "auto": auto,
            "message_count": len(messages),
            "summary_max_tokens": effective_summary_tokens,
            "tier": policy.tier.value if policy else "legacy",
            "history_attempts": history.total_attempts,
            "history_skipped": history.total_skipped,
        })

        try:
            from flocks.provider.provider import Provider, ChatMessage
        except ImportError as imp_err:
            log.error("compaction.process.import_error")
            _record_compaction_error(
                session_id,
                RuntimeError(f"Provider SDK unavailable: {imp_err}"),
            )
            return "stop"

        provider_client = Provider.get(provider_id)
        if not provider_client:
            log.error("compaction.process.provider_not_found", {
                "session_id": session_id,
                "provider_id": provider_id,
                "model_id": model_id,
            })
            _record_compaction_error(
                session_id,
                RuntimeError(
                    f"Provider '{provider_id}' not configured for model '{model_id}'"
                ),
            )
            return "stop"

        try:
            await Provider.apply_config(provider_id=provider_id)
        except Exception as e:
            log.warn("compaction.process.provider_apply_config_error", {
                "session_id": session_id,
                "provider_id": provider_id,
                "error": str(e),
            })

        prompt_text = custom_prompt or DEFAULT_COMPACTION_PROMPT

        # ------------------------------------------------------------------
        # E1: iterative summary state lookup
        # ------------------------------------------------------------------
        # Feed the previous summary into the next compaction unless the
        # caller supplied a custom prompt (e.g. ``/compact <focus>``),
        # which we honour verbatim.  Every Nth compaction the cached
        # summary is dropped to force a full rebuild and prevent drift.
        force_full_rebuild = False
        if not custom_prompt:
            previous_summary, prior_compaction_count = _get_iterative_summary_state(session_id)
            if _should_force_full_rebuild(prior_compaction_count):
                log.info("compaction.iterative.force_rebuild", {
                    "session_id": session_id,
                    "compaction_count": prior_compaction_count,
                    "rebuild_interval": ITERATIVE_SUMMARY_REBUILD_INTERVAL,
                })
                force_full_rebuild = True
                previous_summary = None
        else:
            previous_summary, prior_compaction_count = None, 0

        # Load messages WITH their parts for text content
        try:
            from flocks.session.message import Message as MsgStore
            msgs_with_parts = await MsgStore.list_with_parts(session_id)
        except Exception as e:
            log.warn("compaction.process.load_parts_error", {"error": str(e)})
            msgs_with_parts = []

        summary_msgs_with_parts = [
            msg for msg in msgs_with_parts
            if not cls._is_compaction_control_message(msg)
        ]
        summary_input_mode = "full_active"
        previous_summary_source = "cache" if previous_summary else "none"

        if not custom_prompt and not force_full_rebuild:
            latest_summary_idx, persisted_previous_summary = cls._latest_summary_boundary(
                msgs_with_parts,
            )
            if latest_summary_idx >= 0 and persisted_previous_summary:
                previous_summary = persisted_previous_summary
                previous_summary_source = "latest_summary_message"
                delta_msgs = [
                    msg for msg in msgs_with_parts[latest_summary_idx + 1:]
                    if not cls._is_summary_message(msg)
                    and not cls._is_compaction_control_message(msg)
                ]
                if not delta_msgs:
                    log.info("compaction.process.skipped_no_delta", {
                        "session_id": session_id,
                        "latest_summary_index": latest_summary_idx,
                        "with_parts_count": len(msgs_with_parts),
                    })
                    await _emit_progress(progress_callback, "load", {
                        "message_count": 0,
                        "total_chars": 0,
                    })
                    await _emit_progress(progress_callback, "complete", {
                        "result": "skipped_no_new_messages",
                    })
                    history.total_skipped += 1
                    return "skipped"
                summary_msgs_with_parts = delta_msgs
                summary_input_mode = "delta_after_latest_summary"
            elif latest_summary_idx < 0 and previous_summary and msgs_with_parts:
                # The history holds no summary: the cached one was removed with
                # the messages it covers (a resend), maybe by another worker.
                previous_summary, prior_compaction_count = None, 0
                previous_summary_source = "none"

        if not summary_msgs_with_parts:
            log.info("compaction.process.skipped_no_summary_input", {
                "session_id": session_id,
                "with_parts_count": len(msgs_with_parts),
                "input_mode": summary_input_mode,
            })
            await _emit_progress(progress_callback, "load", {
                "message_count": 0,
                "total_chars": 0,
            })
            await _emit_progress(progress_callback, "complete", {
                "result": "skipped_no_summary_input",
            })
            history.total_skipped += 1
            return "skipped"

        # Extract once; keep the original (un-pruned) list for memory flush
        # so daily memory extraction sees the full content density of every
        # turn.  Only the *summary LLM* path gets the hermes-style pruned
        # view — collapsing old tool outputs to a 1-line placeholder is
        # the wrong input for a fact extractor.
        original_chat_messages = cls._extract_chat_messages(
            summary_msgs_with_parts, ChatMessage, session_id, policy,
        )

        # Hermes-style pre-prune: MD5 dedup + compress large old messages to
        # 1-line summaries before feeding to the summary LLM.  Operates on
        # the already-simplified (role, content) pairs produced above.
        chat_messages = _prune_chat_messages_for_summary(
            original_chat_messages, policy,
        )
        # Older ``todo`` tool calls are collapsed above, so hand the
        # summarizer the live list for its "Open TODOs" section.
        try:
            todos_text = await cls._todo_list_text(session_id)
        except Exception as todo_err:
            log.debug("compaction.process.todos_error", {"error": str(todo_err)})
            todos_text = ""
        if todos_text:
            chat_messages = [
                *chat_messages,
                ChatMessage(
                    role="system",
                    content=f"Todo list at compaction time (from the todo tool):\n{todos_text}",
                ),
            ]

        loaded_total_chars = sum(len(m.content) for m in chat_messages)
        log.info("compaction.process.messages_loaded", {
            "session_id": session_id,
            "raw_count": len(messages),
            "with_parts_count": len(msgs_with_parts),
            "summary_with_parts_count": len(summary_msgs_with_parts),
            "chat_messages_count": len(chat_messages),
            "total_chars": loaded_total_chars,
            "input_mode": summary_input_mode,
            "previous_summary_source": previous_summary_source,
        })
        await _emit_progress(progress_callback, "load", {
            "message_count": len(chat_messages),
            "total_chars": loaded_total_chars,
        })

        # Summarization
        usable = policy.usable_context if policy else 96_000
        reserve_tokens = effective_summary_tokens + 1000
        target_tokens = max(1000, usable - reserve_tokens)
        # tokens × 4 mirrors the chars/4 estimate used by ``count_tokens``;
        # the previous ``× 2`` was a stale conversion factor that silently
        # halved the summarisation budget on the legacy string path
        # (per-message path passes ``chat_messages=`` and ignores this value).
        target_chars = max(3000, target_tokens * 4)

        conversation_text = "\n\n".join(m.content for m in chat_messages)
        total_chars = len(conversation_text)

        log.info("compaction.process.context_prepared", {
            "session_id": session_id,
            "usable_context": usable,
            "target_tokens": target_tokens,
            "target_chars": target_chars,
            "conversation_chars": total_chars,
        })

        try:
            log.info("compaction.process.strategy", {
                "session_id": session_id,
                "decision": "single_pass",
                "total_chars": total_chars,
                "target_chars": target_chars,
                "has_focus": bool(focus_instruction and focus_instruction.strip()),
            })
            await _emit_progress(progress_callback, "strategy", {
                "decision": "single_pass",
                "use_chunked": False,
                "chunks": None,
            })

            # ------------------------------------------------------------------
            # Single LLM call with hermes-style failure cooldown.
            # After repeated provider errors we skip the LLM call for a
            # back-off window so we don't hammer the provider every turn.
            # Cooldown is stored per-session in CompactionHistory and is
            # set below in the except branches.
            # ------------------------------------------------------------------
            _now = time.monotonic()
            if history.summary_cooldown_until > _now:
                _remaining = round(history.summary_cooldown_until - _now)
                log.info("compaction.summary_cooldown_active", {
                    "session_id": session_id,
                    "remaining_seconds": _remaining,
                    "last_error": history.summary_last_error,
                })
                summary_text = None
            else:
                try:
                    summary_text = await summary.summarize_single_pass(
                        conversation_text, prompt_text, target_chars,
                        provider_client, model_id, effective_summary_tokens,
                        focus_instruction=focus_instruction,
                        previous_summary=previous_summary,
                        chat_messages=chat_messages,
                        session_id=session_id,
                    )
                except RuntimeError as _e:
                    # No provider configured — long cooldown (hermes: 600s)
                    _err = str(_e)[:220]
                    history.summary_cooldown_until = time.monotonic() + 600
                    history.summary_last_error = _err
                    _record_compaction_error(session_id, _e)
                    log.warn("compaction.summary_failed.no_provider", {
                        "session_id": session_id,
                        "error": _err,
                        "cooldown_seconds": 600,
                    })
                    summary_text = None
                except asyncio.TimeoutError as _e:
                    # Timeout — medium cooldown (hermes: 60s)
                    history.summary_cooldown_until = time.monotonic() + 60
                    history.summary_last_error = "timeout"
                    _record_compaction_error(
                        session_id, _e if str(_e).strip() else asyncio.TimeoutError("Compaction summary timed out")
                    )
                    log.warn("compaction.summary_failed.timeout", {
                        "session_id": session_id,
                        "cooldown_seconds": 60,
                    })
                    summary_text = None
                except Exception as _e:
                    _err = str(_e)[:220]
                    _err_lower = _err.lower()
                    # Classify the error to pick a cooldown:
                    #   * JSON decode failures (transient: bad proxy / 502
                    #     HTML response) → short 30 s back-off.
                    #   * Everything else (network, 5xx, rate-limit) →
                    #     medium 60 s back-off.
                    # Match against the actual exception class first
                    # (most reliable) and only fall back to substrings
                    # for SDK-wrapped errors that hide the original type.
                    import json as _json
                    _is_json = (
                        isinstance(_e, _json.JSONDecodeError)
                        or "expecting value" in _err_lower
                        or "jsondecodeerror" in _err_lower
                        or "json decode" in _err_lower
                    )
                    _is_rate = any(
                        k in _err_lower for k in (
                            "rate limit", "429", "503", "502", "504",
                        )
                    )
                    _cd = 30 if _is_json else 60
                    history.summary_cooldown_until = time.monotonic() + _cd
                    history.summary_last_error = _err
                    _record_compaction_error(session_id, _e)
                    log.warn("compaction.summary_failed.error", {
                        "session_id": session_id,
                        "error": _err,
                        "cooldown_seconds": _cd,
                        "is_json_error": _is_json,
                        "is_rate_limit": _is_rate,
                    })
                    summary_text = None

            # Clear summary cooldown on success so the next compaction can
            # attempt the LLM call even if prior rounds failed.
            if summary_text and history.summary_cooldown_until > 0:
                history.summary_cooldown_until = 0.0
                history.summary_last_error = ""

            log.info("compaction.process.complete", {
                "session_id": session_id,
                "summary_length": len(summary_text) if summary_text else 0,
                "summary_max_tokens": effective_summary_tokens,
            })
            await _emit_progress(progress_callback, "summarize_done", {
                "summary_chars": len(summary_text) if summary_text else 0,
            })

            # ------------------------------------------------------------------
            # CRITICAL: when the LLM call failed (cooldown / timeout / error),
            # do NOT fall through to archive.  Archiving here would replace
            # the real conversation with ``build_fallback_summary`` (a 3K
            # placeholder pulled from the last 10 messages) and the original
            # context is lost forever — even after the cooldown expires.
            #
            # The right call is to leave the messages intact and return
            # "continue".  ``session_loop`` keeps an attempts counter
            # (``MAX_OVERFLOW_COMPACTION_ATTEMPTS=3``) so we still exit
            # cleanly with a user-visible error if the provider stays down.
            # Mirrors hermes-agent's "cooldown means do not touch state".
            # ------------------------------------------------------------------
            if not summary_text:
                log.warn("compaction.process.skip_archive_on_failure", {
                    "session_id": session_id,
                    "reason": (
                        "summary_cooldown_active"
                        if history.summary_cooldown_until > time.monotonic()
                        else "empty_summary"
                    ),
                    "cooldown_remaining_seconds": max(
                        0,
                        round(history.summary_cooldown_until - time.monotonic()),
                    ),
                })
                await _emit_progress(progress_callback, "complete", {
                    "result": "skipped_no_summary",
                })
                # Returning "skipped" keeps the session alive without marking
                # the round as a successful compaction — the caller must NOT
                # update last_compaction_step or publish context.compacted.
                return "skipped"

            # E1: persist this summary for the NEXT compaction round so we
            # can switch the prompt to "merge new turns into prior summary".
            # Always increment the count even on first-time runs so the
            # periodic rebuild guard advances in lockstep with actual
            # compaction activity.
            if not custom_prompt and summary_text:
                _store_iterative_summary_state(
                    session_id, summary_text, prior_compaction_count + 1,
                )
                log.info("compaction.iterative.state_updated", {
                    "session_id": session_id,
                    "compaction_count": prior_compaction_count + 1,
                    "summary_chars": len(summary_text),
                    "had_previous_summary": previous_summary is not None,
                })

            # E4: update anti-thrashing accounting.  ``savings_ratio`` is
            # the fraction of pre-summary chars we eliminated.  When it
            # stays below ``INEFFECTIVE_SAVINGS_THRESHOLD`` for several
            # rounds in a row we enter cooldown.
            try:
                savings_ratio = 0.0
                if total_chars > 0 and summary_text:
                    savings_ratio = max(
                        0.0,
                        (total_chars - len(summary_text)) / float(total_chars),
                    )
                history.last_savings_ratio = savings_ratio
                if savings_ratio < INEFFECTIVE_SAVINGS_THRESHOLD:
                    history.ineffective_count += 1
                    log.warn("compaction.ineffective_attempt", {
                        "session_id": session_id,
                        "savings_ratio": round(savings_ratio, 4),
                        "consecutive_ineffective": history.ineffective_count,
                        "threshold": INEFFECTIVE_SAVINGS_THRESHOLD,
                    })
                    if history.ineffective_count >= COOLDOWN_AFTER_INEFFECTIVE:
                        history.cooldown_remaining = COOLDOWN_SUPPRESS_COMPACTIONS
                        history.ineffective_count = 0
                        log.warn("compaction.cooldown_engaged", {
                            "session_id": session_id,
                            "cooldown_remaining": history.cooldown_remaining,
                        })
                else:
                    if history.ineffective_count > 0:
                        log.info("compaction.ineffective_streak_reset", {
                            "session_id": session_id,
                            "savings_ratio": round(savings_ratio, 4),
                        })
                    history.ineffective_count = 0
            except Exception as exc:
                log.debug("compaction.history_update_error", {
                    "session_id": session_id, "error": str(exc),
                })

            # Memory flush — issues another LLM call to extract durable
            # memories. The compacted session does NOT depend on it for
            # continuation, so we schedule it as a fire-and-forget task by
            # default and let the main flow proceed with archive + summary
            # write immediately.
            await cls._dispatch_memory_flush(
                session_id=session_id,
                summary_text=summary_text,
                # Use the *un-pruned* list here: memory extraction wants full
                # decisions, file paths, identifiers — not the 1-line
                # placeholders produced by ``_prune_chat_messages_for_summary``.
                chat_messages=original_chat_messages,
                model_id=model_id,
                provider_client=provider_client,
                ChatMessage=ChatMessage,
                policy=policy,
            )

            # Write summary and archive old messages
            result = await cls._archive_and_write_summary(
                session_id=session_id,
                parent_id=parent_id,
                summary=summary_text,
                model_id=model_id,
                provider_id=provider_id,
                auto=auto,
                policy=policy,
            )
            await _emit_progress(progress_callback, "complete", {
                "result": result,
            })
            return result

        except Exception as e:
            log.error("compaction.process.error", {
                "session_id": session_id,
                "error": str(e),
            })
            _record_compaction_error(session_id, e)
            # Note: no progress emit here.  The route layer raises
            # RuntimeError on "stop", which surfaces via the existing
            # ``session.error`` SSE channel — duplicating the failure
            # on the progress channel would cause two toasts.
            return "stop"

    # ------------------------------------------------------------------
    # Create compaction marker
    # ------------------------------------------------------------------

    @classmethod
    async def create(
        cls,
        session_id: str,
        agent: str,
        model_provider_id: str,
        model_id: str,
        auto: bool = True,
    ) -> None:
        """Create a user message with a compaction marker."""
        log.info("compaction.create", {
            "session_id": session_id,
            "agent": agent,
            "auto": auto,
        })

        try:
            from flocks.session.message import CompactionPart, Message, MessageRole
        except ImportError:
            log.warn("compaction.create.import_error")
            return

        msg = await Message.create(
            session_id=session_id,
            role=MessageRole.USER,
            content="[Compaction requested]",
            agent=agent,
            model={"providerID": model_provider_id, "modelID": model_id},
            synthetic=True,
        )
        await Message.add_part(
            session_id,
            msg.id,
            CompactionPart(
                sessionID=session_id,
                messageID=msg.id,
                auto=auto,
            ),
        )

        log.info("compaction.created", {"message_id": msg.id})

    # ------------------------------------------------------------------
    # Full compaction (prune + summarize)
    # ------------------------------------------------------------------

    @classmethod
    async def compact(
        cls,
        session_id: str,
        messages: List[Dict[str, Any]],
        context_limit: int,
        provider_id: str,
        model_id: str,
        auto: bool = True,
        policy: Optional[CompactionPolicy] = None,
    ) -> CompactionResult:
        """Perform full compaction on session (prune + summarize)."""
        try:
            from flocks.session.message import Message
        except ImportError:
            return CompactionResult(success=False)

        tokens_before = SessionPrompt.count_message_tokens(messages)
        msg_count_before = len(messages)

        await cls.prune(session_id, policy=policy)

        # Re-fetch messages and re-estimate tokens after pruning
        refreshed = await Message.list(session_id)
        tokens_after = await SessionPrompt.estimate_full_context_tokens(
            session_id, refreshed,
        )

        result = CompactionResult(
            tokens_before=tokens_before,
            tokens_after=tokens_after,
        )

        token_info = {
            "input": tokens_after,
            "output": 0,
            "cache": {"read": 0, "write": 0},
        }

        if await cls.is_overflow(token_info, context_limit, policy=policy):
            # Find the last user message for a valid parent_id
            parent_id = ""
            for m in reversed(refreshed):
                role = m.role.value if hasattr(m.role, "value") else m.role
                if role == "user":
                    parent_id = m.id
                    break

            refreshed_dicts = [
                m.model_dump() if hasattr(m, "model_dump") else m.__dict__
                for m in refreshed
            ]
            status = await cls.process(
                session_id=session_id,
                parent_id=parent_id,
                messages=refreshed_dicts,
                model_id=model_id,
                provider_id=provider_id,
                auto=auto,
                policy=policy,
            )

            if status == "continue":
                result.summary_created = True
                # Re-count after full compaction
                post_msgs = await Message.list(session_id)
                result.tokens_after = await SessionPrompt.estimate_full_context_tokens(
                    session_id, post_msgs,
                )
                result.messages_removed = max(0, msg_count_before - len(post_msgs))
                log.info("compaction.complete", {
                    "session_id": session_id,
                    "tokens_before": tokens_before,
                    "tokens_after": result.tokens_after,
                    "messages_removed": result.messages_removed,
                    "summary_created": True,
                })

        return result

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    # Max chars for tool input/output in summarization context.
    # Scales with context window: larger windows get more detail preserved.
    _TOOL_CONTENT_MIN_CHARS = 500
    _TOOL_CONTENT_MAX_CHARS = 4000

    @classmethod
    def _tool_content_limit(cls, policy: Optional[CompactionPolicy] = None) -> int:
        """Compute per-tool content char limit based on context window size."""
        if not policy:
            return 1500
        usable = policy.usable_context
        limit = max(cls._TOOL_CONTENT_MIN_CHARS, usable // 40)
        return min(limit, cls._TOOL_CONTENT_MAX_CHARS)

    @classmethod
    def _strip_tool_content(cls, raw: str, limit: int) -> str:
        """Truncate tool content while preserving leading file paths / identifiers."""
        text = str(raw) if not isinstance(raw, str) else raw
        if len(text) <= limit:
            return text
        if limit < 60:
            return text[:limit]
        head_budget = min(limit // 2, 1000)
        tail_budget = limit - head_budget - 30
        if tail_budget <= 0:
            return text[:limit]
        return (
            text[:head_budget]
            + "\n…(content truncated)…\n"
            + text[-tail_budget:]
        )

    @classmethod
    def _message_text_from_parts(cls, parts: list) -> str:
        """Extract prompt-facing text from simple text/reasoning parts."""
        text_parts: list[str] = []
        for part in parts or []:
            ptype = getattr(part, "type", None)
            if ptype not in ("text", "reasoning", "thinking"):
                continue
            text = getattr(part, "text", "") or ""
            if text:
                text_parts.append(text)
        return "\n".join(text_parts).strip()

    @classmethod
    def _is_summary_message(cls, msg_with_parts: Any) -> bool:
        """Return True for persisted compaction summary messages."""
        info = getattr(msg_with_parts, "info", None)
        finish = getattr(info, "finish", None)
        return finish == "summary" or bool(getattr(info, "summary", None))

    @classmethod
    def _latest_summary_boundary(cls, msgs_with_parts: list) -> tuple[int, Optional[str]]:
        """Find the latest summary message and return ``(index, text)``."""
        for idx in range(len(msgs_with_parts) - 1, -1, -1):
            msg = msgs_with_parts[idx]
            if not cls._is_summary_message(msg):
                continue
            summary_text = cls._message_text_from_parts(getattr(msg, "parts", []) or [])
            return idx, summary_text or None
        return -1, None

    @classmethod
    def _is_compaction_control_message(cls, msg_with_parts: Any) -> bool:
        """Exclude slash-command control messages from summary deltas."""
        info = getattr(msg_with_parts, "info", None)
        role = getattr(info, "role", "")
        if hasattr(role, "value"):
            role = role.value
        if role != "user":
            return False

        parts = getattr(msg_with_parts, "parts", []) or []
        if parts and all(bool(getattr(part, "synthetic", None)) for part in parts):
            return True
        if any(getattr(part, "type", None) == "compaction" for part in parts):
            return True

        text = cls._message_text_from_parts(parts).strip()
        if not text:
            return False
        first_line = text.splitlines()[0].strip()
        return first_line == "/compact" or first_line.startswith("/compact ")

    @classmethod
    def _extract_chat_messages(
        cls,
        msgs_with_parts: list,
        ChatMessage: Any,
        session_id: str = "",
        policy: Optional[CompactionPolicy] = None,
    ) -> list:
        """Convert stored messages with parts into ChatMessage objects."""
        content_limit = cls._tool_content_limit(policy)
        chat_messages = []
        for mwp in msgs_with_parts:
            role = mwp.info.role if hasattr(mwp.info, "role") else "user"
            text_parts = []
            part_types_seen = []
            for part in (mwp.parts or []):
                ptype = getattr(part, "type", None)
                part_types_seen.append(ptype)

                if ptype == "text":
                    t = getattr(part, "text", "") or ""
                    if t:
                        text_parts.append(t)
                elif ptype == "reasoning":
                    t = getattr(part, "text", "") or ""
                    if t:
                        text_parts.append(t)
                elif ptype in ("image", "image_url", "input_image", "file", "document"):
                    # Multimodal parts (screenshots, uploaded files): strip the
                    # binary payload and leave a lightweight text placeholder so
                    # the summarizer knows something was present.  Mirrors
                    # hermes-agent's _strip_image_parts_from_parts behaviour.
                    label = "screenshot" if "image" in (ptype or "") else "file"
                    text_parts.append(f"[{label}: removed to save context]")
                elif ptype == "tool":
                    state = getattr(part, "state", None)
                    if state is not None:
                        if hasattr(state, "model_dump"):
                            sd = state.model_dump()
                        elif isinstance(state, dict):
                            sd = state
                        else:
                            sd = {}

                        tool_name = getattr(part, "tool", "") or sd.get("tool", "")
                        tool_input = sd.get("input", "")
                        tool_output = sd.get("output", "")

                        header = f"[tool: {tool_name}]" if tool_name else "[tool]"
                        if tool_input:
                            text_parts.append(
                                f"{header} input: {cls._strip_tool_content(tool_input, content_limit)}"
                            )
                        if tool_output:
                            text_parts.append(
                                f"{header} output: {cls._strip_tool_content(tool_output, content_limit)}"
                            )

            content = "\n".join(text_parts)

            log.debug("compaction.process.msg_parts", {
                "session_id": session_id,
                "msg_id": mwp.info.id,
                "role": role,
                "part_types": part_types_seen,
                "content_len": len(content),
            })

            if role in ("user", "assistant", "system") and content:
                chat_messages.append(ChatMessage(role=role, content=content))

        return chat_messages

    @classmethod
    async def _archive_and_write_summary(
        cls,
        session_id: str,
        parent_id: str,
        summary: str,
        model_id: str,
        provider_id: str,
        auto: bool,
        policy: Optional[CompactionPolicy],
    ) -> Literal["continue", "stop"]:
        """Archive old messages and write the summary message."""
        try:
            from flocks.session.message import Message, MessageRole
        except ImportError:
            log.error("compaction.process.message_import_error")
            return "stop"

        all_msgs = await Message.list(session_id)

        step_count = 0
        cutoff_idx = 0
        for i in range(len(all_msgs) - 1, -1, -1):
            msg_i = all_msgs[i]
            role = msg_i.role.value if hasattr(msg_i.role, 'value') else msg_i.role
            if role == "assistant":
                finish = getattr(msg_i, 'finish', None)
                if finish == "summary":
                    continue
                step_count += 1
                if step_count >= PRESERVE_LAST_STEPS:
                    cutoff_idx = i
                    break

        if cutoff_idx == 0:
            preserve_last = policy.preserve_last if policy else 4
            if len(all_msgs) > preserve_last:
                cutoff_idx = len(all_msgs) - preserve_last

        if policy and policy.usable_context > 0:
            cutoff_idx = max(
                cutoff_idx,
                await cls._tail_budget_cutoff(
                    session_id,
                    all_msgs,
                    int(policy.usable_context * _PRESERVED_TAIL_CONTEXT_RATIO),
                ),
            )

        to_delete = all_msgs[:cutoff_idx]

        deleted_count = 0
        archived_ids = set()
        for old_msg in to_delete:
            try:
                await Message.archive(session_id, old_msg.id)
                deleted_count += 1
                archived_ids.add(old_msg.id)
            except Exception as del_err:
                log.warn("compaction.process.archive_error", {
                    "message_id": old_msg.id,
                    "error": str(del_err),
                })

        preserved = [m for m in all_msgs if m.id not in archived_ids]
        await pruning.validate_preserved_messages(session_id, preserved)

        summary_msg = await Message.create(
            session_id=session_id,
            role=MessageRole.ASSISTANT,
            content=summary,
            parent_id=parent_id,
            model_id=model_id,
            provider_id=provider_id,
            summary=True,
            finish="summary",
        )

        log.info("compaction.process.summary_written", {
            "session_id": session_id,
            "summary_msg_id": summary_msg.id,
            "archived_messages": deleted_count,
            "preserved_steps": step_count,
            "total_preserved_messages": len(all_msgs) - deleted_count,
            "summary_tokens": SessionPrompt.estimate_tokens(summary),
        })

        if auto:
            try:
                post_compaction_text = await cls._build_post_compaction_context(
                    session_id, policy=policy,
                )
                # Carry the turn's agent, model and mode over: the loop reads
                # them from the latest user message, and the defaults would
                # silently switch a plan-mode or non-rex turn after compaction.
                turn_user = next(
                    (m for m in all_msgs if m.id == parent_id and _role_of(m) == "user"),
                    None,
                )
                turn_fields: Dict[str, Any] = {}
                if turn_user is not None:
                    turn_fields = {
                        "agent": getattr(turn_user, "agent", None) or "rex",
                        "model": getattr(turn_user, "model", None),
                        "executionMode": getattr(turn_user, "executionMode", None),
                        # The reasoning effort chosen for the turn, which
                        # plan_exit's switch to Build copies from here.
                        "variant": getattr(turn_user, "variant", None),
                    }
                    turn_fields = {k: v for k, v in turn_fields.items() if v}
                # turn_fields' agent also preserves an isolated session's agent,
                # so a synthetic user message can't widen its tool set back to
                # Rex's default.
                await Message.create(
                    session_id=session_id,
                    role=MessageRole.USER,
                    content=post_compaction_text,
                    synthetic=True,
                    part_metadata={pruning.COMPACTION_CONTINUATION_METADATA_KEY: True},
                    **turn_fields,
                )
                log.info("compaction.continuation_message_created", {
                    "session_id": session_id,
                })
            except Exception as cont_err:
                log.warn("compaction.continuation_message_error", {
                    "session_id": session_id,
                    "error": str(cont_err),
                })

        return "continue"

    @classmethod
    async def _tail_budget_cutoff(
        cls,
        session_id: str,
        messages: list,
        budget_tokens: int,
    ) -> int:
        """Index before which messages fall outside the preserved-tail budget.

        Walks back from the newest message and always keeps the latest
        assistant step (with what follows it), so the agent still sees the
        output it was working with.
        """
        kept_tokens = 0
        kept_assistant = False
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if getattr(message, "finish", None) == "summary":
                continue
            tokens = await SessionPrompt.estimate_full_context_tokens(session_id, [message])
            if kept_assistant and kept_tokens + tokens > budget_tokens:
                return index + 1
            kept_tokens += tokens
            if _role_of(message) == "assistant":
                kept_assistant = True
        return 0

    @classmethod
    async def _build_post_compaction_context(
        cls,
        session_id: str,
        policy: Optional[CompactionPolicy] = None,
    ) -> str:
        """Build the post-compaction continuation message.

        The summary is written by a model and routinely paraphrases or drops
        details, so the facts the next step cannot work without are
        re-injected verbatim: what the user asked for (the archived requests)
        and the live todo list.  Without them the agent tended to restart the
        task and write a fresh, different plan.  Project rules are added for
        medium+ context windows, mirroring OpenClaw's post-compaction event.
        """
        from .policy import ContextTier

        tier = policy.tier if policy else ContextTier.MEDIUM
        parts = [
            "The conversation history before this point was compacted to free "
            "up context. The assistant message above summarizes it; the most "
            "recent steps before that summary are kept verbatim.",
            "",
            "Continue if you have next steps: resume the current task exactly "
            "where it left off. Do not restart it, do not re-plan work that is "
            "already done, and do not ask the user to repeat information. Keep "
            "using the existing todo list and update it as items complete.",
        ]

        if tier != ContextTier.SMALL:
            try:
                requests_text = await cls._archived_user_requests_text(
                    session_id,
                    max_chars=_POST_COMPACTION_REQUEST_CHARS.get(tier.value, 4000),
                )
            except Exception as e:
                log.debug("compaction.post_context.requests_error", {"error": str(e)})
                requests_text = ""
            if requests_text:
                parts.append("")
                parts.append(
                    "Earlier user requests (verbatim; the summary may paraphrase them):"
                )
                parts.append(requests_text)

        try:
            todos_text = await cls._todo_list_text(session_id)
        except Exception as e:
            log.debug("compaction.post_context.todos_error", {"error": str(e)})
            todos_text = ""
        if todos_text:
            parts.append("")
            parts.append("Current todo list (from the todo tool):")
            parts.append(todos_text)

        # Only inject project rules for models with sufficient context window.
        # Small-tier models cannot afford the extra tokens.
        if tier in (ContextTier.SMALL,):
            return "\n".join(parts)

        try:
            from flocks.session.session import Session
            session_info = await Session.get_by_id(session_id)
            if session_info and session_info.directory:
                max_rules_chars = 4000 if tier in (ContextTier.LARGE, ContextTier.XLARGE) else 2000
                for rules_file in ["AGENTS.md", ".flocks/rules/rules.md"]:
                    rules_path = os.path.join(session_info.directory, rules_file)
                    if os.path.isfile(rules_path):
                        with open(rules_path, "r", encoding="utf-8", errors="ignore") as f:
                            rules_content = f.read(max_rules_chars)
                        if rules_content.strip():
                            parts.append("")
                            parts.append(f"**Project rules** (from `{rules_file}`):")
                            parts.append(rules_content.strip())
                        break
        except Exception as e:
            log.debug("compaction.post_context.rules_error", {"error": str(e)})

        return "\n".join(parts)

    @classmethod
    async def _archived_user_requests_text(cls, session_id: str, *, max_chars: int) -> str:
        """Bulleted, verbatim text of the user's own messages that were archived.

        Messages still in the conversation are skipped (the model sees them
        as-is), as are system-generated ones.  When the budget is tight the
        first request and the most recent ones win.  The first one is labelled:
        it is usually the task itself, but in a long-lived session (an IM
        channel) it can be an unrelated task from days ago.
        """
        from flocks.session.message import Message

        requests: list[str] = []
        for msg in await Message.list(session_id, include_archived=True):
            if _role_of(msg) != "user" or not getattr(msg, "compacted", None):
                continue
            parts = await Message.parts(msg.id, session_id)
            if parts and all(bool(getattr(part, "synthetic", None)) for part in parts):
                continue
            text = "\n".join(
                (getattr(part, "text", "") or "").strip()
                for part in parts
                if getattr(part, "type", None) == "text"
                and not getattr(part, "synthetic", None)
                and not getattr(part, "ignored", None)
            ).strip()
            if not text or text.splitlines()[0].strip().startswith("/compact"):
                continue
            requests.append(cls._strip_tool_content(text, _POST_COMPACTION_REQUEST_ITEM_CHARS))

        if not requests:
            return ""
        first, rest = requests[0], requests[1:]
        budget = max_chars - len(first)
        recent: list[str] = []
        for text in reversed(rest):
            if len(text) > budget:
                break
            recent.insert(0, text)
            budget -= len(text)
        lines = [f"- (earliest request in this session) {first}"]
        omitted = len(rest) - len(recent)
        if omitted:
            lines.append(f"- ({omitted} more request(s) in between; see the summary)")
        lines.extend(f"- {text}" for text in recent)
        return "\n".join(lines)

    @staticmethod
    async def _todo_list_text(session_id: str) -> str:
        """Render the session's todo list as a checklist, or ``""`` if empty."""
        from flocks.session.features.todo import Todo

        todos = await Todo.get(session_id)
        return "\n".join(
            f"- [{todo.status}] {todo.content}" for todo in todos if todo.content
        )
