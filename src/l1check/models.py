"""Domain objects passed between extraction, the rules and the reports."""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from .fields import DocType
from .parsing import values


class FieldValue(BaseModel):
    value: str
    quote: str | None = None
    page: int | None = None
    source: Literal["model", "text", "manual"] = "text"
    # True: the quote was found in the file's own text. False: it was not. None: nothing to check against.
    verified: bool | None = None


class LineItem(BaseModel):
    description: str = ""
    quantity: str = ""
    unit_price: str = ""
    amount: str = ""


class DocumentData(BaseModel):
    """What was read from one presented document."""

    id: str = ""
    name: str = ""
    doc_type: DocType = DocType.OTHER
    fields: dict[str, FieldValue] = Field(default_factory=dict)
    items: list[LineItem] = Field(default_factory=list)
    text: str = ""
    originals_presented: int | None = None
    copies_presented: int | None = None

    @property
    def label(self) -> str:
        title = self.get("title")
        if self.doc_type is DocType.OTHER and title:
            return title.strip().capitalize()
        return self.doc_type.label

    def get(self, name: str) -> str | None:
        f = self.fields.get(name)
        return f.value.strip() if f and f.value.strip() else None

    def date_of(self, name: str) -> date | None:
        d = values.parse_date(self.get(name))
        return d.value if d else None

    def money_of(self, name: str) -> values.Money | None:
        return values.parse_money(self.get(name))

    def quantity_of(self, name: str) -> values.Quantity | None:
        return values.parse_quantity(self.get(name))

    def bool_of(self, name: str) -> bool | None:
        return values.parse_bool(self.get(name))

    def int_of(self, name: str) -> int | None:
        q = values.parse_quantity(self.get(name))
        if q:
            return int(q.amount)
        return values.words_to_int((self.get(name) or "").upper().split())

    @property
    def all_text(self) -> str:
        """Everything known about the document's wording, for phrase searches."""
        parts = [self.text, *(f.value for f in self.fields.values()), *(i.description for i in self.items)]
        return "\n".join(p for p in parts if p)


class Requirement(BaseModel):
    """One item of field 46A."""

    index: int
    text: str
    doc_types: list[DocType]
    originals: int | None = None
    copies: int | None = None
    full_set: bool = False
    signed: bool = False
    issuer: str | None = None
    consignee: str | None = None
    notify: str | None = None
    freight: Literal["prepaid", "collect"] | None = None
    blank_endorsed: bool = False
    insurance_percent: Decimal | None = None
    insurance_risks: list[str] = Field(default_factory=list)
    claims_payable: str | None = None
    must_state: list[str] = Field(default_factory=list)

    @property
    def label(self) -> str:
        if self.doc_types == [DocType.OTHER]:
            return self.text.split("\n")[0][:80]
        return " or ".join(t.label for t in self.doc_types)


class Condition(BaseModel):
    """One item of field 47A."""

    index: int
    text: str
    kind: str = "unrecognised"
    value: str | None = None


class Credit(BaseModel):
    tags: dict[str, str] = Field(default_factory=dict)
    number: str = ""
    form: str = ""
    rules: str = ""
    issue_date: date | None = None
    expiry_date: date | None = None
    expiry_place: str = ""
    issuing_bank: str = ""
    applicant: str = ""
    beneficiary: str = ""
    currency: str = ""
    amount: Decimal | None = None
    amount_about: bool = False
    tolerance_plus: Decimal | None = None
    tolerance_minus: Decimal | None = None
    available_with: str = ""
    available_by: str = ""
    draft_tenor: str = ""
    drawee: str = ""
    partial_shipment: Literal["allowed", "not_allowed", "conditional", "unstated"] = "unstated"
    transhipment: Literal["allowed", "not_allowed", "conditional", "unstated"] = "unstated"
    place_of_receipt: str = ""
    port_of_loading: str = ""
    port_of_discharge: str = ""
    final_destination: str = ""
    latest_shipment: date | None = None
    shipment_period: str = ""
    goods: str = ""
    requirements: list[Requirement] = Field(default_factory=list)
    conditions: list[Condition] = Field(default_factory=list)
    presentation_days: int | None = None
    presentation_text: str = ""
    warnings: list[str] = Field(default_factory=list)
    amendments: list[str] = Field(default_factory=list)

    @property
    def max_amount(self) -> Decimal | None:
        if self.amount is None:
            return None
        plus = self.tolerance_plus if self.tolerance_plus is not None else Decimal(10 if self.amount_about else 0)
        return self.amount * (1 + plus / 100)

    def has_condition(self, kind: str) -> bool:
        return any(c.kind == kind for c in self.conditions)

    def requirement_for(self, doc_type: DocType) -> Requirement | None:
        return next((r for r in self.requirements if doc_type in r.doc_types), None)


class Status(StrEnum):
    DISCREPANCY = "discrepancy"
    REVIEW = "review"
    WARNING = "warning"
    PASS = "pass"  # noqa: S105

    @property
    def label(self) -> str:
        return {
            "discrepancy": "Discrepancy",
            "review": "Needs a person",
            "warning": "Caution",
            "pass": "In order",
        }[self.value]


class Finding(BaseModel):
    rule_id: str
    title: str
    status: Status
    message: str
    cites: list[str] = Field(default_factory=list)
    doc_ids: list[str] = Field(default_factory=list)
    doc_names: list[str] = Field(default_factory=list)
    expected: str | None = None
    found: str | None = None
    fix: str | None = None

    @property
    def key(self) -> str:
        """Identifies the finding across runs. If the facts change the key changes, so an old decision
        about different facts is never carried over."""
        raw = "|".join(
            [self.rule_id, self.status, *sorted(self.doc_ids), self.message, self.expected or "", self.found or ""]
        )
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


class Outcome(StrEnum):
    DISCREPANT = "discrepant"
    REVIEW = "review"
    CLEAN = "clean"

    @property
    def label(self) -> str:
        return {
            "discrepant": "Discrepancies found",
            "review": "No discrepancies found, but some points need a person",
            "clean": "No discrepancies found",
        }[self.value]


class DocumentSummary(BaseModel):
    id: str
    name: str
    label: str
    number: str | None = None
    date: str | None = None
    originals: int | None = None
    copies: int | None = None
    disregarded: bool = False


class Examination(BaseModel):
    credit: Credit
    documents: list[DocumentSummary]
    findings: list[Finding]
    presentation_date: date
    respond_by: date
    last_presentation_date: date | None = None
    shipment_date: date | None = None
    claimed: str | None = None
    engine_version: str
    examined_at: datetime

    def count(self, status: Status) -> int:
        return sum(f.status == status for f in self.findings)

    def by_status(self, status: Status) -> list[Finding]:
        return [f for f in self.findings if f.status == status]

    @property
    def outcome(self) -> Outcome:
        return outcome_of(self.findings)


def outcome_of(findings: list[Finding]) -> Outcome:
    statuses = {f.status for f in findings}
    if Status.DISCREPANCY in statuses:
        return Outcome.DISCREPANT
    return Outcome.REVIEW if Status.REVIEW in statuses else Outcome.CLEAN
