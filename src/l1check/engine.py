"""Run every rule over a presentation and collect the results."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from . import __version__
from .calendars import BankCalendar
from .models import Credit, DocumentData, DocumentSummary, Examination, Status

# Importing a rule module registers its rules.
from .rules import credit, cross, insurance, invoice, presentation, transport  # noqa: F401
from .rules.base import RULES, Case, run_rules

__all__ = ["RULES", "examine"]

_GROUPS = ["LC", "PR", "IN", "DR", "TR", "IS", "XD"]
RULES.sort(key=lambda r: (_GROUPS.index(r.id[:2]), r.id))

_ORDER = {Status.DISCREPANCY: 0, Status.REVIEW: 1, Status.WARNING: 2, Status.PASS: 3}


def examine(
    lc: Credit,
    documents: list[DocumentData],
    presentation_date: date,
    calendar: BankCalendar | None = None,
    drawn_to_date: Decimal = Decimal(0),
) -> Examination:
    docs = []
    for i, d in enumerate(documents, start=1):
        docs.append(d if d.id else d.model_copy(update={"id": f"doc-{i}"}))
    case = Case(lc, docs, presentation_date, calendar or BankCalendar(), drawn_to_date)
    findings = run_rules(case)
    findings.sort(key=lambda f: _ORDER[f.status])  # stable, so rule order holds inside each group
    relevant = {d.id for d in case.relevant}
    return Examination(
        credit=lc,
        documents=[
            DocumentSummary(
                id=d.id,
                name=d.name,
                label=d.label,
                number=d.get("number"),
                date=d.get("date"),
                originals=d.originals_presented,
                copies=d.copies_presented,
                disregarded=d.id not in relevant,
            )
            for d in docs
        ],
        findings=findings,
        presentation_date=presentation_date,
        respond_by=case.calendar.add_banking_days(presentation_date, 5),
        last_presentation_date=case.last_presentation,
        shipment_date=case.shipped_on,
        claimed=str(case.claimed) if case.claimed else None,
        engine_version=__version__,
        examined_at=datetime.now(UTC),
    )
