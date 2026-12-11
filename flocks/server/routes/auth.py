"""
Local account authentication routes.
"""

from __future__ import annotations

import ipaddress
import os
import threading
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from flocks.auth.context import LoginContext, reset_current_login_context, set_current_login_context
from flocks.auth.errors import LoginLocked, SessionLimitReached
from flocks.server.client_address import request_client_ip
from flocks.auth.service import AuthService, TEMP_PASSWORD_TTL_HOURS
from flocks.console.login import ConsoleLoginService
from flocks.utils.log import Log
from flocks.server.auth import (
    clear_session_cookie,
    is_local_request,
    require_admin,
    require_user,
    set_session_cookie,
    should_use_secure_cookie,
)

router = APIRouter()
log = Log.create(service="server.routes.auth")

_LOGIN_FAILURE_WINDOW_SECONDS = 5 * 60
_LOGIN_LOCKOUT_SECONDS = 15 * 60
_LOGIN_MAX_FAILURES_PER_USER_AND_IP = 5
_LOGIN_MAX_FAILURES_PER_IP = 20
_LOGIN_PRUNE_INTERVAL_SECONDS = 60
_LOGIN_MAX_TRACKED_BUCKETS = 2048


class _LoginRateLimiter:
    """In-process failed-login limiter for local account authentication."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._failures: dict[tuple[str, str], list[float]] = {}
        self._locked_until: dict[tuple[str, str], float] = {}
        self._last_pruned_at = 0.0

    def check(self, *, username: str, ip: str | None) -> int | None:
        """Return retry-after seconds when the login attempt is currently blocked."""
        now = time.monotonic()
        with self._lock:
            retry_after = self._retry_after(("user_ip", self._user_ip_key(username, ip)), now)
            if retry_after is not None:
                return retry_after
            return self._retry_after(("ip", self._ip_key(ip)), now)

    def record_failure(self, *, username: str, ip: str | None) -> int | None:
        """Record a failed login attempt and return retry-after when it locks out."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            user_key = ("user_ip", self._user_ip_key(username, ip))
            ip_key = ("ip", self._ip_key(ip))
            user_retry = self._record_failure(
                user_key,
                limit=_LOGIN_MAX_FAILURES_PER_USER_AND_IP,
                now=now,
            )
            ip_retry = self._record_failure(
                ip_key,
                limit=_LOGIN_MAX_FAILURES_PER_IP,
                now=now,
            )
            self._enforce_capacity(now, preserve={user_key, ip_key})
            if user_retry is not None and ip_retry is not None:
                return max(user_retry, ip_retry)
            return user_retry if user_retry is not None else ip_retry

    def record_success(self, *, username: str, ip: str | None) -> None:
        """Clear the exact user/IP failure bucket after a successful login."""
        with self._lock:
            key = ("user_ip", self._user_ip_key(username, ip))
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)

    def reset(self) -> None:
        """Clear limiter state for tests and process lifecycle resets."""
        with self._lock:
            self._failures.clear()
            self._locked_until.clear()
            self._last_pruned_at = 0.0

    def _retry_after(self, key: tuple[str, str], now: float) -> int | None:
        locked_until = self._locked_until.get(key)
        if locked_until is None:
            return None
        if locked_until <= now:
            self._locked_until.pop(key, None)
            self._failures.pop(key, None)
            return None
        return max(1, int(locked_until - now))

    def _record_failure(self, key: tuple[str, str], *, limit: int, now: float) -> int | None:
        if retry_after := self._retry_after(key, now):
            return retry_after
        cutoff = now - _LOGIN_FAILURE_WINDOW_SECONDS
        failures = [timestamp for timestamp in self._failures.get(key, []) if timestamp >= cutoff]
        failures.append(now)
        self._failures[key] = failures
        if len(failures) <= limit:
            return None
        locked_until = now + _LOGIN_LOCKOUT_SECONDS
        self._locked_until[key] = locked_until
        return _LOGIN_LOCKOUT_SECONDS

    def _prune(self, now: float, *, force: bool = False) -> None:
        if not force and (
            now - self._last_pruned_at < _LOGIN_PRUNE_INTERVAL_SECONDS
            and self._tracked_bucket_count() <= _LOGIN_MAX_TRACKED_BUCKETS
        ):
            return
        cutoff = now - _LOGIN_FAILURE_WINDOW_SECONDS
        for key, locked_until in list(self._locked_until.items()):
            if locked_until <= now:
                self._locked_until.pop(key, None)
        for key, failures in list(self._failures.items()):
            if self._locked_until.get(key, 0) > now:
                continue
            active_failures = [timestamp for timestamp in failures if timestamp >= cutoff]
            if active_failures:
                self._failures[key] = active_failures
            else:
                self._failures.pop(key, None)
        self._last_pruned_at = now

    def _enforce_capacity(self, now: float, *, preserve: set[tuple[str, str]]) -> None:
        if self._tracked_bucket_count() <= _LOGIN_MAX_TRACKED_BUCKETS:
            return
        self._prune(now, force=True)
        overflow = self._tracked_bucket_count() - _LOGIN_MAX_TRACKED_BUCKETS
        if overflow <= 0:
            return
        candidates = [
            (max(failures, default=0.0), key)
            for key, failures in self._failures.items()
            if key not in preserve and self._locked_until.get(key, 0) <= now
        ]
        candidates.sort()
        for _latest_failure, key in candidates[:overflow]:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)
        overflow = self._tracked_bucket_count() - _LOGIN_MAX_TRACKED_BUCKETS
        if overflow <= 0:
            return
        locked_candidates = [
            (locked_until, key)
            for key, locked_until in self._locked_until.items()
            if key not in preserve
        ]
        locked_candidates.sort()
        for _locked_until, key in locked_candidates[:overflow]:
            self._locked_until.pop(key, None)
            self._failures.pop(key, None)

    def _tracked_bucket_count(self) -> int:
        return len(set(self._failures) | set(self._locked_until))

    @staticmethod
    def _user_ip_key(username: str, ip: str | None) -> str:
        return f"{(username or '').strip().casefold()}@{ip or 'unknown'}"

    @staticmethod
    def _ip_key(ip: str | None) -> str:
        return ip or "unknown"


