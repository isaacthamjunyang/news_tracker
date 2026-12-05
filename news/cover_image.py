import logging
import re
from html import unescape

import httpx

from news.fetchers import USER_AGENT

logger = logging.getLogger(__name__)

_OG_IMAGE = re.compile(
    r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_OG_IMAGE_REV = re.compile(
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url)?["\']',
    re.IGNORECASE,
)
_TW_IMAGE = re.compile(
    r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)


def _first_match(html: str) -> str | None:
    for pat in (_OG_IMAGE, _OG_IMAGE_REV, _TW_IMAGE):
        m = pat.search(html)
        if m:
            return unescape(m.group(1).strip())
    return None


def resolve_cover_image(rss_image: str | None, article_url: str) -> str | None:
    if rss_image:
        return rss_image
    try:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=20.0,
        ) as client:
            resp = client.get(article_url)
            resp.raise_for_status()
            if len(resp.text) > 600_000:
                html = resp.text[:600_000]
            else:
                html = resp.text
            return _first_match(html)
    except Exception:
        logger.debug("Could not fetch og:image for %s", article_url, exc_info=True)
        return None