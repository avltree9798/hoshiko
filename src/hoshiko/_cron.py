"""Five-field cron expressions (minute hour day-of-month month day-of-week), evaluated in UTC.

Supports ``*``, lists (``1,15``), ranges (``1-5``), steps (``*/10``, ``8-18/2``), month and weekday
names (``jan``, ``mon``), ``7`` as Sunday, and the ``@hourly``/``@daily``/``@weekly``/``@monthly``/
``@yearly`` shortcuts. As in classic cron, when both day-of-month and day-of-week are restricted a
time matches if either does.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


class CronError(ValueError):
    pass


_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
_DAYS = {d.lower(): (i + 1) % 7 for i, d in enumerate(calendar.day_abbr)}  # mon=1 ... sun=0
_SHORTCUTS = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}


@dataclass(frozen=True)
class Cron:
    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    days_any: bool
    weekdays_any: bool

    def matches(self, t: datetime) -> bool:
        if t.minute not in self.minutes or t.hour not in self.hours or t.month not in self.months:
            return False
        dom = t.day in self.days
        dow = (t.isoweekday() % 7) in self.weekdays
        if self.days_any and self.weekdays_any:
            return True
        if self.days_any:
            return dow
        if self.weekdays_any:
            return dom
        return dom or dow

    def next_after(self, t: datetime) -> datetime:
        """The first matching minute strictly after ``t`` (UTC)."""
        t = t.astimezone(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(60 * 24 * 366 * 5):
            if t.month not in self.months:
                t = (t.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
                continue
            if t.hour not in self.hours:
                t = t.replace(minute=0) + timedelta(hours=1)
                continue
            if self.matches(t):
                return t
            t += timedelta(minutes=1)
        raise CronError(f"{self.expression!r} never matches")


def _field(text: str, lo: int, hi: int, names: dict[str, int] | None, what: str) -> tuple[frozenset[int], bool]:
    values: set[int] = set()
    for part in text.split(","):
        if not part:
            raise CronError(f"empty value in the {what} field")
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            if not step_text.isdigit() or int(step_text) == 0:
                raise CronError(f"bad step {step_text!r} in the {what} field")
            step = int(step_text)
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = _value(a, lo, hi, names, what), _value(b, lo, hi, names, what)
            if start > end:
                raise CronError(f"range {part!r} runs backwards in the {what} field")
        else:
            start = _value(part, lo, hi, names, what)
            end = hi if step != 1 else start
        values.update(range(start, end + 1, step))
    return frozenset(values), text == "*"


def _value(text: str, lo: int, hi: int, names: dict[str, int] | None, what: str) -> int:
    t = text.lower()
    if names and t in names:
        return names[t]
    if not t.isdigit():
        raise CronError(f"bad value {text!r} in the {what} field")
    v = int(t)
    if what == "day-of-week" and v == 7:
        return 0
    if not lo <= v <= hi:
        raise CronError(f"{v} is outside {lo}-{hi} in the {what} field")
    return v


def parse_cron(expression: str) -> Cron:
    if not isinstance(expression, str):
        raise CronError("a cron expression must be a string")
    text = _SHORTCUTS.get(expression.strip().lower(), expression)
    fields = text.split()
    if len(fields) != 5:
        raise CronError(f"{expression!r} must have five fields: minute hour day-of-month month day-of-week")
    minutes, _ = _field(fields[0], 0, 59, None, "minute")
    hours, _ = _field(fields[1], 0, 23, None, "hour")
    days, days_any = _field(fields[2], 1, 31, None, "day-of-month")
    months, _ = _field(fields[3], 1, 12, _MONTHS, "month")
    weekdays, weekdays_any = _field(fields[4], 0, 7, _DAYS, "day-of-week")
    weekdays = frozenset(0 if d == 7 else d for d in weekdays)
    return Cron(expression, minutes, hours, days, months, weekdays, days_any, weekdays_any)
