"""Reading MT700/701 credits and applying MT707 amendments.

Accepts a raw FIN message (``:46A:``), and the bank printouts most exporters actually receive
(``F46A: Documents Required`` or ``46A  Documents Required`` followed by the content).
"""

from __future__ import annotations

import re
from datetime import date as date_t
from decimal import Decimal

from ..models import Credit
from .requirements import parse_conditions, parse_requirements
from .values import find_currency, parse_date, parse_number, parse_swift_amount, parse_swift_date

TAG_NAMES = {
    "27": "Sequence of total",
    "40A": "Form of documentary credit",
    "20": "Documentary credit number",
    "21": "Receiver's reference",
    "23": "Reference to pre-advice",
    "31C": "Date of issue",
    "40E": "Applicable rules",
    "31D": "Date and place of expiry",
    "51A": "Applicant bank",
    "51D": "Applicant bank",
    "52A": "Issuing bank",
    "52D": "Issuing bank",
    "50": "Applicant",
    "59": "Beneficiary",
    "32B": "Currency code, amount",
    "39A": "Percentage credit amount tolerance",
    "39B": "Maximum credit amount",
    "39C": "Additional amounts covered",
    "41A": "Available with ... by ...",
    "41D": "Available with ... by ...",
    "42C": "Drafts at",
    "42A": "Drawee",
    "42D": "Drawee",
    "42M": "Mixed payment details",
    "42P": "Negotiation/deferred payment details",
    "43P": "Partial shipments",
    "43T": "Transhipment",
    "44A": "Place of taking in charge/dispatch from/place of receipt",
    "44E": "Port of loading/airport of departure",
    "44F": "Port of discharge/airport of destination",
    "44B": "Place of final destination/for transportation to/place of delivery",
    "44C": "Latest date of shipment",
    "44D": "Shipment period",
    "45A": "Description of goods and/or services",
    "46A": "Documents required",
    "47A": "Additional conditions",
    "49G": "Special payment conditions for beneficiary",
    "49H": "Special payment conditions for bank only",
    "71D": "Charges",
    "71B": "Charges",
    "48": "Period for presentation in days",
    "49": "Confirmation instructions",
    "58A": "Requested confirmation party",
    "58D": "Requested confirmation party",
    "53A": "Reimbursing bank",
    "53D": "Reimbursing bank",
    "78": "Instructions to the paying/accepting/negotiating bank",
    "57A": "Advise through bank",
    "57D": "Advise through bank",
    "72Z": "Sender to receiver information",
    "72": "Sender to receiver information",
    # MT707
    "26E": "Number of amendment",
    "30": "Date of amendment",
    "22A": "Purpose of message",
    "23S": "Cancellation request",
    "50B": "Non-bank issuer of the credit",
    "31E": "New date of expiry",
    "33B": "Decrease of documentary credit amount",
    "34B": "New documentary credit amount after amendment",
    "79": "Narrative",
    "45B": "Description of goods and/or services",
    "46B": "Documents required",
    "47B": "Additional conditions",
}  # fmt: skip

# Fields a person can edit on the review screen, in message order.
CREDIT_TAGS = [
    "40A", "20", "31C", "40E", "31D", "52A", "52D", "51A", "51D", "50", "59", "32B", "39A", "39C", "41A", "41D",
    "42C", "42A", "42D", "42M", "42P", "43P", "43T", "44A", "44E", "44F", "44B", "44C", "44D", "45A", "46A", "47A",
    "49G", "71D", "48", "49", "53A", "53D", "78", "57A", "57D", "72Z",
]  # fmt: skip
_CONTINUED = {"45B": "45A", "46B": "46A", "47B": "47A"}
_MAX_TAG = "|".join(sorted((re.escape(t) for t in TAG_NAMES), key=len, reverse=True))
# In a SWIFT message every line that opens with a tag is a field, also one this program does not know.
_COLON_TAG = re.compile(r"^\s*:(\d{2}[A-Z]?):", re.I)
_PRINT_TAG = re.compile(rf"^\s*(?:F|FIELD\s+)?({_MAX_TAG})\s*(?::|\s[-/]\s|\s{{2,}}|\s(?=[A-Z][a-z]))\s*(.*)$", re.I)


