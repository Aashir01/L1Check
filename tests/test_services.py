from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from l1check import samples, security, services
from l1check.config import Settings
from l1check.db import AuditEvent, Base, Case, Database, File, User, now
from l1check.extraction import ExtractionError, Extractor
from l1check.fields import DocType
from l1check.services import NotFound, UserError
from l1check.storage import FolderStorage, Storage
from l1check.worker import Worker


@pytest.fixture
def database(settings: Settings) -> Iterator[Database]:
    database = Database(settings.database_url)
    database.migrate()
    yield database
    database.engine.dispose()


@pytest.fixture
def db(database: Database) -> Iterator[Session]:
    with database.factory() as s:
        yield s


@pytest.fixture
def storage(settings: Settings) -> Storage:
    return FolderStorage(settings.data_dir)


@pytest.fixture
def user(db: Session) -> User:
    u = services.create_user(db, email="A@Example.com ", name="Ann", password="long enough pw", workspace_name="Mills")
    db.commit()
    return u


@pytest.fixture
def case(db: Session, user: User) -> Case:
    c = services.create_case(db, user, title="T", presentation_date=date(2026, 5, 4))
    db.commit()
    return c


Add = Callable[..., File]


@pytest.fixture
def add(db: Session, storage: Storage, settings: Settings, user: User, case: Case) -> Add:
    def _add(role: str, data: bytes, name: str = "f.txt", **kw: Any) -> File:
        f = services.add_file(db, storage, settings, user, case, role=role, filename=name, data=data, **kw)
        db.commit()
        return f

    return _add


class Reader(Extractor):
    """Fails as told, then reads."""

    def __init__(self, settings: Settings, *errors: Exception):
        super().__init__(settings)
        self.errors = list(errors)

    def document(self, src: Any, forced_type: Any = None) -> Any:
        if self.errors:
            raise self.errors.pop(0)
        return super().document(src, forced_type)


CLEAN = samples.load("clean")
INVOICE = next(d["bytes"] for d in CLEAN["documents"] if d["file"] == "invoice.txt")


def test_migrations_match_the_models(database: Database) -> None:
    with database.engine.connect() as c:
        assert compare_metadata(MigrationContext.configure(c), Base.metadata) == []


def test_accounts(db: Session, user: User) -> None:
    assert user.email == "a@example.com"
    assert "long enough" not in user.password_hash
    for email, pw in (("a@example.com", "long enough pw"), ("b@example.com", "short"), ("nonsense", "long enough pw")):
        with pytest.raises(UserError):
            services.create_user(db, email=email, name="", password=pw)


def test_the_last_owner_cannot_be_locked_out(db: Session, user: User) -> None:
    with pytest.raises(UserError):
        services.set_member_active(db, user, user.id, False)


def test_worker_reads_and_examines(
    db: Session, database: Database, settings: Settings, storage: Storage, add: Add, case: Case, user: User
) -> None:
    add("credit", CLEAN["credit_bytes"])
    for d in CLEAN["documents"]:
        add("document", d["bytes"], d["file"], originals=d["originals"], copies=d["copies"])
    assert "Wait until" in " ".join(services.blockers(case))
    Worker(settings, database, storage, Extractor(settings)).run_until_idle()
    db.expire_all()
    assert services.blockers(case) == []
    row = services.examine_case(db, user, case)
    assert row.outcome == "clean"
    assert not services.is_outdated(case, row)
    services.save_document(db, user, case.files[2], doc_type="invoice", values={"number": "OTHER"})
    assert services.is_outdated(case, row)


def test_temporary_failure_is_tried_again_later(
    db: Session, database: Database, settings: Settings, storage: Storage, add: Add
) -> None:
    f = add("document", INVOICE)
    w = Worker(settings, database, storage, Reader(settings, ExtractionError("busy", retryable=True)))
    assert w.run_once()
    db.refresh(f)
    assert (f.status, f.error, f.attempts) == ("queued", "busy", 1)
    assert not w.run_once()  # not before its time
    f.not_before = now()
    db.commit()
    assert w.run_once()
    db.refresh(f)
    assert (f.status, f.error) == ("ready", None)


def test_giving_up(db: Session, database: Database, settings: Settings, storage: Storage, add: Add) -> None:
    f = add("document", INVOICE)
    s = settings.model_copy(update={"job_max_attempts": 1})
    Worker(s, database, storage, Reader(s, RuntimeError("secret detail"))).run_once()
    db.refresh(f)
    assert f.status == "failed"
    assert "secret" not in (f.error or "")


def test_a_crashed_workers_file_is_taken_over(
    db: Session, database: Database, settings: Settings, storage: Storage, add: Add
) -> None:
    f = add("document", INVOICE)
    assert services.claim_job(db, settings) == f.id
    assert services.claim_job(db, settings) is None
    f.locked_at = now() - timedelta(seconds=settings.job_timeout_seconds + 1)
    db.commit()
    Worker(settings, database, storage, Extractor(settings)).run_once()
    db.refresh(f)
    assert (f.status, f.attempts) == ("ready", 2)


def test_bundle_is_split(
    db: Session, database: Database, settings: Settings, storage: Storage, add: Add, case: Case, pdf: Any
) -> None:
    pages = [d["bytes"].decode() for d in CLEAN["documents"]]
    f = add("bundle", pdf(pages), "set.pdf")
    old_key = f.storage_key
    Worker(settings, database, storage, Extractor(settings)).run_until_idle()
    db.expire_all()
    assert [x.status for x in case.files] == ["ready"] * 7
    assert [services.document_data(x).doc_type for x in case.files][:3] == [
        DocType.DRAFT,
        DocType.INVOICE,
        DocType.BILL_OF_LADING,
    ]
    with pytest.raises(FileNotFoundError):
        storage.get(old_key or "")


def test_file_checks(add: Add, settings: Settings) -> None:
    add("document", INVOICE)
    for data, says in (
        (INVOICE, "same file"),
        (b"", "empty"),
        (b"\0\1\2\3", "not supported"),
        (b"a" * (settings.max_upload_mb * 1024 * 1024 + 1), "larger"),
    ):
        with pytest.raises(UserError, match=says):
            add("document", data)


def test_names_and_paths_are_cleaned(add: Add, storage: Storage) -> None:
    f = add("document", INVOICE, "../../etc/passwd\n")
    assert "/" not in f.filename and "\n" not in f.filename
    for key in ("../outside", "/etc/passwd"):
        with pytest.raises((ValueError, NotFound, FileNotFoundError, UserError)):
            storage.get(key)


def test_decisions_follow_the_finding(db: Session, storage: Storage, settings: Settings, user: User) -> None:
    case = services.load_example(db, storage, settings, user, "discrepant")
    view = services.view_examination(db, case.examinations[0])
    f = view.of("discrepancy")[0].finding
    with pytest.raises(UserError, match="Say why"):
        services.decide(db, user, view, f.key, "clear", " ")
    services.decide(db, user, view, f.key, "clear", "Waived by the applicant")
    db.flush()
    again = services.view_examination(db, services.examine_case(db, user, case))
    kept = next(x for x in again.findings if x.finding.key == f.key)
    assert kept.status == "pass" and kept.decision and kept.decision.note == "Waived by the applicant"
    services.decide(db, user, again, f.key, "undo", "")
    db.flush()
    assert (
        next(x for x in services.view_examination(db, again.row).findings if x.finding.key == f.key).status
        == "discrepancy"
    )
    assert {"finding.decided", "finding.reopened"} <= set(db.scalars(select(AuditEvent.action)))


def test_deleting_a_case_removes_its_files(db: Session, storage: Storage, settings: Settings, user: User) -> None:
    case = services.load_example(db, storage, settings, user, "clean")
    keys = [f.storage_key for f in case.files]
    services.delete_case(db, storage, user, case)
    db.commit()
    assert db.scalar(select(File)) is None
    for k in keys:
        with pytest.raises(FileNotFoundError):
            storage.get(k or "")


def test_sessions_and_keys_are_stored_as_digests(db: Session, settings: Settings, user: User) -> None:
    token = security.start_session(db, settings, user)
    key, secret = security.new_api_key(db, user, "erp")
    db.flush()
    s = security.find_session(db, token)
    assert s and s.user is user
    assert token not in str(vars(s)) and secret not in str(vars(key))
    assert security.find_api_user(db, secret) is user
    assert security.find_api_user(db, secret + "x") is None
    user.active = False
    db.flush()
    assert security.find_session(db, token) is None
    assert security.find_api_user(db, secret) is None


def test_two_workspaces_do_not_mix(db: Session, user: User, case: Case) -> None:
    other = services.create_user(db, email="o@example.com", name="O", password="long enough pw", workspace_name="Other")
    db.flush()
    with pytest.raises(NotFound):
        services.get_case(db, other, case.id)
