"""Measure the program against presentations whose outcome is known.

Three questions, kept apart because they cost the user different things:

* Of the points a bank refused for, how many did the program find? A miss costs the most.
* Of the discrepancies the program reported, how many did a bank or an expert confirm?
* Of the values printed on the documents, how many were read correctly?
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from math import sqrt
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from . import __version__
from .casefile import BankAnswer, CaseError, examine_case, find_cases, open_case
from .extraction import ExtractionError, Extractor
from .fields import FIELD_BY_NAME
from .ingest import IngestError
from .models import DocumentData, Finding, Outcome, Status
from .parsing import values
from .parsing.swift import CreditParseError
from .textmatch import normalize, same_reference

SMALL = 30
"""Below this many real cases the figures say little, and the report says so."""

Verdict = Literal["found", "flagged", "missed", "unmapped"]


class Rate(BaseModel):
    hits: int
    of: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def share(self) -> float | None:
        return self.hits / self.of if self.of else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def interval(self) -> tuple[float, float] | None:
        """95% Wilson interval. With few cases it is wide, which is the point of printing it."""
        if not self.of:
            return None
        z, n, p = 1.96, self.of, self.hits / self.of
        mid, spread = p + z * z / (2 * n), z * sqrt(p * (1 - p) / n + z * z / (4 * n * n))
        return max(0.0, (mid - spread) / (1 + z * z / n)), min(1.0, (mid + spread) / (1 + z * z / n))

    def __str__(self) -> str:
        if self.share is None or self.interval is None:
            return "nothing to measure"
        low, high = self.interval
        return f"{self.hits} of {self.of} ({self.share:.0%}, likely between {low:.0%} and {high:.0%})"


class ScoredReason(BaseModel):
    text: str
    rules: list[str]
    verdict: Verdict


class WrongValue(BaseModel):
    file: str
    field: str
    truth: str
    read: str | None


class CaseScore(BaseModel):
    name: str
    title: str = ""
    source: Literal["real", "invented"] = "invented"
    error: str | None = None
    bank: Literal["accepted", "refused"] | None = None
    outcome: Outcome | None = None
    reasons: list[ScoredReason] = Field(default_factory=list)
    reported: int = 0
    unconfirmed: list[str] = Field(default_factory=list, description="Discrepancies nobody has confirmed")
    to_check: int = 0
    values_right: int = 0
    values_wrong: list[WrongValue] = Field(default_factory=list)


def score_answer(findings: list[Finding], answer: BankAnswer) -> tuple[list[ScoredReason], list[str]]:
    """Compare findings with a bank's answer: how each reason fared, and what nobody confirmed."""
    bad = {f.rule_id for f in findings if f.status is Status.DISCREPANCY}
    hinted = {f.rule_id for f in findings if f.status in (Status.REVIEW, Status.WARNING)}
    scored = []
    for r in answer.reasons:
        want = set(r.rules)
        verdict: Verdict = (
            "unmapped" if not want else "found" if want & bad else "flagged" if want & hinted else "missed"
        )
        scored.append(ScoredReason(text=r.text, rules=r.rules, verdict=verdict))
    confirmed = {x for r in answer.reasons for x in r.rules} | set(answer.also_true)
    return scored, [
        f"{f.rule_id} {f.message}" for f in findings if f.status is Status.DISCREPANCY and f.rule_id not in confirmed
    ]


def same_value(name: str, truth: str, read: str | None) -> bool:
    """Do both say the same thing? "25-Apr-26" and "2026-04-25" do."""
    if not truth.strip() or not (read or "").strip():
        return not truth.strip() and not (read or "").strip()
    assert read is not None
    kind = FIELD_BY_NAME[name].kind if name in FIELD_BY_NAME else "text"
    if kind == "date":
        a, b = values.parse_date(truth), values.parse_date(read)
        return bool(a and b and a.value == b.value)
    if kind == "money":
        return values.parse_money(truth) == values.parse_money(read) is not None
    if kind == "quantity":
        return values.parse_quantity(truth) == values.parse_quantity(read) is not None
    if kind == "bool":
        return values.parse_bool(truth) is values.parse_bool(read)
    if name in ("number", "lc_number", "invoice_number", "containers"):
        return same_reference(truth, read)
    return normalize(truth) == normalize(read)


