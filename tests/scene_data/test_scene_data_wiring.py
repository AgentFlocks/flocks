"""Where scene code finds the scene data service: pages, workflow nodes, other processes.

Case list (编号 | 场景):
  SW1 a page's handlers get it as ctx.services.scene_data, whatever the backend hands pages
  SW2 an in-process workflow node calls scene_data directly
  SW3 an isolated node reaches it through the host; its errors arrive as "code: message"
  SW4 a backend's own service named scene_data does not replace it
  SW5 the HTTP endpoint answers only the token of this start: 401 without it
  SW6 the endpoint's answers: result, 400 / 409 / 413 / 500 without a stack
  SW7 a process outside the server calls it over HTTP, from the environment or the endpoint file
  SW8 the endpoint is public only for POST: the token is its own check
  SW9 a page's handlers, which import only the standard library, call it and catch its errors through ctx
  SW10 over HTTP a call is checked as in-process before it is sent: nothing is changed on the way, sent compact
  SW11 an isolated node's call is checked the same: a value JSON would have to change is refused, not stored
  SW12 a node's batch whose answer would not come back through the runtime is not done, in either kind of node
  SW14 over HTTP it answers only calls made to 127.0.0.1 from 127.0.0.1, not through a reverse proxy: 403 forbidden
  SW15 the URL handed to other processes is http://127.0.0.1:<port>, or none when the server does not listen there
  SW16 over HTTP the urllib opener is built once, not for each call (building one loads the CA certificates)
"""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from flocks import coordination
from flocks.scene_data import client as client_module
from flocks.scene_data import server
from flocks.scene_data.client import WorkflowSceneData
from flocks.scene_data.sqlite_store import SQLiteStore
from flocks.workflow import NodeExecutionError
from flocks.workflow.repl_runtime import HostProcessPythonExecRuntime, PythonExecRuntime, _workflow_services


@pytest.fixture
def store(tmp_path, monkeypatch):
    data = SQLiteStore(tmp_path / "scene_data.db")
    monkeypatch.setattr(client_module, "_local_store", data)
    yield data
    data.close()


def test_sw1_pages_get_the_service_whatever_the_backend_hands_them(monkeypatch):
    from flocks.contracts.webui.api_runtime import WebUIPageApiRuntime
    from flocks.scene_data import scene_data

    monkeypatch.setattr(coordination, "page_api_services", lambda: {"soc": "soc", "scene_data": "forged"})
    ctx = WebUIPageApiRuntime()._create_context("drill-home", None)
    assert ctx.services.scene_data is scene_data
    assert ctx.services.soc == "soc"
    assert not hasattr(ctx, "storage")


def test_sw2_an_in_process_node_calls_it(store):
    outputs, _ = PythonExecRuntime().execute(
        "rid = scene_data.insert('drill', 'r', {'a': 1})\n"
        "outputs['found'] = scene_data.find('drill', 'r', {'a': 1}, fields=['a'])\n"
        "outputs['rid'] = rid\n",
        {},
    )
    assert outputs["found"] == [{"a": 1, "id": outputs["rid"]}]


def test_sw3_an_isolated_node_reaches_it_through_the_host(store):
    outputs, _ = HostProcessPythonExecRuntime().execute(
        "rid = scene_data.insert('drill', 'r', {'id': 'k', 'a': 2})\n"
        "outputs['n'] = scene_data.count('drill', 'r')\n"
        "outputs['rec'] = scene_data.update('drill', 'r', 'k', inc={'a': 3})['a']\n",
        {},
    )
    assert outputs == {"n": 1, "rec": 5}
    with pytest.raises(NodeExecutionError, match="conflict: id 'k' already exists"):
        HostProcessPythonExecRuntime().execute("scene_data.insert('drill', 'r', {'id': 'k'})", {})
    with pytest.raises(NodeExecutionError, match="not available"):
        HostProcessPythonExecRuntime().execute("scene_data.scene('drill')", {})


def test_sw4_a_backend_cannot_replace_it(monkeypatch):
    monkeypatch.setattr(coordination, "workflow_services", lambda checker: {"scene_data": object(), "soc": "soc"})
    services = _workflow_services(lambda: False)
    assert isinstance(services["scene_data"], WorkflowSceneData) and services["soc"] == "soc"
    assert services["scene_data"].cancel_checker() is False


