from pathlib import Path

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