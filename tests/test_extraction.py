from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest
from docx import Document

from l1check import samples
from l1check.config import Settings
from l1check.extraction import ExtractionError, Extractor, heuristic
from l1check.extraction.llm import FALLBACK_BETA, Reader, verify
from l1check.fields import DocType
from l1check.ingest import IngestError, Source, load, pdf_slice

INVOICE = next(d["bytes"].decode() for d in samples.load("clean")["documents"] if d["file"] == "invoice.txt")
PDF = Callable[[list[str]], bytes]


# --- files -----------------------------------------------------------------------------------------


def test_pdf_text_and_slice(pdf: PDF) -> None:
    src = load(pdf([INVOICE, "PACKING LIST\nGross Weight: 10 KGS"]))
    assert src.kind == "pdf" and len(src.pages) == 2 and src.has_text
    assert "PACKING LIST" in load(pdf_slice(src.data, 2, 2)).text


def test_docx_with_table() -> None:
    d = Document()
    d.add_paragraph("COMMERCIAL INVOICE")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Invoice No:", "INV-9"
    buf = io.BytesIO()
    d.save(buf)
    doc = heuristic.extract(load(buf.getvalue()).pages)
    assert doc.doc_type is DocType.INVOICE
    assert doc.get("number") == "INV-9"


def _zip(names: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, "x")
    return buf.getvalue()


@pytest.mark.parametrize(
    ("data", "says"),
    [
        (b"", "empty"),
        (b"\x00\x01\x02\x03" * 20, "not supported"),
        (b"%PDF-1.4 broken", "damaged"),
        (_zip(["xl/workbook.xml"]), "not a Word document"),
        (_zip(["word/document.xml"]), "Word"),
    ],
)
def test_bad_files_say_why(data: bytes, says: str) -> None:
    with pytest.raises(IngestError, match=says):
        load(data)


def test_page_limit(pdf: PDF) -> None:
    with pytest.raises(IngestError, match="limit is 2"):
        load(pdf(["a", "b", "c"]), max_pages=2)


# --- the offline reader ----------------------------------------------------------------------------


def test_offline_reader() -> None:
    d = heuristic.extract([INVOICE])
    assert d.doc_type is DocType.INVOICE
    assert d.get("number") == "ITM-2026-0381"
    assert str(d.money_of("total_amount")) == "USD 125,000.00"
    assert (d.get("buyer") or "").split("\n")[0] == "GULF HOME LINENS LLC"
    assert (d.get("issuer") or "").split("\n")[0] == "INDUS TEXTILE MILLS (PVT) LTD"
    assert [i.quantity for i in d.items] == ["5,000 SETS"]
    assert d.bool_of("signed") is True


def test_values_know_their_page() -> None:
    d = heuristic.extract(["BILL OF LADING\nB/L No: X1", "SHIPPED ON BOARD 25 APR 2026"])
    assert d.fields["on_board"].page == 2


def test_signature_is_not_part_of_the_address() -> None:
    text = next(d["bytes"].decode() for d in samples.load("clean")["documents"] if d["file"] == "draft.txt")
    assert heuristic.extract([text]).get("drawer") == "INDUS TEXTILE MILLS (PVT) LTD"


def test_offline_reader_refuses_scans(settings: Settings, pdf: PDF) -> None:
    ex = Extractor(settings)
    assert not ex.uses_model
    with pytest.raises(IngestError, match="Claude API key"):
        ex.document(load(pdf([""])))
    half = load(pdf([INVOICE, ""]))
    half.scanned = [2]
    with pytest.raises(IngestError, match="Page 2"):
        ex.document(half)


def test_split_by_title() -> None:
    docs = {d["file"]: d["bytes"].decode() for d in samples.load("clean")["documents"]}
    parts = heuristic.split_pages(
        [
            docs["invoice.txt"],
            docs["bill_of_lading.txt"],
            "Continued on this page: more marks and numbers",
            docs["packing_list.txt"],
        ]
    )
    assert parts == [(1, 1, DocType.INVOICE), (2, 3, DocType.BILL_OF_LADING), (4, 4, DocType.PACKING_LIST)]


# --- the Claude reader, with a stand-in for the API --------------------------------------------------


class FakeClient:
    def __init__(self, *replies: Any):
        self.replies, self.calls = list(replies), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self.stream))

    def stream(self, **kw: Any) -> Any:
        self.calls.append(kw)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        client = SimpleNamespace(get_final_message=lambda: reply)

        class Ctx:
            def __enter__(self) -> Any:
                return client

            def __exit__(self, *_: object) -> None:
                return None

        return Ctx()


def msg(body: Any = None, stop: str = "end_turn") -> Any:
    text = body if isinstance(body, str) else json.dumps(body)
    usage = SimpleNamespace(input_tokens=1, cache_read_input_tokens=0, output_tokens=1)
    return SimpleNamespace(stop_reason=stop, usage=usage, content=[SimpleNamespace(type="text", text=text)])


