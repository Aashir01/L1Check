from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from l1check import accuracy, samples
from l1check.casefile import BankAnswer, BankReason, CaseError, open_case
from l1check.cli import main
from l1check.config import Settings
from l1check.engine import RULES
from l1check.extraction import Extractor
from l1check.models import Finding, Status
from l1check.reasons import read_reasons, rules_for


@pytest.fixture
def reader() -> Extractor:
    return Extractor(Settings(_env_file=None))  # type: ignore[call-arg]


def make(folder: Path, name: str = "discrepant", **changes: Any) -> Path:
    shutil.copytree(samples.ROOT / name, folder)
    spec = json.loads((folder / "case.json").read_text()) | changes
    (folder / "case.json").write_text(json.dumps(spec))
    return folder


def refused(*reasons: tuple[str, list[str]], also: list[str] | None = None) -> dict[str, Any]:
    return {"outcome": "refused", "reasons": [{"text": t, "rules": r} for t, r in reasons], "also_true": also or []}


def test_misses_and_false_alarms_are_counted_apart() -> None:
    def f(rule: str, status: Status) -> Finding:
        return Finding(rule_id=rule, title="", status=status, message="m", cites=[])

    answer = BankAnswer(
        outcome="refused",
        reasons=[BankReason(text="a", rules=["PR-03"]), BankReason(text="b", rules=["PR-10", "TR-02"]), BankReason(text="c", rules=["IS-03"]), BankReason(text="d")],
        also_true=["XD-01"],
    )  # fmt: skip
    findings = [f("PR-03", Status.DISCREPANCY), f("TR-02", Status.REVIEW), f("XD-01", Status.DISCREPANCY), f("IN-07", Status.DISCREPANCY), f("IS-03", Status.PASS)]  # fmt: skip
    reasons, unconfirmed = accuracy.score_answer(findings, answer)
    assert [r.verdict for r in reasons] == ["found", "flagged", "missed", "unmapped"]
    assert unconfirmed == ["IN-07 m"]


def test_report_on_known_answers(tmp_path: Path, reader: Extractor) -> None:
    planted = json.loads((samples.ROOT / "discrepant" / "case.json").read_text())["expected"]
    make(tmp_path / "a", bank=refused(("LATE", planted[:1]), ("SMELLS", []), ("DECK", ["TR-07"]), also=planted[1:-1]))
    make(tmp_path / "b", "clean", bank={"outcome": "accepted"}, source="real")
    make(tmp_path / "c", "clean", bank=refused(("ON DECK", ["TR-07"])))
    make(tmp_path / "d", "clean")
    (tmp_path / "e").mkdir()
    (tmp_path / "e" / "case.json").write_text('{"title": "x", "presentation_date": "2026-01-01", "credit": "none.txt", "documents": [], "bnk": {}}')  # fmt: skip
    r = accuracy.measure([tmp_path], reader)
    assert (r.reasons_found.hits, r.reasons_found.of) == (1, 3)
    assert (r.refused_but_clean.hits, r.refused_but_clean.of) == (1, 2)
    assert (r.accepted_but_discrepant.hits, r.accepted_but_discrepant.of) == (0, 1)
    assert r.reports_confirmed.of - r.reports_confirmed.hits == len([u for c in r.cases for u in c.unconfirmed]) > 0
    assert r.unmapped == ["a: SMELLS"]
    assert [c.name for c in r.errors] == ["e"] and "bnk" in (r.errors[0].error or "")
    text = accuracy.as_text(r)
    assert "invented" in text and "do not quote" in text and "c: ON DECK (TR-07)" in text
    assert accuracy.Report.model_validate_json(r.model_dump_json()).reasons_found == r.reasons_found


def test_values_are_compared_by_meaning(tmp_path: Path, reader: Extractor) -> None:
    folder = make(tmp_path / "a", "clean")
    spec = json.loads((folder / "case.json").read_text())
    invoice = next(d for d in spec["documents"] if d["file"] == "invoice.txt")
    invoice["truth"] = {"date": "2026-04-20", "total_amount": "125000 USD", "number": "ITM 2026 0381", "vessel": "NORTHERN PEARL", "trade_term": "FOB KARACHI"}  # fmt: skip
    (folder / "case.json").write_text(json.dumps(spec))
    score = accuracy.score_case(folder, reader)
    assert score.values_right == 3
    assert {w.field for w in score.values_wrong} == {"vessel", "trade_term"}


