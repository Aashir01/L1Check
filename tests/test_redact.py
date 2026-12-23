"""Names go, faults stay."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest
from conftest import Presentation as Sample

from l1check import accuracy, redact, samples
from l1check.casefile import BankAnswer, BankReason
from l1check.cli import main
from l1check.config import Settings
from l1check.extraction import Extractor
from l1check.models import DocumentData, FieldValue
from l1check.parsing.swift import parse_tags
from l1check.redact import Document, Presentation, Redacted
from l1check.rules.cross import container_check_digit
from l1check.samples.faults import FAULTS

SECRET = [
    "GULF", "LINENS", "INDUS", "TEXTILE", "MILLS", "RAUF", "KHYBER", "HABIB", "METRO", "NORTHERN", "PEARL", "CROWN", "SEAGATE", "ZAYED",
    "004417", "0000001123456702", "ITM", "MSKU", "3054388", "GHL", "S.I.T.E",
]  # fmt: skip


def run(s: Sample, **kw: object) -> Redacted:
    docs = [Document(d, [s.texts[d.name]]) for d in s.documents()]
    return redact.redact(Presentation(parse_tags(s.credit), [], docs, s.date, s.calendar), seed="fixed", **kw)  # type: ignore[arg-type]


def everything(r: Redacted) -> str:
    return "\n".join(r.files.values()) + r.case_json()


def test_no_name_is_left(clean: Sample) -> None:
    r = run(clean)
    text = everything(r)
    assert [s for s in SECRET if re.search(rf"(?<!\w){re.escape(s)}(?![A-Z])", text.upper())] == []
    assert r.leaks == [] and r.differences == [] and r.look_at == []
    for kept in ("KARACHI", "JEBEL ALI", "COTTON PERCALE BED LINEN", "125,000.00", "25 APR 2026", "UNITED ARAB EMIRATES", "(PVT) LTD", "CHAMBER OF COMMERCE"):  # fmt: skip
        assert kept in text, kept


@pytest.mark.parametrize("fault", FAULTS, ids=[f"{f[0]}-{i}" for i, f in enumerate(FAULTS)])
def test_every_fault_survives(clean: Sample, fault: tuple[str, ...]) -> None:
    rule, status, where, old, new, _ = fault
    r = run(clean.edit(where, old, new))
    assert r.differences == [] and r.leaks == []
    assert rule in {f.rule_id for f in r.after.findings if f.status == status}


@pytest.mark.parametrize(
    ("where", "old", "new"),
    [
        ("invoice", "Buyer: GULF HOME LINENS LLC", "Buyer: GULF HOME LINEN LLC"),
        ("invoice", "Buyer: GULF HOME LINENS LLC", "Buyer: Gulf Home Linens L.L.C."),
        ("bill_of_lading", "INDUS TEXTILE MILLS", "INDUS TEXTLE MILLS"),
        ("packing_list", "NORTHERN PEARL", "NORTHERN PAERL"),
    ],
)
def test_a_misspelt_name_stays_misspelt(clean: Sample, where: str, old: str, new: str) -> None:
    r = run(clean.edit(where, old, new))
    assert r.differences == [] and r.leaks == []


def test_the_same_run_twice_and_a_run_without_a_seed(clean: Sample) -> None:
    assert run(clean).files == run(clean).files
    docs = [Document(d, [clean.texts[d.name]]) for d in clean.documents()]
    p = Presentation(parse_tags(clean.credit), [], docs, clean.date, clean.calendar)
    assert redact.redact(p).files != redact.redact(p).files


def test_contact_details_and_people(clean: Sample) -> None:
    clean.texts["invoice"] = (
        "INDUS TEXTILE MILLS (PVT) LTD\nTel: +92 21 3256 7788  Fax: 021-32567799\nEmail: accounts@industextile.com.pk  www.industextile.com.pk\n"
        "NTN 1234567-8  P.O. BOX 4471\n\n" + clean.texts["invoice"] + "\nAttn: Mr. Kamran Siddiqui\nOur bank: STANDARD ORIENTAL BANK LTD, account 0112233445566\n"
    )  # fmt: skip
    r = run(clean)
    text = everything(r)
    for gone in ("3256", "32567799", "industextile", "4471", "Kamran", "Siddiqui", "ORIENTAL"):
        assert gone.lower() not in text.lower(), gone
    assert "name@example.com" in text and "www.example.com" in text


def test_unknown_words_are_shown_and_can_be_removed(clean: Sample) -> None:
    clean.texts["packing_list"] += "\nChecked at the Zarghoon yard\n"
    r = run(clean)
    assert "ZARGHOON" in {x.word for x in r.look_at}
    again = run(clean, also=["Zarghoon"])
    assert "zarghoon" not in everything(again).lower() and "ZARGHOON" not in {x.word for x in again.look_at}


def test_a_word_can_be_kept(clean: Sample) -> None:
    assert "TEXTILE" in everything(run(clean, keep=["Textile"]))


def test_a_name_run_together_is_reported_as_left_over(clean: Sample) -> None:
    clean.texts["packing_list"] += "\nSeal INDUSTEXTILE\n"
    r = run(clean)
    assert any("INDUSTEXTILE" in x for x in r.leaks)


def test_container_numbers_keep_a_right_or_wrong_check_digit(clean: Sample) -> None:
    number = re.compile(r"Container No: ([A-Z]{4})(\d{6})(\d)")
    m = number.search(run(clean).files["03-bill-of-lading.txt"])
    assert m and container_check_digit(m[1], m[2]) == int(m[3])
    clean.edit("bill_of_lading", "MSKU3054388", "MSKU3054389")
    m = number.search(run(clean).files["03-bill-of-lading.txt"])
    assert m and container_check_digit(m[1], m[2]) != int(m[3])


def test_a_scan_goes_out_as_values(clean: Sample) -> None:
    docs = [Document(d, [clean.texts[d.name]] if d.name != "invoice" else []) for d in clean.documents()]
    r = redact.redact(Presentation(parse_tags(clean.credit), [], docs, clean.date, clean.calendar), seed="1")
    assert r.differences == [] and r.leaks == []
    values = json.loads(r.files["02-invoice.json"])
    assert not re.search(r"\bINDUS\b", json.dumps(values)) and "text" not in values
    assert "quote" not in values["fields"]["buyer"]


def test_the_banks_wording_is_cleaned_too(clean: Sample) -> None:
    docs = [Document(d, [clean.texts[d.name]]) for d in clean.documents()]
    said = BankAnswer(outcome="refused", reasons=[BankReason(text="INVOICE NOT ISSUED BY INDUS TEXTILE MILLS", rules=["IN-02"])])  # fmt: skip
    r = redact.redact(Presentation(parse_tags(clean.credit), [], docs, clean.date, clean.calendar, answer=said))
    assert r.case.bank and "INDUS" not in r.case.bank.reasons[0].text and r.case.bank.reasons[0].rules == ["IN-02"]


def test_amendments_and_bic_codes(clean: Sample) -> None:
    clean.credit = clean.credit.replace(":52D:GULF TRADE BANK PJSC", ":51A:GTBKAEAD\n:52D:GULF TRADE BANK PJSC")
    change = ":20:GTB/LC/26/004417\n:26E:1\n:31E:260620\n:79:PLEASE ADVISE INDUS TEXTILE MILLS\n"
    docs = [Document(d, [clean.texts[d.name]]) for d in clean.documents()]
    r = redact.redact(Presentation(parse_tags(clean.credit), [change], docs, clean.date, clean.calendar))
    assert r.differences == [] and r.leaks == []
    assert "INDUS" not in r.files["amendment-1.txt"] and ":31E:260620" in r.files["amendment-1.txt"]
    m = re.search(r":51A:([A-Z0-9]{4})([A-Z]{2})", r.files["credit.txt"])
    assert m and m[1] != "GTBK" and m[2] == "AE"  # the country has to stay


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = samples.ROOT / "discrepant"
    out = tmp_path / "copy"
    assert main(["anonymize", str(source), str(out), "--offline", "--show"]) == 3
    shown = capsys.readouterr().out
    assert "TORN" in shown and "INDUS ->" in shown
    copy = accuracy.score_case(out, Extractor(Settings(_env_file=None)))  # type: ignore[call-arg]
    original = accuracy.score_case(source, Extractor(Settings(_env_file=None)))  # type: ignore[call-arg]
    assert copy.error is None and (copy.outcome, copy.reported) == (original.outcome, original.reported)
    assert main(["anonymize", str(source), str(out), "--offline"]) == 2  # never writes over anything
    assert main(["anonymize", str(tmp_path / "none"), str(tmp_path / "x"), "--offline"]) == 2


def test_values_typed_in_by_hand_are_cleaned() -> None:
    d = DocumentData(name="x", fields={"signatory": FieldValue(value="Kamran Siddiqui, Director", source="manual")})
    p = Presentation({"20": "AB/12345", "50": "NORTHWIND LTD"}, [], [Document(d, [])], date(2026, 5, 1))
    assert "Siddiqui" not in "".join(redact.redact(p).files.values())
