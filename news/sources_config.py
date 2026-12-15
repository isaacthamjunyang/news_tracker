
import yaml


def load_sources_meta(path: str) -> tuple[list[dict], list[str], list[str]]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    rss = list(data.get("rss") or [])
    credible = list(data.get("credible_outlets") or [])
    social = list(data.get("social_sources") or [])
    if not credible and rss:
        credible = [entry.get("name", "") for entry in rss if entry.get("name")]
    return rss, credible, social


def load_source_regions(path: str) -> dict[str, str]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    regions: dict[str, str] = {}
    for entry in data.get("rss") or []:
        name = entry.get("name") or ""
        region = entry.get("region") or "Other"
        if name:
            regions[name] = region
    return regions

def load_paywalled_outlets(path: str) -> list[str]:
    """Outlets that make readers subscribe (paywall or monthly article limit)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except OSError:
        return []
    return [str(x).strip() for x in data.get("paywalled_outlets") or [] if str(x).strip()]


def is_paywalled_source(source_name: str | None, paywalled: list[str]) -> bool:
    """True when the source name starts with a paywalled outlet's name
    (so "The Verge" also covers "The Verge AI")."""
    name = (source_name or "").strip().lower()
    return bool(name) and any(name.startswith(p.lower()) for p in paywalled)
