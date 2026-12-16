"""Channel routes and helpers from the 2026-10-19 vulnerability review.

- ``/send`` and ``/session-send``: a signed-in person's ``media_url`` passes the
  file API guard (host files) or webfetch's target rule (URLs, admins only);
  ``/send`` is for administrators; the service identity keeps its reach.
- Outbound media downloads refuse link-local / metadata targets on every hop.
- WhatsApp pairing is an administrator's task.
- The iLink QR base URL may not carry a query, fragment or credentials, nor
  resolve to an internal address, and HTTP redirects are not followed.
- Account ids never leave the state / media directories.
- Feishu merged-forward expansion only for real merge_forward messages.
"""

from __future__ import annotations

import http.server
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from flocks.channel.base import ChatType, InboundMessage
from flocks.server.routes import channel as channel_routes

MEMBER = SimpleNamespace(id="usr_member", username="member", role="member")
ADMIN = SimpleNamespace(id="usr_admin", username="admin", role="admin")
SERVICE = SimpleNamespace(id="api-token-service", username="api-token-service", role="admin")


def _client(user) -> TestClient:
    app = FastAPI()

    class InjectUser(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            request.state.auth_user = user
            return await call_next(request)

    app.add_middleware(InjectUser)
    app.include_router(channel_routes.router, prefix="/api/channel")
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture()
def delivered(monkeypatch):
    """Capture what reaches the outbound delivery instead of sending it."""
    from flocks.channel.outbound.deliver import OutboundDelivery

    seen: list = []

    async def fake_deliver(ctx, session_id=None, **_kwargs):
        seen.append(ctx)
        return [SimpleNamespace(success=True, message_id="m1", error=None)]

    monkeypatch.setattr(OutboundDelivery, "deliver", staticmethod(fake_deliver))
    return seen


@pytest.fixture()
def bound_session(monkeypatch):
    """A session the caller can read, bound to one Feishu chat."""
    from flocks.channel.inbound import session_binding
    from flocks.session import session as session_module
    from flocks.session.policy import SessionPolicy

    binding = SimpleNamespace(session_id="ses_bound", channel_id="feishu", account_id="default", chat_id="oc_1")

    async def fake_get(session_id):
        return SimpleNamespace(id=session_id, owner_user_id=MEMBER.id, status="active")

    async def fake_bindings(self):
        return [binding]

    monkeypatch.setattr(session_module.Session, "get_by_id_unfiltered", staticmethod(fake_get))
    monkeypatch.setattr(SessionPolicy, "can_read", classmethod(lambda cls, session, user=None, **kw: True))
    monkeypatch.setattr(session_binding.SessionBindingService, "list_bindings", fake_bindings)
    return binding


def _outside_file(tmp_path: Path) -> Path:
    target = tmp_path / "outside" / "secret.png"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"\x89PNG secret")
    return target


# ---------------------------------------------------------------- /send


def test_member_cannot_send_as_the_bot(delivered):
    r = _client(MEMBER).post("/api/channel/send", json={"channel_id": "feishu", "to": "oc_1", "text": "hi"})
    assert r.status_code == 403
    assert delivered == []


def test_admin_media_path_must_pass_the_file_api_guard(delivered, tmp_path):
    secret = _outside_file(tmp_path)
    for media_url in (str(secret), secret.as_uri()):
        r = _client(ADMIN).post(
            "/api/channel/send",
            json={"channel_id": "feishu", "to": "oc_1", "text": "x", "media_url": media_url},
        )
        assert r.status_code == 403, r.text
        assert "media_url is not allowed" in r.json()["detail"]
    assert delivered == []


def test_admin_url_media_is_checked_like_the_download(delivered):
    """An administrator may give a URL; metadata and link-local targets are
    refused, loopback (decided 11-17) and the internal network are not."""
    for media_url in ("http://169.254.169.254/latest/meta-data/", "http://[fd00:ec2::254]/latest", "http://100.100.100.200/"):
        r = _client(ADMIN).post(
            "/api/channel/send",
            json={"channel_id": "feishu", "to": "oc_1", "text": "x", "media_url": media_url},
        )
        assert r.status_code == 403, (media_url, r.text)
    assert delivered == []
    for media_url in ("http://127.0.0.1:5173/chart.png", "http://10.1.2.3/report.pdf"):
        r = _client(ADMIN).post(
            "/api/channel/send",
            json={"channel_id": "feishu", "to": "oc_1", "text": "x", "media_url": media_url},
        )
        assert r.status_code == 200, (media_url, r.text)
    assert [m.media_url for m in delivered] == ["http://127.0.0.1:5173/chart.png", "http://10.1.2.3/report.pdf"]


