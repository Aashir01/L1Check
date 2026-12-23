"""Transport documents: UCP 600 arts. 19 to 27 and 31."""

from __future__ import annotations

import re

from ..fields import MARINE, DocType
from ..models import DocumentData
from ..textmatch import Match, compare_party, compare_place, find_country, fold, place_is_range
from .base import Check, resolve_party, rule

ARTICLE = {
    DocType.MULTIMODAL: "19",
    DocType.BILL_OF_LADING: "20",
    DocType.SEA_WAYBILL: "21",
    DocType.CHARTER_PARTY_BL: "22",
    DocType.AIR_WAYBILL: "23",
    DocType.ROAD_WAYBILL: "24",
    DocType.RAIL_WAYBILL: "24",
    DocType.COURIER_RECEIPT: "25",
}
BIC = re.compile(r"[A-Z]{6}[A-Z0-9]{2}([A-Z0-9]{3})?")


def art(doc: DocumentData, part: str = "") -> list[str]:
    return [f"UCP 600 art. {ARTICLE[doc.doc_type]}{part}"]


@rule("TR-01", "Not subject to a charter party", "UCP 600 art. 20(a)(vi)", "UCP 600 art. 22",
      about="A bill of lading that refers to a charter party is acceptable only if the credit allows one.")  # fmt: skip
def charter_party(c: Check) -> None:
    allowed = c.credit.has_condition("charter_party_ok") or any(
        DocType.CHARTER_PARTY_BL in r.doc_types for r in c.credit.requirements
    )
    for doc in c.case.of(DocType.BILL_OF_LADING, DocType.SEA_WAYBILL, DocType.MULTIMODAL, DocType.CHARTER_PARTY_BL):
        hit = re.search(r"[^\n]*CHARTER[\s-]*PART(?:Y|IES)[^\n]*", fold(doc.all_text))
        is_cp = doc.doc_type is DocType.CHARTER_PARTY_BL or bool(hit)
        if is_cp and not allowed:
            c.bad(
                "The bill of lading is subject to a charter party, which the credit does not allow.",
                doc,
                found=hit.group().strip() if hit else None,
                cites=art(doc),
            )
        elif is_cp:
            c.ok("Subject to a charter party, which the credit allows.", doc, cites=["UCP 600 art. 22"])
        elif doc.text:
            c.ok("No reference to a charter party.", doc, cites=art(doc))


_CAPACITY = {
    "carrier": r"\bAS\s+(?:THE\s+)?CARRIER\b|\bTHE\s+CARRIER\b|\bCARRIER\b",
    "agent": r"\bAGENTS?\b(?:\s+(?:FOR|OF|ON\s+BEHALF\s+OF))?|\bON\s+BEHALF\s+OF\b|\bFOR\s+(?:THE\s+)?(?:CARRIER|MASTER)\b",
    "master": r"\bMASTER\b|\bCAPTAIN\b",
    "owner": r"\bOWNERS?\b",
    "charterer": r"\bCHARTERERS?\b",
}


@rule("TR-02", "Signed by the carrier, the master or an agent", "UCP 600 arts. 19 to 25",
      about="The signature must say in what capacity it is given, and an agent must say for whom.")  # fmt: skip
