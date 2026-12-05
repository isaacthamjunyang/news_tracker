from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

BITLY_SHORTEN = "https://api-ssl.bitly.com/v4/shorten"
IS_GD_CREATE = "https://is.gd/create.php?format=simple&url={}"
_REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; NewsTracker/1.0)",
    "Accept": "application/json, text/plain, */*",
}


def _read_http_error(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read().decode("utf-8", errors="replace")[:400]
    except Exception:
        return ""


def _fetch_bitly_short_url(original: str, token: str) -> str | None:
    payload = json.dumps({"long_url": original}).encode("utf-8")
    headers = {
        **_REQUEST_HEADERS,
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    req = urllib.request.Request(
        BITLY_SHORTEN,
        data=payload,
        method="POST",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
        link = (body.get("link") or "").strip()
        if link.startswith("http://") or link.startswith("https://"):
            return link
        logger.warning(
            "Bitly unexpected response for %s: missing link field",
            original[:80],
        )
    except urllib.error.HTTPError as exc:
        from bot import service_alerts

        service_alerts.bitly_refused(exc.code)
        logger.warning(
            "Bitly shorten failed HTTP %s for %s: %s",
            exc.code,
            original[:80],
            _read_http_error(exc),
        )
    except Exception:
        logger.exception("Bitly shorten failed for %s", original[:80])
    return None


def _fetch_isgd_short_url(original: str) -> str | None:
    encoded = urllib.parse.quote(original, safe="")
    req_url = IS_GD_CREATE.format(encoded)
    req = urllib.request.Request(req_url, headers=_REQUEST_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", errors="replace").strip()
        if body.startswith("http://") or body.startswith("https://"):
            return body
        logger.warning(
            "is.gd unexpected response for %s: %r", original[:80], body[:120]
        )
    except urllib.error.HTTPError as exc:
        logger.warning(
            "is.gd shorten failed HTTP %s for %s: %s",
            exc.code,
            original[:80],
            _read_http_error(exc),
        )
    except Exception:
        logger.exception("is.gd shorten failed for %s", original[:80])
    return None


def shorten_url(
    original: str,
    *,
    bitly_token: str | None = None,
) -> str:
    """Bitly → is.gd → full URL (no cache)."""
    url = (original or "").strip()
    if not url:
        return ""
    token = (bitly_token or "").strip()
    if token:
        short = _fetch_bitly_short_url(url, token)
        if short:
            return short
    short = _fetch_isgd_short_url(url)
    return short or url


def resolve_short_url(
    db,
    original: str,
    *,
    bitly_token: str | None = None,
) -> str:
    url = (original or "").strip()
    if not url:
        return ""
    cached = db.get_short_url(url)
    if cached and cached != url:
        return cached
    short = shorten_url(url, bitly_token=bitly_token)
    if short != url:
        db.set_short_url(url, short)
    else:
        db.clear_short_url(url)
    return short