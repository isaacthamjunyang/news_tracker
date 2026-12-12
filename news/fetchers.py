import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import feedparser
import httpx
import yaml

from news.fetch_progress import FetchProgress
from news.headline_clean import clean_headline

logger = logging.getLogger(__name__)

USER_AGENT = "news_tracker/1.0 (+https://github.com/local/news_tracker)"
MAX_ITEMS_PER_FEED = 20


@dataclass
class RawStory:
    url: str
    headline: str
    source_name: str
    published_at: str | None
    summary_snippet: str | None
    image_url: str | None = None
    # Paywall check from sources.yaml: "" none, "true" skip pages marked
    # paid, "strict" keep only pages marked free.
    free_only: str = ""


def load_rss_sources(path: str) -> list[dict[str, str]]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return list(data.get("rss") or [])


def _entry_url(entry: Any) -> str | None:
    if getattr(entry, "link", None):
        return entry.link.strip()
    links = getattr(entry, "links", None) or []
    for link in links:
        if link.get("rel") == "alternate" and link.get("href"):
            return link["href"].strip()
    return None


def _entry_published(entry: Any) -> str | None:
    for attr in ("published", "updated", "created"):
        raw = getattr(entry, attr, None)
        if not raw:
            continue
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.isoformat()
        except (TypeError, ValueError, OverflowError):
            pass
    # Atom feeds give ISO dates, which feedparser also offers pre-parsed.
    for attr in ("published_parsed", "updated_parsed"):
        t = getattr(entry, attr, None)
        if not t:
            continue
        try:
            dt = datetime(*t[:6], tzinfo=timezone.utc)
            return dt.isoformat()
        except (TypeError, ValueError):
            pass
    return None


def _entry_image(entry: Any) -> str | None:
    thumbs = getattr(entry, "media_thumbnail", None) or []
    if thumbs and thumbs[0].get("url"):
        return thumbs[0]["url"].strip()
    media = getattr(entry, "media_content", None) or []
    for item in media:
        if item.get("url") and (
            not item.get("type") or str(item.get("type", "")).startswith("image")
        ):
            return item["url"].strip()
    for enc in getattr(entry, "enclosures", None) or []:
        enc_type = (enc.get("type") or "").lower()
        href = enc.get("href") or enc.get("url")
        if href and enc_type.startswith("image"):
            return href.strip()
    links = getattr(entry, "links", None) or []
    for link in links:
        ltype = (link.get("type") or "").lower()
        href = link.get("href")
        if href and ltype.startswith("image"):
            return href.strip()
    return None


def _entry_summary(entry: Any) -> str | None:
    for attr in ("summary", "description", "content"):
        val = getattr(entry, attr, None)
        if isinstance(val, list) and val:
            val = val[0].get("value")
        if val and isinstance(val, str):
            text = val.strip()
            if len(text) > 800:
                text = text[:800] + "…"
            return text
    return None


def _load_feed(url: str) -> feedparser.FeedParserDict:
    try:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=30.0,
        ) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return feedparser.parse(resp.content)
    except Exception:
        # Retry once with a plain request. feedparser.parse(url) has no
        # timeout, so a stuck site could freeze every later fetch.
        import urllib.request

        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return feedparser.parse(resp.read())


def fetch_rss_feed(source_name: str, url: str) -> tuple[list[RawStory], bool]:
    stories: list[RawStory] = []
    try:
        parsed = _load_feed(url)
        if parsed.bozo and not parsed.entries:
            logger.warning("RSS parse issue for %s: %s", source_name, parsed.bozo_exception)
            return stories, False
        for entry in parsed.entries[:MAX_ITEMS_PER_FEED]:
            link = _entry_url(entry)
            title = (getattr(entry, "title", None) or "").strip()
            if not link or not title:
                continue
            stories.append(
                RawStory(
                    url=link,
                    headline=clean_headline(title),
                    source_name=source_name,
                    published_at=_entry_published(entry),
                    summary_snippet=_entry_summary(entry),
                    image_url=_entry_image(entry),
                )
            )
    except Exception:
        logger.exception("Failed to fetch RSS from %s (%s)", source_name, url)
        return stories, False
    return stories, True


def fetch_all_sources(
    sources_path: str,
    progress: FetchProgress | None = None,
) -> list[RawStory]:
    import time as _time

    all_stories: list[RawStory] = []
    sources = [s for s in load_rss_sources(sources_path) if (s.get("url") or "").strip()]
    if progress and isinstance(progress, FetchProgress):
        progress.begin_scrape(len(sources))
    for src in sources:
        name = src.get("name") or "Unknown"
        url = (src.get("url") or "").strip()
        t0 = _time.monotonic()
        batch, ok = fetch_rss_feed(name, url)
        mode = str(src.get("free_only") or "").strip().lower()
        if mode in ("true", "strict"):
            for item in batch:
                item.free_only = mode
        elapsed = _time.monotonic() - t0
        if progress and isinstance(progress, FetchProgress):
            progress.complete_site(name, ok=ok, seconds=elapsed)
        logger.info("Fetched %d items from %s", len(batch), name)
        all_stories.extend(batch)
    return all_stories