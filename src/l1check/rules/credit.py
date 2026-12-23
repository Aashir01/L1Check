"""Checks on the credit itself: can it be read, and does it contain traps?"""

from __future__ import annotations

from datetime import timedelta

from ..parsing.requirements import CONDITION_NOTES
from ..textmatch import Match, compare_party, find_country
from .base import Check, rule


@rule("LC-01", "Credit is subject to UCP 600", "UCP 600 art. 1",
      about="Field 40E should name UCP. The rules here assume it applies.")  # fmt: skip
def applicable_rules(c: Check) -> None:
    text = c.credit.rules.upper()
    if "EUCP" in text:
        c.review(
            "The credit is subject to eUCP, which adds rules for electronic records. Those are not checked here.",
            found=c.credit.rules,
        )
    elif "UCP" in text:
        c.ok("The credit is subject to UCP.", found=c.credit.rules)
    elif text:
        c.review(
            "The credit names other rules. This examination applies UCP 600, so its results may not hold.",
            found=c.credit.rules,
        )
    else:
        c.warn("The credit does not say which rules apply. This examination assumes UCP 600.")


@rule("LC-02", "Credit was read in full", "UCP 600 art. 14(a)",
      about="Every field the examination depends on has to be readable.")  # fmt: skip
def readable(c: Check) -> None:
    for w in c.credit.warnings:
        c.review(w)
    if not c.credit.requirements:
        c.review("No required documents were found in field 46A, so nothing could be checked against it.")
    if not c.credit.warnings and c.credit.requirements:
        c.ok(f"All key fields were read. Field 46A lists {len(c.credit.requirements)} documents.")


@rule("LC-03", "Terms that make the credit hard to use", "UCP 600 art. 6",
      about="Dates that leave no time to present, an expiry place abroad, and drafts drawn on the applicant.")  # fmt: skip
def workable(c: Check) -> None:
    cr = c.credit
    before = len(c.findings)
    if cr.expiry_date and cr.latest_shipment:
        if cr.latest_shipment > cr.expiry_date:
            c.warn("The latest shipment date is after the credit expires.", expected=cr.expiry_date, found=cr.latest_shipment,
                   fix="Ask the applicant for an amendment.")  # fmt: skip
        elif cr.presentation_days and cr.latest_shipment + timedelta(days=cr.presentation_days) > cr.expiry_date:
            days = (cr.expiry_date - cr.latest_shipment).days
            c.warn(
                f"Shipping on the last permitted day leaves {days} days to present, not {cr.presentation_days}, because the credit expires first."
            )
    home, place = find_country(cr.beneficiary), find_country(cr.expiry_place)
    if home and place and home != place:
        c.warn("The credit expires in another country. Documents have to reach the bank there by the expiry date, so allow for courier time.",
               expected=home.title(), found=place.title(), cites=["UCP 600 art. 6(d)"])  # fmt: skip
    if cr.drawee and cr.applicant and compare_party(cr.applicant, cr.drawee).match is not Match.DIFFERENT:
        c.warn("Drafts are drawn on the applicant. UCP 600 says a credit must not be issued that way.",
               found=cr.drawee, cites=["UCP 600 art. 6(c)"], fix="Ask for an amendment so drafts are drawn on a bank.")  # fmt: skip
    if len(c.findings) == before:
        c.ok("No awkward dates, places or drawees were found.")


@rule("LC-04", "Additional conditions", "UCP 600 art. 14(h)",
      about="Each condition in field 47A is either checked by a rule, explained, or handed to a person.")  # fmt: skip
def conditions(c: Check) -> None:
    for cond in c.credit.conditions:
        if cond.kind == "unrecognised":
            c.review("This condition is not checked automatically. If it names no document that would show compliance, banks disregard it.",
                     expected=cond.text)  # fmt: skip
        elif note := CONDITION_NOTES.get(cond.kind):
            c.ok(note, expected=cond.text)
