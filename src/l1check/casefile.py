"""A presentation kept as a folder: the files, plus a case.json that says what they are and what the bank did.

The accuracy test reads these folders, and the name removal tool writes them.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .calendars import BankCalendar
from .extraction import Extractor
from .fields import DocType
from .ingest import load
from .models import Credit, DocumentData, Examination
from .parsing.swift import merge


class CaseError(ValueError):
    """The folder cannot be used. The message says what to put right."""


class _Strict(BaseModel):
    # A misspelt key would otherwise be dropped without a word, and with it a bank's reason.
    model_config = ConfigDict(extra="forbid")


class BankReason(_Strict):
    text: str
    rules: list[str] = Field(default_factory=list, description="Any one of these rules counts as finding it")


class BankAnswer(_Strict):
    outcome: Literal["accepted", "refused"]
    reasons: list[BankReason] = Field(default_factory=list)
    also_true: list[str] = Field(
        default_factory=list, description="Rules that were right although the bank did not mention the point"
    )


class CaseDocument(_Strict):
    file: str
    doc_type: DocType | None = None
    originals: int | None = Field(None, ge=0, le=99)
    copies: int | None = Field(None, ge=0, le=99)
    truth: dict[str, str] = Field(default_factory=dict, description="What the document really says, field by field")


class CaseFile(_Strict):
    title: str = ""
    summary: str = ""
    source: Literal["real", "invented"] = "invented"
    presentation_date: date
    credit: str
    amendments: list[str] = Field(default_factory=list)
    documents: list[CaseDocument]
    drawn_to_date: Decimal = Decimal(0)
    weekend: list[str] = Field(default_factory=lambda: ["sat", "sun"])
    holidays: list[date] = Field(default_factory=list)
    bank: BankAnswer | None = None
    expected: list[str] = Field(default_factory=list, description="Planted faults, for the built-in examples")

    @property
    def calendar(self) -> BankCalendar:
        return BankCalendar.build(self.weekend, self.holidays)


def open_case(folder: Path) -> CaseFile:
    try:
        case = CaseFile.model_validate_json((folder / "case.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CaseError(f"{folder} has no case.json.") from None
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "the file"
        raise CaseError(f"{folder.name}/case.json, {where}: {first['msg']}") from None
    root = folder.resolve()
    for name in [case.credit, *case.amendments, *(d.file for d in case.documents)]:
        path = (folder / name).resolve()
        if root not in path.parents:
            raise CaseError(f"{folder.name}/case.json names a file outside its folder: {name}")
        if not path.is_file():
            raise CaseError(f"{folder.name} has no file called {name}.")
    return case


def find_cases(folder: Path) -> list[Path]:
    """The folder itself, or every case folder below it."""
    if (folder / "case.json").is_file():
        return [folder]
    return sorted(p.parent for p in folder.rglob("case.json"))


def read_credit(folder: Path, case: CaseFile, extractor: Extractor, max_pages: int = 100) -> Credit:
    raw = (folder / case.credit).read_bytes()
    if case.credit.endswith(".json"):
        tags = json.loads(raw)["tags"]
    else:
        tags = extractor.credit(load(raw, max_pages))
    return merge(tags, [extractor.amendment(load((folder / a).read_bytes(), max_pages)) for a in case.amendments])


def read_document(folder: Path, spec: CaseDocument, extractor: Extractor, max_pages: int = 100) -> DocumentData:
    raw = (folder / spec.file).read_bytes()
    if spec.file.endswith(".json"):
        doc = DocumentData.model_validate_json(raw)
    else:
        doc = extractor.document(load(raw, max_pages), spec.doc_type)
    doc.id = doc.name = spec.file
    doc.originals_presented, doc.copies_presented = spec.originals, spec.copies
    return doc


def examine_case(folder: Path, case: CaseFile, extractor: Extractor) -> tuple[Examination, list[DocumentData]]:
    from .engine import examine

    docs = [read_document(folder, d, extractor) for d in case.documents]
    credit = read_credit(folder, case, extractor)
    return examine(credit, docs, case.presentation_date, case.calendar, case.drawn_to_date), docs
