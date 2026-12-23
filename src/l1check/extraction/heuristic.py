"""Reading documents without a model: captions, layout and a few fixed phrases.

Good on clean, labelled, text-based files. It cannot see scans, stamps or handwriting. It leaves out
whatever it is not sure of, and the rules then ask a person.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..fields import FIELDS, MARINE, TRANSPORT, DocType, Field, fields_for
from ..models import DocumentData, FieldValue, LineItem
from ..parsing.requirements import classify
from ..parsing.values import parse_date, parse_money, parse_quantity
from ..textmatch import fold

_BLOCK_FIELDS = {"goods_description", "marks", "certified_text", "risks", "corrections", "containers", "result"}
_SHORT = {
    "to",
    "at",
    "for",
    "from",
    "date",
    "goods",
    "total",
    "price",
    "notify",
    "cover",
    "number",
    "freight",
    "marks",
    "origin",
}


def _title_of(pages: list[str]) -> tuple[DocType, str]:
    lines = [ln.strip() for p in pages[:1] for ln in p.split("\n") if ln.strip()][:15]
    for ln in lines:
        if ":" in ln or len(ln) > 110 or re.match(r"(?i)(?:we|this is|i|it is)\b", ln):
            continue
        # These two are named after what they stand in for. The rules then say why that is not enough.
        if re.search(r"PRO\s*-?\s*FORMA\s+INVOICE|PROVISIONAL\s+INVOICE", fold(ln)):
            return DocType.INVOICE, ln
        if re.search(r"(?:INSURANCE|MARINE)\b.*COVER\s*NOTE", fold(ln)):
            return DocType.INSURANCE, ln
        for segment in re.split(r"\s{3,}", ln):
            kinds = classify(segment)
            if kinds != [DocType.OTHER]:
                kind = kinds[0]
                if kind is DocType.BILL_OF_LADING and "CHARTER" in fold(" ".join(lines[:6])):
                    kind = DocType.CHARTER_PARTY_BL
                return kind, segment
    for ln in lines:
        if (
            ":" not in ln
            and re.search(r"CERTIFICATE|DECLARATION|STATEMENT|REPORT|LIST|RECEIPT|NOTE\b|LETTER", fold(ln))
            and len(ln) < 90
        ):
            return DocType.OTHER, ln
    return DocType.OTHER, ""


def _label_index(kind: DocType) -> list[tuple[str, Field]]:
    pairs = [(lab, f) for f in fields_for(kind) for lab in f.labels]
    # "Number" captions of a document type win over the same caption used as a cross reference.
    own = {DocType.INVOICE: ("invoice no", "invoice number"), DocType.ORIGIN: ("certificate no",)}
    if kind not in own or kind is not DocType.INVOICE:
        pairs = [(lab, f) for lab, f in pairs if not (f.name == "number" and lab.startswith("invoice"))]
    else:
        pairs = [(lab, f) for lab, f in pairs if f.name != "invoice_number"]
    return sorted(pairs, key=lambda p: -len(p[0]))


def _match_label(segment: str, index: list[tuple[str, Field]]) -> tuple[Field, str] | None:
    s = segment.strip()
    low = s.lower()
    for lab, f in index:
        if not low.startswith(lab):
            continue
        rest = s[len(lab) :]
        m = re.match(r"^\s*(?:\([^)]{0,30}\))?\s*\.?\s*[:#]\s*(.*)$", rest, re.S)
        if m:
            return f, m[1].strip()
        if lab in _SHORT:
            # Too common to trust without a colon. A lone "Date" is fine, since what follows must be a date.
            if f.kind == "date" and not rest.strip(" ."):
                return f, ""
            continue
        if rest.strip(" .") == "":
            return f, ""
        if m := re.match(r"^\.?\s{2,}(\S.*)$", rest):
            return f, m[1].strip()
        if m := re.match(r"^\.\s(\S*\d\S*)$", rest):  # "B/L No. ABC123", with no colon
            return f, m[1]
    return None


@dataclass
class _Cell:
    """A run of text on a line, with the column where it starts."""

    start: int
    text: str
    label: tuple[Field, str] | None = None

    @property
    def end(self) -> int:
        return self.start + len(self.text)


@dataclass
class _Row:
    page: int
    cells: list[_Cell]


_CAPTION = r"[A-Z][A-Za-z/&.' ]{1,40}\s*[:#]"
# Captions that belong to no field but still end the value above them.
_OTHER_CAPTION = re.compile(
    r"(?i)(?:also notify|(?:pre-?)?carriage by|place of (?:receipt|delivery|issue)|final destination|voyage(?: no)?|tel|phone|fax|e-?mail"
    r"|for delivery.*|export references?|forwarding agent|type of move|remarks?|payment terms|terms of payment|bank details|total|sub-?\s?total"
    r"|grand total|unit(?: price)?|price|quantity|qty|amount|no\. of .{3,20}|measurement|description)\W*"
)
_SIGNATURE = re.compile(r"(?i)\W*(?:signed\b|sgd\b|for and on behalf|authori[sz]ed signat)")


_KNOWN_CAPTIONS = {lab for f in FIELDS for lab in f.labels}


def _is_caption(text: str) -> bool:
    return text.lower().strip(" .:#") in _KNOWN_CAPTIONS or _OTHER_CAPTION.fullmatch(text) is not None


def _rows(pages: list[str], index: list[tuple[str, Field]]) -> list[_Row]:
    out = []
    for n, page in enumerate(pages, start=1):
        for raw in page.split("\n"):
            line = raw.expandtabs(4).rstrip()
            cells: list[_Cell] = []
            # A gap of three spaces is a column. A caption and its value may be set apart by more than that,
            # as in "Policy No:     123", so the value is joined to the caption again.
            for m in re.finditer(r"\S+(?: {1,2}\S+)*", line):
                prev = cells[-1] if cells else None
                if prev and re.fullmatch(_CAPTION, prev.text) and not re.match(_CAPTION, m.group()):
                    prev.text = line[prev.start : m.end()]
                else:
                    cells.append(_Cell(m.start(), m.group()))
            for c in cells:
                c.label = _match_label(c.text, index)
            out.append(_Row(n, cells))
        out.append(_Row(n, []))
    return out


def _fits(f: Field, text: str) -> bool:
    if f.kind == "date":
        return parse_date(text) is not None
    if f.kind == "money":
        return parse_money(text) is not None
    if f.kind == "quantity":
        return parse_quantity(text) is not None
    return bool(text.strip())


def _below(rows: list[_Row], r: int, cell: _Cell, f: Field, first: str) -> str:
    """Collect the value under a caption, or the rest of a value that began beside it, inside the caption's column."""
    row = rows[r]
    right = min((c.start for c in row.cells if c.start > cell.start), default=None)
    multi = f.kind == "party" or f.name in _BLOCK_FIELDS
    beside = bool(first)
    # Values that start on the caption's line are often continued under the value, not under the caption.
    reach = cell.start + max(2, cell.text.find(first) + 2 if beside else 2)
    got = [first] if first else []
    for nxt in rows[r + 1 :]:
        if not nxt.cells or nxt.page != row.page:
            break
        inside = [
            c for c in nxt.cells if c.start >= cell.start - 2 and (c.start < right - 2 if right else c.start <= reach)
        ]
        if not inside:
            break
        c = inside[0]
        if c.label or _is_caption(c.text) or re.match(rf"{_CAPTION}\s", c.text) or _SIGNATURE.match(c.text):
            break
        if got and not multi:
            # One line is enough, unless the value was plainly cut off by the edge of its box.
            wrapped = (
                got[-1].endswith(",")
                or (not beside and f.kind not in ("text", "party"))
                or (not beside and f.name == "trade_term")
            )
            if not wrapped or (f.kind in ("date", "money", "quantity") and _fits(f, " ".join(got))):
                break
        got.append(c.text)
        if len(got) >= 12:
            break
    return ("\n" if multi else " ").join(got).strip()


