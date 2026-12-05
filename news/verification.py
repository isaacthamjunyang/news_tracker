import re

PRIMARY_OUTLET_HINTS = (
    "openai",
    "anthropic",
    "google ai",
    "hugging face",
    "blog",
)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().strip())


def _matches_cred(name: str, credible_outlets: list[str]) -> str | None:
    n = _norm(name)
    for cred in credible_outlets:
        c = _norm(cred)
        if not c:
            continue
        if c in n or n in c:
            return cred
        for token in c.split():
            if len(token) > 4 and token in n:
                return cred
    return None


def _is_social(name: str, social_sources: list[str]) -> bool:
    n = _norm(name)
    for src in social_sources:
        if _norm(src) in n or n in _norm(src):
            return True
    hints = ("reddit", "hackernews", "hacker news", "bluesky", "twitter", "x.com", "youtube")
    return any(h in n for h in hints)


def _has_primary_source(credible_names: set[str]) -> bool:
    for name in credible_names:
        n = _norm(name)
        if any(h in n for h in PRIMARY_OUTLET_HINTS):
            return True
    return False


def assess_story_sources(
    source_names: list[str],
    *,
    credible_outlets: list[str],
    social_sources: list[str],
) -> tuple[str, int, str]:
    unique_names = list(dict.fromkeys(source_names))
    credible_labels: set[str] = set()
    social_only = True
    non_outlet_count = 0

    for name in unique_names:
        matched = _matches_cred(name, credible_outlets)
        if matched:
            credible_labels.add(matched)
            social_only = False
        elif _is_social(name, social_sources):
            continue
        else:
            non_outlet_count += 1
            social_only = False

    n_cred = len(credible_labels)
    if n_cred >= 2:
        status = "Verified"
    elif n_cred == 1:
        status = "Partly verified"
    else:
        status = "Unverified"

    if n_cred == 0:
        if social_only and unique_names:
            status = "Unverified"
        elif non_outlet_count >= 1 and n_cred == 0:
            status = "Unverified"

    score = 3
    if n_cred >= 3:
        score = 9
    elif n_cred == 2:
        score = 8
    elif n_cred == 1:
        score = 6
    else:
        score = 3 if non_outlet_count else 2

    if _has_primary_source(credible_labels) and n_cred >= 1:
        score = min(10, score + 1)
    if n_cred == 0 and unique_names and all(
        _is_social(n, social_sources) for n in unique_names
    ):
        score = 2

    listed = unique_names[:4]
    if n_cred >= 2:
        outlets = ", ".join(listed)
        reason = f"Reported independently by {outlets}."
    elif n_cred == 1:
        reason = f"Coverage from {listed[0]} so far; no second outlet yet."
    elif unique_names and all(_is_social(n, social_sources) for n in unique_names):
        reason = "Social sources only; not confirmed by a listed news outlet."
    else:
        reason = f"Sources on file: {', '.join(listed)}."
    if _has_primary_source(credible_labels):
        if "primary" not in reason.lower():
            reason += " Includes a primary company or official blog source."

    return status, score, reason