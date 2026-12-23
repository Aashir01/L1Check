"""Draft the exporter's own documents from the credit, and tell everyone else what theirs have to show.

Most refusals start as copying mistakes. Here the credit's wording goes into the documents directly and the
shipment details are typed once. The drafts are then read back and examined like any other presentation.
"""

from __future__ import annotations

import io
import re
import textwrap
import zipfile
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from docx import Document as Word
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from pydantic import BaseModel, Field

from .calendars import BankCalendar
from .engine import examine
from .extraction import heuristic
from .fields import TRANSPORT, DocType
from .models import Credit, Finding, Requirement, Status
from .parsing.values import fmt_decimal, normal_unit, parse_number
from .rules.invoice import _PRICE, _QTY, INCOTERM, trade_term
from .textmatch import find_country, fold


class Shipment(BaseModel):
    """What the credit cannot know. Typed once, used on every document."""

    invoice_number: str = ""
    invoice_date: date | None = None
    quantity: Decimal | None = Field(None, gt=0)
    unit_price: Decimal | None = Field(None, gt=0)
    packages: str = ""
    gross_weight: str = ""
    net_weight: str = ""
    marks: str = ""
    vessel: str = ""
    containers: str = ""
    transport_number: str = ""
    shipped_on: date | None = None
    documents_date: date | None = None
    signatory: str = ""


@dataclass
class Sheet:
    """One document: a letterhead, a title, captioned values, perhaps a table, closing text, a signature."""

    name: str
    title: str
    doc_type: DocType | None = None
    head: list[str] = field(default_factory=list)
    pairs: list[tuple[str, str]] = field(default_factory=list)
    table: list[list[str]] = field(default_factory=list)
    after: list[tuple[str, str]] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    sign: list[str] = field(default_factory=list)
    originals: int = 1
    copies: int = 0
    missing: list[str] = field(default_factory=list)

    def put(self, label: str, value: object, wanted: bool = False) -> None:
        shown = nice(value) if isinstance(value, date) else str(value or "").strip()
        if shown:
            (self.after if self.table else self.pairs).append((label, shown))
        elif wanted:
            self.missing.append(label)


def nice(d: date) -> str:
    return f"{d:%d %b %Y}".upper()


# --- reading the goods out of field 45A --------------------------------------------------------------


@dataclass
class Goods:
    description: str
    unit: str
    quantity: Decimal | None
    unit_price: Decimal | None
    term: str


def goods_of(c: Credit) -> Goods:
    """Take field 45A apart. Quantity, price and trade term get their own lines on the invoice."""
    text = c.goods
    upper = text.upper()
    units = [m for m in _QTY.finditer(_PRICE.sub(lambda m: " " * len(m[0]), upper)) if normal_unit(m[2]) or m[2].startswith("METRIC")]  # fmt: skip
    prices = _PRICE.findall(upper)
    one = units[0] if len(units) == 1 else None
    term_line = ""
    lines = []
    for ln in text.split("\n"):
        if m := INCOTERM.search(ln.upper()):
            term_line = ln[m.start() :].strip(" .,;")
            ln = re.sub(r"(?i)\b(?:trade|delivery|price)\s+terms?\s*:?\s*$|\bterms\s+of\s+delivery\s*:?\s*$", "", ln[: m.start()])  # fmt: skip
        if len(prices) == 1:
            ln = re.sub(r"(?i)(?:\bat\s+)?(?:\bunit\s+)?(?:\bprice\s*)?:?\s*" + _PRICE.pattern.lstrip(r"\b"), "", ln)
        if one:
            ln = re.sub(rf"(?i)(?:\btotal\s+)?(?:\bquantity\s*:?\s*)?{re.escape(one[0])}(?:\s+of\b)?", "", ln, count=1)
        lines.append(re.sub(r"\s{2,}", " ", ln).strip(" ,;"))
    kept = [ln for ln in lines if ln]
    # A line that carried only a caption is of no use without its figure.
    kept = [ln for ln in kept if not re.fullmatch(r"(?i)(?:total\s+)?(?:quantity|price|unit price|amount)\s*:?", ln)]
    description = "\n".join(ln + ("," if i < len(kept) - 1 else "") for i, ln in enumerate(kept))
    return Goods(
        description=description or text,
        unit=one[2].title() if one and one[2].startswith("METRIC") else one[2] if one else "",
        quantity=parse_number(one[1]) if one else None,
        unit_price=parse_number(prices[0][1]) if len(prices) == 1 else None,
        term=term_line or " ".join(trade_term(text) or ()),
    )


