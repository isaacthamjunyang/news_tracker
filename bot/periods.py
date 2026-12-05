from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from bot.time_display import (
    format_date_day_month_year,
    format_date_month_year,
    format_date_range_short,
)

PERIOD_LIMITS = {"day": 8, "week": 10, "month": 12}

BRAND = "AI and Tech"


@dataclass(frozen=True)
class ReportHeader:
    title: str
    date_line: str


def period_limit(period: str) -> int:
    return PERIOD_LIMITS.get(period, 8)


def _now(tz_name: str) -> datetime:
    return datetime.now(ZoneInfo(tz_name))


def breaking_header(tz_name: str) -> ReportHeader:
    now = _now(tz_name)
    return ReportHeader(f"Breaking in {BRAND}", format_date_day_month_year(now))


def digest_header(
    tz_name: str, *, manual: bool = False, evening: bool = False
) -> ReportHeader:
    now = _now(tz_name)
    if evening:
        title = "Evening Digest"
    else:
        title = "Digest" if manual else "Morning Digest"
    return ReportHeader(title, format_date_day_month_year(now))


def period_window(
    period: str, tz_name: str
) -> tuple[datetime, datetime, ReportHeader]:
    now = _now(tz_name)
    end = now
    if period == "day":
        start = now - timedelta(hours=24)
        header = ReportHeader(f"Today in {BRAND}", format_date_day_month_year(now))
    elif period == "week":
        start = (now - timedelta(days=6)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        header = ReportHeader(
            f"This Week in {BRAND}",
            format_date_range_short(start, now),
        )
    elif period == "month":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        header = ReportHeader(f"This Month in {BRAND}", format_date_month_year(now))
    else:
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        header = ReportHeader(f"Today in {BRAND}", format_date_day_month_year(start))
    return start, end, header