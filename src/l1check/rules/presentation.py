"""Dates, completeness and formal points that apply to the set as a whole."""

from __future__ import annotations

import re
from datetime import timedelta

from ..fields import TRANSPORT, DocType
from ..parsing.values import parse_date
from ..textmatch import Match, compact, compare_party, find_words, same_reference, stands_together
from .base import Check, resolve_party, rule


@rule("PR-01", "Presented before the credit expires", "UCP 600 art. 6(d)", "UCP 600 art. 6(e)", "UCP 600 art. 29(a)",
      about="Documents must reach the bank on or before the expiry date. If the bank is closed that day, the next banking day counts.")  # fmt: skip
def expiry(c: Check) -> None:
    exp, day = c.credit.expiry_date, c.case.presentation_date
    if not exp:
        c.review("The expiry date was not read from the credit.")
        return
    limit = c.case.calendar.roll_forward(exp)
    if day <= exp:
        c.ok(
            f"Presented {(exp - day).days} days before expiry." if day < exp else "Presented on the expiry date.",
            expected=exp,
            found=day,
        )
    elif day <= limit:
        c.ok(f"The expiry date {exp} is not a banking day, so it moves to {limit}. The bank has to say so on its covering schedule.",
             expected=limit, found=day, cites=["UCP 600 art. 29(a)", "UCP 600 art. 29(b)"])  # fmt: skip
    else:
        c.bad("The credit had expired when the documents were presented.", expected=f"on or before {limit}", found=day,
              fix="This cannot be cured without an amendment or a waiver.")  # fmt: skip


@rule("PR-02", "Presented in time after shipment", "UCP 600 art. 14(c)", "UCP 600 art. 29(a)",
      about="21 calendar days after shipment unless field 48 says otherwise, and never after expiry.")  # fmt: skip
def period(c: Check) -> None:
    docs = c.case.transport
    if not docs:
        c.ok("No original transport document is part of the presentation, so the period after shipment does not apply.")
        return
    days = c.case.presentation_period
    if days is None:
        c.ok("The credit accepts stale documents, so only the expiry date limits the presentation.")
        return
    text = c.credit.presentation_text.upper()
    if re.search(r"INVOICE|ISSUANCE|ISSUE DATE|DATE OF ISSUE", text) and "SHIPMENT" not in text:
        c.review("Field 48 counts the period from something other than shipment.", expected=c.credit.presentation_text)
        return
    shipped = c.case.shipped_on
    if not shipped:
        c.review("No shipment date could be established, so the presentation period could not be checked.", *docs)
        return
    raw = shipped + timedelta(days=days)
    limit = c.case.calendar.roll_forward(raw)
    used = (c.case.presentation_date - shipped).days
    if used < 0:
        c.bad(
            "The transport document shows shipment after the presentation date.",
            *docs,
            expected=f"on or before {c.case.presentation_date}",
            found=shipped,
        )
    elif c.case.presentation_date <= limit:
        c.ok(
            f"Presented {used} days after shipment. The credit allows {days}.",
            *docs,
            expected=f"on or before {limit}",
            found=c.case.presentation_date,
        )
    else:
        c.bad(f"Late presentation: {used} days after shipment, where the credit allows {days}.", *docs,
              expected=f"on or before {limit}", found=c.case.presentation_date,
              fix="This cannot be cured by correcting documents. Ask the applicant for a waiver.")  # fmt: skip


@rule("PR-03", "Shipped by the latest shipment date", "UCP 600 art. 29(c)", "UCP 600 arts. 19 to 25",
      about="The latest shipment date is not extended when it falls on a holiday.")  # fmt: skip
def latest_shipment(c: Check) -> None:
    if not c.case.transport:
        return
    limit = c.credit.latest_shipment
    if not limit:
        if c.credit.shipment_period:
            c.review("The credit gives a shipment period instead of a date. Compare it with the transport document.",
                     *c.case.transport, expected=c.credit.shipment_period, found=c.case.shipped_on)  # fmt: skip
        else:
            limit = c.credit.expiry_date
            if limit:
                c.ok(
                    "The credit has no latest shipment date, so shipment only has to fall before expiry.",
                    expected=limit,
                    found=c.case.shipped_on,
                )
        return
    for doc in c.case.transport:
        shipped = c.case.shipment_date(doc)
        if not shipped:
            c.unread("A shipment date", doc)
        elif shipped <= limit:
            c.ok("Shipped in time.", doc, expected=f"on or before {limit}", found=shipped)
        else:
            c.bad(f"Late shipment, by {(shipped - limit).days} days.", doc, expected=f"on or before {limit}", found=shipped,
                  fix="This cannot be cured by correcting documents. Ask the applicant for an amendment or a waiver.")  # fmt: skip


