"""
Read Tool - File reading with support for text, images, and PDFs

Reads files from the local filesystem, supporting:
- Text files with line numbers
- Image files (returns base64 data)
- PDF files (returns base64 data)
- Binary file detection and rejection
"""

import os
import asyncio
import errno
import stat
import time
import json
import base64
import mimetypes
from pathlib import Path
from typing import Optional, List, Dict, Any

from flocks.tool import nofollow
from flocks.tool.registry import (
    ToolRegistry, ToolCategory, ToolParameter, ParameterType, ToolResult, ToolContext
)
from flocks.tool.path_utils import changed_before_asking, resolve_tool_path, sandbox_read_reaches_project
from flocks.tool.tool_output_limits import (
    get_read_max_lines,
    get_read_max_bytes,
    get_read_max_line_length,
)
from flocks.utils.content_type import IMAGE, PDF, SAMPLE_BYTES, detect_bytes
from flocks.utils.log import Log
from flocks.utils.id import Identifier


log = Log.create(service="tool.read")

# Built-in defaults — overridable via ``toolOutput`` in flocks.json.
# Use the helpers from tool_output_limits instead of these constants directly
# when performing a read, so that config overrides take effect at runtime.
DEFAULT_READ_LIMIT = 2000
MAX_LINE_LENGTH = 2000
MAX_BYTES = 50 * 1024  # 50 KB


# Attachments are encoded in one off-loop operation, with a fixed memory cap.
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_TEXT_SCAN_CHARS = 16 * 1024 * 1024
MAX_TEXT_SCAN_SECONDS = 5.0


def _rewind(fd):
    try:
        os.lseek(fd, 0, os.SEEK_SET)
    except OSError:
        pass  # a pipe or a device: read on from where it is


def _open_text(source, encoding="utf-8"):
    """A text stream over ``source``: a path, or an open descriptor read from its start.

    A descriptor is left open for its owner.
    """
    if isinstance(source, int):
        _rewind(source)
        return open(source, "r", encoding=encoding, errors="replace", closefd=False)
    return open(source, "r", encoding=encoding, errors="replace")


def _read_from_start(fd, size):
    """Up to ``size`` bytes of the open file ``fd`` from its start."""
    _rewind(fd)
    with open(fd, "rb", closefd=False) as stream:
        return stream.read(size)


def _read_text_window(filepath, offset, limit, max_bytes, max_line_length, encoding="utf-8"):
    """Read a bounded window without materializing the rest of the file.

    ``filepath`` may also be a descriptor the caller opened.
    """
    lines = []
    index = 0
    consumed = 0
    output_bytes = 0
    shortened = False
    deadline = time.monotonic() + MAX_TEXT_SCAN_SECONDS
    with _open_text(filepath, encoding) as stream:
        while True:
            if time.monotonic() >= deadline or consumed >= MAX_TEXT_SCAN_CHARS:
                raise ValueError("Requested offset/window exceeds the read scan budget; use search or a smaller file")
            # Bounded readline also handles a single enormous line safely.
            segment = stream.readline(min(65536, MAX_TEXT_SCAN_CHARS - consumed))
            consumed += len(segment)
            if not segment:
                return lines, False, index, False, shortened
            if index >= offset + limit:
                return lines, True, None, False, shortened
            prefix = segment[:max_line_length]
            line_shortened = len(segment.rstrip("\n")) > max_line_length
            while not segment.endswith("\n"):
                if time.monotonic() >= deadline or consumed >= MAX_TEXT_SCAN_CHARS:
                    raise ValueError("A line exceeds the read scan budget; use a text search for this file")
                segment = stream.readline(min(65536, MAX_TEXT_SCAN_CHARS - consumed))
                consumed += len(segment)
                if not segment:
                    break
                if len(prefix) < max_line_length:
                    prefix += segment[:max_line_length - len(prefix)]
                line_shortened = True
            if index >= offset:
                line = prefix.rstrip("\n") + ("..." if line_shortened else "")
                remaining = max_bytes - output_bytes - (1 if lines else 0)
                encoded = line.encode("utf-8")
                if len(encoded) > remaining:
                    if not lines and remaining > 0:
                        lines.append(encoded[:remaining].decode("utf-8", errors="ignore"))
                    return lines, True, None, True, True
                lines.append(line)
                output_bytes += len(encoded) + (1 if len(lines) > 1 else 0)
                shortened = shortened or line_shortened
            index += 1


