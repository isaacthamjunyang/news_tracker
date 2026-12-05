import unittest
from types import SimpleNamespace

from ai.same_event import apply_groups
from bot.cards import format_story_report_block


def _s(i, headline="Story"):
    return SimpleNamespace(id=i, headline=headline, summary="", url=f"https://x/{i}")


class SameEventTests(unittest.TestCase):
    def test_groups_keep_first_as_main(self):
        stories = [_s(1), _s(2), _s(3), _s(4)]
        out = apply_groups(stories, [[3, 1]])
        self.assertEqual([m.id for m, _ in out], [1, 2, 4])
        self.assertEqual([e.id for e in out[0][1]], [3])

    def test_no_groups_unchanged(self):
        stories = [_s(1), _s(2)]
        out = apply_groups(stories, [])
        self.assertEqual([(m.id, e) for m, e in out], [(1, []), (2, [])])


if __name__ == "__main__":
    unittest.main()
