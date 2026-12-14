"""Values of .secret.json kept sealed by an installed codec.

The open edition stores each secret as it is. An edition that can seal them
(the enterprise core, keyed to the install) installs a codec under the
``flocks.secret_codecs`` entry point: what it seals is written sealed, and a
sealed value read back is opened through it. Which values are sealed, and
when, is the codec's to decide; a codec that declines leaves the value as it
is, which every reader understands.

A sealed value that cannot be opened -- no codec here, or the codec cannot
reach what holds the key -- reads as unset. It is never handed out as the
credential itself.
"""

from __future__ import annotations

import importlib.metadata
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence

from flocks.utils.log import Log

log = Log.create(service="security.sealed")

#: How a sealed value starts. Plain credentials do not.
SEALED_PREFIX = "enc:v1:"
ENTRY_POINT_GROUP = "flocks.secret_codecs"
#: Secrets read from the file itself by clients outside this process -- the
#: TUI and its SDK take the server's API token from .secret.json
#: (tui/sdk/client.ts) -- which therefore stay as they are written.
KEPT_AS_WRITTEN = frozenset({"server_api_token"})
# Opened values kept by their sealed form: a sealed value never changes
# meaning, and .secret.json is read on every lookup.
_MAX_REMEMBERED = 1024
# A value that did not open is not asked about again for this long: a lookup
# per request must not become a call per request.
_RETRY_AFTER_S = 30.0


class SecretCodec(Protocol):
    def seal(self, values: Sequence[str]) -> Optional[List[str]]:
        """The values sealed, in order; None when they are not to be sealed now."""

    def open(self, values: Sequence[str]) -> List[Optional[str]]:
        """Each sealed value opened, in order; None for one that does not open."""


_lock = threading.Lock()
_codec: Optional[SecretCodec] = None
_discovered = False
_opened: Dict[str, str] = {}
_failed: Dict[str, float] = {}


def is_sealed(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(SEALED_PREFIX)


def register_secret_codec(codec: Optional[SecretCodec]) -> None:
    """Use *codec* from now on (None: none, and none is looked up)."""
    global _codec, _discovered
    with _lock:
        _codec, _discovered = codec, True
        _opened.clear()
        _failed.clear()


def current_codec() -> Optional[SecretCodec]:
    """The installed codec, looked up once per process."""
    global _codec, _discovered
    with _lock:
        if _discovered:
            return _codec
        _discovered = True
        try:
            entries = list(importlib.metadata.entry_points(group=ENTRY_POINT_GROUP))
        except Exception as exc:  # unreadable metadata: no codec, said once
            log.warning("sealed.codec_lookup_failed", {"error": str(exc)})
            return None
        for entry in sorted(entries, key=lambda e: e.name):
            try:
                factory = entry.load()
                codec = factory() if callable(factory) else factory
            except Exception as exc:
                log.warning("sealed.codec_load_failed", {"entry": entry.name, "error": str(exc)})
                continue
            if codec is not None:
                _codec = codec
                log.info("sealed.codec_installed", {"entry": entry.name})
                break
        return _codec


def _remember(sealed: str, plain: str) -> None:
    if len(_opened) >= _MAX_REMEMBERED:
        _opened.clear()
    if len(_failed) >= _MAX_REMEMBERED:
        _failed.clear()
    _opened[sealed] = plain


def _askable(value: str, now: float) -> bool:
    failed_at = _failed.get(value)
    return value not in _opened and (failed_at is None or now - failed_at >= _RETRY_AFTER_S)


def open_values(values: Iterable[Any], *, also: Iterable[Any] = ()) -> Dict[str, Optional[str]]:
    """Each sealed one of *values* opened (None where it does not open).

    When one of them has to be asked for, the sealed ones of *also* not opened
    yet are asked for with it, and remembered.
    """
    wanted = list(dict.fromkeys(v for v in values if is_sealed(v)))
    result: Dict[str, Optional[str]] = {v: _opened.get(v) for v in wanted}
    now = time.monotonic()
    missing = [v for v in wanted if _askable(v, now)]
    if not missing:
        return result
    missing += [v for v in dict.fromkeys(also) if is_sealed(v) and v not in result and _askable(v, now)]
    codec = current_codec()
    opened: List[Optional[str]] = []
    if codec is None:
        log.warning("sealed.no_codec", {"values": len(missing)})
    else:
        try:
            opened = list(codec.open(missing))
        except Exception as exc:
            log.warning("sealed.open_failed", {"values": len(missing), "error": str(exc)})
    unopened = 0
    for index, sealed in enumerate(missing):
        plain = opened[index] if index < len(opened) else None
        if isinstance(plain, str):
            _remember(sealed, plain)
            _failed.pop(sealed, None)
            if sealed in result:
                result[sealed] = plain
        else:
            _failed[sealed] = now
            unopened += 1
    if unopened and codec is not None:
        log.warning("sealed.unopened", {"values": unopened})
    return result


def open_value(value: Any) -> Any:
    """*value* itself, or opened when it is sealed (None when it does not open)."""
    if not is_sealed(value):
        return value
    return open_values([value])[value]


def seal_values(values: Sequence[str]) -> Optional[List[str]]:
    """*values* sealed, in order, or None when the codec does not seal them now."""
    if not values:
        return []
    codec = current_codec()
    if codec is None:
        return None
    try:
        sealed = codec.seal(list(values))
    except Exception as exc:
        log.warning("sealed.seal_failed", {"values": len(values), "error": str(exc)})
        return None
    if sealed is None:
        return None
    sealed = list(sealed)
    if len(sealed) != len(values) or not all(is_sealed(s) for s in sealed):
        log.warning("sealed.seal_malformed", {"values": len(values)})
        return None
    for plain, value in zip(values, sealed):
        _remember(value, plain)
    return sealed


def seal_for_storage(value: Any) -> Any:
    """What .secret.json keeps for *value*: sealed when the codec seals it now."""
    if not isinstance(value, str) or not value or is_sealed(value):
        return value
    sealed = seal_values([value])
    return sealed[0] if sealed else value


def _reset_for_tests() -> None:
    global _codec, _discovered
    with _lock:
        _codec, _discovered = None, False
        _opened.clear()
        _failed.clear()
