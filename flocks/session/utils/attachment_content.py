"""Content-based classification for session attachments, independent of suffixes."""

from __future__ import annotations

import codecs
from pathlib import Path

# Enough for the 12,000-character prompt preview, even for four-byte UTF-8.
TEXT_SAMPLE_BYTES = 64 * 1024


def binary_media_type(data: bytes) -> str | None:
    """Recognize formats with dedicated model-input paths from their bytes."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 14 and data.startswith(b"BM") and data[6:10] == b"\0\0\0\0":
        return "image/bmp"
    return None


def decode_attachment_text(data: bytes, *, final: bool = True) -> str | None:
    """Decode a text sample strictly; incomplete trailing characters may be buffered.

    BOMs permit UTF-16/32 exports without mistaking their NUL bytes for binary.
    Unknown encodings stay available as original files for specialized tools.
    """
    if binary_media_type(data) is not None:
        return None
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encoding = "utf-32"
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    else:
        encoding = "utf-8-sig"
    try:
        text = codecs.getincrementaldecoder(encoding)(errors="strict").decode(data, final=final)
    except UnicodeError:
        return None
    if any((ord(char) < 32 and char not in "\t\n\r\f") or ord(char) == 127 for char in text):
        return None
    return text


def classify_chat_attachment(path: Path) -> tuple[str, bool]:
    """Return a MIME suitable for prompt dispatch, never trusting browser MIME."""
    with path.open("rb") as stream:
        data = stream.read(TEXT_SAMPLE_BYTES + 1)
    media = binary_media_type(data)
    if media is not None:
        # Ordinary uploads have not gone through the composer's image
        # compression and vision-capability checks. Do not promote a renamed
        # image into a potentially huge multimodal input.
        return (media if media == "application/pdf" else "application/octet-stream"), False
    text = decode_attachment_text(data[:TEXT_SAMPLE_BYTES], final=len(data) <= TEXT_SAMPLE_BYTES)
    if text is not None:
        return "text/plain", True
    return "application/octet-stream", False
