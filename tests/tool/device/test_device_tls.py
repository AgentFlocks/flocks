"""A device whose certificate is not checked is reached over the older handshakes too.

On-premises appliances often still speak RSA key exchange with CBC-SHA1
suites, or TLS 1.0 only.  With 「校验 SSL 证书」 off, the device plugins'
clients and the connectivity test accept those, the way model providers do
with their checks off; with the checks on nothing changes.  The servers here
speak only such a handshake.
"""

from __future__ import annotations

import datetime
import http.client
import http.server
import re
import ssl
import threading
from pathlib import Path

import aiohttp
import pytest
import requests

from flocks.tool.device.intake import _probe
from flocks.tool.device.tls import aiohttp_ssl, requests_session, unverified_context

_ROOT = Path(__file__).resolve().parents[3]
_PLUGIN_DIRS = (
    _ROOT / ".flocks" / "plugins" / "tools" / "device",
    _ROOT / ".flocks" / "flockshub" / "plugins" / "tools" / "device",
)


@pytest.fixture(scope="module")
def cert_files(tmp_path_factory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "device.internal")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    folder = tmp_path_factory.mktemp("device-tls")
    cert_path, key_path = folder / "cert.pem", folder / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return str(cert_path), str(key_path)


class _Ok(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server's naming
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _server_context(kind: str, cert: str, key: str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    if kind == "legacy-rsa":
        # TLS 1.2 with RSA key exchange and CBC-SHA1 suites only.
        ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        ctx.set_ciphers("AES128-SHA:AES256-SHA:@SECLEVEL=0")
    elif kind == "tls10":
        ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    return ctx


@pytest.fixture(scope="module")
def servers(cert_files):
    """``{kind: url}``: legacy-rsa, tls10, modern (self-signed), plain (HTTP)."""
    started = []
    urls = {}
    for kind in ("legacy-rsa", "tls10", "modern", "plain"):
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Ok)
        if kind != "plain":
            httpd.socket = _server_context(kind, *cert_files).wrap_socket(httpd.socket, server_side=True)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        started.append(httpd)
        urls[kind] = f"https://127.0.0.1:{httpd.server_address[1]}/"
    yield urls
    for httpd in started:
        httpd.shutdown()
        httpd.server_close()


LEGACY = ("legacy-rsa", "tls10")


@pytest.mark.parametrize("kind", LEGACY)
async def test_aiohttp_reaches_an_older_device_with_the_checks_off(servers, kind):
    async with aiohttp.ClientSession() as session:
        async with session.get(servers[kind], ssl=aiohttp_ssl(False)) as resp:
            assert resp.status == 200
    connector = aiohttp.TCPConnector(ssl=aiohttp_ssl(False))
    async with aiohttp.ClientSession(connector=connector) as session:
        async with session.get(servers[kind]) as resp:
            assert resp.status == 200


@pytest.mark.parametrize("kind", LEGACY)
def test_requests_reaches_an_older_device_with_the_checks_off(servers, kind):
    with requests_session(False) as session:
        assert session.get(servers[kind], timeout=5).status_code == 200
        # A request that names the same setting again is no different.
        assert session.get(servers[kind], timeout=5, verify=False).status_code == 200


@pytest.mark.parametrize("kind", LEGACY)
def test_http_client_reaches_an_older_device_with_the_checks_off(servers, kind):
    port = int(servers[kind].rsplit(":", 1)[1].strip("/"))
    conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=unverified_context())
    try:
        conn.request("GET", "/")
        assert conn.getresponse().status == 200
    finally:
        conn.close()


def test_with_the_checks_on_the_clients_keep_their_defaults():
    assert aiohttp_ssl(True) is True
    with requests_session(True) as session:
        assert session.verify is True
        assert type(session.get_adapter("https://device.internal/")) is requests.adapters.HTTPAdapter


def test_each_requests_session_has_a_context_of_its_own():
    # urllib3 sets the verify mode on the context it is given.
    contexts = []
    for _ in range(2):
        with requests_session(False) as session:
            adapter = session.get_adapter("https://device.internal/")
            contexts.append(adapter.poolmanager.connection_pool_kw["ssl_context"])
    assert contexts[0] is not contexts[1]


@pytest.mark.parametrize("kind", (*LEGACY, "modern"))
async def test_the_connectivity_test_reaches_the_device_with_the_checks_off(servers, kind):
    result = await _probe(servers[kind], verify_ssl=False)
    assert result.success, result.message
    assert result.message.startswith("HTTP 200")


async def test_the_connectivity_test_says_the_certificate_failed(servers):
    result = await _probe(servers["modern"], verify_ssl=True)
    assert not result.success
    assert result.message.startswith("SSL 证书校验失败")
    assert "关闭「校验 SSL 证书」" in result.message


@pytest.mark.parametrize("kind", LEGACY)
async def test_the_connectivity_test_says_the_handshake_failed(servers, kind):
    result = await _probe(servers[kind], verify_ssl=True)
    assert not result.success
    assert result.message.startswith("TLS 握手失败")
    assert "关闭「校验 SSL 证书」" in result.message


