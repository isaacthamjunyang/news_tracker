import logging
from typing import Any

from typing import TYPE_CHECKING

from tavily import TavilyClient

from ai.usage import log_tavily_usage

if TYPE_CHECKING:
    from db.models import Database

logger = logging.getLogger(__name__)

SNIPPET_THIN_CHARS = 120


def make_tavily_client(api_key: str) -> TavilyClient | None:
    if not api_key:
        return None
    return TavilyClient(api_key=api_key)


def needs_enrichment(snippet: str | None) -> bool:
    return not snippet or len(snippet.strip()) < SNIPPET_THIN_CHARS


def tavily_enrich(
    client: TavilyClient | None,
    *,
    headline: str,
    url: str,
    db: Database | None = None,
    tz_name: str = "Asia/Singapore",
) -> str:
    if not client:
        return ""
    try:
        response: dict[str, Any] = client.search(
            query=headline,
            max_results=4,
            search_depth="basic",
        )
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        if status is None:
            resp = getattr(exc, "response", None)
            status = getattr(resp, "status_code", None)
        logger.warning(
            "Tavily search failed status=%s type=%s query=%s",
            status,
            type(exc).__name__,
            headline[:80],
        )
        from bot import service_alerts

        service_alerts.tavily_refused(status)
        return ""
    if db:
        log_tavily_usage(db, tz_name=tz_name)
        from bot import service_alerts

        service_alerts.tavily_after_search(db)
    blocks: list[str] = []
    for hit in response.get("results") or []:
        title = (hit.get("title") or "").strip()
        content = (hit.get("content") or "").strip()
        hit_url = (hit.get("url") or "").strip()
        if not content:
            continue
        if len(content) > 500:
            content = content[:500] + "…"
        blocks.append(f"- {title}\n  {content}\n  {hit_url}")
    if response.get("answer"):
        ans = str(response["answer"]).strip()
        if ans:
            blocks.insert(0, f"Summary from search: {ans}")
    if not blocks:
        logger.info("Tavily returned no usable results for: %s", headline[:80])
    return "\n".join(blocks)