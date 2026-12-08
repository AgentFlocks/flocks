"""
File content extraction utilities for session message processing.

Extracted from SessionRunner to keep file-handling concerns separate
from session execution logic.
"""

from __future__ import annotations

import base64
import io
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union
from urllib.parse import parse_qs, unquote, urlparse

from flocks.utils.content_type import (
    IMAGE,
    MODEL_IMAGE_MIMES,
    PDF,
    ContentType,
    decode_text,
    detect_bytes,
    detect_path,
    format_size,
    read_text_sample,
)

_log = logging.getLogger(__name__)


_TEXT_EXTRACTABLE_MIMES = frozenset(
    {
        "application/json",
        "application/ld+json",
        "application/xml",
        "application/yaml",
        "application/x-yaml",
        "application/javascript",
        "application/x-sh",
        "application/x-shellscript",
        "text/markdown",
        "text/csv",
    }
)

_DEFAULT_MAX_CHARS = 12_000
_DEFAULT_MAX_PAGES = 20
_LOCAL_DOWNLOAD_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Attachment text one user message carries into the prompt; a folder of 200
# files would otherwise fill the context. Files past it are referenced by path.
MESSAGE_TEXT_BUDGET = 48_000
# Larger images are referenced instead: providers refuse them anyway.
MAX_IMAGE_INPUT_BYTES = 20 * 1024 * 1024
# Bytes decoded for one excerpt: a character takes at most four.
_EXCERPT_BYTES = _DEFAULT_MAX_CHARS * 4
# Room kept for "[Text content truncated]" or "[PDF content truncated]".
_TRUNCATION_MARKER_CHARS = 32
# Less of the budget than this left: the file is referenced, not cut to a stub.
_MIN_EXCERPT_CHARS = 200


def file_url_to_path(url: str) -> str:
    """Convert a ``file://`` URL to a local filesystem path string."""
    parsed = urlparse(url)
    path = unquote(parsed.path)
    if len(path) >= 3 and path[0] == "/" and path[2] == ":" and path[1].isalpha():
        path = path[1:]
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        path = f"//{parsed.netloc}{path}"
    return path


def file_download_url_to_path(url: str) -> Optional[str]:
    """Extract the local file path from the WebUI file download URL."""
    parsed = urlparse(url)
    if parsed.hostname and parsed.hostname not in _LOCAL_DOWNLOAD_HOSTS:
        return None
    if parsed.path != "/api/file/download":
        return None
    path_values = parse_qs(parsed.query).get("path")
    if not path_values:
        return None
    return path_values[0]


def _read_local_path(path: str) -> Optional[bytes]:
    try:
        return Path(path).read_bytes()
    except Exception as e:
        _log.debug("read_file_part_bytes: file read failed: %s (path=%s)", e, path)
        return None


def _data_url_bytes(url: str) -> Optional[bytes]:
    try:
        _, encoded = url.split(",", 1)
        return base64.b64decode(encoded)
    except Exception as e:
        _log.debug("read_file_part_bytes: data URI decode failed: %s", e)
        return None


def _local_file_path(url: str) -> Optional[str]:
    if url.startswith("file://"):
        return file_url_to_path(url)
    return file_download_url_to_path(url)


def read_file_part_bytes(url: str) -> Optional[bytes]:
    """Read raw bytes from a data URI, file:// URL, or local download URL.

    Returns None when the URL is empty, has an unsupported scheme, or the
    underlying read fails.
    """
    if not url:
        return None
    if url.startswith("data:"):
        return _data_url_bytes(url)
    path = _local_file_path(url)
    if path:
        return _read_local_path(path)
    return None


def is_text_extractable_mime(mime: str) -> bool:
    """Return True when the MIME type's content can be decoded as UTF-8 text."""
    return mime.startswith("text/") or mime in _TEXT_EXTRACTABLE_MIMES


