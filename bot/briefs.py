import asyncio

from telegram.ext import Application

from ai.claude import BRIEF_MAX_WORDS, generate_period_brief
from ai.postprocess import constrain_text, strip_stock_opener
from config import Config
from db.models import Database, Story


async def ensure_story_brief(
    app: Application,
    story: Story,
) -> str:
    if story.period_brief:
        brief, _ = constrain_text(
            strip_stock_opener(story.period_brief),
            max_words=BRIEF_MAX_WORDS,
            max_sentences=1,
        )
        return brief
    cfg: Config = app.bot_data["config"]
    db: Database = app.bot_data["db"]
    client = app.bot_data["anthropic"]
    brief = await generate_period_brief(
        client,
        headline=story.headline,
        source_name=story.source_name,
        summary=story.summary,
        why_it_matters=story.why_it_matters,
        db=db,
        cfg=cfg,
        jargon_level=db.get_jargon_level(),
    )
    if not brief:
        brief = story.summary or story.headline
    brief, _ = constrain_text(
        strip_stock_opener(brief), max_words=BRIEF_MAX_WORDS, max_sentences=1
    )
    await asyncio.to_thread(db.set_period_brief, story.id, brief)
    return brief