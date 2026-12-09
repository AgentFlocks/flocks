"""What a file is, judged by its bytes rather than by its name.

Session attachments may carry any name, or none, and the type a browser sends is
derived from the name as well. How an attachment reaches the model, how it is
previewed and which parser a document tool picks follow what :func:`detect_path`
or :func:`detect_bytes` finds in the content. The name only tells text formats
apart (``notes.md`` is Markdown); it never turns binary content into text or
the other way round.

Everything here only reads: nothing is decompressed, extracted or executed.
ZIP and OLE2 containers are told apart by their directory listings alone.
"""

from __future__ import annotations

import codecs
import io
import json
import os
import struct
import threading
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Optional, Union

# Enough to tell text from binary and to settle the encoding of text; it also
# covers the 12,000-character excerpt a model is given, even in 4-byte UTF-8.
SAMPLE_BYTES = 64 * 1024

TEXT = "text"
PDF = "pdf"
IMAGE = "image"
DOCUMENT = "document"
ARCHIVE = "archive"
BINARY = "binary"

# Image types every multimodal provider in use accepts as image input.
MODEL_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


@dataclass(frozen=True)
class ContentType:
    """The type found in a file's bytes.

    ``kind`` says how the file can be read: ``text`` (decoded with
    ``encoding``), ``pdf``, ``image``, ``document`` (an Office file; ``suffix``
    names the parser a document tool should use), ``archive`` or ``binary``.
    ``label`` is a short English description for the model.
    """

    mime: str
    kind: str
    label: str
    encoding: Optional[str] = None
    suffix: str = ""

    @property
    def is_text(self) -> bool:
        return self.kind == TEXT


def _binary(mime: str, label: str, kind: str = BINARY, suffix: str = "") -> ContentType:
    return ContentType(mime=mime, kind=kind, label=label, suffix=suffix)


UNKNOWN_BINARY = _binary("application/octet-stream", "binary data")
ZIP_ARCHIVE = _binary("application/zip", "ZIP archive", ARCHIVE, ".zip")
DOCX = _binary(
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "Word document", DOCUMENT, ".docx",
)
XLSX = _binary(
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "Excel workbook", DOCUMENT, ".xlsx",
)
PPTX = _binary(
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "PowerPoint presentation", DOCUMENT, ".pptx",
)
DOC = _binary("application/msword", "Word 97-2003 document", DOCUMENT, ".doc")
XLS = _binary("application/vnd.ms-excel", "Excel 97-2003 workbook", DOCUMENT, ".xls")
PPT = _binary("application/vnd.ms-powerpoint", "PowerPoint 97-2003 presentation", DOCUMENT, ".ppt")
PDF_DOCUMENT = _binary("application/pdf", "PDF document", PDF, ".pdf")

_ODF = {
    "application/vnd.oasis.opendocument.text": "OpenDocument text",
    "application/vnd.oasis.opendocument.spreadsheet": "OpenDocument spreadsheet",
    "application/vnd.oasis.opendocument.presentation": "OpenDocument presentation",
}

