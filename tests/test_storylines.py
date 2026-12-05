import unittest

from ai.storylines import _parse


class StorylineParseTests(unittest.TestCase):
    def test_keeps_valid_storylines_sorted_by_size(self):
        data = {
            "storylines": [
                {"title": "EU AI Act enforcement", "ids": [5, 6, 7], "where_it_stands": "A. B."},
                {"title": "Nvidia chip sales to China.", "ids": [1, 2, 3, 4], "where_it_stands": "C. D."},
            ]
        }
        out = _parse(data, {1, 2, 3, 4, 5, 6, 7})
        self.assertEqual([s.title for s in out], ["Nvidia chip sales to China", "EU AI Act enforcement"])
        self.assertEqual(out[0].story_ids, [1, 2, 3, 4])

    def test_drops_small_unknown_or_reused_ids(self):
        data = {
            "storylines": [
                {"title": "A", "ids": [1, 2, 3]},
                {"title": "B", "ids": [3, 4, 99]},  # 3 already used, 99 unknown -> too small
            ]
        }
        out = _parse(data, {1, 2, 3, 4})
        self.assertEqual([s.title for s in out], ["A"])

    def test_bad_reply_gives_nothing(self):
        self.assertEqual(_parse(None, {1}), [])
        self.assertEqual(_parse({"storylines": "x"}, {1}), [])


if __name__ == "__main__":
    unittest.main()
