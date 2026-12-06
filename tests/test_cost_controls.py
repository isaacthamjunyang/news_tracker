"""Cost controls: lazy full analysis, daily cap, model prices."""

import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from config import estimate_claude_cost_usd
from db.models import Database


class _TempDb(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self._dir.name, "t.db"))

    def tearDown(self):
        self._dir.cleanup()

    def _quick_story(self) -> int:
        return self.db.insert_story(
            url="https://a/1",
            headline="Lab releases a new reasoning model",
            source_name="Src",
            published_at=None,
            analysis={"summary": "Short summary.", "importance": 8, "entities": []},
            analysis_done=False,
        )


class LazyAnalysisTests(_TempDb):
    def test_quick_story_waits_for_full_analysis(self):
        story = self.db.get_story(self._quick_story())
        self.assertFalse(story.analysis_done)
        self.assertEqual(story.why_it_matters, "")
        self.assertEqual(story.importance, 8)

    def test_old_stories_count_as_analysed(self):
        sid = self.db.insert_story(
            url="https://a/2",
            headline="Older story",
            source_name="Src",
            published_at=None,
            analysis={"summary": "s", "why_it_matters": "w", "importance": 5},
        )
        self.assertTrue(self.db.get_story(sid).analysis_done)

    def test_full_analysis_is_saved_and_keeps_ranking(self):
        sid = self._quick_story()
        self.db.save_full_analysis(
            sid,
            {
                "summary": "Better summary.",
                "why_it_matters": "Thesis here.",
                "historical_parallels": "",
                "importance": 2,
                "hype": 3,
                "entities": [],
            },
        )
        story = self.db.get_story(sid)
        self.assertTrue(story.analysis_done)
        self.assertEqual(story.summary, "Better summary.")
        self.assertEqual(story.why_it_matters, "Thesis here.")
        self.assertEqual(story.importance, 8)  # ranking stays from fetch time

    def test_card_tap_writes_analysis_once(self):
        from bot import messaging

        sid = self._quick_story()
        calls = []

        async def fake_analyse(*_a, **_k):
            calls.append(1)
            return {"summary": "Full.", "why_it_matters": "Why.", "entities": []}

        app = SimpleNamespace(
            bot_data={
                "db": self.db,
                "config": SimpleNamespace(
                    timezone="Asia/Singapore",
                    monthly_budget_usd=9,
                    daily_budget_usd=0.5,
                    telegram_chat_id=1,
                ),
                "anthropic": object(),
            }
        )

        async def run():
            with mock.patch("ai.claude.analyse_story", fake_analyse):
                story = self.db.get_story(sid)
                first = await messaging.ensure_full_analysis(app, story)
                second = await messaging.ensure_full_analysis(app, story)
            return first, second

        first, second = asyncio.run(run())
        self.assertEqual(len(calls), 1)
        self.assertEqual(first.why_it_matters, "Why.")
        self.assertTrue(second.analysis_done)


class DailyCapTests(_TempDb):
    def test_daily_cap_switches_to_lighter_model(self):
        from ai.budget import effective_analysis_model
        from ai.claude import ANALYSIS_MODEL, FILTER_MODEL

        cfg = SimpleNamespace(
            timezone="Asia/Singapore", monthly_budget_usd=9, daily_budget_usd=0.5
        )
        self.assertEqual(
            asyncio.run(effective_analysis_model(self.db, cfg)), ANALYSIS_MODEL
        )
        self.db.log_usage(
            service="claude",
            model=ANALYSIS_MODEL,
            input_tokens=0,
            output_tokens=0,
            cost_usd=0.6,
            tz_name="Asia/Singapore",
        )
        self.assertEqual(
            asyncio.run(effective_analysis_model(self.db, cfg)), FILTER_MODEL
        )


class RepriceTests(_TempDb):
    def test_old_costs_are_recomputed_once(self):
        with self.db._conn() as conn:
            conn.execute(
                "INSERT INTO usage_log (created_at, month_key, service, model, "
                "input_tokens, output_tokens, cost_usd) VALUES "
                "('2026-12-01T00:00:00+00:00', '2026-12', 'claude', "
                "'claude-haiku-5-5', 1000000, 0, 1.0)"
            )
            conn.execute(
                "DELETE FROM settings WHERE key = 'usage_costs_repriced_v1'"
            )
        db2 = Database(str(self.db.path))
        with db2._conn() as conn:
            cost = conn.execute("SELECT cost_usd FROM usage_log").fetchone()[0]
        self.assertAlmostEqual(cost, 0.10)


