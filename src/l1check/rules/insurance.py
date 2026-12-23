"""Insurance documents: UCP 600 art. 28."""

from __future__ import annotations

import re
from decimal import Decimal

from ..fields import DocType
from ..parsing.requirements import named_risks
from ..parsing.values import Money, fmt_decimal
from ..textmatch import Match, compare_party, compare_place, find_country, find_words, fold
from .base import Check, rule


@rule("IS-01", "Policy, certificate or declaration", "UCP 600 art. 28(c)", "UCP 600 art. 28(d)",
      about="A cover note is never acceptable. A policy may stand in for a certificate, not the other way round.")  # fmt: skip
def kind(c: Check) -> None:
    for doc in c.case.of(DocType.INSURANCE):
        title = fold(doc.get("title") or "")
        req = c.case.requirement_of(doc)
        want = fold(req.text) if req else ""
        if re.search(r"COVER\s*NOTE", title):
            c.bad(
                "A cover note is not acceptable.",
                doc,
                found=doc.get("title"),
                fix="Get a policy or certificate from the insurer.",
            )
        elif (
            "POLICY" in want
            and not re.search(r"CERTIFICATE|DECLARATION", want)
            and "POLICY" not in title
            and re.search("CERTIFICATE|DECLARATION", title)
        ):
            c.bad(
                "The credit asks for a policy and a certificate was presented.",
                doc,
                expected="Insurance policy",
                found=doc.get("title"),
            )
        elif title:
            c.ok("The type of insurance document is acceptable.", doc, found=doc.get("title"))


@rule("IS-02", "Signed by the insurer or its agent", "UCP 600 art. 28(a)",
      about="An insurance company, an underwriter, or an agent or proxy for one of them must sign.")  # fmt: skip
def signature(c: Check) -> None:
    for doc in c.case.of(DocType.INSURANCE):
        who = doc.get("signatory")
        if doc.bool_of("signed") is False:
            c.bad("The insurance document is not signed.", doc, fix="Have the insurer or its agent sign it.")
        elif not who:
            c.review("Check the signature: it must be the insurer, an underwriter, or an agent or proxy for one.", doc)
        elif re.search(r"\bBROKERS?\b", fold(who)) and not re.search(r"AGENT|PROXY|BEHALF", fold(who)):
            c.bad(
                "It is signed by a broker that does not claim to act for the insurer.",
                doc,
                found=who,
                fix="Have it signed for the insurer.",
            )
        else:
            c.ok("Signed.", doc, found=who)


@rule("IS-03", "Cover starts no later than shipment", "UCP 600 art. 28(e)",
      about="The document must be dated by the shipment date unless it says cover took effect by then.")  # fmt: skip
def dated(c: Check) -> None:
    shipped = c.case.shipped_on
    for doc in c.case.of(DocType.INSURANCE):
        issued, effective = doc.date_of("date"), doc.date_of("effective_date")
        if not issued and not effective:
            c.unread("The date", doc)
        elif not shipped:
            c.review("No shipment date could be established to compare with.", doc, found=issued)
        elif issued and issued <= shipped:
            c.ok("Dated on or before shipment.", doc, expected=f"on or before {shipped}", found=issued)
        elif effective and effective <= shipped:
            c.ok(
                "Dated after shipment, but cover is stated to be effective from an earlier date.",
                doc,
                expected=f"on or before {shipped}",
                found=effective,
            )
        else:
            c.bad("The insurance is dated after shipment and does not say cover started earlier.", doc, expected=f"on or before {shipped}", found=issued or effective,
                  fix="Ask the insurer to state that cover is effective from a date no later than shipment.")  # fmt: skip


@rule("IS-04", "Insured for enough, in the right currency", "UCP 600 art. 28(f)(i)", "UCP 600 art. 28(f)(ii)",
      about="At least 110% of the CIF or CIP value, or the percentage the credit gives, in the credit's currency.")  # fmt: skip
