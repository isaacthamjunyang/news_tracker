import logging
import sys
import time
from datetime import time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

from anthropic import AsyncAnthropic
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from ai.search import make_tavily_client
from bot import service_alerts
from bot.errors import application_error_handler, wrap_handler
from bot.handlers import (
    ask_callback,
    day_cmd,
    month_cmd,
    week_cmd,
    free_text_handler,
    full_analysis_callback,
    help_cmd,
    start_cmd,
    usage_cmd,
    bg_callback,
)
from bot.storylines_view import storyline_callback, storylines_cmd
from config import load_config
from db.models import Database
from news.pipeline import (
    in_quiet_hours,
    run_fetch_cycle,
    send_daily_digest,
    send_evening_digest,
    send_monthly_report,
    send_weekly_report,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> None:
    cfg = load_config()
    logger.info("BITLY_TOKEN configured: %s", bool((cfg.bitly_token or "").strip()))
    db = Database(cfg.db_path)
    client = AsyncAnthropic(api_key=cfg.anthropic_api_key)
    tavily = make_tavily_client(cfg.tavily_api_key)

    app = (
        Application.builder()
        .token(cfg.telegram_bot_token)
        # Handle several messages at once, so a slow answer doesn't hold up /day.
        .concurrent_updates(True)
        # Lets limit alerts (Claude, Tavily, Bitly) reach you on Telegram.
        .post_init(service_alerts._post_init)
        .build()
    )
    app.bot_data["config"] = cfg
    app.bot_data["db"] = db
    app.bot_data["anthropic"] = client
    app.bot_data["tavily"] = tavily
    app.bot_data["bot_started_at"] = time.time()

    app.add_handler(CommandHandler("start", wrap_handler(start_cmd)))
    app.add_handler(CommandHandler("help", wrap_handler(help_cmd)))
    app.add_handler(CommandHandler("day", wrap_handler(day_cmd)))
    app.add_handler(CommandHandler("week", wrap_handler(week_cmd)))
    app.add_handler(CommandHandler("month", wrap_handler(month_cmd)))
    app.add_handler(CommandHandler("storylines", wrap_handler(storylines_cmd)))
    app.add_handler(CommandHandler("usage", wrap_handler(usage_cmd)))
    app.add_handler(
        CallbackQueryHandler(wrap_handler(full_analysis_callback), pattern=r"^full:")
    )
    app.add_handler(CallbackQueryHandler(wrap_handler(bg_callback), pattern=r"^bg:"))
    app.add_handler(
        CallbackQueryHandler(wrap_handler(storyline_callback), pattern=r"^sl:")
    )
    app.add_handler(CallbackQueryHandler(wrap_handler(ask_callback), pattern=r"^ask:"))
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND, wrap_handler(free_text_handler)
        )
    )
    app.add_error_handler(application_error_handler)

    tz = ZoneInfo(cfg.timezone)
    digest_h, digest_m = (int(x) for x in cfg.digest_time.split(":"))
    weekly_h, weekly_m = cfg.weekly_report_hm

    async def on_fetch(context):
        # No fetching during quiet hours; the catch-up fetch below runs
        # when they end, before the morning digest.
        if in_quiet_hours(cfg):
            return
        await run_fetch_cycle(context.application)

    async def on_catch_up(context):
        await run_fetch_cycle(context.application)

    async def on_digest(context):
        await send_daily_digest(context.application)

    async def on_evening(context):
        await send_evening_digest(context.application)

    async def on_weekly(context):
        await send_weekly_report(context.application)

    async def on_monthly(context):
        await send_monthly_report(context.application)

    jq = app.job_queue
    if jq is None:
        raise RuntimeError("JobQueue not available — install python-telegram-bot[job-queue]")

    jq.run_repeating(
        on_fetch,
        interval=cfg.fetch_every_minutes * 60,
        first=5,
        name="rss_fetch",
    )
    quiet_end_h, quiet_end_m = cfg.quiet_end
    jq.run_daily(
        on_catch_up,
        time=dt_time(hour=quiet_end_h, minute=quiet_end_m, tzinfo=tz),
        name="quiet_hours_catch_up",
    )
    jq.run_daily(
        on_digest,
        time=dt_time(hour=digest_h, minute=digest_m, tzinfo=tz),
        name="morning_digest",
    )
    evening_h, evening_m = (int(x) for x in cfg.evening_digest_time.split(":"))
    jq.run_daily(
        on_evening,
        time=dt_time(hour=evening_h, minute=evening_m, tzinfo=tz),
        name="evening_digest",
    )
    jq.run_daily(
        on_weekly,
        time=dt_time(hour=weekly_h, minute=weekly_m, tzinfo=tz),
        days=cfg.weekly_report_days,
        name="weekly_report",
    )
    # Last day of every month, at the same time of day as the weekly report.
    jq.run_monthly(
        on_monthly,
        when=dt_time(hour=weekly_h, minute=weekly_m, tzinfo=tz),
        day=-1,
        name="monthly_report",
    )

    logger.info(
        "Starting bot (fetch every %s min, digest %s, weekly %s %s, db %s)",
        cfg.fetch_every_minutes,
        cfg.digest_time,
        cfg.weekly_report_time,
        cfg.timezone,
        db.path,
    )
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()