"""Read a credit on the day it arrives, while an amendment is still possible.

The examination looks at finished documents. This looks at the credit alone and asks one question: can the
exporter do all of this, in time, without depending on the buyer's goodwill?
"""

from __future__ import annotations

import re
import textwrap
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field

from .calendars import BankCalendar
from .fields import TRANSPORT, DocType
from .models import Credit, Requirement
from .parsing.requirements import CONDITION_NOTES
from .parsing.values import COUNTED_UNITS, Money, fmt_decimal, normal_unit, parse_number
from .rules.invoice import _PRICE, goods_quantities, trade_term
from .textmatch import Match, compare_party, find_country, fold


class Weight(StrEnum):
    STOP = "stop"  # do not ship on this credit until it is amended
    ASK = "ask"  # worth an amendment
    WATCH = "watch"  # can be met, with care


class Point(BaseModel):
    weight: Weight
    title: str
    message: str
    tag: str | None = None
    clause: str | None = None
    ask: str | None = Field(None, description="What to ask the buyer to have amended")
    why: str | None = Field(None, description="The reason as the buyer should hear it")
    cites: list[str] = Field(default_factory=list)


class Deadline(BaseModel):
    day: date
    label: str
    days_left: int


class Job(BaseModel):
    """A document to get hold of."""

    document: str
    issued_by: str
    needed: str
    before: date | None = None
    note: str = ""
    clause: str


class Intake(BaseModel):
    credit: Credit
    today: date
    ship_on: date | None = None
    points: list[Point]
    deadlines: list[Deadline]
    jobs: list[Job]

    def of(self, weight: Weight | str) -> list[Point]:
        return [p for p in self.points if p.weight == weight]

    @property
    def headline(self) -> str:
        stops, asks = len(self.of(Weight.STOP)), len(self.of(Weight.ASK))
        if stops:
            return f"Do not ship yet: {stops} {'term has' if stops == 1 else 'terms have'} to be amended first"
        if asks:
            return f"Workable, but ask for {asks} {'change' if asks == 1 else 'changes'} first"
        return "Workable as it stands"


class _Ctx:
    def __init__(self, credit: Credit, today: date, ship_on: date | None, calendar: BankCalendar):
        self.credit, self.today, self.ship_on, self.calendar = credit, today, ship_on, calendar
        self.points: list[Point] = []

    def add(self, weight: Weight, title: str, message: str, tag: str | None = None, clause: str | None = None,
            ask: str | None = None, cites: str = "", why: str | None = None) -> None:  # fmt: skip
        if not any(p.title == title and p.clause == clause for p in self.points):
            self.points.append(Point(weight=weight, title=title, message=message, tag=tag, clause=clause, ask=ask, why=why, cites=[cites] if cites else []))  # fmt: skip

    def clauses(self) -> Iterator[tuple[str, str]]:
        for r in self.credit.requirements:
            yield "46A", r.text
        for c in self.credit.conditions:
            yield "47A", c.text
        for tag in ("41A", "41D", "42C", "42M", "42P", "72Z", "78", "49G"):
            if body := self.credit.tags.get(tag):
                yield tag, body


_CHECKS: list[Callable[[_Ctx], None]] = []


def _check(fn: Callable[[_Ctx], None]) -> Callable[[_Ctx], None]:
    _CHECKS.append(fn)
    return fn


