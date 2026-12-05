from __future__ import annotations

import re

_ATTRIBUTION_TAIL = re.compile(
    r"\s*[-–—]\s*"
    r"(sources?|reuters|associated press|ap news|bloomberg|afp|"
    r"report|reports|journal|staff)\s*$",
    re.IGNORECASE,
)
_STUCK_DASH_ATTRIB = re.compile(
    r"(\w)-\s*(sources?|reuters|source|reports?)\s*$",
    re.IGNORECASE,
)


def clean_headline(headline: str) -> str:
    """Remove trailing wire attributions and fix missing space before dash."""
    h = (headline or "").strip()
    if not h:
        return ""
    h = re.sub(r"\s+", " ", h)
    for _ in range(3):
        prev = h
        h = _STUCK_DASH_ATTRIB.sub(r"\1", h)
        h = _ATTRIBUTION_TAIL.sub("", h).strip()
        if h == prev:
            break
    return h.strip()