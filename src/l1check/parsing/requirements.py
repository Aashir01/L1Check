"""Reading fields 46A (documents required) and 47A (additional conditions).

What this module understands gets checked by the rules. What it does not understand is kept as text and
handed to a person in the report. It is never dropped.
"""

from __future__ import annotations

import itertools
import re
from decimal import Decimal

from ..fields import DocType
from ..models import Condition, Requirement

_ITEM_START = re.compile(r"^\s*(?:\+\)?|\(?\d{1,2}[.)\]]|\(?[A-Z][.)]|\(?[ivx]{1,4}\)|[-*•])\s*(?=\S)", re.I)

_TYPES: list[tuple[str, DocType]] = [
    (r"CHARTER\s*PARTY\s*(?:BILLS?\s*OF\s*LADING|B/?L)", DocType.CHARTER_PARTY_BL),
    (r"AIR\s*WAY\s*BILLS?|AIRWAY\s*BILLS?|\b[HM]?AWBS?\b|AIR\s*TRANSPORT\s*DOCUMENT|AIR\s*CONSIGNMENT", DocType.AIR_WAYBILL),
    (r"SEA\s*WAY\s*BILLS?|NON[- ]NEGOTIABLE\s*SEA", DocType.SEA_WAYBILL),
    (r"MULTI\s*-?MODAL|COMBINED\s*TRANSPORT|INTERMODAL|TRANSPORT\s*DOCUMENT\s*COVERING\s*AT\s*LEAST", DocType.MULTIMODAL),
    (r"BILLS?\s*(?:\(S\)\s*)?OF\s*LADING|\bB/?LS?\b|\bBILL/S\s*OF\s*LADING|OCEAN\s*BILL", DocType.BILL_OF_LADING),
    (r"\bCMR\b|TRUCK\s*(?:WAY\s*BILL|CONSIGNMENT|RECEIPT)|ROAD\s*(?:WAY\s*BILL|TRANSPORT|CONSIGNMENT)|LORRY", DocType.ROAD_WAYBILL),
    (r"RAIL\s*WAY\s*BILL|RAILWAY\s*(?:BILL|CONSIGNMENT|RECEIPT)|RAIL\s*(?:CONSIGNMENT|TRANSPORT)|\bCIM\b", DocType.RAIL_WAYBILL),
    (r"INSURANCE\s*(?:POLICY|CERTIFICATE|DOCUMENT|DECLARATION)|MARINE\s*(?:CARGO\s*)?(?:INSURANCE|POLICY)|POLICY\s*(?:OR|/)\s*CERTIFICATE", DocType.INSURANCE),
    (r"CERTIFICATE\s*OF\s*ORIGIN|ORIGIN\s*CERTIFICATE|FORM\s*[\"']?A[\"']?\b|\bGSP\b|\bC/O\b|EUR\.?\s?1", DocType.ORIGIN),
    (r"PACKING\s*(?:LIST|NOTE|SLIP|SPECIFICATION)|\bP/L\b", DocType.PACKING_LIST),
    (r"WEIGHT\s*(?:LIST|NOTE|CERTIFICATE|MEMO)|CERTIFICATE\s*OF\s*WEIGHT", DocType.WEIGHT_LIST),
    (r"BENEFICIAR(?:Y|IES)(?:'?S'?|’S)?\s*(?:SIGNED\s*)?(?:CERTIFICATE|DECLARATION|STATEMENT)|CERTIFICATE\s*(?:ISSUED\s*|SIGNED\s*)*(?:BY|FROM)\s*(?:THE\s*)?BENEFICIARY", DocType.BENEFICIARY_CERT),
    (r"INSPECTION\s*(?:CERTIFICATE|REPORT)|CERTIFICATE\s*OF\s*(?:INSPECTION|ANALYSIS|QUALITY|QUANTITY)|(?:ANALYSIS|QUALITY)\s*CERTIFICATE", DocType.INSPECTION),
    (r"COURIER\s*RECEIPT|POST(?:AL)?\s*RECEIPT|CERTIFICATE\s*OF\s*POSTING", DocType.COURIER_RECEIPT),
    (r"\bINVOICES?\b", DocType.INVOICE),
    (r"\bDRAFTS?\b|BILLS?\s*OF\s*EXCHANGE", DocType.DRAFT),
]  # fmt: skip

