import unittest

from ai.postprocess import constrain_text, count_words, normalize_paragraph, trim_to_word_limit
from bot.cards import (
    format_report_header,
    format_story_card,
    format_story_report_block,
    report_teaser,
)
from bot.periods import ReportHeader
from bot.story_emoji import topic_emoji_for_story
from db.models import Story


class NormalizeParagraphTests(unittest.TestCase):
    def test_collapses_internal_newlines(self):
        self.assertEqual(normalize_paragraph("Line one.\n\nLine two."), "Line one. Line two.")

    def test_strips_edges_and_runs_of_whitespace(self):
        self.assertEqual(normalize_paragraph("  a \n  b \n "), "a b")

    def test_empty(self):
        self.assertEqual(normalize_paragraph(""), "")
        self.assertEqual(normalize_paragraph("\n\n"), "")


class WordLimitTests(unittest.TestCase):
    def test_trim_at_sentence_boundary(self):
        text = "One two three four. Five six seven eight nine."
        out = trim_to_word_limit(text, 5)
        self.assertEqual(out, "One two three four.")
        self.assertLessEqual(count_words(out), 5)

    def test_constrain_regenerates_flag(self):
        long = " ".join(f"word{i}" for i in range(30))
        out, over = constrain_text(long, max_words=10, max_sentences=1)
        self.assertTrue(over)
        self.assertLessEqual(count_words(out), 10)


class StoryCardParagraphTests(unittest.TestCase):
    def _story(self, **kwargs) -> Story:
        base = dict(
            id=1,
            url="https://example.com/a",
            headline="Nvidia funding round",
            source_name="CNA Technology",
            published_at="2026-12-04T08:00:00+00:00",
            summary="First line.\nSecond line.",
            why_it_matters="Why one.\n\nWhy two.",
            historical_parallels="",
            cover_image_url=None,
            key_terms=[],
            hype=1,
            hype_reason="",
            myth_vs_fact=None,
            sg_angle=None,
            importance=5,
            verification_status="partly verified",
            reliability_score=6,
            reliability_reason="",
            coverage_note=None,
            is_geopolitical=False,
            period_brief=None,
            seen=True,
            instant_sent=False,
            queued=False,
            created_at="2026-12-04T08:00:00+00:00",
        )
        base.update(kwargs)
        return Story(**base)

    def test_card_headers_and_source_date_italic(self):
        story = self._story()
        card = format_story_card(
            story,
            "Asia/Singapore",
            article_short_url="https://is.gd/test1",
        )
        self.assertIn("<b><i>📰 What happened?</i></b>", card)
        self.assertIn("<i>CNA Technology · 4 Dec 2026</i>", card)
        self.assertIn("<b>💸 Nvidia funding round</b>", card)
        self.assertIn("➡️ https://is.gd/test1", card)
        self.assertNotIn("<a href=", card)
        self.assertNotIn("Reliability:", card)

    def test_report_header_bold_italic(self):
        hdr = format_report_header(
            ReportHeader("Today in AI and Tech", "4 Dec 2026")
        )
        self.assertEqual(
            hdr, "<b><i>Today in AI and Tech · 4 Dec 2026</i></b>"
        )

    def test_report_block_plain_number_and_emoji(self):
        story = self._story(headline="OpenAI raises funding")
        block = format_story_report_block(
            2,
            story,
            brief="A short explainer here.",
            article_short_url="https://is.gd/abc",
        )
        self.assertTrue(block.startswith("<b>2. "))
        self.assertIn("💸", block)
        self.assertIn("<b>2. 💸 OpenAI raises funding</b>", block)
        self.assertIn("➡️ https://is.gd/abc", block)
        self.assertIn("OpenAI raises funding</b>\n\nA short explainer here.", block)
        self.assertLessEqual(count_words(report_teaser(story, brief="word " * 100)), 30)

    def test_topic_emoji_fallback(self):
        story = self._story(headline="Something vague happened")
        self.assertEqual(topic_emoji_for_story(story), "📰")


    def test_extra_outlet_link_on_next_line(self):
        block = format_story_report_block(
            1,
            self._story(headline="TSMC adds $100B"),
            brief="TSMC pledges more US investment.",
            article_short_url="https://is.gd/a",
            extra_short_urls=["https://is.gd/b"],
        )
        self.assertTrue(block.endswith("https://is.gd/a\n➡️ https://is.gd/b"))
        self.assertNotIn("Also", block)

    def test_teaser_never_cut_mid_phrase(self):
        story = self._story(headline="TSMC adds $100B")
        brief = (
            "TSMC's extra $100 billion for Arizona signals a major shift of advanced "
            "chipmaking toward the US, which could reshape global chip supply chains."
        )
        teaser = report_teaser(story, brief=brief)
        # A complete sentence is kept whole, never cut at a comma.
        self.assertTrue(teaser.endswith("global chip supply chains."))

    def test_card_section_headers_have_blank_line(self):
        card = format_story_card(
            self._story(headline="Nvidia funding round"),
            "Asia/Singapore",
            article_short_url="https://is.gd/test1",
        )
        self.assertIn("<b><i>📰 What happened?</i></b>\n\n", card)
        self.assertIn("<b><i>💡 Why does it matter?</i></b>\n\n", card)
        self.assertIn("<b><i>🕰️ Has this happened before?</i></b>\n\n", card)


if __name__ == "__main__":
    unittest.main()