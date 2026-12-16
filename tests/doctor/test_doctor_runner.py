"""``flocks doctor``'s plan and approval: one answer per batch, however many files it touches."""

from __future__ import annotations

import io
import json

import pytest

from flocks.doctor import runner
from flocks.doctor.model import DELETE, FAIL, OK, WARN, Batch, Finding, FixError, Operation


class _Terminal(io.StringIO):
    """Answers typed at a terminal."""

    def __init__(self, *answers: str) -> None:
        super().__init__("".join(f"{answer}\n" for answer in answers))
        self.reads = 0

    def isatty(self) -> bool:
        return True

    def readline(self, *args) -> str:
        self.reads += 1
        return super().readline(*args)


class _Pipe(io.StringIO):
    def isatty(self) -> bool:
        return False


def _batch(batch_id: str, runs: list, *, operations: int = 1, blocked: str = "", fail: Exception | None = None) -> Batch:
    def run(context, batch, say) -> None:
        runs.append((batch_id, len(batch.operations)))
        if fail is not None:
            raise fail

    return Batch(
        id=batch_id,
        title=f"批次 {batch_id}",
        summary=f"{batch_id} 的说明",
        operations=[Operation(DELETE, f"/tmp/doctor-test/{batch_id}/{index}") for index in range(operations)],
        run=run,
        blocked=blocked,
    )


@pytest.fixture
def plan(monkeypatch, make_ctx):
    """Install findings for a run; the re-check after repairs reports *after*."""

    def install(findings: list[Finding], after: list[Finding] | None = None) -> dict:
        state = {"checks": 0}
        context = make_ctx()

        def run_checks(_context):
            state["checks"] += 1
            return findings if state["checks"] == 1 else (after if after is not None else [])

        monkeypatch.setattr(runner, "build_context", lambda **_kwargs: context)
        monkeypatch.setattr(runner, "run_checks", run_checks)
        state["context"] = context
        return state

    return install


def _run(arguments: list[str], stdin) -> tuple[int, str]:
    out = io.StringIO()
    code = runner.main(arguments, stdin=stdin, stdout=out)
    return code, out.getvalue()


def test_a_batch_of_many_files_is_approved_once(plan) -> None:
    runs: list = []
    plan([Finding("leftovers", "升级残留", WARN, "40 处", batch=_batch("leftovers", runs, operations=40))])
    terminal = _Terminal("y")

    code, output = _run([], terminal)

    assert runs == [("leftovers", 40)]
    assert terminal.reads == 1
    assert output.count("执行这一批？") == 1
    assert "另有 28 项" in output  # 12 shown, the rest counted
    assert code == 0


def test_verbose_lists_every_operation(plan) -> None:
    runs: list = []
    plan([Finding("leftovers", "升级残留", WARN, "40 处", batch=_batch("leftovers", runs, operations=40))])

    _code, output = _run(["--verbose", "--check"], _Pipe())

    assert "/tmp/doctor-test/leftovers/39" in output
    assert "另有" not in output


@pytest.mark.parametrize("answer", ["n", "", "maybe\nn"])
def test_anything_but_yes_skips(plan, answer) -> None:
    runs: list = []
    plan([Finding("x", "某项", FAIL, "坏了", batch=_batch("x", runs))])

    code, output = _run([], _Terminal(*answer.split("\n")))

    assert runs == []
    assert "跳过" in output
    assert code == 1


def test_end_of_input_skips(plan) -> None:
    runs: list = []
    plan([Finding("x", "某项", FAIL, "坏了", batch=_batch("x", runs))])

    _code, _output = _run([], _Terminal())

    assert runs == []


def test_all_approves_this_and_the_following_batches(plan) -> None:
    runs: list = []
    plan([
        Finding("a", "甲", WARN, "", batch=_batch("a", runs)),
        Finding("b", "乙", WARN, "", batch=_batch("b", runs)),
        Finding("c", "丙", WARN, "", batch=_batch("c", runs)),
    ])
    terminal = _Terminal("n", "a")

    _code, _output = _run([], terminal)

    assert [batch_id for batch_id, _ in runs] == ["b", "c"]
    assert terminal.reads == 2