@pytest.fixture
def endpoint(store, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("_FLOCKS_SERVER_PORT", "18765")
    monkeypatch.setenv("_FLOCKS_SERVER_HOST", "0.0.0.0")
    monkeypatch.delenv(client_module.TOKEN_ENV, raising=False)
    monkeypatch.delenv(client_module.URL_ENV, raising=False)
    monkeypatch.setattr(server, "default_store", lambda: store)
    import asyncio

    asyncio.run(server.install())
    app = FastAPI()
    app.include_router(server.router, prefix="/api")
    # A program on this machine: the only kind of caller the service answers.
    yield TestClient(app, base_url="http://127.0.0.1:18765", client=("127.0.0.1", 50000),
                     raise_server_exceptions=False)
    monkeypatch.setattr(server, "_token", None)


def _call(endpoint, method, params, token=None):
    headers = {"Authorization": f"Bearer {token or os.environ[client_module.TOKEN_ENV]}"}
    return endpoint.post("/api/scene-data/rpc", json={"method": method, "params": params}, headers=headers)


def test_sw5_only_this_starts_token(endpoint, tmp_path):
    assert os.environ[client_module.URL_ENV] == "http://127.0.0.1:18765/api/scene-data/rpc"
    info = json.loads((tmp_path / "data" / "scene_data_endpoint.json").read_text())
    assert info["url"] == os.environ[client_module.URL_ENV] and info["token"] == os.environ[client_module.TOKEN_ENV]
    assert stat.S_IMODE((tmp_path / "data" / "scene_data_endpoint.json").stat().st_mode) == 0o600
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic " + info["token"]}):
        answer = endpoint.post("/api/scene-data/rpc", json={"method": "collections", "params": {"scene": "s"}},
                               headers=headers)
        assert answer.status_code == 401 and answer.json()["error"]["code"] == "unauthenticated"
    assert _call(endpoint, "collections", {"scene": "s"}).json() == {"result": []}


def test_sw6_answers_and_errors(endpoint, store, monkeypatch):
    answer = _call(endpoint, "insert", {"scene": "s", "collection": "c", "records": {"id": "k"}})
    assert answer.status_code == 200 and answer.json() == {"result": "k"}
    conflict = _call(endpoint, "insert", {"scene": "s", "collection": "c", "records": {"id": "k"}})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "conflict"
    bad = _call(endpoint, "nope", {})
    assert bad.status_code == 400 and "unknown method" in bad.json()["error"]["message"]
    headers = {"Authorization": f"Bearer {os.environ[client_module.TOKEN_ENV]}", "Content-Type": "application/json"}
    for body in (b"{not json", b'{"method": "get", "params": {}, "extra": 1}', b"[1]", b'{"x": NaN}'):
        answer = endpoint.post("/api/scene-data/rpc", content=body, headers=headers)
        assert answer.status_code == 400, body
    monkeypatch.setattr(server, "MAX_BODY_BYTES", 64)
    big = _call(endpoint, "insert", {"scene": "s", "collection": "c", "records": {"text": "x" * 100}})
    assert big.status_code == 413 and big.json()["error"]["code"] == "too_large"

    def broken(method, request):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(store, "call", broken)
    monkeypatch.setattr(server, "MAX_BODY_BYTES", 1 << 20)
    failed = _call(endpoint, "collections", {"scene": "s"})
    assert failed.status_code == 500
    assert failed.json() == {"error": {"code": "internal", "message": "the scene data service failed; see the server log"}}


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _outside(code_or_args, env):
    args = code_or_args if isinstance(code_or_args, list) else ["-c", code_or_args]
    return subprocess.run([sys.executable, *args], env=env, capture_output=True, text=True, timeout=120)


def test_sw7_another_process_calls_over_http(endpoint, store, tmp_path):
    import uvicorn

    port = _free_port()
    app = FastAPI()
    app.include_router(server.router, prefix="/api")
    instance = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not instance.started and time.monotonic() < deadline:
            time.sleep(0.02)
        url = f"http://127.0.0.1:{port}/api/scene-data/rpc"
        token = os.environ[client_module.TOKEN_ENV]
        root = str(Path(__file__).resolve().parents[2])
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "PYTHONPATH": root,
               "FLOCKS_DATA_DIR": str(tmp_path / "data"), client_module.URL_ENV: url, client_module.TOKEN_ENV: token}
        script = (
            "from flocks.scene_data import SceneData, Conflict\n"
            "db = SceneData('drill')\n"
            "rid = db.insert('r', {'多': '语言'})\n"
            "assert db.get('r', rid)['多'] == '语言'\n"
            "try:\n    db.insert('r', {'id': rid})\nexcept Conflict as exc:\n    print('conflict', exc.code)\n"
        )
        done = _outside(script, env)
        assert done.returncode == 0 and done.stdout.strip() == "conflict conflict", done.stderr
        # Without the environment: the endpoint file, as for a command run by hand.
        bare = {key: value for key, value in env.items() if not key.startswith("FLOCKS_SCENE_DATA_")}
        (tmp_path / "data" / "scene_data_endpoint.json").write_text(json.dumps({"url": url, "token": token}))
        counted = _outside(["-m", "flocks.scene_data", "call", "count", '{"scene": "drill", "collection": "r"}'], bare)
        assert counted.returncode == 0 and counted.stdout.strip() == "1", counted.stderr
        refused = _outside(["-m", "flocks.scene_data", "call", "count", '{"scene": "drill"}'], bare)
        assert refused.returncode == 1 and refused.stderr.startswith("invalid_argument: count:")
        wrong = {**bare, client_module.URL_ENV: url, client_module.TOKEN_ENV: "wrong"}
        denied = _outside(["-m", "flocks.scene_data", "call", "count", '{"scene": "drill", "collection": "r"}'], wrong)
        assert denied.returncode == 1 and denied.stderr.startswith("unauthenticated:")
        (tmp_path / "data" / "scene_data_endpoint.json").unlink()
        missing = _outside(["-m", "flocks.scene_data", "call", "count", '{"scene": "drill", "collection": "r"}'], bare)
        assert missing.returncode == 1 and "is Flocks running?" in missing.stderr
    finally:
        instance.should_exit = True
        thread.join(timeout=10)


