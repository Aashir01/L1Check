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


def _cmd_check_credit(a: argparse.Namespace) -> int:
    from . import intake
    from .config import get_settings
    from .extraction import ExtractionError, Extractor
    from .ingest import IngestError, load
    from .parsing.swift import CreditParseError, merge

    settings = get_settings()
    extractor = Extractor(settings.model_copy(update={"llm_model": ""}) if a.offline else settings)
    try:
        amendments = [extractor.amendment(load(p.read_bytes(), settings.max_pages)) for p in a.amendment]
        credit = merge(extractor.credit(load(a.credit.read_bytes(), settings.max_pages)), amendments)
    except (IngestError, ExtractionError, CreditParseError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    result = intake.review(credit, date.today(), a.ship_on)
    print(intake.as_text(result), end="")
    if a.letter:
        a.letter.write_text(intake.amendment_request(result), encoding="utf-8")
        print(f"wrote {a.letter}", file=sys.stderr)
    return EXIT_DISCREPANT if result.of("stop") else EXIT_REVIEW if result.of("ask") else EXIT_CLEAN


def _cmd_draft(a: argparse.Namespace) -> int:
    from pydantic import ValidationError

    from . import drafting
    from .config import get_settings
    from .extraction import Extractor
    from .ingest import IngestError, load
    from .parsing.swift import CreditParseError, merge

    try:
        credit = merge(Extractor(get_settings()).credit(load(a.credit.read_bytes())), [p.read_text(encoding="utf-8") for p in a.amendment])  # fmt: skip
        shipment = drafting.Shipment.model_validate_json(a.details.read_bytes())
    except ValidationError as e:
        first = e.errors()[0]
        print(f"error: {a.details.name}, {'.'.join(map(str, first['loc'])) or 'the file'}: {first['msg']}", file=sys.stderr)  # fmt: skip
        return EXIT_ERROR
    except (IngestError, CreditParseError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    sheets = drafting.draft_documents(credit, shipment)
    a.out.mkdir(parents=True, exist_ok=True)
    for s in [*sheets, *drafting.instructions(credit, shipment)]:
        (a.out / f"{s.name}.docx").write_bytes(drafting.as_word(s))
        print(f"{s.name}.docx" + (f"  still to fill in: {', '.join(s.missing)}" if s.missing else ""))
    problems = drafting.check(credit, sheets, shipment)
    for f in problems:
        print(f"{_STATUS_MARK[f.status.value]:<12}{f.rule_id} {f.message}")
    return EXIT_DISCREPANT if problems else EXIT_REVIEW if any(s.missing for s in sheets) else EXIT_CLEAN


def _cmd_accuracy(a: argparse.Namespace) -> int:
    import tempfile

    from . import accuracy
    from .casefile import CaseError
    from .config import get_settings
    from .extraction import Extractor
    from .samples import faults

    settings = get_settings()
    # The examples are plain text that the offline reader handles, so nobody pays to read them.
    offline = a.offline or a.examples
    extractor = Extractor(settings.model_copy(update={"llm_model": ""}) if offline else settings)
    if not a.examples and not a.folders:
        print("error: name the folders that hold your cases, or use --examples.", file=sys.stderr)
        return EXIT_ERROR
    try:
        before = accuracy.Report.model_validate_json(a.compare.read_bytes()) if a.compare else None
        with tempfile.TemporaryDirectory() as tmp:
            folders = list(a.folders)
            if a.examples:
                list(faults.write_cases(Path(tmp) / "examples"))
                folders.append(Path(tmp))
            report = accuracy.measure(folders, extractor, a.jobs, lambda name: print(f"examining {name}", file=sys.stderr) if a.verbose else None)  # fmt: skip
    except (CaseError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    print(accuracy.as_text(report), end="")
    if a.out:
        a.out.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
        print(f"wrote {a.out}", file=sys.stderr)
    failed = False
    if before and (worse := accuracy.got_worse(before, report)):
        print("\nWorse than before\n" + "\n".join(f"  {w}" for w in worse))
        failed = True
    for name, rate, least in (("found", report.reasons_found, a.min_found), ("confirmed", report.reports_confirmed, a.min_confirmed)):  # fmt: skip
        if least is not None and (rate.share is None or rate.share * 100 < least):
            print(f"\nBelow the limit: {name} {rate}, at least {least:g}% asked for.")
            failed = True
    return EXIT_DISCREPANT if failed or report.errors else EXIT_CLEAN


def _cmd_anonymize(a: argparse.Namespace) -> int:
    from . import redact
    from .casefile import CaseError, open_case, read_document
    from .config import get_settings
    from .extraction import ExtractionError, Extractor
    from .ingest import IngestError, load
    from .parsing.swift import CreditParseError

    settings = get_settings()
    extractor = Extractor(settings.model_copy(update={"llm_model": ""}) if a.offline else settings)
    try:
        if a.out.exists() and any(a.out.iterdir()):
            raise CaseError(f"{a.out} is not empty. Name a new folder.")
        case = open_case(a.folder)
        docs = []
        for spec in case.documents:
            data = read_document(a.folder, spec, extractor, settings.max_pages)
            src = None if spec.file.endswith(".json") else load((a.folder / spec.file).read_bytes(), settings.max_pages)
            docs.append(redact.Document(data, src.pages if src and src.has_text and not src.scanned else []))
        credit = load((a.folder / case.credit).read_bytes(), settings.max_pages)
        amendments = [extractor.amendment(load((a.folder / x).read_bytes(), settings.max_pages)) for x in case.amendments]  # fmt: skip
        r = redact.redact(
            redact.Presentation(
                tags=extractor.credit(credit), amendments=amendments, documents=docs, presentation_date=case.presentation_date, calendar=case.calendar,
                weekend=case.weekend, holidays=case.holidays, drawn_to_date=case.drawn_to_date, answer=case.bank,
            ),
            a.remove, a.keep,
        )  # fmt: skip
    except (CaseError, IngestError, ExtractionError, CreditParseError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    for heading, lines in (
        ("Still in the text. Nothing was written", r.leaks),
        ("The copy does not examine the same as the original", r.differences),
        ("Look through these words, and use --remove for any that names someone", [f"{x.word} ({', '.join(x.files)})" for x in r.look_at]),
    ):  # fmt: skip
        if lines:
            print(f"{heading}:\n" + "\n".join(f"  {ln}" for ln in lines) + "\n")
    if r.leaks:
        return EXIT_ERROR
    a.out.mkdir(parents=True, exist_ok=True)
    for name, text in {**r.files, "case.json": r.case_json()}.items():
        (a.out / name).write_text(text, encoding="utf-8")
    if a.show:
        print("Replaced:\n" + "\n".join(f"  {old} -> {new}" for old, new in r.replaced) + "\n")
    print(f"Wrote {len(r.files) + 1} files to {a.out}. Read them before you pass them on.")
    return EXIT_REVIEW if r.differences or r.look_at else EXIT_CLEAN


def _cmd_limit(a: argparse.Namespace) -> int:
    from .casework import set_limit
    from .services import UserError

    _, db = _database()
    try:
        with db.session() as s:
            ws = set_limit(s, a.email, a.cases)
            shown = "the server's default" if a.cases is None else f"{a.cases} cases a month" if a.cases else "no limit"
            print(f"'{ws.name}' now has {shown}.")
    except UserError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_CLEAN


def _limit(text: str) -> int | None:
    if text == "default":
        return None
    if not text.isdigit():
        raise argparse.ArgumentTypeError("Give a number, 0 for no limit, or 'default'.")
    return int(text)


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
    from .storage import open_storage
    from .worker import Worker

    settings, db = _database()
    logging.getLogger(__name__).info("worker started")
    Worker(settings, db, open_storage(settings), Extractor(settings)).run_forever()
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

    x = sub.add_parser("check-credit", help="check a credit when it arrives, before shipping",
                       epilog="Exit status: 0 workable, 1 has to be amended first, 2 error, 3 worth asking for changes.")  # fmt: skip
    x.add_argument("credit", type=Path)
    x.add_argument("--amendment", type=Path, action="append", default=[], metavar="FILE")
    x.add_argument("--ship-on", type=_date, metavar="DATE", help="when you can ship")
    x.add_argument("--letter", type=Path, metavar="FILE", help="write a letter asking the buyer for the changes")
    x.add_argument("--offline", action="store_true", help="do not send files to the Claude API")
    x.set_defaults(run=_cmd_check_credit)

    x = sub.add_parser("draft", help="draft your documents from the credit, as Word files")
    x.add_argument("credit", type=Path)
    x.add_argument("details", type=Path, help="a JSON file with the shipment details, see the README")
    x.add_argument("out", type=Path, help="folder to write to")
    x.add_argument("--amendment", type=Path, action="append", default=[], metavar="FILE")
    x.set_defaults(run=_cmd_draft)

    x = sub.add_parser("accuracy", help="measure L1Check against presentations with a known answer from the bank",
                       epilog="Exit status: 0 measured, 1 below a limit, worse than before or a case could not be read, 2 error.")  # fmt: skip
    x.add_argument("folders", type=Path, nargs="*", help="folders with a case.json in them or below them")
    x.add_argument("--examples", action="store_true", help="use the invented cases that come with the program")
    x.add_argument("--out", type=Path, metavar="FILE", help="write the report as JSON")
    x.add_argument("--compare", type=Path, metavar="FILE", help="an earlier report. Anything that got worse is listed")
    x.add_argument("--min-found", type=float, metavar="PERCENT", help="fail when fewer of the bank's reasons are found")
    x.add_argument("--min-confirmed", type=float, metavar="PERCENT", help="fail when fewer reported points are confirmed")  # fmt: skip
    x.add_argument("--jobs", type=int, default=4, metavar="N", help="cases read side by side when Claude reads them")
    x.add_argument("--offline", action="store_true", help="do not send files to the Claude API")
    x.add_argument("-v", "--verbose", action="store_true")
    x.set_defaults(run=_cmd_accuracy)

    x = sub.add_parser("anonymize", help="copy a case with invented names and numbers",
                       epilog="Exit status: 0 done, 2 error or names left over, 3 done but there are words for a person to look at.")  # fmt: skip
    x.add_argument("folder", type=Path, help="a case folder with a case.json")
    x.add_argument("out", type=Path, help="a new folder")
    x.add_argument("--remove", action="append", default=[], metavar="NAME", help="another name to remove, repeatable")
    x.add_argument("--keep", action="append", default=[], metavar="WORD", help="a word that names nobody, repeatable")
    x.add_argument("--show", action="store_true", help="print what was replaced")
    x.add_argument("--offline", action="store_true", help="do not send files to the Claude API")
    x.set_defaults(run=_cmd_anonymize)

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
    x = sub.add_parser("set-limit", help="set how many cases a workspace can examine each month")
    x.add_argument("email", help="anyone in the workspace")
    x.add_argument("cases", type=_limit, help="a number, 0 for no limit, or 'default'")
    x.set_defaults(run=_cmd_limit)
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