def signature(c: Check) -> None:
    for doc in c.case.transport:
        cites = art(doc, "(a)(i)" if doc.doc_type is not DocType.COURIER_RECEIPT else "")
        text = fold(doc.get("signatory") or "")
        if doc.bool_of("signed") is False:
            c.bad(
                "The transport document is not signed.", doc, cites=cites, fix="Have the carrier or its agent sign it."
            )
            continue
        if not text:
            c.review(
                "Check the signature: it must be the carrier, the master or a named agent, and say which.",
                doc,
                cites=cites,
            )
            continue
        roles = {r for r, p in _CAPACITY.items() if re.search(p, text)}
        ok_roles = {"carrier", "agent", "master"} | (
            {"owner", "charterer"} if doc.doc_type is DocType.CHARTER_PARTY_BL else set()
        )
        if doc.doc_type is DocType.COURIER_RECEIPT:
            c.ok("Signed or stamped by the courier.", doc, found=doc.get("signatory"), cites=cites)
            continue
        if not roles & ok_roles:
            c.bad("The signature does not say whether it is the carrier, the master or an agent.", doc, found=doc.get("signatory"), cites=cites,
                  fix="Have it signed 'as carrier', 'as master', or 'as agent for' the named carrier or master.")  # fmt: skip
            continue
        if "agent" in roles and not roles & {"carrier", "master", "owner", "charterer"}:
            c.bad(
                "The agent does not say for whom it signs.",
                doc,
                found=doc.get("signatory"),
                cites=cites,
                fix="Have it signed 'as agent for the carrier' with the carrier's name.",
            )
            continue
        # "As agent for the carrier NORTHERN CROWN LINE" names the carrier in the signature itself.
        carrier = doc.get("carrier") or re.search(
            r"\bCARRIER\W+(?!ONLY)[A-Z][\w&.-]+\s+\w+|FOR\s+[A-Z][\w&.-]+(?:\s+[\w&./-]+)+\W+(?:AS\s+|THE\s+)*CARRIER\b",
            text,
        )
        if doc.doc_type is DocType.CHARTER_PARTY_BL or carrier or roles == {"carrier"}:
            c.ok("Signed in an acceptable capacity.", doc, found=doc.get("signatory"), cites=cites)
        else:
            c.review(
                "The capacity is stated. Check that the carrier's name also appears on the document.",
                doc,
                found=doc.get("signatory"),
                cites=cites,
            )


@rule("TR-03", "Shipped on board, with a date", "UCP 600 art. 20(a)(ii)",
      about="A marine document must show the goods on board a named vessel. Received for shipment is not enough.")  # fmt: skip
def on_board(c: Check) -> None:
    for doc in c.case.transport:
        if doc.doc_type not in MARINE:
            continue
        cites = art(doc, "(a)(ii)")
        flag, noted = doc.bool_of("on_board"), doc.date_of("on_board_date")
        vessel = doc.get("vessel")
        if flag is False and not noted:
            c.bad(
                "The document does not show the goods shipped on board.",
                doc,
                cites=cites,
                fix="Have the carrier add a dated on board notation.",
            )
        elif flag is None and not noted:
            c.unread("An on board statement", doc)
        elif re.search(r"INTENDED\s+(?:OCEAN\s+)?VESSEL|INTENDED\s+VESSEL", fold(doc.all_text)) and not noted:
            c.bad(
                "The vessel is only 'intended'. A dated on board notation naming the actual vessel is needed.",
                doc,
                cites=cites,
            )
        elif not vessel:
            c.unread("The name of the vessel", doc)
        else:
            c.ok(
                "Shipped on board a named vessel.",
                doc,
                found=f"{vessel}, {noted or doc.date_of('date') or 'no date read'}",
                cites=cites,
            )


@rule("TR-04", "Loading and destination as in the credit", "UCP 600 arts. 19 to 24",
      about="Ports, airports and places must be the ones in fields 44A, 44E, 44F and 44B.")  # fmt: skip