def api_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    r = httpx.Response(status, request=httpx.Request("POST", "https://api.invalid/v1/messages"))
    return cls("nope", response=r, body=None)


@pytest.fixture
def ask(settings: Settings) -> Callable[..., tuple[Reader, FakeClient]]:
    def make(*replies: Any, **over: Any) -> tuple[Reader, FakeClient]:
        client = FakeClient(*replies)
        s = settings.model_copy(update={"llm_model": "some-model", **over})
        return Reader(s, client), client  # type: ignore[arg-type]

    return make


READING = {
    "document_type": "invoice",
    "transcription": "",
    "fields": [
        {"name": "number", "value": "ITM-2026-0381", "quote": "Invoice No: ITM-2026-0381", "page": 1},
        {"name": "total_amount", "value": "USD 152,000.00", "quote": "Total Amount: USD 125,000.00", "page": 1},
        {"name": "vessel", "value": "GHOST", "quote": "GHOST", "page": 1},
        {"name": "invented_field", "value": "x", "quote": "x", "page": 1},
    ],
    "line_items": [
        {"description": "bed linen", "quantity": "5,000 SETS", "unit_price": "USD 25.00", "amount": "USD 125,000.00"}
    ],
}
TEXT = Source("text", "text/plain", INVOICE.encode(), [INVOICE])


def test_reading_is_checked_against_the_file(ask: Any) -> None:
    reader, client = ask(msg(READING))
    d = reader.document(TEXT)
    assert d.fields["number"].verified is True
    assert d.fields["total_amount"].verified is False  # the quote is real, the figure is not
    assert "invented_field" not in d.fields
    assert d.items[0].quantity == "5,000 SETS"
    call = client.calls[0]
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert (call["fallbacks"], call["betas"]) == ("default", [FALLBACK_BETA])


def test_scans_are_sent_as_files_and_not_marked_verified(ask: Any) -> None:
    reader, client = ask(msg(READING), llm_fallbacks=False)
    d = reader.document(Source("image", "image/png", b"png", [""]))
    assert d.fields["number"].verified is None
    assert client.calls[0]["messages"][0]["content"][0]["type"] == "image"
    assert "fallbacks" not in client.calls[0]


def test_unusable_reply_is_asked_for_once_more(ask: Any) -> None:
    reader, client = ask(msg("{broken"), msg(READING))
    assert reader.document(TEXT).get("number")
    assert len(client.calls) == 2
    reader, _ = ask(msg("", "schema_enforcement_failed"), msg("", "schema_enforcement_failed"))
    with pytest.raises(ExtractionError) as e:
        reader.document(TEXT)
    assert e.value.retryable