def test_quit_stops_before_the_rest(plan) -> None:
    runs: list = []
    plan([
        Finding("a", "甲", WARN, "", batch=_batch("a", runs)),
        Finding("b", "乙", WARN, "", batch=_batch("b", runs)),
    ])

    _code, output = _run([], _Terminal("q"))

    assert runs == []
    assert "后面的批次没有执行" in output


def test_without_a_terminal_nothing_changes(plan) -> None:
    runs: list = []
    plan([Finding("x", "某项", FAIL, "坏了", batch=_batch("x", runs))])

    code, output = _run([], _Pipe("y\n"))

    assert runs == []
    assert "不是终端" in output
    assert code == 1


def test_yes_runs_every_batch_that_can_run(plan) -> None:
    runs: list = []
    state = plan(
        [
            Finding("a", "甲", FAIL, "", batch=_batch("a", runs)),
            Finding("b", "乙", WARN, "", batch=_batch("b", runs, blocked="服务在运行")),
        ],
        after=[Finding("a", "甲", OK, "好了")],
    )

    code, output = _run(["--yes"], _Pipe())

    assert runs == [("a", 1)]
    assert "现在不能执行：服务在运行" in output
    assert "修复后再检查一遍" in output
    assert state["checks"] == 2
    assert code == 0


def test_check_never_asks_and_never_changes(plan) -> None:
    runs: list = []
    plan([Finding("x", "某项", FAIL, "坏了", batch=_batch("x", runs))])
    terminal = _Terminal("y")

    code, output = _run(["--check"], terminal)

    assert runs == [] and terminal.reads == 0
    assert "只检查，没有改动" in output
    assert code == 1


def test_json_is_the_plan_and_changes_nothing(plan) -> None:
    runs: list = []
    plan([
        Finding("x", "某项", FAIL, "坏了", ["细节"], hint="提示", batch=_batch("x", runs, operations=2)),
        Finding("y", "别项", OK, "好"),
    ])

    code, output = _run(["--json"], _Terminal("y"))

    payload = json.loads(output)
    assert runs == []
    assert [finding["status"] for finding in payload["findings"]] == ["fail", "ok"]
    assert payload["batches"][0]["id"] == "x"
    assert len(payload["batches"][0]["operations"]) == 2
    assert code == 1


def test_a_failed_batch_is_reported_and_the_next_one_still_asked(plan) -> None:
    runs: list = []
    plan(
        [
            Finding("a", "甲", FAIL, "", batch=_batch("a", runs, fail=FixError("磁盘满了"))),
            Finding("b", "乙", WARN, "", batch=_batch("b", runs)),
        ],
        after=[Finding("a", "甲", FAIL, "还是坏的")],
    )

    code, output = _run([], _Terminal("y", "y"))

    assert [batch_id for batch_id, _ in runs] == ["a", "b"]
    assert "没有完成：磁盘满了" in output
    assert code == 1


def test_journal_keeps_what_was_done(plan) -> None:
    runs: list = []
    state = plan([Finding("leftovers", "升级残留", WARN, "", batch=_batch("leftovers", runs, operations=3))])

    _run(["--yes"], _Pipe())

    journal = (state["context"].log_dir / "doctor.log").read_text(encoding="utf-8")
    assert "batch=leftovers" in journal and "outcome=完成" in journal
    assert journal.count("delete /tmp/doctor-test/leftovers/") == 3


def test_ctrl_c_during_a_batch_says_it_may_be_half_done(plan) -> None:
    runs: list = []
    plan([Finding("a", "甲", FAIL, "", batch=_batch("a", runs, fail=KeyboardInterrupt()))])

    code, output = _run(["--yes"], _Pipe())

    assert code == runner.EXIT_INTERRUPTED
    assert "可能只做了一部分" in output


def test_ctrl_c_at_the_prompt_changes_nothing(plan) -> None:
    runs: list = []
    plan([Finding("a", "甲", FAIL, "", batch=_batch("a", runs))])

    class _Interrupted(_Terminal):
        def readline(self, *args) -> str:
            raise KeyboardInterrupt

    code, output = _run([], _Interrupted())

    assert code == runner.EXIT_INTERRUPTED
    assert "没有改动" in output
    assert runs == []


