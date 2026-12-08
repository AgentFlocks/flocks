"""
`doc_parser` built-in file tool.

Converts PDF, Office, and HTML documents into Markdown files.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import html as html_lib
import importlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Callable, Optional

from defusedxml import ElementTree as DefusedET

from flocks.tool import nofollow
from flocks.tool.path_utils import (
    changed_before_asking,
    moved_since_resolved,
    paths_changed,
    resolve_tool_path,
    resolved_identities,
)
from flocks.tool.registry import (
    ParameterType,
    ToolCategory,
    ToolContext,
    ToolParameter,
    ToolRegistry,
    ToolResult,
)
from flocks.utils.content_type import detect_path
from flocks.workspace.manager import WorkspaceManager

SUPPORTED_SUFFIXES = {
    ".pdf", ".docx", ".doc", ".html", ".htm",
    ".ppt", ".pptx", ".xls", ".xlsx",
}
# What these bytes are does not settle the format (a damaged or encrypted
# file): the name decides, as it always did.
_UNDECIDED_MIMES = {"application/octet-stream", "application/zip", "application/x-ole-storage"}


class UnsupportedDocument(ValueError):
    """The file's content is not a document this tool parses."""
WORD_NAMESPACE = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
PRESENTATION_NAMESPACE = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
}
SPREADSHEET_NAMESPACE = {
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
}
DOCX_SOFT_BREAK_TOKEN = "<<FLOCKS_DOCX_SOFT_BREAK>>"


def _normalize_markdown(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    fenced_block_pattern = re.compile(r"(^```.*?^```[ \t]*$)", re.MULTILINE | re.DOTALL)
    parts = fenced_block_pattern.split(text)
    normalized_parts: list[str] = []

    for part in parts:
        if not part:
            continue
        if fenced_block_pattern.fullmatch(part):
            normalized_parts.append(_normalize_fenced_block(part))
        else:
            normalized_parts.append(_normalize_text_segment(part))

    result = "".join(normalized_parts).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.replace(DOCX_SOFT_BREAK_TOKEN, "\n")


def _normalize_text_segment(text: str) -> str:
    text = re.sub(r"[ \t]+\n", "\n", text)

    paragraphs = re.split(r"\n\s*\n+", text)
    normalized: list[str] = []
    for paragraph in paragraphs:
        raw_lines = [line.rstrip() for line in paragraph.splitlines() if line.strip()]
        if not raw_lines:
            continue
        if any(_looks_like_markdown(line) for line in raw_lines):
            normalized.append("\n".join(raw_lines))
        else:
            normalized.append(" ".join(line.strip() for line in raw_lines))

    if not normalized:
        return ""
    return "\n\n".join(normalized) + "\n\n"


def _normalize_fenced_block(text: str) -> str:
    lines = [line.rstrip() for line in text.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""
    return "\n".join(lines) + "\n\n"


def _looks_like_markdown(line: str) -> bool:
    stripped = line.lstrip()
    markdown_prefixes = ("#", "-", "*", "+", ">", "|", "```")
    ordered_list = re.match(r"^\d+\.\s", stripped)
    return stripped.startswith(markdown_prefixes) or ordered_list is not None


def _safe_xml_fromstring(payload: bytes | str) -> ET.Element:
    return DefusedET.fromstring(payload)


def _clean_legacy_text(text: str) -> str:
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\x0b", "\n").replace("\x0c", "\n")
    return re.sub(r"\n{3,}", "\n\n", text)


def _decode_legacy_office_bytes(data: bytes) -> str:
    best = ""
    for encoding in ("utf-16le", "utf-8", "gbk", "latin1"):
        try:
            decoded = data.decode(encoding, errors="ignore")
        except Exception:
            continue
        normalized = _normalize_markdown(_clean_legacy_text(decoded))
        if normalized and _looks_like_readable_text(normalized) and len(normalized) > len(best):
            best = normalized
    return best


def _strip_html_tags(fragment: str) -> str:
    fragment = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", fragment)
    fragment = re.sub(r"(?is)<[^>]+>", " ", fragment)
    return html_lib.unescape(re.sub(r"\s+", " ", fragment)).strip()


def _extract_html_with_stdlib(file_path: Path) -> str:
    text = file_path.read_text(encoding="utf-8", errors="replace")
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?is)<li[^>]*>", "\n- ", text)
    text = re.sub(r"(?is)</(p|div|section|article|header|footer|table|tr|ul|ol|main)>", "\n\n", text)

    def _replace_heading(match: re.Match[str]) -> str:
        level = int(match.group(1))
        heading_text = _strip_html_tags(match.group(2))
        if not heading_text:
            return "\n\n"
        return f"\n\n{'#' * level} {heading_text}\n\n"

    text = re.sub(r"(?is)<h([1-6])[^>]*>(.*?)</h\1>", _replace_heading, text)
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return _normalize_markdown(text)


def _sanitize_stem(path: Path) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem).strip("._")
    return stem or "document"


