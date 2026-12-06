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