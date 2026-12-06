import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from news.dedupe import headlines_similar
from news.diversity import (
    coverage_note_for_regions,
    is_geopolitical_text,
    regions_for_sources,
)
from news.verification import assess_story_sources

JARGON_LEVELS = ("beginner", "standard", "expert")


def _safe_int(value: Any, default: int, low: int, high: int) -> int:
    """Claude's numbers can arrive as null, "7" or "7/10": never crash on them."""
    try:
        n = int(str(value).split("/")[0].strip())
    except (TypeError, ValueError):
        return default
    return max(low, min(high, n))
WHO_PROFILE_MAX_AGE_DAYS = 30


@dataclass
class Entity:
    id: int
    name: str
    type: str
    short_bio: str
    story_ids: list[int]
    who_profile: str | None
    who_profile_at: str | None


@dataclass
class Story:
    id: int
    url: str
    headline: str
    source_name: str
    published_at: str | None
    summary: str
    why_it_matters: str
    historical_parallels: str
    cover_image_url: str | None
    key_terms: list[dict[str, str]]
    hype: int
    hype_reason: str
    myth_vs_fact: dict[str, str] | None
    sg_angle: str | None
    importance: int
    verification_status: str
    reliability_score: int
    reliability_reason: str
    coverage_note: str | None
    is_geopolitical: bool
    period_brief: str | None
    seen: bool
    instant_sent: bool
    queued: bool
    created_at: str
    headline_emoji: str | None = None
    # False until the full analysis is written (on first open of the story).
    analysis_done: bool = True
    # Shorter headline to show when the original is too long.
    short_headline: str | None = None


