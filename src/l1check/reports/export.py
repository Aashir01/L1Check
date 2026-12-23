"""The examination as HTML, CSV and JSON."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..models import Status
from ..services import ExaminationView

_TEMPLATES = Path(__file__).parent.parent / "web" / "templates"
_env = Environment(
    loader=FileSystemLoader(_TEMPLATES), autoescape=select_autoescape(["html"]), trim_blocks=True, lstrip_blocks=True
)
SECTIONS = [Status.DISCREPANCY, Status.REVIEW, Status.WARNING, Status.PASS]


def nice_date(d: Any) -> str:
    return f"{d.day} {d:%b %Y}" if d else "not known"


_env.filters["nice_date"] = nice_date


def html_report(view: ExaminationView, title: str) -> str:
    css = (_TEMPLATES / "report.css").read_text()
    return _env.get_template("report.html").render(
        view=view, r=view.result, lc=view.result.credit, title=title, css=css, sections=SECTIONS
    )


def _safe_cell(v: str) -> str:
    """Stop spreadsheets from running a cell that starts like a formula."""
    return f"'{v}" if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def csv_report(view: ExaminationView) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(
        [
            "rule",
            "status",
            "title",
            "documents",
            "finding",
            "expected",
            "found",
            "fix",
            "cites",
            "decision",
            "decided_by",
            "note",
        ]
    )
    for d in view.findings:
        f = d.finding
        dec = d.decision
        row = [f.rule_id, d.status.value, f.title, "; ".join(f.doc_names), f.message, f.expected or "", f.found or "", f.fix or "", "; ".join(f.cites),
               dec.verdict if dec else "", dec.user_name if dec else "", dec.note if dec else ""]  # fmt: skip
        w.writerow([_safe_cell(c) for c in row])
    return out.getvalue()


def json_report(view: ExaminationView) -> dict[str, Any]:
    r = view.result
    return {
        "id": view.row.id,
        "case_id": view.row.case_id,
        "outcome": view.outcome.value,
        "examined_at": r.examined_at.isoformat(),
        "engine_version": r.engine_version,
        "credit_number": r.credit.number,
        "presentation_date": r.presentation_date.isoformat(),
        "shipment_date": r.shipment_date.isoformat() if r.shipment_date else None,
        "last_presentation_date": r.last_presentation_date.isoformat() if r.last_presentation_date else None,
        "bank_must_respond_by": r.respond_by.isoformat(),
        "claimed": r.claimed,
        "counts": {s.value: len(view.of(s)) for s in SECTIONS},
        "documents": [d.model_dump() for d in r.documents],
        "findings": [
            {
                "key": d.finding.key,
                **d.finding.model_dump(mode="json"),
                "status": d.status.value,
                "original_status": d.finding.status.value,
                "decision": {
                    "verdict": d.decision.verdict,
                    "note": d.decision.note,
                    "by": d.decision.user_name,
                    "at": d.decision.created_at.isoformat(),
                }
                if d.decision
                else None,
            }
            for d in view.findings
        ],
    }