# (offset, magic, type): checked in order on the first bytes. Every signature
# here holds a byte text never starts with; the ASCII-only ones are checked in
# _magic_type together with what follows them.
_MAGIC: tuple[tuple[int, bytes, ContentType], ...] = (
    (0, b"\x89PNG\r\n\x1a\n", _binary("image/png", "PNG image", IMAGE)),
    (0, b"\xff\xd8\xff", _binary("image/jpeg", "JPEG image", IMAGE)),
    (0, b"II*\x00", _binary("image/tiff", "TIFF image", IMAGE)),
    (0, b"MM\x00*", _binary("image/tiff", "TIFF image", IMAGE)),
    (0, b"\x1f\x8b\x08", _binary("application/gzip", "gzip archive", ARCHIVE)),
    (0, b"\xfd7zXZ\x00", _binary("application/x-xz", "xz archive", ARCHIVE)),
    (0, b"(\xb5/\xfd", _binary("application/zstd", "Zstandard archive", ARCHIVE)),
    (0, b"7z\xbc\xaf\x27\x1c", _binary("application/x-7z-compressed", "7-Zip archive", ARCHIVE)),
    (0, b"Rar!\x1a\x07", _binary("application/vnd.rar", "RAR archive", ARCHIVE)),
    (0, b"MSCF\x00\x00\x00\x00", _binary("application/vnd.ms-cab-compressed", "Windows cabinet archive", ARCHIVE)),
    (0, b"\x04\x22\x4d\x18", _binary("application/x-lz4", "LZ4 archive", ARCHIVE)),
    (0, b"\x7fELF", _binary("application/x-executable", "ELF executable")),
    (0, b"\xfe\xed\xfa\xce", _binary("application/x-mach-binary", "Mach-O executable")),
    (0, b"\xfe\xed\xfa\xcf", _binary("application/x-mach-binary", "Mach-O executable")),
    (0, b"\xce\xfa\xed\xfe", _binary("application/x-mach-binary", "Mach-O executable")),
    (0, b"\xcf\xfa\xed\xfe", _binary("application/x-mach-binary", "Mach-O executable")),
    (0, b"\x00asm", _binary("application/wasm", "WebAssembly module")),
    (0, b"SQLite format 3\x00", _binary("application/vnd.sqlite3", "SQLite database")),
    (0, b"\xd4\xc3\xb2\xa1", _binary("application/vnd.tcpdump.pcap", "pcap packet capture")),
    (0, b"\xa1\xb2\xc3\xd4", _binary("application/vnd.tcpdump.pcap", "pcap packet capture")),
    (0, b"\x4d\x3c\xb2\xa1", _binary("application/vnd.tcpdump.pcap", "pcap packet capture")),
    (0, b"\xa1\xb2\x3c\x4d", _binary("application/vnd.tcpdump.pcap", "pcap packet capture")),
    (0, b"ElfFile\x00", _binary("application/x-ms-evtx", "Windows event log (EVTX)")),
    (0, b"OggS\x00", _binary("audio/ogg", "Ogg media")),
    (0, b"\x1a\x45\xdf\xa3", _binary("video/x-matroska", "Matroska/WebM video")),
)

_ISO_BMFF_BRANDS = {
    b"heic": ("image/heic", "HEIC image", IMAGE),
    b"heix": ("image/heic", "HEIC image", IMAGE),
    b"hevc": ("image/heic", "HEIC image", IMAGE),
    b"mif1": ("image/heif", "HEIF image", IMAGE),
    b"msf1": ("image/heif", "HEIF image", IMAGE),
    b"avif": ("image/avif", "AVIF image", IMAGE),
    b"avis": ("image/avif", "AVIF image", IMAGE),
    b"qt  ": ("video/quicktime", "QuickTime video", BINARY),
    b"M4A ": ("audio/mp4", "MPEG-4 audio", BINARY),
}

_TEXT_MIME_BY_SUFFIX = {
    ".txt": "text/plain",
    ".text": "text/plain",
    ".log": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".json": "application/json",
    ".har": "application/json",
    ".jsonl": "application/x-ndjson",
    ".ndjson": "application/x-ndjson",
    ".html": "text/html",
    ".htm": "text/html",
    ".xhtml": "text/html",
    ".xml": "application/xml",
    ".svg": "image/svg+xml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
}

_TEXT_LABELS = {
    "text/markdown": "Markdown text",
    "text/csv": "CSV text",
    "text/tab-separated-values": "TSV text",
    "application/json": "JSON text",
    "application/x-ndjson": "JSON Lines text",
    "text/html": "HTML text",
    "application/xml": "XML text",
    "image/svg+xml": "SVG image (XML text)",
    "application/yaml": "YAML text",
}

# Text types that open in the text previewer (or, for SVG, as an image).
TEXT_MIMES = frozenset({"text/plain", *_TEXT_MIME_BY_SUFFIX.values()})

_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
# Control characters text can contain: tab, newlines, form feed, vertical tab,
# backspace, escape (ANSI colours in logs) and SUB (DOS end of file).
_TEXT_CONTROLS = frozenset("\t\n\r\f\v\b\x1b\x1a")
# Text with more stray control characters than this is binary.
_MAX_CONTROL_RATIO = 0.01


def _decode(data: bytes, encoding: str, *, final: bool) -> Optional[str]:
    try:
        return codecs.getincrementaldecoder(encoding)(errors="strict").decode(data, final=final)
    except (UnicodeDecodeError, LookupError):
        return None


