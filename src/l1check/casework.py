"""What a case can do besides being examined: check the credit on arrival, draft documents, record what the
bank said, and leave with the names removed."""

from __future__ import annotations

import io
import secrets
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from . import drafting, intake, redact
from .accuracy import CaseScore, Report, score_answer
from .calendars import BankCalendar
from .casefile import BankAnswer, BankReason
from .config import Settings
from .db import BankAnswerRow, Case, CaseUsage, User, Workspace, now
from .engine import RULES
from .extraction import heuristic
from .ingest import load
from .models import Credit, Status
from .reasons import read_reasons
from .services import (
    UserError,
    add_file,
    audit,
    credit_file,
    current_credit,
    document_data,
    remove_file,
    view_examination,
)
from .storage import Storage
from .textmatch import party_name, tokens

RULE_TITLES = {r.id: r.title for r in RULES}


def calendar_of(case: Case) -> BankCalendar:
    return BankCalendar.build(case.weekend, [date.fromisoformat(h) for h in case.holidays])


def credit_of(case: Case) -> Credit:
    credit = current_credit(case)
    if credit is None:
        raise UserError("Add the letter of credit first, and wait until it has been read.")
    return credit


def check_credit(case: Case, ship_on: date | None = None, today: date | None = None) -> intake.Intake:
    return intake.review(credit_of(case), today or date.today(), ship_on, calendar_of(case))


# --- drafting documents ------------------------------------------------------------------------------


@dataclass
class Drafts:
    shipment: drafting.Shipment
    sheets: list[drafting.Sheet]
    letters: list[drafting.Sheet]
    problems: list[Any]

    @property
    def missing(self) -> list[str]:
        return list(dict.fromkeys(m for s in self.sheets for m in s.missing))


def drafts_of(case: Case) -> Drafts:
    credit = credit_of(case)
    shipment = drafting.Shipment.model_validate(case.shipment or {})
    sheets = drafting.draft_documents(credit, shipment)
    problems = drafting.check(credit, sheets, shipment, calendar_of(case)) if case.shipment else []
    return Drafts(shipment, sheets, drafting.instructions(credit, shipment), problems)


def save_shipment(db: Session, user: User, case: Case, shipment: drafting.Shipment) -> None:
    case.shipment = shipment.model_dump(mode="json", exclude_defaults=True)
    # The examination does not look at these, so they must not make it look out of date.
    flag_modified(case, "updated_at")
    audit(db, user, "shipment.saved", shipment.invoice_number, case.id)


def add_drafts_to_case(db: Session, storage: Storage, settings: Settings, user: User, case: Case) -> int:
    """Put the drafts among the documents, in place of the last set of drafts."""
    d = drafts_of(case)
    if d.missing:
        raise UserError(f"Still to fill in: {', '.join(m[0].lower() + m[1:] for m in d.missing)}.")
    names = {f"{s.name} (draft).docx": s for s in d.sheets}
    for old in [f for f in case.files if f.role == "document" and f.filename in names]:
        remove_file(db, storage, user, old, log_it=False)
    for name, s in names.items():
        assert s.doc_type
        f = add_file(db, storage, settings, user, case, role="document", filename=name, data=drafting.as_word(s),
                     forced_type=s.doc_type.value, originals=s.originals, copies=s.copies, queue=False)  # fmt: skip
        f.data = heuristic.extract([drafting.as_text(s)], s.doc_type).model_dump(mode="json")
    return len(names)


# --- what the bank said ------------------------------------------------------------------------------


def bank_key(name: str) -> str:
    """One bank under one name, however its legal form is written."""
    drop = {
        "LTD",
        "PLC",
        "INC",
        "LLC",
        "PJSC",
        "PSC",
        "CORP",
        "CO",
        "AG",
        "SA",
        "NV",
        "BV",
        "THE",
        "SAOG",
        "BHD",
        "JSC",
    }
    return " ".join(t for t in tokens(party_name(name)) if t not in drop)[:120]


