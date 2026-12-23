"""The credit alone, on the day it arrives."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from l1check import intake, samples
from l1check.cli import main
from l1check.parsing.swift import parse_credit

TODAY = date(2026, 3, 5)
CLEAN = samples.load("clean")["credit_bytes"].decode()


def titles(text: str, weight: str = "", ship_on: date | None = None, today: date = TODAY) -> set[str]:
    return {p.title for p in intake.review(parse_credit(text), today, ship_on).points if not weight or p.weight == weight}  # fmt: skip


def add_document(clause: str) -> str:
    return CLEAN.replace("+ PACKING LIST IN 3 COPIES.", f"+ PACKING LIST IN 3 COPIES.\n+ {clause}")


def add_condition(clause: str) -> str:
    return CLEAN.replace(
        "+ DOCUMENTS MUST BE ISSUED IN ENGLISH.", f"+ DOCUMENTS MUST BE ISSUED IN ENGLISH.\n+ {clause}"
    )


def test_a_workable_credit_asks_for_nothing() -> None:
    r = intake.review(parse_credit(CLEAN), TODAY)
    assert not r.of("stop") and not r.of("ask")
    assert r.headline == "Workable as it stands"
    assert "No amendment is needed" in intake.amendment_request(r)
    assert [d.label for d in r.deadlines] == ["Last day to ship", "Last day to present, if you ship on the last day", "The credit expires"]  # fmt: skip
    jobs = {j.document: j for j in r.jobs}
    assert jobs["Commercial invoice"].issued_by == "You" and jobs["Bill of lading"].needed == "every original"
    assert jobs["Insurance document"].before == date(2026, 5, 10)


@pytest.mark.parametrize(
    "clause",
    [
        "INSPECTION CERTIFICATE SIGNED BY APPLICANT.",
        "INSPECTION CERTIFICATE ISSUED BY AUTHORISED REPRESENTATIVE OF THE APPLICANT.",
        "CARGO RECEIPT SIGNED AND STAMPED BY THE BUYER.",
        "CERTIFICATE COUNTERSIGNED BY THE AUTHORIZED SIGNATORY OF L/C OPENER.",
        "APPLICANT'S WRITTEN ACCEPTANCE OF THE GOODS.",
    ],
)
def test_documents_only_the_buyer_can_give(clause: str) -> None:
    assert "The buyer controls a document you need" in titles(add_document(clause), "stop")


@pytest.mark.parametrize(
    ("clause", "title"),
    [
        ("THIS CREDIT WILL BECOME OPERATIVE ONLY AFTER WE ISSUE AN AMENDMENT.", "The credit is not in force yet"),
        ("THIS L/C IS NOT OPERATIVE.", "The credit is not in force yet"),
        ("PAYMENT WILL BE EFFECTED AFTER ARRIVAL OF GOODS.", "Payment depends on something after shipment"),
        ("PAYMENT ONLY UPON RECEIPT OF FUNDS FROM APPLICANT.", "Payment depends on something after shipment"),
        ("1/3 ORIGINAL B/L TO BE SENT TO APPLICANT BY COURIER.", "An original bill of lading goes straight to the buyer"),
        ("ONE ORIGINAL BILL OF LADING MUST BE FORWARDED DIRECTLY TO THE APPLICANT.", "An original bill of lading goes straight to the buyer"),
        ("SIGNATURES MUST BE IDENTICAL WITH THE SPECIMEN HELD ON FILE.", "A signature has to match one you cannot see"),
    ],
)  # fmt: skip
def test_traps_in_the_conditions(clause: str, title: str) -> None:
    assert title in titles(add_condition(clause), "stop")


@pytest.mark.parametrize(
    "clause",
    [
        "SHIPMENT DETAILS MUST BE ADVISED BY BENEFICIARY TO APPLICANT BY EMAIL WITHIN 3 DAYS.",
        "ONE SET OF NON-NEGOTIABLE DOCUMENTS TO BE SENT TO APPLICANT BY COURIER.",
        "DISCREPANT DOCUMENTS WILL BE PRESENTED FOR ACCEPTANCE BY APPLICANT AND PAYMENT MADE AFTER APPLICANT WAIVER.",
        "UPON RECEIPT OF COMPLYING DOCUMENTS WE SHALL EFFECT PAYMENT AS INSTRUCTED.",
        "ALL DOCUMENTS MUST CARRY A MANUAL SIGNATURE.",
    ],
)
def test_ordinary_clauses_are_not_traps(clause: str) -> None:
    assert titles(add_condition(clause), "stop") == set()
    assert titles(add_condition(clause), "ask") == set()


def test_the_buyer_has_to_name_the_vessel() -> None:
    text = add_condition("NAME OF VESSEL WILL BE ADVISED LATER BY AN AMENDMENT.")
    assert "Shipment waits for the buyer's instructions" in titles(text, "ask")


def test_trade_term_against_the_documents() -> None:
    assert {"Insurance asked for under the wrong trade term", "Freight terms do not fit"} <= titles(CLEAN.replace("CIF JEBEL", "FOB JEBEL"), "ask")  # fmt: skip
    assert "Freight terms do not fit" in titles(CLEAN.replace("FREIGHT PREPAID", "FREIGHT COLLECT"), "ask")


def test_amounts_that_do_not_add_up() -> None:
    assert "The credit is too small for the goods" in titles(CLEAN.replace("USD125000,00", "USD100000,00"), "stop")
    assert "The credit is larger than the goods described" in titles(CLEAN.replace("USD125000,00", "USD152000,00"), "ask")  # fmt: skip
    assert "The credit is too small for the goods" not in titles(
        CLEAN.replace("USD125000,00", "USD120000,00")
    )  # inside 39A


def test_dates() -> None:
    assert "The credit has expired" in titles(CLEAN, "stop", today=date(2026, 6, 1))
    assert "The last shipment date has passed" in titles(CLEAN, "stop", today=date(2026, 5, 15))
    assert "Shipment is allowed after the credit has expired" in titles(CLEAN.replace(":44C:260510", ":44C:260610"), "stop")  # fmt: skip
    assert "Little time between shipment and expiry" in titles(CLEAN.replace(":44C:260510", ":44C:260527"), "ask")
    assert "Short presentation period" in titles(CLEAN.replace(":48:15", ":48:5"), "ask")
    assert "You plan to ship too late" in titles(CLEAN, "stop", ship_on=date(2026, 5, 20))


def test_only_one_new_expiry_date_is_asked_for() -> None:
    r = intake.review(parse_credit(CLEAN.replace(":44C:260510", ":44C:260527")), TODAY, date(2026, 6, 2))
    asks = " ".join(p.ask or "" for p in r.points)
    assert asks.count("date of expiry") == 1 and "9 June 2026" in asks and "30 June 2026" in asks
    assert not any(d.label.startswith("Last day to present") for d in r.deadlines)


def test_expiry_abroad_and_drafts_on_the_buyer() -> None:
    text = CLEAN.replace(":31D:260530PAKISTAN", ":31D:260530UNITED ARAB EMIRATES")
    assert "The credit expires abroad" in titles(text, "ask")
    assert "Drafts are drawn on the buyer" in titles(CLEAN.replace(":42D:GULF TRADE BANK PJSC", ":42D:GULF HOME LINENS LLC"), "ask")  # fmt: skip


def test_goods_consigned_to_the_buyer() -> None:
    text = CLEAN.replace("MADE OUT TO\nORDER OF GULF TRADE BANK PJSC", "MADE OUT TO\nAPPLICANT")
    assert "The goods are consigned to the buyer" in titles(text, "watch")


def test_quantity_tolerance_follows_the_quantity_not_the_amount() -> None:
    assert "The quantity has to be exact" in titles(CLEAN, "watch")  # 39A is about the amount
    assert "The quantity has to be exact" not in titles(CLEAN.replace("5,000 SETS", "5,000 SETS (+/- 5 PCT)"))


def test_the_letter_speaks_for_the_exporter() -> None:
    text = add_document("INSPECTION CERTIFICATE SIGNED BY APPLICANT.").replace(":48:15", ":48:5")
    letter = intake.amendment_request(intake.review(parse_credit(text), TODAY))
    assert letter.startswith("To: GULF HOME LINENS LLC") and letter.rstrip().endswith("INDUS TEXTILE MILLS (PVT) LTD")
    assert "Field 48: 21 DAYS" in letter and "INSPECTION CERTIFICATE SIGNED BY APPLICANT" in letter
    assert "you cannot" not in letter.lower() and "the buyer" not in letter.lower()


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "credit.txt"
    f.write_text(add_document("INSPECTION CERTIFICATE SIGNED BY APPLICANT."))
    letter = tmp_path / "letter.txt"
    assert main(["check-credit", str(f), "--offline", "--letter", str(letter)]) == 1
    assert "The buyer controls a document you need" in capsys.readouterr().out and letter.exists()
    assert main(["check-credit", str(tmp_path / "none.txt"), "--offline"]) == 2