def _default_output_path(input_file: Path) -> Path:
    workspace = WorkspaceManager.get_instance()
    output_dir = workspace.get_default_outputs_dir()
    suffix = input_file.suffix.lower().lstrip(".") or "file"
    return output_dir / f"{_sanitize_stem(input_file)}_{suffix}.md"


def _workspace_dir() -> Path:
    workspace = WorkspaceManager.get_instance()
    workspace.ensure_dirs()
    return workspace.get_workspace_dir().resolve()


def _resolve_input_path(input_path: str) -> Path:
    path = Path(input_path).expanduser()
    if path.is_absolute():
        return path.resolve()

    workspace = WorkspaceManager.get_instance()
    workspace.ensure_dirs()
    return workspace.resolve_workspace_path(str(path))


def _resolve_output_path(input_file: Path, output_path: str | None, sandbox_root: Optional[str] = None) -> Path:
    """Where the markdown goes; in a sandbox, below its workspace instead of the Flocks workspace."""
    if not output_path:
        if sandbox_root is None:
            return _default_output_path(input_file)
        suffix = input_file.suffix.lower().lstrip(".") or "file"
        return (
            Path(sandbox_root) / "outputs" / dt.date.today().isoformat()
            / f"{_sanitize_stem(input_file)}_{suffix}.md"
        )

    path = Path(output_path).expanduser()
    if not path.is_absolute():
        if sandbox_root is not None:
            path = Path(sandbox_root) / output_path
        else:
            workspace = WorkspaceManager.get_instance()
            workspace.ensure_dirs()
            path = workspace.get_workspace_dir() / output_path
    if path.suffix.lower() != ".md":
        path = path.with_suffix(".md")
    return path.resolve()


def _extract_with_markitdown(file_path: Path) -> str:
    markitdown = importlib.import_module("markitdown")
    markitdown_cls = getattr(markitdown, "MarkItDown")

    result = markitdown_cls().convert(str(file_path))
    text = result.text_content or ""
    # Without the format-specific converter installed markitdown falls back
    # to its plain-text converter and hands the raw bytes back as "text"
    # (a broken PDF comes out as ``%PDF-1.4 garbage``). Treat that as a
    # failure so the next parser gets a chance and garbage is never
    # reported as a successful parse.
    if file_path.suffix.lower() in _BINARY_CONTAINER_SUFFIXES:
        try:
            head = file_path.read_bytes()[:64].decode("utf-8", errors="replace")
        except OSError:
            head = ""
        if head and text.lstrip().startswith(head[:8].strip()):
            raise RuntimeError("markitdown returned the raw file bytes (no converter for this format)")
    return _normalize_markdown(text)


_BINARY_CONTAINER_SUFFIXES = {".pdf", ".docx", ".pptx", ".xlsx", ".doc", ".ppt", ".xls"}


def _extract_pdf_with_pymupdf(file_path: Path) -> str:
    fitz = importlib.import_module("fitz")

    document = fitz.open(file_path)
    try:
        text_parts = [page.get_text() for page in document]
    finally:
        document.close()
    return _normalize_markdown("\n\n".join(text_parts))


def _extract_pdf_with_pypdf(file_path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(file_path))
    text_parts = [page.extract_text() or "" for page in reader.pages]
    return _normalize_markdown("\n\n".join(text_parts))


def _word_tag(name: str) -> str:
    return f"{{{WORD_NAMESPACE['w']}}}{name}"


