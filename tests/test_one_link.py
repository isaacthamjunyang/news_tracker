import unittest
from types import SimpleNamespace

from bot.reports import pick_free_story
from news.sources_config import is_paywalled_source


def _s(sid, source):
    return SimpleNamespace(id=sid, source_name=source)


class OneLinkTests(unittest.TestCase):
    def test_prefix_match(self):
        self.assertTrue(is_paywalled_source("The Verge AI", ["The Verge"]))
        self.assertFalse(is_paywalled_source("TechCrunch AI", ["The Verge"]))
        self.assertFalse(is_paywalled_source("", ["The Verge"]))

    def test_picks_first_free_source(self):
        group = [_s(1, "The Verge AI"), _s(2, "Ars Technica"), _s(3, "TechCrunch AI")]
        self.assertEqual(pick_free_story(group, ["The Verge"]).id, 2)

    def test_keeps_main_when_free_or_all_paid(self):
        self.assertEqual(pick_free_story([_s(1, "Ars Technica"), _s(2, "Wired AI")], ["Wired"]).id, 1)
        self.assertEqual(pick_free_story([_s(1, "Wired AI"), _s(2, "The Verge AI")], ["Wired", "The Verge"]).id, 1)


if __name__ == "__main__":
    unittest.main()
