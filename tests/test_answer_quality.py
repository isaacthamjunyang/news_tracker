import unittest
from types import SimpleNamespace

from ai.answer_quality import (
    answer_body_from_html,
    answer_copies_stored_analysis,
    answer_matches_other_cached,
    should_regenerate_direct_answer,
)


class AnswerQualityTests(unittest.TestCase):
    def test_body_from_html(self):
        html = "<b><i>🔍 Q?</i></b>\nBody text here."
        self.assertEqual(answer_body_from_html(html), "Body text here.")

    def test_detects_copy_of_why(self):
        story = SimpleNamespace(
            summary="Short summary.",
            why_it_matters="Nvidia shifted supply amid tariff fears.",
            historical_parallels=None,
            sg_angle=None,
            period_brief=None,
        )
        self.assertTrue(
            answer_copies_stored_analysis(
                "Nvidia shifted supply amid tariff fears.", story
            )
        )
        self.assertFalse(
            answer_copies_stored_analysis(
                "Tariffs pushed Nvidia to reroute server chips to other regions.", story
            )
        )

    def test_detects_duplicate_cached_answers(self):
        a = "Same wording for every button."
        b = "Same wording for every button."
        self.assertTrue(answer_matches_other_cached(a, [b]))

    def test_should_regenerate_combines_checks(self):
        story = SimpleNamespace(
            summary="X",
            why_it_matters="Identical answer text.",
            historical_parallels=None,
            sg_angle=None,
            period_brief=None,
        )
        self.assertTrue(
            should_regenerate_direct_answer("Identical answer text.", story, [])
        )


if __name__ == "__main__":
    unittest.main()