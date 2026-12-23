from __future__ import annotations

import csv
import io
import json
import re
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from l1check import __version__, samples
from l1check.config import Settings
from l1check.engine import RULES
from l1check.web.app import create_app

PW = "a long password"
CLEAN = samples.load("clean")


@pytest.fixture
def app(settings: Settings) -> Iterator[Any]:
    settings.worker_poll_seconds = 0.05
    app = create_app(settings)
    with TestClient(app):  # runs startup and shutdown
        yield app


class Browser:
    """A signed-in person: remembers the cookie and sends the form token."""

    def __init__(self, app: Any, email: str, register: bool = True, password: str = PW):
        self.http = TestClient(app, base_url="http://testserver", follow_redirects=False)
        if register:
            r = self.http.post(
                "/register", data={"name": "P", "email": email, "password": password, "workspace": email}
            )
        else:
            r = self.http.post("/login", data={"email": email, "password": password})
        assert r.status_code == 303, r.text

    def get(self, url: str, status: int = 200) -> Any:
        r = self.http.get(url)
        assert r.status_code == status, (url, r.status_code, r.text[:300])
        return r

    @property
    def csrf(self) -> str:
        m = re.search(r'name="csrf" value="([^"]+)"', self.http.get("/settings").text)
        assert m
        return m[1]

    def post(self, url: str, data: dict[str, Any] | None = None, status: int = 303, **kw: Any) -> Any:
        r = self.http.post(url, data={"csrf": self.csrf, **(data or {})}, **kw)
        assert r.status_code == status, (url, r.status_code, r.text[:400])
        return r

    def example(self, name: str) -> str:
        return str(self.post(f"/examples/{name}").headers["location"])


@pytest.fixture
def ann(app: Any) -> Browser:
    return Browser(app, "ann@example.com")


def wait_ready(b: Browser, case: str) -> None:
    for _ in range(200):
        files = b.get(f"{case}/status").json()["files"]
        if not {"queued", "processing"} & set(files.values()):
            return
        time.sleep(0.03)
    raise AssertionError("files were not read in time")


# --- signing in --------------------------------------------------------------------------------------


def test_pages_need_a_login(app: Any) -> None:
    c = TestClient(app, follow_redirects=False)
    for url in ("/", "/cases/new", "/settings", "/rules", "/cases/x/files/y/raw"):
        r = c.get(url)
        assert r.status_code == 303 and r.headers["location"].startswith("/login"), url
    assert c.get("/healthz").json() == {"status": "ok", "version": __version__}
    assert c.get("/readyz").status_code == 200


def test_login_does_not_redirect_elsewhere(app: Any, ann: Browser) -> None:
    for target in ("https://evil.example/", "//evil.example", "/\\evil.example", "javascript:alert(1)"):
        r = TestClient(app, follow_redirects=False).post(
            "/login", data={"email": "ann@example.com", "password": PW, "next": target}
        )
        assert r.headers["location"] == "/", target


def test_wrong_passwords_are_throttled(app: Any, ann: Browser, settings: Settings) -> None:
    c = TestClient(app, follow_redirects=False)
    for _ in range(settings.login_attempts):
        assert c.post("/login", data={"email": "ann@example.com", "password": "wrong"}).status_code == 401
    assert c.post("/login", data={"email": "ann@example.com", "password": PW}).status_code == 429