def test_the_interval_is_wide_when_cases_are_few() -> None:
    low, high = accuracy.Rate(hits=9, of=10).interval or (0, 0)
    assert low == pytest.approx(0.596, abs=0.002) and high == pytest.approx(0.982, abs=0.002)
    assert accuracy.Rate(hits=0, of=0).share is None


def test_a_case_cannot_reach_outside_its_folder(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("x")
    folder = make(tmp_path / "a", credit="../secret.txt")
    with pytest.raises(CaseError, match="outside"):
        open_case(folder)


def test_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "before.json"
    assert main(["accuracy", "--examples", "--min-found", "100", "--min-confirmed", "100", "--out", str(out)]) == 0
    assert main(["accuracy"]) == 2
    assert main(["accuracy", str(tmp_path / "nothing"), "--offline"]) == 2
    make(tmp_path / "real" / "a", "clean", bank=refused(("LATE", ["PR-03"])))
    assert main(["accuracy", str(tmp_path / "real"), "--offline", "--min-found", "90"]) == 1
    assert "Below the limit" in capsys.readouterr().out


def test_what_got_worse(tmp_path: Path, reader: Extractor) -> None:
    folder = make(tmp_path / "a", bank=refused(("LATE SHIPMENT", ["PR-03"])))
    before = accuracy.measure([folder], reader)
    after = before.model_copy(deep=True)
    assert accuracy.got_worse(before, after) == []
    after.cases[0].reasons[0].verdict = "missed"
    before.cases[0].reasons[0].verdict = "found"
    after.cases[0].unconfirmed.append("IN-01 something new")
    lines = accuracy.got_worse(before, after)
    assert len(lines) == 2 and "was found, now missed" in lines[0] and "IN-01" in lines[1]


@pytest.mark.parametrize(
    ("said", "rule"),
    [
        ("LATE SHIPMENT", "PR-03"),
        ("Late presentation", "PR-02"),
        ("L/C EXPIRED", "PR-01"),
        ("CREDIT OVERDRAWN BY USD 1000", "IN-05"),
        ("INVOICE AMOUNT EXCEEDS L/C AMOUNT", "IN-05"),
        ("INSURANCE DATED LATER THAN SHIPMENT", "IS-03"),
        ("INSURANCE COVER LESS THAN 110 PCT", "IS-04"),
        ("INSURANCE POLICY NOT ENDORSED", "IS-08"),
        ("STRIKES RISK NOT COVERED", "IS-05"),
        ("B/L NOT SIGNED AS CARRIER OR AGENT", "TR-02"),
        ("BILL OF LADING DOES NOT SHOW ON BOARD NOTATION", "TR-03"),
        ("BL CLAUSED '3 CARTONS TORN'", "TR-06"),
        ("PORT OF DISCHARGE DIFFERS FROM LC", "TR-04"),
        ("NOTIFY PARTY NOT AS PER CREDIT", "TR-10"),
        ("FREIGHT COLLECT I/O FREIGHT PREPAID", "TR-11"),
        ("DESCRIPTION OF GOODS NOT AS PER L/C", "IN-07"),
        ("GROSS WEIGHT DIFFERS BETWEEN B/L AND PACKING LIST", "XD-01"),
        ("CERTIFICATE OF ORIGIN NOT PRESENTED", "PR-04"),
        ("BENEFICIARY'S CERTIFICATE MISSING", "PR-04"),
        ("INVOICE DOES NOT QUOTE L/C NUMBER", "PR-08"),
        ("PACKING LIST NOT SIGNED", "PR-10"),
        ("ONLY 2 ORIGINALS OF INVOICE PRESENTED INSTEAD OF 3", "PR-05"),
        ("VESSEL NAME DIFFERS", "XD-03"),
        ("DRAFT NOT PRESENTED", "DR-01"),
    ],
)
def test_how_banks_put_it(said: str, rule: str) -> None:
    assert rule in rules_for(said)


def test_reasons_split_into_lines_and_unknown_ones_stay_unmapped() -> None:
    got = read_reasons("1. LATE SHIPMENT\n2. B/L NOT SIGNED BY CARRIER\n   OR ITS AGENT\n\n3. PAPER IS PINK\n")
    assert [r.text for r in got] == ["LATE SHIPMENT", "B/L NOT SIGNED BY CARRIER OR ITS AGENT", "PAPER IS PINK"]
    assert got[2].rules == []
    assert {x for r in got for x in r.rules} <= {r.id for r in RULES}


def test_every_rule_in_the_wording_table_exists() -> None:
    from l1check.reasons import _WORDINGS

    assert {x for _, rules in _WORDINGS for x in rules} <= {r.id for r in RULES}
