"""Pages for what a case can do besides being examined."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import ValidationError

from .. import casework, drafting, intake, services
from ..casefile import BankReason
from ..engine import RULES
from ..services import NotFound, UserError
from .deps import DB, Svc, WebUser, form_date
from .pages import download, go, page

router = APIRouter(include_in_schema=False)
WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _day(text: str, what: str) -> date | None:
    return form_date(text, what) if text.strip() else None


# --- the credit on arrival ---------------------------------------------------------------------------


@router.get("/cases/{case_id}/credit-check")
def credit_check(request: Request, case_id: str, web: WebUser, db: DB, ship_on: str = "") -> Response:
    case = services.get_case(db, web.user, case_id)
    result = casework.check_credit(case, _day(ship_on, "shipment date"))
    bank = casework.bank_record(db, web.user, result.credit.issuing_bank, without=case)
    return page(request, "credit_check.html", web, case=case, r=result, weights=list(intake.Weight), bank=bank, titles=casework.RULE_TITLES)  # fmt: skip


@router.get("/cases/{case_id}/amendment-request.txt")
def amendment_request(case_id: str, web: WebUser, db: DB, ship_on: str = "") -> Response:
    case = services.get_case(db, web.user, case_id)
    return PlainTextResponse(intake.amendment_request(casework.check_credit(case, _day(ship_on, "shipment date"))))


# --- drafting documents ------------------------------------------------------------------------------


@router.get("/cases/{case_id}/drafts")
def drafts(request: Request, case_id: str, web: WebUser, db: DB) -> Response:
    case = services.get_case(db, web.user, case_id)
    d = casework.drafts_of(case)
    goods = drafting.goods_of(casework.credit_of(case))
    return page(request, "drafts.html", web, case=case, d=d, goods=goods, as_text=drafting.as_text)


_WRONG = {
    "quantity": "The quantity has to be a number above zero.",
    "unit_price": "The unit price has to be a number above zero.",
}


@router.post("/cases/{case_id}/drafts")
async def save_drafts(request: Request, case_id: str, web: WebUser, db: DB) -> Response:
    case = services.get_case(db, web.user, case_id)
    form = await request.form()
    values: dict[str, Any] = {}
    for name in drafting.Shipment.model_fields:
        value = str(form.get(name) or "").replace("\r\n", "\n").strip()[:1000]
        if value:
            values[name] = value.replace(",", "") if name in _WRONG else value
    try:
        shipment = drafting.Shipment.model_validate(values)
    except ValidationError as e:
        field = str(e.errors()[0]["loc"][0])
        raise UserError(_WRONG.get(field, "One of the dates is not a date.")) from None
    casework.save_shipment(db, web.user, case, shipment)
    return go(f"/cases/{case_id}/drafts", "Saved. The drafts below use these details.")


@router.post("/cases/{case_id}/drafts/add")
def add_drafts(case_id: str, web: WebUser, db: DB, svc: Svc) -> Response:
    case = services.get_case(db, web.user, case_id)
    try:
        n = casework.add_drafts_to_case(db, svc.storage, svc.settings, web.user, case)
    except UserError as e:
        return go(f"/cases/{case_id}/drafts", str(e))
    return go(
        f"/cases/{case_id}", f"{n} drafts were added. Replace each one with the signed document when you have it."
    )


@router.get("/cases/{case_id}/drafts/{name}")
def draft_file(case_id: str, name: str, web: WebUser, db: DB) -> Response:
    d = casework.drafts_of(services.get_case(db, web.user, case_id))
    if name == "all.zip":
        return download(drafting.as_zip([*d.sheets, *d.letters]), "drafts.zip", "application/zip")
    for s in [*d.sheets, *d.letters]:
        if name == f"{s.name}.docx":
            return download(drafting.as_word(s), name, WORD)
    raise NotFound


# --- the bank's answer -------------------------------------------------------------------------------


@router.get("/cases/{case_id}/answer")
def answer(request: Request, case_id: str, web: WebUser, db: DB) -> Response:
    case = services.get_case(db, web.user, case_id)
    row = casework.get_answer(db, case)
    score = casework.CaseScore.model_validate(row.score) if row and row.score else None
    return page(request, "answer.html", web, case=case, row=row, score=score, rules=RULES, titles=casework.RULE_TITLES,
                bank_name=row.bank_name if row else casework.bank_name_of(case), today=date.today().isoformat())  # fmt: skip


@router.post("/cases/{case_id}/answer")
async def save_answer(request: Request, case_id: str, web: WebUser, db: DB) -> Response:
    case = services.get_case(db, web.user, case_id)
    form = await request.form()
    texts = [str(v).strip()[:500] for v in form.getlist("reason_text")]
    rules = [str(v) for v in form.getlist("reason_rule")]
    wording = str(form.get("wording") or "")
    # Newly pasted wording is read afresh. Without it, the list on the page is what counts.
    reasons = None if wording.strip() or not texts else [
        BankReason(text=t, rules=[x for x in r.split(",") if x]) for t, r in zip(texts, rules, strict=False) if t
    ]  # fmt: skip
    try:
        row = casework.save_answer(
            db, web.user, case, outcome=str(form.get("outcome") or ""), answered_on=form_date(str(form.get("answered_on") or ""), "date of the answer"),
            bank_name=str(form.get("bank_name") or ""), wording=wording, reasons=reasons, also_true=[str(v) for v in form.getlist("also_true")],
        )  # fmt: skip
    except UserError as e:
        return go(f"/cases/{case_id}/answer", str(e))
    more = " Check below that each reason is matched to the right rule." if row.outcome == "refused" else ""
    return go(f"/cases/{case_id}/answer", f"The bank's answer was saved.{more}")


@router.post("/cases/{case_id}/answer/delete")
def delete_answer(case_id: str, web: WebUser, db: DB) -> Response:
    casework.delete_answer(db, web.user, services.get_case(db, web.user, case_id))
    return go(f"/cases/{case_id}", "The bank's answer was removed.")


@router.get("/banks")
def banks(request: Request, web: WebUser, db: DB) -> Response:
    records = casework.banks(db, web.user)
    if web.user.workspace.share_answers:
        for b in records:
            if full := casework.bank_record(db, web.user, b.name):
                b.elsewhere = full.elsewhere
    return page(request, "banks.html", web, banks=records, report=casework.accuracy(db, web.user), titles=casework.RULE_TITLES)  # fmt: skip


# --- names removed -----------------------------------------------------------------------------------


def _lines(text: str) -> list[str]:
    return [ln.strip()[:200] for ln in text.replace("\r", "").split("\n") if ln.strip()][:200]


@router.get("/cases/{case_id}/share")
def share(request: Request, case_id: str, web: WebUser, db: DB, svc: Svc) -> Response:
    case = services.get_case(db, web.user, case_id)
    seed = casework.new_seed()
    r = casework.remove_names(db, svc.storage, svc.settings, case, [], [], seed)
    return page(request, "share.html", web, case=case, r=r, seed=seed, also="", keep="")


@router.post("/cases/{case_id}/share")
def share_again(request: Request, case_id: str, web: WebUser, db: DB, svc: Svc, seed: Annotated[str, Form(max_length=64)], also: Annotated[str, Form(max_length=20_000)] = "",
                keep: Annotated[str, Form(max_length=20_000)] = "", then: Annotated[str, Form()] = "") -> Response:  # fmt: skip
    case = services.get_case(db, web.user, case_id)
    r = casework.remove_names(db, svc.storage, svc.settings, case, _lines(also), _lines(keep), seed)
    if then == "download" and not r.leaks:
        services.audit(db, web.user, "case.shared", "names removed", case.id)
        return download(casework.as_zip(r), "case-without-names.zip", "application/zip")
    return page(request, "share.html", web, case=case, r=r, seed=seed, also=also, keep=keep)
