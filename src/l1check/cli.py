"""The command line: examine files directly, or run the web app."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import __version__

EXIT_CLEAN, EXIT_DISCREPANT, EXIT_ERROR, EXIT_REVIEW = 0, 1, 2, 3
_STATUS_MARK = {"discrepancy": "DISCREPANCY", "review": "CHECK", "warning": "CAUTION", "pass": "ok"}


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a date. Use YYYY-MM-DD.") from None


def _amount(text: str) -> Decimal:
    try:
        return Decimal(text.replace(",", ""))
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"'{text}' is not an amount.") from None


def _doc_spec(text: str) -> tuple[Path, int | None, int | None]:
    """invoice.pdf, invoice.pdf:3 (originals) or invoice.pdf:1+2 (originals+copies)"""
    path, sep, counts = text.rpartition(":")
    if sep and counts and all(p.isdigit() for p in counts.split("+")) and counts.count("+") <= 1:
        nums = [int(p) for p in counts.split("+")]
        return Path(path), nums[0], nums[1] if len(nums) > 1 else 0
    return Path(text), None, None


def _cmd_examine(a: argparse.Namespace) -> int:
    from .calendars import BankCalendar
    from .config import get_settings
    from .db import ExaminationRow, new_id, now
    from .engine import examine
    from .extraction import ExtractionError, Extractor
    from .ingest import IngestError, load
    from .models import Outcome, Status
    from .parsing.swift import CreditParseError, merge
    from .reports import export, letters
    from .services import DecidedFinding, ExaminationView

    settings = get_settings()
    extractor = Extractor(settings.model_copy(update={"llm_model": ""}) if a.offline else settings)
    try:
        amendments = [extractor.amendment(load(p.read_bytes(), settings.max_pages)) for p in a.amendment]
        lc = merge(extractor.credit(load(a.credit.read_bytes(), settings.max_pages)), amendments)
        docs = []
        for path, originals, copies in a.documents:
            print(f"reading {path.name}", file=sys.stderr)
            d = extractor.document(load(path.read_bytes(), settings.max_pages))
            d.name, d.originals_presented, d.copies_presented = path.name, originals, copies
            docs.append(d)
    except (IngestError, ExtractionError, CreditParseError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    calendar = BankCalendar.build(a.weekend.split(",") if a.weekend else None, a.holiday)
    result = examine(lc, docs, a.presented, calendar, a.drawn)
    row = ExaminationRow(
        id=new_id(), case_id="", result=result.model_dump(mode="json"), outcome=result.outcome.value, created_at=now()
    )
    view = ExaminationView(row, result, [DecidedFinding(f) for f in result.findings])

    if a.out:
        writers = {
            ".html": lambda: export.html_report(view, a.credit.name),
            ".json": lambda: json.dumps(export.json_report(view), indent=2),
            ".csv": lambda: export.csv_report(view),
            ".txt": lambda: letters.corrections(view),
        }
        for out in a.out:
            if out.suffix not in writers:
                print(f"error: cannot write {out.name}. Use .html, .json, .csv or .txt.", file=sys.stderr)
                return EXIT_ERROR
            out.write_text(writers[out.suffix](), encoding="utf-8")
            print(f"wrote {out}", file=sys.stderr)
    for f in result.findings:
        if f.status is Status.PASS and not a.verbose:
            continue
        docs_ = f" [{', '.join(dict.fromkeys(f.doc_names))}]" if f.doc_names else ""
        print(f"{_STATUS_MARK[f.status.value]:<12}{f.rule_id}{docs_} {f.message}")
        for label, value in (("credit", f.expected), ("document", f.found)):
            if value:
                print(f"{'':12}{label}: {' / '.join(value.split(chr(10)))}")
    print(f"\n{result.outcome.label}: {result.count(Status.DISCREPANCY)} discrepancies, {result.count(Status.REVIEW)} to check, "
          f"{result.count(Status.WARNING)} cautions, {result.count(Status.PASS)} in order.")  # fmt: skip
    return {Outcome.CLEAN: EXIT_CLEAN, Outcome.DISCREPANT: EXIT_DISCREPANT, Outcome.REVIEW: EXIT_REVIEW}[result.outcome]


def _cmd_credit(a: argparse.Namespace) -> int:
    from .parsing.swift import CreditParseError, merge, parse_tags

    try:
        lc = merge(
            parse_tags(a.file.read_text(encoding="utf-8", errors="replace")),
            [p.read_text(encoding="utf-8", errors="replace") for p in a.amendment],
        )
    except (CreditParseError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    print(lc.model_dump_json(indent=2, exclude={"tags"}))
    return EXIT_CLEAN


def _cmd_rules(_: argparse.Namespace) -> int:
    from .engine import RULES

    for r in RULES:
        print(f"{r.id}  {r.title}\n       {r.about}\n       {', '.join(r.cites)}")
    return EXIT_CLEAN


def _cmd_demo(a: argparse.Namespace) -> int:
    from . import samples

    spec = samples.load(a.name)
    folder = samples.ROOT / a.name
    args = ["examine", str(folder / spec["credit"]), *(f"{folder / d['file']}:{d['originals']}+{d['copies']}" for d in spec["documents"]),
            "--presented", spec["presentation_date"], "--offline"]  # fmt: skip
    if a.out:
        args += ["--out", str(a.out)]
    return main(args)


def _database():  # type: ignore[no-untyped-def]
    from .config import get_settings
    from .db import Database

    settings = get_settings()
    db = Database(settings.database_url)
    db.migrate()
    return settings, db


def _cmd_serve(a: argparse.Namespace) -> int:
    import uvicorn

    from .config import get_settings

    settings = get_settings()
    # The app counts proxies itself (L1CHECK_TRUSTED_PROXIES), so uvicorn leaves the headers alone.
    uvicorn.run("l1check.web.app:create_app", factory=True, host=a.host, port=a.port, reload=a.reload, log_level=settings.log_level.lower(),
                access_log=False, proxy_headers=False, server_header=False)  # fmt: skip
    return EXIT_CLEAN


def _cmd_worker(_: argparse.Namespace) -> int:
    from .extraction import Extractor
    from .services import Storage
    from .worker import Worker

    settings, db = _database()
    logging.getLogger(__name__).info("worker started")
    Worker(settings, db, Storage(settings.data_dir), Extractor(settings)).run_forever()
    return EXIT_CLEAN


def _cmd_migrate(_: argparse.Namespace) -> int:
    _database()
    print("The database is up to date.")
    return EXIT_CLEAN


def _cmd_user(a: argparse.Namespace) -> int:
    from . import security
    from .db import User
    from .services import UserError, create_user

    _, db = _database()
    password = os.environ.get("L1CHECK_NEW_PASSWORD") or getpass.getpass("Password: ")
    try:
        with db.session() as s:
            if a.command == "create-user":
                user = create_user(s, email=a.email, name=a.name, password=password, workspace_name=a.workspace)
                print(f"Created {user.email} in the workspace '{user.workspace.name}'.")
                return EXIT_CLEAN
            from sqlalchemy import select

            found = s.scalar(select(User).where(User.email == a.email.strip().lower()))
            if found is None:
                raise UserError("There is no account with this email address.")
            if problem := security.password_problem(password, found.email):
                raise UserError(problem)
            found.password_hash = security.hash_password(password)
            security.end_sessions(s, found.id)
            print(f"The password of {found.email} was changed.")
    except UserError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_CLEAN


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="l1check", description="Check letter of credit documents against the credit and UCP 600."
    )
    p.add_argument("--version", action="version", version=f"l1check {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    x = sub.add_parser("examine", help="examine documents without the web app",
                       epilog="Exit status: 0 no discrepancies, 1 discrepancies, 2 error, 3 nothing wrong found but a person has to check some points.")  # fmt: skip
    x.add_argument("credit", type=Path, help="the MT700, or a PDF of the credit")
    x.add_argument(
        "documents", type=_doc_spec, nargs="+", metavar="FILE[:ORIGINALS[+COPIES]]", help="for example invoice.pdf:1+2"
    )
    x.add_argument(
        "--presented", type=_date, default=date.today(), metavar="DATE", help="presentation date, today if left out"
    )
    x.add_argument(
        "--amendment", type=Path, action="append", default=[], metavar="FILE", help="an MT707, repeat in order"
    )
    x.add_argument("--drawn", type=_amount, default=Decimal(0), metavar="AMOUNT", help="amount already drawn")
    x.add_argument(
        "--holiday", type=_date, action="append", default=[], metavar="DATE", help="a bank holiday, repeatable"
    )
    x.add_argument("--weekend", metavar="DAYS", help="days the bank is closed, for example fri,sat")
    x.add_argument(
        "--out",
        type=Path,
        action="append",
        metavar="FILE",
        help="write a .html, .json, .csv or .txt report, repeatable",
    )
    x.add_argument("--offline", action="store_true", help="do not send files to the Claude API")
    x.add_argument("-v", "--verbose", action="store_true", help="also list the points in order")
    x.set_defaults(run=_cmd_examine)

    x = sub.add_parser("credit", help="show how a credit is understood, as JSON")
    x.add_argument("file", type=Path)
    x.add_argument("--amendment", type=Path, action="append", default=[], metavar="FILE")
    x.set_defaults(run=_cmd_credit)

    x = sub.add_parser("demo", help="examine one of the built-in examples")
    x.add_argument("name", nargs="?", default="discrepant", choices=["clean", "discrepant"])
    x.add_argument("--out", type=Path, metavar="FILE")
    x.set_defaults(run=_cmd_demo)

    sub.add_parser("rules", help="list the rules").set_defaults(run=_cmd_rules)

    x = sub.add_parser("serve", help="run the web app")
    x.add_argument("--host", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8000)
    x.add_argument("--reload", action="store_true", help="restart when the code changes")
    x.set_defaults(run=_cmd_serve)

    sub.add_parser("worker", help="read uploaded files in a separate process").set_defaults(run=_cmd_worker)
    sub.add_parser("migrate", help="create or update the database").set_defaults(run=_cmd_migrate)
    x = sub.add_parser("create-user", help="create an account and its workspace")
    x.add_argument("email")
    x.add_argument("--name", default="")
    x.add_argument("--workspace", default="")
    x.set_defaults(run=_cmd_user)
    x = sub.add_parser("reset-password", help="set a new password for an account")
    x.add_argument("email")
    x.set_defaults(run=_cmd_user)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in ("serve", "worker"):
        from .config import get_settings

        logging.basicConfig(
            level=get_settings().log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s"
        )
    else:
        logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)
    code: int = args.run(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