# --- amounts in words --------------------------------------------------------------------------------

_ONES = ["ZERO", "ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE", "TEN", "ELEVEN", "TWELVE", "THIRTEEN", "FOURTEEN", "FIFTEEN", "SIXTEEN", "SEVENTEEN", "EIGHTEEN", "NINETEEN"]  # fmt: skip
_TENS = ["TWENTY", "THIRTY", "FORTY", "FIFTY", "SIXTY", "SEVENTY", "EIGHTY", "NINETY"]
_CURRENCY_WORDS = {
    "USD": "US DOLLARS", "EUR": "EUROS", "GBP": "POUNDS STERLING", "AED": "UAE DIRHAMS", "SAR": "SAUDI RIYALS", "PKR": "PAKISTAN RUPEES",
    "INR": "INDIAN RUPEES", "CNY": "CHINESE YUAN", "JPY": "JAPANESE YEN", "CHF": "SWISS FRANCS",
}  # fmt: skip


def words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10 - 2] + (f" {_ONES[n % 10]}" if n % 10 else "")
    for size, name in ((10**9, "BILLION"), (10**6, "MILLION"), (10**3, "THOUSAND"), (100, "HUNDRED")):
        if n >= size:
            return f"{words(n // size)} {name}" + (f" {words(n % size)}" if n % size else "")
    raise AssertionError(n)


def amount_in_words(amount: Decimal, currency: str) -> str:
    whole, cents = divmod(int(amount.quantize(Decimal("0.01")) * 100), 100)
    tail = f" AND CENTS {words(cents)}" if cents else ""
    return f"{_CURRENCY_WORDS.get(currency, currency)} {words(whole)}{tail} ONLY"


# --- the documents -----------------------------------------------------------------------------------