class PriceTests(unittest.TestCase):
    def test_current_prices(self):
        self.assertAlmostEqual(
            estimate_claude_cost_usd("claude-haiku-5-5", 1_000_000, 1_000_000), 0.60
        )
        self.assertAlmostEqual(
            estimate_claude_cost_usd("claude-sonnet-5-5", 1_000_000, 1_000_000), 12.0
        )


if __name__ == "__main__":
    unittest.main()


class ProjectionTests(_TempDb):
    def test_needs_three_full_days(self):
        from ai.usage import projected_from_recent

        self.assertIsNone(projected_from_recent(9.0, [0.2, 0.3]))

    def test_projects_from_recent_average(self):
        from datetime import datetime

        from ai.usage import projected_from_recent

        now = datetime(2026, 12, 21, 12, 0)
        # 1.00 so far + 0.30/day for the 10 days left in December.
        self.assertAlmostEqual(
            projected_from_recent(1.0, [0.2, 0.3, 0.4], now=now), 4.0
        )

    def test_first_partial_day_is_left_out(self):
        from datetime import timedelta, timezone as tz

        from datetime import datetime

        first = datetime.now(tz.utc) - timedelta(days=1)
        with self.db._conn() as conn:
            conn.execute(
                "INSERT INTO usage_log (created_at, month_key, service, model, "
                "input_tokens, output_tokens, cost_usd) VALUES (?, '2026-12', "
                "'claude', 'claude-sonnet-5-5', 0, 0, 9.0)",
                (first.isoformat(),),
            )
        self.assertEqual(self.db.usage_recent_daily_totals("Asia/Singapore"), [])


class PhoneButtonTests(unittest.TestCase):
    def test_one_question_per_row(self):
        from bot.keyboards import followup_keyboard

        btns = [{"label": q, "question": q} for q in ("Who is Huang?", "Why now?", "What next?")]
        kb = followup_keyboard(1, btns, show_background=True)
        self.assertEqual([len(r) for r in kb.inline_keyboard], [1, 1, 1, 1])


class ShortHeadlineTests(unittest.TestCase):
    LONG = (
        "Anthropic announces closing of initial public offering, including full "
        "exercise of underwriters' option to purchase additional shares, and "
        "closing of concurrent private placement"
    )

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self._dir.name, "t.db"))
        self.sid = self.db.insert_story(
            url="https://a/ipo",
            headline=self.LONG,
            source_name="Anthropic",
            published_at=None,
            analysis={"summary": "s", "importance": 9},
        )

    def tearDown(self):
        self._dir.cleanup()

    def test_card_shows_short_headline(self):
        from bot.cards import display_headline

        self.assertEqual(display_headline(self.db.get_story(self.sid)), self.LONG)
        self.db.set_short_headline(self.sid, "Anthropic closes its IPO")
        self.assertEqual(
            display_headline(self.db.get_story(self.sid)), "Anthropic closes its IPO"
        )

    def test_backlog_is_shortened_once(self):
        from news import pipeline

        calls = []

        async def fake_shorten(_client, headline, **_k):
            calls.append(headline)
            return "Anthropic closes its IPO"

        async def run():
            with mock.patch.object(pipeline, "shorten_headline", fake_shorten):
                cfg = SimpleNamespace(timezone="Asia/Singapore")
                await pipeline._shorten_saved_headlines(object(), self.db, cfg)
                await pipeline._shorten_saved_headlines(object(), self.db, cfg)

        asyncio.run(run())
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            self.db.get_story(self.sid).short_headline, "Anthropic closes its IPO"
        )


class ShortHeadlineRetryTests(ShortHeadlineTests):
    def test_unreachable_claude_is_retried_later(self):
        from news import pipeline

        async def down(_client, _headline, **_k):
            return None

        async def run():
            with mock.patch.object(pipeline, "shorten_headline", down):
                await pipeline._shorten_saved_headlines(
                    object(), self.db, SimpleNamespace(timezone="Asia/Singapore")
                )

        asyncio.run(run())
        self.assertIsNone(self.db.get_story(self.sid).short_headline)

    def test_too_long_rewrite_is_retried_tighter(self):
        from ai import claude

        replies = iter(["x" * 120, "Anthropic closes its IPO"])

        async def fake_text(*_a, **_k):
            return next(replies)

        with mock.patch.object(claude, "_call_text", fake_text):
            got = asyncio.run(claude.shorten_headline(object(), self.LONG))
        self.assertEqual(got, "Anthropic closes its IPO")


