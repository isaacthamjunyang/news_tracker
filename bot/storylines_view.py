"""/storylines command: the week's ongoing storylines and their timelines."""

from __future__ import annotations

import asyncio
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import Application, ContextTypes

from ai.storylines import (
    MIN_STORIES,
    Storyline,
    _story_date,
    build_storylines,
    last_storylines,
)
from bot.cards import _esc, display_headline, link_line_display
from bot.keyboards import index_keyboard
from bot.periods import period_window
from bot.short_urls import resolve_short_url
from bot.story_emoji import (
    DEFAULT_EMOJI,
    headline_emoji_for_content,
    topic_emoji_for_story,
)

from bot.errors import answer_query

logger = logging.getLogger(__name__)

FINDING = "Finding this week's storylines. Give me 1 more minute."
NONE_YET = (
    "No storylines this week yet. A storyline needs at least "
    f"{MIN_STORIES} related stories."
)
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
_BUSY_KEY = "storylines_busy"


def storyline_emoji(storyline: Storyline, stories: list) -> str:
    """Topic emoji for a storyline: the one most of its stories share."""
    counts: dict[str, int] = {}
    for story in stories:
        emoji = topic_emoji_for_story(story)
        if emoji != DEFAULT_EMOJI:
            counts[emoji] = counts.get(emoji, 0) + 1
    if counts:
        return max(counts, key=counts.get)  # ties: first story's topic wins
    return headline_emoji_for_content(storyline.title)


def _list_text(
    app: Application, storylines: list[Storyline], emojis: list[str]
) -> str:
    cfg = app.bot_data["config"]
    _, _, header = period_window("week", cfg.timezone)
    lines = [f"<b><i>Storylines this week · {_esc(header.date_line)}</i></b>", ""]
    for i, (s, emoji) in enumerate(zip(storylines, emojis), 1):
        n = len(s.story_ids)
        lines.append(f"<b>{i}. {emoji} {_esc(s.title)}</b>")
        lines.append(f"({n} {'story' if n == 1 else 'stories'})")
        lines.append("")
    lines.append("Tap a number to see how that storyline developed.")
    return "\n".join(lines)


def _list_keyboard(storylines: list[Storyline]) -> InlineKeyboardMarkup:
    # Numbered buttons, like the digests: long titles get cut off on a phone.
    buttons = [
        InlineKeyboardButton(str(i), callback_data=f"sl:{i - 1}")
        for i in range(1, len(storylines) + 1)
    ]
    return InlineKeyboardMarkup([buttons[j : j + 5] for j in range(0, len(buttons), 5)])


def _storyline_emojis(app: Application, storylines: list[Storyline]) -> list[str]:
    db = app.bot_data["db"]
    out: list[str] = []
    for s in storylines:
        stories = [st for st in (db.get_story(sid) for sid in s.story_ids) if st]
        out.append(storyline_emoji(s, stories))
    return out


async def send_storylines_list(
    app: Application, chat_id: int, *, status_message_id: int | None = None
) -> None:
    """Build (or reuse) this week's storylines and show the list."""
    storylines = await build_storylines(app)
    if storylines:
        emojis = await asyncio.to_thread(_storyline_emojis, app, storylines)
        text = _list_text(app, storylines, emojis)
    else:
        text = NONE_YET
    markup = _list_keyboard(storylines) if storylines else None
    if status_message_id is not None:
        try:
            await app.bot.delete_message(chat_id=chat_id, message_id=status_message_id)
        except Exception as exc:
            logger.warning("Could not delete storylines status message: %s", exc)
    await app.bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
        link_preview_options=NO_PREVIEW,
    )


async def storylines_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    cfg = app.bot_data["config"]
    chat = update.effective_chat
    if chat is None or chat.id != cfg.telegram_chat_id or update.message is None:
        return
    busy: set[int] = app.bot_data.setdefault(_BUSY_KEY, set())
    if chat.id in busy:
        return  # Already on its way; don't send another message.
    busy.add(chat.id)
    status = await update.message.reply_text(FINDING, link_preview_options=NO_PREVIEW)

    async def run() -> None:
        try:
            await send_storylines_list(
                app, chat.id, status_message_id=status.message_id
            )
        except Exception:
            logger.exception("/storylines failed")
            try:
                await app.bot.edit_message_text(
                    chat_id=chat.id,
                    message_id=status.message_id,
                    text="Something went wrong, please try again.",
                )
            except Exception:
                pass
        finally:
            busy.discard(chat.id)

    app.create_task(run(), name=f"storylines-{chat.id}")


async def storyline_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    cfg = app.bot_data["config"]
    db = app.bot_data["db"]
    query = update.callback_query
    if query is None or query.message is None:
        return
    if query.message.chat_id != cfg.telegram_chat_id:
        await answer_query(query)
        return
    try:
        idx = int((query.data or "").split(":", 1)[1])
    except (ValueError, IndexError):
        await answer_query(query)
        return
    storylines = await asyncio.to_thread(last_storylines, app)
    if idx < 0 or idx >= len(storylines):
        await answer_query(query, "That list is out of date. Type /storylines again.")
        return
    await answer_query(query)
    storyline = storylines[idx]
    stories = [await asyncio.to_thread(db.get_story, sid) for sid in storyline.story_ids]
    stories = [s for s in stories if s]
    if not stories:
        await query.message.reply_text("Those stories are no longer available.")
        return
    stories.sort(key=lambda s: s.published_at or s.created_at or "")  # oldest first

    lines = [f"<b><i>🧵 {_esc(storyline.title)}</i></b>", ""]
    for i, story in enumerate(stories, 1):
        short = await asyncio.to_thread(
            resolve_short_url, db, story.url, bitly_token=cfg.bitly_token
        )
        date = _story_date(story, cfg.timezone)
        lines.append(f"{i}. <b>{_esc(date)}</b> · {_esc(display_headline(story))}")
        link = link_line_display(short)
        if link:
            lines.append(link)
        lines.append("")
    if storyline.where_it_stands:
        lines.extend(
            ["<b><i>📍 Where it stands now</i></b>", "", _esc(storyline.where_it_stands)]
        )
    msg = await query.message.reply_html(
        "\n".join(lines).strip(),
        reply_markup=index_keyboard(stories),
        link_preview_options=NO_PREVIEW,
    )
    await asyncio.to_thread(
        db.map_telegram_message,
        query.message.chat_id,
        msg.message_id,
        story_ids=[s.id for s in stories],
    )
