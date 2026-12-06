import asyncio
import logging
import re

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from ai.claude import (
    answer_digest_context_question,
    answer_follow_up_question,
    answer_general_question,
)
from ai.usage import projected_from_recent
from bot.messaging import ensure_follow_up_buttons, send_story_card
from bot.period_reports import deliver_period_report
from db.models import Database

from bot.errors import answer_query

logger = logging.getLogger(__name__)


def _authorized(update: Update, chat_id: int) -> bool:
    chat = update.effective_chat
    if chat is None:
        return False
    return chat.id == chat_id


def _authorized_callback(update: Update, chat_id: int) -> bool:
    if update.callback_query is None or update.callback_query.message is None:
        return False
    return update.callback_query.message.chat_id == chat_id


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = context.application.bot_data["config"]
    if not _authorized(update, cfg.telegram_chat_id):
        return
    await update.message.reply_text(
        "AI/Tech News Tracker is on.\n\n"
        "I fetch RSS feeds, summarise stories in plain English, and ping you "
        "when something scores 8+ out of 10.\n\n"
        "Commands: /help · /day · /week · /month · /storylines",
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = context.application.bot_data["config"]
    if not _authorized(update, cfg.telegram_chat_id):
        return
    await update.message.reply_text(
        "<b>Commands</b>\n"
        "/start — welcome\n"
        "/help — this message\n"
        "/day — top 8 stories today (summary report)\n"
        "/week — top 10 stories this week\n"
        "/month — top 12 stories this month\n"
        "/storylines — this week's ongoing storylines\n"
        "/usage — API spend this month\n\n"
        f"Automatic: morning digest at {_clock(cfg.digest_time)}, evening digest at "
        f"{_clock(cfg.evening_digest_time)}, weekly report every Sunday, monthly report "
        "on the last day of each month.\n\n"
        "Tap a number on a report for the full card. Reply to a card, or send any "
        "plain message (uses the last card you opened within 30 minutes, or answers "
        "generally).\n\n"
        f"Fetch every {cfg.fetch_every_minutes} min. "
        f"Times are {cfg.timezone}. "
        f"Quiet hours: {cfg.quiet_hours}.",
        parse_mode=ParseMode.HTML,
    )


async def usage_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = context.application.bot_data["config"]
    db: Database = context.application.bot_data["db"]
    if not _authorized(update, cfg.telegram_chat_id):
        return
    tz = cfg.timezone
    month_total = db.usage_month_total(tz)
    today = db.usage_today_total(tz)
    projected = projected_from_recent(
        month_total, db.usage_recent_daily_totals(tz), tz_name=tz
    )
    projected_text = (
        f"${projected:.2f} (based on recent days)"
        if projected is not None
        else "not enough data yet"
    )
    by_model = db.usage_month_by_model(tz)
    tavily_cost = db.usage_month_tavily(tz)
    from ai.tavily_budget import tavily_status_line, tavily_usage_warning_line

    lines = [
        "<b>API usage</b>",
        f"This month: <b>${month_total:.2f}</b> (budget ${cfg.monthly_budget_usd:.2f})",
        f"Today: ${today:.2f}",
        f"Projected month-end: {projected_text}",
        "",
        "<b>By model (this month)</b>",
    ]
    if by_model:
        for model, cost in by_model.items():
            if model == "tavily-search":
                continue
            lines.append(f"• {_esc_model(model)}: ${cost:.2f}")
    else:
        lines.append("• No Claude usage recorded yet.")
    lines.append(f"• Tavily (API cost): ${tavily_cost:.2f}")
    # Tavily's own count covers every search on the account (laptop,
    # testing, Railway); the bot's count only sees its own searches.
    from ai.tavily_budget import (
        fetch_tavily_account_usage,
        tavily_account_status_line,
    )

    account = await asyncio.to_thread(fetch_tavily_account_usage, cfg.tavily_api_key)
    if account:
        lines.append(tavily_account_status_line(*account))
    else:
        lines.append(tavily_status_line(db, cfg))
        tavily_warn = tavily_usage_warning_line(db, cfg)
        if tavily_warn:
            lines.append(f"<b>{tavily_warn}</b>")
    await update.message.reply_html(
        "\n".join(lines),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


def _clock(hhmm: str) -> str:
    """07:30 -> 7:30 AM."""
    from datetime import datetime

    from bot.time_display import format_time_12h

    try:
        return format_time_12h(datetime.strptime(hhmm.strip(), "%H:%M"))
    except ValueError:
        return hhmm


def _esc_model(name: str) -> str:
    return (
        name.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _esc(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _esc_attr(s: str) -> str:
    return _esc(s).replace('"', "&quot;")


async def day_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = context.application.bot_data["config"]
    if not _authorized(update, cfg.telegram_chat_id):
        return
    await deliver_period_report(update, context, "day")


async def week_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = context.application.bot_data["config"]
    if not _authorized(update, cfg.telegram_chat_id):
        return
    await deliver_period_report(update, context, "week")


async def month_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = context.application.bot_data["config"]
    if not _authorized(update, cfg.telegram_chat_id):
        return
    await deliver_period_report(update, context, "month")


async def full_analysis_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    cfg = context.application.bot_data["config"]
    db: Database = context.application.bot_data["db"]
    query = update.callback_query
    if query is None:
        return
    if not _authorized_callback(update, cfg.telegram_chat_id):
        await answer_query(query)
        return
    await answer_query(query)
    data = query.data or ""
    if not data.startswith("full:"):
        return
    try:
        story_id = int(data.split(":", 1)[1])
    except (ValueError, IndexError):
        return
    story = db.get_story(story_id)
    if not story:
        await query.message.reply_text("Story not found.")
        return
    await send_story_card(
        context.bot,
        app=context.application,
        chat_id=query.message.chat_id,
        story=story,
        tz_name=cfg.timezone,
        db=db,
    )


async def ask_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = context.application.bot_data["config"]
    db: Database = context.application.bot_data["db"]
    client = context.application.bot_data["anthropic"]
    tavily = context.application.bot_data.get("tavily")
    query = update.callback_query
    if query is None or query.message is None:
        return
    if not _authorized_callback(update, cfg.telegram_chat_id):
        await answer_query(query)
        return
    data = query.data or ""
    if not data.startswith("ask:"):
        return
    parts = data.split(":")
    if len(parts) != 3:
        await answer_query(query)
        return
    try:
        story_id = int(parts[1])
        btn_idx = int(parts[2])
    except ValueError:
        await answer_query(query)
        return
    await answer_query(query, "Looking that up…")
    story = db.get_story(story_id)
    if not story:
        await query.message.reply_text("Story not found.")
        return
    question = await _preset_question(context.application, story_id, story, btn_idx)
    if not question:
        await query.message.reply_text("That follow-up is no longer available.")
        return
    await _reply_with_answer(
        context.application,
        chat_id=query.message.chat_id,
        reply_to_message_id=query.message.message_id,
        db=db,
        client=client,
        tavily=tavily,
        cfg=cfg,
        question=question,
        story_id=story_id,
        story_ids=None,
    )


async def _preset_question(
    app, story_id: int, story, btn_idx: int
) -> str | None:
    db: Database = app.bot_data["db"]
    buttons = db.get_follow_up_buttons(story_id)
    if not buttons:
        from bot.messaging import ensure_follow_up_buttons

        buttons = await ensure_follow_up_buttons(app, story)
    if btn_idx < 0 or btn_idx >= len(buttons):
        return None
    return buttons[btn_idx]["question"]


TYPING_REFRESH_SECONDS = 4  # Telegram shows "typing…" for about 5 seconds.


async def _keep_typing(app, chat_id: int) -> None:
    """Show "typing…" in the chat until cancelled."""
    from telegram.constants import ChatAction

    while True:
        try:
            await app.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except Exception as exc:
            logger.info("Could not show typing indicator: %s", exc)
        await asyncio.sleep(TYPING_REFRESH_SECONDS)


async def _reply_with_answer(app, *, chat_id: int, **kwargs) -> None:
    # "typing…" stays up while the answer is worked out, so a slow answer
    # doesn't look like the bot ignored the question.
    typing = asyncio.create_task(_keep_typing(app, chat_id))
    try:
        await _write_and_send_answer(app, chat_id=chat_id, **kwargs)
    finally:
        typing.cancel()


async def _write_and_send_answer(
    app,
    *,
    chat_id: int,
    reply_to_message_id: int | None,
    db: Database,
    client,
    tavily,
    cfg,
    question: str,
    story_id: int | None,
    story_ids: list[int] | None,
) -> None:
    from ai.claude import emergency_question_answer

    jargon = db.get_jargon_level()
    answer: str | None = None
    try:
        if story_id is not None:
            story = db.get_story(story_id)
            if story:
                answer = await answer_follow_up_question(
                    client,
                    question=question,
                    headline=story.headline,
                    source_name=story.source_name,
                    url=story.url,
                    snippet=story.summary,
                    story_id=story_id,
                    tavily=tavily,
                    db=db,
                    cfg=cfg,
                    jargon_level=jargon,
                )
            else:
                answer = await answer_general_question(
                    client,
                    question=question,
                    db=db,
                    tavily=tavily,
                    cfg=cfg,
                    jargon_level=jargon,
                )
        elif story_ids:
            stories = [db.get_story(sid) for sid in story_ids]
            stories = [s for s in stories if s]
            cache_story_id = story_ids[0] if len(story_ids) == 1 else None
            if stories:
                answer = await answer_digest_context_question(
                    client,
                    question=question,
                    stories=stories,
                    story_id=cache_story_id,
                    tavily=tavily,
                    db=db,
                    cfg=cfg,
                    jargon_level=jargon,
                )
            else:
                answer = await answer_general_question(
                    client,
                    question=question,
                    db=db,
                    tavily=tavily,
                    cfg=cfg,
                    jargon_level=jargon,
                )
        else:
            answer = await answer_general_question(
                client,
                question=question,
                db=db,
                tavily=tavily,
                cfg=cfg,
                jargon_level=jargon,
            )
    except Exception:
        logger.exception("Question answer pipeline failed for: %s", question[:80])
        story = db.get_story(story_id) if story_id is not None else None
        answer = await emergency_question_answer(
            client,
            question=question,
            story=story,
            db=db,
            cfg=cfg,
            jargon_level=jargon,
        )

    if not answer:
        story = db.get_story(story_id) if story_id is not None else None
        answer = await emergency_question_answer(
            client,
            question=question,
            story=story,
            db=db,
            cfg=cfg,
            jargon_level=jargon,
        )

    from ai.claude import is_fallback_answer
    from bot import service_alerts

    if is_fallback_answer(answer) and service_alerts.claude_unavailable():
        # Claude itself is down (key or credit): say so, not "the story doesn't say".
        q = question.strip()
        if q and not q.endswith("?"):
            q = q.rstrip(".") + "?"
        answer = (
            f"<b><i>🔍 {_esc(q)}</i></b>\n\n"
            f"{_esc(service_alerts.AI_UNAVAILABLE_TEXT)}"
        )
    # Blank line between the question and the answer (also fixes older saved answers).
    answer = re.sub(r"(</i></b>)\n(?!\n)", r"\1\n\n", answer, count=1)
    await app.bot.send_message(
        chat_id=chat_id,
        text=answer,
        parse_mode=ParseMode.HTML,
        reply_to_message_id=reply_to_message_id,
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    from ai.budget import check_budget_alerts

    await check_budget_alerts(app)


async def free_text_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    cfg = context.application.bot_data["config"]
    db: Database = context.application.bot_data["db"]
    client = context.application.bot_data["anthropic"]
    tavily = context.application.bot_data.get("tavily")
    if not _authorized(update, cfg.telegram_chat_id):
        return
    msg = update.message
    if msg is None or not msg.text or msg.text.startswith("/"):
        return
    question = msg.text.strip()
    if not question:
        return

    from bot.recent_story import get_recent_story_id

    story_id: int | None = None
    story_ids: list[int] = []
    reply = msg.reply_to_message
    if reply:
        sid, sids = await asyncio.to_thread(
            db.lookup_telegram_message, msg.chat_id, reply.message_id
        )
        story_id = sid
        story_ids = sids
    else:
        recent = get_recent_story_id(context.application, msg.chat_id)
        if recent is not None:
            story_id = recent

    if story_id is not None:
        await _reply_with_answer(
            context.application,
            chat_id=msg.chat_id,
            reply_to_message_id=msg.message_id,
            db=db,
            client=client,
            tavily=tavily,
            cfg=cfg,
            question=question,
            story_id=story_id,
            story_ids=None,
        )
        return
    if story_ids:
        await _reply_with_answer(
            context.application,
            chat_id=msg.chat_id,
            reply_to_message_id=msg.message_id,
            db=db,
            client=client,
            tavily=tavily,
            cfg=cfg,
            question=question,
            story_id=None,
            story_ids=story_ids,
        )
        return

    await _reply_with_answer(
        context.application,
        chat_id=msg.chat_id,
        reply_to_message_id=msg.message_id,
        db=db,
        client=client,
        tavily=tavily,
        cfg=cfg,
        question=question,
        story_id=None,
        story_ids=None,
    )



async def bg_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = context.application.bot_data["config"]
    db: Database = context.application.bot_data["db"]
    query = update.callback_query
    if query is None or query.message is None:
        return
    if not _authorized_callback(update, cfg.telegram_chat_id):
        await answer_query(query)
        return
    data = query.data or ""
    if not data.startswith("bg:"):
        return
    try:
        story_id = int(data.split(":", 1)[1])
    except (ValueError, IndexError):
        await answer_query(query)
        return
    await answer_query(query)
    story = db.get_story(story_id)
    if not story:
        await query.message.reply_text("Story not found.")
        return

    from bot.background import format_background_message
    from bot.keyboards import background_keyboard

    slugs = db.story_topic_slugs(story_id)
    main_topic = db.primary_topic_slug(story_id) or (slugs[0] if slugs else "")
    earlier: list = []
    for slug in ([main_topic] if main_topic else []) + [
        s for s in slugs if s != main_topic
    ]:
        earlier = db.earlier_stories_for_topic(story_id, slug, limit=8)
        if earlier:
            main_topic = slug
            break

    if not main_topic or not earlier:
        await query.message.reply_html(
            "No earlier stories on this topic yet.",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return

    from bot.short_urls import resolve_short_url

    bitly = cfg.bitly_token
    article_short_urls = [
        await asyncio.to_thread(
            resolve_short_url, db, s.url, bitly_token=bitly
        )
        for s in earlier
    ]
    text = format_background_message(
        main_topic,
        earlier,
        tz_name=cfg.timezone,
        article_short_urls=article_short_urls,
    )
    msg = await query.message.reply_html(
        text,
        reply_markup=background_keyboard(earlier),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    await asyncio.to_thread(
        db.map_telegram_message,
        query.message.chat_id,
        msg.message_id,
        story_ids=[s.id for s in earlier],
    )