@pytest.mark.parametrize("media_url", ["lark://image/img_v2_0a1b2c", "lark://file/file_v2_0a1b2c"])
def test_feishu_media_already_uploaded_is_passed_on(delivered, bound_session, media_url):
    """Feishu's own image / file keys read no host file and fetch nothing."""
    r = _client(ADMIN).post(
        "/api/channel/send",
        json={"channel_id": "feishu", "to": "oc_1", "text": "x", "media_url": media_url},
    )
    assert r.status_code == 200, r.text
    r = _client(MEMBER).post(
        "/api/channel/session-send",
        json={"session_id": "ses_bound", "text": "x", "media_url": media_url},
    )
    assert r.status_code == 200, r.text
    assert [m.media_url for m in delivered] == [media_url, media_url]


def test_member_url_media_is_refused(delivered, bound_session):
    r = _client(MEMBER).post(
        "/api/channel/session-send",
        json={"session_id": "ses_bound", "text": "x", "media_url": "https://cdn.example.com/a.png"},
    )
    assert r.status_code == 403, r.text
    assert "only an administrator" in r.json()["detail"]
    assert delivered == []


def test_service_identity_keeps_sending_any_media(delivered, tmp_path):
    secret = _outside_file(tmp_path)
    r = _client(SERVICE).post(
        "/api/channel/send",
        json={"channel_id": "feishu", "to": "oc_1", "text": "x", "media_url": str(secret)},
    )
    assert r.status_code == 200, r.text
    assert delivered[-1].media_url == str(secret)


# ---------------------------------------------------------- /session-send


def test_member_session_send_refuses_urls_and_unguarded_paths(delivered, bound_session, tmp_path):
    client = _client(MEMBER)
    r = client.post(
        "/api/channel/session-send",
        json={"session_id": "ses_bound", "text": "x", "media_url": "http://169.254.169.254/latest/meta-data/"},
    )
    assert r.status_code == 403
    r = client.post(
        "/api/channel/session-send",
        json={"session_id": "ses_bound", "text": "x", "media_url": str(_outside_file(tmp_path))},
    )
    assert r.status_code == 403
    r = client.post(
        "/api/channel/session-send",
        json={"session_id": "ses_bound", "text": "x", "media_url": "ftp://example.com/a.png"},
    )
    assert r.status_code == 422
    assert delivered == []


def test_member_session_send_with_an_allowed_file_sends_the_checked_path(delivered, bound_session):
    from flocks.config.config import Config

    allowed = Config.get_data_path() / "channel-media-auth" / "chart.png"
    allowed.parent.mkdir(parents=True, exist_ok=True)
    allowed.write_bytes(b"\x89PNG")
    r = _client(MEMBER).post(
        "/api/channel/session-send",
        json={"session_id": "ses_bound", "text": "x", "media_url": allowed.as_uri()},
    )
    assert r.status_code == 200, r.text
    assert delivered[-1].media_url == str(allowed.resolve())


# ------------------------------------------------------ outbound downloads


@pytest.mark.parametrize(
    "address,blocked",
    [
        ("169.254.169.254", True),
        ("fe80::1", True),
        ("100.100.100.200", True),
        ("fd00:ec2::254", True),
        ("::ffff:169.254.169.254", True),
        ("0.0.0.0", True),
        ("224.0.0.1", True),
        ("10.0.0.5", False),
        ("192.168.1.10", False),
        ("127.0.0.1", False),
        ("93.184.216.34", False),
    ],
)
def test_media_target_rule(address, blocked):
    from flocks.channel.media_fetch import blocked_media_address

    assert blocked_media_address(address) is blocked


