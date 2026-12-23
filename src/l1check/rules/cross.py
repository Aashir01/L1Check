"""Data that appears on several documents must not conflict: UCP 600 art. 14(d), (e) and (j)."""

from __future__ import annotations

import re
from itertools import combinations

from ..fields import TRANSPORT, DocType
from ..models import DocumentData
from ..parsing.values import to_kg
from ..textmatch import (
    Comparison,
    Match,
    compact,
    compare_party,
    find_country,
    find_words,
    fold,
    is_typo,
    same_reference,
    tokens,
)
from .base import Check, rule
from .invoice import _goods_words


def compare_vessel(a: str, b: str) -> Comparison:
    def words(t: str) -> list[str]:
        t = re.sub(r"\bM\s?[./]?\s?V\b\.?|\bS\.?S\.?\b(?=\s)|\bVESSEL\b", " ", fold(t))
        t = re.split(r"\bVOY(?:AGE)?\b|\bV\.\s*", t)[0]
        ws = [w for w in tokens(t) if w not in ("NO", "&")]
        # Drop a trailing voyage number: "MAERSK SELETAR 245W"
        while len(ws) > 1 and re.search(r"\d", ws[-1]):
            ws.pop()
        return ws

    x, y = words(a), words(b)
    if not x or not y:
        return Comparison(Match.DIFFERENT)
    if len(x) != len(y):
        short, long = sorted((x, y), key=len)
        return Comparison(Match.SAME if long[: len(short)] == short else Match.DIFFERENT)
    typos = [(p, q) for p, q in zip(x, y, strict=True) if p != q]
    if all(is_typo(p, q) for p, q in typos):
        return Comparison(Match.TYPO if typos else Match.SAME, typos=typos)
    return Comparison(Match.DIFFERENT)


def _holding(c: Check, field: str) -> list[DocumentData]:
    return [d for d in c.case.relevant if d.get(field)]


def _weights(c: Check, field: str, label: str) -> None:
    docs = [(d, kg) for d in _holding(c, field) if (kg := to_kg(d.quantity_of(field))) is not None]
    if len(docs) < 2:
        return
    # Several bills or invoices each carry part of the total, so only one of each kind can be compared.
    kinds = [d.doc_type for d, _ in docs]
    if len(set(kinds)) != len(kinds):
        c.review(f"Several documents of one kind state a {label.lower()}. Check that they add up to the total on the others.", *(d for d, _ in docs),
                 found="; ".join(f"{d.label}: {d.get(field)}" for d, _ in docs))  # fmt: skip
        return
    if len({kg for _, kg in docs}) == 1:
        c.ok(f"{label} is the same on {len(docs)} documents.", *(d for d, _ in docs), found=docs[0][0].get(field))
    else:
        c.bad(
            f"{label} differs between documents.",
            *(d for d, _ in docs),
            found="; ".join(f"{d.label}: {d.get(field)}" for d, _ in docs),
            fix="Correct whichever document is wrong.",
        )


@rule("XD-01", "Weights agree", "UCP 600 art. 14(d)", about="Gross and net weight must not conflict between documents.")
def weights(c: Check) -> None:
    _weights(c, "gross_weight", "Gross weight")
    _weights(c, "net_weight", "Net weight")
    for d in c.case.relevant:
        g, n = to_kg(d.quantity_of("gross_weight")), to_kg(d.quantity_of("net_weight"))
        if g is not None and n is not None and n > g:
            c.bad(
                "Net weight is higher than gross weight.",
                d,
                found=f"net {d.get('net_weight')}, gross {d.get('gross_weight')}",
            )


@rule(
    "XD-02",
    "Package count agrees",
    "UCP 600 art. 14(d)",
    about="The number of packages must not conflict between documents.",
)
def packages(c: Check) -> None:
    docs = [(d, q) for d in _holding(c, "packages") if (q := d.quantity_of("packages"))]
    if len(docs) < 2:
        return
    shown = "; ".join(f"{d.label}: {d.get('packages')}" for d, _ in docs)
    kinds = [d.doc_type for d, _ in docs]
    units = {q.unit for _, q in docs} - {None, "PACKAGES"}
    if len(set(kinds)) != len(kinds) or len(units) > 1:
        c.review(
            "The documents count packages in different ways. Check that the figures fit together.",
            *(d for d, _ in docs),
            found=shown,
        )
    elif len({q.amount for _, q in docs}) == 1:
        c.ok(
            f"The package count is the same on {len(docs)} documents.",
            *(d for d, _ in docs),
            found=docs[0][0].get("packages"),
        )
    else:
        c.bad(
            "The number of packages differs between documents.",
            *(d for d, _ in docs),
            found=shown,
            fix="Correct whichever document is wrong.",
        )