class EmptyButtonsTests(_TempDb):
    def test_no_buttons_result_is_not_rewritten_each_open(self):
        from bot import messaging

        sid = self._quick_story()
        app = SimpleNamespace(
            bot_data={"db": self.db, "config": SimpleNamespace(), "anthropic": object()}
        )
        gen = mock.AsyncMock(return_value=[])

        async def run():
            with mock.patch.object(messaging, "ensure_preset_follow_up_buttons", gen):
                story = self.db.get_story(sid)
                await messaging.ensure_follow_up_buttons(app, story)
                await messaging.ensure_follow_up_buttons(app, story)

        asyncio.run(run())
        self.assertEqual(gen.await_count, 1)

    def test_long_saved_questions_are_rewritten(self):
        from bot import messaging

        sid = self._quick_story()
        long_q = "What does the concurrent private placement mean for investors?"
        self.db.set_follow_up_buttons(sid, [{"label": long_q, "question": long_q}])
        app = SimpleNamespace(
            bot_data={"db": self.db, "config": SimpleNamespace(), "anthropic": object()}
        )
        short = [{"label": "Who bought the shares?", "question": "Who bought the shares?"}]
        gen = mock.AsyncMock(return_value=short)

        async def run():
            with mock.patch.object(messaging, "ensure_preset_follow_up_buttons", gen):
                return await messaging.ensure_follow_up_buttons(
                    app, self.db.get_story(sid)
                )

        self.assertEqual(asyncio.run(run()), short)


class TavilyAccountUsageTests(unittest.TestCase):
    def test_reads_account_usage(self):
        from ai import tavily_budget

        resp = mock.Mock()
        resp.json.return_value = {
            "key": {"usage": 5, "limit": None},
            "account": {"plan_usage": 870, "plan_limit": 1000},
        }
        with mock.patch("httpx.get", return_value=resp) as get:
            got = tavily_budget.fetch_tavily_account_usage("tvly-test")
        self.assertEqual(got, (870, 1000))
        self.assertEqual(
            get.call_args.kwargs["headers"]["Authorization"], "Bearer tvly-test"
        )
        self.assertIn("130 remaining", tavily_budget.tavily_account_status_line(870, 1000))

    def test_falls_back_when_tavily_unreachable(self):
        from ai import tavily_budget

        with mock.patch("httpx.get", side_effect=OSError("down")):
            self.assertIsNone(tavily_budget.fetch_tavily_account_usage("k"))
        self.assertIsNone(tavily_budget.fetch_tavily_account_usage(""))


class RobustnessTests(_TempDb):
    def test_entities_as_plain_strings_do_not_crash(self):
        from ai.postprocess import filter_entities

        got = filter_entities(["Anthropic", {"name": "Dario Amodei", "kind": "person"}, 5])
        self.assertEqual([e["name"] for e in got], ["Anthropic", "Dario Amodei"])

    def test_odd_numbers_from_claude_do_not_crash(self):
        sid = self._quick_story()
        self.db.save_full_analysis(
            sid, {"summary": "s", "why_it_matters": "w", "hype": None, "entities": ["Nvidia"]}
        )
        story = self.db.get_story(sid)
        self.assertTrue(story.analysis_done)
        self.assertEqual(story.hype, 1)
        from db.models import _safe_int

        self.assertEqual(_safe_int("7/10", 1, 1, 10), 7)
        self.assertEqual(_safe_int("high", 1, 1, 10), 1)


