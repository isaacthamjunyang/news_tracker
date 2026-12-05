import re
from difflib import SequenceMatcher

_STOP = re.compile(
    r"\b(the|a|an|and|or|to|in|on|for|of|with|by|from|as|is|at)\b", re.I
)


def normalize_headline(h: str) -> str:
    h = h.lower().strip()
    h = re.sub(r"[^\w\s]", " ", h)
    h = _STOP.sub(" ", h)
    return re.sub(r"\s+", " ", h).strip()


def headlines_similar(a: str, b: str, threshold: float = 0.82) -> bool:
    na, nb = normalize_headline(a), normalize_headline(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    return SequenceMatcher(None, na, nb).ratio() >= threshold


def is_duplicate_headline(
    headline: str, known: list[str], threshold: float = 0.82
) -> bool:
    for h in known:
        if headlines_similar(headline, h, threshold):
            return True
    return False