def save_answer(db: Session, user: User, case: Case, *, outcome: str, answered_on: date, bank_name: str = "", wording: str | None = None,
                reasons: list[BankReason] | None = None, also_true: list[str] | None = None) -> BankAnswerRow:  # fmt: skip
    """``wording`` is the refusal as the bank wrote it. ``reasons`` replaces what was read from it."""
    if outcome not in ("accepted", "refused"):
        raise UserError("Say whether the bank accepted or refused the documents.")
    if answered_on > date.today():
        raise UserError("The date of the bank's answer is in the future.")
    credit = current_credit(case)
    bank_name = " ".join(party_name(bank_name or (credit.issuing_bank if credit else "")).split())[:200]
    if not bank_key(bank_name):
        raise UserError("Enter the name of the issuing bank. The credit does not give it.")
    if reasons is None:
        reasons = read_reasons((wording or "")[:20_000])[:40]
    if outcome == "accepted":
        reasons = []
    elif not reasons:
        raise UserError("Copy in the reasons the bank gave.")
    if unknown := ({x for r in reasons for x in r.rules} | set(also_true or [])) - RULE_TITLES.keys():
        raise UserError(f"There is no rule called {sorted(unknown)[0][:20]}.")
    row = db.scalar(select(BankAnswerRow).where(BankAnswerRow.case_id == case.id))
    if row is None:
        row = BankAnswerRow(case_id=case.id, workspace_id=case.workspace_id)
        db.add(row)
    row.bank_name, row.bank_key, row.outcome, row.answered_on = bank_name, bank_key(bank_name), outcome, answered_on
    row.reasons = [r.model_dump() for r in reasons]
    row.also_true = sorted(set(also_true or []))
    row.user_name, row.created_at = user.name, now()
    row.score = _score(db, case, row)
    db.flush()
    audit(db, user, "bank.answered", f"{bank_name}: {outcome}, {len(reasons)} reasons", case.id)
    return row


def answer_of(row: BankAnswerRow) -> BankAnswer:
    return BankAnswer.model_validate({"outcome": row.outcome, "reasons": row.reasons, "also_true": row.also_true})


def get_answer(db: Session, case: Case) -> BankAnswerRow | None:
    return db.scalar(select(BankAnswerRow).where(BankAnswerRow.case_id == case.id))


def delete_answer(db: Session, user: User, case: Case) -> None:
    if row := get_answer(db, case):
        db.delete(row)
        audit(db, user, "bank.answer_removed", row.bank_name, case.id)


def _score(db: Session, case: Case, row: BankAnswerRow) -> dict[str, Any] | None:
    """How the program did, going by its own findings and not by what a person decided about them."""
    if not case.examinations:
        return None
    result = view_examination(db, case.examinations[0]).result
    reasons, unconfirmed = score_answer(result.findings, answer_of(row))
    return CaseScore(
        name=case.id, title=case.title, source="real", bank=answer_of(row).outcome, outcome=result.outcome, reasons=reasons,
        reported=result.count(Status.DISCREPANCY), unconfirmed=unconfirmed, to_check=result.count(Status.REVIEW),
    ).model_dump(mode="json")  # fmt: skip


def accuracy(db: Session, user: User) -> Report:
    """The accuracy test, run on this workspace's own cases."""
    rows = db.scalars(
        select(BankAnswerRow)
        .where(BankAnswerRow.workspace_id == user.workspace_id)
        .order_by(BankAnswerRow.created_at.desc())
        .limit(5000)
    )
    return Report(reader="", cases=[CaseScore.model_validate(r.score) for r in rows if r.score])


@dataclass
class BankRecord:
    name: str
    key: str
    answers: int = 0
    refused: int = 0
    points: Counter[str] = field(default_factory=Counter)
    wordings: dict[str, list[str]] = field(default_factory=dict)
    other_reasons: list[str] = field(default_factory=list)
    elsewhere: Counter[str] = field(default_factory=Counter)
    """Points other workspaces were refused for. Filled only for workspaces that share theirs too."""

    def add(self, row: BankAnswerRow) -> None:
        self.answers += 1
        self.refused += row.outcome == "refused"
        for r in row.reasons:
            if r["rules"]:
                self.points[r["rules"][0]] += 1
                self.wordings.setdefault(r["rules"][0], []).append(r["text"])
            else:
                self.other_reasons.append(r["text"])

    def seen(self, rule_id: str) -> int:
        return self.points[rule_id]


def banks(db: Session, user: User) -> list[BankRecord]:
    rows = db.scalars(
        select(BankAnswerRow)
        .where(BankAnswerRow.workspace_id == user.workspace_id)
        .order_by(BankAnswerRow.answered_on.desc())
        .limit(5000)
    )
    out: dict[str, BankRecord] = {}
    for r in rows:
        out.setdefault(r.bank_key, BankRecord(r.bank_name, r.bank_key)).add(r)
    return sorted(out.values(), key=lambda b: (-b.answers, b.name))


ENOUGH_OTHERS = 3
"""Points are shown from other workspaces only when at least this many were refused for the same one."""