def _plausible_text(text: str) -> bool:
    if not text:
        return True
    controls = sum(
        1 for char in text
        if char not in _TEXT_CONTROLS and (ord(char) < 32 or 127 <= ord(char) < 160)
    )
    return controls <= len(text) * _MAX_CONTROL_RATIO


def _readable(text: str) -> bool:
    """Text, with at most one broken character in a hundred (a stray byte in a log)."""
    return text.count("\ufffd") * 100 <= len(text) and _plausible_text(text)


def _familiar(data: bytes, encoding: str) -> bool:
    """Whether the double-byte characters in ``data`` are the ones text in ``encoding`` is made of.

    GB18030 and Big5 each decode most byte pairs into something, so decoding
    alone does not tell them apart, or from Shift-JIS: short Big5 text read as
    GB18030 comes out as kana and rare characters. Text written in GBK keeps
    to the GB2312 punctuation and character rows (A1-A3, B0-F7), text in Big5
    to its symbols and frequent characters (A1-C6). One GBK character will do
    ("HTTP 500。"): both its bytes are A1 or above, while a stray byte in an
    ASCII log has an ASCII byte after it. A Big5 character's second byte can be
    ASCII (°C in Latin-1 is one), so Big5 takes two.
    """
    total = familiar = 0
    index, end = 0, len(data) - 1
    while index < end:
        lead, trail = data[index], data[index + 1]
        if lead < 0x80:
            index += 1
            continue
        total += 1
        if encoding == "gb18030" and 0x30 <= trail <= 0x39:
            index += 4  # a four-byte GB18030 character: emoji, rare characters
            continue
        if encoding == "gb18030":
            familiar += (0xA1 <= lead <= 0xA3 or 0xB0 <= lead <= 0xF7) and 0xA1 <= trail <= 0xFE
        else:
            familiar += 0xA1 <= lead <= 0xC6
        index += 2
    return familiar >= (1 if encoding == "gb18030" else 2) and familiar * 10 >= total * 9


def _utf16_without_bom(data: bytes, *, final: bool) -> Optional[str]:
    """UTF-16 saved without a BOM: its ASCII characters put a NUL in every other byte.

    Little-endian puts it in the odd bytes, big-endian in the even ones; at
    least a quarter of the characters must be ASCII, and the result must read
    as text without a NUL character. NULs on the other side may be a quarter as
    many, plus one: a character such as 一 (U+4E00) puts one there. Any other
    data holding NULs is binary.
    """
    even, odd = data[0::2].count(0), data[1::2].count(0)
    pairs = len(data) // 2
    if odd * 4 >= pairs and even * 4 <= odd + 4:
        encoding = "utf-16-le"
    elif even * 4 >= pairs and odd * 4 <= even + 4:
        encoding = "utf-16-be"
    else:
        return None
    text = _decode(data, encoding, final=final)
    return encoding if text is not None and "\x00" not in text and _plausible_text(text) else None


def _mostly_utf8(data: bytes, *, final: bool) -> bool:
    """UTF-8 with a few broken bytes (a cut or a stray byte in a log) is still UTF-8.

    Read as GB18030 instead, every correct character would come out wrong;
    GBK text, on the other hand, rarely forms a valid UTF-8 sequence.
    """
    text = codecs.getincrementaldecoder("utf-8")(errors="replace").decode(data, final=final)
    broken = text.count("\ufffd")
    valid = sum(1 for char in text if ord(char) > 0x7F) - broken
    return valid > 0 and broken * 20 <= valid


def _double_byte_encoding(data: bytes, *, final: bool) -> Optional[str]:
    """GB18030 or Big5, when the double-byte characters keep to the ranges text in it is made of."""
    for encoding in ("gb18030", "big5"):
        text = _decode(data, encoding, final=final)
        if text is not None and _plausible_text(text) and _familiar(data, encoding):
            return encoding
    return None


def _guessed_encoding(data: bytes, *, final: bool) -> Optional[str]:
    """A statistical guess at another non-Unicode encoding (Latin-1, Cyrillic, Shift-JIS ...)."""
    try:
        from charset_normalizer import from_bytes
    except Exception:  # pragma: no cover - charset_normalizer ships with the requirements
        return None
    try:
        best = from_bytes(data[:SAMPLE_BYTES]).best()
    except Exception:
        return None
    if best is None or best.chaos > 0.2:
        return None
    encoding = codecs.lookup(best.encoding).name
    text = _decode(data, encoding, final=final)
    if text is None or not _plausible_text(text):
        return None
    return encoding


