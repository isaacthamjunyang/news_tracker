from bot.cards import _headline_html, display_headline, link_line_display
from bot.story_emoji import topic_emoji_for_story
from bot.time_display import format_date_day_month_year, parse_iso_local
from db.models import Story

MAX_BACKGROUND = 8


def _esc(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def topic_display(slug: str) -> str:
    return _esc(slug.replace("-", " ").title())


def format_background_story_line(
    story: Story,
    *,
    tz_name: str,
    article_short_url: str,
) -> str:
    local = parse_iso_local(story.created_at, tz_name)
    date_s = (
        format_date_day_month_year(local)
        if local
        else "date unknown"
    )
    emoji = topic_emoji_for_story(story)
    headline = _headline_html(display_headline(story), emoji=emoji)
    link = link_line_display(article_short_url)
    return "\n".join(p for p in (f"{date_s} · {headline}", link) if p)


def format_background_message(
    main_topic: str,
    stories: list[Story],
    *,
    tz_name: str,
    article_short_urls: list[str] | None = None,
) -> str:
    lines = [f"<b>Background: {topic_display(main_topic)}</b>"]
    for i, story in enumerate(stories[:MAX_BACKGROUND]):
        short = (
            article_short_urls[i]
            if article_short_urls and i < len(article_short_urls)
            else story.url
        )
        lines.append(
            format_background_story_line(
                story, tz_name=tz_name, article_short_url=short
            )
        )
    return "\n\n".join(lines)