def _docx_styles(archive: zipfile.ZipFile) -> dict[str, str]:
    try:
        styles_xml = archive.read("word/styles.xml")
    except KeyError:
        return {}

    root = _safe_xml_fromstring(styles_xml)
    styles: dict[str, str] = {}
    for style in root.findall("w:style", WORD_NAMESPACE):
        style_id = style.get(_word_tag("styleId")) or style.get("styleId")
        name = style.find("w:name", WORD_NAMESPACE)
        style_name = ""
        if name is not None:
            style_name = name.get(_word_tag("val")) or name.get("val") or ""
        if style_id:
            styles[style_id] = style_name
    return styles


def _format_docx_text(text: str, style_name: str) -> str:
    if not text:
        return ""

    style_name = style_name.lower()
    if "heading 1" in style_name or style_name == "title":
        return f"# {text}"
    if "heading 2" in style_name:
        return f"## {text}"
    if "heading 3" in style_name:
        return f"### {text}"
    if "heading 4" in style_name:
        return f"#### {text}"
    if "heading 5" in style_name:
        return f"##### {text}"
    if "heading 6" in style_name:
        return f"###### {text}"
    if "list bullet" in style_name:
        return f"- {text}"
    if "list number" in style_name:
        return f"1. {text}"
    return text


def _run_text(run: ET.Element) -> str:
    properties = run.find("w:rPr", WORD_NAMESPACE)
    text_parts: list[str] = []
    for node in run.iter():
        if node is run:
            continue
        if node.tag == _word_tag("t"):
            text = node.text or ""
            if properties is not None and text:
                if properties.find("w:b", WORD_NAMESPACE) is not None:
                    text = f"**{text}**"
                if properties.find("w:i", WORD_NAMESPACE) is not None:
                    text = f"*{text}*"
                if properties.find("w:u", WORD_NAMESPACE) is not None:
                    text = f"__{text}__"
            text_parts.append(text)
        elif node.tag == _word_tag("br"):
            text_parts.append(DOCX_SOFT_BREAK_TOKEN)

    text = "".join(text_parts)
    if not text:
        return ""
    return text


def _paragraph_text(paragraph: ET.Element, styles: dict[str, str]) -> str:
    style_name = ""
    style_node = paragraph.find("w:pPr/w:pStyle", WORD_NAMESPACE)
    if style_node is not None:
        style_id = style_node.get(_word_tag("val")) or style_node.get("val") or ""
        style_name = styles.get(style_id, style_id)

    parts: list[str] = []
    for child in paragraph:
        if child.tag == _word_tag("r"):
            parts.append(_run_text(child))
        elif child.tag == _word_tag("hyperlink"):
            for run in child.findall("w:r", WORD_NAMESPACE):
                parts.append(_run_text(run))
        elif child.tag == _word_tag("br"):
            parts.append("\n")

    text = "".join(parts).strip()
    return _format_docx_text(text, style_name)


def _table_to_markdown(table: ET.Element, styles: dict[str, str]) -> str:
    rows: list[str] = []
    for row_index, row in enumerate(table.findall("w:tr", WORD_NAMESPACE)):
        cells = []
        for cell in row.findall("w:tc", WORD_NAMESPACE):
            cell_parts = []
            for paragraph in cell.findall("w:p", WORD_NAMESPACE):
                paragraph_text = _paragraph_text(paragraph, styles)
                if paragraph_text:
                    cell_parts.append(paragraph_text)
            cell_text = (
                " ".join(cell_parts)
                .strip()
                .replace(DOCX_SOFT_BREAK_TOKEN, " ")
                .replace("\n", " ")
                .replace("|", r"\|")
            )
            cells.append(cell_text)
        if not cells:
            continue
        rows.append("| " + " | ".join(cells) + " |")
        if row_index == 0:
            rows.append("| " + " | ".join(["---"] * len(cells)) + " |")
    return "\n".join(rows)


def _ppt_tag(name: str) -> str:
    return f"{{{PRESENTATION_NAMESPACE['a']}}}{name}"


def _presentation_paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        if node is paragraph:
            continue
        if node.tag == _ppt_tag("t"):
            parts.append(node.text or "")
        elif node.tag == _ppt_tag("br"):
            parts.append("\n")
    return "".join(parts).strip()