_login_rate_limiter = _LoginRateLimiter()


def _request_ip(request: Request) -> str | None:
    # Behind a trusted proxy (FLOCKS_TRUSTED_PROXIES), the forwarded client address.
    return request_client_ip(request)


def _raise_login_rate_limited(retry_after: int, message: str | None = None) -> None:
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=message or "登录失败次数过多，请稍后再试",
        headers={"Retry-After": str(retry_after)},
    )


def _backend_counts_attempts() -> bool:
    """Whether the account backend counts failed sign-ins itself (across machines, by its own policy).

    It then refuses with ``LoginLocked``; this process's limiter stands aside
    rather than lock by numbers the backend's policy does not use.
    """
    get_backend = getattr(AuthService, "get_backend", None)
    backend = get_backend() if callable(get_backend) else AuthService
    return bool(getattr(backend, "manages_login_attempts", False))


def _raise_session_limit(message: str, sessions_to_end: int = 1) -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={"code": SessionLimitReached.code, "message": message, "sessions_to_end": sessions_to_end},
    )


async def _emit_auth_audit(event_type: str, payload: dict) -> None:
    try:
        from flocks.audit import emit_audit_event

        await emit_audit_event(event_type, payload)
    except Exception:
        # Audit failures must not block auth flow.
        pass


_CONSOLE_UPSTREAM_ERROR = "console 登录服务调用失败，请稍后重试"


_CONSOLE_LOGIN_CALLBACK_PATH = "/flockspro-upgrade/callback"


def _console_return_url(request: Request, value: str) -> str:
    """The post-login target handed to the Console: a page of this site, as an absolute URL.

    The Console sends the browser back to an absolute URL, so a path is put on the origin this
    request came in on; a URL is taken only when it names that same host. Nothing that names
    another host goes through (open-redirect guard)."""
    host = request.url.netloc
    if "://" in value:
        try:
            target = urlsplit(value)
        except ValueError:  # e.g. an unclosed [ of an IPv6 host
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="跳转地址仅支持站内路径。") from None
        if target.scheme not in ("http", "https") or target.netloc.lower() != host.lower() or not target.path:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="跳转地址仅支持站内路径。")
        return urlunsplit((target.scheme, target.netloc, target.path, target.query, ""))
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="跳转地址仅支持站内路径。")
    scheme = "https" if should_use_secure_cookie(request) else request.url.scheme
    return f"{scheme}://{host}{value}"


