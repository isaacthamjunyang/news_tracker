import json
import logging
from urllib.parse import quote

import httpx

from news.fetchers import USER_AGENT

logger = logging.getLogger(__name__)

SUGGEST_URL = "https://suggestqueries.google.com/complete/search?client=firefox&q={query}"


def google_suggest_questions(query: str, limit: int = 5) -> list[str]:
    url = SUGGEST_URL.format(query=quote(query))
    try:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=8.0,
        ) as client:
            resp = client.get(url)
            resp.raise_for_status()
            data = json.loads(resp.text)
    except Exception:
        logger.debug("Google suggest failed for %s", query, exc_info=True)
        return []
    if not isinstance(data, list) or len(data) < 2:
        return []
    suggestions = data[1]
    if not isinstance(suggestions, list):
        return []
    questions: list[str] = []
    for item in suggestions:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, list) and item:
            text = str(item[0]).strip()
        else:
            continue
        if not text or len(text) < 4:
            continue
        if not _looks_like_question(text):
            text = _to_question(text)
        if text:
            questions.append(text)
        if len(questions) >= limit:
            break
    return questions


def _looks_like_question(text: str) -> bool:
    t = text.lower().strip()
    return t.endswith("?") or t.startswith(
        ("what ", "who ", "why ", "how ", "is ", "are ", "does ", "can ")
    )


def _to_question(text: str) -> str:
    text = text.strip()
    if not text:
        return ""
    if _looks_like_question(text):
        return text if text.endswith("?") else text + "?"
    return f"What is {text}?"