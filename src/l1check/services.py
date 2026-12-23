"""What the app does, independent of whether a page, the API or the command line asked for it."""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session

from . import samples, security
from .calendars import WEEKDAYS, BankCalendar
from .config import Settings
from .db import ApiKey, AuditEvent, Case, Decision, ExaminationRow, File, User, Workspace, now
from .engine import examine
from .extraction import ExtractionError, Extractor
from .fields import DocType, fields_for
from .ingest import IngestError, load, pdf_slice, sniff
from .models import Credit, DocumentData, Examination, FieldValue, Finding, LineItem, Outcome, Status, outcome_of
from .parsing.swift import CREDIT_TAGS, CreditParseError, merge
from .storage import Storage

log = logging.getLogger(__name__)


class UserError(ValueError):
    """Something the person can put right. The message is shown to them."""


class NotFound(LookupError):
    pass


def _delete_after_commit(db: Session, storage: Storage, key: str) -> None:
    """If the transaction fails, the case still refers to the file, so it has to stay until then."""
    event.listen(db, "after_commit", lambda _: storage.delete(key), once=True)


# --- accounts ----------------------------------------------------------------------------------------


def _clean_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise UserError("Enter a valid email address.")
    return email


def create_user(db: Session, *, email: str, name: str, password: str, workspace: Workspace | None = None,
                workspace_name: str = "", role: str = "owner", must_change: bool = False) -> User:  # fmt: skip
    email = _clean_email(email)
    if problem := security.password_problem(password, email):
        raise UserError(problem)
    if db.scalar(select(User.id).where(User.email == email)):
        raise UserError("There is already an account with this email address.")
    name = name.strip()[:200] or email.split("@")[0]
    if workspace is None:
        workspace = Workspace(name=(workspace_name.strip() or f"{name}'s workspace")[:200])
        db.add(workspace)
        db.flush()
        role = "owner"
    user = User(
        workspace_id=workspace.id,
        email=email,
        name=name,
        password_hash=security.hash_password(password),
        role=role,
        must_change_password=must_change,
    )
    db.add(user)
    db.flush()
    user.workspace = workspace
    audit(db, user, "user.created", f"{email} ({role})")
    return user


def add_member(db: Session, owner: User, email: str, name: str, role: str) -> tuple[User, str]:
    """Create a colleague's account with a one-time password for the owner to pass on."""
    if role not in ("owner", "member"):
        raise UserError("Choose a role.")
    password = secrets.token_urlsafe(12)
    user = create_user(
        db, email=email, name=name, password=password, workspace=owner.workspace, role=role, must_change=True
    )
    audit(db, owner, "member.added", user.email)
    return user, password


def set_member_active(db: Session, owner: User, user_id: str, active: bool) -> User:
    user = db.get(User, user_id)
    if user is None or user.workspace_id != owner.workspace_id:
        raise NotFound
    if user.id == owner.id:
        raise UserError("You cannot deactivate your own account.")
    user.active = active
    if not active:
        security.end_sessions(db, user.id)
        db.execute(
            update(ApiKey).where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None)).values(revoked_at=now())
        )
    audit(db, owner, "member.activated" if active else "member.deactivated", user.email)
    return user


def change_password(db: Session, user: User, current: str, new: str, keep_session: str | None) -> None:
    if not security.check_password(current, user.password_hash):
        raise UserError("The current password is not right.")
    if problem := security.password_problem(new, user.email):
        raise UserError(problem)
    user.password_hash = security.hash_password(new)
    user.must_change_password = False
    security.end_sessions(db, user.id, keep=keep_session)
    audit(db, user, "password.changed")


def audit(db: Session, user: User, action: str, detail: str = "", case_id: str | None = None) -> None:
    db.add(
        AuditEvent(
            workspace_id=user.workspace_id, case_id=case_id, user_name=user.name, action=action, detail=detail[:2000]
        )
    )


# --- calendar input ----------------------------------------------------------------------------------


def clean_weekend(days: list[str]) -> list[str]:
    out = [d for d in WEEKDAYS if d in {x.lower()[:3] for x in days}]
    if len(out) == 7:
        raise UserError("The bank must be open at least one day a week.")
    return out


