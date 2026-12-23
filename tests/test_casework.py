"""Answers from banks, drafts, limits, storage and the pages and API around them."""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from test_drafting import SHIPMENT
from test_web import PW, Browser, wait_ready

from l1check import accuracy, casework
from l1check.cli import main
from l1check.config import Settings
from l1check.db import Case, Database, User
from l1check.extraction import Extractor
from l1check.services import UserError
from l1check.storage import FolderStorage, S3Storage, open_storage
from l1check.web.app import create_app

TODAY = date.today().isoformat()
FORM = {k: v for k, v in SHIPMENT.model_dump(mode="json").items() if v is not None}


@pytest.fixture
def app(settings: Settings) -> Iterator[Any]:
    app = create_app(settings.model_copy(update={"allow_registration": True}))
    with TestClient(app):
        yield app


@pytest.fixture
def ann(app: Any) -> Browser:
    return Browser(app, "ann@example.com")


def text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


# --- the bank's answer -------------------------------------------------------------------------------


def refuse(b: Browser, case: str, wording: str, **more: Any) -> str:
    b.post(f"{case}/answer", {"outcome": "refused", "answered_on": TODAY, "bank_name": "Gulf Trade Bank P.J.S.C.", "wording": wording, **more})  # fmt: skip
    return str(b.get(f"{case}/answer").text)


def test_a_refusal_from_record_to_warning(ann: Browser) -> None:
    case = ann.example("discrepant")
    page = refuse(ann, case, "1. LATE SHIPMENT\n2. B/L CLAUSED\n3. PAPER IS PINK")
    assert "No rule" in page and "PAPER IS PINK" in page
    assert "refused the documents" in text(ann.get(case).text)
    # The reason nobody could match is matched by hand, and one report is confirmed.
    ann.post(f"{case}/answer", {
        "outcome": "refused", "answered_on": TODAY, "bank_name": "Gulf Trade Bank PJSC", "wording": "",
        "reason_text": ["LATE SHIPMENT", "B/L CLAUSED", "PAPER IS PINK", ""], "reason_rule": ["PR-03", "TR-06", "PR-07", ""], "also_true": ["XD-01"],
    })  # fmt: skip
    page = ann.get(f"{case}/answer").text
    assert "Missed it" in page
    banks = text(ann.get("/banks").text)
    assert "refused 1 of 1" in banks and "2 of 3" in banks and "PAPER IS PINK" in banks
    # The next case with this bank is warned, and a case is never warned by its own answer.
    assert "Refused before" not in ann.get(case).text
    second = ann.example("discrepant")
    exam = re.findall(rf'href="({second}/examinations/\w+)"', ann.get(second).text)[0]
    assert "Refused before" in ann.get(exam).text
    assert "What this bank did before" in ann.get(f"{second}/credit-check").text
    ann.post(f"{case}/answer/delete")
    assert "No answers yet" in ann.get("/banks").text


@pytest.mark.parametrize(
    "bad",
    [
        {"outcome": "maybe"},
        {"answered_on": "2999-01-01"},
        {"wording": ""},
        {"reason_text": ["X"], "reason_rule": ["ZZ-99"], "wording": ""},
        {"also_true": ["<script>"]},
    ],
)
def test_answers_that_make_no_sense(ann: Browser, bad: dict[str, Any]) -> None:
    case = ann.example("clean")
    data = {"outcome": "refused", "answered_on": TODAY, "bank_name": "B", "wording": "LATE SHIPMENT"} | bad
    ann.post(f"{case}/answer", data)
    assert "No answers yet" in ann.get("/banks").text


def test_one_bank_under_one_name() -> None:
    names = ["GULF TRADE BANK PJSC", "Gulf Trade Bank P.J.S.C.", "GULF TRADE BANK PJSC\nDUBAI, UNITED ARAB EMIRATES", "The Gulf Trade Bank"]  # fmt: skip
    assert {casework.bank_key(n) for n in names} == {"GULF TRADE BANK"}