@rule("PR-04", "Every required document is there", "UCP 600 art. 14(a)", "UCP 600 art. 14(f)",
      about="Each item of field 46A must be answered by a presented document.")  # fmt: skip
def complete(c: Check) -> None:
    for req in c.credit.requirements:
        docs = c.case.matches.get(req.index, [])
        if not docs:
            if req.doc_types == [DocType.OTHER]:
                c.review(
                    "No presented document could be matched to this requirement. If none was meant to answer it, it is missing.",
                    expected=req.text,
                )
            else:
                c.bad(f"{req.label} not presented.", expected=req.text, fix="Add the document to the presentation.")
        elif all(d.doc_type in req.doc_types for d in docs):
            c.ok(f"{req.label} presented.", *docs)
        else:
            c.review(f"The credit asks for a {req.label.lower()}. A {docs[0].label.lower()} was presented. The title does not decide this, the content does.",
                     *docs, expected=req.text, found=docs[0].get("title"))  # fmt: skip


@rule("PR-05", "Enough originals and copies", "UCP 600 art. 17",
      about="At least one original of each document, and the numbers the credit asks for. Originals may replace copies.")  # fmt: skip
def originals(c: Check) -> None:
    for req in c.credit.requirements:
        for doc in c.case.matches.get(req.index, []):
            if doc.doc_type in TRANSPORT and req.full_set:
                continue  # TR-05 counts the set
            wants_copy_only = bool(req.copies) and req.originals is None
            need = req.originals or (0 if wants_copy_only else 1)
            total = need + (req.copies or 0)
            if doc.originals_presented is None:
                c.review(
                    "Enter how many originals and copies are being presented.", doc, expected=_count(need, total - need)
                )
                continue
            have, copies = doc.originals_presented, doc.copies_presented or 0
            if have < need or have + copies < total:
                c.bad(
                    "Not enough originals or copies.",
                    doc,
                    expected=_count(need, total - need),
                    found=_count(have, copies),
                    fix="Add the missing pieces.",
                )
            else:
                c.ok(
                    "The number of originals and copies is right.",
                    doc,
                    expected=_count(need, total - need),
                    found=_count(have, copies),
                )


def _count(originals: int, copies: int) -> str:
    return f"{originals} original{'s' * (originals != 1)}" + (
        f" and {copies} cop{'ies' if copies != 1 else 'y'}" if copies else ""
    )


@rule("PR-06", "Documents the credit does not ask for", "UCP 600 art. 14(g)",
      about="Extra documents are disregarded and may be returned to the presenter.")  # fmt: skip
def extras(c: Check) -> None:
    keep = {id(d) for d in c.case.relevant}
    for doc in c.case.docs:
        if id(doc) not in keep:
            c.warn(
                "The credit does not ask for this document. The bank will disregard it.",
                doc,
                fix="Leave it out of the presentation.",
            )


@rule("PR-07", "No document is dated after presentation", "UCP 600 art. 14(i)",
      about="A document may predate the credit but not postdate the presentation.")  # fmt: skip
def dates(c: Check) -> None:
    bar_old = c.credit.has_condition("predate_not_ok")
    for doc in c.case.relevant:
        issued = doc.date_of("date")
        if not issued:
            if doc.doc_type in TRANSPORT | {DocType.INSURANCE, DocType.DRAFT}:
                c.unread("The issue date", doc)
            continue
        if issued > c.case.presentation_date:
            c.bad(
                "The document is dated after the day of presentation.",
                doc,
                expected=f"on or before {c.case.presentation_date}",
                found=issued,
            )
        elif bar_old and c.credit.issue_date and issued < c.credit.issue_date:
            c.bad("The document is dated before the credit was issued, and the credit does not accept that.", doc,
                  expected=f"on or after {c.credit.issue_date}", found=issued, cites=["Field 47A"])  # fmt: skip
        else:
            c.ok("Dated on or before presentation.", doc, found=issued)