def _score_reading(docs: list[DocumentData], truths: list[dict[str, str]]) -> tuple[int, list[WrongValue]]:
    right, wrong = 0, []
    for doc, truth in zip(docs, truths, strict=True):
        for name, value in truth.items():
            if same_value(name, value, doc.get(name)):
                right += 1
            else:
                wrong.append(WrongValue(file=doc.name, field=name, truth=value, read=doc.get(name)))
    return right, wrong


def score_case(folder: Path, extractor: Extractor) -> CaseScore:
    out = CaseScore(name=folder.name)
    try:
        case = open_case(folder)
        out.title, out.source = case.title, case.source
        unknown = {n for d in case.documents for n in d.truth if n not in FIELD_BY_NAME}
        if unknown:
            raise CaseError(f"{folder.name}/case.json has true values for unknown fields: {', '.join(sorted(unknown))}")
        exam, docs = examine_case(folder, case, extractor)
    except (CaseError, IngestError, ExtractionError, CreditParseError, OSError, KeyError, ValueError) as e:
        out.error = str(e) or type(e).__name__
        return out
    out.outcome = exam.outcome
    out.reported, out.to_check = exam.count(Status.DISCREPANCY), exam.count(Status.REVIEW)
    out.values_right, out.values_wrong = _score_reading(docs, [d.truth for d in case.documents])
    if case.bank:
        out.bank = case.bank.outcome
        out.reasons, out.unconfirmed = score_answer(exam.findings, case.bank)
    return out


class Report(BaseModel):
    engine_version: str = __version__
    reader: str
    cases: list[CaseScore]

    @property
    def judged(self) -> list[CaseScore]:
        return [c for c in self.cases if c.bank and not c.error]

    def _reasons(self, *verdicts: str) -> int:
        return sum(r.verdict in verdicts for c in self.judged for r in c.reasons)

    @property
    def reasons_total(self) -> int:
        return self._reasons("found", "flagged", "missed")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def reasons_found(self) -> Rate:
        return Rate(hits=self._reasons("found"), of=self.reasons_total)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def reasons_noticed(self) -> Rate:
        """Found outright, or at least put in front of a person."""
        return Rate(hits=self._reasons("found", "flagged"), of=self.reasons_total)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def reports_confirmed(self) -> Rate:
        reported = sum(c.reported for c in self.judged)
        return Rate(hits=reported - sum(len(c.unconfirmed) for c in self.judged), of=reported)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def refused_but_clean(self) -> Rate:
        """The worst mistake: the program said all was well and the bank refused."""
        refused = [c for c in self.judged if c.bank == "refused"]
        return Rate(hits=sum(c.outcome is Outcome.CLEAN for c in refused), of=len(refused))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def accepted_but_discrepant(self) -> Rate:
        accepted = [c for c in self.judged if c.bank == "accepted"]
        return Rate(hits=sum(c.outcome is Outcome.DISCREPANT for c in accepted), of=len(accepted))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def values_read(self) -> Rate:
        right = sum(c.values_right for c in self.cases)
        return Rate(hits=right, of=right + sum(len(c.values_wrong) for c in self.cases))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def unmapped(self) -> list[str]:
        return [f"{c.name}: {r.text}" for c in self.judged for r in c.reasons if r.verdict == "unmapped"]

    @property
    def errors(self) -> list[CaseScore]:
        return [c for c in self.cases if c.error]

    @property
    def by_rule(self) -> list[tuple[str, Counter[str]]]:
        """Per rule: how its reasons fared and how often its reports went unconfirmed."""
        rows: dict[str, Counter[str]] = {}
        for c in self.judged:
            for r in c.reasons:
                if r.rules:
                    rows.setdefault(r.rules[0], Counter())[r.verdict] += 1
            for u in c.unconfirmed:
                rows.setdefault(u.split()[0], Counter())["unconfirmed"] += 1
        return sorted(rows.items(), key=lambda kv: (-kv[1]["missed"], -kv[1]["unconfirmed"], kv[0]))

    @property
    def cautions(self) -> list[str]:
        out = []
        real = sum(c.source == "real" for c in self.judged)
        if invented := len(self.judged) - real:
            out.append(
                f"{invented} of {len(self.judged)} cases are invented. They show that the program works as designed, not how accurate it is."
            )
        if real < SMALL:
            out.append(f"There are {real} real cases. With fewer than {SMALL}, do not quote these figures to anyone.")
        if self.unmapped:
            out.append(f"{len(self.unmapped)} of the banks' reasons name no rule and were left out of the figures.")
        if self.errors:
            out.append(f"{len(self.errors)} cases could not be read and were left out of the figures.")
        return out


