import json
import logging
from urllib.parse import quote_plus

import httpx

from news.fetchers import USER_AGENT

logger = logging.getLogger(__name__)

WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_SEARCH = "https://en.wikipedia.org/wiki/Special:Search?search={query}"


def find_event_url(
    _client_unused=None,
    *,
    event_name: str,
    year: int | str,
    db=None,
    tz_name: str = "Asia/Singapore",
) -> str:
    del db, tz_name
    query = f"{event_name} {year}".strip()
    search = quote_plus(query)
    fallback = WIKI_SEARCH.format(query=search)
    try:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=10.0,
        ) as client:
            resp = client.get(
                WIKI_API,
                params={
                    "action": "opensearch",
                    "search": query,
                    "limit": 1,
                    "namespace": 0,
                    "format": "json",
                },
            )
            resp.raise_for_status()
            data = json.loads(resp.text)
    except Exception:
        logger.debug("Wikipedia opensearch failed for %s", query, exc_info=True)
        return fallback
    if isinstance(data, list) and len(data) >= 4:
        urls = data[3]
        if isinstance(urls, list) and urls and isinstance(urls[0], str):
            return urls[0]
        titles = data[1]
        if isinstance(titles, list) and titles and isinstance(titles[0], str):
            title = titles[0].replace(" ", "_")
            return f"https://en.wikipedia.org/wiki/{title}"
    return fallback