@rule("PR-08", "Credit number on the documents", "UCP 600 art. 14(d)",
      about="A wrong credit number is a conflict. A missing one matters only when the credit asks for it.")  # fmt: skip
def credit_number(c: Check) -> None:
    number = c.credit.number
    if not number:
        return
    required = c.credit.has_condition("lc_number_on_docs")
    for doc in c.case.relevant:
        quoted = doc.get("lc_number")
        if quoted and same_reference(quoted, number):
            c.ok("Quotes the credit number.", doc, found=quoted)
        elif compact(number) in compact(doc.all_text):
            c.ok("Quotes the credit number.", doc, found=number)
        elif quoted:
            c.bad(
                "The document quotes a different credit number.",
                doc,
                expected=number,
                found=quoted,
                fix="Correct the credit number.",
            )
        elif required:
            if doc.text:
                c.bad("The credit number is missing, and the credit wants it on every document.", doc, expected=number,
                      cites=["Field 47A"], fix="Add the credit number to the document.")  # fmt: skip
            else:
                c.unread("The credit number", doc)


@rule("PR-09", "Corrections are authenticated", "ISBP 745 A7",
      about="Corrections on documents not issued by the beneficiary need the issuer's signature or initials.")  # fmt: skip
def corrections(c: Check) -> None:
    for doc in c.case.relevant:
        text = doc.get("corrections")
        if not text or text.lower() in ("none", "no", "n/a", "nil"):
            continue
        if doc.doc_type in (DocType.INVOICE, DocType.PACKING_LIST, DocType.WEIGHT_LIST) and not doc.get(
            "certified_text"
        ):
            c.warn(
                "There is a correction. On the beneficiary's own invoice or packing list it needs no authentication, but a clean copy avoids argument.",
                doc,
                found=text,
            )
        else:
            c.bad(
                "A correction is not authenticated.",
                doc,
                found=text,
                fix="Have the issuer sign or initial and stamp the correction, or reissue the document.",
            )


_SIGNED_BY_NATURE = {DocType.BENEFICIARY_CERT, DocType.INSPECTION, DocType.ORIGIN, DocType.DRAFT}


@rule("PR-10", "Signatures", "UCP 600 art. 3", "ISBP 745 A3",
      about="Documents the credit wants signed, plus certificates, declarations and drafts, which must be signed anyway.")  # fmt: skip
def signatures(c: Check) -> None:
    for doc in c.case.relevant:
        if doc.doc_type in TRANSPORT or doc.doc_type is DocType.INSURANCE:
            continue  # TR-02 and IS-02 look at who signed
        req = c.case.requirement_of(doc)
        title = (doc.get("title") or "").upper()
        needs = (
            doc.doc_type in _SIGNED_BY_NATURE
            or re.search(r"CERTIFICATE|DECLARATION|STATEMENT", title)
            or bool(doc.get("certified_text"))
        )
        if not needs and not (req and req.signed):
            continue
        signed = doc.bool_of("signed")
        if signed is None and doc.get("signatory"):
            signed = True
        if signed:
            c.ok("Signed.", doc, found=doc.get("signatory"))
        elif signed is False:
            c.bad("The document is not signed.", doc, fix="Sign it.")
        else:
            c.review("Check that the document is signed. No signature could be read from the file.", doc)


@rule("PR-11", "Issued by whoever the credit names", "UCP 600 art. 14(f)", "UCP 600 art. 3",
      about="When field 46A says who issues or signs a document, that is who must have done so.")  # fmt: skip