_MULTIPLES = {
    "DUPLICATE": 2, "TRIPLICATE": 3, "QUADRUPLICATE": 4, "QUINTUPLICATE": 5, "QUINTRIPLICATE": 5, "SEXTUPLICATE": 6,
    "SEPTUPLICATE": 7, "OCTUPLICATE": 8,
}  # fmt: skip
_NUMBER_WORDS = {
    "ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5, "SIX": 6, "SEVEN": 7, "EIGHT": 8, "NINE": 9, "TEN": 10,
}  # fmt: skip
_N = r"(?:\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")"


def _n(text: str) -> int:
    return int(text) if text.isdigit() else _NUMBER_WORDS[text]


def split_items(body: str) -> list[str]:
    """Split on +, 1., A) and similar markers; without markers, on blank lines, else keep whole."""
    lines = body.replace("\r", "").split("\n")
    plus = sum(bool(re.match(r"^\s*\+", ln)) for ln in lines)
    items: list[list[str]] = []
    for line in lines:
        # Once a credit uses "+" for items, numbers inside an item are sub-points.
        starts = re.match(r"^\s*\+\)?\s*(?=\S)", line) if plus else _ITEM_START.match(line)
        if starts:
            items.append([line[starts.end() :].strip()])
        elif not line.strip():
            if not plus and items and items[-1]:
                items.append([])
        elif items:
            items[-1].append(line.strip())
        else:
            items.append([line.strip()])
    return [t for it in items if (t := "\n".join(it).strip())]


def classify(text: str) -> list[DocType]:
    """Document types named in a requirement. The first one named is what the item asks for, plus any
    alternative joined to it with OR or a slash."""
    t = re.sub(r"\s+", " ", text.upper())
    hits: list[tuple[int, int, DocType]] = []
    for pattern, kind in _TYPES:
        for m in re.finditer(pattern, t):
            if not any(m.start() < e and s < m.end() for s, e, _ in hits):
                hits.append((m.start(), m.end(), kind))
    hits.sort()
    if not hits:
        return [DocType.OTHER]
    # "Certificate from the shipping company that the bill of lading ..." asks for a certificate.
    if re.match(r"^(?:[A-Z']+ ){0,4}?(?:CERTIFICATE|DECLARATION|STATEMENT|LETTER|COPY OF (?:FAX|EMAIL|E-MAIL))\b", t):
        cert_at = re.search(r"CERTIFICATE|DECLARATION|STATEMENT|LETTER|COPY", t)
        if cert_at and hits[0][0] > cert_at.end():
            return [DocType.OTHER]
    found = [hits[0][2]]
    for prev, cur in itertools.pairwise(hits):
        between = t[prev[1] : cur[0]]
        if re.fullmatch(r"[\s,)]*(?:OR|/|AND/OR)(?:\s+(?:A|AN|CLEAN|FULL SET(?: OF)?|ORIGINAL))*\s*", between):
            found.append(cur[2])
        else:
            break
    return list(dict.fromkeys(found))


def _counts(t: str) -> tuple[int | None, int | None]:
    originals = copies = None
    if m := re.search(rf"\b({_N})\s*(?:\(\s*\w+\s*\)\s*)?(?:SIGNED\s+)?ORIGINALS?\b", t):
        originals = _n(m[1])
    if m := re.search(rf"\b({_N})\s*(?:\(\s*\w+\s*\)\s*)?(?:NON[- ]NEGOTIABLE\s+|PHOTO\s*)?(?:COPY|COPIES)\b", t):
        copies = _n(m[1])
        # "in 3 copies" means at least one original and the rest copies (art. 17(e)).
        if originals is None and re.search(rf"\bIN\s+{re.escape(m[1])}\b", t):
            originals, copies = 1, copies - 1
    if originals is None and copies is None:
        n = next((v for k, v in _MULTIPLES.items() if re.search(rf"\b{k}\b", t)), None)
        if n is None and (m := re.search(rf"\bIN\s+({_N})\s*(?:\(\s*\w+\s*\)\s*)?[- ]?FOLDS?\b", t)):
            n = _n(m[1])
        if n:
            originals, copies = 1, n - 1
    return originals, copies


