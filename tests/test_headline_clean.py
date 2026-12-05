import unittest

from news.headline_clean import clean_headline


class HeadlineCleanTests(unittest.TestCase):
    def test_strip_sources(self):
        self.assertEqual(
            clean_headline("SK Hynix drops factory plan - sources"),
            "SK Hynix drops factory plan",
        )

    def test_stuck_dash_before_sources(self):
        self.assertEqual(
            clean_headline("SK Hynix drops $45 billion NAND factory plan in upstate New York- sources"),
            "SK Hynix drops $45 billion NAND factory plan in upstate New York",
        )

    def test_em_dash_reuters(self):
        self.assertEqual(
            clean_headline("AI deal closes – Reuters"),
            "AI deal closes",
        )


if __name__ == "__main__":
    unittest.main()