def issuers(c: Check) -> None:
    vague = {"FIRST CLASS", "WELL KNOWN", "QUALIFIED", "INDEPENDENT", "OFFICIAL", "COMPETENT", "LOCAL"}
    for req in c.credit.requirements:
        if not req.issuer:
            continue
        for doc in c.case.matches.get(req.index, []):
            if doc.doc_type in TRANSPORT or doc.doc_type is DocType.INSURANCE:
                continue
            who, name = resolve_party(req.issuer, c.credit)
            found = "\n".join(filter(None, [doc.get("issuer"), doc.get("signatory")]))
            if not found:
                c.unread("The issuer", doc)
                continue
            if any(v in name.upper() for v in vague):
                loose = [v.title() for v in vague if v in name.upper()]
                c.ok(
                    f"'{loose[0]}' lets anyone except the beneficiary issue the document.",
                    doc,
                    expected=req.issuer,
                    found=found,
                    cites=["UCP 600 art. 3"],
                ) if (compare_party(c.credit.beneficiary, found).match is Match.DIFFERENT) else c.bad(
                    "The beneficiary may not issue this document itself.",
                    doc,
                    expected=req.issuer,
                    found=found,
                    cites=["UCP 600 art. 3"],
                )
                continue
            if who:
                good = any(
                    compare_party(name, line).match is not Match.DIFFERENT for line in [found, *found.split("\n")]
                )
            else:
                good = find_words(name, found, ignore={"ANY", "OR", "LOCAL", "THEIR"}).match is not Match.DIFFERENT
            if good:
                c.ok("Issued by the party the credit names.", doc, expected=req.issuer, found=found)
            elif doc.get("issuer") and compare_party(c.credit.beneficiary, doc.get("issuer") or "").match is Match.SAME:
                c.bad("The beneficiary issued this document itself. The credit names somebody else.", doc, expected=req.issuer, found=found,
                      fix="Get the document from the party the credit names.")  # fmt: skip
            else:
                c.review(
                    "The issuer's name does not contain the wording of the credit. Check whether it is the same body.",
                    doc,
                    expected=req.issuer,
                    found=found,
                )


_FILLER = {
    "APPLICANT", "BENEFICIARY", "CREDIT", "LC", "L", "C", "NUMBER", "NAME", "ADDRESS", "DATE", "THIS", "THAT", "FULL",
    "AND", "HAS", "HAVE", "BEEN", "IS", "ARE", "WAS", "WERE", "BE", "ALL", "ANY", "OUR", "US", "ISSUING", "BANK", "DATED", "OR",
}  # fmt: skip


@rule("PR-12", "Wording the credit asks for", "UCP 600 art. 14(d)", "UCP 600 art. 14(f)",
      about="Statements a document has to make. They need not match word for word, so near misses go to a person.")  # fmt: skip
def wording(c: Check) -> None:
    for req in c.credit.requirements:
        for doc in c.case.matches.get(req.index, []):
            for phrase in req.must_state:
                if doc.doc_type in TRANSPORT and re.match(r"(?:NOTIFY|FREIGHT|CONSIGN)", phrase):
                    continue
                result = find_words(phrase, doc.all_text, ignore=_FILLER)
                if result.match is not Match.DIFFERENT and not stands_together(phrase, doc.all_text, ignore=_FILLER):
                    c.review("The words are on the document, but not together as a statement.", doc, expected=phrase,
                             fix="Repeat the credit's own wording.")  # fmt: skip
                elif result.match is Match.SAME:
                    c.ok("The required wording is there.", doc, expected=phrase)
                elif result.match is Match.TYPO:
                    c.warn(
                        "The required wording is there with a spelling difference.",
                        doc,
                        expected=phrase,
                        found=", ".join(b for _, b in result.typos),
                    )
                else:
                    c.review(f"Could not find all of the required wording. Not found: {', '.join(w.lower() for w in result.missing)}.", doc, expected=phrase,
                             fix="Repeat the credit's own wording.")  # fmt: skip


@rule("PR-13", "Values that could be misread", "UCP 600 art. 14(a)",
      about="Dates like 03/04/2026 and values whose quote is not in the file are flagged before anyone relies on them.")  # fmt: skip
def reliable(c: Check) -> None:
    for doc in c.case.relevant:
        for name, fv in doc.fields.items():
            if (name == "date" or name.endswith("_date")) and fv.value:
                parsed = parse_date(fv.value)
                if parsed is None:
                    c.review(
                        f"'{fv.value}' could not be read as a date.",
                        doc,
                        found=fv.value,
                        fix="Correct the date on the review screen.",
                    )
                elif parsed.ambiguous:
                    c.review(f"'{fv.value}' was read as {parsed.value:%d %B %Y}, day first. If the document puts the month first, correct it on the review screen.",
                             doc, found=fv.value)  # fmt: skip
            if fv.verified is False:
                from ..fields import FIELD_BY_NAME

                label = FIELD_BY_NAME[name].label if name in FIELD_BY_NAME else name
                c.review(
                    f"{label} was read as '{fv.value}', but that text is not in the file. Compare it with the document.",
                    doc,
                    found=fv.quote or fv.value,
                )
