from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from ai.usage import month_key

if TYPE_CHECKING:
    from config import Config
    from db.models import Database

logger = logging.getLogger(__name__)


def tavily_credits_used(db: Database, cfg: Config) -> int:
    return db.tavily_credits_used_month(cfg.timezone)


def tavily_credits_limit(cfg: Config) -> int:
    return int(cfg.tavily_monthly_credits or 0)


def tavily_credit_exhausted(db: Database, cfg: Config) -> bool:
    limit = tavily_credits_limit(cfg)
    if limit <= 0:
        return False
    return tavily_credits_used(db, cfg) >= limit


def _warned_exhausted_key(cfg: Config) -> str:
    mk = month_key(datetime.now(ZoneInfo(cfg.timezone)), cfg.timezone)
    return f"tavily_exhausted_logged_{mk}"


def log_tavily_exhausted_once(db: Database, cfg: Config) -> None:
    if not tavily_credit_exhausted(db, cfg):
        return
    key = _warned_exhausted_key(cfg)
    if db.get_setting(key) == "1":
        return
    used = tavily_credits_used(db, cfg)
    limit = tavily_credits_limit(cfg)
    logger.warning(
        "Tavily monthly credits exhausted (%s of %s); answers use stored stories and Claude only",
        used,
        limit,
    )
    db.set_setting(key, "1")


def tavily_allowed(db: Database, cfg: Config) -> tuple[bool, str | None]:
    limit = tavily_credits_limit(cfg)
    used = tavily_credits_used(db, cfg)
    if limit > 0 and used >= limit:
        log_tavily_exhausted_once(db, cfg)
        return False, None
    if limit <= 0:
        return True, None
    if used >= int(limit * 0.9):
        return True, (
            "Web search credits are nearly used up this month, "
            "so this answer leans on stored stories and Claude."
        )
    return True, None


TAVILY_USAGE_URL = "https://api.tavily.com/usage"


def fetch_tavily_account_usage(api_key: str) -> tuple[int, int | None] | None:
    """(credits used, plan limit) for the whole Tavily account, as its
    dashboard shows them. None if Tavily can't be asked right now."""
    if not api_key:
        return None
    import httpx

    try:
        resp = httpx.get(
            TAVILY_USAGE_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=8.0,
        )
        resp.raise_for_status()
        account = (resp.json() or {}).get("account") or {}
        used = account.get("plan_usage")
        if used is None:
            return None
        limit = account.get("plan_limit")
        return int(used), (int(limit) if limit is not None else None)
    except Exception as exc:
        logger.info("Could not read Tavily usage: %s", exc)
        return None


def tavily_account_status_line(used: int, limit: int | None) -> str:
    if not limit:
        return f"Tavily credits: {used} used this month (whole account)"
    remaining = max(0, limit - used)
    return (
        f"Tavily credits: {used} used, {remaining} remaining "
        f"(of {limit} this month, whole account)"
    )


def tavily_status_line(db: Database, cfg: Config) -> str:
    used = tavily_credits_used(db, cfg)
    limit = tavily_credits_limit(cfg)
    remaining = max(0, limit - used) if limit > 0 else 0
    if limit <= 0:
        return "Tavily credits: not capped (TAVILY_MONTHLY_CREDITS=0)"
    return f"Tavily credits: {used} used, {remaining} remaining (of {limit} this month)"


def tavily_usage_warning_line(db: Database, cfg: Config) -> str | None:
    if not tavily_credit_exhausted(db, cfg):
        return None
    limit = tavily_credits_limit(cfg)
    used = tavily_credits_used(db, cfg)
    return (
        f"Warning: Tavily credits exhausted ({used}/{limit} this month). "
        "Question answers use your stored stories and Claude only."
    )