def test_a_fault_of_the_doctor_itself_is_said_plainly(plan, monkeypatch) -> None:
    plan([])
    monkeypatch.setattr(runner, "run_checks", lambda context: 1 / 0)

    code, output = _run([], _Pipe())

    assert code == runner.EXIT_PROBLEMS
    assert "flocks doctor 自己出错了：ZeroDivisionError" in output


def test_nothing_found_says_so(plan) -> None:
    plan([Finding("x", "某项", OK, "好")])

    code, output = _run([], _Terminal())

    assert "没有发现问题" in output
    assert code == 0


def test_managed_install_is_left_to_the_enterprise_doctor(monkeypatch, make_ctx) -> None:
    monkeypatch.setattr(runner, "build_context", lambda **_kwargs: make_ctx(deploy_mode="managed"))
    monkeypatch.setattr(runner, "run_checks", lambda context: pytest.fail("no checks on a managed install"))

    code, output = _run([], _Terminal("y"))

    assert code == 0
    assert "受管安装" in output


def test_usage_error_exit_code() -> None:
    code, _output = _run(["--no-such-flag"], _Pipe())

    assert code == runner.EXIT_USAGE


def test_long_options_are_never_abbreviated() -> None:
    code, _output = _run(["--y"], _Pipe())

    assert code == runner.EXIT_USAGE


def test_a_failed_batch_whose_problem_remains_fails_the_run(plan) -> None:
    runs: list = []
    state = plan(
        [Finding("leftovers", "升级残留", WARN, "", batch=_batch("leftovers", runs, fail=FixError("目录占用中")))],
        after=[Finding("leftovers", "升级残留", WARN, "", batch=_batch("leftovers", runs))],
    )

    code, output = _run(["--yes"], _Pipe())

    assert state["checks"] == 2
    assert "没有完成：目录占用中" in output
    assert code == runner.EXIT_PROBLEMS


# ------------------------------------------------------------------ another install's doctor
@pytest.fixture
def enterprise(monkeypatch, layout, make_ctx):
    """A managed install on this machine; the doctor's own checks must not run for it."""
    from flocks.doctor import environment

    monkeypatch.delenv("FLOCKS_ALLOW_BESIDE_MANAGED", raising=False)
    deploy = environment._deploy_module()
    monkeypatch.setattr(environment, "_deploy_module", lambda: deploy)
    state = {"context": make_ctx(), "installs": [], "ran": []}

    def declare(*, machine: bool = False, port: int = 5173):
        state["installs"][:] = [deploy.ManagedInstall(
            source="/etc/flocks/managed-install.json", machine=machine, install_root="/opt/managed",
            command=("/opt/managed/core", "flocks", "--"), port=port,
        )]

    monkeypatch.setattr(deploy, "managed_installs", lambda: list(state["installs"]))
    monkeypatch.setattr(runner, "build_context", lambda **_kwargs: state["context"])
    monkeypatch.setattr(runner, "run_checks", lambda _context: state["ran"].append("own checks") or [])
    monkeypatch.setattr(runner, "_run_in_place", lambda command, environ: state["ran"].append(command) or 7)
    state["declare"] = declare
    return state


def test_a_doctor_over_a_managed_data_directory_is_that_installs(enterprise, make_ctx) -> None:
    enterprise["context"] = make_ctx(deploy_mode="managed")
    enterprise["declare"](port=6000)

    code, text = _run(["--ai", "--problem", "页面 打不开", "--verbose"], _Terminal())

    assert code == 7
    assert enterprise["ran"] == [
        ["/opt/managed/core", "flocks", "--", "doctor", "--verbose", "--ai", "--problem", "页面 打不开"]]
    assert "/opt/managed" in text


def test_a_doctor_on_the_managed_port_is_that_installs(enterprise, monkeypatch) -> None:
    enterprise["declare"]()
    assert _run(["--check"], _Pipe())[0] == 7
    assert enterprise["ran"] == [["/opt/managed/core", "flocks", "--", "doctor", "--check"]]

    # Somebody who keeps both, a batch of this copy's own script, another port: this copy's.
    for arguments, allow, port in ((["--check"], True, 5173), (["--only", "command"], False, 5173), (["--check"], False, 6000)):
        enterprise["ran"].clear()
        enterprise["declare"](port=port)
        with monkeypatch.context() as patch:
            if allow:
                patch.setenv("FLOCKS_ALLOW_BESIDE_MANAGED", "1")
            _run(arguments, _Pipe())
        assert enterprise["ran"] == ["own checks"], (arguments, allow, port)


