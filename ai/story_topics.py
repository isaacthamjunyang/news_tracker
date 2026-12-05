import logging
import re
from typing import Any

from anthropic import AsyncAnthropic

logger = logging.getLogger(__name__)

HAIKU = "claude-haiku-5-5"

TAG_SYSTEM = """You assign short topic tags to AI/tech news stories.
Use only slugs from the controlled list when they fit.
Add at most one new slug only if nothing on the list applies.
New slugs: lowercase, hyphenated, 2–4 words max (e.g. quantum-computing).
Respond with JSON only."""

TAG_USER = """Headline: {headline}
Summary: {summary}

Controlled topic slugs:
{slug_list}

Return JSON:
{{"tags": ["slug1", "slug2"], "new_slug": null}}
or if nothing fits:
{{"tags": [], "new_slug": "your-slug"}}

Rules:
- 1 to 3 tags total (including a new slug if you add one).
- Prefer existing slugs.
- new_slug only when no controlled slug is a reasonable fit."""


def normalize_slug(raw: str) -> str:
    s = (raw or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


async def assign_story_topics(
    client: AsyncAnthropic | None,
    *,
    headline: str,
    summary: str,
    db: Any,
    cfg: Any = None,
) -> list[str]:
    known = db.list_story_topic_slugs()
    if not client:
        return _fallback_topics(headline, known)
    from ai.claude import _call_json

    user = TAG_USER.format(
        headline=headline,
        summary=(summary or "")[:900],
        slug_list=", ".join(known),
    )
    data = await _call_json(
        client,
        model=HAIKU,
        system=TAG_SYSTEM,
        user=user,
        max_tokens=200,
        db=db,
        cfg=cfg,
    )
    if not data:
        return _fallback_topics(headline, known)
    slugs: list[str] = []
    for t in data.get("tags") or []:
        slug = normalize_slug(str(t))
        if slug and slug in known and slug not in slugs:
            slugs.append(slug)
    new_raw = data.get("new_slug")
    if new_raw and len(slugs) < 3:
        new_slug = normalize_slug(str(new_raw))
        if new_slug and new_slug not in slugs:
            if new_slug not in known:
                db.ensure_story_topic(new_slug)
                known.append(new_slug)
            slugs.append(new_slug)
    if not slugs:
        return _fallback_topics(headline, known)
    return slugs[:3]


def _fallback_topics(headline: str, known: list[str]) -> list[str]:
    low = headline.lower()
    hits: list[str] = []
    for slug in known:
        token = slug.replace("-", " ")
        if slug in low or token in low:
            hits.append(slug)
    return hits[:3] if hits else (["open-models"] if "open-models" in known else known[:1])