def bank_record(db: Session, user: User, name: str, without: Case | None = None) -> BankRecord | None:
    """What is known about a bank. ``without`` leaves out the case being looked at."""
    key = bank_key(name)
    if not key:
        return None
    record = BankRecord(party_name(name), key)
    query = select(BankAnswerRow).where(BankAnswerRow.bank_key == key).order_by(BankAnswerRow.answered_on.desc())
    for r in db.scalars(query.where(BankAnswerRow.workspace_id == user.workspace_id).limit(500)):
        if without is None or r.case_id != without.id:
            record.add(r)
    if user.workspace.share_answers:
        others = query.join(Workspace, Workspace.id == BankAnswerRow.workspace_id).where(
            Workspace.share_answers.is_(True), BankAnswerRow.workspace_id != user.workspace_id
        )
        who: dict[str, set[str]] = {}
        for r in db.scalars(others.limit(5000)):
            for reason in r.reasons:
                for rule in reason["rules"][:1]:
                    who.setdefault(rule, set()).add(r.workspace_id)
        record.elsewhere = Counter({rule: len(w) for rule, w in who.items() if len(w) >= ENOUGH_OTHERS})
    return record if record.answers or record.elsewhere else None


# --- leaving with the names removed ------------------------------------------------------------------


def remove_names(db: Session, storage: Storage, settings: Settings, case: Case, also: list[str], keep: list[str], seed: str) -> redact.Redacted:  # fmt: skip
    f = credit_file(case)
    credit_of(case)
    assert f and f.data
    files = [x for x in case.files if x.role == "document" and x.status == "ready"]
    if not files:
        raise UserError("Add the documents first, and wait until they have been read.")
    docs = []
    for x in files:
        pages: list[str] = []
        if x.storage_key:
            src = load(storage.get(x.storage_key), settings.max_pages)
            # A scan has no text to work on. Its values were read or typed in, and those are used instead.
            pages = src.pages if src.has_text and not src.scanned else []
        docs.append(redact.Document(document_data(x), pages, checked=x.reviewed_at is not None))
    answer = get_answer(db, case)
    return redact.redact(
        redact.Presentation(
            tags=dict(f.data["tags"]),
            amendments=[a.data["text"] for a in case.files if a.role == "amendment" and a.status == "ready" and a.data],
            documents=docs,
            presentation_date=case.presentation_date,
            calendar=calendar_of(case),
            weekend=list(case.weekend),
            holidays=[date.fromisoformat(h) for h in case.holidays],
            drawn_to_date=Decimal(case.drawn_to_date),
            answer=answer_of(answer) if answer else None,
        ),
        also,
        keep,
        seed,
    )


def new_seed() -> str:
    return secrets.token_hex(16)


def as_zip(r: redact.Redacted) -> bytes:
    """A case folder the accuracy test can read. The list of what was replaced stays out of it."""
    if r.leaks:
        raise UserError("Some names are still in the text, so there is nothing to download yet.")
    out = io.BytesIO()
    folder = f"case-{secrets.token_hex(4)}"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in {**r.files, "case.json": r.case_json()}.items():
            z.writestr(f"{folder}/{name}", text)
    return out.getvalue()


# --- how much a workspace uses -----------------------------------------------------------------------


@dataclass
class Usage:
    used: int
    limit: int | None

    @property
    def left(self) -> int | None:
        return None if self.limit is None else max(0, self.limit - self.used)


def usage(db: Session, settings: Settings, workspace: Workspace) -> Usage:
    used = db.scalar(select(func.count()).where(CaseUsage.workspace_id == workspace.id, CaseUsage.month == _month())) or 0  # fmt: skip
    limit = workspace.monthly_cases if workspace.monthly_cases is not None else settings.monthly_cases
    return Usage(used, limit or None)


def _month() -> str:
    return f"{now():%Y-%m}"


def count_case(db: Session, settings: Settings, case: Case) -> None:
    """A case counts once a month, however often it is examined. Fixing documents should not cost extra."""
    if db.get(CaseUsage, (case.workspace_id, _month(), case.id)):
        return
    workspace = db.get(Workspace, case.workspace_id)
    assert workspace
    u = usage(db, settings, workspace)
    if u.left == 0:
        raise UserError(f"This workspace can examine {u.limit} cases a month and has used them all. Cases already examined this month can still be examined again.")  # fmt: skip
    try:
        with db.begin_nested():
            db.add(CaseUsage(workspace_id=case.workspace_id, month=_month(), case_id=case.id))
    except IntegrityError:
        pass  # another request counted this case a moment ago


def set_limit(db: Session, email: str, limit: int | None) -> Workspace:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        raise UserError(f"There is no account for {email}.")
    user.workspace.monthly_cases = limit
    audit(db, user, "limit.changed", "default" if limit is None else str(limit or "none"))
    return user.workspace


def bank_name_of(case: Case) -> str:
    credit = current_credit(case)
    return party_name(credit.issuing_bank) if credit else ""