_STOP = r"(?=\s*(?:,|;|\.(?:\s|$)|\bAND\s+(?:NOTIFY|MARKED|SHOWING|INDICATING|BLANK|ENDORSED|EVIDENCING)\b|\bNOTIFY|\bMARKED\b|\bSHOWING\b|\bINDICATING\b|\bEVIDENCING\b|\bBLANK\b|\bENDORSED\b|\bFREIGHT\b|\bCERTIFYING\b|\bCOVERING\b|\bDATED\b|\bIN\s+(?:DUPLICATE|TRIPLICATE|\d)|$))"
_RISKS = [
    (r"INSTITUTE\s+CARGO\s+CLAUSES?\s*\(?\s*A\s*\)?|\bI\.?C\.?C\.?\s*\(?\s*A\s*\)?|ALL\s+RISKS", "INSTITUTE CARGO CLAUSES (A)"),
    (r"INSTITUTE\s+CARGO\s+CLAUSES?\s*\(\s*B\s*\)|\bI\.?C\.?C\.?\s*\(\s*B\s*\)", "INSTITUTE CARGO CLAUSES (B)"),
    (r"INSTITUTE\s+CARGO\s+CLAUSES?\s*\(\s*C\s*\)|\bI\.?C\.?C\.?\s*\(\s*C\s*\)", "INSTITUTE CARGO CLAUSES (C)"),
    (r"INSTITUTE\s+CARGO\s+CLAUSES?\s*\(?\s*AIR\s*\)?", "INSTITUTE CARGO CLAUSES (AIR)"),
    (r"WAR\b", "WAR"),
    (r"STRIKES?|\bS\.?R\.?C\.?C\b", "STRIKES"),
    (r"THEFT|PILFERAGE|\bT\.?P\.?N\.?D\b", "THEFT, PILFERAGE"),
    (r"WAREHOUSE\s+TO\s+WAREHOUSE", "WAREHOUSE TO WAREHOUSE"),
]  # fmt: skip


def named_risks(text: str) -> list[str]:
    t = re.sub(r"\s+", " ", text.upper())
    found = []
    for pattern, name in _RISKS:
        if re.search(pattern, t):
            if (
                name.endswith("(A)")
                and re.search(r"CLAUSES?\s*\(?\s*AIR", t)
                and not re.search(r"\(\s*A\s*\)|ALL\s+RISKS", t)
            ):
                continue
            found.append(name)
    return found


