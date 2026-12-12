import asyncio
import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any
import anthropic
from anthropic import AsyncAnthropic

from ai.answer_format import cached_answer_usable
from ai.history_links import find_event_url
from ai.postprocess import (
    constrain_text,
    count_sentences_in_text,
    count_words,
    first_sentence,
    is_specific_sg_angle,
    limit_lines,
    looks_complete_sentence,
    normalize_historical_events,
    normalize_paragraph,
    sanitize_user_text,
    strip_watch_language,
)
from ai.search import tavily_enrich
from ai.usage import log_claude_usage
from news.article_text import fetch_article_text
from news.headline_clean import clean_headline
from tavily import TavilyClient

if TYPE_CHECKING:
    from config import Config
    from db.models import Database

logger = logging.getLogger(__name__)

FILTER_MODEL = "claude-haiku-5-5"
ANALYSIS_MODEL = "claude-sonnet-5-5"
BRIEF_MODEL = "claude-haiku-5-5"

ROOT = Path(__file__).resolve().parent.parent
MIN_ARTICLE_CHARS = 500

CONFIDENCE_RULES = """
Never mention missing information, thin sources, headlines-only, or your own limitations.
Never write: only having the headline, missing details, unconfirmed specifics, without the article, or treat as unconfirmed.
Do not apologize or hedge about what you were not given. Write confidently from the evidence in the prompt.
Uncertainty belongs only in how you assess reliability internally — not in summary sections.
If extra web search or article text is provided, treat it as your source material.
"""

FILTER_SYSTEM_BASE = """You triage headlines for an AI/tech news bot.
Respond with one JSON object only — no markdown, no extra text."""

FILTER_USER = """Headline: {headline}
Source: {source_name}
URL: {url}
Snippet: {snippet}

Is this AI or broader technology news worth summarising for a tech audience?
Answer false for newsletter roundups or briefings that list several unrelated stories (e.g. "X grilling, Y state visit, Z meeting").
Return JSON: {{"is_ai_tech": true or false}}"""

ANALYSIS_SYSTEM_BASE = """You are a veteran computer science professor and technology industry analyst.
Never invent facts, quotes, URLs, or historical events.
Respond with one JSON object only — no markdown fences, no extra text."""

SUMMARY_MAX_WORDS = 30
SUMMARY_MAX_SENTENCES = 2
WHY_MAX_WORDS = 60
WHY_MAX_SENTENCES = 5
HISTORICAL_MAX_WORDS = 20
SG_MAX_WORDS = 30
BRIEF_MIN_WORDS = 20
BRIEF_MAX_WORDS = 30

ANALYSIS_WRITING_RULES = f"""
What happened? (summary — max {SUMMARY_MAX_WORDS} words, max {SUMMARY_MAX_SENTENCES} sentences)
- Open with a one-sentence topic overview, then the key facts: who, what, when, and the specific numbers or claims in the sources. Never mention news outlets, reporters or attribution ("reported", "according to").

Why does it matter? (why_it_matters — max {WHY_MAX_WORDS} words, max {WHY_MAX_SENTENCES} sentences, one paragraph)
- Be specific and show real-world impact: concrete numbers (money, users, jobs, dates), who is affected and how, what changes next (a launch, a rule, a deadline), or why this is a turning point or shift.
- Open with the single most important impact, stated plainly. Not a summary of what happened.
- Explain in plain words how the impact follows from the facts. No vague or speculative wording ("suggests", "the key question is", "plays a crucial role", "it is important to note").
- Do not invent facts, studies or statistics. Use only the source material passed in. If a number is not in the sources, describe the impact without one.
- Never mention news outlets, reporters or attribution ("reported by", "according to", "cited by Reuters", "the NYT account"). State the facts directly.
- Never refer to the model's own inputs ("we only have the headline", "the article does not say").
- Do not include what to watch, watch for, or questions to watch.

Has this happened before? (historical_events — at most 1 event)
- Exactly one sentence, max {HISTORICAL_MAX_WORDS} words — what happened, how it links to today's story, and where the parallel breaks down.
- Only real, verifiable events. Do not put URLs in JSON; links are added when the card is published.

Singapore angle (sg_angle): if present, max {SG_MAX_WORDS} words.
"""

ANALYSIS_USER = f"""Headline: {{headline}}
Source: {{source_name}}
Article URL: {{url}}
Source material:
{{source_block}}

Write summary, why_it_matters, and historical_events to these rules:
{{writing_rules}}

Return JSON with these keys:
- summary: string — What happened? Max {SUMMARY_MAX_WORDS} words, max {SUMMARY_MAX_SENTENCES} sentences.
- why_it_matters: string — Why does it matter? Max {WHY_MAX_WORDS} words, max {WHY_MAX_SENTENCES} sentences, specific real-world impact.
- historical_events: array of 0–1 objects, each with "event_name", "year" (number or string), "summary" (one sentence, max {HISTORICAL_MAX_WORDS} words).
- key_terms: array of 2–4 objects with "term" and "meaning" (database only)
- entities: array of up to 4 objects with "name", "kind" ("person" or "thing"), "short_bio" (one line). Exclude journalists and bylined authors.
- is_geopolitical: boolean
- hype: integer 1–5
- hype_reason: one short line
- myth_vs_fact: null, or if hype >= 4 an object with "myth" and "fact"
- sg_angle: null unless there is a real, specific Singapore link (policy, regulator, local company, local impact). Do not invent or pad a Singapore angle.
- importance: integer 1–10 (8+ = very significant)"""

ANALYSIS_REVISION_APPENDIX = """
--- REVISION (previous draft failed review) ---
Fix every issue below and return the full JSON object again with the same keys.

Failures:
{failures}
"""

ANALYSIS_CHECK_USER = f"""Review this draft analysis against the writing rules and STYLE_GUIDE constraints.

Headline: {{headline}}

Writing rules:
{{writing_rules}}

Draft fields:
summary:
{{summary}}

why_it_matters:
{{why}}

historical_events (JSON):
{{historical}}

Check:
- Word limits: summary max {SUMMARY_MAX_WORDS} words / {SUMMARY_MAX_SENTENCES} sentences; why_it_matters max {WHY_MAX_WORDS} words / {WHY_MAX_SENTENCES} sentences; at most 1 historical event, one sentence max {HISTORICAL_MAX_WORDS} words.
- No invented facts, studies, or statistics beyond source material.
- No banned meta-phrases ("we only have the headline", "the article does not say", "limited information", apologies about sources).
- No vague filler listed in the rules.
- why_it_matters states specific real-world impact (numbers, who is affected, what changes next), not a recap, and never mentions news outlets or attribution.
- historical_events are real and analytically linked to the story.

Respond with JSON only:
{{{{"pass": true}}}}
or
{{{{"pass": false, "failures": ["one short reason per issue"]}}}}"""

