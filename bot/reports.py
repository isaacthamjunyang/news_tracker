import asyncio
import logging
from collections.abc import Callable

from telegram import LinkPreviewOptions
from telegram.constants import ParseMode
from telegram.ext import Application

from bot.briefs import ensure_story_brief
from bot.cards import build_story_report_message
from bot.short_urls import resolve_short_url
from bot.keyboards import index_keyboard
from bot.periods import ReportHeader
from db.models import Story
from news.sources_config import is_paywalled_source, load_paywalled_outlets

logger = logging.getLogger(__name__)


def pick_free_story(group: list[Story], paywalled: list[str]) -> Story:
    """The first story in the group from a free source, else the first."""
    for story in group:
        if not is_paywalled_source(story.source_name, paywalled):
            return story
    return group[0]


async def send_story_index(
    app: Application,
    *,
    chat_id: int,
    stories: list[Story],
    header: ReportHeader,
    footer: str | Callable[[], str | None] | None = None,
    limit: int | None = None,
) -> None:
    """Send a numbered story report.

    footer may be a function: it is called right before sending, after the
    slow brief-writing step, so a progress line reflects the latest state.
    """
    if not stories:
        return
    db = app.bot_data["db"]
    cfg = app.bot_data["config"]
    bitly = cfg.bitly_token

    # Merge stories about the same event into one item, shown with one
    # link. Callers may pass a few spare stories
    # plus a limit, so merged slots are refilled.
    from ai.same_event import group_same_event

    try:
        grouped = await group_same_event(
            app.bot_data.get("anthropic"), stories, db=db, cfg=cfg
        )
    except Exception:
        logger.exception("Same-event grouping failed; showing stories separately")
        grouped = [(s, []) for s in stories]
    if limit is not None:
        grouped = grouped[:limit]
    # One link per item: when outlets are merged, show the story from a
    # free source (paywalled outlets go last), and drop the other links.
    paywalled = load_paywalled_outlets(cfg.sources_path)
    stories = [pick_free_story([main, *extras], paywalled) for main, extras in grouped]
    briefs: list[str] = []
    for story in stories:
        fresh = await asyncio.to_thread(db.get_story, story.id) or story
        try:
            brief = await ensure_story_brief(app, fresh)
        except Exception:
            logger.exception(
                "Brief generation failed for story %s, using summary",
                story.id,
            )
            brief = (fresh.summary or fresh.headline or "").strip()
        briefs.append(brief)
    article_short_urls: list[str] = []
    for story in stories:
        short = await asyncio.to_thread(
            resolve_short_url, db, story.url, bitly_token=bitly
        )
        article_short_urls.append(short)
    if callable(footer):
        footer = footer()
    chunks = build_story_report_message(
        header,
        stories,
        briefs=briefs,
        article_short_urls=article_short_urls,
        footer=footer,
    )
    keyboard = index_keyboard(stories)
    story_ids = [s.id for s in stories]
    bot = app.bot
    for i, chunk in enumerate(chunks):
        is_last = i == len(chunks) - 1
        msg = await bot.send_message(
            chat_id=chat_id,
            text=chunk,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard if is_last else None,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        await asyncio.to_thread(
            db.map_telegram_message,
            chat_id,
            msg.message_id,
            story_ids=story_ids,
        )