def test_sharing_needs_three_others_and_shows_no_names(app: Any, ann: Browser) -> None:
    ann.post("/settings/sharing", {"share": "true"})
    others = [Browser(app, f"o{i}@example.com") for i in range(4)]
    for i, b in enumerate(others):
        refuse(b, b.example("discrepant"), "PRIVATE WORDING LATE SHIPMENT")
        if i < 3:
            b.post("/settings/sharing", {"share": "true"})
        shown = "Rules other workspaces did not meet" in ann.get(f"{ann.example('clean')}/credit-check").text
        assert shown == (i >= 2)
    case = ann.example("discrepant")
    exam = re.findall(rf'href="({case}/examinations/\w+)"', ann.get(case).text)[0]
    page = ann.get(exam).text
    assert "3 other workspaces" in page and "PRIVATE" not in page and "o1@" not in page
    # Someone who does not share sees nothing, and leaving takes the answers out at once.
    assert "Rules other workspaces did not meet" not in others[3].get(f"{others[3].example('clean')}/credit-check").text
    others[0].post("/settings/sharing")
    assert "Rules other workspaces did not meet" not in ann.get(f"{ann.example('clean')}/credit-check").text


# --- drafts ------------------------------------------------------------------------------------------


def test_drafts_from_form_to_case(ann: Browser) -> None:
    case = ann.example("clean")
    assert "Shipment details" in ann.get(f"{case}/drafts").text
    ann.post(f"{case}/drafts", FORM | {"quantity": "5,000", "marks": "GHL\r\n1-500"})
    page = ann.get(f"{case}/drafts").text
    assert "No discrepancy was found in them" in page
    assert "has changed since" not in ann.get(case).text.lower() and "out of date" not in ann.get(case).text.lower()
    assert ann.get(f"{case}/drafts/invoice.docx").content[:2] == b"PK"
    names = zipfile.ZipFile(io.BytesIO(ann.get(f"{case}/drafts/all.zip").content)).namelist()
    assert "invoice.docx" in names and "instructions-carrier.docx" in names
    ann.get(f"{case}/drafts/nothing.docx", 404)
    for _ in range(2):  # the second time replaces the first
        ann.post(f"{case}/drafts/add")
    files = ann.get(f"{case}/status").json()["files"]
    assert len(files) == 1 + 7 + 4  # credit, the example's documents, one set of drafts


@pytest.mark.parametrize("bad", [{"quantity": "many"}, {"unit_price": "-1"}, {"invoice_date": "20/04/2026"}, {"quantity": "NaN"}])  # fmt: skip
def test_bad_shipment_details(ann: Browser, bad: dict[str, str]) -> None:
    case = ann.example("clean")
    r = ann.http.post(f"{case}/drafts", data={"csrf": ann.csrf, **FORM, **bad})
    assert r.status_code == 400 or (r.status_code == 303 and "notice" in r.headers["location"]), r.status_code
    assert "Still to fill in" not in ann.get(f"{case}/drafts").text


def test_a_case_without_a_credit(ann: Browser) -> None:
    case = ann.post("/cases", {"title": "Empty", "presentation_date": "2026-05-04"}).headers["location"].split("?")[0]
    for tool in ("credit-check", "drafts", "share", "amendment-request.txt"):
        assert ann.http.get(f"{case}/{tool}").status_code == 400, tool
    assert ann.get(f"{case}/answer")


# --- names removed -----------------------------------------------------------------------------------


def test_the_download_is_a_case_the_accuracy_test_reads(ann: Browser, tmp_path: Path) -> None:
    case = ann.example("discrepant")
    refuse(ann, case, "LATE SHIPMENT")
    page = ann.get(f"{case}/share").text
    seed = re.findall(r'name="seed" value="(\w+)"', page)[0]
    assert "Both give the same findings" in page and "TORN" in page
    r = ann.post(f"{case}/share", {"seed": seed, "then": "download"}, status=200)
    zipfile.ZipFile(io.BytesIO(r.content)).extractall(tmp_path / "copy")
    copied = "\n".join(f.read_text() for f in (tmp_path / "copy").rglob("*.*"))
    assert not re.search(r"\b(INDUS|GULF|KHYBER)\b", copied)
    report = accuracy.measure([tmp_path / "copy"], Extractor(Settings(_env_file=None)))  # type: ignore[call-arg]
    assert report.reasons_found.hits == 1 and not report.errors
    shown = ann.post(f"{case}/share", {"seed": seed, "also": "TORN"}, status=200).text
    assert "TORN" in shown


