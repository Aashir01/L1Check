"""Plain-text letters made from an examination: a list of corrections and a refusal notice."""

from __future__ import annotations

import textwrap

from ..services import ExaminationView


def _wrap(text: str, indent: str = "   ") -> str:
    return "\n".join(
        textwrap.fill(ln, 92, initial_indent=indent, subsequent_indent=indent) for ln in text.split("\n") if ln.strip()
    )


def _one_line(text: str | None) -> str:
    return " / ".join(ln.strip() for ln in (text or "").split("\n") if ln.strip())


def corrections(view: ExaminationView) -> str:
    """What to change before presenting, grouped by document."""
    cr = view.result.credit
    out = [
        "CORRECTIONS BEFORE PRESENTATION",
        f"Credit: {cr.number}",
        f"Planned presentation: {view.result.presentation_date:%d %B %Y}",
    ]
    if view.result.last_presentation_date:
        out.append(f"Last day to present: {view.result.last_presentation_date:%d %B %Y}")
    groups: dict[str, list[str]] = {}
    for d in [*view.of("discrepancy"), *view.of("warning")]:
        f = d.finding
        # A weight that differs between three documents belongs to the set, not to one of them.
        where = f.doc_names[0] if len(set(f.doc_names)) == 1 else "The set as a whole"
        text = f.message + (f" {f.fix}" if f.fix else "")
        if f.expected:
            text += f"\nCredit or rule: {_one_line(f.expected)}"
        if f.found:
            text += f"\nDocument: {_one_line(f.found)}"
        groups.setdefault(where, []).append(text)
    if not groups:
        out += ["", "Nothing to correct."]
    for where, texts in groups.items():
        out += ["", where.upper()]
        for n, t in enumerate(texts, start=1):
            out.append(f"{n}. " + _wrap(t).lstrip())
    if checks := view.of("review"):
        out += ["", "STILL TO BE CHECKED BY A PERSON"]
        for n, d in enumerate(checks, start=1):
            who = f"{', '.join(dict.fromkeys(d.finding.doc_names))}: " if d.finding.doc_names else ""
            tail = f"\nCredit: {_one_line(d.finding.expected)}" if d.finding.expected else ""
            out.append(f"{n}. " + _wrap(who + d.finding.message + tail).lstrip())
    return "\n".join(out) + "\n"


def refusal_notice(view: ExaminationView) -> str:
    """A draft of the single notice UCP 600 art. 16(c) requires from a bank that refuses documents."""
    cr = view.result.credit
    found = view.of("discrepancy")
    out = [
        "DRAFT NOTICE OF REFUSAL (UCP 600 ARTICLE 16)",
        "",
        f"Credit number: {cr.number}",
        f"Beneficiary: {_one_line(cr.beneficiary)}",
        f"Presentation received: {view.result.presentation_date:%d %B %Y}",
        f"Amount claimed: {view.result.claimed or 'not stated'}",
        f"Notice must be given by: {view.result.respond_by:%d %B %Y}, close of business",
        "",
    ]
    if not found:
        return "\n".join([*out, "No discrepancies are recorded, so there is nothing to refuse."]) + "\n"
    out += ["We refuse to honour or negotiate because of the following discrepancies:", ""]
    for n, d in enumerate(found, start=1):
        f = d.finding
        docs = f"{', '.join(dict.fromkeys(f.doc_names))}: " if f.doc_names else ""
        detail = f" (document shows {_one_line(f.found)})" if f.found and len(_one_line(f.found)) < 90 else ""
        out.append(f"{n}. " + _wrap(f"{docs}{f.message.rstrip('.')}{detail}.").lstrip())
    out += [
        "",
        "Disposal of documents (keep one, delete the others):",
        "- We are holding the documents pending further instructions from the presenter.",
        "- We are holding the documents until we receive a waiver from the applicant and agree to accept it, or",
        "  receive further instructions from the presenter before agreeing to accept a waiver.",
        "- We are returning the documents.",
        "- We are acting in accordance with instructions previously received from the presenter.",
        "",
        "Only one notice may be given. A discrepancy left out of it cannot be raised later.",
    ]
    return "\n".join(out) + "\n"
