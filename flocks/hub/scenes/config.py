"""A scene's configuration values: checked against its declaration, kept apart from its package.

Values are stored by the scene manager (``flocks.hub.scenes.store``), never in
the suite's files, so installing a new version of the suite leaves them as
they are.  A secret field's value goes to the secret store and is never
returned: the configuration reads ``{"$secret": true}`` for it, and screens
show only whether it is set.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from flocks.hub.scenes.models import SceneConfigDeclaration, SceneConfigField

SECRET_MARK = {"$secret": True}


def secret_id(suite_id: str, key: str) -> str:
    return f"scene_config:{suite_id}:{key}"


def get_secret(suite_id: str, key: str) -> Optional[str]:
    from flocks.security.secrets import get_secret_manager

    return get_secret_manager().get(secret_id(suite_id, key))


def set_secret(suite_id: str, key: str, value: str) -> None:
    from flocks.security.secrets import get_secret_manager

    get_secret_manager().set(secret_id(suite_id, key), value)


def has_secret(suite_id: str, key: str) -> bool:
    return bool(get_secret(suite_id, key))


def prepared_secret_id(suite_id: str, version: str, key: str) -> str:
    """Where a secret filled in for one version an update installs waits for that update."""
    return f"scene_config_prepared:{suite_id}:{version}:{key}"


def set_prepared_secret(suite_id: str, version: str, key: str, value: str) -> None:
    from flocks.security.secrets import get_secret_manager

    get_secret_manager().set(prepared_secret_id(suite_id, version, key), value)


def has_prepared_secret(suite_id: str, version: str, key: str) -> bool:
    from flocks.security.secrets import get_secret_manager

    return bool(get_secret_manager().get(prepared_secret_id(suite_id, version, key)))


def promote_prepared_secret(suite_id: str, version: str, key: str) -> bool:
    """The update to *version* succeeded: its prepared secret becomes the field's secret (an existing one stays)."""
    from flocks.security.secrets import get_secret_manager

    manager = get_secret_manager()
    value = manager.get(prepared_secret_id(suite_id, version, key))
    if not value:
        return False
    if not manager.get(secret_id(suite_id, key)):
        manager.set(secret_id(suite_id, key), value)
    manager.delete(prepared_secret_id(suite_id, version, key))
    return True


def is_set(value: Any) -> bool:
    """Whether a value counts as provided: 0, False and an empty list chosen on purpose do."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def field_applies(field: SceneConfigField, values: dict[str, Any]) -> bool:
    """A field that depends on another one is asked for only once that one is set."""
    if not field.dependsOn:
        return True
    return is_set(values.get(field.dependsOn))


def check_value(field: SceneConfigField, value: Any) -> tuple[Any, Optional[str]]:
    """The value normalised to its field's type, or why it does not fit."""
    if field.type == "secret":
        return None, "凭据请在安全输入卡片中提交，不能写在对话里"
    if value is None:
        return None, None
    if field.type in {"string", "text", "url"}:
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            return None, "应为文本"
        text = str(value).strip()
        if field.type == "url" and text and not re.match(r"^https?://[^\s/$.?#].[^\s]*$", text, re.IGNORECASE):
            return None, "应为 http(s) 地址"
        if field.pattern and text and not re.fullmatch(field.pattern, text):
            return None, "格式不符合要求"
        return text, None
    if field.type in {"number", "integer"}:
        if isinstance(value, bool):
            return None, "应为数字"
        try:
            number = int(value) if field.type == "integer" else float(value)
        except (TypeError, ValueError):
            return None, "应为整数" if field.type == "integer" else "应为数字"
        if field.type == "integer" and isinstance(value, float) and not value.is_integer():
            return None, "应为整数"
        if field.min is not None and number < field.min:
            return None, f"不能小于 {field.min:g}"
        if field.max is not None and number > field.max:
            return None, f"不能大于 {field.max:g}"
        return number, None
    if field.type == "boolean":
        if isinstance(value, bool):
            return value, None
        if isinstance(value, str) and value.strip().lower() in {"true", "false", "是", "否"}:
            return value.strip().lower() in {"true", "是"}, None
        return None, "应为是或否"
    allowed = [option.value for option in field.options]
    if field.type == "enum":
        if value not in allowed:
            matched = next((option.value for option in field.options if option.label == value), None)
            if matched is None:
                return None, "不在可选项内"
            return matched, None
        return value, None
    if field.type == "multiEnum":
        items = value if isinstance(value, list) else [value]
        result = []
        for item in items:
            if item in allowed:
                result.append(item)
                continue
            matched = next((option.value for option in field.options if option.label == item), None)
            if matched is None:
                return None, f"{item} 不在可选项内"
            result.append(matched)
        return result, None
    return value, None


def merge_values(
    declaration: SceneConfigDeclaration,
    current: dict[str, Any],
    changes: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """The current values with ``changes`` applied, and the problems found.

    Keys the declaration does not have are refused; a change to null clears
    the field.  Fields not in ``changes`` keep their values as they are, so
    an empty string, 0 or False chosen earlier is never replaced by a default.
    """
    by_key = {field.key: field for field in declaration.fields}
    result = dict(current)
    errors: dict[str, str] = {}
    for key, value in changes.items():
        field = by_key.get(key)
        if field is None:
            errors[key] = "不是这个场景声明的配置项"
            continue
        if value is None:
            result.pop(key, None)
            continue
        normalised, problem = check_value(field, value)
        if problem:
            errors[key] = problem
            continue
        result[key] = normalised
    return result, errors


def missing_fields(
    suite_id: str,
    declaration: SceneConfigDeclaration,
    values: dict[str, Any],
    *,
    prepared_version: Optional[str] = None,
) -> list[SceneConfigField]:
    """Required fields without a value (secrets: without a stored secret), dependencies first.

    ``prepared_version``: a secret filled in for that version (the one an update installs) counts too.
    """
    missing = []
    for field in declaration.fields:
        if not field.required or not field_applies(field, values):
            continue
        if field.type == "secret":
            present = has_secret(suite_id, field.key) or (
                prepared_version is not None and has_prepared_secret(suite_id, prepared_version, field.key)
            )
            if not present:
                missing.append(field)
            continue
        if not is_set(values.get(field.key)):
            missing.append(field)
    return missing


def problems(declaration: SceneConfigDeclaration, values: dict[str, Any]) -> dict[str, str]:
    """Values saved earlier that no longer fit the declaration (it changed with the package)."""
    by_key = {field.key: field for field in declaration.fields}
    result: dict[str, str] = {}
    for key, value in values.items():
        field = by_key.get(key)
        if field is None or field.type == "secret" or value == SECRET_MARK:
            continue
        _normalised, problem = check_value(field, value)
        if problem:
            result[key] = problem
    return result


def public_values(suite_id: str, declaration: Optional[SceneConfigDeclaration], values: dict[str, Any]) -> dict[str, Any]:
    """Values as screens and Rex may see them: a secret is only "set" or not."""
    result = {key: value for key, value in values.items() if value != SECRET_MARK}
    if declaration is not None:
        for field in declaration.fields:
            if field.type == "secret":
                result[field.key] = {"$secret": True, "set": has_secret(suite_id, field.key)}
    return result


def defaults_for_new_fields(declaration: SceneConfigDeclaration, values: dict[str, Any]) -> dict[str, Any]:
    """Declared defaults for fields the values do not have yet (never for ones they have)."""
    added = {}
    for field in declaration.fields:
        if field.key in values or field.type == "secret" or field.default is None:
            continue
        normalised, problem = check_value(field, field.default)
        if not problem:
            added[field.key] = normalised
    return added
