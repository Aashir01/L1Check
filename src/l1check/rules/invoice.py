"""The commercial invoice and the draft: UCP 600 arts. 18 and 30."""

from __future__ import annotations

import re
from decimal import Decimal

from ..fields import DocType
from ..models import DocumentData
from ..parsing.values import (
    COUNTED_UNITS,
    Money,
    Quantity,
    fmt_decimal,
    normal_unit,
    parse_amount_words,
    parse_money,
    parse_number,
    parse_quantity,
    to_kg,
)
from ..textmatch import Comparison, Match, compare_party, compare_place, find_words, tokens
from .base import Check, rule

INCOTERM = re.compile(
    r"\b(EXW|FCA|FAS|FOB|CFR|C\s?&\s?F|CNF|CIF|CPT|CIP|DAP|DPU|DDP|DAT)\b[\s,:]*([A-Z][A-Z .,'()-]*?)?"
    r"(?=\s*(?:\(?\s*(?:AS\s+PER\s+)?INCOTERMS?|\d|\n|;|\.(?:\s|$)|,\s*(?:PACK|ORIGIN|AS)|$))"
)
_PRICE = re.compile(r"\b([A-Z]{3}|US\$|\$)\s*([\d.,]*\d)\s*(?:PER|/)\s*(?:1\s*)?([A-Z/]+(?:\s+TONS?)?)")
_QTY = re.compile(r"(?<![\d.,A-Z/-])(\d[\d.,]*\d|\d)\s*\(?\s*(M/T|METRIC\s+TONS?|[A-Z]{1,9})\b")
_REFERENCE = re.compile(
    r"\bAS\s+PER\s+(?!INCOTERMS).+|\b(?:PROFORMA|PRO-FORMA|SALES\s+CONTRACT|PURCHASE\s+ORDER|INDENT)\b.+"
)


def trade_term(text: str) -> tuple[str, str] | None:
    m = INCOTERM.search(re.sub(r"[ \t]+", " ", text.upper()))
    if not m:
        return None
    term = {"C&F": "CFR", "C & F": "CFR", "CNF": "CFR"}.get(m[1], m[1])
    return term, (m[2] or "").strip(" ,.-")


def goods_quantities(text: str) -> list[Quantity]:
    t = _PRICE.sub(" ", text.upper())
    out = []
    for m in _QTY.finditer(t):
        unit = "MT" if m[2].startswith("METRIC") else normal_unit(m[2])
        n = parse_number(m[1])
        if unit and n is not None:
            out.append(Quantity(n, unit))
    return out


@rule("IN-01", "The invoice is a final invoice", "UCP 600 art. 18", "ISBP 745 C1",
      about="A document titled provisional or pro forma is not a commercial invoice.")  # fmt: skip
def title(c: Check) -> None:
    for inv in c.case.invoices:
        t = (inv.get("title") or "").upper()
        if re.search(r"PRO\s*-?\s*FORMA|PROVISIONAL", t):
            c.bad(
                "A provisional or pro forma invoice is not acceptable.",
                inv,
                expected="Commercial invoice",
                found=inv.get("title"),
                fix="Present a final commercial invoice.",
            )
        elif t:
            c.ok("The title is acceptable.", inv, found=inv.get("title"))


def _party(c: Check, doc: DocumentData, field: str, what: str, expected: str, role: str) -> None:
    found = doc.get(field)
    if not expected:
        c.review(f"The name of {role} was not read from the credit.", doc)
    elif not found:
        c.unread(what, doc)
    else:
        result = compare_party(expected, found)
        if result.match is Match.SAME:
            c.ok(f"{what} is {role} as named in the credit.", doc, expected=expected, found=found)
        elif result.match is Match.TYPO:
            c.warn(f"{what} differs slightly from {role} in the credit. A spelling slip is not a discrepancy, but a bank may argue.",
                   doc, expected=expected, found=found, cites=["ISBP 745 A23"], fix="Use the name exactly as it stands in the credit.")  # fmt: skip
        else:
            c.bad(
                f"{what} is not {role} named in the credit.",
                doc,
                expected=expected,
                found=found,
                fix="Use the name exactly as it stands in the credit.",
            )


