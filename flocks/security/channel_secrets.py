"""Channel secret extraction utilities.

Sensitive channel fields (API keys, tokens, passwords) should be stored
in .secret.json rather than flocks.json. This module handles extracting
those fields to .secret.json and replacing them with {secret:...} refs.

Naming convention for secret IDs: channel_{channel_id}_{field_name}
  e.g. channel_telegram_botToken, channel_feishu_appSecret
and for the accounts a channel lists under ``accounts``:
  channel_{channel_id}_account_{account_id}_{field_name}
  e.g. channel_feishu_account_account_2_appSecret
"""

import json
import os
import re
import tempfile
from typing import Any, Callable, Dict, Iterable, Optional, Set, Tuple

from flocks.config.references import CONFIG_REFERENCE
from flocks.utils.log import Log

log = Log.create(service="security.channel_secrets")

# Field names considered sensitive — stored in .secret.json, not flocks.json
SENSITIVE_FIELD_NAMES: Set[str] = {
    "appSecret",
    "botToken",
    "appToken",
    "slackAppToken",
    "slackBotToken",
    "secret",
    "clientSecret",
    "apiKey",
    "token",
    "accessToken",
    "refreshToken",
    "webhookSecret",
    "verificationToken",
    "encryptKey",
    "password",
}


def _is_ref(value: str) -> bool:
    """Whether *value* holds a config reference ({secret:…}, {env:…}, {file:…}),
    whole or within it: one the config expands, which .secret.json would not."""
    return CONFIG_REFERENCE.search(value) is not None


_SECRET_REFERENCE = re.compile(r"\{secret:([^}]+)\}")


def referenced_secret_ids(config: Any) -> Set[str]:
    """The secret ids *config* refers to anywhere in it."""
    return set(_SECRET_REFERENCE.findall(json.dumps(config, ensure_ascii=False)))


# An account id that can stand in a secret id: one that reads back the same
# from a {secret:...} reference written into flocks.json.
_ACCOUNT_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}")


def make_secret_id(channel_id: str, field_name: str) -> str:
    """Generate the canonical secret ID for a channel field."""
    return f"channel_{channel_id}_{field_name}"


def make_account_secret_id(channel_id: str, account_id: str, field_name: str) -> str:
    """The secret ID for a field of one of a channel's accounts."""
    return f"channel_{channel_id}_account_{account_id}_{field_name}"


def _plaintext_secret(field: str, value: Any) -> bool:
    return field in SENSITIVE_FIELD_NAMES and isinstance(value, str) and bool(value) and not _is_ref(value)


def _extract(
    channels_config: Dict[str, Any],
    keep: Callable[[str, str], None],
    in_use: Iterable[str] = (),
) -> Tuple[Dict[str, Any], int]:
    """*channels_config* with each plaintext secret -- a channel's own and its
    accounts' -- replaced by a reference; ``keep(secret_id, value)`` stores it.

    *in_use* are the secret ids the config refers to elsewhere: an account's
    secret is never stored under one of them (a renamed account keeps the
    reference it had, and a new account taking the old name must not
    overwrite it)."""
    taken = set(in_use)
    result: Dict[str, Any] = {}
    extracted = 0
    for channel_id, channel_cfg in channels_config.items():
        if not isinstance(channel_cfg, dict):
            result[channel_id] = channel_cfg
            continue
        modified_cfg: Dict[str, Any] = {}
        for field, value in channel_cfg.items():
            if _plaintext_secret(field, value):
                secret_id = make_secret_id(channel_id, field)
                keep(secret_id, value)
                modified_cfg[field] = f"{{secret:{secret_id}}}"
                extracted += 1
                log.info(
                    "channel_secrets.extracted",
                    {"channel": channel_id, "field": field, "secret_id": secret_id},
                )
            elif field == "accounts" and isinstance(value, dict):
                modified_cfg[field], count = _extract_accounts(channel_id, value, keep, taken)
                extracted += count
            else:
                modified_cfg[field] = value
        result[channel_id] = modified_cfg
    return result, extracted


def _unused_secret_id(base: str, taken: Set[str]) -> str:
    secret_id, n = base, 1
    while secret_id in taken:
        n += 1
        secret_id = f"{base}_{n}"
    taken.add(secret_id)
    return secret_id


