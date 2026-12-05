"""Group stories in a report that cover the same event (e.g. two outlets on one TSMC deal)."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

SAME_EVENT_MODEL = "claude-haiku-5-5"

SAME_EVENT_SYSTEM = """You spot duplicate news stories in a tech news digest.
Group stories ONLY when they report the same specific event: the same announcement, deal, filing, launch, ruling or incident.
Stories that are merely on the same topic or about the same company, but describe different events, must stay separate.
Respond with JSON only: {"groups": [[id, id, ...], ...]} listing only groups of 2 or more ids. Use {"groups": []} if there are none."""

SAME_EVENT_USER = """Stories (id: headline | summary):
{lines}"""

# Remember results per set of story ids so repeat reports do not call Claude again.
_cache: dict[tuple[int, ...], list[list[int]]] = {}


async def group_same_event(
    client: Any,
    stories: list[Any],
    *,
    db=None,
    cfg=None,
) -> list[tuple[Any, list[Any]]]:
    """Return [(main_story, [same_event_stories...]), ...] in the original order.

    The first (highest-ranked) story in each group stays as the main item.
    On any failure every story is returned on its own.
    """
    singles = [(s, []) for s in stories]
    if client is None or len(stories) < 2:
        return singles

    key = tuple(sorted(int(s.id) for s in stories))
    groups = _cache.get(key)
    if groups is None:
        from ai.claude import _call_json_value

        lines = "\n".join(
            f"{s.id}: {(s.headline or '').strip()} | {(s.summary or '').strip()[:300]}"
            for s in stories
        )
        data = await _call_json_value(
            client,
            model=SAME_EVENT_MODEL,
            system=SAME_EVENT_SYSTEM,
            user=SAME_EVENT_USER.format(lines=lines),
            max_tokens=300,
            db=db,
            cfg=cfg,
        )
        if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
            logger.warning("Same-event check unavailable; showing stories separately")
            return singles
        groups = []
        for g in data["groups"]:
            if isinstance(g, list):
                ids = []
                for x in g:
                    try:
                        ids.append(int(x))
                    except (TypeError, ValueError):
                        continue
                if len(ids) >= 2:
                    groups.append(ids)
        _cache[key] = groups
        if len(_cache) > 200:
            _cache.clear()

    return apply_groups(stories, groups)


def apply_groups(
    stories: list[Any], groups: list[list[int]]
) -> list[tuple[Any, list[Any]]]:
    by_id = {int(s.id): s for s in stories}
    group_of: dict[int, int] = {}
    for gi, ids in enumerate(groups):
        for sid in ids:
            if sid in by_id and sid not in group_of:
                group_of[sid] = gi
    out: list[tuple[Any, list[Any]]] = []
    placed: dict[int, int] = {}
    for s in stories:
        gi = group_of.get(int(s.id))
        if gi is None:
            out.append((s, []))
            continue
        if gi in placed:
            out[placed[gi]][1].append(s)
        else:
            placed[gi] = len(out)
            out.append((s, []))
    return out


NEW_VS_SAVED_USER = """Saved stories (id: headline):
{saved}

New stories (id: headline | snippet):
{new}"""


async def group_new_stories(
    client: Any,
    new_items: list[Any],
    saved_stories: list[Any],
    *,
    db=None,
    cfg=None,
) -> list[list[str]] | None:
    """Group new feed items (ids N0, N1, ...) with each other and with saved
    stories (ids S<story id>) when they report the same specific event.

    Returns groups of 2+ ids, or None if the check is unavailable.
    """
    if client is None or not new_items:
        return []
    if len(new_items) < 2 and not saved_stories:
        return []
    from ai.claude import _call_json_value

    saved = "\n".join(
        f"S{s.id}: {(s.headline or '').strip()}" for s in saved_stories
    ) or "(none)"
    new = "\n".join(
        f"N{i}: {(it.headline or '').strip()} | {(it.summary_snippet or '').strip()[:200]}"
        for i, it in enumerate(new_items)
    )
    data = await _call_json_value(
        client,
        model=SAME_EVENT_MODEL,
        system=SAME_EVENT_SYSTEM.replace(
            "listing only groups", "using the ids exactly as given (like N3 or S120), listing only groups"
        ),
        user=NEW_VS_SAVED_USER.format(saved=saved, new=new),
        max_tokens=400,
        db=db,
        cfg=cfg,
    )
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        return None
    valid_new = {f"N{i}" for i in range(len(new_items))}
    valid_saved = {f"S{s.id}" for s in saved_stories}
    groups: list[list[str]] = []
    for g in data["groups"]:
        if not isinstance(g, list):
            continue
        ids = [str(x).strip().upper() for x in g]
        ids = [x for x in ids if x in valid_new or x in valid_saved]
        # A group only matters if it has a new story in it.
        if len(ids) >= 2 and any(x in valid_new for x in ids):
            groups.append(ids)
    return groups
