import asyncio
import logging

from telegram import Bot, LinkPreviewOptions
from telegram.ext import Application

from ai.followup import MAX_BUTTONS, ensure_preset_follow_up_buttons
from ai.question_validate import LABEL_MAX
from bot.cards import format_story_card, parse_historical_parallels, split_messages
from bot.short_urls import resolve_short_url
from bot.keyboards import followup_keyboard
from db.models import Database, Story

logger = logging.getLogger(__name__)


def link_preview_for(story: Story) -> LinkPreviewOptions:
    if not story.cover_image_url:
        return LinkPreviewOptions(is_disabled=True)
    return LinkPreviewOptions(
        is_disabled=False,
        url=story.cover_image_url,
        prefer_large_media=True,
        show_above_text=True,
    )


async def ensure_follow_up_buttons(app: Application, story: Story) -> list[dict[str, str]]:
    # Messages are handled at the same time, so two taps on one story could
    # each make a different set of buttons. One lock per story stops that.
    locks: dict[int, asyncio.Lock] = app.bot_data.setdefault("button_locks", {})
    lock = locks.setdefault(story.id, asyncio.Lock())
    async with lock:
        return await _ensure_follow_up_buttons(app, story)


async def _ensure_follow_up_buttons(app: Application, story: Story) -> list[dict[str, str]]:
    db: Database = app.bot_data["db"]
    cached = db.get_follow_up_buttons(story.id)
    # Saved questions are reused, even an empty set, so a story whose
    # questions all failed checks isn't rewritten (and paid for) on every
    # open. Questions saved before the phone-width limit are rewritten.
    if db.follow_up_buttons_saved(story.id) and all(
        len(b.get("label", "")) <= LABEL_MAX for b in cached
    ):
        return cached[:MAX_BUTTONS]
    client = app.bot_data.get("anthropic")
    cfg = app.bot_data["config"]
    entities = db.entities_for_story(story.id)
    raw = [
        {
            "name": e.name,
            "kind": "person" if e.type == "person" else "thing",
            "short_bio": e.short_bio,
        }
        for e in entities
    ]
    buttons = await ensure_preset_follow_up_buttons(
        client,
        headline=story.headline,
        source_name=story.source_name,
        entities_raw=raw,
        summary=story.summary or "",
        db=db,
        cfg=cfg,
    )
    await asyncio.to_thread(db.set_follow_up_buttons, story.id, buttons)
    if not buttons:
        logger.warning("Story %s has no follow-up buttons that passed checks", story.id)
    return buttons


class FullAnalysisFailed(RuntimeError):
    """The full analysis could not be written; the tap can be retried."""


async def ensure_full_analysis(app: Application, story: Story) -> Story:
    """Write the full analysis the first time a story is opened, then reuse it.

    Fetching only saves a short summary; the expensive write-up happens here,
    once per story, and is stored in the database.
    """
    if story.analysis_done:
        return story
    locks: dict[int, asyncio.Lock] = app.bot_data.setdefault("analysis_locks", {})
    lock = locks.setdefault(story.id, asyncio.Lock())
    async with lock:
        db: Database = app.bot_data["db"]
        fresh = await asyncio.to_thread(db.get_story, story.id) or story
        if fresh.analysis_done:
            return fresh
        from ai.budget import check_budget_alerts, effective_analysis_model
        from ai.claude import analyse_story

        cfg = app.bot_data["config"]
        analysis = await analyse_story(
            app.bot_data["anthropic"],
            headline=fresh.headline,
            source_name=fresh.source_name,
            url=fresh.url,
            snippet=fresh.summary,
            analysis_model=await effective_analysis_model(db, cfg),
            db=db,
            cfg=cfg,
            jargon_level=db.get_jargon_level(),
        )
        if not analysis:
            raise FullAnalysisFailed(f"story {fresh.id}")
        await asyncio.to_thread(db.save_full_analysis, fresh.id, analysis)
        try:
            await check_budget_alerts(app)
        except Exception:
            logger.exception("Budget check after analysis failed")
        return await asyncio.to_thread(db.get_story, fresh.id) or fresh


async def _keep_typing(bot: Bot, chat_id: int) -> None:
    from telegram.constants import ChatAction

    while True:
        try:
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except Exception as exc:
            logger.info("Could not show typing indicator: %s", exc)
        await asyncio.sleep(4)


async def send_story_card(
    bot: Bot,
    *,
    app: Application,
    chat_id: int,
    story: Story,
    tz_name: str,
    db: Database,
    disable_preview: bool = False,
) -> None:
    if not story.analysis_done:
        # First open: "typing…" shows while the full analysis is written.
        typing = asyncio.create_task(_keep_typing(bot, chat_id))
        try:
            story = await ensure_full_analysis(app, story)
            # Cached, so the call further down returns at once.
            await ensure_follow_up_buttons(app, story)
        finally:
            typing.cancel()
    cfg = app.bot_data["config"]
    bitly = cfg.bitly_token
    article_short = await asyncio.to_thread(
        resolve_short_url, db, story.url, bitly_token=bitly
    )
    parsed = parse_historical_parallels(story.historical_parallels)
    event_url = (parsed or {}).get("url") if parsed else None
    event_short: str | None = None
    if event_url:
        event_short = await asyncio.to_thread(
            resolve_short_url, db, str(event_url), bitly_token=bitly
        )
    text = format_story_card(
        story,
        tz_name,
        article_short_url=article_short,
        event_short_url=event_short,
    )
    preview = (
        LinkPreviewOptions(is_disabled=True)
        if disable_preview
        else link_preview_for(story)
    )
    buttons = await ensure_follow_up_buttons(app, story)
    show_background = await asyncio.to_thread(
        db.has_earlier_shared_topic, story.id
    )
    markup = followup_keyboard(
        story.id, buttons, show_background=show_background
    )
    chunks = split_messages(text)
    for i, chunk in enumerate(chunks):
        is_last = i == len(chunks) - 1
        msg = await bot.send_message(
            chat_id=chat_id,
            text=chunk,
            parse_mode="HTML",
            link_preview_options=preview if i == 0 else LinkPreviewOptions(is_disabled=True),
            reply_markup=markup if is_last and markup else None,
        )
        await asyncio.to_thread(
            db.map_telegram_message,
            chat_id,
            msg.message_id,
            story_id=story.id,
        )
    from bot.recent_story import record_recent_story

    record_recent_story(app, chat_id, story.id)