def _extract_pptx_with_zipxml(file_path: Path) -> str:
    with zipfile.ZipFile(file_path) as archive:
        slide_names = sorted(
            (
                name for name in archive.namelist()
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
            ),
            key=lambda name: int(re.search(r"(\d+)\.xml$", name).group(1)),
        )
        slide_blocks: list[str] = []
        for index, slide_name in enumerate(slide_names, start=1):
            root = _safe_xml_fromstring(archive.read(slide_name))
            lines = [
                paragraph_text
                for paragraph in root.findall(".//a:p", PRESENTATION_NAMESPACE)
                if (paragraph_text := _presentation_paragraph_text(paragraph))
            ]
            if not lines:
                continue
            slide_blocks.append(
                "\n".join([f"## Slide {index}", "", *[f"- {line}" for line in lines]])
            )
    return _normalize_markdown("\n\n".join(slide_blocks))


def _sheet_tag(name: str) -> str:
    return f"{{{SPREADSHEET_NAMESPACE['s']}}}{name}"


def _sheet_text(node: ET.Element) -> str:
    return "".join(
        text or ""
        for text in (
            child.text for child in node.iter()
            if child.tag == _sheet_tag("t")
        )
    ).strip()


def _xlsx_shared_strings(archive: zipfile.ZipFile) -> list[str]:
    try:
        payload = archive.read("xl/sharedStrings.xml")
    except KeyError:
        return []

    root = _safe_xml_fromstring(payload)
    return [_sheet_text(item) for item in root.findall("s:si", SPREADSHEET_NAMESPACE)]


def _xlsx_sheet_names(archive: zipfile.ZipFile) -> list[str]:
    try:
        payload = archive.read("xl/workbook.xml")
    except KeyError:
        return []

    root = _safe_xml_fromstring(payload)
    return [
        sheet.get("name", "").strip()
        for sheet in root.findall("s:sheets/s:sheet", SPREADSHEET_NAMESPACE)
    ]


def _spreadsheet_cell_value(cell: ET.Element, shared_strings: list[str]) -> str:
    cell_type = cell.get("t", "")
    if cell_type == "inlineStr":
        inline_string = cell.find("s:is", SPREADSHEET_NAMESPACE)
        return _sheet_text(inline_string) if inline_string is not None else ""

    value_node = cell.find("s:v", SPREADSHEET_NAMESPACE)
    if value_node is None:
        return ""
    raw_value = (value_node.text or "").strip()
    if not raw_value:
        return ""
    if cell_type == "s" and raw_value.isdigit():
        index = int(raw_value)
        if 0 <= index < len(shared_strings):
            return shared_strings[index]
    return raw_value


def _rows_to_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    normalized_rows = [
        [cell.replace("|", r"\|") for cell in row] + [""] * (width - len(row))
        for row in rows
    ]
    if len(normalized_rows) == 1:
        normalized_rows.append([""] * width)

    lines = []
    for row_index, row in enumerate(normalized_rows):
        lines.append("| " + " | ".join(row) + " |")
        if row_index == 0:
            lines.append("| " + " | ".join(["---"] * width) + " |")
    return "\n".join(lines)


def _extract_xlsx_with_zipxml(file_path: Path) -> str:
    with zipfile.ZipFile(file_path) as archive:
        shared_strings = _xlsx_shared_strings(archive)
        sheet_names = _xlsx_sheet_names(archive)
        worksheet_files = sorted(
            (
                name for name in archive.namelist()
                if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)
            ),
            key=lambda name: int(re.search(r"(\d+)\.xml$", name).group(1)),
        )
        sheet_blocks: list[str] = []
        for index, worksheet_name in enumerate(worksheet_files, start=1):
            root = _safe_xml_fromstring(archive.read(worksheet_name))
            rows: list[list[str]] = []
            for row in root.findall(".//s:sheetData/s:row", SPREADSHEET_NAMESPACE):
                values = [
                    value
                    for cell in row.findall("s:c", SPREADSHEET_NAMESPACE)
                    if (value := _spreadsheet_cell_value(cell, shared_strings))
                ]
                if values:
                    rows.append(values)
            if not rows:
                continue
            title = sheet_names[index - 1] if index - 1 < len(sheet_names) and sheet_names[index - 1] else f"Sheet {index}"
            table_md = _rows_to_markdown(rows)
            if table_md:
                sheet_blocks.append(f"## {title}\n\n{table_md}")
    return _normalize_markdown("\n\n".join(sheet_blocks))