class BootstrapStatusResponse(BaseModel):
    bootstrapped: bool
    # Whether this browser may create the first administrator: only one on this
    # machine may (bootstrap_admin). Others are told to use
    # `flocks admin generate-one-time-password` on the machine.
    setup_allowed: bool = True
    # For those others: where a browser on the machine reaches the service, when
    # loopback reaches it at all (_local_setup_url).
    local_url: str | None = None


class BootstrapAdminRequest(BaseModel):
    username: str = Field("admin", min_length=3, max_length=64)
    password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)
    #: The person agreed to end the account's oldest session (the account was at its session limit).
    replace_oldest_session: bool = False
    #: How many of the oldest sessions the person agreed to end (the number the 409 named; 0: one).
    #: As large as a backend may name (an account with many sessions when its limit was lowered).
    sessions_to_end: int = Field(0, ge=0, le=2**31 - 1)


class MeResponse(BaseModel):
    id: str
    username: str
    role: str
    status: str
    must_reset_password: bool
    #: Why the password must be changed first: temporary, first_login, expired
    #: (an account backend's word; None when it gives none).
    password_change_reason: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_login_at: str | None = None


def _to_me_response(user, signed_in=None) -> MeResponse:
    """The account; with ``signed_in`` (who the request's session signs in),
    what that session must do first as well: a password policy may ask a
    session to change the password where the account itself does not."""
    must_reset = bool(user.must_reset_password or getattr(signed_in, "must_reset_password", False))
    reason = getattr(signed_in, "password_change_reason", None) or getattr(user, "password_change_reason", None)
    return MeResponse(
        id=user.id,
        username=user.username,
        role=user.role,
        status=user.status,
        must_reset_password=must_reset,
        password_change_reason=reason if must_reset else None,
        created_at=getattr(user, "created_at", None),
        updated_at=getattr(user, "updated_at", None),
        last_login_at=getattr(user, "last_login_at", None),
    )


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class ResetOwnPasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)


class ResetOwnPasswordResponse(BaseModel):
    success: bool
    temporary_password: str | None = None
    must_reset_password: bool


class ConsoleLoginStartResponse(BaseModel):
    console_login_id: str
    passport_login_url: str


class ConsoleLoginFinishRequest(BaseModel):
    console_login_id: str = Field(..., min_length=1)
    state: str | None = None
    passport_uid: str | None = None


class ConsoleLoginFinishResponse(BaseModel):
    console_login_id: str
    logged_in: bool
    account_name: str | None = None
    updated_at: str | None = None


class ConsoleLoginSessionResponse(BaseModel):
    logged_in: bool
    console_login_id: str | None = None
    account_name: str | None = None
    updated_at: str | None = None


def _local_setup_url() -> str | None:
    """Where a browser on this machine reaches the service: loopback in the
    family it listens on (``::`` takes no IPv4), from what ``flocks serve`` was
    started with. None when loopback does not reach it (it listens on one
    interface's address) or the address is unknown."""
    port = os.environ.get("_FLOCKS_SERVER_PORT", "").strip()
    if not port.isdigit():
        return None
    host = os.environ.get("_FLOCKS_SERVER_HOST", "").strip().strip("[]")
    if host in {"0.0.0.0", "localhost"}:
        return f"http://127.0.0.1:{port}"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if address == ipaddress.ip_address("::"):
        return f"http://[::1]:{port}"
    if address.is_loopback:
        # Bound to one loopback address (127.0.0.2 too): that one.
        return f"http://{address}:{port}" if address.version == 4 else f"http://[{address}]:{port}"
    return None


def _remote_bootstrap_refused() -> str:
    local_url = _local_setup_url()
    browser = f"在这台机器的浏览器里打开 {local_url}，或者" if local_url else ""
    return (
        "为了安全，第一个管理员只能在运行 Flocks 的这台机器上创建："
        f"{browser}在这台机器上执行 flocks admin generate-one-time-password，"
        "再用 admin 和输出的一次性密码登录"
    )