def clean_holidays(text: str | list[str]) -> list[str]:
    parts = re.split(r"[\s,;]+", text.strip()) if isinstance(text, str) else text
    out = set()
    for p in filter(None, parts):
        try:
            out.add(date.fromisoformat(p).isoformat())
        except ValueError:
            raise UserError(f"'{p}' is not a date. Write holidays as YYYY-MM-DD.") from None
    return sorted(out)


# --- cases -------------------------------------------------------------------------------------------


def create_case(db: Session, user: User, *, title: str, presentation_date: date, drawn_to_date: Decimal = Decimal(0),
                weekend: list[str] | None = None, holidays: list[str] | None = None) -> Case:  # fmt: skip
    if drawn_to_date < 0:
        raise UserError("The amount already drawn cannot be negative.")
    case = Case(
        workspace_id=user.workspace_id,
        created_by=user.id,
        title=title.strip()[:200] or f"Presentation {presentation_date}",
        presentation_date=presentation_date,
        drawn_to_date=drawn_to_date,
        weekend=clean_weekend(weekend if weekend is not None else user.workspace.weekend),
        holidays=clean_holidays(holidays if holidays is not None else user.workspace.holidays),
    )
    db.add(case)
    db.flush()
    audit(db, user, "case.created", case.title, case.id)
    return case


def get_case(db: Session, user: User, case_id: str) -> Case:
    case = db.get(Case, case_id)
    if case is None or case.workspace_id != user.workspace_id:
        raise NotFound
    return case


def get_file(db: Session, user: User, case_id: str, file_id: str) -> File:
    case = get_case(db, user, case_id)
    f = db.get(File, file_id)
    if f is None or f.case_id != case.id:
        raise NotFound
    return f


@dataclass
class CaseRow:
    case: Case
    documents: int
    outcome: str | None


def list_cases(
    db: Session, user: User, query: str = "", page: int = 1, per_page: int = 25
) -> tuple[list[CaseRow], int]:
    where = [Case.workspace_id == user.workspace_id]
    if query.strip():
        escaped = re.sub(r"([\\%_])", r"\\\1", query.strip())
        where.append(Case.title.ilike(f"%{escaped}%", escape="\\"))
    total = db.scalar(select(func.count()).select_from(Case).where(*where)) or 0
    cases = db.scalars(
        select(Case).where(*where).order_by(Case.updated_at.desc()).offset((page - 1) * per_page).limit(per_page)
    ).all()
    ids = [c.id for c in cases]
    per_case = (
        select(File.case_id, func.count()).where(File.case_id.in_(ids), File.role == "document").group_by(File.case_id)
    )
    counts = {case_id: n for case_id, n in db.execute(per_case)}  # noqa: C416 (a Result has keys(), so dict() misreads it)
    outcomes = _latest_outcomes(db, ids)
    return [CaseRow(c, counts.get(c.id, 0), outcomes.get(c.id)) for c in cases], total


def _latest_outcomes(db: Session, case_ids: list[str]) -> dict[str, str]:
    """The current outcome of several cases in two queries, with people's decisions taken into account."""
    place = func.row_number().over(partition_by=ExaminationRow.case_id, order_by=ExaminationRow.created_at.desc())
    ranked = select(ExaminationRow.id, place.label("place")).where(ExaminationRow.case_id.in_(case_ids)).subquery()
    newest = select(ExaminationRow).join(ranked, ranked.c.id == ExaminationRow.id).where(ranked.c.place == 1)
    decisions: dict[str, dict[str, Decision]] = {}
    for d in db.scalars(select(Decision).where(Decision.case_id.in_(case_ids))):
        decisions.setdefault(d.case_id, {})[d.finding_key] = d
    return {row.case_id: _with_decisions(row, decisions.get(row.case_id, {})).outcome.value for row in db.scalars(newest)}  # fmt: skip


def update_case(db: Session, user: User, case: Case, *, title: str | None = None, presentation_date: date | None = None,
                drawn_to_date: Decimal | None = None, weekend: list[str] | None = None, holidays: list[str] | None = None) -> None:  # fmt: skip
    if title is not None and title.strip():
        case.title = title.strip()[:200]
    if presentation_date is not None:
        case.presentation_date = presentation_date
    if drawn_to_date is not None:
        if drawn_to_date < 0:
            raise UserError("The amount already drawn cannot be negative.")
        case.drawn_to_date = drawn_to_date
    if weekend is not None:
        case.weekend = clean_weekend(weekend)
    if holidays is not None:
        case.holidays = clean_holidays(holidays)
    case.updated_at = now()
    audit(db, user, "case.updated", case.title, case.id)