BRIEF_SYSTEM_BASE = """You write short news briefs for a Telegram digest.
Respond with plain text only — no markdown headings."""

BRIEF_USER = """Headline: {headline}
Source: {source_name}
What happened: {summary}
Why it matters: {why}

Write one complete sentence of {min_words} to {max_words} words, plain English, no line break, that tells the reader what happened and why it matters in this specific story.
- Start with the story's own subject (the people, company, country or market involved), not with a stock phrase.
- Never start with "This matters because", "This story matters because", "This is important because", "This means" or any similar fixed opener, and never use the words "this story".
- Name the concrete cause, effect, number or group affected, e.g. "Asian stock markets dipped because investors are nervous about Nvidia's slowing sales and what it means for AI spending."
- Vary the structure to fit the story; it must have a subject and a main verb and make sense on its own."""

FOLLOWUP_ANSWER_BASE = """You answer a reader's follow-up question about a news story.
Be specific and show real-world impact: concrete numbers, who is affected, what changes next, or why it is a turning point.
Never mention news outlets, reporters or attribution; state the facts directly.
The stored summary and why-it-matters fields are background facts only — never reuse their wording or structure.
Write a new answer that responds to the specific question asked.
Priority for facts: primary story analysis, article source text, web search, other stored stories, then well-known background (say briefly when you go beyond the story).
Plain text body only (no HTML). One paragraph of 3 or 4 complete sentences, max 80 words total: first a sentence that directly answers the question, then one or two sentences that explain why or add useful context. Follow STYLE_GUIDE.md.
Do not mention reliability scores or verification status."""

FOLLOWUP_ANSWER_REVISION = """
--- REVISION ---
Shorten to at most 80 words and 4 complete sentences in one paragraph, keeping the direct answer first. Keep the same analytical style."""

FOLLOWUP_ANSWER_RETRY = """
--- REQUIRED ---
You must answer in one short paragraph (max 80 words, max 4 sentences: the direct answer first, then one or two sentences of explanation). Address the question directly with new phrasing. Do not refuse."""

FOLLOWUP_ANSWER_DIRECT = """
--- REQUIRED ---
Answer this exact question directly. Do not copy or closely paraphrase the stored summary, why-it-matters, or any prior answer for this story."""

FOLLOWUP_ANSWER_USER = """Question: {question}

Primary story (reference facts only — do not copy sentences):
{story_block}

Other stored stories:
{related_block}

Article page / web search:
{source_block}

Write one paragraph that answers only this question in the story's context."""

ANSWER_CHECK_MODEL = FILTER_MODEL

ANSWER_CHECK_SYSTEM = """You check a short answer to a reader's question about technology news.
Decide PASS or FAIL.
PASS only if ALL of these are true:
- It directly answers the exact question asked, not a different or broader one.
- Its facts are supported by the context given or are well-known background. It invents no names, numbers, dates or quotes.
- It is complete, clear, and makes sense on its own.
Reply with exactly one line: PASS, or FAIL: <short reason>."""

ANSWER_CHECK_USER = """Question: {question}

Context the answer was written from:
{context}

Answer to check:
{answer}"""

ANSWER_FIX = """
--- A REVIEWER REJECTED YOUR LAST DRAFT ---
Draft: {draft}
Problem: {reason}
Write a new answer that fixes this problem and directly answers the exact question."""

ANSWER_FALLBACK_LEAD = (
    "The story doesn't say enough to answer that directly. Here's what it does say:"
)
ANSWER_NO_FACTS = (
    "I couldn't find enough solid information to answer that well. "
    "Try asking about one of the stories in your digest."
)

GENERAL_ANSWER_BASE = """You answer a reader's question about AI and technology news.
Be specific and show real-world impact: concrete numbers, who is affected, what changes next, or why it is a turning point.
Never mention news outlets, reporters or attribution; state the facts directly.
Priority: matching stored stories, web search, then well-known background — note briefly when you go beyond stored text.
Plain text body only (no HTML). One paragraph of 3 or 4 complete sentences, max 80 words total: first a sentence that directly answers the question, then one or two sentences that explain why or add useful context. Follow STYLE_GUIDE.md.
Do not mention reliability scores, verification status, or your process.
Do not give personalised buy/sell/hold advice."""

GENERAL_ANSWER_USER = """Question: {question}

Matching stories from the database (may be partial):
{memory_block}

Web search:
{web_block}

Write one paragraph answering the question."""

MULTI_STORY_ANSWER_USER = """Question: {question}

The reader is asking about this digest or report:
{stories_block}

Web search:
{web_block}

Write one paragraph answering the question."""


@lru_cache(maxsize=1)
def load_style_guide() -> str:
    path = ROOT / "STYLE_GUIDE.md"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        logger.warning("STYLE_GUIDE.md not found at %s", path)
        return ""


def jargon_instructions(level: str) -> str:
    if level == "beginner":
        return (
            "Jargon level: beginner. Explain every technical term in plain words "
            "and give a short everyday analogy when it helps."
        )
    if level == "expert":
        return (
            "Jargon level: expert. Use normal field terminology; do not explain "
            "basics the audience already knows."
        )
    return (
        "Jargon level: standard. Plain English for an informed adult; explain "
        "only terms that are not widely known."
    )


def _system_with_style(
    base: str, *, user_facing: bool, jargon_level: str = "standard"
) -> str:
    if not user_facing:
        return base
    guide = load_style_guide()
    parts = [base, CONFIDENCE_RULES, jargon_instructions(jargon_level)]
    if guide:
        parts.append("--- STYLE GUIDE (follow strictly) ---")
        parts.append(guide)
    return "\n\n".join(parts)


def _text_from_message(msg: Any) -> str:
    parts: list[str] = []
    for block in msg.content:
        if getattr(block, "type", None) == "text":
            parts.append(block.text)
    return "\n".join(parts).strip()


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    elif text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # A short line before or after the JSON ("Here is the JSON:") made
        # the whole call count as failed. Read the first JSON value instead.
        starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
        if not starts:
            raise
        value, _ = json.JSONDecoder().raw_decode(text[min(starts):])
        return value