def _value(rows: list[_Row], r: int, cell: _Cell) -> str:
    assert cell.label
    f, first = cell.label
    if first:
        return _below(rows, r, cell, f, first)
    under = _below(rows, r, cell, f, "")
    if under and _fits(f, under):
        return under
    # A two-column table: the caption on the left, its value on the right.
    neighbour = next((c for c in rows[r].cells if c.start > cell.start), None)
    if neighbour and not neighbour.label and not _is_caption(neighbour.text):
        last = rows[r].cells[-1] if f.kind in ("money", "quantity") else neighbour
        text = last.text
        if not _fits(f, text) or not re.search(r"\d", text):
            more = next(
                (c for c in (rows[r + 1].cells if r + 1 < len(rows) else []) if abs(c.start - last.start) <= 2), None
            )
            if more and not more.label and f.kind in ("money", "quantity", "date"):
                text = f"{text} {more.text}"
        return text
    return ""


_ITEM_COLUMNS = {
    "description": r"DESCRIPTION|GOODS|ITEM|PARTICULARS|COMMODITY|PRODUCT|ARTICLE",
    "quantity": r"QUANTITY|QTY",
    "unit_price": r"UNIT|PRICE|RATE",
    "amount": r"AMOUNT|TOTAL|VALUE",
}


