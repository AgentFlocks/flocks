"""
Tool output truncation module

Limits tool output size to prevent context window overflow.
Inspired by Flocks' ported src/tool/truncation.ts

When output exceeds limits, saves full content to a temporary file
and returns a truncated version with a pointer to the full output.

Supports:
- Static limits (line/byte based)
- Dynamic limits based on model context window
- Head+tail truncation to preserve error messages at the end
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Callable, Optional

from flocks.utils.log import Log
from flocks.utils.token_estimate import estimate_tokens
from flocks.workspace.manager import PROCESS_DIR, WorkspaceManager

log = Log.create(service="tool.truncation")

MAX_LINES = 1000
MAX_BYTES = 100 * 1024  # 100 KB

MAX_TOOL_RESULT_CONTEXT_SHARE = 0.3
HARD_MAX_TOOL_RESULT_CHARS = 100_000
MIN_KEEP_CHARS = 1_000
# Re-cuts fit_tool_result_to_window may take to bring a result under budget,
# and the fewest characters of the output it keeps before giving up on a
# preview (a window too small for one) and keeping only the notice.
_FIT_ATTEMPTS = 8
_FIT_FLOOR_CHARS = 64
_OMITTED_NOTICE = "[Output omitted: too large for the model's context window.]"

_OUTPUT_DIR: Optional[Path] = None

# Cleanup: keep files for at most 4 hours
_CLEANUP_MAX_AGE_SECS = 4 * 3600
_CLEANUP_INTERVAL_SECS = 600  # run at most once per 10 min per directory
_last_cleanup_by_dir: dict[str, float] = {}
# The names truncate_output and the bash tool's spill give their copies.
_SCRATCH_NAME_RE = re.compile(r"^(?:tool|bash)_\d+$")
_SCRATCH_PREFIXES = ("tool", "bash")
_SCRATCH_CREATE_ATTEMPTS = 1_000
# A copy is written in the data directory (out of the user's sight and reach)
# and only published into the copies directory, under a name nothing has yet,
# once complete.  Its record, one small file per copy also in the data
# directory, holds the published file's device, inode, size and modification
# time: cleanup removes a copy only while it is still exactly that file, so
# one the user made, moved in, put in its place or uploaded over it stays.
_RECORDS_DIR_NAME = "tool-output-records"
_STAGING_DIR_NAME = "tool-output-staging"
# Staged copies this process is still writing: a command may stay quiet for
# longer than the expiry after spilling, and its copy must survive that.
_active_staging: set[str] = set()
_STAGING_NAME_RE = re.compile(r"^(?:tool|bash)_\d+_(\d+)\.part$")


def _ensure_output_dir() -> Path:
    """Directory for full copies of truncated tool output.

    Under the workspace's ``process/`` area, not the dated ``outputs/``: these
    are scratch copies (removed after a few hours), not deliverables, and the
    outputs directory is where users look for what the agent produced.
    """
    global _OUTPUT_DIR
    if _OUTPUT_DIR is None:
        manager = WorkspaceManager.get_instance()
        manager.ensure_dirs()
        base = manager.get_workspace_dir() / PROCESS_DIR / "tool-output"
        _OUTPUT_DIR = prepare_scratch_dir(base)
    return _OUTPUT_DIR


def prepare_scratch_dir(path: Path) -> Path:
    """Create ``path`` for full copies of cut output and return it.

    Files already there are left alone: copies are published under names
    nothing has, and cleanup only ever removes the copies it recorded.
    """
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise NotADirectoryError(f"not a directory for tool output copies: {path}")
    return path


@dataclass
class ScratchCopy:
    """A full copy being written (create_scratch_file).

    ``handle`` writes to ``staging``, a file in the data directory; nothing is
    in the copies directory until finish_scratch_file publishes it there.
    """

    output_dir: Path
    prefix: str
    staging: Path
    handle: Any


class ScratchFileReplaced(OSError):
    """Something else took a published copy's name before it was recorded."""