class Database:
    def __init__(self, db_path: str):
        self.path = Path(db_path)
        if not self.path.is_absolute():
            self.path = Path(__file__).resolve().parent.parent / db_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._migrate_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS stories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL UNIQUE,
                    headline TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    published_at TEXT,
                    summary TEXT NOT NULL DEFAULT '',
                    why_it_matters TEXT NOT NULL DEFAULT '',
                    historical_parallels TEXT NOT NULL DEFAULT '',
                    cover_image_url TEXT,
                    key_terms TEXT NOT NULL DEFAULT '[]',
                    hype INTEGER NOT NULL DEFAULT 1,
                    hype_reason TEXT NOT NULL DEFAULT '',
                    myth_vs_fact TEXT,
                    sg_angle TEXT,
                    importance INTEGER NOT NULL DEFAULT 1,
                    verification_status TEXT NOT NULL DEFAULT 'Partly verified',
                    reliability_score INTEGER NOT NULL DEFAULT 5,
                    reliability_reason TEXT NOT NULL DEFAULT '',
                    period_brief TEXT,
                    coverage_note TEXT,
                    is_geopolitical INTEGER NOT NULL DEFAULT 0,
                    seen INTEGER NOT NULL DEFAULT 0,
                    instant_sent INTEGER NOT NULL DEFAULT 0,
                    queued INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS story_sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    story_id INTEGER NOT NULL,
                    source_name TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    UNIQUE(story_id, source_url),
                    FOREIGN KEY (story_id) REFERENCES stories(id)
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_stories_importance ON stories(importance DESC);
                CREATE INDEX IF NOT EXISTS idx_stories_created ON stories(created_at DESC);
                CREATE TABLE IF NOT EXISTS entities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    normalized_name TEXT NOT NULL UNIQUE,
                    type TEXT NOT NULL,
                    short_bio TEXT NOT NULL DEFAULT '',
                    story_ids TEXT NOT NULL DEFAULT '[]',
                    who_profile TEXT,
                    who_profile_at TEXT
                );
                CREATE TABLE IF NOT EXISTS story_entities (
                    story_id INTEGER NOT NULL,
                    entity_id INTEGER NOT NULL,
                    PRIMARY KEY (story_id, entity_id),
                    FOREIGN KEY (story_id) REFERENCES stories(id),
                    FOREIGN KEY (entity_id) REFERENCES entities(id)
                );
                CREATE TABLE IF NOT EXISTS usage_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    month_key TEXT NOT NULL,
                    service TEXT NOT NULL,
                    model TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_usage_month ON usage_log(month_key);
                CREATE TABLE IF NOT EXISTS telegram_message_map (
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    story_id INTEGER,
                    story_ids TEXT NOT NULL DEFAULT '[]',
                    PRIMARY KEY (chat_id, message_id)
                );
                CREATE INDEX IF NOT EXISTS idx_telegram_map_story ON telegram_message_map(story_id);
                CREATE TABLE IF NOT EXISTS question_answer_cache (
                    story_id INTEGER NOT NULL DEFAULT 0,
                    question_key TEXT NOT NULL,
                    answer_html TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (story_id, question_key)
                );
                CREATE TABLE IF NOT EXISTS story_topics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slug TEXT NOT NULL UNIQUE,
                    label TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS story_topic_links (
                    story_id INTEGER NOT NULL,
                    topic_id INTEGER NOT NULL,
                    is_primary INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (story_id, topic_id),
                    FOREIGN KEY (story_id) REFERENCES stories(id),
                    FOREIGN KEY (topic_id) REFERENCES story_topics(id)
                );
                CREATE INDEX IF NOT EXISTS idx_story_topic_links_topic
                    ON story_topic_links(topic_id);
                CREATE TABLE IF NOT EXISTS rejected_urls (
                    url TEXT NOT NULL PRIMARY KEY,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS url_short_cache (
                    original_url TEXT NOT NULL PRIMARY KEY,
                    short_url TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def _migrate_schema(self) -> None:
        with self._conn() as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(stories)")}
            adds = [
                ("historical_parallels", "TEXT NOT NULL DEFAULT ''"),
                ("cover_image_url", "TEXT"),
                ("verification_status", "TEXT NOT NULL DEFAULT 'Partly verified'"),
                ("reliability_score", "INTEGER NOT NULL DEFAULT 5"),
                ("reliability_reason", "TEXT NOT NULL DEFAULT ''"),
                ("period_brief", "TEXT"),
                ("coverage_note", "TEXT"),
                ("is_geopolitical", "INTEGER NOT NULL DEFAULT 0"),
                ("follow_up_buttons", "TEXT"),
                ("headline_emoji", "TEXT"),
                # Stories saved before lazy analysis already have it: default 1.
                ("analysis_done", "INTEGER NOT NULL DEFAULT 1"),
                ("short_headline", "TEXT"),
            ]
            for name, ddl in adds:
                if name not in cols:
                    conn.execute(f"ALTER TABLE stories ADD COLUMN {name} {ddl}")
            if "verified" in cols:
                conn.execute(
                    """
                    UPDATE stories SET verification_status = CASE
                        WHEN verified = 1 THEN 'Partly verified'
                        ELSE 'Unverified'
                    END WHERE verification_status = 'Partly verified' OR verification_status = ''
                    """
                )
            cleared = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("follow_up_buttons_cleared_v4",),
            ).fetchone()
            if not cleared and "follow_up_buttons" in cols:
                conn.execute("UPDATE stories SET follow_up_buttons = NULL")
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    ("follow_up_buttons_cleared_v4", "1"),
                )
            # Claude costs were logged with out-of-date prices (too high).
            # Recompute them once from the stored token counts.
            repriced = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("usage_costs_repriced_v1",),
            ).fetchone()
            if not repriced:
                from config import CLAUDE_PRICE_PER_MILLION

                for model, (inp, out) in CLAUDE_PRICE_PER_MILLION.items():
                    conn.execute(
                        "UPDATE usage_log SET cost_usd = "
                        "(input_tokens * ? + output_tokens * ?) / 1000000.0 "
                        "WHERE service = 'claude' AND model = ?",
                        (inp, out, model),
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    ("usage_costs_repriced_v1", "1"),
                )
            cleared5 = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("follow_up_buttons_cleared_v5",),
            ).fetchone()
            if not cleared5:
                conn.execute("UPDATE stories SET follow_up_buttons = NULL")
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    ("follow_up_buttons_cleared_v5", "1"),
                )
            cleared6 = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("follow_up_buttons_cleared_v6",),
            ).fetchone()
            if not cleared6:
                conn.execute("UPDATE stories SET follow_up_buttons = NULL")
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    ("follow_up_buttons_cleared_v6", "1"),
                )
            conn.execute(
                "DELETE FROM url_short_cache WHERE original_url = short_url"
            )
            cleared7 = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("follow_up_buttons_cleared_v7",),
            ).fetchone()
            if not cleared7:
                conn.execute("UPDATE stories SET follow_up_buttons = NULL")
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    ("follow_up_buttons_cleared_v7", "1"),
                )
            # Retry headlines whose first shortening attempt gave up.
            if not conn.execute(
                "SELECT value FROM settings WHERE key = 'short_headline_retry_v1'"
            ).fetchone():
                conn.execute(
                    "UPDATE stories SET short_headline = NULL WHERE short_headline = ''"
                )
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) "
                    "VALUES ('short_headline_retry_v1', '1')"
                )
            # v2: short headlines were in Title Case; rewrite in sentence case.
            if not conn.execute(
                "SELECT value FROM settings WHERE key = 'short_headline_retry_v2'"
            ).fetchone():
                conn.execute("UPDATE stories SET short_headline = NULL")
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) "
                    "VALUES ('short_headline_retry_v2', '1')"
                )
            # Google News links saved the Google News logo as the cover image.
            conn.execute(
                "UPDATE stories SET cover_image_url = NULL "
                "WHERE url LIKE '%news.google.com%'"
            )
            # v8: questions shortened to fit a phone; rewrite on next open.
            cleared8 = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("follow_up_buttons_cleared_v8",),
            ).fetchone()
            if not cleared8:
                conn.execute("UPDATE stories SET follow_up_buttons = NULL")
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    ("follow_up_buttons_cleared_v8", "1"),
                )
            self._seed_story_topics(conn)
            wk = conn.execute(
                "SELECT value FROM settings WHERE key = ?", ("weekly_report_enabled",)
            ).fetchone()
            if not wk:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?)",
                    ("weekly_report_enabled", "1"),
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS question_answer_cache (
                    story_id INTEGER NOT NULL DEFAULT 0,
                    question_key TEXT NOT NULL,
                    answer_html TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (story_id, question_key)
                )
                """
            )
            dropped = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("saved_stories_dropped_v1",),
            ).fetchone()
            if not dropped:
                conn.execute("DROP TABLE IF EXISTS saved_stories")
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    ("saved_stories_dropped_v1", "1"),
                )
            # v8: buttons and answers made before the question/answer checks
            # existed may be broken, so rebuild them on demand (one time only).
            cleared8 = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("follow_up_buttons_cleared_v8",),
            ).fetchone()
            if not cleared8:
                conn.execute("UPDATE stories SET follow_up_buttons = NULL")
                conn.execute("DELETE FROM question_answer_cache")
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    ("follow_up_buttons_cleared_v8", "1"),
                )
            # v9: answers saved before the longer-answer change were cut short.
            cleared9 = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ("answer_cache_cleared_v9",),
            ).fetchone()
            if not cleared9:
                conn.execute("DELETE FROM question_answer_cache")
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    ("answer_cache_cleared_v9", "1"),
                )

    DEFAULT_STORY_TOPIC_SLUGS = (
        "nvidia",
        "chip-exports",
        "open-models",
        "ai-regulation",
        "openai",
        "china-ai",
        "robotics",
        "semiconductors",
        "antitrust",
        "privacy",
        "google-ai",
        "anthropic",
        "enterprise-ai",
        "cybersecurity",
        "startups",
    )

    def _seed_story_topics(self, conn: sqlite3.Connection) -> None:
        now = datetime.now(timezone.utc).isoformat()
        for slug in self.DEFAULT_STORY_TOPIC_SLUGS:
            label = slug.replace("-", " ").title()
            conn.execute(
                """
                INSERT OR IGNORE INTO story_topics (slug, label, created_at)
                VALUES (?, ?, ?)
                """,
                (slug, label, now),
            )

    def list_story_topic_slugs(self) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT slug FROM story_topics ORDER BY slug"
            ).fetchall()
        return [r["slug"] for r in rows]

    def ensure_story_topic(self, slug: str) -> int:
        slug = slug.strip().lower()
        label = slug.replace("-", " ").title()
        now = datetime.now(timezone.utc).isoformat()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO story_topics (slug, label, created_at)
                VALUES (?, ?, ?)
                """,
                (slug, label, now),
            )
            row = conn.execute(
                "SELECT id FROM story_topics WHERE slug = ?", (slug,)
            ).fetchone()
        return int(row["id"]) if row else 0

    def set_story_topic_slugs(self, story_id: int, slugs: list[str]) -> None:
        if not slugs:
            return
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM story_topic_links WHERE story_id = ?", (story_id,)
            )
            for i, slug in enumerate(slugs[:3]):
                topic_id = self.ensure_story_topic(slug)
                if not topic_id:
                    continue
                conn.execute(
                    """
                    INSERT OR REPLACE INTO story_topic_links
                    (story_id, topic_id, is_primary) VALUES (?, ?, ?)
                    """,
                    (story_id, topic_id, 1 if i == 0 else 0),
                )

    def primary_topic_slug(self, story_id: int) -> str | None:
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT st.slug FROM story_topics st
                JOIN story_topic_links stl ON stl.topic_id = st.id
                WHERE stl.story_id = ? AND stl.is_primary = 1
                """,
                (story_id,),
            ).fetchone()
            if row:
                return row["slug"]
            row = conn.execute(
                """
                SELECT st.slug FROM story_topics st
                JOIN story_topic_links stl ON stl.topic_id = st.id
                WHERE stl.story_id = ?
                ORDER BY st.slug LIMIT 1
                """,
                (story_id,),
            ).fetchone()
        return row["slug"] if row else None

    def story_topic_slugs(self, story_id: int) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT st.slug FROM story_topics st
                JOIN story_topic_links stl ON stl.topic_id = st.id
                WHERE stl.story_id = ?
                ORDER BY stl.is_primary DESC, st.slug
                """,
                (story_id,),
            ).fetchall()
        return [r["slug"] for r in rows]

    def earlier_stories_for_topic(
        self, story_id: int, topic_slug: str, *, limit: int = 8
    ) -> list[Story]:
        with self._conn() as conn:
            cur = conn.execute(
                "SELECT created_at FROM stories WHERE id = ?", (story_id,)
            ).fetchone()
            if not cur:
                return []
            created = cur["created_at"]
            rows = conn.execute(
                """
                SELECT s.* FROM stories s
                JOIN story_topic_links stl ON stl.story_id = s.id
                JOIN story_topics st ON st.id = stl.topic_id
                WHERE st.slug = ? AND s.id != ? AND s.created_at < ?
                ORDER BY s.created_at DESC
                LIMIT ?
                """,
                (topic_slug, story_id, created, limit),
            ).fetchall()
        return [self._row_to_story(r) for r in rows]

    def has_earlier_shared_topic(self, story_id: int) -> bool:
        for slug in self.story_topic_slugs(story_id):
            if self.earlier_stories_for_topic(story_id, slug, limit=1):
                return True
        return False

    def is_weekly_report_enabled(self) -> bool:
        return self.get_setting("weekly_report_enabled") != "0"

    def set_weekly_report_enabled(self, enabled: bool) -> None:
        self.set_setting("weekly_report_enabled", "1" if enabled else "0")

    @staticmethod
    def _parse_why_it_matters(raw: str) -> str:
        if not raw:
            return ""
        stripped = raw.strip()
        if stripped.startswith("["):
            try:
                bullets = json.loads(stripped)
                if isinstance(bullets, list):
                    return "\n\n".join(str(b) for b in bullets)
            except json.JSONDecodeError:
                pass
        return raw

    def get_setting(self, key: str) -> str | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else None

    def get_jargon_level(self) -> str:
        # Reading level is fixed at standard (the /level command was removed).
        return "standard"

    def set_jargon_level(self, level: str) -> None:
        level = level.lower()
        if level not in JARGON_LEVELS:
            raise ValueError(f"Invalid level: {level}")
        self.set_setting("jargon_level", level)

    def set_setting(self, key: str, value: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def is_first_run(self) -> bool:
        return self.get_setting("first_run_complete") != "1"

    def mark_first_run_complete(self) -> None:
        self.set_setting("first_run_complete", "1")

    def url_exists(self, url: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM stories WHERE url = ?", (url,)
            ).fetchone()
            return row is not None

    def mark_url_rejected(self, url: str) -> None:
        """Remember a story the AI/tech filter turned down, so it isn't re-checked."""
        now = datetime.now(timezone.utc).isoformat()
        with self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO rejected_urls (url, created_at) VALUES (?, ?)",
                (url, now),
            )
            # Feeds only carry recent items, so old entries are no longer needed.
            conn.execute(
                "DELETE FROM rejected_urls WHERE created_at < ?",
                ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),),
            )

    def known_or_rejected_urls(self, urls: list[str]) -> set[str]:
        """URLs already saved as stories or already turned down by the filter."""
        found: set[str] = set()
        if not urls:
            return found
        with self._conn() as conn:
            for i in range(0, len(urls), 500):
                chunk = urls[i : i + 500]
                marks = ",".join("?" * len(chunk))
                for table, col in (
                    ("stories", "url"),
                    ("rejected_urls", "url"),
                    # Links already added as another outlet for a saved story.
                    ("story_sources", "source_url"),
                ):
                    rows = conn.execute(
                        f"SELECT {col} AS u FROM {table} WHERE {col} IN ({marks})", chunk
                    ).fetchall()
                    found.update(r["u"] for r in rows)
        return found

    def recent_headlines(self, limit: int = 500) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT headline FROM stories ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [r["headline"] for r in rows]

    def recent_stories(self, hours: int = 48, limit: int = 60) -> list[Story]:
        """Most recently saved stories from the last `hours` hours."""
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM stories WHERE created_at >= ? ORDER BY id DESC LIMIT ?",
                (since, limit),
            ).fetchall()
        return [self._row_to_story(r) for r in rows]

    def recent_headline_ids(self, limit: int = 800) -> list[tuple[int, str]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, headline FROM stories ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [(r["id"], r["headline"]) for r in rows]

    def find_similar_story_id(self, headline: str, limit: int = 800) -> int | None:
        for story_id, known in self.recent_headline_ids(limit=limit):
            if headlines_similar(headline, known):
                return story_id
        return None

    def get_story_source_names(self, story_id: int) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT source_name FROM story_sources WHERE story_id = ? ORDER BY id",
                (story_id,),
            ).fetchall()
            return [r["source_name"] for r in rows]

    def add_story_source(
        self, story_id: int, source_name: str, source_url: str
    ) -> bool:
        with self._conn() as conn:
            try:
                conn.execute(
                    "INSERT INTO story_sources (story_id, source_name, source_url) "
                    "VALUES (?, ?, ?)",
                    (story_id, source_name, source_url),
                )
                return True
            except sqlite3.IntegrityError:
                return False

    def update_verification(
        self,
        story_id: int,
        *,
        verification_status: str,
        reliability_score: int,
        reliability_reason: str,
        coverage_note: str | None = None,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE stories
                SET verification_status = ?, reliability_score = ?, reliability_reason = ?,
                    coverage_note = ?
                WHERE id = ?
                """,
                (
                    verification_status,
                    reliability_score,
                    reliability_reason,
                    coverage_note,
                    story_id,
                ),
            )

    def refresh_story_verification(
        self,
        story_id: int,
        *,
        credible_outlets: list[str],
        social_sources: list[str],
        source_regions: dict[str, str] | None = None,
    ) -> None:
        names = self.get_story_source_names(story_id)
        if not names:
            return
        story = self.get_story(story_id)
        status, score, reason = assess_story_sources(
            names, credible_outlets=credible_outlets, social_sources=social_sources
        )
        coverage_note: str | None = None
        source_regions = source_regions or {}
        regions = regions_for_sources(names, source_regions)
        coverage_note = coverage_note_for_regions(regions, len(names))
        geo = False
        if story:
            geo = story.is_geopolitical or is_geopolitical_text(
                story.headline,
                story.summary,
                story.why_it_matters,
                story.sg_angle or "",
            )
            if geo and len(regions) <= 1 and len(names) >= 2:
                score = max(1, score - 1)
        self.update_verification(
            story_id,
            verification_status=status,
            reliability_score=score,
            reliability_reason=reason,
            coverage_note=coverage_note,
        )

    def refresh_all_verification(
        self,
        *,
        credible_outlets: list[str],
        social_sources: list[str],
        source_regions: dict[str, str] | None = None,
    ) -> None:
        with self._conn() as conn:
            ids = [
                r["id"]
                for r in conn.execute("SELECT id FROM stories").fetchall()
            ]
        for story_id in ids:
            self.refresh_story_verification(
                story_id,
                credible_outlets=credible_outlets,
                social_sources=social_sources,
                source_regions=source_regions,
            )

    def map_telegram_message(
        self,
        chat_id: int,
        message_id: int,
        *,
        story_id: int | None = None,
        story_ids: list[int] | None = None,
    ) -> None:
        ids_json = json.dumps(story_ids or [])
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO telegram_message_map (chat_id, message_id, story_id, story_ids)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id, message_id) DO UPDATE SET
                    story_id = excluded.story_id,
                    story_ids = excluded.story_ids
                """,
                (chat_id, message_id, story_id, ids_json),
            )

    def lookup_telegram_message(
        self, chat_id: int, message_id: int
    ) -> tuple[int | None, list[int]]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT story_id, story_ids FROM telegram_message_map "
                "WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            ).fetchone()
        if not row:
            return None, []
        story_id = row["story_id"]
        sid = int(story_id) if story_id is not None else None
        try:
            ids = json.loads(row["story_ids"] or "[]")
        except json.JSONDecodeError:
            ids = []
        story_ids = [int(x) for x in ids if isinstance(x, (int, str)) and str(x).isdigit()]
        return sid, story_ids

    def search_stories_memory(self, query: str, limit: int = 8) -> list[Story]:
        q = (query or "").strip()
        if not q:
            return []
        tokens = [t for t in re.split(r"\W+", q.lower()) if len(t) > 2][:8]
        if not tokens:
            tokens = [q.lower()]
        clauses: list[str] = []
        params: list[str] = []
        for tok in tokens:
            like = f"%{tok}%"
            clauses.append(
                "(lower(headline) LIKE ? OR lower(summary) LIKE ? "
                "OR lower(why_it_matters) LIKE ?)"
            )
            params.extend([like, like, like])
        where = " OR ".join(clauses)
        sql = (
            f"SELECT * FROM stories WHERE {where} "
            "ORDER BY importance DESC, created_at DESC LIMIT ?"
        )
        params.append(limit)
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_story(r) for r in rows]

    def set_period_brief(self, story_id: int, brief: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE stories SET period_brief = ? WHERE id = ?", (brief, story_id)
            )

    def get_follow_up_buttons(self, story_id: int) -> list[dict[str, str]]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT follow_up_buttons FROM stories WHERE id = ?", (story_id,)
            ).fetchone()
        if not row:
            return []
        raw = row["follow_up_buttons"] if "follow_up_buttons" in row.keys() else None
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(data, list):
            return []
        out: list[dict[str, str]] = []
        for item in data:
            if isinstance(item, dict) and item.get("label") and item.get("question"):
                out.append(
                    {"label": str(item["label"]), "question": str(item["question"])}
                )
        return out[:8]

    def follow_up_buttons_saved(self, story_id: int) -> bool:
        """True once questions were written for the story (even if none passed)."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT follow_up_buttons FROM stories WHERE id = ?", (story_id,)
            ).fetchone()
        return bool(row) and row["follow_up_buttons"] is not None

    def set_follow_up_buttons(
        self, story_id: int, buttons: list[dict[str, str]]
    ) -> None:
        payload = json.dumps(buttons[:3])
        with self._conn() as conn:
            conn.execute(
                "UPDATE stories SET follow_up_buttons = ? WHERE id = ?",
                (payload, story_id),
            )

    def insert_story(
        self,
        *,
        url: str,
        headline: str,
        source_name: str,
        published_at: str | None,
        analysis: dict[str, Any],
        cover_image_url: str | None = None,
        headline_emoji: str | None = None,
        seen: bool = False,
        credible_outlets: list[str] | None = None,
        social_sources: list[str] | None = None,
        analysis_done: bool = True,
    ) -> int:
        from news.headline_clean import clean_headline

        headline = clean_headline(headline)
        credible_outlets = credible_outlets or []
        social_sources = social_sources or []
        now = datetime.now(timezone.utc).isoformat()
        myth = analysis.get("myth_vs_fact")
        why = analysis.get("why_it_matters", "")
        if isinstance(why, list):
            why = "\n\n".join(str(p) for p in why)
        parallels = analysis.get("historical_parallels", "")
        if isinstance(parallels, list):
            parallels = "\n\n".join(str(p) for p in parallels)
        status, score, reason = assess_story_sources(
            [source_name],
            credible_outlets=credible_outlets,
            social_sources=social_sources,
        )
        geo = bool(analysis.get("is_geopolitical", False)) or is_geopolitical_text(
            headline,
            analysis.get("summary", ""),
            str(why),
            analysis.get("sg_angle") or "",
        )
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO stories (
                    url, headline, source_name, published_at,
                    summary, why_it_matters, historical_parallels, cover_image_url,
                    key_terms, hype, hype_reason, myth_vs_fact, sg_angle, importance,
                    verification_status, reliability_score, reliability_reason,
                    is_geopolitical, seen, headline_emoji, created_at,
                    analysis_done
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    url,
                    headline,
                    source_name,
                    published_at,
                    analysis.get("summary", ""),
                    str(why),
                    str(parallels),
                    cover_image_url,
                    json.dumps(analysis.get("key_terms", [])),
                    _safe_int(analysis.get("hype"), 1, 1, 5),
                    analysis.get("hype_reason", ""),
                    json.dumps(myth) if myth else None,
                    analysis.get("sg_angle"),
                    _safe_int(analysis.get("importance"), 1, 1, 10),
                    status,
                    score,
                    reason,
                    1 if geo else 0,
                    1 if seen else 0,
                    (headline_emoji or "").strip() or None,
                    now,
                    1 if analysis_done else 0,
                ),
            )
            story_id = cur.lastrowid
            conn.execute(
                "INSERT INTO story_sources (story_id, source_name, source_url) "
                "VALUES (?, ?, ?)",
                (story_id, source_name, url),
            )
        self.attach_entities(story_id, list(analysis.get("entities") or [])[:4])
        return story_id

    def _row_to_story(self, row: sqlite3.Row) -> Story:
        myth_raw = row["myth_vs_fact"]
        keys = row.keys()
        vstatus = row["verification_status"] if "verification_status" in keys else "Partly verified"
        if "verified" in keys and "verification_status" not in keys:
            vstatus = "Partly verified" if row["verified"] else "Unverified"
        return Story(
            id=row["id"],
            url=row["url"],
            headline=row["headline"],
            source_name=row["source_name"],
            published_at=row["published_at"],
            summary=row["summary"],
            why_it_matters=self._parse_why_it_matters(row["why_it_matters"] or ""),
            historical_parallels=(row["historical_parallels"] if "historical_parallels" in keys else "") or "",
            cover_image_url=row["cover_image_url"] if "cover_image_url" in keys else None,
            key_terms=json.loads(row["key_terms"] or "[]"),
            hype=row["hype"],
            hype_reason=row["hype_reason"] or "",
            myth_vs_fact=json.loads(myth_raw) if myth_raw else None,
            sg_angle=row["sg_angle"],
            importance=row["importance"],
            verification_status=vstatus or "Partly verified",
            reliability_score=int(row["reliability_score"]) if "reliability_score" in keys else 5,
            reliability_reason=(row["reliability_reason"] if "reliability_reason" in keys else "") or "",
            coverage_note=row["coverage_note"] if "coverage_note" in keys else None,
            is_geopolitical=bool(row["is_geopolitical"]) if "is_geopolitical" in keys else False,
            period_brief=row["period_brief"] if "period_brief" in keys else None,
            seen=bool(row["seen"]),
            instant_sent=bool(row["instant_sent"]),
            queued=bool(row["queued"]),
            created_at=row["created_at"],
            headline_emoji=(
                row["headline_emoji"] if "headline_emoji" in keys else None
            ),
            analysis_done=(
                bool(row["analysis_done"]) if "analysis_done" in keys else True
            ),
            short_headline=(
                row["short_headline"] if "short_headline" in keys else None
            ),
        )

    def set_short_headline(self, story_id: int, short: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE stories SET short_headline = ? WHERE id = ?",
                (short, story_id),
            )

    def stories_needing_short_headline(
        self, min_chars: int, limit: int
    ) -> list[Story]:
        """Newest stories whose headline is too long and not yet shortened."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM stories WHERE short_headline IS NULL "
                "AND LENGTH(headline) > ? ORDER BY id DESC LIMIT ?",
                (min_chars, limit),
            ).fetchall()
            return [self._row_to_story(r) for r in rows]

    def save_full_analysis(self, story_id: int, analysis: dict[str, Any]) -> None:
        """Store the full analysis written when a story is first opened.

        Importance (and so ranking and alerts) stays as set at fetch time.
        """
        myth = analysis.get("myth_vs_fact")
        why = analysis.get("why_it_matters", "")
        if isinstance(why, list):
            why = "\n\n".join(str(p) for p in why)
        parallels = analysis.get("historical_parallels", "")
        if isinstance(parallels, list):
            parallels = "\n\n".join(str(p) for p in parallels)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT headline, summary, is_geopolitical FROM stories WHERE id = ?",
                (story_id,),
            ).fetchone()
            if not row:
                return
            summary = (analysis.get("summary") or "").strip() or row["summary"]
            geo = (
                bool(row["is_geopolitical"])
                or bool(analysis.get("is_geopolitical", False))
                or is_geopolitical_text(
                    row["headline"], summary, str(why), analysis.get("sg_angle") or ""
                )
            )
            conn.execute(
                """
                UPDATE stories SET
                    summary = ?, why_it_matters = ?, historical_parallels = ?,
                    key_terms = ?, hype = ?, hype_reason = ?, myth_vs_fact = ?,
                    sg_angle = ?, is_geopolitical = ?, analysis_done = 1
                WHERE id = ?
                """,
                (
                    summary,
                    str(why),
                    str(parallels),
                    json.dumps(analysis.get("key_terms", [])),
                    _safe_int(analysis.get("hype"), 1, 1, 5),
                    analysis.get("hype_reason", ""),
                    json.dumps(myth) if myth else None,
                    analysis.get("sg_angle"),
                    1 if geo else 0,
                    story_id,
                ),
            )
        self.attach_entities(story_id, list(analysis.get("entities") or [])[:4])

    def get_story(self, story_id: int) -> Story | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM stories WHERE id = ?", (story_id,)
            ).fetchone()
            return self._row_to_story(row) if row else None

    def latest_stories(self, limit: int = 10) -> list[Story]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM stories ORDER BY COALESCE(published_at, created_at) DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_story(r) for r in rows]

    @staticmethod
    def _utc_iso(dt: datetime) -> str:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()

    def stories_in_period(
        self,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[Story]:
        start_utc = self._utc_iso(start)
        end_utc = self._utc_iso(end)
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM stories
                WHERE COALESCE(published_at, created_at) >= ?
                  AND COALESCE(published_at, created_at) <= ?
                ORDER BY importance DESC, COALESCE(published_at, created_at) DESC
                LIMIT ?
                """,
                (start_utc, end_utc, limit),
            ).fetchall()
            return [self._row_to_story(r) for r in rows]

    @staticmethod
    def story_display_time(story: Story, tz_name: str):
        """Latest of publish time and ingest time (local TZ) for period filters."""
        from bot.time_display import parse_iso_local

        published = (
            parse_iso_local(story.published_at, tz_name)
            if story.published_at
            else None
        )
        created = parse_iso_local(story.created_at, tz_name)
        if published and created:
            return max(published, created)
        return published or created

    def stories_for_period_report(
        self, period: str, tz_name: str, limit: int
    ) -> list[Story]:
        from bot.periods import period_window

        start, end, _ = period_window(period, tz_name)
        pool = max(limit * 20, 80)
        # A story's display time is never earlier than when it was saved, so
        # anything saved before the period starts can't be in it. Filtering
        # here keeps older high-scoring stories from crowding out the pool.
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM stories
                WHERE TRIM(COALESCE(headline, '')) != ''
                  AND created_at >= ?
                ORDER BY importance DESC, created_at DESC
                LIMIT ?
                """,
                (self._utc_iso(start), pool),
            ).fetchall()
        picked: list[Story] = []
        for row in rows:
            story = self._row_to_story(row)
            ts = self.story_display_time(story, tz_name)
            if ts is None or ts < start or ts > end:
                continue
            picked.append(story)
            if len(picked) >= limit:
                break
        return picked

    def period_report_diagnostics(
        self, period: str, tz_name: str, limit: int
    ) -> dict[str, int]:
        from bot.periods import period_window

        start, end, _ = period_window(period, tz_name)
        with self._conn() as conn:
            total = conn.execute("SELECT COUNT(*) AS c FROM stories").fetchone()
            analysed = conn.execute(
                """
                SELECT COUNT(*) AS c FROM stories
                WHERE TRIM(COALESCE(headline, '')) != ''
                """
            ).fetchone()
        in_range = 0
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT published_at, created_at FROM stories
                WHERE TRIM(COALESCE(headline, '')) != ''
                """
            ).fetchall()
        for row in rows:
            iso = row["published_at"] or row["created_at"]
            from bot.time_display import parse_iso_local

            ts = parse_iso_local(iso or "", tz_name)
            if ts is not None and start <= ts <= end:
                in_range += 1
        returned = len(self.stories_for_period_report(period, tz_name, limit))
        return {
            "total_stories": int(total["c"] if total else 0),
            "analysed_stories": int(analysed["c"] if analysed else 0),
            "in_period_range": in_range,
            "returned": returned,
        }

    def top_stories_for_digest(self, limit: int = 8, hours: int = 36) -> list[Story]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM stories
                WHERE datetime(created_at) >= datetime('now', ?)
                ORDER BY importance DESC, COALESCE(published_at, created_at) DESC
                LIMIT ?
                """,
                (f"-{hours} hours", limit),
            ).fetchall()
            return [self._row_to_story(r) for r in rows]

    def mark_seen_ids(self, story_ids: list[int]) -> None:
        if not story_ids:
            return
        placeholders = ",".join("?" * len(story_ids))
        with self._conn() as conn:
            conn.execute(
                f"UPDATE stories SET seen = 1 WHERE id IN ({placeholders})",
                story_ids,
            )

    def mark_instant_sent(self, story_id: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE stories SET instant_sent = 1, queued = 0, seen = 1 WHERE id = ?",
                (story_id,),
            )

    def mark_queued(self, story_id: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE stories SET queued = 1 WHERE id = ?", (story_id,)
            )

    def queued_stories(self) -> list[Story]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM stories WHERE queued = 1 AND instant_sent = 0 "
                "ORDER BY importance DESC"
            ).fetchall()
            return [self._row_to_story(r) for r in rows]

    @staticmethod
    def _normalize_entity_name(name: str) -> str:
        return " ".join(name.lower().split())

    def attach_entities(self, story_id: int, entities: list[dict[str, Any]]) -> None:
        from ai.postprocess import filter_entities

        for raw in filter_entities(entities):
            name = raw["name"]
            etype = "person" if raw["kind"] == "person" else "thing"
            bio = (raw.get("short_bio") or "").strip()
            entity_id = self._upsert_entity(name, etype, bio, story_id)
            with self._conn() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO story_entities (story_id, entity_id) "
                    "VALUES (?, ?)",
                    (story_id, entity_id),
                )

    def _upsert_entity(
        self, name: str, etype: str, short_bio: str, story_id: int
    ) -> int:
        norm = self._normalize_entity_name(name)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT id, story_ids, short_bio FROM entities WHERE normalized_name = ?",
                (norm,),
            ).fetchone()
            if row:
                ids = json.loads(row["story_ids"] or "[]")
                if story_id not in ids:
                    ids.append(story_id)
                bio = row["short_bio"] or short_bio
                if short_bio and len(short_bio) > len(bio):
                    bio = short_bio
                conn.execute(
                    "UPDATE entities SET story_ids = ?, short_bio = ? WHERE id = ?",
                    (json.dumps(ids), bio, row["id"]),
                )
                return int(row["id"])
            ids = [story_id]
            cur = conn.execute(
                """
                INSERT INTO entities (name, normalized_name, type, short_bio, story_ids)
                VALUES (?, ?, ?, ?, ?)
                """,
                (name, norm, etype, short_bio, json.dumps(ids)),
            )
            return int(cur.lastrowid)

    def _row_to_entity(self, row: sqlite3.Row) -> Entity:
        return Entity(
            id=row["id"],
            name=row["name"],
            type=row["type"],
            short_bio=row["short_bio"] or "",
            story_ids=json.loads(row["story_ids"] or "[]"),
            who_profile=row["who_profile"],
            who_profile_at=row["who_profile_at"],
        )

    def get_entity(self, entity_id: int) -> Entity | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM entities WHERE id = ?", (entity_id,)
            ).fetchone()
            return self._row_to_entity(row) if row else None

    def entities_for_story(self, story_id: int) -> list[Entity]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT e.* FROM entities e
                JOIN story_entities se ON se.entity_id = e.id
                WHERE se.story_id = ?
                ORDER BY e.name
                LIMIT 4
                """,
                (story_id,),
            ).fetchall()
            return [self._row_to_entity(r) for r in rows]

    def recent_stories_for_entity(
        self, entity_id: int, limit: int = 3, exclude_story_id: int | None = None
    ) -> list[Story]:
        entity = self.get_entity(entity_id)
        if not entity:
            return []
        ids = [i for i in entity.story_ids if i != exclude_story_id]
        ids = ids[-20:]
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        with self._conn() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM stories WHERE id IN ({placeholders})
                ORDER BY COALESCE(published_at, created_at) DESC
                LIMIT ?
                """,
                (*ids, limit),
            ).fetchall()
            return [self._row_to_story(r) for r in rows]

    def who_profile_is_stale(self, entity: Entity) -> bool:
        if not entity.who_profile or not entity.who_profile_at:
            return True
        try:
            at = datetime.fromisoformat(
                entity.who_profile_at.replace("Z", "+00:00")
            )
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            age = datetime.now(timezone.utc) - at
            return age.days >= WHO_PROFILE_MAX_AGE_DAYS
        except (ValueError, TypeError):
            return True

    def set_who_profile(self, entity_id: int, profile: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._conn() as conn:
            conn.execute(
                "UPDATE entities SET who_profile = ?, who_profile_at = ? WHERE id = ?",
                (profile, now, entity_id),
            )

    def usage_recent_daily_totals(self, tz_name: str, days: int = 7) -> list[float]:
        """Spend of each completed day (before today) in the last `days`.

        Only whole days the bot ran count: the day usage was first logged is
        left out, as it was partial and held the costly first fetch."""
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(tz_name)
        today_start = datetime.now(tz).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        with self._conn() as conn:
            first = conn.execute("SELECT MIN(created_at) FROM usage_log").fetchone()[0]
            if not first:
                return []
            first_dt = datetime.fromisoformat(first).astimezone(tz)
            totals: list[float] = []
            for back in range(1, days + 1):
                start = today_start - timedelta(days=back)
                end = start + timedelta(days=1)
                if start < first_dt:
                    break
                row = conn.execute(
                    "SELECT COALESCE(SUM(cost_usd), 0) FROM usage_log "
                    "WHERE created_at >= ? AND created_at < ?",
                    (
                        start.astimezone(timezone.utc).isoformat(),
                        end.astimezone(timezone.utc).isoformat(),
                    ),
                ).fetchone()
                totals.append(float(row[0]))
            return totals

    def log_usage(
        self,
        *,
        service: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        tz_name: str,
    ) -> None:
        from zoneinfo import ZoneInfo

        from ai.usage import month_key

        now = datetime.now(timezone.utc)
        mk = month_key(now.astimezone(ZoneInfo(tz_name)), tz_name)
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO usage_log
                (created_at, month_key, service, model, input_tokens, output_tokens, cost_usd)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (now.isoformat(), mk, service, model, input_tokens, output_tokens, cost_usd),
            )

    def usage_month_total(self, tz_name: str) -> float:
        from zoneinfo import ZoneInfo

        from ai.usage import month_key

        mk = month_key(datetime.now(ZoneInfo(tz_name)), tz_name)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) AS t FROM usage_log WHERE month_key = ?",
                (mk,),
            ).fetchone()
            return float(row["t"] if row else 0)

    def usage_today_total(self, tz_name: str) -> float:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(tz_name)
        start = datetime.now(tz).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_utc = start.astimezone(timezone.utc).isoformat()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) AS t FROM usage_log WHERE created_at >= ?",
                (start_utc,),
            ).fetchone()
            return float(row["t"] if row else 0)

    def usage_month_by_model(self, tz_name: str) -> dict[str, float]:
        from zoneinfo import ZoneInfo

        from ai.usage import month_key

        mk = month_key(datetime.now(ZoneInfo(tz_name)), tz_name)
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT model, SUM(cost_usd) AS c FROM usage_log
                WHERE month_key = ? GROUP BY model ORDER BY c DESC
                """,
                (mk,),
            ).fetchall()
            return {r["model"]: float(r["c"]) for r in rows}

    def usage_month_tavily(self, tz_name: str) -> float:
        from zoneinfo import ZoneInfo

        from ai.usage import month_key

        mk = month_key(datetime.now(ZoneInfo(tz_name)), tz_name)
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(cost_usd), 0) AS c FROM usage_log
                WHERE month_key = ? AND service = 'tavily'
                """,
                (mk,),
            ).fetchone()
            return float(row["c"] if row else 0)

    def record_fetch_cycle(
        self,
        *,
        duration_sec: float,
        failing_sources: list[str],
        site_seconds: float,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.set_setting("last_fetch_finished_at", now)
        self.set_setting("last_fetch_duration_sec", f"{duration_sec:.2f}")
        self.set_setting("last_fetch_failing", json.dumps(failing_sources))
        raw = self.get_setting("fetch_site_durations") or "[]"
        try:
            vals = [float(x) for x in json.loads(raw)]
        except (json.JSONDecodeError, TypeError, ValueError):
            vals = []
        if site_seconds > 0:
            vals.append(site_seconds)
        vals = vals[-30:]
        self.set_setting("fetch_site_durations", json.dumps(vals))

    def last_fetch_meta(self) -> dict[str, Any]:
        failing_raw = self.get_setting("last_fetch_failing") or "[]"
        try:
            failing = json.loads(failing_raw)
        except json.JSONDecodeError:
            failing = []
        duration = self.get_setting("last_fetch_duration_sec")
        return {
            "finished_at": self.get_setting("last_fetch_finished_at"),
            "duration_sec": float(duration) if duration else None,
            "failing": failing if isinstance(failing, list) else [],
        }

    def stories_created_today_count(self, tz_name: str) -> int:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(tz_name)
        start = datetime.now(tz).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_utc = start.astimezone(timezone.utc).isoformat()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM stories WHERE created_at >= ?",
                (start_utc,),
            ).fetchone()
            return int(row["c"] if row else 0)

    @staticmethod
    def _cache_story_id(story_id: int | None) -> int:
        return int(story_id) if story_id is not None else 0

    def get_short_url(self, original_url: str) -> str | None:
        url = (original_url or "").strip()
        if not url:
            return None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT short_url FROM url_short_cache WHERE original_url = ?",
                (url,),
            ).fetchone()
        if not row:
            return None
        short = (row["short_url"] or "").strip()
        return short or None

    def set_short_url(self, original_url: str, short_url: str) -> None:
        orig = (original_url or "").strip()
        short = (short_url or "").strip()
        if not orig or not short or orig == short:
            return
        now = datetime.now(timezone.utc).isoformat()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO url_short_cache (original_url, short_url, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(original_url) DO UPDATE SET
                    short_url = excluded.short_url,
                    created_at = excluded.created_at
                """,
                (orig, short, now),
            )

    def clear_short_url(self, original_url: str) -> None:
        url = (original_url or "").strip()
        if not url:
            return
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM url_short_cache WHERE original_url = ?",
                (url,),
            )

    def get_cached_answer(self, story_id: int | None, question_key: str) -> str | None:
        qk = (question_key or "").strip()
        if not qk:
            return None
        sid = self._cache_story_id(story_id)
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT answer_html FROM question_answer_cache
                WHERE story_id = ? AND question_key = ?
                """,
                (sid, qk),
            ).fetchone()
        return (row["answer_html"] if row else None) or None

    def list_cached_answer_html_for_story(
        self,
        story_id: int,
        *,
        exclude_question_key: str | None = None,
    ) -> list[str]:
        sid = self._cache_story_id(story_id)
        exclude = (exclude_question_key or "").strip()
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT question_key, answer_html FROM question_answer_cache
                WHERE story_id = ?
                """,
                (sid,),
            ).fetchall()
        out: list[str] = []
        for row in rows:
            if exclude and (row["question_key"] or "").strip() == exclude:
                continue
            html = (row["answer_html"] or "").strip()
            if html:
                out.append(html)
        return out

    def set_cached_answer(
        self, story_id: int | None, question_key: str, answer_html: str
    ) -> None:
        qk = (question_key or "").strip()
        answer_html = (answer_html or "").strip()
        if not qk or not answer_html:
            return
        sid = self._cache_story_id(story_id)
        now = datetime.now(timezone.utc).isoformat()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO question_answer_cache (story_id, question_key, answer_html, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(story_id, question_key) DO UPDATE SET
                    answer_html = excluded.answer_html,
                    created_at = excluded.created_at
                """,
                (sid, qk, answer_html, now),
            )

    def tavily_credits_used_month(self, tz_name: str) -> int:
        from zoneinfo import ZoneInfo

        from ai.usage import month_key

        mk = month_key(datetime.now(ZoneInfo(tz_name)), tz_name)
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS c FROM usage_log
                WHERE month_key = ? AND service = 'tavily'
                """,
                (mk,),
            ).fetchone()
            return int(row["c"] if row else 0)

    def record_fetch_cycle_timing(self, timing: dict[str, float]) -> None:
        """Keep the last 10 fetch cycles' timings for /day time estimates."""
        hist = self.fetch_cycle_history()
        hist.append({k: round(float(v), 2) for k, v in timing.items()})
        self.set_setting("fetch_cycle_history", json.dumps(hist[-10:]))

    def fetch_cycle_history(self) -> list[dict[str, float]]:
        raw = self.get_setting("fetch_cycle_history") or "[]"
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError, ValueError):
            return []
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []

    def record_analysis_story_duration(self, duration_sec: float) -> None:
        if duration_sec <= 0:
            return
        raw = self.get_setting("analysis_story_durations") or "[]"
        try:
            vals = [float(x) for x in json.loads(raw)]
        except (json.JSONDecodeError, TypeError, ValueError):
            vals = []
        vals.append(duration_sec)
        vals = vals[-30:]
        self.set_setting("analysis_story_durations", json.dumps(vals))