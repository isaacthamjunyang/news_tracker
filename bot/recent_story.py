from __future__ import annotations

import time

from telegram.ext import Application

RECENT_CARD_TTL_SEC = 1800


def record_recent_story(app: Application, chat_id: int, story_id: int) -> None:
    store: dict = app.bot_data.setdefault("recent_story_cards", {})
    store[int(chat_id)] = {
        "story_id": int(story_id),
        "expires": time.time() + RECENT_CARD_TTL_SEC,
    }


def get_recent_story_id(app: Application, chat_id: int) -> int | None:
    store: dict = app.bot_data.get("recent_story_cards") or {}
    payload = store.get(int(chat_id))
    if not isinstance(payload, dict):
        return None
    expires = float(payload.get("expires") or 0)
    if expires <= time.time():
        store.pop(int(chat_id), None)
        return None
    try:
        return int(payload["story_id"])
    except (KeyError, TypeError, ValueError):
        store.pop(int(chat_id), None)
        return None