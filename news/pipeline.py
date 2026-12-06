import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from anthropic import AsyncAnthropic
from telegram.ext import Application

from ai.budget import check_budget_alerts
from ai.claude import (
    HEADLINE_TOO_LONG,
    filter_ai_tech_story,
    quick_summarise_story,
    shorten_headline,
)
from ai.story_topics import assign_story_topics
from bot.fetch_eta import format_empty_period_message
from bot.periods import breaking_header, digest_header, period_limit, period_window
from bot.reports import send_story_index
from config import Config
from db.models import Database, Story
from news.cover_image import resolve_cover_image
from news.dedupe import headlines_similar, is_duplicate_headline
from news.fetch_progress import FetchProgress
from news.fetchers import RawStory, fetch_all_sources
from news.sources_config import load_source_regions, load_sources_meta

logger = logging.getLogger(__name__)

FIRST_RUN_MAX_ANALYSE = 60
MAX_ANALYSE_PER_CYCLE = 30
CLAUDE_CONCURRENCY = 3


def in_quiet_hours(cfg: Config, now: datetime | None = None) -> bool:
    tz = ZoneInfo(cfg.timezone)
    now = now or datetime.now(tz)
    h, m = now.hour, now.minute
    mins = h * 60 + m
    qs_h, qs_m = cfg.quiet_start
    qe_h, qe_m = cfg.quiet_end
    start = qs_h * 60 + qs_m
    end = qe_h * 60 + qe_m
    if start > end:
        return mins >= start or mins < end
    return start <= mins < end


async def _enrich_saved_story(
    client: AsyncAnthropic | None,
    db: Database,
    cfg: Config,
    *,
    story_id: int,
    item: RawStory,
    analysis: dict[str, Any],
) -> None:
    # Follow-up question buttons are written when the story is first
    # opened (bot.messaging.send_story_card), not here, to save cost.
    await _shorten_if_long(client, db, cfg, story_id, item.headline)
    try:
        topic_slugs = await assign_story_topics(
            client,
            headline=item.headline,
            summary=str(analysis.get("summary", "")),
            db=db,
            cfg=cfg,
        )
        await asyncio.to_thread(db.set_story_topic_slugs, story_id, topic_slugs or [])
    except Exception:
        logger.exception(
            "Topic tags failed for story %s (%s)", story_id, item.headline[:80]
        )


SHORTEN_BACKLOG_PER_CYCLE = 200


async def _shorten_if_long(
    client: AsyncAnthropic | None,
    db: Database,
    cfg: Config,
    story_id: int,
    headline: str,
) -> None:
    from news.headline_clean import clean_headline

    headline = clean_headline(headline)
    if len(headline) <= HEADLINE_TOO_LONG:
        # Short enough: mark it so the backlog query doesn't pick it again.
        await asyncio.to_thread(db.set_short_headline, story_id, "")
        return
    if not client:
        return
    try:
        short = await shorten_headline(client, headline, db=db, cfg=cfg)
        if short is None:
            return  # Claude unreachable: try again next fetch.
        # "" means "tried, keep the original", so it isn't retried forever.
        await asyncio.to_thread(db.set_short_headline, story_id, short)
    except Exception:
        logger.exception("Headline shortening failed for story %s", story_id)


async def _shorten_saved_headlines(
    client: AsyncAnthropic | None, db: Database, cfg: Config
) -> None:
    """Give stories saved before headline shortening a short headline too."""
    stories = await asyncio.to_thread(
        db.stories_needing_short_headline,
        HEADLINE_TOO_LONG,
        SHORTEN_BACKLOG_PER_CYCLE,
    )
    sem = asyncio.Semaphore(CLAUDE_CONCURRENCY)

    async def one(story: Story) -> None:
        async with sem:
            await _shorten_if_long(client, db, cfg, story.id, story.headline)

    await asyncio.gather(*(one(s) for s in stories))


