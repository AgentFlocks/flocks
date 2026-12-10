"""A skill downloaded from a URL: every redirect meets the first URL's rule."""

from __future__ import annotations

import http.server
import threading

import pytest

from flocks.skill.installer import SkillInstaller


def _serve(handler_cls):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.asyncio
async def test_redirect_to_an_internal_address_is_refused(monkeypatch):
    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://10.11.12.13/SKILL.md")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = _serve(Redirect)
    try:
        result = await SkillInstaller._install_from_url(
            f"http://127.0.0.1:{server.server_address[1]}/SKILL.md", "global",
        )
    finally:
        server.shutdown()
        server.server_close()
    assert result.success is False
    assert "10.11.12.13" in (result.error or "") or "https://" in (result.error or "")


@pytest.mark.asyncio
async def test_redirect_on_the_same_loopback_host_still_installs(monkeypatch, tmp_path):
    saved: list[str] = []

    def fake_save(cls, content, scope, skill_name_hint=None):
        saved.append(content)
        return "saved"

    monkeypatch.setattr(SkillInstaller, "_save_skill_content", classmethod(fake_save))
    body = b"---\nname: demo\ndescription: d\n---\n# Demo\n"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/old/SKILL.md":
                self.send_response(301)
                self.send_header("Location", "/new/SKILL.md")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = _serve(Handler)
    try:
        result = await SkillInstaller._install_from_url(
            f"http://127.0.0.1:{server.server_address[1]}/old/SKILL.md", "global",
        )
    finally:
        server.shutdown()
        server.server_close()
    assert result == "saved"
    assert saved and "# Demo" in saved[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://[::1/SKILL.md", "https://skills.example.com:port/SKILL.md"])
async def test_malformed_skill_url_is_an_install_error(url):
    result = await SkillInstaller._install_from_url(url, "global")
    assert result.success is False
    assert "Invalid skill source URL" in (result.error or "")