class _Desk:
    def __init__(self, credit: Credit, shipment: Shipment):
        self.c, self.s = credit, shipment
        self.goods = goods_of(credit)
        self.quantity = shipment.quantity or self.goods.quantity
        self.price = shipment.unit_price or self.goods.unit_price
        self.total = (self.quantity * self.price).quantize(Decimal("0.01")) if self.quantity and self.price else None
        self.date = shipment.documents_date or shipment.shipped_on or shipment.invoice_date

    def money(self, amount: Decimal | None) -> str:
        return f"{self.c.currency} {amount:,.2f}" if amount is not None else ""

    @property
    def amount_shipped(self) -> str:
        return f"{fmt_decimal(self.quantity)} {self.goods.unit}".strip() if self.quantity else ""

    def sheet(self, kind: DocType, title: str, req: Requirement | None, name: str = "") -> Sheet:
        s = Sheet(name or kind.value.replace("_", "-"), title, kind, head=self.c.beneficiary.split("\n"))
        if req:
            s.originals, s.copies = req.originals or 1, req.copies or 0
        seller = self.c.beneficiary.split("\n")[0]
        s.sign = [f"For and on behalf of: {seller}", self.s.signatory]
        if not self.s.signatory:
            s.missing.append("Who signs, and as what")
        return s

    def cargo(self, s: Sheet) -> None:
        s.put("Number of Packages", self.s.packages, wanted=True)
        s.put("Gross Weight", self.s.gross_weight, wanted=True)
        s.put("Net Weight", self.s.net_weight, wanted=True)
        s.put("Shipping Marks", self.s.marks)
        s.put("Container No", self.s.containers)
        s.put("Vessel", self.s.vessel)

    def certify(self, s: Sheet, req: Requirement | None) -> None:
        for phrase in req.must_state if req else []:
            said = fold(phrase)
            # A word the page already prints as a caption needs no second statement.
            if not re.match(r"(?:NOTIFY|FREIGHT|CONSIGN)", said):
                s.text.append(f"WE HEREBY CERTIFY THAT {said}.")

    def invoice(self, req: Requirement | None) -> Sheet:
        c, s = self.c, self.sheet(DocType.INVOICE, "COMMERCIAL INVOICE", req)
        s.put("Invoice No", self.s.invoice_number, wanted=True)
        s.put("Invoice Date", self.s.invoice_date, wanted=True)
        s.put("L/C No", c.number)
        s.put("Buyer", c.applicant)
        s.put("Port of Loading", c.port_of_loading or c.place_of_receipt)
        s.put("Port of Discharge", c.port_of_discharge or c.final_destination)
        s.put("Terms of Delivery", self.goods.term)
        s.put("Description of Goods", self.goods.description)
        if self.quantity and self.price:
            name = self.goods.description.split("\n")[0].strip(" ,")
            s.table = [
                ["Item", "Quantity", "Unit Price", "Amount"],
                [name, self.amount_shipped, self.money(self.price), self.money(self.total)],
            ]
        else:
            s.missing.append("Quantity and unit price")
        s.put("Total Quantity", self.amount_shipped)
        s.put("Total Amount", self.money(self.total))
        s.put("Shipping Marks", self.s.marks)
        self.certify(s, req)
        return s

    def packing_list(self, req: Requirement) -> Sheet:
        kind = DocType.WEIGHT_LIST if req.doc_types == [DocType.WEIGHT_LIST] else DocType.PACKING_LIST
        s = self.sheet(kind, "WEIGHT LIST" if kind is DocType.WEIGHT_LIST else "PACKING LIST", req)
        s.put("Date", self.s.invoice_date, wanted=True)
        s.put("L/C No", self.c.number)
        s.put("Invoice No", self.s.invoice_number, wanted=True)
        s.put("Buyer", self.c.applicant)
        s.put("Description of Goods", self.goods.description)
        s.put("Total Quantity", self.amount_shipped, wanted=True)
        self.cargo(s)
        self.certify(s, req)
        return s

    def draft(self) -> Sheet:
        c, s = self.c, self.sheet(DocType.DRAFT, "BILL OF EXCHANGE", None)
        s.head = []
        s.put("Date", self.date, wanted=True)
        s.put("Amount", self.money(self.total), wanted=True)
        s.put("Tenor", re.split(r"\bFOR\b", fold(c.draft_tenor))[0].strip(" ,.") or "AT SIGHT")
        s.put("Drawn under credit no", c.number)
        s.put("Invoice No", self.s.invoice_number)
        if self.total is not None:
            s.put("The sum of", amount_in_words(self.total, c.currency))
        s.put("Drawn on", c.drawee or c.issuing_bank, wanted=True)
        s.put("Drawer", c.beneficiary.split("\n")[0])
        s.text = ["PAY TO THE ORDER OF OURSELVES THE SUM STATED ABOVE, VALUE RECEIVED."]
        s.originals = 1
        return s

    def certificate(self, req: Requirement, n: int) -> Sheet:
        title = re.split(r"\b(?:STATING|CERTIFYING|CONFIRMING|SHOWING|TO\s+THE\s+EFFECT|THAT|IN)\b", fold(req.text))[0]
        title = " ".join(title.split()).strip(" ,.") if len(title) < 60 else "BENEFICIARY'S CERTIFICATE"
        s = self.sheet(DocType.BENEFICIARY_CERT, title, req, f"beneficiary-certificate{'-' + str(n) if n > 1 else ''}")
        s.put("Date", self.date, wanted=True)
        s.put("L/C No", self.c.number)
        s.put("Invoice No", self.s.invoice_number)
        s.put("Applicant", self.c.applicant.split("\n")[0])
        self.certify(s, req)
        if not s.text:
            s.missing.append("What the certificate has to state")
        return s


def draft_documents(credit: Credit, shipment: Shipment) -> list[Sheet]:
    """Every document the beneficiary issues itself."""
    desk = _Desk(credit, shipment)
    out: list[Sheet] = []
    if credit.draft_tenor or credit.drawee:
        out.append(desk.draft())
    out.append(desk.invoice(credit.requirement_for(DocType.INVOICE)))
    certificates = 0
    for req in credit.requirements:
        kinds = set(req.doc_types)
        if kinds & {DocType.PACKING_LIST, DocType.WEIGHT_LIST}:
            out.append(desk.packing_list(req))
        elif DocType.BENEFICIARY_CERT in kinds:
            certificates += 1
            out.append(desk.certificate(req, certificates))
    return out


