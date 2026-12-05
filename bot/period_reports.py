"""Deliver /day (and future /week, /month) reports without spamming the chat.

Rules:
- Only one report job runs per chat at a time.
- While a job waits for a fetch, it shows ONE status message and edits it in place.
- Typing the command again while a job runs only edits that status message.
- The report is sent once, then the status message is deleted.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from telegram import LinkPreviewOptions, Message, Update
from telegram.error import BadRequest
from telegram.ext import Application, ContextTypes

from bot.fetch_eta import (
    _format_next_fetch,
    estimate_remaining_seconds,
    format_analysis_footer,
    format_wait_status,
    fetch_progress_running,
)
from news.fetch_progress import FetchProgress
from bot.periods import period_limit, period_window
from bot.reports import send_story_index
from db.models import Database, Story

logger = logging.getLogger(__name__)

# How often the status message is refreshed while waiting for a fetch.
STATUS_POLL_SECONDS = 4
# Give up waiting for a running fetch after this long.
MAX_WAIT_SECONDS = 20 * 60
# If the next scheduled fetch starts within this window, wait for it instead
# of replying "No stories".
FETCH_SOON_SECONDS = 3 * 60
# Ignore a repeat of the same command this soon after a report was sent.
REPEAT_COOLDOWN_SECONDS = 20

# Extra stories loaded so merged duplicates can be replaced.
SPARE_STORIES = 6

STILL_WORKING = "Still working, please wait."
PREPARING = {
    "day": "Putting today's report together. Give me 1 more minute.",
    "week": "Putting this week's report together. Give me 1 more minute.",
    "month": "Putting this month's report together. Give me 1 more minute.",
}
USER_ERROR = "Something went wrong, please try again."

_ACTIVE_KEY = "period_report_active"
_SENT_KEY = "period_report_last_sent"


@dataclass
class _ReportJob:
    chat_id: int
    period: str
    status_message: Message | None = None
    base_text: str = ""
    shown_text: str = ""
    nudged: bool = False
    # When we promised the report would be ready (time.monotonic()).
    target: float | None = None


def load_stories_for_period(
    db: Database,
    period: str,
    tz_name: str,
    limit: int,
) -> list[Story]:
    return db.stories_for_period_report(period, tz_name, limit)


def _active_jobs(app: Application) -> dict[tuple[int, str], _ReportJob]:
    return app.bot_data.setdefault(_ACTIVE_KEY, {})


def _last_sent(app: Application) -> dict[tuple[int, str], float]:
    return app.bot_data.setdefault(_SENT_KEY, {})


async def deliver_period_report(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    period: str,
) -> None:
    app: Application = context.application
    msg = update.message
    if msg is None:
        return
    chat_id = msg.chat_id

    # One job per chat and period: /week typed while /day is working still runs.
    active = _active_jobs(app)
    job = active.get((chat_id, period))
    if job is not None:
        # A report is already on its way: no new message, at most a nudge
        # on the existing status message.
        job.nudged = True
        if job.status_message is not None:
            await _show_status(app, job, job.base_text)
        return

    sent_at = _last_sent(app).get((chat_id, period))
    if sent_at is not None and time.monotonic() - sent_at < REPEAT_COOLDOWN_SECONDS:
        logger.info("/%s ignored: report sent %.0fs ago", period, time.monotonic() - sent_at)
        return

    job = _ReportJob(chat_id=chat_id, period=period)
    # Register before starting the task so a second command, even one that
    # arrives immediately, sees the job.
    active[(chat_id, period)] = job
    app.create_task(_run_report_job(app, job), name=f"report-{period}-{chat_id}")


async def _run_report_job(app: Application, job: _ReportJob) -> None:
    try:
        await _build_and_send(app, job)
    except Exception:
        logger.exception("/%s report failed for chat %s", job.period, job.chat_id)
        try:
            await _show_status(app, job, USER_ERROR, allow_nudge=False)
        except Exception:
            logger.exception("Could not tell the user the report failed")
    finally:
        _active_jobs(app).pop((job.chat_id, job.period), None)


async def _build_and_send(app: Application, job: _ReportJob) -> None:
    cfg = app.bot_data["config"]
    db: Database = app.bot_data["db"]
    period = job.period

    _, _, header = period_window(period, cfg.timezone)
    limit = period_limit(period)

    stories = await _load_stories(app, period, limit, log_diagnostics=True)
    progress = fetch_progress_running(app)

    # Nothing yet and no fetch running, but one is about to start (for
    # example right after the bot starts): wait for it instead of saying
    # "No stories".
    starts_in = _seconds_until_next_fetch(app) if not stories and progress is None else None
    if starts_in is not None and starts_in <= FETCH_SOON_SECONDS:
        start_at = time.monotonic() + starts_in
        deadline = start_at + 60
        while time.monotonic() < deadline:
            delay = max(0.0, start_at - time.monotonic())
            await _show_status(app, job, _wait_text(app, job, None, start_delay=delay))
            await asyncio.sleep(STATUS_POLL_SECONDS)
            progress = fetch_progress_running(app)
            if progress is not None:
                break

    # A fetch is running and nothing is ready yet: keep one status message
    # up to date until the fetch finishes.
    if not stories and progress is not None:
        deadline = time.monotonic() + MAX_WAIT_SECONDS
        while time.monotonic() < deadline:
            current = fetch_progress_running(app)
            if current is None:
                break
            await _show_status(app, job, _wait_text(app, job, current))
            await asyncio.sleep(STATUS_POLL_SECONDS)
        stories = await _load_stories(app, period, limit, log_diagnostics=False)
        progress = fetch_progress_running(app)

    if stories:
        # Show something straight away: writing the summaries takes a while.
        await _show_status(app, job, PREPARING.get(period, PREPARING["day"]))

        def footer() -> str | None:
            # Checked at send time, so a fetch that started while the
            # summaries were being written still gets its progress line.
            running = fetch_progress_running(app)
            return format_analysis_footer(running, db) if running else None

        await send_story_index(
            app,
            chat_id=job.chat_id,
            stories=stories,
            header=header,
            footer=footer,
            limit=limit,
        )
        _last_sent(app)[(job.chat_id, period)] = time.monotonic()
        await _delete_status(app, job)
        return

    await _show_status(
        app,
        job,
        f"No stories for this period yet. {_format_next_fetch(cfg, db)}",
        allow_nudge=False,
    )


async def _load_stories(
    app: Application, period: str, limit: int, *, log_diagnostics: bool
) -> list[Story]:
    cfg = app.bot_data["config"]
    db: Database = app.bot_data["db"]
    if log_diagnostics:
        diag = await asyncio.to_thread(
            db.period_report_diagnostics, period, cfg.timezone, limit
        )
        stats = app.bot_data.get("last_fetch_stats") or {}
        logger.info(
            "/%s: db_total=%s analysed=%s in_range=%s returned=%s; "
            "fetch_cycle saved=%s candidates=%s tasks_done=%s",
            period,
            diag.get("total_stories"),
            diag.get("analysed_stories"),
            diag.get("in_period_range"),
            diag.get("returned"),
            stats.get("analysed", "?"),
            stats.get("candidates", "?"),
            stats.get("analysis_tasks_done", "?"),
        )
    # Load a few spare stories: same-event stories get merged before sending,
    # and the spares refill those slots.
    return await asyncio.to_thread(
        load_stories_for_period, db, period, cfg.timezone, limit + SPARE_STORIES
    )


def _seconds_until_next_fetch(app: Application) -> float | None:
    """Seconds until the scheduled fetch job next starts, if known."""
    jq = app.job_queue
    if jq is None:
        return None
    from news.pipeline import in_quiet_hours

    if in_quiet_hours(app.bot_data["config"]):
        return None  # Scheduled fetches are skipped overnight.
    try:
        jobs = jq.get_jobs_by_name("rss_fetch")
    except Exception:
        return None
    now = datetime.now(timezone.utc)
    best: float | None = None
    for j in jobs:
        next_t = getattr(j, "next_t", None)
        if next_t is None:
            continue
        if next_t.tzinfo is None:
            next_t = next_t.replace(tzinfo=timezone.utc)
        secs = max(0.0, (next_t - now).total_seconds())
        best = secs if best is None else min(best, secs)
    return best


def _site_count(app: Application) -> int:
    from news.fetchers import load_rss_sources

    cfg = app.bot_data["config"]
    try:
        return len(
            [s for s in load_rss_sources(cfg.sources_path) if (s.get("url") or "").strip()]
        )
    except Exception:
        logger.exception("Could not count news sources")
        return 0


def _wait_text(
    app: Application,
    job: _ReportJob,
    progress: FetchProgress | None,
    *,
    start_delay: float = 0.0,
) -> str:
    """Waiting message with a countdown that only moves later if the estimate grows."""
    db: Database = app.bot_data["db"]
    sites_total = progress.sites_total if progress else _site_count(app)
    now = time.monotonic()
    estimate = start_delay + estimate_remaining_seconds(
        progress, db, sites_total=sites_total
    )
    new_target = now + estimate
    if job.target is None or new_target > job.target:
        job.target = new_target
    remaining = job.target - now
    if remaining <= 0:
        # Took longer than promised: never show a time that has already passed.
        job.target = now + 60
        remaining = 60
    minutes = max(1, math.ceil(remaining / 60))
    return format_wait_status(progress, minutes, sites_total=sites_total)


async def _show_status(
    app: Application,
    job: _ReportJob,
    text: str,
    *,
    allow_nudge: bool = True,
) -> None:
    """Send the status message once, then only ever edit it."""
    job.base_text = text
    full = text
    if allow_nudge and job.nudged and text:
        full = f"{STILL_WORKING}\n{text}"
    if not full or full == job.shown_text:
        return
    bot = app.bot
    no_preview = LinkPreviewOptions(is_disabled=True)
    if job.status_message is None:
        job.status_message = await bot.send_message(
            chat_id=job.chat_id,
            text=full,
            link_preview_options=no_preview,
        )
        job.shown_text = full
        return
    try:
        await bot.edit_message_text(
            chat_id=job.chat_id,
            message_id=job.status_message.message_id,
            text=full,
            link_preview_options=no_preview,
        )
        job.shown_text = full
    except BadRequest as exc:
        if "not modified" in str(exc).lower():
            job.shown_text = full
            return
        logger.warning("Could not edit /%s status message: %s", job.period, exc)


async def _delete_status(app: Application, job: _ReportJob) -> None:
    if job.status_message is None:
        return
    try:
        await app.bot.delete_message(
            chat_id=job.chat_id, message_id=job.status_message.message_id
        )
    except Exception as exc:
        logger.warning("Could not delete /%s status message: %s", job.period, exc)
    job.status_message = None
