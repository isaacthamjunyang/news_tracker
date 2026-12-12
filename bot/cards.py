import json
import re
from typing import Any

from ai.postprocess import (
    constrain_text,
    is_specific_sg_angle,
    looks_complete_sentence,
    normalize_paragraph,
)
from bot.periods import ReportHeader
from bot.story_emoji import topic_emoji_for_story
from bot.time_display import format_date_day_month_year, parse_iso_local
from db.models import Story
from news.headline_clean import clean_headline

MAX_LEN = 4096

REPORT_EXPLANATION_WORDS = 30
CARD_WHAT_WORDS = 30
CARD_WHY_WORDS = 60
CARD_WHY_SENTENCES = 5
CARD_HISTORY_WORDS = 20
CARD_SG_WORDS = 30

_LEGACY_HISTORICAL_LINK = re.compile(
    r'<a href="([^"]+)">([^<]+)</a>\s*(.*)',
    re.DOTALL,
)


def format_report_header(header: ReportHeader) -> str:
    line = f"{header.title} · {header.date_line}"
    return f"<b><i>{_esc(line)}</i></b>"


def link_line_display(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    return f"➡️ {_esc(url)}"


def _fmt_date(iso: str | None, tz_name: str) -> str:
    local = parse_iso_local(iso or "", tz_name) if iso else None
    if local is None:
        return "date unknown"
    return format_date_day_month_year(local)


def display_headline(story: Story) -> str:
    short = (getattr(story, "short_headline", None) or "").strip()
    return short or clean_headline(story.headline)


def _headline_html(
    headline: str, *, emoji: str, index: int | None = None
) -> str:
    title = _esc(clean_headline(headline))
    if index is not None:
        return f"<b>{index}. {emoji} {title}</b>"
    return f"<b>{emoji} {title}</b>"


def _card_headline(story: Story) -> str:
    return _headline_html(
        display_headline(story), emoji=topic_emoji_for_story(story)
    )


def _italic_source_date_line(story: Story, tz_name: str) -> str:
    line = f"{story.source_name} · {_fmt_date(story.published_at, tz_name)}"
    return f"<i>{_esc(line)}</i>"


def report_teaser(story: Story, *, brief: str | None = None) -> str:
    source = (brief or "").strip() or (story.summary or "").strip() or story.headline
    text, _ = constrain_text(source, max_words=REPORT_EXPLANATION_WORDS, max_sentences=1)
    if not looks_complete_sentence(text, min_words=1):
        return ""  # never show a cut-off fragment under the headline
    return _esc(text)


def format_story_report_block(
    index: int,
    story: Story,
    *,
    brief: str | None = None,
    article_short_url: str | None = None,
    extra_short_urls: list[str] | None = None,
) -> str:
    emoji = topic_emoji_for_story(story)
    headline = _headline_html(display_headline(story), emoji=emoji, index=index)
    # Empty line between the bold headline and its one-sentence summary.
    teaser = report_teaser(story, brief=brief)
    body = [teaser] if teaser else []
    link = link_line_display(article_short_url or story.url)
    if link:
        body.append(link)
    # Other outlets covering the same event: one link per line, no label.
    for url in extra_short_urls or []:
        extra = link_line_display(url)
        if extra and extra not in body:
            body.append(extra)
    return f"{headline}\n\n" + "\n".join(body)


def build_story_report_message(
    header: ReportHeader,
    stories: list[Story],
    *,
    briefs: list[str] | None = None,
    article_short_urls: list[str] | None = None,
    extra_short_urls: list[list[str]] | None = None,
    footer: str | None = None,
) -> list[str]:
    sections = [format_report_header(header)]
    for i, story in enumerate(stories, 1):
        brief = briefs[i - 1] if briefs and i - 1 < len(briefs) else None
        short = (
            article_short_urls[i - 1]
            if article_short_urls and i - 1 < len(article_short_urls)
            else None
        )
        extras = (
            extra_short_urls[i - 1]
            if extra_short_urls and i - 1 < len(extra_short_urls)
            else None
        )
        sections.append(
            format_story_report_block(
                i,
                story,
                brief=brief,
                article_short_url=short,
                extra_short_urls=extras,
            )
        )
    if footer:
        sections.append(footer)
    text = "\n\n".join(sections)
    return split_messages(text, MAX_LEN)


def parse_historical_parallels(raw: str) -> dict[str, Any] | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and data.get("event_name"):
            return data
    match = _LEGACY_HISTORICAL_LINK.match(raw.strip())
    if match:
        href, label, rest = match.group(1), match.group(2).strip(), match.group(3).strip()
        summary = normalize_paragraph(rest.split("\n", 1)[0] if rest else "")
        name = label
        year = ""
        if label.endswith(")") and "(" in label:
            name, _, year_part = label.rpartition("(")
            name = name.strip()
            year = year_part.rstrip(")").strip()
        return {
            "event_name": name or label,
            "year": year,
            "summary": summary,
            "url": href,
        }
    return None


def format_story_card(
    story: Story,
    tz_name: str,
    *,
    article_short_url: str,
    event_short_url: str | None = None,
) -> str:
    what_raw, _ = constrain_text(
        story.summary or "",
        max_words=CARD_WHAT_WORDS,
        max_sentences=2,
    )
    why_raw, _ = constrain_text(
        story.why_it_matters or "",
        max_words=CARD_WHY_WORDS,
        max_sentences=CARD_WHY_SENTENCES,
    )
    what = _esc(normalize_paragraph(what_raw))
    why = _esc(normalize_paragraph(why_raw))
    history = _historical_block(
        story.historical_parallels, event_short_url=event_short_url
    )
    article_link = link_line_display(article_short_url)
    lines = [
        _card_headline(story),
        _italic_source_date_line(story, tz_name),
        "",
        "<b><i>📰 What happened?</i></b>",
        "",
        what,
        "",
        "<b><i>💡 Why does it matter?</i></b>",
        "",
        why,
    ]
    if article_link:
        lines.append(article_link)
    lines.extend(
        [
            "",
            f"<b><i>🕰️ Has this happened before?{_history_year(story)}</i></b>",
            "",
            history,
        ]
    )
    if is_specific_sg_angle(story.sg_angle):
        sg_raw, _ = constrain_text(
            story.sg_angle or "",
            max_words=CARD_SG_WORDS,
            max_sentences=3,
        )
        sg = _esc(normalize_paragraph(sg_raw))
        lines.extend(
            [
                "",
                "<b><i>🇸🇬 What does it mean for Singapore?</i></b>",
                "",
                sg,
            ]
        )
    return _fit_under_limit("\n".join(lines))


def _history_year(story: Story) -> str:
    """The past event's year in brackets for the history header, e.g. (2016)."""
    parsed = parse_historical_parallels(story.historical_parallels or "")
    year = str((parsed or {}).get("year") or "").strip()
    return f" ({_esc(year)})" if year else ""


def _historical_block(raw: str, *, event_short_url: str | None = None) -> str:
    raw = (raw or "").strip()
    if not raw:
        return _esc(
            "No strong parallel came to mind; this storyline is relatively new."
        )
    parsed = parse_historical_parallels(raw)
    if parsed:
        return _historical_from_parsed(parsed, event_short_url=event_short_url)
    plain, _ = constrain_text(raw, max_words=CARD_HISTORY_WORDS, max_sentences=1)
    return _esc(plain)


def _historical_from_parsed(
    data: dict[str, Any], *, event_short_url: str | None
) -> str:
    name = (data.get("event_name") or "").strip()
    year = (data.get("year") or "").strip()
    label = f"{name} ({year})" if year and name else (name or "Past event")
    summary_raw = (data.get("summary") or "").strip()
    summary, _ = constrain_text(
        summary_raw, max_words=CARD_HISTORY_WORDS, max_sentences=1
    )
    # Plain summary only: no bold event-name line above it.
    lines: list[str] = []
    if summary:
        lines.append(_esc(normalize_paragraph(summary)))
    elif name:
        lines.append(_esc(label))
    display_url = (event_short_url or (data.get("url") or "")).strip()
    link = link_line_display(display_url)
    if link:
        lines.append(link)
    return "\n".join(lines)


def split_messages(text: str, max_len: int = MAX_LEN) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    lines = text.split("\n")
    current: list[str] = []
    for line in lines:
        trial = "\n".join(current + [line])
        if len(trial) > max_len and current:
            chunks.append("\n".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        chunks.append("\n".join(current))
    return chunks


def _fit_under_limit(text: str, max_len: int = MAX_LEN) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 3].rstrip() + "…"


def _esc(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )