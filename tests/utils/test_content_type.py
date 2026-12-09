"""What a file is, judged by its bytes: session attachments of any name or none."""

from __future__ import annotations

import codecs
import gzip
import io
import zipfile
from pathlib import Path

import pytest

from flocks.utils.content_type import (
    ARCHIVE,
    BINARY,
    DOCUMENT,
    IMAGE,
    PDF,
    SAMPLE_BYTES,
    TEXT,
    decode_text,
    detect_bytes,
    detect_path,
    read_text_sample,
    text_encoding,
)
from tests.utils.file_type_samples import create_sample_file

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
BMP = b"BM" + (70).to_bytes(4, "little") + b"\x00\x00\x00\x00" + (54).to_bytes(4, "little") + (40).to_bytes(4, "little") + b"\x00" * 52
GBK_TEXT = "告警日志：主机 10.0.0.8 外联可疑域名，已隔离。\n"


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("data", "mime", "kind"),
    [
        (PNG, "image/png", IMAGE),
        (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00", "image/jpeg", IMAGE),
        (b"GIF89a\x01\x00\x01\x00\x80\x00\x00", "image/gif", IMAGE),
        (b"RIFF\x24\x00\x00\x00WEBPVP8 \x18\x00\x00\x00", "image/webp", IMAGE),
        (BMP, "image/bmp", IMAGE),
        (b"II*\x00\x08\x00\x00\x00", "image/tiff", IMAGE),
        (b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00", "image/heic", IMAGE),
        (b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n", "application/pdf", PDF),
        (gzip.compress(b"payload"), "application/gzip", ARCHIVE),
        (b"7z\xbc\xaf\x27\x1c\x00\x04", "application/x-7z-compressed", ARCHIVE),
        (b"Rar!\x1a\x07\x01\x00", "application/vnd.rar", ARCHIVE),
        (_zip({"a.txt": b"x"}), "application/zip", ARCHIVE),
        (_zip({"AndroidManifest.xml": b"x", "classes.dex": b"x"}), "application/vnd.android.package-archive", ARCHIVE),
        (_zip({"META-INF/MANIFEST.MF": b"Manifest-Version: 1.0\n"}), "application/java-archive", ARCHIVE),
        (_zip({"mimetype": b"application/vnd.oasis.opendocument.text", "content.xml": b"<x/>"}),
         "application/vnd.oasis.opendocument.text", DOCUMENT),
        (b"\x7fELF\x02\x01\x01\x00" + bytes(64), "application/x-executable", BINARY),
        (b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01", "application/x-mach-binary", BINARY),
        (b"SQLite format 3\x00" + bytes(84), "application/vnd.sqlite3", BINARY),
        (b"\xd4\xc3\xb2\xa1\x02\x00\x04\x00", "application/vnd.tcpdump.pcap", BINARY),
        (bytes(range(256)) * 8, "application/octet-stream", BINARY),
    ],
)
def test_binary_formats_are_known_by_their_signatures(data, mime, kind):
    for name in ("", "notes.txt", "photo.png"):
        found = detect_bytes(data, filename=name)
        assert (found.mime, found.kind) == (mime, kind), name
        assert not found.is_text


def test_windows_executables_need_a_pe_header():
    stub = bytearray(b"MZ" + bytes(126))
    stub[0x3C:0x40] = (0x80).to_bytes(4, "little")
    pe = bytes(stub) + b"PE\x00\x00" + bytes(64)
    assert detect_bytes(pe).label.startswith("Windows")
    assert detect_bytes(b"MZ is how this sentence starts.\n").is_text


@pytest.mark.parametrize("name", ["sample.pdf", "sample.docx", "sample.pptx", "sample.xlsx", "sample.doc"])
def test_documents_are_known_whatever_they_are_called(tmp_path, name):
    source = tmp_path / name
    create_sample_file(source)
    expected = detect_path(source)
    assert expected.kind in {PDF, DOCUMENT}
    assert expected.suffix == Path(name).suffix
    for alias in ("upload", "upload.txt", "upload.png"):
        copy = tmp_path / alias
        copy.write_bytes(source.read_bytes())
        assert detect_path(copy) == expected


@pytest.mark.parametrize(
    ("data", "encoding"),
    [
        ("plain ascii\n".encode(), "utf-8"),
        ("中文 UTF-8 文本\n".encode(), "utf-8"),
        (codecs.BOM_UTF8 + "带 BOM 的文本\n".encode(), "utf-8-sig"),
        ("UTF-16 文本\n".encode("utf-16"), "utf-16"),
        (codecs.BOM_UTF16_BE + "UTF-16 BE 文本\n".encode("utf-16-be"), "utf-16"),
        ("UTF-32 文本\n".encode("utf-32"), "utf-32"),
        (GBK_TEXT.encode("gbk") * 20, "gb18030"),
        ("中文".encode("gbk"), "gb18030"),
        ("繁體中文的測試內容，用來檢查編碼是否正確。\n".encode("big5") * 20, "big5"),
    ],
)
def test_text_is_found_in_its_encoding(data, encoding):
    assert text_encoding(data) == encoding
    found = detect_bytes(data, filename="upload.bin")
    assert found.kind == TEXT and found.encoding == encoding


def test_a_stray_byte_does_not_turn_utf8_into_another_encoding():
    data = "中文日志 line\n".encode() * 40 + b"\xff" + "后续内容\n".encode() * 40
    assert text_encoding(data) == "utf-8"


def test_binary_is_not_text_even_without_a_signature():
    assert text_encoding(b"abc\x00def") is None
    assert text_encoding(bytes(range(1, 32)) * 50) is None
    # NULs in every other byte, as in UTF-16, but what they pair with are control bytes.
    assert text_encoding(bytes(byte for value in range(1, 32) for byte in (value, 0)) * 50) is None


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
def test_utf16_saved_without_a_bom_is_text(codec):
    text = "Windows 安全日志 4625：账户 admin 登录失败\r\n来源 10.0.0.8\r\n" * 5
    data = text.encode(codec)
    assert text_encoding(data) == codec
    assert decode_text(data, codec) == text
    assert detect_bytes(data, filename="events.log").kind == TEXT


@pytest.mark.parametrize("text", ["請輸入帳號與密碼\n錯誤訊息\n測試文件\n", "中文", "繁體中文"])
def test_short_big5_text_is_not_taken_for_gbk(text):
    data = text.encode("big5")
    encoding = text_encoding(data)
    assert encoding == "big5"
    assert decode_text(data, encoding) == text


def test_japanese_is_not_read_as_gbk():
    data = "日本語のログ\n".encode("shift_jis")
    encoding = text_encoding(data)
    assert encoding != "gb18030"
    assert encoding is None or decode_text(data, encoding) == "日本語のログ\n"


@pytest.mark.parametrize("bom", [b"", codecs.BOM_UTF8])
def test_a_log_with_a_stray_byte_is_still_text(bom):
    data = bom + b"2026-12-07 10:00:01 service started\n" * 20 + b"\x81" + b"2026-12-07 10:00:02 request ok\n" * 20
    encoding = text_encoding(data)
    assert encoding in ("utf-8", "utf-8-sig")
    text = decode_text(data, encoding)
    assert text.count("\ufffd") == 1 and text.endswith("request ok\n")


# Codex 第一次复核（2026-12-07）：一 (U+4E00) puts a NUL on the other side of UTF-16 without a BOM; one Chinese
# character in a GBK log fell through to UTF-8 and came out as ��; a U+FFFD the text behind a BOM already held
# made it binary.
@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
def test_utf16_without_a_bom_holding_yi_is_text(codec):
    text = "Windows 事件日志\r\n下一行\r\n"
    data = text.encode(codec)
    assert text_encoding(data) == codec
    assert decode_text(data, codec) == text
    assert detect_bytes(data, filename="events.log").kind == TEXT


def test_a_gbk_log_with_one_chinese_character_keeps_it():
    data = b"2026-12-07 10:00:01 login ok from 10.0.0.8 port 22\n" * 5 + "user=王\n".encode("gbk")
    encoding = text_encoding(data)
    assert encoding == "gb18030"
    assert decode_text(data, encoding).endswith("user=王\n")
    assert text_encoding("HTTP 500。\r\n".encode("gbk")) == "gb18030"


@pytest.mark.parametrize(("bom", "codec"), [(codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le")])
def test_a_replacement_character_the_text_holds_is_kept(bom, codec):
    data = bom + "Decode failed for username \ufffd\r\n".encode(codec)
    found = detect_bytes(data, filename="auth.log")
    assert found.kind == TEXT
    assert decode_text(data, found.encoding) == "Decode failed for username \ufffd\r\n"


def test_text_that_mentions_ftyp_is_not_video():
    assert detect_bytes(b"    ftype: text\nname: demo\n", filename="config").kind == TEXT


@pytest.mark.parametrize(
    ("text", "name", "mime"),
    [
        ("<!DOCTYPE html><html><body>x</body></html>", "page.txt", "text/html"),
        ('<svg xmlns="http://www.w3.org/2000/svg"></svg>', "icon.xml", "image/svg+xml"),
    ],
)
def test_markup_the_content_declares_wins_over_a_text_name(text, name, mime):
    assert detect_bytes(text.encode(), filename=name).mime == mime


def test_a_sample_cut_inside_a_character_is_still_text():
    data = ("中" * (SAMPLE_BYTES // 3 + 10)).encode()
    head = data[:SAMPLE_BYTES + 1]
    assert detect_bytes(head).encoding == "utf-8"


@pytest.mark.parametrize(
    ("text", "name", "mime"),
    [
        ("# Title\n", "notes.md", "text/markdown"),
        ("a,b\n1,2\n", "data.csv", "text/csv"),
        ('{"a": 1}', "upload", "application/json"),
        ('{"a": 1}\n{"a": 2}\n', "events", "application/x-ndjson"),
        ("<!DOCTYPE html><html><body>x</body></html>", "page", "text/html"),
        ('<?xml version="1.0"?><root/>', "data", "application/xml"),
        ('<svg xmlns="http://www.w3.org/2000/svg"></svg>', "icon", "image/svg+xml"),
        ("just words\n", "drawing.svg", "text/plain"),
        ("just words\n", "photo.png", "text/plain"),
        ("key: value\n", "conf.yml", "application/yaml"),
    ],
)
def test_text_formats_come_from_the_name_or_the_text(text, name, mime):
    found = detect_bytes(text.encode(), filename=name)
    assert found.is_text and found.mime == mime


def test_detect_path_reads_only_a_sample_and_remembers_the_version(tmp_path, monkeypatch):
    target = tmp_path / "big.log"
    target.write_bytes(b"line\n" * (SAMPLE_BYTES // 2))
    first = detect_path(target)
    assert first.is_text

    import flocks.utils.content_type as module

    monkeypatch.setattr(module, "_detect", lambda *args, **kwargs: pytest.fail("read again"))
    assert detect_path(target) == first
    target.write_bytes(PNG)
    monkeypatch.undo()
    assert detect_path(target).mime == "image/png"


def test_read_text_sample_decodes_in_the_files_encoding(tmp_path):
    target = tmp_path / "notes"
    target.write_bytes(GBK_TEXT.encode("gbk") * 100)
    found = detect_path(target)
    text, truncated = read_text_sample(target, found, 64)
    assert text.startswith("告警日志") and truncated
    text, truncated = read_text_sample(target, found, 10_000)
    assert text == GBK_TEXT * 100 and not truncated