async def _adopt_legacy_sessions(admin_user_id: str) -> None:
    """Sessions from before the first account go to the first administrator.

    The server does it at startup and the setup page right after creating the
    administrator; one created by ``flocks admin generate-one-time-password``
    while the server runs (no account at startup) gets them at its first
    sign-in. A marker makes it a no-op once done; it never stands in the way of
    signing in.
    """
    try:
        await AuthService.migrate_legacy_sessions_to_admin(admin_user_id)
    except Exception as exc:
        log.warn("auth.login.adopt_legacy_sessions_failed", {"error": str(exc)})


@router.get("/bootstrap-status", response_model=BootstrapStatusResponse, summary="获取本地账号初始化状态")
async def bootstrap_status(request: Request) -> BootstrapStatusResponse:
    status_obj = dict(await AuthService.get_bootstrap_status())
    bootstrapped = bool(status_obj.get("bootstrapped"))
    status_obj["setup_allowed"] = not bootstrapped and is_local_request(request)
    status_obj["local_url"] = None if bootstrapped or status_obj["setup_allowed"] else _local_setup_url()
    return BootstrapStatusResponse(**status_obj)


@router.post("/bootstrap-admin", response_model=MeResponse, summary="初始化管理员账号")
async def bootstrap_admin(payload: BootstrapAdminRequest, response: Response, request: Request) -> MeResponse:
    # The service listens on every interface by default: until an administrator
    # exists, whoever reaches the page first would become it.
    if not is_local_request(request):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_remote_bootstrap_refused())
    try:
        await AuthService.bootstrap_admin(payload.username, payload.password)
        user, session_id = await AuthService.login(
            payload.username,
            payload.password,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    set_session_cookie(response, session_id, secure=should_use_secure_cookie(request))
    return _to_me_response(user)


@router.post("/login", response_model=MeResponse, summary="登录本地账号")
async def login(payload: LoginRequest, response: Response, request: Request) -> MeResponse:
    ip = _request_ip(request)
    limited_here = not _backend_counts_attempts()
    if limited_here:
        retry_after = _login_rate_limiter.check(username=payload.username, ip=ip)
        if retry_after is not None:
            await _emit_auth_audit(
                "account.login_rate_limited",
                {
                    "username": payload.username,
                    "ip": ip,
                    "retry_after": retry_after,
                },
            )
            _raise_login_rate_limited(retry_after)

    try:
        # The context is the backend's to read during this call only (not the audit's after it).
        token = set_current_login_context(
            LoginContext(
                client_ip=ip,
                replace_oldest_session=payload.replace_oldest_session,
                sessions_to_end=payload.sessions_to_end,
            ),
        )
        try:
            user, session_id = await AuthService.login(
                payload.username,
                payload.password,
            )
        finally:
            reset_current_login_context(token)
    except LoginLocked as exc:
        await _emit_auth_audit(
            "account.login_rate_limited",
            {
                "username": payload.username,
                "ip": ip,
                "retry_after": exc.retry_after,
            },
        )
        _raise_login_rate_limited(exc.retry_after, str(exc))
    except SessionLimitReached as exc:
        await _emit_auth_audit(
            "account.login_failed",
            {
                "username": payload.username,
                "reason": exc.code,
                "ip": ip,
                "status": status.HTTP_409_CONFLICT,
            },
        )
        _raise_session_limit(str(exc), exc.sessions_to_end)
    except ValueError as exc:
        retry_after = _login_rate_limiter.record_failure(username=payload.username, ip=ip) if limited_here else None
        await _emit_auth_audit(
            "account.login_failed",
            {
                "username": payload.username,
                "reason": str(exc),
                "ip": ip,
            },
        )
        if retry_after is not None:
            _raise_login_rate_limited(retry_after)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if limited_here:
        _login_rate_limiter.record_success(username=payload.username, ip=ip)
    if user.role == "admin":
        await _adopt_legacy_sessions(user.id)
    set_session_cookie(response, session_id, secure=should_use_secure_cookie(request))
    await _emit_auth_audit(
        "account.login",
        {
            "actor_id": user.username,
            "actor_name": user.username,
            "user_id": user.id,
            "user_name": user.username,
            "username": user.username,
            "role": user.role,
            "session_id": session_id,
            "ip": ip,
        },
    )
    return _to_me_response(user)


@router.get("/console-login/start", response_model=ConsoleLoginStartResponse, summary="发起 console 云账号登录")
async def console_login_start(request: Request, return_to: str | None = None) -> ConsoleLoginStartResponse:
    require_admin(request)
    # The page that starts the sign-in says where to come back to; the Console only takes its
    # callback page otherwise.
    resolved_return_to = _console_return_url(request, return_to or _CONSOLE_LOGIN_CALLBACK_PATH)
    try:
        result = await ConsoleLoginService.start_console_login(return_to=resolved_return_to)
        return ConsoleLoginStartResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_CONSOLE_UPSTREAM_ERROR) from exc


