"""The rule registry and what a rule gets to work with.

Rules are plain functions. A rule reads the case and records findings. Three things hold for all of them:

* A value that was not read is never treated as fine. The rule records REVIEW and says what is missing.
* A finding cites the article it rests on.
* A rule that crashes becomes a REVIEW finding, so a bug cannot look like a pass.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property

from rapidfuzz import fuzz

from ..calendars import BankCalendar
from ..fields import MARINE, TRANSPORT, DocType
from ..models import Credit, DocumentData, Finding, Requirement, Status
from ..parsing.values import Money
from ..textmatch import normalize

log = logging.getLogger(__name__)

# A document of another type that may still be what the credit asked for: the title alone does not
# decide it, the content does.
_STAND_INS = {
    DocType.BILL_OF_LADING: (DocType.MULTIMODAL,),
    DocType.MULTIMODAL: (DocType.BILL_OF_LADING,),
    DocType.PACKING_LIST: (DocType.WEIGHT_LIST,),
    DocType.WEIGHT_LIST: (DocType.PACKING_LIST,),
}


@dataclass
class Case:
    credit: Credit
    docs: list[DocumentData]
    presentation_date: date
    calendar: BankCalendar = field(default_factory=BankCalendar)
    drawn_to_date: Decimal = Decimal(0)

    # --- which document answers which requirement ---

    @cached_property
    def matches(self) -> dict[int, list[DocumentData]]:
        out: dict[int, list[DocumentData]] = {}
        taken: set[int] = set()
        named = [r for r in self.credit.requirements if r.doc_types != [DocType.OTHER]]
        for req in named:
            hits = [d for d in self.docs if d.doc_type in req.doc_types]
            same_kind = [r for r in named if set(r.doc_types) & set(req.doc_types)]
            if len(same_kind) > 1 and len(hits) > 1:
                # Two items ask for the same kind (say two beneficiary's certificates): share them out.
                free = [d for d in hits if id(d) not in taken]
                hits = sorted(free, key=lambda d: -_likeness(req.text, d))[:1] or hits[:1]
            out[req.index] = hits
            taken |= {id(d) for d in hits}
        for req in named:
            if out[req.index]:
                continue
            stand_ins = {s for t in req.doc_types for s in _STAND_INS.get(t, ())}
            hits = [d for d in self.docs if d.doc_type in stand_ins and id(d) not in taken]
            out[req.index] = hits[:1]
            taken |= {id(d) for d in hits[:1]}
        for req in self.credit.requirements:
            if req.index in out:
                continue
            free = [
                d
                for d in self.docs
                if id(d) not in taken and d.doc_type not in TRANSPORT | {DocType.INVOICE, DocType.DRAFT}
            ]
            best = max(free, key=lambda d: _likeness(req.text, d), default=None)
            if best is not None and _likeness(req.text, best) >= 55:
                out[req.index] = [best]
                taken.add(id(best))
            else:
                out[req.index] = []
        return out

    @cached_property
    def relevant(self) -> list[DocumentData]:
        """Documents the credit calls for. Anything else is disregarded (art. 14(g))."""
        ids = {id(d) for docs in self.matches.values() for d in docs}
        return [d for d in self.docs if id(d) in ids or d.doc_type in (DocType.INVOICE, DocType.DRAFT)]

    def of(self, *types: DocType) -> list[DocumentData]:
        return [d for d in self.relevant if d.doc_type in types]

    @property
    def invoices(self) -> list[DocumentData]:
        return self.of(DocType.INVOICE)

    @property
    def transport(self) -> list[DocumentData]:
        return self.of(*TRANSPORT)

    def requirement_of(self, doc: DocumentData) -> Requirement | None:
        for req in self.credit.requirements:
            if any(d is doc for d in self.matches.get(req.index, [])):
                return req
        return None

    # --- figures several rules share ---

    def shipment_date(self, doc: DocumentData) -> date | None:
        """UCP 600 arts. 19 to 25: a dated on board or dispatch notation outranks the issue date."""
        noted = doc.date_of("on_board_date")
        if noted:
            return noted
        if doc.doc_type in MARINE and doc.bool_of("on_board") is not True:
            return None
        return doc.date_of("date")

    @cached_property
    def one_shipment(self) -> bool:
        """Several transport documents for one voyage on one vessel are one shipment (art. 31(b))."""
        from ..textmatch import Match
        from .cross import compare_vessel

        docs = self.transport
        if len(docs) < 2:
            return True
        first = docs[0]
        for d in docs[1:]:
            a, b = first.get("vessel") or first.get("flight"), d.get("vessel") or d.get("flight")
            if not a or not b or compare_vessel(a, b).match is Match.DIFFERENT:
                return False
        return True

    @cached_property
    def shipped_on(self) -> date | None:
        """The date the presentation period runs from."""
        dates = [d for doc in self.transport if (d := self.shipment_date(doc))]
        if not dates:
            return None
        return max(dates) if self.one_shipment else min(dates)

    @cached_property
    def presentation_period(self) -> int | None:
        if self.credit.has_condition("stale_ok"):
            return None
        return self.credit.presentation_days if self.credit.presentation_days is not None else 21

    @cached_property
    def last_presentation(self) -> date | None:
        """The earlier of expiry and the presentation period, each moved past days the bank is closed."""
        limits = []
        if self.credit.expiry_date:
            limits.append(self.calendar.roll_forward(self.credit.expiry_date))
        if self.shipped_on and self.presentation_period is not None:
            limits.append(self.calendar.roll_forward(self.shipped_on + timedelta(days=self.presentation_period)))
        return min(limits) if limits else None

    @cached_property
    def invoice_total(self) -> Money | None:
        totals = [inv.money_of("total_amount") for inv in self.invoices]
        if not totals or any(t is None for t in totals):
            return None
        amounts = [t for t in totals if t is not None]
        if len({t.currency for t in amounts}) > 1:
            return None
        return Money(sum((t.amount for t in amounts), Decimal(0)), amounts[0].currency)

    @cached_property
    def claimed(self) -> Money | None:
        """What the bank is asked to pay: the drafts if there are any, otherwise the invoices."""
        drafts = [d.money_of("draft_amount") for d in self.of(DocType.DRAFT)]
        # A draft in two parts (first and second of exchange) is one demand, not two.
        unique = {m.amount: m for m in drafts if m}
        if len(unique) == 1:
            return next(iter(unique.values()))
        return self.invoice_total


def _likeness(requirement: str, doc: DocumentData) -> float:
    title = doc.get("title") or doc.name
    want = normalize(requirement)
    return max(
        fuzz.token_set_ratio(normalize(title), want),
        fuzz.partial_ratio(normalize(doc.get("certified_text") or "-"), want) if doc.get("certified_text") else 0,
    )


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    cites: tuple[str, ...]
    about: str
    fn: Callable[[Check], None]


class Check:
    """Handed to a rule: the case, plus a place to put findings."""

    def __init__(self, case: Case, rule: Rule):
        self.case = case
        self.credit = case.credit
        self.rule = rule
        self.findings: list[Finding] = []

    def _add(self, status: Status, message: str, docs: tuple[DocumentData, ...], cites: list[str] | None,
             expected: object, found: object, fix: str | None) -> None:  # fmt: skip
        self.findings.append(
            Finding(
                rule_id=self.rule.id,
                title=self.rule.title,
                status=status,
                message=message,
                cites=cites or list(self.rule.cites),
                doc_ids=[d.id for d in docs],
                doc_names=[d.label for d in docs],
                expected=None if expected is None else str(expected),
                found=None if found is None else str(found),
                fix=fix,
            )
        )

    def ok(
        self,
        message: str,
        *docs: DocumentData,
        expected: object = None,
        found: object = None,
        cites: list[str] | None = None,
    ) -> None:
        self._add(Status.PASS, message, docs, cites, expected, found, None)

    def bad(
        self,
        message: str,
        *docs: DocumentData,
        expected: object = None,
        found: object = None,
        fix: str | None = None,
        cites: list[str] | None = None,
    ) -> None:
        self._add(Status.DISCREPANCY, message, docs, cites, expected, found, fix)

    def warn(
        self,
        message: str,
        *docs: DocumentData,
        expected: object = None,
        found: object = None,
        fix: str | None = None,
        cites: list[str] | None = None,
    ) -> None:
        self._add(Status.WARNING, message, docs, cites, expected, found, fix)

    def review(
        self,
        message: str,
        *docs: DocumentData,
        expected: object = None,
        found: object = None,
        fix: str | None = None,
        cites: list[str] | None = None,
    ) -> None:
        self._add(Status.REVIEW, message, docs, cites, expected, found, fix)

    def unread(
        self,
        what: str,
        doc: DocumentData,
        consequence: str = "If the document does not show it, that is a discrepancy.",
    ) -> None:
        self.review(f"{what} was not read from the {doc.label.lower()}. {consequence}", doc)


RULES: list[Rule] = []


def rule(id: str, title: str, *cites: str, about: str) -> Callable[[Callable[[Check], None]], Callable[[Check], None]]:
    def wrap(fn: Callable[[Check], None]) -> Callable[[Check], None]:
        if any(r.id == id for r in RULES):
            raise RuntimeError(f"Duplicate rule id {id}")
        RULES.append(Rule(id, title, cites, about, fn))
        return fn

    return wrap


def run_rules(case: Case) -> list[Finding]:
    out: list[Finding] = []
    for r in RULES:
        check = Check(case, r)
        try:
            r.fn(check)
        except Exception:
            log.exception("Rule %s failed", r.id)
            check.findings.clear()
            check.review("This check could not be completed because of an internal error. Check the point by hand.")
        out += check.findings
    return out


def resolve_party(text: str, credit: Credit) -> tuple[str, str]:
    """Turn "APPLICANT" or "ISSUING BANK" into the name in the credit. Returns (who, name)."""
    t = text.upper()
    if "APPLICANT" in t or "ACCOUNTEE" in t or "OPENER" in t:
        return "the applicant", credit.applicant
    if "BENEFICIARY" in t:
        return "the beneficiary", credit.beneficiary
    if any(w in t for w in ("ISSUING BANK", "OPENING BANK", "OURSELVES", "OUR ORDER", "ORDER OF US")) or t.strip() in (
        "US",
        "OUR BANK",
    ):
        return "the issuing bank", credit.issuing_bank
    return "", text
