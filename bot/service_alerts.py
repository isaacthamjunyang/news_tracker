"""Telegram alerts when a paid or limited service hits its limit.

Each alert is sent once per period (month for quotas, day for outages); the
"already sent" mark is kept in the database so restarts don't repeat it.
Callers can be on the event loop or in a worker thread.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_app: Any = None
_loop: asyncio.AbstractEventLoop | None = None

# Claude outage tracking (in memory; resets on restart).
_claude_hard_failure_at: float | None = None  # credit or key problem
_claude_busy_since: float | None = None  # first of a run of rate-limit/overload errors
CLAUDE_UNAVAILABLE_FOR_SECONDS = 10 * 60
CLAUDE_BUSY_ALERT_AFTER_SECONDS = 60 * 60

AI_UNAVAILABLE_TEXT = "My AI service is unavailable right now, please try again later."


def init(app: Any) -> None:
    """Called once at startup, from the event loop, so alerts can be sent."""
    global _app, _loop
    _app = app
    try:
        _loop = asyncio.get_running_loop()
    except RuntimeError:
        _loop = None


async def _post_init(app: Any) -> None:
    init(app)


def _now_local() -> datetime:
    tz = _app.bot_data["config"].timezone if _app else "Asia/Singapore"
    return datetime.now(ZoneInfo(tz))


def _period(kind: str) -> str:
    now = _now_local()
    return now.strftime("%Y-%m") if kind == "month" else now.strftime("%Y-%m-%d")


def notify_once(key: str, text: str, *, per: str = "month") -> bool:
    """Send `text` to the owner's chat unless this alert was already sent
    this period. Returns True if it was sent (or queued)."""
    if _app is None:
        logger.warning("Alert not sent (bot not ready): %s", text)
        return False
    db = _app.bot_data["db"]
    mark = f"alert_{key}_{_period(per)}"
    try:
        if db.get_setting(mark) == "1":
            return False
        db.set_setting(mark, "1")
    except Exception:
        logger.exception("Could not record alert %s", key)
        return False
    logger.warning("Service alert: %s", text)
    chat_id = _app.bot_data["config"].telegram_chat_id
    coro = _send(chat_id, text)
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is not None:
        running.create_task(coro)
    elif _loop is not None and _loop.is_running():
        asyncio.run_coroutine_threadsafe(coro, _loop)
    else:
        coro.close()
        return False
    return True


async def _send(chat_id: int, text: str) -> None:
    from telegram import LinkPreviewOptions

    try:
        await _app.bot.send_message(
            chat_id=chat_id,
            text=f"⚠️ {text}",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except Exception:
        logger.exception("Could not send service alert")


# --- Claude -----------------------------------------------------------------

_BILLING_WORDS = ("credit balance", "billing", "spend limit", "payment", "on hold")


def claude_ok() -> None:
    """A Claude call worked: clear any outage state."""
    global _claude_hard_failure_at, _claude_busy_since
    _claude_hard_failure_at = None
    _claude_busy_since = None


def claude_failed(exc: BaseException) -> None:
    """Sort a failed Claude call into key/credit problems vs. busy errors."""
    global _claude_hard_failure_at, _claude_busy_since
    status = getattr(exc, "status_code", None)
    message = str(exc).lower()
    name = type(exc).__name__
    if status in (401, 403) or name in ("AuthenticationError", "PermissionDeniedError"):
        _claude_hard_failure_at = time.monotonic()
        notify_once(
            "claude_key",
            "Claude rejected the API key, so stories and answers are paused. "
            "Check ANTHROPIC_API_KEY in Railway's Variables.",
            per="day",
        )
        return
    if status == 402 or "SpendLimit" in name or "OnHold" in name or (
        status == 400 and any(w in message for w in _BILLING_WORDS)
    ):
        _claude_hard_failure_at = time.monotonic()
        notify_once(
            "claude_credit",
            "Your Anthropic account is out of credit or hit its spend limit, so "
            "stories and answers are paused. Top up at console.anthropic.com; "
            "the bot carries on by itself once credit is back.",
            per="day",
        )
        return
    if status in (429, 529) or (isinstance(status, int) and status >= 500) or name in (
        "RateLimitError",
        "OverloadedError",
        "InternalServerError",
        "ServiceUnavailableError",
    ):
        now = time.monotonic()
        if _claude_busy_since is None:
            _claude_busy_since = now
        elif now - _claude_busy_since >= CLAUDE_BUSY_ALERT_AFTER_SECONDS:
            notify_once(
                "claude_busy",
                "Claude has been busy or rate-limited for over an hour, so some "
                "stories and answers are failing. The bot keeps retrying.",
                per="day",
            )


def claude_unavailable() -> bool:
    """True right after a key or credit failure (answers should say so)."""
    if _claude_hard_failure_at is None:
        return False
    return time.monotonic() - _claude_hard_failure_at < CLAUDE_UNAVAILABLE_FOR_SECONDS


# --- Tavily -----------------------------------------------------------------


def tavily_used(used: int, limit: int) -> None:
    """Called after each search with this month's count."""
    if limit <= 0:
        return
    if used >= limit:
        notify_once(
            "tavily_100",
            f"Tavily web search credits are used up ({used} of {limit} this month). "
            "Answers carry on without web search until next month.",
        )
    elif used >= int(limit * 0.8):
        notify_once(
            "tavily_80",
            f"Tavily web search is at 80% of this month's credits ({used} of {limit}).",
        )


def tavily_after_search(db: Any) -> None:
    if _app is None:
        return
    cfg = _app.bot_data["config"]
    try:
        used = db.tavily_credits_used_month(cfg.timezone)
    except Exception:
        logger.exception("Could not count Tavily credits")
        return
    tavily_used(used, int(cfg.tavily_monthly_credits or 0))


def tavily_refused(status: int | None) -> None:
    if status in (429, 432, 433):
        notify_once(
            "tavily_refused",
            f"Tavily refused searches (plan limit, error {status}). Answers carry "
            "on without web search. Check your plan at app.tavily.com.",
        )


# --- Bitly ------------------------------------------------------------------


def bitly_refused(status: int) -> None:
    if status in (401, 403, 429):
        reason = "the token was rejected" if status == 401 else "its link limit was reached"
        notify_once(
            "bitly_refused",
            f"Bitly stopped making short links ({reason}, error {status}). "
            "Links use is.gd for now, or the full link if that fails.",
        )