# --- who can see what --------------------------------------------------------------------------------


def test_other_workspaces_get_nothing(app: Any, ann: Browser) -> None:
    case = ann.example("discrepant")
    refuse(ann, case, "LATE SHIPMENT")
    bob = Browser(app, "bob@example.com")
    for url in ("credit-check", "amendment-request.txt", "drafts", "drafts/all.zip", "answer", "share"):
        bob.get(f"{case}/{url}", 404)
    for url in ("drafts", "drafts/add", "answer", "answer/delete", "share"):
        bob.post(f"{case}/{url}", {"seed": "0" * 32, "outcome": "accepted", "answered_on": TODAY}, status=404)
    assert "No answers yet" in bob.get("/banks").text


def test_text_from_a_bank_is_shown_as_text(ann: Browser) -> None:
    case = ann.example("clean")
    page = refuse(ann, case, "<script>alert(1)</script> LATE SHIPMENT")
    assert "<script>alert" not in page and "<script>alert" not in ann.get("/banks").text


# --- limits ------------------------------------------------------------------------------------------


def test_the_monthly_limit(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"allow_registration": True, "monthly_cases": 1}))
    with TestClient(app):
        ann = Browser(app, "ann@example.com")
        ann.post("/settings/keys", {"name": "x"}, status=200)
        cases = []
        for _ in range(2):
            case = ann.example("clean")
            cases.append(case)
        key = re.search(r'class="secret">([^<]+)<', ann.post("/settings/keys", {"name": "y"}, status=200).text)
        assert key
        api = TestClient(app, base_url="http://testserver/api/v1", headers={"Authorization": f"Bearer {key[1]}"})
        ids = [c.split("/")[-1] for c in cases]
        codes = [api.post(f"cases/{i}/examinations").status_code for i in (ids[0], ids[0], ids[1], ids[0])]
        assert codes == [200, 200, 400, 200] or codes == [201, 201, 400, 201], codes
        assert api.get("usage").json() == {"used": 1, "limit": 1}
        assert "1 of 1 examined" in ann.get("/settings").text