async def _gather_source_block(
    *,
    url: str,
    headline: str,
    snippet: str | None,
    for_analysis: bool = True,
) -> str:
    del headline
    snippet = (snippet or "").strip()
    parts: list[str] = []
    if snippet:
        parts.append(f"RSS snippet:\n{snippet}")
    if len(snippet) < MIN_ARTICLE_CHARS and url:
        article = await asyncio.to_thread(fetch_article_text, url)
        if article:
            parts.append(f"Article page text:\n{article}")
    if not parts:
        parts.append("(No article text retrieved.)" if for_analysis else "")
    return "\n\n".join(parts).strip()


async def _format_historical_html(
    events: list[dict[str, Any]],
) -> str:
    if not events:
        return "No strong parallel came to mind; this storyline is relatively new."
    ev = events[0]
    name = ev["event_name"]
    year = ev.get("year") or ""
    summary, _ = constrain_text(
        ev.get("summary") or "",
        max_words=HISTORICAL_MAX_WORDS,
        max_sentences=1,
    )
    link = await asyncio.to_thread(
        find_event_url,
        None,
        event_name=name,
        year=year,
    )
    import json

    return json.dumps(
        {
            "event_name": name,
            "year": str(year) if year else "",
            "summary": summary,
            "url": link or "",
        },
        ensure_ascii=False,
    )


async def _finalize_analysis(
    analysis: dict[str, Any],
    *,
    tavily: TavilyClient | None,
    db: Database | None,
    tz_name: str,
) -> dict[str, Any]:
    analysis["summary"], _ = constrain_text(
        limit_lines(analysis.get("summary", ""), 3),
        max_words=SUMMARY_MAX_WORDS,
        max_sentences=SUMMARY_MAX_SENTENCES,
    )
    why = strip_watch_language(analysis.get("why_it_matters", "") or "")
    analysis["why_it_matters"], _ = constrain_text(
        limit_lines(why, 8),
        max_words=WHY_MAX_WORDS,
        max_sentences=WHY_MAX_SENTENCES,
    )
    sg = analysis.get("sg_angle")
    if sg:
        sg_clean, _ = constrain_text(
            limit_lines(str(sg), 3),
            max_words=SG_MAX_WORDS,
            max_sentences=3,
        )
        analysis["sg_angle"] = (
            sg_clean if sg_clean and is_specific_sg_angle(sg_clean) else None
        )
    else:
        analysis["sg_angle"] = None
    events = normalize_historical_events(analysis.get("historical_events"))
    if not events and analysis.get("historical_parallels"):
        events = normalize_historical_events(analysis.get("historical_parallels"))
    try:
        analysis["historical_parallels"] = await _format_historical_html(
            events[:1]
        )
    except Exception:
        logger.exception("Historical formatting failed")
        analysis["historical_parallels"] = (
            "No strong parallel came to mind; this storyline is relatively new."
        )
    return analysis


