from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from l1check.calendars import BankCalendar
from l1check.parsing.values import (
    parse_amount_words,
    parse_bool,
    parse_date,
    parse_money,
    parse_number,
    parse_quantity,
    parse_swift_amount,
    parse_swift_date,
    to_kg,
)
from l1check.rules.cross import container_check_digit
from l1check.textmatch import Match, compare_party, compare_place, find_country, find_words, is_typo, stands_together


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("20 APR 2026", date(2026, 4, 20)), ("April 20, 2026", date(2026, 4, 20)), ("2026-04-20", date(2026, 4, 20)),
        ("20/04/2026", date(2026, 4, 20)), ("20.04.2026", date(2026, 4, 20)), ("20th April 2026", date(2026, 4, 20)),
        ("20-Apr-26", date(2026, 4, 20)), ("31 FEB 2026", None), ("", None), (None, None), ("soon", None),
    ],
)  # fmt: skip
def test_dates(text: str | None, want: date | None) -> None:
    got = parse_date(text)
    assert (got.value if got else None) == want


def test_ambiguous_date_is_flagged() -> None:
    d = parse_date("03/04/2026")
    assert d and d.ambiguous
    d = parse_date("20/04/2026")
    assert d and not d.ambiguous


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("125,000.00", "125000"), ("125.000,00", "125000"), ("125000", "125000"), ("1,25,000.50", "125000.50"),
        ("125 000,00", "125000"), ("0.5", "0.5"), ("1,234", "1234"), ("12,5", "12.5"), ("abc", None),
    ],
)  # fmt: skip
def test_numbers(text: str, want: str | None) -> None:
    got = parse_number(text)
    assert got == (Decimal(want) if want else None)


def test_swift_values() -> None:
    assert parse_swift_amount("125000,") == Decimal(125000)
    assert parse_swift_amount("125000,5") == Decimal("125000.5")
    assert parse_swift_date("260530") == date(2026, 5, 30)
    assert parse_swift_date("261330") is None


def test_money_and_quantity() -> None:
    m = parse_money("US$ 1,250.75")
    assert m and (m.currency, m.amount) == ("USD", Decimal("1250.75"))
    q = parse_quantity("11.25 MT")
    assert to_kg(q) == Decimal(11250)
    assert parse_quantity("n/a") is None


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("US DOLLARS ONE HUNDRED TWENTY FIVE THOUSAND ONLY", "125000"),
        ("Three million two hundred and four thousand and six", "3204006"),
        ("ONE HUNDRED DOLLARS AND FIFTY CENTS ONLY", "100.50"),
        ("TWELVE LAKH FIFTY THOUSAND", "1250000"),
        ("nothing of the sort", None),
    ],
)
def test_amount_in_words(text: str, want: str | None) -> None:
    assert parse_amount_words(text) == (Decimal(want) if want else None)


def test_bool() -> None:
    assert parse_bool("Yes") is True
    assert parse_bool("unsigned") is False
    assert parse_bool("perhaps") is None


def test_parties() -> None:
    a = "GULF HOME LINENS LLC\nDUBAI"
    assert compare_party(a, "Gulf Home Linens L.L.C., P.O. Box 1, Dubai").match is Match.SAME
    assert compare_party(a, "GULF HOME LINEN LLC").match in (Match.SAME, Match.TYPO)
    assert compare_party(a, "GULF HOME APPLIANCES LLC").match is Match.DIFFERENT
    assert compare_party("INDUS TEXTILE MILLS (PVT) LTD", "Indus Textile Mills Private Limited").match is Match.SAME


def test_places() -> None:
    assert compare_place("JEBEL ALI, UNITED ARAB EMIRATES", "Jebel Ali, UAE").match is Match.SAME
    assert compare_place("JEBEL ALI", "SOHAR").match is Match.DIFFERENT
    assert find_country("Dubai, U.A.E.") == find_country("UNITED ARAB EMIRATES")


def test_typos_never_excuse_digits() -> None:
    assert is_typo("MASHINE", "MACHINE")
    assert not is_typo("A1234", "A1235")
    assert find_words("MODEL 321", "MODEL 123").missing == ["321"]


def test_words_must_stand_together() -> None:
    want = "GOODS ARE OF PAKISTAN ORIGIN"
    assert stands_together(want, "We certify that the goods are of Pakistan origin")
    assert not stands_together(want, "GOODS " + "filler " * 60 + "PAKISTAN " + "filler " * 60 + "ORIGIN")


def test_calendar() -> None:
    cal = BankCalendar.build(["sat", "sun"], [date(2026, 5, 25)])
    assert cal.roll_forward(date(2026, 5, 23)) == date(2026, 5, 26)
    assert cal.add_banking_days(date(2026, 5, 21), 5) == date(2026, 5, 29)


@pytest.mark.parametrize(("number", "digit"), [("CSQU305438", 3), ("MSKU305438", 8)])
def test_container_check_digit(number: str, digit: int) -> None:
    assert container_check_digit(number[:4], number[4:]) == digit