@rule(
    "IN-02",
    "Issued by the beneficiary",
    "UCP 600 art. 18(a)(i)",
    about="The invoice must appear to come from the beneficiary.",
)
def issued_by(c: Check) -> None:
    for inv in c.case.invoices:
        _party(c, inv, "issuer", "The issuer", c.credit.beneficiary, "the beneficiary")


@rule(
    "IN-03",
    "Made out to the applicant",
    "UCP 600 art. 18(a)(ii)",
    about="The invoice must be made out in the applicant's name.",
)
def made_out_to(c: Check) -> None:
    for inv in c.case.invoices:
        _party(c, inv, "buyer", "The buyer", c.credit.applicant, "the applicant")


@rule(
    "IN-04",
    "Same currency as the credit",
    "UCP 600 art. 18(a)(iii)",
    about="The invoice must be in the currency of the credit.",
)
def currency(c: Check) -> None:
    for inv in c.case.invoices:
        total = inv.money_of("total_amount")
        if not total:
            c.unread("The invoice total", inv)
        elif not total.currency:
            c.unread("The invoice currency", inv)
        elif not c.credit.currency:
            c.review("The currency of the credit was not read.", inv, found=total.currency)
        elif total.currency == c.credit.currency:
            c.ok("The currency matches.", inv, expected=c.credit.currency, found=total.currency)
        else:
            c.bad(
                "The invoice is in another currency.",
                inv,
                expected=c.credit.currency,
                found=total.currency,
                fix="Reissue the invoice in the currency of the credit.",
            )


@rule("IN-05", "Not more than the credit amount", "UCP 600 art. 18(b)", "UCP 600 art. 30(a)",
      about="Compares the amount claimed with the credit, counting tolerance and earlier drawings.")  # fmt: skip
def overdrawn(c: Check) -> None:
    limit, claimed, invoiced = c.credit.max_amount, c.case.claimed, c.case.invoice_total
    if limit is None or claimed is None:
        c.review("The amount claimed or the credit amount could not be read.", *c.case.invoices)
        return
    if invoiced is None:
        c.review("The invoice total could not be read.", *c.case.invoices)
        return
    available = limit - c.case.drawn_to_date
    want = Money(available, c.credit.currency)
    if claimed.amount > available:
        over = Money(claimed.amount - available, c.credit.currency)
        c.bad(f"The credit is overdrawn by {over}.", *c.case.invoices, expected=f"up to {want}", found=claimed,
              fix="Reduce the drawing, or ask for an amendment that raises the amount.")  # fmt: skip
    elif invoiced.amount > available:
        c.warn("The invoice is for more than the credit, although the amount claimed is not. A bank may accept that, but does not have to.",
               *c.case.invoices, expected=f"up to {want}", found=invoiced)  # fmt: skip
    else:
        c.ok("The amount is within the credit.", *c.case.invoices, expected=f"up to {want}", found=claimed)


@rule("IN-06", "Not a short drawing", "UCP 600 art. 31", "UCP 600 art. 30(c)",
      about="When partial shipments are barred, drawing less than the credit needs a reason.")  # fmt: skip
def short_drawn(c: Check) -> None:
    # The invoice shows how much of the credit is used, also when the draft is for only part of it.
    drawn = c.case.invoice_total or c.case.claimed
    if c.credit.partial_shipment != "not_allowed" or c.credit.amount is None or not drawn:
        return
    minus = c.credit.tolerance_minus
    pct = minus if minus is not None else Decimal(10 if c.credit.amount_about else 5)
    floor = c.credit.amount * (1 - pct / 100)
    if drawn.amount >= c.credit.amount:
        c.ok("The full amount is drawn.", *c.case.invoices, found=drawn)
    elif drawn.amount >= floor:
        c.ok(f"Drawn below the credit amount but within {fmt_decimal(pct)}%. The full quantity must have been shipped at the full unit price.",
             *c.case.invoices, expected=f"at least {Money(floor, c.credit.currency)}", found=drawn)  # fmt: skip
    else:
        c.bad("Short drawing. Partial shipments are not allowed and the amount is below the permitted minimum.", *c.case.invoices,
              expected=f"at least {Money(floor, c.credit.currency)}", found=drawn, cites=["UCP 600 art. 30(c)", "Field 43P"])  # fmt: skip


