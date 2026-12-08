"""Read-only trajectory projection of canonical messages (including compacted history).

Inspired by DeepSeek Harness' ledger/inspector separation. No provider calls,
message mutations, or inference of missing timing are performed here.
"""

from __future__ import annotations

from typing import Any

from flocks.session.message import Message, MessageWithParts


def _timing(time: dict[str, Any], start_key: str = "start", end_key: str = "end") -> dict[str, Any]:
    start, end = time.get(start_key), time.get(end_key)
    start = start if isinstance(start, (int, float)) else None
    end = end if isinstance(end, (int, float)) else None
    return {
        "start": start,
        "end": end,
        "durationMs": end - start if start is not None and end is not None and end >= start else None,
    }


def withholds_requests(session: Any) -> bool:
    """A side question (/btw) quotes its main session; its requests are not offered."""
    metadata = getattr(session, "metadata", None) or {}
    return (metadata.get("contextSource") or {}).get("mode") == "live"


async def sealed_agent_names() -> frozenset[str]:
    """Agents whose prompt is never shown: requests recorded for them before
    capture skipped them still hold that prompt, so they are not offered."""
    from flocks.agent.registry import Agent

    return frozenset(agent.name for agent in await Agent.list() if getattr(agent, "prompt_protected", False))


def project_records(
    messages: list[MessageWithParts],
    sealed_agents: frozenset[str] = frozenset(),
    kept_requests: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    records = []
    turn_id = None
    for message in messages:
        info = message.info.model_dump(mode="json", by_alias=True)
        if info["role"] == "user":
            turn_id = info["id"]
        turn = info.get("parentID") or turn_id or info["id"]
        timing = _timing(info.get("time") or {}, "created", "completed")
        parts = [part.model_dump(mode="json", by_alias=True) for part in message.parts]
        text = "\n".join(p.get("text", "") for p in parts if p["type"] == "text")
        status = (
            "error"
            if info.get("error") or info.get("finish") == "error"
            else "completed"
            if info["role"] == "user" or timing["end"] is not None
            else "pending"
        )
        base = {
            "sessionID": info["sessionID"],
            "messageID": info["id"],
            "turnID": turn,
            "archived": bool(info.get("compacted")),
        }
        # A message can contain several retry attempts. Input and timing must
        # come from the same, final request (resume spans have neither field).
        requests = [p for p in parts if p["type"] == "step-start"
                    and (p.get("requestInput") is not None or p.get("modelTiming") is not None)]
        final_request = requests[-1] if requests else {}
        records.append(
            {
                **base,
                "id": info["id"],
                "kind": info["role"],
                "title": info["role"],
                "text": text,
                "status": status,
                **timing,
                "error": info.get("error"),
                "input": None,
                # A request is offered while request_snapshots still has it.
                "requestRef": ({"messageID": info["id"], "partID": final_request["id"]}
                               if final_request.get("requestInput") is not None
                               and final_request["id"] in kept_requests
                               and info.get("agent") not in sealed_agents else None),
                "modelTiming": final_request.get("modelTiming") or (
                    {"requestStart": final_request["time"]["start"], "firstOutput": None,
                     "lastOutput": None, "finished": False}
                    if (final_request.get("time") or {}).get("start") is not None else None),
                "tokens": info.get("tokens"),
                "cost": info.get("cost"),
                "raw": {"info": info, "parts": [p for p in parts if p["type"] in ("text", "file")]},
            }
        )
        for part in parts:
            kind = part["type"]
            if kind == "text":
                continue
            state = part.get("state") or {}
            part_time = state.get("time") if kind == "tool" else part.get("time")
            detail = _timing(part_time or {})
            records.append(
                {
                    **base,
                    "id": part["id"],
                    "kind": kind,
                    "title": part.get("tool") or part.get("filename") or kind,
                    "text": part.get("text", ""),
                    "status": state.get("status", "recorded"),
                    **detail,
                    "input": state.get("input"),
                    "output": state.get("output"),
                    "error": state.get("error"),
                    "callID": part.get("callID"),
                    "raw": {k: v for k, v in part.items() if k != "requestInput"},
                }
            )
    return records


async def read_trajectory(session_id: str, *, before: str | None = None, limit: int = 50,
                          withhold_requests: bool = False) -> dict[str, Any]:
    messages, older, cursor, newer, next_cursor = await Message.list_page_with_parts(
        session_id,
        limit=limit,
        before=before,
        include_archived=True,
    )
    # Number against the complete message index, not the current page/filter.
    # Loading metadata only avoids materialising older message parts.
    history = sorted(
        await Message.list(session_id, include_archived=True),
        key=lambda info: (int((info.time or {}).get("created") or 0), info.id),
    )
    turn_numbers: dict[str, int] = {}
    current_turn = None
    for info in history:
        if info.role == "user":
            current_turn = info.id
        turn_id = getattr(info, "parentID", None) or current_turn or info.id
        if turn_id not in turn_numbers:
            turn_numbers[turn_id] = len(turn_numbers) + 1
    from flocks.session import request_snapshots

    kept = frozenset() if withhold_requests else frozenset(await request_snapshots.kept(session_id))
    records = project_records(messages, await sealed_agent_names(), kept)
    for record in records:
        record["turnNumber"] = turn_numbers.get(record["turnID"])
    return {
        "sessionID": session_id,
        "records": records,
        "hasOlder": older,
        "before": cursor,
        "hasNewer": newer,
        "after": next_cursor,
        "messageCount": len(messages),
    }
