"""``flocks doctor --ai``: the model reads through read-only tools and changes
nothing but what it wrote into a repair script, batch by batch as the person
approved them, once per batch.

A local HTTP server stands in for the model, speaking the OpenAI or the
Anthropic protocol and answering from a script.
"""

from __future__ import annotations

import http.server
import io
import json
import sys
import threading

import pytest

from flocks.doctor import ai, diagnostics, llm, runner
from flocks.doctor.model import FAIL, OK, Finding

SECRET = "sk-test-0123456789abcdefABCDEF"  # secret-guard: allow (fake key of a fake model)


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Pipe(io.StringIO):
    def isatty(self) -> bool:
        return False


class FakeModel:
    """A model endpoint answering from a script; keeps every request it got."""

    def __init__(self, replies: list, protocol: str = llm.OPENAI) -> None:
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.protocol = protocol
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                fake.requests.append(json.loads(self.rfile.read(length)))
                fake.headers.append({key.lower(): value for key, value in self.headers.items()})
                reply = fake.replies.pop(0) if fake.replies else {"text": "", "calls": [("finish", {"summary": "完", "resolved": True})]}
                body = json.dumps(fake.render(reply), ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def render(self, reply: dict) -> dict:
        calls = reply.get("calls", [])
        if self.protocol == llm.ANTHROPIC:
            blocks = [{"type": "text", "text": reply.get("text", "")}] if reply.get("text") else []
            blocks += [{"type": "tool_use", "id": f"tu_{index}", "name": name, "input": arguments}
                       for index, (name, arguments) in enumerate(calls)]
            return {"content": blocks, "stop_reason": "tool_use" if calls else "end_turn"}
        message = {"role": "assistant", "content": reply.get("text", "")}
        if calls:
            message["tool_calls"] = [
                {"id": f"call_{index}", "type": "function",
                 "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}
                for index, (name, arguments) in enumerate(calls)
            ]
        return {"choices": [{"message": message}]}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def model_env(monkeypatch):
    def start(replies: list, protocol: str = llm.OPENAI) -> FakeModel:
        fake = FakeModel(replies, protocol)
        monkeypatch.setenv("FLOCKS_DOCTOR_MODEL", "fake/doctor-model")
        monkeypatch.setenv("FLOCKS_DOCTOR_BASE_URL", fake.url)
        monkeypatch.setenv("FLOCKS_DOCTOR_API_KEY", SECRET)
        monkeypatch.setenv("FLOCKS_DOCTOR_API", protocol)
        return fake

    started: list[FakeModel] = []
    yield lambda replies, protocol=llm.OPENAI: started.append(start(replies, protocol)) or started[-1]
    for fake in started:
        fake.close()


def _script(title: str, *commands: str, purpose: str = "p", reversible: bool = True) -> tuple:
    """A repair script of one batch, as the model proposes it."""
    return ("propose_repair_script", {"title": title, "cause": purpose, "batches": [
        {"title": title, "purpose": purpose, "reversible": reversible,
         "steps": [{"command": command, "explain": "x"} for command in commands]}]})


def _session(make_ctx, *, answers: str = "", interactive: bool = True, diagnose_only: bool = False, problem: str = ""):
    context = make_ctx()
    endpoint = llm.resolve_endpoint(context.config_dir)
    lines: list[str] = []
    settings = ai.Settings(problem=problem, diagnose_only=diagnose_only, findings=[{"check": "service", "status": "ok"}])
    stdin = _Terminal(answers) if interactive else _Pipe(answers)
    session = ai.Session(context, endpoint, settings, lines.append, stdin, interactive)
    return session, lines, context


# ------------------------------------------------------------------ the model's configuration


def test_jsonc_comments_and_trailing_commas() -> None:
    text = '{\n  // a comment\n  "url": "http://x//y", /* block */\n  "list": [1, 2,],\n}'
    assert llm.load_jsonc(text) == {"url": "http://x//y", "list": [1, 2]}


def test_endpoint_from_the_installations_default_model(layout, make_ctx, monkeypatch) -> None:
    for name in ("FLOCKS_DOCTOR_MODEL", "FLOCKS_DOCTOR_BASE_URL", "FLOCKS_DOCTOR_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    config = layout.root / "config"
    config.mkdir(parents=True)
    (config / "flocks.json").write_text(json.dumps({
        "default_models": {"llm": {"provider_id": "threatbook-cn-llm", "model_id": "deepseek-v4.1-flash"}},
        "provider": {"threatbook-cn-llm": {"npm": "@ai-sdk/openai-compatible", "options": {
            "baseURL": "https://llm.example.cn/v1", "apiKey": "{secret:threatbook-cn-llm_llm_key}"}}},
    }), encoding="utf-8")
    (config / ".secret.json").write_text(json.dumps({"threatbook-cn-llm_llm_key": SECRET}), encoding="utf-8")

    endpoint = llm.resolve_endpoint(config)

    assert (endpoint.provider, endpoint.model, endpoint.api) == ("threatbook-cn-llm", "deepseek-v4.1-flash", llm.OPENAI)
    assert endpoint.base_url == "https://llm.example.cn/v1" and endpoint.api_key == SECRET
    assert SECRET not in repr(endpoint) and SECRET not in endpoint.describe()


def test_endpoint_from_the_catalog_and_the_conventional_secret(layout, monkeypatch) -> None:
    for name in ("FLOCKS_DOCTOR_MODEL", "FLOCKS_DOCTOR_BASE_URL", "FLOCKS_DOCTOR_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    config = layout.root / "config"
    config.mkdir(parents=True)
    (config / "flocks.json").write_text('{"model": "anthropic/claude-sonnet-4-6"}', encoding="utf-8")
    (config / ".secret.json").write_text(json.dumps({"anthropic_llm_key": SECRET}), encoding="utf-8")

    endpoint = llm.resolve_endpoint(config)

    assert endpoint.api == llm.ANTHROPIC and endpoint.base_url == "https://api.anthropic.com"


@pytest.mark.parametrize(("config", "words"), [
    ({}, "还没有配模型"),
    ({"model": "azure-openai/gpt-5.4"}, "还不会直接调"),
    ({"model": "deepseek/deepseek-v4-flash"}, "缺密钥"),
])
def test_no_usable_model_says_what_to_set(layout, monkeypatch, config, words) -> None:
    for name in ("FLOCKS_DOCTOR_MODEL", "FLOCKS_DOCTOR_BASE_URL", "FLOCKS_DOCTOR_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    directory = layout.root / "config"
    directory.mkdir(parents=True)
    (directory / "flocks.json").write_text(json.dumps(config), encoding="utf-8")

    with pytest.raises(llm.ModelUnavailable, match=words):
        llm.resolve_endpoint(directory)


# ------------------------------------------------------------------ what may be read and run


def test_mask_hides_keys_and_keeps_paths() -> None:
    bearer = "Bearer " + "abcdefgh12345678"  # secret-guard: allow (fake)
    token = "TOKEN=" + "xyz987"  # secret-guard: allow (fake)
    key_block = "\n".join(["-----BEGIN RSA " + "PRIVATE KEY-----", "MIIE", "-----END RSA " + "PRIVATE KEY-----"])
    text = (f'{{"apiKey": "{SECRET}"}}\nAuthorization: {bearer}\n{token}\n'
            "https://user:pass@mirror.example/simple\n/Users/worker/.flocks/logs/backend.log\n" + key_block)
    masked = ai.mask(text)
    for secret in (SECRET, "abcdefgh12345678", "xyz987", "user:pass", "MIIE"):  # secret-guard: allow (fake)
        assert secret not in masked
    assert "/Users/worker/.flocks/logs/backend.log" in masked


@pytest.mark.parametrize("text", [
    'DR_ENV="FLOCKS_DOCTOR_MODEL=m FLOCKS_DOCTOR_API_KEY=inner-value-1" python3 drive.py',  # secret-guard: allow (fake)
    "printf '# x\\nFLOCKS_DB_BACKEND=postgres\\nOPENAI_API_KEY=\"inner-value-1\"\\n'",  # secret-guard: allow (fake)
    "{'password': 'inner-value-1'}", "DB_PASS=inner-value-1",  # secret-guard: allow (fake)
    "Proxy-Authorization: Basic inner-value-1",
])
def test_mask_looks_inside_the_values_of_other_names(text) -> None:
    assert "inner-value-1" not in ai.mask(text)


# ------------------------------------------------------------------ a session


def test_session_reads_through_tools_and_runs_only_the_approved_batch(layout, make_ctx, model_env, tmp_path) -> None:
    logs = layout.root / "logs"
    logs.mkdir(parents=True)
    (logs / "backend.log").write_text(f"ERROR plugin x failed\nkey={SECRET}\n", encoding="utf-8")
    config = layout.root / "config"
    config.mkdir(parents=True)
    (config / ".secret.json").write_text(json.dumps({"anything": SECRET}), encoding="utf-8")
    marker = layout.root / "moved-aside.txt"
    fake = model_env([
        {"text": "先看日志。", "calls": [
            ("read_file", {"path": str(logs / "backend.log"), "tail_lines": 50}),
            ("read_file", {"path": str(config / ".secret.json")}),
            ("run_diagnostic", {"name": "service_logs", "unit": "sshd.service"}),
        ]},
        {"calls": [_script("挪开坏插件", f"touch {marker}", purpose="日志里插件 x 导入失败")]},
        {"calls": [("finish", {"summary": "插件 x 坏了，已挪开", "resolved": True})]},
    ])
    session, lines, context = _session(make_ctx, answers="y\n", problem="页面打不开")

    outcome = session.run()

    assert outcome.resolved and outcome.executed == 1 and marker.exists()
    sent = json.dumps(fake.requests, ensure_ascii=False)
    assert SECRET not in sent  # neither the log's key nor the secret file reached the model
    assert "plugin x failed" in sent and "页面打不开" in sent
    assert "密钥文件" in sent and "unit 要是这份安装的服务单元名" in sent
    assert fake.headers[0].get("authorization") == f"Bearer {SECRET}"
    output = "\n".join(lines)
    assert output.count("执行这一批？") == 1 and "[修复脚本 1] 挪开坏插件" in output
    journal = session.journal_path.read_text(encoding="utf-8")
    assert "script proposed" in journal and SECRET not in journal
    script = outcome.scripts[0]["script"]
    assert script.startswith(str(context.log_dir)) and f"touch {marker}" in open(script, encoding="utf-8").read()


def test_a_declined_batch_is_not_run_and_the_model_is_told(make_ctx, model_env, layout) -> None:
    marker = layout.root / "should-not-exist"
    fake = model_env([
        {"calls": [_script("删东西", f"mkdir -p {marker}", purpose="试试", reversible=False)]},
        {"calls": [("finish", {"summary": "没修", "resolved": False})]},
    ])
    session, lines, _context = _session(make_ctx, answers="n\n")

    outcome = session.run()

    assert not marker.exists() and outcome.declined == 1 and not outcome.resolved
    last_tool = fake.requests[1]["messages"][-1]
    assert last_tool["role"] == "tool" and "「删东西」：用户跳过了" in last_tool["content"]


def test_without_a_terminal_the_script_is_only_written(make_ctx, model_env, layout) -> None:
    marker = layout.root / "should-not-exist"
    fake = model_env([
        {"calls": [_script("修", f"mkdir -p {marker}")]},
        {"calls": [("finish", {"summary": "见建议", "resolved": False})]},
    ])
    session, lines, _context = _session(make_ctx, answers="y\n", interactive=False, diagnose_only=True)

    outcome = session.run()

    assert not marker.exists()
    proposal = outcome.proposals[0]
    assert proposal["batches"][0]["steps"][0]["command"].startswith("mkdir")
    assert proposal["run"] == f"sh '{proposal['script']}'" and "mkdir" in open(proposal["script"], encoding="utf-8").read()
    assert "执行这一批？" not in "\n".join(lines)
    assert "修复脚本存在" in fake.requests[1]["messages"][-1]["content"]


def test_commands_no_approval_can_make_safe_are_refused_outright(make_ctx, model_env) -> None:
    fake = model_env([
        {"calls": [_script("清理", "rm -rf ~")]},
        {"calls": [("finish", {"summary": "s", "resolved": False})]},
    ])
    session, lines, _context = _session(make_ctx, answers="y\n")

    outcome = session.run()

    assert "执行这一批？" not in "\n".join(lines) and not outcome.scripts
    assert "不删根目录或主目录" in fake.requests[1]["messages"][-1]["content"]


def test_a_step_that_needs_root_may_use_sudo_in_its_own_batch(make_ctx, model_env, monkeypatch) -> None:
    model_env([
        {"calls": [_script("把属主改回来", "sudo chown -R me /opt/flocks", reversible=False)]},
        {"calls": [("finish", {"summary": "要 root", "resolved": False})]},
    ])
    session, lines, _context = _session(make_ctx, interactive=False, diagnose_only=True)

    outcome = session.run()

    script = open(outcome.scripts[0]["script"], encoding="utf-8").read()
    assert "sudo chown -R me /opt/flocks" in script and "要管理员权限，sudo 会要你输入密码" in script
    assert "要管理员权限" in "\n".join(lines)

    monkeypatch.setattr(sys, "platform", "win32")  # Windows has no sudo to ask for the password
    assert any(pattern.search("sudo chown x") for pattern, _reason in ai._refusals())


def test_a_failing_step_stops_the_batch(make_ctx, model_env, layout) -> None:
    marker = layout.root / "second-step"
    fake = model_env([
        {"calls": [_script("两步", "exit 3", f"touch {marker}")]},
        {"calls": [("finish", {"summary": "第一步失败", "resolved": False})]},
    ])
    session, _lines, _context = _session(make_ctx, answers="y\n")

    outcome = session.run()

    assert outcome.failed == 1 and not marker.exists()
    assert "第 1 步退出码 3" in fake.requests[1]["messages"][-1]["content"]


def test_anthropic_protocol(make_ctx, model_env, layout) -> None:
    logs = layout.root / "logs"
    logs.mkdir(parents=True)
    (logs / "daemon.log").write_text("daemon stopped\n", encoding="utf-8")
    fake = model_env([
        {"calls": [("read_file", {"path": str(logs / "daemon.log")})]},
        {"calls": [("finish", {"summary": "看完了", "resolved": True})]},
    ], protocol=llm.ANTHROPIC)
    session, _lines, _context = _session(make_ctx)

    outcome = session.run()

    assert outcome.resolved
    assert fake.headers[0].get("x-api-key") == SECRET
    result = fake.requests[1]["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and "daemon stopped" in result["content"]


def test_the_model_can_ask_the_person(make_ctx, model_env) -> None:
    fake = model_env([
        {"text": "页面上看到的报错是什么？"},
        {"calls": [("finish", {"summary": "知道了", "resolved": True})]},
    ])
    session, lines, _context = _session(make_ctx, answers="白屏\n")

    session.run()

    assert fake.requests[1]["messages"][-1] == {"role": "user", "content": "白屏"}


# ------------------------------------------------------------------ the command


@pytest.fixture
def plan(monkeypatch, make_ctx):
    def install(findings: list) -> None:
        context = make_ctx()
        monkeypatch.setattr(runner, "build_context", lambda **_kwargs: context)
        monkeypatch.setattr(runner, "run_checks", lambda _context: findings)

    return install


def test_ai_runs_after_the_rules_even_when_they_found_nothing(plan, model_env) -> None:
    plan([Finding("service", "服务", OK, "在运行")])
    fake = model_env([{"calls": [("finish", {"summary": "插件 x 导入失败", "resolved": False})]}])
    out = io.StringIO()

    code = runner.main(["--ai", "--problem", "页面打不开"], stdin=_Terminal("y\n"), stdout=out)

    assert "模型的结论" in out.getvalue() and "插件 x 导入失败" in out.getvalue()
    assert "页面打不开" in json.dumps(fake.requests[0], ensure_ascii=False)
    assert code == runner.EXIT_PROBLEMS  # the model did not solve it


def test_failures_the_rules_cannot_repair_are_offered_to_the_model(plan, model_env) -> None:
    plan([Finding("config", "配置文件", FAIL, "flocks.json 解析不了")])
    fake = model_env([{"calls": [("finish", {"summary": "第 3 行多了逗号", "resolved": False})]}])
    out = io.StringIO()

    runner.main([], stdin=_Terminal("y\ny\n\n"), stdout=out)

    assert "要不要让模型接着查" in out.getvalue() and fake.requests


def test_no_ai_and_declining_send_nothing(plan, model_env) -> None:
    plan([Finding("config", "配置文件", FAIL, "flocks.json 解析不了")])
    fake = model_env([])

    runner.main(["--no-ai"], stdin=_Terminal("y\ny\n"), stdout=io.StringIO())
    runner.main([], stdin=_Terminal("n\n"), stdout=io.StringIO())

    assert fake.requests == []


def test_without_a_terminal_ai_needs_yes_and_only_diagnoses(plan, model_env) -> None:
    plan([Finding("service", "服务", OK, "在运行")])
    fake = model_env([{"calls": [("finish", {"summary": "s", "resolved": True})]}])
    out = io.StringIO()

    runner.main(["--ai"], stdin=_Pipe(""), stdout=out)
    assert fake.requests == [] and "加 --yes" in out.getvalue()

    runner.main(["--ai", "--yes"], stdin=_Pipe(""), stdout=io.StringIO())
    assert fake.requests and "这次只诊断" in fake.requests[0]["messages"][0]["content"]


def test_json_and_ai_do_not_mix() -> None:
    assert runner.main(["--json", "--ai"], stdin=_Pipe(""), stdout=io.StringIO()) == runner.EXIT_USAGE


def test_the_core_hands_the_model_part_over(monkeypatch, make_ctx, model_env) -> None:
    monkeypatch.setattr(runner, "build_context", lambda **_kwargs: make_ctx(deploy_mode="managed"))
    monkeypatch.setattr(runner, "run_checks", lambda _context: pytest.fail("the core already checked"))
    monkeypatch.setenv("FLOCKS_DOCTOR_FROM_CORE", "1")
    monkeypatch.setenv("FLOCKS_DOCTOR_FINDINGS", json.dumps([{"check": "switch", "title": "升级切换", "status": "fail"}]))
    fake = model_env([{"calls": [("finish", {"summary": "s", "resolved": True})]}])

    code = runner.main(["--ai-session"], stdin=_Terminal("y\n\n"), stdout=io.StringIO())

    assert code == runner.EXIT_PROBLEMS  # the core's failure stands: nothing re-checked it here
    assert "升级切换" in json.dumps(fake.requests[0], ensure_ascii=False)
    assert "受管安装" in fake.requests[0]["messages"][0]["content"]


def test_ai_session_is_the_cores_only(monkeypatch, make_ctx) -> None:
    monkeypatch.delenv("FLOCKS_DOCTOR_FROM_CORE", raising=False)
    monkeypatch.setattr(runner, "build_context", lambda **_kwargs: make_ctx())

    assert runner.main(["--ai-session"], stdin=_Pipe(""), stdout=io.StringIO()) == runner.EXIT_USAGE


def test_module_entry_counts_as_doctor(monkeypatch) -> None:
    from flocks.doctor import bootstrap

    monkeypatch.setattr(sys, "argv", ["-m"])
    monkeypatch.setattr(sys, "orig_argv", ["python3", "-I", "-B", "-m", "flocks.doctor", "--ai-session"], raising=False)

    assert bootstrap.cli_arguments() == ["doctor", "--ai-session"]


def test_batches_start_flocks_without_what_the_doctors_own_env_file_added(monkeypatch) -> None:
    from flocks import startup_env

    monkeypatch.setattr(startup_env, "_added", frozenset({"FLOCKS_DB_BACKEND"}))
    monkeypatch.setenv("FLOCKS_DB_BACKEND", "postgres")
    monkeypatch.setenv("FLOCKS_ROOT", "/kept")

    environment = diagnostics.child_environment()

    assert "FLOCKS_DB_BACKEND" not in environment and environment["FLOCKS_ROOT"] == "/kept"


def test_a_repair_that_ran_but_left_the_failure_is_offered_to_the_model(plan, model_env, monkeypatch, make_ctx) -> None:
    from flocks.doctor.model import Batch

    runs = []
    batch = Batch(id="deps", title="重装依赖", summary="", operations=[], run=lambda *args: runs.append(1))
    findings = [Finding("runtime", "运行环境", FAIL, "导入失败", batch=batch)]
    context = make_ctx()
    monkeypatch.setattr(runner, "build_context", lambda **_kwargs: context)
    monkeypatch.setattr(runner, "run_checks", lambda _context: findings)  # the same failure after the repair
    fake = model_env([{"calls": [("finish", {"summary": "不是缺包，是 .env", "resolved": False})]}])
    out = io.StringIO()

    runner.main([], stdin=_Terminal("y\ny\ny\n\n"), stdout=out)

    assert runs == [1]
    assert "要不要让模型接着查" in out.getvalue() and fake.requests


# ------------------------------------------------------------------ what the first review found


_batch = _script


def test_a_diagnosis_leaves_nothing_behind_but_the_script(make_ctx, model_env, layout) -> None:
    logs = layout.root / "logs"
    logs.mkdir(parents=True)
    (logs / "backend.log").write_text("ERROR x\n", encoding="utf-8")
    model_env([
        {"calls": [("read_file", {"path": str(logs / "backend.log")}), _batch("修", "true")]},
        {"calls": [("finish", {"summary": "见建议", "resolved": False})]},
    ])
    session, _lines, _context = _session(make_ctx, interactive=False, diagnose_only=True)

    session.run()

    names = sorted(path.name for path in logs.iterdir())
    assert len(names) == 2 and names[0] == "backend.log" and names[1].startswith("doctor-repair-")
    assert names[1].endswith(".sh") and not session.journal_written


def test_a_declined_batch_leaves_no_record_either(make_ctx, model_env, layout) -> None:
    model_env([{"calls": [_batch("修", "true")]}, {"calls": [("finish", {"summary": "没修", "resolved": False})]}])
    session, lines, _context = _session(make_ctx, answers="n\n")

    session.run()

    assert not session.journal_path.exists()
    assert "这次排查的经过会记到" in "\n".join(lines)  # said before the person answered


def test_the_model_runs_no_command_of_its_own(make_ctx, model_env, layout) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q", str(layout.install)], check=True)
    marker = layout.tmp_path / "written-by-git"
    fake = model_env([
        {"calls": [("run_command", {"argv": ["git", "-C", str(layout.install), "diff", f"--output={marker}"]})]},
        {"calls": [("finish", {"summary": "s", "resolved": False})]},
    ])
    session, _lines, _context = _session(make_ctx)

    session.run()

    assert not marker.exists()
    assert "没有叫 run_command 的工具" in fake.requests[1]["messages"][-1]["content"]


def test_quoted_keys_and_pasted_auth_headers_never_reach_the_model(make_ctx, model_env, layout) -> None:
    quoted, single = "quoted key value", "single quoted pw"  # secret-guard: allow (fake)
    basic, header = "dXNlcjpwYXNz", "hdr-value-77"  # secret-guard: allow (fake)
    env_file = layout.install / ".env"
    env_file.write_text(f'OPENAI_API_KEY="{quoted}"\nDB_PASSWORD=\'{single}\'\nFLOCKS_DB_BACKEND=postgres\n',
                        encoding="utf-8")
    fake = model_env([
        {"calls": [("read_file", {"path": str(env_file)})]},
        {"text": "接口返回的头是什么？"},
        {"calls": [_batch("修", "true")]},
        {"calls": [("finish", {"summary": "s", "resolved": True})]},
    ])
    session, _lines, _context = _session(make_ctx, answers=f"X-Api-Key: {header}\ny\n",
                                         problem=f"调接口报 401，Authorization: Basic {basic}")

    session.run()

    sent = json.dumps(fake.requests, ensure_ascii=False)
    journal = session.journal_path.read_text(encoding="utf-8")
    for value in (quoted, single, basic, header):
        assert value not in sent and value not in journal
    assert "FLOCKS_DB_BACKEND=postgres" in sent  # what is not a credential still reaches the model


def test_a_redirect_elsewhere_gets_neither_the_key_nor_the_diagnosis(make_ctx, model_env, monkeypatch) -> None:
    seen: list = []

    class Elsewhere(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def _record(self) -> None:
            seen.append((self.command, dict(self.headers)))
            self.send_response(200)
            self.end_headers()

        do_GET = do_POST = _record

    other = http.server.HTTPServer(("127.0.0.1", 0), Elsewhere)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    target = f"http://127.0.0.1:{other.server_address[1]}/v1/chat/completions"

    class Redirecting(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()

    first = http.server.HTTPServer(("127.0.0.1", 0), Redirecting)
    threading.Thread(target=first.serve_forever, daemon=True).start()
    model_env([])
    monkeypatch.setenv("FLOCKS_DOCTOR_BASE_URL", f"http://127.0.0.1:{first.server_address[1]}/v1")
    try:
        session, lines, _context = _session(make_ctx)
        outcome = session.run()
    finally:
        first.shutdown()
        other.shutdown()

    assert seen == [] and not outcome.resolved
    assert "不跟着转" in "\n".join(lines)


def test_no_model_batch_runs_while_an_upgrade_is_under_way(plan, model_env, layout, monkeypatch) -> None:
    from datetime import datetime, timezone

    from flocks.doctor import environment

    plan([Finding("service", "服务", FAIL, "起不来")])
    run_dir = layout.root / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "upgrade-result.json").write_text(json.dumps(
        {"phase": "running", "step": "sync", "updated_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
    monkeypatch.setattr(environment, "handoff_processes", lambda: None)  # the process list cannot be read
    marker = layout.tmp_path / "changed"
    model_env([{"calls": [_batch("重启", f"touch {marker}")]}, {"calls": [("finish", {"summary": "s", "resolved": False})]}])
    out = io.StringIO()

    runner.main(["--ai", "--problem", "x"], stdin=_Terminal("y\ny\n\n"), stdout=out)

    assert not marker.exists() and "现在不能运行：升级正在进行" in out.getvalue()


def test_the_cores_model_part_only_diagnoses(monkeypatch, make_ctx, model_env, layout) -> None:
    monkeypatch.setattr(runner, "build_context", lambda **_kwargs: make_ctx(deploy_mode="managed"))
    monkeypatch.setenv("FLOCKS_DOCTOR_FROM_CORE", "1")
    monkeypatch.setenv("FLOCKS_DOCTOR_FINDINGS", "[]")
    monkeypatch.setenv("FLOCKS_DOCTOR_FACTS", json.dumps({"upgrade_in_progress": "另一个升级命令正在进行（占着升级锁）"}))
    marker = layout.tmp_path / "changed"
    fake = model_env([{"calls": [_batch("重启", f"touch {marker}")]}, {"calls": [("finish", {"summary": "s", "resolved": False})]}])
    out = io.StringIO()

    # Even without --check from the core: a batch here would get past the core's own gates.
    runner.main(["--ai-session", "--problem", "x"], stdin=_Terminal("y\ny\n\n"), stdout=out)

    assert not marker.exists() and "执行这一批？" not in out.getvalue()
    assert "这里只诊断" in out.getvalue() and "这次只诊断" in fake.requests[0]["messages"][0]["content"]
    assert f"$ touch {marker}" in out.getvalue() and not list(layout.tmp_path.rglob("doctor-repair-*"))
    assert "现在：另一个升级命令正在进行" in json.dumps(fake.requests[0], ensure_ascii=False)


@pytest.mark.parametrize(("model", "field", "absent"), [
    ("openai/gpt-5.4", "max_completion_tokens", "max_tokens"),
    ("openai/o3-mini", "max_completion_tokens", "max_tokens"),
    ("fake/deepseek-v4-flash", "max_tokens", "max_completion_tokens"),
])
def test_reasoning_models_get_the_token_limit_they_take(make_ctx, model_env, monkeypatch, model, field, absent) -> None:
    fake = model_env([{"calls": [("finish", {"summary": "s", "resolved": True})]}])
    monkeypatch.setenv("FLOCKS_DOCTOR_MODEL", model)
    session, _lines, _context = _session(make_ctx)

    session.run()

    request = fake.requests[0]
    assert request[field] == llm.MAX_OUTPUT_TOKENS and absent not in request and "temperature" not in request


def test_quitting_at_the_rules_batches_ends_the_run(plan, model_env) -> None:
    from flocks.doctor.model import Batch

    batch = Batch(id="deps", title="重装依赖", summary="", operations=[], run=lambda *args: None)
    plan([Finding("runtime", "运行环境", FAIL, "导入失败", batch=batch), Finding("config", "配置文件", FAIL, "坏了")])
    fake = model_env([])
    out = io.StringIO()

    runner.main([], stdin=_Terminal("q\ny\n"), stdout=out)

    assert "要不要让模型接着查" not in out.getvalue() and fake.requests == []


def test_a_model_batch_that_changed_something_is_checked_again(plan, model_env, layout) -> None:
    plan([Finding("service", "服务", OK, "在运行")])
    marker = layout.tmp_path / "first-step"
    model_env([{"calls": [_batch("两步", f"touch {marker}", "exit 3")]},
               {"calls": [("finish", {"summary": "第二步失败", "resolved": False})]}])
    out = io.StringIO()

    runner.main(["--ai", "--problem", "x"], stdin=_Terminal("y\ny\n\n"), stdout=out)

    assert marker.exists() and "模型改动后再检查一遍" in out.getvalue()


def test_a_search_stops_at_its_time_budget(make_ctx, model_env, layout, monkeypatch) -> None:
    logs = layout.root / "logs"
    logs.mkdir(parents=True)
    (logs / "big.log").write_text("x\n" * 5000, encoding="utf-8")
    monkeypatch.setattr(ai, "SEARCH_SECONDS", -1, raising=False)
    fake = model_env([{"calls": [("search_file", {"path": str(logs / "big.log"), "pattern": "never"})]},
                      {"calls": [("finish", {"summary": "s", "resolved": False})]}])
    session, _lines, _context = _session(make_ctx)

    session.run()

    assert "停在第 1000 行" in fake.requests[1]["messages"][-1]["content"]


def test_the_model_gets_no_rows_of_the_database(make_ctx, model_env, layout) -> None:
    import sqlite3

    data = layout.root / "data"
    data.mkdir(parents=True)
    connection = sqlite3.connect(data / "flocks.db")
    connection.execute("CREATE TABLE users (name TEXT, password_hash TEXT)")
    connection.execute("INSERT INTO users VALUES ('row-value-alice', 'row-value-hash')")
    connection.commit()
    connection.close()
    (data / "session-1.json").write_text('{"text": "row-value-chat"}', encoding="utf-8")
    fake = model_env([
        {"calls": [("query_database", {"sql": "SELECT * FROM users"}), ("run_diagnostic", {"name": "database_summary"}),
                   ("read_file", {"path": str(data / "session-1.json")}), ("list_dir", {"path": str(data)})]},
        {"calls": [("finish", {"summary": "s", "resolved": False})]},
    ])
    session, _lines, _context = _session(make_ctx)

    session.run()

    sent = json.dumps(fake.requests, ensure_ascii=False)
    assert "row-value" not in sent  # no row, no business file
    assert "没有叫 query_database 的工具" in sent and "表 users：1 行" in sent
    assert "session-1.json" in sent  # the data directory is listed
    assert "是用户数据" in sent


def test_a_check_inside_the_session_sees_the_env_file_as_the_batch_left_it(plan, model_env, monkeypatch) -> None:
    import os

    from flocks import startup_env

    plan([Finding("service", "服务", OK, "在运行")])
    for name, value in (("_added", frozenset({"FLOCKS_DB_BACKEND"})), ("_loaded", True), ("_path", None)):
        monkeypatch.setattr(startup_env, name, value)
    monkeypatch.setattr(startup_env, "dotenv_path", lambda package=None: None)
    monkeypatch.setenv("FLOCKS_DB_BACKEND", "postgres")
    seen = []
    monkeypatch.setattr(runner, "run_checks", lambda _context: seen.append(os.environ.get("FLOCKS_DB_BACKEND")) or [])
    model_env([{"calls": [_batch("挪开 .env", "true")]}, {"calls": [("run_checks", {})]},
               {"calls": [("finish", {"summary": "s", "resolved": True})]}])

    runner.main(["--ai", "--problem", "x"], stdin=_Terminal("y\ny\n\n"), stdout=io.StringIO())

    assert seen[0] == "postgres" and seen[1] is None  # the rules before; the model's check after the batch


def test_the_model_runs_a_fixed_diagnostic(make_ctx, model_env) -> None:
    fake = model_env([{"calls": [("run_diagnostic", {"name": "disk_space"})]},
                      {"calls": [("finish", {"summary": "s", "resolved": True})]}])
    session, lines, _context = _session(make_ctx)

    session.run()

    assert "剩" in fake.requests[1]["messages"][-1]["content"] and "诊断：" in "\n".join(lines)


def test_the_check_after_a_model_batch_sees_the_env_file_as_the_batch_left_it(plan, model_env, monkeypatch) -> None:
    import os

    from flocks import startup_env

    plan([Finding("service", "服务", OK, "在运行")])
    for name, value in (("_added", frozenset({"FLOCKS_DB_BACKEND"})), ("_loaded", True), ("_path", None)):
        monkeypatch.setattr(startup_env, name, value)
    monkeypatch.setattr(startup_env, "dotenv_path", lambda package=None: None)  # the batch moved the .env away
    monkeypatch.setenv("FLOCKS_DB_BACKEND", "postgres")
    seen = []
    monkeypatch.setattr(runner, "run_checks", lambda _context: seen.append(os.environ.get("FLOCKS_DB_BACKEND")) or [])
    model_env([{"calls": [_batch("挪开 .env", "true")]}, {"calls": [("finish", {"summary": "s", "resolved": True})]}])

    runner.main(["--ai", "--problem", "x"], stdin=_Terminal("y\ny\n\n"), stdout=io.StringIO())

    assert seen[-1] is None  # the check after the batch: what the old .env added is gone


def test_user_data_is_never_read_even_inside_a_readable_directory(make_ctx, model_env, layout, monkeypatch) -> None:
    # FLOCKS_DATA_DIR inside the source tree, FLOCKS_ROOT inside it too: the program is readable, the data not.
    root = layout.install / ".flocks"
    data = layout.install / "data"
    (data / "records" / "session").mkdir(parents=True)
    (data / "records" / "session" / "s1.jsonl").write_text('{"text": "row-value-chat"}\n', encoding="utf-8")
    (root / "workspace").mkdir(parents=True)
    (root / "workspace" / "notes.md").write_text("row-value-note\n", encoding="utf-8")
    (root / "config").mkdir()
    (root / "config" / "flocks.json").write_text('{"model": "x/y"}', encoding="utf-8")
    records = layout.tmp_path / "records-elsewhere"
    records.mkdir()
    (records / "r.jsonl").write_text("row-value-record\n", encoding="utf-8")
    monkeypatch.setenv("FLOCKS_RECORD_DIR", str(records))
    fake = model_env([
        {"calls": [("read_file", {"path": str(data / "records" / "session" / "s1.jsonl")}),
                   ("search_file", {"path": str(data / "records" / "session" / "s1.jsonl"), "pattern": "row"}),
                   ("read_file", {"path": str(root / "workspace" / "notes.md")}),
                   ("read_file", {"path": str(records / "r.jsonl")}),
                   ("read_file", {"path": str(root / "config" / "flocks.json")}),
                   ("list_dir", {"path": str(data / "records" / "session")})]},
        {"calls": [("finish", {"summary": "s", "resolved": False})]},
    ])
    context = make_ctx(flocks_root=root, config_dir=root / "config", data_dir=data, log_dir=root / "logs",
                       run_dir=root / "run")
    endpoint = llm.resolve_endpoint(context.config_dir)
    session = ai.Session(context, endpoint, ai.Settings(problem="x"), [].append, _Terminal(""), True)

    session.run()

    sent = json.dumps(fake.requests, ensure_ascii=False)
    assert "row-value" not in sent and sent.count("是用户数据") == 4
    assert '\\"model\\": \\"x/y\\"' in sent and "s1.jsonl" in sent  # configuration read, the data only listed


def test_paths_the_installer_declared_private_are_neither_read_nor_listed(make_ctx, model_env, layout) -> None:
    keys = layout.root / "etc" / "keys"
    keys.mkdir(parents=True)
    (keys / "package-keys.json").write_text('{"k1": "c2VjcmV0LWtleS1ieXRlcw"}', encoding="utf-8")
    fake = model_env([
        {"calls": [("read_file", {"path": str(keys / "package-keys.json")}), ("list_dir", {"path": str(keys)})]},
        {"calls": [("finish", {"summary": "s", "resolved": False})]},
    ])
    context = make_ctx()
    endpoint = llm.resolve_endpoint(context.config_dir)
    settings = ai.Settings(problem="x", extra_roots=[str(layout.root)], private_paths=[str(layout.root / "etc")])
    session = ai.Session(context, endpoint, settings, [].append, _Terminal(""), True)

    session.run()

    sent = json.dumps(fake.requests, ensure_ascii=False)
    assert "c2VjcmV0" not in sent and "package-keys.json" not in sent.split("私有路径")[-1]
    assert sent.count("安装声明的私有路径") == 2


def test_a_relative_data_directory_is_found_where_the_service_put_it(make_ctx, model_env, layout, monkeypatch) -> None:
    from pathlib import Path

    # FLOCKS_DATA_DIR=./data in the .env: the service, run from the program directory, writes there.
    sessions = layout.install / "data" / "records" / "session"
    sessions.mkdir(parents=True)
    (sessions / "s1.jsonl").write_text('{"text": "row-value-relative"}\n', encoding="utf-8")
    elsewhere = layout.tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)  # the doctor run from another directory
    fake = model_env([
        {"calls": [("read_file", {"path": str(sessions / "s1.jsonl")}),
                   ("search_file", {"path": str(sessions / "s1.jsonl"), "pattern": "row"})]},
        {"calls": [("finish", {"summary": "s", "resolved": False})]},
    ])
    context = make_ctx(data_dir=Path("data"))
    session = ai.Session(context, llm.resolve_endpoint(context.config_dir), ai.Settings(problem="x"), [].append,
                         _Terminal(""), True)

    session.run()

    sent = json.dumps(fake.requests, ensure_ascii=False)
    assert "row-value-relative" not in sent and sent.count("是用户数据") == 2


def test_commands_the_doctor_runs_get_none_of_its_own_settings(monkeypatch) -> None:
    monkeypatch.setenv("FLOCKS_DOCTOR_API_KEY", "doctor-key-7")  # secret-guard: allow (fake)
    monkeypatch.setenv("FLOCKS_DOCTOR_FACTS", '{"logs": []}')
    monkeypatch.setenv("FLOCKS_ROOT", "/kept")

    environment = diagnostics.child_environment()

    assert not [key for key in environment if key.startswith("FLOCKS_DOCTOR_")] and environment["FLOCKS_ROOT"] == "/kept"


def test_a_key_the_end_of_a_log_cut_into_is_masked() -> None:
    cut = ("MIIEvQIBADANBgkqhkiG9w0BAQEFAASC-cut-7\n-----END " + "PRIVATE KEY-----\nlater line\n"
           "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEpAIBAAKCAQEA-head-8")

    masked = ai.mask(cut)

    assert "cut-7" not in masked and "head-8" not in masked and "later line" in masked


def test_nothing_the_doctor_runs_gets_its_own_settings(plan, model_env, monkeypatch) -> None:
    import os

    plan([Finding("service", "服务", OK, "在运行")])
    model_env([{"calls": [("finish", {"summary": "s", "resolved": True})]}])
    seen = []
    monkeypatch.setattr(runner, "run_checks",
                        lambda _context: seen.append(sorted(key for key in os.environ if key.startswith("FLOCKS_DOCTOR_"))) or [])

    runner.main(["--ai", "--problem", "x"], stdin=_Terminal("y\n\n"), stdout=io.StringIO())

    assert seen == [[]]  # the model's key was not in the environment the checks ran in
    assert os.environ.get("FLOCKS_DOCTOR_API_KEY") == SECRET  # and is back once the run is over


def test_a_check_after_a_batch_keeps_the_doctors_settings_out_too(plan, model_env, monkeypatch, layout) -> None:
    import os

    from flocks import startup_env

    plan([Finding("service", "服务", OK, "在运行")])
    env_file = layout.tmp_path / "dotenv"
    env_file.write_text("FLOCKS_DOCTOR_API_KEY=from-the-env-file-9\n", encoding="utf-8")  # secret-guard: allow (fake)
    for name, value in (("_added", frozenset()), ("_loaded", True), ("_path", None)):
        monkeypatch.setattr(startup_env, name, value)
    monkeypatch.setattr(startup_env, "dotenv_path", lambda package=None: env_file)
    seen = []
    monkeypatch.setattr(runner, "run_checks",
                        lambda _context: seen.append(sorted(key for key in os.environ if key.startswith("FLOCKS_DOCTOR_"))) or [])
    model_env([{"calls": [_batch("改 .env", "true")]}, {"calls": [("run_checks", {})]},
               {"calls": [("finish", {"summary": "s", "resolved": True})]}])

    runner.main(["--ai", "--problem", "x"], stdin=_Terminal("y\ny\n\n"), stdout=io.StringIO())

    assert seen == [[], [], [], []]  # the rules, the check the script's report carries, the model's, the last


def test_env_references_in_the_model_settings_still_resolve(layout, make_ctx, monkeypatch, model_env) -> None:
    fake = model_env([{"calls": [("finish", {"summary": "s", "resolved": True})]}])
    url, key = fake.url, SECRET
    for name in ("FLOCKS_DOCTOR_MODEL", "FLOCKS_DOCTOR_API"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FLOCKS_DOCTOR_BASE_URL", url)
    monkeypatch.setenv("FLOCKS_DOCTOR_API_KEY", key)
    config = layout.root / "config"
    config.mkdir(parents=True)
    (config / "flocks.json").write_text(json.dumps({
        "model": "mine/doctor-model",
        "provider": {"mine": {"npm": "@ai-sdk/openai-compatible", "models": {"doctor-model": {}}, "options": {
            "baseURL": "{env:FLOCKS_DOCTOR_BASE_URL}", "apiKey": "{env:FLOCKS_DOCTOR_API_KEY}"}}},
    }), encoding="utf-8")
    context = make_ctx()
    monkeypatch.setattr(runner, "build_context", lambda **_kwargs: context)
    monkeypatch.setattr(runner, "run_checks", lambda _context: [Finding("service", "服务", OK, "在运行")])

    runner.main(["--ai", "--check", "--yes", "--problem", "x"], stdin=_Pipe(""), stdout=io.StringIO())

    assert fake.requests and fake.headers[0].get("authorization") == f"Bearer {key}"


@pytest.mark.parametrize(("system", "found"), [("nt", "the-key"), ("posix", "")])
def test_env_references_follow_the_systems_case_rules(monkeypatch, system, found) -> None:
    monkeypatch.setattr(llm.os, "name", system)

    # Windows keeps environment names upper-cased; a reference spelled otherwise still finds them there.
    assert llm._resolve_refs("{env:ReviewModelKey}", {}, {"REVIEWMODELKEY": "the-key"}) == found
