import unittest

from ai.answer_format import (
    ANSWER_MAX_WORDS,
    format_question_answer_html,
    prepare_answer_body,
)
from ai.postprocess import count_words


class AnswerFormatTests(unittest.TestCase):
    def test_header_bold_italic(self):
        html = format_question_answer_html("Who leads the deal?", "Short reply.")
        self.assertIn("<b><i>🔍 Who leads the deal?</i></b>", html)

    def test_prepare_answer_trims_words(self):
        long = " ".join(f"word{i}" for i in range(120))
        body = prepare_answer_body(long)
        self.assertLessEqual(count_words(body), ANSWER_MAX_WORDS)


if __name__ == "__main__":
    unittest.main()