class CreditParseError(ValueError):
    pass


def looks_like_credit(text: str) -> bool:
    tags = parse_tags(text)
    return len({"20", "31D", "32B", "46A", "59", "50"} & tags.keys()) >= 3


def looks_like_amendment(text: str) -> bool:
    tags = parse_tags(text)
    return (
        "26E" in tags
        or bool({"45B", "46B", "47B", "33B"} & tags.keys())
        or bool(re.search(r"\{2:[IO]707|\bMT\s?707\b", text))
    )


def _strip_label(tag: str, rest: str) -> str:
    """Remove the printed field name, whatever punctuation the bank's printout uses."""
    words = [w for w in re.split(r"[^A-Za-z]+", TAG_NAMES[tag]) if w]
    pattern = r"[^A-Za-z0-9]*".join(re.escape(w) for w in words)
    if m := re.match(rf"^\W*{pattern}[^A-Za-z0-9+]*", rest, re.I):
        return rest[m.end() :]
    # "Documentary Credit Number" is printed a dozen ways. A colon after a wordy label settles it.
    if m := re.match(r"^[A-Za-z][A-Za-z ,/.'()&-]{3,70}:\s*", rest):
        label_words = {w.lower() for w in re.findall(r"[A-Za-z]{3,}", m.group())}
        if label_words & {w.lower() for w in words if len(w) > 2}:
            return rest[m.end() :]
    return rest


