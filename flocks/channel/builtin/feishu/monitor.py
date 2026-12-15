"""
Feishu event subscription via WebSocket (long-connection mode).

Uses the Feishu SDK's WebSocket client to receive real-time events.
Supports multiple accounts: each account starts its own WSClient.

Additional capabilities:
- Persistent dedup (FeishuDedup): prevents reprocessing messages across restarts
- Inbound debounce (InboundDebouncer): merges rapid consecutive messages
- Emoji Reaction: converts reaction events to synthetic messages for the Agent
- Per-group fine-grained control: supports groups.<chat_id> specific policies
- Bot identity resolution: precisely detects @mentions targeting this Bot
- Card button events: card.action.trigger → synthetic message dispatch
- share_chat / merge_forward message parsing
- Bot join / leave group event logging
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib
import json
import re
import threading
import time
import uuid
from urllib.parse import urlsplit
from typing import Any, Awaitable, Callable, Collection, Optional

from flocks.channel.base import ChatType, InboundMessage
from flocks.channel.builtin.feishu.config import (
    list_account_configs,
    merge_group_overrides,
    resolve_api_base,
)
from flocks.utils.log import Log

log = Log.create(service="channel.feishu.monitor")

# _chat_locks LRU cap: evict oldest unlocked entries when exceeded
_CHAT_LOCKS_MAX = 2000
_WS_ACCOUNT_RECONNECT_DELAY_S = 1.0
_WS_ACCOUNT_RECONNECT_MAX_DELAY_S = 30.0
_MENTION_KEY_EDGE_RE = r"[A-Za-z0-9_.+@-]"


class _ThreadEventLoop:
    """The calling thread's event loop, as the lark-oapi websocket module's ``loop``.

    The SDK keeps one module-level loop for every client. Each account runs its
    client on a thread and loop of its own, so with a plain loop in that global
    the account started last would receive the other accounts' tasks.
    """

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio.get_event_loop(), name)


class _ObservedWSClient:
    """Expose disconnect observation for SDK clients that only provide start/stop."""

    def __init__(
        self,
        client: Any,
        *,
        app_id: str,
        on_connected: Optional[Callable[[], None]] = None,
    ) -> None:
        self._client = client
        self._app_id = app_id
        self._on_connected = on_connected
        self._thread: Optional[threading.Thread] = None
        self._started = threading.Event()
        self._disconnect_event = threading.Event()
        self._start_error: Optional[BaseException] = None
        self._disconnect_error: Optional[BaseException] = None
        self._stop_requested = False

    def start(self) -> None:
        self._started.clear()
        self._disconnect_event.clear()
        self._start_error = None
        self._disconnect_error = None
        self._stop_requested = False

        def _run() -> None:
            self._started.set()
            try:
                self._client.start()
            except BaseException as exc:
                if self._start_error is None:
                    self._start_error = exc
                self._notify_disconnected(exc)
            else:
                self._notify_disconnected(RuntimeError("Feishu websocket client exited"))

        self._thread = threading.Thread(
            target=_run,
            name=f"feishu-ws-{self._app_id}",
            daemon=True,
        )
        self._thread.start()
        self._started.wait(timeout=0.2)
        # These clients do not report the handshake: started counts as connected.
        if self._on_connected is not None and self._start_error is None:
            self._on_connected()

    def stop(self) -> None:
        self._stop_requested = True
        self._disconnect_event.set()
        stop = getattr(self._client, "stop", None)
        if callable(stop):
            with contextlib.suppress(Exception):
                stop()
        if self._thread:
            self._thread.join(timeout=5)
        self._thread = None

    @property
    def start_error(self) -> Optional[BaseException]:
        return self._start_error

    @property
    def disconnected_error(self) -> Optional[BaseException]:
        return self._disconnect_error

    async def wait_disconnected(self) -> Optional[BaseException]:
        await asyncio.to_thread(self._disconnect_event.wait)
        return self._disconnect_error

    def _notify_disconnected(self, error: BaseException) -> None:
        if self._stop_requested:
            return
        if self._disconnect_error is None:
            self._disconnect_error = error
        self._disconnect_event.set()


def _extract_ws_close_code(exc: BaseException | None) -> int | None:
    """Return a websocket close code from common exception shapes."""
    if exc is None:
        return None
    for attr in ("rcvd", "sent"):
        frame = getattr(exc, attr, None)
        code = getattr(frame, "code", None)
        if isinstance(code, int):
            return code
    code = getattr(exc, "code", None)
    return code if isinstance(code, int) else None


def _is_normal_ws_close(exc: BaseException | None) -> bool:
    """Return True when the websocket closed cleanly."""
    if exc is None:
        return False
    if type(exc).__name__ == "ConnectionClosedOK":
        return True
    return _extract_ws_close_code(exc) in {1000, 1001}


def _resolve_ws_domain(config: dict) -> str:
    """Return the domain root expected by the modern lark-oapi websocket client."""
    api_base = resolve_api_base(config)
    parts = urlsplit(api_base)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return "https://open.feishu.cn"


def _build_ws_client(
    *,
    app_id: str,
    app_secret: str,
    event_handler: Callable[[dict], None],
    domain: str,
    on_connected: Optional[Callable[[], None]] = None,
):
    """Build a websocket client compatible with both old and new lark-oapi SDKs.

    ``on_connected`` may be called from the client's own thread.
    """
    try:
        lark = importlib.import_module("lark_oapi")
        ws_adapter = importlib.import_module("lark_oapi.adapter.websocket")
        ws_client_cls = ws_adapter.WSClient

        return _ObservedWSClient(ws_client_cls(
            app_id=app_id,
            app_secret=app_secret,
            event_handler=event_handler,
            log_level=lark.LogLevel.WARNING,
        ), app_id=app_id, on_connected=on_connected)
    except ImportError:
        lark = importlib.import_module("lark_oapi")
        ws_module = importlib.import_module("lark_oapi.ws.client")
        native_client_cls = ws_module.Client

        class _Dispatcher:
            def _do_without_validation(self, payload: bytes) -> None:
                try:
                    data = json.loads(payload.decode("utf-8"))
                except Exception as e:
                    log.error("feishu.ws.parse_error", {"error": str(e)})
                    return None
                event_handler(data)
                return None

            def do_without_validation(self, payload: bytes) -> None:
                return self._do_without_validation(payload)

        class _CompatWSClient:
            def __init__(self) -> None:
                self._client: Any | None = None
                self._thread: Optional[threading.Thread] = None
                self._loop: Optional[asyncio.AbstractEventLoop] = None
                self._receive_task: Optional[asyncio.Task] = None
                self._ping_task: Optional[asyncio.Task] = None
                self._start_error: Optional[BaseException] = None
                self._disconnect_error: Optional[BaseException] = None
                self._stop_requested = False
                self._disconnect_event = threading.Event()
                self._finished = threading.Event()

            def start(self) -> None:
                self._finished.clear()
                self._start_error = None
                self._disconnect_error = None
                self._stop_requested = False
                self._disconnect_event.clear()

                def _run() -> None:
                    self._loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(self._loop)
                    ws_module.loop = _ThreadEventLoop()
                    self._client = native_client_cls(
                        app_id=app_id,
                        app_secret=app_secret,
                        log_level=lark.LogLevel.WARNING,
                        event_handler=_Dispatcher(),
                        domain=domain,
                        auto_reconnect=False,
                    )

                    original_ping_loop = getattr(self._client, "_ping_loop", None)
                    if callable(original_ping_loop):
                        async def _tracked_ping_loop() -> None:
                            self._ping_task = asyncio.current_task()
                            try:
                                await original_ping_loop()
                            finally:
                                self._ping_task = None

                        self._client._ping_loop = _tracked_ping_loop

                    def _notify_disconnected(error: BaseException) -> None:
                        if self._stop_requested:
                            return
                        if self._disconnect_error is None:
                            self._disconnect_error = error
                        self._disconnect_event.set()

                    async def _receive_message_loop() -> None:
                        self._receive_task = asyncio.current_task()
                        # The SDK starts this loop once the connection is open.
                        if on_connected is not None:
                            on_connected()
                        try:
                            while True:
                                if self._client is None:
                                    return
                                if self._stop_requested and self._client._conn is None:
                                    return
                                if self._client._conn is None:
                                    raise RuntimeError("connection is closed")
                                msg = await self._client._conn.recv()
                                asyncio.get_running_loop().create_task(
                                    self._client._handle_message(msg)
                                )
                        except Exception as e:
                            if self._stop_requested and (
                                self._client._conn is None or _is_normal_ws_close(e)
                            ):
                                await self._client._disconnect()
                                return
                            log.error("feishu.ws.receive_loop_error", {
                                "app_id": app_id,
                                "error": str(e),
                            })
                            with contextlib.suppress(Exception):
                                await self._client._disconnect()
                            if self._client._auto_reconnect:
                                try:
                                    await self._client._reconnect()
                                    return
                                except Exception as reconnect_error:
                                    log.error("feishu.ws.reconnect_error", {
                                        "app_id": app_id,
                                        "error": str(reconnect_error),
                                    })
                                    e = reconnect_error
                            _notify_disconnected(e)
                            running_loop = asyncio.get_running_loop()
                            running_loop.call_soon(running_loop.stop)
                            return
                        finally:
                            self._receive_task = None

                    self._client._receive_message_loop = _receive_message_loop
                    try:
                        if self._stop_requested:
                            return
                        self._client.start()
                    except RuntimeError as e:
                        if "Event loop stopped before Future completed" not in str(e):
                            self._start_error = e
                            _notify_disconnected(e)
                    except BaseException as e:  # pragma: no cover - defensive
                        self._start_error = e
                        _notify_disconnected(e)
                    finally:
                        self._finished.set()

                self._thread = threading.Thread(
                    target=_run,
                    name=f"feishu-ws-{app_id}",
                    daemon=True,
                )
                self._thread.start()
                deadline = time.monotonic() + 0.2
                while self._client is None and not self._finished.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._finished.wait(timeout=min(remaining, 0.01))
                if self._start_error:
                    raise RuntimeError(str(self._start_error)) from self._start_error

            def stop(self) -> None:
                self._stop_requested = True
                self._disconnect_event.set()
                if self._client is None and self._thread and self._thread.is_alive():
                    deadline = time.monotonic() + 0.5
                    while self._client is None and not self._finished.is_set():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._finished.wait(timeout=min(remaining, 0.01))
                if self._loop is None:
                    if self._thread:
                        self._thread.join(timeout=5)
                        self._thread = None
                    return
                loop_running = self._loop.is_running()

                async def _drain_task(task: Optional[asyncio.Task], timeout: float) -> None:
                    if task is None or task.done():
                        return
                    try:
                        await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
                    except asyncio.TimeoutError:
                        task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await task

                if loop_running and self._client is not None:
                    with contextlib.suppress(Exception):
                        future = asyncio.run_coroutine_threadsafe(
                            self._client._disconnect(),
                            self._loop,
                        )
                        future.result(timeout=5)
                if loop_running:
                    with contextlib.suppress(Exception):
                        future = asyncio.run_coroutine_threadsafe(
                            _drain_task(self._receive_task, timeout=1.0),
                            self._loop,
                        )
                        future.result(timeout=2)
                if loop_running:
                    with contextlib.suppress(Exception):
                        future = asyncio.run_coroutine_threadsafe(
                            _drain_task(self._ping_task, timeout=1.0),
                            self._loop,
                        )
                        future.result(timeout=2)
                with contextlib.suppress(Exception):
                    self._loop.call_soon_threadsafe(self._loop.stop)
                if self._thread:
                    self._thread.join(timeout=5)
                self._thread = None
                self._loop = None
                self._client = None
                self._receive_task = None
                self._ping_task = None

            @property
            def start_error(self) -> Optional[BaseException]:
                return self._start_error

            @property
            def disconnected_error(self) -> Optional[BaseException]:
                return self._disconnect_error

            async def wait_disconnected(self) -> Optional[BaseException]:
                await asyncio.to_thread(self._disconnect_event.wait)
                return self._disconnect_error

        return _CompatWSClient()


def _list_enabled_accounts(config: dict) -> list[dict]:
    """Return enabled, credentialed Feishu account configs for WebSocket mode."""
    accounts = list_account_configs(
        config,
        webhook_only=False,
        require_credentials=True,
    )
    result: list[dict] = []
    for account in accounts:
        if account.get("connectionMode", "websocket") != "websocket":
            continue
        result.append(account)
    return result


async def start_websocket(
    config: dict,
    on_message: Callable[[InboundMessage], Awaitable[None]],
    abort_event: Optional[asyncio.Event] = None,
    on_account_state: Optional[Callable[[str, str, Optional[str]], None]] = None,
) -> None:
    """Start Feishu WebSocket long-connections for all configured accounts.

    With several accounts a failed one is retried here, unseen by the gateway:
    ``on_account_state(account_id, state, error)`` reports it as ``"failed"``,
    ``"retrying"`` and ``"connected"``.
    """
    accounts = _list_enabled_accounts(config)
    if not accounts:
        raise RuntimeError("No enabled Feishu accounts found in config")

    if len(accounts) == 1:
        await _start_single_websocket(accounts[0], on_message, abort_event)
        return

    reconnect_delay_s = float(config.get("websocketReconnectDelaySeconds", _WS_ACCOUNT_RECONNECT_DELAY_S))
    reconnect_max_delay_s = float(
        config.get("websocketReconnectMaxDelaySeconds", _WS_ACCOUNT_RECONNECT_MAX_DELAY_S)
    )

    async def _wait_before_restart(delay_s: float) -> None:
        if delay_s <= 0:
            await asyncio.sleep(0)
            return
        if abort_event is None:
            await asyncio.sleep(delay_s)
            return
        try:
            await asyncio.wait_for(abort_event.wait(), timeout=delay_s)
        except asyncio.TimeoutError:
            return

    async def _run_account(account: dict) -> None:
        account_id = account["_account_id"]
        attempt = 0

        def _report(state: str, error: Optional[str] = None) -> None:
            if on_account_state is not None:
                on_account_state(account_id, state, error)

        observe = {} if on_account_state is None else {"on_connected": lambda: _report("connected")}
        while not (abort_event and abort_event.is_set()):
            if attempt:
                _report("retrying")
            try:
                await _start_single_websocket(account, on_message, abort_event, **observe)
                if abort_event and abort_event.is_set():
                    return
                raise RuntimeError("Feishu websocket account stopped")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                attempt += 1
                delay_s = min(
                    reconnect_delay_s * (2 ** min(attempt - 1, 5)),
                    reconnect_max_delay_s,
                )
                error = str(exc)
                if exc.__cause__ is not None and str(exc.__cause__) not in error:
                    error = f"{error}: {exc.__cause__}"
                log.error("feishu.ws.account_failed", {
                    "account_id": account_id,
                    "attempt": attempt,
                    "error": error,
                })
                _report("failed", error)
                log.info("feishu.ws.account_restart_scheduled", {
                    "account_id": account_id,
                    "delay_s": delay_s,
                })
                await _wait_before_restart(delay_s)

    tasks = [
        asyncio.create_task(
            _run_account(acc),
            name=f"feishu-ws-{acc['_account_id']}",
        )
        for acc in accounts
    ]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _start_single_websocket(
    config: dict,
    on_message: Callable[[InboundMessage], Awaitable[None]],
    abort_event: Optional[asyncio.Event] = None,
    on_connected: Optional[Callable[[], None]] = None,
) -> None:
    """Start a single Feishu WebSocket long-connection for one account."""
    try:
        importlib.import_module("lark_oapi")
    except ImportError:
        log.error("feishu.ws.sdk_missing", {
            "hint": "pip install lark-oapi to use WebSocket mode",
        })
        raise RuntimeError(
            "lark-oapi package not installed. "
            "Run `pip install lark-oapi` to enable Feishu WebSocket mode."
        )

    app_id = config.get("appId", "")
    app_secret = config.get("appSecret", "")
    account_id = config.get("_account_id", "default")
    debounce_ms = int(config.get("inboundDebounceMs", 800))
    dedup_enabled = bool(config.get("dedupEnabled", False))
    dedup_ttl = int(config.get("dedupTtlSeconds", 86400))

    # ── Pre-fetch bot identity: get bot open_id for accurate @mention detection ──
    from flocks.channel.builtin.feishu.identity import get_bot_identity
    bot_open_id, bot_name = await get_bot_identity(config, account_id)
    if bot_open_id:
        log.info("feishu.ws.bot_identity", {
            "account_id": account_id,
            "bot_open_id": bot_open_id,
            "bot_name": bot_name,
        })
    else:
        log.warning("feishu.ws.bot_identity_unknown", {
            "account_id": account_id,
            "hint": "Unable to resolve bot open_id; @mention detection may be inaccurate",
        })

    # ── Persistent dedup warmup ─────────────────────────────────────────────
    from flocks.channel.builtin.feishu.dedup import get_dedup
    dedup = await get_dedup(account_id, ttl_seconds=dedup_ttl)
    if dedup_enabled:
        warmup_count = await dedup.warmup()
        if warmup_count > 0:
            log.info("feishu.ws.dedup_warmup", {
                "account_id": account_id, "loaded": warmup_count,
            })
    else:
        log.debug("feishu.ws.dedup_disabled", {"account_id": account_id})

    # ── Per-chat serial queue: LRU cap prevents memory leaks ─────────────────
    from collections import OrderedDict
    _chat_locks: OrderedDict[str, asyncio.Lock] = OrderedDict()

    def _get_chat_lock(chat_id: str) -> asyncio.Lock:
        if chat_id in _chat_locks:
            _chat_locks.move_to_end(chat_id)
            return _chat_locks[chat_id]
        lock = asyncio.Lock()
        _chat_locks[chat_id] = lock
        # LRU eviction: remove oldest unlocked entry when over the limit
        while len(_chat_locks) > _CHAT_LOCKS_MAX:
            oldest_key = next(iter(_chat_locks))
            oldest_lock = _chat_locks[oldest_key]
            if not oldest_lock.locked():
                del _chat_locks[oldest_key]
            else:
                # Oldest entry is still locked; move to end and keep it
                _chat_locks.move_to_end(oldest_key)
                break
        return lock

    # ── Write suppressed_ids back to dedup ────────────────────────────────
    async def _record_suppressed(ids: list[str]) -> None:
        if not dedup_enabled:
            return
        for mid in ids:
            await dedup.is_duplicate(mid)   # is_duplicate records the ID; duplicate hits return True harmlessly

    # ── Inbound debouncer ──────────────────────────────────────────────────
    from flocks.channel.builtin.feishu.debounce import get_debouncer
    debouncer = get_debouncer(
        account_id=account_id,
        debounce_ms=debounce_ms,
        on_flush=on_message,
        on_suppressed_ids=_record_suppressed,
    )

    running_loop = asyncio.get_running_loop()

    def _on_future_done(future: Any) -> None:
        if future.cancelled():
            return
        exc = future.exception()
        if exc:
            log.error("feishu.ws.dispatch_error", {
                "account_id": account_id,
                "error": f"{type(exc).__name__}: {exc}",
            })

    async def _dispatch(data: dict) -> None:
        """Parse the event and process it through dedup → debounce → on_message pipeline."""
        event_type = (data.get("header") or {}).get("event_type", "")

        # Explicitly ignore message-read receipts to avoid spurious unregistered-event warnings
        if event_type == "im.message.message_read_v1":
            return

        # ── Bot join / leave group events ──────────────────────────────────
        if event_type == "im.chat.member.bot.added_v1":
            chat_id = (data.get("event") or {}).get("chat_id", "")
            log.info("feishu.bot.added_to_chat", {
                "account_id": account_id, "chat_id": chat_id,
            })
            return

        if event_type == "im.chat.member.bot.deleted_v1":
            chat_id = (data.get("event") or {}).get("chat_id", "")
            log.info("feishu.bot.removed_from_chat", {
                "account_id": account_id, "chat_id": chat_id,
            })
            return

        # ── Card button click event ─────────────────────────────────────────
        if event_type == "card.action.trigger":
            msg = _parse_card_action_event(data, config)
            if msg:
                if dedup_enabled and await dedup.is_duplicate(msg.message_id):
                    log.debug("feishu.ws.synthetic_dedup_skip", {
                        "account_id": account_id,
                        "message_id": msg.message_id,
                    })
                    return
                await on_message(msg)
            return

        # ── Regular message ─────────────────────────────────────────────────
        if event_type == "im.message.receive_v1":
            msg = _parse_event(data, config, bot_open_id=bot_open_id)
            if msg is None:
                return

            # Persistent dedup
            if dedup_enabled and await dedup.is_duplicate(msg.message_id):
                log.debug("feishu.ws.dedup_skip", {
                    "account_id": account_id,
                    "message_id": msg.message_id,
                })
                return

            # Process same chat/session serially to prevent concurrent reordering
            chat_lock = _get_chat_lock(msg.chat_id)
            async with chat_lock:
                await debouncer.enqueue(msg)

        # ── Emoji Reaction ──────────────────────────────────────────────────
        elif event_type == "im.message.reaction.created_v1":
            reaction_policy = config.get("reactionNotifications", "off")
            if reaction_policy == "off":
                return
            msg = await _parse_reaction_event(data, config)
            if msg:
                if dedup_enabled and await dedup.is_duplicate(msg.message_id):
                    log.debug("feishu.ws.synthetic_dedup_skip", {
                        "account_id": account_id,
                        "message_id": msg.message_id,
                    })
                    return
                await on_message(msg)

    def _event_handler(data: dict) -> None:
        try:
            future = asyncio.run_coroutine_threadsafe(
                _dispatch(data), running_loop,
            )
            future.add_done_callback(_on_future_done)
        except Exception as e:
            log.error("feishu.ws.parse_error", {
                "account_id": account_id, "error": str(e),
            })

    ws_client = _build_ws_client(
        app_id=app_id,
        app_secret=app_secret,
        event_handler=_event_handler,
        domain=_resolve_ws_domain(config),
        on_connected=(
            None if on_connected is None
            else lambda: running_loop.call_soon_threadsafe(on_connected)
        ),
    )

    log.info("feishu.ws.starting", {"app_id": app_id, "account_id": account_id})
    ws_client.start()

    # Launch background dedup flush task (only when dedup is enabled)
    flush_task = (
        await dedup.start_background_flush()
        if dedup_enabled
        else asyncio.create_task(asyncio.sleep(0))
    )
    disconnect_waiter: asyncio.Task | None = None
    abort_waiter: asyncio.Task | None = None

    try:
        wait_disconnected = getattr(ws_client, "wait_disconnected", None)
        if callable(wait_disconnected):
            disconnect_waiter = asyncio.create_task(
                wait_disconnected(),
                name=f"feishu-ws-disconnect-{account_id}",
            )
        if abort_event:
            abort_waiter = asyncio.create_task(
                abort_event.wait(),
                name=f"feishu-ws-abort-{account_id}",
            )
        else:
            abort_waiter = asyncio.create_task(
                asyncio.Event().wait(),
                name=f"feishu-ws-abort-{account_id}",
            )

        waiters = {abort_waiter}
        if disconnect_waiter is not None:
            waiters.add(disconnect_waiter)

        done, pending = await asyncio.wait(
            waiters,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        if disconnect_waiter is not None and disconnect_waiter in done:
            disconnect_error = disconnect_waiter.result()
            if disconnect_error is None:
                disconnect_error = getattr(ws_client, "start_error", None)
            if disconnect_error is None:
                disconnect_error = RuntimeError("Feishu websocket disconnected")
            raise RuntimeError(
                f"Feishu websocket disconnected for account '{account_id}'"
            ) from disconnect_error
    finally:
        flush_task.cancel()
        await asyncio.gather(flush_task, return_exceptions=True)
        if dedup_enabled:
            await dedup.flush()   # final flush before exit
        ws_client.stop()
        start_error = getattr(ws_client, "start_error", None)
        log.info("feishu.ws.stopped", {"app_id": app_id, "account_id": account_id})
        if start_error:
            raise RuntimeError(str(start_error)) from start_error


# ---------------------------------------------------------------------------
# Message parsing
# ---------------------------------------------------------------------------

def _parse_event(
    data: dict,
    config: dict,
    bot_open_id: Optional[str] = None,
) -> Optional[InboundMessage]:
    """Convert a raw Feishu im.message.receive_v1 event to InboundMessage."""
    header = data.get("header", {})
    event = data.get("event", {})
    event_type = header.get("event_type", "")

    if event_type != "im.message.receive_v1":
        return None

    msg_data = event.get("message", {})
    sender = event.get("sender", {}).get("sender_id", {})

    msg_type = msg_data.get("message_type", "")
    try:
        content = json.loads(msg_data.get("content", "{}"))
    except json.JSONDecodeError:
        content = {}

    text, media_url = _extract_content(msg_type, content, msg_data)

    if not text and not media_url:
        log.warning("feishu.event.empty_content", {
            "type": msg_type,
            "message_id": msg_data.get("message_id", ""),
            "hint": "nothing readable in the message; it is not dispatched",
        })
        return None

    chat_id = msg_data.get("chat_id", "")
    chat_type_raw = msg_data.get("chat_type", "")
    chat_type = ChatType.GROUP if chat_type_raw == "group" else ChatType.DIRECT

    mentions = msg_data.get("mentions", [])

    # ── Precise @mention detection: only treat as mentioned if the Bot itself is @-ed ──
    if bot_open_id:
        # Check @_all mention
        raw_content_str = msg_data.get("content", "")
        at_all = "@_all" in raw_content_str
        mentioned = at_all or any(
            (m.get("id") or {}).get("open_id") == bot_open_id
            for m in mentions
        )
    else:
        # bot_open_id unknown: fall back to conservative strategy — any mention counts
        mentioned = bool(mentions)

    if msg_type == "post":
        # A post names its mentions in elements of their own; what its text
        # or code says stays as written.
        mention_text = _extract_post_text(content, skip_mentions={
            ref for m in mentions for ref in (m.get("key"), *(m.get("id") or {}).values()) if ref
        }).strip()
    else:
        mention_text = text
        for m in mentions:
            mention_key = m.get("key", "")
            if mention_key:
                mention_text = _strip_mention_key(mention_text, mention_key)

    sender_id = sender.get("open_id", "")
    # Some mobile messages may only have user_id, not open_id
    if not sender_id:
        sender_id = sender.get("user_id", "") or sender.get("union_id", "")

    # Apply group-level access policy
    if not _check_group_policy(config, chat_type, mentioned, sender_id, chat_id):
        return None

    return InboundMessage(
        channel_id="feishu",
        account_id=config.get("_account_id", "default"),
        message_id=msg_data.get("message_id", ""),
        sender_id=sender_id,
        sender_name=None,   # requires contact API lookup; see sender_name module
        chat_id=chat_id,
        chat_type=chat_type,
        text=text,
        media_url=media_url,
        mentioned=mentioned,
        mention_text=mention_text,
        thread_id=msg_data.get("root_id") or None,
        reply_to_id=msg_data.get("parent_id") or None,
        raw=data,
    )


def _strip_mention_key(text: str, mention_key: str) -> str:
    """Remove a Feishu mention key without touching emails or identifiers."""
    pattern = re.compile(
        rf"(?<!{_MENTION_KEY_EDGE_RE}){re.escape(mention_key)}"
        rf"(?!{_MENTION_KEY_EDGE_RE})"
    )
    return pattern.sub("", text).strip()


# ---------------------------------------------------------------------------
# Card button click event parsing
# ---------------------------------------------------------------------------

def _parse_card_action_event(
    data: dict,
    config: dict,
) -> Optional[InboundMessage]:
    """Convert a card.action.trigger button-click event to a synthetic InboundMessage.

    Extracts the text or command field from action.value as message text,
    constructing a synthetic message to dispatch to the Agent for card interaction.
    """
    event = data.get("event") or data
    operator = event.get("operator") or {}
    action = event.get("action") or {}
    context = event.get("context") or {}
    token = event.get("token", "")

    sender_open_id = operator.get("open_id", "")
    sender_user_id = operator.get("user_id", "")
    sender_id = sender_open_id or sender_user_id
    if not sender_id:
        return None

    chat_id = context.get("chat_id", "") or operator.get("open_id", "")
    has_group_chat = bool(context.get("chat_id", "").strip())
    chat_type = ChatType.GROUP if has_group_chat else ChatType.DIRECT

    # Extract text content from action.value
    action_value = action.get("value") or {}
    if isinstance(action_value, dict):
        content = (
            action_value.get("text")
            or action_value.get("command")
            or json.dumps(action_value, ensure_ascii=False)
        )
    else:
        content = str(action_value)

    if not content:
        return None

    account_id = config.get("_account_id", "default")
    # Synthetic unique message_id with card-action prefix to distinguish from regular messages
    stable_token = token or "unknown"
    action_fingerprint = hashlib.sha256(
        json.dumps(action_value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    synthetic_id = (
        f"card-action:{account_id}:{stable_token}:{sender_id}:{chat_id}:{action_fingerprint}"
    )

    log.debug("feishu.card_action.synthetic", {
        "account_id": account_id,
        "sender_id": sender_id,
        "chat_id": chat_id,
        "content": content[:100],
    })

    return InboundMessage(
        channel_id="feishu",
        account_id=account_id,
        message_id=synthetic_id,
        sender_id=sender_id,
        sender_name=None,
        chat_id=chat_id,
        chat_type=chat_type,
        text=content,
        media_url=None,
        mentioned=True,  # card click is treated as a direct trigger, equivalent to @Bot
        mention_text=content,
        thread_id=None,
        raw=data,
    )

async def _parse_reaction_event(
    data: dict,
    config: dict,
) -> Optional[InboundMessage]:
    """Convert an Emoji Reaction event to a synthetic InboundMessage.

    reactionNotifications policy:
    - "off"   → ignored (filtered before calling this)
    - "own"   → only respond to reactions on the Bot's own messages (requires message ownership lookup)
    - "all"   → respond to all reactions
    """
    event = data.get("event", {}) or data  # handle SDK version differences
    message_id = event.get("message_id", "")
    emoji = (event.get("reaction_type") or {}).get("emoji_type", "")
    user_id_info = event.get("user_id") or {}
    sender_id = (
        user_id_info.get("open_id", "")
        or user_id_info.get("user_id", "")
        or user_id_info.get("union_id", "")
    )
    chat_id = event.get("chat_id", "")
    chat_type_raw = event.get("chat_type", "p2p")
    account_id = config.get("_account_id", "default")

    if not message_id or not emoji or not sender_id:
        return None

    # Filter system internal emoji
    if emoji == "Typing":
        return None

    # Filter reactions from the Bot itself (operator_type == "app")
    operator_type = event.get("operator_type", "")
    if operator_type == "app":
        return None

    policy = config.get("reactionNotifications", "off")

    if policy == "own":
        # Query message ownership to confirm the Bot sent it
        is_bot_msg = await _is_bot_message(message_id, config)
        if not is_bot_msg:
            log.debug("feishu.reaction.skip_not_bot_msg", {
                "message_id": message_id, "emoji": emoji,
            })
            return None

    chat_type = ChatType.GROUP if chat_type_raw == "group" else ChatType.DIRECT
    synthetic_id = f"synthetic:reaction:{account_id}:{message_id}:{emoji}:{sender_id}"
    synthetic_text = f"[reacted with {emoji} to message {message_id}]"

    log.debug("feishu.reaction.synthetic", {
        "account_id": account_id,
        "emoji": emoji,
        "sender_id": sender_id,
        "chat_id": chat_id,
    })

    return InboundMessage(
        channel_id="feishu",
        account_id=account_id,
        message_id=synthetic_id,
        sender_id=sender_id,
        chat_id=chat_id or f"p2p:{sender_id}",
        chat_type=chat_type,
        text=synthetic_text,
        mention_text=synthetic_text,
        mentioned=False,
        raw=data,
    )


async def _is_bot_message(message_id: str, config: dict) -> bool:
    """Check whether a message was sent by the Bot (sender_type == app). Returns False on timeout."""
    try:
        from flocks.channel.builtin.feishu.client import api_request_for_account
        account_id = config.get("_account_id", "default")
        data = await asyncio.wait_for(
            api_request_for_account(
                "GET", f"/im/v1/messages/{message_id}",
                config=config,
                account_id=account_id,
            ),
            timeout=1.5,
        )
        # API returns two structures: data.items[0] or data (single message)
        items = (data.get("data") or {}).get("items") or []
        if items:
            raw_item = items[0]
        else:
            raw_item = data.get("data") or {}
        sender_type = (raw_item.get("sender") or {}).get("sender_type", "")
        return sender_type == "app"
    except Exception as e:
        log.debug("feishu.reaction.msg_lookup_failed", {
            "message_id": message_id, "error": str(e),
        })
    return False


# ---------------------------------------------------------------------------
# Group policy (with per-chat fine-grained groups config)
# ---------------------------------------------------------------------------

def _post_body(content: dict) -> dict:
    """Return the ``{"title", "content"}`` part of a post message.

    A received post is that object itself; only a post being sent wraps it in
    a locale (zh_cn > en_us > first available).
    """
    if isinstance(content.get("content"), list):
        return content
    for val in (content.get("zh_cn"), content.get("en_us"), *content.values()):
        if isinstance(val, dict):
            return val
    return {}


def _extract_post_first_image_key(content: dict) -> Optional[str]:
    """Extract the first embedded image_key from a post rich-text message."""
    for paragraph in _post_body(content).get("content") or []:
        for element in paragraph:
            tag = element.get("tag", "")
            if tag == "img":
                image_key = element.get("image_key", "") or element.get("file_key", "")
                if image_key:
                    return image_key
    return None


def _resolve_effective_config(config: dict, chat_id: str) -> dict:
    """Merge top-level config with per-chat overrides; priority: groups.<id> > groups.* > top-level."""
    merged = {**config, **merge_group_overrides(config.get("groups"), chat_id)}
    merged.pop("groups", None)
    return merged


def _check_group_policy(
    config: dict,
    chat_type: ChatType,
    mentioned: bool,
    sender_id: str,
    chat_id: str,
) -> bool:
    """Apply group-level access policy from config.

    Config fields (all optional):
    - ``groupPolicy``: ``"open"`` | ``"allowlist"`` | ``"disabled"``  (default: ``"open"``)
    - ``groupAllowFrom``: list of allowed chat_ids (used when policy=allowlist)
    - ``requireMention``: bool — whether @mention is required in groups (default: True)
    - ``groups.<chat_id>.enabled``: bool — whether this group is enabled (default True)
    - ``groups.<chat_id>.requireMention``: overrides global requireMention
    - ``groups.<chat_id>.allowFrom``: per-group user allowlist

    DMs are never filtered here (handled by InboundDispatcher).
    """
    if chat_type == ChatType.DIRECT:
        return True

    # Merge per-chat config
    eff = _resolve_effective_config(config, chat_id)

    # Whether this group is explicitly disabled
    if eff.get("enabled") is False:
        log.debug("feishu.group.disabled_specific", {"chat_id": chat_id})
        return False

    group_policy = eff.get("groupPolicy", "open")

    if group_policy == "disabled":
        log.debug("feishu.group.disabled", {"chat_id": chat_id})
        return False

    if group_policy == "allowlist":
        allow_from: list = eff.get("groupAllowFrom") or []
        if not allow_from:
            log.debug("feishu.group.allowlist_empty", {"chat_id": chat_id})
            return False
        if chat_id not in allow_from:
            log.debug("feishu.group.chat_not_in_allowlist", {
                "chat_id": chat_id,
            })
            return False

    # Per-chat user allowlist (groups.<chat_id>.allowFrom)
    sender_allow = eff.get("allowFrom") or []
    if sender_allow and sender_id not in sender_allow:
        log.debug("feishu.group.sender_not_in_allowlist", {
            "sender_id": sender_id, "chat_id": chat_id,
        })
        return False

    # requireMention: per-chat config takes precedence
    require_mention = eff.get("requireMention", True)
    if require_mention and not mentioned:
        log.debug("feishu.group.mention_required", {"chat_id": chat_id})
        return False

    return True


# ---------------------------------------------------------------------------
# Content extraction
# ---------------------------------------------------------------------------

def _extract_interactive_text(content: dict) -> str:
    """Extract readable text from an interactive card (schema 2.0 elements)."""
    elements = content.get("elements") or (content.get("body") or {}).get("elements") or []
    texts: list[str] = []
    for elem in elements:
        if not isinstance(elem, dict):
            continue
        tag = elem.get("tag", "")
        if tag == "markdown" and isinstance(elem.get("content"), str):
            texts.append(elem["content"])
        elif tag == "div":
            inner = elem.get("text") or {}
            if isinstance(inner, dict) and isinstance(inner.get("content"), str):
                texts.append(inner["content"])
    return "\n".join(texts).strip() or "[Card message]"


def _extract_content(
    msg_type: str,
    content: dict,
    msg_data: Optional[dict] = None,
) -> tuple[str, Optional[str]]:
    """Extract text and optional media_url from a Feishu message content dict."""
    if msg_type == "text":
        return content.get("text", ""), None

    if msg_type == "image":
        image_key = content.get("image_key", "")
        return "", f"lark://image/{image_key}" if image_key else None

    if msg_type == "file":
        file_key = content.get("file_key", "")
        file_name = content.get("file_name", "file")
        return f"[File: {file_name}]", f"lark://file/{file_key}" if file_key else None

    if msg_type == "audio":
        file_key = content.get("file_key", "")
        duration = content.get("duration", "")
        label = f"[Voice message{': ' + str(duration) + 'ms' if duration else ''}]"
        return label, f"lark://file/{file_key}" if file_key else None

    if msg_type == "media":
        file_key = content.get("file_key", "")
        file_name = content.get("file_name", "video")
        return f"[Video: {file_name}]", f"lark://file/{file_key}" if file_key else None

    if msg_type == "sticker":
        file_key = content.get("file_key", "")
        return "[Sticker]", f"lark://file/{file_key}" if file_key else None

    if msg_type == "post":
        text = _extract_post_text(content)
        # Extract the first embedded image key from the post rich-text, for media module processing
        first_image_key = _extract_post_first_image_key(content)
        media = f"lark://image/{first_image_key}" if first_image_key else None
        return text, media

    if msg_type == "interactive":
        card_text = _extract_interactive_text(content)
        return card_text, None

    if msg_type == "share_chat":
        # Forwarded group card
        body = content.get("body") or content.get("summary") or ""
        if isinstance(body, str) and body.strip():
            return f"[Shared group chat: {body.strip()}]", None
        share_chat_id = content.get("share_chat_id", "")
        return f"[Shared group chat: {share_chat_id}]" if share_chat_id else "[Shared group chat]", None

    if msg_type == "merge_forward":
        # Merged-forward message: sub-messages require API fetch to expand.
        # Return placeholder text + message ID; dispatcher layer expands asynchronously (see _expand_merge_forward)
        msg_id = (msg_data or {}).get("message_id", "")
        placeholder = f"__merge_forward_expand__{msg_id}" if msg_id else "[Merged forward message]"
        return placeholder, None

    log.debug("feishu.event.unsupported_type", {"type": msg_type})
    return "", None


def _extract_post_text(content: dict, skip_mentions: Collection[str] = ()) -> str:
    """Flatten a Feishu *post* (rich-text) message into plain text.

    *skip_mentions*: the keys or user ids of mentions to leave out.
    """
    lines: list[str] = []
    body = _post_body(content)

    title = body.get("title", "")
    if title:
        lines.append(title)
    for paragraph in body.get("content") or []:
        parts: list[str] = []
        for element in paragraph:
            tag = element.get("tag", "")
            if tag in ("text", "md"):
                parts.append(element.get("text", ""))
            elif tag == "a":
                parts.append(element.get("text", element.get("href", "")))
            elif tag == "at":
                if element.get("user_id") not in skip_mentions:
                    parts.append(f"@{element.get('user_name', element.get('user_id', ''))}")
            elif tag in ("img", "media"):
                # Embedded image/media in post: use placeholder
                parts.append("[image]" if tag == "img" else "[media]")
            elif tag == "code_block":
                language = str(element.get("language") or "").lower()
                parts.append(f"```{language}\n{element.get('text', '')}\n```")
            elif tag == "emotion":
                parts.append(f"[{element.get('emoji_type', 'emoji')}]")
        if parts:
            lines.append("".join(parts))
    return "\n".join(lines)
