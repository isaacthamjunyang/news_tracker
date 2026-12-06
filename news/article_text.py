import logging
import re

import httpx

from news.fetchers import USER_AGENT

logger = logging.getLogger(__name__)


def fetch_article_text(url: str, max_chars: int = 6000) -> str:
    try:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=25.0,
        ) as client:
            resp = client.get(url)
            resp.raise_for_status()
            html = resp.text
    except Exception:
        logger.debug("Article fetch failed for %s", url, exc_info=True)
        return ""
    if len(html) > 800_000:
        html = html[:800_000]
    text = ""
    try:
        import trafilatura

        text = trafilatura.extract(
            html,
            url=url,
            include_comments=False,
            include_tables=False,
        ) or ""
    except Exception:
        logger.debug("Trafilatura extract failed for %s", url, exc_info=True)
    if not text:
        return ""
    text = text.strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "…"
    return text

_FREE_FLAG = re.compile(r'"isAccessibleForFree"\s*:\s*"?(true|false)', re.IGNORECASE)


def is_free_article(url: str, strict: bool = False) -> bool | None:
    """Whether the page is free to read, from its isAccessibleForFree mark.
    A page with no mark counts as free, or as paid when strict. None if the
    page could not be loaded (try later)."""
    try:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=20.0,
        ) as client:
            resp = client.get(url)
            resp.raise_for_status()
            html = resp.text[:800_000]
    except Exception:
        logger.debug("Paywall check failed for %s", url, exc_info=True)
        return None
    m = _FREE_FLAG.search(html)
    if not m:
        return not strict
    return m.group(1).lower() == "true"
