import re
from typing import Any

LABEL_MAX = 35  # fits one full-width button on a phone
TWO_COL_MAX = 28

STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "in",
        "at",
        "on",
        "of",
        "to",
        "for",
        "is",
        "are",
        "and",
        "or",
        "vs",
        "what",
        "who",
        "how",
        "why",
    }
)

BANNED_PATTERNS = tuple(
    re.compile(rf"\b{word}\b", re.I)
    for word in (
        "wife",
        "husband",
        "net worth",
        "age",
        "height",
        "kids",
        "children",
        "girlfriend",
        "boyfriend",
        "dating",
        "religion",
        "house",
        "salary",
        "news",
    )
)


def _topic_key(text: str) -> str:
    t = re.sub(r"[^\w\s]", " ", (text or "").lower())
    return " ".join(t.split())


def _content_words(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if w not in STOPWORDS and len(w) > 1}


def word_overlap_ratio(a: str, b: str) -> float:
    wa, wb = _content_words(a), _content_words(b)
    if not wa or not wb:
        return 0.0
    inter = len(wa & wb)
    return inter / min(len(wa), len(wb))


def is_near_duplicate(a: str, b: str, threshold: float = 0.7) -> bool:
    return word_overlap_ratio(a, b) > threshold


def fix_entity_capitalization(question: str, entities: list[dict[str, Any]]) -> str:
    out = question
    for ent in entities:
        name = (ent.get("name") or "").strip()
        if len(name) < 2:
            continue
        out = re.sub(re.escape(name), name, out, flags=re.IGNORECASE)
    return out


def normalize_question_form(question: str) -> str:
    q = (question or "").strip()
    if not q:
        return ""
    q = re.sub(r"\s+", " ", q)
    if not q.endswith("?"):
        q = q.rstrip(".") + "?"
    if q[0].islower():
        q = q[0].upper() + q[1:]
    return q


def _contains_banned(text: str) -> bool:
    for pat in BANNED_PATTERNS:
        if pat.search(text):
            return True
    return False


def source_forbidden_terms(source_name: str) -> list[str]:
    """Tokens that must not appear in follow-up questions (outlet, not story)."""
    name = (source_name or "").strip()
    if not name:
        return []
    terms: list[str] = [name]
    lowered = name.lower()
    for suffix in (
        " technology",
        " news",
        " business",
        " science",
        " insider",
    ):
        if lowered.endswith(suffix):
            short = name[: -len(suffix)].strip()
            if short:
                terms.append(short)
    for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9'.-]*", name):
        if len(word) >= 3 and word.lower() not in STOPWORDS:
            terms.append(word)
    seen: set[str] = set()
    out: list[str] = []
    for t in terms:
        key = t.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    return out


def mentions_source(text: str, source_name: str) -> bool:
    if not (source_name or "").strip():
        return False
    low = (text or "").lower()
    for term in source_forbidden_terms(source_name):
        if re.search(rf"\b{re.escape(term.lower())}\b", low):
            return True
    return False


# Words that cannot end a complete question ("...Huang to?", "...from the?").
DANGLING_END_WORDS = frozenset(
    {
        "a", "an", "the", "to", "of", "for", "in", "on", "at", "by", "with",
        "from", "into", "onto", "and", "or", "but", "as", "than", "that",
        "this", "these", "those", "its", "their", "his", "her", "our", "my",
        "your", "is", "are", "was", "were", "be", "will", "would", "can",
        "could", "should", "may", "might", "if", "about", "after", "before",
        "over", "under", "via", "per", "vs",
    }
)

_QUESTION_STARTERS = frozenset(
    {
        "what", "why", "how", "who", "whom", "whose", "which", "when", "where",
        "is", "are", "was", "were", "will", "would", "can", "could", "should",
        "do", "does", "did", "has", "have", "had", "may", "might",
    }
)


def looks_complete_question(question: str) -> bool:
    """Cheap grammar check: a real question word first, no dangling last word."""
    q = (question or "").strip()
    if not q.endswith("?") or q.count("?") != 1:
        return False
    words = re.findall(r"[A-Za-z0-9']+", q)
    if len(words) < 3:
        return False
    if words[0].lower() not in _QUESTION_STARTERS:
        return False
    last = words[-1].lower()
    if last in DANGLING_END_WORDS:
        return False
    if "…" in q or "..." in q:
        return False
    return True


def _too_long(question: str) -> bool:
    return len(question) > LABEL_MAX


def validate_question(
    question: str,
    *,
    entities: list[dict[str, Any]],
    accepted: list[str],
    source_name: str = "",
) -> str | None:
    q = normalize_question_form(fix_entity_capitalization(question, entities))
    if not q or len(q) < 6:
        return None
    if mentions_source(q, source_name):
        return None
    if _contains_banned(q):
        return None
    if not q[0].isupper() or not q.endswith("?"):
        return None
    if _too_long(q):
        return None
    if not looks_complete_question(q):
        return None
    key = _topic_key(q)
    if not key:
        return None
    for prev in accepted:
        if key == _topic_key(prev):
            return None
        if is_near_duplicate(q, prev):
            return None
    return q


def validate_questions_batch(
    raw_questions: list[str],
    *,
    entities: list[dict[str, Any]],
    existing: list[str] | None = None,
    source_name: str = "",
) -> list[str]:
    accepted = list(existing or [])
    out: list[str] = []
    for raw in raw_questions:
        ok = validate_question(
            raw, entities=entities, accepted=accepted, source_name=source_name
        )
        if ok:
            accepted.append(ok)
            out.append(ok)
    return out