def truncate_extracted_text(text: str, max_chars: int = _DEFAULT_MAX_CHARS) -> tuple[str, bool]:
    """Strip and truncate *text* to *max_chars*.

    Returns ``(truncated_text, was_truncated)``.
    """
    normalized = text.strip()
    if len(normalized) <= max_chars:
        return normalized, False
    return normalized[:max_chars].rstrip(), True


def extract_pdf_text_from_bytes(
    data: bytes,
    *,
    max_pages: int = _DEFAULT_MAX_PAGES,
    max_chars: int = _DEFAULT_MAX_CHARS,
) -> Optional[str]:
    """Extract text from PDF bytes using pypdf.

    Returns None when pypdf is unavailable or extraction fails.
    """
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        texts: list[str] = []
        for page in reader.pages[:max_pages]:
            page_text = (page.extract_text() or "").strip()
            if page_text:
                texts.append(page_text)
            if len("\n\n".join(texts)) >= max_chars:
                break
        if not texts:
            return None
        merged = "\n\n".join(texts)
        truncated, was_truncated = truncate_extracted_text(merged, max_chars=max_chars)
        suffix = "\n\n[PDF content truncated]" if was_truncated else ""
        return truncated + suffix
    except Exception as e:
        _log.debug("extract_pdf_text: failed: %s", e)
        return None


@dataclass(frozen=True)
class AttachmentInput:
    """How one attachment is given to the model, decided by its content.

    ``kind`` is ``image`` (``data`` holds the bytes, ``mime`` their type),
    ``text`` (``text`` holds the excerpt with its header) or ``reference``
    (``found`` says what the file is, ``note`` why it is not inline).
    """

    kind: str
    text: str = ""
    mime: str = ""
    data: bytes = b""
    found: Optional[ContentType] = None
    size: Optional[int] = None
    note: str = ""


def _text_excerpt(source: Union[str, bytes], found: ContentType, max_chars: int) -> tuple[Optional[str], bool]:
    """The start of a text file decoded in its encoding, and whether it was cut."""
    if isinstance(source, bytes):
        sample = source[:_EXCERPT_BYTES]
        text = decode_text(sample, found.encoding, final=len(source) <= _EXCERPT_BYTES)
        more = len(source) > _EXCERPT_BYTES
    else:
        text, more = read_text_sample(source, found, min(_EXCERPT_BYTES, max_chars * 4))
    excerpt, cut = truncate_extracted_text(text, max_chars=max_chars)
    if not excerpt:
        return None, False
    if cut or more:
        return excerpt + "\n\n[Text content truncated]", True
    return excerpt, False


