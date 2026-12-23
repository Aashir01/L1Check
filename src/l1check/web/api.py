"""The JSON API. It uses the same services as the pages."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Form, Query, UploadFile
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from .. import services
from ..db import Case, File
from ..engine import RULES
from ..fields import DocType
from ..models import Credit, DocumentData
from ..reports import export
from ..services import NotFound
from .deps import DB, ApiUser, Svc
from .pages import file_response

router = APIRouter(prefix="/api/v1", tags=["cases"])


class CaseIn(BaseModel):
    title: str = Field("", max_length=200)
    presentation_date: date
    drawn_to_date: Decimal = Field(
        Decimal(0), ge=0, max_digits=18, decimal_places=2, description="Amount already drawn under the credit"
    )
    weekend: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] | None = Field(
        None, description="Days the bank is closed. Defaults to the workspace setting."
    )
    holidays: list[date] | None = None


class CasePatch(BaseModel):
    title: str | None = Field(None, max_length=200)
    presentation_date: date | None = None
    drawn_to_date: Decimal | None = Field(None, ge=0, max_digits=18, decimal_places=2)
    weekend: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] | None = None
    holidays: list[date] | None = None


class FileOut(BaseModel):
    id: str
    role: str
    filename: str
    status: Literal["queued", "processing", "ready", "failed"]
    error: str | None
    originals: int | None
    copies: int | None
    reviewed_at: datetime | None
    document: DocumentData | None = None


class CaseOut(BaseModel):
    id: str
    title: str
    presentation_date: date
    drawn_to_date: Decimal
    weekend: list[str]
    holidays: list[str]
    created_at: datetime
    updated_at: datetime
    files: list[FileOut]
    ready_to_examine: bool
    blockers: list[str]
    latest_examination_id: str | None


class CaseBrief(BaseModel):
    id: str
    title: str
    presentation_date: date
    documents: int
    outcome: str | None
    updated_at: datetime


class CaseList(BaseModel):
    total: int
    page: int
    cases: list[CaseBrief]


class DocumentIn(BaseModel):
    doc_type: DocType
    fields: dict[str, str] = Field(description="Field name to value. Fields left out are cleared.")
    items: list[dict[Literal["description", "quantity", "unit_price", "amount"], str]] | None = None
    originals: int | None = Field(None, ge=0, le=99)
    copies: int | None = Field(None, ge=0, le=99)


class DecisionIn(BaseModel):
    finding_key: str
    verdict: Literal["clear", "discrepancy", "undo"]
    note: str = Field("", max_length=2000)


def _file(f: File) -> FileOut:
    doc = services.document_data(f) if f.role == "document" and f.status == "ready" else None
    return FileOut(
        id=f.id,
        role=f.role,
        filename=f.filename,
        status=f.status,  # type: ignore[arg-type]
        error=f.error,
        originals=f.originals,
        copies=f.copies,
        reviewed_at=f.reviewed_at,
        document=doc,
    )


def _case(c: Case) -> CaseOut:
    blockers = services.blockers(c)
    return CaseOut(
        id=c.id, title=c.title, presentation_date=c.presentation_date, drawn_to_date=c.drawn_to_date, weekend=c.weekend, holidays=c.holidays,
        created_at=c.created_at, updated_at=c.updated_at, files=[_file(f) for f in c.files], ready_to_examine=not blockers, blockers=blockers,
        latest_examination_id=c.examinations[0].id if c.examinations else None,
    )  # fmt: skip


@router.get("/cases", summary="List cases")
def list_cases(user: ApiUser, db: DB, q: str = "", page: Annotated[int, Query(ge=1, le=10_000)] = 1) -> CaseList:
    rows, total = services.list_cases(db, user, q, page)
    return CaseList(total=total, page=page, cases=[
        CaseBrief(id=r.case.id, title=r.case.title, presentation_date=r.case.presentation_date, documents=r.documents, outcome=r.outcome, updated_at=r.case.updated_at) for r in rows
    ])  # fmt: skip


@router.post("/cases", status_code=201, summary="Create a case")
def create_case(body: CaseIn, user: ApiUser, db: DB) -> CaseOut:
    holidays = [h.isoformat() for h in body.holidays] if body.holidays is not None else None
    c = services.create_case(db, user, title=body.title, presentation_date=body.presentation_date, drawn_to_date=body.drawn_to_date,
                             weekend=list(body.weekend) if body.weekend is not None else None, holidays=holidays)  # fmt: skip
    return _case(c)


@router.get("/cases/{case_id}", summary="Get a case with its files and what was read from them")
def get_case(case_id: str, user: ApiUser, db: DB) -> CaseOut:
    return _case(services.get_case(db, user, case_id))


@router.patch("/cases/{case_id}", summary="Change a case")
def patch_case(case_id: str, body: CasePatch, user: ApiUser, db: DB) -> CaseOut:
    c = services.get_case(db, user, case_id)
    services.update_case(db, user, c, title=body.title, presentation_date=body.presentation_date, drawn_to_date=body.drawn_to_date,
                         weekend=list(body.weekend) if body.weekend is not None else None,
                         holidays=[h.isoformat() for h in body.holidays] if body.holidays is not None else None)  # fmt: skip
    return _case(c)


@router.delete("/cases/{case_id}", status_code=204, summary="Delete a case and its files")
def delete_case(case_id: str, user: ApiUser, db: DB, svc: Svc) -> Response:
    services.delete_case(db, svc.storage, user, services.get_case(db, user, case_id))
    return Response(status_code=204)


@router.post(
    "/cases/{case_id}/files",
    status_code=202,
    summary="Upload a credit, an amendment, a document or a PDF holding several documents",
)
def upload(case_id: str, user: ApiUser, db: DB, svc: Svc, file: UploadFile, role: Annotated[Literal["credit", "amendment", "document", "bundle"], Form()],
           doc_type: Annotated[DocType | None, Form()] = None, originals: Annotated[int | None, Form(ge=0, le=99)] = None,
           copies: Annotated[int | None, Form(ge=0, le=99)] = None) -> FileOut:  # fmt: skip
    c = services.get_case(db, user, case_id)
    f = services.add_file(db, svc.storage, svc.settings, user, c, role=role, filename=file.filename or "file", data=file.file.read(),
                          forced_type=doc_type.value if doc_type else None, originals=originals, copies=copies)  # fmt: skip
    out = _file(f)
    db.commit()
    svc.worker.wake()
    return out


@router.get("/cases/{case_id}/files/{file_id}", summary="Get one file and what was read from it")
def get_file(case_id: str, file_id: str, user: ApiUser, db: DB) -> FileOut:
    return _file(services.get_file(db, user, case_id, file_id))


@router.get("/cases/{case_id}/files/{file_id}/raw", summary="Download the uploaded file")
def get_raw(case_id: str, file_id: str, user: ApiUser, db: DB, svc: Svc) -> Response:
    return file_response(svc, services.get_file(db, user, case_id, file_id))


@router.put("/cases/{case_id}/files/{file_id}", summary="Correct the values read from a document")
def put_file(case_id: str, file_id: str, body: DocumentIn, user: ApiUser, db: DB) -> FileOut:
    f = services.get_file(db, user, case_id, file_id)
    if f.role != "document":
        raise services.UserError("Only documents have values to correct here.")
    services.save_document(db, user, f, doc_type=body.doc_type.value, values=body.fields, items=[dict(i) for i in body.items] if body.items is not None else None,  # type: ignore[arg-type]
                           originals=body.originals, copies=body.copies)  # fmt: skip
    return _file(f)


@router.delete("/cases/{case_id}/files/{file_id}", status_code=204, summary="Remove a file")
def delete_file(case_id: str, file_id: str, user: ApiUser, db: DB, svc: Svc) -> Response:
    services.remove_file(db, svc.storage, user, services.get_file(db, user, case_id, file_id))
    return Response(status_code=204)


@router.get("/cases/{case_id}/credit", summary="Get the credit as understood, amendments included")
def get_credit(case_id: str, user: ApiUser, db: DB) -> Credit:
    credit = services.current_credit(services.get_case(db, user, case_id))
    if credit is None:
        raise NotFound
    return credit


@router.post("/cases/{case_id}/examinations", status_code=201, summary="Examine the presentation")
def examine(case_id: str, user: ApiUser, db: DB) -> dict[str, Any]:
    row = services.examine_case(db, user, services.get_case(db, user, case_id))
    return export.json_report(services.view_examination(db, row))


@router.get("/cases/{case_id}/examinations/{exam_id}", summary="Get an examination")
def get_examination(case_id: str, exam_id: str, user: ApiUser, db: DB) -> dict[str, Any]:
    return export.json_report(services.get_examination(db, user, case_id, exam_id))


@router.get(
    "/cases/{case_id}/examinations/{exam_id}/report",
    summary="Get an examination as an HTML report",
    response_class=HTMLResponse,
)
def get_report(case_id: str, exam_id: str, user: ApiUser, db: DB) -> HTMLResponse:
    view = services.get_examination(db, user, case_id, exam_id)
    return HTMLResponse(export.html_report(view, view.row.case.title))


@router.post("/cases/{case_id}/examinations/{exam_id}/decisions", summary="Record a person's decision on a finding")
def decide(case_id: str, exam_id: str, body: DecisionIn, user: ApiUser, db: DB) -> dict[str, Any]:
    view = services.get_examination(db, user, case_id, exam_id)
    services.decide(db, user, view, body.finding_key, body.verdict, body.note)
    db.flush()
    return export.json_report(services.view_examination(db, view.row))


@router.get("/rules", summary="List the rules")
def rules(user: ApiUser) -> list[dict[str, Any]]:
    return [{"id": r.id, "title": r.title, "about": r.about, "cites": list(r.cites)} for r in RULES]