def delete_case(db: Session, storage: Storage, user: User, case: Case) -> None:
    keys = [f.storage_key for f in case.files if f.storage_key]
    audit(db, user, "case.deleted", case.title, case.id)
    db.delete(case)
    db.flush()
    for key in keys:
        _delete_after_commit(db, storage, key)


# --- files -------------------------------------------------------------------------------------------


def _safe_name(name: str) -> str:
    name = re.sub(r"[\x00-\x1f\x7f/\\]", "_", name or "").strip()[-200:]
    return name or "file"


def add_file(db: Session, storage: Storage, settings: Settings, user: User, case: Case, *, role: str, filename: str, data: bytes,
             forced_type: str | None = None, originals: int | None = None, copies: int | None = None, queue: bool = True) -> File:  # fmt: skip
    if role not in ("credit", "amendment", "document", "bundle"):
        raise UserError("Unknown kind of file.")
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise UserError(f"{_safe_name(filename)} is larger than {settings.max_upload_mb} MB.")
    if not data:
        raise UserError(f"{_safe_name(filename)} is empty.")
    if len(case.files) >= settings.max_files_per_case:
        raise UserError(f"A case can hold {settings.max_files_per_case} files.")
    if forced_type and forced_type not in set(DocType):
        raise UserError("Unknown document type.")
    try:
        _, media = sniff(data)
    except IngestError as e:
        raise UserError(f"{_safe_name(filename)}: {e}") from None
    sha = hashlib.sha256(data).hexdigest()
    twin = next((f for f in case.files if f.sha256 == sha and f.role == role), None)
    if twin:
        raise UserError(f"{_safe_name(filename)} is the same file as {twin.filename}, which is already here.")
    if role == "credit":
        for old in [f for f in case.files if f.role == "credit"]:
            remove_file(db, storage, user, old, log_it=False)
    f = File(
        case_id=case.id, role=role, filename=_safe_name(filename), media_type=media, size=len(data), sha256=sha,
        storage_key=storage.put(case.workspace_id, data), forced_type=forced_type or None, originals=originals, copies=copies,
        position=max((x.position for x in case.files), default=0) + 1, status="queued" if queue else "ready",
    )  # fmt: skip
    case.files.append(f)
    case.updated_at = now()
    db.flush()
    audit(db, user, "file.added", f"{role}: {f.filename}", case.id)
    return f


def add_blank_document(db: Session, user: User, case: Case, doc_type: str, originals: int | None = None) -> File:
    """A document typed in by hand, for paper that was never scanned."""
    if doc_type not in set(DocType):
        raise UserError("Unknown document type.")
    kind = DocType(doc_type)
    f = File(case_id=case.id, role="document", filename=f"{kind.label} (typed in)", status="ready", originals=originals,
             data=DocumentData(doc_type=kind).model_dump(mode="json"), position=max((x.position for x in case.files), default=0) + 1)  # fmt: skip
    case.files.append(f)
    case.updated_at = now()
    db.flush()
    audit(db, user, "file.added", f"document: {f.filename}", case.id)
    return f


def remove_file(db: Session, storage: Storage, user: User, f: File, log_it: bool = True) -> None:
    case = f.case
    key = f.storage_key
    if log_it:
        audit(db, user, "file.removed", f"{f.role}: {f.filename}", case.id)
    case.files.remove(f)
    case.updated_at = now()
    db.flush()
    if key:
        _delete_after_commit(db, storage, key)


def requeue(db: Session, user: User, f: File, forced_type: str | None = None) -> None:
    if f.storage_key is None:
        raise UserError("This document was typed in by hand, so there is no file to read again.")
    if f.status == "processing":
        raise UserError("This file is being read right now.")
    if forced_type is not None:
        if forced_type and forced_type not in set(DocType):
            raise UserError("Unknown document type.")
        f.forced_type = forced_type or None
    f.status, f.error, f.attempts, f.not_before, f.reviewed_at = "queued", None, 0, now(), None
    f.case.updated_at = now()
    audit(db, user, "file.reread", f.filename, f.case_id)


