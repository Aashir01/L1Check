"""Banks word their refusals freely. This maps the usual wordings to the rules that look for the same thing.

The mapping is a suggestion. A person can change it, and a wording that is not recognised stays unmapped
instead of being forced onto a rule.
"""

from __future__ import annotations

import re

from .casefile import BankReason
from .textmatch import fold

_BL = r"(?:B/?L\b|BILLS? OF LADING|AWB|AIR ?WAY ?BILL|TRANSPORT DOCUMENT|WAYBILL|CMR)"
_INS = r"(?:INSURANCE|POLICY|INSURED|INS\. ?CERT)"
_LACK = r"(?:NOT|NO|MISSING|LACK\w*|WITHOUT|ABSEN\w+|UN|OMIT\w*|FAIL\w*)"

# The first line that fits wins, so the narrow ones come before the broad ones.
_WORDINGS: list[tuple[str, tuple[str, ...]]] = [
    (r"LATE SHIP|SHIP\w* (?:EFFECTED )?(?:LATE|AFTER)|LATEST (?:DATE OF )?SHIPMENT|SHIPPED LATE", ("PR-03",)),
    (r"LATE PRESENT|PRESENT\w* LATE|STALE|PRESENTATION PERIOD|PRESENTED (?:AFTER|LATER|BEYOND)(?!.*EXPIR)", ("PR-02",)),
    (r"(?:CREDIT|L/?C|DC)\b.*\bEXPIR|EXPIRED|AFTER EXPIRY|PAST EXPIRY", ("PR-01",)),
    (r"OVER ?DRAW|EXCEED\w*.*(?:CREDIT|L/?C|DC)\b.*(?:AMOUNT|VALUE)|(?:CREDIT|L/?C) AMOUNT EXCEED|DRAWN IN EXCESS", ("IN-05",)),
    (r"SHORT ?DRAW|UNDER ?DRAW", ("IN-06",)),
    (r"SHORT ?SHIP|OVER ?SHIP|QUANTITY", ("IN-08",)),
    (r"PARTIAL SHIP|PART SHIP", ("TR-13",)),
    (r"TRAN[S]?SHIP", ("TR-08",)),
    (r"ON DECK", ("TR-07",)),
    (r"CHARTER ?PARTY", ("TR-01",)),
    (r"SHORT FORM|BLANK BACK", ("TR-14",)),
    (r"UNCLEAN|CLAUSED|FOUL|DEFECTIVE|DIRTY|TORN|DAMAGED PACK", ("TR-06",)),
    (rf"{_LACK}.*ON ?BOARD|ON ?BOARD.*{_LACK}|ON ?BOARD (?:NOTATION|DATE)|RECEIVED FOR SHIPMENT", ("TR-03",)),
    (rf"{_INS}.*(?:DATED|DATE).*(?:AFTER|LATER)|(?:EFFECTIVE|COVER).*AFTER.*SHIPMENT|{_INS}.*LATER THAN", ("IS-03",)),
    (rf"UNDER ?INSUR|{_INS}.*(?:AMOUNT|VALUE|INSUFFICIENT|CURRENCY|LESS THAN)|(?:AMOUNT|VALUE).*{_INS}", ("IS-04",)),
    (r"RISKS?\b|CLAUSES?\b.*(?:WAR|STRIKE|I\.?C\.?C|CARGO)|(?:WAR|STRIKES?|S\.?R\.?C\.?C)\b.*NOT", ("IS-05",)),
    (r"COVER NOTE", ("IS-01",)),
    (r"CLAIMS? PAYABLE", ("IS-08",)),
    (rf"{_INS}.*(?:ENDORS)|(?:ENDORS)\w*.*{_INS}", ("IS-08",)),
    (rf"{_INS}.*(?:SIGN)", ("IS-02", "PR-10")),
    (rf"{_INS}.*(?:ORIGINAL)", ("IS-07", "PR-05")),
    (rf"{_INS}.*(?:VOYAGE|ROUTE|DESTINATION|PORT|WAREHOUSE)", ("IS-06",)),
    (rf"{_BL}.*(?:SIGN|CAPACITY|CARRIER)|CARRIER.*(?:NAME|IDENTIF|INDICAT|SIGN)", ("TR-02",)),
    (rf"ENDORS\w*.*{_BL}|{_BL}.*ENDORS|{_LACK}.*ENDORSED", ("TR-12",)),
    (r"NOTIFY", ("TR-10",)),
    (r"CONSIGN", ("TR-09",)),
    (r"FREIGHT", ("TR-11",)),
    (rf"FULL SET|{_BL}.*(?:1/3|2/3|3/3)|{_BL}.*ORIGINAL", ("TR-05", "PR-05")),
    (r"PORT OF|LOADING PORT|DISCHARGE PORT|AIRPORT OF|DESTINATION", ("TR-04", "XD-10", "IS-06")),
    (r"DRAFT|BILL OF EXCHANGE|TENOR|DRAWEE", ("DR-01", "DR-02", "DR-03", "DR-04", "DR-05")),
    (rf"(?:L/?C|CREDIT|DC) (?:NO|NUMBER|REF)\w*\b|{_LACK}.*(?:BEAR|QUOT|SHOW)\w*.*(?:L/?C|CREDIT)\b", ("PR-08",)),
    (r"INVOICE (?:NO|NUMBER)\b", ("XD-05",)),
    (r"UNIT PRICE|PRICE", ("IN-09",)),
    (r"INCOTERM|TRADE TERM|PRICE TERM|DELIVERY TERM|\b(?:CIF|FOB|CFR|CPT|CIP|FCA|EXW)\b", ("IN-10",)),
    (r"CURRENCY", ("IN-04",)),
    (r"WEIGHT", ("XD-01",)),
    (r"PACKAGE|CARTONS?|NUMBER OF BALES|PACKING DETAILS", ("XD-02",)),
    (r"VESSEL|VOYAGE", ("XD-03",)),
    (r"CONTAINER|SEAL N", ("XD-04",)),
    (r"MARKS", ("XD-09",)),
    (r"INSPECTION.*(?:RESULT|FAIL|REJECT)", ("XD-11",)),
    (r"COUNTRY OF ORIGIN|ORIGIN OF (?:THE )?GOODS", ("XD-08", "PR-12")),
    (r"DESCRIPTION|GOODS.*(?:DIFFER|NOT AS|CONFLICT|CORRESPOND|INCONSIST)|SPECIFICATION", ("IN-07", "XD-06")),
    (r"APPLICANT|BUYER", ("IN-03", "XD-07")),
    (r"BENEFICIARY'?S? (?:NAME|ADDRESS)|NAME OF (?:THE )?BENEFICIARY", ("IN-02", "XD-07")),
    (r"PRO ?-?FORMA", ("IN-01",)),
    (r"CORRECTION|ALTERATION|AUTHENTICAT", ("PR-09",)),
    (r"DATED (?:AFTER|LATER)|POST ?-?DATED|FUTURE DATE", ("PR-07",)),
    (r"(?:ONLY|INSTEAD OF|LESS|SHORT|FEWER|\d).*(?:ORIGINALS?|COPIES|COPY)\b|(?:ORIGINALS?|COPIES)\b.*(?:NOT|MISSING|INSTEAD|SHORT|LESS)", ("PR-05", "PR-04")),
    (r"NOT (?:PRESENTED|ATTACHED|ENCLOSED|SUBMITTED|RECEIVED|PROVIDED)|MISSING$|ABSENCE OF|\bABSENT\b|\bMISSING\b", ("PR-04",)),
    (rf"{_LACK} ?SIGN|SIGNATURE|SIGNED", ("PR-10", "TR-02", "IS-02")),
    (r"(?:NOT|WRONGLY) ISSUED BY|ISSUER|ISSUED BY", ("PR-11", "IN-02")),
    (r"NOT (?:CERTIF|STAT|SHOW|INDICAT|EVIDENC|MENTION)\w*|CERTIFICATION|STATEMENT", ("PR-12",)),
]  # fmt: skip

_BULLET = re.compile(r"^\s*(?:[-*•+]|\(?\d{1,2}[.):]|\(?[A-Za-z][.)])\s+")


def rules_for(text: str) -> list[str]:
    t = re.sub(r"\s+", " ", fold(text).replace("’", "'")).strip(" .")
    return next((list(rules) for pattern, rules in _WORDINGS if re.search(pattern, t)), [])


def read_reasons(text: str) -> list[BankReason]:
    """One reason to a line, or to a numbered item that runs over several lines."""
    lines = [ln.rstrip() for ln in text.replace("\r", "").split("\n")]
    marked = sum(bool(_BULLET.match(ln)) for ln in lines) >= 2
    items: list[str] = []
    for ln in lines:
        if not ln.strip():
            continue
        if marked and items and not _BULLET.match(ln):
            items[-1] += " " + ln.strip()
        else:
            items.append(_BULLET.sub("", ln).strip())
    return [BankReason(text=t[:500], rules=rules_for(t)) for t in items if t]
