from ai.postprocess import (
    constrain_text,
    count_sentences_in_text,
    count_words,
    normalize_paragraph,
    sanitize_user_text,
)

ANSWER_MAX_WORDS = 80
ANSWER_MAX_SENTENCES = 4


def _esc(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def answer_body_over_limit(text: str) -> bool:
    body = normalize_paragraph(sanitize_user_text(text or ""))
    if not body:
        return False
    return (
        count_words(body) > ANSWER_MAX_WORDS
        or count_sentences_in_text(body) > ANSWER_MAX_SENTENCES
    )


def prepare_answer_body(text: str) -> str:
    body, _ = constrain_text(
        text,
        max_words=ANSWER_MAX_WORDS,
        max_sentences=ANSWER_MAX_SENTENCES,
    )
    return body


def format_question_answer_html(question: str, answer_body: str) -> str:
    q = (question or "").strip()
    if q and not q.endswith("?"):
        q = q.rstrip(".") + "?"
    body = prepare_answer_body(answer_body)
    return f"<b><i>🔍 {_esc(q)}</i></b>\n\n{_esc(body)}"


def cached_answer_usable(html: str | None) -> bool:
    if not (html or "").strip():
        return False
    parts = html.strip().split("\n", 1)
    return len(parts) > 1 and bool(parts[1].strip())