"""Take the names out of a presentation without changing what is wrong with it.

Every name gets an invented one, word by word, and the same word always gets the same replacement. A name
misspelt on one document stays misspelt, a transposed credit number stays transposed, and a container number
with a bad check digit keeps a bad one. So the examination comes out the same, and the tool checks that.

The output is always new text, never an edited PDF, because a PDF can hold what it does not show.
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from rapidfuzz.distance import OSA

from .calendars import BankCalendar
from .casefile import BankAnswer, BankReason, CaseDocument, CaseFile
from .engine import examine
from .extraction import heuristic
from .fields import DOC_LABELS, FIELDS
from .models import DocumentData, Examination, FieldValue, LineItem, Status
from .parsing.swift import TAG_NAMES, merge, parse_tags
from .parsing.values import CURRENCIES, MONTHS, parse_date
from .rules.cross import container_check_digit
from .textmatch import _ABBREVIATIONS, _COUNTRY_LOOKUP, compact, fold, is_typo, party_name

# --- words that name nobody --------------------------------------------------------------------------

_LEGAL = """LTD LIMITED LLC LLP PLC INC INCORPORATED CORP CORPORATION CO COMPANY PVT PRIVATE PTE PTY GMBH AG KG BV NV SA SPA SRL SARL SAS AS
A/S PJSC PSC PSJC FZE FZC FZCO FZ-LLC DMCC WLL SAL SAOG EST OY AB SDN BHD JSC OJSC CJSC KK PT TBK LDA LTDA CV SL HOLDING HOLDINGS GROUP SONS
BROTHERS BROS PARTNERS"""
_INSTITUTIONS = """BANK BANKS BANKING CHAMBER CHAMBERS COMMERCE INDUSTRY INDUSTRIES TRADE TRADING TRADERS INSURANCE ASSURANCE REINSURANCE GENERAL
SHIPPING LINE LINES AIRLINE AIRLINES AIRWAYS AVIATION CONTAINER LOGISTICS FREIGHT FORWARDERS FORWARDING FORWARDER CARGO AGENCY AGENCIES AGENT AGENTS
EXPORT EXPORTS EXPORTER EXPORTERS IMPORT IMPORTS IMPORTER IMPORTERS INTERNATIONAL ENTERPRISE ENTERPRISES COMMERCIAL TRANSPORT SERVICES SERVICE
SURVEY SURVEYORS SURVEYOR INSPECTION MINISTRY DEPARTMENT AUTHORITY CUSTOMS GOVERNMENT ASSOCIATION FEDERATION BRANCH OFFICE HEAD MAIN CENTRAL NATIONAL
STATE FACTORY WORKS PLANT"""
_PLACES = """STREET ST ROAD RD AVENUE AVE LANE FLOOR BUILDING BLDG HOUSE TOWER TOWERS PLAZA CENTRE CENTER BLOCK SECTOR PHASE AREA ESTATE INDUSTRIAL ZONE
FREE PLOT UNIT SUITE ROOM SHOP WAREHOUSE GODOWN BOX PO POB P.O PORT AIRPORT CITY DISTRICT PROVINCE NEAR OPPOSITE BEHIND NORTH SOUTH EAST WEST
NEW OLD POSTAL CODE ZIP TEL FAX PHONE MOBILE EMAIL WEB WWW HTTP HTTPS SWIFT BIC IBAN ACCOUNT NTN STRN VAT TRN"""
_ROLES = """MANAGER DIRECTOR OFFICER PRESIDENT SECRETARY EXECUTIVE PARTNER PROPRIETOR OWNER CHIEF ASSISTANT DEPUTY SENIOR MASTER CAPTAIN CAPT CARRIER
CARRIERS AUTHORISED AUTHORIZED SIGNATORY SIGNATORIES SIGNATURE SIGNED SGD SIGN STAMP STAMPED SEAL NAME TITLE DESIGNATION ATTORNEY REPRESENTATIVE MR MRS MS
MESSRS M/S DR ENGR FINANCE ACCOUNTS OPERATIONS SALES MARKETING DOCUMENTATION UNDERWRITER INSURER INSURERS ASSURED CHARTERER"""
_PROSE = """THE OF AND OR TO IN ON AT BY FOR FROM WITH WITHOUT AS IS ARE BE BEEN WAS WERE HAS HAVE THAT THIS THESE THOSE WE OUR US YOU YOUR IT ITS NOT NO ANY ALL
EACH PER VIA UNDER OVER ABOVE BELOW BETWEEN AFTER BEFORE WITHIN MUST SHALL MAY WILL SHOULD ONLY ALSO BOTH WHICH WHOSE WHERE WHEN IF BUT THAN THEN THERE HEREBY
HERETO SAID SAME SUCH ORDER ORDERS PAY PAID PAYABLE PAYMENT PAYMENTS PREPAID COLLECT CHARGES CHARGE FEE FEES AMOUNT AMOUNTS VALUE VALUES SUM TOTAL PRICE CREDIT
CREDITS LETTER DOCUMENTARY IRREVOCABLE REVOCABLE TRANSFERABLE CONFIRMED CONFIRM MAY ADD ISSUING OPENING ADVISING NEGOTIATING NEGOTIATION NOMINATED REIMBURSING REIMBURSE
CONFIRMING COLLECTING REMITTING PRESENTING DRAWEE DRAWER DRAWN DRAWING DRAFT DRAFTS SIGHT DAYS DAY DATE DATED DATES LATEST VERSION UCP URR INCOTERMS SHIPMENT SHIPMENTS
SHIPPED SHIP BOARD CLEAN OCEAN ORIGINAL ORIGINALS COPY COPIES SET SETS FULL DUPLICATE TRIPLICATE QUADRUPLICATE FOLD CERTIFY CERTIFYING CERTIFIED CERTIFICATE CERTIFICATES
CERTIFICATION STATING STATE SHOWING SHOW INDICATING INDICATE EVIDENCING MARKED MADE OUT NOTIFY NOTIFYING ENDORSED ENDORSEMENT BLANK COVER COVERING COVERED CLAUSES CLAUSE
INSTITUTE WAR STRIKES RISKS RISK MARINE CLAIMS CLAIM POLICY ISSUED ISSUE RECEIVED RECEIPT PRESENTED PRESENTATION PRESENT DOCUMENT DOCUMENTS REQUIRED REQUIRE ACCEPTABLE
ACCEPTED ACCEPT ALLOWED PERMITTED PROHIBITED PARTIAL TRANSHIPMENT THIRD PARTY PARTIES CREDIT NUMBER NUMBERS NO NOS NUM REF REFERENCE BEAR QUOTE QUOTED ENGLISH LANGUAGE
DISCREPANT DISCREPANCY DISCREPANCIES DEDUCTED DEDUCT OUTSIDE ACCOUNT BENEFICIARY BENEFICIARIES BENEFICIARY'S APPLICANT APPLICANT'S COMPLYING SENT SEND COURIER NEGOTIABLE NON
NON-NEGOTIABLE VOYAGE VESSEL VESSELS MV M/V MT V VOY FLIGHT GOODS MERCHANDISE COMMODITY DESCRIBED DESCRIPTION ORIGINATE ORIGINATED ORIGIN PRODUCT PRODUCTS MANUFACTURED
PRODUCED QUANTITY WEIGHT GROSS NET TARE KGS KG MTS LBS PCS PIECES CARTONS CARTON BALES BAGS DRUMS ROLLS PACKAGES PACKAGE PACKED PACKING PALLETS PAIRS DOZEN YARDS METERS
METRES CONTAINERS SEALS STC CONTAIN SAY FIRST SECOND EXCHANGE UNPAID TENOR BEING BILL BILLS LADING WAYBILL AIRWAY INVOICE INVOICES INVOICED LIST LISTS PROFORMA CONTRACT
PURCHASE INDENT DEAR SIRS SIR TRUE CORRECT HEREIN GIVEN BEHALF ACCORDANCE ACCORDING CONTRARY RECEIVING CONFIRMATION SUBJECT TERMS CONDITIONS CONDITION INSTRUCTIONS
UPON FOUR FIVE SIX SEVEN EIGHT NINE TEN HUNDRED THOUSAND MILLION DOLLARS DOLLAR EUROS CENTS DIRHAMS FILS POUNDS PENCE YEN RUPEES RIYALS ZERO ONE TWO THREE ELEVEN TWELVE
THIRTEEN FOURTEEN FIFTEEN SIXTEEN SEVENTEEN EIGHTEEN NINETEEN TWENTY THIRTY FORTY FIFTY SIXTY SEVENTY EIGHTY NINETY LAC LAKH CRORE HAND CARRY BASIS COST OTHER PURPOSE
PURPOSES CERTIFIES DECLARE DECLARATION STATEMENT ATTACHED ENCLOSED CONTENTS CONTENT SHEET PAGE CONTINUED REMARKS REMARK FACE BACK SIDE SHORT FORM ORDINARY PRIME FIRST-CLASS
MAIL AIRMAIL DHL FEDEX REGISTERED ONE-THIRD THROUGH THRU EXCEPT INCLUDING INCLUDED PLUS MINUS MORE LESS ABOUT APPROXIMATELY APPROX EXCEED EXCEEDING EQUIVALENT INTO
LATE EXPIRED EXPIRY OVERDRAWN DIFFERS DIFFERENT DIFFER INSTEAD MISSING AGAINST ITEM ITEMS CHECKED"""


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)?", fold(text))


_KEEP: frozenset[str] = frozenset(
    w
    for block in (
        _LEGAL, _INSTITUTIONS, _PLACES, _ROLES, _PROSE, " ".join(_ABBREVIATIONS), " ".join(_ABBREVIATIONS.values()), " ".join(MONTHS), " ".join(CURRENCIES),
        " ".join(_COUNTRY_LOOKUP), " ".join(lab for f in FIELDS for lab in (f.label, *f.labels)), " ".join(DOC_LABELS.values()), " ".join(TAG_NAMES.values()),
    )
    for w in _words(block)
)  # fmt: skip

# A word before one of these is probably part of a company's name.
_ORG_END = (
    r"(?:LTD|LIMITED|L\.?L\.?C|INC|CORP(?:ORATION)?|GMBH|PJSC|PLC|S\.?P\.?A|B\.?V|A/S|SARL|FZE|FZCO|W\.?L\.?L|PVT|PTE|COMPANY|BANK|INSURANCE|ASSURANCE"
    r"|AIRLINES|AIRWAYS|SHIPPING|LOGISTICS|AGENC(?:Y|IES)|TRADERS|TRADING|ENTERPRISES?|INDUSTRIES|FORWARDERS|SURVEYORS)"
)
_ORG = re.compile(rf"((?:[^\W\d_][^\W_'&.-]*[\s&.'()-]+){{1,6}}?)\(?{_ORG_END}\b")
_SIGNING = re.compile(r"(?i)^\W*(?:signed|sgd|signature|name|by|authori[sz]ed\s+signat\w+)\b[\s:.]*(.+)$")
_PERSON = re.compile(r"\b(?:MR|MRS|MS|MISS|CAPT|CAPTAIN|DR|ENGR)\b\.?\s+((?:[^\W\d_]+\.?\s*){1,4})")
_PARTY_TAGS = [
    "50",
    "50B",
    "59",
    "51A",
    "51D",
    "52A",
    "52D",
    "53A",
    "53D",
    "57A",
    "57D",
    "58A",
    "58D",
    "42A",
    "42D",
    "41A",
    "41D",
]
_BIC = re.compile(r"\b([A-Z]{4})([A-Z]{2})([A-Z0-9]{2})([A-Z0-9]{3})?\b")
_EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
_URL = r"(?:https?://|www\.)[^\s,;]+"
_PHONE = r"(?:(?<=TEL)|(?<=FAX)|(?<=PHONE)|(?<=MOBILE)|(?<=MOB)|(?<=CELL)|(?<=NO))[\s:.]*\+?\(?\d[\d\s()./-]{6,}\d|\+\d[\d\s()./-]{7,}\d"
_IBAN = r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b"
_CONTAINER = r"\b[A-Z]{3}[UJZ][\s-]?\d{6}[\s-]?\d\b"
_LONG_REF = r"(?<![A-Z0-9])(?=[A-Z0-9/-]*[A-Z])(?:[A-Z0-9]+[/-])+[A-Z0-9]+(?![A-Z0-9])"
_POBOX = r"(?<=BOX)[\s:.]*(?:NO\.?\s*)?\d+"


# Inside a name: legal forms stay, an initial like the A in "A. Rauf" goes, and so does any other word or number.
_IN_NAME = re.compile(
    r"(?P<form>\b(?:L\.L\.C|W\.L\.L|S\.P\.A|S\.A\.R\.L|P\.J\.S\.C|B\.V|N\.V|S\.A|A/S|M/S|M/V|P\.\s?O(?=\.?\s*BOX)|V\.?(?=\s*\d))\b)"
    r"|(?P<initial>\b[^\W\d_](?=\.))|\d+|[^\W\d_]+(?:['’][^\W\d_]+)?",
    re.I,
)


@dataclass
class LeftOver:
    """A word in the output nobody has vouched for."""

    word: str
    files: list[str]


@dataclass
class Redacted:
    files: dict[str, str]
    case: CaseFile
    replaced: list[tuple[str, str]]
    leaks: list[str]
    look_at: list[LeftOver]
    differences: list[str]
    before: Examination
    after: Examination

    def case_json(self) -> str:
        return self.case.model_dump_json(indent=2, exclude_defaults=True) + "\n"


@dataclass
class Document:
    data: DocumentData
    pages: list[str]
    """The text of each page. Empty when the values came from a scan."""
    checked: bool = False
    """A person went over the values, so they can stand as the truth when reading is measured."""


@dataclass
class Presentation:
    tags: dict[str, str]
    amendments: list[str]
    documents: list[Document]
    presentation_date: date
    calendar: BankCalendar = field(default_factory=BankCalendar)
    weekend: list[str] = field(default_factory=lambda: ["sat", "sun"])
    holidays: list[date] = field(default_factory=list)
    drawn_to_date: Decimal = Decimal(0)
    answer: BankAnswer | None = None


class _Names:
    """Decides what each word, number and reference turns into."""

    def __init__(self, rng: random.Random, taken: set[str]):
        self.rng = rng
        self.taken = taken  # words of the case itself, which an invented word must not repeat
        self.words: dict[str, str] = {}
        self.refs: dict[str, str] = {}
        self.numbers: dict[str, str] = {}
        self.letters: dict[str, str] = {}
        self._made: list[str] = []
        self._families: list[tuple[str, dict[str, str]]] = []

    def _invent(self) -> str:
        r = self.rng
        while True:
            w = "".join(r.choice("BDFGKLMNPRSTVZ") + r.choice("AEIOU") for _ in range(3)) + r.choice("KLMNRSX")
            if w not in self.taken and w not in _KEEP and all(OSA.distance(w, m) > 3 for m in self._made):
                self._made.append(w)
                return w

    def word(self, w: str) -> str:
        w = fold(w)
        if w in self.words:
            return self.words[w]
        near = next((k for k in self.words if is_typo(w, k) and self.words[k] in self._made), None)
        if near is None:
            new = self._invent()
        elif w in (near + "S", near + "ES"):
            new = self.words[near] + "S"
        elif near in (w + "S", w + "ES"):
            # The plural came first. Its stand-in without the last letter reads as the singular.
            new = self.words[near] + "S"
            self.words[near], new = new, self.words[near]
            self._made.append(self.words[near])
        else:
            new = self._misspell(self.words[near])
        self.words[w] = new
        return new

    def _misspell(self, w: str) -> str:
        while True:
            i = self.rng.randrange(1, len(w) - 1)
            slip = w[:i] + self.rng.choice("AEIOUBDKLMNRST") + w[i + 1 :]
            if slip != w and slip not in self.words.values() and slip not in self.taken:
                return slip

    def initial(self, letter: str) -> str:
        if letter not in self.letters:
            self.letters[letter] = self.rng.choice([c for c in "BCDFGHJKLMNPRSTVWZ" if c != letter])
        return self.letters[letter]

    def initials(self, w: str, name: list[str]) -> None:
        self.words.setdefault(w, "".join(self.word(x)[0] if x not in _KEEP else x[0] for x in name))

    def number(self, n: str) -> str:
        if n not in self.numbers:
            self.numbers[n] = "".join(str(self.rng.randrange(1 if i == 0 else 0, 10)) for i in range(len(n)))
        return self.numbers[n]

    def ref(self, text: str) -> str:
        """Swap letters for letters and digits for digits. Near-identical references share one swap, so a
        slip between two of them survives."""
        key = compact(text)
        swap = next((s for k, s in self._families if abs(len(k) - len(key)) <= 1 and OSA.distance(k, key) <= 2), None)
        if swap is None:
            digits, letters = list("0123456789"), list("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            swap = {**self._derange(digits), **self._derange(letters)}
            self._families.append((key, swap))
        new = "".join(swap.get(ch, ch) for ch in fold(text))
        if m := re.fullmatch(r"([A-Z]{3}[UJZ])([\s-]?)(\d{6})([\s-]?)(\d)", fold(text)):
            prefix = new[:3] + m[1][3]
            serial = "".join(swap[ch] for ch in m[3])
            off = (int(m[5]) - container_check_digit(m[1], m[3])) % 10
            new = f"{prefix}{m[2]}{serial}{m[4]}{(container_check_digit(prefix, serial) + off) % 10}"
        self.refs[key] = new
        return new

    def _derange(self, items: list[str]) -> dict[str, str]:
        while True:
            mixed = self.rng.sample(items, len(items))
            if all(a != b for a, b in zip(items, mixed, strict=True)):
                return dict(zip(items, mixed, strict=True))


def _like(original: str, new: str) -> str:
    if original.isupper() or not original.isalpha():
        return new
    return new.capitalize() if original[:1].isupper() else new.lower()


def _flexible(text: str) -> str:
    """A pattern for this text with any spacing. Accents may be missing on another document."""
    forms = {text, "".join(c for c in fold(text))}
    return "|".join(r"\s+".join(re.escape(w) for w in f.split()) for f in sorted(forms, key=len, reverse=True))


class _Redactor:
    def __init__(self, p: Presentation, also: list[str], keep: list[str], rng: random.Random):
        self.p = p
        self.keep = _KEEP | {w for k in keep for w in _words(k)}
        self.goods = set(_words(p.tags.get("45A", ""))) | {
            w for a in p.amendments for w in _words(parse_tags(a).get("45B", ""))
        }
        ports = " ".join(p.tags.get(t, "") for t in ("44A", "44B", "44E", "44F"))
        for d in p.documents:
            ports += " " + " ".join(
                d.data.get(n) or ""
                for n in ("port_of_loading", "port_of_discharge", "place_of_receipt", "final_destination")
            )
        self.places = set(_words(ports))
        everything = "\n".join(
            [*p.tags.values(), *p.amendments, *(t for d in p.documents for t in [*d.pages, d.data.all_text])]
        )
        self.names = _Names(rng, set(_words(everything)))
        self.phrases: dict[str, None] = {}
        self.strong: dict[str, None] = {}
        self.references: dict[str, None] = {}
        self.parties: list[str] = []
        self.also = also
        self._collect(everything)
        self._compile()

    # --- finding what identifies somebody ---

    def _name(self, text: str, own: bool = True) -> None:
        """Note a name or an address line, whole and word by word."""
        text = " ".join(text.split()).strip(" ,;:")
        words = [w for w in _words(text) if w not in self.keep]
        if not words and not re.search(r"\d", text):
            return
        if len(text) > 1:
            self.phrases.setdefault(text, None)
        for w in words:
            # Short words, words the goods are described with and names of ports mean something else elsewhere.
            if len(w) >= 3 and w not in self.goods and w not in self.places:
                self.strong.setdefault(w, None)
        if own:
            self.parties.append(text)

    def _block(self, text: str) -> None:
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        lines = [re.sub(r"(?i)^(?:to\s+(?:the\s+)?)?order\s+of\s+|^to\s+order$|^to\s+", "", ln) for ln in lines]
        for n, ln in enumerate(lines):
            self._name(ln, own=n == 0)

    def _ref(self, text: str | None) -> None:
        for part in re.split(r"[\n,;]|\s{2,}", text or ""):
            if 5 <= len(compact(part)) <= 40 and re.search(r"\d", part) and not parse_date(part):
                self.references.setdefault(part.strip(), None)

    def _collect(self, everything: str) -> None:
        tag_sets = [self.p.tags, *(parse_tags(a) for a in self.p.amendments)]
        for tags in tag_sets:
            for t in ("20", "21"):
                self._ref(tags.get(t))
            for t in _PARTY_TAGS:
                body = re.sub(r"(?s)\bBY\s+(?:NEGOTIATION|PAYMENT|ACCEPTANCE|DEF|MIXED).*$", "", tags.get(t, ""))
                if t.startswith("41") and re.match(r"\s*ANY\b", body):
                    continue
                for ln in body.split("\n"):
                    if t[-1] == "A" and (m := _BIC.fullmatch(ln.strip())):
                        self.references.setdefault(m.group(), None)
                    elif re.match(r"^/", ln.strip()):
                        self.references.setdefault(ln.strip(" /"), None)
                    else:
                        self._block(ln) if ln is not body.split("\n")[0] else self._name(ln)
        for d in self.p.documents:
            for name, fv in d.data.fields.items():
                kind = next((f.kind for f in FIELDS if f.name == name), "text")
                if kind == "party" or name in ("carrier", "signatory"):
                    self._block(fv.value)
                elif name == "vessel":
                    self._name(fv.value)
                elif name in ("number", "lc_number", "invoice_number"):
                    self._ref(fv.value)
            for ln in "\n".join(d.pages).split("\n"):
                for cell in re.split(r"\s{3,}", ln):
                    if (m := _SIGNING.match(cell)) and len(m[1]) < 90:
                        self._name(m[1], own=False)
        for a in self.also:
            self._name(a)
            for w in _words(a):
                self.strong.setdefault(w, None)
        for ln in fold(everything).split("\n"):
            for cell in re.split(r"\s{3,}|[:;]", ln):
                for m in _ORG.finditer(cell):
                    # "SENT TO HABIB METRO BANK": the name starts after the last everyday word.
                    lead = m[1].split()
                    at = max((i + 1 for i, w in enumerate(lead) if not (set(_words(w)) - _LINK)), default=0)
                    if name := " ".join(lead[at:]):
                        self._name(f"{name} {m.group()[len(m[1]) :]}", own=False)
                for m in _PERSON.finditer(cell):
                    self._name(m[1], own=False)
        for pattern in (_CONTAINER, _IBAN, _LONG_REF):
            for m in re.finditer(pattern, fold(everything)):
                r = m.group()
                if (
                    sum(c.isdigit() for c in r) >= 4
                    and len(compact(r)) >= 8
                    and not parse_date(r)
                    and not re.match(r"INCOTERMS|UCP|ISBP", r)
                ):
                    self.references.setdefault(r, None)
        # GULF HOME LINENS is GHL on the shipping marks.
        for party in self.parties:
            words = [w for w in _words(party_name(party)) if w not in _words(_LEGAL)]
            short = "".join(w[0] for w in words)
            if len(short) >= 3 and short not in self.keep and re.search(rf"\b{short}\b", fold(everything)):
                self.names.initials(short, words)
                self.strong.setdefault(short, None)

    # --- replacing it ---

    def _compile(self) -> None:
        for w in self.strong:  # the credit's own spelling comes first, so slips are measured from it
            self.names.word(w)
        parts = [f"(?P<email>{_EMAIL})", f"(?P<url>{_URL})", f"(?P<phone>{_PHONE})", f"(?P<pobox>{_POBOX})"]
        if self.references:
            refs = "|".join(_flexible(r) for r in sorted(self.references, key=len, reverse=True))
            parts.append(rf"(?P<ref>(?<![^\W_])(?:{refs})(?![^\W_]))")
        if self.phrases:
            names = "|".join(_flexible(x) for x in sorted(self.phrases, key=len, reverse=True))
            parts.append(rf"(?P<phrase>(?<![^\W_])(?:{names})(?![^\W_]))")
        if self.strong:
            words = "|".join(_flexible(w) for w in sorted(self.strong, key=len, reverse=True))
            parts.append(rf"(?P<word>(?<![^\W\d_])(?:{words})(?![^\W\d_]))")
        self.pattern = re.compile("|".join(parts), re.I)

    def _swap(self, m: re.Match[str]) -> str:
        t = m.group()
        match m.lastgroup:
            case "email":
                return "name@example.com"
            case "url":
                return "www.example.com"
            case "phone" | "pobox":
                return re.sub(r"\d+", lambda d: self.names.number(d.group()), t)
            case "ref":
                if b := _BIC.fullmatch(fold(t)):  # the country in a bank code has to stay
                    new = self.names.ref(t)
                    return new[:4] + b[2] + new[6:]
                return self.names.ref(t)
            case "word":
                return _like(t, self.names.word(t))
        return _IN_NAME.sub(self._swap_in_name, t)

    def _swap_in_name(self, m: re.Match[str]) -> str:
        t = m.group()
        if m.lastgroup == "form":
            return t
        if m.lastgroup == "initial":
            return self.names.initial(fold(t))
        if t.isdigit():
            return self.names.number(t)
        f = fold(t)
        if f in self.keep or (f in self.places and f not in self.strong):
            return t
        if len(f) == 1:
            return t
        return _like(t, self.names.word(t))

    def line(self, text: str) -> str:
        """Replace inside each column and put the columns back where they started, so tables stay tables."""
        out = ""
        end = 0
        for m in re.finditer(r"\S+(?:\s{1,2}\S+)*", text):
            gap = m.start() - end
            out += " " * (max(m.start() - len(out), min(gap, 3)) if out else m.start())
            out += self.pattern.sub(self._swap, m.group())
            end = m.end()
        return out

    def text(self, text: str) -> str:
        return "\n".join(self.line(ln.expandtabs(4)) for ln in text.split("\n"))

    def values(self, d: DocumentData) -> DocumentData:
        fields = {n: FieldValue(value=self.text(f.value), source=f.source) for n, f in d.fields.items()}
        items = [LineItem(**{k: self.text(v) for k, v in i.model_dump().items()}) for i in d.items]
        return DocumentData(doc_type=d.doc_type, fields=fields, items=items)


# Everyday words that can stand right before a company's name.
_LINK = frozenset(w for w in _words(_PROSE + " " + _ROLES) if w not in ("STATE", "FIRST"))


def _swift(tags: dict[str, str]) -> str:
    """Only the fields. The envelope of a SWIFT message names both banks."""
    return "\n".join(f":{t}:{body}" for t, body in tags.items()) + "\n"


def _facts(exam: Examination) -> Counter[tuple[str, str, str]]:
    return Counter(
        (f.rule_id, f.status.value, ", ".join(sorted(f.doc_ids))) for f in exam.findings if f.status is not Status.PASS
    )


def redact(p: Presentation, also: list[str] | None = None, keep: list[str] | None = None, seed: str | None = None) -> Redacted:  # fmt: skip
    """``seed`` makes a run repeatable. Left out, the invented names cannot be worked out again."""
    rng: random.Random = random.Random(seed) if seed else random.SystemRandom()  # noqa: S311
    r = _Redactor(p, [a for a in also or [] if a.strip()], keep or [], rng)
    files: dict[str, str] = {}
    tags = {t: r.text(body) for t, body in p.tags.items()}
    files["credit.txt"] = _swift(tags)
    amendments = []
    for n, a in enumerate(p.amendments, start=1):
        amendments.append(f"amendment-{n}.txt")
        files[amendments[-1]] = _swift({t: r.text(body) for t, body in parse_tags(a).items()})

    before_docs, after_docs, specs = [], [], []
    for n, d in enumerate(p.documents, start=1):
        stem = f"{n:02d}-{d.data.doc_type.value.replace('_', '-')}"
        same = {
            "id": stem,
            "name": stem,
            "originals_presented": d.data.originals_presented,
            "copies_presented": d.data.copies_presented,
        }
        if d.pages:
            pages = [r.text(x) for x in d.pages]
            files[f"{stem}.txt"] = "\f".join(pages)
            # Read the original the same way as the copy, or the two could differ for reasons of their own.
            before = heuristic.extract(d.pages, d.data.doc_type)
            after = heuristic.extract(pages, d.data.doc_type)
        else:
            before, after = d.data.model_copy(update={"text": ""}), r.values(d.data)
            files[f"{stem}.json"] = (
                json.dumps(
                    after.model_dump(mode="json", include={"doc_type", "fields", "items"}, exclude_none=True), indent=2
                )
                + "\n"
            )
        before_docs.append(before.model_copy(update=same))
        after_docs.append(after.model_copy(update=same))
        truth = {k: r.text(v.value) for k, v in d.data.fields.items()} if d.checked and d.pages else {}
        specs.append(
            CaseDocument(
                truth=truth,
                file=stem + (".txt" if d.pages else ".json"),
                doc_type=d.data.doc_type,
                originals=d.data.originals_presented,
                copies=d.data.copies_presented,
            )
        )

    was = examine(merge(dict(p.tags), p.amendments), before_docs, p.presentation_date, p.calendar, p.drawn_to_date)
    now = examine(
        merge(tags, [files[a] for a in amendments]), after_docs, p.presentation_date, p.calendar, p.drawn_to_date
    )
    old, new = _facts(was), _facts(now)
    differences = [f"{rule} ({status}) on {docs or 'the set'} is gone" for rule, status, docs in (old - new).elements()]
    differences += [f"{rule} ({status}) on {docs or 'the set'} is new" for rule, status, docs in (new - old).elements()]

    answer = None
    if p.answer:
        answer = p.answer.model_copy(
            update={"reasons": [BankReason(text=r.text(x.text), rules=x.rules) for x in p.answer.reasons]}
        )
    case = CaseFile(title="Presentation with the names removed", source="real", presentation_date=p.presentation_date, credit="credit.txt", amendments=amendments,
                    documents=specs, drawn_to_date=p.drawn_to_date, weekend=p.weekend, holidays=p.holidays, bank=answer)  # fmt: skip
    replaced = [(w, n) for w, n in r.names.words.items()] + [(ref, r.names.ref(ref)) for ref in r.references]
    checked = {**files, "case.json": "\n".join(x.text for x in answer.reasons) if answer else ""}
    return Redacted(files, case, replaced, _leaks(r, checked), _look_at(r, checked), differences, was, now)


def _leaks(r: _Redactor, files: dict[str, str]) -> list[str]:
    """Look for the originals in the output, also run together with other text."""
    out = []
    refs = {compact(x): x for x in r.references}
    for name, text in files.items():
        words = set(_words(text))
        for w in r.strong:
            hits = {x for x in words if x == w or (len(w) >= 5 and w in x and x not in r.keep)}
            out += [
                f"{name}: '{x}' still holds '{w}'" if x != w else f"{name}: '{w}' is still there" for x in sorted(hits)
            ]
        squeezed = [compact(ln) for ln in text.split("\n")]
        for key, original in refs.items():
            if any(key in ln for ln in squeezed):
                out.append(f"{name}: '{original}' is still there")
    return out


def _look_at(r: _Redactor, files: dict[str, str]) -> list[LeftOver]:
    """Words a person should glance at: not everyday words, not invented, not from the goods or the ports."""
    known = (
        r.keep
        | r.goods
        | r.places
        | {fold(v) for v in r.names.words.values()}
        | {w for v in r.names.refs.values() for w in _words(v)}
    )
    seen: dict[str, list[str]] = {}
    for name, text in files.items():
        for w in dict.fromkeys(_words(text)):
            if len(w) >= 3 and w not in known and w.removesuffix("S") not in known:
                seen.setdefault(w, []).append(name)
    return [LeftOver(w, f) for w, f in sorted(seen.items(), key=lambda kv: (len(kv[1]), kv[0]))]