def _extract_docx_with_zipxml(file_path: Path) -> str:
    with zipfile.ZipFile(file_path) as archive:
        document_xml = archive.read("word/document.xml")
        styles = _docx_styles(archive)

    root = _safe_xml_fromstring(document_xml)
    body = root.find("w:body", WORD_NAMESPACE)
    if body is None:
        return ""

    blocks: list[str] = []
    for child in body:
        if child.tag == _word_tag("p"):
            formatted = _paragraph_text(child, styles)
            if formatted:
                blocks.append(formatted)
        elif child.tag == _word_tag("tbl"):
            table_md = _table_to_markdown(child, styles)
            if table_md:
                blocks.append(table_md)
    return _normalize_markdown("\n\n".join(blocks))


def _extract_legacy_office_with_olefile(file_path: Path, *preferred_streams: str) -> str:
    olefile = importlib.import_module("olefile")

    if not olefile.isOleFile(str(file_path)):
        return ""

    chunks: list[str] = []
    with olefile.OleFileIO(str(file_path)) as ole:
        stream_paths = ole.listdir(streams=True, storages=False)
        ordered_streams = sorted(
            stream_paths,
            key=lambda stream_path: (
                next(
                    (
                        index
                        for index, preferred in enumerate(preferred_streams)
                        if preferred.lower() in "/".join(stream_path).lower()
                    ),
                    len(preferred_streams),
                ),
                "/".join(stream_path).lower(),
            ),
        )
        for stream_path in ordered_streams:
            stream = ole.openstream(stream_path)
            data = stream.read()
            extracted = _decode_legacy_office_bytes(data)
            if not extracted or extracted in chunks:
                continue
            chunks.append(extracted)
            if sum(len(item) for item in chunks) >= 20_000:
                break

    return _normalize_markdown("\n\n".join(chunks))


def _extract_doc_with_olefile(file_path: Path) -> str:
    return _extract_legacy_office_with_olefile(file_path, "WordDocument")


def _extract_ppt_with_olefile(file_path: Path) -> str:
    return _extract_legacy_office_with_olefile(file_path, "PowerPoint Document", "Current User")


def _extract_xls_with_olefile(file_path: Path) -> str:
    return _extract_legacy_office_with_olefile(file_path, "Workbook", "Book")


