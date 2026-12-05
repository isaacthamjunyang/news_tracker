from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


def to_local(dt: datetime, tz_name: str) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(ZoneInfo(tz_name))


def parse_iso_local(iso: str, tz_name: str) -> datetime | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return to_local(dt, tz_name)


def format_time_12h(dt: datetime) -> str:
    """Format a local datetime as e.g. 5:35 PM."""
    hour = int(dt.strftime("%I"))
    minute = dt.strftime("%M")
    ampm = dt.strftime("%p")
    return f"{hour}:{minute} {ampm}"


def format_date_day_month_year(dt: datetime) -> str:
    """e.g. 4 Dec 2026 (no leading zero on day)."""
    return f"{dt.day} {dt.strftime('%b %Y')}"


def format_date_month_year(dt: datetime) -> str:
    return dt.strftime("%b %Y")


def _day_and_month(dt: datetime) -> str:
    return f"{dt.day} {dt.strftime('%b')}"


def format_date_range_short(start: datetime, end: datetime) -> str:
    """e.g. 1 - 4 Dec 2026 or 28 Nov - 3 Dec 2026."""
    if start.year == end.year and start.month == end.month:
        return f"{start.day} - {format_date_day_month_year(end)}"
    if start.year == end.year:
        return f"{_day_and_month(start)} - {format_date_day_month_year(end)}"
    return (
        f"{format_date_day_month_year(start)} - {format_date_day_month_year(end)}"
    )