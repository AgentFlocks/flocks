"""Tell Claude models with the Opus 4.7 request surface from older ones.

Claude Opus 4.7 changed what a Messages request may carry, and every later
Claude model (Opus 4.8, Opus 5 / 5.5, Sonnet 5 / 5.5, Haiku 5.5, Fable,
Mythos) keeps the change:

* ``temperature`` / ``top_p`` / ``top_k`` are refused with a 400
  ("`temperature` is deprecated for this model."); Sonnet 5.5 and Haiku 5.5
  accept only the default value, which is the same as leaving it out;
* ``thinking={"type": "enabled", "budget_tokens": N}`` is refused with a
  400; ``{"type": "adaptive"}`` is the way to turn thinking on.

Claude 4.6 and older accept both, so their requests stay as they are.
Model IDs arrive in many spellings: dated (``claude-sonnet-4-20250514``),
version first (``claude-3-5-sonnet-latest``), and Bedrock / Vertex / gateway
forms (``anthropic.claude-opus-4-7``, ``claude-opus-4-5@20251101``,
``anthropic/claude-sonnet-4.5``).  The version is therefore read from the ID
instead of matched against a list that each new model would outdate.
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

# claude-<family>-<major>[-<minor>]: claude-opus-4-7, claude-sonnet-4-20250514.
# A minor version has one or two digits; eight digits are a release date.
_FAMILY_FIRST = re.compile(r"claude-([a-z]+)-(\d+)(?:[-.](\d{1,2})(?!\d))?")
# claude-<major>[-<minor>]-<family>: claude-3-5-sonnet-20241022.
_VERSION_FIRST = re.compile(r"claude-(\d+)(?:[-.](\d{1,2})(?!\d))?-([a-z]+)")
# Families that only exist after Claude 4.6; some IDs carry no version
# (claude-mythos-preview).
_NEW_FAMILIES = re.compile(r"claude-(?:fable|mythos)(?![a-z])")
_LAST_OLD_SURFACE_VERSION = (4, 6)


def _claude_version(model_id: str) -> Optional[Tuple[int, int]]:
    match = _FAMILY_FIRST.search(model_id)
    if match:
        return int(match.group(2)), int(match.group(3) or 0)
    match = _VERSION_FIRST.search(model_id)
    if match:
        return int(match.group(1)), int(match.group(2) or 0)
    return None


def is_claude_4_7_or_later(model_id: Optional[str]) -> bool:
    """Whether *model_id* is Claude Opus 4.7 or a later Claude model.

    False for Claude 4.6 and older, for non-Claude models served through an
    Anthropic-compatible endpoint, and for Claude IDs whose version cannot be
    read: those keep the requests they get today.
    """
    if not isinstance(model_id, str):
        return False
    # Only the model name itself: a gateway namespace before the last "/"
    # (claude-gateway-5/kimi-k2) is not the model.
    lowered = model_id.strip().lower().rsplit("/", 1)[-1]
    if "claude" not in lowered:
        return False
    if _NEW_FAMILIES.search(lowered):
        return True
    version = _claude_version(lowered)
    return version is not None and version > _LAST_OLD_SURFACE_VERSION
