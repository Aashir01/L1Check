"""Drafts made from the credit have to pass the program's own examination."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import Presentation

from l1check import drafting, samples
from l1check.cli import main
from l1check.drafting import Shipment, as_text, as_word
from l1check.engine import examine
from l1check.extraction import heuristic
from l1check.ingest import load
from l1check.models import Outcome
from l1check.parsing.swift import parse_credit
from l1check.parsing.values import parse_amount_words

SHIPMENT = Shipment(
    invoice_number="ITM-2026-0381", invoice_date=date(2026, 4, 20), packages="500 CARTONS", gross_weight="11,250 KGS", net_weight="10,500 KGS",
    marks="GHL / JEBEL ALI / 1-500", vessel="NORTHERN PEARL V. 214W", containers="MSKU3054388", shipped_on=date(2026, 4, 25),
    documents_date=date(2026, 4, 28), signatory="A. RAUF, EXPORT MANAGER",
)  # fmt: skip


@pytest.mark.parametrize("form", ["text", "word"])
def test_drafts_pass_the_examination(clean: Presentation, form: str) -> None:
    credit = parse_credit(clean.credit)
    docs = [d for d in clean.documents() if d.name in ("bill_of_lading", "insurance", "certificate_of_origin")]
    for s in drafting.draft_documents(credit, SHIPMENT):
        d = heuristic.extract([as_text(s)] if form == "text" else load(as_word(s)).pages)
        assert d.doc_type is s.doc_type  # recognised without being told
        d.id = d.name = s.name
        d.originals_presented, d.copies_presented = s.originals, s.copies
        docs.append(d)
    exam = examine(credit, docs, clean.date)
    assert exam.outcome is Outcome.CLEAN, [f.message for f in exam.findings if f.status != "pass"]


def test_a_mistake_in_the_details_is_caught(clean: Presentation) -> None:
    credit = parse_credit(clean.credit)
    wrong = SHIPMENT.model_copy(update={"quantity": Decimal(5600)})
    found = {f.rule_id for f in drafting.check(credit, drafting.draft_documents(credit, wrong), wrong)}
    assert {"IN-05", "IN-08"} <= found
    assert drafting.check(credit, drafting.draft_documents(credit, SHIPMENT), SHIPMENT) == []


def test_what_is_missing_is_named(clean: Presentation) -> None:
    sheets = drafting.draft_documents(parse_credit(clean.credit), Shipment())
    missing = {m for s in sheets for m in s.missing}
    assert {"Invoice No", "Invoice Date", "Number of Packages", "Who signs, and as what"} <= missing
    assert all("None" not in as_text(s) for s in sheets)


@pytest.mark.parametrize(
    ("goods", "description", "unit", "quantity", "price", "term"),
    [
        ("5,000 SETS 100 PCT COTTON BED LINEN,\nWHITE\nUNIT PRICE USD 25.00 PER SET\nCIF JEBEL ALI INCOTERMS 2020", "100 PCT COTTON BED LINEN,\nWHITE", "SETS", 5000, 25, "CIF JEBEL ALI INCOTERMS 2020"),
        ("LONG GRAIN RICE, CROP 2025\nQUANTITY: 500 MT\nAT USD 640.00 PER MT CFR MOMBASA", "LONG GRAIN RICE, CROP 2025", "MT", 500, 640, "CFR MOMBASA"),
        ("SPORTS SHOES AS PER PROFORMA 88 DATED 1 MARCH 2026\nFOB KARACHI", "SPORTS SHOES AS PER PROFORMA 88 DATED 1 MARCH 2026", "", None, None, "FOB KARACHI"),
    ],
)  # fmt: skip
def test_the_goods_are_taken_apart(goods: str, description: str, unit: str, quantity: int | None, price: int | None, term: str) -> None:  # fmt: skip
    g = drafting.goods_of(parse_credit(f":20:X1\n:31D:260530PAKISTAN\n:32B:USD1000,\n:45A:{goods}\n:46A:+ INVOICE"))
    assert (g.description, g.unit, g.quantity, g.unit_price, g.term) == (description, unit, quantity, price, term)


@pytest.mark.parametrize("amount", ["1", "0.50", "100", "21000", "125000", "1000001.07", "999999999.99", "18750.10"])
def test_amounts_in_words(amount: str) -> None:
    assert parse_amount_words(drafting.amount_in_words(Decimal(amount), "USD")) == Decimal(amount)


def test_instructions_for_others(clean: Presentation) -> None:
    letters = {s.name: as_text(s) for s in drafting.instructions(parse_credit(clean.credit), SHIPMENT)}
    assert set(letters) == {"instructions-carrier", "instructions-insurer", "instructions-chamber"}
    assert "TO ORDER OF GULF TRADE BANK PJSC" in letters["instructions-carrier"]
    assert "USD 137,500.00" in letters["instructions-insurer"]
    assert "Country of Origin: PAKISTAN" in letters["instructions-chamber"]


def test_origin_is_never_guessed(clean: Presentation) -> None:
    credit = parse_credit(clean.credit.replace(" CERTIFYING THAT THE GOODS\nARE OF PAKISTAN ORIGIN", ""))
    letters = {s.name: as_text(s) for s in drafting.instructions(credit, SHIPMENT)}
    assert "Country of Origin:" not in letters["instructions-chamber"]


def test_command_line(tmp_path: Path) -> None:
    details = tmp_path / "details.json"
    details.write_text(SHIPMENT.model_dump_json())
    out = tmp_path / "out"
    assert main(["draft", str(samples.ROOT / "clean" / "credit.txt"), str(details), str(out)]) == 0
    assert {p.name for p in out.iterdir()} >= {"invoice.docx", "draft.docx", "packing-list.docx", "instructions-carrier.docx"}  # fmt: skip
    details.write_text(json.dumps({"quantity": -5}))
    assert main(["draft", str(samples.ROOT / "clean" / "credit.txt"), str(details), str(out)]) == 2


def test_zip(clean: Presentation) -> None:
    data = drafting.as_zip(drafting.draft_documents(parse_credit(clean.credit), SHIPMENT))
    assert "invoice.docx" in zipfile.ZipFile(io.BytesIO(data)).namelist()