def create_scratch_file(output_dir: Path, prefix: str, *, binary: bool = False) -> ScratchCopy:
    """Start a full copy for ``output_dir``; write through ``.handle``.

    The file is written where only Flocks writes (the data directory), so
    nothing a user does in the copies directory meanwhile (an upload under
    the same name, a file moved in) touches it.  Hand it to
    finish_scratch_file once written, or to discard_scratch_file.
    """
    if prefix not in _SCRATCH_PREFIXES:
        raise ValueError(f"unknown scratch prefix: {prefix}")
    from flocks.db_backend import data_dir

    staging_dir = data_dir() / _STAGING_DIR_NAME
    staging_dir.mkdir(parents=True, exist_ok=True)
    if _is_link(staging_dir) or not staging_dir.is_dir():
        raise NotADirectoryError(f"not a staging directory: {staging_dir}")
    for _ in range(_SCRATCH_CREATE_ATTEMPTS):
        staging = staging_dir / f"{prefix}_{time.time_ns()}_{os.getpid()}.part"
        try:
            if binary:
                handle = open(staging, "xb")  # noqa: SIM115 - finish/discard close it
            else:
                handle = open(staging, "x", encoding="utf-8")  # noqa: SIM115
        except FileExistsError:
            continue
        _active_staging.add(str(staging))
        return ScratchCopy(Path(output_dir), prefix, staging, handle)
    raise FileExistsError(f"no free name for a {prefix} copy in {staging_dir}")


def _records_dir(output_dir: Path) -> Path:
    import hashlib

    from flocks.db_backend import data_dir

    key = hashlib.sha256(os.path.abspath(output_dir).encode("utf-8")).hexdigest()[:32]
    return data_dir() / _RECORDS_DIR_NAME / key


def _state(status: os.stat_result) -> tuple[int, int, int, int]:
    """What identifies a finished copy: device, inode, size, modification time."""
    return (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns)


def _remove_if_unchanged(path: Path, state: tuple[int, int, int, int]) -> str:
    """Remove ``path`` only if it is still exactly the copy ``state`` says.

    Through flocks.tool.nofollow's verified removal: the entry is renamed
    aside under a private name first and checked there, so what is checked
    is what is removed; anything else (someone put another file there
    between a look and the removal) goes back under its name without
    replacing what may have been put there since, or stays aside and is
    logged.  "removed", "changed" (not the copy, or gone) or "failed"
    (nothing removed, try again later).
    """
    from flocks.tool import nofollow

    def is_the_copy(status: os.stat_result) -> bool:
        return stat.S_ISREG(status.st_mode) and _state(status) == state

    try:
        with nofollow.directory(os.path.realpath(path.parent)) as found:
            if nofollow._remove_verified(found, path.name, is_the_copy):
                return "removed"
            return "changed"
    except FileNotFoundError:
        return "changed"
    except nofollow.Stranded as exc:
        log.warn("truncation.removal_stranded", {"path": exc.path, "kept_at": exc.kept_at})
        return "failed"
    except OSError as exc:
        log.debug("truncation.removal_failed", {"path": str(path), "error": str(exc)})
        return "failed"


def _publish(copy: ScratchCopy) -> Path:
    """Give the finished copy a name in the copies directory nothing has yet.

    A hard link of the staged file: it never replaces anything, and the file
    is complete before it has a name there.  Where no hard link can be made
    (another file system) the copy is not published; the caller gives no
    path.
    """
    stamp = int(time.time() * 1000)
    for offset in range(_SCRATCH_CREATE_ATTEMPTS):
        final = copy.output_dir / f"{copy.prefix}_{stamp + offset}"
        try:
            os.link(copy.staging, final)
        except FileExistsError:
            continue
        return final
    raise FileExistsError(f"no free name for a {copy.prefix} copy in {copy.output_dir}")


