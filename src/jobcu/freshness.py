"""Posting dates and the "Posted within" filter.

- A job **proven** older than the chosen window is hidden.
- A job whose date can't be found is shown in a separate "Posting date unknown" section.
- Some sources give only the day. Such a job is hidden only if the whole day lies before
  the window; otherwise it's shown with its day ("posted today"). A day from a source whose
  days are certainly in one time zone (a country's job service) is that day there
  (`day_at`); a day whose zone is unknown (an employer's career site) may be any European one.
- When several copies of a job exist, the **earliest** date counts, which catches old
  jobs that were reposted.
"""

import math
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from typing import Literal

Freshness = Literal["fresh", "too_old", "unknown"]

# A day whose time zone is unknown (`day_at_utc`, stored at noon UTC) may be a day anywhere in
# Europe: this margin covers every time zone Jobcu searches, so such a job is never hidden
# because of a time-zone difference.
DAY_MARGIN = timedelta(hours=3)
# A day stored at its own zone's noon (`day_at`) carries noon's offset, which the day's end
# shares. On the night clocks go back the day began an hour earlier than that offset says.
CLOCK_CHANGE = timedelta(hours=1)


def window_start(started_at: datetime, hours: int) -> datetime:
    return started_at - timedelta(hours=hours)


def days_back(hours: int) -> int:
    """For sources that filter by whole days: enough days to cover the window."""
    return max(1, math.ceil(hours / 24))


def _own_zone(posted_at: datetime) -> timezone | None:
    """The offset of a day stored at its own zone's noon; None for a day of unknown zone.

    A zone at UTC+0 (the UK, Ireland, Portugal and Iceland in winter) looks like an unknown
    one, so its days keep the margin then: at most three hours early or late, never hidden
    wrongly."""
    offset = posted_at.utcoffset()
    return timezone(offset) if offset else None


def earliest_possible(posted_at: datetime | None, precision: str) -> datetime | None:
    if posted_at is None or precision == "unknown":
        return None
    if precision == "day":
        zone = _own_zone(posted_at)
        if zone is not None:
            return datetime.combine(posted_at.date(), time(0), tzinfo=zone) - CLOCK_CHANGE
        return datetime.combine(posted_at.date(), time(0), tzinfo=UTC) - DAY_MARGIN
    return posted_at


def latest_possible(posted_at: datetime | None, precision: str) -> datetime | None:
    if posted_at is None or precision == "unknown":
        return None
    if precision == "day":
        zone = _own_zone(posted_at)
        if zone is not None:
            return datetime.combine(posted_at.date() + timedelta(days=1), time(0), tzinfo=zone)
        return datetime.combine(posted_at.date() + timedelta(days=1), time(0), tzinfo=UTC) + (
            DAY_MARGIN
        )
    return posted_at


def posted_after(posted_at: datetime | None, precision: str, start: datetime) -> bool:
    """Whether the date proves the ad was posted after `start`: a day that began before it
    doesn't."""
    earliest = earliest_possible(posted_at, precision)
    return earliest is not None and earliest >= start


def freshness(posted_at: datetime | None, precision: str, start: datetime) -> Freshness:
    latest = latest_possible(posted_at, precision)
    if latest is None:
        return "unknown"
    return "fresh" if latest >= start else "too_old"


def end_of_day(day: date, zone: tzinfo) -> datetime:
    """A closing date given only as a day: applications are open until that day's end, where
    the job is."""
    return datetime.combine(day, time(23, 59), tzinfo=zone).astimezone(UTC)


def parse_closing(text: str | None) -> datetime | None:
    """A closing date in ISO form. Given as a day only, it lasts until that day's end. So does one
    at midnight: that is how many sites write a closing day (jobs.ac.uk gives every closing date
    as 00:00), and reading it as the day's start would drop a job on its last day, while a job
    leaves the list only when it has certainly closed."""
    text = (text or "").strip()
    if len(text) == 10:
        try:
            return end_of_day(date.fromisoformat(text), UTC)
        except ValueError:
            return None
    value = parse_iso(text)
    if value is not None and value.time() == time(0):
        return end_of_day(value.date(), value.tzinfo or UTC)
    return value


def day_at_utc(day: date) -> datetime:
    """A day-precision date whose time zone is unknown, stored as midday UTC, so it stays the
    same day everywhere."""
    return datetime.combine(day, time(12), tzinfo=UTC)


def day_at(day: date, zone: tzinfo) -> datetime:
    """A day-precision date from a source whose days are certainly in `zone` (a country's job
    service): stored at that zone's noon, so it stays the same day everywhere and keeps the
    zone's offset, and the day's own bounds decide whether it is in the window. A search
    started just after midnight would otherwise show the day before yesterday's ads."""
    noon = datetime.combine(day, time(12), tzinfo=zone)
    return noon.astimezone(timezone(noon.utcoffset() or timedelta(0)))  # as it is saved


def parse_iso(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)