def places(c: Check) -> None:
    cr = c.credit
    wanted = [
        ("place_of_receipt", "Place of receipt", cr.place_of_receipt, "44A"),
        ("port_of_loading", "Port of loading", cr.port_of_loading, "44E"),
        ("port_of_discharge", "Port of discharge", cr.port_of_discharge, "44F"),
        ("final_destination", "Final destination", cr.final_destination, "44B"),
    ]
    for doc in c.case.transport:
        if doc.doc_type is DocType.COURIER_RECEIPT:
            continue
        for field, label, want, tag in wanted:
            if not want:
                continue
            if doc.doc_type is DocType.AIR_WAYBILL:
                label = {"Port of loading": "Airport of departure", "Port of discharge": "Airport of destination"}.get(
                    label, label
                )
            got = doc.get(field)
            cites = [*art(doc), f"Field {tag}"]
            if not got:
                c.unread(f"The {label.lower()}", doc)
            elif place_is_range(want):
                a, b = find_country(want), find_country(got)
                if a and a == b:
                    c.ok(
                        f"{label} is a named place inside the range the credit gives.",
                        doc,
                        expected=want,
                        found=got,
                        cites=cites,
                    )
                else:
                    c.review(
                        f"The credit gives a range. Check that the {label.lower()} falls inside it.",
                        doc,
                        expected=want,
                        found=got,
                        cites=cites,
                    )
            else:
                result = compare_place(want, got)
                if result.match is Match.SAME:
                    c.ok(f"{label} matches.", doc, expected=want, found=got, cites=cites)
                elif result.match is Match.TYPO:
                    c.warn(
                        f"{label} differs in spelling.",
                        doc,
                        expected=want,
                        found=got,
                        cites=[*cites, "ISBP 745 A23"],
                        fix="Use the spelling in the credit.",
                    )
                elif re.fullmatch(r"[A-Z]{3}|[A-Z]{5}", got.strip().upper()):
                    c.review(
                        f"{label} is given as a code. Check that it stands for the place in the credit.",
                        doc,
                        expected=want,
                        found=got,
                        cites=cites,
                    )
                else:
                    c.bad(
                        f"{label} is not the one in the credit.",
                        doc,
                        expected=want,
                        found=got,
                        cites=cites,
                        fix="Have the carrier correct and authenticate it, if the goods did move that way.",
                    )


@rule("TR-05", "Full set of originals", "UCP 600 art. 20(a)(iv)", "UCP 600 art. 17",
      about="All originals the document says were issued must be presented, unless the credit asks for fewer.")  # fmt: skip
def full_set(c: Check) -> None:
    for doc in c.case.transport:
        if doc.doc_type not in MARINE | {DocType.MULTIMODAL}:
            continue
        req = c.case.requirement_of(doc)
        cites = art(doc, "(a)(iv)")
        issued, have = doc.int_of("originals_issued"), doc.originals_presented
        partial = req and req.originals and not req.full_set
        need = req.originals if partial and req else issued
        if not issued:
            c.unread("The number of originals issued", doc)
        elif have is None:
            c.review("Enter how many originals are being presented.", doc, expected=f"{need} of {issued}", cites=cites)
        elif need and have < need:
            c.bad(
                "The set of originals is not complete.",
                doc,
                expected=f"{need} of {issued}",
                found=str(have),
                cites=cites,
                fix="Present every original.",
            )
        else:
            c.ok(
                "The set of originals is complete." if not partial else "The originals the credit asks for are there.",
                doc,
                expected=f"{need} of {issued}",
                found=str(have),
                cites=cites,
            )


_NOTHING = {"", "NONE", "NO", "NIL", "N/A", "CLEAN", "CLEAN ON BOARD", "-"}
_DEFECT = re.compile(
    r"\b(DAMAGED|TORN|WET|STAINED|RUSTY|RUST|LEAKING|BROKEN|DENTED|INSUFFICIENT PACKING|SECOND[- ]HAND PACK\w*|BURST|CRUSHED|SHORT[- ]?LANDED)\b"
)


@rule("TR-06", "No clause about damage", "UCP 600 art. 27",
      about="No clause may declare the goods or packaging defective. The word 'clean' does not have to appear.")  # fmt: skip
def clean(c: Check) -> None:
    for doc in c.case.transport:
        clause = (doc.get("clausing") or "").strip()
        if fold(clause).strip(" .") in _NOTHING:
            clause = ""
        if clause and _DEFECT.search(fold(clause)):
            c.bad(
                "The document carries a clause about defective goods or packaging.",
                doc,
                found=clause,
                fix="Only a clean transport document will be accepted.",
            )
        elif clause:
            c.review("A remark was read from the document. Check whether it declares a defect.", doc, found=clause)
        elif (
            doc.text
            and (m := re.search(rf"[^\n]*{_DEFECT.pattern}[^\n]*", fold(doc.text)))
            and not re.search(r"SHIPPER.S LOAD|EXCEPT AS NOTED|UNLESS", m.group())
        ):
            c.review("Wording that may declare a defect was found.", doc, found=m.group().strip())
        else:
            c.ok("No defect clause was found.", doc)