def _item_heads(row: _Row) -> dict[str, _Cell]:
    """The headings of a table of priced lines, or nothing if this row is not one."""
    heads: dict[str, _Cell] = {}
    for c in row.cells:
        for name, pat in _ITEM_COLUMNS.items():
            if (
                name not in heads
                and ":" not in c.text
                and len(c.text) < 45
                and re.match(rf"(?:TOTAL\s+)?(?:{pat})\b", fold(c.text))
            ):
                heads[name] = c
                break
    return heads if {"quantity", "amount"} <= heads.keys() and len(heads) >= 3 else {}


def _items(rows: list[_Row]) -> list[LineItem]:
    """Priced lines, found by the table's heading. Text that wraps inside a column is put together again."""
    for r, row in enumerate(rows):
        heads = _item_heads(row)
        if not heads:
            continue
        items: list[dict[str, str]] = []
        for nxt in rows[r + 1 :]:
            line: dict[str, str] = {}
            for c in nxt.cells:
                # Numbers may be set to the right edge of their column, so overlap counts as well as the start.
                name = min(heads, key=lambda k: min(abs(heads[k].start - c.start), abs(heads[k].end - c.end)))
                line[name] = f"{line[name]} {c.text}" if name in line else c.text
            joined = fold(" ".join(c.text for c in nxt.cells))
            if re.match(r"(?:SUB\s?-?|GRAND\s+)?TOTAL\b|SAY\b|AMOUNT IN WORDS|COUNTRY OF ORIGIN", joined):
                break
            if not nxt.cells:
                if items:
                    break
                continue
            if re.search(r"\d", line.get("quantity", "")) and (line.get("amount") or line.get("unit_price")):
                items.append({k: line.get(k, "") for k in _ITEM_COLUMNS})
            elif items:
                for k, v in line.items():
                    items[-1][k] = f"{items[-1][k]} {v}".strip()
            elif not {"unit_price", "amount"} & line.keys() or not re.search(r"\d", joined):
                continue  # the heading runs over two lines
            else:
                break
        good = [i for i in items if parse_quantity(i["quantity"]) and parse_money(i["amount"])]
        # Half a table would make the arithmetic look wrong, so it is all lines or none.
        if good and len(good) == len(items):
            return [LineItem(**i) for i in good]
    return []


def extract(pages: list[str], forced_type: DocType | None = None) -> DocumentData:
    pages = [p.replace("\xa0", " ") for p in pages]
    guessed, title = _title_of(pages)
    kind = forced_type or guessed
    doc = DocumentData(doc_type=kind, text="\n\n".join(pages).strip())
    rows = _rows(pages, _label_index(kind))

    def put(name: str, value: str, quote: str, page: int) -> None:
        value = value.strip()
        if value and name not in doc.fields:
            doc.fields[name] = FieldValue(
                value=value, quote=quote.strip()[:300], page=page, source="text", verified=True
            )

    if title:
        put("title", title, title, 1)
    for r, row in enumerate(rows):
        table = _item_heads(row)
        for cell in row.cells:
            # The figures under a table heading are one line's, not the document's total.
            if not cell.label or (table and cell.label[0].kind in ("quantity", "money")):
                continue
            f, first = cell.label
            value = _value(rows, r, cell)
            if value and _fits(f, value):
                put(f.name, value, cell.text if first else f"{cell.text}: {value}", row.page)

    _phrases(doc, pages, put)
    if kind is DocType.INVOICE:
        doc.items = _items(rows)
    if "issuer" not in doc.fields:
        _letterhead(doc, title, put)
    return doc


