"""Bounded, immutable diagnostic copy of provider-bound inputs (not HTTP wire data)."""
from __future__ import annotations

from typing import Any
import time


def build_request_snapshot(*, messages: list[Any], tools: Any, options: dict[str, Any],
                           provider_id: str, model_id: str, max_chars: int = 1_000_000) -> dict[str, Any]:
    remaining = max_chars
    truncated = False
    redacted = False
    sensitive = {"authorization", "apikey", "api_key", "access_token", "password", "secret", "cookie", "headers", "extra_headers"}

    def copy(value: Any, key: str = "", path: tuple[str, ...] = ()) -> Any:
        nonlocal remaining, truncated, redacted
        # JSON Schema property names describe parameters, not credential values.
        schema = path[:1] == ("tools",) and ("parameters" in path or "input_schema" in path)
        if key.lower() in sensitive and not schema:
            redacted = True
            return "[redacted]"
        if remaining <= 0:
            truncated = True
            return "[truncated]"
        remaining -= 1
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json", exclude_none=True)
        if isinstance(value, str):
            if value.startswith("data:"):
                redacted = True
                return "[inline binary omitted]"
            size = min(len(value), max(remaining, 0))
            remaining -= size
            if size < len(value):
                truncated = True
                return value[:size] + "[truncated]"
            return value
        if isinstance(value, dict):
            # The runner's image block ({"type": "image", "mimeType", "data"}) and
            # provider-native ones (Anthropic base64 source, Gemini inline_data)
            # carry raw base64 with no data: prefix: keep their type only. Only
            # message content: tool schemas, options and tool arguments keep a
            # "data" as written.
            binary = path[:2] == ("messages", "content") and isinstance(value.get("data"), str) and (
                value.get("type") in ("image", "base64") or key in ("inline_data", "inlineData"))
            result = {}
            for k, v in value.items():
                if remaining <= 0:
                    truncated = True
                    result["_truncated"] = True
                    break
                if binary and k == "data":
                    redacted = True
                    result[k] = "[inline binary omitted]"
                    continue
                result[str(k)] = copy(v, str(k), (*path, str(k)))
            return result
        if isinstance(value, (list, tuple)):
            result = []
            for item in value:
                if remaining <= 0:
                    truncated = True
                    result.append("[truncated]")
                    break
                result.append(copy(item, path=path))
            return result
        if value is None or isinstance(value, (int, float, bool)):
            return value
        return copy(str(value), path=path)

    payload = copy({"messages": messages, "tools": tools, "options": options})
    return {"version": 1, "boundary": "provider.chat_stream", "recordedAt": int(time.time() * 1000),
            "providerID": provider_id, "modelID": model_id, "truncated": truncated,
            "redacted": redacted, "payload": payload}
