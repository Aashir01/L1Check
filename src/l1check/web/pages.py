"""The pages people use in a browser."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

from .. import __version__, casework, security, services
from ..calendars import WEEKDAYS
from ..db import ApiKey, AuditEvent, File, User, now
from ..engine import RULES
from ..fields import DocType, fields_for
from ..ingest import ACCEPTED
from ..parsing.swift import CREDIT_TAGS, TAG_NAMES
from ..reports import export, letters
from ..services import NotFound, UserError
from .deps import COOKIE, DB, Svc, WebOwner, WebUser, client_ip, form_amount, form_count, form_date

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.trim_blocks = templates.env.lstrip_blocks = True
templates.env.filters["nice_date"] = export.nice_date


def _ago(d: datetime) -> str:
    s = int((datetime.now(UTC) - d).total_seconds())
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if s >= size:
            n = s // size
            return export.nice_date(d) if name == "day" and n > 6 else f"{n} {name}{'s' * (n != 1)} ago"
    return "just now"


templates.env.filters["ago"] = _ago
templates.env.globals.update(version=__version__, DocType=DocType, accepted=ACCEPTED, WEEKDAYS=WEEKDAYS)

RULE_GROUPS = {
    "LC": "The credit",
    "PR": "The presentation",
    "IN": "Commercial invoice",
    "DR": "Draft",
    "TR": "Transport documents",
    "IS": "Insurance",
    "XD": "Between documents",
}


def page(request: Request, name: str, web: Any = None, status: int = 200, **ctx: Any) -> Response:
    ctx.update(
        user=web.user if web else None,
        csrf=web.session.csrf if web else "",
        notice=request.query_params.get("notice", "")[:300],
    )
    return templates.TemplateResponse(request, name, ctx, status_code=status)


def go(path: str, notice: str = "") -> RedirectResponse:
    return RedirectResponse(path + (f"?{urlencode({'notice': notice})}" if notice else ""), 303)


# --- signing in --------------------------------------------------------------------------------------


def _safe_next(target: str) -> str:
    return target if target.startswith("/") and not target.startswith(("//", "/\\")) and "\n" not in target else "/"


def _sign_in(svc: Any, db: Any, user: User, target: str = "/") -> RedirectResponse:
    token = security.start_session(db, svc.settings, user)
    r = RedirectResponse(_safe_next(target), 303)
    r.set_cookie(
        COOKIE,
        token,
        max_age=svc.settings.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=svc.settings.secure_cookies,
    )
    return r


@router.get("/login")
def login_form(request: Request, svc: Svc, db: DB, next: str = "/") -> Response:
    if security.find_session(db, request.cookies.get(COOKIE)):
        return go(_safe_next(next))
    return page(request, "login.html", next=next, can_register=svc.settings.allow_registration)


@router.post("/login")
def login(
    request: Request,
    svc: Svc,
    db: DB,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
    next: Annotated[str, Form()] = "/",
) -> Response:
    try:
        user = security.authenticate(db, svc.settings, email, password[:1000], client_ip(request, svc))
    except security.Throttled:
        msg = f"Too many attempts. Wait {svc.settings.login_window_minutes} minutes and try again."
        return page(
            request,
            "login.html",
            status=429,
            next=next,
            email=email,
            error=msg,
            can_register=svc.settings.allow_registration,
        )
    if user is None:
        return page(request, "login.html", status=401, next=next, email=email, error="The email address or password is not right.",
                    can_register=svc.settings.allow_registration)  # fmt: skip
    return _sign_in(svc, db, user, next)


@router.get("/register")
def register_form(request: Request, svc: Svc) -> Response:
    if not svc.settings.allow_registration:
        raise NotFound
    return page(request, "register.html", form={})


@router.post("/register")
def register(request: Request, svc: Svc, db: DB, name: Annotated[str, Form()], email: Annotated[str, Form()], password: Annotated[str, Form()],
             workspace: Annotated[str, Form()] = "") -> Response:  # fmt: skip
    if not svc.settings.allow_registration:
        raise NotFound
    try:
        user = services.create_user(db, email=email, name=name, password=password, workspace_name=workspace)
    except UserError as e:
        return page(
            request,
            "register.html",
            status=400,
            error=str(e),
            form={"name": name, "email": email, "workspace": workspace},
        )
    return _sign_in(svc, db, user)


@router.post("/logout")
def logout(web: WebUser, db: DB) -> Response:
    db.delete(web.session)
    r = go("/login")
    r.delete_cookie(COOKIE)
    return r


# --- cases -------------------------------------------------------------------------------------------


@router.get("/")
def home(request: Request, web: WebUser, db: DB, q: str = "", p: int = 1) -> Response:
    p = max(1, min(p, 10_000))
    rows, total = services.list_cases(db, web.user, q, p)
    return page(request, "cases.html", web, rows=rows, total=total, q=q, p=p, pages=max(1, -(-total // 25)))


@router.get("/cases/new")
def new_case(request: Request, web: WebUser) -> Response:
    return page(request, "case_new.html", web, today=date.today().isoformat(), form={})


@router.post("/cases")
def create_case(web: WebUser, db: DB, svc: Svc, title: Annotated[str, Form()], presentation_date: Annotated[str, Form()], drawn_to_date: Annotated[str, Form()] = "",
                credit: UploadFile | None = None, credit_text: Annotated[str, Form()] = "") -> Response:  # fmt: skip
    case = services.create_case(
        db,
        web.user,
        title=title,
        presentation_date=form_date(presentation_date, "presentation date"),
        drawn_to_date=form_amount(drawn_to_date),
    )
    if credit is not None and credit.filename:
        services.add_file(
            db,
            svc.storage,
            svc.settings,
            web.user,
            case,
            role="credit",
            filename=credit.filename,
            data=credit.file.read(),
        )
    elif credit_text.strip():
        services.add_file(
            db,
            svc.storage,
            svc.settings,
            web.user,
            case,
            role="credit",
            filename="pasted-credit.txt",
            data=credit_text.encode(),
        )
    db.commit()
    svc.worker.wake()
    return go(f"/cases/{case.id}")


@router.post("/examples/{name}")
def example(name: str, web: WebUser, db: DB, svc: Svc) -> Response:
    case = services.load_example(db, svc.storage, svc.settings, web.user, name)
    return go(f"/cases/{case.id}")


@router.get("/cases/{case_id}")
def show_case(request: Request, case_id: str, web: WebUser, db: DB, svc: Svc) -> Response:
    case = services.get_case(db, web.user, case_id)
    latest = case.examinations[0] if case.examinations else None
    credit = services.current_credit(case)
    events = db.scalars(
        select(AuditEvent).where(AuditEvent.case_id == case.id).order_by(AuditEvent.id.desc()).limit(30)
    ).all()
    return page(
        request, "case.html", web, case=case, credit=credit, credit_file=services.credit_file(case),
        amendments=[f for f in case.files if f.role == "amendment"], documents=[f for f in case.files if f.role in ("document", "bundle")],
        data={f.id: services.document_data(f) for f in case.files if f.role == "document" and f.status == "ready"},
        pending=any(f.status in ("queued", "processing") for f in case.files), blockers=services.blockers(case),
        latest=services.view_examination(db, latest) if latest else None, outdated=bool(latest and services.is_outdated(case, latest)),
        events=events, uses_model=svc.extractor.uses_model, answer=casework.get_answer(db, case),
    )  # fmt: skip


@router.get("/cases/{case_id}/status")
def case_status(case_id: str, web: WebUser, db: DB) -> Response:
    case = services.get_case(db, web.user, case_id)
    return JSONResponse({"files": {f.id: f.status for f in case.files}})


@router.post("/cases/{case_id}/settings")
def case_settings(case_id: str, web: WebUser, db: DB, title: Annotated[str, Form()], presentation_date: Annotated[str, Form()], drawn_to_date: Annotated[str, Form()] = "",
                  weekend: Annotated[list[str] | None, Form()] = None, holidays: Annotated[str, Form()] = "") -> Response:  # fmt: skip
    case = services.get_case(db, web.user, case_id)
    services.update_case(db, web.user, case, title=title, presentation_date=form_date(presentation_date, "presentation date"),
                         drawn_to_date=form_amount(drawn_to_date), weekend=weekend or [], holidays=services.clean_holidays(holidays))  # fmt: skip
    return go(f"/cases/{case_id}", "Saved.")


@router.post("/cases/{case_id}/delete")
def delete_case(case_id: str, web: WebUser, db: DB, svc: Svc) -> Response:
    services.delete_case(db, svc.storage, web.user, services.get_case(db, web.user, case_id))
    return go("/", "The case and its files were deleted.")


@router.post("/cases/{case_id}/files")
def upload(case_id: str, web: WebUser, db: DB, svc: Svc, files: list[UploadFile], role: Annotated[str, Form()] = "document",
           doc_type: Annotated[str, Form()] = "") -> Response:  # fmt: skip
    case = services.get_case(db, web.user, case_id)
    chosen = [f for f in files if f.filename]
    if not chosen:
        raise UserError("Choose a file first.")
    problems = []
    for f in chosen:
        try:
            services.add_file(
                db,
                svc.storage,
                svc.settings,
                web.user,
                case,
                role=role,
                filename=f.filename or "file",
                data=f.file.read(),
                forced_type=doc_type or None,
            )
        except UserError as e:
            problems.append(str(e))
    db.commit()
    svc.worker.wake()
    return go(f"/cases/{case_id}", " ".join(problems))


@router.post("/cases/{case_id}/documents/blank")
def blank(case_id: str, web: WebUser, db: DB, doc_type: Annotated[str, Form()]) -> Response:
    f = services.add_blank_document(db, web.user, services.get_case(db, web.user, case_id), doc_type)
    return go(f"/cases/{case_id}/files/{f.id}")


@router.post("/cases/{case_id}/examine")
def examine(case_id: str, web: WebUser, db: DB, svc: Svc) -> Response:
    case = services.get_case(db, web.user, case_id)
    try:
        row = services.examine_case(db, web.user, case, svc.settings)
    except UserError as e:
        return go(f"/cases/{case_id}", str(e))
    return go(f"/cases/{case_id}/examinations/{row.id}")


# --- one file ----------------------------------------------------------------------------------------


@router.get("/cases/{case_id}/files/{file_id}")
def show_file(request: Request, case_id: str, file_id: str, web: WebUser, db: DB, type: str = "") -> Response:
    f = services.get_file(db, web.user, case_id, file_id)
    if f.role == "credit":
        return go(f"/cases/{case_id}/credit")
    if f.role != "document":
        return go(f"/cases/{case_id}")
    if f.status in ("queued", "processing"):
        return go(f"/cases/{case_id}", "This file is still being read.")
    data = services.document_data(f)
    if type in set(DocType):
        data.doc_type = DocType(type)
    docs = [x for x in f.case.files if x.role == "document"]
    at = next(i for i, x in enumerate(docs) if x.id == f.id)
    return page(request, "document.html", web, case=f.case, f=f, data=data, fields=fields_for(data.doc_type), types=list(DocType),
                next_doc=docs[at + 1] if at + 1 < len(docs) else None, has_items=data.doc_type is DocType.INVOICE)  # fmt: skip


@router.post("/cases/{case_id}/files/{file_id}")
async def save_file(request: Request, case_id: str, file_id: str, web: WebUser, db: DB) -> Response:
    f = services.get_file(db, web.user, case_id, file_id)
    form = await request.form()
    values = {k[2:]: str(v) for k, v in form.items() if k.startswith("f_")}
    columns = {
        c: [str(v) for v in form.getlist(f"item_{c}")] for c in ("description", "quantity", "unit_price", "amount")
    }
    rows = (
        [dict(zip(columns, row, strict=True)) for row in zip(*columns.values(), strict=False)]
        if columns["description"]
        else None
    )
    services.save_document(db, web.user, f, doc_type=str(form.get("doc_type", "")), values=values, items=rows,
                           originals=form_count(str(form.get("originals") or "")), copies=form_count(str(form.get("copies") or "")))  # fmt: skip
    if form.get("then"):
        docs = [x for x in f.case.files if x.role == "document"]
        at = next(i for i, x in enumerate(docs) if x.id == f.id)
        if at + 1 < len(docs) and docs[at + 1].status in ("ready", "failed"):
            return go(f"/cases/{case_id}/files/{docs[at + 1].id}")
    return go(f"/cases/{case_id}", f"{f.filename} saved.")


@router.post("/cases/{case_id}/files/{file_id}/reread")
def reread(
    case_id: str, file_id: str, web: WebUser, db: DB, svc: Svc, doc_type: Annotated[str, Form()] = ""
) -> Response:
    services.requeue(db, web.user, services.get_file(db, web.user, case_id, file_id), doc_type)
    db.commit()
    svc.worker.wake()
    return go(f"/cases/{case_id}")


@router.post("/cases/{case_id}/files/{file_id}/delete")
def delete_file(case_id: str, file_id: str, web: WebUser, db: DB, svc: Svc) -> Response:
    services.remove_file(db, svc.storage, web.user, services.get_file(db, web.user, case_id, file_id))
    return go(f"/cases/{case_id}")


def file_response(svc: Any, f: File) -> Response:
    if f.storage_key is None:
        raise NotFound
    inline = f.media_type in ("application/pdf", "image/png", "image/jpeg", "image/webp", "text/plain")
    media = "text/plain; charset=utf-8" if f.media_type == "text/plain" else f.media_type
    data = svc.storage.get(f.storage_key)
    return Response(
        data,
        media_type=media,
        headers={
            "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(f.filename)}",
            # Shown inside the review page, and nowhere else.
            "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; object-src 'self'; frame-ancestors 'self'",
        },
    )


@router.get("/cases/{case_id}/files/{file_id}/raw")
def raw(case_id: str, file_id: str, web: WebUser, db: DB, svc: Svc) -> Response:
    return file_response(svc, services.get_file(db, web.user, case_id, file_id))


@router.get("/cases/{case_id}/credit")
def show_credit(request: Request, case_id: str, web: WebUser, db: DB) -> Response:
    case = services.get_case(db, web.user, case_id)
    f = services.credit_file(case)
    if f and f.status in ("queued", "processing"):
        return go(f"/cases/{case_id}", "The credit is still being read.")
    tags = (f.data or {}).get("tags", {}) if f else {}
    common = {
        "40A",
        "20",
        "31C",
        "40E",
        "31D",
        "50",
        "59",
        "32B",
        "39A",
        "41D",
        "42C",
        "42D",
        "43P",
        "43T",
        "44A",
        "44E",
        "44F",
        "44B",
        "44C",
        "45A",
        "46A",
        "47A",
        "48",
        "52D",
    }
    shown = [
        t
        for t in CREDIT_TAGS
        if t in tags
        or (
            t in common
            and not (
                {t[:-1] + "A", t[:-1] + "D"} & tags.keys() - {t}
                if t[:2] in ("41", "42", "52") and t != "42C"
                else set()
            )
        )
    ]
    return page(request, "credit.html", web, case=case, f=f, tags=tags, shown=shown, more=[t for t in CREDIT_TAGS if t not in shown], names=TAG_NAMES,
                credit=services.current_credit(case))  # fmt: skip


@router.post("/cases/{case_id}/credit")
async def save_credit(request: Request, case_id: str, web: WebUser, db: DB) -> Response:
    case = services.get_case(db, web.user, case_id)
    form = await request.form()
    services.save_credit(db, web.user, case, {k[2:]: str(v) for k, v in form.items() if k.startswith("t_")})
    return go(f"/cases/{case_id}", "The credit was saved.")


# --- results -----------------------------------------------------------------------------------------


def _track(view: services.ExaminationView) -> list[dict[str, Any]]:
    """The dates that decide a presentation, in order, with the ones that break a limit marked."""
    r, lc = view.result, view.result.credit
    steps = [
        ("Credit issued", lc.issue_date, False),
        (
            "Shipped",
            r.shipment_date,
            bool(r.shipment_date and lc.latest_shipment and r.shipment_date > lc.latest_shipment),
        ),
        ("Latest shipment", lc.latest_shipment, False),
        (
            "Presented",
            r.presentation_date,
            bool(r.last_presentation_date and r.presentation_date > r.last_presentation_date),
        ),
        ("Last day to present", r.last_presentation_date, False),
        ("Credit expires", lc.expiry_date, False),
        ("Bank must answer by", r.respond_by, False),
    ]
    out = [{"label": a, "date": d, "late": bad, "act": a in ("Shipped", "Presented")} for a, d, bad in steps if d]
    return sorted(out, key=lambda s: s["date"])


@router.get("/cases/{case_id}/examinations/{exam_id}")
def show_examination(request: Request, case_id: str, exam_id: str, web: WebUser, db: DB) -> Response:
    view = services.get_examination(db, web.user, case_id, exam_id)
    case = view.row.case
    return page(request, "examination.html", web, case=case, view=view, r=view.result, lc=view.result.credit, sections=export.SECTIONS, track=_track(view),
                outdated=services.is_outdated(case, view.row), newest=case.examinations[0].id == view.row.id,
                bank=casework.bank_record(db, web.user, view.result.credit.issuing_bank, without=case), answer=casework.get_answer(db, case))  # fmt: skip


@router.post("/cases/{case_id}/examinations/{exam_id}/decide")
def decide(
    case_id: str,
    exam_id: str,
    web: WebUser,
    db: DB,
    key: Annotated[str, Form()],
    verdict: Annotated[str, Form()],
    note: Annotated[str, Form()] = "",
) -> Response:
    view = services.get_examination(db, web.user, case_id, exam_id)
    services.decide(db, web.user, view, key, verdict, note)
    return RedirectResponse(f"/cases/{case_id}/examinations/{exam_id}#{key}", 303)


def download(body: str | bytes, name: str, media: str) -> Response:
    return Response(
        body, media_type=media, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"}
    )


@router.get("/cases/{case_id}/examinations/{exam_id}/{kind}")
def export_examination(case_id: str, exam_id: str, kind: str, web: WebUser, db: DB) -> Response:
    view = services.get_examination(db, web.user, case_id, exam_id)
    stem = f"examination-{''.join(c if c.isalnum() else '-' for c in view.result.credit.number or 'credit')}"
    match kind:
        case "report":
            return HTMLResponse(
                export.html_report(view, view.row.case.title),
                headers={
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
                },
            )
        case "report.html":
            return download(export.html_report(view, view.row.case.title), f"{stem}.html", "text/html; charset=utf-8")
        case "report.csv":
            return download("\ufeff" + export.csv_report(view), f"{stem}.csv", "text/csv; charset=utf-8")
        case "report.json":
            return JSONResponse(
                export.json_report(view),
                headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(stem)}.json"},
            )
        case "corrections.txt":
            return PlainTextResponse(letters.corrections(view))
        case "refusal.txt":
            return PlainTextResponse(letters.refusal_notice(view))
    raise NotFound


# --- everything else ---------------------------------------------------------------------------------


@router.get("/rules")
def rules(request: Request, web: WebUser) -> Response:
    groups = [(title, [r for r in RULES if r.id.startswith(g)]) for g, title in RULE_GROUPS.items()]
    return page(request, "rules.html", web, groups=groups, total=len(RULES))


@router.get("/api")
def api_docs(request: Request, web: WebUser, svc: Svc) -> Response:
    ops = []
    for path, methods in request.app.openapi()["paths"].items():
        for method, op in methods.items():
            ops.append(
                {
                    "method": method.upper(),
                    "path": path,
                    "summary": op.get("summary", ""),
                    "description": op.get("description", ""),
                }
            )
    return page(request, "api.html", web, ops=ops, base=svc.settings.base_url)


def _settings_page(request: Request, web: Any, db: Any, svc: Any, status: int = 200, **ctx: Any) -> Response:
    keys = db.scalars(
        select(ApiKey)
        .where(ApiKey.workspace_id == web.user.workspace_id, ApiKey.revoked_at.is_(None))
        .order_by(ApiKey.created_at.desc())
    ).all()
    members = db.scalars(select(User).where(User.workspace_id == web.user.workspace_id).order_by(User.created_at)).all()
    return page(
        request,
        "settings.html",
        web,
        status,
        keys=keys,
        members=members,
        usage=casework.usage(db, svc.settings, web.user.workspace),
        **ctx,
    )


@router.get("/settings")
def settings(request: Request, web: WebUser, db: DB, svc: Svc) -> Response:
    return _settings_page(request, web, db, svc)


@router.post("/settings/password")
def password(
    request: Request, web: WebUser, db: DB, svc: Svc, current: Annotated[str, Form()], new: Annotated[str, Form()]
) -> Response:
    try:
        services.change_password(db, web.user, current, new, keep_session=web.session.id)
    except UserError as e:
        return _settings_page(request, web, db, svc, 400, password_error=str(e))
    return go("/settings", "Your password was changed. Other devices were signed out.")


@router.post("/settings/workspace")
def workspace(
    web: WebOwner,
    db: DB,
    name: Annotated[str, Form()],
    weekend: Annotated[list[str] | None, Form()] = None,
    holidays: Annotated[str, Form()] = "",
) -> Response:
    ws = web.user.workspace
    ws.name = name.strip()[:200] or ws.name
    ws.weekend = services.clean_weekend(weekend or [])
    ws.holidays = services.clean_holidays(holidays)
    services.audit(db, web.user, "workspace.updated", ws.name)
    return go("/settings", "Saved. New cases will use this calendar.")


@router.post("/settings/sharing")
def sharing(web: WebOwner, db: DB, share: Annotated[bool, Form()] = False) -> Response:
    web.user.workspace.share_answers = share
    services.audit(db, web.user, "sharing.on" if share else "sharing.off")
    return go("/settings", "You now share refused points." if share else "Nothing is shared any more.")


@router.post("/settings/members")
def add_member(
    request: Request,
    web: WebOwner,
    db: DB,
    svc: Svc,
    email: Annotated[str, Form()],
    name: Annotated[str, Form()] = "",
    role: Annotated[str, Form()] = "member",
) -> Response:
    try:
        member, secret = services.add_member(db, web.user, email, name, role)
    except UserError as e:
        return _settings_page(request, web, db, svc, 400, member_error=str(e))
    return _settings_page(request, web, db, svc, new_member=member, new_password=secret)


@router.post("/settings/members/{user_id}")
def toggle_member(user_id: str, web: WebOwner, db: DB, active: Annotated[bool, Form()]) -> Response:
    u = services.set_member_active(db, web.user, user_id, active)
    return go("/settings", f"{u.email} can {'sign in again' if active else 'no longer sign in'}.")


@router.post("/settings/keys")
def add_key(request: Request, web: WebUser, db: DB, svc: Svc, name: Annotated[str, Form()]) -> Response:
    _, token = security.new_api_key(db, web.user, name.strip() or "API key")
    services.audit(db, web.user, "api_key.created", name)
    return _settings_page(request, web, db, svc, new_key=token)


@router.post("/settings/keys/{key_id}/revoke")
def revoke_key(key_id: str, web: WebUser, db: DB) -> Response:
    k = db.get(ApiKey, key_id)
    if k is None or k.workspace_id != web.user.workspace_id or (k.user_id != web.user.id and not web.user.is_owner):
        raise NotFound
    k.revoked_at = now()
    services.audit(db, web.user, "api_key.revoked", k.name)
    return go("/settings", f"The key '{k.name}' no longer works.")