def text_encoding(data: bytes, *, final: bool = True) -> Optional[str]:
    """The encoding ``data`` decodes in as text, or None when it is not text.

    ``final=False`` means ``data`` is only the start of the file: a character
    cut at its end does not count against it.
    """
    if not data:
        return "utf-8"
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            # The BOM settles the encoding; a stray broken byte does not make the file binary. A U+FFFD
            # the text holds is a character like any other: only where strict decoding fails are the
            # broken ones counted.
            text = _decode(data, encoding, final=final)
            if text is not None:
                return encoding if _plausible_text(text) else None
            return encoding if _readable(decode_text(data, encoding, final=final)) else None
    if b"\x00" in data:
        return _utf16_without_bom(data, final=final)
    text = _decode(data, "utf-8", final=final)
    if text is not None:
        return "utf-8" if _plausible_text(text) else None
    if _mostly_utf8(data, final=final):
        text = decode_text(data, "utf-8", final=final)
        return "utf-8" if _plausible_text(text) else None
    double_byte = _double_byte_encoding(data, final=final)
    if double_byte is not None:
        return double_byte
    # Mostly ASCII with a stray broken byte (a log cut inside a character): a
    # statistical guess from a byte or two is noise, so it reads on as UTF-8.
    if _readable(decode_text(data, "utf-8", final=final)):
        return "utf-8"
    return _guessed_encoding(data, final=final)


def decode_text(data: bytes, encoding: Optional[str], *, final: bool = True) -> str:
    """Decode text found by :func:`text_encoding`; bytes past the sample may not fit it."""
    encoding = encoding or "utf-8"
    decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
    return decoder.decode(data, final=final)


def _sniff_text_mime(text: str, *, complete: bool) -> str:
    head = text[:2048].lstrip("﻿ \t\r\n")
    lowered = head[:1024].lower()
    if lowered.startswith("<svg") or (lowered.startswith("<?xml") and "<svg" in lowered):
        return "image/svg+xml"
    if lowered.startswith(("<!doctype html", "<html")):
        return "text/html"
    if lowered.startswith("<?xml"):
        return "application/xml"
    if head.startswith(("{", "[")):
        if complete:
            try:
                json.loads(text)
                return "application/json"
            except ValueError:
                pass
        lines = [line for line in text.splitlines()[:6] if line.strip()]
        if complete or len(lines) > 1:
            lines = lines if complete else lines[:-1]  # the last line of a sample may be cut
            try:
                if lines and all(isinstance(json.loads(line), (dict, list)) for line in lines):
                    return "application/x-ndjson"
            except ValueError:
                pass
    return "text/plain"


def _text_type(data: bytes, *, complete: bool, name: str) -> Optional[ContentType]:
    encoding = text_encoding(data, final=complete)
    if encoding is None:
        return None
    sniffed = _sniff_text_mime(decode_text(data, encoding, final=complete), complete=complete)
    named = _TEXT_MIME_BY_SUFFIX.get(Path(name).suffix.lower()) if name else None
    # Markup the content declares (an HTML page, an SVG drawing) is what it is
    # under any name. Otherwise the name settles the text format, except that
    # only SVG content is ever previewed as an image.
    mime = sniffed if named in (None, "image/svg+xml") or sniffed in ("text/html", "image/svg+xml") else named
    return ContentType(mime=mime, kind=TEXT, label=_TEXT_LABELS.get(mime, "text"), encoding=encoding)


Container = Union[Path, bytes]


def _open_container(container: Container) -> BinaryIO:
    return io.BytesIO(container) if isinstance(container, bytes) else open(container, "rb")