@pytest.mark.asyncio
@pytest.mark.parametrize("module", ["feishu", "wecom", "dingtalk", "telegram"])
async def test_media_download_does_not_follow_a_redirect_to_metadata(module):
    import importlib

    from flocks.channel.media_fetch import MediaFetchBlocked

    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/iam")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/chart.png"
    media = importlib.import_module(f"flocks.channel.builtin.{module}.media")
    try:
        with pytest.raises(MediaFetchBlocked):
            if module == "feishu":
                await media._fetch_url_bytes(url)
            else:
                await media._fetch_http_file_limited(url, 1024 * 1024)
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_media_download_from_loopback_still_works():
    from flocks.channel.builtin.telegram import media

    body = b"\x89PNG local"

    class Ok(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        data, filename = await media._fetch_http_file_limited(
            f"http://127.0.0.1:{server.server_address[1]}/chart.png", 1024 * 1024,
        )
    finally:
        server.shutdown()
        server.server_close()
    assert data == body and filename == "chart.png"


# --------------------------------------------------------- WhatsApp pairing


def test_member_cannot_pair_whatsapp():
    client = _client(MEMBER)
    assert client.post("/api/channel/whatsapp/pair/start", json={}).status_code == 403
    assert client.get("/api/channel/whatsapp/pair/abc/status").status_code == 403
    assert client.post("/api/channel/whatsapp/pair/abc/cancel").status_code == 403


def test_admin_pairing_still_checks_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOCKS_ROOT", str(tmp_path / "root"))
    r = _client(ADMIN).post("/api/channel/whatsapp/pair/start", json={"bridgeDir": "/tmp/evil"})
    assert r.status_code == 400
    assert _client(ADMIN).get("/api/channel/whatsapp/pair/missing/status").status_code == 404


# --------------------------------------------------------------- iLink QR


@pytest.mark.parametrize(
    "base_url",
    [
        "https://ilink.example.com/?x=1",
        "https://ilink.example.com/#frag",
        "https://ilink.example.com/?",
        "https://user:pass@ilink.example.com",
        "http://127.0.0.1:5173/#/ilink",
    ],
)
def test_ilink_base_url_rejects_query_fragment_and_credentials(base_url):
    r = _client(ADMIN).post("/api/channel/weixin/qr-login/start", json={"baseUrl": base_url})
    assert r.status_code == 422, r.text


def test_ilink_base_url_name_resolving_inside_is_refused(monkeypatch):
    from flocks.tool.web import webfetch

    monkeypatch.setattr(webfetch, "_ssrf_error", lambda url: "Blocked request to internal or reserved address (10.1.2.3).")
    r = _client(ADMIN).post("/api/channel/weixin/qr-login/start", json={"baseUrl": "https://ilink.corp.example"})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_ilink_requests_do_not_follow_http_redirects():
    from flocks.channel.builtin.weixin import qr_login

    hits: list[str] = []

    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(RuntimeError, match="HTTP 302"):
            await qr_login.start_qr_login(base_url=f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
        server.server_close()
    assert len(hits) == 1 and not hits[0].startswith("/elsewhere")


# ---------------------------------------------------------------- account ids


def test_weixin_state_files_stay_in_the_state_directory(tmp_path):
    from flocks.channel.builtin.weixin import store

    root = tmp_path / "state"
    store.save_sync_buf("../../escape", "cursor-1", data_dir=str(root))
    assert not (tmp_path / "escape.sync.json").exists()
    written = list(root.glob("*.sync.json"))
    assert len(written) == 1 and written[0].parent == root
    assert store.load_sync_buf("../../escape", data_dir=str(root)) == "cursor-1"

    tokens = store.ContextTokenStore(data_dir=str(root))
    tokens.set("/abs/escape", "user-1", "token-1")
    assert all(path.parent == root for path in root.rglob("*.json"))

    # An ordinary id keeps its file name.
    store.save_sync_buf("b0f5860fdecb@im.bot", "cursor-2", data_dir=str(root))
    assert (root / "b0f5860fdecb@im.bot.sync.json").exists()


def test_wecom_media_directory_stays_under_the_wecom_root():
    from flocks.channel.builtin.wecom.inbound_media import _media_storage_dir

    wecom_root = Path.home() / ".flocks" / "data" / "channel_media" / "wecom"
    for account_id in ("../../../etc", "/abs", "a\\..\\b", "default"):
        target = _media_storage_dir(account_id)
        assert target.parent.parent == wecom_root, account_id
    assert _media_storage_dir("default").parent.name == "default"


# ------------------------------------------------------- Feishu merge forward


def _feishu_message(text: str, message_type: str, message_id: str = "om_abc123") -> InboundMessage:
    return InboundMessage(
        channel_id="feishu",
        account_id="default",
        message_id=message_id,
        sender_id="ou_1",
        chat_id="oc_1",
        chat_type=ChatType.DIRECT,
        text=text,
        raw={"event": {"message": {"message_type": message_type, "message_id": message_id}}},
    )


def test_merge_forward_expands_only_platform_merge_forward_messages():
    from flocks.channel.inbound.dispatcher import _feishu_merge_forward_id

    placeholder = "__merge_forward_expand__om_abc123"
    assert _feishu_merge_forward_id(_feishu_message(placeholder, "merge_forward"), placeholder) == "om_abc123"
    # Typed by a user into an ordinary message: no expansion, no API path from text.
    typed = "__merge_forward_expand__om_other/../../contact/v3/users"
    assert _feishu_merge_forward_id(_feishu_message(typed, "text"), typed) is None
    assert _feishu_merge_forward_id(_feishu_message(placeholder, "text"), placeholder) is None
    # The expansion uses the platform's own id, never a suffix from the text.
    other = "__merge_forward_expand__om_zzz"
    assert _feishu_merge_forward_id(_feishu_message(other, "merge_forward"), other) is None
    bad_id = _feishu_message("__merge_forward_expand__om_a/b", "merge_forward", message_id="om_a/b")
    assert _feishu_merge_forward_id(bad_id, "__merge_forward_expand__om_a/b") is None
    # A notice appended to the placeholder keeps the expansion working.
    noted = f"{placeholder}\n\n[System: notice]"
    assert _feishu_merge_forward_id(_feishu_message(placeholder, "merge_forward"), noted) == "om_abc123"


@pytest.mark.parametrize("media_url", ["http://[::1", "file://[::1/x", "http://127.0.0.1:port/a.png"])
def test_malformed_media_url_is_a_client_error(delivered, media_url):
    r = _client(ADMIN).post(
        "/api/channel/send",
        json={"channel_id": "feishu", "to": "oc_1", "text": "x", "media_url": media_url},
    )
    assert r.status_code == 422, r.text
    assert delivered == []


@pytest.mark.parametrize(
    "base_url", ["https://[::1", "https://ilink.example.com:port", "http://127.0.0.1:port"],
)
def test_malformed_ilink_base_url_is_a_client_error(base_url):
    r = _client(ADMIN).post("/api/channel/weixin/qr-login/start", json={"baseUrl": base_url})
    assert r.status_code == 422, r.text



# ------------------------------------------------------------- bindings


def test_member_cannot_bind_a_session_to_a_chat(monkeypatch):
    from flocks.channel.inbound import session_binding

    calls: list = []

    async def fake_bind(self, **kwargs):
        calls.append(kwargs)
        return session_binding.SessionBinding(
            channel_id=kwargs["channel_id"],
            account_id=kwargs["account_id"],
            chat_id=kwargs["chat_id"],
            chat_type=kwargs["chat_type"],
            thread_id=kwargs.get("thread_id"),
            session_id=kwargs["session_id"],
            agent_id=kwargs.get("agent_id"),
            created_at=0.0,
            last_message_at=0.0,
        )

    monkeypatch.setattr(session_binding.SessionBindingService, "bind_session", fake_bind)
    body = {"session_id": "ses_x", "chat_id": "oc_victim", "chat_type": "group", "account_id": "default"}
    assert _client(MEMBER).post("/api/channel/feishu/bind", json=body).status_code == 403
    assert calls == []
    for user in (ADMIN, SERVICE):
        r = _client(user).post("/api/channel/feishu/bind", json=body)
        assert r.status_code == 200, r.text
    assert len(calls) == 2


# -------------------------------------------------------- local media paths


@pytest.mark.parametrize(
    "media_url,expected",
    [
        ("C:\\Users\\a\\chart.png", Path("C:\\Users\\a\\chart.png")),
        ("D:/reports/chart.png", Path("D:/reports/chart.png")),
        ("file:///C:/Users/a/chart.png", Path("C:/Users/a/chart.png")),
        ("file:///tmp/chart.png", Path("/tmp/chart.png")),
        ("/tmp/chart.png", Path("/tmp/chart.png")),
        ("reports/chart.png", Path("reports/chart.png")),
        ("https://cdn.example.com/a.png", None),
        ("img_v3_key", Path("img_v3_key")),
    ],
)
def test_local_media_path_reads_windows_paths_and_file_uris(media_url, expected):
    from flocks.channel.media_fetch import local_media_path

    assert local_media_path(media_url) == expected


def test_channel_readers_take_a_windows_drive_path_as_a_file():
    from flocks.channel.builtin.dingtalk import media as dingtalk_media
    from flocks.channel.builtin.telegram import media as telegram_media
    from flocks.channel.builtin.wecom import media as wecom_media
    from flocks.channel.builtin.whatsapp import channel as whatsapp_channel

    for reader in (
        dingtalk_media._path_from_media_url,
        telegram_media._path_from_media_url,
        wecom_media._path_from_media_url,
        whatsapp_channel._path_from_media_url,
    ):
        assert reader("C:\\data\\chart.png") == Path("C:\\data\\chart.png")
        assert reader("https://cdn.example.com/a.png") is None
