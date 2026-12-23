"""Turn text as printed on a trade document into dates, money, weights and counts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("JAN", "JANUARY"),
            ("FEB", "FEBRUARY"),
            ("MAR", "MARCH"),
            ("APR", "APRIL"),
            ("MAY",),
            ("JUN", "JUNE"),
            ("JUL", "JULY"),
            ("AUG", "AUGUST"),
            ("SEP", "SEPT", "SEPTEMBER"),
            ("OCT", "OCTOBER"),
            ("NOV", "NOVEMBER"),
            ("DEC", "DECEMBER"),
        ],
        start=1,
    )
    for m in names
}

CURRENCIES = frozenset(
    [
        "AED",
        "AFN",
        "ALL",
        "AMD",
        "AOA",
        "ARS",
        "AUD",
        "AZN",
        "BAM",
        "BBD",
        "BDT",
        "BGN",
        "BHD",
        "BIF",
        "BMD",
        "BND",
        "BOB",
        "BRL",
        "BSD",
        "BTN",
        "BWP",
        "BYN",
        "BZD",
        "CAD",
        "CDF",
        "CHF",
        "CLP",
        "CNH",
        "CNY",
        "COP",
        "CRC",
        "CUP",
        "CVE",
        "CZK",
        "DJF",
        "DKK",
        "DOP",
        "DZD",
        "EGP",
        "ERN",
        "ETB",
        "EUR",
        "FJD",
        "GBP",
        "GEL",
        "GHS",
        "GMD",
        "GNF",
        "GTQ",
        "GYD",
        "HKD",
        "HNL",
        "HTG",
        "HUF",
        "IDR",
        "ILS",
        "INR",
        "IQD",
        "IRR",
        "ISK",
        "JMD",
        "JOD",
        "JPY",
        "KES",
        "KGS",
        "KHR",
        "KMF",
        "KRW",
        "KWD",
        "KYD",
        "KZT",
        "LAK",
        "LBP",
        "LKR",
        "LRD",
        "LSL",
        "LYD",
        "MAD",
        "MDL",
        "MGA",
        "MKD",
        "MMK",
        "MNT",
        "MOP",
        "MRU",
        "MUR",
        "MVR",
        "MWK",
        "MXN",
        "MYR",
        "MZN",
        "NAD",
        "NGN",
        "NIO",
        "NOK",
        "NPR",
        "NZD",
        "OMR",
        "PAB",
        "PEN",
        "PGK",
        "PHP",
        "PKR",
        "PLN",
        "PYG",
        "QAR",
        "RON",
        "RSD",
        "RUB",
        "RWF",
        "SAR",
        "SBD",
        "SCR",
        "SDG",
        "SEK",
        "SGD",
        "SHP",
        "SLE",
        "SOS",
        "SRD",
        "SSP",
        "STN",
        "SYP",
        "SZL",
        "THB",
        "TJS",
        "TMT",
        "TND",
        "TOP",
        "TRY",
        "TTD",
        "TWD",
        "TZS",
        "UAH",
        "UGX",
        "USD",
        "UYU",
        "UZS",
        "VES",
        "VND",
        "VUV",
        "WST",
        "XAF",
        "XCD",
        "XOF",
        "XPF",
        "YER",
        "ZAR",
        "ZMW",
        "ZWG",
    ]
)


@dataclass(frozen=True)
class ParsedDate:
    value: date
    ambiguous: bool = False


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str | None = None

    def __str__(self) -> str:
        return f"{self.currency + ' ' if self.currency else ''}{self.amount:,.2f}"


@dataclass(frozen=True)
class Quantity:
    amount: Decimal
    unit: str | None = None

    def __str__(self) -> str:
        return f"{fmt_decimal(self.amount)}{' ' + self.unit if self.unit else ''}"


def fmt_decimal(d: Decimal) -> str:
    text = f"{d:,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _year(text: str) -> int:
    y = int(text)
    # SWIFT convention: two-digit years 80-99 belong to the 1900s.
    return y if len(text) == 4 else (1900 + y if y >= 80 else 2000 + y)


def _mk(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def parse_swift_date(text: str) -> date | None:
    """YYMMDD or YYYYMMDD at the start of the string."""
    m = re.match(r"\s*(\d{8}|\d{6})(?!\d)", text)
    if not m:
        return None
    s = m.group(1)
    return _mk(_year(s[:-4]), int(s[-4:-2]), int(s[-2:]))


def parse_date(text: str | None) -> ParsedDate | None:
    """First date found in ``text``. Numeric dates default to day first and say so when that is a guess."""
    if not text:
        return None
    t = text.upper()
    if m := re.search(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b", t):
        d = _mk(int(m[1]), int(m[2]), int(m[3]))
        return ParsedDate(d) if d else None
    if m := re.search(r"\b(\d{1,2})(?:ST|ND|RD|TH)?[\s\-/.,]*([A-Z]{3,9})[\s\-/.,']*(\d{4}|\d{2})\b", t):
        if m[2] in MONTHS:
            d = _mk(_year(m[3]), MONTHS[m[2]], int(m[1]))
            return ParsedDate(d) if d else None
    if m := re.search(r"\b([A-Z]{3,9})[\s.\-/]*(\d{1,2})(?:ST|ND|RD|TH)?[\s,.\-/]+(\d{4}|\d{2})\b", t):
        if m[1] in MONTHS:
            d = _mk(_year(m[3]), MONTHS[m[1]], int(m[2]))
            return ParsedDate(d) if d else None
    if m := re.search(r"\b(\d{1,2})([-/.])(\d{1,2})\2(\d{4}|\d{2})\b", t):
        a, b, y = int(m[1]), int(m[3]), _year(m[4])
        if a > 12:
            d = _mk(y, b, a)
            return ParsedDate(d) if d else None
        if b > 12:
            d = _mk(y, a, b)
            return ParsedDate(d) if d else None
        d = _mk(y, b, a)
        return ParsedDate(d, ambiguous=(a != b and m[2] != ".")) if d else None
    d = parse_swift_date(t)
    return ParsedDate(d) if d else None


_NUM = r"\d[\d,.' ]*\d|\d"


def parse_number(text: str) -> Decimal | None:
    """Read 1,250.50 / 1.250,50 / 1 250 / 1250."""
    s = re.sub(r"[ ']", "", text.strip()).rstrip(".,")
    if not re.fullmatch(r"\d[\d.,]*", s):
        return None
    comma, dot = s.rfind(","), s.rfind(".")
    if comma >= 0 and dot >= 0:
        s = s.replace(",", "") if dot > comma else s.replace(".", "").replace(",", ".")
    elif comma >= 0:
        # 125,000 or 1,250,000 are thousands; 125,5 and 125,50 are decimals.
        grouped = re.fullmatch(r"\d{1,3}(,\d{3})+", s) or re.fullmatch(r"\d{1,3}(,\d{2})*,\d{3}", s)
        s = s.replace(",", "") if grouped else s.replace(",", ".")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def parse_swift_amount(text: str) -> Decimal | None:
    """SWIFT amounts always use a decimal comma: 125000, or 125000,50."""
    s = text.strip().replace(" ", "")
    if not re.fullmatch(r"\d+(,\d*)?", s):
        return parse_number(text)
    return Decimal(s.replace(",", ".").rstrip(".") or "0")


def find_currency(text: str) -> str | None:
    t = text.upper()
    if m := re.search(r"US\s?\$|U\.S\.?\s?(\$|DOLLARS?)|US DOLLARS?", t):
        return "USD" if m else None
    for m in re.finditer(r"(?<![A-Z])([A-Z]{3})(?![A-Z])", t):
        # KGS is a currency code and, far more often here, a weight.
        if m[1] in CURRENCIES and m[1] != "KGS":
            return m[1]
    for sign, code in (("€", "EUR"), ("£", "GBP"), ("¥", "JPY")):
        if sign in t:
            return code
    return None


def parse_money(text: str | None) -> Money | None:
    if not text:
        return None
    m = re.search(_NUM, text)
    if not m or (n := parse_number(m.group())) is None:
        return None
    return Money(n, find_currency(text))


_UNIT_ALIASES = {
    "KG": "KG", "KGS": "KG", "KILO": "KG", "KILOS": "KG", "KILOGRAM": "KG", "KILOGRAMS": "KG", "KOS": "KG",
    "MT": "MT", "MTS": "MT", "TON": "MT", "TONS": "MT", "TONNE": "MT", "TONNES": "MT", "M/T": "MT",
    "MTON": "MT", "MTONS": "MT", "LB": "LB", "LBS": "LB", "POUND": "LB", "POUNDS": "LB",
    "G": "G", "GM": "G", "GMS": "G", "GRAMS": "G",
    "PC": "PCS", "PCS": "PCS", "PIECE": "PCS", "PIECES": "PCS", "UNIT": "UNITS", "UNITS": "UNITS",
    "SET": "SETS", "SETS": "SETS", "PAIR": "PAIRS", "PAIRS": "PAIRS", "PRS": "PAIRS",
    "CTN": "CARTONS", "CTNS": "CARTONS", "CARTON": "CARTONS", "CARTONS": "CARTONS",
    "BAG": "BAGS", "BAGS": "BAGS", "BALE": "BALES", "BALES": "BALES", "DRUM": "DRUMS", "DRUMS": "DRUMS",
    "PALLET": "PALLETS", "PALLETS": "PALLETS", "PLT": "PALLETS", "PLTS": "PALLETS", "BOX": "BOXES",
    "BOXES": "BOXES", "CASE": "CASES", "CASES": "CASES", "ROLL": "ROLLS", "ROLLS": "ROLLS",
    "PKG": "PACKAGES", "PKGS": "PACKAGES", "PACKAGE": "PACKAGES", "PACKAGES": "PACKAGES",
    "DOZ": "DOZEN", "DOZEN": "DOZEN", "DOZENS": "DOZEN", "BUNDLE": "BUNDLES", "BUNDLES": "BUNDLES",
    "M": "M", "MTR": "M", "MTRS": "M", "METER": "M", "METERS": "M", "METRES": "M", "YARD": "YARDS",
    "YARDS": "YARDS", "YDS": "YARDS", "SQM": "SQM", "CBM": "CBM", "LITER": "L", "LITERS": "L",
    "LITRES": "L", "LTR": "L", "LTRS": "L", "L": "L", "BBL": "BBL", "BBLS": "BBL", "BARRELS": "BBL",
}  # fmt: skip

# Units you count rather than weigh. UCP 600 art. 30(b) gives no 5% tolerance for these.
COUNTED_UNITS = frozenset(
    [
        "PCS",
        "UNITS",
        "SETS",
        "PAIRS",
        "CARTONS",
        "BAGS",
        "BALES",
        "DRUMS",
        "PALLETS",
        "BOXES",
        "CASES",
        "ROLLS",
        "PACKAGES",
        "DOZEN",
        "BUNDLES",
    ]
)
_TO_KG = {"KG": Decimal(1), "MT": Decimal(1000), "LB": Decimal("0.45359237"), "G": Decimal("0.001")}


def normal_unit(text: str) -> str | None:
    return _UNIT_ALIASES.get(text.upper().strip(". "))


def parse_quantity(text: str | None) -> Quantity | None:
    if not text:
        return None
    t = re.sub(r"\bM\.?\s?TONS?\b|\bMETRIC\s+TON(?:NE)?S?\b|\bM/T\b", "MT", text.upper())
    for m in re.finditer(rf"({_NUM})\s*\(?\s*([A-Z/]+)?", t):
        n = parse_number(m[1])
        if n is None:
            continue
        return Quantity(n, normal_unit(m[2]) if m[2] else None)
    return None


def to_kg(q: Quantity | None) -> Decimal | None:
    if q is None:
        return None
    if q.unit is None:
        return q.amount  # weights with no unit are taken as kilograms
    factor = _TO_KG.get(q.unit)
    return q.amount * factor if factor else None


_YES = {"yes", "y", "true", "1", "signed", "present"}
_NO = {"no", "n", "false", "0", "unsigned", "none", "absent", "not signed"}


def parse_bool(text: str | None) -> bool | None:
    if text is None:
        return None
    t = text.strip().lower().rstrip(".")
    return True if t in _YES else False if t in _NO else None


_SMALL = {
    w: i
    for i, w in enumerate(
        [
            "ZERO",
            "ONE",
            "TWO",
            "THREE",
            "FOUR",
            "FIVE",
            "SIX",
            "SEVEN",
            "EIGHT",
            "NINE",
            "TEN",
            "ELEVEN",
            "TWELVE",
            "THIRTEEN",
            "FOURTEEN",
            "FIFTEEN",
            "SIXTEEN",
            "SEVENTEEN",
            "EIGHTEEN",
            "NINETEEN",
        ]
    )
}
_TENS = {
    w: (i + 2) * 10
    for i, w in enumerate(["TWENTY", "THIRTY", "FORTY", "FIFTY", "SIXTY", "SEVENTY", "EIGHTY", "NINETY"])
}
_TENS["FOURTY"] = 40
_SCALES = {
    "THOUSAND": 10**3, "LAKH": 10**5, "LAKHS": 10**5, "LAC": 10**5, "MILLION": 10**6,
    "CRORE": 10**7, "BILLION": 10**9,
}  # fmt: skip


def words_to_int(words: list[str]) -> int | None:
    total = current = 0
    seen = False
    for w in words:
        if w in _SMALL:
            current += _SMALL[w]
        elif w in _TENS:
            current += _TENS[w]
        elif w in ("HUNDRED", "HUNDREDS"):
            current = (current or 1) * 100
        elif w in _SCALES or w.rstrip("S") in _SCALES:
            total += (current or 1) * _SCALES.get(w, _SCALES.get(w.rstrip("S"), 1))
            current = 0
        else:
            continue
        seen = True
    return total + current if seen else None


def parse_amount_words(text: str | None) -> Decimal | None:
    """ "US DOLLARS ONE HUNDRED TWENTY THOUSAND AND CENTS FIFTY ONLY" -> 120000.50"""
    if not text:
        return None
    t = re.sub(r"[^A-Z0-9/ ]", " ", text.upper().replace("-", " "))
    cents = Decimal(0)
    if m := re.search(r"\b(\d{1,2})\s*/\s*100\b", t):
        cents = Decimal(m[1]) / 100
        t = t[: m.start()]
    elif m := re.search(r"\b(?:CENTS?|FILS|PENCE|PAISAS?)\b", t):
        before, after = t[: m.start()], t[m.end() :]
        if (c := words_to_int(after.split())) is not None:
            t = before
        elif " AND " in before:
            t, _, tail = before.rpartition(" AND ")
            c = words_to_int(tail.split())
        cents = Decimal(c or 0) / 100
    whole = words_to_int(t.split())
    return None if whole is None else Decimal(whole) + cents