def finish_scratch_file(copy: ScratchCopy) -> Path:
    """Publish a written copy into its copies directory and record it.

    Returns the copy's path there.  Its state (device, inode, size and
    modification time) is fixed before it is published; it is recorded only
    while the published name still shows exactly that, and taken back only
    then.  Anything else found there (ScratchFileReplaced) is left alone.
    When anything fails the staged file is removed (it is Flocks' own) and the
    error raised; the caller then gives no path.
    """
    try:
        copy.handle.close()  # flushes: the copy is complete only after this
        finished = _state(os.lstat(copy.staging))
        final = _publish(copy)
        if _state(os.lstat(final)) != finished:
            raise ScratchFileReplaced(f"{final} changed as it was published")
        try:
            records = _records_dir(copy.output_dir)
            records.mkdir(parents=True, exist_ok=True)
            fd = os.open(records / final.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as record:
                record.write("\t".join(str(value) for value in finished) + "\n")
        except BaseException:
            # Never recorded, so it would never expire: take the published
            # copy back, if that name still shows exactly it.
            _remove_if_unchanged(final, finished)
            raise
        return final
    finally:
        _remove_staging(copy)


def discard_scratch_file(copy: Optional[ScratchCopy]) -> None:
    """Drop a copy that will not be finished (an error, a cancel).  Never raises."""
    if copy is not None:
        _remove_staging(copy)


def _remove_staging(copy: ScratchCopy) -> None:
    _active_staging.discard(str(copy.staging))
    try:
        copy.handle.close()
    except Exception:
        pass
    try:
        copy.staging.unlink()
    except OSError:
        pass


def _is_link(path: Path) -> bool:
    """A symbolic link, or on Windows a directory junction."""
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or bool(is_junction and is_junction())


def _writer_gone(pid: int) -> bool:
    """Whether the process that staged a copy has ended (never guessed)."""
    if pid == os.getpid():
        return True  # this process: _active_staging says what it still writes
    if os.name == "nt":
        return False  # no cheap check: leave another process's files alone
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _cleanup_staging(cutoff: float) -> None:
    """Remove staged copies a process left behind (it ended mid-write).

    Only old ones whose writer is gone: one this process is still writing,
    or another live process's, stays however old.
    """
    from flocks.db_backend import data_dir

    staging_dir = data_dir() / _STAGING_DIR_NAME
    if _is_link(staging_dir):
        return  # not the directory Flocks made: leave it alone
    try:
        entries = list(os.scandir(staging_dir))
    except FileNotFoundError:
        return
    for entry in entries:
        match = _STAGING_NAME_RE.match(entry.name)
        if not match or entry.path in _active_staging:
            continue
        try:
            if (
                entry.is_file(follow_symlinks=False)
                and entry.stat(follow_symlinks=False).st_mtime < cutoff
                and _writer_gone(int(match.group(1)))
            ):
                os.unlink(entry.path)
        except OSError:
            pass


def _maybe_cleanup(output_dir: Path) -> None:
    """Remove this module's copies older than _CLEANUP_MAX_AGE_SECS.

    Only copies finish_scratch_file published and recorded for this
    directory, and only
    while they are still the file it recorded (a regular file with the same
    device, inode, size and modification time).  Throttled per directory: an
    extension may give each account its own.
    """
    now = time.time()
    key = str(output_dir)
    if now - _last_cleanup_by_dir.get(key, 0.0) < _CLEANUP_INTERVAL_SECS:
        return
    _last_cleanup_by_dir[key] = now

    try:
        _cleanup_staging(now - _CLEANUP_MAX_AGE_SECS)
        records = _records_dir(output_dir)
        try:
            names = os.listdir(records)
        except FileNotFoundError:
            return
        cutoff_ns = int((now - _CLEANUP_MAX_AGE_SECS) * 1_000_000_000)
        removed = 0
        for name in names:
            if not _SCRATCH_NAME_RE.match(name):
                continue
            record = records / name
            try:
                fields = record.read_text(encoding="utf-8").split()
                device, inode, size, mtime_ns = (int(value) for value in fields)
            except (OSError, ValueError):
                continue
            try:
                status = os.lstat(output_dir / name)
            except FileNotFoundError:
                status = None
            if status is not None and (
                stat.S_ISREG(status.st_mode)
                and (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns)
                == (device, inode, size, mtime_ns)
            ):
                if mtime_ns >= cutoff_ns:
                    continue  # still fresh
                outcome = _remove_if_unchanged(output_dir / name, (device, inode, size, mtime_ns))
                if outcome == "failed":
                    continue  # keep the record: try again next time
                if outcome == "removed":
                    removed += 1
            # Removed now, gone already, or changed since (no longer ours).
            try:
                record.unlink()
            except OSError:
                pass
        if removed:
            log.debug("truncation.cleanup", {"removed": removed})
    except Exception as e:
        log.debug("truncation.cleanup_error", {"error": str(e)})


@dataclass
class TruncateResult:
    content: str
    truncated: bool
    output_path: Optional[str] = None


def truncate_output(
    text: str,
    *,
    max_lines: int = MAX_LINES,
    max_bytes: int = MAX_BYTES,
    direction: str = "head",
    has_task_tool: bool = False,
) -> TruncateResult:
    """
    Truncate tool output that exceeds size limits.

    Args:
        text: Raw tool output text.
        max_lines: Maximum number of lines to keep.
        max_bytes: Maximum byte size to keep.
        direction: "head" keeps the first N lines, "tail" keeps the last N.
        has_task_tool: Whether the current agent can use delegate_task.

    Returns:
        TruncateResult with (possibly truncated) content.
    """
    if not text:
        return TruncateResult(content=text, truncated=False)

    lines = text.split("\n")
    # A trailing newline ends the last line; it must not count as one more
    # (otherwise exactly ``max_lines`` lines of ``seq`` output get "truncated"
    # by dropping an empty string and the count is off by one).
    if len(lines) > 1 and lines[-1] == "":
        lines.pop()
    total_bytes = len(text.encode("utf-8"))

    if len(lines) <= max_lines and total_bytes <= max_bytes:
        return TruncateResult(content=text, truncated=False)

    out: list[str] = []
    byte_count = 0
    hit_bytes = False

    if direction == "head":
        for i, line in enumerate(lines):
            if i >= max_lines:
                break
            size = len(line.encode("utf-8")) + (1 if out else 0)
            if byte_count + size > max_bytes:
                hit_bytes = True
                break
            out.append(line)
            byte_count += size
    else:
        # Build in reverse, then flip — avoids O(n²) insert(0, …)
        rev: list[str] = []
        for i in range(len(lines) - 1, -1, -1):
            if len(rev) >= max_lines:
                break
            size = len(lines[i].encode("utf-8")) + (1 if rev else 0)
            if byte_count + size > max_bytes:
                hit_bytes = True
                break
            rev.append(lines[i])
            byte_count += size
        out = rev[::-1]

    removed = total_bytes - byte_count if hit_bytes else len(lines) - len(out)
    unit = "bytes" if hit_bytes else "lines"
    preview = "\n".join(out)

    # The copy is a convenience: when its directory cannot be had (not
    # writable, a file in its place, refused by an extension) the tool still
    # succeeds, with the preview and without a path.
    filepath_str: Optional[str] = None
    try:
        output_dir = _ensure_output_dir()
        _maybe_cleanup(output_dir)
        copy = create_scratch_file(output_dir, "tool")
        try:
            copy.handle.write(text)
        except BaseException:
            discard_scratch_file(copy)
            raise
        filepath_str = str(finish_scratch_file(copy))
    except Exception as e:
        log.warn("truncation.save_error", {"error": str(e)})

    if has_task_tool and filepath_str:
        hint = (
            f"The tool call succeeded but the output was truncated. "
            f"Full output saved to: {filepath_str}\n"
            f"Use delegate_task to have an explore agent process this file with Grep and Read "
            f"(with offset/limit). Do NOT read the full file yourself - delegate to save context."
        )
    elif filepath_str:
        hint = (
            f"The tool call succeeded but the output was truncated. "
            f"Full output saved to: {filepath_str}\n"
            f"Use Grep to search the full content or Read with offset/limit to view specific sections."
        )
    else:
        hint = "The tool call succeeded but the output was truncated."

    if direction == "head":
        message = f"{preview}\n\n...{removed} {unit} truncated...\n\n{hint}"
    else:
        message = f"...{removed} {unit} truncated...\n\n{hint}\n\n{preview}"

    log.info("truncation.applied", {
        "original_lines": len(lines),
        "original_bytes": total_bytes,
        "kept_lines": len(out),
        "kept_bytes": byte_count,
        "direction": direction,
    })

    return TruncateResult(content=message, truncated=True, output_path=filepath_str)


# ---------------------------------------------------------------------------
# Dynamic context-window-aware truncation
# ---------------------------------------------------------------------------

_IMPORTANT_TAIL_RE = re.compile(
    r"\b(error|exception|failed|fatal|traceback|panic|stack trace|errno|exit code"
    r"|total|summary|result|complete|finished|done)\b",
    re.IGNORECASE,
)


def _has_important_tail(text: str) -> bool:
    """Check if the tail contains error/result patterns worth keeping.

    The detection window (2000 chars) matches the tail_budget cap in
    truncate_tool_result_text so we only flag content we can actually retain.
    """
    tail = text[-2000:]
    if _IMPORTANT_TAIL_RE.search(tail):
        return True
    stripped = tail.rstrip()
    if stripped.endswith("}") or stripped.endswith("]"):
        return True
    return False


def calculate_max_tool_result_chars(context_window_tokens: int) -> int:
    """Max chars for a single tool result based on the model's context window."""
    max_tokens = int(context_window_tokens * MAX_TOOL_RESULT_CONTEXT_SHARE)
    max_chars = max_tokens * 4  # ~4 chars/token heuristic
    return min(max_chars, HARD_MAX_TOOL_RESULT_CHARS)


def saved_output_notice(output_path: Optional[str]) -> str:
    """The note that tells the model where a cut tool output was saved."""
    if not isinstance(output_path, str) or not output_path:
        return ""
    return (
        "\n\n[Output truncated to fit the model's context window. Full output "
        f"saved to: {output_path}. Use Grep or Read with offset/limit to view "
        "specific sections.]"
    )


def fit_tool_result_to_window(
    text: str,
    context_window_tokens: int,
    *,
    truncate: Optional[Callable[..., str]] = None,
    suffix: str = "",
    output_path: Optional[str] = None,
) -> Optional[str]:
    """``text`` cut to its share of the window, or None when it fits already.

    The first cut is sized from the text's average density, but the head and
    tail it keeps can be denser (Chinese at the start, English after), so the
    result, notice included, is measured and cut again smaller until it fits,
    below MIN_KEEP_CHARS when the window is small.  When not even a short
    preview fits, only a notice is kept, the longest that fits.
    ``output_path`` (where the tool saved the full output) goes in the
    notice; ``suffix`` replaces the notice when given.  ``truncate`` is
    truncate_tool_result_text or its JSON-safe variant.
    """
    max_chars = tool_result_char_budget(text, context_window_tokens)
    if max_chars is None:
        return None
    if not suffix:
        suffix = saved_output_notice(output_path)
    cut = truncate or truncate_tool_result_text
    max_tokens = int(context_window_tokens * MAX_TOOL_RESULT_CONTEXT_SHARE)

    def cut_to(chars: int) -> str:
        return cut(text, chars, suffix=suffix, min_keep_chars=min(MIN_KEEP_CHARS, chars))

    result = cut_to(max_chars)
    for _ in range(_FIT_ATTEMPTS):
        tokens = estimate_tokens(result)
        if tokens <= max_tokens:
            return result
        if max_chars <= _FIT_FLOOR_CHARS:
            break
        max_chars = max(_FIT_FLOOR_CHARS, int(max_chars * max_tokens / tokens * 0.95))
        result = cut_to(max_chars)
    if estimate_tokens(result) <= max_tokens:
        return result
    return _omitted_result(
        text,
        suffix,
        output_path,
        max_tokens,
        json_safe=cut is truncate_tool_result_text_safe,
    )


def _omitted_result(
    text: str,
    suffix: str,
    output_path: Optional[str],
    max_tokens: int,
    *,
    json_safe: bool,
) -> str:
    """A notice alone, for a window with no room for a preview.

    The full notice when it fits, else a short one that still names the
    saved copy, else the shortest; as JSON when the output was JSON and the
    caller keeps JSON valid.
    """
    notes = [suffix.strip()]
    if isinstance(output_path, str) and output_path:
        notes.append(f"[Output omitted to fit the context window. Full output: {output_path}]")
    notes.append(_OMITTED_NOTICE)
    as_json = json_safe and _parses_as_json(text)
    rendered = ""
    for note in (note for note in notes if note):
        rendered = (
            json.dumps({"__truncated__": True, "__note__": note}, ensure_ascii=False)
            if as_json
            else note
        )
        if estimate_tokens(rendered) <= max_tokens:
            break
    return rendered


def _parses_as_json(text: str) -> bool:
    stripped = text.lstrip()
    if not stripped or stripped[0] not in '{["':
        return False
    try:
        json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return False
    return True


def tool_result_char_budget(text: str, context_window_tokens: int) -> Optional[int]:
    """Characters ``text`` may keep as one tool result, or None when it fits.

    The share of the window is counted in tokens with the shared estimate, so
    Chinese text (about one token per character, not four) is cut to the
    same share as English instead of four times it.
    """
    max_chars = calculate_max_tool_result_chars(context_window_tokens)
    max_tokens = int(context_window_tokens * MAX_TOOL_RESULT_CONTEXT_SHARE)
    tokens = estimate_tokens(text)
    if len(text) <= max_chars and tokens <= max_tokens:
        return None
    if tokens > max_tokens > 0:
        max_chars = min(max_chars, int(len(text) * max_tokens / tokens))
    return max(MIN_KEEP_CHARS, max_chars)


def truncate_tool_result_text(
    text: str,
    max_chars: int,
    *,
    suffix: str = "",
    min_keep_chars: int = MIN_KEEP_CHARS,
) -> str:
    """Truncate text with head+tail strategy when tail has important content."""
    if len(text) <= max_chars:
        return text

    if not suffix:
        suffix = (
            "\n\n[Content truncated - original was too large for the model's context window. "
            "Use offset/limit parameters or request specific sections for large content.]"
        )

    budget = max(min_keep_chars, max_chars - len(suffix))

    if _has_important_tail(text) and budget > min_keep_chars * 2:
        tail_budget = min(int(budget * 0.3), 2_000)
        middle_marker = "\n\n[... middle content omitted - showing head and tail ...]\n\n"
        head_budget = budget - tail_budget - len(middle_marker)

        if head_budget > min_keep_chars:
            head_cut = head_budget
            head_nl = text.rfind("\n", 0, head_budget)
            if head_nl > head_budget * 0.8:
                head_cut = head_nl

            tail_start = len(text) - tail_budget
            tail_nl = text.find("\n", tail_start)
            if tail_nl != -1 and tail_nl < tail_start + tail_budget * 0.2:
                tail_start = tail_nl + 1

            return text[:head_cut] + middle_marker + text[tail_start:] + suffix

    cut_point = budget
    last_nl = text.rfind("\n", 0, budget)
    if last_nl > budget * 0.8:
        cut_point = last_nl
    return text[:cut_point] + suffix


def truncate_tool_result_dynamic(
    text: str,
    context_window_tokens: int,
) -> tuple[str, bool]:
    """Truncate a tool result string to fit within a share of the context window.

    Returns (possibly_truncated_text, was_truncated).
    """
    result = fit_tool_result_to_window(text, context_window_tokens)
    if result is None or result == text:
        return text, False
    return result, True


# ---------------------------------------------------------------------------
# JSON-safe truncation (T3 — see docs/design/context-compaction-v2.md §T3)
# ---------------------------------------------------------------------------
#
# The character-level ``truncate_tool_result_text`` is great for free-form
# logs but can leave a JSON payload syntactically broken — when that
# happens Anthropic's API returns ``invalid tool_result`` and Claude
# refuses to recover.  ``truncate_tool_result_text_safe`` parses the
# payload, recursively shrinks string / list / dict values until it fits
# inside ``max_chars``, and falls back to the character truncator only
# when the input is not JSON or trimming did not converge.
#

_JSON_TRUNC_MARKER = "...[truncated]"


def truncate_tool_result_text_safe(
    text: str,
    max_chars: int,
    *,
    suffix: str = "",
    min_keep_chars: int = MIN_KEEP_CHARS,
) -> str:
    """JSON-aware truncation; falls back to character truncation on plain text.

    Guarantees: when the input parses as JSON, the returned string also
    parses as JSON (no half-cut keys, no orphan brackets), and ``suffix``
    (where the full output was saved) is kept inside it as ``__note__``.
    When parsing fails the function delegates to ``truncate_tool_result_text``
    so callers can use this as a drop-in replacement.
    """
    if len(text) <= max_chars:
        return text

    stripped = text.lstrip()
    if not stripped or stripped[0] not in '{["':
        return truncate_tool_result_text(
            text, max_chars, suffix=suffix, min_keep_chars=min_keep_chars,
        )

    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return truncate_tool_result_text(
            text, max_chars, suffix=suffix, min_keep_chars=min_keep_chars,
        )

    note = suffix.strip()
    # Room for the note in the serialised form ("__note__" key, quotes, escapes).
    note_room = len(json.dumps(note, ensure_ascii=False)) + 16 if note else 0
    truncated = _truncate_json_value(data, budget=max(64, max_chars - note_room))
    if note:
        truncated = _with_json_note(truncated, note)
    try:
        serialized = json.dumps(truncated, ensure_ascii=False)
    except (TypeError, ValueError):
        return truncate_tool_result_text(
            text, max_chars, suffix=suffix, min_keep_chars=min_keep_chars,
        )

    if len(serialized) > max_chars:
        # Recursion didn't converge (e.g. dict with thousands of keys).
        # Wrap a slice of the serialised form into a small valid-JSON
        # envelope.  We deliberately avoid ``truncate_tool_result_text``
        # here because it appends human-readable suffixes that would
        # break ``json.loads`` on the consumer side.
        preview_budget = max(64, max_chars - 200)
        preview = serialized[:preview_budget]
        envelope = {
            "__truncated__": True,
            "reason": "budget_exceeded",
            "preview": preview,
        }
        if note:
            envelope["__note__"] = note
        wrapped = json.dumps(envelope, ensure_ascii=False)
        if len(wrapped) > max_chars:
            # Last resort: char truncate the envelope's preview string.
            envelope["preview"] = preview[: max(32, max_chars // 2)]
            wrapped = json.dumps(envelope, ensure_ascii=False)
        return wrapped
    return serialized


def _with_json_note(value: Any, note: str) -> Any:
    """``value`` carrying ``note`` where a JSON reader keeps it."""
    if isinstance(value, dict):
        return {**value, "__note__": note}
    if isinstance(value, list):
        return [*value, {"__note__": note}]
    return {"__truncated__": True, "preview": value, "__note__": note}


def _truncate_json_value(value: Any, budget: int) -> Any:
    """Recursively shrink ``value`` until ``json.dumps(value)`` ≤ ``budget``.

    The budget is approximate (counted in characters of the serialised
    form), not a hard contract — callers should re-check ``len(...)`` and
    fall back to character truncation if necessary.
    """
    try:
        serialized = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return _JSON_TRUNC_MARKER
    if len(serialized) <= budget:
        return value

    if isinstance(value, str):
        keep = max(64, budget - len(_JSON_TRUNC_MARKER) - 2)
        if keep >= len(value):
            return value
        return value[:keep] + _JSON_TRUNC_MARKER

    if isinstance(value, list):
        truncated_list: list[Any] = []
        # Reserve ~10% of the budget for the tail ``__truncated__``
        # marker + JSON brackets / commas so we don't have to fall back
        # to the character truncator after this branch completes.
        inner_budget = max(64, int(budget * 0.9) - 60)
        remaining = inner_budget
        for idx, item in enumerate(value):
            item_serialized = json.dumps(item, ensure_ascii=False, default=str)
            if len(item_serialized) > remaining:
                if remaining > 80:
                    # Try to keep a smaller version of this item.
                    smaller = _truncate_json_value(item, max(64, remaining // 2))
                    truncated_list.append(smaller)
                truncated_list.append({
                    "__truncated__": True,
                    "omitted_items": len(value) - idx - 1,
                })
                break
            truncated_list.append(item)
            remaining -= len(item_serialized) + 1  # +1 for the comma
        # Final guard: pop items from the tail until we are under budget.
        while truncated_list and len(json.dumps(truncated_list, ensure_ascii=False)) > budget:
            truncated_list.pop()
        return truncated_list

    if isinstance(value, dict):
        truncated_dict: dict[str, Any] = {}
        remaining = budget
        omitted_keys: list[str] = []
        items = list(value.items())
        for idx, (k, v) in enumerate(items):
            try:
                v_serialized = json.dumps(v, ensure_ascii=False, default=str)
                k_serialized = json.dumps(k, ensure_ascii=False)
            except (TypeError, ValueError):
                omitted_keys.append(str(k))
                continue
            entry_size = len(v_serialized) + len(k_serialized) + 4  # ': ' + ', '
            if entry_size > remaining:
                if remaining > 80 and isinstance(v, (str, list, dict)):
                    truncated_dict[k] = _truncate_json_value(v, max(64, remaining // 2))
                    remaining = max(0, remaining - entry_size // 2)
                else:
                    omitted_keys.append(str(k))
                continue
            truncated_dict[k] = v
            remaining -= entry_size
            if remaining < 64:
                # Any keys we haven't visited yet are dropped — surface
                # them so the LLM knows we didn't silently lose fields.
                omitted_keys.extend(str(rest_k) for rest_k, _ in items[idx + 1:])
                break
        if omitted_keys:
            truncated_dict["__truncated__"] = True
            truncated_dict["__omitted_keys__"] = omitted_keys[:32]
        return truncated_dict

    # Numbers / bool / None / unknown types — return as-is.  They contribute
    # negligible characters and aren't expected to be massive.
    return value