async def _process_story_with_limit(
    sem: asyncio.Semaphore,
    client: AsyncAnthropic,
    item: RawStory,
    db: Database,
    cfg: Config,
    jargon_level: str,
    progress: FetchProgress | None,
    app: Application,
    *,
    credible_outlets: list[str],
    social_sources: list[str],
    source_regions: dict[str, str],
    first_run: bool,
) -> tuple[RawStory, dict[str, Any], int] | None:
    async with sem:
        t0 = time.monotonic()
        story_id: int | None = None
        try:
            is_ai = await filter_ai_tech_story(
                client,
                headline=item.headline,
                source_name=item.source_name,
                url=item.url,
                snippet=item.summary_snippet,
                db=db,
                cfg=cfg,
            )
            if is_ai is None:
                return None  # Claude call failed; try this story next fetch.
            if not is_ai:
                await asyncio.to_thread(db.mark_url_rejected, item.url)
                return None
            # Cheap pass only (summary, importance, entities). The full
            # analysis is written the first time the story is opened.
            analysis = await quick_summarise_story(
                client,
                headline=item.headline,
                source_name=item.source_name,
                url=item.url,
                snippet=item.summary_snippet,
                db=db,
                cfg=cfg,
                jargon_level=jargon_level,
            )
            if not analysis:
                return None
            cover = await asyncio.to_thread(
                resolve_cover_image, item.image_url, item.url
            )
            from bot.story_emoji import headline_emoji_for_content

            why_raw = analysis.get("why_it_matters", "")
            if isinstance(why_raw, list):
                why_text = "\n\n".join(str(p) for p in why_raw)
            else:
                why_text = str(why_raw)
            headline_emoji = headline_emoji_for_content(
                item.headline,
                str(analysis.get("summary", "")),
                why_text,
            )
            story_id = await asyncio.to_thread(
                db.insert_story,
                url=item.url,
                headline=item.headline,
                source_name=item.source_name,
                published_at=item.published_at,
                analysis=analysis,
                cover_image_url=cover,
                headline_emoji=headline_emoji,
                seen=first_run,
                credible_outlets=credible_outlets,
                social_sources=social_sources,
                analysis_done=False,
            )
            await asyncio.to_thread(
                db.refresh_story_verification,
                story_id,
                credible_outlets=credible_outlets,
                social_sources=social_sources,
                source_regions=source_regions,
            )
            await _enrich_saved_story(
                client, db, cfg, story_id=story_id, item=item, analysis=analysis
            )
            stats = app.bot_data.setdefault(
                "last_fetch_stats",
                {
                    "raw_items": 0,
                    "candidates": 0,
                    "analysed": 0,
                    "filter_rejected": 0,
                    "analysis_tasks_done": 0,
                },
            )
            stats["analysed"] = int(stats.get("analysed", 0)) + 1
            logger.info("Saved story %s: %s", story_id, item.headline[:80])
            return item, analysis, story_id
        except Exception:
            logger.exception(
                "Failed to analyse/save story: %s", item.headline[:80]
            )
            return None
        finally:
            if progress:
                progress.complete_story()
            stats = app.bot_data.get("last_fetch_stats")
            if stats is not None:
                stats["analysis_tasks_done"] = int(
                    stats.get("analysis_tasks_done", 0)
                ) + 1
            await asyncio.to_thread(
                db.record_analysis_story_duration, time.monotonic() - t0
            )


def _drop_paywalled(db: Database, raw_items: list[RawStory]) -> list[RawStory]:
    """Remove new items from free-only sources whose page is not free.

    Paywalled links are remembered as rejected so they are not checked again.
    A page that fails to load is left out this time and checked next fetch.
    """
    from news.article_text import is_free_article

    to_check = [i for i in raw_items if i.free_only]
    if not to_check:
        return raw_items
    from concurrent.futures import ThreadPoolExecutor

    known = db.known_or_rejected_urls([i.url for i in to_check])
    strict = {i.url: i.free_only == "strict" for i in to_check if i.url not in known}
    urls = sorted(strict)
    with ThreadPoolExecutor(max_workers=6) as pool:
        verdicts = dict(
            zip(urls, pool.map(is_free_article, urls, [strict[u] for u in urls]))
        )
    drop: set[str] = set()
    for url, free in verdicts.items():
        if free is None:
            drop.add(url)
        elif not free:
            db.mark_url_rejected(url)
            drop.add(url)
    return [i for i in raw_items if i.url not in drop]


def _pick_candidates(
    db: Database, raw_items: list[RawStory]
) -> tuple[list[RawStory], set[int]]:
    """New stories worth analysing, plus saved stories that gained a source."""
    skip = db.known_or_rejected_urls([i.url for i in raw_items])
    known_headlines = db.recent_headlines()
    recent_ids = db.recent_headline_ids()
    merged_story_ids: set[int] = set()
    candidates: list[RawStory] = []
    seen_urls: set[str] = set()
    for item in raw_items:
        if item.url in seen_urls or item.url in skip:
            continue
        seen_urls.add(item.url)
        merge_id = next(
            (sid for sid, known in recent_ids if headlines_similar(item.headline, known)),
            None,
        )
        if merge_id:
            if db.add_story_source(merge_id, item.source_name, item.url):
                merged_story_ids.add(merge_id)
            continue
        if is_duplicate_headline(item.headline, known_headlines):
            continue
        if any(headlines_similar(item.headline, c.headline) for c in candidates):
            continue
        candidates.append(item)
        known_headlines.append(item.headline)
    return candidates, merged_story_ids


