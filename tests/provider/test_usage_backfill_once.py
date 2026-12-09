"""The historical usage backfill runs once per installation and version, and
stats requests never wait for it.

It reads every session's messages: with ten thousand sessions that took
18-33 seconds after every restart, longer than the web UI's request timeout.
"""

import asyncio

import pytest

from flocks.provider import usage_service
from flocks.storage.storage import Storage


@pytest.fixture
async def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(usage_service, "_auto_backfill_complete", False)
    monkeypatch.setattr(usage_service, "_auto_backfill_task", None)
    monkeypatch.setattr(usage_service, "_auto_backfill_failed_at", None, raising=False)
    monkeypatch.setattr(usage_service, "_auto_backfill_lock", asyncio.Lock())
    Storage._initialized = False
    Storage._db_path = None
    await Storage.init(db_path=tmp_path / "usage.db")
    yield tmp_path / "usage.db"
    task = usage_service._auto_backfill_task
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await Storage.shutdown()
    Storage._initialized = False
    Storage._db_path = None


@pytest.fixture
def scans(monkeypatch):
    """Count full backfill runs instead of reading sessions."""
    calls = []

    async def fake_backfill(**kwargs):
        calls.append(kwargs)
        return usage_service.BackfillUsageResult(scanned_messages=3)

    monkeypatch.setattr(usage_service, "backfill_usage_records", fake_backfill)
    return calls


def _new_process(monkeypatch):
    monkeypatch.setattr(usage_service, "_auto_backfill_complete", False)
    monkeypatch.setattr(usage_service, "_auto_backfill_task", None)


async def test_backfill_is_remembered_across_processes(storage, scans, monkeypatch):
    await usage_service.ensure_usage_backfilled()
    assert len(scans) == 1
    marker = await Storage.get("usage:backfill:auto")
    assert marker["version"] == usage_service._backfill_version()
    assert marker["scanned_messages"] == 3

    _new_process(monkeypatch)
    await usage_service.ensure_usage_backfilled()

    assert len(scans) == 1


async def test_backfill_runs_again_after_an_upgrade(storage, scans, monkeypatch):
    await Storage.set("usage:backfill:auto", {"version": "older", "completed_at": "x"}, "json")

    await usage_service.ensure_usage_backfilled()

    assert len(scans) == 1
    assert (await Storage.get("usage:backfill:auto"))["version"] == usage_service._backfill_version()


async def test_stats_do_not_wait_for_the_backfill(storage, monkeypatch):
    release = asyncio.Event()
    started = asyncio.Event()

    async def slow_backfill(**kwargs):
        started.set()
        await release.wait()
        return usage_service.BackfillUsageResult()

    monkeypatch.setattr(usage_service, "backfill_usage_records", slow_backfill)

    stats = await asyncio.wait_for(usage_service.get_usage_stats(), timeout=5)
    records = await asyncio.wait_for(usage_service.get_usage_records(), timeout=5)

    assert stats.summary.total_tokens == 0
    assert records == []
    await asyncio.wait_for(started.wait(), timeout=5)
    # One run in flight, however many requests arrive meanwhile.
    first_task = usage_service._auto_backfill_task
    await usage_service.get_usage_stats()
    assert usage_service._auto_backfill_task is first_task

    release.set()
    await asyncio.wait_for(first_task, timeout=5)
    assert usage_service._auto_backfill_complete is True
    assert await Storage.get("usage:backfill:auto") is not None