def document_data(f: File) -> DocumentData:
    d = DocumentData.model_validate(f.data or {})
    d.id, d.name = f.id, f.filename
    d.originals_presented, d.copies_presented = f.originals, f.copies
    return d


def save_document(db: Session, user: User, f: File, *, doc_type: str, values: dict[str, str], items: list[dict[str, str]] | None = None,
                  originals: int | None = None, copies: int | None = None) -> None:  # fmt: skip
    """Store corrected values. A value the person changed becomes theirs, an unchanged one keeps its source."""
    if doc_type not in set(DocType):
        raise UserError("Unknown document type.")
    if f.status in ("queued", "processing"):
        raise UserError("Wait until the file has been read.")
    old = document_data(f)
    new = DocumentData(doc_type=DocType(doc_type), text=old.text, items=old.items)
    changed = []
    allowed = {x.name for x in fields_for(new.doc_type)}
    for name, value in values.items():
        if name not in allowed:
            continue
        value = value.replace("\r\n", "\n").strip()[:20000]
        before = old.fields.get(name)
        if not value:
            if before:
                changed.append(name)
            continue
        if before and before.value == value:
            # Saving the form is the person's confirmation of a value whose quote was not found.
            new.fields[name] = before.model_copy(
                update={"verified": True if before.verified is False else before.verified}
            )
        else:
            new.fields[name] = FieldValue(value=value, source="manual")
            changed.append(name)
    if items is not None:
        new.items = [LineItem.model_validate(i) for i in items if any(v.strip() for v in i.values())]
    for n in (originals, copies):
        if n is not None and not 0 <= n <= 99:
            raise UserError("Originals and copies must be between 0 and 99.")
    f.data = new.model_dump(mode="json")
    f.originals, f.copies = originals, copies
    f.status, f.error, f.reviewed_at = "ready", None, now()
    f.case.updated_at = now()
    audit(
        db,
        user,
        "document.reviewed",
        f"{f.filename}: " + (f"changed {', '.join(changed)}" if changed else "no changes"),
        f.case_id,
    )


# --- the credit --------------------------------------------------------------------------------------


def credit_file(case: Case) -> File | None:
    return next((f for f in case.files if f.role == "credit"), None)


def current_credit(case: Case) -> Credit | None:
    """The credit with every amendment applied, in the order they were added."""
    f = credit_file(case)
    if f is None or f.status != "ready" or not f.data:
        return None
    amendments = [a.data["text"] for a in case.files if a.role == "amendment" and a.status == "ready" and a.data]
    return merge(dict(f.data["tags"]), amendments)


def save_credit(db: Session, user: User, case: Case, tags: dict[str, str]) -> None:
    f = credit_file(case)
    clean = {t: v.replace("\r\n", "\n").strip()[:50000] for t, v in tags.items() if t in CREDIT_TAGS and v.strip()}
    if not clean:
        raise UserError("The credit is empty.")
    if f is None:
        f = File(case_id=case.id, role="credit", filename="Credit (typed in)", status="ready")
        case.files.append(f)
    elif f.status in ("queued", "processing"):
        raise UserError("Wait until the credit has been read.")
    f.data = {"tags": clean}
    f.status, f.error, f.reviewed_at = "ready", None, now()
    case.updated_at = now()
    db.flush()
    audit(db, user, "credit.edited", f.filename, case.id)


# --- reading files (called by the worker) ------------------------------------------------------------


def claim_job(db: Session, settings: Settings) -> str | None:
    """Take one queued file. The conditional UPDATE makes sure two workers never take the same one."""
    stale = now() - timedelta(seconds=settings.job_timeout_seconds)
    for f in db.scalars(select(File).where(File.status == "processing", File.locked_at < stale)):
        if f.attempts >= settings.job_max_attempts:
            f.status, f.error = (
                "failed",
                "Reading this file was interrupted several times. Try again, or enter its values by hand.",
            )
        else:
            f.status = "queued"
    db.commit()
    fid = db.scalar(
        select(File.id)
        .where(File.status == "queued", File.not_before <= now())
        .order_by(File.created_at)
        .limit(1)
        # On Postgres each worker passes over what another is taking, so they do not queue up for the same file.
        .with_for_update(skip_locked=True)
    )
    if fid is None:
        return None
    done = db.execute(
        update(File)
        .where(File.id == fid, File.status == "queued")
        .values(status="processing", locked_at=now(), attempts=File.attempts + 1)
    )
    db.commit()
    return fid if done.rowcount == 1 else None  # type: ignore[attr-defined]