class NextFetchTests(_TempDb):
    def test_next_fetch_skips_quiet_hours(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        from bot import fetch_eta

        tz = ZoneInfo("Asia/Singapore")
        now = datetime.now(tz)
        cfg = SimpleNamespace(
            timezone="Asia/Singapore",
            fetch_every_minutes=120,
            quiet_hours="00:00-07:00",
            quiet_start=(0, 0),
            quiet_end=(7, 0),
        )
        # Last fetch at 23:30 yesterday-or-today: the +2h fetch falls at 01:30.
        last = now.replace(hour=23, minute=30, second=0, microsecond=0) - timedelta(days=1)
        fake_now = last + timedelta(minutes=10)
        self.db.set_setting("last_fetch_finished_at", last.isoformat())

        class FakeDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return fake_now

        with mock.patch.object(fetch_eta, "datetime", FakeDT):
            text = fetch_eta._format_next_fetch(cfg, self.db)
        self.assertIn("7:00", text)


class EffortTests(unittest.TestCase):
    def test_haiku_runs_at_low_effort_sonnet_untouched(self):
        from ai.claude import _effort_kwargs

        self.assertEqual(
            _effort_kwargs("claude-haiku-5-5"), {"output_config": {"effort": "low"}}
        )
        self.assertEqual(_effort_kwargs("claude-sonnet-5-5"), {})

    def test_question_buttons_use_cheap_model(self):
        from ai import followup

        self.assertIn("haiku", followup.BUTTON_MODEL)


class EffortFallbackTests(unittest.TestCase):
    def test_refused_effort_setting_is_dropped(self):
        import anthropic
        import httpx

        from ai import claude

        calls = []

        class Msgs:
            async def create(self, **kw):
                calls.append(kw)
                if "output_config" in kw:
                    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
                    raise anthropic.BadRequestError(
                        "output_config.effort: not supported",
                        response=httpx.Response(400, request=req),
                        body=None,
                    )
                return "ok"

        client = SimpleNamespace(messages=Msgs())
        with mock.patch.object(claude, "_EFFORT_REJECTED", False):
            got = asyncio.run(
                claude._create_message(
                    client, model="claude-haiku-5-5", max_tokens=10, system="s", user="u"
                )
            )
        self.assertEqual(got, "ok")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("output_config", calls[1])


class CardChangesTests(unittest.TestCase):
    def test_history_header_shows_year(self):
        import json

        from bot.cards import _history_year

        story = SimpleNamespace(
            historical_parallels=json.dumps(
                {"event_name": "SolarWinds hack", "year": "2020", "summary": "s", "url": ""}
            )
        )
        self.assertEqual(_history_year(story), " (2020)")
        self.assertEqual(_history_year(SimpleNamespace(historical_parallels="")), "")

    def test_google_news_logo_is_not_used_as_cover(self):
        from news.cover_image import resolve_cover_image

        url = "https://news.google.com/rss/articles/abc"
        self.assertIsNone(resolve_cover_image(None, url))
        self.assertEqual(
            resolve_cover_image("https://cdn.site/photo.jpg", url),
            "https://cdn.site/photo.jpg",
        )

    def test_why_rules_ban_attribution(self):
        from ai.claude import ANALYSIS_WRITING_RULES, WHY_MAX_WORDS

        self.assertEqual(WHY_MAX_WORDS, 60)
        self.assertIn("Never mention news outlets", ANALYSIS_WRITING_RULES)
        self.assertNotIn("(Reuters).", ANALYSIS_WRITING_RULES)


class PaywallFilterTests(unittest.TestCase):
    def test_drops_paid_and_unreachable_keeps_free_and_others(self):
        from unittest import mock

        from news.fetchers import RawStory
        from news import pipeline

        items = [
            RawStory("https://st/free", "Free", "Straits Times World", None, None, free_only="true"),
            RawStory("https://st/paid", "Paid", "Straits Times World", None, None, free_only="true"),
            RawStory("https://st/down", "Down", "Straits Times World", None, None, free_only="true"),
            RawStory("https://verge/1", "Other", "The Verge AI", None, None),
        ]
        db = mock.Mock()
        db.known_or_rejected_urls.return_value = set()
        answers = {"https://st/free": True, "https://st/paid": False, "https://st/down": None}
        with mock.patch("news.article_text.is_free_article", side_effect=lambda u, strict=False: answers[u]):
            kept = pipeline._drop_paywalled(db, items)
        self.assertEqual([i.url for i in kept], ["https://st/free", "https://verge/1"])
        db.mark_url_rejected.assert_called_once_with("https://st/paid")


class AnswerBudgetTests(unittest.TestCase):
    def test_answers_use_cheap_model_over_budget(self):
        import asyncio
        from unittest import mock

        from ai import claude

        seen = []

        async def fake_call_text(client, *, model, **kw):
            seen.append(model)
            return "Short answer."

        async def over_budget(db, cfg):
            return claude.FILTER_MODEL

        with mock.patch.object(claude, "_call_text", fake_call_text), mock.patch(
            "ai.budget.effective_analysis_model", over_budget
        ):
            asyncio.run(
                claude._raw_answer_pass(
                    None, system="s", user="u", db=mock.Mock(), cfg=mock.Mock()
                )
            )
        self.assertEqual(seen, [claude.FILTER_MODEL])


class StrictPaywallTests(unittest.TestCase):
    def _check(self, html, strict):
        from unittest import mock

        from news import article_text

        resp = mock.Mock(text=html)
        client = mock.MagicMock()
        client.__enter__.return_value.get.return_value = resp
        with mock.patch.object(article_text.httpx, "Client", return_value=client):
            return article_text.is_free_article("https://x/1", strict=strict)

    def test_unmarked_page_is_paid_only_when_strict(self):
        self.assertTrue(self._check("<p>SCMP Plus</p>", strict=False))
        self.assertFalse(self._check("<p>SCMP Plus</p>", strict=True))

    def test_marks_are_read_in_any_case(self):
        self.assertTrue(self._check('"isAccessibleForFree":"True"', strict=True))
        self.assertFalse(self._check('"isAccessibleForFree":false', strict=False))
