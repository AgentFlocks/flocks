"""Context windows learned from the provider's own "prompt too long" errors.

A model the catalogs do not know (a self-hosted vLLM, a gateway, a local
server) runs with a fallback window (types.FALLBACK_CONTEXT_WINDOW).  When its
real window is smaller, nothing the agent does is sized for it: compaction
waits for 85 % of the fallback, the output limit assumes room the prompt
already took, and the provider rejects the request ("This model's maximum
context length is 81920 tokens. However, you requested 82957 tokens ...").

Those errors usually name the real window; one that does not still says that the
fallback window does not hold the request it refused.  Remember the smallest
one seen per model, and per endpoint and configured limits it ran under, for
the life of the process;
:func:`flocks.provider.provider.Provider.resolve_model_info` caps the
configured window with it, so compaction, the output limit and tool-output
truncation all follow the real window from the next request on.  Nothing is
written to the user's model configuration.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from typing import Dict, Hashable, Optional, Tuple

from flocks.utils.log import Log

log = Log.create(service="provider.context_limits")

_Key = Tuple[str, str]

_MIN_WINDOW = 1_024
_MAX_WINDOW = 100_000_000

_NUMBER = r"(\d[\d,]*)"

# Error texts that name a window (or prompt) limit.  Each pattern's group is
# the limit; the first pattern that matches wins.
_LIMIT_PATTERNS = (
    # OpenAI, vLLM (old and new wording), DeepSeek, SGLang's OpenAI server:
    # "This model's maximum context length is 81920 tokens. However, ..."
    # "... exceeds the model's maximum context length of 32768 tokens ..."
    re.compile(r"maximum context length (?:is|of)\s*" + _NUMBER + r"\s*tokens", re.IGNORECASE),
    # SGLang: "The input (90000 tokens) is longer than the model's context length (81920 tokens)."
    re.compile(r"model'?s context length\s*\(\s*" + _NUMBER + r"\s*tokens?\s*\)", re.IGNORECASE),
    # LM Studio: "... the model is loaded with context length of only 4096 tokens ..."
    re.compile(r"context length of only\s*" + _NUMBER + r"\s*tokens", re.IGNORECASE),
    # llama.cpp server: {"type": "exceed_context_size_error", "n_prompt_tokens": ..., "n_ctx": 4096}
    re.compile(r"""["']n_ctx["']\s*:\s*(\d+)""", re.IGNORECASE),
    # Anthropic: "prompt is too long: 215000 tokens > 200000 maximum"
    re.compile(r"tokens\s*>\s*" + _NUMBER + r"\s*maximum", re.IGNORECASE),
    # Gemini: "The input token count (1100000) exceeds the maximum number of tokens allowed (1048576)."
    re.compile(r"maximum number of tokens allowed\s*\(\s*" + _NUMBER + r"\s*\)", re.IGNORECASE),
    # Moonshot: "Your request exceeded model token limit: 131072"
    re.compile(r"model token limit\s*:?\s*" + _NUMBER, re.IGNORECASE),
    # DashScope: "Range of input length should be [1, 98304]"
    re.compile(r"input length should be\s*\[\s*1\s*,\s*" + _NUMBER + r"\s*\]", re.IGNORECASE),
    # Generic: "... exceeds the context window of 65536 tokens"
    re.compile(r"context window (?:is|of)\s*" + _NUMBER + r"\s*tokens", re.IGNORECASE),
)

_BODY_SIZE_MARKERS = ("request entity too large", "payload too large")

# Wordings providers use when a request is too long for the model's window.
# Kept with the patterns above so classification and parsing agree.
_OVERFLOW_MARKERS = (
    "context length",
    "context_length",
    "context window",
    "maximum context",
    "context size",
    "exceed_context_size",
    "prompt is too long",
    "model token limit",
    "input length should be",
    "maximum number of tokens allowed",
    "prompt exceeds max length",
    *_BODY_SIZE_MARKERS,
)

_lock = threading.Lock()
# Windows per model, keyed by the basis they were learned under (the model's
# endpoint and configured limits, Provider.context_limit_basis), so a late
# error from a request sent before the model was reconfigured neither
# replaces nor removes what its new backend reported.  A few bases are kept
# per model; the least recently recorded go first.
_MAX_BASES_PER_MODEL = 4
_learned: Dict[_Key, "OrderedDict[Hashable, int]"] = {}


def looks_like_context_overflow(message: str, status_code: Optional[int] = None) -> bool:
    """Whether a provider error says the request does not fit the model."""
    if status_code == 413:
        return True
    lowered = (message or "").lower()
    return any(marker in lowered for marker in _OVERFLOW_MARKERS)


def is_body_size_refusal(message: str, status_code: Optional[int] = None) -> bool:
    """Whether the request was refused for its size in bytes, which says nothing about tokens."""
    lowered = (message or "").lower()
    return status_code == 413 or any(marker in lowered for marker in _BODY_SIZE_MARKERS)


def parse_context_limit(message: str) -> Optional[int]:
    """The window (or prompt limit) a provider's overflow error names, if any."""
    if not message:
        return None
    for pattern in _LIMIT_PATTERNS:
        match = pattern.search(message)
        if not match:
            continue
        try:
            value = int(match.group(1).replace(",", ""))
        except ValueError:
            continue
        if _MIN_WINDOW <= value <= _MAX_WINDOW:
            return value
    return None


def record_context_limit(
    provider_id: str,
    model_id: str,
    limit: int,
    *,
    basis: Hashable = None,
) -> bool:
    """Remember ``limit`` for the model under ``basis``.

    ``basis`` is what the refused request ran under.  True when it lowered
    the window known for that basis.
    """
    if not provider_id or not model_id:
        return False
    if not isinstance(limit, int) or not _MIN_WINDOW <= limit <= _MAX_WINDOW:
        return False
    key = (provider_id, model_id)
    with _lock:
        windows = _learned.setdefault(key, OrderedDict())
        previous = windows.get(basis)
        if previous is not None and previous <= limit:
            return False
        windows[basis] = limit
        windows.move_to_end(basis)
        while len(windows) > _MAX_BASES_PER_MODEL:
            windows.popitem(last=False)
    log.warn("context_limit.learned", {
        "provider_id": provider_id,
        "model_id": model_id,
        "context_window": limit,
        "previous": previous,
    })
    return True


def learned_context_limit(
    provider_id: str,
    model_id: str,
    *,
    basis: Hashable = None,
) -> Optional[int]:
    """The window learned for the model under ``basis``, if any.

    A window learned under another basis (the model now points elsewhere or
    its limits were reconfigured) does not apply.
    """
    with _lock:
        windows = _learned.get((provider_id, model_id))
        return windows.get(basis) if windows else None


def reset() -> None:
    """Forget every learned window (tests)."""
    with _lock:
        _learned.clear()


__all__ = [
    "is_body_size_refusal",
    "learned_context_limit",
    "looks_like_context_overflow",
    "parse_context_limit",
    "record_context_limit",
    "reset",
]