@rule(
    "TR-07",
    "Not loaded on deck",
    "UCP 600 art. 26(a)",
    about="A statement that goods may be carried on deck is fine. A statement that they are is not.",
)
def on_deck(c: Check) -> None:
    for doc in c.case.transport:
        if doc.doc_type not in MARINE | {DocType.MULTIMODAL}:
            continue
        for line in fold(doc.all_text).split("\n"):
            if re.search(
                r"\b(?:LOADED|STOWED|SHIPPED|CARRIED)\s+ON\s+DECK\b|\bON\s+DECK\s+(?:SHIPMENT|CARGO|STOWAGE)\b", line
            ) and not re.search(r"\bMAY\b|OPTION|LIBERTY|RIGHT", line):
                c.bad("The document says the goods are loaded on deck.", doc, found=line.strip())
                break
        else:
            if doc.text:
                c.ok("Nothing says the goods are on deck.", doc)


@rule("TR-08", "Transhipment", "UCP 600 art. 20(b)", "UCP 600 art. 20(c)",
      about="Even where the credit bars it, containerised sea cargo, air and road or rail cargo may be transhipped.")  # fmt: skip
def transhipment(c: Check) -> None:
    if c.credit.transhipment != "not_allowed":
        return
    for doc in c.case.transport:
        text = fold(doc.get("transhipment") or "")
        if text.strip() in _NOTHING or re.search(r"NOT\s+ALLOWED|PROHIBIT", text):
            c.ok("The document shows no transhipment.", doc)
        elif doc.doc_type not in MARINE:
            c.ok(
                "Transhipment is acceptable for this kind of document even where the credit bars it.",
                doc,
                found=text,
                cites=art(doc),
            )
        elif doc.get("containers"):
            c.ok(
                "The goods are in containers, so transhipment is acceptable even where the credit bars it.",
                doc,
                found=text,
                cites=art(doc, "(c)(ii)"),
            )
        elif re.search(r"\bMAY\b|LIBERTY|RIGHT", text):
            c.ok("A clause reserving the right to tranship is disregarded.", doc, found=text, cites=art(doc, "(d)"))
        else:
            c.bad(
                "The credit does not allow transhipment, and the goods are not shown to be in containers.",
                doc,
                found=text,
                cites=art(doc, "(c)"),
            )


def _order_form(text: str) -> tuple[bool, str]:
    t = re.sub(r"\s+", " ", text.strip())
    m = re.match(r"^(?:TO\s+)?(?:THE\s+)?ORDER\b(?:\s+OF\b)?\s*:?\s*(.*)$", t, re.I | re.S)
    return (True, m[1]) if m else (False, text)


@rule("TR-09", "Consignee", "UCP 600 art. 14(d)", "ISBP 745 E",
      about="Order and straight consignment are different things. The consignee must be the one field 46A gives.")  # fmt: skip
def consignee(c: Check) -> None:
    for doc in c.case.transport:
        got = doc.get("consignee")
        got_order, got_name = _order_form(got or "")
        if doc.doc_type is DocType.AIR_WAYBILL and got_order:
            c.warn(
                "An air waybill is not a document of title, so consigning it 'to order' does nothing. Banks usually want a named consignee.",
                doc,
                found=got,
                cites=["ISBP 745 H"],
            )
        req = c.case.requirement_of(doc)
        if not req or not req.consignee:
            continue
        if not got:
            c.unread("The consignee", doc)
            continue
        want_order, want_name = _order_form(req.consignee)
        who, name = resolve_party(want_name, c.credit) if want_name.strip() else ("", "")
        expected = f"{'To order of ' if want_order and name else 'To order' if want_order else ''}{name}".strip()
        if want_order != got_order:
            c.bad("The credit wants an order bill and this is a straight consignment." if want_order else "The credit wants a named consignee and this is made out to order.",
                  doc, expected=expected or req.consignee, found=got, fix="Have the document reissued with the consignee the credit gives.")  # fmt: skip
        elif want_order and not want_name.strip():
            if (
                not got_name.strip()
                or re.search(r"SHIPPER", got_name.upper())
                or compare_party(c.credit.beneficiary, got_name).match is not Match.DIFFERENT
            ):
                c.ok("Made out to order.", doc, expected="To order", found=got)
            else:
                c.bad(
                    "The credit wants the document to order. It is to the order of a named party.",
                    doc,
                    expected="To order",
                    found=got,
                )
        elif not name:
            c.review(
                f"The credit does not give the name of {who or 'the consignee'}. Compare it by hand.",
                doc,
                expected=req.consignee,
                found=got,
            )
        elif BIC.fullmatch(name.strip()):
            c.review(
                f"The credit gives {who} as a SWIFT code. Check that the consignee is that bank.",
                doc,
                expected=f"{req.consignee} ({name})",
                found=got,
            )
        else:
            result = compare_party(name, got_name)
            if result.match is Match.SAME:
                c.ok("The consignee matches.", doc, expected=expected, found=got)
            elif result.match is Match.TYPO:
                c.warn(
                    "The consignee differs slightly from the credit.",
                    doc,
                    expected=expected,
                    found=got,
                    cites=["ISBP 745 A23"],
                    fix="Use the name exactly as in the credit.",
                )
            else:
                c.bad(
                    "The consignee is not the one the credit gives.",
                    doc,
                    expected=expected,
                    found=got,
                    fix="Have the document reissued with the consignee the credit gives.",
                )