def process_file(db: Session, storage: Storage, settings: Settings, extractor: Extractor, file_id: str) -> None:
    f = db.get(File, file_id)
    if f is None or f.storage_key is None:
        return
    attempts, locked = f.attempts, f.locked_at
    role, forced = f.role, DocType(f.forced_type) if f.forced_type else None
    key = f.storage_key
    db.commit()  # hold no transaction open during the slow part

    data: dict[str, object] | None = None
    error: str | None = None
    retry = False
    parts: list[tuple[int, int, DocType]] = []
    raw = b""
    try:
        raw = storage.get(key)
        src = load(raw, settings.max_pages)
        if role == "credit":
            tags = extractor.credit(src)
            merge(dict(tags), [])
            data = {"tags": tags}
        elif role == "amendment":
            data = {"text": extractor.amendment(src)}
        elif role == "bundle":
            parts = extractor.split(src)
        else:
            data = extractor.document(src, forced).model_dump(mode="json")
    except (IngestError, CreditParseError) as e:
        error = str(e)
    except ExtractionError as e:
        error, retry = str(e), e.retryable
    except FileNotFoundError:
        error = "The stored file is missing."
    except Exception:
        log.exception("Reading file %s failed", file_id)
        error, retry = "Something went wrong while reading this file.", True

    f = db.get(File, file_id, populate_existing=True)
    if f is None or f.status != "processing" or f.locked_at != locked:
        return  # deleted, or handed to another worker, in the meantime
    if error and retry and attempts < settings.job_max_attempts:
        f.status, f.error, f.not_before = "queued", error, now() + timedelta(seconds=15 * 4 ** (attempts - 1))
    elif error:
        f.status, f.error = "failed", error
    elif role == "bundle":
        _replace_bundle(db, storage, f, raw, parts)
    else:
        f.status, f.error, f.data = "ready", None, data
    db.commit()


def _replace_bundle(db: Session, storage: Storage, f: File, raw: bytes, parts: list[tuple[int, int, DocType]]) -> None:
    case = f.case
    stem = f.filename.rsplit(".", 1)[0][:150]
    key = f.storage_key
    for n, (first, last, _kind) in enumerate(parts):
        piece = pdf_slice(raw, first, last)
        pages = f"page {first}" if first == last else f"pages {first}-{last}"
        case.files.append(
            File(case_id=case.id, role="document", filename=f"{stem} ({pages}).pdf", media_type="application/pdf", size=len(piece),
                 sha256=hashlib.sha256(piece).hexdigest(), storage_key=storage.put(case.workspace_id, piece), position=f.position + n)
        )  # fmt: skip
    case.files.remove(f)
    db.flush()
    if key:
        _delete_after_commit(db, storage, key)


# --- examination -------------------------------------------------------------------------------------


def blockers(case: Case) -> list[str]:
    """Why the case cannot be examined yet."""
    out = []
    credit = credit_file(case)
    if credit is None:
        out.append("Add the letter of credit.")
    if not any(f.role == "document" for f in case.files):
        out.append("Add the documents you are presenting.")
    if any(f.status in ("queued", "processing") for f in case.files):
        out.append("Wait until every file has been read.")
    failed = [f.filename for f in case.files if f.status == "failed"]
    if failed:
        out.append(f"Fix or remove the files that could not be read: {', '.join(failed)}.")
    return out


def examine_case(db: Session, user: User, case: Case, settings: Settings | None = None) -> ExaminationRow:
    """``settings`` holds the monthly limit. Without it the case is not counted, as with the examples."""
    if problems := blockers(case):
        raise UserError(" ".join(problems))
    credit = current_credit(case)
    if credit is None:
        raise UserError("The credit has not been read yet.")
    if settings is not None:
        from .casework import count_case

        count_case(db, settings, case)
    docs = [document_data(f) for f in case.files if f.role == "document"]
    calendar = BankCalendar.build(case.weekend, [date.fromisoformat(h) for h in case.holidays])
    result = examine(credit, docs, case.presentation_date, calendar, case.drawn_to_date)
    row = ExaminationRow(
        case_id=case.id, created_by=user.id, result=result.model_dump(mode="json"), outcome=result.outcome.value
    )
    row.created_at = case.updated_at = now()
    db.add(row)
    db.flush()
    audit(
        db,
        user,
        "case.examined",
        f"{result.count(Status.DISCREPANCY)} discrepancies, {result.count(Status.REVIEW)} to check",
        case.id,
    )
    return row