def measure(folders: list[Path], extractor: Extractor, jobs: int = 4, progress: Callable[[str], None] = lambda _: None) -> Report:  # fmt: skip
    cases = [c for f in folders for c in find_cases(f)]
    if not cases:
        raise CaseError("No case.json was found. Each case is a folder that holds one.")

    def one(folder: Path) -> CaseScore:
        progress(folder.name)
        return score_case(folder, extractor)

    # Reading with a model is mostly waiting, so cases run side by side. Offline it is quick either way.
    with ThreadPoolExecutor(max(1, jobs if extractor.uses_model else 1)) as pool:
        scores = list(pool.map(one, cases))
    return Report(reader="Claude" if extractor.uses_model else "offline", cases=scores)


_RANK = {"found": 0, "flagged": 1, "missed": 2, "unmapped": 3}


def got_worse(before: Report, after: Report) -> list[str]:
    """What the earlier run got right and this one does not."""
    old = {c.name: c for c in before.cases}
    out = []
    for c in after.cases:
        was = old.get(c.name)
        if was is None or was.error:
            continue
        if c.error:
            out.append(f"{c.name}: can no longer be read ({c.error})")
            continue
        verdicts = {r.text: r.verdict for r in was.reasons}
        for r in c.reasons:
            if r.text in verdicts and _RANK[r.verdict] > _RANK[verdicts[r.text]]:
                out.append(f"{c.name}: '{r.text}' was {verdicts[r.text]}, now {r.verdict}")
        # Messages carry figures, so new false alarms are compared by rule.
        fresh = Counter(u.split()[0] for u in c.unconfirmed) - Counter(u.split()[0] for u in was.unconfirmed)
        out += [f"{c.name}: new unconfirmed discrepancy from {rule}" for rule in fresh.elements()]
        known = {(w.file, w.field) for w in was.values_wrong}
        out += [
            f"{c.name}: {w.field} of {w.file} is now read wrongly"
            for w in c.values_wrong
            if (w.file, w.field) not in known
        ]
    missing = old.keys() - {c.name for c in after.cases}
    return out + [f"{n}: missing from this run" for n in sorted(missing)]


def as_text(r: Report) -> str:
    out = [
        f"{len(r.cases)} cases, {len(r.judged)} with a known answer from the bank. Reader: {r.reader}.",
        "",
        f"Bank's reasons found:            {r.reasons_found}",
        f"  found or shown to a person:    {r.reasons_noticed}",
        f"Reported points confirmed:       {r.reports_confirmed}",
        f"Refused, but called clean:       {r.refused_but_clean}",
        f"Accepted, but called discrepant: {r.accepted_but_discrepant}",
        f"Values read correctly:           {r.values_read}",
    ]
    for heading, lines in (
        ("Missed", [f"{c.name}: {x.text} ({', '.join(x.rules)})" for c in r.judged for x in c.reasons if x.verdict == "missed"]),
        ("Reported, but not confirmed", [f"{c.name}: {u}" for c in r.judged for u in c.unconfirmed]),
        ("Read wrongly", [f"{c.name}/{w.file}, {w.field}: read {w.read!r}, printed {w.truth!r}" for c in r.cases for w in c.values_wrong]),
        ("Reasons that name no rule", r.unmapped),
        ("Could not be read", [f"{c.name}: {c.error}" for c in r.errors]),
        ("Before you use these figures", r.cautions),
    ):  # fmt: skip
        if lines:
            out += ["", heading, *(f"  {ln}" for ln in lines)]
    return "\n".join(out) + "\n"