def _invoice_goods(inv: DocumentData) -> str:
    return "\n".join(
        filter(
            None,
            [inv.get("goods_description"), *(i.description for i in inv.items), inv.get("origin"), inv.get("marks")],
        )
    )


def _goods_words(text: str) -> str:
    """The description itself, without quantities, prices and trade terms, which have their own rules."""
    t = text.upper()
    t = _PRICE.sub(" ", t)
    t = INCOTERM.sub(" ", t)
    t = re.sub(r"\(?\s*(?:AS\s+PER\s+)?INCOTERMS?\s*(?:®|\(R\))?\s*(?:\d{4})?\s*\)?", " ", t)
    t = re.sub(
        r"(?:\+/-|PLUS\s*/?\s*(?:OR\s*)?MINUS)\s*\d+\s*(?:%|PCT|PERCENT)|\b\d+\s*(?:%|PCT)\s*MORE\s+OR\s+LESS", " ", t
    )
    t = _QTY.sub(lambda m: " " if normal_unit(m[2]) or m[2].startswith("METRIC") else m[0], t)
    return re.sub(
        r"\b(?:TOTAL|QUANTITY|QTY|UNIT\s+PRICE|PRICE|AMOUNT|GOODS|DESCRIPTION|COMMODITY|TRADE\s+TERMS?|DELIVERY\s+TERMS?|PACKING|PACKED|PER)\b\s*:?",
        " ",
        t,
    )


def _swapped_words(core: str, description: str) -> list[str]:
    """Words of the credit that the main description replaces with others: 'polyester' where the credit says 'cotton'."""
    gone = find_words(core, description).missing
    extra = find_words(_goods_words(description), core).missing
    kept = len(set(tokens(core))) - len(gone)
    # A description that shares little with the credit is a heading. The item lines then carry the goods.
    return gone if gone and extra and kept >= 2 * len(gone) else []


@rule("IN-07", "Goods described as in the credit", "UCP 600 art. 18(c)",
      about="The invoice description must correspond with field 45A. Extra detail is fine, a different kind of goods is not.")  # fmt: skip
def goods(c: Check) -> None:
    if not c.credit.goods:
        return
    wanted = _goods_words(c.credit.goods)
    refs = " ".join(m.group() for m in _REFERENCE.finditer(wanted))
    core = _REFERENCE.sub(" ", wanted)
    for inv in c.case.invoices:
        found = _invoice_goods(inv)
        if not found.strip():
            c.unread("The description of goods", inv)
            continue
        everything = f"{found}\n{inv.all_text}"
        result: Comparison = find_words(core, found)
        if result.match is Match.DIFFERENT:
            # Words printed elsewhere on the invoice (a packing line, say) still count as being on it.
            elsewhere = find_words(" ".join(result.missing), everything)
            result = Comparison(elsewhere.match, elsewhere.missing, result.typos + elsewhere.typos)
        downgraded = [w for w in ("USED", "SECOND HAND", "SECONDHAND", "REFURBISHED", "RECONDITIONED", "REBUILT", "SCRAP", "REJECT")
                      if re.search(rf"\b{w}\b", found.upper()) and not re.search(rf"\b{w}\b", c.credit.goods.upper())]  # fmt: skip
        if downgraded:
            c.bad(
                f"The invoice calls the goods '{downgraded[0].lower()}'. The credit does not.",
                inv,
                expected=c.credit.goods,
                found=found,
            )
        elif result.match is Match.DIFFERENT:
            c.bad(f"The description does not correspond with the credit. Not on the invoice: {', '.join(result.missing)}.", inv,
                  expected=c.credit.goods, found=found, fix="Copy the description of goods from field 45A.")  # fmt: skip
        elif swapped := _swapped_words(core, inv.get("goods_description") or ""):
            c.review(f"The main description lacks {', '.join(swapped)}, which only appears elsewhere on the invoice. Check that the two agree.", inv,
                     expected=c.credit.goods, found=found, fix="Copy the description of goods from field 45A.")  # fmt: skip
        elif result.match is Match.TYPO:
            pairs = "; ".join(f"{a} / {b}" for a, b in result.typos)
            c.warn(f"The description matches apart from spelling: {pairs}.", inv, expected=c.credit.goods, found=found, cites=["UCP 600 art. 18(c)", "ISBP 745 A23"],
                   fix="Copy the spelling used in the credit.")  # fmt: skip
        else:
            c.ok("The description corresponds with the credit.", inv, expected=c.credit.goods, found=found)
        if refs:
            r = find_words(refs, everything, ignore={"DATED", "DATE", "AS", "PER"})
            if r.match is Match.DIFFERENT:
                c.warn("The credit's description refers to another document and the invoice does not repeat the reference.", inv,
                       expected=refs.strip(), fix="Add the reference to the invoice.")  # fmt: skip