@router.post("/activity", status_code=status.HTTP_204_NO_CONTENT, summary="记录会话在用")
async def record_activity(request: Request) -> Response:
    """The person did something on the page: an account backend with an idle
    timeout counts from here (not from requests a page sends by itself)."""
    require_user(request)
    session_id = (request.cookies.get("flocks_session") or "").strip()
    get_backend = getattr(AuthService, "get_backend", None)
    backend = get_backend() if callable(get_backend) else AuthService
    record = getattr(backend, "record_activity", None)
    if session_id and callable(record):
        try:
            await record(session_id)
        except Exception as exc:  # noqa: BLE001 - a missed beat is not the page's problem
            log.warn("auth.activity.failed", {"error": str(exc)})
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/logout", summary="退出登录")
async def logout(response: Response, request: Request) -> dict:
    user = require_user(request)
    session_id = request.cookies.get("flocks_session")
    if session_id:
        await AuthService.revoke_session(session_id)
    clear_session_cookie(response)
    await _emit_auth_audit(
        "account.logout",
        {
            "actor_id": user.username,
            "actor_name": user.username,
            "user_id": user.id,
            "user_name": user.username,
            "username": user.username,
            "role": user.role,
            "session_id": session_id,
            "ip": getattr(getattr(request, "client", None), "host", None),
        },
    )
    return {"success": True}


@router.get("/me", response_model=MeResponse, summary="获取当前登录用户")
async def me(request: Request) -> MeResponse:
    user = require_user(request)
    full_user = await AuthService.get_user_by_id(user.id)
    return _to_me_response(full_user or user, signed_in=user)


