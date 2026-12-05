import unittest

from ai.question_validate import (
    looks_complete_question,
    mentions_source,
    validate_question,
)


class SourceQuestionTests(unittest.TestCase):
    def test_rejects_reuters_in_question(self):
        ok = validate_question(
            "Why did Reuters break this story?",
            entities=[],
            accepted=[],
            source_name="Reuters",
        )
        self.assertIsNone(ok)

    def test_rejects_cna_technology_outlet(self):
        self.assertTrue(mentions_source("What will CNA report next?", "CNA Technology"))

    def test_allows_story_without_outlet(self):
        ok = validate_question(
            "How much did Nvidia invest?",
            entities=[],
            accepted=[],
            source_name="Reuters",
        )
        self.assertIsNotNone(ok)



class GrammarQuestionTests(unittest.TestCase):
    def test_rejects_cut_headline_questions(self):
        self.assertFalse(looks_complete_question("What happens next for Nvidia's Huang to?"))
        self.assertFalse(looks_complete_question("Who gains most from the?"))
        self.assertIsNone(
            validate_question(
                "What happens next for Nvidia's Huang to?",
                entities=[],
                accepted=[],
            )
        )

    def test_accepts_complete_questions(self):
        self.assertTrue(
            looks_complete_question("What happens after Huang's December 10 hearing?")
        )
        self.assertIsNotNone(
            validate_question(
                "What happens after Huang's December 10 hearing?",
                entities=[],
                accepted=[],
            )
        )

    def test_rejects_over_60_chars(self):
        q = "What does this very long question about export controls mean for us?"
        self.assertGreater(len(q), 60)
        self.assertIsNone(validate_question(q, entities=[], accepted=[]))


if __name__ == "__main__":
    unittest.main()