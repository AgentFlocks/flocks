"""Credential management for device integrations.

Sensitive values (fields marked ``storage: secret`` in ``_provider.yaml``) are
never written to SQL. Instead they are stored in ``.secret.json`` via
SecretManager (mode 0600) and the SQL ``fields`` column holds an opaque
``{secret:device_<uuid>_<key>}`` placeholder.
"""
from __future__ import annotations

import re
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from flocks.tool.schema.api_service_schema import _extract_secret_id as _parse_placeholder
from flocks.utils.log import Log

log = Log.create(service="tool.device.secrets")

_PLACEHOLDER_PREFIX = "{secret:"
_PLACEHOLDER_SUFFIX = "}"

#: Fallback when a plugin's ``_provider.yaml`` exposes no credential schema.
_FALLBACK_SECRET_KEYS: FrozenSet[str] = frozenset(
    {"api_key", "secret", "password", "token", "client_secret", "access_token"}
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _secret_id(device_id: str, field_key: str) -> str:
    """``device_<uuid>_<field_key>`` — unique, device-scoped secret name."""
    return f"device_{device_id}_{field_key}"


def _secret_keys_for(storage_key: str) -> FrozenSet[str]:
    """Field keys that must go to ``.secret.json`` rather than SQL.

    Reads the plugin's ``_provider.yaml`` credential schema; falls back to a
    hard-coded sensitive-name list for legacy or missing schemas.
    """
    try:
        from flocks.tool.schema.api_service_schema import (
            _build_api_service_credential_schema,
            _load_api_service_metadata_data,
        )
        meta = _load_api_service_metadata_data(storage_key) or {}
        schema = _build_api_service_credential_schema(storage_key, meta)
        return frozenset(f.key for f in schema if f.storage == "secret")
    except Exception:
        return _FALLBACK_SECRET_KEYS


def _normalize_config_field(storage_key: str, key: str, value: str) -> str:
    """Canonicalize non-secret device fields before storing them in SQL."""
    if key not in {"base_url", "baseUrl"}:
        return value
    if storage_key != "tdp_api" and not storage_key.startswith("tdp_api_v"):
        return value

    normalized = value.strip().rstrip("/")
    for suffix in ("/config/api", "/api/v1"):
        if normalized.lower().endswith(suffix):
            normalized = normalized[: -len(suffix)].rstrip("/")
            break
    return normalized


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def persist_fields(
    device_id: str,
    storage_key: str,
    incoming: Dict[str, str],
    prior_db_fields: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Persist credentials and return the ``fields`` dict for SQL storage.

    Rules:
    - **Sensitive, non-empty** → write to SecretManager, store placeholder.
    - **Sensitive, empty** → delete existing placeholder and secret.
    - **Sensitive, absent** → keep existing placeholder (no-op).
    - **Sensitive, unchanged masked preview** → keep existing secret (no-op).
    - **Non-sensitive** → store plaintext.
    - Keys absent from ``incoming`` inherit from ``prior_db_fields``.

    The masked-preview guard mirrors the connectivity probe's
    ``_resolve_test_fields``: the GET/list endpoints only ever return a masked
    preview of a secret (e.g. ``sk-***1234``), so if that exact preview comes
    back on an update it means the field was not edited. Writing it verbatim
    would overwrite the real secret with its own mask and irrecoverably destroy
    the credential. Treat an incoming value that equals the current secret's
    mask as "unchanged" and keep the stored secret.
    """
    from flocks.security import get_secret_manager
    from flocks.security.secrets import SecretManager

    secret_keys = _secret_keys_for(storage_key)
    secrets = get_secret_manager()
    result = dict(prior_db_fields or {})

    for key, value in (incoming or {}).items():
        if key in secret_keys:
            if not value or not value.strip():
                prior = result.pop(key, None)
                sid = _parse_placeholder(prior)
                if sid:
                    try:
                        secrets.delete(sid)
                    except Exception as exc:
                        log.warn(
                            "tool.device.secret.delete_error",
                            {"id": sid, "error": str(exc)},
                        )
                continue
            prior_sid = _parse_placeholder(result.get(key))
            if prior_sid:
                try:
                    current_secret = secrets.get(prior_sid) or ""
                except Exception:
                    current_secret = ""
                if current_secret and value == SecretManager.mask(current_secret):
                    # Unchanged masked preview: keep the existing secret intact.
                    continue
            sid = _secret_id(device_id, key)
            try:
                secrets.set(sid, value)
            except Exception as exc:
                log.warn("tool.device.secret.set_error", {"id": sid, "error": str(exc)})
                continue
            result[key] = f"{_PLACEHOLDER_PREFIX}{sid}{_PLACEHOLDER_SUFFIX}"
        else:
            result[key] = _normalize_config_field(storage_key, key, value)

    return result


def delete_secrets(device_id: str, db_fields: Dict[str, str]) -> None:
    """Remove all SecretManager entries owned by *device_id*. Idempotent."""
    from flocks.security import get_secret_manager

    secrets = get_secret_manager()
    prefix = f"device_{device_id}_"
    for raw in db_fields.values():
        sid = _parse_placeholder(raw)
        if sid and sid.startswith(prefix):
            try:
                secrets.delete(sid)
            except Exception as exc:
                log.warn("tool.device.secret.delete_error", {"id": sid, "error": str(exc)})


def mask_for_display(db_fields: Dict[str, str]) -> Tuple[Dict[str, str], Dict[str, bool]]:
    """Return ``(display_fields, fields_set)`` safe to send to the frontend.

    Sensitive placeholders are resolved then masked (e.g. ``sk-***abc``).
    ``fields_set[key]`` is True when a value is actually configured.
    """
    from flocks.security import get_secret_manager
    from flocks.security.secrets import SecretManager

    secrets = get_secret_manager()
    display: Dict[str, str] = {}
    has_value: Dict[str, bool] = {}

    for key, raw in db_fields.items():
        sid = _parse_placeholder(raw)
        if sid is not None:
            real = secrets.get(sid) or ""
            display[key] = SecretManager.mask(real) if real else ""
            has_value[key] = bool(real)
        else:
            display[key] = raw if isinstance(raw, str) else ""
            has_value[key] = bool(display[key])

    return display, has_value


def unreadable_secret_fields(db_fields: Dict[str, str], resolved: Dict[str, str]) -> List[str]:
    """Saved secret fields this node cannot read, sorted.

    *db_fields* is the stored row, *resolved* the values a call or test will
    use (:func:`resolve_for_runtime`, plus any unsaved form values).  The row
    is shared by every node through the database, but a secret lives only in
    the ``.secret.json`` of the node that saved it: on the other node of a
    two-node deployment, or once that file is lost, the placeholder resolves
    to nothing and the device would be called without its password or key.
    """
    return sorted(
        key
        for key, raw in db_fields.items()
        if _parse_placeholder(raw) is not None and not resolved.get(key)
    )


# The shape of SecretManager.mask's preview of a secret: ``***``, or the first
# two characters (``sk-``/``pk-`` for such keys), ``***`` and the last four
# (``Pa***word``).
_MASKED_PREVIEW = re.compile(r"\*\*\*|(?:[sp]k-|.{2})\*\*\*.{4}", re.DOTALL)


def is_unreadable_secret_draft(raw: Any, draft: str) -> bool:
    """Whether *draft*, a form value for a field saved as *raw*, leaves a
    secret this node cannot read still unread.

    The device pages show a saved secret as its masked preview.  A form
    filled on the node that saved it, then tested on the other node of two,
    sends that preview (``Pa***word``) or nothing typed: neither is a value to
    test with.
    """
    return _parse_placeholder(raw) is not None and (
        not draft.strip() or _MASKED_PREVIEW.fullmatch(draft) is not None
    )


def unreadable_secrets_message(device_name: str, keys: List[str]) -> str:
    """What to do about :func:`unreadable_secret_fields`, for the user."""
    return (
        f"本机读不到设备「{device_name}」已保存的 {'、'.join(keys)}：设备的密码、密钥只存在保存它的那台机器上"
        "（config/.secret.json），不随数据库同步。双机部署时，在本机重新填写并保存，"
        "或按双机部署说明把另一台的凭证同步到本机（企业版加密存放，不能直接拷贝那台的文件）。"
    )


def resolve_for_runtime(db_fields: Dict[str, str]) -> Dict[str, str]:
    """Resolve ``{secret:…}`` placeholders to plaintext.

    Call ONLY at the moment of making an outbound API request or serving an
    explicit authenticated reveal action. Never store or log the result.
    """
    from flocks.security import get_secret_manager

    secrets = get_secret_manager()
    out: Dict[str, str] = {}
    for key, raw in db_fields.items():
        sid = _parse_placeholder(raw)
        if sid is not None:
            out[key] = secrets.get(sid) or ""
        else:
            out[key] = raw if isinstance(raw, str) else ""
    return out