def _read_line_slice(filepath, line_index, column_start, column_count, encoding="utf-8"):
    """Read one character slice of one line without materializing the file.

    Returns ``(selected, total_columns)``, or ``None`` when the file has no
    line ``line_index``. The file is opened like ``_read_text_window`` so line
    numbers match ordinary reads, and the same scan budget applies.
    """
    index = 0
    consumed = 0
    deadline = time.monotonic() + MAX_TEXT_SCAN_SECONDS

    def next_segment():
        nonlocal consumed
        if time.monotonic() >= deadline or consumed >= MAX_TEXT_SCAN_CHARS:
            raise ValueError("Requested line exceeds the read scan budget; use a text search for this file")
        segment = stream.readline(min(65536, MAX_TEXT_SCAN_CHARS - consumed))
        consumed += len(segment)
        return segment

    with _open_text(filepath, encoding) as stream:
        segment = next_segment()
        while segment and index < line_index:
            if segment.endswith("\n"):
                index += 1
            segment = next_segment()
        if not segment:
            return None
        # Keep only the requested characters; the rest of the line is counted.
        length = 0
        selected = []
        while segment:
            text = segment[:-1] if segment.endswith("\n") else segment
            lo = max(column_start - length, 0)
            hi = min(column_start + column_count - length, len(text))
            if lo < hi:
                selected.append(text[lo:hi])
            length += len(text)
            if segment.endswith("\n"):
                break
            segment = next_segment()
        return "".join(selected), length


# Binary file extensions
BINARY_EXTENSIONS = {
    '.zip', '.tar', '.gz', '.exe', '.dll', '.so', '.class', '.jar', '.war',
    '.7z', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx', '.odt', '.ods',
    '.odp', '.bin', '.dat', '.obj', '.o', '.a', '.lib', '.wasm', '.pyc', '.pyo'
}

# Image MIME types that are supported
IMAGE_MIME_TYPES = {
    'image/jpeg', 'image/png', 'image/gif', 'image/webp', 'image/bmp'
}

# Description matching Flocks' read.txt
DESCRIPTION = """Reads a file from the local filesystem. You can access any file directly by using this tool.
Assume this tool is able to read all files on the machine. If the User provides a path to a file assume that path is valid. It is okay to read a file that does not exist; an error will be returned.

Do not use this tool when a dedicated tool is a better fit:
- Load SKILL.md for one specific skill -> `skill_load`

Usage:
- filePath may be absolute, use `~`, or be relative to the current project directory
- By default, it reads up to 2000 lines starting from the beginning of the file
- For files longer than 2000 lines, you MUST use offset and limit to read in segments (e.g. offset=0 limit=2000, then offset=2000 limit=2000, etc.)
- Any lines longer than 2000 characters will be truncated in ordinary line mode
- To read a long line completely, set offset to its zero-based line number and columnOffset to 0; use columnLimit for the character chunk size. Continue using next_column until has_more is false. Column mode returns JSON for one line and never writes files.
- Text results are returned with a 5-digit, zero-padded 1-based line number prefix in the form `00001| `
- You may call multiple independent tools in the same response. Prefer separate parallel Read calls when multiple files are likely to be useful.
- If you read a file that exists but has empty contents you will receive a system reminder warning in place of file contents.
- You can read image files using this tool."""


def is_binary_file(filepath: str) -> bool:
    """
    Check if a file is binary
    
    Uses extension check and content analysis.
    
    Args:
        filepath: Path to file
        
    Returns:
        True if file is binary
    """
    # Check extension first
    ext = Path(filepath).suffix.lower()
    if ext in BINARY_EXTENSIONS:
        return True
    
    # Check content for binary markers
    try:
        with open(filepath, 'rb') as f:
            # Read first 4KB
            return _looks_binary(f.read(4096))
    except Exception:
        return False


def _is_binary_open_file(fd: int, filepath: str) -> bool:
    """:func:`is_binary_file` for ``filepath`` already open as ``fd``."""
    if Path(filepath).suffix.lower() in BINARY_EXTENSIONS:
        return True
    try:
        return _looks_binary(_read_from_start(fd, 4096))
    except OSError:
        return False


def _looks_binary(chunk: bytes) -> bool:
    if not chunk:
        return False

    # Check for null bytes
    if b'\x00' in chunk:
        return True

    # Count non-printable characters
    non_printable = sum(
        1 for byte in chunk
        if byte < 9 or (byte > 13 and byte < 32)
    )

    # If >30% non-printable, consider binary
    return non_printable / len(chunk) > 0.3


