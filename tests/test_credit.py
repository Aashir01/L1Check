from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from l1check import samples
from l1check.fields import DocType
from l1check.parsing.requirements import parse_conditions, parse_requirements
from l1check.parsing.swift import (
    CreditParseError,
    looks_like_amendment,
    looks_like_credit,
    merge,
    parse_credit,
    parse_tags,
)

CREDIT = samples.load("clean")["credit_bytes"].decode()


def test_header_fields() -> None:
    lc = parse_credit(CREDIT)
    assert (lc.number, lc.currency, lc.amount) == ("GTB/LC/26/004417", "USD", Decimal(125000))
    assert (lc.tolerance_plus, lc.tolerance_minus) == (5, 5)
    assert (lc.expiry_date, lc.latest_shipment, lc.presentation_days) == (date(2026, 5, 30), date(2026, 5, 10), 15)
    assert (lc.partial_shipment, lc.transhipment) == ("not_allowed", "allowed")
    assert lc.applicant.startswith("GULF HOME LINENS LLC")
    assert lc.beneficiary.startswith("INDUS TEXTILE MILLS")  # the account number line is not part of the name
    assert lc.max_amount == Decimal("131250")


def test_printed_layout() -> None:
    text = """
40A: Form of Documentary Credit
     IRREVOCABLE
20 : Documentary Credit Number
     LC-778
31D: Date and Place of Expiry
     261130 KARACHI
32B: Currency Code, Amount
     USD 48000,00
50 : Applicant
     NORDIC RUGS AB
59 : Beneficiary
     LAHORE CARPETS LTD
46A: Documents Required
     1. SIGNED COMMERCIAL INVOICE IN 2 ORIGINALS
     2. PACKING LIST
"""
    lc = parse_credit(text)
    assert (lc.number, lc.amount, lc.expiry_date) == ("LC-778", Decimal(48000), date(2026, 11, 30))
    assert lc.applicant.startswith("NORDIC RUGS AB")
    assert len(lc.requirements) == 2


def test_not_a_credit() -> None:
    with pytest.raises(CreditParseError):
        parse_credit("Dear Sir, please find attached our offer.")
    assert looks_like_credit(CREDIT)
    assert not looks_like_credit("COMMERCIAL INVOICE")


def _req(text: str):  # type: ignore[no-untyped-def]
    [r] = parse_requirements(text)
    return r


@pytest.mark.parametrize(
    ("text", "kind", "originals", "copies"),
    [
        ("+ SIGNED COMMERCIAL INVOICE IN TRIPLICATE", DocType.INVOICE, 1, 2),
        ("+ COMMERCIAL INVOICE IN 3 ORIGINALS AND 2 COPIES", DocType.INVOICE, 3, 2),
        ("+ PACKING LIST IN 4 FOLD", DocType.PACKING_LIST, 1, 3),
        ("+ FULL SET OF CLEAN ON BOARD BILLS OF LADING MADE OUT TO ORDER", DocType.BILL_OF_LADING, None, None),
        ("+ AIR WAYBILL CONSIGNED TO THE ISSUING BANK", DocType.AIR_WAYBILL, None, None),
        ("+ CERTIFICATE OF ORIGIN FORM A", DocType.ORIGIN, None, None),
    ],
)
def test_requirements(text: str, kind: DocType, originals: int | None, copies: int | None) -> None:
    r = _req(text)
    assert r.doc_types[0] is kind
    if originals is not None:
        assert (r.originals, r.copies) == (originals, copies)


def test_conditions() -> None:
    kinds = [
        c.kind for c in parse_conditions("+ THIRD PARTY DOCUMENTS ACCEPTABLE.\n+ THE VESSEL MUST FLY A GREEN FLAG.")
    ]
    assert kinds[1] == "unrecognised"
    assert kinds[0] != "unrecognised"


AMENDMENT = """{1:F01X}{2:I707X}{4:
:20:GTB/LC/26/004417
:21:NONREF
:26E:1
:30:260405
:31E:260615PAKISTAN
:32B:USD25000,00
:44C:260525
:46B:/ADD/+ INSPECTION CERTIFICATE ISSUED BY SGS.
-}"""


def test_amendment() -> None:
    assert looks_like_amendment(AMENDMENT)
    lc = merge(parse_tags(CREDIT), [AMENDMENT])
    assert lc.amount == Decimal(150000)
    assert (lc.expiry_date, lc.latest_shipment) == (date(2026, 6, 15), date(2026, 5, 25))
    assert len(lc.requirements) == 7
    assert lc.requirements[-1].doc_types[0] is DocType.INSPECTION
    assert lc.amendments


def test_amendment_for_another_credit_is_refused_or_flagged() -> None:
    other = AMENDMENT.replace("GTB/LC/26/004417", "XXX/1")
    try:
        lc = merge(parse_tags(CREDIT), [other])
    except CreditParseError:
        return
    assert any("XXX/1" in w for w in lc.warnings)


def test_nothing_in_an_amendment_is_lost_in_silence() -> None:
    odd = ":20:GTB/LC/26/004417\n:26E:2\n:30:260406\n:34B:USD999,\n:79:PLEASE ALSO CHANGE THE COLOUR TO BLUE\n:99Z:SOMETHING NEW"
    warnings = " ".join(merge(parse_tags(CREDIT), [odd]).warnings)
    for part in ("34B", "COLOUR TO BLUE", "SOMETHING NEW"):
        assert part in warnings


def test_amendment_can_replace_and_delete_text() -> None:
    change = (
        ":20:GTB/LC/26/004417\n:26E:1\n:33B:USD5000,\n:45B:/REPALL/COTTON TOWELS\n"
        ":46B:/DELETE/+ PACKING LIST IN 3 COPIES.\n:47B:/DELETE/+ NO SUCH CLAUSE"
    )
    lc = merge(parse_tags(CREDIT), [change])
    assert (lc.goods, lc.amount) == ("COTTON TOWELS", Decimal(120000))
    assert DocType.PACKING_LIST not in [r.doc_types[0] for r in lc.requirements]
    assert any("NO SUCH CLAUSE" in w for w in lc.warnings)