def _origin(c: Credit) -> str:
    """Only what the credit says. Where the beneficiary sits does not settle where the goods come from."""
    for text in (c.goods, *(r.text for r in c.requirements)):
        for m in re.finditer(r"[^.;\n]*(?:\n[^.;\n]*)?\bORIGIN\b[^.;\n]*", fold(text)):
            if country := find_country(m[0]):
                return country
    return ""


def instructions(credit: Credit, shipment: Shipment) -> list[Sheet]:
    """What to send the carrier, the insurer and anyone else who issues a document."""
    desk, c = _Desk(credit, shipment), credit
    latest = f"No later than {nice(c.latest_shipment)}" if c.latest_shipment else ""
    out = []
    for req in c.requirements:
        kind = req.doc_types[0]
        if kind in TRANSPORT:
            s = Sheet("instructions-carrier", f"INSTRUCTIONS FOR THE {kind.label.upper()}")
            s.put("Shipper", c.beneficiary)
            s.put("Consignee", req.consignee)
            s.put("Notify Party", c.applicant if "APPLICANT" in fold(req.notify or "") else req.notify)
            s.put("From", c.port_of_loading or c.place_of_receipt)
            s.put("To", c.port_of_discharge or c.final_destination)
            s.put("Shipment", latest)
            s.put("Freight", f"FREIGHT {req.freight.upper()}" if req.freight else "")
            s.put("Goods", desk.goods.description)
            desk.cargo(s)
            s.text = ["The name of the carrier has to be printed on the document, and whoever signs has to say in what capacity: as carrier, as master, or as agent for one of them by name."]  # fmt: skip
            if kind is not DocType.AIR_WAYBILL:
                s.text.append("It has to say that the goods are shipped on board, with the date.")
                s.text.append("No remark about damaged goods or packing may appear on it.")
            if c.transhipment == "not_allowed":
                s.text.append("The credit does not allow transhipment.")
        elif kind is DocType.INSURANCE:
            s = Sheet("instructions-insurer", "INSTRUCTIONS FOR THE INSURER")
            percent = req.insurance_percent or Decimal(110)
            s.put("Assured", c.beneficiary.split("\n")[0])
            if desk.total is not None:
                s.put("Insured Amount", f"At least {desk.money((desk.total * percent / 100).quantize(Decimal('0.01')))}, which is {fmt_decimal(percent)} percent of the invoice")  # fmt: skip
            s.put("Risks", "\n".join(req.insurance_risks))
            s.put("Claims Payable In", req.claims_payable)
            s.put("From", c.place_of_receipt or c.port_of_loading)
            s.put("To", c.final_destination or c.port_of_discharge)
            s.put("Goods", desk.goods.description)
            s.put("Vessel", shipment.vessel)
            if start := shipment.shipped_on or c.latest_shipment:
                s.put("Cover Starts", f"No later than {nice(start)}")
            s.text = ["A policy or a certificate under an open cover will do. A cover note will not."]
            if req.blank_endorsed:
                s.text.append("We will endorse it in blank, so leave room on the back.")
        elif kind in (DocType.ORIGIN, DocType.INSPECTION, DocType.OTHER):
            who = {DocType.ORIGIN: "chamber", DocType.INSPECTION: "inspector"}.get(kind, f"document-{req.index}")
            s = Sheet(f"instructions-{who}", f"INSTRUCTIONS FOR THE {req.label.upper()}")
            s.put("Issued By", req.issuer)
            s.put("Exporter", c.beneficiary)
            s.put("Consignee", c.applicant)
            s.put("Goods", desk.goods.description)
            s.put("Quantity", desk.amount_shipped)
            if kind is DocType.ORIGIN:
                s.put("Country of Origin", _origin(c))
            desk.cargo(s)
        else:
            continue
        s.missing = []
        s.put("Invoice No", shipment.invoice_number)
        s.put("L/C No To Be Quoted", c.number)
        s.put("Originals", "Every original issued" if req.full_set else str(req.originals or 1))
        s.put("Copies", str(req.copies) if req.copies else "")
        for phrase in req.must_state:
            s.text.append(f"It has to state: {fold(phrase)}.")
        s.text.append(f'The credit says: "{" ".join(req.text.split())}"')
        out.append(s)
    return out


