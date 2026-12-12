import unittest

from ai.postprocess import constrain_text, count_words, trim_to_word_limit


class TrimTests(unittest.TestCase):
    def test_word_boundary_period(self):
        text = "alpha beta gamma delta epsilon zeta eta theta"
        out = trim_to_word_limit(text, 3)
        self.assertEqual(out, "alpha beta gamma.")
        self.assertLessEqual(count_words(out), 3)

    def test_constrain_detects_over(self):
        _, over = constrain_text("one two three four five", max_words=3)
        self.assertTrue(over)


if __name__ == "__main__":
    unittest.main()

class AbbreviationSplitTests(unittest.TestCase):
    def test_titles_and_acronyms_do_not_end_a_sentence(self):
        from ai.postprocess import constrain_text, first_sentence

        text = (
            "Over 100,000 people were affected by a ShinyHunters breach at the "
            "FBI, and Rep. Jamie Raskin wants answers. More follows."
        )
        self.assertTrue(first_sentence(text).endswith("wants answers."))
        out, _ = constrain_text(
            "Sen. Elizabeth Warren plans hearings on AI firms. She wants answers.",
            max_words=30,
            max_sentences=1,
        )
        self.assertEqual(out, "Sen. Elizabeth Warren plans hearings on AI firms.")
        self.assertTrue(
            first_sentence("The U.S. plans new chip rules. Later.").startswith(
                "The U.S. plans"
            )
        )

    def test_fragment_detection(self):
        from ai.postprocess import looks_complete_sentence

        self.assertFalse(looks_complete_sentence("Sen."))
        self.assertFalse(looks_complete_sentence("The U.S."))
        self.assertFalse(
            looks_complete_sentence("Over 100,000 people were hit at the FBI, and Rep.")
        )
        self.assertTrue(
            looks_complete_sentence("Nvidia faces tighter export rules on chips sold outside the U.S.")
        )