def amount(c: Check) -> None:
    for doc in c.case.of(DocType.INSURANCE):
        insured = doc.money_of("insured_amount")
        if not insured:
            c.unread("The insured amount", doc)
            continue
        if not insured.currency:
            c.unread("The currency of the insured amount", doc)
        elif not c.credit.currency:
            c.review("The currency of the credit was not read.", doc, found=insured)
            continue
        elif insured.currency != c.credit.currency:
            c.bad(
                "The insurance is in another currency.",
                doc,
                expected=c.credit.currency,
                found=insured.currency,
                cites=["UCP 600 art. 28(f)(i)"],
            )
            continue
        req = c.case.requirement_of(doc)
        pct = req.insurance_percent if req and req.insurance_percent else Decimal(110)
        bases = [m.amount for m in (c.case.invoice_total, c.case.claimed) if m]
        if not bases:
            c.review("The invoice value was not read, so the insured amount could not be checked.", doc, found=insured)
            continue
        need = (max(bases) * pct / 100).quantize(Decimal("0.01"))
        if insured.amount >= need:
            c.ok(
                f"Insured for at least {fmt_decimal(pct)}% of the invoice value.",
                doc,
                expected=f"at least {Money(need, c.credit.currency)}",
                found=insured,
            )
        else:
            c.bad(f"Insured for less than {fmt_decimal(pct)}% of the invoice value.", doc, expected=f"at least {Money(need, c.credit.currency)}", found=insured,
                  fix="Ask the insurer to raise the sum insured by endorsement.")  # fmt: skip


@rule("IS-05", "Risks the credit asks for", "UCP 600 art. 28(g)", "UCP 600 art. 28(h)",
      about="Each clause named in field 46A must be on the insurance document. Exclusion clauses are allowed.")  # fmt: skip
def risks(c: Check) -> None:
    for doc in c.case.of(DocType.INSURANCE):
        req = c.case.requirement_of(doc)
        if not req or not req.insurance_risks:
            continue
        text = f"{doc.get('risks') or ''}\n{doc.text}"
        have = set(named_risks(text))
        missing = [r for r in req.insurance_risks if r not in have]
        if not missing:
            c.ok(
                "Every risk the credit names is covered.",
                doc,
                expected=", ".join(req.insurance_risks),
                found=doc.get("risks"),
            )
        elif doc.get("risks") or doc.text:
            c.bad(
                f"Not covered: {', '.join(missing)}.",
                doc,
                expected=", ".join(req.insurance_risks),
                found=doc.get("risks"),
                fix="Ask the insurer to add the cover.",
            )
        else:
            c.unread("The risks covered", doc)


@rule("IS-06", "Cover spans the whole journey", "UCP 600 art. 28(f)(iii)",
      about="Cover must run at least from the place of shipment to the place of discharge or final destination.")  # fmt: skip
def journey(c: Check) -> None:
    start = c.credit.place_of_receipt or c.credit.port_of_loading
    end = c.credit.final_destination or c.credit.port_of_discharge
    for doc in c.case.of(DocType.INSURANCE):
        for want, names, label in (
            (start, ("place_of_receipt", "port_of_loading"), "start"),
            (end, ("final_destination", "port_of_discharge"), "end"),
        ):
            got = [v for n in names if (v := doc.get(n))]
            if not want:
                continue
            if not got:
                c.unread(f"The {label} of the insured voyage", doc)
            elif (
                any(compare_place(want, g).match is not Match.DIFFERENT for g in got)
                or find_words(want, doc.text).match is Match.SAME
            ):
                c.ok(f"The insured voyage covers the {label} of the journey.", doc, expected=want, found=got[0])
            else:
                c.bad(
                    f"The insured voyage does not cover the {label} of the journey.",
                    doc,
                    expected=want,
                    found=", ".join(got),
                    fix="Ask the insurer to correct the voyage.",
                )


