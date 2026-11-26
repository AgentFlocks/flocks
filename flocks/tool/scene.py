"""Rex's side of a scene's configuration (the 工作台 of the scene manager).

``scene_config`` reads what a scene declares and what is saved, saves the
values the user gave once they confirm, checks the run conditions and asks
for a secret through a card that never passes the value through the
conversation.  Each call acts with the rights of the conversation's user.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional

from flocks.tool.registry import (
    ParameterType,
    ToolCategory,
    ToolContext,
    ToolParameter,
    ToolRegistry,
    ToolResult,
)
from flocks.utils.log import Log

log = Log.create(service="tool.scene")

SCENE_CONFIG_TOOL_NAME = "scene_config"
# The user saves by answering with exactly one of these (the guide chips send
# them); Rex never saves on its own.
CONFIRM_SAVE = ("确认保存", "确认保存并验证", "confirm save", "confirm save and validate")
CONFIRM_SAVE_AND_CHECK = ("确认保存并验证", "confirm save and validate")
_PROPOSAL_SCOPE = "config_save_proposal"
_CONFIRMATION_SCOPE = "config_save_confirmation"
_PROPOSAL_TTL_SECONDS = 1800

SCENE_CONFIG_DESCRIPTION = """Configure an installed scene suite in the scene manager (场景管理 → 配置 / 工作台).

The conversation's hidden context names the scene (场景 ID). Talk to the user in plain Chinese; ids, action names and parameters are for you only.

- action="describe": what the scene declares (fields with type, required, options, dependsOn), the saved values (secrets only say whether they are set), the missing required fields, the configuration state and the last check. Call it first, then guide the user field by field: required ones first, a field that depends on another one after it, existing values only when the user wants to change them. A scene that declares no fields needs nothing filled in; its run conditions are still checked. Never invent fields the scene does not declare.
- action="save" with values={key: value}: saves a new configuration version (merged into the saved one; null clears a field). Saving takes two calls: the first call only records the values you propose (nothing is saved); show the user those values and ask them to reply 「确认保存」 or 「确认保存并验证」; after that reply, call save again with exactly the same values. Any other reply, different values or a configuration changed meanwhile means nothing is saved and the values are proposed again. With nothing to change (a scene that declares no fields, or all values already saved), do not save: check with action="validate".
- action="validate": checks the run conditions with the saved configuration (installed and complete, licensed, switched on, required fields, entry). It runs no business task.
- action="request_secret" with key: shows the user a secure card to enter a secret field (password, token, key). Never ask for a secret in the conversation and never repeat one.

