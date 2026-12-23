from __future__ import annotations

import os
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy import text as sql

from l1check import samples
from l1check.calendars import BankCalendar
from l1check.config import Settings
from l1check.engine import examine
from l1check.extraction import heuristic
from l1check.models import DocumentData, Examination
from l1check.parsing.swift import parse_credit


class Presentation:
    """The clean example, with a way to spoil one thing at a time."""

    def __init__(self) -> None:
        spec = samples.load("clean")
        self.credit: str = spec["credit_bytes"].decode()
        self.date = date.fromisoformat(spec["presentation_date"])
        self.texts = {d["file"].removesuffix(".txt"): d["bytes"].decode() for d in spec["documents"]}
        self.counts = {d["file"].removesuffix(".txt"): (d["originals"], d["copies"]) for d in spec["documents"]}
        self.calendar = BankCalendar.build()
        self.drawn = Decimal(0)

    def edit(self, where: str, old: str, new: str) -> Presentation:
        text = self.credit if where == "credit" else self.texts[where]
        assert old in text, f"{old!r} is not in {where}"
        if where == "credit":
            self.credit = text.replace(old, new)
        else:
            self.texts[where] = text.replace(old, new)
        return self

    def documents(self) -> list[DocumentData]:
        docs = []
        for name, text in self.texts.items():
            d = heuristic.extract([text])
            d.id = d.name = name
            d.originals_presented, d.copies_presented = self.counts.get(name, (1, 0))
            docs.append(d)
        return docs

    def examine(self) -> Examination:
        return examine(parse_credit(self.credit), self.documents(), self.date, self.calendar, self.drawn)


@pytest.fixture
def clean() -> Presentation:
    return Presentation()


def found(exam: Examination, *statuses: str) -> set[str]:
    return {f.rule_id for f in exam.findings if f.status.value in (statuses or ("discrepancy",))}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """SQLite by default. Set L1CHECK_TEST_DATABASE_URL to run the same tests on an empty Postgres database."""
    url = os.environ.get("L1CHECK_TEST_DATABASE_URL", "")
    if url:
        engine = create_engine(url)
        with engine.begin() as c:
            c.execute(sql("DROP SCHEMA public CASCADE"))
            c.execute(sql("CREATE SCHEMA public"))
        engine.dispose()
    return Settings(_env_file=None, data_dir=tmp_path, database_url=url, worker_threads=1)  # type: ignore[call-arg]


@pytest.fixture
def pdf() -> Callable[[list[str]], bytes]:
    return make_pdf


def make_pdf(pages: list[str]) -> bytes:
    """A small PDF with real text on every page, or a blank page for ''."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>")
    kids = []
    for text in pages:
        lines = "".join(
            "({}) Tj T* ".format(ln.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)"))
            for ln in text.split("\n")
        )
        stream = f"BT /F1 9 Tf 11 TL 40 800 Td {lines} ET".encode("latin-1") if text else b""
        objs.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        kids.append(len(objs) + 1)
        objs.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>"
            % len(objs)
        )
    objs[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)


Json = dict[str, Any]