def test_forms_need_the_token(ann: Browser) -> None:
    r = ann.http.post("/examples/clean", data={"csrf": "guess"})
    assert r.status_code == 403
    r = ann.http.post("/examples/clean", data={"csrf": ann.csrf}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_headers(ann: Browser) -> None:
    h = ann.get("/").headers
    assert "default-src 'none'" in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff"
    assert h["cache-control"] == "no-store"


def test_logout_ends_the_session(app: Any, ann: Browser) -> None:
    cookie = ann.http.cookies["l1check_session"]
    ann.post("/logout")
    c = TestClient(app, follow_redirects=False, cookies={"l1check_session": cookie})
    assert c.get("/").status_code == 303


def test_registration_can_be_closed(settings: Settings) -> None:
    settings.allow_registration = False
    with TestClient(create_app(settings)) as c:
        assert c.get("/register").status_code == 404
        assert c.post("/register", data={"name": "x", "email": "x@example.com", "password": PW}).status_code == 404


# --- a case from start to finish ---------------------------------------------------------------------


def test_whole_flow(ann: Browser) -> None:
    r = ann.post(
        "/cases",
        {"title": "Shipment <381>", "presentation_date": "2026-05-04", "credit_text": CLEAN["credit_bytes"].decode()},
    )
    case = r.headers["location"]
    for d in CLEAN["documents"]:
        ann.post(f"{case}/files", {"role": "document"}, files=[("files", (d["file"], d["bytes"], "text/plain"))])
    wait_ready(ann, case)
    page = ann.get(case).text
    assert "Shipment &lt;381&gt;" in page and "GTB/LC/26/004417" in page
    # Counts are unknown so far, so they need a person.
    exam = ann.post(f"{case}/examine").headers["location"]
    assert "Need" in ann.get(exam).text and "TR-05" in ann.get(exam).text

    ids = re.findall(rf'href="({re.escape(case)}/files/\w+)"', page)
    for url, d in zip(ids, CLEAN["documents"], strict=True):
        form = ann.get(url).text
        data = {
            m[0]: m[1]
            for m in re.findall(r'<input id="(f_\w+)" name="\1" value="([^"]*)"', form.replace('name="f_', 'name="f_'))
        }
        assert data
        ann.post(url, {**_form(form), "originals": str(d["originals"]), "copies": str(d["copies"])})
    exam = ann.post(f"{case}/examine").headers["location"]
    assert "No discrepancies" in ann.get(exam).text


def _form(html_page: str) -> dict[str, Any]:
    """Every field of the review form as a browser would send it."""
    from html.parser import HTMLParser

    out: dict[str, Any] = {}

    class P(HTMLParser):
        area: str | None = None
        select: str | None = None

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            a = dict(attrs)
            if tag == "input" and a.get("name") and a.get("type") != "hidden":
                name = a["name"] or ""
                if name.startswith("item_"):
                    out.setdefault(name, []).append(a.get("value") or "")
                else:
                    out[name] = a.get("value") or ""
            elif tag == "textarea":
                self.area = a["name"]
                out[self.area or ""] = ""
            elif tag == "select":
                self.select = a["name"]
            elif tag == "option" and self.select and "selected" in a:
                out[self.select] = a.get("value") or ""

        def handle_endtag(self, tag: str) -> None:
            if tag == "textarea":
                self.area = None
            if tag == "select":
                self.select = None

        def handle_data(self, data: str) -> None:
            if self.area:
                out[self.area] += data

    P().feed(html_page)
    return out


def test_saving_an_untouched_form_changes_nothing(ann: Browser) -> None:
    case = ann.example("clean")
    for url in re.findall(rf'href="({re.escape(case)}/files/\w+)"', ann.get(case).text):
        ann.post(url, _form(ann.get(url).text))
    assert "changed" not in ann.get(case).text.split("History")[1].replace("The case has changed", "")
    exam = ann.post(f"{case}/examine").headers["location"]
    assert "No discrepancies" in ann.get(exam).text


def test_correcting_the_credit(ann: Browser) -> None:
    case = ann.example("clean")
    form = _form(ann.get(f"{case}/credit").text)
    assert form["t_32B"] == "USD125000,00"
    ann.post(f"{case}/credit", {**form, "t_32B": "USD100000,00"})
    exam = ann.post(f"{case}/examine").headers["location"]
    assert "overdrawn" in ann.get(exam).text


def test_amendment_upload(ann: Browser) -> None:
    case = ann.example("clean")
    change = b":20:GTB/LC/26/004417\n:26E:1\n:30:260405\n:32B:USD5000,\n:44C:260520\n"
    ann.post(f"{case}/files", {"role": "amendment"}, files=[("files", ("mt707.txt", change, "text/plain"))])
    wait_ready(ann, case)
    page = ann.get(case).text
    assert "130,000.00" in page and "20 May 2026" in page


def test_a_failed_file_is_explained_and_can_be_typed_in(ann: Browser) -> None:
    case = ann.example("clean")
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 50
    ann.post(f"{case}/files", {"role": "document"}, files=[("files", ("scan.png", png, "image/png"))])
    wait_ready(ann, case)
    page = ann.get(case).text
    assert "scan or an image" in page and "disabled" in page
    r = ann.post(f"{case}/examine", status=303)
    assert r.headers["location"] == case or "/examinations/" not in r.headers["location"]


def test_deciding(ann: Browser) -> None:
    case = ann.example("discrepant")
    exam = re.findall(rf'href="({re.escape(case)}/examinations/\w+)"', ann.get(case).text)[0]
    key = re.findall(r'name="key" value="([^"]+)"', ann.get(exam).text)[0]
    ann.post(f"{exam}/decide", {"key": key, "verdict": "clear", "note": "Buyer accepts <this>"})
    page = ann.get(exam).text
    assert "Buyer accepts &lt;this&gt;" in page
    assert "Buyer accepts &lt;this&gt;" in ann.get(f"{exam}/report").text
    ann.post(f"{exam}/decide", {"key": key, "verdict": "undo"})
    assert "Buyer accepts" not in ann.get(exam).text


def test_exports(ann: Browser) -> None:
    case = ann.example("discrepant")
    exam = re.findall(rf'href="({re.escape(case)}/examinations/\w+)"', ann.get(case).text)[0]
    assert "GTB/LC/26/004417" in ann.get(f"{exam}/report.html").text
    rows = list(csv.reader(io.StringIO(ann.get(f"{exam}/report.csv").text.lstrip("\ufeff"))))
    assert len(rows) > 90
    data = ann.get(f"{exam}/report.json").json()
    assert data["outcome"] == "discrepant"
    assert "Late shipment" in ann.get(f"{exam}/corrections.txt").text
    refusal = ann.get(f"{exam}/refusal.txt").text
    assert "16" in refusal and "GTB/LC/26/004417" in refusal
    ann.get(f"{exam}/report.exe", 404)


def test_uploaded_html_is_never_served_as_html(ann: Browser) -> None:
    case = ann.example("clean")
    evil = b"<html><script>alert(1)</script> COMMERCIAL INVOICE invoice number one two three four five six"
    ann.post(f"{case}/files", {"role": "document"}, files=[("files", ("x.html", evil, "text/html"))])
    wait_ready(ann, case)
    raw = re.findall(rf'href="({re.escape(case)}/files/\w+/raw)"[^>]*>x\.html', ann.get(case).text)[0]
    r = ann.get(raw)
    assert r.headers["content-type"].startswith("text/plain")
    assert r.headers["x-content-type-options"] == "nosniff"


def test_other_companies_see_nothing(app: Any, ann: Browser) -> None:
    case = ann.example("clean")
    page = ann.get(case).text
    exam = re.findall(rf'href="({re.escape(case)}/examinations/\w+)"', page)[0]
    file = re.findall(rf'href="({re.escape(case)}/files/\w+)"', page)[0]
    bob = Browser(app, "bob@example.com")
    for url in (case, exam, file, f"{file}/raw", f"{exam}/report", f"{case}/credit", f"{case}/status"):
        bob.get(url, 404)
    for url in (f"{case}/delete", f"{case}/examine", f"{file}/delete", f"{exam}/decide"):
        bob.post(url, {"key": "x", "verdict": "clear", "note": "n"}, status=404)
    ann.get(case)


def test_colleagues(app: Any, ann: Browser) -> None:
    case = ann.example("clean")
    page = ann.post("/settings/members", {"name": "Cy", "email": "cy@example.com", "role": "member"}, status=200).text
    m = re.search(r'class="secret">([^<]+)<', page)
    assert m
    cy = Browser(app, "cy@example.com", register=False, password=m[1])
    assert cy.get("/", 303).headers["location"] == "/settings"  # must choose a password first
    cy.post("/settings/password", {"current": m[1], "new": "another long one"})
    cy.get(case)
    cy.post("/settings/members", {"name": "x", "email": "x@example.com", "role": "owner"}, status=403)
    uid = re.findall(r"/settings/members/(\w+)", ann.get("/settings").text)[0]
    ann.post(f"/settings/members/{uid}", {"active": "false"})
    cy.get("/", 303)


def test_every_page_renders(ann: Browser) -> None:
    assert "Nothing here yet" in ann.get("/").text
    ann.example("clean")
    for url in (
        "/",
        "/?q=zzz",
        "/?q=clean&p=1",
        "/?p=9",
        "/rules",
        "/api",
        "/settings",
        "/cases/new",
        "/static/app.css",
    ):
        ann.get(url)
    ann.get("/nope", 404)


def test_large_body_is_refused(ann: Browser, settings: Settings) -> None:
    r = ann.http.post(
        "/cases",
        content=b"x",
        headers={"content-length": str(10**11), "content-type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 413


# --- the API -----------------------------------------------------------------------------------------


@pytest.fixture
def api(app: Any, ann: Browser) -> TestClient:
    m = re.search(r'class="secret">([^<]+)<', ann.post("/settings/keys", {"name": "erp"}, status=200).text)
    assert m
    return TestClient(app, base_url="http://testserver/api/v1", headers={"Authorization": f"Bearer {m[1]}"})


def test_api_needs_a_key(app: Any, ann: Browser) -> None:
    r = ann.http.get("/api/v1/cases")  # a login cookie is not enough
    assert r.status_code == 401 and r.headers["content-type"].startswith("application/json")
    assert TestClient(app).get("/api/v1/cases", headers={"Authorization": "Bearer l1c_x"}).status_code == 401


def test_api_flow(api: TestClient) -> None:
    r = api.post("cases", json={"title": "A", "presentation_date": "2026-05-04"})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert api.post(f"cases/{cid}/examinations").status_code == 400
    r = api.post(f"cases/{cid}/files", data={"role": "credit"}, files={"file": ("c.txt", CLEAN["credit_bytes"])})
    assert r.status_code == 202, r.text
    for d in CLEAN["documents"]:
        api.post(
            f"cases/{cid}/files",
            data={"role": "document", "originals": d["originals"], "copies": d["copies"]},
            files={"file": (d["file"], d["bytes"])},
        )
    for _ in range(200):
        case = api.get(f"cases/{cid}").json()
        if case["ready_to_examine"]:
            break
        time.sleep(0.03)
    exam = api.post(f"cases/{cid}/examinations").json()
    assert exam["outcome"] == "clean", json.dumps(exam)[:500]
    invoice = next(f for f in case["files"] if f["document"] and f["document"]["doc_type"] == "invoice")
    fields = {k: v["value"] for k, v in invoice["document"]["fields"].items()} | {"total_amount": "USD 140,000.00"}
    r = api.put(
        f"cases/{cid}/files/{invoice['id']}",
        json={"doc_type": "invoice", "fields": fields, "originals": 3, "copies": 0},
    )
    assert r.status_code == 200, r.text
    exam = api.post(f"cases/{cid}/examinations").json()
    assert exam["outcome"] == "discrepant"
    assert api.get("cases").json()["total"] == 1
    assert api.get(f"cases/{cid}/credit").json()["number"] == "GTB/LC/26/004417"
    assert api.patch(f"cases/{cid}", json={"title": "B"}).json()["title"] == "B"
    assert api.delete(f"cases/{cid}").status_code == 204
    assert api.get(f"cases/{cid}").status_code == 404


def test_api_decision(api: TestClient, ann: Browser) -> None:
    cid = ann.example("discrepant").split("/")[-1]
    exam = api.get(f"cases/{cid}/examinations/{api.get(f'cases/{cid}').json()['latest_examination_id']}").json()
    bad = next(f for f in exam["findings"] if f["status"] == "discrepancy")
    url = f"cases/{cid}/examinations/{exam['id']}/decisions"
    assert api.post(url, json={"finding_key": bad["key"], "verdict": "clear"}).status_code == 400
    r = api.post(url, json={"finding_key": bad["key"], "verdict": "clear", "note": "waived"})
    assert next(f for f in r.json()["findings"] if f["key"] == bad["key"])["status"] == "pass"


def test_api_errors_are_json(api: TestClient, ann: Browser) -> None:
    r = api.post("cases", json={"title": "A", "presentation_date": "soon"})
    assert r.status_code == 422 and "detail" in r.json()
    assert api.get("cases/none").json()["detail"]
    assert len(api.get("rules").json()) == len(RULES)
    assert ann.http.get("/api/openapi.json").status_code == 200


def test_revoked_key(api: TestClient, ann: Browser) -> None:
    kid = re.findall(r"/settings/keys/(\w+)/revoke", ann.get("/settings").text)[0]
    ann.post(f"/settings/keys/{kid}/revoke")
    assert api.get("cases").status_code == 401