def _phrases(doc: DocumentData, pages: list[str], put) -> None:  # type: ignore[no-untyped-def]
    allowed = {f.name for f in fields_for(doc.doc_type)}
    for n, page in enumerate(pages, start=1):
        for line in page.split("\n"):
            t = fold(line)
            if "on_board" in allowed and re.search(r"(?:SHIPPED|LADEN|LOADED|CLEAN)\s+ON\s+BOARD", t):
                put("on_board", "yes", line, n)
                if d := re.search(r"(?:SHIPPED|LADEN|LOADED)\s+ON\s+BOARD(.*)", t):
                    if parse_date(d[1]):
                        put("on_board_date", d[1].strip(" :,.-"), line, n)
            if "freight" in allowed and re.search(r"FREIGHT\s+(?:PRE-?PAID|COLLECT|PAYABLE\s+AT\s+DESTINATION)", t):
                put("freight", line, line, n)
            if "endorsement" in allowed and re.search(
                r"BLANK\s+ENDORSED|ENDORSED\s+IN\s+BLANK|PAY\s+TO\s+THE\s+ORDER\s+OF", t
            ):
                put("endorsement", line, line, n)
            if re.search(r"\bWE\s+(?:HEREBY\s+)?(?:CERTIFY|DECLARE|CONFIRM)\b|\bTHIS\s+IS\s+TO\s+CERTIFY\b", t):
                put("certified_text", line, line, n)
            if re.search(r"^\W*(?:SIGNED|SGD\.?|\(SIGNED\)|/S/)", t):
                put("signed", "yes", line, n)
    if "on_board" in allowed and "on_board" not in doc.fields:
        if m := re.search(r"[^\n]*RECEIVED\s+(?:FOR\s+SHIPMENT|IN\s+APPARENT\s+GOOD)[^\n]*", fold(doc.text)):
            put("on_board", "no", m.group(), 1)
    if "signatory" in doc.fields and "signed" not in doc.fields:
        put("signed", "yes", doc.fields["signatory"].value, doc.fields["signatory"].page or 1)
    if doc.doc_type in MARINE and doc.fields.get("on_board_date") and "on_board" not in doc.fields:
        put("on_board", "yes", doc.fields["on_board_date"].quote or "", 1)


def _letterhead(doc: DocumentData, title: str, put) -> None:  # type: ignore[no-untyped-def]
    """The block above the title is usually the issuer's name and address."""
    if doc.doc_type in TRANSPORT or doc.doc_type is DocType.DRAFT:
        return
    head: list[str] = []
    for line in doc.text.split("\n"):
        s = line.strip()
        if s and s == title:
            break
        if not s:
            if head:
                break
            continue
        if ":" in s:
            return
        head.append(s)
    else:
        return
    if head and len(head) <= 6:
        put("issuer", "\n".join(head), "\n".join(head), 1)


def split_pages(pages: list[str]) -> list[tuple[int, int, DocType]]:
    """Find where one document ends and the next begins in a file that holds several."""
    parts: list[tuple[int, int, DocType]] = []
    for n, page in enumerate(pages, start=1):
        kind, title = _title_of([page])
        first_page = bool(title) and not re.search(r"\b(?:PAGE|SHEET)\s*:?\s*(?:[2-9]|\d\d)\b", fold(page))
        if not parts or (first_page and (kind is not DocType.OTHER or title)):
            parts.append((n, n, kind))
        else:
            start, _, k = parts[-1]
            parts[-1] = (start, n, k)
    return parts