async def _merge_same_event(
    client: AsyncAnthropic | None,
    db: Database,
    cfg: Config,
    candidates: list[RawStory],
) -> tuple[list[RawStory], dict[str, list[RawStory]], set[int]]:
    """Analyse each news event once.

    New stories about an event that is already saved become extra outlets
    for that story. New stories about the same event as each other: the
    first (newest) is analysed and the rest are added as its outlets later.
    Returns (stories to analyse, extra outlets by main URL, saved ids that
    gained an outlet). On any failure nothing is merged.
    """
    from ai.same_event import group_new_stories

    try:
        saved = await asyncio.to_thread(db.recent_stories, 48, 60)
        groups = await group_new_stories(client, candidates, saved, db=db, cfg=cfg)
    except Exception:
        logger.exception("Same-event check before analysis failed")
        groups = None
    if not groups:
        return candidates, {}, set()
    drop: set[int] = set()
    extras: dict[str, list[RawStory]] = {}
    merged: set[int] = set()
    for ids in groups:
        new_idx = sorted(int(x[1:]) for x in ids if x.startswith("N"))
        new_idx = [i for i in new_idx if i not in drop]
        saved_ids = [int(x[1:]) for x in ids if x.startswith("S")]
        if saved_ids:
            target = saved_ids[0]
            for i in new_idx:
                item = candidates[i]
                drop.add(i)
                added = await asyncio.to_thread(
                    db.add_story_source, target, item.source_name, item.url
                )
                if added:
                    merged.add(target)
                logger.info("Merged into story %s: %s", target, item.headline[:80])
        elif len(new_idx) >= 2:
            main = candidates[new_idx[0]]
            for i in new_idx[1:]:
                drop.add(i)
                extras.setdefault(main.url, []).append(candidates[i])
    kept = [c for i, c in enumerate(candidates) if i not in drop]
    if drop:
        logger.info("Same-event check: %d new stories merged, %d left", len(drop), len(kept))
    return kept, extras, merged


async def run_fetch_cycle(app: Application) -> None:
    """Fetch and analyse news. Runs are never overlapped: a run that starts
    while another is going (e.g. the 7 AM catch-up and the hourly fetch)
    is skipped."""
    lock: asyncio.Lock = app.bot_data.setdefault("fetch_lock", asyncio.Lock())
    if lock.locked():
        logger.info("Fetch already running; skipping this one")
        return
    async with lock:
        await _run_fetch_cycle(app)


