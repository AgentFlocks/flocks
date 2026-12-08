"""Fast token estimate shared by context accounting and output truncation.

ASCII text counts as ``len(text) // 4``; each CJK character counts as one
token.  No tokenizer and no model call, so it is cheap enough for every step
and every tool result, while staying within the same order of magnitude as
provider-side counts for both English and Chinese text.
"""

from __future__ import annotations

import re

CJK_CHAR_RE = re.compile(
    r"[　-ヿ㐀-䶿一-鿿가-힯豈-﫿＀-￯]"
)


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    if text.isascii():
        return len(text) // 4
    # ``sub`` counts in C; iterating matches cost ~2x on long CJK text.
    cjk_chars = len(text) - len(CJK_CHAR_RE.sub("", text))
    return cjk_chars + (len(text) - cjk_chars) // 4
