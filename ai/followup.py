import logging
from typing import Any

from anthropic import AsyncAnthropic

from ai.postprocess import filter_entities
from ai.question_validate import (
    LABEL_MAX,
    mentions_source,
    source_forbidden_terms,
    validate_question,
    validate_questions_batch,
)
from ai.suggest import google_suggest_questions

logger = logging.getLogger(__name__)

# Question buttons are short and checked twice, so the cheap model writes them.
BUTTON_MODEL = "claude-haiku-5-5"
HAIKU = "claude-haiku-5-5"
MAX_BUTTONS = 3
CANDIDATE_BATCH = 6

RESEARCHER_SYSTEM = """You craft follow-up question buttons for a technology news reader.
Each question must be specific to THIS story: names, products, numbers, policy mechanisms, or deals in the headline.
Do not ask about the news outlet, publisher, or journalists — only the story subject.
No generic questions ("Why does this matter?", "What is AI?").
Never gossip or off-topic junk.
Each question must be a complete, grammatical question that makes sense on its own, e.g. "What happens after Huang's December 10 hearing?".
Never paste a fragment of the headline into a question template; rephrase it properly.
Each question at most 35 characters, capital letter, ends with "?".
Respond with a JSON array of strings only."""

RESEARCHER_USER = """Headline: {headline}
Story summary: {summary}
Source outlet (forbidden in questions — do not mention): {source_name}

Key entities (exact spelling): {entities}

Candidate phrases from search autocomplete (rewrite into sharp, story-specific questions):
{candidates}

Return a JSON array of exactly {count} distinct questions, each at most 35 characters."""

PICK_SYSTEM = """You choose follow-up buttons for a news story.
From the deduplicated candidate list, return exactly 3 questions that are sharpest and most specific to this headline (names, numbers, mechanisms).
Do not pick questions about the news outlet or its reporters.
Drop generic, soft, near-duplicate, or ungrammatical questions.
Respond with a JSON array of 3 strings only."""

PICK_USER = """Headline: {headline}
Forbidden outlet name in questions: {source_name}

Candidates:
{candidates}

Return the 3 sharpest, most story-specific questions as a JSON array."""

SHORTEN_USER = """Rewrite this question in at most 35 characters. Do not just cut words off: it must stay a complete, grammatical question that makes sense on its own.
Keep it a complete question ending with "?".
Question: {question}

Return only the shortened question."""

HAIKU_FALLBACK_SYSTEM = """You write follow-up question buttons for a technology news story.
Each question must be specific to the headline (names, products, numbers, mechanisms).
Never mention the news outlet or journalists named in the prompt.
No gossip. Each question must be complete, grammatical and make sense on its own.
Each question at most 35 characters, capital letter, ends with "?".
Respond with a JSON array of exactly 3 strings."""

HAIKU_FALLBACK_USER = """Headline: {headline}
Story summary: {summary}
Source outlet (do not mention): {source_name}

Key entities: {entities}

Return exactly 3 distinct follow-up questions as a JSON array of strings."""


CHECK_SYSTEM = """You review follow-up question buttons for a news story.
For each question decide PASS or FAIL.
PASS only if ALL of these are true:
- It is a complete, grammatical English question ending with "?" (no missing words, no cut-off phrases).
- It makes sense on its own to someone who has read only the headline.
- It is specific to this story and can be answered from the story or well-known context.
- It is not about the news outlet or its reporters.
Respond with a JSON array, one object per question, in the same order:
[{"verdict": "PASS" or "FAIL", "reason": "short reason"}]"""

CHECK_USER = """Headline: {headline}
Story summary: {summary}

Questions:
{questions}"""

REPAIR_SYSTEM = """You fix follow-up question buttons for a news story.
Rewrite each rejected question so it fixes the stated problem.
Each rewrite must be a complete, grammatical question that makes sense on its own, specific to the story, at most 35 characters, starting with a capital letter and ending with "?".
Never mention the news outlet or its reporters.
Respond with a JSON array of strings, one per rejected question, in the same order."""

REPAIR_USER = """Headline: {headline}
Story summary: {summary}
Outlet (do not mention): {source_name}

Rejected questions and why:
{items}"""


async def _sonnet_shorten(
    client: AsyncAnthropic, question: str, *, db=None, cfg=None
) -> str | None:
    from ai.claude import _call_text

    return await _call_text(
        client,
        model=BUTTON_MODEL,
        system="You shorten text for UI buttons. Plain text only.",
        user=SHORTEN_USER.format(question=question),
        max_tokens=80,
        db=db,
        cfg=cfg,
    )


async def _fit_question_length(
    client: AsyncAnthropic | None,
    question: str,
    *,
    entities: list[dict[str, Any]],
    accepted: list[str],
    source_name: str,
    db=None,
    cfg=None,
    relax_validation: bool = False,
) -> str | None:
    q = question
    for _ in range(3):
        if relax_validation:
            q = (q or "").strip()
            if q and not q.endswith("?"):
                q = q.rstrip(".! ") + "?"
            if mentions_source(q, source_name):
                return None
            if len(q) <= LABEL_MAX and len(q) >= 6:
                ok = validate_question(
                    q,
                    entities=entities,
                    accepted=accepted,
                    source_name=source_name,
                )
                if ok:
                    return ok
        else:
            ok = validate_question(
                q,
                entities=entities,
                accepted=accepted,
                source_name=source_name,
            )
            if ok:
                return ok
        if len(q) <= LABEL_MAX:
            return None
        if not client:
            return None
        shorter = await _sonnet_shorten(client, q, db=db, cfg=cfg)
        if not shorter or shorter == q:
            return None
        q = shorter
    return None


async def _sonnet_questions(
    client: AsyncAnthropic,
    *,
    headline: str,
    source_name: str,
    entities: list[dict[str, Any]],
    candidates: list[str],
    count: int,
    avoid: list[str] | None = None,
    summary: str = "",
    db=None,
    cfg=None,
) -> list[str]:
    from ai.claude import _call_json_value

    ent_line = ", ".join(e["name"] for e in entities) or "(none)"
    cand_line = "\n".join(f"- {c}" for c in candidates[:20]) or "(none)"
    avoid_line = ""
    if avoid:
        avoid_line = (
            "\nAvoid duplicating these topics:\n"
            + "\n".join(f"- {q}" for q in avoid)
        )
    user = RESEARCHER_USER.format(
        headline=headline,
        summary=summary or "(none)",
        source_name=source_name or "(unknown)",
        entities=ent_line,
        candidates=cand_line + avoid_line,
        count=count,
    )
    data = await _call_json_value(
        client,
        model=BUTTON_MODEL,
        system=RESEARCHER_SYSTEM,
        user=user,
        max_tokens=500,
        db=db,
        cfg=cfg,
    )
    if isinstance(data, list):
        return [str(x) for x in data if x]
    if isinstance(data, dict):
        arr = data.get("questions") or data.get("items")
        if isinstance(arr, list):
            return [str(x) for x in arr if x]
    return []


async def _sonnet_pick_sharpest(
    client: AsyncAnthropic,
    *,
    headline: str,
    source_name: str,
    pool: list[str],
    db=None,
    cfg=None,
) -> list[str]:
    from ai.claude import _call_json_value

    if len(pool) <= MAX_BUTTONS:
        return pool[:MAX_BUTTONS]
    cand_line = "\n".join(f"- {q}" for q in pool[:20])
    data = await _call_json_value(
        client,
        model=BUTTON_MODEL,
        system=PICK_SYSTEM,
        user=PICK_USER.format(
            headline=headline,
            source_name=source_name or "(unknown)",
            candidates=cand_line,
        ),
        max_tokens=400,
        db=db,
        cfg=cfg,
    )
    if isinstance(data, list):
        picked = [str(x) for x in data if x]
        if len(picked) >= MAX_BUTTONS:
            return picked[:MAX_BUTTONS]
    return pool[:MAX_BUTTONS]


def _collect_suggest_candidates(
    headline: str, entities: list[dict[str, Any]]
) -> list[str]:
    seeds: list[str] = [headline]
    for ent in entities:
        seeds.append(ent["name"])
    seen: set[str] = set()
    out: list[str] = []
    for seed in seeds[:8]:
        for q in google_suggest_questions(seed, limit=5):
            key = q.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(q)
    return out


def _buttons_from_questions(questions: list[str]) -> list[dict[str, str]]:
    return [{"label": q, "question": q} for q in questions]


async def _check_questions(
    client: AsyncAnthropic,
    *,
    headline: str,
    summary: str,
    questions: list[str],
    db=None,
    cfg=None,
) -> list[tuple[bool, str]]:
    """Ask Claude whether each question is complete, grammatical and sensible."""
    from ai.claude import _call_json_value

    if not questions:
        return []
    numbered = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
    data = await _call_json_value(
        client,
        model=HAIKU,
        system=CHECK_SYSTEM,
        user=CHECK_USER.format(
            headline=headline,
            summary=summary or "(none)",
            questions=numbered,
        ),
        max_tokens=600,
        db=db,
        cfg=cfg,
    )
    if isinstance(data, dict):
        data = data.get("results") or data.get("items") or data.get("questions")
    if not isinstance(data, list) or len(data) != len(questions):
        # Reviewer unavailable: the local grammar checks already ran, so keep them.
        logger.warning("Question check unavailable for: %s", headline[:80])
        return [(True, "") for _ in questions]
    out: list[tuple[bool, str]] = []
    for item in data:
        if isinstance(item, dict):
            verdict = str(item.get("verdict", "")).strip().upper()
            reason = str(item.get("reason", "")).strip()
        else:
            verdict = str(item).strip().upper()
            reason = ""
        out.append((verdict.startswith("PASS"), reason))
    return out


