"""Regression tests for bugs found in the December 2026 QA pass."""
import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace

from db.models import Database


def _analysis(summary="s", why="w", importance=5):
    return {"summary": summary, "why_it_matters": why, "importance": importance}


class _TempDb(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self._dir.name, "t.db"))

    def tearDown(self):
        self._dir.cleanup()


class MemoryBlockTests(unittest.TestCase):
    def test_story_objects_do_not_crash(self):
        # getattr(s, "headline", s.get(...)) crashed on every stored story,
        # so replies to a digest lost all story context.
        from ai.claude import _format_stories_memory_block

        story = SimpleNamespace(
            headline="Nvidia faces probe", summary="Lawmakers met Huang.", why_it_matters="Rules may tighten."
        )
        out = _format_stories_memory_block([story, {"headline": "Dict story", "summary": "A.", "why_it_matters": "B."}])
        self.assertIn("Nvidia faces probe", out)
        self.assertIn("Dict story", out)


class TopicSaveTests(_TempDb):
    def test_topics_are_saved_without_locking(self):
        sid = self.db.insert_story(
            url="https://x/1", headline="Chip story", source_name="S",
            published_at=None, analysis=_analysis(),
        )
        self.db.set_story_topic_slugs(sid, ["brand-new-topic", "another-topic"])
        self.assertEqual(self.db.story_topic_slugs(sid)[:2], ["brand-new-topic", "another-topic"])


class MemorySearchTests(_TempDb):
    def test_common_words_do_not_match_everything(self):
        for i in range(5):
            self.db.insert_story(
                url=f"https://x/{i}", headline=f"What the market did for day {i}",
                source_name="S", published_at=None, analysis=_analysis(importance=9),
            )
        target = self.db.insert_story(
            url="https://x/nv", headline="Nvidia export probe widens",
            source_name="S", published_at=None, analysis=_analysis(importance=3),
        )
        hits = self.db.search_stories_memory("What does the Nvidia probe mean for the market?")
        self.assertEqual(hits[0].id, target)


class ExtractJsonTests(unittest.TestCase):
    def test_text_around_json(self):
        from ai.claude import _extract_json

        self.assertEqual(_extract_json('Here it is: {"a": 1}'), {"a": 1})
        self.assertEqual(_extract_json('[1, 2] done'), [1, 2])


class StorylinesFailureTests(unittest.TestCase):
    def test_failed_call_is_not_cached(self):
        import ai.storylines as sl

        stories = [SimpleNamespace(id=i, headline=f"h{i}", summary="s", published_at=None, created_at="2026-12-10T00:00:00+00:00") for i in range(4)]
        db = SimpleNamespace(
            stories_for_period_report=lambda *a: stories,
            set_setting=lambda *a: None,
            get_setting=lambda k: None,
        )
        app = SimpleNamespace(bot_data={"db": db, "config": SimpleNamespace(timezone="Asia/Singapore"), "anthropic": object()})

        async def fail(*a, **k):
            return None

        import ai.claude as cl
        orig = cl._call_json_value
        cl._call_json_value = fail
        try:
            out = asyncio.run(sl.build_storylines(app))
        finally:
            cl._call_json_value = orig
        self.assertEqual(out, [])
        self.assertNotIn("storylines_cache", app.bot_data)


class SuggestOffLoopTests(unittest.TestCase):
    def test_google_suggest_runs_in_a_thread(self):
        import threading

        import ai.followup as af

        seen = {}

        def fake(headline, entities):
            seen["main"] = threading.current_thread() is threading.main_thread()
            return []

        orig = af._collect_suggest_candidates
        af._collect_suggest_candidates = fake

        async def no_json(*a, **k):
            return None

        import ai.claude as cl
        orig_j = cl._call_json_value
        cl._call_json_value = no_json
        try:
            asyncio.run(af.ensure_preset_follow_up_buttons(object(), headline="H", entities_raw=[]))
        finally:
            af._collect_suggest_candidates = orig
            cl._call_json_value = orig_j
        self.assertFalse(seen["main"])


if __name__ == "__main__":
    unittest.main()