async def _run_fetch_cycle(app: Application) -> None:
    cfg: Config = app.bot_data["config"]
    db: Database = app.bot_data["db"]
    client: AsyncAnthropic = app.bot_data["anthropic"]
    chat_id = cfg.telegram_chat_id

    _rss, credible_outlets, social_sources = load_sources_meta(cfg.sources_path)
    source_regions = load_source_regions(cfg.sources_path)

    progress: FetchProgress = app.bot_data.setdefault("fetch_progress", FetchProgress())
    try:
        await _shorten_saved_headlines(client, db, cfg)
    except Exception:
        logger.exception("Shortening saved headlines failed")
    cycle_t0 = time.monotonic()
    raw_items: list[RawStory] = []
    try:
        raw_items = await asyncio.to_thread(
            fetch_all_sources, cfg.sources_path, progress
        )
        cycle_seconds = time.monotonic() - cycle_t0
        await asyncio.to_thread(
            db.record_fetch_cycle,
            duration_sec=cycle_seconds,
            failing_sources=progress.failing,
            site_seconds=progress.last_site_seconds,
        )
        first_run = db.is_first_run()
        raw_items = await asyncio.to_thread(_drop_paywalled, db, raw_items)
        # Headline matching is slow-ish, so it runs off the event loop and
        # the bot keeps answering while it works.
        candidates, merged_story_ids = await asyncio.to_thread(
            _pick_candidates, db, raw_items
        )

        for story_id in merged_story_ids:
            await asyncio.to_thread(
                db.refresh_story_verification,
                story_id,
                credible_outlets=credible_outlets,
                social_sources=social_sources,
                source_regions=source_regions,
            )

        await asyncio.to_thread(
            db.refresh_all_verification,
            credible_outlets=credible_outlets,
            social_sources=social_sources,
            source_regions=source_regions,
        )

        if not candidates:
            app.bot_data["last_fetch_stats"] = {
                "raw_items": len(raw_items),
                "candidates": 0,
                "analysed": 0,
                "filter_rejected": 0,
                "analysis_tasks_done": 0,
            }
            logger.info(
                "Fetch cycle: no new items (fetched=%d)", len(raw_items)
            )
            return

        backlog_size = len(candidates)
        candidates.sort(key=lambda c: c.published_at or "", reverse=True)
        cap = FIRST_RUN_MAX_ANALYSE if first_run else MAX_ANALYSE_PER_CYCLE
        # One analysis per news event: merge same-event stories first, so
        # duplicates don't use analysis slots (or money).
        candidates, extra_outlets, merged_now = await _merge_same_event(
            client, db, cfg, candidates[: cap * 2]
        )
        for story_id in merged_now:
            await asyncio.to_thread(
                db.refresh_story_verification,
                story_id,
                credible_outlets=credible_outlets,
                social_sources=social_sources,
                source_regions=source_regions,
            )
        if not candidates:
            logger.info("Fetch cycle: all new items were merged into saved stories")
            return
        if len(candidates) > cap:
            logger.info("Limiting analysis to %d of %d new items", cap, len(candidates))
            candidates = candidates[:cap]

        logger.info("Fetch cycle: %d new items to analyse", len(candidates))

        app.bot_data["last_fetch_stats"] = {
            "raw_items": len(raw_items),
            "candidates": len(candidates),
            "analysed": 0,
            "filter_rejected": 0,
            "analysis_tasks_done": 0,
        }

        jargon_level = db.get_jargon_level()
        progress.begin_analysis(len(candidates))
        sem = asyncio.Semaphore(CLAUDE_CONCURRENCY)
        results = await asyncio.gather(
            *[
                _process_story_with_limit(
                    sem,
                    client,
                    item,
                    db,
                    cfg,
                    jargon_level,
                    progress,
                    app,
                    credible_outlets=credible_outlets,
                    social_sources=social_sources,
                    source_regions=source_regions,
                    first_run=first_run,
                )
                for item in candidates
            ],
            return_exceptions=True,
        )

        analysed: list[tuple[RawStory, dict, int]] = []
        errors = 0
        for main_item, result in zip(candidates, results):
            if isinstance(result, BaseException):
                errors += 1
                logger.error("Analyse task failed: %s", result, exc_info=result)
                continue
            if result is None:
                # Turned down as not AI/tech: its same-event stories are too.
                extras = extra_outlets.get(main_item.url) or []
                if extras and main_item.url in await asyncio.to_thread(
                    db.known_or_rejected_urls, [main_item.url]
                ):
                    for extra in extras:
                        await asyncio.to_thread(db.mark_url_rejected, extra.url)
                continue
            analysed.append(result)
            # Same-event stories from other outlets become extra links.
            item, _analysis, story_id = result
            extras = extra_outlets.get(item.url) or []
            for extra in extras:
                await asyncio.to_thread(
                    db.add_story_source, story_id, extra.source_name, extra.url
                )
            if extras:
                await asyncio.to_thread(
                    db.refresh_story_verification,
                    story_id,
                    credible_outlets=credible_outlets,
                    social_sources=social_sources,
                    source_regions=source_regions,
                )

        stats = app.bot_data["last_fetch_stats"]
        stats["filter_rejected"] = max(
            0,
            int(stats.get("analysis_tasks_done", 0)) - len(analysed),
        )
        logger.info(
            "Fetch cycle stats: fetched=%d candidates=%d saved=%d "
            "task_errors=%d tasks_done=%d",
            len(raw_items),
            len(candidates),
            len(analysed),
            errors,
            stats.get("analysis_tasks_done"),
        )

        if not analysed:
            if first_run:
                db.mark_first_run_complete()
            return

        alerts_to_send: list[int] = []

        if first_run:
            all_ids = [x[2] for x in analysed]
            db.mark_seen_ids(all_ids)
            top3_sent = db.get_setting("first_run_top3_sent") == "1"
            if not top3_sent and analysed:
                analysed.sort(
                    key=lambda x: int(x[1].get("importance", 1)), reverse=True
                )
                alerts_to_send = [x[2] for x in analysed[:3]]
                db.set_setting("first_run_top3_sent", "1")
                logger.info(
                    "First run intro: sending top %d of %d",
                    len(alerts_to_send),
                    len(all_ids),
                )
            if backlog_size <= cap:
                db.mark_first_run_complete()
                logger.info("First run backfill complete")
        else:
            for _item, analysis, story_id in analysed:
                importance = int(analysis.get("importance", 1))
                if importance < 8:
                    continue
                if in_quiet_hours(cfg):
                    db.mark_queued(story_id)
                    logger.info("Queued story %s (importance %s)", story_id, importance)
                else:
                    alerts_to_send.append(story_id)

        if alerts_to_send:
            alert_stories: list = []
            for story_id in alerts_to_send:
                story = db.get_story(story_id)
                if story:
                    alert_stories.append(story)
            if alert_stories:
                await send_story_index(
                    app,
                    chat_id=chat_id,
                    stories=alert_stories,
                    header=breaking_header(cfg.timezone),
                )
                for story_id in alerts_to_send:
                    db.mark_instant_sent(story_id)

        await check_budget_alerts(app)
    finally:
        timing = progress.timing_summary()
        if timing:
            try:
                await asyncio.to_thread(db.record_fetch_cycle_timing, timing)
            except Exception:
                logger.exception("Could not record fetch cycle timing")
        progress.finish()