def parse_requirement(index: int, text: str) -> Requirement:
    t = re.sub(r"\s+", " ", text.upper())
    kinds = classify(text)
    originals, copies = _counts(t)
    req = Requirement(index=index, text=text, doc_types=kinds, originals=originals, copies=copies)
    req.signed = bool(re.search(r"\bSIGNED\b", t))
    req.full_set = bool(re.search(r"FULL\s+SET|\b[23]/3\b|COMPLETE\s+SET", t))
    if m := re.search(r"\b([123])/3\b", t):
        req.originals = int(m[1])
        req.full_set = m[1] == "3"
    if m := re.search(rf"\b(?:ISSUED|SIGNED|MANUALLY SIGNED)\s+(?:AND\s+SIGNED\s+)?BY\s+(?:THE\s+)?(.+?){_STOP}", t):
        req.issuer = m[1].strip()

    if any(k not in (DocType.INVOICE, DocType.PACKING_LIST, DocType.WEIGHT_LIST, DocType.DRAFT) for k in kinds):
        if m := re.search(
            rf"\b(?:MADE\s+OUT|CONSIGNED|ISSUED)\s+(TO\s+(?:THE\s+)?(?:ORDER\b(?:\s+OF)?)?.*?){_STOP}", t
        ):
            consignee = m[1].strip()
            req.consignee = (
                consignee if re.match(r"TO\s+(THE\s+)?ORDER", consignee) else re.sub(r"^TO\s+", "", consignee)
            )
        elif m := re.search(rf"\b(TO\s+ORDER\b(?:\s+OF\s+.+?)?){_STOP}", t):
            req.consignee = m[1].strip()
        if m := re.search(rf"\bNOTIFY(?:ING)?\s*(?:PARTY\s*)?:?\s*(?:THE\s+)?(.+?){_STOP}", t):
            req.notify = m[1].strip()
        req.blank_endorsed = bool(re.search(r"BLANK\s+ENDORSED|ENDORSED\s+IN\s+BLANK|ENDORSED\s+TO\s+BLANK", t))
        if re.search(r"FREIGHT\W+(?:MARKED\s+)?(?:PRE-?PAID|PAID)", t):
            req.freight = "prepaid"
        elif re.search(r"FREIGHT\W+(?:TO\s+)?(?:COLLECT|PAYABLE\s+AT\s+DESTINATION)", t):
            req.freight = "collect"

    if DocType.INSURANCE in kinds:
        if m := re.search(r"(\d{3})\s*(?:%|PCT|PER\s*CENT|PERCENT)", t):
            req.insurance_percent = Decimal(m[1])
        elif m := re.search(r"(?:PLUS|\+)\s*(\d{1,2})\s*(?:%|PCT|PER\s*CENT|PERCENT)", t):
            req.insurance_percent = Decimal(100 + int(m[1]))
        req.insurance_risks = named_risks(text)
        if m := re.search(rf"CLAIMS?\s+(?:ARE\s+)?(?:TO\s+BE\s+)?PAYABLE\s+(?:AT|IN)\s+(.+?){_STOP}", t):
            req.claims_payable = m[1].strip()

    # Wording the document has to carry.
    for m in re.finditer(
        r"\b(?:CERTIFYING|STATING|SHOWING|INDICATING|EVIDENCING|DECLARING|MENTIONING|CONFIRMING|TO\s+THE\s+EFFECT)\s+(?:THAT\s+)?(.+?)(?=(?:\bAND\s+)?\b(?:CERTIFYING|STATING|SHOWING|INDICATING|EVIDENCING|DECLARING|MENTIONING|CONFIRMING)\b|;|\.\s|\.?$)",
        t,
    ):
        phrase = m[1].strip(" ,.:'\"")
        if phrase and not re.match(r"FREIGHT\b", phrase):
            req.must_state.append(phrase)
    return req


def parse_requirements(body: str) -> list[Requirement]:
    return [parse_requirement(i, item) for i, item in enumerate(split_items(body), start=1)]


