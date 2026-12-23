"""Pick the right reader for a file."""

from __future__ import annotations

from ..config import Settings
from ..fields import DocType
from ..ingest import IngestError, Source
from ..models import DocumentData
from ..parsing.swift import looks_like_amendment, looks_like_credit, parse_tags
from . import heuristic
from .llm import ExtractionError, Reader

__all__ = ["ExtractionError", "Extractor"]


class Extractor:
    def __init__(self, settings: Settings, reader: Reader | None = None):
        self.settings = settings
        self.reader = reader or (Reader(settings) if settings.llm_enabled else None)

    @property
    def uses_model(self) -> bool:
        return self.reader is not None

    def _need_text(self, src: Source) -> None:
        if not src.has_text:
            raise IngestError(
                "This file is a scan or an image. Reading it needs a Claude API key. Without one, upload a text-based PDF or enter the values by hand."
            )
        if src.scanned:
            raise IngestError(
                f"Page {', '.join(map(str, src.scanned))} of this file is a scan. Reading it needs a Claude API key. Without one, enter the values by hand."
            )

    def document(self, src: Source, forced_type: DocType | None = None) -> DocumentData:
        if self.reader:
            return self.reader.document(src, forced_type)
        self._need_text(src)
        return heuristic.extract(src.pages, forced_type)

    def credit(self, src: Source) -> dict[str, str]:
        # A SWIFT message is structured already, so it is parsed and no model gets to misread it.
        if src.has_text and not src.scanned and looks_like_credit(src.text):
            return parse_tags(src.text)
        if self.reader:
            return self.reader.credit(src)
        self._need_text(src)
        raise IngestError(
            "No MT700 fields were found. Upload the SWIFT message, or set a Claude API key to read other layouts."
        )

    def amendment(self, src: Source) -> str:
        self._need_text(src)
        if not looks_like_amendment(src.text):
            raise IngestError("This does not look like an MT707 amendment. Upload the SWIFT text of the amendment.")
        return src.text

    def split(self, src: Source) -> list[tuple[int, int, DocType]]:
        if src.kind != "pdf":
            raise IngestError("Only PDF files can be split into separate documents.")
        if src.has_text and not src.scanned and all(len(p.split()) >= 5 for p in src.pages):
            return heuristic.split_pages(src.pages)
        if self.reader:
            return self.reader.split(src)
        self._need_text(src)
        return heuristic.split_pages(src.pages)