async def test_failed_background_backfill_is_retried_by_the_next_request(storage, monkeypatch):
    calls = []

    async def failing_backfill(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("database went away")

    monkeypatch.setattr(usage_service, "backfill_usage_records", failing_backfill)
    # A failed backfill waits a while before it is started again; skip the wait.
    monkeypatch.setattr(usage_service, "_AUTO_BACKFILL_RETRY_DELAY_S", 0, raising=False)

    await usage_service.get_usage_stats()
    await asyncio.wait_for(usage_service._auto_backfill_task, timeout=5)
    assert usage_service._auto_backfill_complete is False
    assert await Storage.get("usage:backfill:auto") is None

    await usage_service.get_usage_stats()
    await asyncio.wait_for(usage_service._auto_backfill_task, timeout=5)
    assert len(calls) == 2


def _session(session_id: str, owner: str | None = None):
    from flocks.session.session import SessionInfo, SessionTime

    return SessionInfo(
        id=session_id,
        projectID="proj",
        directory="/tmp/usage-backfill",
        title=session_id,
        time=SessionTime(created=1_000, updated=2_000),
        ownerUserID=owner,
    )


def _reply(session_id: str, input_tokens: int):
    from flocks.session.message import AssistantMessageInfo, MessagePath, TokenUsage

    return AssistantMessageInfo(
        id=f"msg_{session_id}",
        sessionID=session_id,
        role="assistant",
        time={"created": 1_100, "completed": 1_200},
        parentID="msg_user",
        modelID="m",
        providerID="p",
        mode="rex",
        agent="rex",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        tokens=TokenUsage(input=input_tokens, output=0),
    )


async def test_backfill_started_by_a_member_covers_every_account(storage, monkeypatch):
    """Whoever opens a stats page first starts the backfill, and it is recorded
    as done for the installation: it must not stop at what that account sees."""
    from flocks.auth.context import AuthUser, reset_current_auth_user, set_current_auth_user
    from flocks.provider.types import PriceConfig
    from flocks.session.session import Session

    replies = {"ses_member": [_reply("ses_member", 11)], "ses_other": [_reply("ses_other", 23)]}

    async def list_messages(session_id, include_archived=False):
        return replies[session_id]

    monkeypatch.setattr(Session, "_all_sessions_cache", [_session("ses_member", "u_member"), _session("ses_other", "u_other")])
    monkeypatch.setattr(usage_service.Message, "list", list_messages)
    monkeypatch.setattr(usage_service, "resolve_usage_pricing", lambda *_: PriceConfig())

    token = set_current_auth_user(AuthUser(id="u_member", username="member", role="member"))
    try:
        await usage_service.get_usage_stats()
        await asyncio.wait_for(usage_service._auto_backfill_task, timeout=5)
    finally:
        reset_current_auth_user(token)

    assert (await usage_service.get_usage_stats()).summary.total_tokens == 34


async def test_session_imported_after_the_backfill_is_counted(storage, monkeypatch, tmp_path):
    """The backfill is not repeated once done, so an imported session's history
    is counted when it is imported."""
    import json

    import flocks.cli.commands.import_ as import_cmd
    from flocks.session.session import Session

    await Storage.set(
        "usage:backfill:auto", {"version": usage_service._backfill_version(), "completed_at": "x"}, "json",
    )
    monkeypatch.setattr(Session, "_all_sessions_cache", None)
    session = _session("ses_imported")
    reply = _reply("ses_imported", 37)
    export = tmp_path / "export.json"
    export.write_text(json.dumps({
        "info": session.model_dump(by_alias=True, mode="json"),
        "messages": [{"info": reply.model_dump(by_alias=True, mode="json"), "parts": []}],
    }), encoding="utf-8")

    async def already_open():
        return None

    monkeypatch.setattr(import_cmd.Storage, "init", already_open)
    await import_cmd._import_session(str(export), "proj", keep_directory=True)

    await usage_service.ensure_usage_backfilled()
    assert (await usage_service.get_usage_stats()).summary.total_tokens == 37


async def test_stats_say_while_the_backfill_is_still_counting(storage, monkeypatch):
    """The model page reads the stats again until the totals stop growing."""
    release = asyncio.Event()

    async def slow_backfill(**kwargs):
        await release.wait()
        return usage_service.BackfillUsageResult()

    monkeypatch.setattr(usage_service, "backfill_usage_records", slow_backfill)

    assert (await usage_service.get_usage_stats()).backfill_running is True
    release.set()
    await asyncio.wait_for(usage_service._auto_backfill_task, timeout=5)
    assert (await usage_service.get_usage_stats()).backfill_running is False


async def test_a_running_retry_is_reported_as_still_counting(storage, monkeypatch):
    """The page keeps reading while a retry runs, and gets the totals it adds (INC-6FD342E6)."""
    calls, release_retry = [], asyncio.Event()

    async def flaky_backfill(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("database went away")
        await release_retry.wait()
        return usage_service.BackfillUsageResult()

    monkeypatch.setattr(usage_service, "backfill_usage_records", flaky_backfill)
    monkeypatch.setattr(usage_service, "_AUTO_BACKFILL_RETRY_DELAY_S", 0, raising=False)
    assert (await usage_service.get_usage_stats()).backfill_running is True
    await asyncio.wait_for(usage_service._auto_backfill_task, timeout=5)

    # The next read starts the retry, and the reads while it runs say so.
    try:
        assert (await usage_service.get_usage_stats()).backfill_running is True
        assert (await usage_service.get_usage_stats()).backfill_running is True
    finally:
        release_retry.set()
    await asyncio.wait_for(usage_service._auto_backfill_task, timeout=5)
    assert usage_service._auto_backfill_complete is True
    assert (await usage_service.get_usage_stats()).backfill_running is False
    assert len(calls) == 2


async def test_a_failing_backfill_is_not_restarted_on_every_read(storage, monkeypatch):
    """Right after a failure the page's reads neither restart it nor ask for more reads."""
    calls = []

    async def failing_backfill(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("database went away")

    monkeypatch.setattr(usage_service, "backfill_usage_records", failing_backfill)
    assert (await usage_service.get_usage_stats()).backfill_running is True
    await asyncio.wait_for(usage_service._auto_backfill_task, timeout=5)

    assert (await usage_service.get_usage_stats()).backfill_running is False
    assert (await usage_service.get_usage_stats()).backfill_running is False
    await asyncio.sleep(0.05)
    assert len(calls) == 1

    # Once the delay has passed, the next read (a later visit) retries it.
    monkeypatch.setattr(usage_service, "_AUTO_BACKFILL_RETRY_DELAY_S", 0, raising=False)
    assert (await usage_service.get_usage_stats()).backfill_running is True
    await asyncio.wait_for(usage_service._auto_backfill_task, timeout=5)
    assert len(calls) == 2


async def test_stats_read_while_the_backfill_finishes_still_say_counting(storage, monkeypatch):
    """The totals were read before the backfill finished: the page must read again."""
    release = asyncio.Event()

    async def slow_backfill(**kwargs):
        await release.wait()
        return usage_service.BackfillUsageResult()

    real_utc = usage_service._with_utc_function

    async def finish_during_the_read(db):
        task = usage_service._auto_backfill_task
        if task is not None and not task.done():
            release.set()
            await asyncio.wait_for(task, timeout=5)
        await real_utc(db)

    monkeypatch.setattr(usage_service, "backfill_usage_records", slow_backfill)
    monkeypatch.setattr(usage_service, "_with_utc_function", finish_during_the_read)

    stats = await usage_service.get_usage_stats()

    assert usage_service._auto_backfill_complete is True
    assert stats.backfill_running is True
    assert (await usage_service.get_usage_stats()).backfill_running is False


async def test_unreadable_session_list_is_not_recorded_as_done(storage, monkeypatch):
    """Session.list_all() answers a read failure with an empty list: the backfill
    would record the whole installation as done with nothing counted."""
    from flocks.session.session import Session

    monkeypatch.setattr(Session, "_all_sessions_cache", None)
    real_list_entries = Storage.list_entries
    broken = [True]

    async def list_entries(prefix=None, model=None):
        if broken[0] and prefix == "session:":
            raise RuntimeError("listing timed out")
        return await real_list_entries(prefix=prefix, model=model)

    monkeypatch.setattr(Storage, "list_entries", list_entries)

    with pytest.raises(RuntimeError):
        await usage_service.ensure_usage_backfilled()
    assert await Storage.get("usage:backfill:auto") is None

    broken[0] = False
    await usage_service.ensure_usage_backfilled()  # an empty installation is done
    assert (await Storage.get("usage:backfill:auto"))["version"] == usage_service._backfill_version()