_CONDITIONS: list[tuple[str, str]] = [
    ("lc_number_on_docs", r"ALL\s+(?:THE\s+)?(?:REQUIRED\s+)?DOCUMENTS?\b.{0,80}?\b(?:BEAR|SHOW|INDICATE|QUOTE|MENTION|STATE|CARRY|EVIDENCE|MARKED)\w*\b.{0,60}?\b(?:CREDIT|L/?C|DC|D/C)\b"),
    ("lc_number_on_docs", r"(?:CREDIT|L/?C|DC)\s*(?:NO|NUMBER|REF)?\b.{0,60}\b(?:MUST|SHOULD|TO|SHALL)\s+(?:BE\s+|APPEAR\s+)?(?:QUOTED|INDICATED|SHOWN|MENTIONED|STATED|ON)\b.{0,20}\bALL\s+(?:THE\s+)?DOCUMENTS"),
    ("third_party_ok", r"THIRD\s+PART(?:Y|IES)\s+DOCUMENTS?\b.{0,60}\b(?:ACCEPTABLE|ALLOWED|PERMITTED)"),
    ("third_party_not_ok", r"THIRD\s+PART(?:Y|IES)\s+DOCUMENTS?\b.{0,60}\bNOT\s+(?:ACCEPTABLE|ALLOWED|PERMITTED)"),
    ("english", r"DOCUMENTS?\b.{0,60}\b(?:IN\s+(?:THE\s+)?ENGLISH)"),
    ("charter_party_ok", r"CHARTER\s*PARTY\b.{0,60}\b(?:ACCEPTABLE|ALLOWED|PERMITTED)"),
    ("charter_party_not_ok", r"CHARTER\s*PARTY\b.{0,60}\bNOT\s+(?:ACCEPTABLE|ALLOWED|PERMITTED)"),
    ("predate_not_ok", r"(?:DATED|ISSUED)\s+(?:PRIOR|BEFORE|EARLIER)\b.{0,80}\bNOT\s+(?:ACCEPTABLE|ALLOWED|PERMITTED)|(?:SHIPMENT|DOCUMENTS?)\b.{0,60}\b(?:PRIOR\s+TO|BEFORE)\b.{0,60}\b(?:ISSU|OPENING|DATE OF).{0,60}\bNOT\s+(?:ACCEPTABLE|ALLOWED|PERMITTED)"),
    ("stale_ok", r"STALE\b.{0,60}\b(?:ACCEPTABLE|ALLOWED|PERMITTED)"),
    ("short_form_not_ok", r"SHORT\s*FORM\b.{0,60}\bNOT\s+(?:ACCEPTABLE|ALLOWED|PERMITTED)"),
    ("discrepancy_fee", r"DISCREPAN\w+\b.{0,120}\b(?:FEE|CHARGE|DEDUCT|HANDLING)|(?:FEE|CHARGE)\b.{0,100}\bDISCREPAN"),
    ("tolerance", r"(?:\+/-|\+\s*OR\s*-|PLUS\s*(?:/|OR)\s*MINUS|MORE\s+OR\s+LESS)\s*(\d{1,2})\s*(?:%|PCT|PERCENT|PER\s*CENT)|(\d{1,2})\s*(?:%|PCT|PERCENT|PER\s*CENT)\s*(?:\+/-|PLUS\s*(?:/|OR)\s*MINUS|MORE\s+OR\s+LESS)"),
    ("dispatch", r"DOCUMENTS?\b.{0,60}\b(?:BE\s+)?(?:SENT|DISPATCHED|FORWARDED|DESPATCHED|MAILED|COURIERED)\b.{0,80}\b(?:TO|BY|IN)\b"),
    ("reimbursement", r"\b(?:T/?T|TELEGRAPHIC)\s+(?:REIMBURSEMENT|CLAIM)|\bREIMBURSEMENT\b"),
]  # fmt: skip

CONDITION_NOTES = {
    "discrepancy_fee": "The bank deducts a fee if documents are discrepant.",
    "dispatch": "An instruction about sending documents, not something the documents have to show.",
    "reimbursement": "An instruction between banks.",
    "third_party_ok": "Documents from third parties are accepted.",
    "charter_party_ok": "A charter party bill of lading is accepted.",
    "stale_ok": "Late presentation after shipment is accepted, up to the expiry date.",
    "english": "Documents must be in English.",
}


def parse_conditions(body: str) -> list[Condition]:
    out = []
    for i, item in enumerate(split_items(body), start=1):
        t = re.sub(r"\s+", " ", item.upper())
        cond = Condition(index=i, text=item)
        for kind, pattern in _CONDITIONS:
            m = re.search(pattern, t)
            if not m:
                continue
            negative = re.search(r"\b(?:NOT|UN)\s*-?(?:ACCEPTABLE|ALLOWED|PERMITTED)", t)
            if kind.endswith("_ok") and not kind.endswith("_not_ok") and negative:
                continue
            cond.kind = kind
            cond.value = next((g for g in m.groups() if g), None)
            break
        out.append(cond)
    return out