def _comparable(a: Quantity, b: Quantity) -> tuple[Decimal, Decimal] | None:
    if a.unit == b.unit or b.unit is None:
        return a.amount, b.amount
    ka, kb = to_kg(a), to_kg(b)
    return (ka, kb) if ka is not None and kb is not None else None


def _invoice_quantity(inv: DocumentData, unit: str | None) -> Quantity | None:
    stated = inv.quantity_of("quantity")
    if stated and (
        stated.unit is None
        or stated.unit == unit
        or (unit in ("KG", "MT", "LB", "G") and stated.unit in ("KG", "MT", "LB", "G"))
    ):
        return stated
    qs = [parse_quantity(i.quantity) for i in inv.items]
    if qs and all(q and (q.unit == unit or q.unit is None) for q in qs):
        return Quantity(sum((q.amount for q in qs if q), Decimal(0)), unit)
    return stated


@rule("IN-08", "Quantity", "UCP 600 art. 30(a)", "UCP 600 art. 30(b)",
      about="About means 10%. Goods sold by weight or measure get 5% unless the credit says otherwise. Counted goods get none.")  # fmt: skip
def quantity(c: Check) -> None:
    wanted = goods_quantities(c.credit.goods)
    if not wanted or not c.case.invoices:
        return
    if len(wanted) > 1:
        for inv in c.case.invoices:
            have = goods_quantities(inv.all_text) + [q for i in inv.items if (q := parse_quantity(i.quantity))]
            missing = [q for q in wanted if not any(h.amount == q.amount and h.unit in (q.unit, None) for h in have)]
            if missing:
                c.review("The credit gives several quantities and not all of them are on the invoice. Compare them line by line.", inv,
                         expected=", ".join(map(str, wanted)), found=", ".join(map(str, have)) or None)  # fmt: skip
            else:
                c.ok("Every quantity in the credit is on the invoice.", inv, expected=", ".join(map(str, wanted)))
        return
    want = wanted[0]
    got = [_invoice_quantity(i, want.unit) for i in c.case.invoices]
    if any(q is None for q in got):
        c.review("The invoice quantity was not read.", *c.case.invoices, expected=want)
        return
    pairs = [_comparable(want, q) for q in got if q]
    if any(p is None for p in pairs):
        c.review(
            "The credit and the invoice use different units of quantity.",
            *c.case.invoices,
            expected=want,
            found=", ".join(map(str, got)),
        )
        return
    target = next(p[0] for p in pairs if p)
    total = sum((p[1] for p in pairs if p), Decimal(0))
    text = c.credit.goods.upper()
    stated = re.search(
        r"(?:\+/-|\+\s*OR\s*-|PLUS\s*/?\s*(?:OR\s*)?MINUS)\s*(\d{1,2})|(\d{1,2})\s*(?:%|PCT)\s*(?:MORE\s+OR\s+LESS|\+/-)",
        text,
    )
    cond = next((x for x in c.credit.conditions if x.kind == "tolerance" and x.value), None)
    if stated:
        pct, why = Decimal(stated[1] or stated[2]), "stated in the description of goods"
    elif cond and cond.value and re.search(r"QUANTITY|QTY", cond.text.upper()):
        pct, why = Decimal(cond.value), "stated in field 47A"
    elif re.search(r"\b(?:ABOUT|APPROX\w*)\b", text):
        pct, why = Decimal(10), "because the credit says about or approximately"
    elif want.unit in COUNTED_UNITS:
        pct, why = Decimal(0), "because the credit counts packing units or items"
    else:
        pct, why = Decimal(5), "for goods sold by weight or measure"
    low, high = target * (1 - pct / 100), target * (1 + pct / 100)
    found = ", ".join(map(str, got))
    if total > high:
        c.bad(
            f"More goods than the credit allows. The tolerance is {fmt_decimal(pct)}% {why}.",
            *c.case.invoices,
            expected=want,
            found=found,
        )
    elif total < low and c.credit.partial_shipment == "not_allowed":
        c.bad(
            f"Short shipment, and partial shipments are not allowed. The tolerance is {fmt_decimal(pct)}% {why}.",
            *c.case.invoices,
            expected=want,
            found=found,
        )
    elif total < low:
        c.ok(
            "Less than the full quantity. The credit does not bar partial shipments.",
            *c.case.invoices,
            expected=want,
            found=found,
            cites=["UCP 600 art. 31(a)"],
        )
    else:
        c.ok(
            f"The quantity is right. The tolerance is {fmt_decimal(pct)}% {why}.",
            *c.case.invoices,
            expected=want,
            found=found,
        )