@dataclass
class DecidedFinding:
    finding: Finding
    decision: Decision | None = None

    @property
    def status(self) -> Status:
        if self.decision is None:
            return self.finding.status
        return Status.PASS if self.decision.verdict == "clear" else Status.DISCREPANCY


@dataclass
class ExaminationView:
    row: ExaminationRow
    result: Examination
    findings: list[DecidedFinding]

    @property
    def outcome(self) -> Outcome:
        return outcome_of([f.finding.model_copy(update={"status": f.status}) for f in self.findings])

    def of(self, status: str) -> list[DecidedFinding]:
        return [f for f in self.findings if f.status == status]


def view_examination(db: Session, row: ExaminationRow) -> ExaminationView:
    return _with_decisions(
        row, {d.finding_key: d for d in db.scalars(select(Decision).where(Decision.case_id == row.case_id))}
    )


def _with_decisions(row: ExaminationRow, decisions: dict[str, Decision]) -> ExaminationView:
    result = Examination.model_validate(row.result)
    return ExaminationView(row, result, [DecidedFinding(f, decisions.get(f.key)) for f in result.findings])


def get_examination(db: Session, user: User, case_id: str, exam_id: str) -> ExaminationView:
    case = get_case(db, user, case_id)
    row = db.get(ExaminationRow, exam_id)
    if row is None or row.case_id != case.id:
        raise NotFound
    return view_examination(db, row)


def is_outdated(case: Case, row: ExaminationRow) -> bool:
    """True when something in the case changed after this examination ran."""
    return case.updated_at > row.created_at


def decide(db: Session, user: User, view: ExaminationView, key: str, verdict: str, note: str) -> None:
    f = next((x for x in view.findings if x.finding.key == key), None)
    if f is None:
        raise NotFound
    old = db.scalar(select(Decision).where(Decision.case_id == view.row.case_id, Decision.finding_key == key))
    if verdict == "undo":
        if old:
            db.delete(old)
            audit(db, user, "finding.reopened", f"{f.finding.rule_id} {f.finding.title}", view.row.case_id)
        return
    if verdict not in ("clear", "discrepancy"):
        raise UserError("Unknown decision.")
    note = note.strip()[:2000]
    if verdict == "clear" and f.finding.status == Status.DISCREPANCY and not note:
        raise UserError("Say why this is not a discrepancy. The reason goes into the report.")
    if old is None:
        old = Decision(case_id=view.row.case_id, finding_key=key)
        db.add(old)
    old.verdict, old.note, old.user_name, old.created_at = verdict, note, user.name, now()
    audit(
        db,
        user,
        "finding.decided",
        f"{f.finding.rule_id} {f.finding.title}: {verdict}" + (f" ({note})" if note else ""),
        view.row.case_id,
    )


# --- example -----------------------------------------------------------------------------------------


def load_example(db: Session, storage: Storage, settings: Settings, user: User, name: str) -> Case:
    try:
        spec = samples.load(name)
    except KeyError:
        raise NotFound from None
    case = create_case(db, user, title=f"Example: {spec['title'].lower()}", presentation_date=date.fromisoformat(spec["presentation_date"]),
                       weekend=["sat", "sun"], holidays=[])  # fmt: skip
    # Examples are plain text, so they are read here and now without a model.
    extractor = Extractor(settings.model_copy(update={"llm_model": ""}))
    credit = add_file(
        db, storage, settings, user, case, role="credit", filename="credit.txt", data=spec["credit_bytes"], queue=False
    )
    credit.data = {"tags": extractor.credit(load(spec["credit_bytes"]))}
    for d in spec["documents"]:
        f = add_file(
            db,
            storage,
            settings,
            user,
            case,
            role="document",
            filename=d["file"],
            data=d["bytes"],
            originals=d["originals"],
            copies=d["copies"],
            queue=False,
        )
        f.data = extractor.document(load(d["bytes"])).model_dump(mode="json")
    db.flush()
    examine_case(db, user, case)
    return case
