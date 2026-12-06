from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from telegram.ext import Application

from bot.time_display import format_time_12h, parse_iso_local
from config import Config
from news.fetch_progress import FetchProgress

DEFAULT_STORY_SECONDS = 20.0
ANALYSIS_CONCURRENCY = 3


def fetch_progress_running(app: Application) -> FetchProgress | None:
    progress: FetchProgress | None = app.bot_data.get("fetch_progress")
    if progress and progress.running:
        return progress
    return None


def _avg_site_seconds(db) -> float:
    raw = db.get_setting("fetch_site_durations") or "[]"
    try:
        vals = [float(x) for x in json.loads(raw)]
    except (json.JSONDecodeError, TypeError, ValueError):
        vals = []
    if not vals:
        return 8.0
    return sum(vals) / len(vals)


def _avg_story_seconds(db) -> float:
    raw = db.get_setting("analysis_story_durations") or "[]"
    try:
        vals = [float(x) for x in json.loads(raw)]
    except (json.JSONDecodeError, TypeError, ValueError):
        vals = []
    if not vals:
        return DEFAULT_STORY_SECONDS
    return sum(vals) / len(vals)


# Conservative defaults until the bot has timed a few real fetches.
DEFAULT_SITE_SECONDS = 8.0
DEFAULT_EXPECTED_STORIES = 15
DEFAULT_TAIL_SECONDS = 30.0
# Time to build and send the report after the fetch (short briefs per story).
REPORT_SEND_SECONDS = 30.0
SAFETY_FACTOR = 1.25
SAFETY_PAD_SECONDS = 15.0


def _history(db) -> list[dict]:
    try:
        return db.fetch_cycle_history()
    except Exception:
        return []


def _seconds_per_site(progress: FetchProgress | None, db) -> float:
    vals = [float(h["per_site"]) for h in _history(db) if h.get("per_site")]
    if progress is not None and progress.site_seconds:
        vals.append(sum(progress.site_seconds) / len(progress.site_seconds))
    if not vals:
        return max(DEFAULT_SITE_SECONDS, _avg_site_seconds(db))
    return max(vals)


def _seconds_per_story(db) -> float:
    """Wall-clock analysis time per story, concurrency included (worst recent cycle)."""
    vals = [
        float(h["analysis"]) / float(h["stories"])
        for h in _history(db)
        if h.get("stories") and float(h["stories"]) > 0
    ]
    if not vals:
        return _avg_story_seconds(db) / ANALYSIS_CONCURRENCY * 1.5
    return max(vals)


def _expected_stories(db) -> int:
    vals = [int(h.get("stories") or 0) for h in _history(db)]
    return max(vals) if vals else DEFAULT_EXPECTED_STORIES


def _tail_seconds(db) -> float:
    vals = [float(h.get("tail") or 0) for h in _history(db)]
    return max(vals) if vals else DEFAULT_TAIL_SECONDS


def estimate_remaining_seconds(
    progress: FetchProgress | None,
    db,
    *,
    sites_total: int = 0,
    include_report: bool = True,
) -> float:
    """Seconds until the fetch is done (and the report sent), erring on the long side.

    progress=None means the fetch has not started yet; sites_total then says
    how many sites it will scrape.
    """
    per_story = _seconds_per_story(db)
    if progress is None or progress.phase == "scraping":
        total_sites = progress.sites_total if progress else sites_total
        done_sites = progress.sites_done if progress else 0
        remaining_sites = max(0, total_sites - done_sites)
        seconds = remaining_sites * _seconds_per_site(progress, db)
        seconds += _expected_stories(db) * per_story
    else:
        remaining_stories = max(0, progress.stories_total - progress.stories_done)
        seconds = remaining_stories * per_story
    seconds += _tail_seconds(db)
    if include_report:
        seconds += REPORT_SEND_SECONDS
    return seconds * SAFETY_FACTOR + SAFETY_PAD_SECONDS


def _estimate_minutes(progress: FetchProgress, db) -> int:
    seconds = estimate_remaining_seconds(progress, db, include_report=False)
    return max(1, math.ceil(seconds / 60))


def _plural(n: int, singular: str, plural: str) -> str:
    return singular if n == 1 else plural


def format_wait_status(
    progress: FetchProgress | None,
    minutes: int,
    *,
    sites_total: int = 0,
) -> str:
    """Status line shown while the user waits for /day."""
    minutes = max(1, minutes)
    wait = f"Give me {minutes} more {_plural(minutes, 'minute', 'minutes')}."
    if progress is None or progress.phase == "scraping":
        total = progress.sites_total if progress else sites_total
        done = progress.sites_done if progress else 0
        return (
            f"Gathering news from {done} out of {total} "
            f"{_plural(total, 'site', 'sites')}. {wait}"
        )
    total = progress.stories_total
    return (
        f"Reading {progress.stories_done} out of {total} new "
        f"{_plural(total, 'story', 'stories')}. {wait}"
    )


def format_progress_status(progress: FetchProgress, db) -> str:
    return format_wait_status(progress, _estimate_minutes(progress, db))


def format_analysis_footer(progress: FetchProgress, db) -> str:
    """Footer when a period report is sent while fetch/analysis is still running."""
    minutes = _estimate_minutes(progress, db)
    min_word = _plural(minutes, "minute", "minutes")
    if progress.phase == "scraping":
        y = progress.sites_total
        site_word = _plural(y, "site", "sites")
        return (
            f"Gathering news from {progress.sites_done} out of {y} {site_word}, "
            f"more in about {minutes} {min_word}."
        )
    y = progress.stories_total
    story_word = _plural(y, "story", "stories")
    return (
        f"Reading {progress.stories_done} out of {y} new {story_word}, "
        f"more in about {minutes} {min_word}."
    )


def _format_next_fetch(cfg: Config, db) -> str:
    tz_name = cfg.timezone
    tz = ZoneInfo(tz_name)
    now = datetime.now(tz)
    from news.pipeline import in_quiet_hours

    if in_quiet_hours(cfg, now):
        # No fetching overnight: the next one is when quiet hours end.
        h, m = cfg.quiet_end
        next_at = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if next_at <= now:
            next_at += timedelta(days=1)
        return f"Next fetch around {format_time_12h(next_at)} ({tz_name})."
    last_raw = db.get_setting("last_fetch_finished_at")
    if last_raw:
        last_local = parse_iso_local(last_raw, tz_name)
        if last_local:
            next_at = last_local + timedelta(minutes=cfg.fetch_every_minutes)
            if next_at <= now:
                next_at = now + timedelta(minutes=1)
            if in_quiet_hours(cfg, next_at):
                # That fetch is skipped overnight; the next one is at the end
                # of quiet hours.
                h, m = cfg.quiet_end
                end = next_at.replace(hour=h, minute=m, second=0, microsecond=0)
                next_at = end if end > next_at else end + timedelta(days=1)
            t = format_time_12h(next_at)
            return f"Next fetch around {t} ({tz_name})."
    return f"Next fetch within {cfg.fetch_every_minutes} minutes."


def format_empty_period_message(app: Application) -> str:
    """Message when a digest/weekly job has no stories (not a user period command)."""
    cfg: Config = app.bot_data["config"]
    db = app.bot_data["db"]
    progress = fetch_progress_running(app)
    if progress:
        return format_progress_status(progress, db)
    return (
        f"No stories for this period yet. {_format_next_fetch(cfg, db)}"
    )


def analysis_still_running(app: Application) -> bool:
    progress: FetchProgress | None = app.bot_data.get("fetch_progress")
    return bool(progress and progress.running and progress.phase == "analysing")