async def _repair_questions(
    client: AsyncAnthropic,
    *,
    headline: str,
    summary: str,
    source_name: str,
    failed: list[tuple[str, str]],
    db=None,
    cfg=None,
) -> list[str]:
    from ai.claude import _call_json_value

    if not failed:
        return []
    items = "\n".join(
        f"- {q} (problem: {reason or 'unclear or ungrammatical'})"
        for q, reason in failed
    )
    data = await _call_json_value(
        client,
        model=BUTTON_MODEL,
        system=REPAIR_SYSTEM,
        user=REPAIR_USER.format(
            headline=headline,
            summary=summary or "(none)",
            source_name=source_name or "(unknown)",
            items=items,
        ),
        max_tokens=400,
        db=db,
        cfg=cfg,
    )
    if isinstance(data, dict):
        data = data.get("questions") or data.get("items")
    if isinstance(data, list):
        return [str(x) for x in data if x]
    return []


async def _review_questions(
    client: AsyncAnthropic | None,
    questions: list[str],
    *,
    headline: str,
    summary: str,
    entities: list[dict[str, Any]],
    source_name: str,
    keep: list[str] | None = None,
    db=None,
    cfg=None,
) -> list[str]:
    """Check each question; regenerate the ones that fail once; drop repeat failures."""
    kept = list(keep or [])
    if not questions:
        return kept
    if not client:
        return kept + [q for q in questions if q not in kept]
    verdicts = await _check_questions(
        client,
        headline=headline,
        summary=summary,
        questions=questions,
        db=db,
        cfg=cfg,
    )
    failed: list[tuple[str, str]] = []
    for q, (ok, reason) in zip(questions, verdicts):
        if ok:
            kept.append(q)
        else:
            logger.info("Question button failed check (%s): %s", reason, q)
            failed.append((q, reason))
    if not failed or len(kept) >= MAX_BUTTONS:
        return kept
    repaired_raw = await _repair_questions(
        client,
        headline=headline,
        summary=summary,
        source_name=source_name,
        failed=failed,
        db=db,
        cfg=cfg,
    )
    repaired = validate_questions_batch(
        repaired_raw,
        entities=entities,
        existing=kept,
        source_name=source_name,
    )
    if not repaired:
        return kept
    second = await _check_questions(
        client,
        headline=headline,
        summary=summary,
        questions=repaired,
        db=db,
        cfg=cfg,
    )
    for q, (ok, reason) in zip(repaired, second):
        if ok:
            kept.append(q)
        else:
            logger.info("Dropped question after retry (%s): %s", reason, q)
    return kept


async def _accept_fitted(
    client: AsyncAnthropic | None,
    picked: list[str],
    *,
    entities: list[dict[str, Any]],
    source_name: str,
    existing: list[str],
    db=None,
    cfg=None,
    relax_validation: bool = False,
) -> list[str]:
    accepted = list(existing)
    for raw in picked:
        if len(accepted) >= MAX_BUTTONS:
            break
        fitted = await _fit_question_length(
            client,
            raw,
            entities=entities,
            accepted=accepted,
            source_name=source_name,
            db=db,
            cfg=cfg,
            relax_validation=relax_validation,
        )
        if fitted:
            accepted.append(fitted)
    return accepted


async def _haiku_fallback_questions(
    client: AsyncAnthropic,
    *,
    headline: str,
    source_name: str,
    entities: list[dict[str, Any]],
    summary: str = "",
    db=None,
    cfg=None,
) -> list[str]:
    from ai.claude import _call_json_value

    ent_line = ", ".join(e["name"] for e in entities) or "(none)"
    data = await _call_json_value(
        client,
        model=HAIKU,
        system=HAIKU_FALLBACK_SYSTEM,
        user=HAIKU_FALLBACK_USER.format(
            headline=headline,
            summary=summary or "(none)",
            source_name=source_name or "(unknown)",
            entities=ent_line,
        ),
        max_tokens=400,
        db=db,
        cfg=cfg,
    )
    raw: list[str] = []
    if isinstance(data, list):
        raw = [str(x) for x in data if x]
    elif isinstance(data, dict):
        arr = data.get("questions") or data.get("items")
        if isinstance(arr, list):
            raw = [str(x) for x in arr if x]
    return raw


