from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from ai.claude import ANALYSIS_MODEL, FILTER_MODEL
from ai.usage import month_key

if TYPE_CHECKING:
    from config import Config
    from db.models import Database


async def effective_analysis_model(db: Database, cfg: Config) -> str:
    tz = ZoneInfo(cfg.timezone)
    mk = month_key(datetime.now(tz), cfg.timezone)
    current_mk = db.get_setting("current_budget_month")
    if current_mk != mk:
        db.set_setting("current_budget_month", mk)
        db.set_setting("force_haiku_analysis", "0")
    if db.get_setting("force_haiku_analysis") == "1":
        return FILTER_MODEL
    if db.get_setting(f"force_haiku_{mk}") == "1":
        return FILTER_MODEL
    total = db.usage_month_total(cfg.timezone)
    if total >= cfg.monthly_budget_usd:
        db.set_setting(f"force_haiku_{mk}", "1")
        db.set_setting("force_haiku_analysis", "1")
        return FILTER_MODEL
    # Daily cap: one busy day can't use up the month. Resets at midnight.
    daily = float(getattr(cfg, "daily_budget_usd", 0) or 0)
    if daily > 0 and db.usage_today_total(cfg.timezone) >= daily:
        return FILTER_MODEL
    return ANALYSIS_MODEL


async def check_budget_alerts(app) -> None:
    cfg = app.bot_data["config"]
    db: Database = app.bot_data["db"]
    tz = ZoneInfo(cfg.timezone)
    mk = month_key(datetime.now(tz), cfg.timezone)
    total = db.usage_month_total(cfg.timezone)
    budget = cfg.monthly_budget_usd
    chat_id = cfg.telegram_chat_id

    if total >= budget:
        notice_key = f"budget_100_notice_{mk}"
        if db.get_setting(notice_key) != "1":
            db.set_setting(notice_key, "1")
            db.set_setting(f"force_haiku_{mk}", "1")
            db.set_setting("force_haiku_analysis", "1")
            from telegram import LinkPreviewOptions

            await app.bot.send_message(
                chat_id=chat_id,
                text=(
                    f"Monthly API budget reached (${total:.2f} of ${budget:.2f}). "
                    "Story analysis will use the lighter model until next month."
                ),
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        return

    if total >= budget * 0.8:
        warn_key = f"budget_80_warning_{mk}"
        if db.get_setting(warn_key) != "1":
            db.set_setting(warn_key, "1")
            from telegram import LinkPreviewOptions

            await app.bot.send_message(
                chat_id=chat_id,
                text=(
                    f"API spend is at 80% of your monthly budget "
                    f"(${total:.2f} of ${budget:.2f})."
                ),
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )