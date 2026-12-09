"""How an attachment reaches the model is decided by its content, not its name."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from flocks.session.runner import SessionRunner
from flocks.session.utils.file_extractor import MESSAGE_TEXT_BUDGET
from tests.utils.file_type_samples import create_sample_file

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"


def _runner():
    return SimpleNamespace(provider_id="custom-fake", model_id="fake-model", _supports_multimodal_user_content=lambda: True)


def _append(url: str, filename: str, *, budget: int = MESSAGE_TEXT_BUDGET, mime: str = "application/octet-stream"):
    blocks: list[dict] = []
    texts: list[str] = []
    used = SessionRunner._append_file_content_block(
        _runner(), blocks, texts, mime=mime, filename=filename, url=url, text_budget=budget,
    )
    return blocks, texts, used


def test_gbk_text_without_an_extension_is_inlined_decoded(tmp_path):
    upload = tmp_path / "upl_gbk"
    upload.write_bytes("告警：主机 10.0.0.8 外联可疑域名\n".encode("gbk") * 3)
    blocks, texts, used = _append(upload.as_uri(), "告警记录")
    assert texts == [blocks[0]["text"]]
    assert texts[0].startswith("[Attached file: 告警记录]\n\n告警：主机 10.0.0.8 外联可疑域名")
    assert "�" not in texts[0]
    assert used == len(texts[0])


def test_utf16_text_is_inlined(tmp_path):
    upload = tmp_path / "upl.log"
    upload.write_bytes("Windows 事件日志\r\n".encode("utf-16"))
    _, texts, _ = _append(upload.as_uri(), "events.log")
    assert "Windows 事件日志" in texts[0]


@pytest.mark.parametrize(
    ("data", "kept"),
    [
        ("Windows 事件日志\r\n下一行\r\n".encode("utf-16-le"), "Windows 事件日志\r\n下一行"),
        ("Windows 事件日志\r\n下一行\r\n".encode("utf-16-be"), "Windows 事件日志\r\n下一行"),
        (b"2026-12-07 10:00:01 login ok from 10.0.0.8 port 22\n" * 5 + "user=王\n".encode("gbk"), "user=王"),
        (b"\xef\xbb\xbf" + "Decode failed for username \ufffd\n".encode(), "Decode failed for username \ufffd"),
    ],
)
def test_text_the_first_review_round_missed_is_inlined(tmp_path, data, kept):
    """Codex 第一次复核（2026-12-07）：these went out as a reference or as ��."""
    upload = tmp_path / "upl_log"
    upload.write_bytes(data)
    _, texts, _ = _append(upload.as_uri(), "events.log")
    assert kept in texts[0]


def test_an_image_under_another_name_goes_as_an_image(tmp_path):
    upload = tmp_path / "upl.txt"
    upload.write_bytes(PNG)
    blocks, texts, used = _append(upload.as_uri(), "screenshot.txt", mime="text/plain")
    assert blocks == [{"type": "image", "mimeType": "image/png", "data": base64.b64encode(PNG).decode()}]
    assert texts == [] and used == 0


def test_text_named_like_an_image_is_read_as_text(tmp_path):
    upload = tmp_path / "upl.png"
    upload.write_text("这其实是文本", encoding="utf-8")
    blocks, texts, _ = _append(upload.as_uri(), "photo.png", mime="image/png")
    assert all(block["type"] == "text" for block in blocks)
    assert "这其实是文本" in texts[0]


@pytest.mark.parametrize("name", ["sample.docx", "sample.xlsx", "sample.doc"])
def test_office_files_are_referenced_with_what_they_are(tmp_path, name):
    source = tmp_path / name
    create_sample_file(source)
    upload = tmp_path / "upl_office"
    upload.write_bytes(source.read_bytes())
    blocks, texts, _ = _append(upload.as_uri(), "季度材料")
    (text,) = texts
    assert text.startswith("[File: 季度材料 — ") and text.endswith(f"]({upload.as_uri()})")
    assert ("Word" in text) or ("Excel" in text)
    assert blocks == [{"type": "text", "text": text}]


@pytest.mark.parametrize(
    ("data", "note"),
    [
        (b"BM" + (70).to_bytes(4, "little") + bytes(4) + (54).to_bytes(4, "little") + (40).to_bytes(4, "little") + bytes(52),
         "BMP image, 70 B; not an image type models take"),
        (b"II*\x00\x08\x00\x00\x00" + bytes(32), "TIFF image, 40 B; not an image type models take"),
    ],
)
def test_images_models_do_not_take_are_referenced(tmp_path, data, note):
    upload = tmp_path / "upl_img"
    upload.write_bytes(data)
    _, texts, _ = _append(upload.as_uri(), "scan")
    assert texts == [f"[File: scan — {note}]({upload.as_uri()})"]


def test_images_over_the_cap_are_referenced(tmp_path, monkeypatch):
    import flocks.session.utils.file_extractor as extractor

    monkeypatch.setattr(extractor, "MAX_IMAGE_INPUT_BYTES", 16)
    upload = tmp_path / "upl_big"
    upload.write_bytes(PNG)
    blocks, texts, _ = _append(upload.as_uri(), "big.png")
    assert "too large to send as an image" in texts[0]
    assert blocks[0]["type"] == "text"


def test_a_data_url_text_is_inlined_and_never_leaked():
    url = "data:application/octet-stream;base64," + base64.b64encode("inline 文本".encode("gbk")).decode()
    _, texts, _ = _append(url, "note")
    assert texts[0].endswith("inline 文本")


def test_text_past_the_message_budget_is_referenced(tmp_path):
    upload = tmp_path / "upl_long.txt"
    upload.write_text("x" * 30_000, encoding="utf-8")
    _, texts, used = _append(upload.as_uri(), "long.txt", budget=5_000)
    assert used == len(texts[0]) <= 5_000 and "x" * 4_000 in texts[0]
    assert texts[0].endswith(f"[Text content truncated]\n[Whole file: {upload.as_uri()}]")
    _, texts, used = _append(upload.as_uri(), "long.txt", budget=150)
    assert used == 0
    assert texts == [f"[File: long.txt — text, 29.3 KB; not inlined; read it from the path]({upload.as_uri()})"]


@pytest.mark.asyncio
async def test_a_message_keeps_its_references_beside_an_image_and_stays_within_budget(tmp_path, monkeypatch):
    from flocks.session.message import FilePart, MessageRole, TextPart

    image = tmp_path / "upl_image.png"
    image.write_bytes(PNG)
    archive = tmp_path / "upl_sample"
    archive.write_bytes(b"Rar!\x1a\x07\x01\x00" + bytes(64))
    parts = [TextPart(sessionID="s1", messageID="m1", text="看看这些")]
    parts.append(FilePart(sessionID="s1", messageID="m1", mime="image/png", filename="shot.png", url=image.resolve().as_uri()))
    parts.append(FilePart(sessionID="s1", messageID="m1", mime="application/octet-stream", filename="sample.rar",
                          url=archive.resolve().as_uri()))
    for index in range(6):
        note = tmp_path / f"upl_note_{index}"
        note.write_text(f"note {index} " + "y" * 20_000, encoding="utf-8")
        parts.append(FilePart(sessionID="s1", messageID="m1", mime="text/plain", filename=f"note{index}.txt",
                              url=note.resolve().as_uri()))

    runner = SessionRunner(session=SimpleNamespace(id="s1"), provider_id="anthropic")
    monkeypatch.setattr("flocks.session.runner.Message.parts_many", AsyncMock(return_value={"m1": parts}))
    (message,) = await runner._to_chat_messages([SimpleNamespace(id="m1", role=MessageRole.USER)], [])

    texts = [block["text"] for block in message.content if block["type"] == "text"]
    assert any(block["type"] == "image" for block in message.content)
    assert any(text.startswith("[File: sample.rar — RAR archive") for text in texts)
    inlined = [text for text in texts if text.startswith("[Attached file: note")]
    referenced = [text for text in texts if text.startswith("[File: note")]
    assert len(inlined) == 4 and len(referenced) == 2
    assert sum(len(text) for text in inlined) <= MESSAGE_TEXT_BUDGET
    assert all("not inlined; read it from the path" in text for text in referenced)


@pytest.mark.asyncio
async def test_earlier_turns_omit_only_what_went_as_an_image(tmp_path, monkeypatch):
    """The stored type says nothing: a PNG kept as text/plain (uploaded before
    content was checked) is not sent again, while SVG text and a TIFF's path stay."""
    from flocks.session.message import FilePart, MessageRole, TextPart

    png = tmp_path / "upl_shot.txt"
    png.write_bytes(PNG)
    svg = tmp_path / "upl_icon"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><title>logo</title></svg>', encoding="utf-8")
    tiff = tmp_path / "upl_scan"
    tiff.write_bytes(b"II*\x00\x08\x00\x00\x00" + bytes(64))
    first = [
        TextPart(sessionID="s1", messageID="m1", text="看看这些"),
        FilePart(sessionID="s1", messageID="m1", mime="text/plain", filename="截图.txt", url=png.resolve().as_uri()),
        FilePart(sessionID="s1", messageID="m1", mime="image/svg+xml", filename="icon.svg", url=svg.resolve().as_uri()),
        FilePart(sessionID="s1", messageID="m1", mime="image/tiff", filename="scan.tif", url=tiff.resolve().as_uri()),
    ]
    later = [TextPart(sessionID="s1", messageID="m2", text="接着说")]

    runner = SessionRunner(session=SimpleNamespace(id="s1"), provider_id="anthropic")
    monkeypatch.setattr("flocks.session.runner.Message.parts_many", AsyncMock(return_value={"m1": first, "m2": later}))
    messages = await runner._to_chat_messages(
        [SimpleNamespace(id="m1", role=MessageRole.USER), SimpleNamespace(id="m2", role=MessageRole.USER)], [],
    )

    blocks = [block for message in messages for block in (
        message.content if isinstance(message.content, list) else [{"type": "text", "text": message.content}]
    )]
    texts = "\n".join(block["text"] for block in blocks if block["type"] == "text")
    assert not any(block["type"] == "image" for block in blocks)
    assert texts.count("[earlier image omitted]") == 1
    assert "<title>logo</title>" in texts
    assert "[File: scan.tif — TIFF image" in texts and tiff.resolve().as_uri() in texts
