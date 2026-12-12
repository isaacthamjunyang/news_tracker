import re
from typing import Any

BANNED_RE = re.compile(
    r"only (have|has) the headline|headline.?only|missing details|unconfirmed specifics|"
    r"without the article|treat as unconfirmed|source is unclear|limited information|"
    r"we only have|not enough (detail|information)|snippet (is )?thin",
    re.I,
)

WATCH_RE = re.compile(
    r"\b(what to watch|watch for|questions to watch|keep an eye on|"
    r"worth watching|monitor for)\b",
    re.I,
)

AUTHOR_RE = re.compile(
    r"\b(author|journalist|reporter|writes for|byline)\b",
    re.I,
)

SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
_PARAGRAPH_NL_RE = re.compile(r"\s*\n+\s*")


def normalize_paragraph(text: str) -> str:
    return _PARAGRAPH_NL_RE.sub(" ", (text or "").strip())


# Words ending in a full stop that almost never end a sentence. Splitting on
# every ". " cut digest lines to "...at the FBI, and Rep." or just "Sen.".
_ABBREVIATIONS = frozenset(
    """
    rep reps sen sens gov govt pres rev hon amb sec gen lt col maj capt cmdr
    adm sgt cpl mr mrs ms dr prof st mt ft jr sr inc corp co ltd llc plc bros
    dept univ assn vs v no nos fig approx est jan feb mar apr jun jul aug sep
    sept oct nov dec mon tue tues wed thu thur thurs fri sat sun
    """.split()
)
_TITLES = frozenset(
    "rep reps sen sens gov pres rev hon amb sec gen lt col maj capt cmdr adm "
    "sgt cpl mr mrs ms dr prof st mt".split()
)
# Dotted short forms such as U.S., U.K., e.g., i.e., a.m., Ph.D.
_DOTTED_RE = re.compile(r"^(?:[A-Za-z]{1,2}\.){2,}$")
_INITIAL_RE = re.compile(r"^[A-Z]\.$")


def _ends_with_abbreviation(chunk: str) -> bool:
    """True when the last word of chunk is an abbreviation, not a sentence end."""
    words = chunk.rstrip().split()
    if not words:
        return False
    last = words[-1].lstrip("(\"'“‘[")
    if not last.endswith("."):
        return False
    if _DOTTED_RE.match(last) or _INITIAL_RE.match(last):
        return True
    return last[:-1].lower() in _ABBREVIATIONS


def _sentences(text: str) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    out: list[str] = []
    buf = ""
    for part in SENT_SPLIT.split(text):
        part = part.strip()
        if not part:
            continue
        buf = f"{buf} {part}" if buf else part
        if not _ends_with_abbreviation(buf):
            out.append(buf)
            buf = ""
    if buf:
        out.append(buf)
    return out


def looks_complete_sentence(text: str, *, min_words: int = 8) -> bool:
    """A digest line that reads as a whole sentence, not a cut-off fragment."""
    text = (text or "").strip()
    if not text or not text.endswith((".", "!", "?", '."', ".”")):
        return False
    if count_words(text) < min_words:
        return False
    # A title or initial at the end ("...and Rep.", "Sen.") means the line was
    # cut before the name. "...in the U.S." is a fine ending.
    last = text.split()[-1].lstrip("(\"'“‘[")
    return not (_INITIAL_RE.match(last) or last[:-1].lower() in _TITLES)


def limit_sentences(text: str, max_sentences: int) -> str:
    sents = _sentences(text)
    if len(sents) <= max_sentences:
        return text.strip()
    return " ".join(sents[:max_sentences])


def count_sentences_in_text(text: str) -> int:
    return len(_sentences((text or "").strip()))


def limit_lines(text: str, max_lines: int) -> str:
    text = sanitize_user_text((text or "").strip())
    if not text:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) <= 1:
        lines = _sentences(text)
    return "\n".join(lines[:max_lines])


def strip_watch_language(text: str) -> str:
    if not text:
        return ""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    kept: list[str] = []
    for para in paragraphs:
        if WATCH_RE.search(para):
            sents = [s for s in _sentences(para) if not WATCH_RE.search(s)]
            if sents:
                kept.append(" ".join(sents))
            continue
        sents = [s for s in _sentences(para) if not WATCH_RE.search(s)]
        if sents:
            kept.append(" ".join(sents))
    return "\n\n".join(kept)


def sanitize_user_text(text: str) -> str:
    if not text:
        return ""
    if BANNED_RE.search(text):
        lines = []
        for line in text.splitlines():
            if not BANNED_RE.search(line):
                lines.append(line)
        text = "\n".join(lines)
    return text.strip()


def first_sentence(text: str) -> str:
    sents = _sentences(text)
    return sents[0] if sents else (text or "").strip()


