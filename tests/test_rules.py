"""One fault at a time in a clean presentation. The right rule must catch it, and no other rule may cry wolf."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from conftest import Presentation, found

from l1check import samples
from l1check.calendars import BankCalendar
from l1check.engine import RULES, examine
from l1check.extraction import heuristic
from l1check.models import Outcome, Status
from l1check.parsing.swift import parse_credit


def test_clean_sample_has_no_findings(clean: Presentation) -> None:
    exam = clean.examine()
    assert found(exam, "discrepancy", "review", "warning") == set()
    assert exam.outcome is Outcome.CLEAN


def test_discrepant_sample_finds_exactly_the_planted_faults() -> None:
    spec = samples.load("discrepant")
    docs = []
    for d in spec["documents"]:
        doc = heuristic.extract([d["bytes"].decode()])
        doc.originals_presented, doc.copies_presented = d["originals"], d["copies"]
        docs.append(doc)
    exam = examine(parse_credit(spec["credit_bytes"].decode()), docs, date.fromisoformat(spec["presentation_date"]))
    assert found(exam) == set(spec["expected"])
    assert found(exam, "review") == set()


D, R, W = "discrepancy", "review", "warning"
# rule, status, where, old text, new text, other rules that are right to speak up too
FAULTS = [
    ("LC-01", R, "credit", ":40E:UCP LATEST VERSION", ":40E:ISP LATEST VERSION", ""),
    ("LC-02", R, "credit", ":32B:USD125000,00\n", "", "IN-04 IN-05 IS-04"),
    ("LC-03", W, "credit", ":42D:GULF TRADE BANK PJSC", ":42D:GULF HOME LINENS LLC", "DR-04"),
    ("LC-04", R, "credit", "+ DOCUMENTS MUST BE ISSUED IN ENGLISH.", "+ VESSEL MUST NOT BE OLDER THAN 15 YEARS.", ""),
    ("PR-01", D, "credit", ":31D:260530PAKISTAN", ":31D:260501PAKISTAN", "PR-02"),
    ("PR-02", D, "credit", ":48:15/", ":48:5/", ""),
    ("PR-03", D, "credit", ":44C:260510", ":44C:260424", ""),
    ("PR-08", D, "invoice", "GTB/LC/26/004417", "GTB/LC/26/004471", ""),
    ("PR-08", D, "packing_list", "L/C No: GTB/LC/26/004417\n", "", ""),
    ("PR-10", R, "draft", "SIGNED  A. RAUF, EXPORT MANAGER", "", ""),
    (
        "PR-10",
        R,
        "invoice",
        "For and on behalf of: INDUS TEXTILE MILLS (PVT) LTD\nSIGNED  A. RAUF, EXPORT MANAGER",
        "",
        "",
    ),
    (
        "PR-11",
        D,
        "certificate_of_origin",
        "KARACHI CHAMBER OF COMMERCE AND INDUSTRY",
        "INDUS TEXTILE MILLS (PVT) LTD",
        "",
    ),
    ("PR-12", R, "invoice", "WE HEREBY CERTIFY THAT THE GOODS ARE OF PAKISTAN ORIGIN.", "", ""),
    ("IN-01", D, "invoice", "COMMERCIAL INVOICE", "PROFORMA INVOICE", ""),
    ("IN-02", D, "invoice", "INDUS TEXTILE MILLS (PVT) LTD", "KOHINOOR FABRICS (PVT) LTD", ""),
    ("IN-03", D, "invoice", "Buyer: GULF HOME LINENS LLC", "Buyer: DESERT RETAIL TRADING LLC", ""),
    ("IN-04", D, "invoice", "Total Amount: USD", "Total Amount: EUR", ""),
    ("IN-05", W, "invoice", "Total Amount: USD 125,000.00", "Total Amount: USD 131,250.01", "DR-03 IS-04"),
    ("IN-07", D, "invoice", "200 THREAD COUNT", "180 THREAD COUNT", ""),
    ("IN-07", R, "invoice", "100 PCT COTTON PERCALE", "100 PCT POLYESTER PERCALE", ""),
    ("IN-08", D, "invoice", "Total Quantity: 5,000 SETS", "Total Quantity: 4,900 SETS", "XD-02"),
    ("IN-09", D, "invoice", "USD 25.00      USD 125,000.00", "USD 25.50      USD 125,000.00", "IN-11"),
    ("IN-10", D, "invoice", "CIF JEBEL ALI INCOTERMS 2020", "FOB KARACHI INCOTERMS 2020", "IS-09"),
    ("IN-10", D, "invoice", "CIF JEBEL ALI INCOTERMS 2020", "CIF JEBEL ALI", ""),
    ("IN-11", W, "invoice", "USD 25.00      USD 125,000.00", "USD 25.00      USD 124,000.00", ""),
    ("DR-02", D, "draft", "ONE HUNDRED TWENTY FIVE THOUSAND", "ONE HUNDRED FIFTEEN THOUSAND", ""),
    ("DR-03", D, "draft", "Amount: USD 125,000.00", "Amount: USD 120,000.00", "DR-02"),
    ("DR-04", D, "draft", "Drawn on: GULF TRADE BANK PJSC", "Drawn on: GULF HOME LINENS LLC", ""),
    ("DR-04", D, "draft", "Drawer: INDUS TEXTILE MILLS (PVT) LTD", "Drawer: KOHINOOR FABRICS (PVT) LTD", ""),
    ("DR-05", D, "draft", "AT SIGHT", "90 DAYS AFTER SIGHT", ""),
    ("TR-01", D, "bill_of_lading", "FREIGHT PREPAID", "FREIGHT PREPAID\nTO BE USED WITH CHARTER PARTIES", ""),
    ("TR-02", D, "bill_of_lading", " AS AGENT FOR THE CARRIER NORTHERN CROWN LINE A/S", "", ""),
    (
        "TR-03",
        D,
        "bill_of_lading",
        "SHIPPED ON BOARD 25 APR 2026",
        "RECEIVED FOR SHIPMENT IN APPARENT GOOD ORDER",
        "PR-02 PR-03 IS-03",
    ),
    (
        "TR-04",
        D,
        "bill_of_lading",
        "Port of Discharge: JEBEL ALI, UNITED ARAB EMIRATES",
        "Port of Discharge: SOHAR, OMAN",
        "XD-10 IS-06",
    ),
    (
        "TR-04",
        D,
        "bill_of_lading",
        "Port of Loading: KARACHI, PAKISTAN",
        "Port of Loading: NHAVA SHEVA, INDIA",
        "XD-10 IS-06",
    ),
    ("TR-06", R, "bill_of_lading", "FREIGHT PREPAID", "FREIGHT PREPAID\nClausing: 3 CARTONS TORN", ""),
    ("TR-07", D, "bill_of_lading", "FREIGHT PREPAID", "FREIGHT PREPAID\nLOADED ON DECK", ""),
    ("TR-09", D, "bill_of_lading", "TO ORDER OF GULF TRADE BANK PJSC", "GULF HOME LINENS LLC", ""),
    ("TR-10", D, "bill_of_lading", "Notify Party: GULF HOME LINENS LLC", "Notify Party: DESERT RETAIL TRADING LLC", ""),
    ("TR-11", D, "bill_of_lading", "FREIGHT PREPAID", "FREIGHT COLLECT", ""),
    ("IS-01", D, "insurance", "MARINE INSURANCE POLICY", "INSURANCE COVER NOTE", ""),
    ("IS-03", D, "insurance", "23 APR 2026", "27 APR 2026", ""),
    ("IS-04", D, "insurance", "USD 137,500.00", "USD 137,499.00", ""),
    ("IS-04", D, "insurance", "USD 137,500.00", "EUR 137,500.00", ""),
    ("IS-05", D, "insurance", "INSTITUTE STRIKES CLAUSES (CARGO)\n", "", ""),
    ("IS-05", D, "insurance", "INSTITUTE CARGO CLAUSES (A)", "INSTITUTE CARGO CLAUSES (C)", ""),
    ("IS-06", D, "insurance", "Port of Discharge: JEBEL ALI", "Port of Discharge: SALALAH", "XD-10"),
    (
        "IS-08",
        D,
        "insurance",
        "Claims Payable at: DUBAI, UNITED ARAB EMIRATES",
        "Claims Payable at: KARACHI, PAKISTAN",
        "",
    ),
    ("XD-01", D, "packing_list", "11,250 KGS", "11,520 KGS", ""),
    ("XD-02", D, "packing_list", "500 CARTONS", "480 CARTONS", ""),
    ("XD-03", D, "insurance", "NORTHERN PEARL", "SOUTHERN STAR", ""),
    ("XD-04", D, "packing_list", "MSKU3054388", "MSKU3054393", ""),
    ("XD-05", D, "packing_list", "Invoice No: ITM-2026-0381", "Invoice No: ITM-2026-0318", ""),
    ("XD-06", D, "certificate_of_origin", "COTTON BED LINEN", "LEATHER FOOTWEAR", ""),
    ("XD-08", D, "certificate_of_origin", "Country of Origin: PAKISTAN", "Country of Origin: BANGLADESH", ""),
]


@pytest.mark.parametrize(
    ("rule_id", "status", "where", "old", "new", "also"), FAULTS, ids=[f"{f[0]}-{i}" for i, f in enumerate(FAULTS)]
)
def test_one_fault(clean: Presentation, rule_id: str, status: str, where: str, old: str, new: str, also: str) -> None:
    exam = clean.edit(where, old, new).examine()
    assert rule_id in found(exam, status)
    assert found(exam, "discrepancy", "review") - {rule_id} <= set(also.split())


def test_every_finding_cites_a_source(clean: Presentation) -> None:
    for f in clean.examine().findings:
        assert f.cites, f.rule_id


def test_rule_ids_are_unique() -> None:
    ids = [r.id for r in RULES]
    assert len(ids) == len(set(ids)) >= 65


# Presentation counts


def test_missing_document(clean: Presentation) -> None:
    del clean.texts["packing_list"]
    assert found(clean.examine()) == {"PR-04"}


def test_missing_draft(clean: Presentation) -> None:
    del clean.texts["draft"]
    assert found(clean.examine()) == {"DR-01"}


def test_no_draft_asked_for(clean: Presentation) -> None:
    del clean.texts["draft"]
    clean.credit = clean.credit.replace(":42C:AT SIGHT FOR 100 PCT OF INVOICE VALUE\n", "").replace(
        ":42D:GULF TRADE BANK PJSC\nDUBAI, UNITED ARAB EMIRATES\n", ""
    )
    assert found(clean.examine(), D, R) == set()


@pytest.mark.parametrize(
    ("name", "counts", "rule_id"),
    [
        ("bill_of_lading", (2, 3), "TR-05"),
        ("invoice", (1, 1), "PR-05"),
        ("invoice", (0, 3), "PR-05"),
        ("packing_list", (1, 1), "PR-05"),
    ],
)
def test_not_enough_pieces(clean: Presentation, name: str, counts: tuple[int, int], rule_id: str) -> None:
    clean.counts[name] = counts
    assert rule_id in found(clean.examine())


def test_unknown_number_of_originals_goes_to_a_person(clean: Presentation) -> None:
    clean.counts["bill_of_lading"] = (None, None)  # type: ignore[assignment]
    exam = clean.examine()
    assert "TR-05" in found(exam, R)
    assert exam.outcome is Outcome.REVIEW


def test_document_nobody_asked_for_is_only_a_caution(clean: Presentation) -> None:
    clean.texts["extra"] = "WEIGHT CERTIFICATE\n\nDate: 25 APR 2026\nGross Weight: 99,999 KGS"
    exam = clean.examine()
    assert found(exam) == set()
    assert "PR-06" in found(exam, W)


# Dates


def test_expiry_on_a_closed_day_moves_to_the_next_banking_day(clean: Presentation) -> None:
    clean.edit("credit", ":31D:260530PAKISTAN", ":31D:260502PAKISTAN")  # a Saturday, presentation is on Monday
    assert "PR-01" not in found(clean.examine())
    clean.calendar = BankCalendar.build(["fri"])  # the bank works on Saturdays
    assert "PR-01" in found(clean.examine())


def test_latest_shipment_date_does_not_move(clean: Presentation) -> None:
    clean.edit("credit", ":44C:260510", ":44C:260424")
    clean.calendar = BankCalendar.build(holidays=[date(2026, 4, 24)])
    assert "PR-03" in found(clean.examine())


def test_default_presentation_period_is_21_days(clean: Presentation) -> None:
    clean.edit("credit", ":48:15/AFTER THE DATE OF SHIPMENT\n", "")
    clean.date = date(2026, 5, 16)  # day 21 is a Saturday
    assert "PR-02" not in found(clean.examine())
    clean.date = date(2026, 5, 18)  # Monday, the next banking day
    assert "PR-02" not in found(clean.examine())
    clean.date = date(2026, 5, 19)
    assert "PR-02" in found(clean.examine())


def test_document_dated_after_presentation(clean: Presentation) -> None:
    clean.edit("beneficiary_certificate", "27 APR 2026", "05 MAY 2026")
    assert found(clean.examine()) == {"PR-07"}


# Amounts


def test_overdrawn_by_draft_and_invoice(clean: Presentation) -> None:
    clean.edit("invoice", "Total Amount: USD 125,000.00", "Total Amount: USD 131,250.01")
    clean.edit("draft", "Amount: USD 125,000.00", "Amount: USD 131,250.01")
    assert "IN-05" in found(clean.examine())


def test_part_draft_is_fine_when_the_credit_says_so(clean: Presentation) -> None:
    clean.edit("credit", "100 PCT OF INVOICE VALUE", "80 PCT OF INVOICE VALUE")
    clean.edit("draft", "Amount: USD 125,000.00", "Amount: USD 100,000.00").edit(
        "draft", "TWENTY FIVE THOUSAND", "THOUSAND"
    )
    exam = clean.examine()
    assert found(exam) == set()
    assert "DR-03" in found(exam, R)


def test_drawing_up_to_the_tolerance_is_allowed(clean: Presentation) -> None:
    clean.edit("invoice", "Total Amount: USD 125,000.00", "Total Amount: USD 131,250.00")
    assert "IN-05" not in found(clean.examine())


def test_earlier_drawings_count_against_the_credit(clean: Presentation) -> None:
    clean.drawn = Decimal("10000")
    assert "IN-05" in found(clean.examine())


def test_short_drawing_when_partial_shipments_are_barred(clean: Presentation) -> None:
    clean.edit("credit", ":39A:5/5\n", "")
    clean.edit("invoice", "125,000.00", "100,000.00").edit("invoice", "5,000 SETS", "4,000 SETS")
    assert found(clean.examine()) & {"IN-06", "IN-08"}


def test_transhipment_is_fine_when_allowed(clean: Presentation) -> None:
    clean.edit("bill_of_lading", "FREIGHT PREPAID", "FREIGHT PREPAID\nWITH TRANSHIPMENT AT COLOMBO")
    assert "TR-08" not in found(clean.examine())


# Safety


def test_unread_value_is_never_a_pass(clean: Presentation) -> None:
    """A value that could not be read must reach a person, whatever the rule would say about it."""
    docs = clean.documents()
    invoice = next(d for d in docs if d.name == "invoice")
    del invoice.fields["total_amount"]
    exam = examine(parse_credit(clean.credit), docs, clean.date)
    assert "IN-05" in found(exam, R)
    assert "IN-05" not in found(exam, "pass")


def test_a_value_missing_from_the_file_goes_to_a_person(clean: Presentation) -> None:
    docs = clean.documents()
    docs[1].fields["total_amount"].verified = False
    exam = examine(parse_credit(clean.credit), docs, clean.date)
    assert exam.outcome is Outcome.REVIEW


def test_a_crashing_rule_goes_to_a_person(clean: Presentation, monkeypatch: pytest.MonkeyPatch) -> None:
    from l1check.rules import base

    r = next(r for r in base.RULES if r.id == "XD-01")

    def boom(_: object) -> list[object]:
        raise ZeroDivisionError

    broken = [r.__class__(**{**r.__dict__, "fn": boom}) if x is r else x for x in base.RULES]
    monkeypatch.setattr(base, "RULES", broken)
    exam = clean.examine()
    assert [f.status for f in exam.findings if f.rule_id == "XD-01"] == [Status.REVIEW]


def test_finding_keys_are_stable_and_follow_the_facts(clean: Presentation) -> None:
    a = {f.key for f in clean.examine().findings}
    assert a == {f.key for f in Presentation().examine().findings}
    b = {f.key for f in clean.edit("packing_list", "11,250 KGS", "11,520 KGS").examine().findings}
    assert a != b


def test_an_empty_presentation_does_not_crash(clean: Presentation) -> None:
    clean.texts.clear()
    exam = clean.examine()
    assert {"PR-04", "DR-01"} <= found(exam)