def attachment_input(
    *,
    url: str,
    filename: str,
    text_budget: int = MESSAGE_TEXT_BUDGET,
) -> AttachmentInput:
    """Decide from an attachment's bytes how the model gets it.

    Images providers accept go as images, text in any encoding and PDFs with
    a text layer go inline (within ``text_budget`` characters), and anything
    else -- Office files, archives, executables, other images -- is referenced
    so a tool can open it. Nothing is executed or unpacked.
    """
    if not url:
        return AttachmentInput("reference")
    name = Path(str(filename or "").replace("\\", "/")).name
    source: Union[str, bytes, None]
    if url.startswith("data:"):
        source = _data_url_bytes(url)
    else:
        source = _local_file_path(url)
    if source is None:
        return AttachmentInput("reference")
    try:
        if isinstance(source, bytes):
            found, size = detect_bytes(source, filename=name), len(source)
        else:
            found, size = detect_path(source, filename=name or None), Path(source).stat().st_size
    except OSError as e:
        _log.debug("attachment_input: file read failed: %s", e)
        return AttachmentInput("reference")

    if found.kind == IMAGE:
        if found.mime not in MODEL_IMAGE_MIMES:
            return AttachmentInput("reference", found=found, size=size, note="not an image type models take")
        if size > MAX_IMAGE_INPUT_BYTES:
            return AttachmentInput("reference", found=found, size=size, note="too large to send as an image")
        data = source if isinstance(source, bytes) else _read_local_path(source)
        if not data:
            return AttachmentInput("reference", found=found, size=size)
        return AttachmentInput("image", mime=found.mime, data=data, found=found, size=size)

    if found.is_text or found.kind == PDF:
        header = f"[Attached file: {filename or name or 'file'}]"
        # A cut excerpt says where the rest is.
        whole = f"\n[Whole file: {url}]" if url.startswith("file:") else ""
        max_chars = min(
            _DEFAULT_MAX_CHARS, text_budget - len(header) - 2 - _TRUNCATION_MARKER_CHARS - len(whole),
        )
        if max_chars < _MIN_EXCERPT_CHARS:
            return AttachmentInput("reference", found=found, size=size, note="not inlined; read it from the path")
        if found.is_text:
            extracted, cut = _text_excerpt(source, found, max_chars)
        else:
            data = source if isinstance(source, bytes) else _read_local_path(source)
            extracted = extract_pdf_text_from_bytes(data, max_chars=max_chars) if data else None
            cut = bool(extracted) and extracted.endswith("[PDF content truncated]")
        if extracted:
            text = "\n".join([header, "", extracted]) + (whole if cut else "")
            return AttachmentInput("text", text=text, found=found, size=size)
        if found.kind == PDF:
            return AttachmentInput("reference", found=found, size=size, note="no text layer")
    return AttachmentInput("reference", found=found, size=size)


# Base64 characters of a ``data:`` URL decoded to tell an image: its signature is in the first bytes.
_IMAGE_HEAD_BASE64 = 64


def sent_as_image(*, url: str, filename: str) -> bool:
    """Whether :func:`attachment_input` sends the attachment to the model as an image.

    Earlier turns leave out exactly these, whatever type the message stored:
    a PNG kept as text/plain is left out, an SVG or a TIFF kept as image/*
    is not. Reads only the start of the file.
    """
    if not url:
        return False
    name = Path(str(filename or "").replace("\\", "/")).name
    try:
        if url.startswith("data:"):
            encoded = url.partition(",")[2]
            try:
                head = base64.b64decode(encoded[:_IMAGE_HEAD_BASE64])
            except Exception:
                head = _data_url_bytes(url) or b""
            found, size = detect_bytes(head, filename=name), len(encoded.rstrip("=")) * 3 // 4
        else:
            path = _local_file_path(url)
            if not path:
                return False
            found, size = detect_path(path, filename=name or None), Path(path).stat().st_size
    except OSError as e:
        _log.debug("sent_as_image: file read failed: %s", e)
        return False
    return found.kind == IMAGE and found.mime in MODEL_IMAGE_MIMES and size <= MAX_IMAGE_INPUT_BYTES


def extract_file_text(
    *,
    mime: str,
    filename: str,
    url: str,
) -> Optional[str]:
    """Read a file and return its text representation.

    Whether it is text (in whatever encoding) or a PDF is decided by its
    bytes; ``mime`` is accepted for compatibility. Returns None when the file
    cannot be read or has no extractable text content.
    """
    attachment = attachment_input(url=url, filename=filename)
    return attachment.text if attachment.kind == "text" else None


def describe_reference(attachment: AttachmentInput) -> str:
    """``label, size; note`` for a referenced attachment, or empty when unknown."""
    found = attachment.found
    if found is None:
        return ""
    details = [found.label]
    if attachment.size is not None:
        details.append(format_size(attachment.size))
    text = ", ".join(details)
    return f"{text}; {attachment.note}" if attachment.note else text


__all__ = [
    "AttachmentInput",
    "MESSAGE_TEXT_BUDGET",
    "attachment_input",
    "describe_reference",
    "extract_pdf_text_from_bytes",
    "extract_file_text",
    "file_download_url_to_path",
    "file_url_to_path",
    "is_text_extractable_mime",
    "read_file_part_bytes",
    "truncate_extracted_text",
]