def _zip_type(container: Container) -> ContentType:
    """Office, OpenDocument and Java/Android files are ZIPs told apart by their members."""
    try:
        with _open_container(container) as stream, zipfile.ZipFile(stream) as archive:
            names = set(archive.namelist())
            # By their main parts: files some tools write lack [Content_Types].xml.
            if "word/document.xml" in names:
                return DOCX
            if "xl/workbook.xml" in names or any(name.startswith("xl/worksheets/") for name in names):
                return XLSX
            if "ppt/presentation.xml" in names or any(name.startswith("ppt/slides/") for name in names):
                return PPTX
            if "mimetype" in names and archive.getinfo("mimetype").file_size <= 128:
                declared = archive.read("mimetype").decode("ascii", "replace").strip()
                if declared in _ODF:
                    return _binary(declared, _ODF[declared], DOCUMENT)
                if declared == "application/epub+zip":
                    return _binary(declared, "EPUB e-book (ZIP)", ARCHIVE)
            if "AndroidManifest.xml" in names and "classes.dex" in names:
                return _binary("application/vnd.android.package-archive", "Android APK (ZIP)", ARCHIVE)
            if "META-INF/MANIFEST.MF" in names:
                return _binary("application/java-archive", "Java archive (ZIP)", ARCHIVE)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, KeyError, EOFError, RuntimeError,
            NotImplementedError):
        pass
    return ZIP_ARCHIVE


def _ole_type(container: Container) -> ContentType:
    """Legacy Word, Excel and PowerPoint files, Outlook messages and MSI packages share OLE2."""
    try:
        import olefile

        with _open_container(container) as stream:
            with olefile.OleFileIO(stream) as ole:
                if ole.exists("WordDocument"):
                    return DOC
                if ole.exists("Workbook") or ole.exists("Book"):
                    return XLS
                if ole.exists("PowerPoint Document"):
                    return PPT
                if any(entry and entry[0].startswith("__substg1.0_") for entry in ole.listdir()):
                    return _binary("application/vnd.ms-outlook", "Outlook message (.msg)")
    except Exception:
        pass
    return _binary("application/x-ole-storage", "OLE2 compound file (legacy Office or MSI)")


def _binaryish(chunk: bytes) -> bool:
    """Whether ``chunk`` holds a byte plain ASCII text would not."""
    return any((byte < 0x20 and byte not in (0x09, 0x0A, 0x0D)) or byte >= 0x7F for byte in chunk)


def _magic_type(data: bytes, container: Container) -> Optional[ContentType]:
    for offset, magic, found in _MAGIC:
        if data.startswith(magic, offset):
            return found
    # ASCII signatures count only with the binary header that follows them.
    if data.startswith((b"GIF87a", b"GIF89a")) and _binaryish(data[6:13]):
        return _binary("image/gif", "GIF image", IMAGE)
    if data.startswith(b"BZh") and data[3:4].isdigit() and data[4:10] in (b"1AY&SY", b"\x17rE8P\x90"):
        return _binary("application/x-bzip2", "bzip2 archive", ARCHIVE)
    if data.startswith(b"ID3") and data[3:4] in (b"\x02", b"\x03", b"\x04"):
        return _binary("audio/mpeg", "MP3 audio")
    if data.startswith(b"fLaC") and data[4:5] in (b"\x00", b"\x80"):
        return _binary("audio/flac", "FLAC audio")
    if data.startswith(b"regf") and _binaryish(data[4:16]):
        return _binary("application/x-ms-registry-hive", "Windows registry hive")
    if data.startswith(b"dex\n") and data[4:7].isdigit() and data[7:8] == b"\x00":
        return _binary("application/vnd.android.dex", "Android DEX bytecode")
    if data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return _zip_type(container)
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return _ole_type(container)
    if data.startswith(b"%PDF-"):
        return PDF_DOCUMENT
    if data.startswith(b"RIFF") and len(data) >= 12:
        form = data[8:12]
        if form == b"WEBP":
            return _binary("image/webp", "WebP image", IMAGE)
        if form == b"WAVE":
            return _binary("audio/wav", "WAV audio")
        if form == b"AVI ":
            return _binary("video/x-msvideo", "AVI video")
    # An ISO BMFF file opens with a small ftyp box: its 32-bit size starts with two zero bytes.
    if data[4:8] == b"ftyp" and data[:2] == b"\x00\x00" and len(data) >= 12:
        mime, label, kind = _ISO_BMFF_BRANDS.get(data[8:12], ("video/mp4", "MPEG-4 media", BINARY))
        return _binary(mime, label, kind)
    if data.startswith(b"BM") and len(data) >= 18 and data[6:10] == b"\x00\x00\x00\x00":
        header_size = struct.unpack_from("<I", data, 14)[0]
        if header_size in {12, 40, 52, 56, 64, 108, 124}:
            return _binary("image/bmp", "BMP image", IMAGE)
    if data.startswith(b"\xca\xfe\xba\xbe") and len(data) >= 8:
        # Java class files and universal Mach-O binaries share this magic: a
        # class file version is 45 or more, a fat binary counts a few slices.
        count = struct.unpack_from(">I", data, 4)[0]
        if count >= 45:
            return _binary("application/java-vm", "Java class file")
        return _binary("application/x-mach-binary", "Mach-O universal binary")
    if data.startswith(b"MZ") and len(data) >= 64:
        pe_offset = struct.unpack_from("<I", data, 60)[0]
        if pe_offset <= len(data) - 4 and data[pe_offset:pe_offset + 4] == b"PE\x00\x00":
            return _binary("application/vnd.microsoft.portable-executable", "Windows PE executable")
        if b"\x00" in data[:64]:
            return _binary("application/x-msdownload", "DOS/Windows executable")
    if data.startswith(b"\x0a\x0d\x0d\x0a") and data[8:12] in (b"\x1a\x2b\x3c\x4d", b"\x4d\x3c\x2b\x1a"):
        return _binary("application/x-pcapng", "pcapng packet capture")
    if data[257:262] == b"ustar":
        return _binary("application/x-tar", "tar archive", ARCHIVE)
    return None