# --- writing them out --------------------------------------------------------------------------------


def as_text(s: Sheet) -> str:
    out = [*s.head, ""] if s.head else []
    out += [s.title, ""]

    def pair(label: str, value: str) -> None:
        first, *rest = value.split("\n")
        out.append(f"{label}: {first}")
        out.extend(" " * (len(label) + 2) + ln for ln in rest)

    for p in s.pairs:
        pair(*p)
    if s.table:
        widths = [max(len(row[i]) for row in s.table) + 4 for i in range(len(s.table[0]))]
        out += [
            "",
            *("".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip() for row in s.table),
            "",
        ]
    for p in s.after:
        pair(*p)
    if s.text:
        out += ["", *(ln for t in s.text for ln in [*textwrap.wrap(t, 100), ""])]
    if any(s.sign):
        out += ["", *(ln for ln in s.sign if ln)]
    return "\n".join(out).rstrip() + "\n"


def as_word(s: Sheet) -> bytes:
    doc = Word()
    style = doc.styles["Normal"]
    style.font.name, style.font.size = "Arial", Pt(10)
    style.paragraph_format.space_after = Pt(4)
    for i, ln in enumerate(s.head):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(0)
        run = p.add_run(ln)
        run.bold, run.font.size = i == 0, Pt(13 if i == 0 else 9)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(12)
    run = p.add_run(s.title)
    run.bold, run.font.size = True, Pt(14)

    def pairs(rows: list[tuple[str, str]]) -> None:
        for label, value in rows:
            p = doc.add_paragraph()
            p.paragraph_format.left_indent, p.paragraph_format.first_line_indent = Pt(130), Pt(-130)
            p.paragraph_format.tab_stops.add_tab_stop(Pt(130))
            p.add_run(f"{label}:").bold = True
            for i, ln in enumerate(value.split("\n")):
                if i:
                    p.add_run().add_break()
                p.add_run(("\t" if i == 0 else "") + ln)

    pairs(s.pairs)
    if s.table:
        t = doc.add_table(rows=len(s.table), cols=len(s.table[0]), style="Table Grid")
        for r, row in enumerate(s.table):
            for i, cell in enumerate(row):
                p = t.cell(r, i).paragraphs[0]
                p.add_run(cell).bold = r == 0
                if i:
                    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        doc.add_paragraph().paragraph_format.space_after = Pt(0)
    pairs(s.after)
    for text in s.text:
        doc.add_paragraph(text).paragraph_format.space_before = Pt(6)
    if any(s.sign):
        doc.add_paragraph(s.sign[0]).paragraph_format.space_before = Pt(24)
        doc.add_paragraph(s.sign[1]).paragraph_format.space_before = Pt(36)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def as_zip(sheets: list[Sheet]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for s in sheets:
            z.writestr(f"{s.name}.docx", as_word(s))
    return out.getvalue()


# These are about the set or about timing, which a few drafts on their own cannot satisfy.
_NOT_YET = ("PR-01", "PR-02", "PR-03", "PR-04", "PR-05", "PR-06", "PR-10", "TR-", "IS-", "LC-")


def check(
    credit: Credit, sheets: list[Sheet], shipment: Shipment, calendar: BankCalendar | None = None
) -> list[Finding]:
    """Read the drafts back and examine them. Anything returned should be put right before printing."""
    docs = []
    for s in sheets:
        if s.doc_type:
            d = heuristic.extract([as_text(s)], s.doc_type)
            d.id = d.name = s.name
            d.originals_presented, d.copies_presented = s.originals, s.copies
            docs.append(d)
    dates = [d for d in (shipment.invoice_date, shipment.shipped_on, shipment.documents_date) if d]
    exam = examine(credit, docs, max(dates, default=date.today()), calendar)
    return [f for f in exam.findings if f.status in (Status.DISCREPANCY, Status.REVIEW) and not f.rule_id.startswith(_NOT_YET)]  # fmt: skip