def _draft_fails_local_checks(analysis: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    summary = (analysis.get("summary") or "").strip()
    why = (analysis.get("why_it_matters") or "").strip()
    if count_sentences_in_text(summary) > SUMMARY_MAX_SENTENCES:
        failures.append(
            f"summary exceeds {SUMMARY_MAX_SENTENCES} sentences"
        )
    if count_words(summary) > SUMMARY_MAX_WORDS:
        failures.append(f"summary exceeds {SUMMARY_MAX_WORDS} words")
    if count_sentences_in_text(why) > WHY_MAX_SENTENCES:
        failures.append(f"why_it_matters exceeds {WHY_MAX_SENTENCES} sentences")
    if count_words(why) > WHY_MAX_WORDS:
        failures.append(f"why_it_matters exceeds {WHY_MAX_WORDS} words")
    events = normalize_historical_events(analysis.get("historical_events"))
    if len(events) > 1:
        failures.append("more than 1 historical_events")
    for i, ev in enumerate(events):
        ev_sum = ev.get("summary") or ""
        if count_sentences_in_text(ev_sum) > 1:
            failures.append(f"historical event {i + 1} summary exceeds 1 sentence")
        if count_words(ev_sum) > HISTORICAL_MAX_WORDS:
            failures.append(
                f"historical event {i + 1} exceeds {HISTORICAL_MAX_WORDS} words"
            )
    sg = analysis.get("sg_angle")
    if sg and count_words(str(sg)) > SG_MAX_WORDS:
        failures.append(f"sg_angle exceeds {SG_MAX_WORDS} words")
    cleaned_sum = sanitize_user_text(summary)
    cleaned_why = sanitize_user_text(why)
    if (summary and not cleaned_sum) or (why and not cleaned_why):
        failures.append("banned meta-language about thin or missing sources")
    elif strip_watch_language(why) != why:
        failures.append("contains watch-for language")
    return failures


async def _haiku_review_analysis(
    client: AsyncAnthropic,
    *,
    headline: str,
    analysis: dict[str, Any],
    db: Database | None,
    cfg: Config | None,
) -> tuple[bool, list[str]]:
    local = _draft_fails_local_checks(analysis)
    user = ANALYSIS_CHECK_USER.format(
        headline=headline,
        writing_rules=ANALYSIS_WRITING_RULES.strip(),
        summary=(analysis.get("summary") or "").strip(),
        why=(analysis.get("why_it_matters") or "").strip(),
        historical=json.dumps(
            analysis.get("historical_events") or [], ensure_ascii=False
        ),
    )
    data = await _call_json(
        client,
        model=FILTER_MODEL,
        system="You are a strict editorial reviewer. JSON only.",
        user=user,
        max_tokens=400,
        db=db,
        cfg=cfg,
    )
    if not data:
        return (len(local) == 0, local)
    if data.get("pass") is True:
        if not local:
            return True, []
        return False, local
    failures = list(local)
    raw_failures = data.get("failures")
    if isinstance(raw_failures, list):
        for item in raw_failures:
            if item and str(item).strip():
                failures.append(str(item).strip())
    elif data.get("pass") is False:
        failures.append("failed editorial review")
    return False, failures


# Current Claude models think before answering by default, and that thinking
# counts toward max_tokens. A small cap (e.g. 280) let thinking use up the
# budget, so answers were cut off mid-word ("targets 2n"). Callers' numbers
# describe the visible reply; this adds room for the thinking on top.
THINKING_HEADROOM = 4000


def _room_for_thinking(max_tokens: int) -> int:
    return int(max_tokens) + THINKING_HEADROOM


def _effort_kwargs(model: str) -> dict[str, Any]:
    """Haiku does short, simple jobs (sorting, summaries, buttons): low effort
    keeps its thinking, which is billed as output, small. Sonnet keeps its
    default for analysis and answers."""
    if "haiku" in model:
        return {"output_config": {"effort": "low"}}
    return {}


_EFFORT_REJECTED = False


async def _create_message(
    client: AsyncAnthropic, *, model: str, max_tokens: int, system: str, user: str
) -> Any:
    """messages.create, with the low-effort setting for Haiku. If the API ever
    refuses that setting, it is dropped (for the rest of the run) rather than
    letting every Haiku call fail."""
    global _EFFORT_REJECTED
    kwargs: dict[str, Any] = dict(
        model=model,
        max_tokens=_room_for_thinking(max_tokens),
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    extra = {} if _EFFORT_REJECTED else _effort_kwargs(model)
    if not extra:
        return await client.messages.create(**kwargs)
    try:
        return await client.messages.create(**kwargs, **extra)
    except anthropic.BadRequestError as exc:
        if "effort" not in str(exc).lower() and "output_config" not in str(exc):
            raise
        logger.warning("API refused low effort for %s; continuing without it", model)
        _EFFORT_REJECTED = True
        return await client.messages.create(**kwargs)


async def _call_json(
    client: AsyncAnthropic,
    *,
    model: str,
    system: str,
    user: str,
    max_tokens: int,
    db: Database | None = None,
    cfg: Config | None = None,
) -> dict[str, Any] | None:
    parsed = await _call_json_value(
        client,
        model=model,
        system=system,
        user=user,
        max_tokens=max_tokens,
        db=db,
        cfg=cfg,
    )
    return parsed if isinstance(parsed, dict) else None


async def _call_json_value(
    client: AsyncAnthropic,
    *,
    model: str,
    system: str,
    user: str,
    max_tokens: int,
    db: Database | None = None,
    cfg: Config | None = None,
) -> Any | None:
    try:
        msg = await _create_message(
            client, model=model, max_tokens=max_tokens, system=system, user=user
        )
        from bot import service_alerts

        service_alerts.claude_ok()
        if db and cfg and getattr(msg, "usage", None):
            log_claude_usage(
                db, model=model, usage=msg.usage, tz_name=cfg.timezone
            )
        if getattr(msg, "stop_reason", None) == "max_tokens":
            # A cut-off reply ends mid-word; never show it.
            logger.warning("Claude %s reply hit max_tokens; discarding it", model)
            return None
        raw = _text_from_message(msg)
        if not raw:
            return None
        return _extract_json(raw)
    except Exception as exc:
        logger.exception("Claude %s call failed", model)
        from bot import service_alerts

        service_alerts.claude_failed(exc)
        return None


async def _call_text(
    client: AsyncAnthropic,
    *,
    model: str,
    system: str,
    user: str,
    max_tokens: int,
    db: Database | None = None,
    cfg: Config | None = None,
    sanitize_output: bool = True,
) -> str | None:
    try:
        msg = await _create_message(
            client, model=model, max_tokens=max_tokens, system=system, user=user
        )
        from bot import service_alerts

        service_alerts.claude_ok()
        if db and cfg and getattr(msg, "usage", None):
            log_claude_usage(
                db, model=model, usage=msg.usage, tz_name=cfg.timezone
            )
        if getattr(msg, "stop_reason", None) == "max_tokens":
            # A cut-off reply ends mid-word; never show it.
            logger.warning("Claude %s reply hit max_tokens; discarding it", model)
            return None
        text = _text_from_message(msg)
        if not text:
            return None
        return sanitize_user_text(text) if sanitize_output else text.strip()
    except Exception as exc:
        logger.exception("Claude %s text call failed", model)
        from bot import service_alerts

        service_alerts.claude_failed(exc)
        return None


async def filter_ai_tech_story(
    client: AsyncAnthropic,
    *,
    headline: str,
    source_name: str,
    url: str,
    snippet: str | None,
    db: Database | None = None,
    cfg: Config | None = None,
) -> bool | None:
    """True/False from Claude; None when the call failed (try again later)."""
    user = FILTER_USER.format(
        headline=headline,
        source_name=source_name,
        url=url,
        snippet=snippet or "(none)",
    )
    data = await _call_json(
        client,
        model=FILTER_MODEL,
        system=FILTER_SYSTEM_BASE,
        user=user,
        max_tokens=64,
        db=db,
        cfg=cfg,
    )
    if not data:
        return None
    return bool(data.get("is_ai_tech", False))


HEADLINE_TOO_LONG = 90  # characters; longer headlines get a short version
HEADLINE_SHORT_MAX = 80

SHORT_HEADLINE_USER = f"""Rewrite this news headline in at most {HEADLINE_SHORT_MAX} characters.
Keep the key facts (who did what). Plain news style, no quotes, no ending full stop.
Use sentence case: capitalise only the first word and proper names (e.g. "Anthropic closes its IPO and private placement"), not every word.
Do not add facts that are not in the headline.

Headline: {{headline}}

Reply with the new headline only."""


async def shorten_headline(
    client: AsyncAnthropic,
    headline: str,
    *,
    db: Database | None = None,
    cfg: Config | None = None,
) -> str | None:
    """A shorter display headline.

    Returns None if Claude could not be reached (try again later), or ""
    if no usable rewrite came back (keep the original headline).
    """
    limit = HEADLINE_SHORT_MAX
    for _ in range(2):
        text = await _call_text(
            client,
            model=FILTER_MODEL,
            system="You write short, accurate news headlines. Plain text only.",
            user=SHORT_HEADLINE_USER.replace(
                str(HEADLINE_SHORT_MAX), str(limit)
            ).format(headline=headline),
            max_tokens=100,
            db=db,
            cfg=cfg,
        )
        if text is None:
            return None
        lines = [ln for ln in text.splitlines() if ln.strip()]
        short = " ".join((lines[0] if lines else "").split())
        short = short.strip().strip('"“”').rstrip(".").strip()
        if short and len(short) <= HEADLINE_TOO_LONG and len(short) < len(headline):
            return short
        limit = 65  # ask for a tighter rewrite on the second try
    return ""


QUICK_SUMMARY_USER = f"""Headline: {{headline}}
Source: {{source_name}}
Article URL: {{url}}
Source material:
{{source_block}}

Write the summary to this rule:
What happened? (summary — max {SUMMARY_MAX_WORDS} words, max {SUMMARY_MAX_SENTENCES} sentences)
- Open with a one-sentence topic overview, then the key facts: who, what, when, and the specific numbers or claims in the sources. Never mention news outlets, reporters or attribution ("reported", "according to").

Return JSON with these keys:
- summary: string — max {SUMMARY_MAX_WORDS} words, max {SUMMARY_MAX_SENTENCES} sentences.
- entities: array of up to 4 objects with "name", "kind" ("person" or "thing"), "short_bio" (one line). Exclude journalists and bylined authors.
- is_geopolitical: boolean
- importance: integer 1–10 (8+ = very significant)"""


async def quick_summarise_story(
    client: AsyncAnthropic,
    *,
    headline: str,
    source_name: str,
    url: str,
    snippet: str | None,
    db: Database | None = None,
    cfg: Config | None = None,
    jargon_level: str = "standard",
) -> dict[str, Any] | None:
    """Cheap fetch-time pass: summary, importance and entities only.

    The full analysis (why it matters, history, Singapore angle...) is
    written later by analyse_story, the first time the story is opened.
    """
    source_block = await _gather_source_block(
        url=url, headline=headline, snippet=snippet, for_analysis=True
    )
    user = QUICK_SUMMARY_USER.format(
        headline=headline,
        source_name=source_name,
        url=url,
        source_block=source_block,
    )
    system = _system_with_style(
        ANALYSIS_SYSTEM_BASE, user_facing=True, jargon_level=jargon_level
    )
    data = await _call_json(
        client,
        model=FILTER_MODEL,
        system=system,
        user=user,
        max_tokens=800,
        db=db,
        cfg=cfg,
    )
    if not data:
        return None
    summary, _ = constrain_text(
        limit_lines(str(data.get("summary", "") or ""), 3),
        max_words=SUMMARY_MAX_WORDS,
        max_sentences=SUMMARY_MAX_SENTENCES,
    )
    if not summary:
        return None
    try:
        importance = max(1, min(10, int(data.get("importance", 1))))
    except (TypeError, ValueError):
        importance = 1
    return {
        "summary": summary,
        "entities": list(data.get("entities") or [])[:4],
        "is_geopolitical": bool(data.get("is_geopolitical", False)),
        "importance": importance,
    }


async def analyse_story(
    client: AsyncAnthropic,
    *,
    headline: str,
    source_name: str,
    url: str,
    snippet: str | None,
    tavily: TavilyClient | None = None,
    analysis_model: str = ANALYSIS_MODEL,
    db: Database | None = None,
    cfg: Config | None = None,
    jargon_level: str = "standard",
) -> dict[str, Any] | None:
    tz = cfg.timezone if cfg else "Asia/Singapore"
    source_block = await _gather_source_block(
        url=url,
        headline=headline,
        snippet=snippet,
        for_analysis=True,
    )
    writing_rules = ANALYSIS_WRITING_RULES.strip()
    user = ANALYSIS_USER.format(
        headline=headline,
        source_name=source_name,
        url=url,
        source_block=source_block,
        writing_rules=writing_rules,
    )
    system = _system_with_style(
        ANALYSIS_SYSTEM_BASE, user_facing=True, jargon_level=jargon_level
    )
    data = await _call_json(
        client,
        model=analysis_model,
        system=system,
        user=user,
        max_tokens=3200,
        db=db,
        cfg=cfg,
    )
    if not data:
        return None

    try:
        passed, failures = await _haiku_review_analysis(
            client, headline=headline, analysis=data, db=db, cfg=cfg
        )
    except Exception:
        logger.exception("Haiku review failed for: %s", headline[:80])
        passed, failures = True, []
    if not passed and failures:
        revision = ANALYSIS_REVISION_APPENDIX.format(
            failures="\n".join(f"- {f}" for f in failures)
        )
        revised = await _call_json(
            client,
            model=analysis_model,
            system=system,
            user=user + revision,
            max_tokens=3200,
            db=db,
            cfg=cfg,
        )
        if revised:
            data = revised

    try:
        return await _finalize_analysis(data, tavily=None, db=db, tz_name=tz)
    except Exception:
        logger.exception("Finalize analysis failed for: %s", headline[:80])
        return None


async def generate_period_brief(
    client: AsyncAnthropic,
    *,
    headline: str,
    source_name: str,
    summary: str,
    why_it_matters: str,
    db: Database | None = None,
    cfg: Config | None = None,
    jargon_level: str = "standard",
) -> str | None:
    system = _system_with_style(
        BRIEF_SYSTEM_BASE, user_facing=True, jargon_level=jargon_level
    )

    async def _draft(*, extra: str = "") -> str | None:
        user = BRIEF_USER.format(
            headline=headline,
            source_name=source_name,
            summary=summary,
            why=why_it_matters[:1200],
            min_words=BRIEF_MIN_WORDS,
            max_words=BRIEF_MAX_WORDS,
        )
        return await _call_text(
            client,
            model=BRIEF_MODEL,
            system=system,
            user=user + extra,
            max_tokens=120,
            db=db,
            cfg=cfg,
        )

    raw = await _draft()
    if not raw:
        return None
    text, over = constrain_text(raw, max_words=BRIEF_MAX_WORDS, max_sentences=1)
    words = count_words(text)
    if over or words < BRIEF_MIN_WORDS or not looks_complete_sentence(text):
        # One retry with a pointed note. Keep whichever draft fits best.
        if over:
            note = f"Your previous draft was too long. Use {BRIEF_MIN_WORDS} to {BRIEF_MAX_WORDS} words."
        elif words < BRIEF_MIN_WORDS:
            note = f"Your previous draft was too short. Use {BRIEF_MIN_WORDS} to {BRIEF_MAX_WORDS} words."
        else:
            note = "Your previous draft was not one complete sentence. Write one complete sentence."
        retry_raw = await _draft(extra="\n\n" + note)
        if retry_raw:
            retry, _ = constrain_text(
                retry_raw, max_words=BRIEF_MAX_WORDS, max_sentences=1
            )
            if _brief_fit(retry) > _brief_fit(text):
                text = retry
    return text if looks_complete_sentence(text) else None


def _brief_fit(text: str) -> int:
    """Higher is better: a complete sentence inside the word range wins."""
    if not looks_complete_sentence(text):
        return 0
    n = count_words(text)
    return 2 if BRIEF_MIN_WORDS <= n <= BRIEF_MAX_WORDS else 1


def _normalize_question_key(question: str) -> str:
    return " ".join((question or "").lower().split())


def _is_investment_advice_question(question: str) -> bool:
    low = (question or "").lower()
    if re.search(
        r"\b(buy|sell|hold)\b.{0,40}\b(stock|shares|equity|ticker)\b", low
    ) or re.search(
        r"\b(stock|shares|equity)\b.{0,40}\b(buy|sell|hold)\b", low
    ):
        return True
    return any(
        p in low
        for p in (
            "worth buying",
            "good investment",
            "should i invest",
            "is it a buy",
            "a buy now",
        )
    )


def _answer_system_block(base: str, *, question: str, jargon_level: str) -> str:
    system = _system_with_style(base, user_facing=True, jargon_level=jargon_level)
    if _is_investment_advice_question(question):
        system += (
            "\n\nInvestment-style question: do not recommend buy, sell, or hold. "
            "Give the main factors for and against from the story and context, neutrally."
        )
    return system


def _format_single_story_analysis(story: Any) -> str:
    headline = clean_headline(getattr(story, "headline", "") or "")
    source = getattr(story, "source_name", "") or ""
    summary = getattr(story, "summary", "") or ""
    why = getattr(story, "why_it_matters", "") or ""
    url = getattr(story, "url", "") or ""
    lines = [
        f"Headline: {headline}",
        f"Source outlet: {source}",
        f"URL: {url}",
        f"What happened: {summary}",
        f"Why it matters: {why}",
    ]
    return "\n".join(lines)


def _cached_answer_for_story(
    db: Database,
    story_id: int,
    qkey: str,
    story: Any | None,
    cached_html: str | None,
) -> str | None:
    from ai.answer_format import cached_answer_usable
    from ai.answer_quality import answer_body_from_html, should_regenerate_direct_answer

    if not cached_answer_usable(cached_html):
        return None
    body = answer_body_from_html(cached_html or "")
    other: list[str] = []
    for html in db.list_cached_answer_html_for_story(
        story_id, exclude_question_key=qkey
    ):
        b = answer_body_from_html(html)
        if b:
            other.append(b)
    if should_regenerate_direct_answer(body, story, other):
        return None
    return cached_html


async def _raw_answer_pass(
    client: AsyncAnthropic,
    *,
    system: str,
    user: str,
    db: Database | None,
    cfg: Config | None,
    extra_user: str = "",
) -> str:
    from ai.answer_format import answer_body_over_limit

    log = logging.getLogger(__name__)
    prompt = user + (extra_user or "")
    model = ANALYSIS_MODEL
    if db is not None and cfg is not None:
        # Over the monthly or daily budget, answers use the cheap model too.
        from ai.budget import effective_analysis_model

        model = await effective_analysis_model(db, cfg)
    raw = await _call_text(
        client,
        model=model,
        system=system,
        user=prompt,
        max_tokens=280,
        db=db,
        cfg=cfg,
        sanitize_output=False,
    )
    if not raw:
        log.warning("Question answer: empty Claude response")
        raw = await _call_text(
            client,
            model=model,
            system=system,
            user=prompt + FOLLOWUP_ANSWER_RETRY,
            max_tokens=280,
            db=db,
            cfg=cfg,
            sanitize_output=False,
        )
    if raw and answer_body_over_limit(raw):
        revised = await _call_text(
            client,
            model=model,
            system=system,
            user=prompt + FOLLOWUP_ANSWER_REVISION,
            max_tokens=280,
            db=db,
            cfg=cfg,
            sanitize_output=False,
        )
        if revised:
            raw = revised
    return (raw or "").strip()


async def _check_answer(
    client: AsyncAnthropic,
    *,
    question: str,
    answer: str,
    context: str,
    db: Database | None,
    cfg: Config | None,
) -> tuple[bool, str]:
    """Second Claude pass: does the answer address the question, stay factual and make sense?"""
    verdict = await _call_text(
        client,
        model=ANSWER_CHECK_MODEL,
        system=ANSWER_CHECK_SYSTEM,
        user=ANSWER_CHECK_USER.format(
            question=question,
            context=(context or "(none)")[:8000],
            answer=answer,
        ),
        max_tokens=80,
        db=db,
        cfg=cfg,
        sanitize_output=False,
    )
    if not verdict:
        # Checker unavailable: do not block the answer on it.
        logger.warning("Answer check unavailable for: %s", question[:60])
        return True, ""
    line = verdict.strip().splitlines()[0].strip()
    if line.upper().startswith("PASS"):
        return True, ""
    reason = line.split(":", 1)[1].strip() if ":" in line else line
    return False, reason or "does not answer the question"


def is_fallback_answer(html: str | None) -> bool:
    text = html or ""
    return ANSWER_FALLBACK_LEAD in text or ANSWER_NO_FACTS in text


def _fallback_answer_html(question: str, story: Any | None) -> str:
    """Honest reply when no checked answer could be produced."""
    from ai.answer_format import _esc

    q = (question or "").strip()
    if q and not q.endswith("?"):
        q = q.rstrip(".") + "?"
    facts = ""
    if story is not None:
        facts, _ = constrain_text(
            getattr(story, "summary", "") or "",
            max_words=40,
            max_sentences=2,
        )
    if facts:
        # One paragraph: no line break after the lead sentence.
        body = f"{ANSWER_FALLBACK_LEAD} {normalize_paragraph(facts)}"
    else:
        body = ANSWER_NO_FACTS
    return f"<b><i>🔍 {_esc(q)}</i></b>\n\n{_esc(body)}"


async def _generate_question_answer_html(
    client: AsyncAnthropic,
    *,
    question: str,
    system: str,
    user: str,
    db: Database | None,
    cfg: Config | None,
    story: Any | None = None,
    story_id: int | None = None,
    question_key: str | None = None,
) -> str:
    from ai.answer_format import (
        answer_body_over_limit,
        format_question_answer_html,
        prepare_answer_body,
    )
    from ai.answer_quality import (
        answer_body_from_html,
        should_regenerate_direct_answer,
    )

    log = logging.getLogger(__name__)
    other_bodies: list[str] = []
    if db and story_id is not None:
        for html in db.list_cached_answer_html_for_story(
            story_id, exclude_question_key=question_key
        ):
            body = answer_body_from_html(html)
            if body:
                other_bodies.append(body)

    raw = await _raw_answer_pass(
        client, system=system, user=user, db=db, cfg=cfg
    )
    body = prepare_answer_body(raw) if raw else ""
    if body and should_regenerate_direct_answer(body, story, other_bodies):
        log.info(
            "Question answer too close to stored analysis/cache; regenerating: %s",
            question[:60],
        )
        raw2 = await _raw_answer_pass(
            client,
            system=system,
            user=user,
            db=db,
            cfg=cfg,
            extra_user=FOLLOWUP_ANSWER_DIRECT,
        )
        if raw2:
            body = prepare_answer_body(raw2)
    if body:
        ok, reason = await _check_answer(
            client, question=question, answer=body, context=user, db=db, cfg=cfg
        )
        if not ok:
            log.info("Answer failed check (%s), retrying: %s", reason, question[:60])
            raw3 = await _raw_answer_pass(
                client,
                system=system,
                user=user,
                db=db,
                cfg=cfg,
                extra_user=ANSWER_FIX.format(draft=body, reason=reason),
            )
            body = prepare_answer_body(raw3) if raw3 else ""
            if body:
                ok, reason = await _check_answer(
                    client, question=question, answer=body, context=user, db=db, cfg=cfg
                )
            if not body or not ok:
                log.warning(
                    "Answer failed check twice (%s); sending fallback: %s",
                    reason,
                    question[:60],
                )
                return _fallback_answer_html(question, story)
    if not body:
        return _fallback_answer_html(question, story)
    if answer_body_over_limit(body):
        log.info(
            "Question answer trimmed to %s words for: %s",
            count_words(body),
            question[:60],
        )
    return format_question_answer_html(question, body)


async def emergency_question_answer(
    client: AsyncAnthropic,
    *,
    question: str,
    story: Any | None,
    db: Database | None,
    cfg: Config | None,
    jargon_level: str = "standard",
) -> str:
    if story:
        story_block = _format_single_story_analysis(story)
        user = (
            f"Question: {question}\n\n"
            f"Primary story (reference facts only — do not copy sentences):\n"
            f"{story_block}\n\n"
            "Answer this question directly in one paragraph, max 80 words: the direct answer first, then one or two sentences of explanation, "
            "with wording that does not copy any stored analysis field."
        )
    else:
        user = (
            f"Question: {question}\n"
            "Answer this question directly in one paragraph, max 80 words: the direct answer first, then one or two sentences of explanation, "
            "with wording that does not copy any stored analysis field."
        )
    system = _answer_system_block(
        FOLLOWUP_ANSWER_BASE, question=question, jargon_level=jargon_level
    )
    return await _generate_question_answer_html(
        client,
        question=question,
        system=system,
        user=user,
        db=db,
        cfg=cfg,
        story=story,
        story_id=getattr(story, "id", None) if story else None,
        question_key=_normalize_question_key(question),
    )


async def answer_follow_up_question(
    client: AsyncAnthropic,
    *,
    question: str,
    headline: str,
    source_name: str,
    url: str,
    snippet: str | None,
    story_id: int | None = None,
    tavily: TavilyClient | None = None,
    db: Database | None = None,
    cfg: Config | None = None,
    jargon_level: str = "standard",
) -> str:
    log = logging.getLogger(__name__)
    tz = cfg.timezone if cfg else "Asia/Singapore"
    qkey = _normalize_question_key(question)

    story = db.get_story(story_id) if db and story_id is not None else None

    if db and story_id is not None:
        cached = db.get_cached_answer(story_id, qkey)
        hit = _cached_answer_for_story(db, story_id, qkey, story, cached)
        if hit:
            return hit
    story_block = (
        _format_single_story_analysis(story)
        if story
        else f"Headline: {headline}\nSource: {source_name}\nURL: {url}\nSummary: {snippet or ''}"
    )
    related_block = "(No other stored stories.)"
    if db:
        hits = db.search_stories_memory(question, limit=6)
        if story_id is not None:
            hits = [s for s in hits if s.id != story_id]
        if hits:
            related_block = _format_stories_memory_block(hits[:5])

    # The article page and the web search are fetched at the same time below.
    article_task = asyncio.create_task(
        _gather_source_block(
            url=url,
            headline=headline,
            snippet=snippet or (story.summary if story else None),
            for_analysis=False,
        )
    )
    notice: str | None = None
    allowed = False
    if db and cfg:
        from ai.tavily_budget import tavily_allowed, tavily_credit_exhausted

        allowed, notice = tavily_allowed(db, cfg)
        if tavily_credit_exhausted(db, cfg):
            log.warning("Tavily skipped (monthly credits exhausted) for Q: %s", question[:60])
    elif tavily and db:
        allowed = True
    web_block = ""
    if allowed and tavily:
        web_block = await asyncio.to_thread(
            tavily_enrich,
            tavily,
            headline=question,
            url=url,
            db=db,
            tz_name=tz,
        )
        if not web_block:
            log.info("Tavily empty results for Q: %s", question[:60])
    elif tavily and not allowed:
        log.info("Tavily not used (quota) for Q: %s", question[:60])
    article_block = await article_task
    source_block = article_block or "(No article text fetched.)"
    if web_block:
        source_block = f"{source_block}\n\nWeb search:\n{web_block}".strip()
    else:
        source_block = (
            f"{source_block}\n\n(Web search not used or returned nothing.)"
        ).strip()

    user = FOLLOWUP_ANSWER_USER.format(
        question=question,
        story_block=story_block,
        related_block=related_block,
        source_block=source_block,
    )
    system = _answer_system_block(
        FOLLOWUP_ANSWER_BASE, question=question, jargon_level=jargon_level
    )
    text = await _generate_question_answer_html(
        client,
        question=question,
        system=system,
        user=user,
        db=db,
        cfg=cfg,
        story=story,
        story_id=story_id,
        question_key=qkey,
    )
    if notice:
        text = f"<i>{notice}</i>\n\n{text}"
    if db and story_id is not None:
        body_check = None
        from ai.answer_quality import answer_body_from_html

        body_check = answer_body_from_html(text)
        other: list[str] = []
        for html in db.list_cached_answer_html_for_story(
            story_id, exclude_question_key=qkey
        ):
            b = answer_body_from_html(html)
            if b:
                other.append(b)
        from ai.answer_quality import should_regenerate_direct_answer

        if (
            body_check
            and not is_fallback_answer(text)
            and not should_regenerate_direct_answer(body_check, story, other)
        ):
            db.set_cached_answer(story_id, qkey, text)
    return text


def _format_stories_memory_block(stories: list[Any]) -> str:
    if not stories:
        return "(No matching stored stories.)"
    parts: list[str] = []
    for s in stories[:8]:
        # Stories are objects; plain dicts are accepted too. (getattr's
        # default was s.get(...), which crashed on every Story.)
        if isinstance(s, dict):
            headline = s.get("headline", "")
            summary = s.get("summary", "")
            why = s.get("why_it_matters", "")
        else:
            headline = getattr(s, "headline", "")
            summary = getattr(s, "summary", "")
            why = getattr(s, "why_it_matters", "")
        headline = clean_headline(headline or "")
        summary = summary or ""
        why = why or ""
        parts.append(
            f"• {headline}\n  What happened: {first_sentence(summary)}\n"
            f"  Why it matters: {first_sentence(str(why))}"
        )
    return "\n\n".join(parts)


async def answer_general_question(
    client: AsyncAnthropic,
    *,
    question: str,
    db: Database | None,
    tavily: TavilyClient | None = None,
    cfg: Config | None = None,
    jargon_level: str = "standard",
) -> str:
    log = logging.getLogger(__name__)
    tz = cfg.timezone if cfg else "Asia/Singapore"
    qkey = _normalize_question_key(question)
    if db:
        cached = db.get_cached_answer(None, qkey)
        if cached_answer_usable(cached):
            return cached
    hits = db.search_stories_memory(question, limit=8) if db else []
    memory_block = _format_stories_memory_block(hits)
    notice: str | None = None
    allowed = False
    if db and cfg:
        from ai.tavily_budget import tavily_allowed, tavily_credit_exhausted

        allowed, notice = tavily_allowed(db, cfg)
        if tavily_credit_exhausted(db, cfg):
            log.warning("Tavily skipped (monthly credits exhausted) for Q: %s", question[:60])
    web_block = ""
    if allowed and tavily:
        web_block = await asyncio.to_thread(
            tavily_enrich,
            tavily,
            headline=question,
            url="",
            db=db,
            tz_name=tz,
        )
        if not web_block:
            log.info("Tavily empty results for Q: %s", question[:60])
    elif tavily and not allowed:
        log.info("Tavily not used (quota) for Q: %s", question[:60])
    if not web_block:
        web_block = "(No web results retrieved.)"
    user = GENERAL_ANSWER_USER.format(
        question=question,
        memory_block=memory_block,
        web_block=web_block,
    )
    system = _answer_system_block(
        GENERAL_ANSWER_BASE, question=question, jargon_level=jargon_level
    )
    primary = hits[0] if hits else None
    text = await _generate_question_answer_html(
        client,
        question=question,
        system=system,
        user=user,
        db=db,
        cfg=cfg,
        story=primary,
        story_id=None,
        question_key=qkey,
    )
    if notice:
        text = f"<i>{notice}</i>\n\n{text}"
    if db and cached_answer_usable(text):
        from ai.answer_quality import answer_body_from_html, should_regenerate_direct_answer

        body_check = answer_body_from_html(text)
        if (
            body_check
            and not is_fallback_answer(text)
            and not should_regenerate_direct_answer(body_check, primary, [])
        ):
            db.set_cached_answer(None, qkey, text)
    return text


async def answer_digest_context_question(
    client: AsyncAnthropic,
    *,
    question: str,
    stories: list[Any],
    story_id: int | None = None,
    tavily: TavilyClient | None = None,
    db: Database | None = None,
    cfg: Config | None = None,
    jargon_level: str = "standard",
) -> str:
    log = logging.getLogger(__name__)
    tz = cfg.timezone if cfg else "Asia/Singapore"
    qkey = _normalize_question_key(question)
    primary_story = db.get_story(story_id) if db and story_id is not None else None
    if db and story_id is not None:
        cached = db.get_cached_answer(story_id, qkey)
        hit = _cached_answer_for_story(
            db, story_id, qkey, primary_story or (stories[0] if stories else None), cached
        )
        if hit:
            return hit
    stories_block = _format_stories_memory_block(stories)
    notice: str | None = None
    allowed = False
    if db and cfg:
        from ai.tavily_budget import tavily_allowed, tavily_credit_exhausted

        allowed, notice = tavily_allowed(db, cfg)
        if tavily_credit_exhausted(db, cfg):
            log.warning("Tavily skipped (monthly credits exhausted) for Q: %s", question[:60])
    web_block = ""
    if allowed and tavily:
        web_block = await asyncio.to_thread(
            tavily_enrich,
            tavily,
            headline=question,
            url=stories[0].url if stories else "",
            db=db,
            tz_name=tz,
        )
        if not web_block:
            log.info("Tavily empty results for Q: %s", question[:60])
    elif tavily and not allowed:
        log.info("Tavily not used (quota) for Q: %s", question[:60])
    if not web_block:
        web_block = "(No web results retrieved.)"
    user = MULTI_STORY_ANSWER_USER.format(
        question=question,
        stories_block=stories_block,
        web_block=web_block,
    )
    system = _answer_system_block(
        FOLLOWUP_ANSWER_BASE, question=question, jargon_level=jargon_level
    )
    primary = stories[0] if stories else None
    text = await _generate_question_answer_html(
        client,
        question=question,
        system=system,
        user=user,
        db=db,
        cfg=cfg,
        story=primary,
        story_id=story_id,
        question_key=qkey,
    )
    if notice:
        text = f"<i>{notice}</i>\n\n{text}"
    if db and story_id is not None:
        from ai.answer_quality import answer_body_from_html, should_regenerate_direct_answer

        body_check = answer_body_from_html(text)
        other: list[str] = []
        for html in db.list_cached_answer_html_for_story(
            story_id, exclude_question_key=qkey
        ):
            b = answer_body_from_html(html)
            if b:
                other.append(b)
        if (
            body_check
            and not is_fallback_answer(text)
            and not should_regenerate_direct_answer(body_check, primary, other)
        ):
            db.set_cached_answer(story_id, qkey, text)
    return text