@rule("TR-10", "Notify party", "UCP 600 art. 14(j)", "UCP 600 art. 14(d)",
      about="The one place an applicant's address and contact details must match the credit.")  # fmt: skip
def notify(c: Check) -> None:
    for doc in c.case.transport:
        req = c.case.requirement_of(doc)
        if not req or not req.notify:
            continue
        who, name = resolve_party(req.notify, c.credit)
        got = doc.get("notify_party")
        if not got:
            c.unread("The notify party", doc)
        elif re.match(r"SAME\s+AS\s+(?:THE\s+)?CONSIGNEE", got.upper()):
            c.review(
                "The notify party reads 'same as consignee'. Check that this is the party the credit wants notified.",
                doc,
                expected=name or req.notify,
                found=got,
            )
        elif not name or BIC.fullmatch(name.strip()):
            c.review(
                f"The credit does not spell out the name of {who or 'the notify party'}. Compare it by hand.",
                doc,
                expected=req.notify,
                found=got,
            )
        else:
            result = compare_party(name, got)
            if result.match is Match.DIFFERENT:
                c.bad(
                    "The notify party is not the one the credit gives.",
                    doc,
                    expected=name,
                    found=got,
                    fix="Have the carrier correct and authenticate it.",
                )
                continue
            if result.match is Match.TYPO:
                c.warn(
                    "The notify party's name differs slightly from the credit.",
                    doc,
                    expected=name,
                    found=got,
                    cites=["ISBP 745 A23"],
                )
            else:
                c.ok("The notify party matches.", doc, expected=name, found=got)
            from ..textmatch import find_words

            if "\n" in name and (gap := find_words("\n".join(name.split("\n")[1:]), got)).match is Match.DIFFERENT:
                c.warn(f"The notify party's address leaves out or changes: {', '.join(gap.missing)}. Address details of the applicant in the notify box should be as in the credit.",
                       doc, expected=name, found=got, cites=["UCP 600 art. 14(j)"])  # fmt: skip


