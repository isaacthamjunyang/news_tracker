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


class StorylineListTests(unittest.TestCase):
    def _storylines(self):
        from ai.storylines import Storyline
        return [
            Storyline(title="Nvidia Megaspeed chip smuggling scandal", story_ids=list(range(15)), where_it_stands=""),
            Storyline(title="US ban on Chinese cars", story_ids=[1, 2, 3], where_it_stands=""),
        ]

    def test_list_text_has_emoji_and_count_on_next_line(self):
        from types import SimpleNamespace
        from bot.storylines_view import _list_text
        app = SimpleNamespace(bot_data={"config": SimpleNamespace(timezone="Asia/Singapore")})
        text = _list_text(app, self._storylines(), ["🔌", "🚗"])
        self.assertIn("<b>1. 🔌 Nvidia Megaspeed chip smuggling scandal</b>\n(15 stories)\n\n", text)
        self.assertIn("<b>2. 🚗 US ban on Chinese cars</b>\n(3 stories)\n\n", text)

    def test_buttons_are_short_numbers(self):
        from bot.storylines_view import _list_keyboard
        kb = _list_keyboard(self._storylines())
        buttons = [b for row in kb.inline_keyboard for b in row]
        self.assertEqual([b.text for b in buttons], ["1", "2"])
        self.assertEqual([b.callback_data for b in buttons], ["sl:0", "sl:1"])

    def test_emoji_uses_most_common_story_topic(self):
        from types import SimpleNamespace
        from bot.storylines_view import storyline_emoji
        stories = [SimpleNamespace(headline_emoji=e) for e in ["🕵️", "🔌", "🔌"]]
        self.assertEqual(storyline_emoji(self._storylines()[0], stories), "🔌")
        from bot.story_emoji import headline_emoji_for_content
        s = self._storylines()[1]
        self.assertEqual(storyline_emoji(s, []), headline_emoji_for_content(s.title))


if __name__ == "__main__":
    unittest.main()