@rule(
    "XD-03",
    "Vessel agrees",
    "UCP 600 art. 14(d)",
    about="Every document that names a vessel must name the one on the transport document.",
)
def vessel(c: Check) -> None:
    base = [d for d in c.case.transport if d.get("vessel")]
    if not base:
        return
    for d in _holding(c, "vessel"):
        if d in base:
            continue
        results = [compare_vessel(b.get("vessel") or "", d.get("vessel") or "").match for b in base]
        if Match.SAME in results:
            c.ok("Names the same vessel as the transport document.", d, found=d.get("vessel"))
        elif Match.TYPO in results:
            c.warn(
                "The vessel's name is spelled differently.",
                base[0],
                d,
                expected=base[0].get("vessel"),
                found=d.get("vessel"),
                cites=["ISBP 745 A23"],
            )
        else:
            c.bad(
                "Names a different vessel from the transport document.",
                base[0],
                d,
                expected=base[0].get("vessel"),
                found=d.get("vessel"),
                fix="Correct whichever document is wrong.",
            )


_CONTAINER = re.compile(r"\b([A-Z]{3}[UJZ])[\s-]?(\d{6})[\s-]?(\d)\b")


def container_check_digit(prefix: str, serial: str) -> int:
    """ISO 6346. Letters skip the multiples of 11."""
    letters = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", [n for n in range(10, 39) if n % 11], strict=True))
    total = sum((letters[ch] if ch.isalpha() else int(ch)) * 2**i for i, ch in enumerate(prefix + serial))
    return total % 11 % 10


@rule("XD-04", "Container numbers agree", "UCP 600 art. 14(d)", "ISO 6346",
      about="Container numbers must match across documents. The check digit catches typing errors.")  # fmt: skip
def containers(c: Check) -> None:
    found: list[tuple[DocumentData, set[str]]] = []
    for d in _holding(c, "containers"):
        hits = _CONTAINER.findall(fold(d.get("containers") or ""))
        if not hits:
            continue
        found.append((d, {p + s + k for p, s, k in hits}))
        for p, s, k in hits:
            if container_check_digit(p, s) != int(k):
                c.warn(
                    f"{p}{s}{k} is not a valid container number, so one character is probably wrong.",
                    d,
                    found=f"{p}{s}{k}",
                    cites=["ISO 6346"],
                )
    if len(found) < 2:
        return
    if all(s == found[0][1] for _, s in found):
        c.ok(
            f"The container numbers are the same on {len(found)} documents.",
            *(d for d, _ in found),
            found=", ".join(sorted(found[0][1])),
        )
    else:
        shown = "; ".join(f"{d.label}: {', '.join(sorted(s))}" for d, s in found)
        c.bad(
            "Container numbers differ between documents.",
            *(d for d, _ in found),
            found=shown,
            fix="Correct whichever document is wrong.",
        )


@rule(
    "XD-05",
    "Invoice number quoted correctly",
    "UCP 600 art. 14(d)",
    about="Documents that refer to the invoice must quote its number.",
)
def invoice_number(c: Check) -> None:
    numbers = [n for i in c.case.invoices if (n := i.get("number"))]
    if not numbers:
        return
    for d in _holding(c, "invoice_number"):
        quoted = d.get("invoice_number") or ""
        if any(same_reference(quoted, n) or compact(n) in compact(quoted) for n in numbers):
            c.ok("Quotes the right invoice number.", d, found=quoted)
        else:
            c.bad(
                "Quotes a different invoice number.",
                d,
                expected=", ".join(numbers),
                found=quoted,
                fix="Correct the invoice number.",
            )


@rule("XD-06", "Goods on the other documents", "UCP 600 art. 14(e)",
      about="Other documents may describe the goods in general terms, as long as nothing conflicts with the credit.")  # fmt: skip
def goods(c: Check) -> None:
    if not c.credit.goods:
        return
    reference = f"{c.credit.goods}\n" + "\n".join(i.get("goods_description") or "" for i in c.case.invoices)
    for d in c.case.relevant:
        if d.doc_type in (DocType.INVOICE, DocType.DRAFT):
            continue
        text = d.get("goods_description")
        if not text:
            continue
        words = [w for w in tokens(_goods_words(text)) if not re.search(r"\d", w) and len(w) > 2]
        shared = [w for w in words if find_words(w, reference).match is not Match.DIFFERENT]
        if words and not shared:
            c.bad(
                "The goods on this document have nothing in common with the description in the credit.",
                d,
                expected=c.credit.goods,
                found=text,
            )
        elif words:
            c.ok("The goods are described in terms that fit the credit.", d, found=text)


@rule("XD-07", "Country of the parties", "UCP 600 art. 14(j)",
      about="Addresses may differ from the credit, but the country must be the same.")  # fmt: skip