def _looks_like_readable_text(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    if len(compact) < 20:
        return False

    readable_chars = sum(
        1
        for char in compact
        if char.isalnum() or "\u4e00" <= char <= "\u9fff" or char in ".,;:!?()[]{}<>-_/#%&@'\"，。；：？！、（）【】《》"
    )
    return readable_chars / len(compact) >= 0.6


def _extract_with_pandoc(file_path: Path) -> str:
    command = ["pandoc", str(file_path), "-t", "markdown", "--wrap=none"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "pandoc conversion failed")
    return _normalize_markdown(result.stdout)


def _parser_suffix(path: Path) -> str:
    """The format ``path`` is parsed as: what its bytes are, else what its name says.

    An uploaded file may have no extension or a wrong one. Raises
    UnsupportedDocument when the content is something else.
    """
    suffix = path.suffix.lower()
    found = detect_path(path)
    if found.suffix in SUPPORTED_SUFFIXES:
        return found.suffix
    if found.is_text and found.mime == "text/html":
        return suffix if suffix in {".html", ".htm"} else ".html"
    if suffix in SUPPORTED_SUFFIXES and found.mime in _UNDECIDED_MIMES:
        return suffix
    hint = "; read it with the read tool" if found.is_text else ""
    raise UnsupportedDocument(f"{path.name or 'the file'} holds {found.label}, not a PDF, Office or HTML document{hint}")


def _parse_private_copy(source: str) -> tuple[str, str, list[str]]:
    """Run the extractors on a private copy of ``source``, read without following a link.

    The parsers open files by path; the copy keeps them on the document the
    checked path holds, whatever is put on the way to it meanwhile. The copy
    is named for the format its content is in.
    """
    with tempfile.TemporaryDirectory(prefix="flocks-doc-") as directory:
        copy = Path(directory) / Path(source).name
        fd = nofollow.open_file(source, os.O_RDONLY)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise IsADirectoryError(f"Not a regular file: {source}")
            with open(fd, "rb", closefd=False) as reader, open(copy, "xb") as writer:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
        finally:
            os.close(fd)
        suffix = _parser_suffix(copy)
        if copy.suffix.lower() != suffix:
            renamed = copy.with_name(f"document{suffix}")
            copy.rename(renamed)
            copy = renamed
        return _run_extractors(copy)


def _run_extractors(file_path: Path) -> tuple[str, str, list[str]]:
    extractors: list[tuple[str, Callable[[Path], str]]]
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        # real PDF parsers first; markitdown last (it needs pdfminer and
        # otherwise degrades to plain text)
        extractors = [
            ("pymupdf", _extract_pdf_with_pymupdf),
            ("pypdf", _extract_pdf_with_pypdf),
            ("markitdown", _extract_with_markitdown),
        ]
    elif suffix == ".docx":
        extractors = [
            ("markitdown", _extract_with_markitdown),
            ("docx-xml", _extract_docx_with_zipxml),
            ("pandoc", _extract_with_pandoc),
        ]
    elif suffix in {".html", ".htm"}:
        extractors = [
            ("markitdown", _extract_with_markitdown),
            ("html-stdlib", _extract_html_with_stdlib),
            ("pandoc", _extract_with_pandoc),
        ]
    elif suffix == ".pptx":
        extractors = [
            ("markitdown", _extract_with_markitdown),
            ("pptx-xml", _extract_pptx_with_zipxml),
            ("pandoc", _extract_with_pandoc),
        ]
    elif suffix == ".xlsx":
        extractors = [
            ("markitdown", _extract_with_markitdown),
            ("xlsx-xml", _extract_xlsx_with_zipxml),
            ("pandoc", _extract_with_pandoc),
        ]
    elif suffix == ".ppt":
        extractors = [
            ("markitdown", _extract_with_markitdown),
            ("pandoc", _extract_with_pandoc),
            ("olefile", _extract_ppt_with_olefile),
        ]
    elif suffix == ".xls":
        extractors = [
            ("markitdown", _extract_with_markitdown),
            ("pandoc", _extract_with_pandoc),
            ("olefile", _extract_xls_with_olefile),
        ]
    else:
        extractors = [
            ("markitdown", _extract_with_markitdown),
            ("pandoc", _extract_with_pandoc),
            ("olefile", _extract_doc_with_olefile),
        ]

    errors: list[str] = []
    for parser_name, extractor in extractors:
        try:
            content = extractor(file_path)
        except ImportError as exc:
            errors.append(f"{parser_name}: {exc}")
            continue
        except FileNotFoundError as exc:
            errors.append(f"{parser_name}: {exc}")
            continue
        except Exception as exc:
            errors.append(f"{parser_name}: {exc}")
            continue

        if content and content.strip():
            return content, parser_name, errors
        errors.append(f"{parser_name}: extracted empty content")

    return "", "", errors


@ToolRegistry.register_function(
    name="doc_parser",
    group="文件操作",
    description=(
        "Parse a PDF, Office, or HTML document into Markdown and write the "
        "result to an .md file. If output_path is omitted, the markdown file "
        "is written to the Flocks workspace outputs directory for today "
        "(in a sandbox, to outputs/<today> in the sandbox workspace)."
    ),
    category=ToolCategory.FILE,
    parameters=[
        ToolParameter(
            name="input_path",
            type=ParameterType.STRING,
            description=(
                "Absolute or relative path to the source PDF / DOC / DOCX / "
                "PPT / PPTX / XLS / XLSX / HTML file."
            ),
            required=True,
        ),
        ToolParameter(
            name="output_path",
            type=ParameterType.STRING,
            description=(
                "Optional output markdown path. Absolute paths are used directly. "
                "Relative paths are resolved inside the Flocks workspace directory "
                "(in a sandbox, inside the sandbox workspace)."
            ),
            required=False,
        ),
        ToolParameter(
            name="overwrite",
            type=ParameterType.BOOLEAN,
            description="Whether to overwrite an existing markdown output file.",
            required=False,
            default=True,
        ),
    ],
)
async def doc_parser(
    ctx: ToolContext,
    input_path: str,
    output_path: str | None = None,
    overwrite: bool = True,
) -> ToolResult:
    # Both paths are checked like every file tool's: inside the sandbox
    # workspace when there is one, and against the policy bindings -- which
    # name the path as given, so that is what is passed on.
    try:
        _resolve_input_path(input_path)  # a relative path must stay inside the workspace
        input_resolution = await resolve_tool_path(ctx, input_path, base_dir=str(_workspace_dir()))
    except ValueError as exc:
        return ToolResult(success=False, error=str(exc))
    input_file = Path(input_resolution.resolved_path)
    try:
        if nofollow.status(str(input_file)) is None:
            return ToolResult(success=False, error=f"Input file not found: {input_file}")
    except nofollow.LinkOnTheWay:
        return ToolResult(success=False, error=changed_before_asking(str(input_file)))
    sandbox = ctx.extra.get("sandbox") if ctx.extra else None
    if isinstance(sandbox, dict) and sandbox.get("workspace_access") == "ro":
        # same gate as write/edit/apply_patch: a read-only workspace must not be written
        return ToolResult(
            success=False,
            error=(
                "doc_parser is blocked in sandbox read-only workspace mode: it writes a markdown file. "
                "Set sandbox.workspace_access to 'rw' to allow writes."
            ),
        )
    try:
        output_file = _resolve_output_path(input_file, output_path, input_resolution.sandbox_root)
        if output_path and Path(output_path).suffix.lower() == ".md":
            # Given as is: checked by that name.
            output_resolution = await resolve_tool_path(
                ctx, output_path,
                base_dir=input_resolution.sandbox_root or str(_workspace_dir()),
            )
        else:
            output_resolution = await resolve_tool_path(ctx, str(output_file))
    except ValueError as exc:
        return ToolResult(success=False, error=str(exc))
    output_file = Path(output_resolution.resolved_path)
    target = str(output_file)
    try:
        existing = nofollow.status(target)
    except nofollow.LinkOnTheWay:
        return ToolResult(success=False, error=changed_before_asking(target))
    if existing is not None and stat.S_ISDIR(existing.st_mode):
        return ToolResult(success=False, error=f"Output path is a directory: {output_file}")
    if existing is not None and not overwrite:
        return ToolResult(success=False, error=f"Output file already exists: {output_file}")

    try:
        markdown, parser_name, errors = await asyncio.to_thread(_parse_private_copy, str(input_file))
    except nofollow.LinkOnTheWay:
        return ToolResult(success=False, error=changed_before_asking(str(input_file)))
    except UnsupportedDocument as exc:
        supported = ", ".join(sorted(SUPPORTED_SUFFIXES))
        return ToolResult(success=False, error=f"Unsupported file type: {exc}. Supported: {supported}")
    except OSError as exc:
        return ToolResult(success=False, error=f"Failed to read document: {exc}")
    if not markdown:
        error_lines = "\n".join(errors) if errors else "No parser produced content."
        return ToolResult(
            success=False,
            error=f"Failed to parse document: {input_file.name}\n{error_lines}",
        )

    # The markdown is written like any other file a tool writes: edit rules
    # apply, and the file written is the one the request was about.
    if moved_since_resolved(target):
        return ToolResult(success=False, error=changed_before_asking(target))
    identities = resolved_identities(target)
    await ctx.ask(
        permission="edit",
        patterns=[output_resolution.permission_pattern],
        always=["*"],
        metadata={
            "tool": "doc_parser", "filepath": target, "source": str(input_file),
            "pattern_base": output_resolution.worktree,
        },
    )
    changed = f"{target} changed while waiting for permission; check it again and retry."
    if paths_changed(identities):
        return ToolResult(success=False, error=changed)
    try:
        nofollow.write_text(
            target, markdown + "\n", expect=None if existing is None else nofollow.identity(existing),
        )
    except (nofollow.LinkOnTheWay, nofollow.StaleFile):
        return ToolResult(success=False, error=changed)
    except OSError as exc:
        return ToolResult(success=False, error=f"Failed to write markdown: {exc}")
    return ToolResult(
        success=True,
        output={
            "input_path": str(input_file),
            "output_path": str(output_file),
            "parser": parser_name,
            "characters": len(markdown),
        },
        title=output_file.name,
    )