def _late_magic(data: bytes) -> Optional[ContentType]:
    """PDF readers accept a header after up to 1 KB of junk; tried once the bytes are not text."""
    if data.find(b"%PDF-", 0, 1024) >= 0:
        return PDF_DOCUMENT
    return None


def _detect(data: bytes, *, complete: bool, name: str, container: Container) -> ContentType:
    found = _magic_type(data, container)
    if found is not None:
        return found
    text = _text_type(data, complete=complete, name=name)
    if text is not None:
        return text
    return _late_magic(data) or UNKNOWN_BINARY


def detect_bytes(data: bytes, *, filename: str = "") -> ContentType:
    """The type of a whole file held in memory (a decoded ``data:`` URL)."""
    head = data[:SAMPLE_BYTES]
    return _detect(head, complete=len(data) <= SAMPLE_BYTES, name=filename, container=bytes(data))


_CACHE_LIMIT = 2048
_cache: "OrderedDict[tuple, ContentType]" = OrderedDict()
_cache_lock = threading.Lock()


def detect_path(path: Union[str, os.PathLike], *, filename: Optional[str] = None) -> ContentType:
    """The type of the file at ``path``, reading at most :data:`SAMPLE_BYTES` of it.

    ``filename`` is the name the file was uploaded under, when the stored
    file is named otherwise. Results are remembered per file version (inode,
    size and modification time), so listing the same uploads again reads
    nothing. Raises :class:`OSError` when the file cannot be read.
    """
    target = Path(path)
    with target.open("rb") as stream:
        status = os.fstat(stream.fileno())
        name = filename if filename is not None else target.name
        key = (str(target), status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, name)
        with _cache_lock:
            cached = _cache.get(key)
            if cached is not None:
                _cache.move_to_end(key)
                return cached
        head = stream.read(SAMPLE_BYTES + 1)
    complete = len(head) <= SAMPLE_BYTES
    found = _detect(head[:SAMPLE_BYTES], complete=complete, name=name, container=target)
    with _cache_lock:
        _cache[key] = found
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_LIMIT:
            _cache.popitem(last=False)
    return found


def read_text_sample(
    path: Union[str, os.PathLike], found: ContentType, max_bytes: int,
) -> tuple[str, bool]:
    """Up to ``max_bytes`` of a text file decoded in its encoding, and whether more follows."""
    with Path(path).open("rb") as stream:
        data = stream.read(max_bytes + 1)
    truncated = len(data) > max_bytes
    return decode_text(data[:max_bytes], found.encoding, final=not truncated), truncated


def format_size(size: Optional[int]) -> str:
    if size is None:
        return ""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"  # pragma: no cover


__all__ = [
    "ARCHIVE",
    "BINARY",
    "DOCUMENT",
    "IMAGE",
    "MODEL_IMAGE_MIMES",
    "PDF",
    "SAMPLE_BYTES",
    "TEXT",
    "TEXT_MIMES",
    "ContentType",
    "decode_text",
    "detect_bytes",
    "detect_path",
    "format_size",
    "read_text_sample",
    "text_encoding",
]