def test_sw8_public_only_for_post():
    from flocks.server.auth import auth_middleware_exempt

    assert auth_middleware_exempt("/api/scene-data/rpc", "POST")
    assert not auth_middleware_exempt("/api/scene-data/rpc", "GET")
    assert not auth_middleware_exempt("/api/scene-data/rpc/x", "POST")


def test_sw14_answers_only_calls_made_to_127_0_0_1(endpoint):
    """Only a program on this machine calling 127.0.0.1 straight is answered, whatever token it holds."""
    token = os.environ[client_module.TOKEN_ENV]

    def post(peer, base="http://127.0.0.1:18765", headers=None, auth=True):
        sent = {"Authorization": f"Bearer {token}"} if auth else {}
        with TestClient(endpoint.app, base_url=base, client=(peer, 50000), raise_server_exceptions=False) as caller:
            return caller.post("/api/scene-data/rpc", json={"method": "collections", "params": {"scene": "s"}},
                               headers={**sent, **(headers or {})})

    for peer in ("127.0.0.1", "::ffff:127.0.0.1"):
        assert post(peer).json() == {"result": []}, peer
    refused = {
        "this machine, to its LAN address": post("192.168.1.10", base="http://192.168.1.10:18765"),
        "loopback, to the LAN address": post("127.0.0.1", base="http://192.168.1.10:18765"),
        "another loopback address": post("127.0.0.2", base="http://127.0.0.2:18765"),
        "IPv6 loopback": post("::1"),
        "another machine": post("192.168.1.20", base="http://192.168.1.10:18765"),
        "another machine, to loopback": post("192.168.1.20"),
        "another machine, no token": post("192.168.1.20", auth=False),
        "not an address": post("testclient"),
        "through a proxy": post("127.0.0.1", headers={"X-Forwarded-For": "203.0.113.9"}),
        "through a proxy, real ip": post("127.0.0.1", headers={"X-Real-IP": "203.0.113.9"}),
        "through a proxy, forwarded": post("127.0.0.1", headers={"Forwarded": "for=203.0.113.9"}),
        "through a proxy, proto only": post("127.0.0.1", headers={"X-Forwarded-Proto": "https"}),
    }
    for case, answer in refused.items():
        assert answer.status_code == 403, case
        assert answer.json()["error"]["code"] == "forbidden", case
        assert token not in answer.text, case


@pytest.mark.parametrize(("host", "url"), [
    ("0.0.0.0", "http://127.0.0.1:18765/api/scene-data/rpc"),
    ("127.0.0.1", "http://127.0.0.1:18765/api/scene-data/rpc"),
    ("localhost", "http://127.0.0.1:18765/api/scene-data/rpc"),
    ("", "http://127.0.0.1:18765/api/scene-data/rpc"),
    ("192.168.1.10", None),
    ("::", None),
    ("::1", None),
])
def test_sw15_hands_out_only_the_127_0_0_1_url(monkeypatch, host, url):
    monkeypatch.setenv("_FLOCKS_SERVER_PORT", "18765")
    monkeypatch.setenv("_FLOCKS_SERVER_HOST", host)
    assert server.server_url() == url