def parse_tags(text: str) -> dict[str, str]:
    """Split a message into ``{tag: content}``. MT701 continuation fields are joined to the MT700 ones."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if m := re.search(r"\{4:(.*?)(?:\n-\}|\Z)", text, re.S):
        if ":" in m[1]:
            text = m[1]
    lines = text.split("\n")
    fin = sum(bool(_COLON_TAG.match(ln)) for ln in lines) >= 2
    tags: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if current is None:
            return
        body = "\n".join(buf).strip("\n").rstrip()
        body = re.sub(r"\n-\s*$", "", body).strip()
        if current in tags and body:
            tags[current] = f"{tags[current]}\n{body}"
        elif current not in tags:
            tags[current] = body

    for line in lines:
        m = _COLON_TAG.match(line) if fin else _PRINT_TAG.match(line)
        if m and not fin and m[1].isdigit() and _strip_label(m[1], m[2]) == m[2] and ":" not in line[: m.start(2)]:
            m = None  # a line of goods text that merely starts with "20  "
        if m:
            flush()
            current = m[1].upper()
            rest = line[m.end() :] if fin else _strip_label(current, m[2])
            buf = [rest.strip()] if rest.strip() else []
        elif current is not None:
            buf.append(line.rstrip() if fin else line.strip())
    flush()
    return tags


def _party(body: str) -> str:
    lines = [ln.strip() for ln in body.split("\n") if ln.strip()]
    if lines and re.match(r"^/[^/]", lines[0]):  # account number line
        lines = lines[1:]
    return "\n".join(lines)


def _shipments(body: str | None) -> str:
    t = re.sub(r"[^A-Z]", " ", (body or "").upper())
    if not t.strip():
        return "unstated"
    if re.search(r"\bNOT\b|PROHIBIT|FORBID|NOT PERMITTED", t):
        return "not_allowed"
    if "CONDITIONAL" in t:
        return "conditional"
    return "allowed" if re.search(r"ALLOW|PERMIT", t) else "unstated"


def _money(body: str) -> tuple[str, Decimal | None, bool]:
    about = bool(re.search(r"\b(ABOUT|APPROX\w*)\b", body, re.I))
    first = next((ln.strip() for ln in body.split("\n") if ln.strip()), "")
    if m := re.match(r"^([A-Z]{3})\s*([\d.,\s]+)$", first):
        raw = m[2].strip()
        swift = re.fullmatch(r"\d+,\d{0,2}", raw)
        return m[1], (parse_swift_amount(raw) if swift else parse_number(raw)), about
    m = re.search(r"\d[\d.,]*", body)
    return find_currency(body) or "", parse_number(m.group()) if m else None, about


def build_credit(tags: dict[str, str]) -> Credit:
    warnings: list[str] = []

    def want(tag: str) -> str:
        body = tags.get(tag, "")
        if not body:
            warnings.append(f"Field {tag} ({TAG_NAMES[tag]}) was not found in the credit.")
        return body

    currency, amount, about = _money(want("32B"))
    if amount is None and tags.get("32B"):
        warnings.append(f"Could not read an amount from field 32B: {tags['32B']!r}")

    expiry_raw = want("31D")
    expiry = parse_swift_date(expiry_raw)
    if expiry is None and (d := parse_date(expiry_raw)):
        expiry = d.value
    place = re.sub(
        r"^\s*(\d{6,8}|\d{4}-\d\d-\d\d|\d{1,2}[ -/][A-Z]{3,9}[ -/]\d{2,4})\s*(PLACE\s*:?)?", "", expiry_raw, flags=re.I
    )
    if expiry_raw and expiry is None:
        warnings.append(f"Could not read an expiry date from field 31D: {expiry_raw!r}")

    def tag_date(tag: str) -> date_t | None:
        body = tags.get(tag, "")
        found = parse_swift_date(body)
        if found is None and (p := parse_date(body)):
            found = p.value
        if body and found is None:
            warnings.append(f"Could not read a date from field {tag}: {body!r}")
        return found

    plus = minus = None
    if m := re.search(r"(\d{1,2})\s*/\s*(\d{1,2})", tags.get("39A", "")):
        plus, minus = Decimal(m[1]), Decimal(m[2])

    available = tags.get("41A") or tags.get("41D") or ""
    by = re.search(r"\bBY\s+(.+)$", available, re.S)

    days: int | None = None
    ptext = tags.get("48", "")
    if m := re.match(r"\s*(\d{1,3})", ptext) or re.search(r"\b(\d{1,3})\s+(?:CALENDAR\s+)?DAYS\b", ptext, re.I):
        days = int(m[1])

    return Credit(
        tags=tags,
        number=want("20").split("\n")[0].strip(),
        form=tags.get("40A", "").strip(),
        rules=tags.get("40E", "").strip(),
        issue_date=tag_date("31C"),
        expiry_date=expiry,
        expiry_place=" ".join(place.split()),
        issuing_bank=_party(tags.get("52A") or tags.get("52D") or ""),
        applicant=_party(want("50")),
        beneficiary=_party(want("59")),
        currency=currency,
        amount=amount,
        amount_about=about,
        tolerance_plus=plus,
        tolerance_minus=minus,
        available_with=" ".join(available[: by.start()].split()) if by else " ".join(available.split()),
        available_by=" ".join(by[1].split()) if by else "",
        draft_tenor=" ".join(tags.get("42C", "").split()),
        drawee=_party(tags.get("42A") or tags.get("42D") or ""),
        partial_shipment=_shipments(tags.get("43P")),  # type: ignore[arg-type]
        transhipment=_shipments(tags.get("43T")),  # type: ignore[arg-type]
        place_of_receipt=" ".join(tags.get("44A", "").split()),
        port_of_loading=" ".join(tags.get("44E", "").split()),
        port_of_discharge=" ".join(tags.get("44F", "").split()),
        final_destination=" ".join(tags.get("44B", "").split()),
        latest_shipment=tag_date("44C"),
        shipment_period=" ".join(tags.get("44D", "").split()),
        goods=want("45A").strip(),
        requirements=parse_requirements(want("46A")),
        conditions=parse_conditions(tags.get("47A", "")),
        presentation_days=days,
        presentation_text=" ".join(ptext.split()),
        warnings=warnings,
    )


def parse_credit(text: str) -> Credit:
    tags = parse_tags(text)
    if not {"20", "32B", "46A"} & tags.keys():
        raise CreditParseError("This does not look like an MT700. No field 20, 32B or 46A was found.")
    return build_credit(tags)


# --- amendments --------------------------------------------------------------------------------------


def _amend_text(original: str, change: str, tag: str, notes: list[str]) -> str:
    """Apply /REPALL/, /ADD/ and /DELETE/ blocks from fields 45B, 46B and 47B."""
    parts = re.split(r"/(REPALL|ADD|DELETE)/", change)
    if len(parts) == 1:
        notes.append(
            f"Field {tag} of the amendment has no /ADD/, /DELETE/ or /REPALL/ code. Its text was added; check it."
        )
        return f"{original}\n{change}".strip()
    result = original
    if parts[0].strip():
        notes.append(
            f"Field {tag} of the amendment has text before its first code that was not applied: {parts[0].strip()!r}"
        )
    for code, body in zip(parts[1::2], parts[2::2], strict=True):
        body = body.strip()
        if code == "REPALL":
            result = body
        elif code == "ADD":
            result = f"{result}\n{body}".strip()
        else:
            flexible = r"\s+".join(re.escape(w) for w in body.split())
            new, n = re.subn(flexible, "", result, count=1)
            if not body or n == 0:
                notes.append(f"Field {tag} deletes text that is not in the credit, so nothing was removed: {body!r}")
            else:
                result = re.sub(r"\n\s*\+?\s*(?=\n|$)", "", new).strip()
    return result


def apply_amendment(tags: dict[str, str], amendment: str) -> tuple[dict[str, str], list[str]]:
    """Return the amended fields and any notes a person should read."""
    change = parse_tags(amendment)
    out = dict(tags)
    notes: list[str] = []
    if not change:
        raise CreditParseError("No SWIFT fields were found in the amendment.")
    number = (change.get("20") or change.get("21") or "").strip()
    if number and tags.get("20") and re.sub(r"\W", "", number) != re.sub(r"\W", "", tags["20"]):
        notes.append(f"The amendment quotes credit {number}, but the credit is {tags['20']}.")
    if "CANCEL" in change.get("23S", "").upper():
        notes.append("The amendment asks to cancel the credit.")

    for tag, sign in (("32B", 1), ("33B", -1)):
        if tag not in change:
            continue
        cur, delta, _ = _money(change[tag])
        base_cur, base, _ = _money(out.get("32B", ""))
        if delta is None or base is None or cur != base_cur:
            notes.append(f"The amount change in field {tag} could not be applied: {change[tag]!r}")
            continue
        out["32B"] = f"{base_cur}{f'{base + sign * delta:f}'.replace('.', ',')}"
        if "," not in out["32B"]:
            out["32B"] += ","
    if "34B" in change:
        cur, total, _ = _money(change["34B"])
        if total is None or _money(out.get("32B", ""))[:2] != (cur, total):
            notes.append(
                f"Field 34B gives a new credit amount of {change['34B']!r}, which is not what the other fields add up to."
            )
    if "31E" in change:
        # The older layout sends the date alone, so the place stays as it was.
        out["31D"] = change["31E"].strip()[:6] + build_credit(out).expiry_place
    if change.get("79", "").strip():
        notes.append(f"Field 79 holds free text that was not applied: {change['79'].strip()!r}")
    for tag, target in _CONTINUED.items():
        if tag in change:
            out[target] = _amend_text(out.get(target, ""), change[tag], tag, notes)
    skip = {
        "20",
        "21",
        "23",
        "26E",
        "27",
        "30",
        "31C",
        "22A",
        "23S",
        "32B",
        "33B",
        "50B",
        "52A",
        "52D",
        "72Z",
        "72",
        "31E",
        "34B",
        "79",
        *_CONTINUED,
    }
    for tag, body in change.items():
        if tag in skip or not body:
            continue
        if tag not in TAG_NAMES:
            notes.append(f"Field {tag} is not known and was not applied: {body!r}")
            continue
        if tag[:2] in ("41", "42") and tag[-1] in "AD" and tag != "42C":
            for other in "AD":
                out.pop(tag[:2] + other, None)
        if tag == "44C":
            out.pop("44D", None)
        elif tag == "44D":
            out.pop("44C", None)
        out[tag] = body
    return out, notes


def merge(tags: dict[str, str], amendments: list[str]) -> Credit:
    notes: list[str] = []
    labels: list[str] = []
    for i, text in enumerate(amendments, start=1):
        tags, extra = apply_amendment(tags, text)
        change = parse_tags(text)
        labels.append(
            f"Amendment {change.get('26E', str(i)).strip()}"
            + (f" dated {d}" if (d := parse_swift_date(change.get("30", ""))) else "")
        )
        notes += [f"{labels[-1]}: {n}" for n in extra]
    credit = build_credit(tags)
    credit.warnings += notes
    credit.amendments = labels
    return credit