def _d(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", fold(text))


@_check
def _the_message(x: _Ctx) -> None:
    c = x.credit
    if re.search(r"(?<!IR)\bREVOCABLE", fold(c.form)):
        x.add(Weight.STOP, "The credit can be cancelled", "It calls itself revocable, so the bank could withdraw it after you ship.", "40A", c.form,
              "Field 40A: IRREVOCABLE.", "UCP 600 art. 3", "Our contract calls for an irrevocable credit.")  # fmt: skip
    if "UCP" not in fold(c.rules):
        x.add(Weight.ASK, "UCP 600 is not named", "The credit does not say that UCP 600 applies. The answers here assume it does.", "40E", c.rules or None,
              "Field 40E: UCP LATEST VERSION.", "UCP 600 art. 1", "The credit does not say which rules apply.")  # fmt: skip
    for w in c.warnings:
        x.add(Weight.WATCH, "Part of the credit could not be read", w)
    if not c.requirements:
        x.add(
            Weight.WATCH,
            "No documents were found",
            "Field 46A could not be read, so nothing here covers the documents you need.",
            "46A",
        )


@_check
def _dates(x: _Ctx) -> None:
    c = x.credit
    if c.expiry_date and c.expiry_date < x.today:
        x.add(Weight.STOP, "The credit has expired", f"It expired on {_d(c.expiry_date)}.", "31D", ask="Field 31D: a new date of expiry.", cites="UCP 600 art. 6(d)", why="The credit has expired.")  # fmt: skip
        return
    if c.latest_shipment and c.latest_shipment < x.today:
        x.add(Weight.STOP, "The last shipment date has passed", f"Goods had to be shipped by {_d(c.latest_shipment)}.", "44C", ask="Field 44C: a new latest date of shipment.", why="The latest date of shipment has passed.")  # fmt: skip
    period = c.presentation_days if c.presentation_days is not None else 21
    last_ship = c.latest_shipment or c.expiry_date
    too_late = bool(x.ship_on and last_ship and x.ship_on > last_ship)
    if too_late:
        assert x.ship_on and last_ship
        room = x.ship_on + timedelta(days=7)
        x.add(Weight.STOP, "You plan to ship too late", f"You plan to ship on {_d(x.ship_on)}. The credit allows shipment until {_d(last_ship)}.", "44C",
              ask=f"Field 44C: latest date of shipment {_d(room)}. Field 31D: date of expiry {_d(room + timedelta(days=21))}.",
              why=f"The goods will be ready to ship on {_d(x.ship_on)}.")  # fmt: skip
    if c.expiry_date and c.latest_shipment and not too_late:
        room_left = (c.expiry_date - c.latest_shipment).days
        expiry = f"Field 31D: date of expiry {_d(c.latest_shipment + timedelta(days=21))}."
        if room_left < 0:
            x.add(Weight.STOP, "Shipment is allowed after the credit has expired", f"Shipment may be as late as {_d(c.latest_shipment)}, but the credit expires on {_d(c.expiry_date)}.",
                  "31D", ask=expiry, why="The credit now expires before the latest date of shipment.")  # fmt: skip
        elif room_left < min(period, 10):
            x.add(Weight.ASK, "Little time between shipment and expiry", f"If you ship on the last day allowed, {room_left} days are left to collect every document and present it.",
                  "31D", ask=expiry, why=f"The credit expires {room_left} days after the latest date of shipment, which is too short to collect the documents.")  # fmt: skip
        elif room_left < period:
            x.add(Weight.WATCH, "The credit expires before the presentation period ends", f"Shipping on the last day leaves {room_left} days, not {period}.", "31D")  # fmt: skip
    if c.presentation_days is not None and c.presentation_days < 10 and not c.has_condition("stale_ok"):
        x.add(Weight.ASK, "Short presentation period", f"You have {c.presentation_days} days after shipment. The bill of lading alone often takes several of them.",
              "48", ask="Field 48: 21 DAYS AFTER THE DATE OF SHIPMENT.", cites="UCP 600 art. 14(c)",
              why=f"{c.presentation_days} days after shipment are too few to receive the transport document and present it.")  # fmt: skip


@_check
def _where_it_is_paid(x: _Ctx) -> None:
    c = x.credit
    home, place = find_country(c.beneficiary), find_country(c.expiry_place)
    here = f"ANY BANK IN {home}" if home else "ANY BANK"
    if home and place and home != place:
        x.add(Weight.ASK, "The credit expires abroad", f"Documents have to arrive in {place.title()} by the expiry date. A courier delay would be your loss.", "31D", c.expiry_place,
              f"Field 31D: place of expiry {home}. Field 41D: available with {here}.", "UCP 600 art. 6(d)", "We present documents through a bank in our own country.")  # fmt: skip
    if c.drawee and c.applicant and compare_party(c.applicant, c.drawee).match is not Match.DIFFERENT:
        x.add(Weight.ASK, "Drafts are drawn on the buyer", "UCP 600 rules this out, because the bank has to pay, not the buyer.", "42D", c.drawee,
              "Field 42: drafts drawn on the issuing bank.", "UCP 600 art. 6(c)", "UCP 600 does not allow drafts drawn on the applicant.")  # fmt: skip
    if m := re.search(r"(\d{2,3})\s*DAYS", fold(f"{c.draft_tenor} {c.tags.get('42P', '')} {c.tags.get('42M', '')}")):
        x.add(Weight.WATCH, "You will be paid later", f"Payment comes {m[1]} days after the date the credit names. Your price should cover the wait.", "42C", c.draft_tenor or None)  # fmt: skip
    if fold(c.tags.get("49", "")).startswith("WITHOUT") and c.issuing_bank:
        x.add(Weight.WATCH, "Only the issuing bank promises to pay", "No bank in your country has confirmed the credit. If you do not know the issuing bank or its country, ask your bank what a confirmation costs.",
              "49", cites="UCP 600 art. 8")  # fmt: skip


_BUYER = r"(?:THE\s+)?(?:APPLICANT|BUYER|IMPORTER|OPENER|ACCOUNTEE|L/?C\s+OPENER)"
_AGENT = rf"(?:(?:AN?\s+|THE\s+)?(?:AUTHORI[SZ]ED\s+)?(?:REPRESENTATIVE|SIGNATORY|SIGNATORIES|AGENT|OFFICER|PERSON|NOMINEE)S?\s+OF\s+)?{_BUYER}"
_TRAPS: list[tuple[str, Weight, str, str, str, str]] = [
    (rf"(?:SIGNED|COUNTER-?SIGNED|ISSUED|APPROVED|ENDORSED|VERIFIED|AUTHENTICATED|STAMPED|CERTIFIED|ACCEPTED|CONFIRMED)\s+(?:AND\s+\w+\s+)?BY\s+{_AGENT}|{_BUYER}['’]?S?\s+(?:SIGNED\s+|WRITTEN\s+)?(?:APPROVAL|ACCEPTANCE|INSPECTION\s+CERTIFICATE|RECEIPT|CONSENT|SIGNATURE)",
     Weight.STOP, "The buyer controls a document you need", "Without the buyer's cooperation you cannot present this document, so the buyer can stop your payment.",
     "Delete the clause, or have the document issued by an independent inspection company.",
     "We can only present documents that we or a third party can issue without the applicant."),
    (r"\b(?:SPECIMEN|SIGNATURES?)\b.{0,60}\b(?:HELD|ON\s+FILE|RECORDS?)\b|SIGNATURES?\s+MUST\s+(?:MATCH|CONFORM|CORRESPOND)",
     Weight.STOP, "A signature has to match one you cannot see", "The bank compares it with its own records. You have no way of knowing whether it will match.",
     "Delete the requirement that the signature match the bank's records.",
     "We cannot check a signature against records we do not have."),
    (r"(?:CREDIT|L/?C|DC)\b.{0,60}(?:OPERATIVE|EFFECTIVE|WORKABLE|IN\s+FORCE).{0,20}(?:ONLY|AFTER|UPON|WHEN|SUBJECT|ON\s+RECEIPT)|NOT\s+(?:YET\s+)?OPERATIVE|(?:NOT|NON-?)\s?OPERATIVE",
     Weight.STOP, "The credit is not in force yet", "It starts to work only after something else happens. Until then the bank owes you nothing.",
     "Confirm by amendment that the credit is operative, and delete the clause.",
     "We can start production only against a credit that is in force."),
    (r"(?:PAY(?:MENT|ABLE)?|REIMBURSE\w*|HONOU?R|PROCEEDS)\b.{0,80}(?:AFTER|UPON|SUBJECT\s+TO|ONLY\s+(?:AFTER|IF|WHEN)|ON\s+RECEIPT\s+OF)\b.{0,60}(?:GOODS|ARRIVAL|CUSTOMS|CLEARANCE|INSPECTION\s+AT|FUNDS|SALE|FINAL\s+APPROVAL|APPLICANT|IMPORT\s+(?:LICEN|PERMIT))",
     Weight.STOP, "Payment depends on something after shipment", "The bank would pay only once the goods arrive, clear customs, are sold or are accepted. A credit should pay against documents.",
     "Delete the clause, so that payment is against complying documents only.",
     "A documentary credit is payable against documents, not against the goods."),
    (r"(?:VESSEL|SHIPMENT|SHIPPING|PORT|DESTINATION|SHIPPING\s+COMPANY)\b.{0,80}(?:ADVISED|NOMINATED|INSTRUCTED|NOTIFIED|INFORMED|APPROVED|DESIGNATED)\s+(?:LATER|IN\s+DUE\s+COURSE|(?:LATER\s+)?(?:BY|THROUGH|VIA|IN\s+THE\s+FORM\s+OF)\s+(?:(?:AN\s+|WAY\s+OF\s+)*AMENDMENT|(?:THE\s+)?(?:APPLICANT|BUYER|IMPORTER|OPENER|ISSUING\s+BANK)))",
     Weight.ASK, "Shipment waits for the buyer's instructions", "You cannot ship until the buyer names the vessel or gives the go-ahead. If the instruction never comes, the credit is of no use.",
     "Name the vessel, port or shipping company now, or delete the clause.",
     "We need to know this before we can book the shipment."),
    (r"(?:1/3|2/3|ONE|1)\s+(?:FULL\s+)?(?:SET\s+OF\s+)?(?:\(?1?\)?\s*)?ORIGINAL\s+(?:CLEAN\s+|OCEAN\s+)*(?:B/?L|BILLS?\s+OF\s+LADING|TRANSPORT).{0,120}(?:SENT|DISPATCH|FORWARD|COURIER|MAIL).{0,80}(?:APPLICANT|BUYER|IMPORTER|OPENER)|1/3\s+(?:SET\s+)?(?:OF\s+)?(?:ORIGINAL\s+)?(?:B/?L|BILL).{0,100}(?:SENT|COURIER|DIRECT)",
     Weight.STOP, "An original bill of lading goes straight to the buyer", "With one original the buyer can collect the goods, whether or not the bank has paid.",
     "Full set of bills of lading to be presented to the bank. Copies only to the applicant.",
     "Our bank asks for the full set of originals."),
    (r"\b(?:LEGALI[SZ]ED|LEGALI[SZ]ATION|ATTEST(?:ED|ATION)|CONSUL(?:AR|ATE)|EMBASSY|VISAED|NOTARI[SZ]ED|APOSTILLE)\b",
     Weight.WATCH, "A document has to be legalised", "Embassies and consulates can take a week or more. Find out how long before you accept the shipment date.", "", ""),
    (r"\b(?:FIRST[\s-]CLASS|WELL[\s-]KNOWN|QUALIFIED|INDEPENDENT|OFFICIAL|COMPETENT|LOCAL)\b.{0,40}\b(?:SURVEYOR|INSPECT\w+|INSURANCE|INSURER|COMPANY|AUTHORITY|BANK|AGENCY|LABORATORY)",
     Weight.WATCH, "The issuer is described loosely", "Such words let anyone but you issue the document. To avoid an argument, ask the buyer in writing who is meant.", "", ""),
    (r"\b(?:SGS|BUREAU\s+VERITAS|INTERTEK|COTECNA|PRE-?SHIPMENT\s+INSPECTION)\b",
     Weight.WATCH, "An inspection has to be booked", "The inspector has to see the goods before they are loaded. Book it early.", "", ""),
]  # fmt: skip


@_check
def _traps(x: _Ctx) -> None:
    for tag, text in x.clauses():
        # What happens to discrepant documents is the bank's routine, and it does ask the buyer then.
        if re.search(r"DISCREPAN|WAIVE", flat := _flat(text)) or tag.startswith("42"):
            continue
        for pattern, weight, title, message, ask, why in _TRAPS:
            if re.search(pattern, flat):
                cite = "UCP 600 art. 3" if title == "The issuer is described loosely" else "UCP 600 art. 4" if weight is Weight.STOP else ""  # fmt: skip
                x.add(weight, title, message, tag, text, ask or None, cite, why or None)


@_check
def _trade_term(x: _Ctx) -> None:
    c = x.credit
    term = trade_term(c.goods)
    if not term:
        return
    code = term[0]
    insurance = c.requirement_for(DocType.INSURANCE)
    freight = next((r for r in c.requirements if r.freight and set(r.doc_types) & TRANSPORT), None)
    if insurance and code in ("EXW", "FCA", "FAS", "FOB", "CFR", "CPT"):
        x.add(Weight.ASK, "Insurance asked for under the wrong trade term", f"Under {code} the buyer insures the goods, yet you have to present an insurance document.", "46A", insurance.text,
              "Delete the insurance document, or change the price and trade term to CIF or CIP.", "Incoterms 2020", f"The price is {code}, under which the buyer insures the goods.")  # fmt: skip
    if code in ("CIF", "CIP") and not insurance:
        x.add(Weight.WATCH, "No insurance document is asked for", f"The price is {code}, so you still have to insure the goods for the buyer.", "46A", cites="Incoterms 2020")  # fmt: skip
    if freight and freight.freight == "prepaid" and code in ("EXW", "FCA", "FAS", "FOB"):
        x.add(Weight.ASK, "Freight terms do not fit", f"Under {code} the buyer pays the freight, but the transport document has to say prepaid.", "46A", freight.text,
              "Transport document marked FREIGHT COLLECT.", "Incoterms 2020", f"The price is {code}, under which the buyer pays the freight.")  # fmt: skip
    if freight and freight.freight == "collect" and code in ("CFR", "CIF", "CPT", "CIP", "DAP", "DPU", "DDP"):
        x.add(Weight.ASK, "Freight terms do not fit", f"Under {code} you pay the freight, but the transport document has to say collect.", "46A", freight.text,
              "Transport document marked FREIGHT PREPAID.", "Incoterms 2020", f"The price is {code}, under which we pay the freight.")  # fmt: skip
    by_air = any(set(r.doc_types) & {DocType.AIR_WAYBILL, DocType.ROAD_WAYBILL, DocType.RAIL_WAYBILL} for r in c.requirements)  # fmt: skip
    if by_air and code in ("FAS", "FOB", "CFR", "CIF"):
        better = {"FAS": "FCA", "FOB": "FCA", "CFR": "CPT", "CIF": "CIP"}[code]
        x.add(Weight.WATCH, "The trade term is meant for sea transport", f"{code} is written for goods loaded on a ship. {better} is the matching term here. Banks do not refuse for this, but the risk between you and the buyer is unclear.",
              "45A", cites="Incoterms 2020")  # fmt: skip


@_check
def _money(x: _Ctx) -> None:
    c = x.credit
    prices = _PRICE.findall(c.goods.upper())
    quantities = goods_quantities(c.goods)
    if c.max_amount is None or len(prices) != 1 or len(quantities) != 1:
        return
    price, unit, quantity = parse_number(prices[0][1]), normal_unit(prices[0][2]), quantities[0]
    if price is None or unit != quantity.unit:
        return
    total = price * quantity.amount
    shown = Money(total, c.currency)
    if total > c.max_amount:
        x.add(Weight.STOP, "The credit is too small for the goods", f"{quantity} at {c.currency} {price:,.2f} comes to {shown}. The credit pays at most {Money(c.max_amount, c.currency)}.",
              "32B", ask=f"Field 32B: {shown}.", cites="UCP 600 art. 18(b)", why="The quantity and unit price in field 45A come to more than the credit amount.")  # fmt: skip
    elif c.amount is not None and c.partial_shipment == "not_allowed" and total < c.amount * Decimal("0.95"):
        x.add(Weight.ASK, "The credit is larger than the goods described", f"{quantity} at {c.currency} {price:,.2f} comes to {shown}, against a credit for {Money(c.amount, c.currency)}. One of the figures is probably wrong.",
              "32B", ask="Correct the amount, the quantity or the unit price, whichever is wrong.", why=f"Quantity and unit price in field 45A come to {shown}, not {Money(c.amount, c.currency)}.")  # fmt: skip


@_check
def _goods(x: _Ctx) -> None:
    c = x.credit
    quantities = goods_quantities(c.goods)
    if len(quantities) == 1 and not c.has_condition("tolerance"):
        q = quantities[0]
        if q.unit in COUNTED_UNITS and not re.search(
            r"\+/-|MORE\s+OR\s+LESS|PLUS\s*/?\s*(?:OR\s*)?MINUS|\bABOUT\b|\bAPPROX", fold(c.goods)
        ):
            x.add(Weight.WATCH, "The quantity has to be exact", f"Goods counted in pieces get no tolerance unless the credit gives one for the quantity. {fmt_decimal(q.amount - 1)} instead of {fmt_decimal(q.amount)} would be a discrepancy unless partial shipments are allowed.",
                  "45A", cites="UCP 600 art. 30(b)")  # fmt: skip
    if c.partial_shipment == "not_allowed":
        x.add(Weight.WATCH, "Everything has to go in one shipment", "If part of the order is late, the whole shipment waits.", "43P", c.tags.get("43P"))  # fmt: skip


@_check
def _consignment(x: _Ctx) -> None:
    for r in x.credit.requirements:
        if not set(r.doc_types) & TRANSPORT or not r.consignee:
            continue
        name = fold(r.consignee)
        if re.search(r"\bORDER\b", name):
            continue
        if re.search(r"APPLICANT|BUYER", name) or compare_party(x.credit.applicant, r.consignee).match is not Match.DIFFERENT:  # fmt: skip
            x.add(Weight.WATCH, "The goods are consigned to the buyer", "The carrier may hand them over to the buyer before the bank has paid. Consigned to the issuing bank, they stay under the bank's control.",
                  "46A", r.text, "Transport document consigned to the issuing bank, notify applicant.")  # fmt: skip


@_check
def _conditions(x: _Ctx) -> None:
    for c in x.credit.conditions:
        if c.kind == "unrecognised" and not any(p.clause == c.text for p in x.points):
            x.add(Weight.WATCH, "A condition to read yourself", "This program does not know it. A condition that names no document is disregarded by the bank, but your contract may still hold you to it.",
                  "47A", c.text, cites="UCP 600 art. 14(h)")  # fmt: skip
        elif c.kind == "discrepancy_fee":
            x.add(Weight.WATCH, "Mistakes cost a fee", CONDITION_NOTES[c.kind], "47A", c.text)


_ISSUER = {
    DocType.INVOICE: "You",
    DocType.PACKING_LIST: "You",
    DocType.WEIGHT_LIST: "You",
    DocType.DRAFT: "You",
    DocType.BENEFICIARY_CERT: "You",
    DocType.INSURANCE: "Your insurer",
    DocType.ORIGIN: "Chamber of commerce",
    DocType.INSPECTION: "Inspection company",
    DocType.AIR_WAYBILL: "The airline or its agent",
}


def _tidy(name: str) -> str:
    """The issuer without what the credit says about it, in ordinary capitals."""
    name = re.split(r",|\s+(?:WHOSE|WHICH|WHO|THAT|IN|AND|STATING|SHOWING|CERTIFYING|CONFIRMING)\b", name, flags=re.I)[
        0
    ]
    if re.search(rf"\b{_BUYER}\b", fold(name)):
        return "The buyer or someone the buyer names"
    return re.sub(r"\b(Of|The|And|For)\b", lambda m: m[0].lower(), name.strip().title())


def _job(r: Requirement, ship_by: date | None) -> Job:
    kind = r.doc_types[0]
    who = _tidy(r.issuer) if r.issuer else "The carrier or its agent" if kind in TRANSPORT and kind not in _ISSUER else _ISSUER.get(kind, "Ask the buyer")  # fmt: skip
    if who.upper() in ("BENEFICIARY", "THE BENEFICIARY"):
        who = "You"
    parts = []
    if r.full_set:
        parts.append("every original")
    elif r.originals:
        parts.append(f"{r.originals} original{'s' if r.originals != 1 else ''}")
    if r.copies:
        parts.append(f"{r.copies} cop{'ies' if r.copies != 1 else 'y'}")
    note = ""
    if kind is DocType.INSURANCE:
        note = "Cover has to start no later than the day of shipment."
    elif kind is DocType.INSPECTION:
        note = "Has to happen before loading."
    before = ship_by if kind in (DocType.INSURANCE, DocType.INSPECTION) else None
    return Job(
        document=r.label,
        issued_by=who,
        needed=" and ".join(parts) or "1 original",
        before=before,
        note=note,
        clause=r.text,
    )


def review(credit: Credit, today: date, ship_on: date | None = None, calendar: BankCalendar | None = None) -> Intake:
    x = _Ctx(credit, today, ship_on, calendar or BankCalendar())
    for check in _CHECKS:
        check(x)
    order = list(Weight)
    x.points.sort(key=lambda p: order.index(p.weight))
    ship_by = ship_on or credit.latest_shipment
    period = credit.presentation_days if credit.presentation_days is not None else 21
    days: list[tuple[date, str]] = []
    if ship_on:
        days.append((ship_on, "You plan to ship"))
    if credit.latest_shipment:
        days.append((credit.latest_shipment, "Last day to ship"))
    limits = [x.calendar.roll_forward(credit.expiry_date)] if credit.expiry_date else []
    if ship_by and not credit.has_condition("stale_ok"):
        limits.append(x.calendar.roll_forward(ship_by + timedelta(days=period)))
    if limits and not (ship_on and ship_on > min(limits)):
        days.append((min(limits), "Last day to present" + (", if you ship as planned" if ship_on else ", if you ship on the last day")))  # fmt: skip
    if credit.expiry_date:
        days.append((credit.expiry_date, "The credit expires"))
    return Intake(
        credit=credit,
        today=today,
        ship_on=ship_on,
        points=x.points,
        deadlines=[Deadline(day=d, label=t, days_left=(d - today).days) for d, t in sorted(days, key=lambda p: p[0])],
        jobs=[_job(r, ship_by) for r in credit.requirements],
    )


def amendment_request(i: Intake) -> str:
    """A letter to the buyer. The bank only amends on the buyer's instruction."""
    c = i.credit
    asks = [p for p in i.points if p.ask and p.weight is not Weight.WATCH]
    if not asks:
        return "No amendment is needed. Nothing in the credit has to be changed before you ship.\n"
    buyer = c.applicant.split("\n")[0] or "the applicant"
    out = [
        f"To: {buyer}",
        f"Credit: {c.number}" + (f", issued by {c.issuing_bank.splitlines()[0]}" if c.issuing_bank else ""),
        f"Date: {_d(i.today)}",
        "",
        "Dear Sirs,",
        "",
        *textwrap.wrap(f"Thank you for the credit. Before we can ship we need the following {'change' if len(asks) == 1 else 'changes'}. Please instruct your bank to issue an amendment.", 92),
    ]  # fmt: skip
    for n, p in enumerate(asks, start=1):
        tab = " " * len(f"{n}. ")
        out += ["", *textwrap.wrap(f"{n}. {p.ask}", 92, subsequent_indent=tab)]
        if p.clause and p.tag in ("46A", "47A"):
            out += textwrap.wrap(f'Now reads (field {p.tag}): "{" ".join(p.clause.split())}"', 92, initial_indent=tab, subsequent_indent=tab)  # fmt: skip
        if p.why:
            out += textwrap.wrap(f"Reason: {p.why}", 92, initial_indent=tab, subsequent_indent=tab)
    out += ["", *textwrap.wrap("We will arrange shipment once the amendment has reached us through our bank.", 92), "", "Yours faithfully,", c.beneficiary.split("\n")[0]]  # fmt: skip
    return "\n".join(out) + "\n"


def _low(name: str) -> str:
    return name[0].lower() + name[1:] if name.split()[0] in ("You", "Your", "The", "Ask") else name


def as_text(i: Intake) -> str:
    c = i.credit
    out = [f"Credit {c.number}", i.headline, ""]
    out += [f"  {_d(d.day):<18} {d.label} ({d.days_left} days)" for d in i.deadlines]
    names = {Weight.STOP: "Have this amended before you ship", Weight.ASK: "Ask for a change", Weight.WATCH: "Take care"}  # fmt: skip
    for w, name in names.items():
        if points := i.of(w):
            out += ["", name]
            for p in points:
                out.append(f"  {p.title}" + (f" (field {p.tag})" if p.tag else ""))
                out += textwrap.wrap(p.message, 96, initial_indent="    ", subsequent_indent="    ")
                if p.clause and p.tag in ("46A", "47A"):
                    out += textwrap.wrap(f'"{" ".join(p.clause.split())}"', 96, initial_indent="    ", subsequent_indent="    ")  # fmt: skip
                if p.ask:
                    out += textwrap.wrap(f"Ask for: {p.ask}", 96, initial_indent="    ", subsequent_indent="    ")
    if i.jobs:
        out += ["", "Documents to collect"]
        for j in i.jobs:
            when = f", before {_d(j.before)}" if j.before else ""
            out.append(f"  {j.document}: {j.needed}, from {_low(j.issued_by)}{when}")
    return "\n".join(out) + "\n"