@pytest.mark.parametrize(("explicit", "url"), [
    ("http://127.0.0.1:9000/", "http://127.0.0.1:9000/api/scene-data/rpc"),
    ("http://127.0.0.1:9000/flocks", "http://127.0.0.1:9000/flocks/api/scene-data/rpc"),
    ("http://127.0.0.1:9000/flocks/", "http://127.0.0.1:9000/flocks/api/scene-data/rpc"),
    ("http://127.0.0.1:notaport", None),
    ("http://127.0.0.1:99999", None),
    ("https://flocks.example.com", None),
    ("http://192.168.1.10:9000", None),
    ("", None),
])
def test_sw15_without_the_port_only_a_127_0_0_1_server_url(monkeypatch, explicit, url):
    monkeypatch.delenv("_FLOCKS_SERVER_PORT", raising=False)
    monkeypatch.setenv("FLOCKS_SERVER_URL", explicit)
    assert server.server_url() == url


async def test_sw9_a_page_calls_it_and_catches_its_errors_through_ctx(store, tmp_path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from flocks.contracts.webui.api_runtime import WebUIPageApiRuntime
    from flocks.contracts.webui.store import WebUIPagesStore

    monkeypatch.setenv("FLOCKS_CONTRACTS_WEBUI_ROOT", str(tmp_path / "webui_pages"))
    pages = WebUIPagesStore()
    pages.create_page(page_id="drill-home", title="演练")
    pages.save_source_file("drill-home", "api/routes.yaml",
                           "routes:\n  - method: POST\n    path: /notes\n    handler: handlers.add\n")
    pages.save_source_file("drill-home", "api/handlers.py", (
        "async def add(ctx, request):\n"
        "    db = ctx.services.scene_data.scene('drill')\n"
        "    body = await request.json()\n"
        "    try:\n"
        "        db.insert('notes', {'id': body['id']})\n"
        "    except ctx.services.scene_data.Conflict as exc:\n"
        "        return {'taken': str(exc)}\n"
        "    except db.InvalidArgument as exc:\n"
        "        return {'invalid': exc.code}\n"
        "    return {'count': db.count('notes')}\n"
    ))
    runtime = WebUIPageApiRuntime(pages)
    app = FastAPI()

    @app.post("/pages/{page_id}/api/{api_path:path}")
    async def _dispatch(page_id: str, api_path: str, request: Request):
        return await runtime.dispatch(page_id, api_path, request, {"role": "admin"})

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/pages/drill-home/api/notes", json={"id": "a"})).json() == {"count": 1}
        assert (await client.post("/pages/drill-home/api/notes", json={"id": "a"})).json() == {
            "taken": "conflict: id 'a' already exists in 'notes'"}
        assert (await client.post("/pages/drill-home/api/notes", json={"id": ""})).json() == {"invalid": "invalid_argument"}


# Values in-process calls refuse, which encoding them as JSON would quietly change.
_CHANGED_BY_JSON = [{1: "numeric", "1": "text"}, {"day": __import__("datetime").date(2026, 12, 5)}, {"s": "\ud800"}]


def test_sw10_over_http_a_call_is_checked_before_it_is_sent(store, monkeypatch):
    from flocks.scene_data.client import HttpTransport, LocalTransport, SceneDataClient
    from flocks.scene_data.protocol import InvalidArgument

    sent = []

    class _Answer:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"result": "k"}'

    class _Opener:
        def open(self, request, timeout=None):
            sent.append(request.data)
            return _Answer()

    monkeypatch.setattr(client_module, "_opener", None)
    monkeypatch.setattr(client_module.urllib.request, "build_opener", lambda *handlers: _Opener())
    local = SceneDataClient(LocalTransport(store))
    http = SceneDataClient(HttpTransport("http://127.0.0.1:9/api/scene-data/rpc", "t"))
    for record in _CHANGED_BY_JSON:
        with pytest.raises(InvalidArgument):
            local.insert("s", "c", record)
        with pytest.raises(InvalidArgument):
            http.insert("s", "c", record)
    assert sent == []
    assert http.insert("s", "c", {"id": "k", "a": [1, 2.5], "b": {"c": "中"}}) == "k"
    params = {"scene": "s", "collection": "c", "records": {"id": "k", "a": [1, 2.5], "b": {"c": "中"}}}
    assert sent == [json.dumps({"method": "insert", "params": params}, ensure_ascii=False,
                               separators=(",", ":")).encode("utf-8")]