def countries(c: Check) -> None:
    for role, party, fields in (
        ("beneficiary", c.credit.beneficiary, ("issuer", "shipper", "drawer")),
        ("applicant", c.credit.applicant, ("buyer", "consignee", "notify_party")),
    ):
        home = find_country(party)
        if not home:
            continue
        checked = []
        for d in c.case.relevant:
            for f in fields:
                text = d.get(f)
                if not text or compare_party(party, text).match is Match.DIFFERENT:
                    continue
                there = find_country(text)
                if there and there != home:
                    c.bad(
                        f"The {role}'s address is in another country than in the credit.",
                        d,
                        expected=home.title(),
                        found=there.title(),
                        fix="Use an address in the country the credit states.",
                    )
                elif there:
                    checked.append(d)
        if checked:
            c.ok(f"The {role}'s country matches the credit.", *{id(d): d for d in checked}.values(), found=home.title())


@rule("XD-08", "Origin of the goods", "UCP 600 art. 14(d)", "ISBP 745 L",
      about="The origin certified must not conflict with the credit or the invoice.")  # fmt: skip
def origin(c: Check) -> None:
    stated = re.search(r"\b(?:ORIGIN\s*:?\s*|MADE\s+IN\s+)([A-Z .]+)|\b([A-Z .]+?)\s+ORIGIN\b", fold(c.credit.goods))
    want = find_country(stated.group()) if stated else None
    want = want or next((w for i in c.case.invoices if (w := find_country(i.get("origin") or ""))), None)
    for d in c.case.of(DocType.ORIGIN):
        got = find_country(d.get("origin") or "")
        if not got:
            c.unread("The country of origin", d)
        elif want and got != want:
            c.bad("The certificate gives another country of origin.", d, expected=want.title(), found=got.title())
        else:
            c.ok(
                "The country of origin fits the other documents." if want else "A country of origin is stated.",
                d,
                found=got.title(),
            )


@rule(
    "XD-09",
    "Shipping marks",
    "UCP 600 art. 14(d)",
    about="Marks need not be identical in layout, but must not conflict.",
)
def marks(c: Check) -> None:
    docs = [
        d
        for d in _holding(c, "marks")
        if fold(d.get("marks") or "").strip(" .")
        not in ("N/M", "NM", "NO MARKS", "NIL", "NONE", "AS PER INVOICE", "AS ADDRESSED")
    ]
    if len(docs) < 2:
        return
    conflicts = []
    for a, b in combinations(docs, 2):
        x, y = compact(a.get("marks") or ""), compact(b.get("marks") or "")
        if (
            x not in y
            and y not in x
            and find_words(a.get("marks") or "", b.get("marks") or "").match is Match.DIFFERENT
            and find_words(b.get("marks") or "", a.get("marks") or "").match is Match.DIFFERENT
        ):
            conflicts.append((a, b))
    if conflicts:
        a, b = conflicts[0]
        c.review(
            "The shipping marks are not the same. Extra details such as weights are fine, different marks are not.",
            a,
            b,
            expected=a.get("marks"),
            found=b.get("marks"),
        )
    else:
        c.ok(f"The shipping marks on {len(docs)} documents fit together.", *docs, found=docs[0].get("marks"))


@rule(
    "XD-10",
    "Ports named on other documents",
    "UCP 600 art. 14(d)",
    about="An invoice or packing list that names ports must name the right ones.",
)
def ports(c: Check) -> None:
    from ..textmatch import compare_place, place_is_range

    for field, label in (("port_of_loading", "port of loading"), ("port_of_discharge", "port of discharge")):
        base = next((v for t in c.case.transport if (v := t.get(field))), None)
        if not base or place_is_range(base):
            continue
        for d in _holding(c, field):
            if d.doc_type in TRANSPORT or d.doc_type is DocType.INSURANCE:
                continue
            if compare_place(base, d.get(field) or "").match is Match.DIFFERENT:
                c.bad(f"The {label} differs from the transport document.", d, expected=base, found=d.get(field))
            else:
                c.ok(f"The {label} matches the transport document.", d, found=d.get(field))


@rule(
    "XD-11", "Inspection result", "ISBP 745 Q", about="A certificate that reports a failure does not serve its purpose."
)
def inspection(c: Check) -> None:
    for d in c.case.of(DocType.INSPECTION):
        text = fold(f"{d.get('result') or ''}\n{d.get('certified_text') or ''}")
        if m := re.search(
            r"[^\n]*\b(?:REJECT\w*|FAIL\w*|NOT\s+(?:IN\s+)?CONFORM\w*|DOES\s+NOT\s+(?:MEET|CONFORM|COMPLY)|NON-?CONFORM\w*|BELOW\s+SPECIFICATION)[^\n]*",
            text,
        ):
            c.bad("The certificate reports an adverse result.", d, found=m.group().strip())
        elif text.strip():
            c.ok("The result is not adverse.", d, found=d.get("result"))
        else:
            c.unread("The result", d, "Check that it states one and that it is satisfactory.")