def test_a_copy_set_to_another_port_is_its_own(enterprise, monkeypatch) -> None:
    """Never started, so nothing recorded: the port its settings name counts, as for ``flocks start``."""
    monkeypatch.setenv("FLOCKS_PORT", "6273")
    for declared, asked in ((5173, "own checks"), (6273, ["/opt/managed/core", "flocks", "--", "doctor", "--check"])):
        enterprise["ran"].clear()
        enterprise["declare"](port=declared)
        _run(["--check"], _Pipe())
        assert enterprise["ran"] == [asked]


def test_a_problem_reaches_a_batch_file_whole(enterprise, monkeypatch) -> None:
    """cmd.exe would run what follows an ``&``, and fill in what is between two ``%``."""
    told = 'http://h/?a=1&calc "x" %PATH% !v! a|b>c<d^e\n第二行'
    enterprise["declare"]()
    _run(["--ai", "--problem", told], _Pipe())
    assert enterprise["ran"][0][-1] == told, "a program gets it as it was typed"

    install = runner.managed_install_to_ask(enterprise["context"])
    monkeypatch.setattr(runner, "managed_install_to_ask", lambda _context: install._replace(command=(r"C:\F\bin\flocks.CMD",)))
    enterprise["ran"].clear()
    _run(["--ai", "--problem", told], _Pipe())
    given = enterprise["ran"][0][-1]
    assert not set(given) & set('&"%!|<>^\r\n')
    assert given == "http://h/?a=1＆calc ＂x＂ ％PATH％ ！v！ a｜b＞c＜d＾e 第二行"


def test_the_json_of_a_managed_install_is_only_its_own(enterprise) -> None:
    enterprise["declare"]()
    code, text = _run(["--json"], _Pipe())
    assert (code, text) == (7, "")


@pytest.mark.skipif(not hasattr(__import__("os"), "geteuid"), reason="sudo")
def test_the_machines_install_is_checked_as_root(enterprise, monkeypatch) -> None:
    enterprise["declare"](machine=True)
    monkeypatch.setattr(runner.os, "geteuid", lambda: 501)
    monkeypatch.setattr(runner.shutil, "which", lambda name: f"/usr/bin/{name}")

    code, text = _run([], _Terminal())
    assert enterprise["ran"] == [["/usr/bin/sudo", "--", "/opt/managed/core", "flocks", "--", "doctor"]]
    assert "root" in text

    # Nobody there to type a password: say what to run.
    enterprise["ran"].clear()
    code, text = _run([], _Pipe())
    assert code == 1 and enterprise["ran"] == []
    assert "/opt/managed/core flocks -- doctor" in text

    code, text = _run(["--json"], _Pipe())
    answer = json.loads(text)
    assert code == 1 and enterprise["ran"] == [], "what reads the JSON still gets some"
    assert answer["findings"] == [] and "/opt/managed/core flocks -- doctor --json" in answer["error"]

    # `sudo flocks doctor` of a packaged install arrives as its service account, which cannot use sudo.
    with monkeypatch.context() as patch:
        patch.setenv("FLOCKS_RUN_BY_ROOT", "1")
        code, text = _run([], _Terminal())
    assert code == 1 and enterprise["ran"] == [] and "/opt/managed/core flocks -- doctor" in text

    monkeypatch.setattr(runner.os, "geteuid", lambda: 0)
    _run([], _Pipe())
    assert enterprise["ran"] == [["/opt/managed/core", "flocks", "--", "doctor"]]


def test_a_managed_install_that_declares_no_command_says_how_to_get_it_back(enterprise, make_ctx) -> None:
    enterprise["context"] = make_ctx(deploy_mode="managed")
    code, text = _run([], _Terminal())
    assert code == 0 and enterprise["ran"] == []
    assert "重新运行一次企业版安装包" in text and "deployment.json" in text