@rule(
    "IN-09",
    "Unit price",
    "UCP 600 art. 18(c)",
    about="A unit price stated in the credit must be the one on the invoice.",
)
def unit_price(c: Check) -> None:
    prices = [
        (parse_money(f"{m[1]} {m[2]}"), re.sub(r"\s+", " ", m[3])) for m in _PRICE.finditer(c.credit.goods.upper())
    ]
    if len(prices) != 1 or prices[0][0] is None:
        if prices:
            c.review(
                "The credit states several unit prices. Compare them with the invoice.",
                *c.case.invoices,
                expected=", ".join(f"{p} per {u}" for p, u in prices),
            )
        return
    want, unit = prices[0]
    assert want is not None
    for inv in c.case.invoices:
        text = inv.get("unit_price")
        found = [parse_money(text)] if text else [parse_money(i.unit_price) for i in inv.items if i.unit_price]
        found = [f for f in found if f]
        if not found:
            c.unread("The unit price", inv)
            continue
        m = re.search(r"(?:PER|/)\s*([A-Z/]+)", (text or "").upper())
        a, b = normal_unit(unit.split()[0]), normal_unit(m[1]) if m else None
        if a and b and a != b:
            c.review("The unit prices are quoted for different units.", inv, expected=f"{want} per {unit}", found=text)
        elif all(f.amount == want.amount for f in found if f):
            c.ok("The unit price matches.", inv, expected=f"{want} per {unit}", found=found[0])
        else:
            c.bad(
                "The unit price differs from the credit.",
                inv,
                expected=f"{want} per {unit}",
                found=", ".join(str(f) for f in found),
                fix="Use the unit price stated in the credit.",
            )


@rule("IN-10", "Trade term", "UCP 600 art. 18(c)", "ISBP 745 C",
      about="An Incoterm stated in the credit must appear on the invoice, with its place.")  # fmt: skip
def incoterm(c: Check) -> None:
    want = trade_term(c.credit.goods)
    if not want:
        return
    for inv in c.case.invoices:
        source = inv.get("trade_term") or _invoice_goods(inv)
        got = trade_term(source) or trade_term(inv.all_text)
        if not got:
            c.bad(
                "The trade term in the credit is not on the invoice.",
                inv,
                expected=" ".join(want).strip(),
                fix="Add the trade term.",
            ) if inv.text else c.unread("The trade term", inv)
        elif got[0] != want[0]:
            c.bad(
                "The trade term differs from the credit.",
                inv,
                expected=" ".join(want).strip(),
                found=" ".join(got).strip(),
                fix="Use the trade term stated in the credit.",
            )
        elif want[1] and got[1] and compare_place(want[1], got[1]).match is Match.DIFFERENT:
            c.bad("The trade term names a different place.", inv, expected=" ".join(want), found=" ".join(got))
        elif (y := re.search(r"INCOTERMS?\D{0,4}(\d{4})", c.credit.goods.upper())) and y[1] not in tokens(inv.all_text):
            c.bad(f"The credit names Incoterms {y[1]} as the source of the trade term. The invoice does not.", inv, expected=f"{want[0]} {want[1]} Incoterms {y[1]}",
                  found=" ".join(got).strip(), fix=f"Write the trade term with 'Incoterms {y[1]}'.")  # fmt: skip
        else:
            c.ok("The trade term matches.", inv, expected=" ".join(want).strip(), found=" ".join(got).strip())


