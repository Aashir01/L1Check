"""Banking days. UCP 600 counts some periods in calendar days and others in banking days."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


@dataclass(frozen=True)
class BankCalendar:
    weekend: frozenset[int] = frozenset({5, 6})
    holidays: frozenset[date] = field(default_factory=frozenset)

    @classmethod
    def build(cls, weekend: list[str] | None = None, holidays: list[date] | None = None) -> BankCalendar:
        days = frozenset(WEEKDAYS.index(d.lower()[:3]) for d in weekend) if weekend is not None else {5, 6}
        if len(days) >= 7:
            raise ValueError("A bank must be open at least one day a week")
        return cls(frozenset(days), frozenset(holidays or []))

    def is_banking_day(self, d: date) -> bool:
        return d.weekday() not in self.weekend and d not in self.holidays

    def roll_forward(self, d: date) -> date:
        while not self.is_banking_day(d):
            d += timedelta(days=1)
        return d

    def add_banking_days(self, start: date, n: int) -> date:
        d = start
        while n > 0:
            d += timedelta(days=1)
            if self.is_banking_day(d):
                n -= 1
        return d