def get_mime_type(filepath: str) -> str:
    """
    Get MIME type for a file
    
    Args:
        filepath: Path to file
        
    Returns:
        MIME type string
    """
    mime_type, _ = mimetypes.guess_type(filepath)
    return mime_type or 'application/octet-stream'


def find_similar_files(directory: str, filename: str, max_suggestions: int = 3) -> List[str]:
    """
    Find similar files in directory for suggestions
    
    Args:
        directory: Directory to search
        filename: Target filename
        max_suggestions: Maximum suggestions to return
        
    Returns:
        List of similar file paths
    """
    try:
        # Listed without following a link on the way, like the file is opened.
        entries = nofollow.listdir(directory)
        filename_lower = filename.lower()
        
        suggestions = []
        for entry in entries:
            entry_lower = entry.lower()
            if filename_lower in entry_lower or entry_lower in filename_lower:
                suggestions.append(os.path.join(directory, entry))
        
        return suggestions[:max_suggestions]
    except Exception:
        return []


@ToolRegistry.register_function(
    name="read",
    group="文件操作",
    description=DESCRIPTION,
    category=ToolCategory.FILE,
    parameters=[
        ToolParameter(
            name="filePath",
            type=ParameterType.STRING,
            description="The path to the file to read",
            required=True
        ),
        ToolParameter(
            name="offset",
            type=ParameterType.INTEGER,
            description="The line number to start reading from (0-based)",
            required=False,
            default=0
        ),
        ToolParameter(
            name="limit",
            type=ParameterType.INTEGER,
            description="The number of lines to read (defaults to 2000)",
            required=False,
            default=DEFAULT_READ_LIMIT
        ),
        ToolParameter(
            name="columnOffset", type=ParameterType.INTEGER,
            description="Optional zero-based character offset within the line selected by offset; enables single-line column mode (limit 1 or left out). Leave it out, or 0, when reading several lines.",
            required=False,
        ),
        ToolParameter(
            name="columnLimit", type=ParameterType.INTEGER,
            description="Optional character count in column mode; defaults to the configured line length limit. When reading several lines, it caps the length of each line.",
            required=False,
        ),
    ]
)
async def read_tool(
    ctx: ToolContext,
    filePath: str,
    offset: Optional[int] = None,
    limit: Optional[int] = None,
    columnOffset: Optional[int] = None,
    columnLimit: Optional[int] = None,
) -> ToolResult:
    """
    Read a file from the local filesystem
    
    Supports text files, images, and PDFs.
    
    Args:
        ctx: Tool context
        filePath: Path to file
        offset: Starting line (0-based)
        limit: Number of lines to read
        
    Returns:
        ToolResult with file contents
    """
    sandbox = ctx.extra.get("sandbox", {})
    read_roots = [sandbox.get("workspace_dir")]
    try:
        if sandbox_read_reaches_project(ctx.extra):
            workspace = Path(sandbox["workspace_dir"]).expanduser()
            project = Path(sandbox["agent_workspace_dir"]).expanduser()
            mount = Path(sandbox.get("container_workdir", "/workspace"))
            path = Path(filePath.strip()).expanduser()
            if path.is_absolute() and (path.is_relative_to(project) or path.is_relative_to(workspace)):
                # Host paths are checked before the container aliases: a container
                # workdir such as <T>/mount is also a prefix of a project at <T>/mount/project.
                if path.is_relative_to(project) and not path.is_relative_to(workspace):
                    read_roots = [str(project)]
            elif path.is_relative_to("/agent"):
                path = project / path.relative_to("/agent")
                read_roots = [str(project)]
            elif path.is_relative_to(mount):
                path = workspace / path.relative_to(mount)
            elif not path.is_absolute():
                # Relative reads prefer existing workspace files, then project files.
                read_roots = [str(workspace), str(project)]
            filePath = str(path)

        for root in read_roots:
            read_ctx = ctx
            if root != sandbox.get("workspace_dir"):
                import copy
                read_ctx = copy.copy(ctx)
                read_ctx.extra = {**ctx.extra, "sandbox": {**sandbox, "workspace_dir": root}}
            resolution = await resolve_tool_path(
                read_ctx,
                filePath,
                allow_host_memory=True,
                allow_host_skills=True,
            )
            if os.path.exists(resolution.resolved_path):
                break
    except ValueError as exc:
        return ToolResult(
            success=False,
            error=str(exc),
            title=filePath,
        )

    filepath = resolution.resolved_path
    title = resolution.display_path
    
    return await asyncio.to_thread(
        _read_resolved, ctx, filepath, title, offset, limit, columnOffset, columnLimit,
    )