async def send_daily_digest(app: Application) -> None:
    cfg: Config = app.bot_data["config"]
    db: Database = app.bot_data["db"]
    chat_id = cfg.telegram_chat_id

    queued = db.queued_stories()
    if queued:
        await send_story_index(
            app,
            chat_id=chat_id,
            stories=queued,
            header=breaking_header(cfg.timezone),
        )
        for story in queued:
            db.mark_instant_sent(story.id)

    sent_ids = {s.id for s in queued}
    # Only stories since last night's evening digest, so nothing repeats.
    since = _today_at(cfg, cfg.evening_digest_time) - timedelta(days=1)
    stories = _stories_since(db, cfg, since, exclude=sent_ids)[:14]
    if not stories:
        return
    await send_story_index(
        app,
        chat_id=chat_id,
        stories=stories,
        header=digest_header(cfg.timezone),
        limit=8,
    )


EVENING_DIGEST_LIMIT = 5


def _today_at(cfg: Config, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    now = datetime.now(ZoneInfo(cfg.timezone))
    return now.replace(hour=h, minute=m, second=0, microsecond=0)


def _stories_since(
    db: Database, cfg: Config, since: datetime, *, exclude: set[int] | None = None
) -> list[Story]:
    """Past-24h stories, best first, that came in at or after `since`."""
    exclude = exclude or set()
    pool = db.stories_for_period_report("day", cfg.timezone, 60)
    return [
        s
        for s in pool
        if s.id not in exclude
        and (ts := db.story_display_time(s, cfg.timezone)) is not None
        and ts >= since
    ]


async def send_evening_digest(app: Application) -> None:
    """Top 5 stories that arrived since this morning's digest."""
    cfg: Config = app.bot_data["config"]
    db: Database = app.bot_data["db"]
    stories = _stories_since(db, cfg, _today_at(cfg, cfg.digest_time))
    if not stories:
        logger.info("Evening digest skipped (no new stories since the morning)")
        return
    await send_story_index(
        app,
        chat_id=cfg.telegram_chat_id,
        stories=stories[: EVENING_DIGEST_LIMIT + 4],
        header=digest_header(cfg.timezone, evening=True),
        limit=EVENING_DIGEST_LIMIT,
    )


async def send_monthly_report(app: Application) -> None:
    """Runs on the last day of each month: "This Month in AI and Tech"."""
    cfg: Config = app.bot_data["config"]
    db: Database = app.bot_data["db"]
    chat_id = cfg.telegram_chat_id

    _, _, header = period_window("month", cfg.timezone)
    limit = period_limit("month")
    stories = db.stories_for_period_report("month", cfg.timezone, limit + 6)
    if not stories:
        logger.info("Monthly report skipped (no stories)")
        return
    await send_story_index(
        app,
        chat_id=chat_id,
        stories=stories,
        header=header,
        limit=limit,
    )
    logger.info("Sent monthly auto-report (%d stories)", len(stories))


async def send_weekly_report(app: Application) -> None:
    cfg: Config = app.bot_data["config"]
    db: Database = app.bot_data["db"]
    chat_id = cfg.telegram_chat_id

    start, end, header = period_window("week", cfg.timezone)
    limit = period_limit("week")
    stories = db.stories_for_period_report("week", cfg.timezone, limit + 6)
    if not stories:
        from telegram import LinkPreviewOptions

        await app.bot.send_message(
            chat_id=chat_id,
            text=format_empty_period_message(app),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return
    await send_story_index(
        app,
        chat_id=chat_id,
        stories=stories,
        header=header,
        limit=limit,
    )
    logger.info("Sent weekly auto-report (%d stories)", len(stories))
    try:
        from bot.storylines_view import send_storylines_list

        await send_storylines_list(app, chat_id)
    except Exception:
        logger.exception("Storylines for the weekly report failed")