"""Open an uploaded file and get at its pages and text."""

from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass, field
from typing import Literal

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.errors import PyPdfError

log = logging.getLogger(__name__)

ACCEPTED = ".pdf, .docx, .txt, .png, .jpg, .jpeg, .webp"
_MAX_DOCX_UNPACKED = 200 * 1024 * 1024


class IngestError(ValueError):
    """The file cannot be used. The message is written for the person who uploaded it."""


@dataclass
class Source:
    kind: Literal["pdf", "docx", "text", "image"]
    media_type: str
    data: bytes
    pages: list[str]
    scanned: list[int] = field(default_factory=list)
    """Pages that hold a picture and no text, counted from 1."""

    @property
    def text(self) -> str:
        return "\n\n".join(self.pages).strip()

    @property
    def has_text(self) -> bool:
        """A scan can carry a stray word or two of text. That is not a text layer."""
        return len(re.findall(r"\w{2,}", self.text)) >= 8


def sniff(data: bytes) -> tuple[str, str]:
    """The kind of file by its content. The name and the browser's claim are not trusted."""
    head = data[:16]
    if b"%PDF-" in data[:1024]:
        return "pdf", "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg"
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image", "image/webp"
    if head.startswith(b"PK\x03\x04"):
        return "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if b"\x00" not in data[:4096]:
        return "text", "text/plain"
    raise IngestError(f"This file type is not supported. Use one of: {ACCEPTED}.")


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if "word/document.xml" not in z.namelist():
                raise IngestError("This is not a Word document. Save it as PDF or DOCX and upload it again.")
            if sum(i.file_size for i in z.infolist()) > _MAX_DOCX_UNPACKED:
                raise IngestError("This Word document is too large once unpacked.")
        doc = Document(io.BytesIO(data))
    except IngestError:
        raise
    except Exception as e:
        raise IngestError("This Word document could not be opened. It may be damaged.") from e
    out: list[str] = []
    for section in doc.sections[:1]:
        out += [p.text for p in section.header.paragraphs if p.text.strip()]
    for block in doc.iter_inner_content():
        if isinstance(block, Paragraph):
            out.append(block.text)
        elif isinstance(block, Table):
            rows = []
            for row in block.rows:
                cells = [(" ".join(c.text.split()), c._tc) for c in row.cells]
                # A merged cell comes back once for every column it spans.
                rows.append([t if i == 0 or tc is not cells[i - 1][1] else "" for i, (t, tc) in enumerate(cells)])
            # Columns have to line up, because the reader finds a figure by the heading above it.
            columns = max((len(r) for r in rows), default=0)
            widths = [max((len(r[i]) for r in rows if i < len(r)), default=0) + 4 for i in range(columns)]
            out += ["".join(t.ljust(w) for t, w in zip(r, widths, strict=False)).rstrip() for r in rows]
    return "\n".join(out)


def _has_picture(page: PageObject) -> bool:
    try:
        objects = page["/Resources"]["/XObject"]  # type: ignore[index]
        return any(objects[k].get("/Subtype") in ("/Image", "/Form") for k in objects)  # type: ignore[index, union-attr]
    except (KeyError, TypeError, AttributeError):
        return False


def load(data: bytes, max_pages: int = 100) -> Source:
    if not data:
        raise IngestError("The file is empty.")
    kind, media = sniff(data)
    if kind == "image":
        return Source("image", media, data, [""])
    if kind == "text":
        return Source("text", media, data, _decode(data).replace("\r\n", "\n").split("\f"))
    if kind == "docx":
        return Source("docx", media, data, [_docx_text(data)])
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise IngestError("This PDF is protected by a password. Remove the password and upload it again.")
        n = len(reader.pages)
        if n > max_pages:
            raise IngestError(f"This PDF has {n} pages. The limit is {max_pages}.")
        if n == 0:
            raise IngestError("This PDF has no pages.")
        pages: list[str] = []
        scanned = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text(extraction_mode="layout") or "")
            except Exception:  # layout mode is strict about odd fonts
                pages.append(page.extract_text() or "")
            if len(re.findall(r"\w{2,}", pages[-1])) < 3 and _has_picture(page):
                scanned.append(len(pages))
        return Source("pdf", media, data, pages, scanned)
    except IngestError:
        raise
    except (PyPdfError, Exception) as e:
        log.info("PDF could not be read: %s", e)
        raise IngestError("This PDF could not be opened. It may be damaged.") from e


def pdf_slice(data: bytes, first: int, last: int) -> bytes:
    """Pages first..last (1-based, inclusive) as a new PDF."""
    writer = PdfWriter()
    writer.append(io.BytesIO(data), pages=(first - 1, last))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