def _read_resolved(ctx, filepath, title, offset, limit, columnOffset=None, columnLimit=None):
    # The file is opened once, every directory on the way without following
    # a link: one put there after the path was checked is not read through.
    try:
        fd = nofollow.open_file(filepath, os.O_RDONLY)
    except nofollow.LinkOnTheWay:
        return ToolResult(success=False, error=changed_before_asking(filepath), title=title)
    except (FileNotFoundError, NotADirectoryError):
        directory = os.path.dirname(filepath)
        basename = os.path.basename(filepath)
        
        suggestions = find_similar_files(directory, basename)
        
        if suggestions:
            error_msg = f"File not found: {filepath}\n\nDid you mean one of these?\n" + "\n".join(suggestions)
        else:
            error_msg = f"File not found: {filepath}"
        
        return ToolResult(
            success=False,
            error=error_msg,
            title=title
        )
    except OSError as exc:
        return ToolResult(success=False, error=f"Failed to read file: {exc}", title=title)
    try:
        return _read_open_file(ctx, fd, filepath, title, offset, limit, columnOffset, columnLimit)
    finally:
        os.close(fd)


def _read_open_file(ctx, fd, filepath, title, offset, limit, columnOffset, columnLimit):
    if stat.S_ISDIR(os.fstat(fd).st_mode):
        error = IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), filepath)
        return ToolResult(success=False, error=f"Failed to read file: {error}", title=title)

    # What the file is comes from its bytes: an image or a PDF whatever it is
    # called, and text in the encoding it was written in.
    try:
        head = _read_from_start(fd, SAMPLE_BYTES + 1)
    except OSError:
        head = b""
    found = detect_bytes(head, filename=Path(filepath).name)
    mime_type = found.mime if found.kind in (IMAGE, PDF) else ""

    # Handle images (SVG is text)
    is_image = found.kind == IMAGE
    
    if is_image:
        try:
            content = _read_from_start(fd, MAX_ATTACHMENT_BYTES + 1)
            if len(content) > MAX_ATTACHMENT_BYTES:
                raise ValueError(f'Attachment exceeds {MAX_ATTACHMENT_BYTES} bytes; use a smaller file')
            
            data_url = f"data:{mime_type};base64,{base64.b64encode(content).decode('utf-8')}"
            
            return ToolResult(
                success=True,
                output="Image read successfully",
                title=title,
                metadata={
                    "preview": "Image read successfully",
                    "truncated": False
                },
                attachments=[{
                    "id": Identifier.ascending("part"),
                    "sessionID": ctx.session_id,
                    "messageID": ctx.message_id,
                    "type": "file",
                    "mime": mime_type,
                    "url": data_url
                }]
            )
        except Exception as e:
            return ToolResult(
                success=False,
                error=f"Failed to read image: {str(e)}",
                title=title
            )
    
    # Handle PDFs
    if mime_type == 'application/pdf':
        try:
            content = _read_from_start(fd, MAX_ATTACHMENT_BYTES + 1)
            if len(content) > MAX_ATTACHMENT_BYTES:
                raise ValueError(f'Attachment exceeds {MAX_ATTACHMENT_BYTES} bytes; use a smaller file')
            
            data_url = f"data:{mime_type};base64,{base64.b64encode(content).decode('utf-8')}"
            
            return ToolResult(
                success=True,
                output="PDF read successfully",
                title=title,
                metadata={
                    "preview": "PDF read successfully",
                    "truncated": False
                },
                attachments=[{
                    "id": Identifier.ascending("part"),
                    "sessionID": ctx.session_id,
                    "messageID": ctx.message_id,
                    "type": "file",
                    "mime": mime_type,
                    "url": data_url
                }]
            )
        except Exception as e:
            return ToolResult(
                success=False,
                error=f"Failed to read PDF: {str(e)}",
                title=title
            )
    
    # Check if binary; text in another encoding (UTF-16, GBK ...) is not.
    if not found.is_text and (
        Path(filepath).suffix.lower() in BINARY_EXTENSIONS or _looks_binary(head[:4096])
    ):
        return ToolResult(
            success=False,
            error=f"Cannot read binary file: {filepath} ({found.label})",
            title=title
        )
    encoding = found.encoding if found.is_text and found.encoding else "utf-8"
    
    if (offset is not None and offset < 0) or (limit is not None and limit < 0):
        return ToolResult(
            success=False,
            error=(
                f"Invalid offset/limit: offset={offset}, limit={limit}. "
                "Both must be non-negative integers (offset is 0-based)."
            ),
            title=title,
        )

    # Output and input are bounded independently; a small result must not
    # require allocating or scanning an arbitrarily large source file.
    effective_max_lines = get_read_max_lines()
    effective_max_bytes = get_read_max_bytes()
    effective_max_line_length = get_read_max_line_length()
    read_limit = min(limit if limit is not None else effective_max_lines, effective_max_lines)
    read_offset = offset if offset is not None else 0

    column_mode = columnOffset is not None or columnLimit is not None
    line_length_asked = False
    if column_mode and limit not in (None, 1, DEFAULT_READ_LIMIT):
        # Column values sent along with a read of several lines. From the
        # start of each line they only cap its length, as an ordinary read
        # does, so the lines are read that way; further in, they cannot
        # apply to several lines at once.
        if columnOffset:
            return ToolResult(
                success=False,
                error="columnOffset reads part of one line: set limit to 1 for that, or leave out columnOffset and columnLimit to read several lines.",
                title=title,
            )
        if columnLimit is not None:
            if columnLimit < 1:
                return ToolResult(success=False, error="columnLimit must be positive.", title=title)
            if columnLimit < effective_max_line_length:
                effective_max_line_length = columnLimit
                line_length_asked = True
        column_mode = False

    if column_mode:
        column_start = columnOffset if columnOffset is not None else 0
        column_count = columnLimit if columnLimit is not None else effective_max_line_length
        if read_offset < 0 or column_start < 0 or column_count < 1:
            return ToolResult(success=False, error="Column mode requires nonnegative offset/columnOffset, positive columnLimit and a single line.", title=title)
        try:
            line_slice = _read_line_slice(
                fd, read_offset, column_start, min(column_count, effective_max_bytes), encoding,
            )
        except Exception as exc:
            return ToolResult(success=False, error=f"Failed to read file: {exc}", title=title)
        if line_slice is None:
            return ToolResult(success=False, error="Line offset is beyond the end of the file.", title=title)
        chunk, total_columns = line_slice
        if column_start > total_columns:
            return ToolResult(success=False, error="Column offset is beyond the end of the line.", title=title)
        # Bound each response by the existing byte budget; the next column makes
        # every remaining character reachable, even on multi-megabyte lines.
        selected = chunk.encode("utf-8")[:effective_max_bytes].decode("utf-8", errors="ignore")
        if not selected and column_start < total_columns:
            return ToolResult(success=False, error="The byte budget cannot hold the next character.", title=title)
        column_end = column_start + len(selected)
        payload = {
            "format": "line_slice", "line": read_offset + 1,
            "column_start": column_start, "column_end": column_end,
            "total_columns": total_columns, "text": selected,
            "has_more": column_end < total_columns, "next_column": column_end,
        }
        return ToolResult(success=True, output=json.dumps(payload, ensure_ascii=False), title=title)

    try:
        raw_lines, has_more_lines, total_lines, truncated_by_bytes, long_lines = _read_text_window(
            fd, read_offset, read_limit, effective_max_bytes, effective_max_line_length, encoding,
        )
    except Exception as exc:
        return ToolResult(success=False, error=f"Failed to read file: {exc}", title=title)

    # Format with the read tool's stable "00001| " line prefix.
    content_lines = [
        f"{str(i + read_offset + 1).zfill(5)}| {line}"
        for i, line in enumerate(raw_lines)
    ]
    
    # Build output
    last_read_line = read_offset + len(raw_lines)
    truncated = has_more_lines or truncated_by_bytes or long_lines
    output = "<file>\n" + "\n".join(content_lines)
    if has_more_lines or truncated_by_bytes:
        reason = f"Output truncated at {effective_max_bytes} bytes. " if truncated_by_bytes else ""
        output += (
            f"\n\n({reason}Showed lines {read_offset + 1}-{last_read_line}. "
            f"More content is available. To continue reading, call read with offset={last_read_line})"
        )
    else:
        output += f"\n\n(End of file — total {total_lines} lines)"
    if long_lines:
        if line_length_asked:
            output += f"\n(Long lines were shortened to {effective_max_line_length} characters, as columnLimit asked.)"
        else:
            output += "\n(Long lines were shortened to fit the configured output limit.)"

    output += "\n</file>"
    
    # Preview is first 20 lines
    preview = "\n".join(raw_lines[:20])
    
    return ToolResult(
        success=True,
        output=output,
        title=title,
        truncated=truncated,
        metadata={
            "preview": preview,
            "truncated": truncated
        }
    )