@router.post("/console-login/finish", response_model=ConsoleLoginFinishResponse, summary="完成 console 云账号登录 exchange")
async def console_login_finish(
    payload: ConsoleLoginFinishRequest,
    request: Request,
) -> ConsoleLoginFinishResponse:
    require_admin(request)
    try:
        result = await ConsoleLoginService.finish_console_login(
            console_login_id=payload.console_login_id,
            state=payload.state,
            passport_uid=payload.passport_uid,
        )
        try:
            await ConsoleLoginService.send_heartbeat()
            await ConsoleLoginService.sync_node_profile(force=True, source="login")
        except Exception:
            # Login success must not depend on best-effort telemetry delivery.
            pass
        account_name = result.get("user_display") or result.get("user_email") or result.get("passport_uid")
        return ConsoleLoginFinishResponse(
            console_login_id=payload.console_login_id,
            logged_in=True,
            account_name=account_name,
            updated_at=result.get("updated_at"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_CONSOLE_UPSTREAM_ERROR) from exc


@router.get("/console-login/session", response_model=ConsoleLoginSessionResponse, summary="查询本地 console 登录状态")
async def console_login_session(request: Request) -> ConsoleLoginSessionResponse:
    require_admin(request)
    session = await ConsoleLoginService.get_console_session()
    if not session:
        return ConsoleLoginSessionResponse(logged_in=False)
    account_name = session.get("user_display") or session.get("user_email") or session.get("passport_uid")
    if not account_name:
        # 严格二态：没有账号名时视为未登录
        return ConsoleLoginSessionResponse(logged_in=False)
    return ConsoleLoginSessionResponse(
        logged_in=True,
        console_login_id=session.get("console_login_id"),
        account_name=account_name,
        updated_at=session.get("updated_at"),
    )


class ConsoleConnectivityResponse(BaseModel):
    configured: bool
    online: bool
    console_host: str = ""
    checked_at: str


@router.get(
    "/console-login/connectivity",
    response_model=ConsoleConnectivityResponse,
    summary="这台机器现在连不连得上 Console：授权页据此给在线或离线的授权方式",
)
async def console_login_connectivity(request: Request, refresh: bool = False) -> ConsoleConnectivityResponse:
    require_admin(request)
    from flocks.console.connectivity import console_connectivity

    return ConsoleConnectivityResponse(**await console_connectivity(refresh=refresh))


@router.post("/console-login/logout", summary="退出 console 云账号登录")
async def console_login_logout(request: Request) -> dict:
    require_admin(request)
    await ConsoleLoginService.logout_console_session()
    return {"success": True}


class PasswordRulesResponse(BaseModel):
    """What a new password must be. Without an account backend that says
    more, the runtime's own rule: eight characters at least."""

    #: Within what a new password can be (ChangePasswordRequest takes 8 to 128):
    #: a backend's answer outside that falls back to the runtime's own rule.
    min_length: int = Field(8, ge=8, le=128)
    require_lower: bool = False
    require_digit: bool = False
    require_upper: bool = False
    require_special: bool = False


@router.get("/password-rules", response_model=PasswordRulesResponse, summary="新密码的要求")
async def password_rules(request: Request) -> PasswordRulesResponse:
    """For the forced-change page and the password forms (a session that must
    change its password may ask too)."""
    require_user(request)
    get_backend = getattr(AuthService, "get_backend", None)
    backend = get_backend() if callable(get_backend) else AuthService
    rules = getattr(backend, "password_rules", None)
    if not callable(rules):
        return PasswordRulesResponse()
    try:
        return PasswordRulesResponse(**(await rules()))
    except Exception as exc:  # noqa: BLE001 - the backend still checks every password it is given
        log.warn("auth.password_rules.failed", {"error": str(exc)})
        return PasswordRulesResponse()


@router.post("/change-password", summary="修改当前用户密码")
async def change_password(payload: ChangePasswordRequest, response: Response, request: Request) -> dict:
    user = require_user(request)
    try:
        await AuthService.change_password(
            user=user,
            current_password=payload.current_password,
            new_password=payload.new_password,
        )
        _, session_id = await AuthService.login(
            user.username,
            payload.new_password,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    set_session_cookie(response, session_id, secure=should_use_secure_cookie(request))
    return {"success": True}


async def require_current_password(request: Request, current_password: str) -> None:
    """Reauthenticate the acting local account, sharing limits across reset routes.

    Counted as a sign-in is: an account backend that counts failed sign-ins
    itself checks the password under its own lockout (the request's address
    in the login context) and refuses with ``LoginLocked``; this process's
    limiter then stands aside.
    """
    user = require_user(request)
    ip = _request_ip(request)
    limited_here = not _backend_counts_attempts()
    if limited_here:
        retry_after = _login_rate_limiter.check(username=user.username, ip=ip)
        if retry_after is not None:
            _raise_login_rate_limited(retry_after)
    token = set_current_login_context(LoginContext(client_ip=ip))
    try:
        await AuthService.verify_current_password(user, current_password=current_password)
    except LoginLocked as exc:
        _raise_login_rate_limited(exc.retry_after, str(exc))
    except ValueError as exc:
        retry_after = _login_rate_limiter.record_failure(username=user.username, ip=ip) if limited_here else None
        if retry_after is not None:
            _raise_login_rate_limited(retry_after)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    finally:
        reset_current_login_context(token)
    if limited_here:
        _login_rate_limiter.record_success(username=user.username, ip=ip)


@router.post("/reset-password", response_model=ResetOwnPasswordResponse, summary="重置当前用户密码")
async def reset_own_password(
    payload: ResetOwnPasswordRequest,
    response: Response,
    request: Request,
) -> ResetOwnPasswordResponse:
    user = require_user(request)
    import secrets
    from datetime import UTC, datetime, timedelta

    await require_current_password(request, payload.current_password)

    new_password = secrets.token_urlsafe(10)
    expires_at = (datetime.now(UTC) + timedelta(hours=TEMP_PASSWORD_TTL_HOURS)).isoformat()
    try:
        await AuthService.set_password(
            target_user_id=user.id,
            new_password=new_password,
            must_reset_password=True,
            temp_password_expires_at=expires_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    clear_session_cookie(response)
    return ResetOwnPasswordResponse(
        success=True,
        temporary_password=new_password,
        must_reset_password=True,
    )
