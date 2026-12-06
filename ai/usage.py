from __future__ import annotations

from calendar import monthrange
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from config import TAVILY_COST_PER_SEARCH_USD, estimate_claude_cost_usd

if TYPE_CHECKING:
    from db.models import Database


def log_claude_usage(
    db: Database,
    *,
    model: str,
    usage: Any,
    tz_name: str = "Asia/Singapore",
) -> float:
    input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
    cost = estimate_claude_cost_usd(model, input_tokens, output_tokens)
    db.log_usage(
        service="claude",
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost,
        tz_name=tz_name,
    )
    return cost


def log_tavily_usage(db: Database, *, tz_name: str = "Asia/Singapore") -> float:
    db.log_usage(
        service="tavily",
        model="tavily-search",
        input_tokens=0,
        output_tokens=0,
        cost_usd=TAVILY_COST_PER_SEARCH_USD,
        tz_name=tz_name,
    )
    return TAVILY_COST_PER_SEARCH_USD


def month_key(now: datetime | None = None, tz_name: str = "Asia/Singapore") -> str:
    now = now or datetime.now(ZoneInfo(tz_name))
    return now.strftime("%Y-%m")


def projected_month_end(
    month_spend: float, now: datetime | None = None, tz_name: str = "Asia/Singapore"
) -> float:
    now = now or datetime.now(ZoneInfo(tz_name))
    day = now.day
    days_in_month = monthrange(now.year, now.month)[1]
    if day <= 0:
        return month_spend
    daily = month_spend / day
    return daily * days_in_month

MIN_DAYS_FOR_PROJECTION = 3


def projected_from_recent(
    month_spend: float,
    recent_daily: list[float],
    now: datetime | None = None,
    tz_name: str = "Asia/Singapore",
) -> float | None:
    """Month-end estimate from the average of recent full days.

    recent_daily holds the totals of the last few completed days (up to 7)
    that the bot was running. Returns None until there are enough of them,
    so one unusual first day can't produce a wild estimate.
    """
    if len(recent_daily) < MIN_DAYS_FOR_PROJECTION:
        return None
    now = now or datetime.now(ZoneInfo(tz_name))
    days_left = monthrange(now.year, now.month)[1] - now.day
    daily = sum(recent_daily) / len(recent_daily)
    return month_spend + daily * days_left