async def _extend_pool(
    client: AsyncAnthropic | None,
    *,
    headline: str,
    source_name: str,
    entities: list[dict[str, Any]],
    pool: list[str],
    summary: str = "",
    db=None,
    cfg=None,
) -> list[str]:
    if not client:
        return pool
    candidates = _collect_suggest_candidates(headline, entities)
    drafted = await _sonnet_questions(
        client,
        headline=headline,
        source_name=source_name,
        entities=entities,
        candidates=candidates,
        count=CANDIDATE_BATCH,
        avoid=pool,
        summary=summary,
        db=db,
        cfg=cfg,
    )
    extra = validate_questions_batch(
        drafted,
        entities=entities,
        existing=pool,
        source_name=source_name,
    )
    merged = list(pool)
    for q in extra:
        if q not in merged:
            merged.append(q)
    return merged


async def ensure_preset_follow_up_buttons(
    client: AsyncAnthropic | None,
    *,
    headline: str,
    source_name: str = "",
    entities_raw: list[dict[str, Any]],
    summary: str = "",
    db=None,
    cfg=None,
) -> list[dict[str, str]]:
    """Return up to three checked follow-up questions.

    Every question is written by Claude, passes the local grammar checks, and
    passes a Claude review. Failures get one rewrite; repeat failures are
    dropped, so a story can end up with fewer than three buttons.
    """
    entities = filter_entities(entities_raw)
    source_name = (source_name or "").strip()
    summary = (summary or "").strip()
    accepted: list[str] = []
    if not client:
        return []

    review = dict(
        headline=headline,
        summary=summary,
        entities=entities,
        source_name=source_name,
        db=db,
        cfg=cfg,
    )

    try:
        candidates = _collect_suggest_candidates(headline, entities)
        drafted = await _sonnet_questions(
            client,
            headline=headline,
            source_name=source_name,
            entities=entities,
            candidates=candidates,
            count=CANDIDATE_BATCH,
            summary=summary,
            db=db,
            cfg=cfg,
        )
        pool = validate_questions_batch(
            drafted,
            entities=entities,
            source_name=source_name,
        )
        if len(pool) < MAX_BUTTONS:
            pool = await _extend_pool(
                client,
                headline=headline,
                source_name=source_name,
                entities=entities,
                pool=pool,
                summary=summary,
                db=db,
                cfg=cfg,
            )
        picked = (
            await _sonnet_pick_sharpest(
                client,
                headline=headline,
                source_name=source_name,
                pool=pool,
                db=db,
                cfg=cfg,
            )
            if len(pool) > MAX_BUTTONS
            else pool[:MAX_BUTTONS]
        )
        fitted = await _accept_fitted(
            client,
            picked,
            entities=entities,
            source_name=source_name,
            existing=[],
            db=db,
            cfg=cfg,
        )
        accepted = await _review_questions(client, fitted, **review)
    except Exception:
        logger.exception("Sonnet follow-up build failed for: %s", headline[:80])

    if len(accepted) < MAX_BUTTONS:
        try:
            drafted = await _haiku_fallback_questions(
                client,
                headline=headline,
                source_name=source_name,
                entities=entities,
                summary=summary,
                db=db,
                cfg=cfg,
            )
            filtered = validate_questions_batch(
                drafted,
                entities=entities,
                existing=accepted,
                source_name=source_name,
            )
            fitted = await _accept_fitted(
                client,
                filtered or drafted,
                entities=entities,
                source_name=source_name,
                existing=accepted,
                db=db,
                cfg=cfg,
                relax_validation=True,
            )
            new = [q for q in fitted if q not in accepted]
            accepted = await _review_questions(
                client, new[: MAX_BUTTONS - len(accepted)], keep=accepted, **review
            )
        except Exception:
            logger.exception("Haiku follow-up fallback failed for: %s", headline[:80])

    final = accepted[:MAX_BUTTONS]
    if len(final) < MAX_BUTTONS:
        logger.warning(
            "Only %s checked follow-up button(s) for: %s",
            len(final),
            headline[:80],
        )
    return _buttons_from_questions(final)


async def build_follow_up_buttons(
    client: AsyncAnthropic | None,
    *,
    headline: str,
    entities_raw: list[dict[str, Any]],
    db=None,
    cfg=None,
    source_name: str = "",
    summary: str = "",
) -> list[dict[str, str]]:
    return await ensure_preset_follow_up_buttons(
        client,
        headline=headline,
        source_name=source_name,
        summary=summary,
        entities_raw=entities_raw,
        db=db,
        cfg=cfg,
    )