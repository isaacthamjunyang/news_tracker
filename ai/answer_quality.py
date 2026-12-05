from __future__ import annotations

import re
from typing import Any

from ai.question_validate import is_near_duplicate

_COPY_SIMILARITY = 0.72


def answer_body_from_html(html: str) -> str:
    text = (html or "").strip()
    if not text:
        return ""
    parts = text.split("\n", 1)
    if len(parts) < 2:
        return ""
    return re.sub(r"<[^>]+>", "", parts[1]).strip()


def _analysis_corpus(story: Any) -> list[str]:
    if story is None:
        return []
    chunks: list[str] = []
    for attr in ("summary", "why_it_matters", "historical_parallels", "sg_angle"):
        raw = getattr(story, attr, None) or ""
        raw = str(raw).strip()
        if raw:
            chunks.append(raw)
    if getattr(story, "period_brief", None):
        chunks.append(str(story.period_brief).strip())
    return [c for c in chunks if c]


def answer_copies_stored_analysis(body: str, story: Any) -> bool:
    body = (body or "").strip()
    if not body or story is None:
        return False
    for block in _analysis_corpus(story):
        if is_near_duplicate(body, block, threshold=_COPY_SIMILARITY):
            return True
        for sent in re.split(r"(?<=[.!?])\s+", block):
            sent = sent.strip()
            if len(sent) > 20 and is_near_duplicate(body, sent, threshold=0.78):
                return True
    return False


def answer_matches_other_cached(
    body: str,
    other_bodies: list[str],
    *,
    exclude_empty: bool = True,
) -> bool:
    body = (body or "").strip()
    if not body:
        return False
    for other in other_bodies:
        other = (other or "").strip()
        if exclude_empty and not other:
            continue
        if is_near_duplicate(body, other, threshold=_COPY_SIMILARITY):
            return True
    return False


def should_regenerate_direct_answer(
    body: str,
    story: Any,
    other_cached_bodies: list[str],
) -> bool:
    return answer_copies_stored_analysis(body, story) or answer_matches_other_cached(
        body, other_cached_bodies
    )