@rule(
    "IS-07",
    "All originals of the insurance document",
    "UCP 600 art. 28(b)",
    about="If it says more than one original was issued, all must be presented.",
)
def originals(c: Check) -> None:
    for doc in c.case.of(DocType.INSURANCE):
        issued, have = doc.int_of("originals_issued"), doc.originals_presented
        if not issued:
            continue
        if have is None:
            c.review("Enter how many originals are being presented.", doc, expected=str(issued))
        elif have < issued:
            c.bad(
                "Not every original was presented.",
                doc,
                expected=str(issued),
                found=str(have),
                fix="Present every original.",
            )
        else:
            c.ok("Every original was presented.", doc, expected=str(issued), found=str(have))


@rule("IS-08", "Assured, endorsement and claims", "ISBP 745 K",
      about="A document issued to the beneficiary must be endorsed so the claim can pass on.")  # fmt: skip
def claimable(c: Check) -> None:
    for doc in c.case.of(DocType.INSURANCE):
        req = c.case.requirement_of(doc)
        assured, text = doc.get("assured"), doc.get("endorsement")
        to_beneficiary = (
            bool(assured) and compare_party(c.credit.beneficiary, assured or "").match is not Match.DIFFERENT
        )
        bearer = bool(re.search(r"BEARER|TO\s+ORDER", fold(assured or "")))
        if text and fold(text).strip(" .") not in {"NONE", "NO", "NIL", "N/A"}:
            c.ok("Endorsed.", doc, found=text)
        elif bearer:
            c.ok("Issued to bearer or to order.", doc, found=assured)
        elif (to_beneficiary or (req and req.blank_endorsed)) and text:
            c.bad(
                "The insurance document is not endorsed.",
                doc,
                found=text,
                fix="The assured has to endorse it on the back.",
            )
        elif to_beneficiary or (req and req.blank_endorsed):
            c.review(
                "Check the back: the assured has to have endorsed it.", doc, expected="Blank endorsed", found=assured
            )
        if req and req.claims_payable:
            got = doc.get("claims_payable") or doc.text
            if not got:
                c.unread("Where claims are payable", doc)
            elif (
                find_words(req.claims_payable, got, ignore={"CURRENCY", "DRAFT", "DRAFTS", "THE", "SAME"}).match
                is Match.DIFFERENT
                and compare_place(req.claims_payable, got).match is Match.DIFFERENT
            ):
                asked, given = find_country(req.claims_payable), find_country(doc.get("claims_payable") or "")
                if asked and asked == given:
                    c.ok(
                        "Claims are payable where the credit asks.",
                        doc,
                        expected=req.claims_payable,
                        found=doc.get("claims_payable"),
                    )
                elif asked and given:
                    c.bad("Claims are payable in another country.", doc, expected=req.claims_payable, found=doc.get("claims_payable"),
                          fix="Ask the insurer to change the place where claims are payable.")  # fmt: skip
                else:
                    c.review(
                        "Check where claims are payable.",
                        doc,
                        expected=req.claims_payable,
                        found=doc.get("claims_payable"),
                    )
            else:
                c.ok(
                    "Claims are payable where the credit asks.",
                    doc,
                    expected=req.claims_payable,
                    found=doc.get("claims_payable"),
                )


@rule("IS-09", "Trade term and insurance fit together", "UCP 600 art. 14(d)",
      about="Under CIF and CIP the seller insures, so a credit on those terms normally asks for an insurance document.")  # fmt: skip
def expected_at_all(c: Check) -> None:
    from .invoice import trade_term

    term = trade_term(c.credit.goods)
    if term and term[0] in ("CIF", "CIP") and not c.credit.requirement_for(DocType.INSURANCE):
        c.warn(
            f"The trade term is {term[0]}, where the seller insures, but the credit asks for no insurance document. Nothing is missing, but check that this was intended."
        )