def _extract_accounts(
    channel_id: str,
    accounts: Dict[str, Any],
    keep: Callable[[str, str], None],
    taken: Set[str],
) -> Tuple[Dict[str, Any], int]:
    result: Dict[str, Any] = {}
    extracted = 0
    for account_id, account_cfg in accounts.items():
        if not isinstance(account_cfg, dict):
            result[account_id] = account_cfg
            continue
        if not _ACCOUNT_ID.fullmatch(str(account_id)):
            if any(_plaintext_secret(field, value) for field, value in account_cfg.items()):
                log.warning(
                    "channel_secrets.account_id_unusable",
                    {"channel": channel_id, "reason": "the account id cannot name a secret; kept in flocks.json"},
                )
            result[account_id] = account_cfg
            continue
        modified: Dict[str, Any] = {}
        for field, value in account_cfg.items():
            if _plaintext_secret(field, value):
                secret_id = _unused_secret_id(make_account_secret_id(channel_id, account_id, field), taken)
                keep(secret_id, value)
                modified[field] = f"{{secret:{secret_id}}}"
                extracted += 1
                log.info(
                    "channel_secrets.extracted",
                    {"channel": channel_id, "account": account_id, "field": field, "secret_id": secret_id},
                )
            else:
                modified[field] = value
        result[account_id] = modified
    return result, extracted


def extract_channel_secrets(
    channels_config: Dict[str, Any], in_use: Optional[Iterable[str]] = None
) -> Dict[str, Any]:
    """Extract sensitive fields from channel configs into .secret.json.

    For each channel, plaintext values of sensitive fields are written to
    .secret.json and replaced with ``{secret:channel_{id}_{field}}``
    references in the returned dict; so are those of the accounts it lists
    under ``accounts`` (``{secret:channel_{id}_account_{account}_{field}}``).
    Values that hold a reference (``{secret:...}`` / ``{env:...}`` /
    ``{file:...}``, whole or within them) or are empty are left as-is.

    Args:
        channels_config: The ``channels`` section of the flocks config dict.
        in_use: The secret ids the whole config refers to (when
            *channels_config* is only what changed of it).

    Returns:
        A copy of *channels_config* with sensitive field values replaced by
        ``{secret:...}`` references.
    """
    from flocks.security.secrets import get_secret_manager

    secret_manager = get_secret_manager()
    if in_use is None:
        in_use = referenced_secret_ids(channels_config)
    result, _ = _extract(channels_config, secret_manager.set, in_use)
    return result


async def migrate_plaintext_channel_secrets() -> int:
    """Move the channel secrets flocks.json still holds in plaintext into .secret.json.

    Earlier releases left those of a channel's accounts there (and a hand-edited
    file may hold any). Each becomes the same {secret:...} reference a save from
    the Channel page writes, which every release resolves wherever it stands in
    the file. The file is the one the Channel page saves (Config.update), read
    and written as stored, its references unexpanded. Secrets are stored first:
    a flocks.json not rewritten afterwards still holds what it held. Returns how
    many moved.
    """
    from flocks.config.config import Config
    from flocks.config.references import write_unexpanded
    from flocks.config.runtime import runtime_config
    from flocks.security.secrets import get_secret_manager
    from flocks.utils.file_modes import clear_read_only

    if runtime_config.get() is not None:
        return 0
    path = Config.get_config_file()
    if not path.exists():
        return 0
    text = path.read_text(encoding="utf-8")
    stored, bare = Config._read_unexpanded(text, path)
    channels = stored.get("channels") if isinstance(stored, dict) else None
    if not isinstance(channels, dict):
        return 0
    found: Dict[str, str] = {}
    migrated, count = _extract(channels, found.__setitem__, referenced_secret_ids(stored))
    if not count:
        return 0
    new_text = write_unexpanded({**stored, "channels": migrated}, bare)
    await Config.load_text(new_text, path)  # loads as it will, references expanded
    secret_manager = get_secret_manager()
    for secret_id, value in found.items():
        secret_manager.set(secret_id, value)
    if path.read_text(encoding="utf-8") != text:
        # Saved meanwhile: the next start moves what that save left.
        log.info("channel_secrets.migration_deferred", {"reason": "flocks.json changed while migrating"})
        return 0
    clear_read_only(path)  # as Config.update does
    mode = path.stat().st_mode & 0o777
    fd, tmp = tempfile.mkstemp(prefix=".flocks.json.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(new_text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    Config.clear_cache()
    log.info("channel_secrets.migrated", {"count": count})
    return count
