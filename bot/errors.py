from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from telegram import Update
from telegram.ext import ContextTypes

logger = logging.getLogger(__name__)

USER_ERROR = "Something went wrong, please try again."

Handler = Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[Any]]


async def reply_user_error(update: Update | None) -> None:
    if update is None:
        return
    try:
        if update.callback_query is not None:
            try:
                await update.callback_query.answer()
            except Exception:
                pass
            msg = update.callback_query.message
            if msg is not None:
                await msg.reply_text(USER_ERROR)
            return
        if update.message is not None:
            await update.message.reply_text(USER_ERROR)
    except Exception:
        logger.exception("Failed to send user error message")


async def answer_query(query, text: str | None = None) -> None:
    """Acknowledge a button tap without ever failing the handler.

    Telegram only accepts this within about 15 seconds of the tap. A tap that
    arrives late (for example while the bot was restarting) is rejected with
    "query is too old"; the tap should still do its job.
    """
    try:
        await query.answer(text)
    except Exception as exc:
        logger.info("Could not acknowledge button tap (%s); carrying on", exc)


def wrap_handler(handler: Handler) -> Handler:
    @functools.wraps(handler)
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            await handler(update, context)
        except Exception:
            logger.exception("Handler %s failed", handler.__name__)
            await reply_user_error(update)

    return wrapped


async def application_error_handler(
    update: object, context: ContextTypes.DEFAULT_TYPE
) -> None:
    err = context.error
    if err:
        logger.error("Application error: %s", err, exc_info=err)
    else:
        logger.exception("Application error (no exception object)")
    if isinstance(update, Update):
        await reply_user_error(update)