@rule("IN-11", "Invoice arithmetic", "ISBP 745 A22",
      about="Banks do not check detailed calculations, but an invoice that does not add up invites questions.")  # fmt: skip
def arithmetic(c: Check) -> None:
    for inv in c.case.invoices:
        total = inv.money_of("total_amount")
        rows = [(parse_quantity(i.quantity), parse_money(i.unit_price), parse_money(i.amount), i) for i in inv.items]
        problems = []
        for q, p, a, item in rows:
            if q and p and a and abs(q.amount * p.amount - a.amount) > Decimal("0.5"):
                problems.append(
                    f"{item.quantity} at {item.unit_price} is {q.amount * p.amount:,.2f}, not {item.amount}"
                )
        amounts = [a.amount for _, _, a, _ in rows if a]
        if total and amounts and len(amounts) == len(rows) and abs(sum(amounts) - total.amount) > Decimal("0.5"):
            problems.append(f"the lines add up to {sum(amounts):,.2f}, not {total}")
        stated = inv.quantity_of("quantity")
        counts = [q for q, _, _, _ in rows if q]
        if stated and counts and len(counts) == len(rows) and {q.unit for q in counts} == {stated.unit}:
            shipped = sum((q.amount for q in counts), Decimal(0))
            if shipped != stated.amount:
                problems.append(f"the lines add up to {Quantity(shipped, stated.unit)}, not {stated}")
        if problems:
            c.warn("The figures do not add up: " + "; ".join(problems) + ". Freight, insurance or a discount on its own line would explain a difference in the total.",
                   inv, fix="Correct the figures or show the adjustment.")  # fmt: skip
        elif amounts and total:
            c.ok("The lines add up to the total.", inv, found=total)


# --- drafts ------------------------------------------------------------------------------------------


@rule("DR-01", "Draft presented when the credit calls for one", "UCP 600 art. 6(b)", "ISBP 745 B",
      about="Field 42C or 46A asks for a draft.")  # fmt: skip
def draft_present(c: Check) -> None:
    in_46a = any(DocType.DRAFT in r.doc_types for r in c.credit.requirements)
    if c.credit.draft_tenor and not in_46a and not c.case.of(DocType.DRAFT):
        c.bad(
            "The credit calls for a draft and none was presented.",
            expected=c.credit.draft_tenor,
            fix="Draw a draft as field 42C describes.",
        )
    elif c.case.of(DocType.DRAFT):
        c.ok("A draft was presented.", *c.case.of(DocType.DRAFT))


@rule(
    "DR-02", "Draft amount in words and figures", "ISBP 745 B", about="The amount in words and in figures must agree."
)
def draft_words(c: Check) -> None:
    for d in c.case.of(DocType.DRAFT):
        figures, words = d.money_of("draft_amount"), parse_amount_words(d.get("amount_words"))
        if not figures:
            c.unread("The amount", d)
        elif words is None:
            c.review(
                "The amount in words was not read, so it could not be compared with the figures.",
                d,
                found=d.get("amount_words"),
            )
        elif words == figures.amount:
            c.ok("Words and figures agree.", d, found=figures)
        else:
            c.bad(
                "The amount in words is not the amount in figures.",
                d,
                expected=figures,
                found=f"{d.get('amount_words')} ({words:,.2f})",
                fix="Redraw the draft.",
            )


@rule("DR-03", "Draft agrees with the invoice", "UCP 600 art. 18(b)", "ISBP 745 B",
      about="The draft should be drawn for the invoice value, in the currency of the credit.")  # fmt: skip
