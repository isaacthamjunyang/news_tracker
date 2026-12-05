import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from db.models import Database
from news.fetchers import RawStory
from news.pipeline import _pick_candidates


def _analysis(importance: int) -> dict:
    return {"summary": "s", "why_it_matters": "w", "importance": importance}


class _TempDb(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self._dir.name, "t.db"))

    def tearDown(self):
        self._dir.cleanup()

    def _add(self, url, headline, importance, created):
        sid = self.db.insert_story(
            url=url,
            headline=headline,
            source_name="Src",
            published_at=None,
            analysis=_analysis(importance),
        )
        with self.db._conn() as conn:
            conn.execute(
                "UPDATE stories SET created_at = ? WHERE id = ?",
                (created.isoformat(), sid),
            )
        return sid


class PeriodPoolTests(_TempDb):
    def test_old_high_scorers_do_not_crowd_out_today(self):
        old = datetime.now(timezone.utc) - timedelta(days=10)
        for i in range(120):
            self._add(f"https://old/{i}", f"Old story number {i} about chips", 9, old)
        today = self._add(
            "https://new/1", "Fresh launch of a reasoning model", 5,
            datetime.now(timezone.utc) - timedelta(hours=1),
        )
        got = self.db.stories_for_period_report("day", "Asia/Singapore", 4)
        self.assertEqual([s.id for s in got], [today])


class RejectedUrlTests(_TempDb):
    def test_rejected_and_saved_urls_are_skipped(self):
        self._add("https://saved/1", "Saved story about GPUs", 6, datetime.now(timezone.utc))
        self.db.mark_url_rejected("https://rejected/1")
        items = [
            RawStory("https://saved/1", "Saved story about GPUs", "A", None, None),
            RawStory("https://rejected/1", "Football results tonight", "A", None, None),
            RawStory("https://fresh/1", "New open model beats benchmarks", "A", None, None),
        ]
        candidates, merged = _pick_candidates(self.db, items)
        self.assertEqual([c.url for c in candidates], ["https://fresh/1"])
        self.assertEqual(merged, set())


class PerPeriodJobTests(unittest.TestCase):
    def test_week_runs_while_day_is_working(self):
        from bot import period_reports as pr

        started = []

        async def fake_run(app, job):
            started.append(job.period)

        app = SimpleNamespace(bot_data={}, create_task=lambda coro, name=None: asyncio.ensure_future(coro))
        orig = pr._run_report_job
        pr._run_report_job = fake_run
        try:
            async def go():
                for period in ("day", "week"):
                    upd = SimpleNamespace(message=SimpleNamespace(chat_id=1))
                    await pr.deliver_period_report(upd, SimpleNamespace(application=app), period)
                await asyncio.sleep(0)
            asyncio.run(go())
        finally:
            pr._run_report_job = orig
        self.assertEqual(sorted(started), ["day", "week"])


class FilterFailureTests(unittest.TestCase):
    def test_failed_call_returns_none(self):
        from ai.claude import filter_ai_tech_story

        class Broken:
            def __init__(self):
                self.messages = self

            async def create(self, **kw):
                raise RuntimeError("API down")

        out = asyncio.run(
            filter_ai_tech_story(Broken(), headline="h", source_name="s", url="u", snippet=None)
        )
        self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main()


class DigestWindowTests(unittest.TestCase):
    def test_morning_digest_only_since_last_evening(self):
        import news.pipeline as p
        from zoneinfo import ZoneInfo

        tz = "Asia/Singapore"
        now = datetime.now(ZoneInfo(tz))
        evening = now.replace(hour=18, minute=0, second=0, microsecond=0) - timedelta(days=1)

        def story(i, when):
            return SimpleNamespace(id=i, published_at=None, created_at=when.astimezone(timezone.utc).isoformat())

        pool = [story(1, evening - timedelta(hours=2)), story(2, evening + timedelta(minutes=5)), story(3, evening + timedelta(hours=1))]
        db = SimpleNamespace(
            queued_stories=lambda: [pool[2]],
            stories_for_period_report=lambda *a: pool,
            story_display_time=Database.story_display_time,
            mark_instant_sent=lambda sid: None,
        )
        sent = []

        async def fake_send(app, **kw):
            sent.append([s.id for s in kw["stories"]])

        orig = p.send_story_index
        p.send_story_index = fake_send
        try:
            cfg = SimpleNamespace(timezone=tz, digest_time="07:30", evening_digest_time="18:00", telegram_chat_id=1)
            asyncio.run(p.send_daily_digest(SimpleNamespace(bot_data={"config": cfg, "db": db})))
        finally:
            p.send_story_index = orig
        # First the held-back breaking story, then the digest without it or older stories.
        self.assertEqual(sent, [[3], [2]])


class LateTapTests(unittest.TestCase):
    def test_late_tap_still_answers(self):
        from telegram.error import BadRequest

        import bot.handlers as h

        class Query:
            data = "ask:7:0"
            message = SimpleNamespace(chat_id=1, message_id=99)

            async def answer(self, *a, **k):
                raise BadRequest("Query is too old and response timeout expired or query id is invalid")

        answered = []

        async def fake_reply(app, **kw):
            answered.append(kw["question"])

        async def fake_preset(app, story_id, story, idx):
            return "What will TSMC build?"

        cfg = SimpleNamespace(telegram_chat_id=1)
        db = SimpleNamespace(get_story=lambda sid: SimpleNamespace(id=sid))
        app = SimpleNamespace(bot_data={"config": cfg, "db": db, "anthropic": None})
        update = SimpleNamespace(callback_query=Query())
        orig = (h._reply_with_answer, h._preset_question)
        h._reply_with_answer, h._preset_question = fake_reply, fake_preset
        try:
            asyncio.run(h.ask_callback(update, SimpleNamespace(application=app)))
        finally:
            h._reply_with_answer, h._preset_question = orig
        self.assertEqual(answered, ["What will TSMC build?"])


class FallbackParagraphTests(unittest.TestCase):
    def test_fallback_is_one_paragraph(self):
        from ai.claude import _fallback_answer_html

        html = _fallback_answer_html(
            "Which systems?",
            SimpleNamespace(summary="OpenAI reported weaknesses.\nThey back NIST standards."),
        )
        question, body = html.split("\n\n", 1)
        self.assertNotIn("\n", body)
        self.assertIn("Here's what it does say: OpenAI", body)


class TypingIndicatorTests(unittest.TestCase):
    def test_typing_shown_while_answer_is_written(self):
        import bot.handlers as h

        actions = []

        class Bot:
            async def send_chat_action(self, chat_id, action):
                actions.append(action)

        async def slow_answer(app, **kw):
            await asyncio.sleep(0.05)

        app = SimpleNamespace(bot=Bot())
        orig = h._write_and_send_answer
        h._write_and_send_answer = slow_answer
        try:
            asyncio.run(h._reply_with_answer(app, chat_id=1, question="q"))
        finally:
            h._write_and_send_answer = orig
        self.assertEqual(actions, ["typing"])
