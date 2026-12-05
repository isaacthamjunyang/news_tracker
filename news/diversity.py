import re

GEOPOLITICAL_HINTS = re.compile(
    r"\b(sanctions?|geopolitic|export controls?|congress|senate|white house|"
    r"eu commission|regulation|tariff|war|military|taiwan|hong kong|beijing|"
    r"washington|pentagon|imda|ministry|government ban|national security|"
    r"state department|foreign ministry)\b",
    re.I,
)


def regions_for_sources(
    source_names: list[str],
    source_regions: dict[str, str],
) -> set[str]:
    regions: set[str] = set()
    for name in source_names:
        region = _match_region(name, source_regions)
        if region:
            regions.add(region)
    return regions


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().strip())


def _match_region(source_name: str, source_regions: dict[str, str]) -> str | None:
    n = _norm(source_name)
    for feed_name, region in source_regions.items():
        fn = _norm(feed_name)
        if fn in n or n in fn:
            return region
        for token in fn.split():
            if len(token) > 4 and token in n:
                return region
    return None


def coverage_note_for_regions(regions: set[str], source_count: int) -> str | None:
    if source_count < 2 or len(regions) != 1:
        return None
    region = next(iter(regions))
    return f"Coverage: only {region} outlets so far."


def is_geopolitical_text(*parts: str) -> bool:
    combined = " ".join(p for p in parts if p)
    return bool(GEOPOLITICAL_HINTS.search(combined))