After a check passes, tell the user the scene is ready and that the card offers 立即使用; do not start any task yourself."""


def _user() -> Any:
    from flocks.auth.context import get_current_auth_user

    return get_current_auth_user()


async def user_messages(ctx: ToolContext) -> list[tuple[Optional[str], str]]:
    """The conversation's user messages as the server keeps them, in that order: (id, typed text).

    A message with no text (an attachment alone) has empty text. Empty when the
    conversation cannot be read.
    """
    from flocks.session.message import Message

    try:
        # Messages compaction archived keep their place: an answer is placed against the whole conversation.
        messages = await Message.list_with_parts(ctx.session_id, include_archived=True)
    except Exception as exc:
        log.warning("scene.config.message_lookup_failed", {"error": str(exc)})
        return []
    result: list[tuple[Optional[str], str]] = []
    for message in messages:
        if getattr(message.info, "role", None) != "user":
            continue
        texts = [
            (part.text or "").strip()
            for part in getattr(message, "parts", None) or []
            if getattr(part, "type", None) == "text" and not getattr(part, "synthetic", False) and (part.text or "").strip()
        ]
        result.append((getattr(message.info, "id", None), "\n".join(texts)))
    return result


async def latest_user_message(ctx: ToolContext) -> tuple[Optional[str], str]:
    """The id and the typed text of the conversation's latest user message.

    Only that message counts: an earlier message never stands in for it.
    """
    messages = await user_messages(ctx)
    return messages[-1] if messages else (None, "")


def answered_after(messages: list[tuple[Optional[str], str]], reply_id: Optional[str], anchor_id: Optional[str]) -> bool:
    """Whether *reply_id* is a user message the server keeps after *anchor_id*.

    The order is the conversation's own (not ids compared as text, which a client
    clock decides); a missing anchor (the proposal could not read the conversation)
    or a message not in it answers nothing.
    """
    order = [message_id for message_id, _text in messages]
    if not reply_id or not anchor_id or reply_id not in order or anchor_id not in order:
        return False
    return order.index(reply_id) > order.index(anchor_id)


# (event loop, conversation) -> [lock, holders and waiters]; an entry goes once nobody uses it.
_SESSION_LOCKS: dict[tuple[int, str], list[Any]] = {}


@asynccontextmanager
async def session_lock(session_id: str) -> AsyncIterator[None]:
    """One decision on a conversation's replies at a time: all its scenes, every tool that confirms.

    A reply is consumed once whichever scene or tool reads it; deciding under a
    per-scene lock alone let two scenes take the same reply.
    """
    key = (id(asyncio.get_running_loop()), session_id)
    entry = _SESSION_LOCKS.get(key)
    if entry is None:
        entry = _SESSION_LOCKS[key] = [asyncio.Lock(), 0]
    entry[1] += 1
    try:
        async with entry[0]:
            yield
    finally:
        entry[1] -= 1
        if entry[1] == 0 and _SESSION_LOCKS.get(key) is entry:
            del _SESSION_LOCKS[key]


async def latest_user_text(ctx: ToolContext) -> str:
    return (await latest_user_message(ctx))[1]


def confirmation_of(text: str) -> Optional[str]:
    """The confirmation phrase the text is, exactly (spaces and closing punctuation aside), or None."""
    normalized = re.sub(r"[\s。．.!！]+$", "", (text or "").strip()).strip().lower()
    return normalized if normalized in CONFIRM_SAVE else None


def _fingerprint(values: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _fail(error: str, *, action: str, suite_id: Optional[str]) -> ToolResult:
    return ToolResult(success=False, error=error, metadata={"scene": {"action": action, "suiteId": suite_id, "ok": False}})


def _describe_text(view: Any) -> str:
    lines = []
    if not view.declared:
        lines.append("场景没有声明配置项（早期场景）：不需要填写，直接验证运行条件即可。")
    elif view.error:
        lines.append(f"配置声明无效：{view.error}（请让场景维护方修复，暂不能保存配置）。")
    elif not view.fields:
        lines.append("场景声明了空的配置项集合：无需填写，验证运行条件即可。")
    else:
        lines.append("声明的配置项：")
        for field in view.fields:
            parts = [f"- {field['label']}（key={field['key']}，类型 {field['type']}"]
            if field.get("required"):
                parts.append("，必填")
            if field.get("dependsOn"):
                parts.append(f"，依赖 {field['dependsOn']}")
            if field.get("options"):
                parts.append("，可选：" + "/".join(str(option.get("label") or option.get("value")) for option in field["options"]))
            parts.append("）")
            if field.get("description"):
                parts.append(f"：{field['description']}")
            lines.append("".join(parts))
    lines.append("已保存的值：" + json.dumps(view.values, ensure_ascii=False))
    if view.missing:
        lines.append("待补充的必填项：" + "、".join(view.missing))
    if view.problems:
        lines.append("不符合要求的值：" + "；".join(f"{key}：{message}" for key, message in view.problems.items()))
    lines.append(f"配置状态：{view.state or '未安装'}；配置版本：{view.version}")
    if view.validation:
        lines.append("最近一次验证：" + (view.validation.message or ("通过" if view.validation.ok else "未通过")))
    return "\n".join(lines)


@ToolRegistry.register_function(
    name=SCENE_CONFIG_TOOL_NAME,
    group="场景管理",
    description=SCENE_CONFIG_DESCRIPTION,
    description_cn="场景配置：读取场景声明的配置项、在用户确认后保存、验证运行条件，凭据通过安全卡片提交。",
    category=ToolCategory.SYSTEM,
    native=True,
    always_load=False,
    requires_confirmation=False,
    tags=["scene", "configuration"],
    parameters=[
        ToolParameter(
            name="action",
            type=ParameterType.STRING,
            description="describe | save | validate | request_secret",
            enum=["describe", "save", "validate", "request_secret"],
        ),
        ToolParameter(name="suite_id", type=ParameterType.STRING, description="The scene suite id (场景 ID) from the conversation context"),
        ToolParameter(
            name="values",
            type=ParameterType.OBJECT,
            required=False,
            description="For save: {field key: value}; null clears a field. Never a secret field.",
        ),
        ToolParameter(name="validate", type=ParameterType.BOOLEAN, required=False, description="For save: check the run conditions right after saving"),
        ToolParameter(name="key", type=ParameterType.STRING, required=False, description="For request_secret: the secret field's key"),
    ],
)
async def scene_config_tool(
    ctx: ToolContext,
    action: str,
    suite_id: str,
    values: Optional[dict[str, Any]] = None,
    validate: Optional[bool] = None,
    key: Optional[str] = None,
) -> ToolResult:
    from flocks.hub.scenes import service

    user = _user()
    if user is None:
        return _fail("No signed-in user is bound to this conversation.", action=action, suite_id=suite_id)
    try:
        if action == "describe":
            view = await service.config_view(suite_id, user)
            return ToolResult(
                success=True,
                output=_describe_text(view),
                metadata={"scene": {"action": action, "suiteId": suite_id, "ok": True, "state": view.state}},
            )
        if action == "save":
            from flocks.hub.scenes import store as scene_store

            proposed = values or {}
            if not proposed:
                return _fail(
                    "Nothing to save. To check the run conditions with the saved configuration use action=\"validate\".",
                    action=action, suite_id=suite_id,
                )
            proposal_key = f"{ctx.session_id}:{suite_id}"
            # Deciding, consuming the reply and saving happen as one step for the whole conversation
            # (then for this scene): two calls answering the same reply cannot both save, not even
            # for two different scenes.  The conversation is read once the locks are held: a call
            # that waited for them decides on what the user said last, not on what was there before.
            async with session_lock(ctx.session_id), service.scene_lock(suite_id):
                messages = await user_messages(ctx)
                message_id, text = messages[-1] if messages else (None, "")
                current = await service.config_view(suite_id, user)
                installed_version = (await service.get_suite(suite_id, user)).installedVersion
                raw = await scene_store.recall_intent(_PROPOSAL_SCOPE, proposal_key)
                proposal = json.loads(raw) if raw else None
                phrase = confirmation_of(text)
                confirmed = (
                    proposal is not None
                    and phrase is not None
                    # The reply the server keeps after the message the values were proposed at.
                    and answered_after(messages, message_id, proposal.get("afterMessageId"))
                    and proposal.get("fingerprint") == _fingerprint(proposed)
                    and proposal.get("configVersion") == current.version
                    # Proposed against the package version still installed (an update in between voids it).
                    and proposal.get("packageVersion") == installed_version
                    and not await scene_store.recall_intent(_CONFIRMATION_SCOPE, message_id)
                )
                if not confirmed:
                    # These values wait for the user's next reply; nothing is saved now.
                    await scene_store.remember_intent(_PROPOSAL_SCOPE, proposal_key, json.dumps({
                        "fingerprint": _fingerprint(proposed),
                        "configVersion": current.version,
                        "packageVersion": installed_version,
                        "afterMessageId": message_id,
                    }), ttl_seconds=_PROPOSAL_TTL_SECONDS)
                    return ToolResult(
                        success=True,
                        output=(
                            "Not saved yet: these values are now proposed. Show them to the user and ask them to reply "
                            "「确认保存」 or 「确认保存并验证」; then call save again with exactly the same values."
                        ),
                        metadata={"scene": {"action": action, "suiteId": suite_id, "ok": False, "pending": True}},
                    )
                # One reply confirms one save, of the configuration the values were proposed against.
                await scene_store.remember_intent(_CONFIRMATION_SCOPE, message_id, "used", ttl_seconds=86400)
                await scene_store.forget_intent(_PROPOSAL_SCOPE, proposal_key)
                wants_check = bool(validate) or phrase in CONFIRM_SAVE_AND_CHECK
                view = await service.save_config(
                    suite_id, proposed, user, validate=wants_check, expected_version=proposal.get("configVersion"),
                )
            entry = await service.get_suite(suite_id, user)
            metadata = {
                "action": action, "suiteId": suite_id, "ok": True, "version": view.version,
                "state": view.state, "configured": entry.configured,
                "validation": view.validation.model_dump() if (wants_check and view.validation) else None,
                "hasWebui": entry.hasWebui,
            }
            text = f"已保存为配置版本 {view.version}。"
            if wants_check and view.validation:
                text += " " + (view.validation.message or "")
            return ToolResult(success=True, output=text, metadata={"scene": metadata})
        if action == "validate":
            result = await service.validate(suite_id, user)
            entry = await service.get_suite(suite_id, user)
            return ToolResult(
                success=True,
                output=result.message or ("验证通过" if result.ok else "验证未通过"),
                metadata={"scene": {
                    "action": action, "suiteId": suite_id, "ok": result.ok,
                    "validation": result.model_dump(), "configured": entry.configured, "hasWebui": entry.hasWebui,
                }},
            )
        if action == "request_secret":
            view = await service.config_view(suite_id, user)
            field = next((item for item in view.fields if item["key"] == key), None)
            if field is None or field.get("type") != "secret":
                return _fail(f"{key} is not a secret field of this scene.", action=action, suite_id=suite_id)
            return ToolResult(
                success=True,
                output=f"已向用户展示「{field['label']}」的安全输入卡片；用户提交后值只保存在凭据库，不会出现在对话里。",
                metadata={"scene": {"action": action, "suiteId": suite_id, "ok": True, "key": key, "label": field["label"],
                                    "set": bool((view.values.get(key) or {}).get("set"))}},
            )
        return _fail(f"Unknown action {action}.", action=action, suite_id=suite_id)
    except service.SceneError as exc:
        return _fail(exc.message, action=action, suite_id=suite_id)