def normalize_historical_events(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        events = raw
    elif isinstance(raw, str) and raw.strip():
        return [{"event_name": "Past context", "year": "", "summary": raw.strip()}]
    else:
        return []
    out: list[dict[str, Any]] = []
    for item in events[:6]:
        if not isinstance(item, dict):
            continue
        name = (item.get("event_name") or item.get("name") or "").strip()
        if not name:
            continue
        out.append(
            {
                "event_name": name,
                "year": str(item.get("year") or "").strip(),
                "summary": (item.get("summary") or item.get("description") or "").strip(),
            }
        )
    return out[:6]


WORD_RE = re.compile(r"\b[\w']+\b", re.UNICODE)


def count_words(text: str) -> int:
    return len(WORD_RE.findall(text or ""))


def trim_to_word_limit(text: str, max_words: int) -> str:
    text = normalize_paragraph(sanitize_user_text(text or ""))
    if max_words <= 0:
        return ""
    if count_words(text) <= max_words:
        return text
    sents = _sentences(text)
    kept: list[str] = []
    for sent in sents:
        trial = " ".join(kept + [sent])
        if count_words(trial) <= max_words:
            kept.append(sent)
        else:
            break
    if kept:
        return " ".join(kept)
    # The first sentence alone is too long. A somewhat long but complete
    # sentence beats a cut one: cutting at a comma left half-sentences like
    # "says a verified proof of the Riemann hypothesis, a famous problem."
    first = sents[0] if sents else text
    if count_words(first) <= max_words * 2:
        return first
    clause = _cut_at_clause(first, max_words)
    if clause:
        return clause
    tokens = first.split()
    chunk = " ".join(tokens[:max_words]).rstrip(",;:")
    if chunk and not chunk.endswith((".", "!", "?")):
        chunk += "."
    return chunk


_CLAUSE_BREAK = re.compile(r"\s*(?:[,;:]|\s[-–—])\s+")


def _cut_at_clause(sentence: str, max_words: int) -> str:
    """Longest prefix that ends at a comma/semicolon/dash and fits max_words."""
    best = ""
    for m in _CLAUSE_BREAK.finditer(sentence):
        prefix = sentence[: m.start()].strip()
        n = count_words(prefix)
        if n > max_words:
            break
        if n >= max(4, max_words // 3):
            best = prefix
    if not best:
        return ""
    return best.rstrip(".,;:") + "."


def constrain_text(
    text: str,
    *,
    max_words: int,
    max_sentences: int | None = None,
) -> tuple[str, bool]:
    """Normalize, optionally cap sentences, trim if over max_words. Returns (text, was_over_before_trim)."""
    out = normalize_paragraph(sanitize_user_text(text or ""))
    if max_sentences is not None:
        out = limit_sentences(out, max_sentences)
    over = count_words(out) > max_words
    if over:
        out = trim_to_word_limit(out, max_words)
    return out, over


_STOCK_OPENER_RE = re.compile(
    r"^\s*(?:this|the|that)\s+(?:story\s+|news\s+|development\s+|move\s+)?"
    r"(?:matters|is\s+important|is\s+significant)\s+because\s+",
    re.IGNORECASE,
)


def strip_stock_opener(text: str) -> str:
    """Drop a fixed 'This (story) matters because' opener and recapitalise."""
    out = _STOCK_OPENER_RE.sub("", text or "", count=1)
    if out != (text or "") and out:
        out = out[0].upper() + out[1:]
    return out


def filter_entities(entities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in entities or []:
        # Claude occasionally returns plain strings instead of objects.
        if isinstance(raw, str):
            raw = {"name": raw}
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name or len(name) < 2:
            continue
        bio = str(raw.get("short_bio") or "").strip()
        if AUTHOR_RE.search(name) or AUTHOR_RE.search(bio):
            continue
        kind = str(raw.get("kind") or raw.get("type") or "thing").lower()
        if kind in ("person", "people"):
            kind = "person"
        else:
            kind = "thing"
        out.append(
            {
                "name": name,
                "kind": kind,
                "short_bio": bio,
            }
        )
    return out[:4]


GENERIC_SG_RE = re.compile(
    r"\b(singapore (may|might|could|should)|readers in singapore|"
    r"worth noting for singapore|relevant to singapore\b(?!\s+(government|regulator|mas|imda|grab|sea\b)))",
    re.I,
)


def is_specific_sg_angle(text: str | None) -> bool:
    if not text or not str(text).strip():
        return False
    raw = str(text).strip()
    low = raw.lower()
    if "singapore" not in low and "🇸🇬" not in raw:
        return False
    if GENERIC_SG_RE.search(raw):
        return False
    if len(raw) < 50:
        return False
    return True