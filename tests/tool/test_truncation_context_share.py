"""Tool results are held to a share of the model's window, counted in tokens."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from flocks.session.runner import SessionRunner
from flocks.session.session import SessionInfo
from flocks.tool import truncation
from flocks.utils.token_estimate import estimate_tokens


def test_chinese_output_is_cut_to_the_same_token_share_as_english():
    window = 32768  # share: 30 % = 9830 tokens
    chinese = "告警详情：主机 10.0.0.5 出现可疑外连。" * 2000  # ~40K chars, ~1 token each
    english = "alert detail: host 10.0.0.5 made a suspicious outbound call. " * 2000

    cut_chinese, chinese_truncated = truncation.truncate_tool_result_dynamic(chinese, window)
    cut_english, english_truncated = truncation.truncate_tool_result_dynamic(english, window)

    assert chinese_truncated and english_truncated
    share = int(window * truncation.MAX_TOOL_RESULT_CONTEXT_SHARE)
    # Before, the Chinese result kept ~39K characters, about four times the share.
    assert estimate_tokens(cut_chinese) <= share * 1.05
    assert estimate_tokens(cut_english) <= share * 1.05


def test_output_within_the_share_is_untouched():
    text = "短输出" * 100
    assert truncation.tool_result_char_budget(text, 32768) is None
    assert truncation.truncate_tool_result_dynamic(text, 32768) == (text, False)


def _runner() -> SessionRunner:
    session = SessionInfo.model_construct(
        id="ses_trunc", projectID="p", directory="/tmp/p", agent="rex",
    )
    return SessionRunner(session=session, provider_id="custom-vllm", model_id="tb-model")


def _tool_part(output: str, metadata: dict) -> SimpleNamespace:
    return SimpleNamespace(
        state=SimpleNamespace(output=output, metadata=metadata, status="completed"),
    )


def test_already_truncated_output_is_cut_again_for_a_small_window_keeping_the_pointer():
    # A tool's own cut keeps ~100 KB; that is most of a 32K window.
    saved = "/ws/process/tool-output/tool_1"
    output = ("line of scan output with findings\n" * 3000) + (
        f"\n...bytes truncated...\n\nFull output saved to: {saved}"
    )
    part = _tool_part(output, {"truncated": True, "output_path": saved})

    text, cut, placeholder = _runner()._build_tool_output_text(part, "bash", 32768)

    assert cut is True and placeholder is False
    assert len(text) < len(output)
    assert estimate_tokens(text) <= int(32768 * truncation.MAX_TOOL_RESULT_CONTEXT_SHARE) * 1.05
    assert f"Full output saved to: {saved}" in text


def test_already_truncated_output_that_fits_is_sent_as_is():
    output = "short\n" * 100 + "\n...truncated..."
    part = _tool_part(output, {"truncated": True, "output_path": "/x"})

    assert _runner()._build_tool_output_text(part, "bash", 128000) == (output, False, False)


def test_mixed_chinese_head_and_english_tail_stays_within_the_share():
    window = 32768  # share: 9830 tokens
    # Dense Chinese first, sparse English after: the average density
    # underestimates what a head-and-tail cut keeps.
    text = "可疑进程外连" * 3400 + "\n" + ("ascii log line with result " * 3000) + "\ndone"

    cut, truncated = truncation.truncate_tool_result_dynamic(text, window)

    assert truncated
    assert estimate_tokens(cut) <= int(window * truncation.MAX_TOOL_RESULT_CONTEXT_SHARE)


def test_fitted_result_counts_the_saved_output_notice():
    window = 32768
    notice = truncation.saved_output_notice("/ws/process/tool-output/tool_1")
    text = "告警" * 40000

    cut = truncation.fit_tool_result_to_window(text, window, suffix=notice)

    assert cut.endswith(notice)
    assert estimate_tokens(cut) <= int(window * truncation.MAX_TOOL_RESULT_CONTEXT_SHARE)
    assert truncation.fit_tool_result_to_window("短", window) is None


def _age(path, seconds_past_expiry=60):
    import os
    import time as _time

    old = _time.time() - truncation._CLEANUP_MAX_AGE_SECS - seconds_past_expiry
    os.utime(path, (old, old))


@pytest.fixture(autouse=True)
def _records_in_tmp(tmp_path, monkeypatch):
    # Copy records live in the data directory; keep them per test.
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(tmp_path / "data"))


def _copy(out, prefix="tool"):
    """A published copy, written more than the expiry ago."""
    copy = truncation.create_scratch_file(out, prefix)
    copy.handle.write("copy")
    copy.handle.flush()
    _age(copy.staging)
    return truncation.finish_scratch_file(copy)


def _staging_dir(tmp_path):
    return tmp_path / "data" / truncation._STAGING_DIR_NAME


def test_cleanup_removes_only_its_own_expired_copies(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    ours = [_copy(out, "tool"), _copy(out, "bash")]
    users = [out / "notes.md", out / "tool_report.md", out / "tool_123", out / ".flocks-scratch"]
    for path in users:
        path.write_text("x", encoding="utf-8")
        _age(path)
    monkeypatch.setattr(truncation, "_last_cleanup_by_dir", {})

    truncation._maybe_cleanup(out)

    assert not any(path.exists() for path in ours)
    # The user's files survive, however old and whatever their names, and
    # nothing of the bookkeeping is left in their folder.
    assert sorted(os.listdir(out)) == sorted(path.name for path in users)
    assert all(path.read_text(encoding="utf-8") == "x" for path in users)
    assert os.listdir(truncation._records_dir(out)) == []
    assert os.listdir(_staging_dir(tmp_path)) == []


def test_cleanup_never_removes_a_file_moved_in_later(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    _copy(out)
    # The user moves an old file of theirs into the folder after a copy was
    # written there (the workspace page can move files).
    theirs = tmp_path / "tool_123"
    theirs.write_text("mine", encoding="utf-8")
    _age(theirs)
    moved = out / "tool_123"
    theirs.rename(moved)
    monkeypatch.setattr(truncation, "_last_cleanup_by_dir", {})

    truncation._maybe_cleanup(out)

    assert moved.read_text(encoding="utf-8") == "mine"


def test_a_file_put_in_a_copys_place_is_not_removed(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    copy = _copy(out)
    copy.unlink()
    copy.write_text("mine now", encoding="utf-8")  # same name, another file
    _age(copy)
    monkeypatch.setattr(truncation, "_last_cleanup_by_dir", {})

    truncation._maybe_cleanup(out)

    assert copy.read_text(encoding="utf-8") == "mine now"


def test_a_copy_uploaded_over_in_place_is_not_removed(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    copy = _copy(out)
    inode = copy.stat().st_ino
    # A workspace upload of the same name writes into the file it finds.
    copy.write_bytes("uploaded by the user".encode("utf-8"))
    _age(copy, seconds_past_expiry=600)
    assert copy.stat().st_ino == inode
    monkeypatch.setattr(truncation, "_last_cleanup_by_dir", {})

    truncation._maybe_cleanup(out)

    assert copy.read_text(encoding="utf-8") == "uploaded by the user"


def test_a_folder_the_user_already_had_keeps_its_files(tmp_path, monkeypatch):
    out = tmp_path / "tool-output"
    out.mkdir()
    theirs = out / "tool_123"
    theirs.write_text("mine", encoding="utf-8")
    _age(theirs)

    assert truncation.prepare_scratch_dir(out) == out
    ours = _copy(out)
    monkeypatch.setattr(truncation, "_last_cleanup_by_dir", {})
    truncation._maybe_cleanup(out)

    # Copies written there are still cleaned; the user's file is not.
    assert not ours.exists()
    assert theirs.read_text(encoding="utf-8") == "mine"


def test_copies_never_overwrite_an_existing_file(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    monkeypatch.setattr(truncation.time, "time", lambda: 1_700_000_000.0)
    taken = out / "tool_1700000000000"
    taken.write_text("mine", encoding="utf-8")

    copy = truncation.create_scratch_file(out, "tool")
    copy.handle.write("copy")
    path = truncation.finish_scratch_file(copy)
    spill = truncation.create_scratch_file(out, "bash", binary=True)
    spill_path = truncation.finish_scratch_file(spill)

    assert taken.read_text(encoding="utf-8") == "mine"
    assert path == out / "tool_1700000000001"
    assert path.read_text(encoding="utf-8") == "copy"
    assert spill_path == out / "bash_1700000000000"


def test_a_copy_being_written_lives_outside_the_users_folder(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    monkeypatch.setattr(truncation.time, "time", lambda: 1_700_000_000.0)
    copy = truncation.create_scratch_file(out, "bash", binary=True)
    copy.handle.write(b"spilled output")
    # While the command runs, nothing of it is in the folder; the user puts a
    # file there under the very name the copy would get.
    assert os.listdir(out) == []
    theirs = out / "bash_1700000000000"
    theirs.write_text("mine", encoding="utf-8")

    published = truncation.finish_scratch_file(copy)

    assert theirs.read_text(encoding="utf-8") == "mine"
    assert published == out / "bash_1700000000001"
    assert published.read_bytes() == b"spilled output"

    dropped = truncation.create_scratch_file(out, "bash", binary=True)
    dropped.handle.write(b"half")
    truncation.discard_scratch_file(dropped)  # a cancelled command
    assert sorted(os.listdir(out)) == ["bash_1700000000000", "bash_1700000000001"]
    assert os.listdir(_staging_dir(tmp_path)) == []


def test_a_copy_that_cannot_be_kept_is_not_left_behind(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    # The record cannot be written: the published copy is taken back.
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / truncation._RECORDS_DIR_NAME).write_text("", encoding="utf-8")
    copy = truncation.create_scratch_file(out, "tool")
    copy.handle.write("copy")

    with pytest.raises(OSError):
        truncation.finish_scratch_file(copy)
    assert os.listdir(out) == []
    assert os.listdir(_staging_dir(tmp_path)) == []

    # Nowhere to write a copy at all: truncate_output still succeeds, without a path.
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("", encoding="utf-8")
    monkeypatch.setenv("FLOCKS_DATA_DIR", str(blocked))
    monkeypatch.setattr(truncation, "_ensure_output_dir", lambda: out)
    result = truncation.truncate_output("x" * (truncation.MAX_BYTES + 10))
    assert result.truncated and result.output_path is None
    assert os.listdir(out) == []


def test_cleanup_removes_only_copies_their_writer_left_behind(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    staging = _staging_dir(tmp_path)
    # A process that ended mid-write left its staged copy; another, still
    # running, has one too.
    staging.mkdir(parents=True)
    left = staging / "bash_1_4242.part"
    alive = staging / "bash_2_4343.part"
    for path in (left, alive):
        path.write_bytes(b"half")
        _age(path)
    monkeypatch.setattr(truncation, "_writer_gone", lambda pid: pid == 4242)
    # A command of this process still running, quiet for longer than the expiry.
    running = truncation.create_scratch_file(out, "bash", binary=True)
    running.handle.write(b"spilled so far")
    running.handle.flush()
    _age(running.staging)
    monkeypatch.setattr(truncation, "_last_cleanup_by_dir", {})

    truncation._maybe_cleanup(out)

    assert not left.exists()
    assert alive.exists()
    assert running.staging.exists()
    assert truncation.finish_scratch_file(running).read_bytes() == b"spilled so far"


def test_writer_check_never_guesses(monkeypatch):
    def gone(_pid, _signal):
        raise ProcessLookupError

    def not_ours(_pid, _signal):
        raise PermissionError

    def must_not_run(_pid, _signal):
        raise AssertionError("os.kill on Windows terminates the process")

    monkeypatch.setattr(truncation.os, "getpid", lambda: 1)  # never the probed pid
    monkeypatch.setattr(truncation.os, "name", "posix")
    monkeypatch.setattr(truncation.os, "kill", gone)
    assert truncation._writer_gone(4242) is True
    monkeypatch.setattr(truncation.os, "kill", not_ours)
    assert truncation._writer_gone(4242) is False
    # Windows: another process's staged copy is always left alone.
    monkeypatch.setattr(truncation.os, "name", "nt")
    monkeypatch.setattr(truncation.os, "kill", must_not_run)
    assert truncation._writer_gone(4242) is False


def test_a_copy_that_cannot_be_linked_is_not_published(tmp_path, monkeypatch):
    import errno

    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")

    def no_link(_source, _target):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(truncation.os, "link", no_link)
    copy = truncation.create_scratch_file(out, "tool")
    copy.handle.write("copy")

    # Across file systems a copy would be written under its final name while
    # others can reach it: not published at all, the caller gives no path.
    with pytest.raises(OSError):
        truncation.finish_scratch_file(copy)
    assert os.listdir(out) == []
    assert os.listdir(_staging_dir(tmp_path)) == []


def test_a_copy_changed_as_it_is_published_is_never_recorded(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    publish = truncation._publish

    def publish_then_rewrite(copy):
        final = publish(copy)
        final.write_bytes(b"uploaded at that moment")  # same inode, new content
        return final

    monkeypatch.setattr(truncation, "_publish", publish_then_rewrite)
    copy = truncation.create_scratch_file(out, "tool")
    copy.handle.write("copy")

    with pytest.raises(truncation.ScratchFileReplaced):
        truncation.finish_scratch_file(copy)
    (published,) = out.iterdir()
    assert published.read_bytes() == b"uploaded at that moment"
    assert not truncation._records_dir(out).exists()


def test_a_copy_changed_before_it_is_taken_back_stays(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    records_dir = truncation._records_dir

    def rewrite_then_fail(output_dir):
        (published,) = out.iterdir()
        published.write_bytes(b"uploaded at that moment")
        raise OSError("records cannot be written")

    monkeypatch.setattr(truncation, "_records_dir", rewrite_then_fail)
    copy = truncation.create_scratch_file(out, "tool")
    copy.handle.write("copy")

    with pytest.raises(OSError):
        truncation.finish_scratch_file(copy)
    # Not the copy any more, so not taken back.
    (published,) = out.iterdir()
    assert published.read_bytes() == b"uploaded at that moment"
    monkeypatch.setattr(truncation, "_records_dir", records_dir)


def test_cleanup_is_throttled_per_directory(tmp_path, monkeypatch):
    first = truncation.prepare_scratch_dir(tmp_path / "a")
    second = truncation.prepare_scratch_dir(tmp_path / "b")
    copies = [_copy(first), _copy(second)]
    monkeypatch.setattr(truncation, "_last_cleanup_by_dir", {})

    truncation._maybe_cleanup(first)
    truncation._maybe_cleanup(second)

    # One account's cleanup does not use up another's window.
    assert not any(copy.exists() for copy in copies)


def test_truncation_still_succeeds_when_the_copy_cannot_be_saved(monkeypatch):
    def refuse():
        raise PermissionError("process is a file")

    monkeypatch.setattr(truncation, "_ensure_output_dir", refuse)

    result = truncation.truncate_output("x" * (truncation.MAX_BYTES + 10))

    assert result.truncated is True
    assert result.output_path is None
    assert "The tool call succeeded but the output was truncated." in result.content


def test_small_window_cuts_below_the_default_minimum():
    window = 2048  # share: 614 tokens
    text = ("告警详情：主机 10.0.0.5 外连。" * 300) + ("ascii log line with result " * 400)
    notice = truncation.saved_output_notice("/ws/process/tool-output/tool_1")

    cut = truncation.fit_tool_result_to_window(text, window, suffix=notice)

    # Used to stop at 1000 characters, about 1038 tokens of this mix.
    assert estimate_tokens(cut) <= int(window * truncation.MAX_TOOL_RESULT_CONTEXT_SHARE)
    assert cut.startswith("告警详情") and cut.endswith(notice)


def test_window_without_room_for_a_preview_keeps_only_the_notice():
    window = 2048  # share: 614 tokens
    # A notice of ~580 tokens leaves no room for even a short preview.
    notice = truncation.saved_output_notice("/工作区/过程文件/" * 70 + "tool_1")
    assert 550 < estimate_tokens(notice) <= 614

    cut = truncation.fit_tool_result_to_window("告警" * 5000, window, suffix=notice)

    assert cut == notice.strip()


def test_json_cut_keeps_the_saved_path_inside_valid_json():
    import json

    notice = truncation.saved_output_notice("/ws/process/tool-output/tool_7")
    as_dict = json.dumps({"alerts": [{"id": i, "detail": "x" * 200} for i in range(200)]})
    as_list = json.dumps([{"id": i, "detail": "x" * 200} for i in range(200)])
    as_string = json.dumps("y" * 20000)

    for text in (as_dict, as_list, as_string):
        cut = truncation.truncate_tool_result_text_safe(text, 2000, suffix=notice)
        parsed = json.loads(cut)
        note = parsed[-1]["__note__"] if isinstance(parsed, list) else parsed["__note__"]
        assert "/ws/process/tool-output/tool_7" in note
        assert len(cut) <= 2000 + 200


def test_json_without_room_for_a_preview_stays_json():
    import json

    notice = truncation.saved_output_notice("/工作区/过程文件/" * 70 + "tool_1")
    text = json.dumps({"detail": "告警" * 5000}, ensure_ascii=False)

    cut = truncation.fit_tool_result_to_window(
        text, 2048, truncate=truncation.truncate_tool_result_text_safe, suffix=notice,
    )

    assert json.loads(cut) == {"__truncated__": True, "__note__": notice.strip()}


def test_notice_shrinks_to_what_a_tiny_window_holds():
    import json

    window = 1024  # share: 307 tokens
    medium = "/工作区/过程文件/" * 36 + "tool_1"  # full notice ~315, short ~294
    long = "/工作区/过程文件/" * 70 + "tool_1"  # neither fits
    budget = int(window * truncation.MAX_TOOL_RESULT_CONTEXT_SHARE)

    short = truncation.fit_tool_result_to_window("告警" * 5000, window, output_path=medium)
    bare = truncation.fit_tool_result_to_window("告警" * 5000, window, output_path=long)
    as_json = truncation.fit_tool_result_to_window(
        json.dumps({"detail": "告警" * 5000}, ensure_ascii=False),
        window,
        truncate=truncation.truncate_tool_result_text_safe,
        output_path=long,
    )

    # The saved copy is still named when a short notice fits.
    assert short.endswith(medium + "]") and estimate_tokens(short) <= budget
    assert bare == truncation._OMITTED_NOTICE
    assert json.loads(as_json) == {"__truncated__": True, "__note__": truncation._OMITTED_NOTICE}


def test_an_unfinished_copy_is_discarded(tmp_path):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    copy = truncation.create_scratch_file(out, "tool")
    copy.handle.write("half")

    truncation.discard_scratch_file(copy)

    assert os.listdir(out) == []
    assert os.listdir(_staging_dir(tmp_path)) == []


def test_a_linked_staging_directory_is_never_used(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    old = elsewhere / "bash_1_1.part"
    old.write_bytes(b"not flocks'")
    _age(old)
    (tmp_path / "data").mkdir()
    _staging_dir(tmp_path).symlink_to(elsewhere, target_is_directory=True)
    monkeypatch.setattr(truncation, "_last_cleanup_by_dir", {})

    with pytest.raises(NotADirectoryError):
        truncation.create_scratch_file(out, "tool")
    truncation._maybe_cleanup(out)

    assert old.read_bytes() == b"not flocks'"


def test_removal_takes_only_the_copy_it_checked(tmp_path):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    copy = _copy(out)
    state = truncation._state(os.lstat(copy))

    # Someone put another file at the name after the copy was looked at.
    copy.unlink()
    copy.write_text("mine", encoding="utf-8")

    assert truncation._remove_if_unchanged(copy, state) == "changed"
    assert copy.read_text(encoding="utf-8") == "mine"
    assert sorted(os.listdir(out)) == [copy.name]  # nothing left aside

    unchanged = _copy(out)
    assert truncation._remove_if_unchanged(
        unchanged, truncation._state(os.lstat(unchanged)),
    ) == "removed"
    assert not unchanged.exists()


def test_a_file_that_cannot_go_back_is_kept_aside_not_lost(tmp_path, monkeypatch):
    from flocks.tool import nofollow

    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    copy = _copy(out)
    state = truncation._state(os.lstat(copy))
    copy.unlink()
    copy.write_text("mine", encoding="utf-8")

    def taken(*_args, **_kwargs):
        raise FileExistsError("something new took the name")

    monkeypatch.setattr(nofollow, "_rename_noreplace", taken)

    assert truncation._remove_if_unchanged(copy, state) == "failed"
    kept = [path for path in out.iterdir()]
    assert [path.read_text(encoding="utf-8") for path in kept] == ["mine"]


def test_a_removal_that_failed_keeps_its_record(tmp_path, monkeypatch):
    out = truncation.prepare_scratch_dir(tmp_path / "tool-output")
    copy = _copy(out)
    monkeypatch.setattr(truncation, "_remove_if_unchanged", lambda _path, _state: "failed")
    monkeypatch.setattr(truncation, "_last_cleanup_by_dir", {})

    truncation._maybe_cleanup(out)

    assert copy.exists()
    assert os.listdir(truncation._records_dir(out)) == [copy.name]  # tried again later


def test_a_junction_counts_as_a_link():
    class Junction:
        def is_symlink(self):
            return False

        def is_junction(self):
            return True

    assert truncation._is_link(Junction()) is True