@rule(
    "TR-11",
    "Freight wording",
    "UCP 600 art. 14(d)",
    about="Prepaid or collect, as field 46A asks and as the trade term implies.",
)
def freight(c: Check) -> None:
    from .invoice import trade_term

    for doc in c.case.transport:
        text = fold(f"{doc.get('freight') or ''}\n{doc.text}")
        prepaid = bool(re.search(r"FREIGHT\W+(?:[A-Z]+\W+){0,2}?(?:PRE-?PAID|PAID)|^\s*PRE-?PAID", text, re.M))
        collect = bool(
            re.search(r"FREIGHT\W+(?:[A-Z]+\W+){0,2}?(?:COLLECT|PAYABLE AT DESTINATION)|^\s*COLLECT", text, re.M)
        )
        if doc.get("freight"):
            own = fold(doc.get("freight") or "")
            if re.search(r"PRE-?PAID|\bPAID\b", own) and not re.search("COLLECT", own):
                prepaid, collect = True, False
            elif re.search("COLLECT|PAYABLE AT DESTINATION", own) and not re.search("PRE-?PAID", own):
                prepaid, collect = False, True
        req = c.case.requirement_of(doc)
        want = req.freight if req else None
        shown = "prepaid" if prepaid and not collect else "collect" if collect and not prepaid else None
        if want:
            if shown is None:
                c.unread(f"'Freight {want}'", doc)
            elif shown == want:
                c.ok(f"Marked freight {shown}.", doc, expected=f"Freight {want}", found=f"Freight {shown}")
            else:
                c.bad(
                    "The freight wording is the opposite of what the credit asks.",
                    doc,
                    expected=f"Freight {want}",
                    found=f"Freight {shown}",
                    fix="Have the carrier correct and authenticate it.",
                )
        elif shown and (term := trade_term(c.credit.goods)):
            implied = "prepaid" if term[0] in ("CFR", "CIF", "CPT", "CIP", "DAP", "DPU", "DDP", "DAT") else "collect"
            if implied == "prepaid" and shown == "collect":
                c.bad(
                    f"Freight collect conflicts with the trade term {term[0]}, where the seller pays freight.",
                    doc,
                    expected="Freight prepaid",
                    found="Freight collect",
                )


@rule(
    "TR-12",
    "Endorsement",
    "ISBP 745 E",
    about="A bill made out to order, or to the order of the shipper, has to be endorsed.",
)
def endorsed(c: Check) -> None:
    for doc in c.case.of(DocType.BILL_OF_LADING, DocType.CHARTER_PARTY_BL, DocType.MULTIMODAL):
        req = c.case.requirement_of(doc)
        order, name = _order_form(doc.get("consignee") or "")
        needs = order and (
            not name.strip()
            or "SHIPPER" in name.upper()
            or compare_party(c.credit.beneficiary, name).match is not Match.DIFFERENT
        )
        if not needs and not (req and req.blank_endorsed):
            continue
        text = doc.get("endorsement")
        if text and fold(text).strip(" .") not in _NOTHING:
            c.ok("Endorsed.", doc, found=text)
        elif text:
            c.bad(
                "The bill of lading is not endorsed.",
                doc,
                expected="Blank endorsed by the shipper",
                found=text,
                fix="The shipper has to endorse every original on the back.",
            )
        else:
            c.review(
                "Check the back of each original: the shipper has to have endorsed it.",
                doc,
                expected="Blank endorsed by the shipper",
            )


@rule("TR-13", "Partial shipment", "UCP 600 art. 31",
      about="Several transport documents for the same vessel, voyage and destination count as one shipment.")  # fmt: skip
def partial(c: Check) -> None:
    docs = c.case.transport
    if len(docs) < 2:
        return
    if c.case.one_shipment:
        c.ok(
            "Several transport documents cover one voyage on one vessel, which is not a partial shipment. The latest date counts as the shipment date.",
            *docs,
            cites=["UCP 600 art. 31(b)"],
        )
    elif c.credit.partial_shipment == "not_allowed":
        c.bad(
            "The goods moved on more than one vessel or conveyance. That is a partial shipment, which the credit does not allow.",
            *docs,
        )
    else:
        c.ok(
            "A partial shipment, which the credit does not bar. The presentation period runs from the earliest shipment.",
            *docs,
        )


@rule(
    "TR-14",
    "Short form",
    "UCP 600 art. 20(a)(v)",
    about="Short form documents are acceptable unless the credit says otherwise.",
)
def short_form(c: Check) -> None:
    if not c.credit.has_condition("short_form_not_ok"):
        return
    for doc in c.case.transport:
        if re.search(r"SHORT\s*FORM|BLANK\s*BACK", fold(doc.all_text)):
            c.bad("A short form document was presented and the credit does not accept one.", doc, cites=["Field 47A"])
        else:
            c.review(
                "Check that the terms and conditions of carriage are printed on the document. The credit does not accept a short form.",
                doc,
                cites=["Field 47A"],
            )
