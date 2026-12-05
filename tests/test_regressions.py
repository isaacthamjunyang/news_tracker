import asyncio
import unittest
from types import SimpleNamespace

from ai.claude import _call_text, _room_for_thinking
from bot.cards import _historical_from_parsed
from config import parse_weekly_report_time


class _FakeClient:
    def __init__(self, stop_reason, text):
        self.seen_max_tokens = None
        self._reply = SimpleNamespace(
            stop_reason=stop_reason,
            content=[SimpleNamespace(type="text", text=text)],
            usage=None,
        )
        self.messages = self

    async def create(self, **kwargs):
        self.seen_max_tokens = kwargs["max_tokens"]
        return self._reply


class ClaudeCallTests(unittest.TestCase):
    def test_thinking_gets_extra_room(self):
        client = _FakeClient("end_turn", "Fine.")
        out = asyncio.run(
            _call_text(client, model="m", system="s", user="u", max_tokens=280)
        )
        self.assertEqual(out, "Fine.")
        self.assertEqual(client.seen_max_tokens, _room_for_thinking(280))
        self.assertGreater(client.seen_max_tokens, 280)

    def test_cut_off_reply_is_discarded(self):
        client = _FakeClient("max_tokens", "TSMC targets 2n")
        out = asyncio.run(
            _call_text(client, model="m", system="s", user="u", max_tokens=280)
        )
        self.assertIsNone(out)


class ScheduleTests(unittest.TestCase):
    def test_sunday_is_day_zero_for_telegram_jobqueue(self):
        days, h, m = parse_weekly_report_time("SUN 20:00")
        self.assertEqual((days, h, m), ((0,), 20, 0))


class HistoryBlockTests(unittest.TestCase):
    def test_no_bold_event_name(self):
        out = _historical_from_parsed(
            {
                "event_name": "Super Micro Computer annual report delay",
                "year": "2024",
                "summary": "Super Micro delayed its 2024 annual report amid accounting questions.",
                "url": "https://is.gd/x",
            },
            event_short_url=None,
        )
        self.assertNotIn("<b>", out)
        self.assertNotIn("Super Micro Computer annual report delay (2024)", out)
        self.assertTrue(out.startswith("Super Micro delayed"))


if __name__ == "__main__":
    unittest.main()