def test_setting_a_limit(settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    from l1check.config import get_settings

    monkeypatch.setenv("L1CHECK_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("L1CHECK_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("L1CHECK_NEW_PASSWORD", PW)
    get_settings.cache_clear()
    try:
        assert main(["migrate"]) == main(["create-user", "a@example.com"]) == 0
        assert main(["set-limit", "a@example.com", "5"]) == 0
        assert main(["set-limit", "A@example.com", "default"]) == 0
        assert main(["set-limit", "nobody@example.com", "5"]) == 2
        out = capsys.readouterr().out
        assert "5 cases a month" in out and "default" in out
    finally:
        get_settings.cache_clear()


# --- the API -----------------------------------------------------------------------------------------


@pytest.fixture
def api(app: Any, ann: Browser) -> TestClient:
    m = re.search(r'class="secret">([^<]+)<', ann.post("/settings/keys", {"name": "erp"}, status=200).text)
    assert m
    return TestClient(app, base_url="http://testserver/api/v1", headers={"Authorization": f"Bearer {m[1]}"})


def test_api(api: TestClient, ann: Browser) -> None:
    from l1check import samples

    credit = samples.load("clean")["credit_bytes"].decode()
    r = api.post("credit-check", json={"text": credit, "ship_on": (date.today() + timedelta(days=5)).isoformat()})
    assert r.status_code == 200 and {p["title"] for p in r.json()["points"]}
    assert api.post("credit-check", json={"text": "hello"}).status_code == 400
    cid = ann.example("clean").split("/")[-1]
    assert api.get(f"cases/{cid}/credit-check").json()["credit"]["number"] == "GTB/LC/26/004417"
    r = api.put(f"cases/{cid}/drafts", json=FORM)
    assert r.status_code == 200 and r.json()["findings"] == [] and len(r.json()["documents"]) >= 4
    assert api.get(f"cases/{cid}/drafts").json() == r.json()
    assert api.put(f"cases/{cid}/drafts", json={"quantity": 0}).status_code == 422
    assert api.get(f"cases/{cid}/answer").status_code == 404
    r = api.put(f"cases/{cid}/answer", json={"outcome": "refused", "answered_on": TODAY, "wording": "LATE SHIPMENT"})
    assert r.json()["reasons"][0]["rules"] == ["PR-03"] and r.json()["score"]["reasons"][0]["verdict"] == "missed"
    assert api.get(f"cases/{cid}/answer").json() == r.json()
    r = api.post(f"cases/{cid}/without-names", json={})
    assert r.content[:2] == b"PK" and r.headers["x-findings-changed"] == "0"
    bank = api.get("banks").json()[0]
    assert (bank["bank_name"], bank["refused_for"]) == ("GULF TRADE BANK PJSC", {"PR-03": 1})


# --- storage -----------------------------------------------------------------------------------------


class FakeS3:
    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, Bucket: str, Key: str, Body: bytes) -> None:
        self.objects[Bucket, Key] = Body

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        if (Bucket, Key) not in self.objects:
            raise self.exceptions.NoSuchKey
        return {"Body": io.BytesIO(self.objects[Bucket, Key])}

    def delete_object(self, Bucket: str, Key: str) -> None:
        self.objects.pop((Bucket, Key), None)


@pytest.mark.parametrize("kind", ["folder", "s3"])
def test_storage(kind: str, tmp_path: Path) -> None:
    store = FolderStorage(tmp_path) if kind == "folder" else S3Storage("b", FakeS3())
    key = store.put("a" * 32, b"data")
    assert store.get(key) == b"data"
    store.delete(key)
    store.delete(key)
    with pytest.raises(FileNotFoundError):
        store.get(key)
    for bad in ("../../etc/passwd", "a" * 32, ""):
        with pytest.raises(ValueError, match="key"):
            store.get(bad)


def test_the_folder_is_the_default(settings: Settings) -> None:
    assert isinstance(open_storage(settings), FolderStorage)


# --- straight on the services ------------------------------------------------------------------------


def test_answer_needs_a_bank(settings: Settings) -> None:
    from l1check import services

    database = Database(settings.database_url)
    database.migrate()
    with database.factory() as db:
        user, case = _empty_case(db, services)
        with pytest.raises(UserError, match="issuing bank"):
            casework.save_answer(db, user, case, outcome="accepted", answered_on=date.today())


def _empty_case(db: Session, services: Any) -> tuple[User, Case]:
    user = services.create_user(db, email="a@example.com", name="A", password=PW, workspace_name="W")
    return user, services.create_case(db, user, title="T", presentation_date=date(2026, 5, 4))


def test_drafts_added_are_examined_like_other_documents(ann: Browser, api: TestClient) -> None:
    case = ann.example("clean")
    cid = case.split("/")[-1]
    api.put(f"cases/{cid}/drafts", json=FORM)
    for f in api.get(f"cases/{cid}").json()["files"]:
        if f["document"] and f["document"]["doc_type"] in ("invoice", "packing_list", "draft", "beneficiary_certificate"):  # fmt: skip
            assert api.delete(f"cases/{cid}/files/{f['id']}").status_code == 204
    ann.post(f"{case}/drafts/add")
    wait_ready(ann, case)
    exam = api.post(f"cases/{cid}/examinations").json()
    bad = [f["message"] for f in exam["findings"] if f["status"] in ("discrepancy", "review")]
    assert exam["outcome"] == "clean", json.dumps(bad)