def test_sw16_over_http_the_opener_is_built_once(monkeypatch):
    import urllib.request

    from flocks.scene_data.client import HttpTransport, SceneDataClient

    built = []

    class _Answer:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"result": 1}'

    class _Opener:
        def open(self, request, timeout=None):
            return _Answer()

    def build(*handlers):
        built.append(handlers)
        return _Opener()

    monkeypatch.setattr(client_module, "_opener", None)
    monkeypatch.setattr(client_module.urllib.request, "build_opener", build)
    url = "http://127.0.0.1:9/api/scene-data/rpc"
    same = SceneDataClient(HttpTransport(url, "t"))
    assert same.count("s", "c") == 1 and same.count("s", "c") == 1
    # A new transport for a call too, as the module's scene_data makes when it is given none.
    assert SceneDataClient(HttpTransport(url, "t")).count("s", "c") == 1
    assert len(built) == 1
    assert len(built[0]) == 1 and isinstance(built[0][0], urllib.request.ProxyHandler) and built[0][0].proxies == {}


def test_sw11_an_isolated_nodes_call_is_checked_before_it_is_sent(store):
    for record in ("{1: 'numeric', '1': 'text'}", "{'day': __import__('datetime').date(2026, 12, 5)}"):
        with pytest.raises(NodeExecutionError, match="invalid_argument"):
            HostProcessPythonExecRuntime().execute(f"scene_data.insert('drill', 'r', {record})", {})
    assert store.call("count", {"scene": "drill", "collection": "r", "where": None, "group_by": None}) == {"count": 0}


@pytest.mark.parametrize("runtime", [PythonExecRuntime, HostProcessPythonExecRuntime])
def test_sw12_a_nodes_batch_too_big_to_answer_is_not_done(store, runtime):
    big = [{"id": f"b{i}", "text": "x" * 600_000} for i in range(4)]  # 2.4 MB: over the bridge's 2 MiB too
    store.call("insert", {"scene": "drill", "collection": "big", "records": [
        {"id": r["id"], "data": {**r, "_created_at": 1, "_updated_at": 1}} for r in big], "now": 1})
    code = ("scene_data.batch('drill', [{'method': 'insert', 'collection': 'state', 'records': {'id': 's1'}},"
            " {'method': 'find', 'collection': 'big'}])")
    with pytest.raises(NodeExecutionError, match="too_large"):
        runtime().execute(code, {})
    assert store.call("get", {"scene": "drill", "collection": "state", "id": "s1"}) == {"record": None}
    small = ("outputs['n'] = len(scene_data.batch('drill', [{'method': 'insert', 'collection': 'state', 'records': {'id': 's1'}},"
             " {'method': 'find', 'collection': 'big', 'fields': ['id']}]))")
    assert runtime().execute(small, {})[0]["n"] == 2


def test_sw13_an_isolated_nodes_batch_fits_the_bridge_the_workflow_set(store):
    # metadata.runtime.process_rpc_max_response_bytes lowers the bridge an isolated node answers through.
    store.call("insert", {"scene": "drill", "collection": "big", "records": [
        {"id": "b", "data": {"id": "b", "text": "x" * 110_000, "_created_at": 1, "_updated_at": 1}}], "now": 1})
    store.call("insert", {"scene": "drill", "collection": "log", "records": [
        {"id": "old", "data": {"id": "old", "_created_at": 1, "_updated_at": 1}}], "now": 1})
    runtime = HostProcessPythonExecRuntime(rpc_max_response_bytes=100_000)
    code = ("scene_data.batch('drill', [{'method': 'delete', 'collection': 'log', 'id': 'old'},"
            " {'method': 'find', 'collection': 'big'}])")
    with pytest.raises(NodeExecutionError, match="too_large"):
        runtime.execute(code, {})
    assert store.call("get", {"scene": "drill", "collection": "log", "id": "old"})["record"] is not None
    small = ("outputs['n'] = len(scene_data.batch('drill', [{'method': 'delete', 'collection': 'log', 'id': 'old'},"
             " {'method': 'find', 'collection': 'big', 'fields': ['id']}]))")
    assert runtime.execute(small, {})[0]["n"] == 2
    assert store.call("get", {"scene": "drill", "collection": "log", "id": "old"}) == {"record": None}
