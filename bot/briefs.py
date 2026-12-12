import asyncio

from telegram.ext import Application

from ai.claude import BRIEF_MAX_WORDS, generate_period_brief
from ai.postprocess import constrain_text, looks_complete_sentence, strip_stock_opener
from config import Config
from db.models import Database, Story


def _fit(text: str) -> str:
    out, _ = constrain_text(
        strip_stock_opener(text or ""), max_words=BRIEF_MAX_WORDS, max_sentences=1
    )
    return out


async def ensure_story_brief(
    app: Application,
    story: Story,
) -> str:
    if story.period_brief:
        cached = _fit(story.period_brief)
        if looks_complete_sentence(cached):
            return cached
        # A cut-off line was saved earlier ("...and Rep."): write it again.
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
    if brief:
        brief = _fit(brief)
        await asyncio.to_thread(db.set_period_brief, story.id, brief)
        return brief
    # No usable line from Claude: show the summary's first sentence, but do
    # not save it, so the next digest tries again.
    fallback = _fit(story.summary or "")
    return fallback if looks_complete_sentence(fallback, min_words=1) else ""