@pytest.mark.parametrize(
    ("reply", "says", "retryable"),
    [
        (msg("", "refusal"), "declined", False),
        (msg("", "max_tokens"), "too much text", False),
        (api_error(anthropic.AuthenticationError, 401), "key was rejected", False),
        (api_error(anthropic.NotFoundError, 404), "not found", False),
        (api_error(anthropic.RateLimitError, 429), "rate limiting", True),
        (api_error(anthropic.InternalServerError, 529), "529", True),
        (anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.invalid")), "not be reached", True),
    ],
)
def test_api_problems(ask: Any, reply: Any, says: str, retryable: bool) -> None:
    reader, _ = ask(reply)
    with pytest.raises(ExtractionError, match=says) as e:
        reader.document(TEXT)
    assert e.value.retryable is retryable


def test_split_must_cover_every_page(ask: Any, pdf: PDF) -> None:
    src = load(pdf(["", "", ""]))
    one = {"first_page": 1, "last_page": 1, "document_type": "invoice"}
    rest = {"first_page": 2, "last_page": 3, "document_type": "packing_list"}
    reader, _ = ask(msg({"documents": [one, rest]}))
    assert reader.split(src) == [(1, 1, DocType.INVOICE), (2, 3, DocType.PACKING_LIST)]
    reader, _ = ask(msg({"documents": [one]}))
    with pytest.raises(ExtractionError, match="told apart"):
        reader.split(src)


def test_credit_in_another_layout(ask: Any) -> None:
    reader, _ = ask(msg({"is_credit": True, "fields": [{"tag": "20", "value": "LC1"}, {"tag": "32B", "value": " "}]}))
    assert reader.credit(TEXT) == {"20": "LC1"}
    reader, _ = ask(msg({"is_credit": False, "fields": []}))
    with pytest.raises(ExtractionError, match="does not look like"):
        reader.credit(TEXT)


def test_a_swift_message_never_goes_to_the_model(ask: Any, settings: Settings) -> None:
    reader, client = ask()
    raw = samples.load("clean")["credit_bytes"]
    tags = Extractor(settings, reader).credit(load(raw))
    assert tags["20"] == "GTB/LC/26/004417"
    assert client.calls == []


def test_verify() -> None:
    text = "Gross Weight: 11,250 KGS   Carrier: NORTHERN CROWN LINE A/S"
    assert verify("gross_weight", "11,250 KGS", "Gross Weight: 11,250 KGS", text)
    assert not verify("gross_weight", "11,520 KGS", "Gross Weight: 11,250 KGS", text)
    assert not verify("carrier", "MAERSK", "Carrier: MAERSK", text)
    assert not verify("carrier", "NORTHERN CROWN LINE", "", text)


# --- boxed forms, where the caption stands above the value -----------------------------------------------

BOXED_INVOICE = """\
INDUS TEXTILE MILLS (PVT) LTD
                                            COMMERCIAL INVOICE

Invoice No.                              Date                                   L/C No.
ITM-2026-0381                            20-Apr-2026                            GTB/LC/26/004417
Buyer                                                                           Terms of Delivery
GULF HOME LINENS LLC                                                            CIF JEBEL ALI INCOTERMS
Warehouse 14, Al Quoz Industrial 3                                              2020
Dubai, United Arab Emirates
Port of Loading: Karachi,                Port of Discharge: Jebel Ali,          Country of Origin: Pakistan
Pakistan                                 UAE

Description of Goods                                                        Quantity       Unit        Amount
                                                                                           Price
100 PCT COTTON PERCALE BED LINEN, 200 THREAD                                5,000          USD         USD
COUNT, KING SIZE, WHITE                                                     SETS           25.00       125,000.00
Total Amount                                                                                           USD
                                                                                                       125,000.00
"""

BOXED_BL = """\
BILL OF LADING

Shipper                                                     B/L No. MSKU26KHI55120
INDUS TEXTILE MILLS (PVT) LTD                               L/C No. GTB/LC/26/004417
Karachi, Pakistan
Consignee                                                   NORTHERN CROWN LINE A/S
TO ORDER OF GULF TRADE BANK PJSC
Vessel                                       Port of Loading             Port of Discharge
NORTHERN PEARL V. 214W                       Karachi, Pakistan           Jebel Ali, United Arab Emirates
Container No.            Number of Packages                  Description                        Gross Weight
MSKU3054388              500 CARTONS                         COTTON BED LINEN                   11,250 KGS
"""


def test_boxed_invoice() -> None:
    d = heuristic.extract([BOXED_INVOICE])
    assert d.get("number") == "ITM-2026-0381"
    assert (d.get("date"), d.get("lc_number")) == ("20-Apr-2026", "GTB/LC/26/004417")
    assert d.get("buyer") == "GULF HOME LINENS LLC\nWarehouse 14, Al Quoz Industrial 3\nDubai, United Arab Emirates"
    assert d.get("trade_term") == "CIF JEBEL ALI INCOTERMS 2020"
    assert (d.get("port_of_loading"), d.get("port_of_discharge")) == ("Karachi, Pakistan", "Jebel Ali, UAE")
    assert str(d.money_of("total_amount")) == "USD 125,000.00"
    [item] = d.items
    assert (item.quantity, item.unit_price, item.amount) == ("5,000 SETS", "USD 25.00", "USD 125,000.00")
    assert item.description.endswith("THREAD COUNT, KING SIZE, WHITE")


def test_boxed_bill_of_lading() -> None:
    d = heuristic.extract([BOXED_BL])
    assert d.get("shipper") == "INDUS TEXTILE MILLS (PVT) LTD\nKarachi, Pakistan"
    assert d.get("number") == "MSKU26KHI55120"
    assert d.get("consignee") == "TO ORDER OF GULF TRADE BANK PJSC"
    assert d.get("vessel") == "NORTHERN PEARL V. 214W"
    assert d.get("containers") == "MSKU3054388"
    assert d.get("packages") == "500 CARTONS"
    assert d.get("gross_weight") == "11,250 KGS"


def test_caption_and_value_side_by_side() -> None:
    d = heuristic.extract(
        [
            "PACKING LIST\n\nGross Weight          11,250 KGS\nNet Weight            10,500 KGS\nVessel                NORTHERN PEARL"
        ]
    )
    assert (d.get("gross_weight"), d.get("net_weight"), d.get("vessel")) == (
        "11,250 KGS",
        "10,500 KGS",
        "NORTHERN PEARL",
    )


def test_a_caption_is_never_taken_for_a_value() -> None:
    d = heuristic.extract(["COMMERCIAL INVOICE\n\nInvoice No.          Date\n\nBuyer\nPort of Loading\nKARACHI"])
    assert d.get("number") is None
    assert d.get("buyer") is None
    assert d.get("port_of_loading") == "KARACHI"


def test_several_priced_lines() -> None:
    text = """COMMERCIAL INVOICE

Description          Qty          Unit Price     Amount
Towels               100 PCS      USD 2.00       USD 200.00
Napkins, white       50 PCS       USD 1.00       USD 50.00
and blue
Total                                            USD 250.00
"""
    d = heuristic.extract([text])
    assert [i.description for i in d.items] == ["Towels", "Napkins, white and blue"]
    assert [i.amount for i in d.items] == ["USD 200.00", "USD 50.00"]
