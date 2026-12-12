"""Weekly storylines: group the week's stories into ongoing storylines (e.g. Nvidia chip sales to China)."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass
from typing import Any

logger = logging.getLogger(__name__)

STORYLINE_MODEL = "claude-sonnet-5-5"
MIN_STORIES = 3
MAX_STORYLINES = 5
WEEK_POOL = 60
CACHE_SECONDS = 60 * 60
SETTING_KEY = "storylines_last"

STORYLINE_SYSTEM = """You find ongoing storylines in a week of AI and technology news.
A storyline is one specific, developing situation followed over several stories, such as "Nvidia chip sales to China" or "EU AI Act enforcement".
Rules:
- Each storyline needs at least 3 stories that are clearly developments of the same situation. A shared company or broad topic alone is not enough.
- A story belongs to at most one storyline. Leave out stories that fit none.
- Title: 2 to 6 plain words, no punctuation at the end, at most 40 characters.
- where_it_stands: exactly 2 short plain-English sentences on where the situation stands now, based only on the stories given. No disclaimers.
- Return at most 5 storylines, the ones with the most stories first.
Respond with JSON only:
{"storylines": [{"title": "...", "ids": [1, 2, 3], "where_it_stands": "..."}]}
Use {"storylines": []} if there are none."""

STORYLINE_USER = """This week's stories (id | date | headline | summary):
{lines}"""


@dataclass
class Storyline:
    title: str
    story_ids: list[int]
    where_it_stands: str


def _story_date(story: Any, tz_name: str) -> str:
    from bot.time_display import parse_iso_local

    local = parse_iso_local(story.published_at or story.created_at or "", tz_name)
    if local is None:
        return ""
    return f"{local.day} {local.strftime('%b')}"


def _parse(data: Any, valid_ids: set[int]) -> list[Storyline]:
    if not isinstance(data, dict) or not isinstance(data.get("storylines"), list):
        return []
    used: set[int] = set()
    out: list[Storyline] = []
    for item in data["storylines"]:
        if not isinstance(item, dict):
            continue
        title = " ".join(str(item.get("title") or "").split()).rstrip(".")[:40]
        ids: list[int] = []
        for raw in item.get("ids") or []:
            try:
                sid = int(raw)
            except (TypeError, ValueError):
                continue
            if sid in valid_ids and sid not in used and sid not in ids:
                ids.append(sid)
        stands = " ".join(str(item.get("where_it_stands") or "").split())
        if not title or len(ids) < MIN_STORIES:
            continue
        used.update(ids)
        out.append(Storyline(title=title, story_ids=ids, where_it_stands=stands))
    out.sort(key=lambda s: len(s.story_ids), reverse=True)
    return out[:MAX_STORYLINES]


async def build_storylines(app: Any, *, force: bool = False) -> list[Storyline]:
    """This week's storylines; reuses a result less than an hour old."""
    import asyncio

    db = app.bot_data["db"]
    cfg = app.bot_data["config"]
    cached = app.bot_data.get("storylines_cache")
    if not force and cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]

    stories = await asyncio.to_thread(
        db.stories_for_period_report, "week", cfg.timezone, WEEK_POOL
    )
    storylines: list[Storyline] = []
    client = app.bot_data.get("anthropic")
    if client is not None and len(stories) >= MIN_STORIES:
        from ai.claude import _call_json_value

        lines = "\n".join(
            f"{s.id} | {_story_date(s, cfg.timezone)} | {(s.headline or '').strip()} | "
            f"{(s.summary or '').strip()[:250]}"
            for s in stories
        )
        data = await _call_json_value(
            client,
            model=STORYLINE_MODEL,
            system=STORYLINE_SYSTEM,
            user=STORYLINE_USER.format(lines=lines),
            max_tokens=1500,
            db=db,
            cfg=cfg,
        )
        if data is None:
            # Claude unreachable: don't remember "no storylines" for an hour.
            # Show the last saved list if there is one.
            return last_storylines(app)
        storylines = _parse(data, {int(s.id) for s in stories})

    app.bot_data["storylines_cache"] = (time.monotonic(), storylines)
    # Saved so the buttons still work after a restart.
    await asyncio.to_thread(
        db.set_setting, SETTING_KEY, json.dumps([asdict(s) for s in storylines])
    )
    return storylines


def last_storylines(app: Any) -> list[Storyline]:
    cached = app.bot_data.get("storylines_cache")
    if cached:
        return cached[1]
    raw = app.bot_data["db"].get_setting(SETTING_KEY) or "[]"
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    out: list[Storyline] = []
    for d in data if isinstance(data, list) else []:
        try:
            out.append(
                Storyline(
                    title=str(d["title"]),
                    story_ids=[int(x) for x in d["story_ids"]],
                    where_it_stands=str(d.get("where_it_stands") or ""),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out