async def test_the_connectivity_test_points_at_the_scheme_for_a_plain_http_device(servers):
    result = await _probe(servers["plain"], verify_ssl=False)
    assert not result.success
    assert result.message.startswith("TLS 握手失败")
    assert "http/https" in result.message



def _declared_http_tool(tmp_path, monkeypatch, tool_type: str, url: str):
    from flocks.tool import tool_loader

    # A plugin YAML under ~/.flocks/plugins/tools/<type>/, as a Hub install or a
    # custom device template writes it.
    monkeypatch.setattr(tool_loader, "_TOOLS_SUBDIR", tmp_path)
    path = tmp_path / tool_type / "acme" / "acme_query.yaml"
    path.parent.mkdir(parents=True)
    raw = {"name": "acme_query", "description": "query", "handler": {"type": "http", "method": "GET", "url": url}}
    return tool_loader.yaml_to_tool(raw, path)


@pytest.mark.parametrize("kind", LEGACY)
async def test_a_declared_http_device_tool_reaches_an_older_device_with_the_checks_off(servers, kind, monkeypatch, tmp_path):
    from flocks.tool.registry import ToolContext

    tool = _declared_http_tool(tmp_path, monkeypatch, "device", servers[kind])
    assert tool.info.source == "device"
    # The device's 「校验 SSL 证书」, as ToolRegistry sets it for a device_id call.
    monkeypatch.setattr("flocks.tool.credential_context.get_verify_ssl_override", lambda: False)
    result = await tool.handler(ToolContext(session_id="s", message_id="m"))
    assert result.success, result.error
    assert result.output == {"ok": True}


@pytest.mark.parametrize("kind", LEGACY)
async def test_a_declared_http_tool_that_is_no_device_keeps_the_default_handshakes(servers, kind, monkeypatch, tmp_path):
    from flocks.tool.registry import ToolContext

    # An API tool (ThreatBook and the like) checked with temporary credentials,
    # which turn the certificate checks off: the older handshakes stay out.
    tool = _declared_http_tool(tmp_path, monkeypatch, "api", servers[kind])
    assert tool.info.source == "api"
    monkeypatch.setattr("flocks.tool.credential_context.get_verify_ssl_override", lambda: False)
    result = await tool.handler(ToolContext(session_id="s", message_id="m"))
    assert not result.success


_EDR_HANDLER = _ROOT / ".flocks" / "plugins" / "tools" / "device" / "sangfor_edr_webcli" / "sangfor_edr.handler.py"


@pytest.mark.parametrize("verify_ssl", (True, False))
def test_the_sangfor_edr_sessions_follow_the_devices_checks(monkeypatch, tmp_path, verify_ssl):
    import importlib.util

    spec = importlib.util.spec_from_file_location("_test_device_tls_sangfor_edr", _EDR_HANDLER)
    handler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handler)
    login = handler._http_login_module
    # The device's settings, as the device credential context gives them to the plugin.
    service = {"base_url": "https://edr.internal", "verify_ssl": verify_ssl, "auth_state_path": str(tmp_path / "state.json")}
    no_secrets = type("NoSecrets", (), {"get": lambda self, key: None, "set": lambda self, key, value: None})()
    for module in (handler, login):
        monkeypatch.setattr(module, "_load_service_config", lambda: dict(service))
        monkeypatch.setattr(module, "_get_secret_manager", lambda: no_secrets)
    params = {"persist_credentials": False}
    sessions = (
        login.http_session(login.resolve_runtime_config(params)),
        login.dashboard_session(login.resolve_runtime_config(params), {"cookies": []}),
        handler._dashboard_session(handler._resolve_runtime_config(params), {"cookies": []}),
    )
    for session in sessions:
        assert session.verify is verify_ssl
        relaxed = type(session.get_adapter("https://edr.internal/")).__name__ == "_UnverifiedAdapter"
        assert relaxed is (not verify_ssl)

# Hand-rolled ways of turning the checks off, which keep the interpreter's
# stricter handshake rules: a device plugin goes through flocks.tool.device.tls.
_HAND_ROLLED = (
    re.compile(r"_create_unverified_context\("),
    re.compile(r"\bCERT_NONE\b"),
    re.compile(r"\bverify\s*=\s*False\b"),
    re.compile(r"\.verify\s*=\s*"),
    re.compile(r"\brequests\.(Session|request|get|post|put|patch|delete)\("),
    re.compile(r"""(\bssl\s*=|["']ssl["']\s*:)(?!\s*(aiohttp_ssl|_ssl_context)\()"""),
)


def _device_plugin_sources():
    for folder in _PLUGIN_DIRS:
        yield from sorted(folder.rglob("*.py"))


def test_every_device_plugin_turns_the_checks_off_through_the_helpers():
    sources = list(_device_plugin_sources())
    assert len(sources) >= 25
    offending = []
    for path in sources:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if any(pattern.search(code) for pattern in _HAND_ROLLED):
                offending.append(f"{path.relative_to(_ROOT)}:{number}: {line.strip()}")
    assert offending == []