def draft_amount(c: Check) -> None:
    total = c.case.invoice_total
    for d in c.case.of(DocType.DRAFT):
        m = d.money_of("draft_amount")
        if not m or not total:
            continue
        if m.currency and c.credit.currency and m.currency != c.credit.currency:
            c.bad("The draft is in another currency.", d, expected=c.credit.currency, found=m.currency)
        elif m.amount == total.amount:
            c.ok("The draft is for the invoice value.", d, found=m)
        elif any(
            int(p) < 100 for p in re.findall(r"\b(\d{1,3})\s*(?:%|PCT|PERCENT)", c.credit.tags.get("42C", "").upper())
        ):
            c.review(
                "The draft is for part of the invoice value, as field 42C may intend.",
                d,
                expected=c.credit.draft_tenor,
                found=f"{m} of {total}",
            )
        else:
            c.bad(
                "The draft is not for the invoice value.",
                d,
                expected=total,
                found=m,
                fix="Draw the draft for the invoice total.",
            )


@rule("DR-04", "Draft drawn by the beneficiary on the right party", "UCP 600 art. 6(c)", "ISBP 745 B",
      about="Drawer is the beneficiary. Drawee is whoever field 42a names.")  # fmt: skip
def draft_parties(c: Check) -> None:
    for d in c.case.of(DocType.DRAFT):
        drawer = d.get("drawer") or d.get("signatory") or d.get("issuer")
        if not drawer:
            c.unread("The drawer", d)
        elif compare_party(c.credit.beneficiary, drawer).match is Match.DIFFERENT:
            c.bad("The draft is not drawn by the beneficiary.", d, expected=c.credit.beneficiary, found=drawer)
        else:
            c.ok("Drawn by the beneficiary.", d, found=drawer)
        if not c.credit.drawee:
            continue
        drawee = d.get("drawee")
        if not drawee:
            c.unread("The drawee", d)
        elif (
            re.fullmatch(r"[A-Z]{6}[A-Z0-9]{2}([A-Z0-9]{3})?", c.credit.drawee.strip())
            and c.credit.drawee.strip()[:8] not in drawee.upper()
        ):
            c.review(
                "The credit names the drawee by its SWIFT code. Check that the draft is drawn on that bank.",
                d,
                expected=c.credit.drawee,
                found=drawee,
            )
        elif compare_party(c.credit.drawee, drawee).match is Match.DIFFERENT:
            c.bad(
                "The draft is drawn on the wrong party.",
                d,
                expected=c.credit.drawee,
                found=drawee,
                fix="Draw it on the party in field 42a.",
            )
        else:
            c.ok("Drawn on the party the credit names.", d, found=drawee)


@rule("DR-05", "Draft tenor", "UCP 600 art. 3", "ISBP 745 B", about="The draft must be payable when field 42C says.")
def draft_tenor(c: Check) -> None:
    want = c.credit.draft_tenor.upper()
    if not want:
        return
    for d in c.case.of(DocType.DRAFT):
        got = (d.get("tenor") or "").upper()
        if not got:
            c.unread("The tenor", d)
            continue
        days_w, days_g = re.search(r"(\d+)\s*DAYS?", want), re.search(r"(\d+)\s*DAYS?", got)
        sight_w, sight_g = "SIGHT" in want and not days_w, "SIGHT" in got and not days_g
        if (sight_w and sight_g) or (
            days_w
            and days_g
            and days_w[1] == days_g[1]
            and find_words(
                want, got, ignore={"DRAFTS", "FOR", "PCT", "INVOICE", "VALUE", "100", "FULL", "FROM", "AFTER", "DATE"}
            ).match
            is not Match.DIFFERENT
        ):
            c.ok("The tenor matches.", d, expected=c.credit.draft_tenor, found=d.get("tenor"))
        elif sight_w != sight_g or (days_w and days_g and days_w[1] != days_g[1]):
            c.bad(
                "The tenor differs from the credit.",
                d,
                expected=c.credit.draft_tenor,
                found=d.get("tenor"),
                fix="Redraw the draft with the tenor in field 42C.",
            )
        else:
            c.review(
                "Compare the tenor with field 42C. A maturity date must be workable from the draft itself.",
                d,
                expected=c.credit.draft_tenor,
                found=d.get("tenor"),
            )
